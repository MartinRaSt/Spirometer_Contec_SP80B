#!/usr/bin/env python3
"""
Spirometer CONTEC SP80B - GUI.

Measurements and patients are kept in an SQLite database (spirometer_db.py).
Download from the device or import .dt folders, select measurements (Ctrl/Shift
for several) and assign them to a visit of a patient (a visit has one or more
blows, shown together in one plot), view the longitudinal trend of a patient, create a PDF report and send it by e-mail,
back up and restore the database, erase the device memory.

Usage:
    python spirometer_gui.py [--db spirometer.db]
"""

import argparse
import os
import subprocess
import shutil
import sys
import json
import logging
import logging.handlers
import smtplib
import webbrowser
import platform
import sqlite3
import queue
import tempfile
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

import sv_ttk
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

import spirometer_parse as sp
import spirometer_report as rep
import spirometer_db
from plot_interaction import PlotInteraction
from spirometer_db import Database, age_at

DEFAULT_DB = Path(__file__).resolve().with_name('spirometer.db')
# per-user settings outside the database (which database to open)
CONFIG_FILE = Path.home() / '.spirometer_sp80b.json'
LOG_FILE = Path.home() / '.spirometer_sp80b.log'
REPO_URL = 'https://github.com/MartinRaSt/Spirometer_Contec_SP80B'
log = logging.getLogger('spirometer')

HELP_TEXT = '''USUAL WORK FLOW
1. Visit time: date and time of the examination, YYYY-MM-DD HH:MM. Prefilled with now;
   ticking blows sets it to the time of the earliest ticked blow (can be changed).
2. Patient: choose the patient, or New patient... (name required; birth date, sex and
   height are needed for predicted values).
3. Download from device: the spirometer must be connected by USB and switched on, the
   vendor software closed. The Downloaded tab then shows the new measurements.
4. Tick the blows of the visit: click in the Tick column, or select rows and press Space.
5. Assign ticked to visit. The blows leave the Downloaded tab and the Patients tab opens
   with the patient and the new visit.

VIEWING
- Downloaded tab: measurements not assigned to any patient yet.
- Patients tab: choose the patient in the upper list; below are the visits of the patient
  with their blows. Reports, the longitudinal analysis and predicted values are for this
  patient.
- One blow selected: plots and a table with values from the curve, from the device and
  predicted values. A visit (or several blows) selected: all curves in one plot with the
  values, predicted values and the ATS/ERS repeatability check.
- Predicted values: the equation (NHANES III, ECCS 1993, Knudson 1983) applies to
  measurements assigned to a patient with birth date, sex and height.
- Longitudinal tab: best value of each day over time and the trend per year.

MEASUREMENTS
- Assign to visit... / Remove from visit: for the selected rows.
- Double-click on a visit row: edit its time and note. Del on a visit row deletes the visit
  (its measurements stay as unassigned); Del on measurements deletes them.
- Measurements > Export selected to CSV: values and curve points.

REPORT
- Report > PDF preview (Ctrl+P) opens the report in the PDF viewer of the system, Save PDF
  report (Ctrl+S) saves it. For the patient chosen in the Patients tab; the selected visits get a page with
  their curves. E-mail report sends the PDF (set up Report > E-mail settings first; the
  password is asked for each time and never stored). With Sending = mapi (Windows) the
  report opens as a new message in your mail program instead.

DATA
- File > Open / New database: where the data are kept. Backup / Restore database.
- Device > Erase device memory: only after everything is downloaded and two confirmations.

KEYS
F1 help, Del delete, Space tick, Double-click edit visit, Ctrl+P PDF preview,
Ctrl+S save PDF, Ctrl+Q exit.
'''

# (label, unit, key in compute_params, database column)
ROWS = [
    ('FVC', 'L', 'fvc', 'fvc'),
    ('FEV1', 'L', 'fev1', 'fev1'),
    ('FEV1/FVC', '%', 'fev1_fvc_pct', 'fev1_fvc'),
    ('PEF', 'L/s', 'pef', 'pef'),
    ('FEF25', 'L/s', 'fef25', 'fef25'),
    ('FEF50', 'L/s', 'fef50', 'fef50'),
    ('FEF75', 'L/s', 'fef75', 'fef75'),
    ('FEF25-75', 'L/s', 'fef2575', 'fef2575'),
]
FIGURE_WIDTH_IN = 15  # same width as the stand-alone plot in spirometer_parse.plot
LONG_WIDTH_IN = 11.69  # longitudinal figure laid out as the A4 landscape page of the report
EQUATIONS = {'NHANES III': 'nhanes', 'ECCS 1993': 'eccs', 'Knudson 1983': 'knudson'}
SMTP_KEYS = ('method', 'host', 'port', 'security', 'user', 'sender')
# mapi: the default mail program of Windows opens the message; smtp: sent directly
MAIL_METHODS = ['mapi', 'smtp'] if sys.platform == 'win32' else ['smtp']


def fmt(value, digits=2) -> str:
    return '-' if value is None else f'{value:.{digits}f}'


class SpirometerApp:
    def __init__(self, root: tk.Tk, db_path=DEFAULT_DB):
        self.root = root
        self.db_path = Path(db_path)
        self.db = Database(self.db_path)
        self.rows = []
        self.busy = False
        self._set_title()
        save_config(self.db_path)
        self.temp_dirs = []  # reports handed to the mail program
        self.geometries = {}  # window key -> geometry, saved in the database on exit
        root.geometry(self.db.get_setting('geometry_main') or '1500x900')
        root.bind('<Configure>', lambda e: self._remember(root, 'main', e))
        sv_ttk.set_theme('light')  # Sun Valley theme: Windows 11 look for ttk widgets
        line = tkfont.nametofont('TkDefaultFont').metrics('linespace')
        ttk.Style(root).configure('Treeview', rowheight=int(line * 1.25))
        self._menu()

        top = ttk.Frame(root, padding=4)
        top.pack(side=tk.TOP, fill=tk.X)
        ttk.Button(top, text='Assign to visit...', command=self.assign_dialog).pack(side=tk.LEFT)
        ttk.Button(top, text='Remove from visit', command=self.unassign).pack(side=tk.LEFT, padx=4)
        ttk.Button(top, text='Patients...', command=self.patients_dialog).pack(side=tk.LEFT)
        self.eq_var = tk.StringVar(value='NHANES III')
        eq = ttk.Combobox(top, textvariable=self.eq_var, values=list(EQUATIONS), width=12,
                          state='readonly')
        eq.pack(side=tk.RIGHT)
        eq.bind('<<ComboboxSelected>>', lambda e: (self.show_selected(), self.draw_longitudinal()))
        ttk.Label(top, text='Predicted values').pack(side=tk.RIGHT, padx=4)

        # work flow: visit time + patient, download, tick the blows, assign
        work = ttk.Frame(root, padding=(4, 0, 4, 4))
        work.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(work, text='Visit time').pack(side=tk.LEFT)
        self.visit_time_var = tk.StringVar(value=f'{datetime.now():%Y-%m-%d %H:%M}')
        ttk.Entry(work, textvariable=self.visit_time_var, width=17).pack(side=tk.LEFT, padx=4)
        ttk.Label(work, text='Patient').pack(side=tk.LEFT)
        self.work_patient = ttk.Combobox(work, width=30, state='readonly')
        self.work_patient.pack(side=tk.LEFT, padx=4)
        ttk.Button(work, text='New patient...', command=lambda: PatientsDialog(self, new=True)
                   ).pack(side=tk.LEFT)
        ttk.Button(work, text='Download from device', command=self.download).pack(side=tk.LEFT,
                                                                                padx=4)
        ttk.Button(work, text='Assign ticked to visit', command=self.assign_checked
                   ).pack(side=tk.LEFT)
        self.checked_var = tk.StringVar()
        ttk.Label(work, textvariable=self.checked_var).pack(side=tk.LEFT, padx=6)
        self.checked = set()

        paned = ttk.PanedWindow(root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # left side: Downloaded (unassigned blows, ticked for a visit) | Patients (their visits)
        self.side = ttk.Notebook(paned)
        paned.add(self.side, weight=1)
        dl = ttk.Frame(self.side)
        self.side.add(dl, text='Downloaded')
        self.dl_tree = self._make_tree(dl, ('check', 'fvc', 'fev1', 'ratio'))
        self.dl_tree.bind('<Button-1>', self._toggle_check, add='+')
        self.dl_tree.bind('<space>', lambda e: self._toggle_check(None))
        pt = ttk.Frame(self.side)
        self.side.add(pt, text='Patients')
        self.patient_list = ttk.Treeview(pt, columns=('name', 'born', 'visits'), show='headings',
                                         selectmode='browse', height=8)
        for c, t, w in (('name', 'Patient', 200), ('born', 'Born', 90), ('visits', 'Visits', 60)):
            self.patient_list.heading(c, text=t)
            self.patient_list.column(c, width=w, anchor=tk.W if c == 'name' else tk.E)
        self.patient_list.pack(side=tk.TOP, fill=tk.X)
        self.patient_list.bind('<<TreeviewSelect>>', lambda e: self._view_changed())
        self.patient_list.bind('<Double-1>', lambda e: self.patients_dialog())
        self.pt_tree = self._make_tree(pt, ('fvc', 'fev1', 'ratio', 'patient'))
        self.pt_tree.bind('<Double-1>', lambda e: self.edit_visit())
        self._shown = None  # (patients tab, patient id) shown in the list
        self.side.bind('<<NotebookTabChanged>>', lambda e: self._view_changed())

        self.tabs = ttk.Notebook(paned)
        paned.add(self.tabs, weight=4)

        # measurement tab: plots + values table
        mtab = ttk.Frame(self.tabs)
        self.tabs.add(mtab, text='Measurement')
        self.figure = Figure(figsize=(6, 3))  # small: the canvas only takes the space left
        self.canvas = FigureCanvasTkAgg(self.figure, master=mtab)
        self.interaction = PlotInteraction(self.canvas, NavigationToolbar2Tk(self.canvas, mtab),
                                           fontsize=14)  # the 15 inch figure is shown scaled
        tcols = ('unit', 'parser', 'device', 'diff', 'pred', 'pct')
        self.table = ttk.Treeview(mtab, columns=tcols, show='tree headings', height=len(ROWS))
        self.table.heading('#0', text='Parameter')
        for c, t in zip(tcols, ('Unit', 'From curve', 'Device', 'Curve - device',
                                'Predicted', '% predicted')):
            self.table.heading(c, text=t)
            self.table.column(c, width=110, anchor=tk.E)
        self.table.column('#0', width=110)
        self.table.pack(side=tk.BOTTOM, fill=tk.X)
        self.pred_note = tk.StringVar()
        self.pred_label = ttk.Label(mtab, textvariable=self.pred_note, padding=(6, 3),
                                    foreground='#A04000')
        self.pred_label.pack(side=tk.BOTTOM, fill=tk.X)
        self.pred_label.bind('<Configure>', lambda e: self.pred_label.configure(
            wraplength=max(e.width - 12, 100)))
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        # runs after matplotlib's own resize handler (add='+')
        self.figure_width = FIGURE_WIDTH_IN  # the overlay of several blows uses LONG_WIDTH_IN
        for ev in ('<Configure>', '<Map>'):
            self.canvas.get_tk_widget().bind(
                ev, lambda e: self._scale_figure(e, self.figure, self.canvas,
                                                 self.figure_width), add='+')

        # longitudinal tab
        ltab = ttk.Frame(self.tabs)
        self.tabs.add(ltab, text='Longitudinal')
        self.long_figure = Figure(figsize=(6, 4))
        self.long_canvas = FigureCanvasTkAgg(self.long_figure, master=ltab)
        self.long_interaction = PlotInteraction(self.long_canvas,
                                                NavigationToolbar2Tk(self.long_canvas, ltab))
        self.long_canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        for ev in ('<Configure>', '<Map>'):
            self.long_canvas.get_tk_widget().bind(
                ev, lambda e: self._scale_figure(e, self.long_figure, self.long_canvas,
                                                 LONG_WIDTH_IN), add='+')

        self.status_var = tk.StringVar()
        ttk.Label(root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(
            side=tk.BOTTOM, fill=tk.X)
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.report_callback_exception = self._on_error
        root.bind_all('<F1>', lambda e: self.help())
        root.bind_all('<Control-q>', lambda e: self.close())
        root.bind_all('<Control-p>', lambda e: self.pdf_preview())
        root.bind_all('<Control-s>', lambda e: self.pdf_report())
        self.refresh()

    def _menu(self):
        bar = tk.Menu(self.root)
        m = tk.Menu(bar, tearoff=False)
        m.add_command(label='Open database...', command=lambda: self.choose_database(False))
        m.add_command(label='New database...', command=lambda: self.choose_database(True))
        m.add_separator()
        m.add_command(label='Import .dt folder...', command=self.import_folder)
        m.add_separator()
        m.add_command(label='Backup database...', command=self.backup)
        m.add_command(label='Restore database...', command=self.restore)
        m.add_separator()
        m.add_command(label='Exit', command=self.close, accelerator='Ctrl+Q')
        bar.add_cascade(label='File', menu=m)
        m = tk.Menu(bar, tearoff=False)
        m.add_command(label='Export selected to CSV...', command=self.export_csv)
        m.add_separator()
        m.add_command(label='Delete selected...', command=self.delete_selected,
                      accelerator='Del')
        bar.add_cascade(label='Measurements', menu=m)
        m = tk.Menu(bar, tearoff=False)
        m.add_command(label='Download to database', command=self.download)
        m.add_separator()
        m.add_command(label='Erase device memory...', command=self.erase_device)
        bar.add_cascade(label='Device', menu=m)
        m = tk.Menu(bar, tearoff=False)
        m.add_command(label='PDF preview', command=self.pdf_preview, accelerator='Ctrl+P')
        m.add_command(label='Save PDF report...', command=self.pdf_report, accelerator='Ctrl+S')
        m.add_command(label='E-mail report...', command=self.email_report)
        m.add_command(label='E-mail settings...', command=self.email_settings)
        bar.add_cascade(label='Report', menu=m)
        m = tk.Menu(bar, tearoff=False)
        m.add_command(label='User guide', command=self.help, accelerator='F1')
        m.add_command(label='Documentation online', command=lambda: webbrowser.open(REPO_URL))
        m.add_command(label='Open log file', command=self.open_log)
        m.add_separator()
        m.add_command(label='About...', command=self.about)
        bar.add_cascade(label='Help', menu=m)
        self.root.config(menu=bar)

    def _set_title(self):
        self.root.title(f'Spirometer CONTEC SP80B {spirometer_db.APP_VERSION} - {self.db_path}')

    def choose_database(self, new: bool):
        """Open another database file (or create a new one) and remember it."""
        if self.busy:
            messagebox.showinfo('Database', 'Wait until the communication with the device ends.')
            return
        kw = dict(title='New database' if new else 'Open database', defaultextension='.db',
                  filetypes=[('Spirometer database', '*.db'), ('All files', '*.*')],
                  initialdir=str(self.db_path.parent))
        path = filedialog.asksaveasfilename(**kw) if new else filedialog.askopenfilename(**kw)
        if not path:
            return
        path = Path(path)
        try:
            if not new:
                spirometer_db.check_database(path)
            db = Database(path)
        except ValueError as exc:
            messagebox.showerror('Database', f'Cannot open {path}:\n{exc}')
            return
        self.save_geometries()
        self.db.close()
        self.db, self.db_path = db, path
        save_config(path)
        self._set_title()
        self.checked.clear()
        self.patient_list.selection_remove(*self.patient_list.selection())
        self.side.select(0)
        self.refresh()

    def _on_error(self, exc_type, exc, tb):
        """Any error in a callback: log it with the traceback and tell the user."""
        log.error('unhandled error', exc_info=(exc_type, exc, tb))
        messagebox.showerror('Error', f'{friendly_error(exc)}\n\nDetails are in the log file\n'
                                      f'{LOG_FILE}', parent=self.root)

    def help(self):
        win = tk.Toplevel(self.root)
        win.title('User guide')
        win.transient(self.root)
        self.place(win, 'help', 760, 640)
        text = tk.Text(win, wrap=tk.WORD, padx=10, pady=8)
        sb = ttk.Scrollbar(win, command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        text.pack(fill=tk.BOTH, expand=True)
        text.insert('1.0', HELP_TEXT)
        text.configure(state=tk.DISABLED)
        win.bind('<Escape>', lambda e: win.destroy())

    def open_log(self):
        if not LOG_FILE.exists():
            messagebox.showinfo('Log', 'The log file is empty.')
            return
        webbrowser.open(LOG_FILE.as_uri())

    def about(self):
        db_files = sorted(self.db_path.parent.glob(f'{self.db_path.stem}.before-*.db'))
        messagebox.showinfo('About', (
            f'Spirometer CONTEC SP80B tools\n'
            f'Program version {spirometer_db.APP_VERSION}\n\n'
            f'Database: {self.db_path}\n'
            f'Database version {self.db.schema_version} '
            f'(this program: {spirometer_db.SCHEMA_VERSION})\n'
            f'{len(self.db.patients())} patients, {len(self.db.measurements())} measurements\n'
            f'Automatic backups next to the database: {len(db_files)}\n\n'
            f'Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}\n'
            f'Settings: {CONFIG_FILE}\n\n'
            'https://github.com/MartinRaSt/Spirometer_Contec_SP80B'), parent=self.root)

    def close(self):
        if self.busy and not messagebox.askyesno(
                'Exit', 'Communication with the device is running. Exit anyway?'):
            return
        self.save_geometries()
        self.db.close()
        for d in self.temp_dirs:
            shutil.rmtree(d, ignore_errors=True)
        self.root.destroy()

    # ── window positions ────────────────────────────────────────────────────

    def save_geometries(self):
        for key, geo in self.geometries.items():
            self.db.set_setting(f'geometry_{key}', geo)

    def _remember(self, win, key, event):
        if event.widget is win and win.state() == 'normal':
            self.geometries[key] = win.geometry()

    def place(self, win, key, width, height):
        """Last size and position of the window, else centred on the main window."""
        geo = self.geometries.get(key) or self.db.get_setting(f'geometry_{key}')
        if not geo:
            self.root.update_idletasks()
            x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
            geo = f'{width}x{height}+{max(x, 0)}+{max(y, 0)}'
        win.geometry(geo)
        win.minsize(400, 250)
        win.bind('<Configure>', lambda e: self._remember(win, key, e))

    # ── list ────────────────────────────────────────────────────────────────

    def _make_tree(self, parent, shown):
        """Measurement list (visits as parent rows); `shown` = the visible columns."""
        cols = ('check', 'fvc', 'fev1', 'ratio', 'patient')
        tree = ttk.Treeview(parent, columns=cols, displaycolumns=shown, show='tree headings',
                            selectmode='extended')
        tree.heading('#0', text='Date')
        font = tkfont.nametofont('TkDefaultFont')
        tree.column('#0', width=font.measure('0000-00-00 00:00') + 60)  # + tree indent
        for c, t, w in zip(cols, ('Tick', 'FVC', 'FEV1', 'FEV1/FVC', 'Visit'),
                           (font.measure(x) for x in ('Tick ', '00.00 ', '00.00 ', 'FEV1/FVC ',
                                                      'Visit note text'))):
            tree.heading(c, text=t)
            tree.column(c, width=w, anchor={'patient': tk.W, 'check': tk.CENTER}.get(c, tk.E))
        sb = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree.bind('<<TreeviewSelect>>', lambda e: self.show_selected())
        tree.bind('<Delete>', lambda e: self.delete_selected())
        return tree

    def on_patients_tab(self) -> bool:
        return self.side.index('current') == 1

    @property
    def tree(self):
        """The measurement list of the open tab."""
        return self.pt_tree if self.on_patients_tab() else self.dl_tree

    def current_patient(self):
        """Patient chosen in the Patients tab, or None in the Downloaded tab."""
        sel = self.patient_list.selection()
        if not self.on_patients_tab() or not sel:
            return None
        return next((p for p in self.patients if p['id'] == int(sel[0])), None)

    def show_patient(self, pid):
        """Open the Patients tab with this patient."""
        self.side.select(1)
        self.refresh(pid)

    def _view_changed(self):
        # tab or patient changed by the user; refresh() itself fills the list
        if self._shown != (self.on_patients_tab(), self.patient_list.selection()):
            self._fill_list()

    def refresh(self, select_pid=None):
        self.patients = self.db.patients()
        labels = [f'{p["name"]} (#{p["id"]})' for p in self.patients]
        self.work_patient['values'] = labels
        if self.work_patient.get() not in labels:
            self.work_patient.set('')
        keep = (str(select_pid),) if select_pid else self.patient_list.selection()
        self.patient_list.delete(*self.patient_list.get_children())
        for p in self.patients:
            self.patient_list.insert('', tk.END, iid=str(p['id']),
                                     values=(p['name'], p['birth_date'] or '', p['n_visits']))
        if keep and self.patient_list.exists(keep[0]):
            self.patient_list.selection_set(keep)
        elif self.patients:  # the patient of the work bar, else the first one
            work = self.work_patient_row()
            self.patient_list.selection_set(str((work or self.patients[0])['id']))
        n = len(self.db.measurements(unassigned=True))
        self.side.tab(0, text=f'Downloaded ({n})' if n else 'Downloaded')
        self._fill_list()

    def _fill_list(self):
        patient = self.current_patient()
        on_patients = self.on_patients_tab()
        self._shown = (on_patients, self.patient_list.selection())
        if on_patients:
            self.rows = self.db.measurements(patient_id=patient['id']) if patient else []
        else:
            self.rows = self.db.measurements(unassigned=True)
            self.checked &= {r['id'] for r in self.rows}
        tree = self.tree
        tree.delete(*tree.get_children())
        parents = {}
        if patient is not None:  # measurements grouped under the visits of the patient
            for v in self.db.visits(patient['id']):
                parents[v['id']] = f'v{v["id"]}'
                tree.insert('', tk.END, iid=f'v{v["id"]}', open=True,
                            text=f'Visit {v["visit_time"][:16]}',
                            values=('', '', '', '', f'{v["n"]} blow(s)  {v["note"] or ""}'))
        for r in self.rows:
            tree.insert(parents.get(r['visit_id'], ''), tk.END, iid=f'm{r["id"]}',
                        text=r['test_time'][:16],
                        values=('[x]' if r['id'] in self.checked else '[ ]', fmt(r['fvc']),
                                fmt(r['fev1']), fmt(r['fev1_fvc'], 1), ''))
        what = f'patient {patient["name"]}' if patient else (
            'patients: choose one' if on_patients else 'downloaded, not assigned to a patient')
        self.status_var.set(f'{len(self.rows)} measurements ({what})   |   database {self.db_path}')
        self._update_checked()
        if self.rows:  # last visit (all its blows) or the last measurement
            last = self.tree.get_children()[-1]
            self.tree.selection_set(last)
            self.tree.see(last)
        else:
            self.figure.clear()
            self.canvas.draw_idle()
            self.table.delete(*self.table.get_children())
        self.draw_longitudinal()

    def _toggle_check(self, event):
        """Click in the Tick column (or Space) ticks / unticks measurements."""
        if event is not None:
            item = self.tree.identify_row(event.y)
            if self.tree.identify_column(event.x) != '#1' or not item.startswith('m'):
                return None
            items = [item]
        else:
            items = [i for i in self.tree.selection() if i.startswith('m')]
        for item in items:
            mid = int(item[1:])
            self.checked ^= {mid}
            self.tree.set(item, 'check', '[x]' if mid in self.checked else '[ ]')
        times = [r['test_time'] for r in self.rows if r['id'] in self.checked]
        if times:  # the visit starts with its earliest blow
            self.visit_time_var.set(min(times)[:16])
        self._update_checked()
        return 'break' if event is not None else None

    def _update_checked(self):
        self.checked_var.set(f'{len(self.checked)} ticked' if self.checked else '')

    def work_patient_row(self):
        idx = self.work_patient.current()
        return self.patients[idx] if idx >= 0 else None

    def select_work_patient(self, pid):
        self.refresh()
        for i, p in enumerate(self.patients):
            if p['id'] == pid:
                self.work_patient.current(i)

    def assign_checked(self):
        patient = self.work_patient_row()
        if patient is None:
            messagebox.showinfo('Assign', 'Choose or create the patient first.')
            return
        if not self.checked:
            messagebox.showinfo('Assign', 'Tick the measurements of the visit first '
                                          '(click in the Tick column).')
            return
        try:
            vid = self.db.visit_at(patient['id'], self.visit_time_var.get())
        except ValueError as exc:
            messagebox.showerror('Assign', str(exc))
            return
        n = len(self.checked)
        self.db.assign_to_visit(sorted(self.checked), vid)
        self.checked.clear()
        self.show_patient(patient['id'])
        self.status_var.set(f'{n} measurement(s) assigned to {patient["name"]}, visit '
                            f'{self.db.visit(vid)["visit_time"][:16]}')

    def selected_ids(self) -> list:
        """Selected measurement ids; a selected visit stands for all its measurements."""
        ids = []
        for item in self.tree.selection():
            for i in (self.tree.get_children(item) if item[0] == 'v' else (item,)):
                if int(i[1:]) not in ids:
                    ids.append(int(i[1:]))
        return ids

    def selected_visit_ids(self) -> list:
        return [int(i[1:]) for i in self.tree.selection() if i[0] == 'v']

    # ── one measurement ─────────────────────────────────────────────────────

    @staticmethod
    def _scale_figure(event, figure, canvas, width_in):
        # the figures are laid out for a fixed width in inches; keep that layout at any size.
        # Also on <Map>: matplotlib then rescales the dpi by the Windows display scaling.
        w, h = event.widget.winfo_width(), event.widget.winfo_height()
        if w < 50 or h < 50:
            return
        dpi = w / width_in
        figure.set_dpi(dpi)
        figure.set_size_inches(w / dpi, h / dpi, forward=False)
        canvas.draw_idle()

    def show_selected(self):
        ids = self.selected_ids()
        if not ids:
            return
        r = self.db.measurement(ids[-1])
        patient = self.db.patient(r['patient_id']) if r['patient_id'] else None
        try:
            tr = sp.parse_dt_bytes(r['dt'])['triplets']
            params = sp.compute_params(tr)
            visits = self.selected_visit_ids()
            overlay = len(ids) > 1 or bool(visits)
            self._set_layout(overlay)
            if overlay:  # several blows: all curves and their values in one plot (vendor app)
                v = self.db.visit(visits[0]) if len(visits) == 1 else None
                rep.draw_overlay(self.figure, [self.db.measurement(i) for i in ids], patient,
                                 f'visit {v["visit_time"][:16]}' if v else None,
                                 EQUATIONS[self.eq_var.get()])
            else:
                sp.draw_figure(self.figure, tr, params, r['test_time'])
        except Exception as exc:  # show the error, keep browsing
            self.figure.clear()
            self.canvas.draw_idle()
            self.status_var.set(f'ERROR in measurement {r["test_time"]}: {exc}')
            return
        self.interaction.reset()
        self.canvas.draw_idle()
        pred = rep.predicted(patient, r, EQUATIONS[self.eq_var.get()])
        self.table.delete(*self.table.get_children())
        for label, unit, key, col in ROWS:
            val, dev = params.get(key), r[col]
            diff = val - dev if val is not None and dev is not None else None
            p = pred.get(key) if pred else None
            pct = val / p * 100 if p and val is not None else None
            self.table.insert('', tk.END, text=label, values=(
                unit, fmt(val, 3), fmt(dev), fmt(diff, 3), fmt(p), fmt(pct, 1)))
        if patient is None:
            note = ('Predicted values: this measurement has no patient. Assign it to a visit of a '
                    'patient with birth date, sex and height (Assign to visit... / Patients...).')
        elif pred is None:
            note = (f'Predicted values: patient {patient["name"]} needs birth date, sex and '
                    'height (Patients...).')
        else:
            note = (f'Predicted values: {self.eq_var.get()}, age '
                    f'{age_at(patient["birth_date"], r["test_time"]):.1f} y, height '
                    f'{patient["height_cm"] or r["height_cm"]:g} cm, {patient["sex"]}')
        self.pred_note.set(note)
        who = patient['name'] if patient is not None else 'unassigned'
        hint = '' if pred or patient is None else '   (predicted values need birth date, sex, height)'
        self.status_var.set(f'{r["test_time"]}   |   {who}   |   {len(ids)} selected   |   '
                            f'{len(tr)} points{hint}')

    def _set_layout(self, overlay: bool):
        """Overlay: A4 layout with its own table; one blow: wide plot + parameter table."""
        width = LONG_WIDTH_IN if overlay else FIGURE_WIDTH_IN
        if overlay:
            self.table.pack_forget()
            self.pred_label.pack_forget()
        elif not self.table.winfo_manager():
            self.table.pack(side=tk.BOTTOM, fill=tk.X, before=self.canvas.get_tk_widget())
            self.pred_label.pack(side=tk.BOTTOM, fill=tk.X, before=self.canvas.get_tk_widget())
        if width != self.figure_width:
            self.figure_width = width
            w = self.canvas.get_tk_widget()
            w.update_idletasks()
            if w.winfo_width() > 50:
                self.figure.set_dpi(w.winfo_width() / width)
                self.figure.set_size_inches(w.winfo_width() / self.figure.dpi,
                                            w.winfo_height() / self.figure.dpi, forward=False)

    def draw_longitudinal(self):
        rep.draw_longitudinal(self.long_figure, self.rows, self.current_patient(),
                              EQUATIONS[self.eq_var.get()])
        self.long_interaction.reset()
        self.long_canvas.draw_idle()

    def export_csv(self):
        ids = self.selected_ids()
        if not ids:
            messagebox.showinfo('Export', 'Select measurements first (Ctrl/Shift for several).')
            return
        folder = filedialog.askdirectory(title='Folder for measurements.csv and curves.csv')
        if not folder:
            return
        names = {p['id']: p['name'] for p in self.patients}
        m, c = rep.export_csv(Path(folder), [self.db.measurement(i) for i in ids], names)
        messagebox.showinfo('Export', f'{len(ids)} measurement(s) exported:\n{m}\n{c}')

    def delete_selected(self):
        visits = self.selected_visit_ids()
        if visits:  # a selected visit row deletes the visit only, never its measurements
            if messagebox.askyesno('Delete visit', f'Delete {len(visits)} visit(s)?\n\nTheir '
                                   'measurements are kept as unassigned.', default='no'):
                for v in visits:
                    self.db.delete_visit(v)
                self.refresh()
            return
        ids = self.selected_ids()
        if not ids:
            return
        times = '\n'.join(self.db.measurement(i)['test_time'] for i in ids[:10])
        more = f'\n... and {len(ids) - 10} more' if len(ids) > 10 else ''
        if not messagebox.askyesno(
                'Delete measurements', f'Delete {len(ids)} measurement(s) from the database, '
                f'including the curves?\n\n{times}{more}\n\nThis cannot be undone (use '
                'File > Backup first if unsure).', icon='warning', default='no'):
            return
        n = self.db.delete_measurements(ids)
        self.refresh()
        self.status_var.set(f'{n} measurement(s) deleted')

    # ── patients ────────────────────────────────────────────────────────────

    def assign_dialog(self):
        ids = self.selected_ids()
        if not ids:
            messagebox.showinfo('Assign', 'Select measurements first (Ctrl/Shift for several).')
            return
        if not self.patients:
            messagebox.showinfo('Assign', 'No patients yet; add one in Patients...')
            return
        first = min(self.db.measurement(i)['test_time'] for i in ids)[:16]
        AssignDialog(self, ids, first)

    def unassign(self):
        ids = self.selected_ids()
        if ids and messagebox.askyesno('Remove from visit', f'Remove {len(ids)} measurement(s) '
                                                            'from their visit?'):
            self.db.assign_to_visit(ids, None)
            self.refresh()

    def edit_visit(self):
        visits = self.selected_visit_ids()
        if len(visits) != 1:
            return
        v = self.db.visit(visits[0])
        form = FormDialog(self.root, 'Visit', [('time', 'Time (YYYY-MM-DD HH:MM)', None),
                                               ('note', 'Note', None)],
                          {'time': v['visit_time'][:16], 'note': v['note'] or ''})
        if form.result:
            try:
                self.db.update_visit(v['id'], form.result['time'], form.result['note'].strip())
            except ValueError as exc:
                messagebox.showerror('Visit', f'Not saved: {exc}')
            self.refresh()

    def patients_dialog(self):
        PatientsDialog(self)

    # ── import / device ─────────────────────────────────────────────────────

    def import_folder(self):
        folder = filedialog.askdirectory(title='Folder with .dt files (and .xml)')
        if not folder:
            return
        errors = []
        new, total = self.db.import_folder(Path(folder), errors)
        self.refresh()
        text = f'{new} new of {total} .dt files imported.'
        if errors:
            log.warning('import: %s', '; '.join(errors))
            more = f'\n... and {len(errors) - 10} more (see the log)' if len(errors) > 10 else ''
            messagebox.showwarning('Import', f'{text}\n\n{len(errors)} file(s) skipped:\n'
                                             + '\n'.join(errors[:10]) + more)
        elif total == 0:
            messagebox.showinfo('Import', 'No .dt files found in this folder.')
        else:
            messagebox.showinfo('Import', text)

    def _in_thread(self, work, done):
        """Run work(db, progress) in a thread with its own database connection."""
        if self.busy:
            messagebox.showinfo('Busy', 'Communication with the device is running.')
            return
        self.busy = True
        messages = queue.Queue()

        def run():
            db = Database(self.db_path)
            try:
                messages.put(('ok', work(db, messages.put)))
            except Exception as exc:  # reported to the user in poll()
                log.error('background task failed', exc_info=True)
                messages.put(('error', exc))
            finally:
                db.close()

        def poll():
            while not messages.empty():
                msg = messages.get()
                if isinstance(msg, tuple):
                    self.busy = False
                    if msg[0] == 'ok':
                        done(msg[1])
                    else:
                        self.status_var.set(f'Error: {msg[1]}')
                        messagebox.showerror('Error', friendly_error(msg[1]), parent=self.root)
                    return
                self.status_var.set(msg)
            self.root.after(100, poll)

        threading.Thread(target=run, daemon=True).start()
        poll()

    def download(self):
        import spirometer_usb

        def done(result):
            new, total = result
            self.side.select(0)  # the new blows, ready to be ticked
            self.refresh()
            messagebox.showinfo('Download', f'{new} new of {total} measurements saved '
                                            'in the database.', parent=self.root)
        self._in_thread(spirometer_usb.download_to_db, done)

    def erase_device(self):
        import spirometer_usb
        if not messagebox.askyesno(
                'Erase device memory',
                'All measurements are first downloaded into the database, then the WHOLE '
                'memory of the spirometer is erased.\n\nContinue?', icon='warning'):
            return

        def downloaded(result):
            new, total = result
            self.refresh()
            if total == 0:
                messagebox.showinfo('Erase', 'The device holds no measurements.')
                return
            if not messagebox.askyesno(
                    'Erase device memory - confirmation 1 of 2',
                    f'All {total} measurements of the device are in the database '
                    f'({new} were new).\n\nErase all {total} measurements in the device? '
                    'This cannot be undone.', icon='warning', default='no'):
                return
            word = simpledialog.askstring('Erase device memory - confirmation 2 of 2',
                                          'Type DELETE to erase the device memory:',
                                          parent=self.root)
            if word != 'DELETE':
                messagebox.showinfo('Erase', 'Not confirmed; nothing was erased.')
                return
            self._in_thread(lambda db, progress: spirometer_usb.erase_device(db, total),
                            lambda _: messagebox.showinfo(
                                'Erase', f'The device memory was erased ({total} measurements; '
                                         'all are kept in the database).', parent=self.root))
        self._in_thread(spirometer_usb.download_to_db, downloaded)

    # ── backup / restore ────────────────────────────────────────────────────

    def backup(self):
        target = filedialog.asksaveasfilename(
            title='Backup database', defaultextension='.db',
            initialfile=f'spirometer-backup-{datetime.now():%Y%m%d-%H%M}.db',
            filetypes=[('SQLite database', '*.db')])
        if target:
            self.db.backup(Path(target))
            messagebox.showinfo('Backup', f'Database saved to\n{target}')

    def restore(self):
        source = filedialog.askopenfilename(title='Restore database from backup',
                                            filetypes=[('SQLite database', '*.db')])
        if not source or not messagebox.askyesno(
                'Restore', 'Replace the current database by the backup?\n\nThe current '
                           'database is saved first next to it.', icon='warning'):
            return
        try:
            safety = self.db.restore(Path(source))
        except ValueError as exc:
            messagebox.showerror('Restore', f'Backup not restored: {exc}')
            return
        self.refresh()
        messagebox.showinfo('Restore', f'Database restored.\nPrevious content saved to\n{safety}')

    # ── report ──────────────────────────────────────────────────────────────

    def _report_scope(self):
        patient = self.current_patient()
        if patient is None:
            messagebox.showinfo('Report', 'Open the Patients tab and choose the patient. The '
                                          'measurements in Downloaded belong to no patient yet: '
                                          'assign them to a visit first.')
        return patient

    def _write_pdf(self, patient, path):
        rep.build_pdf(path, patient, self.rows, self.selected_ids(), EQUATIONS[self.eq_var.get()])

    def pdf_preview(self):
        """Write the report to a temporary file and open it in the system PDF viewer."""
        patient = self._report_scope()
        if patient is None:
            return
        tmp = Path(tempfile.mkdtemp(prefix='spirometry-'))
        self.temp_dirs.append(tmp)  # deleted on exit; the viewer may keep the file open
        pdf = tmp / f'{self._report_name(patient)}.pdf'
        self._write_pdf(patient, pdf)
        open_with_system(pdf)
        self.status_var.set(f'Report preview opened ({pdf.name})')

    @staticmethod
    def _report_name(patient) -> str:
        name = ''.join(c if c.isalnum() or c in '-_' else '_' for c in patient['name'])
        return f'spirometry-{name}-{datetime.now():%Y%m%d}'

    def pdf_report(self):
        patient = self._report_scope()
        if patient is None:
            return
        path = filedialog.asksaveasfilename(
            title='PDF report', defaultextension='.pdf',
            initialfile=f'{self._report_name(patient)}.pdf', filetypes=[('PDF', '*.pdf')])
        if not path:
            return
        self._write_pdf(patient, path)
        if messagebox.askyesno('Report', f'Report saved to\n{path}\n\nOpen it now?'):
            open_with_system(Path(path))

    def email_settings(self):
        values = {k: self.db.get_setting(f'smtp_{k}') for k in SMTP_KEYS}
        values['method'] = self._mail_method()
        values['port'] = values['port'] or '465'
        values['security'] = values['security'] or 'ssl'
        form = FormDialog(self.root, 'E-mail settings', [
            ('method', 'Sending', MAIL_METHODS),
            ('host', 'SMTP server', None), ('port', 'Port', None),
            ('security', 'Security', ['ssl', 'starttls']), ('user', 'Login (user)', None),
            ('sender', 'Sender address', None)], values,
            note='mapi: the report opens as a new message in your mail program (Outlook, '
                 'Thunderbird, ...),\nthe SMTP fields are not needed. smtp: sent directly; '
                 'the password is not stored,\nit is asked for when sending.',
            validate=validate_smtp)
        if form.result:
            for k in SMTP_KEYS:
                self.db.set_setting(f'smtp_{k}', form.result[k].strip())

    def _email_mapi(self, patient):
        """New message with the PDF in the default mail program; the user sends it there."""
        tmp = Path(tempfile.mkdtemp(prefix='spirometry-'))
        name = patient['name'].replace(' ', '_')
        pdf = tmp / f'spirometry-{name}-{datetime.now():%Y%m%d}.pdf'
        self._write_pdf(patient, pdf)
        # the mail program may read the attachment after the call returns: deleted on exit
        self.temp_dirs.append(tmp)
        self.status_var.set('Opening the mail program...')
        sent = rep.send_mapi(patient['email'] or '', f'Spirometry report - {patient["name"]}',
                             'Please find the spirometry report attached.', [pdf],
                             self.root.winfo_id())
        self.status_var.set('Report handed over to the mail program' if sent
                            else 'E-mail cancelled')

    def _mail_method(self) -> str:
        method = self.db.get_setting('smtp_method')
        return method if method in MAIL_METHODS else MAIL_METHODS[0]

    def email_report(self):
        patient = self._report_scope()
        if patient is None:
            return
        settings = {k: self.db.get_setting(f'smtp_{k}') for k in SMTP_KEYS}
        if self._mail_method() == 'mapi':
            self._email_mapi(patient)
            return
        if not settings['host'] or not settings['port']:
            messagebox.showinfo('E-mail', 'Fill in Report > E-mail settings first.')
            return
        form = FormDialog(self.root, 'E-mail report', [
            ('to', 'To', None), ('subject', 'Subject', None), ('body', 'Text', None)],
            {'to': patient['email'] or '', 'subject': f'Spirometry report - {patient["name"]}',
             'body': 'Please find the spirometry report attached.'},
            validate=validate_message)
        if not form.result:
            return
        password = simpledialog.askstring('E-mail', f'Password for {settings["user"]}:',
                                          show='*', parent=self.root) if settings['user'] else ''
        if password is None:
            return
        tmp = Path(tempfile.mkdtemp())
        pdf = tmp / f'spirometry-{datetime.now():%Y%m%d}.pdf'
        self._write_pdf(patient, pdf)
        files = [pdf]
        f = form.result

        def send(db, progress):
            progress('Sending e-mail...')
            rep.send_email(settings, password, f['to'].strip(), f['subject'], f['body'], files)

        def done(_):
            for x in files:
                x.unlink(missing_ok=True)
            self.status_var.set(f'Report sent to {f["to"]}')
            messagebox.showinfo('E-mail', f'Report sent to {f["to"]}.', parent=self.root)
        self._in_thread(send, done)


class AssignDialog:
    """Assign measurements to a new or an existing visit of a patient."""
    NEW = 'New visit'

    def __init__(self, app: SpirometerApp, ids, first_time):
        self.app, self.ids = app, ids
        self.win = win = tk.Toplevel(app.root)
        win.title('Assign to visit')
        win.transient(app.root)
        app.place(win, 'assign', 620, 260)
        frm = ttk.Frame(win, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frm, text=f'{len(ids)} measurement(s)').grid(row=0, column=0, columnspan=2,
                                                               sticky=tk.W)
        self.patient_box = ttk.Combobox(frm, state='readonly', width=40,
                                        values=[f'{p["name"]} (#{p["id"]})' for p in app.patients])
        self.visit_box = ttk.Combobox(frm, state='readonly', width=40)
        self.time_var, self.note_var = tk.StringVar(value=first_time), tk.StringVar()
        self.time_entry = ttk.Entry(frm, textvariable=self.time_var, width=43)
        self.note_entry = ttk.Entry(frm, textvariable=self.note_var, width=43)
        for i, (label, w) in enumerate([('Patient', self.patient_box), ('Visit', self.visit_box),
                                        ('Visit time (YYYY-MM-DD HH:MM)', self.time_entry),
                                        ('Note', self.note_entry)], start=1):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky=tk.W, pady=2)
            w.grid(row=i, column=1, sticky=tk.EW, pady=2)
        current = app.current_patient()
        self.patient_box.current(app.patients.index(current) if current is not None else 0)
        self.patient_box.bind('<<ComboboxSelected>>', lambda e: self.load_visits())
        self.visit_box.bind('<<ComboboxSelected>>', lambda e: self.visit_changed())
        btn = ttk.Frame(frm)
        btn.grid(row=5, column=0, columnspan=2, pady=(8, 0))
        ttk.Button(btn, text='Assign', command=self.ok).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn, text='Cancel', command=win.destroy).pack(side=tk.LEFT)
        self.load_visits()
        win.grab_set()

    def load_visits(self):
        self.visits = self.app.db.visits(self.app.patients[self.patient_box.current()]['id'])
        self.visit_box['values'] = [self.NEW] + [
            f'{v["visit_time"][:16]}  ({v["n"]} blow(s))' for v in self.visits]
        self.visit_box.current(0)
        self.visit_changed()

    def visit_changed(self):
        state = tk.NORMAL if self.visit_box.current() == 0 else tk.DISABLED
        self.time_entry.configure(state=state)
        self.note_entry.configure(state=state)

    def ok(self):
        db, patient = self.app.db, self.app.patients[self.patient_box.current()]
        try:
            if self.visit_box.current() == 0:
                vid = db.add_visit(patient['id'], self.time_var.get(), self.note_var.get().strip())
            else:
                vid = self.visits[self.visit_box.current() - 1]['id']
        except ValueError as exc:
            messagebox.showerror('Visit', f'Not saved: {exc}', parent=self.win)
            return
        db.assign_to_visit(self.ids, vid)
        self.win.destroy()
        self.app.refresh()
        self.app.status_var.set(f'{len(self.ids)} measurement(s) assigned to {patient["name"]}')


class FormDialog:
    """Modal form; result = {key: text} or None when cancelled."""

    def __init__(self, parent, title, fields, values, note='', validate=None):
        self.result = None
        win = tk.Toplevel(parent)
        win.title(title)
        win.transient(parent)
        frm = ttk.Frame(win, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        self.vars = {}
        for i, (key, label, choices) in enumerate(fields):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky=tk.W, pady=2)
            var = tk.StringVar(value=values.get(key) or '')
            w = (ttk.Combobox(frm, textvariable=var, values=choices, state='readonly', width=40)
                 if choices else ttk.Entry(frm, textvariable=var, width=43))
            w.grid(row=i, column=1, sticky=tk.EW, pady=2)
            self.vars[key] = var
        if note:
            ttk.Label(frm, text=note, foreground='#555').grid(row=len(fields), column=0,
                                                              columnspan=2, sticky=tk.W)

        def ok():
            result = {k: v.get().strip() for k, v in self.vars.items()}
            error = validate(result) if validate else None
            if error:
                messagebox.showerror(title, error, parent=win)
                return
            self.result = result
            win.destroy()
        btn = ttk.Frame(frm)
        btn.grid(row=len(fields) + 1, column=0, columnspan=2, pady=(8, 0))
        ttk.Button(btn, text='OK', command=ok).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn, text='Cancel', command=win.destroy).pack(side=tk.LEFT)
        win.grab_set()
        parent.wait_window(win)


class PatientsDialog:
    FIELDS = [('name', 'Name *', None), ('birth_date', 'Birth date (YYYY-MM-DD)', None),
              ('sex', 'Sex', ['', 'male', 'female']), ('height_cm', 'Height (cm)', None),
              ('ethnicity', 'Ethnicity (NHANES)', ['white', 'black', 'mexican']),
              ('email', 'E-mail', None), ('note', 'Note', None)]

    def __init__(self, app: SpirometerApp, new=False):
        self.app = app
        self.win = win = tk.Toplevel(app.root)
        win.title('Patients')
        win.transient(app.root)
        app.place(win, 'patients', 1100, 600)
        self.list = ttk.Treeview(win, columns=('birth', 'visits', 'n'), show='tree headings',
                                 selectmode='browse')
        self.list.heading('#0', text='Name')
        self.list.heading('birth', text='Birth date')
        self.list.heading('visits', text='Visits')
        self.list.heading('n', text='Measurements')
        font = tkfont.nametofont('TkDefaultFont')
        self.list.column('#0', width=font.measure('Firstname Surname'))
        self.list.column('birth', width=font.measure('0000-00-00  '))
        for c, t in (('visits', 'Visits  '), ('n', 'Measurements  ')):
            self.list.column(c, width=font.measure(t), anchor=tk.E)
        self.list.bind('<<TreeviewSelect>>', lambda e: self.load())
        form = ttk.Frame(win, padding=8)
        form.pack(side=tk.RIGHT, fill=tk.Y)
        form.columnconfigure(1, weight=1)
        self.list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(8, 0), pady=8)  # after form
        self.vars = {}
        for i, (key, label, choices) in enumerate(self.FIELDS):
            ttk.Label(form, text=label).grid(row=i, column=0, sticky=tk.W, pady=2)
            var = tk.StringVar()
            w = (ttk.Combobox(form, textvariable=var, values=choices, state='readonly', width=24)
                 if choices else ttk.Entry(form, textvariable=var, width=27))
            w.grid(row=i, column=1, pady=2, sticky=tk.EW)
            self.vars[key] = var
        btn = ttk.Frame(form)
        btn.grid(row=len(self.FIELDS), column=0, columnspan=2, pady=10)
        ttk.Button(btn, text='New', command=self.new).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn, text='Save', command=self.save).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn, text='Delete', command=self.delete).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn, text='Use for visit', command=self.use).pack(side=tk.LEFT, padx=2)
        self.list.bind('<Double-1>', lambda e: self.use())
        self.fill()
        self.new()
        if not new and app.work_patient_row() is not None:
            self.list.selection_set(str(app.work_patient_row()['id']))
        win.grab_set()

    def use(self):
        """Make the selected patient the patient of the visit in the main window."""
        pid = self.selected()
        if pid is not None:
            self.app.select_work_patient(pid)
            self.win.destroy()

    def fill(self):
        self.list.delete(*self.list.get_children())
        for p in self.app.db.patients():
            self.list.insert('', tk.END, iid=str(p['id']), text=p['name'],
                             values=(p['birth_date'] or '', p['n_visits'], p['n_measurements']))

    def selected(self):
        sel = self.list.selection()
        return int(sel[0]) if sel else None

    def load(self):
        pid = self.selected()
        if pid is None:
            return
        p = self.app.db.patient(pid)
        for k, var in self.vars.items():
            v = p[k]
            var.set('' if v is None else (f'{v:g}' if isinstance(v, float) else str(v)))

    def new(self):
        self.list.selection_set(())
        for k, var in self.vars.items():
            var.set('white' if k == 'ethnicity' else '')

    def save(self):
        data = {k: v.get().strip() for k, v in self.vars.items()}
        pid = self.selected()
        try:
            if pid is None:
                pid = self.app.db.add_patient(**data)
            else:
                self.app.db.update_patient(pid, **data)
        except ValueError as exc:
            messagebox.showerror('Patient', f'Not saved: {exc}', parent=self.win)
            return
        self.fill()
        self.list.selection_set(str(pid))
        self.app.select_work_patient(pid)

    def delete(self):
        pid = self.selected()
        if pid is None:
            return
        p = self.app.db.patient(pid)
        if messagebox.askyesno('Delete patient', f'Delete patient {p["name"]}?\n\nTheir '
                               'visits are deleted, their measurements are kept as unassigned.', parent=self.win):
            self.app.db.delete_patient(pid)
            self.fill()
            self.new()
            self.app.refresh()


def validate_smtp(d) -> str:
    """Error message for invalid e-mail settings, '' when valid."""
    if d.get('method') == 'mapi':
        return ''  # the mail program has its own settings
    if not d['host'] or ' ' in d['host']:
        return 'SMTP server: enter a host name such as smtp.gmail.com.'
    if not d['port'].isdigit() or not 1 <= int(d['port']) <= 65535:
        return 'Port must be a number 1-65535 (465 for ssl, 587 for starttls).'
    if d['security'] not in ('ssl', 'starttls'):
        return "Security must be 'ssl' or 'starttls'."
    if not d['sender'] and not spirometer_db.EMAIL_RE.fullmatch(d['user']):
        return 'Enter the sender address (the login is not an e-mail address).'
    if d['sender'] and not spirometer_db.EMAIL_RE.fullmatch(d['sender']):
        return f'Sender address "{d["sender"]}" is not valid.'
    return ''


def validate_message(d) -> str:
    to = [a.strip() for a in d['to'].replace(';', ',').split(',') if a.strip()]
    if not to:
        return 'Enter the recipient address.'
    bad = [a for a in to if not spirometer_db.EMAIL_RE.fullmatch(a)]
    if bad:
        return f'Not a valid e-mail address: {", ".join(bad)}'
    if not d['subject']:
        return 'Enter the subject.'
    d['to'] = ', '.join(to)
    return ''


def friendly_error(exc) -> str:
    """Message for the user; the traceback goes to the log."""
    if isinstance(exc, PermissionError):
        return (f'Cannot write or read {exc.filename or "the file"}: it is open in another '
                'program (e.g. the PDF viewer) or you have no access to the folder.')
    if isinstance(exc, FileNotFoundError):
        return f'File or folder not found: {exc.filename or exc}'
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ('Login to the e-mail server failed: wrong user name or password. '
                'Gmail and similar services need an app password.')
    if isinstance(exc, smtplib.SMTPException):
        return f'The e-mail server refused the message: {exc}'
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return f'No connection: {exc}. Check the network / the device and try again.'
    if isinstance(exc, OSError) and getattr(exc, 'errno', None) in (11001, -2, -3):
        return f'Server not found: {exc}. Check the SMTP server name and the network.'
    if isinstance(exc, sqlite3.OperationalError):
        return f'Database error: {exc}. If another program uses the database, close it.'
    if isinstance(exc, (ValueError, RuntimeError)):
        return str(exc)
    return f'Unexpected error ({type(exc).__name__}): {exc}'


def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3,
                                                   encoding='utf-8', delay=True)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def open_database_interactively(root, path):
    """Database at path; on error ask for another file. None when the user gives up."""
    while True:
        try:
            Database(path).close()
            return path
        except ValueError as exc:
            log.error('cannot open database %s: %s', path, exc)
            if not messagebox.askretrycancel(
                    'Database', f'Cannot open the database\n{path}\n\n{exc}\n\n'
                                'Retry chooses another database file.'):
                return None
            path = filedialog.asksaveasfilename(
                title='Choose or create a database', defaultextension='.db',
                confirmoverwrite=False, filetypes=[('Spirometer database', '*.db')])
            if not path:
                return None


def open_with_system(path: Path) -> None:
    """Open a file in the program the operating system uses for its type."""
    if sys.platform == 'win32':
        os.startfile(path)  # noqa: S606 - our own generated file
    else:
        subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(path)])


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_config(db_path) -> None:
    cfg = load_config()
    cfg['database'] = str(Path(db_path).resolve())
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding='utf-8')
    except OSError:
        pass  # not being able to remember the path must not stop the program


def main():
    ap = argparse.ArgumentParser(
        description='Spirometer CONTEC SP80B - patients, visits and measurements (GUI).',
        epilog=f'User guide: F1 in the program. Log file: {LOG_FILE}')
    ap.add_argument('--db', help=f'database file (default: the last one used, else {DEFAULT_DB})')
    ap.add_argument('--version', action='version',
                    version=f'%(prog)s {spirometer_db.APP_VERSION} '
                            f'(database version {spirometer_db.SCHEMA_VERSION})')
    args = ap.parse_args()
    setup_logging()
    log.info('start %s, database %s', spirometer_db.APP_VERSION, args.db)
    root = tk.Tk()
    path = open_database_interactively(
        root, Path(args.db or load_config().get('database') or DEFAULT_DB))
    if path is None:
        root.destroy()
        return 1
    SpirometerApp(root, path)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
