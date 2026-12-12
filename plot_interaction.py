#!/usr/bin/env python3
"""
Mouse interaction for matplotlib figures embedded in Tk.

- wheel: zoom in / out around the cursor (Ctrl + wheel: x only, Shift + wheel: y only)
- left drag: pan
- double click: back to the original view
- hover: value of the nearest curve point

Works together with the matplotlib toolbar: while its Zoom or Pan mode is active the
toolbar handles the mouse.
"""

import math

ZOOM_STEP = 1.25     # limits change by this factor per wheel step
HOVER_RADIUS_PX = 25  # nearest point must be this close to the cursor
HOVER_LABEL = '_hover'


def nearest_point(ax, x_px, y_px):
    """(line, x, y) of the data point closest to the display position, or None.

    Only lines in data coordinates count (not axvline / axhline helpers).
    """
    best, best_d = None, HOVER_RADIUS_PX
    for line in ax.get_lines():
        if (not line.get_visible() or line.get_transform() != ax.transData
                or line.get_label() == HOVER_LABEL):
            continue
        xy = line.get_xydata()
        if len(xy) == 0:
            continue
        disp = ax.transData.transform(xy)
        for (dx, dy), (x, y) in zip(disp, xy):
            d = math.hypot(dx - x_px, dy - y_px)
            if d < best_d and math.isfinite(x) and math.isfinite(y):
                best, best_d = (line, x, y), d
    return best


def zoom(ax, x, y, factor, axis='both'):
    """Scale the view limits around the data point (x, y); factor < 1 zooms in."""
    if axis in ('both', 'x'):
        x0, x1 = ax.get_xlim()
        ax.set_xlim(x - (x - x0) * factor, x + (x1 - x) * factor)
    if axis in ('both', 'y'):
        y0, y1 = ax.get_ylim()
        ax.set_ylim(y - (y - y0) * factor, y + (y1 - y) * factor)


def _format(value, label) -> str:
    """Value with the axis label."""
    if label == '':
        return f'{value:.3g}'
    return f'{label}: {value:.3f}'


class PlotInteraction:
    def __init__(self, canvas, toolbar, fontsize=10):
        self.canvas, self.toolbar, self.fontsize = canvas, toolbar, fontsize
        self.figure = canvas.figure
        self.panning = None
        self.tip = None
        canvas.mpl_connect('scroll_event', self.on_scroll)
        canvas.mpl_connect('button_press_event', self.on_press)
        canvas.mpl_connect('button_release_event', self.on_release)
        canvas.mpl_connect('motion_notify_event', self.on_motion)
        canvas.mpl_connect('figure_leave_event', lambda e: self._hide_tip())

    def _toolbar_busy(self) -> bool:
        return self.toolbar is not None and self.toolbar.mode != ''

    def _remember_view(self):
        if self.toolbar is not None:
            self.toolbar.push_current()  # the toolbar Home / Back buttons go back to it

    def reset(self):
        """Call after the figure was redrawn: the old views no longer exist."""
        self.panning = None
        self.tip = None
        if self.toolbar is not None:
            self.toolbar.update()

    @staticmethod
    def _data_axes(event) -> bool:
        return event.inaxes is not None and event.inaxes.get_navigate() and event.inaxes.lines

    def on_scroll(self, event):
        if self._toolbar_busy() or not self._data_axes(event):
            return
        self._remember_view()
        axis = {'control': 'x', 'shift': 'y'}.get(event.key, 'both')
        factor = 1 / ZOOM_STEP if event.button == 'up' else ZOOM_STEP
        zoom(event.inaxes, event.xdata, event.ydata, factor, axis)
        self._hide_tip(draw=False)
        self.canvas.draw_idle()

    def on_press(self, event):
        if self._toolbar_busy() or not self._data_axes(event) or event.button != 1:
            return
        if event.dblclick:
            if self.toolbar is not None:
                self.toolbar.home()
            return
        self._remember_view()
        self.panning = event.inaxes
        self.panning.start_pan(event.x, event.y, 1)
        self._hide_tip()

    def on_release(self, event):
        if self.panning is not None:
            self.panning.end_pan()
            self.panning = None

    def on_motion(self, event):
        if self.panning is not None:
            self.panning.drag_pan(1, event.key, event.x, event.y)
            self.canvas.draw_idle()
            return
        if self._toolbar_busy() or not self._data_axes(event):
            self._hide_tip()
            return
        ax = event.inaxes
        hit = nearest_point(ax, event.x, event.y)
        if hit is None:
            self._hide_tip()
            return
        line, x, y = hit
        name = line.get_label()
        text = '\n'.join(filter(None, (
            '' if name.startswith('_') else name,
            _format_x(ax, x), _format(y, ax.get_ylabel()))))
        self._show_tip(ax, x, y, text, line.get_color())

    def _show_tip(self, ax, x, y, text, color):
        if self.tip is None or self.tip.axes is not ax or ax not in self.figure.axes:
            self._hide_tip(draw=False)
            self.tip = ax.annotate(
                '', (0, 0), xytext=(12, 12), textcoords='offset points', fontsize=self.fontsize,
                color='black', zorder=100,
                bbox=dict(boxstyle='round,pad=0.4', fc='#FFFFF0', ec='#555555', alpha=0.92),
                arrowprops=dict(arrowstyle='-', color='#555555'))
            self.marker, = ax.plot([], [], 'o', ms=8, mfc='none', mew=2, zorder=99,
                                   label=HOVER_LABEL)
        # keep the tip inside the axes: put it left / below the point near the edges
        fx, fy = ax.transAxes.inverted().transform(ax.transData.transform((x, y)))
        self.tip.set_position((-12 if fx > 0.7 else 12, -12 if fy > 0.7 else 12))
        self.tip.set_ha('right' if fx > 0.7 else 'left')
        self.tip.set_va('top' if fy > 0.7 else 'bottom')
        self.tip.xy = (x, y)
        self.tip.set_text(text)
        self.tip.set_visible(True)
        self.marker.set_data([x], [y])
        self.marker.set_markeredgecolor(color)
        self.marker.set_visible(True)
        self.canvas.draw_idle()

    def _hide_tip(self, draw=True):
        if self.tip is not None and self.tip.get_visible() and self.tip.axes in self.figure.axes:
            self.tip.set_visible(False)
            self.marker.set_visible(False)
            if draw:
                self.canvas.draw_idle()


def _format_x(ax, x) -> str:
    import matplotlib.dates as mdates
    if isinstance(ax.xaxis.get_major_formatter(), (mdates.AutoDateFormatter,
                                                     mdates.ConciseDateFormatter,
                                                     mdates.DateFormatter)):
        return mdates.num2date(x).strftime('%Y-%m-%d %H:%M')
    return _format(x, ax.get_xlabel())
