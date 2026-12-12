# Spirometer CONTEC SP80B - USB download, `.dt` parser and viewer

Tools for the **CONTEC SP80B** spirometer that work without the vendor software:

- **download** all measurements from the device over USB (`spirometer_usb.py`),
- **read** the binary `.dt` files written by the vendor **Spirometer Lite** software, export
  the curve to CSV and compute the spirometric parameters (`spirometer_parse.py`),
- **manage** patients and measurements in an SQLite database with a GUI: assign measurements
  to patients, longitudinal analysis, PDF report, e-mail, backup / restore, erasing the
  device memory (`spirometer_gui.py`, `spirometer_db.py`, `spirometer_report.py`).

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
  commands are sent; commands that change calibration, clock or patient data are refused.
  Erasing the memory is a separate, guarded function (see *Erasing the device memory*).
- SQLite database of patients and measurements, assignment of measurements to patients,
  longitudinal analysis with trends, PDF report, e-mail, backup and restore, and erasing the
  device memory after a check that everything is stored and two confirmations.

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
- [hidapi](https://pypi.org/project/hidapi/) - USB download
- [sv-ttk](https://pypi.org/project/sv-ttk/) - Sun Valley theme (Windows 11 look) of the GUI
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

### GUI

```bat
run_gui.bat
run_gui.bat --db D:\path\to\other.db
```

or `python spirometer_gui.py [--db file]`. All data are kept in an SQLite database,
`spirometer.db` next to the program by default (excluded from git: it holds personal health
data). A database of the previous version (measurements assigned directly to patients) is
converted when opened: the measurements of one patient on one day become one visit.

**Patients, visits and measurements**

A patient has visits (examinations); a visit has a time and one or more measurements (blows,
usually three). The blows of a visit are shown together in one plot.

- Usual work flow (bar **Visit time / Patient** under the menu):
  1. enter the visit time (prefilled with now; ticking blows sets it to the earliest ticked blow) and choose the patient, or **New patient...**
     (a saved patient becomes the patient of the visit; in **Patients...** use
     **Use for visit** or double-click);
  2. **Download from device** - afterwards the **Downloaded** tab shows the new measurements;
  3. tick the blows of the visit (click in the **Tick** column, or Space for the selected
     rows);
  4. **Assign ticked to visit** - the visit of that patient at that time is created (or
     reused when it exists) and the list switches to the patient.
- The windows (main, patients, assign) remember their size and position (stored in the
  database); the first time a dialog opens in the middle of the main window.
- The left side has two tabs. **Downloaded** lists the measurements not yet assigned to a
  patient; once assigned they leave this tab. **Patients** lists the patients; below the
  chosen patient are the visits with their measurements. Reports, the longitudinal analysis
  and predicted values are for the patient chosen there.
  Select one or more (Ctrl / Shift + click); selecting a visit row selects all its blows.
- **Assign to visit...** puts the selected measurements into a new visit (time = first
  selected blow, can be changed; optional note) or into an existing visit of a patient.
  **Remove from visit** makes them unassigned again.
- Double-click on a visit row edits its time and note; **Del** on a visit row deletes the
  visit (its measurements are kept as unassigned).
- **Patients...** lists the patients with the number of their visits and measurements; add,
  edit and delete (the visits are deleted, the measurements are kept as unassigned). Name is
  required; birth date (YYYY-MM-DD), sex and height are needed for predicted values.
- Tab **Measurement**:
  - one blow selected: Flow-Volume and Volume-Time plots and a table with the values computed
    from the curve, the values computed by the device, their difference and, for an assigned
    patient, the predicted values and % of predicted (age on the day of the measurement;
    equation chosen in **Predicted values**);
  - a visit or several blows selected: all curves in one Flow-Volume and one Volume-Time plot
    (colour-blind safe colours) and a table of all parameters (FVC, FEV1, FEV1/FVC, PEF,
    FEF25, FEF50, FEF75, FEF25-75; device values) with one column per blow, the best value
    (ATS/ERS 2019: largest FVC, FEV1 and PEF; FEV1/FVC from them; the FEF values from the
    blow with the largest FVC + FEV1), the predicted FVC and FEV1 and % of predicted
    (equation from **Predicted values**), and the
    repeatability check of ATS/ERS 2019 (the two largest FVC and the two largest FEV1 differ
    by at most 0.150 L).
- Tab **Longitudinal**: FVC, FEV1, FEV1/FVC and PEF over time for the shown measurements -
  every blow (light points), the best value of each day (line; largest FVC, FEV1 and PEF of
  the day as ATS/ERS recommend for a session; blows of a visit count for the visit's day) and a least-squares trend with the change per
  year (from 3 days on). FVC and FEV1 also show the predicted values of the patient.

**Plots**

- Mouse wheel: zoom in / out around the cursor (Ctrl + wheel: only the x axis, Shift +
  wheel: only the y axis).
- Drag with the left button: move the plot. Double-click: back to the original view (also
  the Home button of the toolbar).
- Hovering near a curve shows the nearest point with its values (e.g. volume and flow) and
  marks it.
- The toolbar under the plot also has zoom to rectangle, pan, back / forward and saving the
  plot as an image; while its Zoom or Pan mode is on, it handles the mouse.

**Database location and versions**

- **File > Open database...** / **New database...** switches to another database file (e.g. on
  a network or backed-up drive). The last used database is opened at the next start; it is
  remembered in `.spirometer_sp80b.json` in the user's home folder. `--db file` overrides it.
- The database layout has a version (SQLite `PRAGMA user_version`). A database of an older
  version is converted step by step when opened, and a copy of it is saved first as
  `<name>.before-v<version>-<time>.db`. A database of a newer version is refused (use the newer
  program).
- **Help > About** shows the program version, the database file, its version and the number
  of patients and measurements.

**Input checks, errors, help**

- Input is checked before it is saved: patient name (required), birth date (valid date
  between 1900 and today), height 40-250 cm (comma or dot), sex, ethnicity, e-mail
  addresses; visit time `YYYY-MM-DD HH:MM` between 2000 and today; SMTP server, port
  1-65535, security, sender. A wrong value shows a message and nothing is saved.
- Importing a folder skips damaged `.dt` / `.xml` files and lists them; the rest is
  imported. A file that is not a database is refused when opened.
- Errors (file open in another program, no network, wrong e-mail password, device not
  connected, ...) are shown as a message; the program keeps running. The details with the
  traceback go to the log file `.spirometer_sp80b.log` in the user's home folder
  (Help > Open log file; rotated at 1 MB, 3 old files kept).
- **Help > User guide** (F1) describes the work flow, **Help > About** the versions.
  `--help` and `--version` work for `spirometer_gui.py` and `spirometer_usb.py`; the command
  line download returns exit code 1 with a short message on error.

**Menu**

| Menu | Item | What it does |
|------|------|--------------|
| File | Import .dt folder... | imports all `.dt` (+ `.xml`) files of a folder, e.g. from the vendor software |
| File | Backup database... | saves a copy of the database (SQLite online backup, verified after writing) |
| File | Restore database... | replaces the database by a backup; the backup is checked first and the current database is saved next to it as `spirometer.before-restore-<time>.db` |
| Measurements | Export selected to CSV... | writes `measurements.csv` (one row per measurement: device values `device_*`, values computed from the curve `curve_*`, patient, visit) and `curves.csv` (one row per curve point: `measurement_id`, `point`, `time_s` from the back-extrapolated time zero as in the plots, `time_raw_s`, `volume_L`, `flow_L_s`) |
| Measurements | Delete selected... (Del) | deletes the selected measurements including their curves from the database, after confirmation |
| Device | Download to database | downloads all measurements from the spirometer; existing ones are kept |
| Device | Erase device memory... | see below |
| Report | PDF preview (Ctrl+P) | creates the report in a temporary file and opens it in the PDF viewer of the system; the file is deleted when the program closes |
| Report | Save PDF report... (Ctrl+S) | saves the report (and offers to open it) of the patient chosen in the **Patients** tab: summary page with patient data, trend table and list of measurements with all parameters; when nothing is selected the last visit is used; for each selected visit one page with all its curves and values; longitudinal page; one page with plots for each selected blow |
| Report | E-mail report... | sends the PDF of the patient chosen in the **Patients** tab to the patient's e-mail address |
| Report | E-mail settings... | **Sending**: `mapi` (Windows) opens the report as a new message in the default mail program (Outlook, Thunderbird, ...) with recipient, subject, text and the PDF filled in; you check and send it there, no server settings or password needed. `smtp` sends it directly: SMTP server, port, security (`ssl` = port 465, `starttls` = port 587), login and sender; the password is never stored, it is asked for when sending (Gmail needs an app password). Default on Windows: `mapi`. |

**Erasing the device memory**

The device can only erase its whole memory. **Device > Erase device memory...**:

1. asks for confirmation, then downloads all measurements into the database;
2. shows how many measurements are in the device and asks again (confirmation 1 of 2);
3. asks to type `DELETE` (confirmation 2 of 2);
4. right before erasing checks again that the device holds the same number of measurements
   and that every one of them is in the database; otherwise nothing is erased;
5. erases and checks that the device is empty.

### Download from the device (USB)

Connect the spirometer with the USB cable and switch it on. The vendor software is not
needed and must not be running at the same time.

```bat
run_download.bat                                   rem into spirometer.db (used by the GUI)
python spirometer_usb.py --list                    rem only list the stored measurements
python spirometer_usb.py --out D:\spiro\files      rem as .dt + .xml files instead
```

or in the GUI: **Device > Download to database**.

- Measurements already stored are kept (they are identified by their test time), so it is
  safe to run it again after new measurements; only new ones are added.
- With `--out` every measurement is saved as `<folder>/<YYYY-MM-DD>/<YYYYMMDDhhmmss>.dt` +
  `.xml`.
- Downloading 152 measurements takes about 40 s.
- The device sends the parameters it computed itself (FVC, FEV1, FEV1/FVC, PEF, FEF25,
  FEF50, FEF75, FEF25-75); the GUI shows them in the column *Device*.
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
| `spirometer_gui.py`    | GUI: database of patients and measurements           |
| `spirometer_db.py`     | SQLite storage, backup / restore                     |
| `spirometer_report.py` | longitudinal analysis, PDF report, e-mail            |
| `plot_interaction.py`  | wheel zoom, drag pan and hover values in the plots   |
| `spirometer_usb.py`    | download measurements from the device over USB       |
| `run_download.bat`     | download from the device into the database           |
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
The database, report and e-mail tests use temporary files and a fake SMTP server; the
erase tests use a simulated device and check that nothing is sent when a safety check fails.
The USB tests need no device: they check the packet checksums, that write and erase commands
are refused, the 7-bit unpacking, the decoding of a recorded device header, and that the
`.dt` writer rebuilds `examples/sample.dt` byte for byte.

## References

- Knudson RJ et al., *Am Rev Respir Dis* 127:725-734, 1983.
- Quanjer PH et al., *Eur Respir J Suppl* 16:5-40, 1993.
- Hankinson JL et al., *Am J Respir Crit Care Med* 159:179-187, 1999.
