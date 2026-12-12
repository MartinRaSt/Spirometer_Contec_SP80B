# Spirometer CONTEC SP80B - USB download, `.dt` parser and viewer

Tools for the **CONTEC SP80B** spirometer that work without the vendor software:

- **download** all measurements from the device over USB (`spirometer_usb.py`),
- **read** the binary `.dt` files written by the vendor **Spirometer Lite** software, export
  the curve to CSV and compute the spirometric parameters (`spirometer_parse.py`),
- **browse** a folder of measurements with plots and values in a GUI (`spirometer_gui.py`).

The `.dt` format has no public specification. Its structure was reverse-engineered from sample
files; the full analysis (header layout, record layout, confidence levels, reference equations
and clinical interpretation of the parameters) is in [`struktura_dt.md`](struktura_dt.md)
(Czech).

> **Disclaimer:** this is a hobby / research tool, not a medical device. The computed values
> are not validated for clinical diagnosis. Always rely on the original device software and a
> physician.

---

## Features

- Parses `.dt` files of format version `2.x` (header + `float32` triplets `flow, time, volume`
  + optional 16-byte footer).
- Exports the curve to CSV (`flow_L_s, time_s, volume_L`).
- Computes **FVC, FEV1, FEV1/FVC, PEF, FEF25, FEF50, FEF75, FEF25-75** and recording length.
- Optional comparison with predicted values (needs age and height) using three reference sets:
  - Knudson 1983,
  - ECCS / Quanjer 1993,
  - NHANES III / Hankinson 1999 (white / black / mexican).
- Flow-Volume and Volume-Time plots with FEF markers (matplotlib).
- Downloads all FVC measurements from the device over USB, including the curves, into the
  same `.dt` format (plus an `.xml` with the parameters computed by the device). Only read
  commands are sent; commands that would erase the memory or change calibration are refused.

## How it works

1. **Reading** (`parse_dt`) - the file is read as bytes:

   | Offset | Type         | Meaning                                 |
   |--------|--------------|-----------------------------------------|
   | `0x00` | `char[8]`    | format version, e.g. `2.0.0`            |
   | `0x18` | `uint32 LE`  | number of data points `N`               |
   | `0x1C` | `uint32 LE`  | unknown                                 |
   | `0x20` | `float32 LE` | unknown summary value                   |
   | `0x24` | `float32 LE` | FVC stored in the header                |
   | `0x60` | `N x 12 B`   | records: `flow [L/s], time [s], volume [L]` (3 x `float32 LE`) |
   | end    | `4 x float32`| optional footer                         |

   The file size is checked against the declared number of points; a truncated file is an error.
2. **Parameters** (`compute_params`) - FVC is the maximal volume, PEF the maximal flow, FEFxx
   the flow at xx % of FVC (interpolated). Time zero is found by back-extrapolation (ATS/ERS):
   the tangent to the volume-time curve at PEF, `t0 = t_PEF - V_PEF / PEF`. FEV1 is the volume
   at `t0 + 1 s`.
3. **Prediction** (`compute_predicted`) - when `--age` and `--height` are given, the predicted
   FVC/FEV1 and the % of predicted are printed for all three equation sets; values below 80 %
   are flagged.
4. **Export** (`export_csv`) - the raw triplets are written to CSV.
5. **Plot** (`plot`) - two panels, Flow-Volume and Volume-Time; skipped with `--no-plot` or when
   matplotlib is missing.

## Where the device stores the data

Spirometer Lite stores the measurements per patient and date, for example:

```
<patient id>/<YYYY-MM-DD>/fvc/pre/<YYYYMMDDhhmmss>.dt
<patient id>/<YYYY-MM-DD>/fvc/pre/<YYYYMMDDhhmmss>.xml   (device-computed results)
```

The `.xml` file contains the parameters computed by the device itself and can be used to
cross-check the parser output.

**Measurement data are personal health data and are intentionally not part of this
repository** (`.gitignore` excludes `*.dt`, `*.xml`, `*.ini`, `*.csv` and the data folders),
except for the single anonymised sample in `examples/`.

---

## Requirements

- Windows, Linux or macOS
- Python **3.8+** with tkinter (tested with 3.10)
- [matplotlib](https://matplotlib.org/) - only for the plots; parsing and CSV export use the
  standard library only
- [pytest](https://pytest.org/) - only for the tests

## Installation

```bat
git clone https://github.com/MartinRaSt/Spirometer_Contec_SP80B.git
cd Spirometer_Contec_SP80B
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

On Linux/macOS use `source venv/bin/activate`.

## Usage

### Windows (recommended)

```bat
run_parse.bat path\to\20250830082814.dt
run_parse.bat path\to\20250830082814.dt --age 40 --height 180
run_parse.bat path\to\20250830082814.dt --age 35 --height 165 --female --no-plot
```

`run_parse.bat` uses `venv\Scripts\python.exe` when the venv exists and sets
`PYTHONIOENCODING=utf-8`, because the script prints Unicode characters that the default
Windows console code page (e.g. cp1250) cannot encode.

### GUI viewer

```bat
run_gui.bat
run_gui.bat D:\path\to\spirometer\data
```

or `python spirometer_gui.py [folder]`.

- **Open folder...** selects a folder; every `.dt` file below it (any depth) is listed on the
  left, labelled by its sub-folders (patient / date / ...).
- Selecting a file (mouse or arrow keys) shows the Flow-Volume and Volume-Time plots and a
  table with the parser values, the device values from the `.xml` next to the file, and their
  difference.
- When **Age** and **Height** are filled in, the table also shows the predicted FVC and FEV1
  and the % of predicted for the chosen **Sex**, **Equation** and **Ethnicity** (ethnicity
  applies to NHANES only). The table updates as you type.
- The matplotlib toolbar under the table zooms, pans and saves the plot as an image.
- A file that cannot be read shows the error in the status bar; browsing continues.

The GUI uses tkinter (part of the standard Python installer) and matplotlib.

### Download from the device (USB)

Connect the spirometer with the USB cable and switch it on. The vendor software is not
needed and must not be running at the same time.

```bat
run_download.bat                    rem into the folder device_download
run_download.bat D:\spiro\data
python spirometer_usb.py --list     rem only list the stored measurements
```

or in the GUI: **Download from device...**, choose a folder; the downloaded measurements are
shown when the download finishes.

- Every measurement is saved as `<folder>/<YYYY-MM-DD>/<YYYYMMDDhhmmss>.dt` + `.xml`.
- Measurements already in the folder are kept, so it is safe to run it again after new
  measurements; only new ones are added.
- Downloading 152 measurements takes about 40 s.
- The `.xml` contains the parameters computed by the device itself (FVC, FEV1, FEV1/FVC,
  PEF, FEF25, FEF50, FEF75, FEF25-75); the GUI shows them in the column *Device (xml)*.
- The protocol is described in [`documentation/usb_protocol.md`](documentation/usb_protocol.md).
  The produced `.dt` files are byte-identical to the vendor ones except one header field of
  unknown meaning (`0x1C`), which is written as 0.

Requires the `hidapi` package (in `requirements.txt`); Windows needs no extra driver.

### Directly with Python

```bash
python spirometer_parse.py <file.dt> [options]
```

The script switches its console output to UTF-8 itself, so it also works in the default
Windows console.

### Options

| Option                    | Description                                              |
|---------------------------|----------------------------------------------------------|
| `dt_file`                 | input `.dt` file (required)                              |
| `-o`, `--output PATH`     | output CSV (default: same name as input, `.csv`)         |
| `--no-plot`               | do not show plots, only print results and export CSV     |
| `--age YEARS`             | patient age, enables predicted values                    |
| `--height CM`             | patient height in cm, enables predicted values           |
| `--male` / `--female`     | sex for the reference equations (default: male)          |
| `--ethnicity`             | `white` (default), `black`, `mexican` - NHANES equation  |

### Output

- console: file version, number of points, footer, measured parameters, optional table of
  predicted values and % of predicted,
- `<file>.csv` with columns `flow_L_s, time_s, volume_L`,
- matplotlib window with the Flow-Volume and Volume-Time plots.

---

## Example

The folder [`examples/`](examples) contains one real, anonymised FVC measurement:

| File                         | Content                                                        |
|------------------------------|----------------------------------------------------------------|
| `sample.dt`                  | binary file from Spirometer Lite (641 points)                  |
| `sample.xml`                 | parameters computed by the device (date, height, weight removed) |
| `sample.csv`                 | CSV produced by the parser                                     |
| `sample_output.txt`          | console output of the command below                            |

Try it:

```bat
run_parse.bat examples\sample.dt --age 40 --height 180
```

The age and height are only example inputs for the predicted-value table; they do not belong
to the measured person. The command prints the parameters (see `sample_output.txt`), writes
`examples\sample.csv` and opens the plots.

Parser output versus the values stored by the device in `sample.xml`:

| Parameter     | Parser | Device (`sample.xml`) |
|---------------|-------:|----------------------:|
| FVC [L]       | 8.747  | 8.76                  |
| FEV1 [L]      | 3.523  | 3.67                  |
| FEV1/FVC [%]  | 40.3   | 41.90                 |
| PEF [L/s]     | 5.307  | 5.31                  |
| FEF25 [L/s]   | 2.402  | 2.31                  |
| FEF50 [L/s]   | 2.651  | 2.59                  |
| FEF75 [L/s]   | 1.638  | 1.63                  |
| FEF25-75 [L/s]| 2.504  | 2.52                  |

FVC, PEF and FEF75 agree. The device computes the parameters itself and sends them with the
curve (see `documentation/usb_protocol.md`); FEV1 depends on how time zero is chosen, and the
device's algorithm is not known. On 329 local recordings, back-extrapolation from the tangent at PEF
gives a median absolute FEV1 difference to the device of 0.09 L (mean -0.07 L). Timing from the
first sample, as earlier versions did, gave a median of 0.54 L. Treat FEV1 and FEV1/FVC as
approximate.

---

## Repository layout

| File                   | Purpose                                              |
|------------------------|------------------------------------------------------|
| `spirometer_parse.py`  | the parser and command-line tool                     |
| `spirometer_gui.py`    | GUI viewer: browse a folder, plots and values        |
| `spirometer_usb.py`    | download measurements from the device over USB       |
| `run_download.bat`     | download from the device on Windows                  |
| `documentation/`       | USB protocol description                             |
| `run_gui.bat`          | start the GUI on Windows                             |
| `struktura_dt.md`      | reverse-engineering notes, equations, interpretation (Czech) |
| `requirements.txt`     | Python dependencies                                  |
| `examples/`            | anonymised sample measurement and its outputs        |
| `tests/`               | pytest tests (run on the sample in `examples/`)      |
| `run_tests.bat`        | run the tests                                        |
| `run_parse.bat`        | run the parser on Windows                            |
| `git_commit.bat`       | stage all changes and commit                         |
| `git_push.bat`         | push the current branch to GitHub                    |
| `git_commit_push.bat`  | commit and push in one step                          |

### Git helper scripts

```bat
git_commit.bat "Describe the change"
git_push.bat
rem or both at once:
git_commit_push.bat "Describe the change"
```

Without an argument `git_commit.bat` asks for the commit message. `git_push.bat` adds the
`origin` remote if it is missing. Pushing needs GitHub credentials (Git Credential Manager
opens a login window the first time).

## Tests

```bat
run_tests.bat
```

or `python -m pytest -q tests`. The tests parse the sample, compare the parameters with the
device values in `sample.xml`, reject a truncated file, check that the predicted values are
plausible (FEV1 < FVC, male > female), render the plots with the Agg backend, run the
command-line interface and open the GUI on the `examples` folder (skipped without a display).
The USB tests need no device: they check the packet checksums, that write and erase commands
are refused, the 7-bit unpacking, the decoding of a recorded device header, and that the
`.dt` writer rebuilds `examples/sample.dt` byte for byte.

## References

- Knudson RJ et al., *Am Rev Respir Dis* 127:725-734, 1983.
- Quanjer PH et al., *Eur Respir J Suppl* 16:5-40, 1993.
- Hankinson JL et al., *Am J Respir Crit Care Med* 159:179-187, 1999.
