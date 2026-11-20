"""Główny punkt wejścia analizy rysunku (DXF lub PDF)."""

from __future__ import annotations

from pathlib import Path

from .blanks import add_blank_block_view, mark_blank_views
from .extract import ExtractOptions, drawing_units, extract_segments, load_document
from .lineweight import keep_thick_lines
from .models import AnalysisResult, Segment, View
from .ocr import OcrText, needs_ocr, ocr_texts
from .pdf import THICK_WARNING, is_pdf, load_pdf
from .readout import read_sizes
from .scale import assign_scales
from .views import GroupingOptions, group_views


def analyze(
    source: str | Path | bytes,
    filename: str | None = None,
    extract_options: ExtractOptions | None = None,
    grouping_options: GroupingOptions | None = None,
    ocr: bool = True,
) -> AnalysisResult:
    """Analiza rysunku; format rozpoznawany po zawartości (PDF) lub rozszerzeniu."""
    name = filename or (str(source) if not isinstance(source, bytes) else "upload")
    if isinstance(source, bytes):
        head = source[:1024]
    else:
        with Path(source).open("rb") as fh:
            head = fh.read(1024)
    if is_pdf(head):
        return _analyze_pdf(source, name, grouping_options, ocr)
    return _analyze_dxf(source, name, extract_options, grouping_options, ocr)


def _analyze_dxf(source, name, extract_options, grouping_options, ocr) -> AnalysisResult:
    doc, warnings = load_document(source)
    all_segments = extract_segments(doc, extract_options)
    segments, thick_only = keep_thick_lines(all_segments)
    if thick_only:
        warnings.append(THICK_WARNING)
    views, view_warnings = group_views(segments, grouping_options)
    warnings.extend(_drop_frame_warning(view_warnings, thick_only))

    # napisy narysowane liniami (np. eksport z CATIA) – odczyt przez OCR
    texts: list[OcrText] = []
    text_source = "dxf"
    if ocr and needs_ocr(doc):
        texts = ocr_texts(all_segments)
        text_source = "ocr" if texts else "none"
        warnings.append(
            "Napisy narysowane liniami – odczytane przez OCR"
            if texts
            else "Napisy narysowane liniami i OCR niedostępny – nie odczytano skali ani opisów"
        )

    warnings.extend(assign_scales(doc, views, texts))
    mark_blank_views(doc, views, texts)
    # element gięty: rozwinięcie z bloku „Zusch” ma pierwszeństwo przed rozpoznaniem po opisach
    if add_blank_block_view(doc, segments, views, extract_options) is not None:
        warnings.append("Rozwinięcie z bloku Zusch")
    units = drawing_units(doc)
    if units in ("unknown", "unitless"):
        warnings.append("Brak jednostek w nagłówku ($INSUNITS) – zakładam mm")
    return _result(name, "dxf", units, segments, views, texts, text_source, warnings, doc)


def _analyze_pdf(source, name, grouping_options, ocr) -> AnalysisResult:
    content = load_pdf(source, ocr=ocr)
    warnings = list(content.warnings)
    segments = content.segments
    if content.kind == "vector":
        segments, thick_only = keep_thick_lines(segments)
        if thick_only:
            warnings.append(THICK_WARNING)
    # współrzędne PDF to mm na arkuszu: łuki z CAD-a bywają aproksymowane z luzem ~0,05 mm,
    # a w rastrze rozdzielczość to ~0,1 mm
    options = grouping_options or GroupingOptions(touch_tolerance=0.1 if content.kind == "vector" else 0.15)
    views, view_warnings = group_views(segments, options)
    thick_only = THICK_WARNING in warnings
    warnings.extend(_drop_frame_warning(view_warnings, thick_only))
    tol = 0.01 if content.kind == "raster" else 0.003
    warnings.extend(assign_scales(None, views, content.texts, evidence_tol=tol))
    mark_blank_views(None, views, content.texts)
    # wynik PDF: wyłącznie wartości napisane na rysunku – geometria wskazuje tylko, który napis
    read_sizes(views, content.texts)
    fmt = "pdf-raster" if content.kind == "raster" else "pdf"
    return _result(
        name, fmt, "mm", segments, views, content.texts, content.text_source, warnings, read_mode=True
    )


def _drop_frame_warning(warnings: list[str], thick_only: bool) -> list[str]:
    """Ramka jest rysowana cienką linią – po odfiltrowaniu cienkich linii jej brak jest normalny."""
    return [w for w in warnings if not (thick_only and w.startswith("Nie wykryto ramki"))]


def _result(
    name: str,
    fmt: str,
    units: str,
    segments: list[Segment],
    views: list[View],
    texts: list[OcrText],
    text_source: str,
    warnings: list[str],
    doc=None,
    read_mode: bool = False,
) -> AnalysisResult:
    from .confidence import assess, assess_read

    # Wynik główny: dla elementów giętych rozwinięcie (wymiar blachy do wycięcia), dla pozostałych
    # rzut elementu – zwymiarowany (widoków poglądowych się nie wymiaruje), o największym polu.
    part_views = [v for v in views if v.role == "view"]
    element_candidates = [v for v in part_views if v.kind == "part"]
    blanks = [v for v in part_views if v.kind == "blank"]

    def axes_read(v: View) -> int:
        # PDF: rzut z odczytanymi wymiarami gabarytowymi ma pierwszeństwo (np. przed widokiem 3D)
        return (v.read_x is not None) + (v.read_y is not None) if read_mode else 0

    # rzut z kilkoma wymiarami wygrywa z niezwymiarowanym widokiem poglądowym; dalej decyduje pole
    element = max(
        element_candidates,
        key=lambda v: (axes_read(v), min(v.dimension_count, 2), v.width * v.height),
        default=None,
    )
    blank = max(blanks, key=lambda v: (axes_read(v), v.width * v.height), default=None)
    main = blank or element
    if blank is not None:
        warnings.append("Element gięty – wynik to wymiar rozwinięcia")

    result = AnalysisResult(
        filename=name,
        units=units,
        segments=segments,
        views=views,
        main_view_id=main.id if main else None,
        element_view_id=element.id if element else None,
        warnings=warnings,
        source_format=fmt,
        text_source=text_source,
        read_mode=read_mode,
    )
    if read_mode:
        result.confidence, result.confidence_reasons = assess_read(result)
        main_view = next((v for v in views if v.id == result.main_view_id), None)
        if main_view is not None and (main_view.read_x is None or main_view.read_y is None):
            missing = " i ".join(
                a for a, v in (("X", main_view.read_x), ("Y", main_view.read_y)) if v is None
            )
            warnings.append(f"Na rysunku nie odczytano wymiaru gabarytowego {missing} – pole puste")
    else:
        result.confidence, result.confidence_reasons = assess(result, doc, texts)
    return result
