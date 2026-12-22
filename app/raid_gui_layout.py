"""Shared window sizing and scrollable form layouts for Tkinter."""

import tkinter as tk
from tkinter import ttk

# Shared dark palette for app chrome, classic Tk widgets and all dialogs.
BG = "#171b22"
CARD = "#222832"
INPUT = "#141920"
INK = "#e0e6ee"
MUTED = "#a9b5c5"
ACCENT = "#82baff"
LINE = "#455160"
CONTROL = "#303b49"
HOVER = "#3d4c5e"
SELECT = "#354e6b"
DISABLED = "#8c99aa"
PRIMARY = "#285482"
PRIMARY_HOVER = "#36699b"
TANK_ROW = "#283c53"
HEALER_ROW = "#233d35"
VACANT_ROW = "#492e36"


def classic_widget_defaults(root):
    """The ttk theme does not style classic Tk Text, Listbox or Menu."""
    for pattern, value in (
        ("*Toplevel.background", BG),
        ("*Frame.background", BG),
        ("*Label.background", BG),
        ("*Label.foreground", INK),
        ("*Entry.background", INPUT),
        ("*Entry.foreground", INK),
        ("*Entry.insertBackground", INK),
        ("*Entry.selectBackground", SELECT),
        ("*Entry.selectForeground", INK),
        ("*Entry.highlightBackground", LINE),
        ("*Entry.highlightColor", ACCENT),
        ("*Button.background", CONTROL),
        ("*Button.foreground", INK),
        ("*Button.activeBackground", HOVER),
        ("*Button.activeForeground", INK),
        ("*Button.disabledForeground", DISABLED),
        ("*Text.background", INPUT),
        ("*Text.foreground", INK),
        ("*Text.insertBackground", INK),
        ("*Text.selectBackground", SELECT),
        ("*Text.selectForeground", INK),
        ("*Text.highlightBackground", LINE),
        ("*Text.highlightColor", ACCENT),
        ("*Listbox.background", INPUT),
        ("*Listbox.foreground", INK),
        ("*Listbox.selectBackground", SELECT),
        ("*Listbox.selectForeground", INK),
        ("*Listbox.highlightBackground", LINE),
        ("*Listbox.highlightColor", ACCENT),
        ("*Menu.background", CARD),
        ("*Menu.foreground", INK),
        ("*Menu.activeBackground", SELECT),
        ("*Menu.activeForeground", INK),
        ("*Menu.disabledForeground", DISABLED),
        ("*TCombobox*Listbox.background", INPUT),
        ("*TCombobox*Listbox.foreground", INK),
        ("*TCombobox*Listbox.selectBackground", SELECT),
        ("*TCombobox*Listbox.selectForeground", INK),
    ):
        root.option_add(pattern, value)


def window_dimensions(screen, preferred, minimum, margins=(60, 100)):
    """Resolve initial and minimum client sizes without exceeding the screen."""
    limits = tuple(max(1, s - m) for s, m in zip(screen, margins))
    mins = tuple(min(a, b) for a, b in zip(minimum, limits))
    size = tuple(min(limit, max(pref, low)) for limit, pref, low in zip(limits, preferred, mins))
    return size, mins


def fit_window(window, preferred, minimum):
    screen = (window.winfo_screenwidth(), window.winfo_screenheight())
    (w, h), (mw, mh) = window_dimensions(screen, preferred, minimum)
    window.minsize(mw, mh)
    # Account for the title bar and taskbar and keep the initial window on screen.
    window.geometry(f"{w}x{h}+{max(0, (screen[0] - w) // 2)}+{max(0, (screen[1] - h - 60) // 2)}")


def wrap_label(label, limit=None):
    """Rewrap a label to its containing width instead of clipping long messages."""

    def resize(event):
        if event.width < 10:
            return
        width = event.width - 4
        label.configure(wraplength=min(width, limit) if limit else width)

    label.bind("<Configure>", resize, add="+")
    return label


def wrap_button_bar(footer):
    """Wrap packed action buttons to fit the current width; return relayout callback."""
    # A long button row may exceed the available width at high Windows
    # display scaling. Wrap onto another row rather than clipping a button.
    buttons = footer.pack_slaves()
    if buttons:
        left = [b for b in buttons if b.pack_info().get("side") != "right"]
        right = [b for b in buttons if b.pack_info().get("side") == "right"]
        ordered = left + list(reversed(right))
        for b in buttons:
            b.pack_forget()
        footer.pack_propagate(False)

        def arrange(_=None):
            width = footer.winfo_width()
            if width <= 1:
                return
            sizes = [b.winfo_reqwidth() for b in ordered]
            height = max(b.winfo_reqheight() for b in ordered)
            rows = button_rows(sizes, width)
            for row, indices in enumerate(rows):
                used = sum(min(width, sizes[i]) for i in indices) + 6 * (len(indices) - 1)
                # Keep right-aligned actions on the right when room exists.
                first_right = next((i for i in indices if ordered[i] in right), None)
                x = 0
                for i in indices:
                    if i == first_right:
                        x += max(0, width - used)
                    w = min(width, sizes[i])
                    ordered[i].place(x=x, y=row * (height + 5), width=w, height=height)
                    x += w + 6
            needed = len(rows) * height + max(0, len(rows) - 1) * 5
            if footer.winfo_reqheight() != needed:
                footer.configure(height=needed)

        footer.configure(height=max(b.winfo_reqheight() for b in buttons))
        footer.bind("<Configure>", arrange)
        footer.after_idle(arrange)
        return arrange
    return lambda: None


def pin_footer(footer, body, status=None, pady=(8, 0)):
    """Give bottom actions space before an expanding content pane takes it."""
    wrap_button_bar(footer)
    footer.pack(side="bottom", fill="x", pady=pady, before=body)
    if status is not None:
        status.pack(side="bottom", fill="x", pady=(6, 0), before=body)


def button_rows(widths, available, gap=6):
    """Indices of buttons in each fitting row, preserving their order."""
    rows = []
    used = 0
    for i, width in enumerate(widths):
        width = min(available, width)
        if not rows or used + gap + width > available:
            rows.append([i])
            used = width
        else:
            rows[-1].append(i)
            used += gap + width
    return rows


def scrollable_form(parent, *, horizontal=True, style=None, background=BG):
    """A resizable viewport whose contents retain their natural minimum size.

    Return the viewport and inner frame. The form is reachable by the scrollbars,
    mouse wheel, or keyboard focus; nothing below the viewport is permanently
    clipped. Nested Text/Treeview widgets retain their native wheel behavior.
    """
    holder = ttk.Frame(parent)
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    canvas = tk.Canvas(holder, background=background, highlightthickness=0, width=1, height=1)
    ys = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=ys.set)
    canvas.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    if horizontal:
        xs = ttk.Scrollbar(holder, orient="horizontal", command=canvas.xview)
        canvas.configure(xscrollcommand=xs.set)
        xs.grid(row=1, column=0, sticky="ew")
    form = ttk.Frame(canvas, **({"style": style} if style else {}))
    item = canvas.create_window((0, 0), window=form, anchor="nw")

    def sync(_=None):
        if not canvas.winfo_exists():
            return
        width = max(1, canvas.winfo_width())
        if horizontal:
            width = max(width, form.winfo_reqwidth())
        if float(canvas.itemcget(item, "width")) != width:
            canvas.itemconfigure(item, width=width)
        bounds = canvas.bbox(item)
        if bounds:
            canvas.configure(scrollregion=bounds)

    canvas.bind("<Configure>", sync)
    form.bind("<Configure>", sync)
    holder.after_idle(sync)

    def inside(widget):
        while widget is not None:
            if widget in (form, canvas):
                return True
            widget = getattr(widget, "master", None)
        return False

    def wheel(event):
        if not inside(event.widget) or isinstance(
            event.widget, (tk.Text, ttk.Treeview, ttk.Combobox)
        ):
            return
        axis = canvas.xview_scroll if horizontal and event.state & 1 else canvas.yview_scroll
        delta = -1 if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0 else 1
        axis(delta, "units")
        return "break"

    top = holder.winfo_toplevel()
    for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>", "<Shift-MouseWheel>"):
        top.bind(sequence, wheel, add="+")

    def focus(event):
        widget = event.widget
        if widget in (form, canvas) or not inside(widget):
            return
        bounds = canvas.bbox(item)
        if not bounds:
            return
        for coord, size, view, start, extent, full in (
            (
                widget.winfo_rooty() - form.winfo_rooty(),
                widget.winfo_height(),
                canvas.yview,
                canvas.canvasy(0),
                canvas.winfo_height(),
                bounds[3],
            ),
            (
                widget.winfo_rootx() - form.winfo_rootx(),
                widget.winfo_width(),
                canvas.xview,
                canvas.canvasx(0),
                canvas.winfo_width(),
                bounds[2],
            ),
        ):
            if not full:
                continue
            if coord < start:
                view("moveto", max(0, coord / full))
            elif coord + size > start + extent:
                view("moveto", max(0, (coord + size - extent) / full))

    top.bind("<FocusIn>", focus, add="+")
    # Exposed for display-based regression checks.
    holder.viewport = canvas
    holder.form = form
    return holder, form


def scroll_text(parent, **kwargs):
    """Text widgets with a permanently accessible vertical scrollbar."""
    holder = ttk.Frame(parent)
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    defaults = dict(
        background=INPUT,
        foreground=INK,
        insertbackground=INK,
        selectbackground=SELECT,
        selectforeground=INK,
        highlightbackground=LINE,
        highlightcolor=ACCENT,
    )
    defaults.update(kwargs)
    text = tk.Text(holder, **defaults)
    scrollbar = ttk.Scrollbar(holder, orient="vertical", command=text.yview)
    text.configure(yscrollcommand=scrollbar.set)
    text.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns")
    return holder, text


def scroll_tree(parent, **kwargs):
    holder = ttk.Frame(parent)
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    tree = ttk.Treeview(holder, **kwargs)
    ys = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
    xs = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    xs.grid(row=1, column=0, sticky="ew")
    return holder, tree
