"""Smoke test of the GUI: load the examples folder and show the sample."""
import sys
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture
def app():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('no display available')
    import spirometer_gui
    a = spirometer_gui.SpirometerApp(root, str(ROOT / 'examples'))
    root.update()
    yield a
    root.destroy()


def test_gui_loads_folder_and_shows_values(app):
    assert len(app.files) == 1
    rows = {app.table.item(i, 'text'): app.table.item(i, 'values') for i in app.table.get_children()}
    assert rows['FVC'][2] == '8.76'           # device column from sample.xml
    assert rows['FVC'][4] == '-'              # no prediction without age/height
    assert len(app.figure.axes) == 2


def test_gui_prediction_after_age_height(app):
    app.age_var.set('40')
    app.height_var.set('180')
    rows = {app.table.item(i, 'text'): app.table.item(i, 'values') for i in app.table.get_children()}
    assert rows['FVC'][4] != '-' and rows['FEV1'][5] != '-'
    assert rows['PEF'][4] == '-'              # predictions exist only for FVC and FEV1
