"""Tests of longitudinal analysis, PDF report and e-mail composition."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import spirometer_db as sdb  # noqa: E402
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
    db.assign([m['id'] for m in db.measurements()], pid)
    rows = db.measurements(patient_id=pid)
    out = tmp_path / 'report.pdf'
    rep.build_pdf(out, db.patient(pid), rows, [rows[-1]['id']])
    data = out.read_bytes()
    assert data.startswith(b'%PDF') and data.count(b'/Type /Page') - data.count(b'/Type /Pages') == 3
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
                   'Subject', 'Body', pdf)
    msg = sent['msg']
    assert sent['server'] == ('smtp.example.org', 465) and sent['login'] == ('u', 'secret')
    assert msg['To'] == 'b@example.org'
    (att,) = list(msg.iter_attachments())
    assert att.get_filename() == 'r.pdf' and att.get_content() == b'%PDF-1.4 test'
