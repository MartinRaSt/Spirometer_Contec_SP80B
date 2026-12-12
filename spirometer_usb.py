#!/usr/bin/env python3
"""
Download FVC measurements from a CONTEC SP80B spirometer over USB (HID),
without the vendor software. Protocol notes: documentation/usb_protocol.md

Requests go through build_packet, which allows read commands only. The single
exception is Spirometer.erase_memory (command 0x93), which erases the whole device
memory and refuses to run unless every stored record is already in the database.

Usage:
    python spirometer_usb.py --list
    python spirometer_usb.py --db spirometer.db       (into the database used by the GUI)
    python spirometer_usb.py --out device_download    (as .dt + .xml files)
"""

import argparse
import math
import struct
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

VID, PID = 0x0483, 0x0474
REPORT = 64
TYPE_FVC = 1
RETRIES = 5

# Read-only commands and their request length (from DataTraffic.dll).
# 0x87 handshake, 0x81 product, 0x82 version, 0x90 record counts,
# 0x91 record header, 0x92 record curve.
READ_COMMANDS = {0x87: 2, 0x81: 2, 0x82: 2, 0x90: 2, 0x91: 4, 0x92: 3}
RECORD_MODES = {0: 'first', 1: 'next', 2: 'repeat'}
# float32 scale constants as stored in DataTraffic.dll; using them gives byte-identical .dt files
SCALE_TIME = struct.unpack('<f', struct.pack('<f', 1e-4))[0]
SCALE_MILLI = struct.unpack('<f', struct.pack('<f', 1e-3))[0]


def w14(lo: int, hi: int) -> int:
    """Two 7-bit data bytes -> 14-bit number."""
    return (lo & 0x7F) | ((hi & 0x7F) << 7)


def checksum(data: bytes) -> int:
    return sum(data) & 0x7F


def build_packet(cmd: int, *args: int) -> bytes:
    """Request packet; refuses every command that is not a known read command."""
    if cmd not in READ_COMMANDS:
        raise ValueError(f'command {cmd:#04x} is not an allowed read command')
    if cmd == 0x91 and args[0] not in RECORD_MODES:
        raise ValueError(f'record mode {args[0]:#04x} not allowed')
    body = bytearray(READ_COMMANDS[cmd])
    body[0] = cmd
    body[1:1 + len(args)] = bytes(args)
    body[-1] = checksum(body[:-1])
    return bytes(body)


def unpack7(group: bytes) -> bytes:
    """8 bytes (first = high bits) -> 7 bytes."""
    return bytes((group[k] & 0x7F) | (((group[0] >> (k - 1)) & 1) << 7) for k in range(1, 8))


def decode_points(data: bytes, n: int) -> list:
    """E2 payload -> list of (time_s, volume_L, flow_L_s) as sent by the device."""
    pts = []
    for i in range(n):
        b = unpack7(data[8 * i: 8 * i + 8])
        t = b[0] | b[1] << 8 | b[2] << 16
        flow = b[3] | b[4] << 8
        vol = b[5] | b[6] << 8
        pts.append((t * SCALE_TIME, vol * SCALE_MILLI, flow * SCALE_MILLI))
    return pts


def decode_header(h: bytes) -> dict:
    """E1 record header (FVC). Offsets verified against vendor .xml files."""
    values = [w14(h[i], h[i + 1]) for i in range(0x11, 0x11 + 2 * 13, 2)]
    return {
        'record': w14(h[3], h[4]),
        'time': datetime(2000 + h[5], h[6], h[7], h[8], h[9], h[10]),
        'weight': h[12],
        'height': w14(h[13], h[14]),
        # mapping verified on 52 records against the vendor .xml files
        'params': {
            'FVC': values[0] / 100, 'FEV1': values[2] / 100, 'FEV1/FVC': values[3] / 10,
            'PEF': values[6] / 100, 'FEF25': values[7] / 100, 'FEF50': values[8] / 100,
            'FEF75': values[9] / 100, 'FEF2575': values[10] / 100,
        },
        'raw_values': values,
    }


def dt_bytes(pts: list) -> bytes:
    """Device points -> .dt file as written by Spirometer(Lite).

    The vendor file stores points 0..n-2 as (flow of the previous sample, time, volume)
    and the last sample in the footer; verified byte-exact on recorded files.
    """
    n = len(pts) - 1
    fvc = struct.unpack('<f', struct.pack('<f', pts[-1][1]))[0]  # float32 first, as the vendor app
    head = bytearray(0x60)
    head[:5] = b'2.0.0'
    # 0x1C: meaning unknown (not used by spirometer_parse), left 0
    struct.pack_into('<I', head, 0x18, n)
    struct.pack_into('<ff', head, 0x20, 2 * fvc + 1, fvc)
    body = b''.join(struct.pack('<fff', pts[i - 1][2] if i else 0.0, pts[i][0], pts[i][1])
                    for i in range(n))
    foot = struct.pack('<4f', pts[n - 1][2], pts[n][0], pts[n][1], pts[n][2])
    return bytes(head) + body + foot


def xml_bytes(h: dict) -> bytes:
    root = ET.Element('diagnosis')
    base = ET.SubElement(root, 'baseinfo')
    for tag, val in (('testtime', h['time'].strftime('%Y-%m-%d %H:%M:%S')), ('testtype', 'fvc'),
                     ('height', h['height']), ('weight', h['weight']),
                     ('source', 'spirometer_usb.py, values computed by the device'),
                     ('raw', ' '.join(map(str, h['raw_values'])))):
        ET.SubElement(base, tag).text = str(val)
    units = {'FVC': 'L', 'FEV1': 'L', 'FEV1/FVC': '%'}
    for name, val in h['params'].items():
        p = ET.SubElement(root, 'param', unit=units.get(name, 'L/s'))
        ET.SubElement(p, 'name').text = name
        ET.SubElement(p, 'value').text = f'{val:.2f}'
    ET.indent(root)
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


class Spirometer:
    def __init__(self):
        import hid  # imported here so the decoding helpers work without hidapi
        self.dev = hid.device()
        try:
            self.dev.open(VID, PID)
        except OSError as exc:
            raise RuntimeError('spirometer not found (USB 0483:0474); is it connected and on?') from exc

    def close(self):
        self.dev.close()

    def _read(self) -> bytes:
        r = bytes(self.dev.read(REPORT, timeout_ms=2000))
        if not r:
            raise TimeoutError('no reply from the spirometer')
        return r

    def request(self, cmd: int, *args: int) -> bytes:
        p = build_packet(cmd, *args)
        self.dev.write(b'\x00' + p + bytes(REPORT - len(p)))
        return self._read()

    def connect(self):
        if self.request(0x87, 0)[0] != 0xF7:
            raise RuntimeError('handshake failed')

    def record_count(self, test_type: int = TYPE_FVC) -> int:
        r = self.request(0x90, 0)
        if r[0] != 0xE0:
            raise RuntimeError(f'unexpected reply {r[:4].hex()} to record count')
        return w14(r[2 * test_type - 1], r[2 * test_type])

    def _curve(self, record: int) -> list:
        r = self.request(0x92, 0)
        if r[0] != 0xE2 or w14(r[1], r[2]) != record:
            raise RuntimeError(f'curve reply does not match record {record}')
        n = w14(r[3], r[4])
        size = n * 8 + 6
        buf = bytearray(r)
        for _ in range(math.ceil(size / REPORT) - 1):
            buf += self._read()
        if checksum(buf[:size - 1]) != buf[size - 1]:
            raise RuntimeError(f'curve checksum error in record {record}')
        return decode_points(bytes(buf[5:size - 1]), n)

    def erase_memory(self, db, expected_count: int) -> None:
        """Erase ALL measurements in the device (command 0x93, reply E3 00 = success).

        Safety checks right before erasing: the device holds exactly expected_count
        records (nothing new since the last download) and every one of them is in db.
        """
        if self.record_count() != expected_count:
            raise RuntimeError('the device content changed since the download; download again')
        for header, _ in self.records():
            if not db.has_measurement(header['time']):
                raise RuntimeError(f'record {header["record"]} ({header["time"]}) is not in the '
                                   'database; nothing was erased')
        self.connect()  # leave the upload state first, as the vendor app does
        p = bytes([0x93, 0x93 & 0x7F])  # deliberately not via build_packet (read-only list)
        self.dev.write(b'\x00' + p + bytes(REPORT - len(p)))
        r = self._read()
        if r[0] != 0xE3 or r[1] != 0:
            raise RuntimeError(f'erase failed, reply {r[:4].hex()}')
        if self.record_count() != 0:
            raise RuntimeError('erase reported success but the device still holds records')

    def records(self, test_type: int = TYPE_FVC):
        """Yield (header dict, device points) for every stored record."""
        count = self.record_count(test_type)
        for i in range(count):
            mode = 0 if i == 0 else 1
            for attempt in range(RETRIES):
                try:
                    h = self.request(0x91, mode, test_type, 0)
                    if h[0] != 0xE1 or h[1] > 2:
                        raise RuntimeError(f'unexpected header reply {h[:4].hex()}')
                    header = decode_header(h)
                    yield header, self._curve(header['record'])
                    break
                except (RuntimeError, TimeoutError):
                    if attempt == RETRIES - 1:
                        raise
                    mode = 2  # ask the device to repeat the record


def download(out_dir: Path, progress=print) -> tuple:
    """Save every FVC record as <out>/<date>/<stamp>.dt + .xml; existing files are kept."""
    out_dir = Path(out_dir)
    dev = Spirometer()
    new = total = 0
    try:
        dev.connect()
        for header, pts in dev.records():
            total += 1
            stamp = header['time'].strftime('%Y%m%d%H%M%S')
            base = out_dir / header['time'].strftime('%Y-%m-%d') / stamp
            if base.with_suffix('.dt').exists():
                progress(f'record {header["record"]}: {stamp} already saved')
                continue
            base.parent.mkdir(parents=True, exist_ok=True)
            base.with_suffix('.xml').write_bytes(xml_bytes(header))
            base.with_suffix('.dt').write_bytes(dt_bytes(pts))  # written last: marks a complete record
            new += 1
            progress(f'record {header["record"]}: {stamp} saved ({len(pts) - 1} points)')
    finally:
        dev.close()
    return new, total


def download_to_db(db, progress=print) -> tuple:
    """Store every FVC record in the database; returns (new, total on device)."""
    dev = Spirometer()
    new = total = 0
    try:
        dev.connect()
        for header, pts in dev.records():
            total += 1
            added = db.add_measurement(header['time'], dt_bytes(pts), header['params'],
                                       'device', header['height'], header['weight'],
                                       header['record'])
            new += added
            progress(f'record {header["record"]}: {header["time"]} '
                     f'{"saved" if added else "already in database"}')
    finally:
        dev.close()
    return new, total


def erase_device(db, expected_count: int) -> None:
    dev = Spirometer()
    try:
        dev.connect()
        dev.erase_memory(db, expected_count)
    finally:
        dev.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    ap = argparse.ArgumentParser(description='Download FVC measurements from CONTEC SP80B over USB')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--list', action='store_true', help='list stored records (no files written)')
    g.add_argument('--out', help='output folder; existing records are skipped')
    g.add_argument('--db', help='SQLite database (spirometer_db); existing records are skipped')
    from spirometer_db import APP_VERSION
    ap.add_argument('--version', action='version', version=f'%(prog)s {APP_VERSION}')
    args = ap.parse_args()
    try:
        run(args)
    except KeyboardInterrupt:
        print('interrupted; measurements saved so far are kept', file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError) as exc:  # expected failures: no traceback
        print(f'error: {exc}', file=sys.stderr)
        return 1
    return 0


def run(args):
    if args.db:
        from spirometer_db import Database
        db = Database(args.db)
        try:
            new, total = download_to_db(db)
        finally:
            db.close()
        print(f'{new} new of {total} records saved to {args.db}')
        return
    if args.out:
        new, total = download(Path(args.out))
        print(f'{new} new of {total} records saved to {args.out}')
        return
    dev = Spirometer()
    try:
        dev.connect()
        for h, pts in dev.records():
            p = h['params']
            print(f"{h['record']:4d}  {h['time']}  FVC {p['FVC']:.2f} L  FEV1 {p['FEV1']:.2f} L  "
                  f"FEV1/FVC {p['FEV1/FVC']:.1f} %  PEF {p['PEF']:.2f} L/s  {len(pts) - 1} points")
    finally:
        dev.close()


if __name__ == '__main__':
    sys.exit(main())
