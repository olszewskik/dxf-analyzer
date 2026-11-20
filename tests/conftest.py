"""Generowanie syntetycznych rysunków DXF do testów."""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest


def _new_doc():
    doc = ezdxf.new(setup=True)
    doc.header["$INSUNITS"] = 4
    return doc, doc.modelspace()


def _frame(msp, scale_text: str | None = None):
    msp.add_lwpolyline([(0, 0), (420, 0), (420, 297), (0, 297)], close=True)
    msp.add_line((240, 0), (240, 40))
    msp.add_line((240, 40), (420, 40))
    msp.add_text("TABELKA", dxfattribs={"insert": (250, 10), "height": 5})
    if scale_text:
        msp.add_text(scale_text, dxfattribs={"insert": (250, 25), "height": 5})


def _rect(msp, x, y, w, h):
    msp.add_lwpolyline([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], close=True)


def _dim(msp, p1, p2, base, **override):
    dim = msp.add_linear_dim(base=base, p1=p1, p2=p2, dimstyle="Standard", override=override or None)
    dim.render()


def make_sample_drawing(path: Path) -> Path:
    """Ramka A3 + dwa rzuty płyty 200x100x30 w skali 1:1.

    - widok z przodu: kontur 200x100 złożony z kilku odcinków + otwór + osie
      symetrii (CENTER) wystające poza kontur + odnośnik dotykający konturu,
    - widok z góry: 200x30, dolna krawędź podzielona na 3 odcinki,
    - wymiar DIMENSION, wymiar „rozbity” na linie, tekst, symbol chropowatości.
    """
    doc, msp = _new_doc()
    _frame(msp)

    x0, y0 = 50, 150
    msp.add_line((x0, y0), (x0 + 120, y0))
    msp.add_line((x0 + 120, y0), (x0 + 200, y0))
    msp.add_line((x0 + 200, y0), (x0 + 200, y0 + 100))
    msp.add_line((x0 + 200, y0 + 100), (x0, y0 + 100))
    msp.add_line((x0, y0 + 100), (x0, y0))
    msp.add_circle((x0 + 100, y0 + 50), 20)
    msp.add_line((x0 + 100, y0 - 15), (x0 + 100, y0 + 115), dxfattribs={"linetype": "CENTER"})
    msp.add_line((x0 - 15, y0 + 50), (x0 + 215, y0 + 50), dxfattribs={"linetype": "CENTER"})
    # odnośnik narysowany zwykłymi liniami, dotyka konturu
    msp.add_line((x0 + 200, y0 + 80), (x0 + 230, y0 + 110))
    msp.add_line((x0 + 230, y0 + 110), (x0 + 260, y0 + 110))
    _dim(msp, (x0, y0 + 100), (x0 + 200, y0 + 100), (x0, y0 + 125))

    y1 = 60
    msp.add_line((x0, y1), (x0 + 50, y1))
    msp.add_line((x0 + 50, y1), (x0 + 150, y1))
    msp.add_line((x0 + 150, y1), (x0 + 200, y1))
    msp.add_lwpolyline([(x0 + 200, y1), (x0 + 200, y1 + 30), (x0, y1 + 30), (x0, y1)])
    # wymiar rozbity: linie pomocnicze + linia wymiarowa (bez zamkniętego obszaru)
    msp.add_line((x0 + 202, y1), (x0 + 220, y1))
    msp.add_line((x0 + 202, y1 + 30), (x0 + 220, y1 + 30))
    msp.add_line((x0 + 215, y1), (x0 + 215, y1 + 30))

    msp.add_lwpolyline([(300, 200), (303, 195), (308, 205)])

    doc.saveas(path)
    return path


def make_scaled_drawing(path: Path, mode: str) -> Path:
    """Płyta 400x200 narysowana w skali 1:2 (geometria 200x100).

    mode: ``dimlfac`` – wymiar z DIMLFAC=2, ``override`` – nadpisany tekst wymiaru,
    ``title`` – brak wymiarów, tylko „SKALA 1:2” w tabelce.
    Dodatkowo szczegół w skali 2:1 (geometria 40x20 = rzeczywiste 20x10) z własnym wymiarem.
    """
    doc, msp = _new_doc()
    _frame(msp, "SKALA 1:2" if mode == "title" else None)
    _rect(msp, 50, 150, 200, 100)
    if mode == "dimlfac":
        _dim(msp, (50, 250), (250, 250), (50, 270), dimlfac=2.0)
    elif mode == "override":
        dim = msp.add_linear_dim(base=(50, 270), p1=(50, 250), p2=(250, 250), text="400", dimstyle="Standard")
        dim.render()
    if mode != "title":
        _rect(msp, 300, 150, 40, 20)
        _dim(msp, (300, 170), (340, 170), (300, 185), dimlfac=0.5)
    doc.saveas(path)
    return path


@pytest.fixture
def sample_dxf(tmp_path: Path) -> Path:
    return make_sample_drawing(tmp_path / "sample.dxf")
