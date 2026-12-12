#!/usr/bin/env python3
"""
Longitudinal analysis, PDF report and e-mail for one patient.

Longitudinal values use the best result of each day (largest FVC, largest FEV1,
largest PEF over all blows of that day, as ATS/ERS recommend for a session);
FEV1/FVC of the day is best FEV1 / best FVC. The trend is a least-squares line
over the daily values, reported as change per year.
"""

import smtplib
import statistics
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path

import matplotlib
import matplotlib.style
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure

import spirometer_parse as sp
from spirometer_db import age_at

LONG_PARAMS = [('fvc', 'FVC', 'L'), ('fev1', 'FEV1', 'L'),
               ('fev1_fvc', 'FEV1/FVC', '%'), ('pef', 'PEF', 'L/s')]
MIN_TREND_DAYS = 3


def _day(row) -> str:
    return row['test_time'][:10]


def daily_best(rows) -> list:
    """[{'date': 'YYYY-MM-DD', 'fvc', 'fev1', 'fev1_fvc', 'pef', 'n'}] sorted by date."""
    days = {}
    for r in rows:
        days.setdefault(_day(r), []).append(r)
    out = []
    for d in sorted(days):
        rs = days[d]
        best = {k: max((r[k] for r in rs if r[k] is not None), default=None)
                for k in ('fvc', 'fev1', 'pef')}
        ratio = best['fev1'] / best['fvc'] * 100 if best['fvc'] and best['fev1'] else None
        out.append({'date': d, 'n': len(rs), 'fev1_fvc': ratio, **best})
    return out


def _years(d: str, d0: str) -> float:
    return (date.fromisoformat(d) - date.fromisoformat(d0)).days / 365.25


def trend(days: list, key: str):
    """(slope per year, intercept at the first day) or None if too few days."""
    pts = [(_years(x['date'], days[0]['date']), x[key]) for x in days if x[key] is not None]
    if len(pts) < MIN_TREND_DAYS or len({p[0] for p in pts}) < 2:
        return None
    slope, intercept = statistics.linear_regression([p[0] for p in pts], [p[1] for p in pts])
    return slope, intercept


def predicted(patient, row, equation: str):
    """Predicted {'fvc', 'fev1'} for the measurement or None if patient data are missing."""
    if patient is None:
        return None
    age = age_at(patient['birth_date'], row['test_time'])
    height = patient['height_cm'] or row['height_cm']
    if not age or not height or not patient['sex']:
        return None
    return sp.compute_predicted(age, height, patient['sex'] == 'male', equation,
                                patient['ethnicity'] or 'white')


def summary(days: list) -> list:
    """Rows (label, unit, first, last, change, slope per year or None)."""
    out = []
    for key, label, unit in LONG_PARAMS:
        vals = [x for x in days if x[key] is not None]
        if not vals:
            continue
        t = trend(days, key)
        out.append((label, unit, vals[0][key], vals[-1][key], vals[-1][key] - vals[0][key],
                    t[0] if t else None))
    return out


def draw_longitudinal(fig, rows, patient=None, equation='nhanes') -> None:
    """2 x 2 panels: all blows (light), daily best (line) and trend (dashed)."""
    fig.clear()
    with matplotlib.style.context('default'):
        fig.set_facecolor('white')
        if not rows:
            fig.text(0.5, 0.5, 'No measurements', ha='center', va='center')
            return
        days = daily_best(rows)
        d0 = days[0]['date']
        when = [datetime.strptime(r['test_time'], '%Y-%m-%d %H:%M:%S') for r in rows]
        day_dt = [datetime.fromisoformat(x['date']) for x in days]
        axes = fig.subplots(2, 2, sharex=True)
        for ax, (key, label, unit) in zip(axes.flat, LONG_PARAMS):
            ax.plot(when, [r[key] for r in rows], 'o', ms=3, color='#9ecae1', label='all blows')
            ax.plot(day_dt, [x[key] for x in days], 'o-', color='#0072B2', label='best of day')
            t = trend(days, key)
            if t:
                ys = [t[1] + t[0] * _years(x['date'], d0) for x in days]
                ax.plot(day_dt, ys, '--', color='#D55E00',
                        label=f'trend {t[0]:+.2f} {unit}/year')
            if key in ('fvc', 'fev1') and patient is not None:
                pred = [(datetime.strptime(r['test_time'][:10], '%Y-%m-%d'),
                         (predicted(patient, r, equation) or {}).get(key)) for r in rows]
                pred = [p for p in pred if p[1] is not None]
                if pred:
                    ax.plot(*zip(*pred), '-', color='#009E73', lw=1, label='predicted')
            ax.set_title(label)
            ax.set_ylabel(unit)
            ax.grid(True, alpha=0.3)
            ax.legend(fontsize=7, loc='best')
        fig.autofmt_xdate()
        title = patient['name'] if patient is not None else 'Measurements'
        fig.suptitle(f'{title} - longitudinal ({len(days)} days, {len(rows)} blows)')


def build_pdf(path, patient, rows, selected_ids=(), equation='nhanes') -> None:
    """PDF: summary page, longitudinal page, one page per selected measurement."""
    path = Path(path)
    selected = [r for r in rows if r['id'] in set(selected_ids)]
    with matplotlib.rc_context({'pdf.fonttype': 42}), PdfPages(path) as pdf:
        pdf.savefig(_summary_page(patient, rows, equation))
        fig = Figure(figsize=(11.69, 8.27))
        draw_longitudinal(fig, rows, patient, equation)
        pdf.savefig(fig)
        for r in selected:
            tr = sp.parse_dt_bytes(r['dt'])['triplets']
            fig = Figure(figsize=(15, 8))
            with matplotlib.rc_context():  # draw_figure changes global style
                sp.draw_figure(fig, tr, sp.compute_params(tr), f'Measurement {r["test_time"]}')
            pdf.savefig(fig, facecolor=fig.get_facecolor())
        info = pdf.infodict()
        info['Title'] = f'Spirometry report - {patient["name"] if patient is not None else ""}'
        info['Creator'] = 'Spirometer CONTEC SP80B tools'


def _summary_page(patient, rows, equation) -> Figure:
    fig = Figure(figsize=(8.27, 11.69))
    with matplotlib.style.context('default'):
        fig.set_facecolor('white')
        y = 0.95
        fig.text(0.08, y, 'Spirometry report', fontsize=18, weight='bold')
        y -= 0.035
        fig.text(0.08, y, f'Created {datetime.now():%Y-%m-%d %H:%M}   Device: CONTEC SP80B   '
                          f'Predicted values: {equation.upper()}', fontsize=8, color='#555555')
        y -= 0.04
        if patient is not None:
            age = age_at(patient['birth_date'], f'{date.today():%Y-%m-%d}')
            lines = [f'Patient: {patient["name"]}',
                     f'Birth date: {patient["birth_date"] or "-"}'
                     + (f' (age {age:.0f})' if age else ''),
                     f'Sex: {patient["sex"] or "-"}   Height: {patient["height_cm"] or "-"} cm   '
                     f'Ethnicity: {patient["ethnicity"]}']
            for line in lines:
                fig.text(0.08, y, line, fontsize=10)
                y -= 0.022
        y -= 0.02
        days = daily_best(rows)
        fig.text(0.08, y, 'Trend (best value of each day)', fontsize=12, weight='bold')
        y -= 0.02
        if days:
            fig.text(0.08, y, f'First day {days[0]["date"]}, last day {days[-1]["date"]}, '
                              f'{len(days)} days', fontsize=8)
            y -= 0.012
        cells = [[lab, unit, f'{a:.2f}', f'{b:.2f}', f'{c:+.2f}',
                  f'{s:+.2f}' if s is not None else f'< {MIN_TREND_DAYS} days']
                 for lab, unit, a, b, c, s in summary(days)]
        if cells:
            h = 0.022 * (len(cells) + 1)
            ax = fig.add_axes([0.08, y - h, 0.84, h])
            ax.axis('off')
            ax.table(cellText=cells, colLabels=['Parameter', 'Unit', 'First day', 'Last day',
                                                'Change', 'Per year'],
                     loc='upper left', cellLoc='right').auto_set_font_size(False)
            y -= h + 0.03
        fig.text(0.08, y, 'Measurements (values computed by the device)', fontsize=12,
                 weight='bold')
        y -= 0.025
        row_h = 0.018
        fit = max(int((y - 0.07) / row_h) - 1, 0)  # rows that fit above the footer
        cells = []
        for r in rows[-fit:] if fit else []:
            p = predicted(patient, r, equation)
            pct = (lambda k: f'{r[k] / p[k] * 100:.0f}' if p and r[k] else '-')
            cells.append([r['test_time'][:16], _f(r['fvc']), pct('fvc'), _f(r['fev1']),
                          pct('fev1'), _f(r['fev1_fvc'], 1), _f(r['pef'])])
        if cells:
            h = row_h * (len(cells) + 1)
            ax = fig.add_axes([0.08, y - h, 0.84, h])
            ax.axis('off')
            t = ax.table(cellText=cells, colLabels=['Date', 'FVC L', '% pred', 'FEV1 L', '% pred',
                                                     'FEV1/FVC %', 'PEF L/s'],
                         loc='upper left', cellLoc='right')
            t.auto_set_font_size(False)
            t.set_fontsize(7)
        if len(cells) < len(rows):
            fig.text(0.08, 0.035, f'Only the last {len(cells)} of {len(rows)} measurements are '
                                  'listed; all are in the trend.', fontsize=7)
        fig.text(0.08, 0.015, 'Not a medical device output; for information only.',
                 fontsize=7, color='#777777')
    return fig


def _f(v, digits=2) -> str:
    return '-' if v is None else f'{v:.{digits}f}'


def send_email(settings: dict, password: str, to: str, subject: str, body: str,
               attachment: Path) -> None:
    """Send the report over SMTP.

    settings: host, port, security ('ssl' or 'starttls'), user, sender.
    The password is passed in by the caller and never stored.
    """
    msg = EmailMessage()
    msg['From'] = settings['sender'] or settings['user']
    msg['To'] = to
    msg['Subject'] = subject
    msg.set_content(body)
    attachment = Path(attachment)
    msg.add_attachment(attachment.read_bytes(), maintype='application', subtype='pdf',
                       filename=attachment.name)
    port = int(settings['port'])
    if settings['security'] == 'ssl':
        server = smtplib.SMTP_SSL(settings['host'], port, timeout=30)
    else:
        server = smtplib.SMTP(settings['host'], port, timeout=30)
        server.starttls()
    with server:
        if settings['user']:
            server.login(settings['user'], password)
        server.send_message(msg)
