"""Wyznaczanie skali rzutów.

Rysunki od klientów bywają rysowane w skali (np. 1:2, 2:1 dla szczegółów), albo
cały rysunek jest wstawiony jako przeskalowany blok, więc długość geometryczna
w DXF ≠ wymiar rzeczywisty. Współczynnik ``factor = wymiar rzeczywisty / długość
w DXF`` ustalamy osobno dla każdego rzutu, kolejno z:

1. encji DIMENSION leżących na rzucie – wartość pokazana na wymiarze (tekst
   nadpisany lub pomiar × DIMLFAC, z uwzględnieniem skali bloku) vs długość w DXF,
2. opisu rzutu z podaną skalą („A-A 1:1”, „(1 : 5)”) leżącego tuż przy rzucie,
3. dominującego współczynnika z wymiarów całego rysunku,
4. wartości wymiarów odczytanych przez OCR (rysunki z napisami rozbitymi na linie) –
   liczba przy rzucie równa jego szerokości/wysokości × skala normowa,
5. napisu skali w tabelce („SKALA 1:2”, „SCALE 2:1”, „1:5”),
6. domyślnie 1:1 (z ostrzeżeniem).

Napisy skali z OCR bywają niejednoznaczne (kropka i dwukropek giną: „1:2.5” -> „1:25”, „125”),
więc dostają kilka wariantów, spośród których wybierany jest ten potwierdzony wymiarami z OCR.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

from ezdxf.document import Drawing
from ezdxf.entities import DXFGraphic

from .models import BBox, View
from .ocr import OcrText

# standardowe skale rysunkowe (PN-EN ISO 5455) jako factor = rzeczywisty / rysunek
_BASE = [1, 1.5, 2, 2.5, 3, 4, 5, 10, 15, 20, 25, 50, 75, 100, 200, 250, 500, 1000]
STANDARD_FACTORS = sorted({float(f) for f in _BASE} | {1.0 / f for f in _BASE})

LINEAR_DIMTYPES = {0, 1, 3, 4}  # liniowy, wyrównany, średnica, promień
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_MTEXT_CODES = re.compile(r"\\[A-Za-z][^;\\]*;|[{}]|\\P")
_SCALE_KEYWORD_RE = re.compile(
    r"(?:SKALA|SCALE|MASSSTAB|MAßSTAB|M)\s*[:=.]?\s*(\d+(?:[.,]\d+)?)\s*:\s*(\d+(?:[.,]\d+)?)", re.I
)
# „1:2”, „(1 : 5)”, „A-A\n1:1” – sama skala w osobnej linii tekstu
_SCALE_LINE_RE = re.compile(r"^\s*\(?\s*(\d+(?:[.,]\d+)?)\s*:\s*(\d+(?:[.,]\d+)?)\s*\)?\s*$", re.M)


@dataclass
class DimSample:
    factor: float
    points: list[tuple[float, float]]
    handle: str | None
    value: float = 0.0  # wartość pokazana na wymiarze


@dataclass
class ScaleText:
    factor: float
    position: tuple[float, float]
    keyword: bool
    alternatives: tuple[float, ...] = ()  # warianty odczytu OCR (factor jest pierwszym)


def snap_factor(value: float, rel_tol: float = 0.01) -> float | None:
    """Dopasowuje współczynnik do najbliższej skali standardowej."""
    if value <= 0:
        return None
    best = min(STANDARD_FACTORS, key=lambda f: abs(f - value) / f)
    return best if abs(best - value) / best <= rel_tol else None


def exact_factor(value: float) -> float | None:
    """Współczynnik wyliczony dokładnie (np. skala bloku) – skala normowa, jeśli bardzo blisko."""
    if value <= 0:
        return None
    return snap_factor(value, rel_tol=0.002) or round(value, 6)


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _iter_entities(entities, depth: int = 0, scale: float = 1.0) -> Iterator[tuple[DXFGraphic, float]]:
    """Encje modelu z rozwiniętymi blokami; ``scale`` – łączna skala wstawień bloków."""
    for e in entities:
        if e.dxftype() == "INSERT" and depth < 8:
            # encje wirtualne zagnieżdżonego wstawienia mają już łączną skalę (ezdxf ją przenosi),
            # więc nie mnożymy przez skalę bloku nadrzędnego
            s = abs(e.dxf.get("xscale", 1.0) or 1.0)
            for a in e.attribs:
                yield a, scale
            try:
                yield from _iter_entities(e.virtual_entities(), depth + 1, s)
            except Exception:  # noqa: BLE001
                continue
        else:
            yield e, scale


def collect_dimension_samples(doc: Drawing) -> list[DimSample]:
    samples: list[DimSample] = []
    for dim, block_scale in _iter_entities(doc.modelspace()):
        if dim.dxftype() != "DIMENSION" or dim.dimtype not in LINEAR_DIMTYPES:
            continue
        try:
            geometric = float(dim.get_measurement())
        except Exception:  # noqa: BLE001
            geometric = float(dim.dxf.get("actual_measurement", 0.0) or 0.0) * block_scale
        if geometric <= 1e-9:
            continue
        factor = _displayed_factor(dim, geometric, block_scale)
        if factor is None:
            continue
        pts = [
            (p.x, p.y)
            for name in ("defpoint2", "defpoint3", "defpoint4")
            if (p := dim.dxf.get(name)) is not None
        ]
        if not pts and (p := dim.dxf.get("defpoint")) is not None:
            pts = [(p.x, p.y)]
        samples.append(
            DimSample(factor=factor, points=pts, handle=dim.dxf.get("handle"), value=geometric * factor)
        )
    return samples


def _displayed_factor(dim, geometric: float, block_scale: float) -> float | None:
    text = (dim.dxf.get("text", "") or "").strip()
    try:
        dimlfac = float(dim.override().get("dimlfac", 1.0) or 1.0)
    except Exception:  # noqa: BLE001
        dimlfac = 1.0
    if text in ("", "<>") or "<>" in text:
        # wymiar w bloku pokazuje długość w jednostkach bloku (przed skalowaniem wstawienia)
        return exact_factor(abs(dimlfac) / block_scale)
    clean = _MTEXT_CODES.sub(" ", text)
    # wybieramy liczbę dającą współczynnik najbliższy skali standardowej
    for value in sorted((_num(n) for n in _NUM_RE.findall(clean)), reverse=True):
        if (f := snap_factor(value / geometric)) is not None:
            return f
    return None


def find_scale_texts(doc: Drawing) -> list[ScaleText]:
    """Napisy skali w tekstach i atrybutach (tabelka, opisy rzutów)."""
    out: list[ScaleText] = []
    for e, _ in _iter_entities(doc.modelspace()):
        if e.dxftype() in ("TEXT", "ATTRIB", "ATTDEF"):
            text = e.dxf.get("text", "")
        elif e.dxftype() == "MTEXT":
            text = e.plain_text()
        else:
            continue
        ins = e.dxf.get("insert")
        pos = (ins.x, ins.y) if ins is not None else (0.0, 0.0)
        for m in _SCALE_KEYWORD_RE.finditer(text):
            if f := snap_factor(_num(m.group(2)) / _num(m.group(1))):
                out.append(ScaleText(f, pos, keyword=True))
        for m in _SCALE_LINE_RE.finditer(text):
            if f := snap_factor(_num(m.group(2)) / _num(m.group(1))):
                out.append(ScaleText(f, pos, keyword=False))
    return out


_OCR_KEYWORD_RE = re.compile(r"^(?:SKALA|SCALE|MASSSTAB|MAßSTAB|MASSTAB|M)\s*[:=.]?\s*(.*)$", re.I)
_OCR_RATIO_RE = re.compile(r"^\(?\s*\d[\d.,:\s]*\d\s*\)?$")
_OCR_NUMBER_RE = re.compile(r"^\d+(?:[.,]\d+)?[.,]?$")  # OCR dokleja czasem kropkę na końcu


def ratio_variants(text: str) -> tuple[float, ...]:
    """Możliwe skale dla odczytu OCR, np. „1:25” -> (25, 2.5), „125” -> (25, 2.5)."""
    text = text.strip().strip("()").replace(" ", "")
    out: list[float] = []
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?):(\d+(?:[.,]\d+)?)", text)
    if m and (f := snap_factor(_num(m.group(2)) / _num(m.group(1)))):
        out.append(f)
    digits = re.sub(r"\D", "", text)

    def with_dots(d: str) -> list[float]:
        return [float(d)] + [
            float(f"{d[:k]}.{d[k:]}") for k in range(1, len(d)) if d[0] != "0" and int(d[k:])
        ]

    for i in range(1, len(digits)):
        a_s, b_s = digits[:i], digits[i:]
        for a in with_dots(a_s):
            for b in with_dots(b_s):
                if a > 0 and (f := snap_factor(b / a, rel_tol=1e-6)) and f not in out:
                    out.append(f)
    return tuple(out)


def ocr_scale_texts(texts: list[OcrText]) -> list[ScaleText]:
    """Napisy skali z OCR: „Scale 1:2.5” w jednej ramce albo „Scale” i wartość obok w wierszu."""
    out: list[ScaleText] = []
    used: set[int] = set()
    for t in texts:
        m = _OCR_KEYWORD_RE.match(t.text)
        if not m:
            continue
        value, pos = m.group(1), t.position
        if not value:
            # wartość w osobnej ramce na prawo, w tym samym wierszu
            right = [
                u
                for u in texts
                if u is not t
                and abs(u.position[1] - t.position[1]) < t.height * 0.7
                and 0 < u.position[0] - t.position[0] < t.height * 15
                and _OCR_RATIO_RE.match(u.text)
            ]
            if not right:
                continue
            u = min(right, key=lambda u: u.position[0])
            value, pos = u.text, u.position
            used.add(id(u))
        if alts := ratio_variants(value):
            alts = alts if t.confidence < 1.0 else alts[:1]  # tekst z PDF jest dokładny
            out.append(ScaleText(alts[0], pos, keyword=True, alternatives=alts))
    # same skale („1:5” pod tytułem rzutu)
    for t in texts:
        if id(t) in used or ":" not in t.text or not _OCR_RATIO_RE.match(t.text):
            continue
        if alts := ratio_variants(t.text):
            alts = alts if t.confidence < 1.0 else alts[:1]
            out.append(ScaleText(alts[0], t.position, keyword=False, alternatives=alts))
    return out


def numeric_values(doc: Drawing | None, texts: list[OcrText]) -> list[float]:
    """Wartości liczbowe pokazane na rysunku: wymiary DIMENSION, napisy liczbowe (DXF, PDF, OCR)."""
    values = [round(s.value, 3) for s in collect_dimension_samples(doc)] if doc is not None else []
    raw = [t.text for t in texts]
    if doc is not None:
        for e, _ in _iter_entities(doc.modelspace()):
            if e.dxftype() in ("TEXT", "ATTRIB"):
                raw.append(e.dxf.get("text", ""))
            elif e.dxftype() == "MTEXT":
                raw.append(e.plain_text())
    for text in raw:
        clean = _MTEXT_CODES.sub(" ", text)
        for m in re.finditer(r"(?<![\d.,])(\d+(?:[.,]\d+)?)(?![\d.,]*\d)", clean):
            v = _num(m.group(1))
            if v >= 10:
                values.append(v)
    return values


def count_number_texts(views: list[View], texts: list[OcrText]) -> dict[int, int]:
    """Liczba napisów liczbowych (wartości wymiarów) przy każdym rzucie."""
    out = {v.id: 0 for v in views}
    for t in texts:
        if _OCR_NUMBER_RE.match(t.text) and (v := nearest_view(views, t.position, max_ratio=0.3)):
            out[v.id] += 1
    return out


def ocr_dimension_factors(
    views: list[View], texts: list[OcrText], rel_tol: float = 0.003
) -> dict[int, list[float]]:
    """Skale wynikające z liczb przy rzucie równych jego szerokości lub wysokości (× skala normowa)."""
    hits: dict[int, set[tuple[float, float]]] = {v.id: set() for v in views}
    for t in texts:
        if not _OCR_NUMBER_RE.match(t.text):
            continue
        value = _num(t.text.rstrip(".,"))
        if value < 10:  # pojedyncze cyfry to często rozsypane napisy pionowe
            continue
        v = nearest_view(views, t.position, max_ratio=0.3)
        if v is None:
            continue
        for length in (v.bbox.width, v.bbox.height):
            if length > 1e-9 and (f := snap_factor(value / length, rel_tol=rel_tol)):
                hits[v.id].add((value, f))
                break
    # każda wartość liczy się raz (ten sam wymiar bywa powtórzony w tabelce)
    return {k: [f for _, f in sorted(h)] for k, h in hits.items()}


def _title_scale(texts: list[ScaleText]) -> tuple[float | None, list[str]]:
    hits = [t.factor for t in texts if t.keyword] or [t.factor for t in texts]
    if not hits:
        return None, []
    counts = Counter(hits)
    warnings = []
    if len(counts) > 1:
        found = ", ".join(fmt_scale(f) for f in counts)
        warnings.append(f"Na rysunku kilka różnych skal ({found}) – użyto najczęstszej")
    return counts.most_common(1)[0][0], warnings


def view_distance(view: View, pos: tuple[float, float]) -> float:
    """Odległość punktu od obwiedni rzutu (0 wewnątrz)."""
    bb: BBox = view.bbox
    x, y = pos
    dx = max(bb.min_x - x, 0.0, x - bb.max_x)
    dy = max(bb.min_y - y, 0.0, y - bb.max_y)
    return (dx * dx + dy * dy) ** 0.5


def nearest_view(views: list[View], pos: tuple[float, float], max_ratio: float = 0.15) -> View | None:
    """Najbliższy rzut, o ile punkt leży w nim lub nie dalej niż ``max_ratio`` jego rozmiaru."""
    best, best_d = None, float("inf")
    for v in views:
        d = view_distance(v, pos)
        if d <= max(v.bbox.width, v.bbox.height) * max_ratio and d < best_d:
            best, best_d = v, d
    return best


def _assign_labels(views: list[View], texts: list[ScaleText]) -> dict[int, ScaleText]:
    """Przypisuje opis skali do najbliższego rzutu (opis leży w rzucie albo tuż obok)."""
    out: dict[int, tuple[float, ScaleText]] = {}
    for t in texts:
        v = nearest_view(views, t.position)
        if v is None:
            continue
        d = view_distance(v, t.position)
        if d < out.get(v.id, (float("inf"), None))[0]:
            out[v.id] = (d, t)
    return {k: t for k, (_, t) in out.items()}


def assign_scales(
    doc: Drawing | None,
    views: list[View],
    ocr: list[OcrText] | None = None,
    evidence_tol: float = 0.003,
) -> list[str]:
    """Ustawia ``view.scale`` i ``view.scale_source`` dla rzutów elementu."""
    warnings: list[str] = []
    part_views = [v for v in views if v.role == "view"]
    samples = collect_dimension_samples(doc) if doc is not None else []
    ocr = ocr or []
    ocr_factors = ocr_dimension_factors(part_views, ocr, evidence_tol)
    ocr_evidence = Counter(f for fs in ocr_factors.values() for f in fs)

    per_view: dict[int, list[float]] = {v.id: [] for v in part_views}
    for s in samples:
        best, best_hits = None, 0
        for v in part_views:
            bb = v.bbox
            margin = max(bb.width, bb.height) * 0.02
            hits = sum(
                bb.min_x - margin <= x <= bb.max_x + margin and bb.min_y - margin <= y <= bb.max_y + margin
                for x, y in s.points
            )
            if hits > best_hits:
                best, best_hits = v, hits
        if best is not None:
            per_view[best.id].append(s.factor)

    all_factors = Counter(f for fs in per_view.values() for f in fs)
    drawing_factor = all_factors.most_common(1)[0][0] if all_factors else None
    texts = (find_scale_texts(doc) if doc is not None else []) + ocr_scale_texts(ocr)
    for t in texts:
        if len(t.alternatives) > 1:
            # niejednoznaczny odczyt OCR – wariant potwierdzony wymiarami (przy remisie: dosłowny)
            t.factor = max(t.alternatives, key=lambda f: ocr_evidence[f])
    assigned = _assign_labels(part_views, texts)
    labels = {v.id: assigned.get(v.id) for v in part_views}

    # Kalibracja opisów: geometria nie zawsze jest w skali arkusza (np. eksport z modelu).
    # Jeśli rzut ma i wymiary, i opis skali, przeliczamy opisy pozostałych rzutów tą samą proporcją.
    ratios = [
        Counter(per_view[v.id]).most_common(1)[0][0] / labels[v.id].factor
        for v in part_views
        if per_view[v.id] and labels[v.id]
    ]
    title_factor, title_warnings = _title_scale(texts)
    if not ratios and drawing_factor and title_factor:
        ratios = [drawing_factor / title_factor]
    label_ratio = statistics.median(ratios) if ratios else 1.0

    # bez encji DIMENSION (PDF, wymiary rozbite) rzut zwymiarowany poznajemy po liczbach przy nim
    number_counts = count_number_texts(part_views, ocr) if not samples else {}
    for v in part_views:
        v.dimension_count = len(per_view[v.id]) or number_counts.get(v.id, 0)
        factors = Counter(per_view[v.id])
        if factors:
            v.scale = factors.most_common(1)[0][0]
            v.scale_source = "dimensions"
            if len(factors) > 1:
                found = ", ".join(fmt_scale(f) for f in factors)
                chosen = fmt_scale(v.scale)
                warnings.append(f"Rzut #{v.id}: niespójne skale z wymiarów ({found}) – przyjęto {chosen}")
        elif labels[v.id]:
            v.scale = exact_factor(labels[v.id].factor * label_ratio) or 1.0
            v.scale_source = "view_label"
        elif drawing_factor:
            v.scale, v.scale_source = drawing_factor, "drawing_dimensions"
        elif (own := Counter(ocr_factors[v.id])) and own.most_common(1)[0][1] >= 2:
            v.scale, v.scale_source = own.most_common(1)[0][0], "dimension_texts"
        elif (
            title_factor
            and ocr_evidence
            and ocr_evidence[title_factor] == 0
            and (ocr_evidence.most_common(1)[0][1] >= 2)
        ):
            # tabelka przeczy wymiarom odczytanym na rzutach – wierzymy wymiarom
            v.scale, v.scale_source = ocr_evidence.most_common(1)[0][0], "dimension_texts"
        elif title_factor:
            v.scale, v.scale_source = title_factor, "title_block"
        else:
            v.scale, v.scale_source = 1.0, "default"

    if any(v.scale_source == "title_block" for v in part_views):
        warnings.extend(title_warnings)
        warnings.append("Skala odczytana z tabelki – zweryfikuj")
    if part_views and all(v.scale_source == "default" for v in part_views):
        warnings.append("Nie ustalono skali (brak wymiarów i napisu skali) – przyjęto 1:1")
    if doc is None:
        warnings.extend(_fit_unconfirmed_views(part_views, ocr, evidence_tol, numeric_values(None, ocr)))
    elif any(snap_factor(v.scale, 0.002) is None for v in part_views):
        warnings.append("Nietypowa skala (np. przeskalowany blok) – zweryfikuj wymiary")
    return warnings


def _near_numbers(view: View, texts: list[OcrText]) -> list[float]:
    out = []
    for t in texts:
        if _OCR_NUMBER_RE.match(t.text) and (v := _num(t.text.rstrip(".,"))) >= 10:
            bb = view.bbox
            if view_distance(view, t.position) <= max(bb.width, bb.height) * 0.3:
                out.append(v)
    return out


def _fit_unconfirmed_views(
    views: list[View], texts: list[OcrText], tol: float, all_numbers: list[float]
) -> list[str]:
    """PDF wydrukowany „dopasuj do strony”: skala nie jest normowa (bywa różna w X i Y).

    Gdy ani szerokość, ani wysokość rzutu w ustalonej skali nie zgadza się z żadnym wymiarem przy
    rzucie, szukamy pary liczb przy rzucie, których stosunek do szerokości i wysokości jest zgodny
    (do 4%) – to wymiary gabarytowe; skala rzutu wynika z nich osobno dla X i Y. Druga liczba może
    też stać gdzie indziej (np. tabelka „ym=370mm”), ale wtedy skala musi się zgadzać do 0,5%.
    """
    warnings: list[str] = []

    def hit(value: float, numbers: list[float]) -> bool:
        return any(abs(n - value) <= max(0.15, value * max(tol, 0.003)) for n in numbers)

    near_by_view = {v.id: _near_numbers(v, texts) for v in views}
    # opis skali przypisany do złego rzutu (np. „2:1” szczegółu obok): skala potwierdzona na innym
    # rzucie, przy której wymiary tego rzutu się zgadzają, ma pierwszeństwo
    confirmed = {
        v.scale
        for v in views
        if v.scale_y is None and (hit(v.width, near_by_view[v.id]) or hit(v.height, near_by_view[v.id]))
    }
    for v in views:
        nums = near_by_view[v.id]
        if hit(v.width, nums) or hit(v.height, nums):
            continue
        for f in confirmed:
            if hit(v.bbox.width * f, nums) or hit(v.bbox.height * f, nums):
                v.scale, v.scale_source = f, "dimension_texts"
                break
    # któryś rzut ma wymiar zgodny ze skalą normową – skala arkusza jest dobra, nic nie dopasowujemy
    if any(hit(v.width, near_by_view[v.id]) or hit(v.height, near_by_view[v.id]) for v in views):
        return warnings
    for v in views:
        numbers = near_by_view[v.id]
        if not numbers or v.bbox.width <= 0 or v.bbox.height <= 0:
            continue
        best = None
        near, far = set(numbers), set(all_numbers) - set(numbers)
        pairs = (
            [(a, b, 0.04) for a in near for b in near]
            + [(a, b, 0.005) for a in near for b in far]
            + [(b, a, 0.005) for a in near for b in far]
        )
        for nx, ny, limit in pairs:
            if nx == ny:  # dwie różne wartości – jedna liczba to za mało
                continue
            fx, fy = nx / v.bbox.width, ny / v.bbox.height
            diff = abs(fx - fy) / max(fx, fy)
            if diff <= limit and (best is None or diff < best[0]):
                best = (diff, fx, fy)
        if best is None:
            continue
        _, fx, fy = best
        v.scale, v.scale_y, v.scale_source = fx, fy, "dimension_texts"
        warnings.append(
            f"Rzut #{v.id}: skala niezgodna z opisem – wymiary przyjęte z wartości przy rzucie "
            "(rysunek przeskalowany przy wydruku?)"
        )
    return warnings


def fmt_scale(factor: float) -> str:
    """factor 2 -> '1:2', 0.5 -> '2:1', nietypowe -> '1:1.4286'."""
    if factor >= 1:
        return f"1:{round(factor, 4):g}"
    return f"{round(1 / factor, 4):g}:1"
