# CONTEC SP80B - USB protocol

Derived from `DataTraffic.dll` of Spirometer(Lite) (static analysis) and verified on a
connected device (2026-12-12) with read-only commands. Implemented in `spirometer_usb.py`.

Verification: all 152 FVC records stored in the device were downloaded; the 52 of them
that the vendor app had saved before give byte-identical `.dt` files (except the unknown
header field at `0x1C`) and the same 8 parameters as the vendor `.xml` files.

## Transport

- USB HID, VID `0x0483` (STMicroelectronics), PID `0x0474`, product string `SPIROMETER`.
- Vendor usage page `0xFF`, no report ID; input and output reports are 64 bytes.
- Windows uses the built-in `HidUsb` driver; `hidapi` works without any vendor driver.
- Host write: `0x00` (report id) + packet, zero padded to 64 bytes.
- The device sends nothing on its own; every exchange is request/response.
- DataTraffic.dll selects the device class by PID: `0x0463` "SP80B", `0x5750` "SP80A",
  `0x2047:0x0302` "SPMA", `0x0474` "SP80AEXP". The connected SP80B reports PID `0x0474`,
  so the **SP80AEXP** class applies (it adds the curve command `0x92`).

## Packet format

- Byte 0: command (high bit set). Requests `0x8N`/`0x9N`, replies `0xFN`/`0xEN`.
- Data bytes are 7 bit (high bit clear). 14-bit numbers are `lo | hi << 7`.
- Last byte: checksum = `sum(bytes[0 .. n-2]) & 0x7F` (the DLL does not check replies).
- Request lengths (table in DataTraffic.dll): 2 bytes for `0x80-0x82, 0x85-0x89, 0x90,
  0x93`; 3 for `0x92`; 4 for `0x8A, 0x91`; 8 for `0x84`; 9 for `0x8B`; 10 for `0x83`.

## Commands

| Request | Reply | DLL function     | Meaning                                  | Used |
|---------|-------|------------------|------------------------------------------|------|
| `87`    | `F7`  | CheckConnect     | handshake                                | yes  |
| `81`    | `F1`  | GetProduct       | product info                             | no   |
| `82`    | `F2`  | GetDevVer        | version                                  | no   |
| `88`    | `F8`  | (string query)   | short string                             | no   |
| `89`    | `F9`  | GetDevTime       | device clock                             | no   |
| `90`    | `E0`  | upload step 1    | record counts                            | yes  |
| `91`    | `E1`  | upload step 2    | record header with results               | yes  |
| `92`    | `E2`  | upload step 3    | record curve                             | yes  |
| `83`    | `F3`  | SetDevTime       | WRITES the clock                         | refused |
| `84`    | `F4`  | SetScaler        | WRITES calibration                       | refused |
| `8A`    | `FA`  | StopScaler       | calibration                              | refused |
| `8B`    | `FB`  | SetPatInfo       | WRITES patient info                      | refused |
| `93`    | `E3`  | ClearData        | ERASES the whole device memory           | guarded, see below |

`spirometer_usb.build_packet` raises an error for every command not marked "yes".

### `93` erase

Request `93 13` (no parameters, erases all records); reply `E3 00` = success (any other
second byte = failure). Not tested on the device (it would erase the stored records).
`Spirometer.erase_memory` sends it only after checking that the record count is unchanged
since the download and that every record is in the database, and verifies afterwards that
the device reports zero records.

## Download sequence (vendor "Get data")

1. `87` handshake.
2. `90` -> `E0 c1lo c1hi c2lo c2hi c3lo c3hi c4lo c4hi ck`: four 14-bit record counts,
   one per test type; type 1 = FVC.
3. For each record: `91 mode type ck` with mode 0 = first, 1 = next, 2 = repeat (after an
   error), then `92 00 ck` for the curve of that record.
4. The vendor app ends with `91 7E ..` (and `91 7D ..` after cancel). Their meaning is
   unknown; they are not sent, and the device works normally without them.

### `E1` record header (FVC)

| Offset | Example             | Meaning                                       |
|--------|---------------------|-----------------------------------------------|
| 1      | `00`/`01`           | echo of mode                                  |
| 2      | `01`                | test type                                     |
| 3-4    | `01 00`             | record number (14 bit)                        |
| 5-10   | `01 02 03 04 05 06` | date and time, year - 2000: 2001-02-03 04:05:06 |
| 12     | `46`                | weight (kg), 70                               |
| 13-14  | `2f 01`             | height (cm), 175                              |
| 17-42  |                     | 13 values, 14 bit each, see below             |

| Value | Meaning         | Scale  |
|-------|-----------------|--------|
| 0     | FVC             | / 100 L |
| 2     | FEV1            | / 100 L |
| 3     | FEV1/FVC        | / 10 % |
| 6     | PEF             | / 100 L/s |
| 7     | FEF25           | / 100 L/s |
| 8     | FEF50           | / 100 L/s |
| 9     | FEF75           | / 100 L/s |
| 10    | FEF25-75        | / 100 L/s |
| 1, 4, 5 | zero in all records | -   |
| 11, 12 | unknown (11 is close to the expiration time in 1/100 s) | - |

The mapping of values 0-10 matched the vendor `.xml` in all 52 compared records.

### `E2` record curve

`E2 rec_lo rec_hi n_lo n_hi` + `n` points x 8 bytes + checksum, `n * 8 + 6` bytes in total,
spread over consecutive 64-byte input reports. The record number must match the header.

Each 8-byte group is 7-bit packed: byte 0 holds bit 7 of the following 7 bytes
(bit k-1 for byte k). The unpacked 7 bytes `b0..b6` are:

- time = `b0 | b1 << 8 | b2 << 16` x 0.0001 s
- flow = `b3 | b4 << 8` x 0.001 L/s
- volume = `b5 | b6 << 8` x 0.001 L

The scale constants are float32 in the DLL; using float32 constants reproduces the vendor
files bit for bit.

## Vendor `.dt` file built from the curve

Device points `0..n-1` are written as:

- header: `"2.0.0"`, `0x18` = `n - 1`, `0x1C` = unknown uint32, `0x20` = `2 * FVC + 1`,
  `0x24` = FVC (= volume of the last point, float32);
- points `i = 0 .. n-2`: (flow of point `i-1`, 0 for `i = 0`; time `i`; volume `i`);
- footer: flow of point `n-2`, then time, volume and flow of point `n-1`.

The vendor `.xml` holds the 8 parameters from the `E1` header, not values computed from
the curve. This explains why FEV1 computed from the curve by `spirometer_parse.py` differs
from the device value.
