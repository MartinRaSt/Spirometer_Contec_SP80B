"""Tests for spirometer_parse.py using the bundled anonymised sample."""
import re
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import spirometer_parse as sp  # noqa: E402

SAMPLE = ROOT / 'examples' / 'sample.dt'


def device_values():
    text = (ROOT / 'examples' / 'sample.xml').read_text(encoding='utf-8')
    return {k: float(v) for k, v in re.findall(r'<name>(.*?)</name>\s*<value>(.*?)</value>', text)}


def test_parse_sample_header():
    r = sp.parse_dt(str(SAMPLE))
    assert r['version'] == '2.0.0'
    assert r['n_points'] == len(r['triplets']) == 641
    assert r['footer'] is not None


def test_params_match_device():
    dev = device_values()
    p = sp.compute_params(sp.parse_dt(str(SAMPLE))['triplets'])
    assert p['fvc'] == pytest.approx(dev['FVC'], abs=0.05)
    assert p['pef'] == pytest.approx(dev['PEF'], abs=0.05)
    # back-extrapolated time zero: device algorithm is not public, accept 0.2 L
    assert p['fev1'] == pytest.approx(dev['FEV1'], abs=0.2)
    assert p['fef2575'] == pytest.approx(dev['FEF2575'], abs=0.1)


def test_truncated_file_rejected(tmp_path):
    f = tmp_path / 'bad.dt'
    header = bytearray(0x60)
    header[:5] = b'2.0.0'
    struct.pack_into('<I', header, 0x18, 100)  # declares 100 points, contains none
    f.write_bytes(bytes(header))
    with pytest.raises(ValueError):
        sp.parse_dt(str(f))


def test_ethnicity_changes_prediction():
    w = sp.compute_predicted(40, 180, True, 'nhanes', 'white')
    b = sp.compute_predicted(40, 180, True, 'nhanes', 'black')
    assert b['fvc'] < w['fvc']


def test_plot_renders(monkeypatch):
    matplotlib = pytest.importorskip('matplotlib')
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    monkeypatch.setattr(plt, 'show', lambda: None)
    tr = sp.parse_dt(str(SAMPLE))['triplets']
    sp.plot(tr, sp.compute_params(tr), 'sample')
    plt.gcf().canvas.draw()
    plt.close('all')


def test_cli_runs(tmp_path, monkeypatch, capsys):
    out = tmp_path / 'out.csv'
    monkeypatch.setattr(sys, 'argv', ['x', str(SAMPLE), '--no-plot', '-o', str(out),
                                      '--age', '40', '--height', '180', '--ethnicity', 'black'])
    sp.main()
    lines = out.read_text(encoding='utf-8').splitlines()
    assert lines[0] == 'flow_L_s,time_s,volume_L'
    assert len(lines) == 642


@pytest.mark.parametrize('eq', ['knudson', 'eccs', 'nhanes'])
@pytest.mark.parametrize('male', [True, False])
def test_predicted_plausible(eq, male):
    p = sp.compute_predicted(40, 175, male, eq)
    assert 0 < p['fev1'] < p['fvc']


@pytest.mark.parametrize('eq', ['knudson', 'eccs', 'nhanes'])
def test_predicted_male_above_female(eq):
    assert sp.compute_predicted(40, 175, True, eq)['fvc'] > sp.compute_predicted(40, 175, False, eq)['fvc']
