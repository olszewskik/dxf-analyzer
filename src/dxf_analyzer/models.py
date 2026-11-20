"""Struktury danych wyników analizy."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class BBox:
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    @property
    def area(self) -> float:
        return self.width * self.height

    def contains(self, other: BBox, tol: float = 0.0) -> bool:
        return (
            self.min_x - tol <= other.min_x
            and self.min_y - tol <= other.min_y
            and self.max_x + tol >= other.max_x
            and self.max_y + tol >= other.max_y
        )

    def union(self, other: BBox) -> BBox:
        return BBox(
            min(self.min_x, other.min_x),
            min(self.min_y, other.min_y),
            max(self.max_x, other.max_x),
            max(self.max_y, other.max_y),
        )


@dataclass
class Segment:
    """Spłaszczony fragment geometrii (polilinia) z informacją o pochodzeniu."""

    points: list[tuple[float, float]]
    dxftype: str
    layer: str
    linetype: str
    handle: str | None = None
    lineweight: float | None = None  # grubość linii w mm (None – nieznana)


@dataclass
class View:
    """Grupa geometrii uznana za jeden rzut elementu."""

    id: int
    bbox: BBox  # współrzędne rysunku (DXF)
    segment_ids: list[int]
    role: str = "view"  # view | frame | annotation | isometric
    scale: float = 1.0  # wymiar rzeczywisty / długość w DXF
    scale_source: str = "default"  # dimensions | view_label | drawing_dimensions | title_block | default
    dimension_count: int = 0  # liczba wymiarów DIMENSION przypisanych do rzutu
    kind: str = "part"  # part – rzut gotowego elementu | blank – rozwinięcie
    scale_y: float | None = None  # osobna skala osi Y (PDF przeskalowany niejednolicie przy wydruku)
    # PDF: wymiar gabarytowy odczytany z napisów na rysunku (None – brak napisu)
    read_x: float | None = None
    read_y: float | None = None
    read_method: str | None = None
    read_confidence: float | None = None

    @property
    def width(self) -> float:
        """Wymiar rzeczywisty w osi X."""
        return self.bbox.width * self.scale

    @property
    def height(self) -> float:
        """Wymiar rzeczywisty w osi Y."""
        return self.bbox.height * (self.scale_y or self.scale)


def _round(v: float | None) -> float | None:
    return None if v is None else round(float(v), 3)


def _size(x: float | None, y: float | None) -> dict:
    return {"x": _round(x), "y": _round(y)}


@dataclass
class AnalysisResult:
    filename: str
    units: str
    segments: list[Segment]
    views: list[View]
    main_view_id: int | None
    element_view_id: int | None = None
    warnings: list[str] = field(default_factory=list)
    source_format: str = "dxf"  # dxf | pdf | pdf-raster
    text_source: str = "dxf"  # dxf | pdf | ocr | none
    confidence: float | None = None  # ocena pewności wyniku 0–1
    confidence_reasons: list[str] = field(default_factory=list)
    # PDF: wynik wyłącznie z napisów na rysunku (bez przeliczania geometrii przez skalę)
    read_mode: bool = False

    def size_x(self, v: View) -> float | None:
        return v.read_x if self.read_mode else v.width

    def size_y(self, v: View) -> float | None:
        return v.read_y if self.read_mode else v.height

    @property
    def part_views(self) -> list[View]:
        """Wszystkie rzuty (element i rozwinięcie)."""
        return [v for v in self.views if v.role == "view"]

    @property
    def element_views(self) -> list[View]:
        """Rzuty gotowego elementu (bez rozwinięć)."""
        return [v for v in self.part_views if v.kind == "part"]

    def to_dict(self, include_geometry: bool = True) -> dict:
        from .scale import fmt_scale

        part_views = self.part_views
        element_views = self.element_views
        main = next((v for v in part_views if v.id == self.main_view_id), None)
        element = next((v for v in part_views if v.id == self.element_view_id), None)
        data: dict = {
            "filename": self.filename,
            "format": self.source_format,
            "text_source": self.text_source,
            "units": self.units,
            # heurystyczna ocena pewności wyniku głównego (0–1) i jej uzasadnienie
            "confidence": None if self.confidence is None else round(self.confidence, 2),
            "confidence_reasons": self.confidence_reasons,
            "main_view_id": self.main_view_id,
            # wynik: wymiar po kwadracie (rzeczywisty, po uwzględnieniu skali) – dla elementów
            # giętych rozwinięcie, dla pozostałych rzut główny elementu
            "main_view_size": _size(self.size_x(main), self.size_y(main)) if main else None,
            # PDF: wartości przepisane z rysunku; brak napisu = null (wymiar nie jest wyliczany)
            "read_mode": self.read_mode,
            "is_blank": main is not None and main.kind == "blank",
            # obrys gotowego elementu (informacyjnie, gdy wynikiem jest rozwinięcie)
            "element_view_id": self.element_view_id,
            "element_size": _size(self.size_x(element), self.size_y(element)) if element else None,
            # największy wymiar X i największy Y po rzutach gotowego elementu
            "max_view_size": (
                _size(
                    max((x for v in element_views if (x := self.size_x(v)) is not None), default=None),
                    max((y for v in element_views if (y := self.size_y(v)) is not None), default=None),
                )
                if element_views
                else None
            ),
            "views": [
                {
                    "id": v.id,
                    "kind": v.kind,
                    "width": _round(self.size_x(v)),
                    "height": _round(self.size_y(v)),
                    # wymiar zmierzony × skala – dla PDF tylko informacyjnie, nie jest wynikiem
                    "measured_width": round(float(v.width), 3),
                    "measured_height": round(float(v.height), 3),
                    "read_method": v.read_method,
                    "drawing_width": round(float(v.bbox.width), 3),
                    "drawing_height": round(float(v.bbox.height), 3),
                    "scale": fmt_scale(v.scale),
                    "scale_factor": v.scale,
                    "scale_factor_y": v.scale_y,
                    "scale_source": v.scale_source,
                    "dimension_count": v.dimension_count,
                    "bbox": asdict(v.bbox),
                }
                for v in part_views
            ],
            "ignored": {
                "annotations": sum(v.role == "annotation" for v in self.views),
                "isometric": sum(v.role == "isometric" for v in self.views),
                "frame": any(v.role == "frame" for v in self.views),
            },
            "warnings": self.warnings,
        }
        if include_geometry:
            data["segments"] = [
                {
                    "points": [(round(x, 3), round(y, 3)) for x, y in self.segments[sid].points],
                    "view_id": v.id,
                }
                for v in part_views
                for sid in v.segment_ids
            ]
        return data
