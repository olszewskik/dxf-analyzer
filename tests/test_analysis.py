import pytest
from conftest import make_scaled_drawing
from fastapi.testclient import TestClient

from dxf_analyzer import analyze
from dxf_analyzer.api import app


def test_detects_views_frame_and_annotation(sample_dxf):
    result = analyze(sample_dxf)
    roles = [v.role for v in result.views]
    assert roles.count("view") == 2
    assert roles.count("frame") == 1
    assert roles.count("annotation") >= 2  # rozbity wymiar, symbol chropowatości

    sizes = sorted((round(v.width, 3), round(v.height, 3)) for v in result.views if v.role == "view")
    assert sizes == [(200.0, 30.0), (200.0, 100.0)]


def test_main_view_ignores_center_lines_and_dimensions(sample_dxf):
    data = analyze(sample_dxf).to_dict()
    assert data["main_view_size"] == {"x": 200.0, "y": 100.0}
    assert data["max_view_size"] == {"x": 200.0, "y": 100.0}
    assert data["units"] == "mm"


def test_api_analyze(sample_dxf):
    client = TestClient(app)
    with open(sample_dxf, "rb") as f:
        r = client.post("/api/analyze", files={"file": ("sample.dxf", f, "application/dxf")})
    assert r.status_code == 200
    body = r.json()
    assert body["main_view_size"] == {"x": 200.0, "y": 100.0}
    assert body["segments"]


def test_api_rejects_non_dxf():
    client = TestClient(app)
    r = client.post("/api/analyze", files={"file": ("a.txt", b"x", "text/plain")})
    assert r.status_code == 400


@pytest.mark.parametrize("mode", ["dimlfac", "override"])
def test_scale_from_dimensions_per_view(tmp_path, mode):
    data = analyze(make_scaled_drawing(tmp_path / f"{mode}.dxf", mode)).to_dict()
    views = sorted(data["views"], key=lambda v: -v["width"])
    assert [(v["width"], v["height"], v["scale"]) for v in views] == [
        (400.0, 200.0, "1:2"),
        (20.0, 10.0, "2:1"),
    ]
    assert data["main_view_size"] == {"x": 400.0, "y": 200.0}


def test_scale_from_title_block(tmp_path):
    data = analyze(make_scaled_drawing(tmp_path / "t.dxf", "title")).to_dict()
    assert data["main_view_size"] == {"x": 400.0, "y": 200.0}
    assert data["views"][0]["scale_source"] == "title_block"


def test_output_contains_only_views(sample_dxf):
    data = analyze(sample_dxf).to_dict()
    assert len(data["views"]) == 2
    assert data["ignored"]["annotations"] >= 2
    assert {s["view_id"] for s in data["segments"]} == {v["id"] for v in data["views"]}


def test_api_batch_mixed_files(sample_dxf, tmp_path):
    scaled = make_scaled_drawing(tmp_path / "s.dxf", "dimlfac")
    client = TestClient(app)
    files = [
        ("files", ("a.dxf", sample_dxf.read_bytes(), "application/dxf")),
        ("files", ("b.dxf", scaled.read_bytes(), "application/dxf")),
        ("files", ("c.txt", b"x", "text/plain")),
        ("files", ("broken.dxf", b"to nie jest dxf", "application/dxf")),
    ]
    r = client.post("/api/analyze-batch", params={"geometry": "false"}, files=files)
    assert r.status_code == 200
    a, b, c, broken = r.json()
    assert a["main_view_size"] == {"x": 200.0, "y": 100.0}
    assert b["main_view_size"] == {"x": 400.0, "y": 200.0}
    assert "segments" not in a
    assert "error" in c and "error" in broken


def test_blank_view_is_main_result(tmp_path):
    """Dla elementu giętego wynikiem jest rozwinięcie opisane „Abwicklung / Blank”."""
    import ezdxf

    doc = ezdxf.new(setup=True)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (420, 0), (420, 297), (0, 297)], close=True)
    msp.add_line((240, 0), (240, 40))
    msp.add_line((240, 40), (420, 40))
    msp.add_lwpolyline([(30, 150), (150, 150), (150, 230), (30, 230)], close=True)  # element 120x80
    msp.add_lwpolyline([(200, 150), (360, 150), (360, 230), (200, 230)], close=True)  # rozwinięcie 160x80
    msp.add_text("Abwicklung / Blank", dxfattribs={"insert": (200, 240), "height": 5})
    path = tmp_path / "blank.dxf"
    doc.saveas(path)

    data = analyze(path).to_dict(include_geometry=False)
    assert data["main_view_size"] == {"x": 160.0, "y": 80.0}
    assert data["is_blank"] is True
    assert data["element_size"] == {"x": 120.0, "y": 80.0}
    assert data["max_view_size"] == {"x": 120.0, "y": 80.0}
    assert {v["kind"] for v in data["views"]} == {"part", "blank"}
