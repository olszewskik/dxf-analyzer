"""Rozpoznawanie rzutów rozwinięcia (blank / Abwicklung / Zuschnitt / Cutting).

Wynikiem analizy ma być obrys gotowego elementu, więc rozwinięcia blachy są
wyłączane z wyboru rzutu głównego i raportowane osobno. Rozwinięcie poznajemy
po opisie leżącym przy rzucie: tytule („Abwicklung / Blank”, „Cutting”,
„Rozwinięcie”) albo notatce gięcia („R=120 Beta=142° …”, „Biegelinie”).
"""

from __future__ import annotations

import re

from ezdxf.document import Drawing

from .models import View
from .ocr import OcrText
from .scale import _iter_entities, nearest_view

BLANK_RE = re.compile(
    r"abwicklung|zuschnitt|\bblank\b|\bcutting\b|rozwini[eę]cie|rozkr[oó]j|developed|"
    r"flat\s*pattern|unfold|biegelinie|bend\s*line|linia\s*gi[eę]cia|\bbeta\s*=",
    re.I,
)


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
