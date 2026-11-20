"""Wczytywanie DXF i zamiana encji na spłaszczone segmenty geometrii."""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ezdxf import path as ezpath
from ezdxf import recover
from ezdxf.document import Drawing
from ezdxf.entities import DXFGraphic
from ezdxf.layouts import BaseLayout

from .models import Segment

# Encje, które opisują rysunek, a nie kształt elementu.
ANNOTATION_TYPES = {
    "DIMENSION",
    "ARC_DIMENSION",
    "LARGE_RADIAL_DIMENSION",
    "TEXT",
    "MTEXT",
    "ATTRIB",
    "ATTDEF",
    "LEADER",
    "MLEADER",
    "MULTILEADER",
    "TOLERANCE",
    "HATCH",
    "MPOLYGON",
    "SOLID",
    "TRACE",
    "POINT",
    "VIEWPORT",
    "IMAGE",
    "WIPEOUT",
    "OLE2FRAME",
    "XLINE",
    "RAY",
}

GEOMETRY_TYPES = {
    "LINE",
    "ARC",
    "CIRCLE",
    "ELLIPSE",
    "LWPOLYLINE",
    "POLYLINE",
    "SPLINE",
}

# Osie symetrii / linie środkowe wystają poza element -> domyślnie pomijamy.
DEFAULT_EXCLUDED_LINETYPE_PATTERNS = ("CENTER", "DASHDOT", "AXIS", "PHANTOM", "DIVIDE")

UNITS = {
    0: "unitless",
    1: "in",
    2: "ft",
    4: "mm",
    5: "cm",
    6: "m",
}


@dataclass
class ExtractOptions:
    flatten_distance: float = 0.05
    excluded_linetype_patterns: tuple[str, ...] = DEFAULT_EXCLUDED_LINETYPE_PATTERNS
    excluded_layers: set[str] = field(default_factory=set)
    max_block_depth: int = 8


def load_document(source: str | Path | bytes) -> tuple[Drawing, list[str]]:
    """Wczytuje DXF w trybie recover – pliki od klientów bywają niezgodne ze standardem."""
    if isinstance(source, bytes):
        head = source[:6]
    else:
        with Path(source).open("rb") as fh:
            head = fh.read(6)
    if head.startswith(b"AC1"):  # nagłówek binarnego DWG, np. AC1015
        raise ValueError("To plik DWG, a nie DXF – wyeksportuj go do DXF (DWG nie jest jeszcze obsługiwany)")
    if isinstance(source, bytes):
        doc, auditor = recover.read(io.BytesIO(source))
    else:
        doc, auditor = recover.readfile(source)
    warnings: list[str] = []
    if auditor.has_errors:
        warnings.append(
            f"Plik zawierał błędy struktury DXF ({len(auditor.errors)}) – naprawiono przy wczytaniu"
        )
    return doc, warnings


def drawing_units(doc: Drawing) -> str:
    return UNITS.get(doc.header.get("$INSUNITS", 0), "unknown")


def extract_segments(doc: Drawing, options: ExtractOptions | None = None) -> list[Segment]:
    options = options or ExtractOptions()
    segments: list[Segment] = []
    for entity in _iter_geometry(doc.modelspace(), options, depth=0):
        segments.extend(_entity_to_segments(doc, entity, options))
    return segments


def _iter_geometry(
    layout: BaseLayout | Iterator[DXFGraphic], options: ExtractOptions, depth: int
) -> Iterator[DXFGraphic]:
    for entity in layout:
        dxftype = entity.dxftype()
        if dxftype == "INSERT":
            if depth >= options.max_block_depth:
                continue
            try:
                yield from _iter_geometry(entity.virtual_entities(), options, depth + 1)
            except Exception:  # noqa: BLE001 - uszkodzone bloki pomijamy
                continue
        elif dxftype in GEOMETRY_TYPES:
            yield entity


def _resolve_linetype(doc: Drawing, entity: DXFGraphic) -> str:
    lt = entity.dxf.get("linetype", "BYLAYER")
    if lt.upper() == "BYLAYER":
        layer = doc.layers.get(entity.dxf.get("layer", "0"))
        lt = layer.dxf.get("linetype", "CONTINUOUS") if layer else "CONTINUOUS"
    return lt


def _resolve_lineweight(doc: Drawing, entity: DXFGraphic) -> float | None:
    """Grubość linii w mm: z encji albo z warstwy; BYBLOCK/domyślna – nieznana."""
    lw = entity.dxf.get("lineweight", -1)
    if lw == -1:
        layer = doc.layers.get(entity.dxf.get("layer", "0"))
        lw = layer.dxf.get("lineweight", -3) if layer else -3
    return lw / 100.0 if lw >= 0 else None


def _is_excluded(doc: Drawing, entity: DXFGraphic, linetype: str, options: ExtractOptions) -> bool:
    layer = entity.dxf.get("layer", "0")
    if layer in options.excluded_layers:
        return True
    lt = linetype.upper()
    return any(p in lt for p in options.excluded_linetype_patterns)


def _entity_to_segments(doc: Drawing, entity: DXFGraphic, options: ExtractOptions) -> list[Segment]:
    linetype = _resolve_linetype(doc, entity)
    if _is_excluded(doc, entity, linetype, options):
        return []
    try:
        p = ezpath.make_path(entity)
    except Exception:  # noqa: BLE001
        return []
    result: list[Segment] = []
    lineweight = _resolve_lineweight(doc, entity)
    for sub in p.sub_paths():
        pts = [(v.x, v.y) for v in sub.flattening(options.flatten_distance)]
        if len(pts) >= 2:
            result.append(
                Segment(
                    points=pts,
                    dxftype=entity.dxftype(),
                    layer=entity.dxf.get("layer", "0"),
                    linetype=linetype,
                    handle=entity.dxf.get("handle"),
                    lineweight=lineweight,
                )
            )
    return result
