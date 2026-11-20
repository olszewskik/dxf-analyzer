"""Ocena pewności wyniku (0–1).

To heurystyka, nie skalibrowane prawdopodobieństwo: punkt wyjścia zależy od tego, skąd znamy skalę,
a najmocniejszym potwierdzeniem jest wymiar na rysunku równy wynikowi (X i/lub Y). Ostrzeżenia
(rzut przerwany, brak zamkniętego konturu, nietypowa skala…) obniżają ocenę. Dla pary DXF + PDF
zgodność obu odczytów podnosi pewność, rozbieżność – mocno obniża.
"""

from __future__ import annotations

from .models import AnalysisResult
from .ocr import OcrText
from .scale import numeric_values

BASE_BY_SCALE_SOURCE = {
    "blank_block": (0.9, "rozwinięcie z bloku Zusch (rysowane 1:1)"),
    "dimensions": (0.85, "skala z wymiarów DXF"),
    "view_label": (0.8, "skala z opisu rzutu"),
    "drawing_dimensions": (0.75, "skala z wymiarów innych rzutów"),
    "dimension_texts": (0.75, "skala z wartości wymiarów przy rzucie"),
    "title_block": (0.7, "skala z tabelki"),
    "default": (0.35, "skala nieznana – przyjęto 1:1"),
}

PENALTIES = [
    ("Rzut przerwany", 0.3, "rzut przerwany – długość z rysunku nie jest rzeczywista"),
    ("Nie znaleziono rzutu z zamkniętym konturem", 0.5, "brak zamkniętego konturu"),
    ("niespójne skale", 0.85, "niespójne skale wymiarów"),
    ("Nietypowa skala", 0.9, "nietypowa skala"),
    ("skala niezgodna z opisem", 0.75, "skala niezgodna z opisem – wymiary z wartości przy rzucie"),
    ("Nie wykryto ramki", 0.95, "brak ramki rysunku"),
]

AGREE_TOL = 0.01


def _has_size(r: dict | None) -> bool:
    size = r.get("main_view_size") if r and "error" not in r else None
    return bool(size) and (size["x"] is not None or size["y"] is not None)


def _matches(value: float, numbers: list[float]) -> bool:
    return any(abs(n - value) <= max(0.15, value * 0.003) for n in numbers)


def assess(result: AnalysisResult, doc, texts: list[OcrText]) -> tuple[float, list[str]]:
    main = next((v for v in result.views if v.id == result.main_view_id), None)
    if main is None:
        return 0.0, ["nie znaleziono rzutu"]
    p, why = BASE_BY_SCALE_SOURCE.get(main.scale_source, (0.5, main.scale_source))
    reasons = [why]
    if result.text_source == "ocr" and main.scale_source in ("title_block", "view_label"):
        p *= 0.9
        reasons.append("napis skali odczytany przez OCR")

    numbers = numeric_values(doc, texts)
    hit_x, hit_y = _matches(main.width, numbers), _matches(main.height, numbers)
    if hit_x and hit_y:
        p = 1 - (1 - p) * 0.2
        reasons.append("X i Y potwierdzone wymiarami na rysunku")
    elif hit_x or hit_y:
        p = 1 - (1 - p) * 0.55
        reasons.append(f"{'X' if hit_x else 'Y'} potwierdzony wymiarem na rysunku")
    else:
        p *= 0.8
        reasons.append("wymiary wyniku nie występują na rysunku")

    for needle, factor, why in PENALTIES:
        if any(needle in w for w in result.warnings):
            p *= factor
            reasons.append(why)
    if result.source_format == "pdf-raster":
        p *= 0.95
        reasons.append("PDF rastrowy – geometria z obrazu")
    return min(max(p, 0.0), 0.99), reasons


def assess_read(result: AnalysisResult) -> tuple[float, list[str]]:
    """Pewność wyniku odczytanego z napisów (PDF)."""
    main = next((v for v in result.views if v.id == result.main_view_id), None)
    if main is None:
        return 0.0, ["nie znaleziono rzutu"]
    read = [a for a, v in (("X", main.read_x), ("Y", main.read_y)) if v is not None]
    if not read:
        return 0.0, ["na rysunku nie odczytano wymiarów gabarytowych"]
    if len(read) == 2:
        p, reasons = 0.85, ["X i Y odczytane z rysunku"]
    else:
        p, reasons = 0.3, [f"odczytano tylko {read[0]}"]
    if main.read_method in ("pair", "pair_scale"):
        p = 1 - (1 - p) * 0.6
        reasons.append("proporcje wymiarów zgodne z kształtem rzutu")
    if main.read_method in ("pair_scale", "scale"):
        p = 1 - (1 - p) * 0.6
        reasons.append("zgodne ze skalą z opisu rysunku")
    if result.text_source == "ocr":
        conf = main.read_confidence or 0.0
        p *= 0.9 + 0.1 * conf
        reasons.append(f"napisy odczytane przez OCR (pewność znaków {round(conf * 100)}%)")
    else:
        reasons.append("napisy odczytane z tekstu PDF")
    return min(max(p, 0.0), 0.99), reasons


def compare_pair(dxf: dict | None, pdf: dict | None) -> dict:
    """Zestawienie wyników DXF i PDF tego samego rysunku (słowniki z ``to_dict``)."""
    ok = [r for r in (dxf, pdf) if _has_size(r)]
    out: dict = {"agreement": None, "confidence": None}
    if len(ok) == 1:
        out["confidence"] = ok[0]["confidence"]
        return out
    if len(ok) < 2:
        return out
    a, b = dxf["main_view_size"], pdf["main_view_size"]

    def close(u: float, v: float) -> bool:
        return abs(u - v) <= max(0.5, AGREE_TOL * max(u, v))

    # porównujemy osie obecne w obu wynikach (w PDF oś bez napisu jest pusta)
    common = [k for k in ("x", "y") if a[k] is not None and b[k] is not None]
    if not common:
        out["confidence"] = max(r["confidence"] or 0.0 for r in ok)
        return out
    agree = all(close(a[k], b[k]) for k in common)
    pa, pb = dxf["confidence"] or 0.0, pdf["confidence"] or 0.0
    conf = 1 - (1 - pa) * (1 - pb) if agree else max(pa, pb) * 0.5
    out["agreement"] = agree
    out["confidence"] = round(min(conf, 0.99), 2)
    return out
