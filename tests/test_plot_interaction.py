"""Tests of zoom, pan and hover on a figure without a window (Agg canvas)."""
import sys
from pathlib import Path

import pytest
from matplotlib.backend_bases import MouseEvent
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import plot_interaction as pi  # noqa: E402


@pytest.fixture
def plot():
    fig = Figure(figsize=(6, 4), dpi=100)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_subplot()
    ax.plot([0, 1, 2, 3], [0, 1, 4, 9], label='curve')
    ax.axvline(1.5)  # helper line, never reported by the hover
    ax.set(xlim=(0, 3), ylim=(0, 9), xlabel='Volume (L)', ylabel='Flow (L/s)')
    canvas.draw()
    return fig, canvas, ax, pi.PlotInteraction(canvas, None)


def px(ax, x, y):
    return ax.transData.transform((x, y))


def send(canvas, name, x, y, **kw):
    canvas.callbacks.process(name, MouseEvent(name, canvas, x, y, **kw))


def test_nearest_point_ignores_helper_lines(plot):
    fig, canvas, ax, _ = plot
    line, x, y = pi.nearest_point(ax, *px(ax, 2.05, 4.1))
    assert (x, y) == (2, 4) and line.get_label() == 'curve'
    assert pi.nearest_point(ax, *px(ax, 1.5, 7.5)) is None  # only the vertical helper is near


def test_hover_shows_value(plot):
    fig, canvas, ax, inter = plot
    send(canvas, 'motion_notify_event', *px(ax, 2, 4))
    assert inter.tip.get_visible()
    assert inter.tip.get_text() == 'curve\nVolume (L): 2.000\nFlow (L/s): 4.000'
    send(canvas, 'motion_notify_event', *px(ax, 0.5, 8))  # far from the curve
    assert not inter.tip.get_visible()


def test_wheel_zooms_around_cursor(plot):
    fig, canvas, ax, _ = plot
    send(canvas, 'scroll_event', *px(ax, 1, 3), button='up', step=1)
    x0, x1 = ax.get_xlim()
    assert x1 - x0 == pytest.approx(3 / pi.ZOOM_STEP)
    assert (1 - x0) / (x1 - x0) == pytest.approx(1 / 3)  # the point under the cursor stays
    send(canvas, 'scroll_event', *px(ax, 1, 3), button='down', step=-1)
    assert ax.get_xlim() == pytest.approx((0, 3))


def test_drag_pans(plot):
    fig, canvas, ax, _ = plot
    x, y = px(ax, 1, 3)
    send(canvas, 'button_press_event', x, y, button=1)
    send(canvas, 'motion_notify_event', x + 100, y)
    send(canvas, 'button_release_event', x + 100, y, button=1)
    x0, x1 = ax.get_xlim()
    assert x0 < 0 and x1 - x0 == pytest.approx(3)
