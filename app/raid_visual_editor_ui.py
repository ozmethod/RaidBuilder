"""Class-colored, scrollable raid board; uses the existing validated roster draft."""

import tkinter as tk
from tkinter import font, ttk

import raid_types
from raid_discord import CLASS_COLORS
from raid_editor import LOCKED_BENCH_GROUP, RosterEditor
from raid_editor_ui import MoveList, RosterEditorDialog, move_with_confirmation, moved_text
from raid_gui_layout import (
    fill_work_area,
    fit_window,
    pin_footer,
    scroll_text,
    scrollable_form,
    wrap_label,
)

BG = "#111c29"
RAID = "#1b2b3c"
GROUP = "#223449"
CARD = "#30465a"
TEXT = "#f1f5f9"
MUTED = "#b4c4d4"
BORDER = "#486478"
ACCENT = "#78c6ff"
ROLE = {"tank": "Tank", "healer": "Healer", "dps": "DPS"}
CW = 174
CH = 43
GAP = 6
GROUP_W = CW + 20
GROUP_H = 37 + 5 * (CH + GAP) + 8
RAID_W = 2 * GROUP_W + 30
RAID_GAP = 12
ZOOM_MIN = 60
ZOOM_MAX = 160
ZOOM_STEP = 10


def hit_target(targets, x, y):
    """Later shapes (cards) take precedence over enclosing party/bench panels."""
    for (x1, y1, x2, y2), node in reversed(targets):
        if x1 <= x <= x2 and y1 <= y <= y2:
            return node
    return None


def role_icon_kind(profile, role=None):
    """Class color is independent of the icon, which shows the actual assigned role/spec."""
    role = role or profile.role
    if role in ("tank", "healer"):
        return role
    style = profile.dps_style(role)
    if style == "ranged":
        return "hunter" if profile.cls.lower() == "hunter" else "caster"
    return style or "unknown"


def draw_role_icon(c, x, y, kind, unknown_font=("Segoe UI", 12, "bold")):
    # Canvas-native pictograms avoid missing emoji/icon fonts on Windows.
    ink = "#101924"
    if kind == "tank":
        c.create_polygon(
            x - 8,
            y - 8,
            x + 8,
            y - 8,
            x + 7,
            y + 1,
            x + 4,
            y + 6,
            x,
            y + 9,
            x - 4,
            y + 6,
            x - 7,
            y + 1,
            fill=ink,
            outline="",
        )
    elif kind == "healer":
        c.create_rectangle(x - 3, y - 9, x + 3, y + 9, fill=ink, outline="")
        c.create_rectangle(x - 9, y - 3, x + 9, y + 3, fill=ink, outline="")
    elif kind == "hunter":
        c.create_arc(
            x - 10, y - 11, x + 5, y + 11, start=-90, extent=180, style="arc", outline=ink, width=2
        )
        c.create_line(x - 2, y - 11, x - 2, y + 11, fill=ink, width=1)
        c.create_line(x - 10, y, x + 10, y, fill=ink, width=2, arrow="last", arrowshape=(6, 7, 3))
    elif kind == "caster":
        # Wand and spell sparkle; distinguish magic from a hunter's bow.
        c.create_line(x - 9, y + 9, x + 1, y - 1, fill=ink, width=3, capstyle="round")
        c.create_polygon(
            x + 4,
            y - 10,
            x + 6,
            y - 4,
            x + 12,
            y - 2,
            x + 6,
            y,
            x + 4,
            y + 6,
            x + 2,
            y,
            x - 4,
            y - 2,
            x + 2,
            y - 4,
            fill=ink,
            outline="",
        )
        c.create_oval(x - 8, y - 9, x - 5, y - 6, fill=ink, outline="")
    elif kind == "melee":
        for sign in (-1, 1):
            c.create_line(x - sign * 8, y + 8, x + sign * 7, y - 8, fill=ink, width=3)
            c.create_polygon(
                x + sign * 7, y - 8, x + sign * 3, y - 6, x + sign * 8, y - 3, fill=ink, outline=""
            )
            c.create_line(x - sign * 8 - 3, y + 4, x - sign * 8 + 3, y + 9, fill=ink, width=2)
    else:
        c.create_text(x, y, text="?", fill=ink, font=unknown_font)


def rounded(canvas, x1, y1, x2, y2, r=8, **kwargs):
    return canvas.create_polygon(
        x1 + r,
        y1,
        x2 - r,
        y1,
        x2,
        y1,
        x2,
        y1 + r,
        x2,
        y2 - r,
        x2,
        y2,
        x2 - r,
        y2,
        x1 + r,
        y2,
        x1,
        y2,
        x1,
        y2 - r,
        x1,
        y1 + r,
        x1,
        y1,
        smooth=True,
        splinesteps=12,
        **kwargs,
    )


class VisualRosterEditorDialog(RosterEditorDialog):
    """Primary editor; shared role, scoring, undo and apply methods are inherited."""

    def __init__(self, app, proposal=None, base=None):
        self.app = app
        self.base = base
        self.editor = RosterEditor(*(base or (app.result, app.last_successful_request)))
        self.import_report = self.load_proposal(proposal)
        self.window = tk.Toplevel(app.root)
        self.window.title("Edit raid rosters")
        fit_window(self.window, (1450, 900), (850, 520))
        self.window.transient(app.root)
        self.window.grab_set()
        self.node = None
        self.drag = None
        self.targets = []
        self.cards = {}
        self.ghost = None
        self.scroll_job = None
        self.pointer = None
        self.restore_geometry = None
        self.zoom = 100
        self.names = font.Font(self.window, family="Segoe UI", size=10, weight="bold")
        self.details = font.Font(self.window, family="Segoe UI", size=8)
        self.night_font = font.Font(self.window, family="Segoe UI", size=15, weight="bold")
        self.zoom_names = self.names.copy()
        self.zoom_details = self.details.copy()
        self.zoom_night = self.night_font.copy()
        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 9))
        ttk.Label(header, text="Edit raid rosters", font=("Segoe UI", 17, "bold")).pack(side="left")
        self.maximize_btn = ttk.Button(header, text="Maximize window", command=self.toggle_maximize)
        self.maximize_btn.pack(side="right")
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        board = ttk.Frame(body)
        board.pack(side="left", fill="both", expand=True)
        board.rowconfigure(1, weight=1)
        board.columnconfigure(0, weight=1)
        toolbar = ttk.Frame(board)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ttk.Label(toolbar, text="Board zoom").pack(side="left", padx=(0, 6))
        self.zoom_out = ttk.Button(
            toolbar, text="−", width=3, command=lambda: self.set_zoom(self.zoom - ZOOM_STEP)
        )
        self.zoom_out.pack(side="left")
        self.zoom_reset = ttk.Button(
            toolbar, text="100%", width=6, command=lambda: self.set_zoom(100)
        )
        self.zoom_reset.pack(side="left", padx=3)
        self.zoom_in = ttk.Button(
            toolbar, text="+", width=3, command=lambda: self.set_zoom(self.zoom + ZOOM_STEP)
        )
        self.zoom_in.pack(side="left")
        # Remembered on the app, so reopening the editor in this session keeps it.
        self.hide_bench = tk.BooleanVar(
            master=self.window, value=getattr(app, "hide_bench", False) is True
        )
        ttk.Checkbutton(
            toolbar, text="Hide bench", variable=self.hide_bench, command=self.toggle_bench
        ).pack(side="left", padx=(18, 0))
        self.show_empty_nights = tk.BooleanVar(
            master=self.window, value=getattr(app, "show_empty_nights", False) is True
        )
        ttk.Checkbutton(
            toolbar,
            text="Show nights without raids",
            variable=self.show_empty_nights,
            command=self.toggle_empty_nights,
        ).pack(side="left", padx=(18, 0))
        self.canvas = tk.Canvas(board, bg=BG, highlightthickness=0, confine=True)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        ys = ttk.Scrollbar(board, orient="vertical", command=self.canvas.yview)
        ys.grid(row=1, column=1, sticky="ns")
        xs = ttk.Scrollbar(board, orient="horizontal", command=self.canvas.xview)
        xs.grid(row=2, column=0, sticky="ew")
        self.canvas.configure(xscrollcommand=xs.set, yscrollcommand=ys.set)
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.motion)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind(
            "<MouseWheel>", lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")
        )
        self.canvas.bind(
            "<Shift-MouseWheel>",
            lambda e: self.canvas.xview_scroll(-1 if e.delta > 0 else 1, "units"),
        )
        self.canvas.bind("<Button-4>", lambda _: self.canvas.yview_scroll(-1, "units"))
        self.canvas.bind("<Button-5>", lambda _: self.canvas.yview_scroll(1, "units"))
        self.canvas.bind("<Control-MouseWheel>", self.zoom_wheel)
        self.canvas.bind("<Control-Button-4>", lambda _: self.zoom_wheel_step(1))
        self.canvas.bind("<Control-Button-5>", lambda _: self.zoom_wheel_step(-1))
        self.canvas.bind("<Configure>", self.resize)
        right_holder, right = scrollable_form(body)
        right_holder.viewport.configure(width=250)
        right_holder.pack(side="right", fill="y", padx=(10, 0), before=board)
        ttk.Label(right, text="Draft score", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.score = tk.StringVar()
        ttk.Label(
            right, textvariable=self.score, font=("Segoe UI", 24, "bold"), foreground=ACCENT
        ).pack(anchor="w")
        self.delta = tk.StringVar()
        ttk.Label(right, textvariable=self.delta, wraplength=224).pack(anchor="w", pady=(0, 10))
        ttk.Separator(right).pack(fill="x", pady=6)
        ttk.Label(right, text="Selected player", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.selected = tk.StringVar()
        ttk.Label(right, textvariable=self.selected, wraplength=224).pack(anchor="w", pady=4)
        self.role = tk.StringVar()
        self.role_box = ttk.Combobox(right, state="disabled", textvariable=self.role)
        self.role_box.pack(fill="x", pady=4)
        self.role_box.bind("<<ComboboxSelected>>", self.change_role)
        self.move_btn = ttk.Button(
            right, text="Move / swap selected…", command=self.pick_destination, state="disabled"
        )
        self.move_btn.pack(fill="x", pady=(4, 10))
        ttk.Separator(right).pack(fill="x", pady=6)
        ttk.Label(right, text="Roster warnings", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        warnings, self.warning = scroll_text(
            right, wrap="word", height=5, width=25, relief="flat", font=("Segoe UI", 10)
        )
        warnings.pack(fill="x")
        self.moves = MoveList(right, width=25)
        self.status = tk.StringVar(value="Drag onto a player to swap, or an open seat to move.")
        status = wrap_label(ttk.Label(outer, textvariable=self.status), 800)
        buttons = ttk.Frame(outer)
        self.undo_btn = ttk.Button(buttons, text="Undo", command=self.undo)
        self.undo_btn.pack(side="left")
        ttk.Button(buttons, text="Reset draft", command=self.reset).pack(side="left", padx=6)
        self.apply_btn = ttk.Button(
            buttons, text="Apply changes", style="Accent.TButton", command=self.apply
        )
        self.apply_btn.pack(side="right")
        ttk.Button(buttons, text="Save proposal…", command=self.save_proposal).pack(
            side="right", padx=8
        )
        ttk.Button(buttons, text="Discard / close", command=self.window.destroy).pack(
            side="right", padx=8
        )
        pin_footer(buttons, body, status)
        self.window.bind("<Control-z>", lambda _: self.undo())
        self.refresh()
        self.announce_import()

    def toggle_maximize(self):
        """Keep the modal owner and provide an explicit maximize/restore action."""
        w = self.window
        if self.restore_geometry is not None:
            w.state("normal")
            w.geometry(self.restore_geometry)
            self.restore_geometry = None
            self.maximize_btn.configure(text="Maximize window")
            return
        self.restore_geometry = w.geometry()
        if fill_work_area(w):  # explicit size: the native state can cover the taskbar
            self.maximize_btn.configure(text="Restore window")
            return
        # Windows supports the zoomed state even for a modal Toplevel on
        # many window managers. Fall back to a screen-sized client area
        # where that native state is unavailable.
        try:
            w.state("zoomed")
            maximized = w.state() == "zoomed"
        except tk.TclError:
            maximized = False
        if not maximized:
            w.geometry(
                f"{max(1, w.winfo_screenwidth() - 20)}x{max(1, w.winfo_screenheight() - 80)}+0+0"
            )
        self.maximize_btn.configure(text="Restore window")

    def toggle_bench(self):
        hidden = self.app.hide_bench = self.hide_bench.get()
        if hidden and self.node and self.node[0][1] is None:
            self.node = None  # the selected bench card is no longer visible
        self.status.set(
            "Bench hidden. Use Move / swap selected… to bench a player or bring one in."
            if hidden
            else "Drag onto a player to swap, or an open seat to move."
        )
        self.selection()
        self.paint()

    def toggle_empty_nights(self):
        self.app.show_empty_nights = self.show_empty_nights.get()
        if self.node and self.node[0][0] not in self.shown_nights():
            self.node = None  # the selected card is no longer visible
        self.selection()
        self.paint()

    def shown_nights(self):
        """Nights on the board: those with a scheduled raid, or all of them on request.

        Goes by scheduled raids, not by seats, so a night stays while its raid is edited.
        """
        nights = self.editor.cfg["nights"]
        if self.show_empty_nights.get():
            return dict(nights)
        used = {n for n, _ in self.editor.active}
        return {n: name for n, name in nights.items() if n in used}

    def set_zoom(self, percent):
        """Scale the entire roster board, leaving the surrounding controls fixed."""
        percent = max(ZOOM_MIN, min(ZOOM_MAX, percent))
        if self.drag or percent == self.zoom:
            return
        xview, yview = self.canvas.xview()[0], self.canvas.yview()[0]
        self.zoom = percent
        for scaled, base in (
            (self.zoom_names, self.names),
            (self.zoom_details, self.details),
            (self.zoom_night, self.night_font),
        ):
            # Use pixel sizes for proportional scaling even with Windows DPI.
            pixels = abs(base.cget("size")) * (
                self.window.winfo_fpixels("1p") if base.cget("size") > 0 else 1
            )
            scaled.configure(size=-max(1, round(pixels * percent / 100)))
        self.zoom_reset.configure(text=f"{percent}%")
        self.zoom_out.configure(state="disabled" if percent == ZOOM_MIN else "normal")
        self.zoom_in.configure(state="disabled" if percent == ZOOM_MAX else "normal")
        self.paint()
        self.canvas.xview_moveto(xview)
        self.canvas.yview_moveto(yview)

    def zoom_wheel(self, event):
        return self.zoom_wheel_step(1 if event.delta > 0 else -1) if event.delta else "break"

    def zoom_wheel_step(self, direction):
        self.set_zoom(self.zoom + direction * ZOOM_STEP)
        return "break"

    def scale_items(self, items, x=0, y=0):
        """Scale canvas geometry, font sizes, strokes and arrowheads."""
        if self.zoom == 100:
            return
        c = self.canvas
        scale = self.zoom / 100
        for item in items:
            c.scale(item, x, y, scale, scale)
            if c.type(item) == "text":
                original = c.itemcget(item, "font")
                if original == str(self.names):
                    c.itemconfigure(item, font=self.zoom_names)
                elif original == str(self.details):
                    c.itemconfigure(item, font=self.zoom_details)
                elif original == str(self.night_font):
                    c.itemconfigure(item, font=self.zoom_night)
            else:
                width = float(c.itemcget(item, "width"))
                c.itemconfigure(item, width=max(0.5, width * scale) if width else 0)
                if c.type(item) == "line" and c.itemcget(item, "arrow") != "none":
                    arrow = c.tk.splitlist(c.itemcget(item, "arrowshape"))
                    c.itemconfigure(item, arrowshape=tuple(float(s) * scale for s in arrow))

    def fit(self, text, f, width):
        text = " ".join(str(text).split())
        if f.measure(text) <= width:
            return text
        while text and f.measure(text + "…") > width:
            text = text[:-1]
        return text + "…"

    def resize(self, _):
        if self.drag:
            return
        self.paint()

    def selected_node(self):
        return self.node

    def text(self, x, y, text, **kw):
        return self.canvas.create_text(x, y, text=text, anchor="nw", fill=TEXT, **kw)

    def card(self, x, y, party, pid=None, role=None):
        c = self.canvas
        box = (x, y, x + CW, y + CH)
        node = (party, pid)
        self.targets.append((box, node))
        if pid is None:
            rounded(c, *box, fill=GROUP, outline=BORDER, dash=(3, 3))
            self.text(x + 10, y + 13, "+  Open seat", font=self.details)
            return
        p = self.editor.by_id[pid] if party[1] is None else self.editor.profile(pid, party)
        color = CLASS_COLORS.get(p.cls.lower(), "#b5c4d2")
        selected = node == self.node
        shape = rounded(
            c, *box, fill=CARD, outline=ACCENT if selected else BORDER, width=2 if selected else 1
        )
        self.cards[node] = shape
        c.create_oval(x + 7, y + 7, x + 36, y + 36, fill=color, outline="")
        draw_role_icon(c, x + 21.5, y + 21.5, role_icon_kind(p, role), unknown_font=self.names)
        name = "RL · " + p.char if p.raid_lead else p.char
        if self.editor.is_unsigned(pid, party):
            name = "! " + name
        self.text(x + 43, y + 4, self.fit(name, self.names, CW - 49), font=self.names)
        if role is None:
            available, locked = self.editor.bench_eligibility(pid, party[0])
            lab = "Locked" if not available and locked else "Available"
        else:
            lab = ROLE.get(role, role.title())
        spec = p.spec if role is None else p.spec_for_role(role)
        self.text(
            x + 43,
            y + 23,
            self.fit(f"{lab} · {spec.title()}", self.details, CW - 49),
            font=self.details,
        )

    def paint(self):
        if not hasattr(self, "canvas"):
            return
        c = self.canvas
        c.delete("all")
        self.targets = []
        self.cards = {}
        ed = self.editor
        y = 12
        scale = self.zoom / 100
        # Lay out in unscaled units, so zooming out fits more bench cards and
        # zooming in wraps their categories without widening the visible bench.
        bench_width = max(RAID_W, int(c.winfo_width() / scale) - 24)
        max_x = bench_width + 24
        nights = self.shown_nights()
        if not nights:
            self.text(12, y, "No night has a scheduled raid.", font=self.names)
        for n, night in nights.items():
            active = [rid for rid in ed.instances if (n, rid) in ed.active]
            width = max(bench_width, len(active) * (RAID_W + RAID_GAP) - RAID_GAP)
            self.text(12, y, night, font=self.night_font)
            y += 33
            row_height = 0
            for i, rid in enumerate(active):
                rc = ed.instances[rid]
                later = raid_types.nights_of(ed.cfg, n, rc["raid_type"])[1:]
                name = rc["name"] + "".join(
                    f" + {raid_types.night_name(ed.cfg, k)[:3]}" for k in later
                )
                parties = sorted(p for p in ed.layout if p[:2] == (n, rid))
                x = 12 + i * (RAID_W + RAID_GAP)
                h = 45 + ((len(parties) + 1) // 2) * (GROUP_H + 8) + 4
                row_height = max(row_height, h)
                rounded(c, x, y, x + RAID_W, y + h, r=12, fill=RAID, outline=BORDER)
                count = sum(len(ed.layout[p]) for p in parties)
                self.text(x + 11, y + 9, self.fit(name, self.names, RAID_W - 85), font=self.names)
                c.create_text(
                    x + RAID_W - 12,
                    y + 9,
                    text=f"{count}/{rc['size']}",
                    anchor="ne",
                    font=self.names,
                    fill=ACCENT,
                )
                for j, party in enumerate(parties):
                    gx = x + 10 + (j % 2) * (GROUP_W + 10)
                    gy = y + 40 + (j // 2) * (GROUP_H + 8)
                    rounded(c, gx, gy, gx + GROUP_W, gy + GROUP_H, fill=GROUP, outline="")
                    self.targets.append(((gx, gy, gx + GROUP_W, gy + GROUP_H), (party, None)))
                    self.text(gx + 10, gy + 8, f"Party {party[2] + 1}", font=self.names)
                    for k in range(ed.gsize):
                        rows = ed.layout[party]
                        pid, role = rows[k] if k < len(rows) else (None, None)
                        self.card(gx + 10, gy + 31 + k * (CH + GAP), party, pid, role)
            y += row_height + 12
            if self.hide_bench.get():
                y += 12
            else:
                y = self.paint_bench(n, y, width=bench_width)
            max_x = max(max_x, width + 24)
        self.scale_items(c.find_all())
        # Hit targets are stored in the same canvas coordinates as the
        # scaled drawings, including after scrolling or resizing.
        self.targets = [(tuple(value * scale for value in box), node) for box, node in self.targets]
        c.configure(scrollregion=(0, 0, max_x * scale, y * scale))

    def paint_bench(self, n, y, width=None):
        c = self.canvas
        groups = self.editor.bench_groups(n)
        bench = (n, None, None)
        locked = len(dict(groups).get(LOCKED_BENCH_GROUP, []))
        available = sum(len(ids) for _, ids in groups) - locked
        self.text(
            12,
            y,
            f"Bench · {available} available" + (f" · {locked} locked" if locked else ""),
            font=self.names,
        )
        y += 26
        # Keep categories together within the visible board, even when raids
        # extend far off-screen. Stack sections on a narrow window.
        if width is None:
            width = max(RAID_W, c.winfo_width() - 24)
        groups = [(label, ids) for label, ids in groups if ids]
        if not groups:
            # No empty category panels, but preserve a compact drop target
            # so a rostered player can still be moved onto this night's bench.
            label = "Drop player here"
            panel_w = max(GROUP_W, self.names.measure(label) + 20)
            rounded(c, 12, y, 12 + panel_w, y + CH, fill=GROUP, outline=BORDER, dash=(3, 3))
            self.targets.append(((12, y, 12 + panel_w, y + CH), (bench, None)))
            self.text(22, y + 12, label, font=self.names)
            return y + CH + GAP + 16

        # Pack compact panels left to right, wrapping if necessary. Each
        # border fits its own cards instead of sharing another panel's
        # width or height. Work in unscaled units (paint scales everything).
        card_cols_limit = max(1, (width - 20 + GAP) // (CW + GAP))
        x = 12
        row_height = 0
        for label, ids in groups:
            title = f"{label} · {len(ids)}"
            card_cols = min(len(ids), card_cols_limit)
            panel_w = max(
                20 + card_cols * CW + (card_cols - 1) * GAP,
                self.names.measure(title) + 20,
            )
            rows = -(-len(ids) // card_cols)
            height = 32 + rows * CH + (rows - 1) * GAP + 10
            if x > 12 and x + panel_w > 12 + width:
                y += row_height + GAP
                x = 12
                row_height = 0
            rounded(
                c,
                x,
                y,
                x + panel_w,
                y + height,
                fill=RAID,
                outline="#facc73" if label == LOCKED_BENCH_GROUP else BORDER,
            )
            # Categories are visual only: a drop onto ANY category uses
            # the same nightly bench and the player is regrouped on refresh.
            self.targets.append(((x, y, x + panel_w, y + height), (bench, None)))
            self.text(x + 10, y + 9, title, font=self.names)
            for i, pid in enumerate(ids):
                self.card(
                    x + 10 + (i % card_cols) * (CW + GAP),
                    y + 32 + (i // card_cols) * (CH + GAP),
                    bench,
                    pid,
                )
            x += panel_w + GAP
            row_height = max(row_height, height)
        return y + row_height + GAP + 16

    def selection(self, _=None):
        ed = self.editor
        node = self.node
        if node and node[1] is not None:
            party, pid = node
            valid = (
                pid in ed.bench(party[0])
                if party[1] is None
                else any(p == pid for p, r in ed.layout[party])
            )
            if valid:
                self.selected.set(ed.by_id[pid].char)
                self.move_btn.configure(state="normal")
                if party[1] is None:
                    lockout = ed.bench_lockout_text(pid, party[0])
                    if lockout:
                        self.selected.set(ed.by_id[pid].char + "\n" + lockout)
                    self.role_box.configure(state="disabled", values=[])
                    self.role.set("Benched")
                else:
                    if ed.is_unsigned(pid, party):
                        self.selected.set(ed.by_id[pid].char + "\nNo signup — manual override")
                    role = next(r for p, r in ed.layout[party] if p == pid)
                    self.role_box.configure(
                        state="readonly", values=[r.title() for r in ed.roles(pid, party)]
                    )
                    self.role.set(role.title())
                return
        self.node = None
        self.selected.set("Select a player.")
        self.role_box.configure(state="disabled", values=[])
        self.role.set("")
        self.move_btn.configure(state="disabled")

    def refresh(self):
        ed = self.editor
        self.selection()
        self.paint()
        self.score.set(f"{ed.current['score']:,}")
        self.delta.set(
            f"{ed.current['score'] - ed.baseline['score']:+,} vs starting roster\nRaid buff points: {ed.current['points']['buff_base'] - ed.baseline['points']['buff_base']:+,}"
        )
        self.warning.configure(state="normal")
        self.warning.delete("1.0", "end")
        self.warning.insert(
            "1.0",
            "\n".join(ed.current["warnings"]) or "No role shortages or raids that are not full.",
        )
        self.warning.configure(state="disabled")
        self.moves.show(ed.log)
        self.undo_btn.configure(state="normal" if ed.history else "disabled")
        self.apply_btn.configure(state="normal" if ed.layout != ed.original_layout else "disabled")

    def at(self, event):
        return hit_target(self.targets, self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))

    def press(self, event):
        node = self.at(event)
        self.node = node if node and node[1] is not None else None
        self.selection()
        for k, shape in self.cards.items():
            self.canvas.itemconfigure(
                shape,
                outline=ACCENT if k == self.node else BORDER,
                width=2 if k == self.node else 1,
            )
        self.drag = (node, event.x, event.y) if self.node else None

    def stop_scroll(self):
        if self.scroll_job is not None:
            self.window.after_cancel(self.scroll_job)
            self.scroll_job = None

    def repeat_scroll(self):
        self.scroll_job = None
        if self.drag and self.pointer is not None:
            self.motion(self.pointer)

    def motion(self, event):
        if not self.drag:
            return
        if abs(event.x - self.drag[1]) + abs(event.y - self.drag[2]) <= 6 and not self.ghost:
            return
        self.pointer = event
        self.stop_scroll()
        c = self.canvas
        c.configure(cursor="fleur")
        c.delete("ghost")
        near_edge = (
            event.x < 24
            or event.x > c.winfo_width() - 24
            or event.y < 24
            or event.y > c.winfo_height() - 24
        )
        if near_edge:
            self.scroll_job = self.window.after(120, self.repeat_scroll)
        if event.x < 24:
            c.xview_scroll(-1, "units")
        elif event.x > c.winfo_width() - 24:
            c.xview_scroll(1, "units")
        if event.y < 24:
            c.yview_scroll(-1, "units")
        elif event.y > c.winfo_height() - 24:
            c.yview_scroll(1, "units")
        target = self.at(event)
        if target in self.cards:
            c.itemconfigure(self.cards[target], outline="#facc73", width=3)
        for node, shape in self.cards.items():
            if node != target:
                c.itemconfigure(
                    shape,
                    outline=ACCENT if node == self.node else BORDER,
                    width=2 if node == self.node else 1,
                )
        x = c.canvasx(event.x) + 12
        y = c.canvasy(event.y) + 12
        self.ghost = rounded(
            c, x, y, x + CW, y + CH, fill="#385b78", outline=ACCENT, tags=("ghost",)
        )
        c.create_text(
            x + 8,
            y + 12,
            text=self.fit(self.editor.by_id[self.drag[0][1]].char, self.names, CW - 16),
            anchor="nw",
            fill=TEXT,
            font=self.names,
            tags=("ghost",),
        )
        self.scale_items(c.find_withtag("ghost"), x, y)

    def release(self, event):
        drag = self.drag
        was_dragging = bool(self.ghost)
        self.drag = None
        self.ghost = None
        self.pointer = None
        self.stop_scroll()
        self.canvas.delete("ghost")
        self.canvas.configure(cursor="")
        if not drag:
            return
        target = (
            self.at(event)
            if 0 <= event.x < self.canvas.winfo_width()
            and 0 <= event.y < self.canvas.winfo_height()
            else None
        )
        if was_dragging and target and target != drag[0]:
            self.do_move(drag[0], target)
        else:
            self.paint()
            if was_dragging and not target:
                self.status.set("Drop onto a player, open seat or bench.")

    def do_move(self, source, target):
        try:
            if not move_with_confirmation(self.editor, source, target, self.window):
                self.status.set("Move cancelled. Roster unchanged.")
                self.refresh()
                return
        except ValueError as e:
            self.status.set(str(e))
            self.refresh()
            return
        self.node = (target[0], source[1])
        self.status.set(moved_text(self.editor.dropped))
        self.refresh()
