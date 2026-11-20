"""Parowanie plików DXF i PDF tego samego rysunku (ta sama nazwa, inne rozszerzenie)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePath

from .analysis import analyze
from .confidence import _has_size, compare_pair

SUPPORTED = (".dxf", ".pdf")


def split_name(filename: str) -> tuple[str, str]:
    p = PurePath(filename)
    return p.stem, p.suffix.lower()


def group_files(names: list[str]) -> dict[str, dict[str, str]]:
    """{rdzeń nazwy: {".dxf": nazwa, ".pdf": nazwa}} – rdzeń porównywany bez wielkości liter."""
    groups: dict[str, dict[str, str]] = {}
    keys: dict[str, str] = {}
    for name in names:
        stem, ext = split_name(name)
        if ext not in SUPPORTED:
            continue
        key = keys.setdefault(stem.lower(), stem)
        groups.setdefault(key, {})[ext] = name
    return groups


def analyze_one(name: str, load: Callable[[str], bytes | str], geometry: bool) -> dict:
    try:
        return analyze(load(name), filename=name).to_dict(include_geometry=geometry)
    except Exception as exc:  # noqa: BLE001
        return {"filename": name, "error": f"Nie udało się przeanalizować pliku: {exc}"}


def analyze_drawing(name: str, files: dict[str, str], load, geometry: bool = True) -> dict:
    """Wynik dla rysunku: DXF, PDF (jeśli są), porównanie i wynik zbiorczy."""
    dxf = analyze_one(files[".dxf"], load, geometry) if ".dxf" in files else None
    pdf = analyze_one(files[".pdf"], load, geometry) if ".pdf" in files else None
    cmp = compare_pair(dxf, pdf)
    ok = [r for r in (dxf, pdf) if _has_size(r)]
    # rozbieżność – bardziej pewny odczyt; zgodne lub jeden plik – DXF ma pierwszeństwo (dokładniejszy)
    best = ok[0] if ok else None
    if cmp["agreement"] is False:
        best = max(ok, key=lambda r: r["confidence"] or 0)
    return {
        "name": name,
        "dxf": dxf,
        "pdf": pdf,
        "agreement": cmp["agreement"],
        "confidence": cmp["confidence"],
        "result": None
        if best is None
        else {
            "source": "dxf" if best is dxf else "pdf",
            "size": best["main_view_size"],
            "is_blank": best["is_blank"],
        },
    }
