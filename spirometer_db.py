#!/usr/bin/env python3
"""
SQLite storage for patients, visits (examinations) and spirometry measurements.

A patient has visits; a visit has a time and one or more measurements (blows).
A measurement keeps the parameters computed by the device and the curve as the
original .dt bytes (readable with spirometer_parse.parse_dt_bytes). Measurements
are unique by their device test time, so repeated imports add only new ones.
A measurement without a visit is "unassigned".
"""

import re
import sqlite3
import struct
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path

import spirometer_parse as sp

APP_VERSION = '1.6.0'
# Version of the database layout, stored in PRAGMA user_version. Changing the layout:
# raise SCHEMA_VERSION, update SCHEMA (new databases) and add a step to MIGRATIONS
# (existing databases, one step per version).
SCHEMA_VERSION = 2

# device parameter name -> column
PARAM_COLUMNS = {
    'FVC': 'fvc', 'FEV1': 'fev1', 'FEV1/FVC': 'fev1_fvc', 'PEF': 'pef',
    'FEF25': 'fef25', 'FEF50': 'fef50', 'FEF75': 'fef75', 'FEF2575': 'fef2575',
}
PATIENT_FIELDS = ('name', 'birth_date', 'sex', 'height_cm', 'ethnicity', 'email', 'note')
TIME_FORMAT = '%Y-%m-%d %H:%M:%S'
# plausibility limits of user input
HEIGHT_RANGE_CM = (40, 250)
EARLIEST_DATE = date(1900, 1, 1)
MAX_TEXT = 200
EMAIL_RE = re.compile(r'[^@\s]+@[^@\s]+\.[^@\s]+')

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
CREATE TABLE IF NOT EXISTS visits (
    id          INTEGER PRIMARY KEY,
    patient_id  INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    visit_time  TEXT NOT NULL,
    note        TEXT,
    created     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS visits_patient ON visits(patient_id, visit_time);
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
    visit_id      INTEGER REFERENCES visits(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""
POST_SCHEMA = 'CREATE INDEX IF NOT EXISTS measurements_visit ON measurements(visit_id, test_time);'

MEASUREMENT_SELECT = """
SELECT m.*, v.visit_time, v.patient_id, p.name AS patient_name
FROM measurements m
LEFT JOIN visits v ON v.id = m.visit_id
LEFT JOIN patients p ON p.id = v.patient_id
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


def _migrate_to_2(con) -> None:
    """Version 1 assigned measurements directly to patients (measurements.patient_id).

    Each patient's measurements of one day become one visit at the time of the first one.
    """
    cols = {r[1] for r in con.execute('PRAGMA table_info(measurements)')}
    if 'patient_id' not in cols:
        return
    con.execute('ALTER TABLE measurements ADD COLUMN visit_id INTEGER '
                'REFERENCES visits(id) ON DELETE SET NULL')
    groups = con.execute("""SELECT patient_id, substr(test_time, 1, 10) AS day, min(test_time)
                            FROM measurements WHERE patient_id IS NOT NULL
                            GROUP BY patient_id, day""").fetchall()
    for pid, day, first in groups:
        vid = con.execute('INSERT INTO visits (patient_id, visit_time, created) VALUES (?, ?, ?)',
                          (pid, first, _now())).lastrowid
        con.execute("""UPDATE measurements SET visit_id = ?
                       WHERE patient_id = ? AND substr(test_time, 1, 10) = ?""", (vid, pid, day))
    con.execute('DROP INDEX IF EXISTS measurements_patient')
    con.execute('ALTER TABLE measurements DROP COLUMN patient_id')


# version -> step that converts a database of version - 1
MIGRATIONS = {2: _migrate_to_2}


class Database:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.parent.is_dir():
            raise ValueError(f'folder {self.path.parent} does not exist')
        # timeout: the download thread uses a second connection to the same file
        self.con = sqlite3.connect(self.path, timeout=10)
        self.con.row_factory = sqlite3.Row
        try:
            self.con.execute('PRAGMA foreign_keys = ON')
            self._prepare()
        except sqlite3.DatabaseError as exc:
            self.con.close()
            raise ValueError(f'{self.path} is not a valid database: {exc}') from exc

    @property
    def schema_version(self) -> int:
        return self.con.execute('PRAGMA user_version').fetchone()[0]

    def _prepare(self):
        version = self.schema_version
        if version > SCHEMA_VERSION:
            self.con.close()
            raise ValueError(f'{self.path} has database version {version}, this program '
                             f'supports up to {SCHEMA_VERSION}; use a newer program')
        has_data = self.con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'measurements'").fetchone() is not None
        if has_data and version < SCHEMA_VERSION:  # keep the old database before converting
            self.backup(self.path.with_name(
                f'{self.path.stem}.before-v{SCHEMA_VERSION}-{datetime.now():%Y%m%d-%H%M%S}.db'),
                check=False)
        with self.con:
            self.con.executescript(SCHEMA)
            if has_data:
                for v in range(max(version, 1) + 1, SCHEMA_VERSION + 1):
                    MIGRATIONS[v](self.con)
            self.con.executescript(POST_SCHEMA)
            self.con.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')

    def close(self):
        self.con.close()

    # ── measurements ────────────────────────────────────────────────────────

    def add_measurement(self, test_time: datetime, dt: bytes, params: dict, source: str,
                        height=None, weight=None, device_record=None) -> bool:
        """Insert one measurement; returns False if one with the same test time exists."""
        cols = {PARAM_COLUMNS[k]: v for k, v in params.items() if k in PARAM_COLUMNS}
        row = dict(test_time=test_time.strftime(TIME_FORMAT), dt=dt, source=source,
                   height_cm=height, weight_kg=weight, device_record=device_record,
                   imported_at=_now(), **cols)
        cur = self.con.execute(
            f'INSERT OR IGNORE INTO measurements ({", ".join(row)}) '
            f'VALUES ({", ".join("?" * len(row))})', list(row.values()))
        self.con.commit()
        return cur.rowcount == 1

    def has_measurement(self, test_time: datetime) -> bool:
        return self.con.execute('SELECT 1 FROM measurements WHERE test_time = ?',
                                (test_time.strftime(TIME_FORMAT),)).fetchone() is not None

    def import_file(self, dt_path: Path) -> bool:
        """Import a .dt file and the .xml next to it (vendor or spirometer_usb format)."""
        dt_path = Path(dt_path)
        data = dt_path.read_bytes()
        try:
            n = sp.parse_dt_bytes(data)['n_points']
        except (ValueError, struct.error) as exc:
            raise ValueError(f'{dt_path.name}: not a valid .dt file ({exc})') from exc
        if n < 2:
            raise ValueError(f'{dt_path.name}: the curve has no points')
        params, height, weight, when = {}, None, None, None
        xml_path = dt_path.with_suffix('.xml')
        if xml_path.exists():
            try:
                root = ET.parse(xml_path).getroot()
            except ET.ParseError as exc:
                raise ValueError(f'{xml_path.name}: invalid XML ({exc})') from exc
            for p in root.iter('param'):
                try:
                    params[p.findtext('name')] = float(p.findtext('value'))
                except (TypeError, ValueError):
                    pass
            text = root.findtext('baseinfo/testtime') or ''
            if text:
                try:
                    when = datetime.strptime(text, TIME_FORMAT)
                except ValueError as exc:
                    raise ValueError(f'{xml_path.name}: bad test time "{text}"') from exc
            height = _num(root.findtext('baseinfo/height'))
            weight = _num(root.findtext('baseinfo/weight'))
        if when is None:
            if not re.fullmatch(r'\d{14}', dt_path.stem):
                raise ValueError(f'{dt_path}: no test time in .xml or file name')
            try:
                when = datetime.strptime(dt_path.stem, '%Y%m%d%H%M%S')
            except ValueError as exc:
                raise ValueError(f'{dt_path.name}: file name is not a valid time') from exc
        return self.add_measurement(when, data, params, f'file:{dt_path.name}',
                                    height, weight)

    def import_folder(self, folder: Path, errors=None) -> tuple:
        """Import every .dt below folder; returns (new, total).

        errors None: the first bad file raises ValueError. errors a list: bad files are
        skipped and their messages appended to it.
        """
        folder = Path(folder)
        if not folder.is_dir():
            raise ValueError(f'{folder} is not a folder')
        files = sorted(folder.rglob('*.dt'))
        new = 0
        for f in files:
            try:
                new += self.import_file(f)
            except (ValueError, OSError) as exc:
                if errors is None:
                    raise ValueError(str(exc)) from exc
                errors.append(f'{f}: {exc}' if str(f.name) not in str(exc) else str(exc))
        return new, len(files)

    def measurements(self, patient_id=None, unassigned=False, visit_id=None) -> list:
        """Measurements with visit_time, patient_id and patient_name, ordered by time."""
        where, args = '', ()
        if unassigned:
            where = 'WHERE m.visit_id IS NULL'
        elif visit_id is not None:
            where, args = 'WHERE m.visit_id = ?', (visit_id,)
        elif patient_id is not None:
            where, args = 'WHERE v.patient_id = ?', (patient_id,)
        return self.con.execute(f'{MEASUREMENT_SELECT} {where} ORDER BY m.test_time',
                                args).fetchall()

    def measurement(self, mid: int):
        return self.con.execute(f'{MEASUREMENT_SELECT} WHERE m.id = ?', (mid,)).fetchone()

    def assign_to_visit(self, measurement_ids, visit_id) -> None:
        """Put measurements into a visit (visit_id None = remove them from their visit)."""
        self.con.executemany('UPDATE measurements SET visit_id = ? WHERE id = ?',
                             [(visit_id, i) for i in measurement_ids])
        self.con.commit()

    def delete_measurements(self, measurement_ids) -> int:
        """Delete measurements (curve included); returns the number deleted."""
        cur = self.con.executemany('DELETE FROM measurements WHERE id = ?',
                                   [(i,) for i in measurement_ids])
        self.con.commit()
        return cur.rowcount

    # ── visits ──────────────────────────────────────────────────────────────

    def add_visit(self, patient_id: int, visit_time, note=None) -> int:
        cur = self.con.execute(
            'INSERT INTO visits (patient_id, visit_time, note, created) VALUES (?, ?, ?, ?)',
            (patient_id, _visit_time(visit_time), note or None, _now()))
        self.con.commit()
        return cur.lastrowid

    def visit_at(self, patient_id: int, visit_time) -> int:
        """Id of the patient's visit at visit_time; the visit is created if missing."""
        r = self.con.execute('SELECT id FROM visits WHERE patient_id = ? AND visit_time = ?',
                             (patient_id, _visit_time(visit_time))).fetchone()
        return r[0] if r else self.add_visit(patient_id, visit_time)

    def update_visit(self, vid: int, visit_time, note=None) -> None:
        self.con.execute('UPDATE visits SET visit_time = ?, note = ? WHERE id = ?',
                         (_visit_time(visit_time), note or None, vid))
        self.con.commit()

    def delete_visit(self, vid: int) -> None:
        """Delete a visit; its measurements are kept as unassigned."""
        self.con.execute('DELETE FROM visits WHERE id = ?', (vid,))
        self.con.commit()

    def visits(self, patient_id: int) -> list:
        """Visits of a patient with the number of measurements (n), ordered by time."""
        return self.con.execute("""
            SELECT v.*, count(m.id) AS n FROM visits v
            LEFT JOIN measurements m ON m.visit_id = v.id
            WHERE v.patient_id = ? GROUP BY v.id ORDER BY v.visit_time""",
                                (patient_id,)).fetchall()

    def visit(self, vid: int):
        return self.con.execute('SELECT * FROM visits WHERE id = ?', (vid,)).fetchone()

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
        """Delete a patient and their visits; the measurements are kept as unassigned."""
        self.con.execute('DELETE FROM patients WHERE id = ?', (pid,))
        self.con.commit()

    def patients(self) -> list:
        """Patients with the number of visits and measurements."""
        return self.con.execute("""
            SELECT p.*, count(DISTINCT v.id) AS n_visits, count(m.id) AS n_measurements
            FROM patients p LEFT JOIN visits v ON v.patient_id = p.id
            LEFT JOIN measurements m ON m.visit_id = v.id
            GROUP BY p.id ORDER BY p.name""").fetchall()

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

    def backup(self, target: Path, check=True) -> None:
        target = Path(target)
        if target.resolve() == self.path.resolve():
            raise ValueError('backup target is the database itself')
        dst = sqlite3.connect(target)
        try:
            self.con.backup(dst)
        finally:
            dst.close()
        if check:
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
        self._prepare()  # backups of an older version are migrated
        return safety


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _visit_time(value) -> str:
    """Accept datetime or 'YYYY-MM-DD HH:MM[:SS]'; store as 'YYYY-MM-DD HH:MM:SS'."""
    if isinstance(value, datetime):
        return value.strftime(TIME_FORMAT)
    text = str(value).strip()
    for fmt in (TIME_FORMAT, '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            when = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if not datetime(2000, 1, 1) <= when <= datetime.now() + timedelta(days=1):
            raise ValueError(f'visit time "{text}" must be between 2000 and today')
        return when.strftime(TIME_FORMAT)
    raise ValueError(f'visit time "{text}" is not YYYY-MM-DD HH:MM')


def _patient_data(fields: dict) -> dict:
    unknown = set(fields) - set(PATIENT_FIELDS)
    if unknown:
        raise ValueError(f'unknown patient fields: {sorted(unknown)}')
    data = {k: (v.strip() if isinstance(v, str) else v) for k, v in fields.items()}
    data = {k: (v if v != '' else None) for k, v in data.items()}
    if 'name' in data and not data['name']:
        raise ValueError('patient name is required')
    for k in ('name', 'email', 'note'):
        if data.get(k) and len(data[k]) > MAX_TEXT * (5 if k == 'note' else 1):
            raise ValueError(f'{k} is too long')
    if data.get('birth_date'):
        try:
            born = date.fromisoformat(data['birth_date'])
        except ValueError:
            raise ValueError(f'birth date "{data["birth_date"]}" is not a valid date '
                             'YYYY-MM-DD') from None
        if not EARLIEST_DATE <= born <= date.today():
            raise ValueError('birth date must be between 1900 and today')
    if data.get('height_cm') is not None:
        try:
            data['height_cm'] = float(str(data['height_cm']).replace(',', '.'))
        except ValueError:
            raise ValueError(f'height "{data["height_cm"]}" is not a number') from None
        if not HEIGHT_RANGE_CM[0] <= data['height_cm'] <= HEIGHT_RANGE_CM[1]:
            raise ValueError(f'height must be {HEIGHT_RANGE_CM[0]}-{HEIGHT_RANGE_CM[1]} cm')
    if data.get('email') and not EMAIL_RE.fullmatch(data['email']):
        raise ValueError(f'e-mail "{data["email"]}" is not valid')
    if data.get('ethnicity') not in (None, 'white', 'black', 'mexican'):
        raise ValueError("ethnicity must be 'white', 'black' or 'mexican'")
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
