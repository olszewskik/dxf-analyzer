"""Odczyt skali z OCR i usuwanie rozbitych wymiarów."""

import ezdxf
import pytest

from dxf_analyzer import analyze
from dxf_analyzer.ocr import OcrText
from dxf_analyzer.scale import ocr_scale_texts, ratio_variants


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1:2.5", (2.5, 25.0)),
        ("1:25", (25.0, 2.5)),  # OCR gubi kropkę – oba warianty
        ("125", (25.0, 2.5)),  # … i dwukropek
        ("1:1", (1.0,)),
        ("2:1", (0.5,)),
        ("(1 : 5)", (5.0,)),
    ],
)
def test_ratio_variants(text, expected):
    assert ratio_variants(text) == expected


def test_scale_keyword_with_value_in_next_box():
    texts = [
        OcrText("Scale", (100.0, 50.0), 3.0, 0.9),
        OcrText("1:25", (120.0, 50.5), 3.0, 0.9),
        OcrText("Weight", (140.0, 50.0), 3.0, 0.9),
    ]
    [st] = ocr_scale_texts(texts)
    assert st.keyword and st.alternatives == (25.0, 2.5)


def _arrow(msp, tip, direction):
    """Grot jako mały zamknięty trójkąt (jak w eksporcie CATIA)."""
    (tx, ty), (dx, dy) = tip, direction
    bx, by = tx - dx * 2, ty - dy * 2
    msp.add_lwpolyline([(tx, ty), (bx - dy * 0.5, by + dx * 0.5), (bx + dy * 0.5, by - dx * 0.5)], close=True)


def test_exploded_dimension_does_not_enlarge_view(tmp_path):
    """Linia wymiarowa ze strzałkami + linie pomocnicze stykające się z konturem nie tworzą rzutu."""
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (400, 0), (400, 200), (0, 200)], close=True)
    # wymiar pionowy 200 po lewej: linie pomocnicze od konturu i linia wymiarowa między grotami
    msp.add_line((0, 0), (-20, 0))
    msp.add_line((0, 200), (-20, 200))
    msp.add_line((-15, 2), (-15, 198))  # kończy się na podstawach grotów
    _arrow(msp, (-15, 0), (0, -1))
    _arrow(msp, (-15, 200), (0, 1))
    path = tmp_path / "dim.dxf"
    doc.saveas(path)
    data = analyze(path, ocr=False).to_dict(include_geometry=False)
    assert data["main_view_size"] == {"x": 400.0, "y": 200.0}
