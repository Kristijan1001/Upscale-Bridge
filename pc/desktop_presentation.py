"""Small, dependency-free presentation widgets for the desktop companion."""
import ctypes
import math
import os
import tkinter as tk
from tkinter import font as tkfont


INK = "#090D14"
SIDEBAR = "#0D131E"
SURFACE = "#121A26"
RAISED = "#1A2535"
BORDER = "#253246"
WHITE = "#EEF4FF"
MUTED = "#9AAEC7"
DIM = "#647B98"
CYAN = "#7DD3FC"
VIOLET = "#A99AFF"
GREEN = "#84DDC5"
RED = "#FFB4BC"


def apply_dark_chrome(window):
    """Use the Windows dark caption when supported; older systems keep theirs."""
    if os.name != "nt":
        return
    try:
        parent = ctypes.windll.user32.GetParent
        parent.argtypes, parent.restype = [ctypes.c_void_p], ctypes.c_void_p
        handle = parent(window.winfo_id()) or window.winfo_id()
        setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
        setter.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        setter.restype = ctypes.c_long
        enabled = ctypes.c_int(1)
        if setter(handle, 20, ctypes.byref(enabled), ctypes.sizeof(enabled)):
            setter(handle, 19, ctypes.byref(enabled), ctypes.sizeof(enabled))
    except (AttributeError, OSError, tk.TclError):
        pass


def mix(first, second, amount):
    left = tuple(int(first[i:i + 2], 16) for i in (1, 3, 5))
    right = tuple(int(second[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in zip(left, right))


def rounded(canvas, bounds, radius=18, **options):
    x, y, right, bottom = bounds
    radius = max(0, min(radius, (right - x) / 2, (bottom - y) / 2))
    return canvas.create_polygon(
        x + radius, y, right - radius, y, right, y, right, y + radius,
        right, bottom - radius, right, bottom, right - radius, bottom,
        x + radius, bottom, x, bottom, x, bottom - radius,
        x, y + radius, x, y, smooth=True, splinesteps=24, **options)


def icon(canvas, name, x, y, size=20, color=MUTED, width=1.7, tag=None):
    """Draw actual vector icons, independent of installed symbol fonts."""
    def line(*points, **kwargs):
        canvas.create_line(*[value for point in points for value in
                             (x + point[0] * size, y + point[1] * size)],
                           fill=color, width=width, capstyle="round", joinstyle="round", tags=tag, **kwargs)
    def rect(left, top, right, bottom, radius=.1):
        rounded(canvas, (x + left * size, y + top * size, x + right * size, y + bottom * size),
                radius * size, fill="", outline=color, width=width, tags=tag)
    if name == "overview":
        for left, top in ((.08, .08), (.57, .08), (.08, .57), (.57, .57)):
            rect(left, top, left + .35, top + .35, .07)
    elif name == "settings":
        for top, center in ((.24, .35), (.5, .7), (.76, .45)):
            line((.12, top), (.88, top))
            canvas.create_oval(x + (center - .08) * size, y + (top - .08) * size,
                               x + (center + .08) * size, y + (top + .08) * size,
                               fill=RAISED, outline=color, width=width, tags=tag)
    elif name == "external":
        line((.52, .13), (.87, .13), (.87, .48))
        line((.45, .55), (.85, .15))
        line((.37, .15), (.15, .15), (.15, .85), (.85, .85), (.85, .65))
    elif name == "folder":
        line((.1, .27), (.1, .85), (.9, .85), (.9, .32), (.46, .32), (.37, .15), (.1, .15), (.1, .27))
    elif name == "copy":
        rect(.32, .3, .86, .89, .06)
        line((.65, .14), (.14, .14), (.14, .65))
    elif name == "tray":
        line((.5, .1), (.5, .58))
        line((.3, .39), (.5, .6), (.7, .39))
        line((.12, .59), (.12, .86), (.88, .86), (.88, .59))
    elif name == "power":
        canvas.create_arc(x + size * .15, y + size * .15, x + size * .85, y + size * .88,
                          start=130, extent=280, outline=color, width=width, style="arc", tags=tag)
        line((.5, .06), (.5, .48))
    elif name == "check":
        line((.16, .51), (.39, .75), (.86, .23))
    elif name == "close":
        line((.24, .24), (.76, .76))
        line((.76, .24), (.24, .76))
    elif name == "layers":
        line((.1, .36), (.5, .13), (.9, .36), (.5, .59), (.1, .36))
        line((.12, .56), (.5, .78), (.88, .56))
        line((.12, .75), (.5, .96), (.88, .75))
    elif name == "arrow":
        line((.16, .5), (.84, .5))
        line((.58, .23), (.85, .5), (.58, .77))


class Surface(tk.Canvas):
    def __init__(self, parent, *, color=SURFACE, border=BORDER, padding=22, radius=20, height=120, **kwargs):
        super().__init__(parent, bg=parent.cget("bg"), highlightthickness=0, bd=0, height=height, **kwargs)
        self.color, self.border, self.padding, self.radius = color, border, padding, radius
        self.minimum_height, self._fit_timer = height, None
        self.body = tk.Frame(self, bg=color)
        self._body = self.create_window(padding, padding, anchor="nw", window=self.body)
        self.bind("<Configure>", self._resize)
        self.body.bind("<Configure>", self._content_changed)
        self.bind("<Destroy>", self._destroy)

    def _resize(self, event):
        self.delete("surface")
        rounded(self, (1, 1, event.width - 1, event.height - 1), self.radius,
                fill=self.color, outline=self.border, width=1, tags="surface")
        self.tag_lower("surface")
        # The body keeps its natural requested height. Fixing the canvas window
        # to the original card height clips text/buttons at higher Windows DPI.
        self.itemconfigure(self._body, width=max(1, event.width - self.padding * 2))
        self._content_changed()

    def _content_changed(self, _=None):
        if self._fit_timer is None:
            self._fit_timer = self.after_idle(self._fit_content)

    def _fit_content(self):
        self._fit_timer = None
        needed = max(self.minimum_height, self.body.winfo_reqheight() + self.padding * 2)
        if int(float(self.cget("height"))) != needed:
            self.configure(height=needed)

    def _destroy(self, event):
        if event.widget is self and self._fit_timer is not None:
            self.after_cancel(self._fit_timer)
            self._fit_timer = None


class ActionButton(tk.Canvas):
    def __init__(self, parent, text, command, *, glyph=None, kind="secondary", width=None, height=42, **kwargs):
        self.text, self.command, self.glyph, self.kind = text, command, glyph, kind
        self.normal = RAISED if kind != "ghost" else parent.cget("bg")
        self.active = "#283A50" if kind != "ghost" else RAISED
        self.foreground = INK if kind == "primary" else WHITE
        if kind == "primary":
            self.normal, self.active = CYAN, "#A6E2FF"
        if kind == "danger":
            self.foreground = RED
        self._font = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        measured = self._font.measure(text) + (52 if glyph else 30)
        super().__init__(parent, width=width or measured, height=height,
                         highlightthickness=0, bd=0, bg=parent.cget("bg"), cursor="hand2", takefocus=True, **kwargs)
        self._hover, self._pressed, self._focused = False, False, False
        self._transition, self._amount = None, 0.0
        self.bind("<Configure>", lambda _: self._draw())
        self.bind("<Enter>", lambda _: self._hover_to(True))
        self.bind("<Leave>", lambda _: self._hover_to(False))
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Return>", lambda _: self.invoke())
        self.bind("<space>", lambda _: self.invoke())
        self.bind("<FocusIn>", lambda _: self._focus(True))
        self.bind("<FocusOut>", lambda _: self._focus(False))
        self.bind("<Destroy>", self._destroy)

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 3:
            return
        color = mix(self.normal, self.active, self._amount)
        if self._pressed:
            color = mix(color, INK, .17)
        rounded(self, (1, 1, w - 1, h - 1), 11, fill=color,
                outline=CYAN if self._focused else color, width=1)
        offset = 1 if self._pressed else 0
        if self.glyph:
            icon(self, self.glyph, 14 if self.text else (w - 17) / 2,
                 (h - 17) / 2 + offset, 17, self.foreground, 1.5)
        if self.text:
            self.create_text(40 if self.glyph else 15, h / 2 + offset, text=self.text,
                             anchor="w", fill=self.foreground, font=self._font)

    def _focus(self, value):
        self._focused = value
        self._draw()

    def _hover_to(self, value):
        self._hover = value
        if not value:
            self._pressed = False
        if self._transition:
            self.after_cancel(self._transition)
        self._step()

    def _step(self):
        self._transition = None
        target = 1.0 if self._hover else 0.0
        self._amount += (target - self._amount) * .48
        if abs(target - self._amount) < .03:
            self._amount = target
        self._draw()
        if self._amount != target and self.winfo_viewable():
            self._transition = self.after(16, self._step)

    def _press(self, _):
        self.focus_set()
        self._pressed = True
        self._draw()

    def _release(self, event):
        pressed, self._pressed = self._pressed, False
        self._draw()
        if pressed and 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.invoke()

    def invoke(self):
        if self.command:
            self.command()

    def _destroy(self, event):
        if event.widget is self and self._transition:
            self.after_cancel(self._transition)
            self._transition = None


class PageStack(tk.Frame):
    """Notebook-compatible pages with a smooth, content-sized viewport."""
    def __init__(self, parent, on_select):
        super().__init__(parent, bg=INK)
        self.on_select, self.selected = on_select, None
        self._windows, self._positions = {}, {}
        self._layout_timer = self._scroll_timer = None
        self._content_height, self._limit = 1, 0
        self._offset = self._target = 0.
        self._drag_y = None
        self._viewport = tk.Canvas(self, bg=INK, bd=0, highlightthickness=0)
        self._viewport.pack(fill="both", expand=True)
        self._viewport.configure(yscrollcommand=self._scroll_changed)
        self._rail = tk.Canvas(self, bg=INK, bd=0, highlightthickness=0, width=7, cursor="hand2")
        self._rail.bind("<ButtonPress-1>", self._drag_start)
        self._rail.bind("<B1-Motion>", self._drag_move)
        self._rail.bind("<ButtonRelease-1>", lambda _: setattr(self, "_drag_y", None))
        self._rail.bind("<Enter>", lambda _: self._draw_thumb(True))
        self._rail.bind("<Leave>", lambda _: self._draw_thumb(False))
        self._viewport.bind("<Configure>", self._queue_layout)
        self.bind("<Destroy>", self._destroy)
        self.bind("<Unmap>", self._unmapped)
        self._top = self.winfo_toplevel()
        self._wheel_bindings = [(sequence, self._top.bind(sequence, self._wheel, add="+"))
                                for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>")]

    def add(self, frame, **_):
        self._windows[frame] = self._viewport.create_window(0, 0, anchor="nw", window=frame, state="hidden")
        frame.bind("<Configure>", self._queue_layout, add="+")
        if self.selected is None:
            self.select(frame)

    def select(self, frame=None):
        if frame is None:
            return self.selected
        if self.selected is not None:
            self._positions[self.selected] = self._offset
            self._viewport.itemconfigure(self._windows[self.selected], state="hidden")
        self._stop_scroll()
        self.selected = frame
        self._viewport.itemconfigure(self._windows[frame], state="normal")
        self._offset = self._target = self._positions.get(frame, 0.)
        self.on_select(frame)
        self._queue_layout()

    def _queue_layout(self, _=None):
        if self._layout_timer is None:
            self._layout_timer = self.after_idle(self._layout)

    def _layout(self):
        self._layout_timer = None
        if self.selected is None:
            return
        width, height = self._viewport.winfo_width(), self._viewport.winfo_height()
        self._viewport.itemconfigure(self._windows[self.selected], width=max(1, width - 11))
        self._content_height = max(1, self.selected.winfo_reqheight())
        self._limit = max(0, self._content_height - height)
        self._offset = min(self._offset, self._limit)
        self._target = min(self._target, self._limit)
        self._viewport.configure(scrollregion=(0, 0, max(1, width - 11), self._content_height))
        self._viewport.yview_moveto(self._offset / self._content_height)
        if self._limit:
            self._rail.place(relx=1., x=-7, y=1, width=7, height=max(1, height - 2))
            # Canvas.lift raises canvas items, rather than the widget itself.
            self.tk.call("raise", self._rail._w)
            self._draw_thumb()
        else:
            self._rail.place_forget()

    def _wheel(self, event):
        if not self._limit or not self.winfo_viewable():
            return
        widget = self.winfo_containing(event.x_root, event.y_root)
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is not self:
            return
        delta = -1 if getattr(event, "num", None) == 4 else 1 if getattr(event, "num", None) == 5 else -event.delta / 120.
        self._target = max(0., min(self._limit, self._target + delta * 52))
        if self._scroll_timer is None:
            self._scroll_step()
        return "break"

    def _scroll_step(self):
        self._scroll_timer = None
        if not self.winfo_viewable():
            return
        difference = self._target - self._offset
        self._offset = self._target if abs(difference) < .5 else self._offset + difference * .28
        self._viewport.yview_moveto(self._offset / self._content_height)
        if self._offset != self._target:
            self._scroll_timer = self.after(16, self._scroll_step)

    def _scroll_changed(self, *_):
        self._draw_thumb()

    def _draw_thumb(self, hover=False):
        self._rail.delete("all")
        if not self._limit:
            return
        height = max(1, self._viewport.winfo_height() - 2)
        thumb = max(34, height * min(1, self._viewport.winfo_height() / self._content_height))
        top = (height - thumb) * min(1, self._offset / self._limit)
        rounded(self._rail, (1, top, 6, top + thumb), 2.5, fill=CYAN if hover else "#3A506B", outline="")

    def _drag_start(self, event):
        self._stop_scroll()
        self._drag_y = event.y
        self._drag_offset = self._offset
        height = max(1, self._viewport.winfo_height() - 2)
        thumb = max(34, height * min(1, self._viewport.winfo_height() / self._content_height))
        top = (height - thumb) * min(1, self._offset / self._limit)
        if not top <= event.y <= top + thumb:
            self._offset = self._target = self._limit * max(0, min(1, (event.y - thumb / 2) / max(1, height - thumb)))
            self._viewport.yview_moveto(self._offset / self._content_height)
            self._drag_offset = self._offset

    def _drag_move(self, event):
        if self._drag_y is None or not self._limit:
            return
        height = max(1, self._viewport.winfo_height() - 2)
        thumb = max(34, height * min(1, self._viewport.winfo_height() / self._content_height))
        self._offset = self._target = max(0, min(self._limit, self._drag_offset +
                                              (event.y - self._drag_y) * self._limit / max(1, height - thumb)))
        self._viewport.yview_moveto(self._offset / self._content_height)
        self._draw_thumb(True)

    def _stop_scroll(self):
        if self._scroll_timer is not None:
            self.after_cancel(self._scroll_timer)
            self._scroll_timer = None

    def _unmapped(self, event):
        if event.widget is self:
            self._stop_scroll()

    def _destroy(self, event):
        if event.widget is self:
            self._stop_scroll()
            if self._layout_timer is not None:
                self.after_cancel(self._layout_timer)
            for sequence, binding in self._wheel_bindings:
                self._top.unbind(sequence, binding)


class RenderVisual(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, width=152, height=152, bg=SURFACE, bd=0, highlightthickness=0)
        self.paint(0, False)

    def paint(self, phase, active):
        self.delete("all")
        self.create_oval(5, 5, 147, 147, fill="", outline="#1D2B40", width=1)
        self.create_oval(21, 21, 131, 131, fill="", outline="#24354C", width=1)
        self.create_arc(21, 21, 131, 131, start=phase * 32 if active else 40,
                        extent=82, outline=VIOLET, width=2, style="arc")
        self.create_arc(5, 5, 147, 147, start=180 + phase * 23 if active else 220,
                        extent=55, outline=CYAN, width=2, style="arc")
        rounded(self, (45, 48, 107, 94), 9, fill="#18283B", outline="#425B78", width=1)
        self.create_line(61, 103, 91, 103, fill=MUTED, width=2, capstyle="round")
        self.create_line(76, 95, 76, 102, fill=MUTED, width=2)
        self.create_line(58, 79, 69, 66, 80, 75, 94, 59, fill=CYAN, width=2, capstyle="round", joinstyle="round")
        if active:
            for i in range(3):
                brightness = (math.sin(phase * 3 - i * .8) + 1) / 2
                self.create_oval(65 + i * 9, 116, 69 + i * 9, 120,
                                 fill=mix("#263A52", CYAN, brightness), outline="")


class BufferMeter(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, height=5, bd=0, highlightthickness=0, bg=RAISED)
        self.fraction = 0
        self.bind("<Configure>", lambda _: self.paint(self.fraction))

    def paint(self, fraction):
        self.fraction = max(0, min(1, fraction))
        self.delete("all")
        width = self.winfo_width()
        if self.fraction > 0 and width > 1:
            self.create_rectangle(0, 0, max(2, width * self.fraction), 5, fill=CYAN, outline="")
