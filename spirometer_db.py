#!/usr/bin/env python3
"""
SQLite storage for patients and spirometry measurements.

A measurement keeps the parameters computed by the device and the curve as the
original .dt bytes (readable with spirometer_parse.parse_dt_bytes). Measurements
are unique by their device test time, so repeated imports add only new ones.
"""

import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

SCHEMA_VERSION = 1

# device parameter name -> column
PARAM_COLUMNS = {
    'FVC': 'fvc', 'FEV1': 'fev1', 'FEV1/FVC': 'fev1_fvc', 'PEF': 'pef',
    'FEF25': 'fef25', 'FEF50': 'fef50', 'FEF75': 'fef75', 'FEF2575': 'fef2575',
}
PATIENT_FIELDS = ('name', 'birth_date', 'sex', 'height_cm', 'ethnicity', 'email', 'note')

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS patients (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    birth_date  TEXT,
    sex         TEXT CHECK (sex IN ('male', 'female')),
    height_cm   REAL,
    ethnicity   TEXT NOT NULL DEFAULT 'white',
    email       TEXT,
    note        TEXT,
    created     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS measurements (
    id            INTEGER PRIMARY KEY,
    test_time     TEXT NOT NULL UNIQUE,
    test_type     TEXT NOT NULL DEFAULT 'fvc',
    device_record INTEGER,
    height_cm     REAL,
    weight_kg     REAL,
    {', '.join(f'{c} REAL' for c in PARAM_COLUMNS.values())},
    dt            BLOB NOT NULL,
    source        TEXT NOT NULL,
    imported_at   TEXT NOT NULL,
    patient_id    INTEGER REFERENCES patients(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS measurements_patient ON measurements(patient_id, test_time);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec='seconds')


def check_database(path: Path) -> None:
    """Raise ValueError unless path is an intact database of this application."""
    try:
        con = sqlite3.connect(f'file:{Path(path).as_posix()}?mode=ro', uri=True)
        try:
            if con.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('database integrity check failed')
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'patients', 'measurements', 'settings'} <= tables:
                raise ValueError('not a spirometer database (tables missing)')
            if con.execute('PRAGMA user_version').fetchone()[0] > SCHEMA_VERSION:
                raise ValueError('database was created by a newer version of this program')
        finally:
            con.close()
    except sqlite3.DatabaseError as exc:
        raise ValueError(f'not a valid database: {exc}') from exc


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.con = sqlite3.connect(self.path)
        self.con.row_factory = sqlite3.Row
        self.con.execute('PRAGMA foreign_keys = ON')
        self.con.executescript(SCHEMA)
        self.con.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
        self.con.commit()

    def close(self):
        self.con.close()

    # ── measurements ────────────────────────────────────────────────────────

    def add_measurement(self, test_time: datetime, dt: bytes, params: dict, source: str,
                        height=None, weight=None, device_record=None) -> bool:
        """Insert one measurement; returns False if one with the same test time exists."""
        cols = {PARAM_COLUMNS[k]: v for k, v in params.items() if k in PARAM_COLUMNS}
        row = dict(test_time=test_time.strftime('%Y-%m-%d %H:%M:%S'), dt=dt, source=source,
                   height_cm=height, weight_kg=weight, device_record=device_record,
                   imported_at=_now(), **cols)
        cur = self.con.execute(
            f'INSERT OR IGNORE INTO measurements ({", ".join(row)}) '
            f'VALUES ({", ".join("?" * len(row))})', list(row.values()))
        self.con.commit()
        return cur.rowcount == 1

    def has_measurement(self, test_time: datetime) -> bool:
        return self.con.execute('SELECT 1 FROM measurements WHERE test_time = ?',
                                (test_time.strftime('%Y-%m-%d %H:%M:%S'),)).fetchone() is not None

    def import_file(self, dt_path: Path) -> bool:
        """Import a .dt file and the .xml next to it (vendor or spirometer_usb format)."""
        dt_path = Path(dt_path)
        params, height, weight, when = {}, None, None, None
        xml_path = dt_path.with_suffix('.xml')
        if xml_path.exists():
            root = ET.parse(xml_path).getroot()
            for p in root.iter('param'):
                try:
                    params[p.findtext('name')] = float(p.findtext('value'))
                except (TypeError, ValueError):
                    pass
            text = root.findtext('baseinfo/testtime') or ''
            if text:
                when = datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
            height = _num(root.findtext('baseinfo/height'))
            weight = _num(root.findtext('baseinfo/weight'))
        if when is None:
            m = re.fullmatch(r'\d{14}', dt_path.stem)
            if not m:
                raise ValueError(f'{dt_path}: no test time in .xml or file name')
            when = datetime.strptime(dt_path.stem, '%Y%m%d%H%M%S')
        return self.add_measurement(when, dt_path.read_bytes(), params, f'file:{dt_path.name}',
                                    height, weight)

    def import_folder(self, folder: Path) -> tuple:
        """Import every .dt below folder; returns (new, total)."""
        files = sorted(Path(folder).rglob('*.dt'))
        return sum(self.import_file(f) for f in files), len(files)

    def measurements(self, patient_id=None, unassigned=False) -> list:
        sql = ('SELECT m.*, p.name AS patient_name FROM measurements m '
               'LEFT JOIN patients p ON p.id = m.patient_id')
        args = ()
        if unassigned:
            sql += ' WHERE m.patient_id IS NULL'
        elif patient_id is not None:
            sql += ' WHERE m.patient_id = ?'
            args = (patient_id,)
        return self.con.execute(sql + ' ORDER BY m.test_time', args).fetchall()

    def measurement(self, mid: int):
        return self.con.execute('SELECT * FROM measurements WHERE id = ?', (mid,)).fetchone()

    def assign(self, measurement_ids, patient_id) -> None:
        """Assign measurements to a patient (patient_id None = unassign)."""
        self.con.executemany('UPDATE measurements SET patient_id = ? WHERE id = ?',
                             [(patient_id, i) for i in measurement_ids])
        self.con.commit()

    # ── patients ────────────────────────────────────────────────────────────

    def add_patient(self, **fields) -> int:
        data = _patient_data(fields)
        cur = self.con.execute(
            f'INSERT INTO patients ({", ".join(data)}, created) '
            f'VALUES ({", ".join("?" * len(data))}, ?)', [*data.values(), _now()])
        self.con.commit()
        return cur.lastrowid

    def update_patient(self, pid: int, **fields) -> None:
        data = _patient_data(fields)
        self.con.execute(f'UPDATE patients SET {", ".join(f"{k} = ?" for k in data)} WHERE id = ?',
                         [*data.values(), pid])
        self.con.commit()

    def delete_patient(self, pid: int) -> None:
        """Delete a patient; their measurements are kept as unassigned."""
        self.con.execute('DELETE FROM patients WHERE id = ?', (pid,))
        self.con.commit()

    def patients(self) -> list:
        return self.con.execute('SELECT * FROM patients ORDER BY name').fetchall()

    def patient(self, pid: int):
        return self.con.execute('SELECT * FROM patients WHERE id = ?', (pid,)).fetchone()

    # ── settings ────────────────────────────────────────────────────────────

    def get_setting(self, key: str, default=''):
        r = self.con.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
        return r[0] if r else default

    def set_setting(self, key: str, value) -> None:
        self.con.execute('INSERT OR REPLACE INTO settings VALUES (?, ?)', (key, str(value)))
        self.con.commit()

    # ── backup / restore ────────────────────────────────────────────────────

    def backup(self, target: Path) -> None:
        target = Path(target)
        if target.resolve() == self.path.resolve():
            raise ValueError('backup target is the database itself')
        dst = sqlite3.connect(target)
        try:
            self.con.backup(dst)
        finally:
            dst.close()
        check_database(target)

    def restore(self, source: Path) -> Path:
        """Replace the content by a backup; the current content is saved first.

        Returns the path of the automatic safety backup.
        """
        source = Path(source)
        check_database(source)
        safety = self.path.with_name(
            f'{self.path.stem}.before-restore-{datetime.now():%Y%m%d-%H%M%S}.db')
        self.backup(safety)
        src = sqlite3.connect(source)
        try:
            src.backup(self.con)
        finally:
            src.close()
        self.con.executescript(SCHEMA)  # backups of older schema versions get new tables
        self.con.commit()
        return safety


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _patient_data(fields: dict) -> dict:
    unknown = set(fields) - set(PATIENT_FIELDS)
    if unknown:
        raise ValueError(f'unknown patient fields: {sorted(unknown)}')
    data = {k: (v if v != '' else None) for k, v in fields.items()}
    if 'name' in data and not (data['name'] or '').strip():
        raise ValueError('patient name is required')
    if data.get('birth_date'):
        date.fromisoformat(data['birth_date'])  # raises ValueError on a bad date
    if data.get('height_cm') is not None:
        data['height_cm'] = float(data['height_cm'])
    if data.get('sex') not in (None, 'male', 'female'):
        raise ValueError("sex must be 'male' or 'female'")
    if 'ethnicity' in data and data['ethnicity'] is None:
        data['ethnicity'] = 'white'
    return data


def age_at(birth_date: str, when: str):
    """Age in years (float) at the test time, None if the birth date is unknown."""
    if not birth_date:
        return None
    b = date.fromisoformat(birth_date)
    t = datetime.strptime(when[:10], '%Y-%m-%d').date()
    return (t - b).days / 365.25
