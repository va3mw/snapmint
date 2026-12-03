#!/usr/bin/env python3
"""SnapMint - a lightweight screenshot + annotation tool for Linux Mint (X11 / Cinnamon).

Features
  * Tray icon (left-click = region capture, right-click = menu)
  * Global hotkeys (default: Print, Shift+Print, Alt+Print, Ctrl+Print)
  * Region capture with magnifier, size readout and window snapping
  * Window / full-screen / repeat-last-region capture
  * Annotation editor: rectangle, ellipse, line, arrow, freehand, text,
    highlighter, pixelate (obfuscate), numbered counters, crop, undo/redo
  * Save (auto-named or Save As) and copy to clipboard

Command line (talks to the running instance if there is one):
  snapmint                 start in the tray
  snapmint --region        capture a region
  snapmint --last-region   repeat the last region
  snapmint --window        capture the active window
  snapmint --fullscreen    capture all monitors
  snapmint --open FILE     open an image in the editor
  snapmint --preferences   show preferences
  snapmint --quit          quit the running instance
"""

import copy
import datetime
import json
import math
import os
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango, PangoCairo  # noqa: E402
import cairo  # noqa: E402


def _optional(ns, ver):
    try:
        gi.require_version(ns, ver)
        return __import__("gi.repository." + ns, fromlist=[ns])
    except (ValueError, ImportError):
        return None


XApp = _optional("XApp", "1.0")
Keybinder = _optional("Keybinder", "3.0")
Wnck = _optional("Wnck", "3.0")
Notify = _optional("Notify", "0.7")

APP_ID = "io.github.snapmint"
APP_NAME = "SnapMint"
CONFIG_DIR = os.path.join(GLib.get_user_config_dir(), "snapmint")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
AUTOSTART_FILE = os.path.join(GLib.get_user_config_dir(), "autostart", "snapmint.desktop")

_pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) or os.path.expanduser("~/Pictures")

DEFAULTS = {
    "save_dir": os.path.join(_pictures, "Screenshots"),
    "filename_pattern": "Screenshot_%Y-%m-%d_%H-%M-%S",
    "format": "png",
    "jpeg_quality": 90,
    "after_capture": "ask",  # ask | editor | save | clipboard | save_clipboard
    "magnifier": False,
    "hotkeys": {
        "region": "Print",
        "last_region": "<Shift>Print",
        "window": "<Alt>Print",
        "fullscreen": "<Control>Print",
    },
    "last_region": None,
    "editor": {
        "colors": {
            "rect": [0.91, 0.07, 0.14, 1.0],
            "ellipse": [0.91, 0.07, 0.14, 1.0],
            "line": [0.91, 0.07, 0.14, 1.0],
            "arrow": [0.91, 0.07, 0.14, 1.0],
            "pen": [0.91, 0.07, 0.14, 1.0],
            "text": [0.91, 0.07, 0.14, 1.0],
            "highlight": [1.0, 0.92, 0.2, 1.0],
            "counter": [0.91, 0.07, 0.14, 1.0],
        },
        "fill": [1.0, 1.0, 1.0, 0.0],
        "width": 3,
        "font_size": 18,
        "shadow": True,
        "block": 10,
    },
}


# --------------------------------------------------------------------------- config
def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    try:
        with open(CONFIG_FILE) as f:
            return _merge(DEFAULTS, json.load(f))
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULTS)


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)


# --------------------------------------------------------------------------- image helpers
def pixbuf_to_surface(pb):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, pb.get_width(), pb.get_height())
    cr = cairo.Context(surf)
    Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
    cr.paint()
    surf.flush()
    return surf


def surface_to_pixbuf(surf):
    return Gdk.pixbuf_get_from_surface(surf, 0, 0, surf.get_width(), surf.get_height())


def grab_screen():
    """Grab the whole virtual screen. Returns (pixbuf, scale) where scale =
    device pixels per logical pixel."""
    root = Gdk.get_default_root_window()
    w, h = root.get_width(), root.get_height()
    pb = Gdk.pixbuf_get_from_window(root, 0, 0, w, h)
    scale = pb.get_width() / float(w) if w else 1.0
    return pb, scale


def crop_pixbuf(pb, x, y, w, h):
    x, y = max(0, int(x)), max(0, int(y))
    w = min(int(w), pb.get_width() - x)
    h = min(int(h), pb.get_height() - y)
    if w < 1 or h < 1:
        return None
    return pb.new_subpixbuf(x, y, w, h).copy()


def list_windows():
    """Visible windows, topmost first, as (x, y, w, h) in device pixels."""
    if not Wnck:
        return []
    try:
        screen = Wnck.Screen.get_default()
        screen.force_update()
        ws = screen.get_active_workspace()
        out = []
        for win in reversed(screen.get_windows_stacked()):
            if win.is_minimized() or win.get_window_type() == Wnck.WindowType.DESKTOP:
                continue
            if ws is not None and not win.is_visible_on_workspace(ws):
                continue
            x, y, w, h = win.get_geometry()
            if w > 1 and h > 1:
                out.append((x, y, w, h))
        return out
    except Exception:
        return []


def active_window_rect():
    if not Wnck:
        return None
    try:
        screen = Wnck.Screen.get_default()
        screen.force_update()
        win = screen.get_active_window()
        if win is None or win.get_window_type() == Wnck.WindowType.DESKTOP:
            return None
        return win.get_geometry()
    except Exception:
        return None


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while os.path.exists("%s_%d%s" % (base, i, ext)):
        i += 1
    return "%s_%d%s" % (base, i, ext)


def save_pixbuf(pb, path, cfg):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg"):
        if pb.get_has_alpha():
            flat = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, pb.get_width(), pb.get_height())
            flat.fill(0xFFFFFFFF)
            pb.composite(flat, 0, 0, pb.get_width(), pb.get_height(), 0, 0, 1, 1,
                         GdkPixbuf.InterpType.NEAREST, 255)
            pb = flat
        pb.savev(path, "jpeg", ["quality"], [str(int(cfg["jpeg_quality"]))])
    elif ext == ".bmp":
        pb.savev(path, "bmp", [], [])
    else:
        pb.savev(path, "png", [], [])


def auto_save_path(cfg):
    d = os.path.expanduser(cfg["save_dir"])
    os.makedirs(d, exist_ok=True)
    try:
        name = datetime.datetime.now().strftime(cfg["filename_pattern"]) or "Screenshot"
    except ValueError:
        name = datetime.datetime.now().strftime(DEFAULTS["filename_pattern"])
    ext = "jpg" if cfg["format"] in ("jpg", "jpeg") else cfg["format"]
    return unique_path(os.path.join(d, "%s.%s" % (name, ext)))


def copy_to_clipboard(pb):
    cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    cb.set_image(pb)
    cb.store()


# =========================================================================== region selector
class RegionSelector(Gtk.Window):
    """Full-screen frozen overlay for picking a rectangle or a window."""

    def __init__(self, pixbuf, scale, windows, magnifier, on_done):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.on_done = on_done
        self.scale = scale
        self.magnifier = magnifier
        self.surface = pixbuf_to_surface(pixbuf)
        root = Gdk.get_default_root_window()
        self.W, self.H = root.get_width(), root.get_height()
        # window rects in logical coords
        self.windows = [(x / scale, y / scale, w / scale, h / scale) for (x, y, w, h) in windows]
        self.start = None
        self.cur = None
        self.pointer = (0, 0)
        self.finished = False

        self.set_app_paintable(True)
        self.move(0, 0)
        self.set_default_size(self.W, self.H)
        self.resize(self.W, self.H)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                        Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.KEY_PRESS_MASK)
        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_press)
        self.connect("button-release-event", self.on_release)
        self.connect("motion-notify-event", self.on_motion)
        self.connect("key-press-event", self.on_key)
        self.connect("map-event", lambda *a: self._grab(0))

        display = Gdk.Display.get_default()
        _, px, py = display.get_default_seat().get_pointer().get_position()
        self.pointer = (px, py)

    # ---- grabbing (retry: the hotkey's own key grab may still be active)
    def _grab(self, attempt):
        if self.finished:
            return False
        seat = Gdk.Display.get_default().get_default_seat()
        cursor = Gdk.Cursor.new_from_name(Gdk.Display.get_default(), "crosshair")
        status = seat.grab(self.get_window(), Gdk.SeatCapabilities.ALL, False, cursor, None, None, None)
        if status != Gdk.GrabStatus.SUCCESS and attempt < 40:
            GLib.timeout_add(50, self._grab, attempt + 1)
        return False

    def _finish(self, rect):
        if self.finished:
            return
        self.finished = True
        Gdk.Display.get_default().get_default_seat().ungrab()
        self.destroy()
        GLib.idle_add(lambda: (self.on_done(rect), False)[1])

    # ---- geometry helpers
    def selection(self):
        if self.start and self.cur:
            x1, y1 = self.start
            x2, y2 = self.cur
            return (min(x1, x2), min(y1, y2), abs(x2 - x1) + 1, abs(y2 - y1) + 1)
        return None

    def hovered_window(self):
        px, py = self.pointer
        for (x, y, w, h) in self.windows:
            if x <= px < x + w and y <= py < y + h:
                # clamp to screen
                x0, y0 = max(0, x), max(0, y)
                return (x0, y0, min(x + w, self.W) - x0, min(y + h, self.H) - y0)
        return None

    # ---- events
    def on_press(self, w, ev):
        if ev.button == 3:
            self._finish(None)
            return True
        if ev.button == 1:
            self.start = (int(ev.x_root), int(ev.y_root))
            self.cur = self.start
            self.queue_draw()
        return True

    def on_motion(self, w, ev):
        self.pointer = (int(ev.x_root), int(ev.y_root))
        if self.start:
            self.cur = self.pointer
        self.queue_draw()
        return True

    def on_release(self, w, ev):
        if ev.button != 1 or not self.start:
            return True
        sel = self.selection()
        if sel and sel[2] > 4 and sel[3] > 4:
            rect = sel
        else:
            rect = self.hovered_window()
        self.start = self.cur = None
        if rect:
            s = self.scale
            self._finish(tuple(int(round(v * s)) for v in rect))
        else:
            self.queue_draw()
        return True

    def on_key(self, w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self._finish(None)
        elif ev.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            # Enter with nothing selected = whole screen
            rect = self.selection() or (0, 0, self.W, self.H)
            self._finish(tuple(int(round(v * self.scale)) for v in rect))
        return True

    # ---- drawing
    def on_draw(self, w, cr):
        s = 1.0 / self.scale
        cr.save()
        cr.scale(s, s)
        cr.set_source_surface(self.surface, 0, 0)
        cr.paint()
        cr.restore()

        # Screen stays exactly as it is: only the selection border and its size.
        sel = self.selection() if self.start else self.hovered_window()
        if sel:
            x, y, ww, hh = sel
            # border sits just outside the selected pixels so nothing is hidden
            cr.set_line_width(2)
            cr.set_source_rgb(0.2, 0.6, 1.0)
            cr.rectangle(x - 1, y - 1, ww + 2, hh + 2)
            cr.stroke()
            self._label(cr, "%d × %d" % (round(ww * self.scale), round(hh * self.scale)),
                        x, y - 26 if y > 30 else y + hh + 4)

        if self.magnifier:
            self._magnifier(cr)
        return True

    def _label(self, cr, text, x, y):
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription("Sans 10"))
        layout.set_text(text, -1)
        tw, th = layout.get_pixel_size()
        x = max(2, min(x, self.W - tw - 14))
        y = max(2, min(y, self.H - th - 10))
        cr.set_source_rgba(0, 0, 0, 0.75)
        cr.rectangle(x, y, tw + 12, th + 6)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.move_to(x + 6, y + 3)
        PangoCairo.show_layout(cr, layout)

    def _magnifier(self, cr):
        size, zoom = 120, 8
        px, py = self.pointer
        bx, by = px + 24, py + 24
        if bx + size > self.W:
            bx = px - 24 - size
        if by + size + 22 > self.H:
            by = py - 24 - size - 22
        cr.save()
        cr.rectangle(bx, by, size, size)
        cr.clip()
        cr.set_source_rgb(0, 0, 0)
        cr.paint()
        cr.translate(bx + size / 2.0, by + size / 2.0)
        cr.scale(zoom / self.scale, zoom / self.scale)
        dpx, dpy = px * self.scale, py * self.scale
        cr.translate(-dpx - 0.5, -dpy - 0.5)
        cr.set_source_surface(self.surface, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_NEAREST)
        cr.paint()
        cr.restore()
        # center pixel marker
        cr.set_source_rgba(1, 0.2, 0.2, 0.9)
        cr.set_line_width(1)
        c = size / 2.0
        cr.rectangle(bx + c - zoom / 2.0 + 0.5, by + c - zoom / 2.0 + 0.5, zoom - 1, zoom - 1)
        cr.stroke()
        cr.set_source_rgb(0.2, 0.6, 1.0)
        cr.set_line_width(2)
        cr.rectangle(bx, by, size, size)
        cr.stroke()
        self._label(cr, "%d, %d" % (round(px * self.scale), round(py * self.scale)), bx, by + size + 2)


# =========================================================================== after-capture picker
class DestinationPicker(Gtk.Window):
    CHOICES = [
        ("editor", "Open in editor", "E", "document-edit-symbolic"),
        ("save", "Save", "S", "document-save-symbolic"),
        ("save_as", "Save as…", "A", "document-save-as-symbolic"),
        ("clipboard", "Copy to clipboard", "C", "edit-copy-symbolic"),
    ]

    def __init__(self, app, pixbuf):
        super().__init__(title=APP_NAME)
        self.app, self.pixbuf = app, pixbuf
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.set_resizable(False)

        frame = Gtk.Frame()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=8)
        frame.add(box)
        self.add(frame)

        # thumbnail
        w, h = pixbuf.get_width(), pixbuf.get_height()
        s = min(220.0 / w, 140.0 / h, 1.0)
        thumb = pixbuf.scale_simple(max(1, int(w * s)), max(1, int(h * s)), GdkPixbuf.InterpType.BILINEAR)
        box.pack_start(Gtk.Image.new_from_pixbuf(thumb), False, False, 0)
        lbl = Gtk.Label(label="%d × %d" % (w, h))
        lbl.get_style_context().add_class("dim-label")
        box.pack_start(lbl, False, False, 2)

        for key, text, accel, icon in self.CHOICES:
            btn = Gtk.Button()
            row = Gtk.Box(spacing=8)
            row.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU), False, False, 0)
            row.pack_start(Gtk.Label(label=text, xalign=0), True, True, 0)
            k = Gtk.Label(label=accel)
            k.get_style_context().add_class("dim-label")
            row.pack_end(k, False, False, 0)
            btn.add(row)
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.connect("clicked", lambda b, k=key: self.choose(k))
            box.pack_start(btn, False, False, 0)
        cancel = Gtk.Button(label="Cancel (Esc)")
        cancel.set_relief(Gtk.ReliefStyle.NONE)
        cancel.connect("clicked", lambda b: self.destroy())
        box.pack_start(cancel, False, False, 0)

        self.connect("key-press-event", self.on_key)
        self.show_all()
        # place near the pointer
        display = Gdk.Display.get_default()
        _, px, py = display.get_default_seat().get_pointer().get_position()
        mon = display.get_monitor_at_point(px, py).get_geometry()
        ww, wh = self.get_size()
        self.move(max(mon.x, min(px + 8, mon.x + mon.width - ww)),
                  max(mon.y, min(py + 8, mon.y + mon.height - wh)))
        self.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)

    def on_key(self, w, ev):
        name = (Gdk.keyval_name(ev.keyval) or "").upper()
        if ev.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        for key, _, accel, _ in self.CHOICES:
            if name == accel:
                self.choose(key)
                return True
        return False

    def choose(self, key):
        self.hide()
        self.app.deliver(self.pixbuf, key, parent=None)
        self.destroy()


# =========================================================================== editor model
class Shape:
    """One annotation. kind in rect, ellipse, line, arrow, pen, text,
    highlight, obfuscate, counter."""

    BOX_KINDS = ("rect", "ellipse", "highlight", "obfuscate")
    SEG_KINDS = ("line", "arrow")

    def __init__(self, kind, x, y, color, fill, width, font_size, shadow, block):
        self.kind = kind
        self.x1 = self.x2 = x
        self.y1 = self.y2 = y
        self.points = [(x, y)] if kind == "pen" else []
        self.color = list(color)
        self.fill = list(fill)
        self.width = width
        self.font_size = font_size
        self.shadow = shadow and kind not in ("highlight", "obfuscate")
        self.block = block
        self.text = ""
        self.number = 0
        self.w = self.h = 0  # measured size for text / counter

    # ---- geometry
    def bounds(self):
        if self.kind == "pen":
            xs = [p[0] for p in self.points]
            ys = [p[1] for p in self.points]
            pad = self.width / 2.0
            return (min(xs) - pad, min(ys) - pad, max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad)
        if self.kind == "text":
            return (self.x1, self.y1, self.w, self.h)
        if self.kind == "counter":
            r = self.radius()
            return (self.x1 - r, self.y1 - r, 2 * r, 2 * r)
        return (min(self.x1, self.x2), min(self.y1, self.y2), abs(self.x2 - self.x1), abs(self.y2 - self.y1))

    def radius(self):
        return 6 + self.font_size * 0.6

    def move(self, dx, dy):
        self.x1 += dx
        self.x2 += dx
        self.y1 += dy
        self.y2 += dy
        self.points = [(x + dx, y + dy) for (x, y) in self.points]

    def handles(self):
        if self.kind in self.BOX_KINDS:
            return [(self.x1, self.y1), (self.x2, self.y1), (self.x2, self.y2), (self.x1, self.y2)]
        if self.kind in self.SEG_KINDS:
            return [(self.x1, self.y1), (self.x2, self.y2)]
        return []

    def set_handle(self, i, x, y):
        if self.kind in self.SEG_KINDS:
            if i == 0:
                self.x1, self.y1 = x, y
            else:
                self.x2, self.y2 = x, y
            return
        if i in (0, 3):
            self.x1 = x
        else:
            self.x2 = x
        if i in (0, 1):
            self.y1 = y
        else:
            self.y2 = y

    def hit(self, x, y, tol):
        if self.kind in self.SEG_KINDS:
            return _seg_dist(x, y, self.x1, self.y1, self.x2, self.y2) <= tol + self.width / 2.0
        if self.kind == "pen":
            pts = self.points
            if len(pts) == 1:
                return math.hypot(x - pts[0][0], y - pts[0][1]) <= tol + self.width
            return any(_seg_dist(x, y, *pts[i], *pts[i + 1]) <= tol + self.width / 2.0
                       for i in range(len(pts) - 1))
        bx, by, bw, bh = self.bounds()
        return bx - tol <= x <= bx + bw + tol and by - tol <= y <= by + bh + tol

    def is_degenerate(self):
        if self.kind == "pen":
            return len(self.points) < 2
        if self.kind in ("text", "counter"):
            return False
        bx, by, bw, bh = self.bounds()
        if self.kind in self.SEG_KINDS:
            return math.hypot(bw, bh) < 3
        return bw < 3 or bh < 3


def _seg_dist(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    if dx == dy == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / float(dx * dx + dy * dy)))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _rgba(c, override):
    return override if override is not None else c


def paint_shape(cr, s, base, override=None):
    """Draw shape s. `base` is the background surface (needed for obfuscate).
    `override` is an RGBA used for drop-shadow passes."""
    cr.save()
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(s.width)
    k = s.kind
    if k in ("rect", "ellipse"):
        x, y, w, h = s.bounds()
        if k == "rect":
            cr.rectangle(x, y, w, h)
        else:
            cr.save()
            cr.translate(x + w / 2.0, y + h / 2.0)
            cr.scale(max(w, 1) / 2.0, max(h, 1) / 2.0)
            cr.arc(0, 0, 1, 0, 2 * math.pi)
            cr.restore()
        if s.fill[3] > 0:
            cr.set_source_rgba(*_rgba(s.fill, override))
            cr.fill_preserve()
        cr.set_source_rgba(*_rgba(s.color, override))
        cr.stroke()
    elif k == "line":
        cr.move_to(s.x1, s.y1)
        cr.line_to(s.x2, s.y2)
        cr.set_source_rgba(*_rgba(s.color, override))
        cr.stroke()
    elif k == "arrow":
        ang = math.atan2(s.y2 - s.y1, s.x2 - s.x1)
        hl = max(12.0, s.width * 4.0)
        hw = hl * 0.6
        length = math.hypot(s.x2 - s.x1, s.y2 - s.y1)
        hl = min(hl, length)
        bx, by = s.x2 - hl * math.cos(ang), s.y2 - hl * math.sin(ang)
        cr.set_source_rgba(*_rgba(s.color, override))
        cr.move_to(s.x1, s.y1)
        cr.line_to(bx + math.cos(ang), by + math.sin(ang))
        cr.stroke()
        cr.move_to(s.x2, s.y2)
        cr.line_to(bx + hw * math.sin(ang), by - hw * math.cos(ang))
        cr.line_to(bx - hw * math.sin(ang), by + hw * math.cos(ang))
        cr.close_path()
        cr.fill()
    elif k == "pen":
        cr.move_to(*s.points[0])
        for p in s.points[1:]:
            cr.line_to(*p)
        if len(s.points) == 1:
            cr.line_to(s.points[0][0] + 0.1, s.points[0][1])
        cr.set_source_rgba(*_rgba(s.color, override))
        cr.stroke()
    elif k == "highlight":
        x, y, w, h = s.bounds()
        cr.set_operator(cairo.OPERATOR_MULTIPLY)
        cr.set_source_rgba(*s.color)
        cr.rectangle(x, y, w, h)
        cr.fill()
    elif k == "obfuscate":
        x, y, w, h = [int(round(v)) for v in s.bounds()]
        if w >= 1 and h >= 1:
            blk = max(2, int(s.block))
            sw, sh = max(1, w // blk), max(1, h // blk)
            small = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
            sc = cairo.Context(small)
            sc.scale(sw / float(w), sh / float(h))
            sc.set_source_surface(base, -x, -y)
            sc.get_source().set_filter(cairo.FILTER_GOOD)
            sc.get_source().set_extend(cairo.EXTEND_PAD)
            sc.paint()
            cr.rectangle(x, y, w, h)
            cr.clip()
            cr.translate(x, y)
            cr.scale(w / float(sw), h / float(sh))
            cr.set_source_surface(small, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_NEAREST)
            cr.get_source().set_extend(cairo.EXTEND_PAD)
            cr.paint()
    elif k == "text":
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription("Sans Bold %d" % s.font_size))
        layout.set_text(s.text or " ", -1)
        tw, th = layout.get_pixel_size()
        pad = 4 if s.fill[3] > 0 else 0
        s.w, s.h = tw + 2 * pad, th + 2 * pad
        if s.fill[3] > 0:
            cr.set_source_rgba(*_rgba(s.fill, override))
            cr.rectangle(s.x1, s.y1, s.w, s.h)
            cr.fill()
        cr.move_to(s.x1 + pad, s.y1 + pad)
        cr.set_source_rgba(*_rgba(s.color, override))
        PangoCairo.show_layout(cr, layout)
    elif k == "counter":
        r = s.radius()
        cr.arc(s.x1, s.y1, r, 0, 2 * math.pi)
        cr.set_source_rgba(*_rgba(s.color, override))
        cr.fill()
        if override is None:
            layout = PangoCairo.create_layout(cr)
            layout.set_font_description(Pango.FontDescription("Sans Bold %d" % max(6, int(s.font_size * 0.75))))
            layout.set_text(str(s.number), -1)
            tw, th = layout.get_pixel_size()
            lum = 0.299 * s.color[0] + 0.587 * s.color[1] + 0.114 * s.color[2]
            cr.set_source_rgb(*((0, 0, 0) if lum > 0.6 else (1, 1, 1)))
            cr.move_to(s.x1 - tw / 2.0, s.y1 - th / 2.0)
            PangoCairo.show_layout(cr, layout)
    cr.restore()


def _composite(base, shapes):
    """Base image with the given shapes flattened onto it."""
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, base.get_width(), base.get_height())
    cr = cairo.Context(out)
    cr.set_source_surface(base, 0, 0)
    cr.paint()
    render_shapes(cr, base, shapes)
    out.flush()
    return out


def render_shapes(cr, base, shapes):
    for i, s in enumerate(shapes):
        if s.kind == "obfuscate":
            # pixelate everything beneath it, including earlier annotations
            below = _composite(base, shapes[:i]) if i else base
            paint_shape(cr, s, below)
            continue
        if s.shadow:
            cr.save()
            cr.translate(2, 2)
            paint_shape(cr, s, base, override=(0, 0, 0, 0.35))
            cr.restore()
        paint_shape(cr, s, base)


def measure_text(s):
    tmp = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
    paint_shape(cairo.Context(tmp), s, tmp)


# =========================================================================== editor window
TOOLS = [
    # key, label glyph, tooltip, shortcut
    ("select", "⇱", "Select / move (Esc)", "Escape"),
    ("rect", "▭", "Rectangle (R)", "r"),
    ("ellipse", "◯", "Ellipse (E)", "e"),
    ("line", "╱", "Line (L)", "l"),
    ("arrow", "➔", "Arrow (A)", "a"),
    ("pen", "✎", "Freehand (F)", "f"),
    ("text", "T", "Text (T)", "t"),
    ("highlight", "▌", "Highlighter (H)", "h"),
    ("obfuscate", "▦", "Pixelate / obfuscate (O)", "o"),
    ("counter", "❶", "Step counter (I)", "i"),
    ("crop", "⌗", "Crop (C)", "c"),
]


class EditorWindow(Gtk.ApplicationWindow):
    def __init__(self, app, surface, path=None):
        super().__init__(application=app, title=APP_NAME)
        self.app = app
        self.cfg = app.cfg
        self.base = surface
        self.shapes = []
        self.selected = None
        self.tool = "select"
        self.undo_stack, self.redo_stack = [], []
        self.drag = None  # dict describing current drag
        self.zoom = 1.0
        self.path = path
        self.dirty = path is None
        self.ec = self.cfg["editor"]
        self._syncing = False

        self.set_default_size(*self._initial_size())
        self.set_icon_name(app.icon_name)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(outer)
        outer.pack_start(self._build_toolbar(), False, False, 0)
        outer.pack_start(self._build_propbar(), False, False, 0)

        body = Gtk.Box()
        body.pack_start(self._build_palette(), False, False, 0)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_can_focus(True)
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                               Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK |
                               Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.canvas.connect("draw", self.on_draw)
        self.canvas.connect("button-press-event", self.on_press)
        self.canvas.connect("motion-notify-event", self.on_motion)
        self.canvas.connect("button-release-event", self.on_release)
        self.canvas.connect("scroll-event", self.on_scroll)
        # center the canvas inside the scrolled area
        align = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        align.pack_start(self.canvas, False, False, 0)
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.add(align)
        body.pack_start(self.scroller, True, True, 0)
        outer.pack_start(body, True, True, 0)

        self.status = Gtk.Label(xalign=0, margin=4)
        outer.pack_start(self.status, False, False, 0)

        self.connect("key-press-event", self.on_key)
        self.connect("delete-event", self.on_delete)
        self._update_canvas_size()
        self._sync_props_from_tool()
        self.show_all()
        self.present()

    def _initial_size(self):
        display = Gdk.Display.get_default()
        mon = display.get_primary_monitor() or display.get_monitor(0)
        g = mon.get_workarea()
        w = min(self.base.get_width() + 120, int(g.width * 0.85))
        h = min(self.base.get_height() + 160, int(g.height * 0.85))
        return max(w, 640), max(h, 420)

    # ---------------------------------------------------------- UI construction
    def _btn(self, icon, tip, cb):
        b = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR)
        b.set_tooltip_text(tip)
        b.set_relief(Gtk.ReliefStyle.NONE)
        b.connect("clicked", lambda *_: cb())
        return b

    def _build_toolbar(self):
        bar = Gtk.Box(spacing=2, margin=4)
        bar.pack_start(self._btn("document-save", "Save (Ctrl+S)", self.save), False, False, 0)
        bar.pack_start(self._btn("document-save-as", "Save as… (Ctrl+Shift+S)", self.save_as), False, False, 0)
        bar.pack_start(self._btn("edit-copy", "Copy image to clipboard (Ctrl+C)", self.copy), False, False, 0)
        bar.pack_start(self._btn("document-open", "Open image… (Ctrl+O)", self.app.open_dialog), False, False, 0)
        bar.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 4)
        self.undo_btn = self._btn("edit-undo", "Undo (Ctrl+Z)", self.undo)
        self.redo_btn = self._btn("edit-redo", "Redo (Ctrl+Y)", self.redo)
        bar.pack_start(self.undo_btn, False, False, 0)
        bar.pack_start(self.redo_btn, False, False, 0)
        bar.pack_start(self._btn("edit-delete", "Delete selected (Del)", self.delete_selected), False, False, 0)
        bar.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 4)
        bar.pack_start(self._btn("zoom-out", "Zoom out (Ctrl+-)", lambda: self.set_zoom(self.zoom / 1.25)), False, False, 0)
        bar.pack_start(self._btn("zoom-original", "Actual size (Ctrl+0)", lambda: self.set_zoom(1.0)), False, False, 0)
        bar.pack_start(self._btn("zoom-in", "Zoom in (Ctrl++)", lambda: self.set_zoom(self.zoom * 1.25)), False, False, 0)
        bar.pack_start(self._btn("zoom-fit-best", "Fit to window", self.zoom_fit), False, False, 0)
        return bar

    def _build_propbar(self):
        bar = Gtk.Box(spacing=6, margin_start=8, margin_end=8, margin_bottom=4)
        bar.pack_start(Gtk.Label(label="Color"), False, False, 0)
        self.color_btn = Gtk.ColorButton(use_alpha=True)
        self.color_btn.connect("color-set", self.on_prop_changed)
        bar.pack_start(self.color_btn, False, False, 0)

        bar.pack_start(Gtk.Label(label="Fill"), False, False, 0)
        self.fill_btn = Gtk.ColorButton(use_alpha=True)
        self.fill_btn.set_tooltip_text("Fill color (set alpha to 0 for no fill)")
        self.fill_btn.set_rgba(Gdk.RGBA(*self.ec["fill"]))
        self.fill_btn.connect("color-set", self.on_prop_changed)
        bar.pack_start(self.fill_btn, False, False, 0)
        nofill = Gtk.Button(label="No fill")
        nofill.set_relief(Gtk.ReliefStyle.NONE)
        nofill.connect("clicked", self._clear_fill)
        bar.pack_start(nofill, False, False, 0)

        bar.pack_start(Gtk.Label(label="Width"), False, False, 0)
        self.width_spin = Gtk.SpinButton.new_with_range(1, 40, 1)
        self.width_spin.set_value(self.ec["width"])
        self.width_spin.connect("value-changed", self.on_prop_changed)
        bar.pack_start(self.width_spin, False, False, 0)

        bar.pack_start(Gtk.Label(label="Font size"), False, False, 0)
        self.font_spin = Gtk.SpinButton.new_with_range(6, 120, 1)
        self.font_spin.set_value(self.ec["font_size"])
        self.font_spin.connect("value-changed", self.on_prop_changed)
        bar.pack_start(self.font_spin, False, False, 0)

        bar.pack_start(Gtk.Label(label="Pixel size"), False, False, 0)
        self.block_spin = Gtk.SpinButton.new_with_range(2, 60, 1)
        self.block_spin.set_value(self.ec["block"])
        self.block_spin.connect("value-changed", self.on_prop_changed)
        bar.pack_start(self.block_spin, False, False, 0)

        self.shadow_chk = Gtk.CheckButton(label="Shadow")
        self.shadow_chk.set_active(self.ec["shadow"])
        self.shadow_chk.connect("toggled", self.on_prop_changed)
        bar.pack_start(self.shadow_chk, False, False, 0)
        return bar

    def _build_palette(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin=4)
        group = None
        self.tool_buttons = {}
        for key, glyph, tip, _ in TOOLS:
            b = Gtk.RadioButton.new_from_widget(group)
            group = group or b
            b.set_mode(False)
            lbl = Gtk.Label()
            lbl.set_markup('<span size="x-large">%s</span>' % GLib.markup_escape_text(glyph))
            b.add(lbl)
            b.set_size_request(40, 36)
            b.set_tooltip_text(tip)
            b.connect("toggled", self._on_tool_toggled, key)
            box.pack_start(b, False, False, 0)
            self.tool_buttons[key] = b
        return box

    # ---------------------------------------------------------- properties
    def _on_tool_toggled(self, btn, key):
        if btn.get_active():
            self.set_tool(key)

    def set_tool(self, key):
        self.tool = key
        if not self.tool_buttons[key].get_active():
            self.tool_buttons[key].set_active(True)
        if key != "select":
            self.selected = None
        self._sync_props_from_tool()
        cursor = "default" if key == "select" else ("text" if key == "text" else "crosshair")
        win = self.canvas.get_window()
        if win:
            win.set_cursor(Gdk.Cursor.new_from_name(Gdk.Display.get_default(), cursor))
        self.canvas.queue_draw()
        self._update_status()

    def _tool_color_key(self):
        kind = self.selected.kind if self.selected else self.tool
        return kind if kind in self.ec["colors"] else None

    def _sync_props_from_tool(self):
        self._syncing = True
        s = self.selected
        if s:
            self.color_btn.set_rgba(Gdk.RGBA(*s.color))
            self.fill_btn.set_rgba(Gdk.RGBA(*s.fill))
            self.width_spin.set_value(s.width)
            self.font_spin.set_value(s.font_size)
            self.block_spin.set_value(s.block)
        else:
            key = self._tool_color_key()
            if key:
                self.color_btn.set_rgba(Gdk.RGBA(*self.ec["colors"][key]))
        self._syncing = False

    def _clear_fill(self, *a):
        rgba = self.fill_btn.get_rgba()
        rgba.alpha = 0.0
        self.fill_btn.set_rgba(rgba)
        self.on_prop_changed(self.fill_btn)

    def on_prop_changed(self, widget):
        if self._syncing:
            return
        c = self.color_btn.get_rgba()
        f = self.fill_btn.get_rgba()
        color = [c.red, c.green, c.blue, c.alpha]
        fill = [f.red, f.green, f.blue, f.alpha]
        key = self._tool_color_key()
        if key and widget is self.color_btn:
            self.ec["colors"][key] = color
        self.ec["fill"] = fill
        self.ec["width"] = int(self.width_spin.get_value())
        self.ec["font_size"] = int(self.font_spin.get_value())
        self.ec["block"] = int(self.block_spin.get_value())
        self.ec["shadow"] = self.shadow_chk.get_active()
        self.app.save_cfg()
        s = self.selected
        if s:
            self.push_undo()
            if widget is self.color_btn:
                s.color = color
            elif widget is self.fill_btn:
                s.fill = fill
            elif widget is self.width_spin:
                s.width = self.ec["width"]
            elif widget is self.font_spin:
                s.font_size = self.ec["font_size"]
                if s.kind == "text":
                    measure_text(s)
            elif widget is self.block_spin:
                s.block = self.ec["block"]
            elif widget is self.shadow_chk:
                s.shadow = self.ec["shadow"] and s.kind not in ("highlight", "obfuscate")
            self.canvas.queue_draw()

    # ---------------------------------------------------------- undo
    def _snapshot(self):
        return (self.base, copy.deepcopy(self.shapes))

    def push_undo(self):
        self.undo_stack.append(self._snapshot())
        if len(self.undo_stack) > 100:
            self.undo_stack.pop(0)
        self.redo_stack.clear()
        self.mark_dirty()

    def _restore(self, snap):
        self.base, self.shapes = snap[0], copy.deepcopy(snap[1])
        self.selected = None
        self._update_canvas_size()
        self.mark_dirty()

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self._snapshot())
            self._restore(self.undo_stack.pop())

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self._snapshot())
            self._restore(self.redo_stack.pop())

    def mark_dirty(self):
        self.dirty = True
        self._update_status()

    # ---------------------------------------------------------- shapes
    def delete_selected(self):
        if self.selected in self.shapes:
            self.push_undo()
            self.shapes.remove(self.selected)
            self.selected = None
            self._renumber()
            self.canvas.queue_draw()

    def _renumber(self):
        n = 0
        for s in self.shapes:
            if s.kind == "counter":
                n += 1
                s.number = n

    def _new_shape(self, kind, x, y):
        key = kind if kind in self.ec["colors"] else "rect"
        return Shape(kind, x, y, self.ec["colors"][key], self.ec["fill"], self.ec["width"],
                     self.ec["font_size"], self.ec["shadow"], self.ec["block"])

    def shape_at(self, x, y):
        tol = 4 / self.zoom
        for s in reversed(self.shapes):
            if s.hit(x, y, tol):
                return s
        return None

    def handle_at(self, x, y):
        if not self.selected:
            return None
        r = 6 / self.zoom
        for i, (hx, hy) in enumerate(self.selected.handles()):
            if abs(hx - x) <= r and abs(hy - y) <= r:
                return i
        return None

    def edit_text(self, shape, is_new):
        dlg = Gtk.Dialog(title="Text", transient_for=self, modal=True)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "OK", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        tv = Gtk.TextView()
        tv.set_size_request(320, 100)
        tv.get_buffer().set_text(shape.text)
        sw = Gtk.ScrolledWindow()
        sw.add(tv)
        area = dlg.get_content_area()
        area.set_spacing(6)
        area.pack_start(Gtk.Label(label="Ctrl+Enter to accept", xalign=0), False, False, 4)
        area.pack_start(sw, True, True, 0)

        def key(w, ev):
            if ev.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and ev.state & Gdk.ModifierType.CONTROL_MASK:
                dlg.response(Gtk.ResponseType.OK)
                return True
            return False

        tv.connect("key-press-event", key)
        dlg.show_all()
        tv.grab_focus()
        resp = dlg.run()
        buf = tv.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        dlg.destroy()
        if resp != Gtk.ResponseType.OK or not text.strip():
            if not is_new and resp == Gtk.ResponseType.OK:  # emptied existing text -> delete
                self.push_undo()
                self.shapes.remove(shape)
                self.selected = None
            self.canvas.queue_draw()
            return
        self.push_undo()
        shape.text = text
        measure_text(shape)
        if is_new:
            self.shapes.append(shape)
        self.selected = shape
        self.canvas.queue_draw()

    # ---------------------------------------------------------- canvas events
    def _img_xy(self, ev):
        return ev.x / self.zoom, ev.y / self.zoom

    def on_press(self, w, ev):
        self.canvas.grab_focus()
        if ev.button != 1:
            return False
        x, y = self._img_xy(ev)
        double = ev.type == Gdk.EventType._2BUTTON_PRESS

        if self.tool == "select":
            h = self.handle_at(x, y)
            if h is not None:
                self.drag = {"mode": "resize", "handle": h, "pushed": False}
                return True
            s = self.shape_at(x, y)
            self.selected = s
            self._sync_props_from_tool()
            if s and double and s.kind == "text":
                self.edit_text(s, False)
                return True
            if s:
                self.drag = {"mode": "move", "last": (x, y), "pushed": False}
            self.canvas.queue_draw()
            return True

        if self.tool == "text":
            s = self.shape_at(x, y)
            if s and s.kind == "text":
                self.edit_text(s, False)
            else:
                self.edit_text(self._new_shape("text", x, y), True)
            return True

        if self.tool == "counter":
            self.push_undo()
            s = self._new_shape("counter", x, y)
            self.shapes.append(s)
            self._renumber()
            self.canvas.queue_draw()
            return True

        if self.tool == "crop":
            self.drag = {"mode": "crop", "start": (x, y), "cur": (x, y)}
            return True

        # drawing tools
        self.push_undo()
        s = self._new_shape(self.tool, x, y)
        self.shapes.append(s)
        self.drag = {"mode": "draw", "shape": s}
        return True

    def on_motion(self, w, ev):
        x, y = self._img_xy(ev)
        shift = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        d = self.drag
        if not d:
            if self.tool == "select":
                cursor = "default"
                if self.handle_at(x, y) is not None:
                    cursor = "crosshair"
                elif self.shape_at(x, y):
                    cursor = "move"
                self.canvas.get_window().set_cursor(Gdk.Cursor.new_from_name(Gdk.Display.get_default(), cursor))
            self._update_status((x, y))
            return True
        if d["mode"] in ("move", "resize") and not d["pushed"]:
            self.push_undo()
            d["pushed"] = True
        if d["mode"] == "move":
            lx, ly = d["last"]
            self.selected.move(x - lx, y - ly)
            d["last"] = (x, y)
        elif d["mode"] == "resize":
            self.selected.set_handle(d["handle"], x, y)
        elif d["mode"] == "crop":
            d["cur"] = (x, y)
        elif d["mode"] == "draw":
            s = d["shape"]
            if s.kind == "pen":
                s.points.append((x, y))
            else:
                if shift:
                    dx, dy = x - s.x1, y - s.y1
                    if s.kind in Shape.SEG_KINDS:  # snap to 45°
                        ang = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
                        ln = math.hypot(dx, dy)
                        x, y = s.x1 + ln * math.cos(ang), s.y1 + ln * math.sin(ang)
                    else:  # square / circle
                        m = max(abs(dx), abs(dy))
                        x = s.x1 + math.copysign(m, dx or 1)
                        y = s.y1 + math.copysign(m, dy or 1)
                s.x2, s.y2 = x, y
        self.canvas.queue_draw()
        self._update_status((x, y))
        return True

    def on_release(self, w, ev):
        d, self.drag = self.drag, None
        if not d:
            return True
        if d["mode"] == "draw":
            s = d["shape"]
            if s.is_degenerate():
                self.shapes.remove(s)
                self.undo_stack.pop()
            else:
                self.selected = s
        elif d["mode"] == "crop":
            (x1, y1), (x2, y2) = d["start"], d["cur"]
            self.crop(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
        self.canvas.queue_draw()
        return True

    def on_scroll(self, w, ev):
        if not ev.state & Gdk.ModifierType.CONTROL_MASK:
            return False
        ok, dx, dy = ev.get_scroll_deltas()
        if ev.direction == Gdk.ScrollDirection.UP or (ok and dy < 0):
            self.set_zoom(self.zoom * 1.1)
        elif ev.direction == Gdk.ScrollDirection.DOWN or (ok and dy > 0):
            self.set_zoom(self.zoom / 1.1)
        return True

    def on_key(self, w, ev):
        ctrl = bool(ev.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        kv = ev.keyval
        name = Gdk.keyval_name(Gdk.keyval_to_lower(kv)) or ""
        focus = self.get_focus()
        typing = isinstance(focus, Gtk.Entry)
        if ctrl:
            actions = {
                "s": self.save_as if shift else self.save,
                "c": self.copy, "z": self.redo if shift else self.undo, "y": self.redo,
                "o": self.app.open_dialog, "0": lambda: self.set_zoom(1.0),
                "plus": lambda: self.set_zoom(self.zoom * 1.25), "equal": lambda: self.set_zoom(self.zoom * 1.25),
                "minus": lambda: self.set_zoom(self.zoom / 1.25), "w": self.close,
            }
            if name in actions and not (typing and name in ("c", "z", "y")):
                actions[name]()
                return True
            return False
        if typing:
            return False
        if kv in (Gdk.KEY_Delete, Gdk.KEY_BackSpace):
            self.delete_selected()
            return True
        if kv == Gdk.KEY_Escape:
            self.selected = None
            self.set_tool("select")
            return True
        arrows = {Gdk.KEY_Left: (-1, 0), Gdk.KEY_Right: (1, 0), Gdk.KEY_Up: (0, -1), Gdk.KEY_Down: (0, 1)}
        if kv in arrows and self.selected:
            dx, dy = arrows[kv]
            step = 10 if shift else 1
            self.push_undo()
            self.selected.move(dx * step, dy * step)
            self.canvas.queue_draw()
            return True
        for key, _, _, sc in TOOLS:
            if sc != "Escape" and name == sc:
                self.set_tool(key)
                return True
        return False

    # ---------------------------------------------------------- crop / zoom
    def crop(self, x, y, w, h):
        x, y = int(max(0, x)), int(max(0, y))
        w = int(min(w, self.base.get_width() - x))
        h = int(min(h, self.base.get_height() - y))
        if w < 2 or h < 2:
            return
        self.push_undo()
        new = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(new)
        cr.set_source_surface(self.base, -x, -y)
        cr.paint()
        self.base = new
        for s in self.shapes:
            s.move(-x, -y)
        self.selected = None
        self._update_canvas_size()
        self.set_tool("select")

    def set_zoom(self, z):
        self.zoom = max(0.1, min(8.0, z))
        self._update_canvas_size()

    def zoom_fit(self):
        alloc = self.scroller.get_allocation()
        z = min((alloc.width - 20) / float(self.base.get_width()),
                (alloc.height - 20) / float(self.base.get_height()), 1.0)
        self.set_zoom(z)

    def _update_canvas_size(self):
        self.canvas.set_size_request(int(self.base.get_width() * self.zoom), int(self.base.get_height() * self.zoom))
        self.canvas.queue_draw()
        self._update_status()

    def _update_status(self, pos=None):
        if not hasattr(self, "status"):
            return
        txt = "%d × %d px   ·   %d%%" % (self.base.get_width(), self.base.get_height(), round(self.zoom * 100))
        if pos:
            txt += "   ·   %d, %d" % pos
        if self.path:
            txt += "   ·   " + self.path
        self.status.set_text(txt)
        name = os.path.basename(self.path) if self.path else "Untitled"
        self.set_title("%s%s – %s" % ("*" if self.dirty else "", name, APP_NAME))
        self.undo_btn.set_sensitive(bool(self.undo_stack))
        self.redo_btn.set_sensitive(bool(self.redo_stack))

    # ---------------------------------------------------------- drawing
    def on_draw(self, w, cr):
        cr.scale(self.zoom, self.zoom)
        cr.set_source_surface(self.base, 0, 0)
        if self.zoom >= 2:
            cr.get_source().set_filter(cairo.FILTER_NEAREST)
        cr.paint()
        render_shapes(cr, self.base, self.shapes)

        d = self.drag
        if d and d["mode"] == "crop":
            (x1, y1), (x2, y2) = d["start"], d["cur"]
            cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            cr.rectangle(0, 0, self.base.get_width(), self.base.get_height())
            cr.rectangle(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
            cr.set_source_rgba(0, 0, 0, 0.5)
            cr.fill()

        s = self.selected
        if s in self.shapes:
            lw = 1.0 / self.zoom
            bx, by, bw, bh = s.bounds()
            pad = 3 * lw
            cr.set_line_width(lw)
            cr.set_dash([4 * lw, 3 * lw])
            cr.set_source_rgb(0.2, 0.5, 1.0)
            cr.rectangle(bx - pad, by - pad, bw + 2 * pad, bh + 2 * pad)
            cr.stroke()
            cr.set_dash([])
            r = 4 * lw
            for hx, hy in s.handles():
                cr.rectangle(hx - r, hy - r, 2 * r, 2 * r)
                cr.set_source_rgb(1, 1, 1)
                cr.fill_preserve()
                cr.set_source_rgb(0.2, 0.5, 1.0)
                cr.stroke()
        return True

    # ---------------------------------------------------------- output
    def flatten(self):
        w, h = self.base.get_width(), self.base.get_height()
        out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(out)
        cr.set_source_surface(self.base, 0, 0)
        cr.paint()
        render_shapes(cr, self.base, self.shapes)
        out.flush()
        return surface_to_pixbuf(out)

    def save(self):
        if not self.path:
            self.path = auto_save_path(self.cfg)
        try:
            save_pixbuf(self.flatten(), self.path, self.cfg)
        except GLib.Error as e:
            self.app.error(self, "Could not save image", str(e))
            return False
        self.dirty = False
        self._update_status()
        self.app.notify("Saved", self.path)
        return True

    def save_as(self):
        path = self.app.ask_save_path(self, self.path)
        if path:
            self.path = path
            return self.save()
        return False

    def copy(self):
        copy_to_clipboard(self.flatten())
        self.app.notify("Copied to clipboard", "%d × %d" % (self.base.get_width(), self.base.get_height()))

    def on_delete(self, *a):
        if not self.dirty or not (self.shapes or self.undo_stack or self.path is None):
            return False
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                text="Save changes before closing?")
        dlg.add_buttons("Close without saving", Gtk.ResponseType.NO, "Cancel", Gtk.ResponseType.CANCEL,
                        "Save", Gtk.ResponseType.YES)
        dlg.set_default_response(Gtk.ResponseType.YES)
        r = dlg.run()
        dlg.destroy()
        if r == Gtk.ResponseType.YES:
            return not self.save()
        return r != Gtk.ResponseType.NO


# =========================================================================== preferences
class PreferencesDialog(Gtk.Dialog):
    AFTER = [("ask", "Ask what to do"), ("editor", "Open in editor"), ("save", "Save automatically"),
             ("clipboard", "Copy to clipboard"), ("save_clipboard", "Save and copy to clipboard")]
    HOTKEYS = [("region", "Capture region"), ("last_region", "Capture last region"),
               ("window", "Capture active window"), ("fullscreen", "Capture full screen")]

    def __init__(self, app):
        super().__init__(title="%s Preferences" % APP_NAME)
        self.app = app
        cfg = app.cfg
        self.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK)
        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin=12)
        self.get_content_area().add(grid)
        row = 0

        def add(label, widget):
            nonlocal row
            grid.attach(Gtk.Label(label=label, xalign=1), 0, row, 1, 1)
            widget.set_hexpand(True)
            grid.attach(widget, 1, row, 1, 1)
            row += 1

        self.dir_btn = Gtk.FileChooserButton(title="Screenshot folder", action=Gtk.FileChooserAction.SELECT_FOLDER)
        os.makedirs(os.path.expanduser(cfg["save_dir"]), exist_ok=True)
        self.dir_btn.set_filename(os.path.expanduser(cfg["save_dir"]))
        add("Save folder", self.dir_btn)

        self.pattern = Gtk.Entry(text=cfg["filename_pattern"])
        self.pattern.set_tooltip_text("strftime pattern, e.g. Screenshot_%Y-%m-%d_%H-%M-%S")
        add("File name", self.pattern)

        self.fmt = Gtk.ComboBoxText()
        for f in ("png", "jpg", "bmp"):
            self.fmt.append(f, f.upper())
        self.fmt.set_active_id(cfg["format"])
        add("Format", self.fmt)

        self.quality = Gtk.SpinButton.new_with_range(10, 100, 1)
        self.quality.set_value(cfg["jpeg_quality"])
        add("JPEG quality", self.quality)

        self.after = Gtk.ComboBoxText()
        for k, t in self.AFTER:
            self.after.append(k, t)
        self.after.set_active_id(cfg["after_capture"])
        add("After capture", self.after)

        self.mag = Gtk.CheckButton(label="Show magnifier while selecting")
        self.mag.set_active(cfg["magnifier"])
        add("", self.mag)

        self.autostart = Gtk.CheckButton(label="Start SnapMint when I log in")
        self.autostart.set_active(os.path.exists(AUTOSTART_FILE))
        add("", self.autostart)

        lbl = Gtk.Label(xalign=0)
        lbl.set_markup("<b>Hotkeys</b>  <small>(e.g. Print, &lt;Shift&gt;Print, &lt;Control&gt;&lt;Alt&gt;s)</small>")
        grid.attach(lbl, 0, row, 2, 1)
        row += 1
        self.hk = {}
        for k, t in self.HOTKEYS:
            e = Gtk.Entry(text=cfg["hotkeys"].get(k, ""))
            self.hk[k] = e
            add(t, e)
        if app.hotkey_failures:
            warn = Gtk.Label(xalign=0, wrap=True, max_width_chars=50)
            warn.set_markup("<small>⚠ Could not register: %s.\nAnother program (usually Cinnamon's own screenshot "
                            "tool) owns these keys. Re-run <tt>install.sh</tt> and let it free the Print keys, "
                            "or choose different keys.</small>" % GLib.markup_escape_text(", ".join(app.hotkey_failures)))
            grid.attach(warn, 0, row, 2, 1)
            row += 1
        self.show_all()

    def apply(self):
        cfg = self.app.cfg
        cfg["save_dir"] = self.dir_btn.get_filename() or cfg["save_dir"]
        cfg["filename_pattern"] = self.pattern.get_text().strip() or DEFAULTS["filename_pattern"]
        cfg["format"] = self.fmt.get_active_id() or "png"
        cfg["jpeg_quality"] = int(self.quality.get_value())
        cfg["after_capture"] = self.after.get_active_id() or "ask"
        cfg["magnifier"] = self.mag.get_active()
        for k, e in self.hk.items():
            cfg["hotkeys"][k] = e.get_text().strip()
        self.app.save_cfg()
        self.app.set_autostart(self.autostart.get_active())
        self.app.bind_hotkeys()


# =========================================================================== application
class SnapMintApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.cfg = load_config()
        self.started = False
        self.busy = False
        self.tray = None
        self.bound_keys = []
        self.hotkey_failures = []
        self.icon_name = "applets-screenshooter"

    # ---------------------------------------------------------- lifecycle
    def do_startup(self):
        Gtk.Application.do_startup(self)
        theme = Gtk.IconTheme.get_default()
        for name in ("applets-screenshooter", "accessories-screenshot", "gnome-screenshot", "camera-photo"):
            if theme.has_icon(name):
                self.icon_name = name
                break
        if Notify:
            Notify.init(APP_NAME)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if "--quit" in args:
            self.quit()
            return 0
        if not self.started:
            self.started = True
            self.hold()
            if "--no-tray" not in args:
                self.setup_tray()
            self.bind_hotkeys()
        actions = {"--region": "region", "--last-region": "last_region",
                   "--window": "window", "--fullscreen": "fullscreen"}
        for a in args:
            if a in actions:
                # small delay lets launchers / menus get out of the way
                GLib.timeout_add(200, self._capture_cb, actions[a])
        if "--preferences" in args:
            GLib.idle_add(lambda: (self.show_preferences(), False)[1])
        if "--open" in args:
            i = args.index("--open")
            if i + 1 < len(args):
                path = os.path.join(cmdline.get_cwd() or "", args[i + 1])
                GLib.idle_add(lambda: (self.open_file(path), False)[1])
        return 0

    def save_cfg(self):
        save_config(self.cfg)

    # ---------------------------------------------------------- tray
    def setup_tray(self):
        menu = Gtk.Menu()

        def item(label, cb, accel=""):
            mi = Gtk.MenuItem(label=label + ("    " + accel if accel else ""))
            mi.connect("activate", lambda *_: cb())
            menu.append(mi)

        hk = self.cfg["hotkeys"]
        delay = lambda mode: GLib.timeout_add(350, self._capture_cb, mode)  # let the menu close
        item("Capture region", lambda: delay("region"), hk.get("region", ""))
        item("Capture last region", lambda: delay("last_region"), hk.get("last_region", ""))
        item("Capture active window", lambda: delay("window"), hk.get("window", ""))
        item("Capture full screen", lambda: delay("fullscreen"), hk.get("fullscreen", ""))
        menu.append(Gtk.SeparatorMenuItem())
        item("Open image in editor…", self.open_dialog)
        item("Open screenshot folder", self.open_folder)
        menu.append(Gtk.SeparatorMenuItem())
        item("Preferences…", self.show_preferences)
        item("Quit", self.quit)
        menu.show_all()
        self.menu = menu

        if XApp:
            icon = XApp.StatusIcon()
            icon.set_icon_name(self.icon_name)
            icon.set_tooltip_text("%s – click to capture a region" % APP_NAME)
            icon.set_secondary_menu(menu)
            icon.connect("activate", lambda *a: GLib.timeout_add(150, self._capture_cb, "region"))
            self.tray = icon
        else:  # fallback: deprecated but still functional
            icon = Gtk.StatusIcon.new_from_icon_name(self.icon_name)
            icon.set_tooltip_text(APP_NAME)
            icon.connect("activate", lambda *a: GLib.timeout_add(150, self._capture_cb, "region"))
            icon.connect("popup-menu", lambda i, b, t: menu.popup(None, None, Gtk.StatusIcon.position_menu, i, b, t))
            self.tray = icon

    # ---------------------------------------------------------- hotkeys
    def bind_hotkeys(self):
        if not Keybinder:
            self.hotkey_failures = ["(libkeybinder not available)"]
            return
        Keybinder.init()
        for k in self.bound_keys:
            Keybinder.unbind_all(k)
        self.bound_keys, self.hotkey_failures = [], []
        for mode, accel in self.cfg["hotkeys"].items():
            if not accel:
                continue
            if Keybinder.bind(accel, self._on_hotkey, mode):
                self.bound_keys.append(accel)
            else:
                self.hotkey_failures.append(accel)
        if self.hotkey_failures:
            self.notify("Some hotkeys are unavailable",
                        "%s – already used by another program. See Preferences." % ", ".join(self.hotkey_failures))

    def _on_hotkey(self, keystring, mode):
        GLib.timeout_add(80, self._capture_cb, mode)

    # ---------------------------------------------------------- capture
    def _capture_cb(self, mode):
        self.capture(mode)
        return False

    def capture(self, mode):
        if self.busy:
            return
        pb, scale = grab_screen()
        if mode == "fullscreen":
            self.handle_capture(pb)
        elif mode == "window":
            r = active_window_rect()
            out = crop_pixbuf(pb, *r) if r else None
            self.handle_capture(out or pb)
        elif mode == "last_region" and self.cfg.get("last_region"):
            out = crop_pixbuf(pb, *self.cfg["last_region"])
            if out:
                self.handle_capture(out)
            else:
                self.capture("region")
        else:
            self.busy = True

            def done(rect):
                self.busy = False
                if rect:
                    self.cfg["last_region"] = list(rect)
                    self.save_cfg()
                    out = crop_pixbuf(pb, *rect)
                    if out:
                        self.handle_capture(out)

            sel = RegionSelector(pb, scale, list_windows(), self.cfg["magnifier"], done)
            sel.show_all()

    def handle_capture(self, pb):
        mode = self.cfg["after_capture"]
        if mode == "ask":
            DestinationPicker(self, pb)
        elif mode == "save_clipboard":
            self.deliver(pb, "save")
            self.deliver(pb, "clipboard", quiet=True)
        else:
            self.deliver(pb, mode)

    def deliver(self, pb, dest, parent=None, quiet=False):
        if dest == "editor":
            EditorWindow(self, pixbuf_to_surface(pb))
        elif dest == "save":
            path = auto_save_path(self.cfg)
            try:
                save_pixbuf(pb, path, self.cfg)
                self.notify("Screenshot saved", path)
            except GLib.Error as e:
                self.error(parent, "Could not save image", str(e))
        elif dest == "save_as":
            path = self.ask_save_path(parent, None)
            if path:
                try:
                    save_pixbuf(pb, path, self.cfg)
                    self.notify("Screenshot saved", path)
                except GLib.Error as e:
                    self.error(parent, "Could not save image", str(e))
        elif dest == "clipboard":
            copy_to_clipboard(pb)
            if not quiet:
                self.notify("Screenshot copied to clipboard", "%d × %d" % (pb.get_width(), pb.get_height()))

    # ---------------------------------------------------------- dialogs
    def ask_save_path(self, parent, current):
        dlg = Gtk.FileChooserDialog(title="Save screenshot", transient_for=parent,
                                    action=Gtk.FileChooserAction.SAVE)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK)
        dlg.set_do_overwrite_confirmation(True)
        suggested = current or auto_save_path(self.cfg)
        dlg.set_current_folder(os.path.dirname(suggested))
        dlg.set_current_name(os.path.basename(suggested))
        for name, pat in (("PNG image", "*.png"), ("JPEG image", "*.jpg"), ("BMP image", "*.bmp")):
            f = Gtk.FileFilter()
            f.set_name(name)
            f.add_pattern(pat)
            dlg.add_filter(f)
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if path and os.path.splitext(path)[1].lower() not in (".png", ".jpg", ".jpeg", ".bmp"):
            path += ".png"
        return path

    def open_dialog(self):
        dlg = Gtk.FileChooserDialog(title="Open image", action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Open", Gtk.ResponseType.OK)
        dlg.set_current_folder(os.path.expanduser(self.cfg["save_dir"]))
        f = Gtk.FileFilter()
        f.set_name("Images")
        f.add_pixbuf_formats()
        dlg.add_filter(f)
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if path:
            self.open_file(path)

    def open_file(self, path):
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file(path)
        except GLib.Error as e:
            self.error(None, "Could not open image", str(e))
            return
        EditorWindow(self, pixbuf_to_surface(pb), path=path)

    def open_folder(self):
        d = os.path.expanduser(self.cfg["save_dir"])
        os.makedirs(d, exist_ok=True)
        Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(d, None), None)

    def show_preferences(self):
        dlg = PreferencesDialog(self)
        if dlg.run() == Gtk.ResponseType.OK:
            dlg.apply()
        dlg.destroy()

    def set_autostart(self, enabled):
        if enabled:
            os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
            exe = os.path.abspath(sys.argv[0])
            with open(AUTOSTART_FILE, "w") as f:
                f.write("[Desktop Entry]\nType=Application\nName=%s\nExec=%s\nIcon=%s\n"
                        "X-GNOME-Autostart-enabled=true\nNoDisplay=false\n" % (APP_NAME, exe, self.icon_name))
        elif os.path.exists(AUTOSTART_FILE):
            os.remove(AUTOSTART_FILE)

    def notify(self, title, body):
        if Notify:
            try:
                n = Notify.Notification.new(title, body, self.icon_name)
                n.set_timeout(3000)
                n.show()
                return
            except GLib.Error:
                pass
        print("%s: %s" % (title, body))

    def error(self, parent, title, detail):
        dlg = Gtk.MessageDialog(transient_for=parent, modal=True, message_type=Gtk.MessageType.ERROR,
                                buttons=Gtk.ButtonsType.CLOSE, text=title)
        dlg.format_secondary_text(detail)
        dlg.run()
        dlg.destroy()


def main():
    app = SnapMintApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
