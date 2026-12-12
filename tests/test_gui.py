"""Smoke test of the GUI on a temporary database."""
import shutil
import sys
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture
def app(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('no display available')
    import spirometer_gui
    folder = tmp_path / 'in'
    folder.mkdir()
    shutil.copy(ROOT / 'examples' / 'sample.dt', folder / '20240102030405.dt')
    shutil.copy(ROOT / 'examples' / 'sample.xml', folder / '20240102030405.xml')
    a = spirometer_gui.SpirometerApp(root, tmp_path / 'gui.db')
    a.db.import_folder(folder)
    a.refresh()
    root.update()
    yield a
    a.db.close()
    root.destroy()


def table(app):
    return {app.table.item(i, 'text'): app.table.item(i, 'values')
            for i in app.table.get_children()}


def test_gui_shows_measurement_from_database(app):
    assert len(app.rows) == 1
    rows = table(app)
    assert rows['FVC'][2] == '8.76'  # device value
    assert rows['FVC'][4] == '-'     # no patient, no prediction
    assert len(app.figure.axes) == 2
    assert len(app.long_figure.axes) == 4


def test_gui_assign_and_prediction(app):
    pid = app.db.add_patient(name='Test Person', birth_date='1984-01-01', sex='male',
                             height_cm=180)
    app.db.assign(app.selected_ids(), pid)
    app.refresh()
    app.show_box.current(2)  # the patient
    app.refresh()
    app.root.update()
    assert app.current_patient()['id'] == pid and len(app.rows) == 1
    rows = table(app)
    assert rows['FVC'][4] != '-' and rows['FEV1'][5] != '-'


def test_patients_dialog_creates_patient(app):
    import spirometer_gui
    d = spirometer_gui.PatientsDialog(app)
    d.vars['name'].set('New Patient')
    d.vars['birth_date'].set('1990-02-03')
    d.vars['sex'].set('female')
    d.save()
    assert [p['name'] for p in app.db.patients()] == ['New Patient']
    assert 'New Patient (#1)' in app.show_box['values']
    d.vars['birth_date'].set('1990-02-30')  # invalid date: error dialog, not saved
    import tkinter.messagebox as mb
    shown = []
    mb_showerror = mb.showerror
    spirometer_gui.messagebox.showerror = lambda *a, **k: shown.append(a)
    try:
        d.save()
    finally:
        spirometer_gui.messagebox.showerror = mb_showerror
    assert shown and app.db.patients()[0]['birth_date'] == '1990-02-03'
    d.win.destroy()
