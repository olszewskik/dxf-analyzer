"""API HTTP + serwowanie interfejsu webowego."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .analysis import analyze
from .pairs import SUPPORTED, analyze_drawing, group_files

STATIC_DIR = Path(__file__).parent / "static"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_BATCH_FILES = 200

app = FastAPI(title="DXF Analyzer", version="0.2.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


def _analyze_file(file: UploadFile, geometry: bool) -> dict:
    """Analiza jednego pliku; błędy zwracane jako wynik, by nie przerywać partii."""
    name = file.filename or "plik.dxf"
    if not name.lower().endswith(SUPPORTED):
        return {"filename": name, "error": "Oczekiwano pliku .dxf lub .pdf"}
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return {"filename": name, "error": "Plik jest za duży"}
    try:
        return analyze(data, filename=name).to_dict(include_geometry=geometry)
    except Exception as exc:  # noqa: BLE001
        return {"filename": name, "error": f"Nie udało się przeanalizować pliku: {exc}"}


# endpointy synchroniczne -> FastAPI uruchamia je w puli wątków (analiza jest CPU-bound)
@app.post("/api/analyze")
def analyze_upload(file: UploadFile, geometry: bool = True) -> dict:
    result = _analyze_file(file, geometry)
    if "error" in result:
        status = 400 if result["error"].startswith("Oczekiwano") else 422
        raise HTTPException(status, result["error"])
    return result


@app.post("/api/analyze-batch")
def analyze_batch(files: list[UploadFile], geometry: bool = True) -> list[dict]:
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(413, f"Maksymalnie {MAX_BATCH_FILES} plików naraz")
    return [_analyze_file(f, geometry) for f in files]


@app.post("/api/analyze-drawings")
def analyze_drawings(files: list[UploadFile], geometry: bool = True) -> list[dict]:
    """Pliki DXF i PDF; o tej samej nazwie (inne rozszerzenie) są analizowane jako jeden rysunek."""
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(413, f"Maksymalnie {MAX_BATCH_FILES} plików naraz")
    data: dict[str, bytes] = {}
    errors: list[dict] = []
    for f in files:
        name = f.filename or "plik"
        raw = f.file.read(MAX_UPLOAD_BYTES + 1)
        if not name.lower().endswith(SUPPORTED):
            errors.append({"name": name, "error": "Oczekiwano pliku .dxf lub .pdf"})
        elif len(raw) > MAX_UPLOAD_BYTES:
            errors.append({"name": name, "error": "Plik jest za duży"})
        else:
            data[name] = raw
    groups = group_files(list(data))
    out = [analyze_drawing(name, g, data.__getitem__, geometry) for name, g in groups.items()]
    return out + errors
