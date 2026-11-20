"""PDF: odczyt wektorowy, filtr grubości linii, skala z napisów, parowanie z DXF, ocena pewności."""

import ezdxf
import pytest
from fastapi.testclient import TestClient

from dxf_analyzer import analyze
from dxf_analyzer.api import app
from dxf_analyzer.confidence import compare_pair
from dxf_analyzer.pairs import group_files

MM = 72 / 25.4


def make_pdf(ops: list[str], texts: list[tuple[float, float, str]]) -> bytes:
    """Minimalny PDF A4: ``ops`` – operatory rysowania (mm), ``texts`` – (x mm, y mm, tekst)."""
    content = [f"{MM:.6f} 0 0 {MM:.6f} 0 0 cm"] + ops  # dalej współrzędne w mm
    for x, y, t in texts:
        content.append(f"BT /F1 3.5 Tf {x} {y} Td ({t}) Tj ET")
    stream = "\n".join(content).encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def plate_pdf() -> bytes:
    """Płyta 100 × 50 w skali 1:2 (na arkuszu 50 × 25 mm), wymiary cienką linią stykające się z konturem."""
    ops = [
        "0.5 w 40 100 50 25 re S",  # kontur – linia gruba
        "0.18 w 10 10 190 277 re S",  # ramka arkusza – cienka
        "0.18 w 40 125 m 40 135 l S 90 125 m 90 135 l S 40 132 m 90 132 l S",  # wymiar 100 nad rzutem
        "0.18 w 90 100 m 100 100 l S 90 125 m 100 125 l S 97 100 m 97 125 l S",  # wymiar 50 z prawej
    ]
    texts = [(62, 133, "100"), (98, 111, "50"), (150, 20, "Scale 1:2")]
    return make_pdf(ops, texts)


def plate_dxf(path):
    doc = ezdxf.new()
    doc.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    doc.saveas(path)
    return path


def test_vector_pdf_plate():
    data = analyze(plate_pdf(), filename="p.pdf", ocr=False).to_dict(include_geometry=False)
    assert data["format"] == "pdf"
    # wynik PDF to napisy z rysunku – dokładnie, bez przeliczania
    assert data["read_mode"] is True
    assert data["main_view_size"] == {"x": 100.0, "y": 50.0}
    assert any("grubości linii" in w for w in data["warnings"])
    assert data["confidence"] > 0.85
    assert "X i Y odczytane z rysunku" in data["confidence_reasons"]


def test_pdf_without_overall_dimension_leaves_field_empty():
    """Brak napisu wymiaru gabarytowego – pole puste, wymiar nie jest wyliczany ze skali."""
    pdf = make_pdf(["0.5 w 40 100 50 25 re S"], [(98, 111, "50"), (150, 20, "Scale 1:2")])
    data = analyze(pdf, filename="p.pdf", ocr=False).to_dict(include_geometry=False)
    assert data["main_view_size"] == {"x": None, "y": 50.0}
    assert data["views"][0]["measured_width"] == pytest.approx(100, abs=0.2)
    assert any("pole puste" in w for w in data["warnings"])
    assert data["confidence"] < 0.6


def test_group_files_pairs_by_stem_case_insensitive():
    groups = group_files(["A1.dxf", "a1.PDF", "b.pdf", "c.txt"])
    assert groups == {"A1": {".dxf": "A1.dxf", ".pdf": "a1.PDF"}, "b": {".pdf": "b.pdf"}}


def test_compare_pair():
    a = {"main_view_size": {"x": 100.0, "y": 50.0}, "confidence": 0.8}
    b = {"main_view_size": {"x": 100.3, "y": 50.1}, "confidence": 0.7}
    c = {"main_view_size": {"x": 120.0, "y": 50.0}, "confidence": 0.7}
    assert compare_pair(a, b) == {"agreement": True, "confidence": 0.94}
    assert compare_pair(a, c)["agreement"] is False
    assert compare_pair(a, c)["confidence"] == 0.4
    assert compare_pair(a, None) == {"agreement": None, "confidence": 0.8}


def test_api_drawings_pairs_dxf_and_pdf(tmp_path):
    dxf = plate_dxf(tmp_path / "P1.dxf").read_bytes()
    client = TestClient(app)
    files = [
        ("files", ("P1.dxf", dxf, "application/dxf")),
        ("files", ("P1.pdf", plate_pdf(), "application/pdf")),
        ("files", ("solo.pdf", plate_pdf(), "application/pdf")),
        ("files", ("x.txt", b"x", "text/plain")),
    ]
    r = client.post("/api/analyze-drawings", params={"geometry": "false"}, files=files)
    assert r.status_code == 200
    by_name = {d["name"]: d for d in r.json()}
    p1 = by_name["P1"]
    assert p1["dxf"]["main_view_size"] == {"x": 100.0, "y": 50.0}
    assert p1["pdf"]["main_view_size"] == {"x": 100.0, "y": 50.0}
    assert p1["agreement"] is True
    assert p1["result"]["source"] == "dxf"
    assert p1["confidence"] >= p1["pdf"]["confidence"]
    assert by_name["solo"]["dxf"] is None and by_name["solo"]["agreement"] is None
    assert "error" in by_name["x.txt"]


def test_drawing_result_is_dxf_even_when_pdf_disagrees():
    """Rozbieżność DXF i PDF – wynikiem zbiorczym pozostaje DXF."""
    from dxf_analyzer.pairs import analyze_drawing

    dxf = {"main_view_size": {"x": 100.0, "y": 50.0}, "confidence": 0.3, "is_blank": False}
    pdf = {"main_view_size": {"x": 120.0, "y": 50.0}, "confidence": 0.95, "is_blank": False}
    results = {"A.dxf": dxf, "A.pdf": pdf}
    import dxf_analyzer.pairs as pairs

    orig = pairs.analyze_one
    pairs.analyze_one = lambda name, load, geometry: results[name]
    try:
        d = analyze_drawing("A", {".dxf": "A.dxf", ".pdf": "A.pdf"}, load=None)
    finally:
        pairs.analyze_one = orig
    assert d["agreement"] is False
    assert d["result"]["source"] == "dxf"
    assert d["result"]["size"] == {"x": 100.0, "y": 50.0}
