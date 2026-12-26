"""Raid Builder desktop interface (Python/Tkinter)."""

from __future__ import annotations

import copy
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import raid_log
import raid_parse as parse
import raid_reporting as reporting
import raid_types
from player_profiles import SOURCE, SPEC_OPTIONS, ProfileStore
from raid_gui_layout import (
    ACCENT,
    BG,
    CARD,
    CONTROL,
    DISABLED,
    HEALER_ROW,
    HOVER,
    INK,
    INPUT,
    LINE,
    MUTED,
    PRIMARY,
    PRIMARY_HOVER,
    SELECT,
    TANK_ROW,
    VACANT_ROW,
    classic_widget_defaults,
    fit_window,
    pin_footer,
    scroll_text,
    scroll_tree,
    scrollable_form,
    show_window,
    wrap_button_bar,
    wrap_label,
)
from raid_leads import detected
from raid_paths import APP_DIR, DATA_DIR, FROZEN, ROOT, config_file
from raid_reporting import (
    empty_text,
    lead_text,
    open_seats,
    players_by_raid_count,
    players_signed_up,
)
from raid_signup_profiles import SIGNUP_WEIGHTS

CLASSES = {
    ("DPS" if role == "dps" else role.title()): [
        (cls.title(), spec.title()) for cls, specs in classes.items() for spec in specs
    ]
    for role, classes in SPEC_OPTIONS.items()
}
MAX_EVENTS = 14  # any raid on any day, within reason
WEIGHT_LABELS = {
    "role_shortfall": "Draft-only missing role penalty",
    "confirmed_signup": "Available signup priority",
    "bench_signup": "Bench signup priority",
    "late_signup": "Late signup priority",
    "tentative_signup": "Tentative signup priority",
    "everyone_placed": "Player receives at least one raid",
    "raid_lead": "Raid has at least one raid lead",
    "fill_slot": "Filled raid slot",
    "both_raids": "Player gets both raids after missing out (needs bench rotation)",
    "bench_rotation_10": "Bench rotation — Barrow Deeps",
    "bench_rotation_20": "Bench rotation — Hyjal Summit",
    "bench_rotation_both": "Bench rotation — both raids",
    "bench_rotation_40": "Bench rotation — Onyxia",
    "buff_base": "Raid buff base value",
    "flex_penalty": "Signed-role change penalty",
    "group_buff_base": "Party buff base value",
    "raid_dps_balance": "Raid melee / ranged imbalance penalty",
    "party_grouping": "Party mixes tanks/melee with healers/ranged (per player)",
    "tank_class_diversity": "Repeated tank class penalty",
    "healer_class_diversity": "Repeated healer class penalty",
}


def configure_style(root):
    root.configure(bg=BG)
    classic_widget_defaults(root)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        ".",
        font=("Segoe UI", 10),
        background=BG,
        foreground=INK,
        fieldbackground=INPUT,
        bordercolor=LINE,
        lightcolor=LINE,
        darkcolor=LINE,
        troughcolor=INPUT,
        selectbackground=SELECT,
        selectforeground=INK,
        arrowcolor=INK,
        focuscolor=ACCENT,
    )
    style.map(".", foreground=[("disabled", DISABLED)])
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("Card.TLabel", background=CARD)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Section.TLabel", font=("Segoe UI", 13, "bold"), background=CARD)
    style.configure("Hero.TLabel", font=("Segoe UI", 22, "bold"), background=BG)
    style.configure(
        "Metric.TLabel",
        font=("Segoe UI", 20, "bold"),
        background=CARD,
        foreground=ACCENT,
    )
    style.configure("MetricCaption.TLabel", font=("Segoe UI", 9), background=CARD, foreground=MUTED)
    style.configure(
        "CompactMetric.TLabel",
        font=("Segoe UI", 10, "bold"),
        background=CARD,
        foreground=ACCENT,
    )
    style.configure("TButton", background=CONTROL, padding=(10, 5), bordercolor=LINE)
    style.map(
        "TButton",
        background=[("disabled", CARD), ("pressed", SELECT), ("active", HOVER)],
        foreground=[("disabled", DISABLED)],
        bordercolor=[("focus", ACCENT)],
    )
    style.configure(
        "Accent.TButton",
        background=PRIMARY,
        foreground=INK,
        padding=(15, 9),
        font=("Segoe UI", 10, "bold"),
        borderwidth=0,
    )
    style.map(
        "Accent.TButton",
        background=[("disabled", CARD), ("pressed", SELECT), ("active", PRIMARY_HOVER)],
        foreground=[("disabled", DISABLED)],
    )
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(
            name,
            fieldbackground=INPUT,
            foreground=INK,
            insertcolor=INK,
            bordercolor=LINE,
            background=CONTROL,
            arrowcolor=INK,
        )
        style.map(
            name,
            fieldbackground=[("disabled", CARD), ("readonly", INPUT)],
            foreground=[("disabled", DISABLED)],
            bordercolor=[("focus", ACCENT)],
            selectbackground=[("!focus", SELECT), ("focus", SELECT)],
            selectforeground=[("!focus", INK), ("focus", INK)],
            arrowcolor=[("disabled", DISABLED)],
        )
    style.configure("TNotebook", background=BG, borderwidth=0)
    # Keep active tabs larger than inactive tabs.
    style.configure("TNotebook.Tab", padding=(11, 5), font=("Segoe UI", 9))
    style.map(
        "TNotebook.Tab",
        padding=[("selected", (16, 9)), ("!selected", (11, 5))],
        font=[("selected", ("Segoe UI", 10, "bold")), ("!selected", ("Segoe UI", 9))],
        background=[("selected", CARD), ("active", HOVER), ("!selected", CONTROL)],
        foreground=[("selected", ACCENT), ("!selected", MUTED)],
    )
    style.configure(
        "Treeview",
        background=INPUT,
        fieldbackground=INPUT,
        foreground=INK,
        rowheight=28,
        bordercolor=LINE,
        relief="flat",
    )
    style.configure(
        "Treeview.Heading",
        background=CONTROL,
        foreground=INK,
        font=("Segoe UI", 10, "bold"),
    )
    style.map("Treeview.Heading", background=[("active", HOVER)])
    style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", INK)])
    for name in ("Horizontal.TScrollbar", "Vertical.TScrollbar"):
        style.configure(name, background=CONTROL, troughcolor=INPUT, arrowcolor=INK)
        style.map(name, background=[("pressed", SELECT), ("active", HOVER)])
    style.configure(
        "Horizontal.TProgressbar",
        background=PRIMARY_HOVER,
        troughcolor=INPUT,
        borderwidth=0,
    )
    style.configure("TSeparator", background=LINE)
    style.configure("TLabelframe", background=BG, bordercolor=LINE)
    style.configure("TLabelframe.Label", background=BG, foreground=INK)
    for name in ("TCheckbutton", "TRadiobutton"):
        style.configure(name, background=CARD, indicatorcolor=INPUT, indicatorbackground=INPUT)
        style.map(
            name,
            background=[("active", CARD)],
            indicatorcolor=[
                ("disabled", CONTROL),
                ("selected", PRIMARY_HOVER),
                ("!selected", INPUT),
            ],
            indicatorbackground=[
                ("disabled", CONTROL),
                ("selected", PRIMARY_HOVER),
                ("!selected", INPUT),
            ],
        )


def section(parent, title):
    f = ttk.Frame(parent, style="Card.TFrame", padding=14)
    ttk.Label(f, text=title, style="Section.TLabel").pack(anchor="w", pady=(0, 10))
    return f


def tree(parent, columns, widths, height=10):
    holder, t = scroll_tree(
        parent, columns=columns, show="headings", height=height, selectmode="browse"
    )
    holder.configure(style="Card.TFrame")
    for col, w in zip(columns, widths, strict=True):
        t.heading(col, text=col)
        t.column(col, width=w, minwidth=45, stretch=False)
    return holder, t


def clear_tree(t):
    t.delete(*t.get_children())


def text_widget(parent, height=6):
    return scroll_text(
        parent,
        height=height,
        width=1,
        wrap="word",
        background=CARD,
        foreground=INK,
        relief="flat",
        padx=10,
        pady=8,
        font=("Segoe UI", 10),
        insertbackground=INK,
    )


def set_text(t, value):
    t.configure(state="normal")
    t.delete("1.0", "end")
    t.insert("1.0", value)
    t.configure(state="disabled")


def load_gui_config():
    cfg = json.loads(config_file("config.json", ROOT).read_text(encoding="utf-8"))
    cfg.setdefault("raid_helper", {})
    for key, default in SIGNUP_WEIGHTS.values():
        cfg.setdefault("weights", {}).setdefault(key, default)
    cfg["raids"].setdefault(raid_types.ONYXIA, raid_types.onyxia_rules())
    from raid_attendance import ROTATION_WEIGHTS

    for key, default in ROTATION_WEIGHTS.items():
        cfg["weights"].setdefault(key, default)
    return cfg


def startup_event_refs():
    # Private testing fixture. Deployment build kits never include this file.
    path = ROOT / "dev" / "dev_raid_events.json"
    if not path.is_file():
        return []
    refs = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(refs, list)
        or len(refs) > MAX_EVENTS
        or any(not isinstance(ref, str) or not ref.strip() for ref in refs)
    ):
        raise ValueError("dev_raid_events.json must contain up to 14 nonempty event references.")
    return refs


class RaidApp:
    def __init__(self, root):
        self.root = root
        self.cfg = load_gui_config()
        self.recruits = []
        self.result = None
        self.team_base = None  # signups loaded for Team rosters without a schedule
        self.last_changes = (
            None  # (cfg, {label: roster}, from label, to label) of the last team load
        )
        self.team_loaded = self.team_failed = None  # what to do after a signup load
        self.team_fresh = False  # the current load delivered its signups
        self.reported_errors = set()
        self.roster_baseline = None
        self.process = None
        self.tmp = None
        self.messages = queue.Queue()
        self.started = 0
        self.cancelled = False
        self.run_id = 0
        self.running = False
        self.raid_choices = {}  # {event id: raid type} picked for unclear events
        self.new_raid_choices = []
        self.raid_question = None
        self.last_successful_request = None
        self.pending_request = None
        self.last_error = ""
        self.wcl_week_signups = None
        self.profile_store = None
        self.profile_error = ""
        try:
            self.profile_store = ProfileStore()
        except (OSError, ValueError) as e:
            self.profile_error = str(e)
        root.title("Raid Builder")
        # Fit the initial client area to the screen instead of assuming 820
        # vertical pixels are always available (e.g. laptops or DPI scaling).
        self.layout_scale = max(1.0, float(root.tk.call("tk", "scaling")) / 1.5)
        fit_window(root, (1240, 820), (970, round(540 * self.layout_scale)))
        configure_style(root)
        main = ttk.Frame(root, padding=(20, 16))
        self.main_frame = main
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)
        top = ttk.Frame(main)
        self.hero_header = top
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="Raid Builder", style="Hero.TLabel").pack(side="left")
        ttk.Label(
            top,
            text="Tuesday–Monday lockout  •  Barrow Deeps + Hyjal Summit + Onyxia",
            style="Muted.TLabel",
        ).pack(side="right", anchor="s")
        # Keep the controls and progress strip outside the notebook. Only
        # the notebook's row grows or shrinks when the window is resized.
        self.build_run_controls(main)
        met = ttk.Frame(main)
        self.summary_cards = met
        met.grid(row=2, column=0, sticky="ew", pady=(10, 12))
        self.metrics = {}
        for i, (key, title) in enumerate(
            [
                ("raids", "Raids scheduled"),
                ("filled", "Seats filled"),
                ("signed_up", "Players signed up"),
                ("raid_counts", "Players rostered in 1 / 2 / 3 raids"),
            ]
        ):
            f = ttk.Frame(met, style="Card.TFrame", padding=(14, 9))
            f.grid(row=0, column=i, sticky="nsew", padx=(0, 8 if i < 3 else 0))
            met.columnconfigure(i, weight=1)
            v = tk.StringVar(value="—")
            self.metrics[key] = v
            ttk.Label(f, textvariable=v, style="Metric.TLabel").pack(anchor="w")
            ttk.Label(f, text=title, style="MetricCaption.TLabel").pack(anchor="w")
        # At short heights the full-size header and cards consume almost
        # half the client area. Keep the same four values in a single row.
        self.summary_compact = ttk.Frame(main)
        for i, (key, title) in enumerate(
            (
                ("raids", "Raids"),
                ("filled", "Seats"),
                ("signed_up", "Signed up"),
                ("raid_counts", "In 1 / 2 / 3 raids"),
            )
        ):
            f = ttk.Frame(self.summary_compact, style="Card.TFrame", padding=(8, 3))
            f.grid(row=0, column=i, sticky="ew", padx=(0, 6 if i < 3 else 0))
            self.summary_compact.columnconfigure(i, weight=1)
            ttk.Label(f, text=title, style="MetricCaption.TLabel").pack(side="left", padx=(0, 6))
            ttk.Label(f, textvariable=self.metrics[key], style="CompactMetric.TLabel").pack(
                side="left"
            )
        self.compact_layout = False
        self.tabs = ttk.Notebook(main)
        self.tabs.grid(row=3, column=0, sticky="nsew")
        self.setup = ttk.Frame(self.tabs, padding=10)
        self.rosters = ttk.Frame(self.tabs, padding=10)
        self.player_management = ttk.Frame(self.tabs, padding=10)
        self.settings = ttk.Frame(self.tabs, padding=10)
        for f, name in [
            (self.setup, "Setup"),
            (self.rosters, "Raid rosters"),
            (self.player_management, "Player Management"),
            (self.settings, "Settings"),
        ]:
            self.tabs.add(f, text=name)
        self.build_setup()
        self.build_settings()
        self.build_player_management()
        self.build_rosters()
        self.build_result_windows()
        root.bind("<Configure>", self.resize_main_layout, add="+")
        root.bind("<Destroy>", self.stop_polling, add="+")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_job = self.root.after(120, self.poll)

    def stop_polling(self, event):
        if event.widget is self.root and self.poll_job is not None:
            self.root.after_cancel(self.poll_job)
            self.poll_job = None

    def resize_main_layout(self, event):
        if event.widget is not self.root:
            return
        compact = event.height < round(700 * self.layout_scale)
        if compact == self.compact_layout:
            return
        self.compact_layout = compact
        if compact:
            self.hero_header.grid_remove()
            self.summary_cards.grid_remove()
            self.summary_compact.grid(row=2, column=0, sticky="ew", pady=(4, 6))
            self.main_frame.configure(padding=(12, 8))
        else:
            self.summary_compact.grid_remove()
            self.hero_header.grid()
            self.summary_cards.grid()
            self.main_frame.configure(padding=(20, 16))

    def build_run_controls(self, parent):
        self.run_controls = ttk.Frame(parent, padding=(0, 8, 0, 0))
        self.run_controls.grid(row=1, column=0, sticky="ew")
        self.run_controls.columnconfigure(3, weight=1)
        self.run_button = ttk.Button(
            self.run_controls,
            text="Build raid schedule",
            style="Accent.TButton",
            command=self.start,
        )
        self.run_button.grid(row=0, column=0, sticky="w")
        self.cancel_button = ttk.Button(
            self.run_controls, text="Cancel run", command=self.cancel, state="disabled"
        )
        self.cancel_button.grid(row=0, column=1, padx=(8, 12), sticky="w")
        self.reset_week_button = ttk.Button(
            self.run_controls, text="Reset raid week", command=self.reset_raid_week
        )
        self.reset_week_button.grid(row=0, column=2, padx=(0, 12), sticky="w")
        self.progress = ttk.Progressbar(self.run_controls, mode="indeterminate", length=150)
        self.progress.grid(row=0, column=3, sticky="ew")
        self.progress.grid_remove()  # Keep its layout, but hide while idle.
        self.timer = tk.StringVar(value="00:00")
        ttk.Label(
            self.run_controls,
            textvariable=self.timer,
            width=9,
            anchor="e",
            style="Muted.TLabel",
        ).grid(row=0, column=4, padx=(8, 0), sticky="e")
        self.status = tk.StringVar(value="Ready. Enter signup sources, then build raids.")
        # A long worker message must wrap below, never push the progress
        # bar or time label off the right edge.
        self.status_label = ttk.Label(
            self.run_controls,
            textvariable=self.status,
            style="Muted.TLabel",
            width=1,
            anchor="w",
            justify="left",
        )
        self.status_label.grid(row=1, column=0, columnspan=5, sticky="ew", pady=(5, 0))
        self.run_controls.bind(
            "<Configure>",
            lambda e: self.status_label.configure(wraplength=max(1, e.width)),
        )

    def build_onyxia_options(self, body):
        panel = section(body, "Onyxia")
        self.onyxia_splits = tk.BooleanVar(value=False)
        self.onyxia_raiders = tk.StringVar(value=str(raid_types.DEFAULT_SPLIT))
        row = ttk.Frame(panel, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Checkbutton(row, text="Splits", variable=self.onyxia_splits).pack(side="left")
        ttk.Label(row, text="# of Raiders", style="Card.TLabel").pack(side="left", padx=(18, 6))
        self.onyxia_raiders_entry = ttk.Entry(
            row, textvariable=self.onyxia_raiders, width=5, state="disabled"
        )
        self.onyxia_raiders_entry.pack(side="left")

        def update(*_):
            self.onyxia_raiders_entry.configure(
                state="normal" if self.onyxia_splits.get() else "disabled"
            )
            if hasattr(self, "calculate_buttons"):
                self.update_calculate_button()

        for var in (self.onyxia_splits, self.onyxia_raiders):
            var.trace_add("write", update)
        ttk.Label(
            panel,
            text="Normally one 40-player raid. With Splits, as many full groups of this size as the signups can fill (at least 2 tanks and 4 healers each).",
            style="Card.TLabel",
            foreground=MUTED,
            wraplength=650,
        ).pack(anchor="w", pady=(6, 0))
        return panel

    def build_setup(self):
        self.setup_scroll, body = scrollable_form(self.setup)
        self.setup_scroll.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        source = section(body, "Signup sources")
        source.grid(row=0, column=0, sticky="nsew", pady=(0, 10))
        self.events_frame = ttk.Frame(source, style="Card.TFrame")
        self.events_frame.pack(fill="both", expand=True, pady=(10, 0))
        ttk.Label(
            self.events_frame,
            text="One event link, event ID or saved JSON path per line.",
            style="Card.TLabel",
            wraplength=480,
        ).pack(anchor="w")
        box, self.event_text = text_widget(self.events_frame, 5)
        box.pack(fill="both", expand=True, pady=6)
        self.event_text.insert("1.0", "\n".join(startup_event_refs()))
        # Allow edits to the event entry widget; use a visible border to show it is editable.
        self.event_text.configure(relief="solid", borderwidth=1)
        r = ttk.Frame(self.events_frame, style="Card.TFrame")
        r.pack(fill="x")
        ttk.Button(r, text="Clear", command=self.clear_events).pack(side="left")
        self.refresh_signups_button = ttk.Button(
            r, text="Refresh signups", command=self.refresh_signups, state="disabled"
        )
        self.refresh_signups_button.pack(side="left", padx=(6, 0))
        # Switched off until it has been tried with a real server key: set
        # raid_helper.find_raids_enabled in config.json.
        self.find_raids_button = ttk.Button(
            r,
            text="Find this week's raids…",
            command=self.find_raids,
            state="normal"
            if self.cfg["raid_helper"].get("find_raids_enabled", False) is True
            else "disabled",
        )
        self.find_raids_button.pack(side="left", padx=(6, 0))
        ttk.Label(
            self.events_frame,
            text="Enter the events for one Tuesday–Monday raid week. A raid can be on any day.",
            style="Card.TLabel",
            wraplength=480,
            foreground=MUTED,
        ).pack(anchor="w", pady=(7, 0))
        self.bench_rotation_enabled = tk.BooleanVar(
            value=self.cfg.get("bench_rotation_enabled", False)
        )
        ttk.Checkbutton(
            body,
            text="Use bench rotation",
            variable=self.bench_rotation_enabled,
            command=lambda: self.update_calculate_button(),
        ).grid(row=1, column=0, sticky="w", pady=(0, 10))
        self.build_onyxia_options(body).grid(row=2, column=0, sticky="ew", pady=(0, 10))
        parse_panel = section(body, "Parse Night")
        parse_panel.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        self.parse_enabled = tk.BooleanVar(value=False)
        self.parse_targets = {
            raid_types.base_name(rc) + (" — Raid 1" if t == "10" else ""): t
            for t, rc in self.cfg["raids"].items()
            if t in parse.ZONES
        }
        self.parse_nights = {
            "First night it runs": raid_types.ANY_NIGHT,
            **{day: n for n, day in raid_types.night_keys(self.cfg).items()},
        }
        defaults = self.cfg.get("parse_night", {})
        default_target = next(
            (label for label, t in self.parse_targets.items() if t == defaults.get("raid_type")),
            next(iter(self.parse_targets), ""),
        )
        self.parse_night = tk.StringVar(value=next(iter(self.parse_nights)))
        self.parse_target = tk.StringVar(value=default_target)
        self.parse_metric = tk.StringVar(value=defaults.get("metric", "median"))
        self.parse_weight = tk.StringVar(value=str(defaults.get("weight", parse.DEFAULT_WEIGHT)))
        ttk.Checkbutton(
            parse_panel,
            text="Build one high-performance raid using saved Warcraft Logs parses",
            variable=self.parse_enabled,
        ).pack(anchor="w")
        options = ttk.Frame(parse_panel, style="Card.TFrame")
        options.pack(fill="x", pady=(5, 0))
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text="Target raid", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        target = ttk.Combobox(
            options,
            textvariable=self.parse_target,
            values=list(self.parse_targets),
            state="disabled",
            width=24,
        )
        target.grid(row=0, column=1, sticky="ew")
        ttk.Label(options, text="Night", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=(4, 0)
        )
        night = ttk.Combobox(
            options,
            textvariable=self.parse_night,
            values=list(self.parse_nights),
            state="disabled",
            width=24,
        )
        night.grid(row=1, column=1, sticky="ew", pady=(4, 0))

        def update_parse_controls(*_):
            for box in (target, night):
                box.configure(state="readonly" if self.parse_enabled.get() else "disabled")
            if hasattr(self, "calculate_buttons"):
                self.update_calculate_button()

        for var in (
            self.parse_enabled,
            self.parse_target,
            self.parse_night,
            self.parse_metric,
            self.parse_weight,
        ):
            var.trace_add("write", update_parse_controls)
        ttk.Label(
            parse_panel,
            text="Uses saved scores only. Missing or unmatched offspec parses count as 50; raid and attendance safeguards still apply.",
            style="Card.TLabel",
            foreground=MUTED,
            wraplength=650,
        ).pack(anchor="w", pady=(6, 0))
        recruits = section(body, "PUGs (optional)")
        recruits.grid(row=4, column=0, sticky="nsew")
        ttk.Label(
            recruits,
            text="Model potential PUGs without changing the signup sheets. Choose their class, role and exact raid availability.",
            style="Card.TLabel",
            foreground=MUTED,
            wraplength=850,
        ).pack(anchor="w", pady=(0, 6))
        holder, self.recruit_tree = tree(
            recruits,
            ["Name", "Role", "Class / spec", "Availability"],
            [155, 90, 185, 430],
            height=4,
        )
        holder.pack(fill="x")
        tools = ttk.Frame(recruits, style="Card.TFrame")
        tools.pack(fill="x", pady=(8, 0))
        ttk.Button(tools, text="Add PUG…", command=self.add_recruit).pack(side="left")
        self.calculate_buttons = {}
        for raid_type in raid_types.core_types(self.cfg["raids"]):
            name = raid_types.base_name(self.cfg["raids"][raid_type]).split()[0]
            button = ttk.Button(
                tools,
                text=f"1 additional {name}",
                command=lambda t=raid_type: self.calculate_recruits(t),
                state="disabled",
            )
            button.pack(side="left", padx=(6, 0))
            self.calculate_buttons[raid_type] = button
        ttk.Button(tools, text="Remove selected", command=self.remove_recruit).pack(
            side="left", padx=(6, 0)
        )
        ttk.Label(
            recruits,
            text="Signups are read-only; no Raid-Helper changes are posted.",
            style="Card.TLabel",
            foreground=MUTED,
        ).pack(anchor="w", pady=(8, 0))

    def build_player_management(self):
        self.management_scroll, body = scrollable_form(self.player_management, horizontal=False)
        self.management_scroll.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        for i, (label, description, command) in enumerate(
            (
                (
                    "Player profiles…",
                    "Manage player identities, saved offspecs, notes and roster priority.",
                    self.open_profiles,
                ),
                (
                    "Warcraft Logs parses…",
                    "Link characters and refresh saved parse scores for Parse Night.",
                    self.open_wcl,
                ),
                (
                    "Player relationships…",
                    "Manage preferences for players who like to raid together or separately.",
                    self.open_relationships,
                ),
                (
                    "Attendance history…",
                    "Review exported attendance by raid night and roster.",
                    self.open_attendance,
                ),
            )
        ):
            card = ttk.Frame(body, style="Card.TFrame", padding=(8, 5))
            card.grid(row=i, column=0, sticky="ew", pady=(0, 4))
            card.columnconfigure(1, weight=1)
            ttk.Button(card, text=label, command=command, width=24).grid(
                row=0, column=0, sticky="w", padx=(0, 10)
            )
            wrap_label(
                ttk.Label(
                    card,
                    text=description,
                    style="Card.TLabel",
                    foreground=MUTED,
                    wraplength=280,
                )
            ).grid(row=0, column=1, sticky="ew")

    def build_settings(self):
        self.settings_scroll, body = scrollable_form(self.settings)
        self.settings_scroll.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        signups = section(body, "Signup options")
        signups.grid(row=0, column=0, sticky="new", padx=(0, 10), pady=(0, 10))
        self.tentative = tk.BooleanVar(value=True)
        self.cross_role = tk.BooleanVar(value=self.cfg.get("allow_cross_role", True))
        self.use_profiles = tk.BooleanVar(value=True)
        ttk.Checkbutton(signups, text="Include tentative signups", variable=self.tentative).pack(
            anchor="w", pady=3
        )
        ttk.Checkbutton(
            signups,
            text="Allow demonstrated tank / healer roles when necessary",
            variable=self.cross_role,
        ).pack(anchor="w", pady=3)
        ttk.Checkbutton(
            signups, text="Use confirmed saved offspecs", variable=self.use_profiles
        ).pack(anchor="w", pady=3)
        settings = section(body, "Optimizer settings")
        settings.grid(row=1, column=0, sticky="new", padx=(0, 10), pady=(0, 10))
        self.minutes = tk.StringVar(value=str(self.cfg["solver"]["time_limit_seconds"] // 60))
        self.patience = tk.StringVar(
            value=str(self.cfg["solver"]["early_stop"]["patience_seconds"])
        )
        self.improvement = tk.StringVar(
            value=str(self.cfg["solver"]["early_stop"]["minimum_improvement_points"])
        )
        self.adaptive = tk.BooleanVar(value=self.cfg["solver"]["early_stop"]["enabled"])
        for label, var, unit in [
            ("Maximum time per pass", self.minutes, "min"),
            ("Patience without meaningful gain", self.patience, "sec"),
            ("Meaningful improvement", self.improvement, "pts"),
        ]:
            f = ttk.Frame(settings, style="Card.TFrame")
            f.pack(fill="x", pady=4)
            ttk.Label(f, text=label, style="Card.TLabel").pack(side="left")
            ttk.Label(f, text=unit, style="Card.TLabel").pack(side="right")
            ttk.Entry(f, textvariable=var, width=7, justify="right").pack(side="right", padx=5)
        ttk.Checkbutton(settings, text="Adaptive early stopping", variable=self.adaptive).pack(
            anchor="w", pady=8
        )
        self.relationship_enabled = tk.BooleanVar(
            value=self.cfg.get("relationships", {}).get("enabled", True)
        )
        self.relationship_budget = tk.StringVar(
            value=str(self.cfg.get("relationships", {}).get("max_score_loss", 40))
        )
        ttk.Checkbutton(
            settings,
            text="Apply player relationship preferences",
            variable=self.relationship_enabled,
        ).pack(anchor="w")
        f = ttk.Frame(settings, style="Card.TFrame")
        f.pack(fill="x", pady=4)
        ttk.Label(f, text="Maximum relationship score loss", style="Card.TLabel").pack(side="left")
        ttk.Label(f, text="pts", style="Card.TLabel").pack(side="right")
        ttk.Entry(f, textvariable=self.relationship_budget, width=7, justify="right").pack(
            side="right", padx=5
        )
        ttk.Label(
            settings,
            text="Two normal passes, then an optional relationship pass (up to 30 seconds). Settings apply to builds in this session.",
            style="Card.TLabel",
            foreground=MUTED,
            wraplength=320,
        ).pack(anchor="w")
        parse_settings = section(body, "Parse Night settings")
        parse_settings.grid(row=2, column=0, sticky="new", padx=(0, 10), pady=(0, 10))
        options = ttk.Frame(parse_settings, style="Card.TFrame")
        options.pack(fill="x")
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text="Parse metric", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", pady=3, padx=(0, 8)
        )
        ttk.Combobox(
            options,
            textvariable=self.parse_metric,
            values=("median", "best"),
            state="readonly",
            width=12,
        ).grid(row=0, column=1, sticky="w", pady=3)
        ttk.Label(options, text="Points per percentile", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 8)
        )
        ttk.Entry(options, textvariable=self.parse_weight, width=8).grid(
            row=1, column=1, sticky="w"
        )
        weights = section(body, "Scoring weights")
        weights.grid(row=0, column=1, rowspan=3, sticky="new", pady=(0, 10))
        self.weight_fields = {}
        for key, value in self.cfg["weights"].items():
            field = ttk.Frame(weights, style="Card.TFrame")
            field.pack(fill="x", pady=3)
            self.weight_fields[key] = tk.StringVar(value=str(value))
            ttk.Entry(field, textvariable=self.weight_fields[key], width=10, justify="right").pack(
                side="right", padx=(6, 0)
            )
            ttk.Label(field, text=WEIGHT_LABELS.get(key, key), style="Card.TLabel").pack(
                side="left"
            )
        self.weights_apply = ttk.Button(
            weights, text="Apply scoring weights", command=self.apply_weights
        )
        self.weights_apply.pack(anchor="e", pady=(10, 0))
        self.weights_status = tk.StringVar(value="Apply changes before building a schedule.")
        wrap_label(
            ttk.Label(
                weights,
                textvariable=self.weights_status,
                style="Card.TLabel",
                foreground=MUTED,
            )
        ).pack(fill="x", pady=(5, 0))
        for var in self.weight_fields.values():
            var.trace_add(
                "write",
                lambda *_: self.weights_status.set(
                    "Unapplied changes — click Apply scoring weights."
                ),
            )

    def apply_weights(self):
        try:
            values = {key: int(var.get()) for key, var in self.weight_fields.items()}
            if any(v < 0 or v > 1000000 for v in values.values()):
                raise ValueError()
        except ValueError:
            messagebox.showerror(
                "Invalid weights",
                "Use whole numbers between 0 and 1,000,000.",
                parent=self.root,
            )
            return
        self.cfg["weights"] = values
        self.weights_status.set("Scoring weights applied.")
        self.update_calculate_button()

    def open_attendance(self):
        from raid_attendance_ui import AttendanceDialog

        AttendanceDialog(self)

    def open_profiles(self):
        if self.running:
            messagebox.showinfo(
                "Solver running",
                "Wait for the current run to finish before editing player profiles.",
                parent=self.root,
            )
            return
        if self.profile_store is None:
            messagebox.showerror(
                "Player profiles unavailable",
                self.profile_error + "\nThe existing file will not be overwritten.",
                parent=self.root,
            )
            return
        from player_profiles_ui import ProfilesDialog

        ProfilesDialog(self)

    def add_raid_choices(self, cfg):
        """Tell the signup import which raids the officer picked for unclear events."""
        overrides = cfg["raid_helper"].setdefault("overrides", {})
        for event_id, raid_type in self.raid_choices.items():
            overrides[event_id] = {**overrides.get(event_id, {}), "raid": raid_type}

    def ask_raids(self, events):
        """Ask which raid each event is for, then run the same request again.

        Returns False if the officer cancelled or it could not be started again.
        """
        from raid_choice_ui import ask_raids

        choices = ask_raids(self.root, events, self.cfg["raids"])
        if choices is None:
            self.status.set("Cancelled: no raid was chosen. Previous results are retained.")
            return False
        self.raid_choices.update(choices)
        self.new_raid_choices = list(choices)
        request = copy.deepcopy(self.pending_request)
        self.add_raid_choices(request["config"])
        return self.launch_worker(request) is not False

    def wcl_signup_request(self):
        cfg = copy.deepcopy(self.cfg)
        self.add_raid_choices(cfg)
        cfg["raid_helper"]["tentative"] = "include" if self.tentative.get() else "exclude"
        refs = [
            line.strip() for line in self.event_text.get("1.0", "end").splitlines() if line.strip()
        ]
        return dict(
            operation="load_wcl_signups",
            config=cfg,
            events=refs,
        )

    def open_wcl(self):
        if self.running:
            messagebox.showinfo(
                "Operation running",
                "Wait for the current operation to finish.",
                parent=self.root,
            )
            return
        if self.profile_store is None:
            messagebox.showerror(
                "Player profiles unavailable", self.profile_error, parent=self.root
            )
            return
        req = self.wcl_signup_request()
        if self.wcl_week_signups is not None:
            data, loaded_request = self.wcl_week_signups
            if req != loaded_request:
                messagebox.showinfo(
                    "Weekly signup snapshot",
                    "Warcraft Logs is using the first signup load for this raid week. To load different signup sources or eligibility settings, use Reset raid week first.",
                    parent=self.root,
                )
            from raid_wcl_ui import WCLDialog

            self.status.set(
                "Using cached weekly signups for Warcraft Logs. No signup requests sent."
            )
            WCLDialog(
                self,
                data,
                raid_types.for_events(loaded_request["config"], data.get("event_sources", {})),
            )
            return
        if not req["events"]:
            from raid_wcl_ui import WCLDialog

            WCLDialog(
                self,
                dict(profile_source=SOURCE, planning_rows=[]),
                req["config"],
                saved_only=True,
            )
            return
        if len(req["events"]) > MAX_EVENTS:
            messagebox.showerror(
                "Check setup",
                "Enter 1 to 14 Raid-Helper event links, IDs or JSON paths.",
                parent=self.root,
            )
            return
        self.launch_worker(req)

    def show_wcl_signups(self, data, req):
        if self.wcl_signup_request() != req:
            self.status.set("Setup changed. Signup load discarded; reopen Warcraft Logs parses.")
            return
        cfg = raid_types.for_events(req["config"], data.get("event_sources", {}))
        try:
            self.profile_store.observe(
                data["planning_rows"],
                data["profile_source"],
                cfg["nights"],
                cfg["raids"],
            )
        except (OSError, ValueError) as e:
            self.status.set("Could not save player profiles.")
            messagebox.showerror("Profiles not saved", str(e), parent=self.root)
            return
        from raid_wcl_ui import WCLDialog

        self.wcl_week_signups = (copy.deepcopy(data), copy.deepcopy(req))
        self.status.set("Signups loaded for Warcraft Logs. No schedule was built.")
        WCLDialog(self, data, cfg)

    def open_relationships(self):
        if self.running:
            messagebox.showinfo(
                "Solver running",
                "Wait for the current run to finish.",
                parent=self.root,
            )
            return
        if self.profile_store is None:
            messagebox.showerror(
                "Player profiles unavailable", self.profile_error, parent=self.root
            )
            return
        from player_relationships_ui import RelationshipsDialog

        RelationshipsDialog(self)

    def refresh_recruits(self):
        clear_tree(self.recruit_tree)
        for i, r in enumerate(self.recruits):
            availability = raid_types.availability_text(self.cfg, r["availability"])
            self.recruit_tree.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    r["name"],
                    r["role"].title(),
                    r["class"].title() + " / " + r["spec"].title(),
                    availability,
                ),
            )

    def unique_extra_name(self, name):
        base = name
        i = 2
        used = {r["name"].casefold() for r in self.recruits}
        while name.casefold() in used:
            name = f"{base} {i}"
            i += 1
        return name

    def can_calculate(self):
        if self.running or not self.result or not self.last_successful_request:
            return False
        if not self.result.get("planning_rows"):
            return False
        try:
            return self.request() == self.last_successful_request
        except (ValueError, OSError):
            return False

    def update_calculate_button(self):
        state = "normal" if self.can_calculate() else "disabled"
        for button in self.calculate_buttons.values():
            button.configure(state=state)

    def calculate_recruits(self, raid_type):
        if not self.can_calculate():
            messagebox.showinfo(
                "Build a schedule first",
                "Build a successful schedule with the current setup before calculating PUGs.",
                parent=self.root,
            )
            return
        req = copy.deepcopy(self.last_successful_request)
        req.update(
            operation="calculate_recruits",
            raid_type=raid_type,
            planning_rows=self.result["planning_rows"],
            rosters=self.result["rosters"],
            event_sources=self.result.get("event_sources", {}),
            planning_offspecs=self.result.get("planning_offspecs", {}),
            planning_low_priority_ids=self.result.get("planning_low_priority_ids", []),
        )
        self.launch_worker(req)

    def remove_recruit(self):
        sel = self.recruit_tree.selection()
        if sel:
            self.recruits.pop(int(sel[0]))
            self.refresh_recruits()

    def add_recruit(self):
        d = tk.Toplevel(self.root)
        d.title("Add PUG")
        d.transient(self.root)
        d.grab_set()
        fit_window(d, (470, 540), (340, 260))
        outer = ttk.Frame(d, padding=12)
        outer.pack(fill="both", expand=True)
        viewport, f = scrollable_form(outer, style="Card.TFrame", background=CARD)
        viewport.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        name = tk.StringVar(value=self.unique_extra_name("PUG"))
        role = tk.StringVar(value="Tank")
        spec = tk.StringVar()
        ttk.Label(f, text="Player name", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=name, width=30).grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(f, text="Role", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        roles = ttk.Combobox(f, textvariable=role, values=list(CLASSES), state="readonly")
        roles.grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(f, text="Class / spec", style="Card.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 12)
        )
        specs = ttk.Combobox(f, textvariable=spec, state="readonly")
        specs.grid(row=2, column=1, sticky="ew", pady=4)

        def refresh(_=None):
            values = [c + " / " + s for c, s in CLASSES[role.get()]]
            specs.configure(values=values)
            spec.set(values[0])

        refresh()
        roles.bind("<<ComboboxSelected>>", refresh)
        ttk.Label(f, text="Available raids", style="Section.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(12, 4)
        )
        checks, days = {}, {}
        for i, (t, rc) in enumerate(self.cfg["raids"].items()):
            checks[t] = tk.BooleanVar(value=t == "10")
            ttk.Checkbutton(f, text=raid_types.base_name(rc), variable=checks[t]).grid(
                row=4 + i // 2, column=i % 2, sticky="w", pady=4
            )
        ttk.Label(f, text="Available days", style="Section.TLabel").grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(12, 4)
        )
        for i, (n, day) in enumerate(raid_types.night_keys(self.cfg).items()):
            days[n] = tk.BooleanVar(value=True)
            ttk.Checkbutton(f, text=day, variable=days[n]).grid(
                row=9 + i // 2, column=i % 2, sticky="w", pady=2
            )

        def save():
            n = name.get().strip()
            nights = [n for n, v in days.items() if v.get()]
            if len(nights) == len(days):
                nights = [raid_types.ANY_NIGHT]
            avail = [f"{n}_{t}" for t, v in checks.items() if v.get() for n in nights]
            if not n or not avail or n.casefold() in {r["name"].casefold() for r in self.recruits}:
                messagebox.showerror(
                    "Invalid player",
                    "Enter a unique name and select at least one raid and day.",
                    parent=d,
                )
                return
            cls, sp = spec.get().split(" / ")
            self.recruits.append(
                dict(
                    name=n,
                    role=role.get().lower(),
                    **{"class": cls.lower()},
                    spec=sp.lower(),
                    availability=avail,
                )
            )
            self.refresh_recruits()
            d.destroy()

        footer = ttk.Frame(outer)
        ttk.Button(footer, text="Add PUG", style="Accent.TButton", command=save).pack(side="right")
        ttk.Button(footer, text="Cancel", command=d.destroy).pack(side="left")
        pin_footer(footer, viewport)

    def build_rosters(self):
        toolbar = ttk.Frame(self.rosters)
        toolbar.pack(fill="x", pady=(0, 8))
        self.edit_button = ttk.Button(
            toolbar,
            text="Edit raid rosters…",
            command=self.open_editor,
            state="disabled",
        )
        self.edit_button.pack(side="right")
        # Legacy editor is deliberately hidden from the primary action.
        self.editor_fallback = tk.Menu(self.root, tearoff=False)
        self.editor_fallback.add_command(
            label="Classic roster editor (backup)",
            command=lambda: self.open_editor(legacy=True),
        )
        self.edit_button.bind("<Button-3>", self.show_editor_fallback)
        self.root.bind("<Control-Shift-E>", lambda _: self.open_editor(legacy=True))
        self.discord_button = ttk.Button(
            toolbar,
            text="Discord export…",
            command=self.open_discord_export,
            state="disabled",
        )
        self.discord_button.pack(side="right", padx=6)
        self.player_schedule_button = ttk.Button(
            toolbar,
            text="Player schedule…",
            command=lambda: self.open_result_window("players"),
            state="disabled",
        )
        self.warning_button = ttk.Button(
            toolbar,
            text="Signup warnings…",
            command=lambda: self.open_result_window("signup_warnings"),
            state="disabled",
        )
        self.report_button = ttk.Button(
            toolbar,
            text="Full report…",
            command=lambda: self.open_result_window("report"),
            state="disabled",
        )
        self.team_button = ttk.Button(
            toolbar,
            text="Team rosters…",
            command=self.open_team,
        )
        for button in (
            self.player_schedule_button,
            self.warning_button,
            self.report_button,
            self.team_button,
        ):
            button.pack(side="left", padx=(0, 6))
        self.result_buttons = (
            self.player_schedule_button,
            self.warning_button,
            self.report_button,
        )
        self.refresh_roster_toolbar = wrap_button_bar(toolbar)
        pan = ttk.Panedwindow(self.rosters, orient="horizontal")
        pan.pack(fill="both", expand=True)
        left = section(pan, "Raids")
        right = ttk.Frame(pan)
        pan.add(left, weight=1)
        pan.add(right, weight=4)
        holder, self.raid_tree = tree(left, ["Raid", "Seats"], [210, 128], height=15)
        holder.pack(fill="both", expand=True)
        self.raid_tree.bind("<<TreeviewSelect>>", self.show_raid)
        self.raid_title = tk.StringVar(value="Build a schedule to view rosters.")
        wrap_label(
            ttk.Label(right, textvariable=self.raid_title, font=("Segoe UI", 14, "bold"))
        ).pack(fill="x", pady=(0, 5))
        self.raid_desc = tk.StringVar(value="")
        wrap_label(ttk.Label(right, textvariable=self.raid_desc, style="Muted.TLabel"), 730).pack(
            fill="x", pady=(0, 8)
        )
        self.raid_tabs = ttk.Notebook(right)
        self.raid_tabs.pack(fill="both", expand=True)
        roster = ttk.Frame(self.raid_tabs, padding=6)
        buffs = ttk.Frame(self.raid_tabs, padding=6)
        party_buffs = ttk.Frame(self.raid_tabs, padding=6)
        self.raid_tabs.add(roster, text="Parties")
        self.raid_tabs.add(party_buffs, text="Party buffs")
        self.raid_tabs.add(buffs, text="Buff breakdown")
        holder, self.party_tree = tree(
            roster,
            ["Group", "Player", "Role", "Class / spec", "Offspec"],
            [62, 190, 85, 180, 75],
            height=12,
        )
        holder.pack(fill="both", expand=True)
        self.party_tree.tag_configure("tank", background=TANK_ROW)
        self.party_tree.tag_configure("healer", background=HEALER_ROW)
        self.party_tree.tag_configure("dps", background=CARD)
        self.party_tree.tag_configure("vacant", background=VACANT_ROW)
        holder, self.party_buffs = text_widget(party_buffs, 4)
        holder.pack(fill="both", expand=True)
        set_text(self.party_buffs, "")
        holder, self.effect_tree = tree(
            buffs, ["Effect", "Type", "Covered", "Points"], [340, 65, 75, 70], height=15
        )
        holder.pack(fill="both", expand=True)

    def open_discord_export(self):
        if self.running or not self.result:
            return
        from raid_attendance import record_export
        from raid_discord_ui import DiscordExportDialog

        try:
            attendance = record_export(self.result)
        except (OSError, ValueError) as e:
            self.status.set("Discord export available, but attendance was not saved.")
            messagebox.showwarning("Attendance not saved", str(e), parent=self.root)
        else:
            if attendance:
                week, action = attendance
                self.status.set(f"Attendance {action} for lockout week {week}.")
        if not any(r["members"] for r in self.result["rosters"]):
            messagebox.showinfo(
                "No active raids",
                "There are no active raid rosters to export.",
                parent=self.root,
            )
            return
        selected = self.raid_tree.selection()
        DiscordExportDialog(self, int(selected[0]) if selected else None)

    def show_editor_fallback(self, event):
        if not self.edit_button.instate(["disabled"]):
            try:
                self.editor_fallback.tk_popup(event.x_root, event.y_root)
            finally:
                self.editor_fallback.grab_release()

    def refresh_signups(self):
        """Reload the signups from the Setup events and carry the current schedule over."""
        if self.running:
            return
        from raid_team_ui import refresh_signups

        refresh_signups(self)

    def team_context(self):
        """(result, request) for Team rosters: the built schedule, else loaded signups."""
        if self.result and self.last_successful_request and self.result["metrics"]["raids"]:
            return self.result, self.last_successful_request
        return self.team_base

    def load_team_signups(self, snapshot=None, done=None, failed=None):
        """Load signups without building a schedule.

        done() runs only when this load succeeded; failed() when it failed or was
        cancelled, so nobody goes on with signups left over from an earlier load.

        With a snapshot (the week.json of a shared roster) nothing is fetched and
        Setup needs no events; otherwise the Setup tab's events are read.
        """
        if self.running:
            return
        try:
            req = self.request(require_events=snapshot is None)
        except ValueError as e:
            messagebox.showerror("Check setup", str(e), parent=self.root)
            return
        req["operation"] = "load_team_signups"
        if snapshot is not None:
            req.update(
                events=[],
                recruits=[],
                snapshot=dict(rows=snapshot["signups"], event_sources=snapshot["events"]),
            )
        self.team_loaded, self.team_failed = done, failed
        if self.launch_worker(req) is False:
            self.team_loaded = self.team_failed = None
            if failed:
                failed()

    def open_team(self):
        if self.running:
            return
        try:
            from raid_team_ui import TeamDialog

            TeamDialog(self)
        except (ValueError, ImportError) as e:
            messagebox.showerror("Could not open team rosters", str(e), parent=self.root)

    def adopt_recruits(self, request):
        """Bring a loaded team roster's PUGs and Onyxia splits to Setup for a rebuild."""
        split = raid_types.onyxia_split(request["config"])
        self.onyxia_splits.set(split is not None)
        if split is not None:
            self.onyxia_raiders.set(str(split))
        have = {r["name"].casefold() for r in self.recruits}
        new = [r for r in request.get("recruits", []) if r["name"].casefold() not in have]
        if new:
            self.recruits.extend(copy.deepcopy(new))
            self.refresh_recruits()

    def open_editor(self, legacy=False, proposal=None, base=None):
        if self.running:
            return
        if base is None and (
            not self.result
            or not self.last_successful_request
            or not self.result["metrics"]["raids"]
        ):
            # Without a built schedule, a team proposal can still be opened on loaded signups.
            base = self.team_base if proposal else None
            if base is None:
                return
        try:
            if legacy:
                from raid_editor_ui import RosterEditorDialog

                RosterEditorDialog(self, proposal, base)
            else:
                from raid_visual_editor_ui import VisualRosterEditorDialog

                VisualRosterEditorDialog(self, proposal, base)
        except (ValueError, ImportError) as e:
            messagebox.showerror("Could not edit roster", str(e), parent=self.root)

    def build_result_windows(self):
        # Keep the views alive but withdrawn, so render/reset can update them
        # even when closed. Closing a window never discards the current result.
        self.result_windows = {}
        for name, title, builder, size in (
            ("players", "Player schedule", self.build_players, (1040, 560)),
            (
                "signup_warnings",
                "Signup warnings",
                self.build_signup_warnings,
                (850, 510),
            ),
            ("report", "Full report", self.build_report, (1000, 640)),
            (
                "comparison",
                "Roster comparison and explanations",
                self.build_comparison,
                (1000, 680),
            ),
        ):
            win = tk.Toplevel(self.root)
            win.withdraw()
            win.title(title)
            win.transient(self.root)
            fit_window(win, size, (540, 330))
            win.protocol("WM_DELETE_WINDOW", win.withdraw)
            win.bind("<Escape>", lambda _, w=win: w.withdraw())
            outer = ttk.Frame(win, padding=12)
            outer.pack(fill="both", expand=True)
            footer = ttk.Frame(outer)
            ttk.Button(footer, text="Close", command=win.withdraw).pack(side="right")
            footer.pack(side="bottom", fill="x", pady=(8, 0))
            body = ttk.Frame(outer)
            body.pack(fill="both", expand=True)
            setattr(self, name, body)
            self.result_windows[name] = win
            builder()

    def open_result_window(self, name):
        if self.running or self.result is None:
            return
        win = self.result_windows[name]
        if name == "comparison":
            self.render_comparison()
        show_window(win)

    def update_result_buttons(self):
        state = "normal" if not self.running and self.result is not None else "disabled"
        for button in self.result_buttons:
            button.configure(state=state)

    def build_players(self):
        f = ttk.Frame(self.players)
        f.pack(fill="x", pady=(0, 10))
        f.columnconfigure(1, weight=1)
        ttk.Label(f, text="Search player").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.search = tk.StringVar()
        ttk.Entry(f, textvariable=self.search, width=23).grid(row=0, column=1, sticky="ew", pady=3)
        self.filter = tk.StringVar(value="All players")
        ttk.Label(f, text="Filter").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Combobox(
            f,
            textvariable=self.filter,
            values=[
                "All players",
                "Both raids",
                "Eligible but only one / none",
                "Unplaced",
                "Signed up for Onyxia, not in it",
                "Unavailable",
                "Signup conflicts",
            ],
            state="readonly",
            width=29,
        ).grid(row=1, column=1, sticky="ew", pady=3)
        self.search.trace_add("write", lambda *_: self.show_players())
        self.filter.trace_add("write", lambda *_: self.show_players())
        holder, self.player_tree = tree(
            self.players,
            ["Player", *raid_types.WEEK, "Both"],
            [185, *[400] * 7, 85],
            height=16,
        )
        holder.pack(fill="both", expand=True)
        self.player_tree.tag_configure("both", background=HEALER_ROW)
        self.player_tree.tag_configure("unplaced", background=VACANT_ROW)

    def build_signup_warnings(self):
        ttk.Label(self.signup_warnings, text="Signup review", font=("Segoe UI", 14, "bold")).pack(
            anchor="w", pady=(0, 5)
        )
        wrap_label(
            ttk.Label(
                self.signup_warnings,
                text="Valid signups are retained when a player marks another raid that night ABSENT. Review any conflicts and import warnings below.",
                style="Muted.TLabel",
            ),
            850,
        ).pack(fill="x", pady=(0, 10))
        holder, self.signup_warning_text = text_widget(self.signup_warnings, 18)
        holder.pack(fill="both", expand=True)
        set_text(self.signup_warning_text, "Build a raid schedule to review signup warnings.")

    def render_signup_warnings(self):
        warnings = list(self.result.get("warnings", []))
        warnings.extend(
            f"{p['name']}: {w}" for p in self.result["players"] for w in p.get("warnings", [])
        )
        self.warning_button.configure(
            text=f"Signup warnings ({len(warnings)})…" if warnings else "Signup warnings…"
        )
        self.refresh_roster_toolbar()
        set_text(
            self.signup_warning_text,
            "\n\n".join(warnings) if warnings else "No signup warnings.",
        )
        return len(warnings)

    def build_report(self):
        f = ttk.Frame(self.report)
        f.pack(fill="x", pady=(0, 8))
        ttk.Button(f, text="Save text report…", command=self.export_report).pack(side="right")
        ttk.Button(f, text="Copy report", command=self.copy_report).pack(side="right", padx=8)
        holder, self.report_text = text_widget(self.report, 18)
        holder.pack(fill="both", expand=True)
        self.report_mode = tk.StringVar(value="Readable report")
        mode = ttk.Combobox(
            f,
            textvariable=self.report_mode,
            state="readonly",
            width=19,
            values=("Readable report", "Technical details"),
        )
        mode.pack(side="left")
        mode.bind("<<ComboboxSelected>>", lambda _: self.render_report())
        wrap_button_bar(f)
        self.report_text.tag_configure(
            "heading", font=("Segoe UI", 12, "bold"), spacing1=10, spacing3=4
        )
        set_text(self.report_text, "Build a raid schedule to generate the complete report.")

    def report_content(self):
        if self.report_mode.get() == "Technical details":
            return self.result["report"]
        return reporting.readable_report(self.result)

    def render_report(self):
        if self.result is not None:
            self.render_readable_text(self.report_text, self.report_content())

    @staticmethod
    def render_readable_text(widget, content):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        for line, value in enumerate(content.splitlines(), 1):
            if value.isupper() and len(value) < 70 and any(c.isalpha() for c in value):
                widget.tag_add("heading", f"{line}.0", f"{line}.end")
        widget.configure(state="disabled")
        widget.yview_moveto(0)

    def build_comparison(self):
        bar = ttk.Frame(self.comparison)
        bar.pack(fill="x", pady=(0, 6))
        self.baseline_status = tk.StringVar(value="No baseline saved")
        ttk.Label(self.comparison, textvariable=self.baseline_status).pack(anchor="w", pady=(0, 6))
        self.save_baseline_button = ttk.Button(
            bar, text="Save current as baseline", command=self.save_baseline
        )
        self.save_baseline_button.pack(side="left")
        self.clear_baseline_button = ttk.Button(
            bar, text="Clear baseline", command=self.clear_baseline, state="disabled"
        )
        self.clear_baseline_button.pack(side="left", padx=6)
        ttk.Button(bar, text="Copy comparison", command=self.copy_comparison).pack(side="right")
        wrap_button_bar(bar)
        holder, self.comparison_text = text_widget(self.comparison, 18)
        holder.pack(fill="both", expand=True)
        self.comparison_text.tag_configure(
            "heading", font=("Segoe UI", 12, "bold"), spacing1=10, spacing3=4
        )
        set_text(self.comparison_text, "Build a schedule to review player placement.")

    def save_baseline(self):
        if self.running or self.result is None:
            return
        if self.roster_baseline is not None and not messagebox.askyesno(
            "Replace baseline",
            "Replace the saved baseline with the current schedule?",
            parent=self.result_windows["comparison"],
        ):
            return
        self.roster_baseline = copy.deepcopy(self.result)
        self.render_comparison()

    def clear_baseline(self):
        if self.running:
            return
        self.roster_baseline = None
        self.render_comparison()

    def render_comparison(self):
        baseline = self.roster_baseline
        self.baseline_status.set(
            f"Baseline saved: {baseline['metrics']['raids']} raids, {baseline['metrics']['filled']} seats (this week only)"
            if baseline is not None
            else "No baseline saved — review current placement below."
        )
        state = "normal" if not self.running and self.result is not None else "disabled"
        self.save_baseline_button.configure(state=state)
        self.clear_baseline_button.configure(state=state if baseline is not None else "disabled")
        if self.result is not None:
            self.render_readable_text(
                self.comparison_text, reporting.comparison_report(baseline, self.result)
            )
        else:
            set_text(self.comparison_text, "Build a schedule to review player placement.")

    def copy_comparison(self):
        if self.result is not None and not self.running:
            self.root.clipboard_clear()
            self.root.clipboard_append(
                reporting.comparison_report(self.roster_baseline, self.result)
            )

    def clear_events(self):
        self.event_text.delete("1.0", "end")
        self.raid_choices = {}

    def find_raids(self):
        from raid_helper_find_ui import FindRaidsDialog

        FindRaidsDialog(self, MAX_EVENTS)

    def use_events(self, refs):
        """Replace the signup sources with these events."""
        self.clear_events()
        self.event_text.insert("1.0", "\n".join(refs))
        self.update_calculate_button()
        self.status.set(f"{len(refs)} event(s) added. Click Build raid schedule.")

    def reset_raid_week(self):
        """Clear the current week's inputs/results without changing saved profiles or settings."""
        if self.running:
            return
        if not messagebox.askyesno(
            "Reset raid week",
            "Clear this week's signup sources, PUGs, schedules, edits, comparisons and warnings?\n\n"
            "The Warcraft Logs weekly signup snapshot will also be cleared.\n\n"
            "Player profiles, relationships, optimizer settings, attendance history and saved exports will be kept.",
            parent=self.root,
        ):
            return

        # Invalidate any messages left over from the previous worker.
        self.run_id += 1
        self.messages = queue.Queue()
        self.result = None
        self.team_base = None
        self.last_changes = None
        self.roster_baseline = None
        self.last_successful_request = None
        self.pending_request = None
        self.wcl_week_signups = None
        self.wcl_loaded = None
        self.last_error = ""
        self.cancelled = False
        self.started = 0
        self.clear_events()
        self.recruits.clear()
        self.refresh_recruits()
        self.onyxia_splits.set(False)
        for value in self.metrics.values():
            value.set("—")
        for widget in (
            self.raid_tree,
            self.party_tree,
            self.effect_tree,
            self.player_tree,
        ):
            clear_tree(widget)
        self.raid_title.set("Build a schedule to view rosters.")
        self.raid_desc.set("")
        set_text(self.party_buffs, "")
        self.raid_tabs.select(0)
        self.search.set("")
        self.filter.set("All players")
        self.warning_button.configure(text="Signup warnings…")
        self.refresh_roster_toolbar()
        for win in self.result_windows.values():
            win.withdraw()
        self.update_result_buttons()
        set_text(self.signup_warning_text, "Build a raid schedule to review signup warnings.")
        set_text(self.report_text, "Build a raid schedule to generate the complete report.")
        self.render_comparison()
        self.report_mode.set("Readable report")
        self.progress.stop()
        self.progress.configure(value=0)
        self.progress.grid_remove()
        self.timer.set("00:00")
        self.edit_button.configure(state="disabled")
        self.discord_button.configure(state="disabled")
        self.update_calculate_button()
        self.tabs.select(self.setup)
        self.status.set("Raid week reset. Enter signup sources for the new week.")

    def request(self, require_events=True):
        cfg = copy.deepcopy(self.cfg)
        try:
            minutes = float(self.minutes.get())
            patience = int(self.patience.get())
            improvement = int(self.improvement.get())
            if (
                not 0.1 <= minutes <= 60
                or not 1 <= patience <= 3600
                or not 1 <= improvement <= 1000000
            ):
                raise ValueError()
        except ValueError:
            raise ValueError(
                "Time must be 0.1–60 minutes, patience 1–3600 seconds and improvement 1–1,000,000 points."
            ) from None
        cfg["solver"]["time_limit_seconds"] = minutes * 60
        cfg["solver"]["early_stop"].update(
            enabled=self.adaptive.get(),
            patience_seconds=patience,
            minimum_runtime_seconds=patience,
            minimum_improvement_points=improvement,
        )
        cfg["solver"]["absolute_gap_points"] = max(0, improvement - 1) if self.adaptive.get() else 0
        cfg["allow_cross_role"] = self.cross_role.get()
        cfg["bench_rotation_enabled"] = self.bench_rotation_enabled.get()
        self.add_raid_choices(cfg)
        if self.onyxia_splits.get() is True:
            cfg = raid_types.with_onyxia(cfg, raid_types.split_size(self.onyxia_raiders.get()))
        cfg["raid_helper"]["tentative"] = "include" if self.tentative.get() else "exclude"
        refs = [
            line.strip() for line in self.event_text.get("1.0", "end").splitlines() if line.strip()
        ]
        if require_events and not 1 <= len(refs) <= MAX_EVENTS:
            raise ValueError("Enter 1 to 14 Raid-Helper event links, IDs or JSON paths.")
        try:
            budget = int(self.relationship_budget.get())
            if not 0 <= budget <= 1000000:
                raise ValueError()
        except ValueError:
            raise ValueError("Relationship score loss must be 0–1,000,000 points.") from None
        cfg.setdefault("relationships", {}).update(
            enabled=self.relationship_enabled.get(), max_score_loss=budget
        )
        if (
            self.use_profiles.get() or self.relationship_enabled.get()
        ) and self.profile_store is None:
            raise ValueError(
                "Player profiles could not be loaded. Repair the file or disable saved offspecs and relationship preferences to run without profiles (including low roster priority). "
                + self.profile_error
            )
        overrides = (
            self.profile_store.overrides(SOURCE)
            if self.use_profiles.get() and self.profile_store
            else {}
        )
        pairs = (
            self.profile_store.relationship_pairs(SOURCE)
            if self.relationship_enabled.get() and self.profile_store
            else []
        )
        low_priority = self.profile_store.low_priority_ids(SOURCE) if self.profile_store else []
        raid_leads = self.profile_store.raid_lead_ids(SOURCE) if self.profile_store else []
        not_raid_leads = self.profile_store.not_raid_lead_ids(SOURCE) if self.profile_store else []
        cache = {}
        cfg.setdefault("parse_night", {})["enabled"] = False
        if self.parse_enabled.get() is True:
            if self.profile_store is None:
                raise ValueError("Parse Night requires saved player profiles.")
            try:
                t = self.parse_targets[self.parse_target.get()]
                n = self.parse_nights[self.parse_night.get()]
                weight = int(self.parse_weight.get())
            except (ValueError, KeyError):
                raise ValueError(
                    "Choose a target raid and enter a whole-number parse weight."
                ) from None
            cfg["parse_night"] = dict(
                enabled=True,
                night=n,
                raid_type=t,
                metric=self.parse_metric.get(),
                weight=weight,
            )
            parse.settings(cfg)
            cache = self.profile_store.wcl_cache(SOURCE)
            if not cache:
                raise ValueError(
                    "No saved Warcraft Logs parses. Refresh parses first or turn Parse Night off."
                )
        return dict(
            low_priority_ids=low_priority,
            raid_lead_ids=raid_leads,
            not_raid_lead_ids=not_raid_leads,
            relationship_pairs=pairs,
            config=cfg,
            events=refs,
            recruits=copy.deepcopy(self.recruits),
            cross_role=self.cross_role.get(),
            saved_offspecs=overrides,
            wcl_cache=cache,
        )

    def start(self):
        if self.running:
            return
        try:
            req = self.request()
        except ValueError as e:
            messagebox.showerror("Check setup", str(e), parent=self.root)
            return
        self.launch_worker(req)

    def launch_worker(self, req):
        """Start the background process. Returns False if it could not be started."""
        self.tmp = tempfile.TemporaryDirectory(prefix="raid-builder-")
        request_file = Path(self.tmp.name) / "request.json"
        request_file.write_text(json.dumps(req), encoding="utf-8")
        exe = sys.executable
        if os.name == "nt" and Path(exe).name.lower() == "pythonw.exe":
            exe = str(Path(exe).with_name("python.exe"))
        args = worker_command(exe, request_file)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self.process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
        except OSError as e:
            self.tmp.cleanup()
            self.tmp = None
            messagebox.showerror("Could not start solver", str(e), parent=self.root)
            return False
        self.run_id += 1
        rid = self.run_id
        proc = self.process
        self.running = True
        self.cancelled = False
        self.started = time.monotonic()
        self.pending_request = req
        self.raid_question = None
        self.wcl_loaded = None
        self.team_fresh = False
        self.update_calculate_button()
        self.edit_button.configure(state="disabled")
        self.update_result_buttons()
        self.run_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.reset_week_button.configure(state="disabled")
        self.timer.set("00:00")
        self.status.set(
            "Loading signups for Warcraft Logs…"
            if req.get("operation") == "load_wcl_signups"
            else "Loading signups…"
            if req.get("operation") == "load_team_signups"
            else "Starting solver…"
        )
        self.progress.grid()
        self.progress.start(12)

        def reader():
            for line in proc.stdout:
                try:
                    self.messages.put((rid, json.loads(line)))
                except json.JSONDecodeError:
                    self.messages.put((rid, {"kind": "log", "message": line.strip()}))
            code = proc.wait()
            self.messages.put((rid, {"kind": "exit", "code": code}))

        threading.Thread(target=reader, daemon=True).start()
        return True

    def cancel(self):
        if self.process and self.process.poll() is None:
            self.cancelled = True
            self.status.set("Cancelling…")
            self.cancel_button.configure(state="disabled")
            self.process.terminate()

    def finish(self):
        self.running = False
        self.process = None
        if self.tmp:
            self.tmp.cleanup()
            self.tmp = None
        self.progress.stop()
        self.progress.grid_remove()
        self.run_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self.reset_week_button.configure(state="normal")

    def install_result(self, result, request, message=None):
        """Make a schedule the app's current one, exactly as a finished build does."""
        self.result = result
        self.last_successful_request = request
        self.render()
        warning_count = sum(
            len(p.get("warnings", [])) for p in self.result.get("players", [])
        ) + len(self.result.get("warnings", []))
        self.status.set(
            message
            or (
                f"Schedule ready. Review {warning_count} signup warning(s)."
                if warning_count
                else "Schedule ready. Review rosters and export your report."
            )
        )
        if self.profile_store:
            try:
                cfg = raid_types.for_events(
                    self.last_successful_request["config"], self.result.get("event_sources", {})
                )
                self.profile_store.observe(
                    self.result["planning_rows"],
                    self.result["profile_source"],
                    cfg["nights"],
                    cfg["raids"],
                )
                self.mark_raid_leads()
            except (OSError, ValueError) as e:
                self.status.set("Schedule ready, but player profiles could not be saved.")
                messagebox.showwarning("Profiles not saved", str(e), parent=self.root)

    def mark_raid_leads(self):
        """Remember who posted or was named in this week's signups as a raid lead."""
        marked = self.profile_store.mark_raid_leads(
            SOURCE, detected(self.result.get("event_sources", {}))
        )
        if not marked:
            return
        # The schedule already counted them, so it still matches the current setup.
        request = self.last_successful_request
        request["raid_lead_ids"] = sorted({*request.get("raid_lead_ids", []), *marked})
        profiles = self.profile_store.data[SOURCE]
        names = ", ".join(profiles[u]["label"] or profiles[u]["last_name"] for u in marked)
        self.status.set(f"{self.status.get()} New raid leads from the signups: {names}.")

    def poll(self):
        """Handle solver messages and refresh the controls; keeps going after any error."""
        try:
            self.handle_messages()
            self.update_controls()
        except Exception:
            self.report_error("Main window update")
        finally:
            self.poll_job = self.root.after(120, self.poll)

    def report_error(self, where, exc_info=None):
        """Log an unexpected error and tell the user once per distinct problem."""
        kind, value, tb = exc_info or sys.exc_info()
        frames = traceback.extract_tb(tb)
        key = (kind, frames[-1].filename, frames[-1].lineno) if frames else (kind, str(value))
        if key in self.reported_errors:
            return
        self.reported_errors.add(key)
        raid_log.write_exception(where, kind, value, tb)
        self.status.set("Something went wrong. Details were saved to the error log.")
        messagebox.showerror(
            "Something went wrong",
            f"{kind.__name__}: {value}\n\nThe program is still running. Details were saved "
            f"to:\n{raid_log.LOG_PATH}",
            parent=self.root,
        )

    def handle_messages(self):
        try:
            while True:
                rid, msg = self.messages.get_nowait()
                if rid != self.run_id:
                    continue
                kind = msg["kind"]
                if kind == "status" and not self.cancelled:
                    self.status.set(msg["message"])
                elif kind == "result" and not self.cancelled:
                    self.install_result(msg["data"], self.pending_request)
                elif kind == "team_signups" and not self.cancelled:
                    request = {
                        k: v
                        for k, v in self.pending_request.items()
                        if k not in ("snapshot", "operation")
                    }
                    self.team_base = (msg["data"], request)
                    self.team_fresh = True
                    self.status.set("Signups loaded for Team rosters. No schedule was built.")
                elif kind == "wcl_signups" and not self.cancelled:
                    self.wcl_loaded = msg["data"]
                elif kind == "recruitment" and not self.cancelled:
                    plan = msg["data"]
                    # Never append a recommendation to a setup edited during calculation.
                    try:
                        unchanged = self.request() == self.last_successful_request
                    except (ValueError, OSError):
                        unchanged = False
                    if not unchanged:
                        self.status.set("Setup changed. PUG plan discarded; rebuild first.")
                    else:
                        self.recruits.extend(plan["recruits"])
                        self.refresh_recruits()
                        self.tabs.select(self.setup)
                        self.status.set(plan["message"])
                        messagebox.showinfo(
                            "Additional raid PUGs", plan["message"], parent=self.root
                        )
                elif kind == "choose_raid" and not self.cancelled:
                    self.raid_question = msg["events"]
                elif kind == "error" and not self.cancelled:
                    # A wrong pick (such as the same raid twice) must be asked again.
                    for event_id in self.new_raid_choices:
                        self.raid_choices.pop(event_id, None)
                    self.new_raid_choices = []
                    self.status.set("Run failed — check input.")
                    self.last_error = msg.get("detail", "")
                    raid_log.write("Solver process", self.last_error or msg["message"])
                    messagebox.showerror(
                        {
                            "calculate_recruits": "Could not calculate PUGs",
                            "load_wcl_signups": "Could not load signups",
                            "load_team_signups": "Could not load signups",
                        }.get(
                            self.pending_request.get("operation"),
                            "Could not build schedule",
                        ),
                        msg["message"],
                        parent=self.root,
                    )
                elif kind == "exit":
                    if self.cancelled:
                        self.status.set("Run cancelled. Previous results are retained.")
                    elif msg["code"] and not self.status.get().startswith("Run failed"):
                        self.status.set(
                            f"Solver exited with code {msg['code']}. Check Python dependencies."
                        )
                    self.finish()
                    if self.raid_question and not self.cancelled:
                        if self.ask_raids(self.raid_question):
                            continue
                    elif not self.cancelled and not msg["code"]:
                        self.new_raid_choices = []
                    loaded = self.team_fresh and not self.cancelled and not msg["code"]
                    callback = self.team_loaded if loaded else self.team_failed
                    self.team_loaded = self.team_failed = None
                    if callback and self.pending_request.get("operation") == "load_team_signups":
                        callback()
                    if (
                        not self.cancelled
                        and not msg["code"]
                        and self.pending_request.get("operation") == "load_wcl_signups"
                        and self.wcl_loaded is not None
                    ):
                        self.show_wcl_signups(self.wcl_loaded, self.pending_request)
        except queue.Empty:
            pass

    def update_controls(self):
        if self.running:
            sec = int(time.monotonic() - self.started)
            self.timer.set(f"{sec // 60:02}:{sec % 60:02}")
        self.update_calculate_button()
        self.edit_button.configure(
            state="normal"
            if not self.running and self.result and self.result["metrics"]["raids"]
            else "disabled"
        )
        self.discord_button.configure(
            state="normal"
            if not self.running
            and self.result
            and (
                self.result["metrics"]["raids"]
                or (
                    self.result.get("profile_source") == "raid-helper"
                    and self.result.get("event_sources")
                )
            )
            else "disabled"
        )
        self.update_result_buttons()
        self.team_button.configure(state="disabled" if self.running else "normal")
        self.refresh_signups_button.configure(
            state="normal"
            if not self.running and self.event_text.get("1.0", "end").strip()
            else "disabled"
        )

    def render(self):
        m = self.result["metrics"]
        for k, v in [
            ("raids", m["raids"]),
            ("filled", f"{m['filled']}/{m['capacity']}"),
            ("signed_up", players_signed_up(self.result)),
            ("raid_counts", " / ".join(map(str, players_by_raid_count(self.result)))),
        ]:
            self.metrics[k].set(str(v))
        clear_tree(self.raid_tree)
        for i, r in enumerate(self.result["rosters"]):
            self.raid_tree.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    "/".join(day[:3] for day in r["night"].split("/"))
                    + " · "
                    + r["name"].replace(" (10)", "").replace(" (20)", "").replace(" (40)", "")
                    + (" ★" if r.get("parse_summary") else ""),
                    f"Incomplete {len(r['draft_members'])}/{r['size']}"
                    if r.get("incomplete")
                    else "Cancelled"
                    if r["cancelled"]
                    else f"{len(r['members'])}/{r['size']}",
                ),
            )
        children = self.raid_tree.get_children()
        if children:
            self.raid_tree.selection_set(children[0])
            self.show_raid()
        self.show_players()
        self.render_signup_warnings()
        self.render_report()
        self.render_comparison()
        self.update_result_buttons()
        self.tabs.select(self.rosters)

    def show_raid(self, _=None):
        if not self.result or not self.raid_tree.selection():
            return
        r = self.result["rosters"][int(self.raid_tree.selection()[0])]
        self.raid_title.set(
            r["night"]
            + " · "
            + r["name"]
            + (" — Parse Night" if r.get("parse_summary") else "")
            + (
                " (signups refreshed)"
                if self.result.get("refreshed_at")
                else " (team roster)"
                if self.result.get("team_source") and self.result.get("loaded_as_is")
                else " (team roster, edited)"
                if self.result.get("team_source")
                else " (edited)"
                if self.result.get("manual_edit")
                else ""
            )
        )
        clear_tree(self.party_tree)
        clear_tree(self.effect_tree)
        if r.get("incomplete"):
            missing = ", ".join(f"{v} {k}" for k, v in r["shortages"].items() if v) or "none"
            self.raid_desc.set(
                f"Incomplete — not scheduled · {len(r['draft_members'])}/{r['size']} proposed · Missing roles: {missing} · Players needed to run: {r['seats_needed']}"
            )
            for role in ("tank", "healer", "dps", "flex"):
                label = (
                    role.upper()
                    if role == "dps"
                    else "Flexible"
                    if role == "flex"
                    else role.title()
                )
                for p in r["draft_members"]:
                    if p["role"] == role:
                        self.party_tree.insert(
                            "",
                            "end",
                            values=(
                                "Draft",
                                p["name"],
                                label,
                                p["cls"] + " / " + p["spec"],
                                "Yes" if p["offspec"] else "",
                            ),
                            tags=(role,),
                        )
                for _ in range(r["draft_vacancies"].count(role)):
                    self.party_tree.insert(
                        "",
                        "end",
                        values=(
                            "Draft",
                            "EMPTY",
                            label,
                            "Open seat" if role == "flex" else "Required role",
                            "",
                        ),
                        tags=("vacant",),
                    )
            set_text(
                self.party_buffs,
                "Draft roster only. Required-role seats stay empty until a player can fill them. Candidate players are not reserved and can appear in other drafts.",
            )
            return
        if r["cancelled"]:
            self.raid_desc.set(
                f"Cancelled — {r['free']} eligible signups remain after other assignments."
            )
            set_text(self.party_buffs, "")
            return
        roles = r["roles"]
        mix = r["mix"]
        short = sum(r["shortages"].values())
        lead = lead_text(self.result, r)
        self.raid_desc.set(
            f"{len(r['members'])}/{r['size']} seats · {roles.get('tank', 0)} tanks / {roles.get('healer', 0)} healers / {roles.get('dps', 0)} DPS · {mix['melee']} melee / {mix['ranged']} ranged · {r['score']} buff points"
            + (f" · {empty_text(r)}" if empty_text(r) else "")
            + (f" · {short} role shortages" if short else "")
            + (f"\n{lead}" if lead else "")
            + ("\n" + parse.describe(r["parse_summary"]) if r.get("parse_summary") else "")
        )
        descriptions = []
        empty = open_seats(r)

        def show_empty(party):
            for _ in range(empty.pop(party, 0)):
                self.party_tree.insert(
                    "", "end", values=(party, "EMPTY", "", "Open seat", ""), tags=("vacant",)
                )

        for g in r["groups"]:
            for p in g["members"]:
                self.party_tree.insert(
                    "",
                    "end",
                    values=(
                        g["number"],
                        p["name"],
                        p["role"].title(),
                        p["cls"] + " / " + p["spec"],
                        "Yes" if p["offspec"] else "",
                    ),
                    tags=(p["role"],),
                )
            show_empty(g["number"])
            descriptions.append(
                "Group "
                + str(g["number"])
                + ": "
                + (
                    "; ".join(
                        b["name"] + " (" + ", ".join(b["providers"]) + ")" for b in g["buffs"]
                    )
                    or "None"
                )
            )
        for party in list(empty):
            show_empty(party)
        set_text(self.party_buffs, "\n".join(descriptions))
        for b in r["effects"]:
            self.effect_tree.insert(
                "",
                "end",
                values=(
                    b["name"],
                    b["kind"].title(),
                    "Yes" if b["covered"] else "No",
                    b["points"],
                ),
            )

    def show_players(self):
        if not self.result:
            return
        clear_tree(self.player_tree)
        days = {
            raid_types.night_name(self.cfg, n): n
            for n in self.result.get("night_names", self.cfg["nights"])
        }
        self.player_tree["displaycolumns"] = [
            "Player",
            *(day for day in raid_types.WEEK if day in days),
            "Both",
        ]
        q = self.search.get().casefold()
        f = self.filter.get()
        for p in sorted(self.result["players"], key=lambda p: p["name"].casefold()):
            if q not in p["name"].casefold():
                continue
            if f == "Both raids" and not p["both"]:
                continue
            if f == "Eligible but only one / none" and not (p["both_possible"] and not p["both"]):
                continue
            if f == "Unplaced" and not (p["eligible"] and not p["placed"]):
                continue
            separate = p.get("separate", {})
            if f == "Signed up for Onyxia, not in it" and separate.get(raid_types.ONYXIA, True):
                continue
            if f == "Unavailable" and (p["eligible"] or separate):
                continue
            if f == "Signup conflicts" and not p.get("warnings"):
                continue
            status = "Yes" if p["both"] else "No" if p["both_possible"] else "N/A"
            self.player_tree.insert(
                "",
                "end",
                values=(
                    p["name"],
                    *(p["nights"].get(days.get(day), "") for day in raid_types.WEEK),
                    status,
                ),
                tags=("both",)
                if p["both"]
                else ("unplaced",)
                if p["eligible"] and not p["placed"]
                else (),
            )

    def export_report(self):
        if not self.result:
            messagebox.showinfo("No report", "Build a schedule first.", parent=self.root)
            return
        p = filedialog.asksaveasfilename(
            defaultextension=".txt",
            initialfile="raid_results.txt",
            filetypes=[("Text report", "*.txt")],
            parent=self.root,
        )
        if p:
            try:
                Path(p).write_text(self.report_content(), encoding="utf-8")
                self.status.set("Report saved.")
            except OSError as e:
                messagebox.showerror("Could not save", str(e), parent=self.root)

    def copy_report(self):
        if not self.result:
            messagebox.showinfo("No report", "Build a schedule first.", parent=self.root)
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.report_content())
        self.status.set("Report copied.")

    def close(self):
        if self.running:
            if not messagebox.askyesno(
                "Solver running", "Cancel the current run and close?", parent=self.root
            ):
                return
            self.cancel()
            if self.process:
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            if self.tmp:
                self.tmp.cleanup()
        self.root.destroy()


WORKER_FLAG = "--worker"


def worker_command(exe, request_file, frozen=FROZEN):
    """Command line for the solver process: the packaged program re-launches itself."""
    if frozen:
        return [str(exe), WORKER_FLAG, str(request_file)]
    return [str(exe), "-u", str(APP_DIR / "raid_gui_worker.py"), str(request_file)]


def packaged_selftest():
    """Run by the build scripts on the finished .exe; writes selftest_result.txt beside it."""
    lines, ok = [], True
    try:
        request = Path(tempfile.mkdtemp(prefix="raid-selftest-")) / "unused.json"
        done = subprocess.run(
            [sys.executable, WORKER_FLAG, "--selftest", str(request)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        reply = json.loads(done.stdout.strip().splitlines()[-1])
        lines.append(f"worker: {reply}")
        ok = done.returncode == 0 and reply.get("kind") == "selftest" and reply["data"]["solved"]
        tk.Tcl().eval("info patchlevel")  # the Tcl/Tk runtime is inside the build
        lines.append(f"data folder: {DATA_DIR}")
    except Exception:  # noqa: BLE001
        ok = False
        lines.append(traceback.format_exc())
    lines.append("SELFTEST " + ("PASSED" if ok else "FAILED"))
    text = "\n".join(lines)
    (ROOT / "selftest_result.txt").write_text(text, encoding="utf-8")
    print(text)
    return 0 if ok else 1


def main():
    if len(sys.argv) > 1 and sys.argv[1] == WORKER_FLAG:
        import raid_gui_worker

        sys.argv = [sys.argv[0], *sys.argv[2:]]
        raise SystemExit(raid_gui_worker.main())
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(packaged_selftest())
    raid_log.install()
    root = tk.Tk()
    app = RaidApp(root)
    root.report_callback_exception = lambda *error: app.report_error("Window action", error)
    root.mainloop()


if __name__ == "__main__":
    main()
