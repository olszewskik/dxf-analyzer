"""Rozpoznawanie rzutów rozwinięcia (blank / Abwicklung / Zuschnitt / Cutting).

Wynikiem analizy ma być obrys gotowego elementu, więc rozwinięcia blachy są
wyłączane z wyboru rzutu głównego i raportowane osobno. Rozwinięcie poznajemy
po opisie leżącym przy rzucie: tytule („Abwicklung / Blank”, „Cutting”,
„Rozwinięcie”) albo notatce gięcia („R=120 Beta=142° …”, „Biegelinie”).

Dla elementu giętego najpierw szukamy bloku ``Zusch`` (Liebherr / SCO: rozwinięcie wstawione jako
osobny blok, rysowane w nim w skali 1:1). Jeśli istnieje, to on jest rozwinięciem. Element jest gięty,
gdy blok zawiera notatkę gięcia albo rozwinięcie rozpoznano po opisach; w rysunkach płaskich blok
``Zusch`` też bywa (bez notatki) – wtedy to zwykły rzut elementu.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable

from ezdxf import bbox as ezbbox
from ezdxf.document import Drawing
from ezdxf.entities import DXFGraphic, Insert

from .extract import GEOMETRY_TYPES, ExtractOptions, _entity_to_segments, _iter_geometry
from .models import BBox, Segment, View
from .ocr import OcrText
from .scale import _iter_entities, nearest_view

BLANK_RE = re.compile(
    r"abwicklung|zuschnitt|\bblank\b|\bcutting\b|rozwini[eę]cie|rozkr[oó]j|developed|"
    r"flat\s*pattern|unfold|biegelinie|bend\s*line|linia\s*gi[eę]cia|\bbeta\s*=",
    re.I,
)
BLANK_BLOCK_NAMES = {"zusch"}


def blank_texts(doc: Drawing) -> list[tuple[str, tuple[float, float]]]:
    out = []
    for e, _ in _iter_entities(doc.modelspace()):
        t = e.dxftype()
        if t in ("TEXT", "ATTRIB"):
            text = e.dxf.get("text", "")
        elif t == "MTEXT":
            text = e.plain_text()
        else:
            continue
        ins = e.dxf.get("insert")
        if ins is not None and BLANK_RE.search(text):
            out.append((text, (ins.x, ins.y)))
    return out


def mark_blank_views(doc: Drawing | None, views: list[View], ocr: list[OcrText] | None = None) -> None:
    part_views = [v for v in views if v.role == "view"]
    texts = (blank_texts(doc) if doc is not None else []) + [
        (t.text, t.position) for t in ocr or [] if BLANK_RE.search(t.text)
    ]
    for _text, pos in texts:
        v = nearest_view(part_views, pos, max_ratio=0.25) or _view_below_title(part_views, pos)
        if v is not None:
            v.kind = "blank"


def _view_below_title(views: list[View], pos: tuple[float, float]) -> View | None:
    """Tytuł rzutu nad nim lub pod nim, oddzielony np. wymiarami rzędnymi – do 60% rozmiaru rzutu."""
    x, y = pos
    best, best_d = None, float("inf")
    for v in views:
        bb = v.bbox
        if not bb.min_x <= x <= bb.max_x:
            continue
        d = max(bb.min_y - y, y - bb.max_y, 0.0)
        if d <= max(bb.width, bb.height) * 0.6 and d < best_d:
            best, best_d = v, d
    return best


def _find_block_insert(entities: Iterable[DXFGraphic], depth: int = 0) -> Insert | None:
    """Wstawienie bloku rozwinięcia (także zagnieżdżone) we współrzędnych modelu."""
    for e in entities:
        if e.dxftype() != "INSERT":
            continue
        if e.dxf.name.lower() in BLANK_BLOCK_NAMES:
            return e
        if depth < 8:
            try:
                found = _find_block_insert(e.virtual_entities(), depth + 1)
            except Exception:  # noqa: BLE001 - uszkodzone bloki pomijamy
                continue
            if found is not None:
                return found
    return None


def add_blank_block_view(
    doc: Drawing,
    segments: list[Segment],
    views: list[View],
    options: ExtractOptions | None = None,
) -> View | None:
    """Rzut rozwinięcia z bloku ``Zusch`` (tylko element gięty): dodaje go do ``views``.

    Wywoływane po :func:`mark_blank_views`; segmenty bloku są dopisywane do ``segments``.

    Pozostałe rzuty stają się rzutami gotowego elementu; fragmenty bloku rozpoznane wcześniej jako
    osobne grupy są pomijane. Skala = wymiar w bloku (1:1) / wymiar we współrzędnych modelu.
    """
    ins = _find_block_insert(doc.modelspace())
    if ins is None:
        return None
    options = options or ExtractOptions()
    block = doc.blocks.get(ins.dxf.name)
    bent = any(v.role == "view" and v.kind == "blank" for v in views) or any(
        BLANK_RE.search(e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.get("text", ""))
        for e in block
        if e.dxftype() in ("TEXT", "MTEXT")
    )
    if not bent:
        return None
    new = [
        s
        for e in _iter_geometry(ins.virtual_entities(), options, 1)
        for s in _entity_to_segments(doc, e, options)
    ]
    local = ezbbox.extents(e for e in block if e.dxftype() in GEOMETRY_TYPES)
    if not new or not local.has_data:
        return None
    xs = [x for s in new for x, _ in s.points]
    ys = [y for s in new for _, y in s.points]
    bb = BBox(min(xs), min(ys), max(xs), max(ys))
    world_diag = math.hypot(bb.width, bb.height)
    if world_diag <= 0:
        return None
    for v in views:
        if v.role == "view":
            v.kind = "part"
            if bb.contains(v.bbox, tol=world_diag * 0.01):
                v.role = "annotation"
    start = len(segments)
    segments.extend(new)
    view = View(
        id=max((v.id for v in views), default=-1) + 1,
        bbox=bb,
        segment_ids=list(range(start, len(segments))),
        scale=math.hypot(local.size.x, local.size.y) / world_diag,
        scale_source="blank_block",
        dimension_count=len(block.query("DIMENSION")),
        kind="blank",
    )
    views.append(view)
    return view
