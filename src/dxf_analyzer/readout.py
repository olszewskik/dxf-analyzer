"""Wymiar gabarytowy odczytany z napisów na rysunku (PDF) – bez przeliczania.

Wynik dla PDF to **wyłącznie liczby napisane na rysunku** (tekst PDF albo OCR). Geometria służy
tylko do wskazania, który napis jest wymiarem gabarytowym rzutu:

* kandydaci – liczby leżące w rzucie lub obok niego (do 35% jego rozmiaru),
* para (X, Y) – stosunek liczby do szerokości rzutu na arkuszu jest taki sam jak stosunek liczby do
  wysokości (do 3%: wydruk bywa przeskalowany niejednolicie) – to wymiary gabarytowe,
* przy kilku parach wygrywa para zgodna ze skalą z opisu rzutu / tabelki, a dalej największa
  (wymiar gabarytowy jest największym wymiarem rzutu),
* bez pary – pojedyncza liczba zgodna ze skalą z opisu (bez opisu: 1:1); inaczej oś zostaje pusta.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import View
from .ocr import NUMBER_RE, OcrText
from .scale import view_distance

NEAR_RATIO = 0.35
RATIO_TOL = 0.03


@dataclass
class Readout:
    x: OcrText | None = None
    y: OcrText | None = None
    method: str = "none"  # pair | pair_scale | scale | none


def _value(t: OcrText) -> float:
    return float(t.text.rstrip(".,").replace(",", "."))


def _candidates(view: View, texts: list[OcrText]) -> tuple[list[OcrText], dict[float, int]]:
    """Liczby przy rzucie (jedna na wartość) i ile razy każda wartość jest napisana."""
    bb = view.bbox
    limit = max(bb.width, bb.height) * NEAR_RATIO
    best: dict[float, OcrText] = {}
    count: dict[float, int] = {}
    for t in texts:
        if not NUMBER_RE.match(t.text) or _value(t) < 1:
            continue
        if len(t.text.rstrip(".,")) == 1:  # pojedyncza cyfra: oznaczenia pól arkusza, pozycje
            continue
        if view_distance(view, t.position) > limit:
            continue
        v = _value(t)
        count[v] = count.get(v, 0) + 1
        if v not in best or t.confidence > best[v].confidence:
            best[v] = t
    return list(best.values()), count


def read_view(view: View, texts: list[OcrText], scale_known: bool) -> Readout:
    w, h = view.bbox.width, view.bbox.height
    if w <= 0 or h <= 0:
        return Readout()
    nums, count = _candidates(view, texts)
    square = abs(w - h) / max(w, h) <= 0.02

    def matches_scale(ratio: float) -> bool:
        return scale_known and abs(ratio - view.scale) / view.scale <= RATIO_TOL

    pairs = []
    for tx in nums:
        rx = _value(tx) / w
        for ty in nums:
            # ta sama wartość na obu osiach tylko dla rzutu kwadratowego z wymiarem napisanym dwukrotnie
            if tx is ty and not (square and count[_value(tx)] >= 2):
                continue
            ry = _value(ty) / h
            if abs(rx - ry) / max(rx, ry) <= RATIO_TOL:
                pairs.append((matches_scale(rx) and matches_scale(ry), _value(tx) * _value(ty), tx, ty))
    if pairs:
        on_scale, _, tx, ty = max(pairs, key=lambda p: (p[0], p[1]))
        return Readout(tx, ty, "pair_scale" if on_scale else "pair")

    xs = [t for t in nums if matches_scale(_value(t) / w)]
    ys = [t for t in nums if matches_scale(_value(t) / h)]
    rx = max(xs, key=_value, default=None)
    ry = max(ys, key=_value, default=None)
    if rx is ry and rx is not None and not square:
        # jedna liczba nie może być i szerokością, i wysokością – zostaje bliższa proporcji
        if abs(_value(rx) / w - view.scale) <= abs(_value(rx) / h - view.scale):
            ry = None
        else:
            rx = None
    return Readout(rx, ry, "scale" if rx or ry else "none")


def read_sizes(views: list[View], texts: list[OcrText]) -> None:
    """Ustawia ``read_x``/``read_y`` (wartości z napisów) rzutom elementu."""
    for v in views:
        if v.role != "view":
            continue
        # skala nieznana = 1:1 – liczba równa długości na arkuszu też jest dopasowaniem
        r = read_view(v, texts, scale_known=True)
        v.read_x = _value(r.x) if r.x else None
        v.read_y = _value(r.y) if r.y else None
        v.read_method = r.method
        v.read_confidence = min((t.confidence for t in (r.x, r.y) if t), default=None)
