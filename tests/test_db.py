"""Tests of the SQLite storage."""
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import spirometer_db as sdb  # noqa: E402
import spirometer_parse as sp  # noqa: E402


@pytest.fixture
def db(tmp_path):
    d = sdb.Database(tmp_path / 'test.db')
    yield d
    d.close()


def sample_folder(tmp_path):
    """examples/ with the sample under a vendor-like name (the xml has no test time)."""
    f = tmp_path / 'in'
    f.mkdir()
    shutil.copy(ROOT / 'examples' / 'sample.dt', f / '20240102030405.dt')
    shutil.copy(ROOT / 'examples' / 'sample.xml', f / '20240102030405.xml')
    return f


def test_import_folder_is_idempotent(db, tmp_path):
    folder = sample_folder(tmp_path)
    assert db.import_folder(folder) == (1, 1)
    assert db.import_folder(folder) == (0, 1)
    (m,) = db.measurements()
    assert m['test_time'] == '2024-01-02 03:04:05'
    assert m['fvc'] == pytest.approx(8.76) and m['pef'] == pytest.approx(5.31)
    # the curve is stored unchanged
    assert m['dt'] == (ROOT / 'examples' / 'sample.dt').read_bytes()
    assert sp.parse_dt_bytes(m['dt'])['n_points'] == 641


def test_patients_and_assignment(db, tmp_path):
    db.import_folder(sample_folder(tmp_path))
    pid = db.add_patient(name='Test Person', birth_date='1980-05-01', sex='female', height_cm='170')
    mid = db.measurements()[0]['id']
    vid = db.add_visit(pid, '2024-01-02 03:00')
    db.assign_to_visit([mid], vid)
    (m,) = db.measurements(patient_id=pid)
    assert m['visit_time'] == '2024-01-02 03:00:00' and m['patient_name'] == 'Test Person'
    assert db.measurements(unassigned=True) == []
    assert [(v['id'], v['n']) for v in db.visits(pid)] == [(vid, 1)]
    db.delete_visit(vid)
    assert len(db.measurements(unassigned=True)) == 1  # measurement kept
    db.assign_to_visit([mid], db.add_visit(pid, '2024-01-02 03:00'))
    db.delete_patient(pid)
    assert len(db.measurements(unassigned=True)) == 1  # measurement kept


@pytest.mark.parametrize('fields', [{'name': ''}, {'name': 'X', 'birth_date': '1980-13-01'},
                                    {'name': 'X', 'sex': 'm'}, {'name': 'X', 'height': 1}])
def test_invalid_patient_rejected(db, fields):
    with pytest.raises(ValueError):
        db.add_patient(**fields)


def test_backup_and_restore(db, tmp_path):
    db.import_folder(sample_folder(tmp_path))
    db.add_patient(name='A')
    backup = tmp_path / 'backup.db'
    db.backup(backup)
    db.add_patient(name='B')  # change after the backup
    safety = db.restore(backup)
    assert [p['name'] for p in db.patients()] == ['A']
    assert len(db.measurements()) == 1
    # the state before the restore was saved
    assert [r[0] for r in sqlite3.connect(safety).execute('SELECT name FROM patients ORDER BY name')] \
        == ['A', 'B']


def test_restore_rejects_foreign_file(db, tmp_path):
    bad = tmp_path / 'bad.db'
    bad.write_bytes(b'not a database')
    with pytest.raises(ValueError):
        db.restore(bad)
    other = tmp_path / 'other.db'
    sqlite3.connect(other).execute('CREATE TABLE x (a)').connection.commit()
    with pytest.raises(ValueError):
        db.restore(other)


def test_add_measurement_unique_by_time(db):
    t = datetime(2024, 1, 1, 10, 0, 0)
    assert db.add_measurement(t, b'x', {'FVC': 1.0}, 'test')
    assert not db.add_measurement(t, b'y', {'FVC': 2.0}, 'test')
    assert db.has_measurement(t)


def test_age_at():
    assert sdb.age_at('2000-01-01', '2020-01-01 10:00:00') == pytest.approx(20, abs=0.01)
    assert sdb.age_at(None, '2020-01-01 10:00:00') is None


def test_invalid_visit_time_rejected(db):
    pid = db.add_patient(name='A')
    with pytest.raises(ValueError):
        db.add_visit(pid, '2024-02-30 10:00')


def test_delete_measurements(db, tmp_path):
    db.import_folder(sample_folder(tmp_path))
    (m,) = db.measurements()
    assert db.delete_measurements([m['id']]) == 1
    assert db.measurements() == []
    (tmp_path / 'again').mkdir()
    assert db.import_folder(sample_folder(tmp_path / 'again')) == (1, 1)  # can be imported again


def test_migration_from_version_1(tmp_path):
    """Version 1 kept patient_id in measurements; each patient-day becomes one visit."""
    path = tmp_path / 'v1.db'
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE patients (id INTEGER PRIMARY KEY, name TEXT NOT NULL, birth_date TEXT,
            sex TEXT, height_cm REAL, ethnicity TEXT NOT NULL DEFAULT 'white', email TEXT,
            note TEXT, created TEXT NOT NULL);
        CREATE TABLE measurements (id INTEGER PRIMARY KEY, test_time TEXT NOT NULL UNIQUE,
            test_type TEXT NOT NULL DEFAULT 'fvc', device_record INTEGER, height_cm REAL,
            weight_kg REAL, fvc REAL, fev1 REAL, fev1_fvc REAL, pef REAL, fef25 REAL, fef50 REAL,
            fef75 REAL, fef2575 REAL, dt BLOB NOT NULL, source TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            patient_id INTEGER REFERENCES patients(id) ON DELETE SET NULL);
        CREATE INDEX measurements_patient ON measurements(patient_id, test_time);
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO patients (id, name, created) VALUES (1, 'A', 'x');
        INSERT INTO measurements (test_time, dt, source, imported_at, patient_id) VALUES
            ('2024-01-01 10:05:00', x'00', 's', 'x', 1), ('2024-01-01 10:00:00', x'00', 's', 'x', 1),
            ('2024-02-01 09:00:00', x'00', 's', 'x', 1), ('2024-03-01 09:00:00', x'00', 's', 'x', NULL);
        PRAGMA user_version = 1;
    """)
    con.close()
    db = sdb.Database(path)
    try:
        assert [(v['visit_time'], v['n']) for v in db.visits(1)] == [
            ('2024-01-01 10:00:00', 2), ('2024-02-01 09:00:00', 1)]
        assert len(db.measurements(unassigned=True)) == 1
        assert 'patient_id' not in {r[1] for r in db.con.execute('PRAGMA table_info(measurements)')}
    finally:
        db.close()
    (backup,) = tmp_path.glob('v1.before-v2-*.db')  # the old database is kept
    assert sqlite3.connect(backup).execute('PRAGMA user_version').fetchone()[0] == 1


def test_newer_database_refused(tmp_path):
    path = tmp_path / 'new.db'
    sdb.Database(path).close()
    con = sqlite3.connect(path)
    con.execute(f'PRAGMA user_version = {sdb.SCHEMA_VERSION + 1}')
    con.commit()
    con.close()
    with pytest.raises(ValueError, match='newer program'):
        sdb.Database(path)


@pytest.mark.parametrize('fields', [
    {'name': 'X', 'birth_date': '1899-12-31'}, {'name': 'X', 'birth_date': '2999-01-01'},
    {'name': 'X', 'height_cm': '30'}, {'name': 'X', 'height_cm': 'abc'},
    {'name': 'X', 'email': 'no-at-sign'}, {'name': 'X', 'ethnicity': 'other'},
    {'name': 'X' * 300}, {'name': '   '}])
def test_implausible_patient_rejected(db, fields):
    with pytest.raises(ValueError):
        db.add_patient(**fields)


def test_patient_input_normalised(db):
    pid = db.add_patient(name='  A  ', height_cm='175,5', email=' a@b.cz ')
    p = db.patient(pid)
    assert (p['name'], p['height_cm'], p['email']) == ('A', 175.5, 'a@b.cz')


@pytest.mark.parametrize('when', ['1999-12-31 10:00', '2999-01-01 10:00', 'yesterday'])
def test_implausible_visit_time_rejected(db, when):
    pid = db.add_patient(name='A')
    with pytest.raises(ValueError):
        db.add_visit(pid, when)


def test_import_skips_bad_files(db, tmp_path):
    folder = sample_folder(tmp_path)
    (folder / '20240101000000.dt').write_bytes(b'garbage')
    (folder / 'not-a-time.dt').write_bytes((ROOT / 'examples' / 'sample.dt').read_bytes())
    with pytest.raises(ValueError):
        db.import_folder(folder)  # without an error list the first bad file stops
    errors = []
    assert db.import_folder(folder, errors)[1] == 3
    assert len(errors) == 2 and len(db.measurements()) == 1


def test_not_a_database_and_missing_folder(tmp_path):
    bad = tmp_path / 'bad.db'
    bad.write_bytes(b'this is not sqlite' * 100)
    with pytest.raises(ValueError):
        sdb.Database(bad)
    with pytest.raises(ValueError):
        sdb.Database(tmp_path / 'missing' / 'x.db')
