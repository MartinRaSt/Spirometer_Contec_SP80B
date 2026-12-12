#!/usr/bin/env python3
"""
Longitudinal analysis, PDF report and e-mail for one patient.

Longitudinal values use the best result of each day (largest FVC, largest FEV1,
largest PEF over all blows of that day, as ATS/ERS recommend for a session);
measurements of a visit count for the day of the visit. FEV1/FVC of the day is
best FEV1 / best FVC. The trend is a least-squares line
over the daily values, reported as change per year.
"""

import csv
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

# Okabe-Ito, colour-blind safe
COLORS = ['#0072B2', '#D55E00', '#009E73', '#CC79A7', '#E69F00', '#56B4E9', '#000000', '#F0E442']
REPEATABILITY_L = 0.150  # ATS/ERS 2019: two largest FVC (and FEV1) within 0.150 L
LONG_PARAMS = [('fvc', 'FVC', 'L'), ('fev1', 'FEV1', 'L'),
               ('fev1_fvc', 'FEV1/FVC', '%'), ('pef', 'PEF', 'L/s')]
MIN_TREND_DAYS = 3
EQUATION_NAMES = {'nhanes': 'NHANES III', 'eccs': 'ECCS 1993', 'knudson': 'Knudson 1983'}


def _day(row) -> str:
    visit = row['visit_time'] if 'visit_time' in row.keys() else None
    return (visit or row['test_time'])[:10]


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


def repeatability(rows) -> dict:
    """Difference between the two largest FVC and the two largest FEV1 (None if < 2)."""
    out = {}
    for key in ('fvc', 'fev1'):
        vals = sorted((r[key] for r in rows if r[key] is not None), reverse=True)
        out[key] = vals[0] - vals[1] if len(vals) >= 2 else None
    return out


TABLE_PARAMS = [('fvc', 'FVC', 'L'), ('fev1', 'FEV1', 'L'), ('fev1_fvc', 'FEV1/FVC', '%'),
                ('pef', 'PEF', 'L/s'), ('fef25', 'FEF25', 'L/s'), ('fef50', 'FEF50', 'L/s'),
                ('fef75', 'FEF75', 'L/s'), ('fef2575', 'FEF25-75', 'L/s')]


def best_values(rows) -> dict:
    """Best values of a session (ATS/ERS 2019).

    Largest FVC, FEV1 and PEF of all blows; FEV1/FVC = best FEV1 / best FVC; the flows
    FEF25..FEF25-75 come from the best test (largest FVC + FEV1).
    """
    best = {k: max((r[k] for r in rows if r[k] is not None), default=None)
            for k in ('fvc', 'fev1', 'pef')}
    best['fev1_fvc'] = (best['fev1'] / best['fvc'] * 100
                        if best['fvc'] and best['fev1'] is not None else None)
    complete = [r for r in rows if r['fvc'] is not None and r['fev1'] is not None]
    top = max(complete, key=lambda r: r['fvc'] + r['fev1']) if complete else None
    for k in ('fef25', 'fef50', 'fef75', 'fef2575'):
        best[k] = top[k] if top is not None else None
    return best


def draw_overlay(fig, rows, patient=None, heading=None, equation='nhanes') -> None:
    """Flow-Volume and Volume-Time of one or more measurements in one plot, values below."""
    fig.clear()
    with matplotlib.style.context('default'):
        fig.set_facecolor('white')
        if not rows:
            fig.text(0.5, 0.5, 'No measurement selected', ha='center', va='center')
            return
        gs = fig.add_gridspec(2, 2, height_ratios=[2.5, 1.5], hspace=0.28, wspace=0.22,
                              left=0.06, right=0.98, top=0.88, bottom=0.02)
        ax_fv, ax_vt = fig.add_subplot(gs[0, 0]), fig.add_subplot(gs[0, 1])
        for i, r in enumerate(rows):
            tr = sp.parse_dt_bytes(r['dt'])['triplets']
            par = sp.compute_params(tr)
            c = COLORS[i % len(COLORS)]
            label = f'{i + 1}: {r["test_time"][11:19]}'
            ax_fv.plot([t[2] for t in tr], [t[0] for t in tr], color=c, lw=1.4, label=label)
            ax_vt.plot(par['times_z'], [t[2] for t in tr], color=c, lw=1.4, label=label)
        ax_fv.set(title='Flow - Volume', xlabel='Volume (L)', ylabel='Flow (L/s)')
        ax_vt.set(title='Volume - Time', xlabel='Time (s)', ylabel='Volume (L)')
        ax_vt.axvline(1.0, color='#777777', lw=0.8, ls='--')
        for ax in (ax_fv, ax_vt):
            ax.set_ylim(bottom=0)
            ax.grid(True, alpha=0.3)
            ax.legend(fontsize=8, loc='upper right')
        ax_fv.set_xlim(left=0)

        # parameters as rows, blows as columns (as in clinical spirometry reports)
        best = best_values(rows)
        pred = predicted(patient, rows[0], equation) or {}
        header = ['Parameter', 'Unit'] + [f'{i + 1}: {r["test_time"][11:16]}'
                                          for i, r in enumerate(rows)] + ['Best', 'Pred', '% Pred']
        cells = []
        for key, label, unit in TABLE_PARAMS:
            digits = 1 if key == 'fev1_fvc' else 2
            p = pred.get(key)
            pct = best[key] / p * 100 if p and best[key] is not None else None
            cells.append([label, unit] + [_f(r[key], digits) for r in rows]
                         + [_f(best[key], digits), _f(p), _f(pct, 0)])
        ax_t = fig.add_subplot(gs[1, :])
        ax_t.axis('off')
        n = len(rows)
        widths = [0.11, 0.06] + [0.55 / n] * n + [0.09, 0.09, 0.1]
        t = ax_t.table(cellText=cells, colLabels=header, loc='upper center', cellLoc='right',
                       colWidths=widths)
        t.auto_set_font_size(False)
        t.set_fontsize(8)
        t.scale(1, 1.15)
        for i in range(n):  # blow columns in the colour of their curve
            t[0, i + 2].set_facecolor(COLORS[i % len(COLORS)])
            t[0, i + 2].get_text().set_color('white')
        for row in range(len(cells) + 1):
            t[row, 0].get_text().set_ha('left')
            t[row, n + 2].set_text_props(weight='bold')

        who = f'{patient["name"]} - ' if patient is not None else ''
        title = (f'{who}{heading or f"{len(rows)} measurement(s)"}, values computed by the device, '
                 f'predicted: {EQUATION_NAMES.get(equation, equation)}')
        rep_ = repeatability(rows)
        if rep_['fvc'] is not None:
            ok = all(v is not None and v <= REPEATABILITY_L + 1e-9 for v in rep_.values())
            title += (f'\nRepeatability (two largest): dFVC {rep_["fvc"]:.3f} L, '
                      f'dFEV1 {rep_["fev1"]:.3f} L - '
                      f'{"meets" if ok else "does NOT meet"} ATS/ERS <= {REPEATABILITY_L:.3f} L')
        fig.suptitle(title, fontsize=11)


def build_pdf(path, patient, rows, selected_ids=(), equation='nhanes') -> None:
    """PDF: summary, the selected measurements of each visit in one plot, longitudinal,
    one page per selected measurement."""
    path = Path(path)
    selected = [r for r in rows if r['id'] in set(selected_ids)]
    if not selected and rows:  # nothing selected: the last visit (or the last blow)
        last = rows[-1]
        key = last['visit_id'] if 'visit_id' in last.keys() else None
        selected = [r for r in rows if key is not None and r['visit_id'] == key] or [last]
    visits = {}
    for r in selected:
        visits.setdefault(r['visit_time'] if 'visit_time' in r.keys() else None, []).append(r)
    with matplotlib.rc_context({'pdf.fonttype': 42}), PdfPages(path) as pdf:
        pdf.savefig(_summary_page(patient, rows, equation))
        for when, group in visits.items():
            fig = Figure(figsize=(11.69, 8.27))
            draw_overlay(fig, group, patient,
                         f'visit {when[:16]}, {len(group)} blow(s)' if when else None, equation)
            pdf.savefig(fig)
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
                          pct('fev1'), _f(r['fev1_fvc'], 1), _f(r['pef']), _f(r['fef25']),
                          _f(r['fef50']), _f(r['fef75']), _f(r['fef2575'])])
        if cells:
            h = row_h * (len(cells) + 1)
            ax = fig.add_axes([0.08, y - h, 0.84, h])
            ax.axis('off')
            t = ax.table(cellText=cells, colLabels=['Date', 'FVC L', '% pred', 'FEV1 L', '% pred',
                                                     'FEV1/FVC', 'PEF L/s', 'FEF25', 'FEF50',
                                                     'FEF75', 'FEF25-75'],
                         colWidths=[0.17] + [0.083] * 10, loc='upper left', cellLoc='right')
            t.auto_set_font_size(False)
            t.set_fontsize(7)
        if len(cells) < len(rows):
            fig.text(0.08, 0.035, f'Only the last {len(cells)} of {len(rows)} measurements are '
                                  'listed; all are in the trend.', fontsize=7)
        fig.text(0.08, 0.015, 'Not a medical device output; for information only.',
                 fontsize=7, color='#777777')
    return fig


DEVICE_KEYS = ['fvc', 'fev1', 'fev1_fvc', 'pef', 'fef25', 'fef50', 'fef75', 'fef2575']
CURVE_KEYS = ['fvc', 'fev1', 'fev1_fvc_pct', 'pef', 'fef25', 'fef50', 'fef75', 'fef2575']


def export_csv(folder, rows, patient_names=None) -> tuple:
    """Write measurements.csv (one row per measurement) and curves.csv (one row per point).

    measurements.csv: device values (device_*) and values computed from the curve (curve_*).
    curves.csv: time_s starts at the back-extrapolated time zero (as in the plots),
    time_raw_s is the device time.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    names = patient_names or {}
    m_path, c_path = folder / 'measurements.csv', folder / 'curves.csv'
    with open(m_path, 'w', newline='', encoding='utf-8') as fm, \
            open(c_path, 'w', newline='', encoding='utf-8') as fc:
        wm, wc = csv.writer(fm), csv.writer(fc)
        wm.writerow(['measurement_id', 'test_time', 'visit_time', 'patient', 'height_cm',
                     'weight_kg', *[f'device_{k}' for k in DEVICE_KEYS],
                     *[f'curve_{k}' for k in CURVE_KEYS], 'n_points', 'source'])
        wc.writerow(['measurement_id', 'test_time', 'point', 'time_s', 'time_raw_s',
                     'volume_L', 'flow_L_s'])
        for r in rows:
            tr = sp.parse_dt_bytes(r['dt'])['triplets']
            par = sp.compute_params(tr)
            keys = r.keys()
            wm.writerow([r['id'], r['test_time'], r['visit_time'] if 'visit_time' in keys else '',
                         names.get(r['patient_id']) if 'patient_id' in keys else '',
                         r['height_cm'], r['weight_kg'], *[r[k] for k in DEVICE_KEYS],
                         *[None if par.get(k) is None else round(par[k], 4) for k in CURVE_KEYS],
                         len(tr), r['source']])
            for i, ((flow, t, vol), tz) in enumerate(zip(tr, par['times_z'])):
                wc.writerow([r['id'], r['test_time'], i, f'{tz:.4f}', f'{t:.4f}',
                             f'{vol:.3f}', f'{flow:.3f}'])
    return m_path, c_path


def _f(v, digits=2) -> str:
    return '-' if v is None else f'{v:.{digits}f}'


def send_email(settings: dict, password: str, to: str, subject: str, body: str,
               attachments) -> None:
    """Send the report over SMTP.

    settings: host, port, security ('ssl' or 'starttls'), user, sender.
    The password is passed in by the caller and never stored.
    """
    msg = EmailMessage()
    msg['From'] = settings['sender'] or settings['user']
    msg['To'] = to
    msg['Subject'] = subject
    msg.set_content(body)
    types = {'.pdf': ('application', 'pdf'), '.png': ('image', 'png')}
    for a in map(Path, attachments):
        main, sub = types[a.suffix.lower()]
        msg.add_attachment(a.read_bytes(), maintype=main, subtype=sub, filename=a.name)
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


# ── Simple MAPI (Windows): opens a new message in the default mail program ──────

MAPI_ERRORS = {
    1: 'cancelled in the mail program',
    2: 'the mail program reported a failure',
    3: 'login to the mail program failed',
    5: 'not enough memory',
    11: 'an attachment was not found',
    12: 'an attachment could not be opened',
    14: 'unknown recipient',
    15: 'bad recipient type',
    25: 'invalid recipient address',
}


def _mapi_send_mail():
    """MAPISendMailW from MAPI32.DLL (Windows 8 and newer)."""
    import ctypes
    try:
        return ctypes.WinDLL('mapi32.dll').MAPISendMailW
    except (OSError, AttributeError) as exc:
        raise RuntimeError('Simple MAPI is not available: no default mail program '
                           '(Outlook, Thunderbird, ...) is set up in Windows') from exc


def send_mapi(to: str, subject: str, body: str, attachments, parent_hwnd=0) -> bool:
    """Open a new message with the attachments in the default mail program.

    The user checks and sends it there. Returns False when the user cancelled.
    """
    import ctypes
    from ctypes import POINTER, Structure, c_size_t, c_ulong, c_void_p, c_wchar_p

    class RecipDesc(Structure):
        _fields_ = [('ulReserved', c_ulong), ('ulRecipClass', c_ulong),
                    ('lpszName', c_wchar_p), ('lpszAddress', c_wchar_p),
                    ('ulEIDSize', c_ulong), ('lpEntryID', c_void_p)]

    class FileDesc(Structure):
        _fields_ = [('ulReserved', c_ulong), ('flFlags', c_ulong), ('nPosition', c_ulong),
                    ('lpszPathName', c_wchar_p), ('lpszFileName', c_wchar_p),
                    ('lpFileType', c_void_p)]

    class Message(Structure):
        _fields_ = [('ulReserved', c_ulong), ('lpszSubject', c_wchar_p),
                    ('lpszNoteText', c_wchar_p), ('lpszMessageType', c_wchar_p),
                    ('lpszDateReceived', c_wchar_p), ('lpszConversationID', c_wchar_p),
                    ('flFlags', c_ulong), ('lpOriginator', POINTER(RecipDesc)),
                    ('nRecipCount', c_ulong), ('lpRecips', POINTER(RecipDesc)),
                    ('nFileCount', c_ulong), ('lpFiles', POINTER(FileDesc))]

    MAPI_TO, MAPI_LOGON_UI, MAPI_DIALOG = 1, 0x1, 0x8
    addresses = [a.strip() for a in to.replace(';', ',').split(',') if a.strip()]
    recips = (RecipDesc * max(len(addresses), 1))()
    for r, a in zip(recips, addresses):
        r.ulRecipClass, r.lpszName, r.lpszAddress = MAPI_TO, a, f'SMTP:{a}'
    paths = [Path(a).resolve() for a in attachments]
    files = (FileDesc * max(len(paths), 1))()
    for f, p in zip(files, paths):
        f.nPosition, f.lpszPathName, f.lpszFileName = 0xFFFFFFFF, str(p), p.name
    msg = Message(lpszSubject=subject, lpszNoteText=body, nRecipCount=len(addresses),
                  lpRecips=recips, nFileCount=len(paths), lpFiles=files)

    send = _mapi_send_mail()
    send.argtypes = [c_size_t, c_size_t, POINTER(Message), c_ulong, c_ulong]
    send.restype = c_ulong
    code = send(0, parent_hwnd, ctypes.byref(msg), MAPI_LOGON_UI | MAPI_DIALOG, 0)
    if code == 1:  # MAPI_USER_ABORT
        return False
    if code:
        raise RuntimeError(f'Mail program: {MAPI_ERRORS.get(code, "error")} (MAPI code {code})')
    return True
