"""Tests of longitudinal analysis, PDF report and e-mail composition."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import spirometer_db as sdb  # noqa: E402
import spirometer_parse as sp  # noqa: E402
import spirometer_report as rep  # noqa: E402

DT = (ROOT / 'examples' / 'sample.dt').read_bytes()


def row(t, fvc, fev1, pef=5.0):
    return {'id': hash(t), 'test_time': t, 'fvc': fvc, 'fev1': fev1, 'pef': pef,
            'fev1_fvc': fev1 / fvc * 100, 'height_cm': 180, 'dt': DT}


def test_daily_best_takes_largest_values_of_a_day():
    rows = [row('2024-01-01 10:00:00', 4.0, 3.0), row('2024-01-01 10:05:00', 4.2, 2.9),
            row('2024-01-02 10:00:00', 4.1, 3.1)]
    days = rep.daily_best(rows)
    assert [d['date'] for d in days] == ['2024-01-01', '2024-01-02']
    assert days[0]['fvc'] == 4.2 and days[0]['fev1'] == 3.0 and days[0]['n'] == 2
    assert days[0]['fev1_fvc'] == pytest.approx(3.0 / 4.2 * 100)


def test_trend_slope_per_year():
    # FVC falls exactly 0.1 L per 365.25 days
    days = [{'date': d, 'fvc': v} for d, v in
            (('2020-01-01', 4.0), ('2020-12-31', 3.9), ('2021-12-31', 3.8))]
    slope, intercept = rep.trend(days, 'fvc')
    assert slope == pytest.approx(-0.1, abs=0.002) and intercept == pytest.approx(4.0, abs=0.01)
    assert rep.trend(days[:2], 'fvc') is None  # too few days


def test_pdf_report(tmp_path):
    db = sdb.Database(tmp_path / 'r.db')
    pid = db.add_patient(name='Test Person', birth_date='1980-01-01', sex='male', height_cm=180)
    for i, t in enumerate(('2024-01-01 10:00:00', '2024-03-01 10:00:00', '2024-06-01 10:00:00')):
        db.add_measurement(datetime.fromisoformat(t), DT, {'FVC': 4 + i / 10, 'FEV1': 3.0,
                                                          'FEV1/FVC': 75, 'PEF': 6.0}, 'test')
    db.add_measurement(datetime(2024, 6, 1, 10, 2), DT, {'FVC': 4.3, 'FEV1': 3.1}, 'test')
    ms = db.measurements()
    for when, group in (('2024-01-01 10:00', ms[:1]), ('2024-03-01 10:00', ms[1:2]),
                        ('2024-06-01 10:00', ms[2:])):
        db.assign_to_visit([m['id'] for m in group], db.add_visit(pid, when))
    rows = db.measurements(patient_id=pid)
    assert [d['n'] for d in rep.daily_best(rows)] == [1, 1, 2]
    out = tmp_path / 'report.pdf'
    # last visit with two blows: summary, one overlay page, longitudinal, two detail pages
    rep.build_pdf(out, db.patient(pid), rows, [r['id'] for r in rows[-2:]])
    data = out.read_bytes()
    assert data.startswith(b'%PDF') and data.count(b'/Type /Page') - data.count(b'/Type /Pages') == 5
    db.close()


def test_send_email_builds_message(tmp_path, monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent['server'] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def login(self, user, password):
            sent['login'] = (user, password)

        def send_message(self, msg):
            sent['msg'] = msg

    monkeypatch.setattr(rep.smtplib, 'SMTP_SSL', FakeSMTP)
    pdf = tmp_path / 'r.pdf'
    pdf.write_bytes(b'%PDF-1.4 test')
    rep.send_email({'host': 'smtp.example.org', 'port': '465', 'security': 'ssl',
                    'user': 'u', 'sender': 'a@example.org'}, 'secret', 'b@example.org',
                   'Subject', 'Body', [pdf])
    msg = sent['msg']
    assert sent['server'] == ('smtp.example.org', 465) and sent['login'] == ('u', 'secret')
    assert msg['To'] == 'b@example.org'
    (att,) = list(msg.iter_attachments())
    assert att.get_filename() == 'r.pdf' and att.get_content() == b'%PDF-1.4 test'


def test_repeatability():
    rows = [{'fvc': 4.00, 'fev1': 3.00}, {'fvc': 4.10, 'fev1': 3.20}, {'fvc': None, 'fev1': None}]
    r = rep.repeatability(rows)
    assert r['fvc'] == pytest.approx(0.10) and r['fev1'] == pytest.approx(0.20)
    assert rep.repeatability(rows[:1]) == {'fvc': None, 'fev1': None}


def test_overlay_draws_every_blow():
    from matplotlib.figure import Figure
    rows = [{'dt': DT, 'test_time': f'2024-01-01 10:0{i}:00', 'fvc': 4.0 + i / 10, 'fev1': 3.0,
             'fev1_fvc': 75.0, 'pef': 6.0, 'fef25': 5.0, 'fef50': 3.5, 'fef75': 1.5,
             'fef2575': 3.0} for i in range(3)]
    fig = Figure()
    rep.draw_overlay(fig, rows)
    fv, vt, tab = fig.axes[:3]
    assert len(fv.lines) == 3 and len(vt.get_legend().get_texts()) == 3
    t = tab.tables[0]
    labels = [t[r, 0].get_text().get_text() for r in range(1, len(rep.TABLE_PARAMS) + 1)]
    assert labels == ['FVC', 'FEV1', 'FEV1/FVC', 'PEF', 'FEF25', 'FEF50', 'FEF75', 'FEF25-75']
    assert t[0, 5].get_text().get_text() == 'Best' and t[1, 5].get_text().get_text() == '4.20'


def test_export_csv(tmp_path):
    import csv
    row = {'id': 7, 'test_time': '2024-01-01 10:00:00', 'patient_id': 1, 'height_cm': 180.0,
           'weight_kg': 80.0, 'dt': DT, 'source': 'test',
           **{k: 1.0 for k in rep.DEVICE_KEYS}}
    m, c = rep.export_csv(tmp_path, [row], {1: 'Test Person'})
    (mrow,) = list(csv.DictReader(open(m, encoding='utf-8')))
    assert mrow['patient'] == 'Test Person' and float(mrow['curve_fvc']) > 0
    pts = list(csv.DictReader(open(c, encoding='utf-8')))
    assert len(pts) == int(mrow['n_points']) == sp.parse_dt_bytes(DT)['n_points']
    assert {p['measurement_id'] for p in pts} == {'7'}


def fake_mapi(monkeypatch, code=0):
    calls = []

    def send(session, hwnd, msg_ref, flags, reserved):
        m = msg_ref._obj
        calls.append({
            'hwnd': hwnd, 'flags': flags, 'subject': m.lpszSubject, 'body': m.lpszNoteText,
            'to': [m.lpRecips[i].lpszAddress for i in range(m.nRecipCount)],
            'files': [m.lpFiles[i].lpszPathName for i in range(m.nFileCount)]})
        return code
    monkeypatch.setattr(rep, '_mapi_send_mail', lambda: send)
    return calls


def test_send_mapi_builds_message(tmp_path, monkeypatch):
    calls = fake_mapi(monkeypatch)
    pdf = tmp_path / 'r.pdf'
    pdf.write_bytes(b'%PDF')
    assert rep.send_mapi('a@b.cz; c@d.org', 'Subj', 'Body', [pdf], 123) is True
    (c,) = calls
    assert c['to'] == ['SMTP:a@b.cz', 'SMTP:c@d.org'] and c['files'] == [str(pdf.resolve())]
    assert (c['subject'], c['body'], c['hwnd'], c['flags']) == ('Subj', 'Body', 123, 0x9)


def test_send_mapi_without_recipient_and_errors(tmp_path, monkeypatch):
    calls = fake_mapi(monkeypatch)
    rep.send_mapi('', 'S', 'B', [])
    assert calls[0]['to'] == [] and calls[0]['files'] == []
    fake_mapi(monkeypatch, code=1)
    assert rep.send_mapi('a@b.cz', 'S', 'B', []) is False  # cancelled by the user
    fake_mapi(monkeypatch, code=2)
    with pytest.raises(RuntimeError, match='MAPI code 2'):
        rep.send_mapi('a@b.cz', 'S', 'B', [])


def test_best_values_ats_ers():
    rows = [{'fvc': 4.0, 'fev1': 3.5, 'pef': 7.0, 'fef25': 1, 'fef50': 1, 'fef75': 1, 'fef2575': 1},
            {'fvc': 4.3, 'fev1': 3.0, 'pef': 6.0, 'fef25': 2, 'fef50': 2, 'fef75': 2, 'fef2575': 2},
            {'fvc': 4.2, 'fev1': 3.4, 'pef': 6.5, 'fef25': 3, 'fef50': 3, 'fef75': 3, 'fef2575': 3}]
    b = rep.best_values(rows)
    assert (b['fvc'], b['fev1'], b['pef']) == (4.3, 3.5, 7.0)  # largest of all blows
    assert b['fev1_fvc'] == pytest.approx(3.5 / 4.3 * 100)
    assert b['fef50'] == 3  # from the blow with the largest FVC + FEV1 (4.2 + 3.4)
