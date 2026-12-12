#!/usr/bin/env python3
"""
Spirometer CONTEC SP80B - GUI browser for .dt measurements.

Select a folder; all .dt files below it are listed. Selecting a file (mouse or
arrow keys) shows the Flow-Volume / Volume-Time plots and a table with the
parser values, the device values from the matching .xml file and, when age and
height are entered, the predicted values.

Usage:
    python spirometer_gui.py [folder]
"""

import queue
import sys
import threading
import tkinter as tk
import xml.etree.ElementTree as ET
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

import spirometer_parse as sp

# (label, unit, key in compute_params, name in device xml)
ROWS = [
    ('FVC', 'L', 'fvc', 'FVC'),
    ('FEV1', 'L', 'fev1', 'FEV1'),
    ('FEV1/FVC', '%', 'fev1_fvc_pct', 'FEV1/FVC'),
    ('PEF', 'L/s', 'pef', 'PEF'),
    ('FEF25', 'L/s', 'fef25', 'FEF25'),
    ('FEF50', 'L/s', 'fef50', 'FEF50'),
    ('FEF75', 'L/s', 'fef75', 'FEF75'),
    ('FEF25-75', 'L/s', 'fef2575', 'FEF2575'),
]
FIGURE_WIDTH_IN = 15  # same width as the stand-alone plot in spirometer_parse.plot
EQUATIONS = {'NHANES III': 'nhanes', 'ECCS 1993': 'eccs', 'Knudson 1983': 'knudson'}


def read_device_xml(dt_path: Path) -> dict:
    """Return {name: value} from the .xml stored next to the .dt file ({} if missing)."""
    xml_path = dt_path.with_suffix('.xml')
    if not xml_path.exists():
        return {}
    root = ET.parse(xml_path).getroot()
    out = {}
    for p in root.iter('param'):
        name, value = p.findtext('name'), p.findtext('value')
        try:
            out[name] = float(value)
        except (TypeError, ValueError):
            pass
    out['_testtime'] = root.findtext('baseinfo/testtime') or ''
    return out


def fmt(value, digits=2) -> str:
    return '-' if value is None else f'{value:.{digits}f}'


class SpirometerApp:
    def __init__(self, root: tk.Tk, folder: str = None):
        self.root = root
        self.folder = None
        self.files = []
        root.title('Spirometer CONTEC SP80B - viewer')
        root.geometry('1500x900')
        # row height follows the font, otherwise rows overlap on scaled (HiDPI) displays
        line = tkfont.nametofont('TkDefaultFont').metrics('linespace')
        ttk.Style(root).configure('Treeview', rowheight=int(line * 1.3))

        # Top bar: folder + patient data for predicted values
        top = ttk.Frame(root, padding=4)
        top.pack(side=tk.TOP, fill=tk.X)
        ttk.Button(top, text='Open folder...', command=self.choose_folder).pack(side=tk.LEFT)
        self.download_btn = ttk.Button(top, text='Download from device...',
                                       command=self.download_from_device)
        self.download_btn.pack(side=tk.LEFT, padx=(4, 0))
        self.folder_var = tk.StringVar(value='(no folder)')
        ttk.Label(top, textvariable=self.folder_var).pack(side=tk.LEFT, padx=8)

        self.eq_var = tk.StringVar(value='NHANES III')
        self.eth_var = tk.StringVar(value='white')
        self.sex_var = tk.StringVar(value='male')
        self.height_var = tk.StringVar()
        self.age_var = tk.StringVar()
        for label, widget in reversed([
            ('Age', ttk.Entry(top, textvariable=self.age_var, width=5)),
            ('Height cm', ttk.Entry(top, textvariable=self.height_var, width=5)),
            ('Sex', ttk.Combobox(top, textvariable=self.sex_var, values=['male', 'female'],
                                 width=7, state='readonly')),
            ('Equation', ttk.Combobox(top, textvariable=self.eq_var, values=list(EQUATIONS),
                                      width=12, state='readonly')),
            ('Ethnicity', ttk.Combobox(top, textvariable=self.eth_var,
                                       values=['white', 'black', 'mexican'],
                                       width=8, state='readonly')),
        ]):
            widget.pack(side=tk.RIGHT, padx=(0, 8))
            ttk.Label(top, text=label).pack(side=tk.RIGHT, padx=(4, 2))
        for var in (self.eq_var, self.eth_var, self.sex_var, self.height_var, self.age_var):
            var.trace_add('write', lambda *_: self.show_selected())

        # Left: file list, right: plots + table
        paned = ttk.PanedWindow(root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(paned)
        self.tree = ttk.Treeview(left, columns=('file',), show='tree headings', selectmode='browse')
        self.tree.heading('#0', text='Measurement')
        self.tree.heading('file', text='File')
        self.tree.column('#0', width=200)
        self.tree.column('file', width=150)
        sb = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.show_selected())
        paned.add(left, weight=1)

        right = ttk.Frame(paned)
        # small requested size: the canvas only takes the space left after the table
        self.figure = Figure(figsize=(6, 3))
        self.canvas = FigureCanvasTkAgg(self.figure, master=right)
        NavigationToolbar2Tk(self.canvas, right).update()

        cols = ('unit', 'parser', 'device', 'diff', 'pred', 'pct')
        self.table = ttk.Treeview(right, columns=cols, show='tree headings', height=len(ROWS))
        self.table.heading('#0', text='Parameter')
        for c, t in zip(cols, ('Unit', 'Parser', 'Device (xml)', 'Parser - device',
                               'Predicted', '% predicted')):
            self.table.heading(c, text=t)
            self.table.column(c, width=110, anchor=tk.E)
        self.table.column('#0', width=110)
        self.table.pack(side=tk.BOTTOM, fill=tk.X)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        # runs after matplotlib's own resize handler (add='+')
        self.canvas.get_tk_widget().bind('<Configure>', self._scale_figure, add='+')
        paned.add(right, weight=5)

        self.status_var = tk.StringVar()
        ttk.Label(root, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(
            side=tk.BOTTOM, fill=tk.X)

        if folder:
            self.load_folder(folder)

    def _scale_figure(self, event):
        # draw_figure is laid out for a 15 inch wide figure; keep that layout at any window size
        w, h = event.width, event.height
        if w < 50 or h < 50:
            return
        dpi = w / FIGURE_WIDTH_IN
        self.figure.set_dpi(dpi)
        self.figure.set_size_inches(w / dpi, h / dpi, forward=False)
        self.canvas.draw_idle()

    # ── folder and file list ────────────────────────────────────────────────

    def choose_folder(self):
        folder = filedialog.askdirectory(title='Select folder with .dt files')
        if folder:
            self.load_folder(folder)

    def load_folder(self, folder: str):
        self.folder = Path(folder)
        self.files = sorted(self.folder.rglob('*.dt'))
        self.folder_var.set(str(self.folder))
        self.tree.delete(*self.tree.get_children())
        for i, f in enumerate(self.files):
            rel = f.relative_to(self.folder)
            label = ' / '.join(rel.parts[:-1]) or '.'
            self.tree.insert('', tk.END, iid=str(i), text=label, values=(rel.name,))
        self.status_var.set(f'{len(self.files)} .dt files in {self.folder}')
        if self.files:
            self.tree.selection_set('0')
            self.tree.focus('0')
            self.tree.focus_set()
        else:
            self.figure.clear()
            self.canvas.draw_idle()
            self.table.delete(*self.table.get_children())

    # ── download from the device (USB) ──────────────────────────────────────

    def download_from_device(self):
        folder = filedialog.askdirectory(title='Folder for downloaded measurements '
                                               '(existing records are kept)')
        if not folder:
            return
        self.download_btn.state(['disabled'])
        messages = queue.Queue()

        def work():
            import spirometer_usb
            try:
                new, total = spirometer_usb.download(Path(folder), progress=messages.put)
                messages.put(('done', f'Downloaded {new} new of {total} records into {folder}'))
            except Exception as exc:  # reported in the status bar
                messages.put(('error', f'Download failed: {exc}'))

        def poll():
            while not messages.empty():
                msg = messages.get()
                if isinstance(msg, tuple):
                    self.download_btn.state(['!disabled'])
                    if msg[0] == 'done':
                        self.load_folder(folder)
                        messagebox.showinfo('Download', msg[1], parent=self.root)
                    else:
                        self.status_var.set(msg[1])
                        messagebox.showerror('Download', msg[1], parent=self.root)
                    return
                self.status_var.set(msg)
            self.root.after(100, poll)

        threading.Thread(target=work, daemon=True).start()
        poll()

    # ── one measurement ─────────────────────────────────────────────────────

    def _float(self, var):
        try:
            return float(var.get().replace(',', '.'))
        except ValueError:
            return None

    def show_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        path = self.files[int(sel[0])]
        try:
            result = sp.parse_dt(str(path))
            params = sp.compute_params(result['triplets'])
            device = read_device_xml(path)
        except Exception as exc:  # show the error, keep browsing other files
            self.figure.clear()
            self.canvas.draw_idle()
            self.table.delete(*self.table.get_children())
            self.status_var.set(f'ERROR {path}: {exc}')
            return

        sp.draw_figure(self.figure, result['triplets'], params, str(path.relative_to(self.folder)))
        self.canvas.draw_idle()

        age, height = self._float(self.age_var), self._float(self.height_var)
        pred = None
        if age and height:
            pred = sp.compute_predicted(age, height, self.sex_var.get() == 'male',
                                        EQUATIONS[self.eq_var.get()], self.eth_var.get())

        self.table.delete(*self.table.get_children())
        for label, unit, key, xml_name in ROWS:
            val, dev = params.get(key), device.get(xml_name)
            diff = val - dev if val is not None and dev is not None else None
            p = pred.get(key) if pred else None
            pct = val / p * 100 if p and val is not None else None
            self.table.insert('', tk.END, text=label, values=(
                unit, fmt(val, 3), fmt(dev), fmt(diff, 3), fmt(p), fmt(pct, 1)))

        when = device.get('_testtime') or '-'
        self.status_var.set(f'{path}   |   {result["n_points"]} points   |   '
                            f'device test time: {when}   |   '
                            f'{int(sel[0]) + 1}/{len(self.files)}')


def main():
    root = tk.Tk()
    SpirometerApp(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == '__main__':
    main()
