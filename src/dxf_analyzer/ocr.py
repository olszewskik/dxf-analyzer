"""OCR napisów narysowanych liniami.

Część programów (np. CATIA) eksportuje DXF bez encji tekstowych – każdy znak jest polilinią
(często konturem litery). Żeby odczytać z takiego rysunku skalę („Scale 1:2.5”), opisy rzutów
(„Zuschnitt / Blank Cut”) i wartości wymiarów, rysunek jest rasteryzowany (kontury małych
znaków są wypełniane) i rozpoznawany przez RapidOCR (modele ONNX, bez zależności systemowych).
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw

from .models import Segment

log = logging.getLogger(__name__)

PX_PER_UNIT = 8.0  # dla arkusza A3 w mm: 3360 × 2376 px, znaki 2,5 mm ≈ 20 px
MAX_SIDE_PX = 4000
GLYPH_MAX_RATIO = 0.015  # zamknięty kontur mniejszy niż 1,5% przekątnej = znak do wypełnienia
MIN_CONFIDENCE = 0.6


@dataclass
class OcrText:
    text: str
    position: tuple[float, float]  # środek ramki tekstu we współrzędnych rysunku
    height: float  # wysokość ramki tekstu w jednostkach rysunku
    confidence: float
    angle: float = 0.0  # kierunek pisma: 0 – poziomo, 90 – pionowo (od dołu do góry)


_engine = None
_engine_lock = threading.Lock()


def _get_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR

            _engine = RapidOCR()
        return _engine


def render(
    segments: list[Segment],
) -> tuple[np.ndarray, Callable[[float, float], tuple[float, float]], float]:
    """Rasteryzuje segmenty; zwraca obraz RGB i funkcję px -> współrzędne rysunku."""
    pts = np.concatenate([np.asarray(s.points, dtype=float) for s in segments])
    mn, mx = pts.min(axis=0), pts.max(axis=0)
    size = mx - mn
    ppu = min(PX_PER_UNIT, MAX_SIDE_PX / max(size.max(), 1e-9))
    pad = 10
    w, h = (size * ppu).astype(int) + 2 * pad
    diag = float(np.hypot(*size))

    def to_px(p: np.ndarray) -> np.ndarray:
        return np.column_stack(((p[:, 0] - mn[0]) * ppu + pad, (mx[1] - p[:, 1]) * ppu + pad))

    img = Image.new("L", (int(w), int(h)), 255)
    draw = ImageDraw.Draw(img)
    filled = np.zeros((int(h), int(w)), dtype=bool)
    for s in segments:
        p = np.asarray(s.points, dtype=float)
        q = to_px(p)
        closed = len(p) > 3 and np.hypot(*(p[0] - p[-1])) < 1e-6
        if closed and np.ptp(p, axis=0).max() < diag * GLYPH_MAX_RATIO:
            # kontur znaku – wypełnienie XOR (litery z otworami: o, 8, 0)
            x0, y0 = np.floor(q.min(axis=0)).astype(int)
            x1, y1 = np.ceil(q.max(axis=0)).astype(int) + 1
            mask = Image.new("1", (x1 - x0, y1 - y0), 0)
            ImageDraw.Draw(mask).polygon([(a - x0, b - y0) for a, b in q], fill=1, outline=1)
            filled[y0:y1, x0:x1] ^= np.array(mask)
        else:
            draw.line([tuple(v) for v in q], fill=0, width=2)
    arr = np.where(filled, 0, np.asarray(img)).astype(np.uint8)

    def to_drawing(x: float, y: float) -> tuple[float, float]:
        return (x - pad) / ppu + mn[0], mx[1] - (y - pad) / ppu

    return np.stack([arr] * 3, axis=-1), to_drawing, ppu


def needs_ocr(doc) -> bool:
    """Rysunek bez encji tekstowych i bez wymiarów – napisy są najpewniej rozbite na linie."""
    from .scale import _iter_entities

    texts = dims = 0
    for e, _ in _iter_entities(doc.modelspace()):
        t = e.dxftype()
        texts += t in ("TEXT", "MTEXT", "ATTRIB")
        dims += t == "DIMENSION"
        if texts >= 3 or dims:
            return False
    return True


def ocr_texts(segments: list[Segment]) -> list[OcrText]:
    """Napisy odczytane z geometrii rysunku. Pusta lista, gdy OCR jest niedostępny."""
    if not segments:
        return []
    try:
        engine = _get_engine()
    except Exception:  # noqa: BLE001
        log.warning("OCR niedostępny", exc_info=True)
        return []
    image, to_drawing, ppu = render(segments)
    return ocr_image(image, to_drawing, ppu, engine)


def ocr_image(
    image: np.ndarray,
    to_drawing: Callable[[float, float], tuple[float, float]],
    ppu: float,
    engine=None,
    vertical: bool = False,
) -> list[OcrText]:
    """OCR obrazu RGB; ``to_drawing`` przelicza piksele na współrzędne rysunku, ``ppu`` – px/jednostkę.

    ``vertical`` – drugi przebieg na obrazie obróconym o 90° w prawo: wymiary pionowe (pisane od dołu
    do góry) stają się poziome. Z tego przebiegu bierzemy tylko liczby.
    """
    if engine is None:
        try:
            engine = _get_engine()
        except Exception:  # noqa: BLE001
            log.warning("OCR niedostępny", exc_info=True)
            return []
    out = _run(engine, image, to_drawing, ppu, 0.0)
    if vertical:
        h = image.shape[0]
        rotated = np.ascontiguousarray(np.rot90(image, k=-1))  # obrót o 90° w prawo

        def back(x: float, y: float) -> tuple[float, float]:
            # piksel (x', y') obrazu obróconego to (y', h-1-x') oryginału
            return to_drawing(y, h - 1 - x)

        out += [t for t in _run(engine, rotated, back, ppu, 90.0) if NUMBER_RE.match(t.text)]
    return out


NUMBER_RE = re.compile(r"^\d+(?:[.,]\d+)?[.,]?$")


def _run(engine, image, to_drawing, ppu: float, angle: float) -> list[OcrText]:
    result, _ = engine(image)
    out = []
    for box, text, conf in result or []:
        if float(conf) < MIN_CONFIDENCE or not text.strip():
            continue
        b = np.asarray(box, dtype=float)
        cx, cy = b.mean(axis=0)
        height = (b[:, 1].max() - b[:, 1].min()) / ppu
        out.append(OcrText(text.strip(), to_drawing(cx, cy), height, float(conf), angle))
    return out
