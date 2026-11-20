"""Regresja na rzeczywistych rysunkach klientów z katalogu ``samples/``.

Pliki nie są w repozytorium (dane klientów) – testy są pomijane, gdy ich brak.
Wartości oczekiwane pochodzą z tabelek rysunków („x(mm)= y(mm)=”) lub z wymiarów.
"""

from pathlib import Path

import pytest

from dxf_analyzer import analyze

SAMPLES = Path(__file__).parent.parent / "samples"

# obrys gotowego elementu (rzut główny elementu)
EXPECTED_ELEMENT = {
    "43314-01.dxf": (177.88, 201.89),  # wymiar 177,9; łuk dołem poniżej wymiaru 193,6; bloki 2 × 0,5
    "43379-00.dxf": (488.98, 370.0),  # blok przeskalowany ×0,7; tabelka: xm=489 ym=370 (płaski)
    "58376-00.dxf": (1431.05, 438.0),  # wymiar 1431,1 na rzucie
    "58380-00.dxf": (633.69, 447.03),  # wymiar wysokości 447 na rzucie
    "60424-00.DXF": (161.45, 165.95),  # tabelka (element płaski)
    "B3897-00.DXF": (340.0, 180.0),  # wymiary; kształt U z końcówkami ramion za linią
    "TD246-00.dxf": (142.2, 154.0),  # wymiary (rozbite)
    "TD250-00.dxf": (363.5, 203.5),  # skala 1:2 z tabelki (OCR); tabelka „Component Size” 363,5 × 203,5
    "TD340-00.dxf": (31.8, 112.0),  # rura 31,8 × 3,6; „Component Size” 112 × 32
    "TD345-00.dxf": (609.72, 100.8),  # rzut przerwany – połówki połączone
    "TD352-00.DXF": (256.0, 87.7),  # napisy rozbite na linie – skala 1:2.5 z OCR
    "TD581-00.dxf": (437.57, 154.0),  # płyta z fazami 5x45
    "TX2574-00.dxf": (1125.0, 1026.83),  # obok rozwinięcie „Abwicklung / Blank”; ramki widoków cienkie
    "TX2442-00.DXF": (360.0, 297.0),  # ramki widoków (cienka linia) pominięte – zgodne z PDF
}

# rozwinięcie – wynik główny dla elementów giętych;
# w tabelkach Liebherr „x(mm)= y(mm)=” podaje wymiar rozwinięcia
EXPECTED_BLANK = {
    "43314-01.dxf": (431.98, 229.63),  # blok „Zusch”; tabelka xm=431,98 ym=229,63
    "58376-00.dxf": (1465.78, 438.0),
    "58380-00.dxf": (733.22, 447.02),
    "B3897-00.DXF": (669.8, 45.0),  # „Cutting”
    "TX2574-00.dxf": (1125.0, 1398.7),  # „Abwicklung / Blank”; wymiary 1125 i 1398,7 na rysunku
    "TD352-00.DXF": (204.2, 256.0),  # „Zuschnitt / Blank Cut” odczytany przez OCR, skala 1:2.5
}


def _sample(name):
    """Plik z ``samples/`` lub podkatalogu (np. ``samples/stare/``)."""
    found = sorted(SAMPLES.rglob(name)) if SAMPLES.exists() else []
    return found[0] if found else SAMPLES / name


def _result(name):
    path = _sample(name)
    if not path.exists():
        pytest.skip(f"brak pliku {name}")
    return analyze(path).to_dict(include_geometry=False)


@pytest.mark.parametrize(("name", "expected"), EXPECTED_ELEMENT.items())
def test_real_sample_element(name, expected):
    size = _result(name)["element_size"]
    assert size["x"] == pytest.approx(expected[0], abs=0.1)
    assert size["y"] == pytest.approx(expected[1], abs=0.1)


@pytest.mark.parametrize(("name", "expected"), EXPECTED_BLANK.items())
def test_real_sample_blank(name, expected):
    data = _result(name)
    assert data["is_blank"]
    size = data["main_view_size"]
    assert size["x"] == pytest.approx(expected[0], abs=0.1)
    assert size["y"] == pytest.approx(expected[1], abs=0.1)


@pytest.mark.parametrize("name", sorted(set(EXPECTED_ELEMENT) - set(EXPECTED_BLANK)))
def test_real_sample_flat_result_is_element(name):
    data = _result(name)
    assert not data["is_blank"]
    assert data["main_view_size"] == data["element_size"]


def test_dwg_is_rejected_with_clear_message(tmp_path):
    f = tmp_path / "a.dwg"
    f.write_bytes(b"AC1015" + b"\0" * 100)
    with pytest.raises(ValueError, match="DWG"):
        analyze(f)


def test_stroke_text_scale_read_by_ocr():
    data = _result("TD352-00.DXF")
    assert {v["scale"] for v in data["views"]} == {"1:2.5"}
    assert any("OCR" in w for w in data["warnings"])


# PDF: wymiar przepisany z napisów na rysunku (tekst PDF lub OCR) – identyczny z wymiarami w DXF;
# None – na rysunku nie ma napisu wymiaru gabarytowego (pole puste, nic nie jest wyliczane)
EXPECTED_PDF = {
    "43379-00.PDF": (488.98, 370.0, False),  # napisy z linii (OCR), wydruk w nietypowej skali
    "58376-00.pdf": (1465.8, 438.0, True),  # A2 przeskalowany przy wydruku
    "58380-00.pdf": (733.2, 447.0, False),  # wymiary rozwinięcia; opisu gięcia OCR nie odczytał
    "60424-00.PDF": (161.5, 166.0, False),
    "B3895-00.PDF": (668.7, 219.2, True),
    "B3897-00.PDF": (669.8, 45.0, True),
    "B3903-00.PDF": (601.0, 251.0, False),
    "B3912-00.PDF": (442.0, 48.5, False),
    "B3915-00.PDF": (70.0, 70.0, False),
    "TD246-00.pdf": (142.2, 154.0, False),  # raster, wymiar pionowy z drugiego przebiegu OCR
    "TD250-00.pdf": (363.5, 203.5, False),
    "TD340-00.pdf": (None, 112.0, False),  # średnica Ø31,8 tylko ukośnie przy widoku z góry
    "TD345-00.pdf": (None, None, False),  # rzut przerwany – brak wymiaru gabarytowego do odczytu
    "TD352-00.pdf": (204.2, 256.0, True),
    "TD581-00.pdf": (437.6, 154.0, False),
    "TX2442-00.PDF": (360.0, 297.0, False),
    "TX2574-00.pdf": (1125.0, 1398.7, True),
}


@pytest.mark.parametrize(("name", "expected"), EXPECTED_PDF.items())
def test_real_sample_pdf(name, expected):
    data = _result(name)
    x, y, blank = expected
    assert data["main_view_size"] == {"x": x, "y": y}
    if x is not None and y is not None:
        assert data["is_blank"] is blank
