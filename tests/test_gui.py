"""Smoke test of the GUI on a temporary database."""
import shutil
import sys
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture
def app(tmp_path, monkeypatch):
    import spirometer_gui
    monkeypatch.setattr(spirometer_gui, 'CONFIG_FILE', tmp_path / 'config.json')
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
    assert 'no patient' in app.pred_note.get()
    assert len(app.figure.axes) == 2
    assert len(app.long_figure.axes) == 4


def test_gui_assign_and_prediction(app):
    pid = app.db.add_patient(name='Test Person', birth_date='1984-01-01', sex='male',
                             height_cm=180)
    app.db.assign_to_visit(app.selected_ids(), app.db.add_visit(pid, '2024-01-02 03:00'))
    app.show_patient(pid)
    app.root.update()
    assert app.current_patient()['id'] == pid and len(app.rows) == 1
    # the visit row is selected and stands for its measurement
    assert app.tree.selection() == ('v1',) and app.selected_ids() == [app.rows[0]['id']]
    app.tree.selection_set(app.tree.get_children(app.tree.get_children()[0])[0])  # one blow
    app.root.update()
    rows = table(app)
    assert rows['FVC'][4] != '-' and rows['FEV1'][5] != '-'
    assert app.pred_note.get().startswith('Predicted values: NHANES III')
    app.eq_var.set('ECCS 1993')
    app.show_selected()
    assert table(app)['FVC'][4] != rows['FVC'][4]


def test_patients_dialog_creates_patient(app):
    import spirometer_gui
    d = spirometer_gui.PatientsDialog(app)
    d.vars['name'].set('New Patient')
    d.vars['birth_date'].set('1990-02-03')
    d.vars['sex'].set('female')
    d.save()
    assert [p['name'] for p in app.db.patients()] == ['New Patient']
    assert 'New Patient (#1)' in app.work_patient['values']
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


def test_assign_dialog_creates_visit(app):
    import spirometer_gui
    pid = app.db.add_patient(name='Test Person')
    app.refresh()
    ids = app.selected_ids()
    d = spirometer_gui.AssignDialog(app, ids, '2024-01-02 03:04')
    assert d.visit_box.current() == 0  # new visit
    d.ok()
    (v,) = app.db.visits(pid)
    assert v['visit_time'] == '2024-01-02 03:04:00' and v['n'] == 1
    # second dialog offers the existing visit
    d = spirometer_gui.AssignDialog(app, ids, '2024-01-02 03:04')
    assert len(d.visit_box['values']) == 2
    d.win.destroy()


def test_tick_and_assign_to_visit(app):
    import spirometer_gui
    d = spirometer_gui.PatientsDialog(app, new=True)
    d.vars['name'].set('Test Person')
    d.save()  # a new patient becomes the patient of the visit
    d.win.destroy()
    assert app.work_patient.get() == 'Test Person (#1)'
    mid = app.rows[0]['id']
    app.tree.selection_set(f'm{mid}')
    app._toggle_check(None)
    assert app.visit_time_var.get() == app.rows[0]['test_time'][:16]  # earliest ticked blow
    app.visit_time_var.set('2024-01-02 03:00')
    assert app.checked == {mid} and app.tree.set(f'm{mid}', 'check') == '[x]'
    app.assign_checked()
    (v,) = app.db.visits(1)
    assert v['visit_time'] == '2024-01-02 03:00:00' and v['n'] == 1 and not app.checked
    assert app.db.visit_at(1, '2024-01-02 03:00') == v['id']  # same time = same visit
    # assigned blows leave the Downloaded tab; the Patients tab shows the patient
    assert app.on_patients_tab() and app.current_patient()['id'] == 1
    assert app.tree.get_children() == (f'v{v["id"]}',)
    app.side.select(0)
    app.root.update()
    assert app.rows == [] and app.dl_tree.get_children() == ()


def test_window_geometry_is_remembered(app):
    import tkinter as tk
    win = tk.Toplevel(app.root)
    app.place(win, 'patients', 900, 500)
    win.geometry('700x400+10+20')
    app.root.update()
    win.destroy()
    app.save_geometries()
    assert app.db.get_setting('geometry_patients').startswith('700x400+10+20')
    win = tk.Toplevel(app.root)
    app.place(win, 'patients', 900, 500)  # reopened at the remembered place
    app.root.update()
    assert win.geometry().startswith('700x400')
    win.destroy()


def test_equation_changes_visit_table(app):
    pid = app.db.add_patient(name='P', birth_date='1984-01-01', sex='male', height_cm=180)
    app.db.assign_to_visit(app.selected_ids(), app.db.add_visit(pid, '2024-01-02 03:00'))
    app.show_patient(pid)  # the visit row is selected: overlay with its own table
    app.root.update()

    def fvc_pred():
        t = app.figure.axes[2].tables[0]
        return t[1, 4].get_text().get_text()  # FVC row, Pred column (one blow)
    first = fvc_pred()
    app.eq_var.set('ECCS 1993')
    app.show_selected()
    assert first != '-' and fvc_pred() != first


def test_about_and_config(app, tmp_path, monkeypatch):
    import spirometer_gui
    shown = []
    monkeypatch.setattr(spirometer_gui.messagebox, 'showinfo', lambda *a, **k: shown.append(a))
    app.about()
    assert f'Database version {spirometer_gui.spirometer_db.SCHEMA_VERSION}' in shown[0][1]
    assert spirometer_gui.load_config()['database'] == str(app.db_path.resolve())


def test_input_validators():
    import spirometer_gui as g
    ok = {'host': 'smtp.example.org', 'port': '465', 'security': 'ssl', 'user': 'u',
          'sender': 'a@example.org'}
    assert g.validate_smtp(ok) == ''
    for bad in ({'port': '0'}, {'port': 'x'}, {'host': ''}, {'host': 'a b'},
                {'security': 'tls'}, {'sender': 'bad'}, {'sender': '', 'user': 'u'}):
        assert g.validate_smtp({**ok, **bad})
    msg = {'to': ' a@b.cz; c@d.org ', 'subject': 'S', 'body': ''}
    assert g.validate_message(msg) == '' and msg['to'] == 'a@b.cz, c@d.org'
    assert g.validate_message({'to': 'x', 'subject': 'S', 'body': ''})
    assert g.validate_message({'to': 'a@b.cz', 'subject': '', 'body': ''})


def test_friendly_errors():
    import smtplib
    import spirometer_gui as g
    assert 'open in another program' in g.friendly_error(PermissionError(13, 'x', 'r.pdf'))
    assert 'app password' in g.friendly_error(smtplib.SMTPAuthenticationError(535, b'no'))
    assert g.friendly_error(ValueError('bad input')) == 'bad input'


def test_callback_error_is_reported_not_fatal(app, monkeypatch):
    import spirometer_gui
    shown = []
    monkeypatch.setattr(spirometer_gui.messagebox, 'showerror', lambda *a, **k: shown.append(a))
    try:
        raise PermissionError(13, 'denied', 'report.pdf')
    except PermissionError as exc:
        app._on_error(type(exc), exc, exc.__traceback__)
    assert 'report.pdf' in shown[0][1]


@pytest.mark.skipif(sys.platform != 'win32', reason='Simple MAPI is Windows only')
def test_email_report_via_mapi(app, monkeypatch):
    import spirometer_gui
    pid = app.db.add_patient(name='P', email='p@example.org')
    app.db.assign_to_visit(app.selected_ids(), app.db.add_visit(pid, '2024-01-02 03:00'))
    app.show_patient(pid)
    app.root.update()
    app.db.set_setting('smtp_method', 'mapi')
    sent = []
    monkeypatch.setattr(spirometer_gui.rep, 'send_mapi',
                        lambda to, subject, body, files, hwnd: sent.append(
                            (to, files[0].read_bytes()[:4])) or True)
    app.email_report()
    assert sent == [('p@example.org', b'%PDF')]
    assert spirometer_gui.validate_smtp({'method': 'mapi', 'host': '', 'port': '',
                                         'security': '', 'user': '', 'sender': ''}) == ''


def test_pdf_preview_opens_temporary_file(app, monkeypatch):
    import spirometer_gui
    pid = app.db.add_patient(name='P / Q')  # characters not allowed in file names
    app.db.assign_to_visit(app.selected_ids(), app.db.add_visit(pid, '2024-01-02 03:00'))
    app.show_patient(pid)
    opened = []
    monkeypatch.setattr(spirometer_gui, 'open_with_system', opened.append)
    app.pdf_preview()
    (pdf,) = opened
    assert pdf.read_bytes().startswith(b'%PDF') and pdf.name.startswith('spirometry-P___Q-')
    assert pdf.parent in app.temp_dirs  # removed on exit
