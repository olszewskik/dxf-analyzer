"""Rozwinięcie z bloku „Zusch” (rysunki SCO / Liebherr)."""

import ezdxf
import pytest

from dxf_analyzer import analyze


def drawing(path, bend_note: bool):
    """Element 100 × 50 w modelu oraz blok „Zusch” 300 × 80 (rysowany 1:1) wstawiony w skali 0,2."""
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
    blk = doc.blocks.new("Zusch")
    blk.add_lwpolyline([(0, 0), (300, 0), (300, 80), (0, 80)], close=True)
    blk.add_line((100, 0), (100, 80))  # linia gięcia
    if bend_note:
        blk.add_mtext("R=12 Beta=90° Ez=11.9").set_location((110, 40))
    outer = doc.blocks.new("LABEL")
    outer.add_blockref("Zusch", (100, 0), dxfattribs={"xscale": 0.1, "yscale": 0.1})
    msp.add_blockref("LABEL", (100, 0), dxfattribs={"xscale": 2, "yscale": 2})  # łącznie 0,2
    doc.saveas(path)
    return path


def test_zusch_block_is_blank_for_bent_part(tmp_path):
    data = analyze(drawing(tmp_path / "z.dxf", True), ocr=False).to_dict(include_geometry=False)
    assert data["is_blank"]
    assert data["main_view_size"]["x"] == pytest.approx(300, abs=0.01)
    assert data["main_view_size"]["y"] == pytest.approx(80, abs=0.01)
    assert data["element_size"] == {"x": 100.0, "y": 50.0}
    assert "Rozwinięcie z bloku Zusch" in data["warnings"]


def test_zusch_block_without_bend_note_is_not_blank(tmp_path):
    data = analyze(drawing(tmp_path / "z.dxf", False), ocr=False).to_dict(include_geometry=False)
    assert not data["is_blank"]
    assert "Rozwinięcie z bloku Zusch" not in data["warnings"]
