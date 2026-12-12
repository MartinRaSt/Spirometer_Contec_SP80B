"""Tests of the USB protocol helpers (no device needed)."""
import re
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import spirometer_parse as sp  # noqa: E402
import spirometer_usb as usb  # noqa: E402


def test_packets_and_checksum():
    assert usb.build_packet(0x87, 0) == bytes([0x87, 0x07])
    assert usb.build_packet(0x91, 1, 1, 0) == bytes([0x91, 1, 1, (0x91 + 2) & 0x7F])


@pytest.mark.parametrize('cmd', [0x93, 0x84, 0x83, 0x8B, 0x8A, 0x00])
def test_write_and_erase_commands_refused(cmd):
    with pytest.raises(ValueError):
        usb.build_packet(cmd, 0)


def test_record_end_modes_refused():
    with pytest.raises(ValueError):
        usb.build_packet(0x91, 0x7E, 1, 0)


def pack7(b7: bytes) -> bytes:
    """Inverse of usb.unpack7 (test helper)."""
    high = sum(((b >> 7) & 1) << i for i, b in enumerate(b7))
    return bytes([high]) + bytes(b & 0x7F for b in b7)


def test_unpack7_roundtrip():
    data = bytes([0x00, 0x7F, 0x80, 0xFF, 0x12, 0xA5, 0x5A])
    assert usb.unpack7(pack7(data)) == data


def sample_device_points():
    """Rebuild the device point list from the sample .dt (inverse of dt_bytes)."""
    r = sp.parse_dt(str(ROOT / 'examples' / 'sample.dt'))
    tr, foot = r['triplets'], r['footer']
    flows = [p[0] for p in tr[1:]] + [foot[0]]
    pts = [(t, v, f) for (_, t, v), f in zip(tr, flows)]
    return pts + [(foot[1], foot[2], foot[3])]


def test_decode_points_matches_encoding():
    pts = sample_device_points()
    raw = b''
    for t, v, f in pts:
        ti, fi, vi = round(t / 1e-4), round(f / 1e-3), round(v / 1e-3)
        raw += pack7(struct.pack('<I', ti)[:3] + struct.pack('<H', fi) + struct.pack('<H', vi))
    dec = usb.decode_points(raw, len(pts))
    assert max(abs(a - b) for p, q in zip(pts, dec) for a, b in zip(p, q)) < 1e-6


def test_dt_bytes_identical_to_vendor_file():
    original = (ROOT / 'examples' / 'sample.dt').read_bytes()
    rebuilt = usb.dt_bytes(sample_device_points())
    # 0x1C..0x1F: field of unknown meaning, not reproduced
    assert rebuilt[:0x1C] + rebuilt[0x20:] == original[:0x1C] + original[0x20:]


def test_decode_header_sample_record():
    # E1 reply recorded from the device for the sample measurement; date, weight and
    # height replaced by neutral values (2001-02-03 04:05:06, 70 kg, 175 cm) for privacy
    h = bytes.fromhex('e1 00 01 01 00 01 02 03 04 05 06 00 46 2f 01 03 00 6c 06 00 00 6f 02 23 03'
                      ' 00 00 00 00 13 04 67 01 03 02 23 01 7c 01 58 04 60 00 2a 00'.replace(' ', ''))
    h += bytes(64 - len(h))
    d = usb.decode_header(h)
    assert d['record'] == 1 and d['height'] == 175 and d['weight'] == 70
    assert str(d['time']) == '2001-02-03 04:05:06'
    xml = (ROOT / 'examples' / 'sample.xml').read_text(encoding='utf-8')
    vendor = {k: float(v) for k, v in re.findall(r'<name>(.*?)</name>\s*<value>(.*?)</value>', xml)}
    assert d['params'] == pytest.approx(vendor, abs=0.006)


class FakeDev:
    def __init__(self):
        self.written = []

    def write(self, data):
        self.written.append(bytes(data))


def fake_spirometer(monkeypatch, counts, times, reply=b'\xe3\x00'):
    """Spirometer without hardware: record_count returns counts in turn."""
    from datetime import datetime
    s = usb.Spirometer.__new__(usb.Spirometer)
    s.dev = FakeDev()
    counts = iter(counts)
    monkeypatch.setattr(s, 'record_count', lambda *a: next(counts))
    monkeypatch.setattr(s, 'records', lambda *a: iter(
        [({'record': i + 1, 'time': datetime.fromisoformat(t)}, []) for i, t in enumerate(times)]))
    monkeypatch.setattr(s, 'connect', lambda: None)
    monkeypatch.setattr(s, '_read', lambda: reply + bytes(62))
    return s


class FakeDb:
    def __init__(self, times):
        self.times = set(times)

    def has_measurement(self, t):
        return t.strftime('%Y-%m-%d %H:%M:%S') in self.times


T = ['2024-01-01 10:00:00', '2024-01-01 10:01:00']


def test_erase_refused_when_device_changed(monkeypatch):
    s = fake_spirometer(monkeypatch, [3], T)
    with pytest.raises(RuntimeError):
        s.erase_memory(FakeDb(T), expected_count=2)
    assert s.dev.written == []


def test_erase_refused_when_record_missing_in_db(monkeypatch):
    s = fake_spirometer(monkeypatch, [2], T)
    with pytest.raises(RuntimeError):
        s.erase_memory(FakeDb(T[:1]), expected_count=2)
    assert s.dev.written == []


def test_erase_sends_clear_command_and_verifies(monkeypatch):
    s = fake_spirometer(monkeypatch, [2, 0], T)
    s.erase_memory(FakeDb(T), expected_count=2)
    assert s.dev.written == [b'\x00\x93\x13' + bytes(62)]


def test_erase_detects_failure(monkeypatch):
    s = fake_spirometer(monkeypatch, [2, 2], T)  # device still holds records afterwards
    with pytest.raises(RuntimeError):
        s.erase_memory(FakeDb(T), expected_count=2)
