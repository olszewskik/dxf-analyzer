"""Wczytywanie rysunków PDF do tej samej postaci co DXF (segmenty + napisy z pozycjami).

Rysunki PDF od klientów bywają:

* wektorowe z tekstem – linie/krzywe i znaki odczytywane wprost (pdfminer),
* wektorowe z napisami narysowanymi liniami – geometria wprost, napisy przez OCR wyrenderowanej strony,
* rastrowe (obraz strony zapisany w PDF) – obraz ścieniany do szkieletu grubości 1 px,
  szkielet śledzony do polilinii, napisy przez OCR.

Współrzędne wynikowe to milimetry na arkuszu (y w górę), więc geometria jest „w skali arkusza” –
skalę rzutu ustala się potem z napisów (opis rzutu, tabelka, wartości wymiarów), jak dla DXF.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .models import Segment
from .ocr import OcrText, ocr_image

PT_TO_MM = 25.4 / 72.0
RASTER_PX_PER_MM = 8.0
RASTER_MAX_SIDE = 6000
BEZIER_STEPS = 12
RASTER_HI_PX_PER_MM = 16.0
RASTER_HI_MAX_SIDE = 9000
THICK_LINE_MM = 0.4  # otwarcie morfologiczne usuwa linie cieńsze niż ok. 0,4 mm
THICK_WARNING = "Kontur rozpoznany po grubości linii – cienkie linie (wymiary, osie, ramki) pominięte"


@dataclass
class PdfContent:
    segments: list[Segment]
    texts: list[OcrText]
    kind: str  # vector | raster
    text_source: str  # pdf | ocr | none
    warnings: list[str] = field(default_factory=list)


def is_pdf(data: bytes) -> bool:
    return data[:1024].lstrip().startswith(b"%PDF")


def load_pdf(source: str | Path | bytes, ocr: bool = True) -> PdfContent:
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    if not is_pdf(data):
        raise ValueError("To nie jest plik PDF")
    from pdfminer.high_level import extract_pages

    pages = list(extract_pages(io.BytesIO(data), maxpages=1))
    if not pages:
        raise ValueError("PDF nie ma stron")
    page = pages[0]
    warnings: list[str] = []
    segments, chars, images = _walk_vector(page)

    if len(segments) < 20 and images:
        content = _load_raster(data, ocr)
        content.warnings[:0] = warnings
        return content

    texts = _group_chars(chars)
    text_source = "pdf" if texts else "none"
    if len(texts) < 3 and ocr:
        import cv2

        # napisy z cienkich kresek: wyższa rozdzielczość i pogrubienie poprawiają rozpoznanie
        image, to_drawing, ppu = _render_page(data, 12.0, 9000)
        image = cv2.erode(image, np.ones((3, 3), np.uint8))
        texts = ocr_image(image, to_drawing, ppu, vertical=True)
        text_source = "ocr" if texts else "none"
        if texts:
            warnings.append("Napisy w PDF narysowane liniami – odczytane przez OCR")
    return PdfContent(segments, texts, "vector", text_source, warnings)


# --- PDF wektorowy ---------------------------------------------------------------------------


def _walk_vector(page) -> tuple[list[Segment], list, int]:
    from pdfminer.layout import LTChar, LTCurve, LTFigure, LTImage

    segments: list[Segment] = []
    chars: list = []
    images = 0

    def visit(obj) -> None:
        nonlocal images
        if isinstance(obj, LTChar):
            chars.append(obj)
        elif isinstance(obj, LTImage):
            images += 1
        elif isinstance(obj, LTCurve):  # LTLine i LTRect dziedziczą po LTCurve
            if not obj.stroke and not obj.fill:
                return
            if _is_dash_dot(obj):
                return  # osie (linia punktowa) wystają poza element
            for pts in _curve_polylines(obj):
                if len(pts) >= 2:
                    mm = [(x * PT_TO_MM, y * PT_TO_MM) for x, y in pts]
                    # wypełnienia bez obrysu (groty, znaki) traktujemy jak cienkie linie
                    lw = obj.linewidth * PT_TO_MM if obj.stroke else 0.0
                    segments.append(Segment(mm, type(obj).__name__, "pdf", "CONTINUOUS", lineweight=lw))
        elif isinstance(obj, LTFigure) or hasattr(obj, "__iter__"):
            for child in obj:
                visit(child)

    for obj in page:
        visit(obj)
    return segments, chars, images


def _is_dash_dot(obj) -> bool:
    style = getattr(obj, "dashing_style", None)
    if not style:
        return False
    pattern = style[0] if isinstance(style, tuple) else style
    try:
        return len(pattern) >= 4
    except TypeError:
        return False


def _curve_polylines(obj) -> list[list[tuple[float, float]]]:
    """Podścieżki krzywej jako polilinie (krzywe Béziera spłaszczone)."""
    path = getattr(obj, "original_path", None)
    if not path:
        return [list(obj.pts)]
    out: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    start = None
    for op in path:
        kind, pts = op[0], op[1:]
        if kind == "m":
            if len(cur) >= 2:
                out.append(cur)
            cur = [tuple(pts[0])]
            start = cur[0]
        elif kind == "l" and cur:
            cur.append(tuple(pts[0]))
        elif kind in ("c", "v", "y") and cur:
            p0 = np.array(cur[-1])
            if kind == "c":
                p1, p2, p3 = (np.array(p) for p in pts)
            elif kind == "v":
                p1, (p2, p3) = p0, (np.array(p) for p in pts)
            else:
                (p1, p3), p2 = (np.array(p) for p in pts), None
                p2 = p3
            t = np.linspace(0, 1, BEZIER_STEPS + 1)[1:, None]
            bez = (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t**2 * p2 + t**3 * p3
            cur.extend(map(tuple, bez))
        elif kind == "h" and cur and start is not None:
            cur.append(start)
    if len(cur) >= 2:
        out.append(cur)
    return out


def _group_chars(chars: list) -> list[OcrText]:
    """Składa znaki w napisy – także obrócone (wymiary pionowe), których pdfminer nie łączy."""
    items = []
    for c in chars:
        a, b, _, _, e, f = c.matrix
        size = math.hypot(a, b)
        if size < 1e-6 or not c.get_text().strip():
            continue
        d = (a / size, b / size)
        perp = -e * d[1] + f * d[0]
        x0, y0, x1, y1 = c.bbox
        proj = [x * d[0] + y * d[1] for x in (x0, x1) for y in (y0, y1)]
        along, width = min(proj), max(max(proj) - min(proj), size * 0.2)
        items.append((round(math.degrees(math.atan2(d[1], d[0]))), perp, along, width, size, c))
    items.sort(key=lambda it: (it[0], round(it[1] / max(it[4], 1e-6) * 2), it[2]))

    texts: list[OcrText] = []
    group: list = []

    def flush() -> None:
        if not group:
            return
        text = ""
        prev_end = None
        for _, _, along, width, size, c in group:
            if prev_end is not None and along - prev_end > size * 0.25:
                text += " "
            text += c.get_text()
            prev_end = along + width
        boxes = np.array([c.bbox for *_, c in group])
        cx = (boxes[:, 0].min() + boxes[:, 2].max()) / 2 * PT_TO_MM
        cy = (boxes[:, 1].min() + boxes[:, 3].max()) / 2 * PT_TO_MM
        size = max(it[4] for it in group) * PT_TO_MM
        texts.append(OcrText(text.strip(), (cx, cy), size, 1.0, float(group[0][0] % 180)))
        group.clear()

    for it in items:
        if group:
            angle, perp, along, _, size, _ = it
            last = group[-1]
            same_line = angle == last[0] and abs(perp - last[1]) < size * 0.3
            if not (same_line and along - (last[2] + last[3]) < size * 0.8):
                flush()
        group.append(it)
    flush()
    return [t for t in texts if t.text]


# --- PDF rastrowy ------------------------------------------------------------------------------


def _render_page(data: bytes, px_per_mm: float = RASTER_PX_PER_MM, max_side: int = RASTER_MAX_SIDE):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        page = pdf[0]
        w_pt, h_pt = page.get_size()
        ppm = min(px_per_mm, max_side / (max(w_pt, h_pt) * PT_TO_MM))
        image = np.asarray(page.render(scale=ppm * PT_TO_MM, grayscale=True).to_pil().convert("RGB"))
    finally:
        pdf.close()
    h_px = image.shape[0]

    def to_drawing(x: float, y: float) -> tuple[float, float]:
        return x / ppm, (h_px - y) / ppm

    return image, to_drawing, ppm


def _load_raster(data: bytes, ocr: bool) -> PdfContent:
    import cv2

    image, to_drawing, ppm = _render_page(data)
    warnings = ["PDF rastrowy (obraz) – geometria zwektoryzowana, dokładność ok. ±0,3 mm na arkuszu"]

    # grubość linii rozróżniamy w wyższej rozdzielczości, szkielet liczymy w niższej
    hi, _, hi_ppm = _render_page(data, RASTER_HI_PX_PER_MM, RASTER_HI_MAX_SIDE)
    hi_ink = (hi[:, :, 0] < 128).astype(np.uint8)
    k = max(3, int(round(THICK_LINE_MM * hi_ppm)) | 1)
    thick = cv2.morphologyEx(hi_ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    share = thick.sum() / max(hi_ink.sum(), 1)
    if 0.1 <= share <= 0.8:
        hi_ink = thick
        warnings.append(THICK_WARNING)
    size = (image.shape[1], image.shape[0])
    ink = cv2.resize(hi_ink.astype(np.float32), size, interpolation=cv2.INTER_AREA) > 0.3
    skeleton = _thin(ink)
    segments = [
        Segment([to_drawing(float(x), float(y)) for x, y in chain], "RASTER", "pdf", "CONTINUOUS")
        for chain in _trace(skeleton)
    ]
    texts = ocr_image(image, to_drawing, ppm, vertical=True) if ocr else []
    if texts:
        warnings.append("Napisy odczytane przez OCR")
    return PdfContent(segments, texts, "raster", "ocr" if texts else "none", warnings)


def _zs_luts() -> tuple[np.ndarray, np.ndarray]:
    """Tablice dla ścieniania Zhang–Suen; bity: P2(N)=1, P3(NE)=2, … P9(NW)=128."""
    lut1 = np.zeros(256, dtype=bool)
    lut2 = np.zeros(256, dtype=bool)
    for code in range(256):
        p = [(code >> k) & 1 for k in range(8)]  # P2..P9
        b = sum(p)
        a = sum(p[k] == 0 and p[(k + 1) % 8] == 1 for k in range(8))
        p2, _, p4, _, p6, _, p8, _ = p
        if 2 <= b <= 6 and a == 1:
            lut1[code] = p2 * p4 * p6 == 0 and p4 * p6 * p8 == 0
            lut2[code] = p2 * p4 * p8 == 0 and p2 * p6 * p8 == 0
    return lut1, lut2


_LUTS = _zs_luts()
_KERNEL = np.array([[128, 1, 2], [64, 0, 4], [32, 16, 8]], dtype=np.float32)


def _thin(ink: np.ndarray) -> np.ndarray:
    import cv2

    img = ink.astype(np.uint8)
    for _ in range(100):
        changed = False
        for lut in _LUTS:
            code = cv2.filter2D(img.astype(np.float32), -1, _KERNEL, borderType=cv2.BORDER_CONSTANT)
            remove = (img == 1) & lut[code.astype(np.uint8)]
            if remove.any():
                img[remove] = 0
                changed = True
        if not changed:
            break
    return img.astype(bool)


def _trace(skel: np.ndarray, epsilon_px: float = 0.7) -> list[np.ndarray]:
    """Szkielet -> polilinie między węzłami (końce, rozgałęzienia) i zamknięte pętle."""
    import cv2

    ys, xs = np.nonzero(skel)
    n = len(ys)
    if n == 0:
        return []
    h, w = skel.shape
    index = -np.ones(skel.shape, dtype=np.int64)
    index[ys, xs] = np.arange(n)
    padded = np.pad(skel, 1)
    src, dst = [], []
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            yy, xx = ys + dy, xs + dx
            ok = (yy >= 0) & (yy < h) & (xx >= 0) & (xx < w)
            j = np.full(n, -1)
            j[ok] = index[yy[ok], xx[ok]]
            m = j >= 0
            if dy and dx:
                # sąsiedztwo m: przekątna tylko, gdy nie ma drogi przez piksel z boku (schodki)
                m &= ~(padded[ys + dy + 1, xs + 1] | padded[ys + 1, xs + dx + 1])
            src.append(np.flatnonzero(m))
            dst.append(j[m])
    src_a, dst_a = np.concatenate(src), np.concatenate(dst)
    order = np.argsort(src_a, kind="stable")
    src_a, dst_a = src_a[order], dst_a[order]
    starts = np.searchsorted(src_a, np.arange(n + 1))
    nbrs = [dst_a[starts[i] : starts[i + 1]].tolist() for i in range(n)]
    degree = np.diff(starts)

    seen_edges: set[tuple[int, int]] = set()
    seen_px = np.zeros(n, dtype=bool)
    chains: list[list[int]] = []

    def walk(a: int, b: int) -> list[int]:
        chain = [a, b]
        seen_edges.add((min(a, b), max(a, b)))
        prev, cur = a, b
        while degree[cur] == 2:
            nxt = next((k for k in nbrs[cur] if k != prev), None)
            if nxt is None:
                break
            e = (min(cur, nxt), max(cur, nxt))
            if e in seen_edges:
                break
            seen_edges.add(e)
            chain.append(nxt)
            prev, cur = cur, nxt
        return chain

    for i in np.flatnonzero(degree != 2):
        for j in nbrs[i]:
            if (min(i, j), max(i, j)) not in seen_edges:
                chains.append(walk(int(i), j))
    for c in chains:
        seen_px[c] = True
    for i in np.flatnonzero(~seen_px & (degree == 2)):
        if seen_px[i]:
            continue
        c = walk(int(i), nbrs[i][0])
        seen_px[c] = True
        chains.append(c)

    out = []
    for c in chains:
        if len(c) < 2:
            continue
        pts = np.column_stack((xs[c], ys[c])).astype(np.int32).reshape(-1, 1, 2)
        closed = c[0] == c[-1]
        approx = cv2.approxPolyDP(pts, epsilon_px, closed).reshape(-1, 2).astype(float)
        if closed and len(approx) > 2:
            approx = np.vstack([approx, approx[:1]])
        if len(approx) >= 2:
            out.append(approx)
    return out
