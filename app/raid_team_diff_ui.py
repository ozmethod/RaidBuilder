"""Visual comparison of two team rosters: who arrived, left, moved or changed role."""

import tkinter as tk
from tkinter import ttk

import raid_team as team
from raid_gui_layout import (
    INK,
    MUTED,
    fit_window,
    pin_footer,
    scroll_text,
    scroll_tree,
)

# Dark-theme chips: (background, foreground) per kind of change.
COLOURS = {
    "in": ("#1d4d33", "#c9f2d5"),
    "out": ("#5a2230", "#ffd0d6"),
    "role": ("#4a3f17", "#ffe9a8"),
    "moved": ("#27405e", "#cfe3ff"),
    "open": ("#43326a", "#e6dbff"),
}
KIND_TEXT = {
    "new": ("New to the roster", "in"),
    "dropped": ("Dropped", "out"),
    "moved": ("Moved to other raids", "moved"),
    "adjusted": ("Party or role changed", "role"),
}
MARK = {"same": "  ", "in": "+ ", "out": "\u2212 ", "role": "~ ", "open": "? "}


class ChangesWindow:
    """Shows `before` against `after`. With confirm=True it asks whether to go ahead."""

    def __init__(
        self, parent, cfg, sources, before, after, *, title, confirm=False, accept_text="OK"
    ):
        self.cfg, self.sources, self.confirm, self.accepted = cfg, sources, confirm, False
        self.window = window = tk.Toplevel(parent)
        window.title(title)
        fit_window(window, (980, 700), (720, 460))
        window.transient(parent)
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text=title, font=("Segoe UI", 15, "bold")).pack(anchor="w")

        pick = ttk.Frame(outer)
        pick.pack(fill="x", pady=(8, 4))
        labels = list(sources)
        self.before_var, self.after_var = tk.StringVar(value=before), tk.StringVar(value=after)
        ttk.Label(pick, text="From").grid(row=0, column=0, sticky="w")
        self.before_box = ttk.Combobox(
            pick, textvariable=self.before_var, values=labels, state="readonly", width=44
        )
        self.before_box.grid(row=0, column=1, padx=(6, 14), sticky="ew")
        ttk.Label(pick, text="To").grid(row=0, column=2, sticky="w")
        self.after_box = ttk.Combobox(
            pick, textvariable=self.after_var, values=labels, state="readonly", width=44
        )
        self.after_box.grid(row=0, column=3, padx=(6, 8), sticky="ew")
        pick.columnconfigure((1, 3), weight=1)
        self.swap_button = ttk.Button(pick, text="Swap", command=self.swap)
        self.swap_button.grid(row=0, column=4)
        if confirm:
            for widget in (self.before_box, self.after_box, self.swap_button):
                widget.configure(state="disabled")
        for box in (self.before_box, self.after_box):
            box.bind("<<ComboboxSelected>>", lambda _: self.render())

        self.score = tk.StringVar()
        chips = ttk.Frame(outer)
        chips.pack(fill="x", pady=(4, 2))
        self.chip_labels = {}
        for kind, (_, colour) in KIND_TEXT.items():
            label = tk.Label(chips, padx=8, pady=3, font=("Segoe UI", 10, "bold"))
            bg, fg = COLOURS[colour]
            label.configure(background=bg, foreground=fg)
            label.pack(side="left", padx=(0, 6))
            self.chip_labels[kind] = label
        self.open_label = tk.Label(chips, padx=8, pady=3, font=("Segoe UI", 10, "bold"))
        self.open_label.configure(background=COLOURS["open"][0], foreground=COLOURS["open"][1])
        self.open_label.pack(side="left", padx=(0, 6))
        self.same_label = ttk.Label(chips, style="Muted.TLabel")
        self.same_label.pack(side="left", padx=6)

        legend = ttk.Frame(outer)
        legend.pack(fill="x", pady=(2, 6))
        for text, colour in (
            ("+ arrives", "in"),
            ("\u2212 leaves", "out"),
            ("~ role changes", "role"),
            ("? open seat", "open"),
        ):
            bg, fg = COLOURS[colour]
            tk.Label(legend, text=f" {text} ", background=bg, foreground=fg).pack(
                side="left", padx=(0, 6)
            )
        ttk.Label(legend, text="Plain lines are unchanged.", style="Muted.TLabel").pack(side="left")
        self.changes_only = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            legend, text="Changes only", variable=self.changes_only, command=self.render
        ).pack(side="right")
        ttk.Label(legend, textvariable=self.score, font=("Segoe UI", 10, "bold")).pack(
            side="right", padx=12
        )

        self.tabs = ttk.Notebook(outer)
        raid_tab, player_tab = ttk.Frame(self.tabs), ttk.Frame(self.tabs)
        self.tabs.add(raid_tab, text="By raid and party")
        self.tabs.add(player_tab, text="By player")
        holder, self.text = scroll_text(
            raid_tab, wrap="none", font=("Consolas", 10), state="disabled", padx=8, pady=6
        )
        holder.pack(fill="both", expand=True)
        self.text.tag_configure("raid", font=("Segoe UI", 12, "bold"), spacing1=10, spacing3=2)
        self.text.tag_configure("party", font=("Segoe UI", 10, "bold"), foreground=MUTED)
        self.text.tag_configure("same", foreground=MUTED)
        self.text.tag_configure("note", foreground=INK)
        for state in ("in", "out", "role", "open"):
            bg, fg = COLOURS[state]
            self.text.tag_configure(state, background=bg, foreground=fg)
        holder2, self.tree = scroll_tree(
            player_tab,
            columns=("player", "change", "before", "after"),
            show="headings",
            selectmode="browse",
        )
        for column, text, width in (
            ("player", "Player", 140),
            ("change", "Change", 170),
            ("before", "From", 330),
            ("after", "To", 330),
        ):
            self.tree.heading(column, text=text)
            self.tree.column(column, width=width, anchor="w")
        for kind, (_, colour) in KIND_TEXT.items():
            bg, fg = COLOURS[colour]
            self.tree.tag_configure(kind, background=bg, foreground=fg)
        holder2.pack(fill="both", expand=True)
        self.tabs.pack(fill="both", expand=True)

        buttons = ttk.Frame(outer)
        if confirm:
            ttk.Button(buttons, text=accept_text, style="Accent.TButton", command=self.accept).pack(
                side="right"
            )
            ttk.Button(buttons, text="Cancel", command=self.close).pack(side="right", padx=6)
        else:
            ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        pin_footer(buttons, self.tabs)
        window.protocol("WM_DELETE_WINDOW", self.close)
        self.diff = None
        self.render()
        if confirm:
            window.grab_set()

    # ------------------------------------------------------------------
    def swap(self):
        a, b = self.before_var.get(), self.after_var.get()
        self.before_var.set(b)
        self.after_var.set(a)
        self.render()

    def accept(self):
        self.accepted = True
        self.close()

    def close(self):
        self.window.destroy()

    def render(self):
        before = self.sources[self.before_var.get()]
        after = self.sources[self.after_var.get()]
        self.diff = diff = team.diff_rosters(before, after, self.cfg)
        counts = diff["counts"]
        for kind, label in self.chip_labels.items():
            label.configure(text=f"{counts[kind]} {KIND_TEXT[kind][0].lower()}")
        self.same_label.configure(text=f"{counts['unchanged']} unchanged")
        self.open_label.configure(
            text=f"{counts['open']} open seat(s)"
            + (f" ({counts['newly_open']} new)" if counts["newly_open"] else "")
        )
        old, new = diff["score"]
        if old is None or new is None:
            self.score.set("")
        else:
            self.score.set(f"Score {old:,} \u2192 {new:,}  ({new - old:+,})")
        self.draw_raids(diff)
        self.draw_players(diff)

    def draw_raids(self, diff):
        only = self.changes_only.get()
        text = self.text
        text.configure(state="normal")
        text.delete("1.0", "end")
        hidden, shown = 0, 0
        for raid, parties in diff["raids"]:
            body = []
            for party, cells in parties:
                visible = [
                    c
                    for c in cells
                    if not only or (c["state"] != "same" and (c["state"] != "open" or c["new"]))
                ]
                hidden += len(cells) - len(visible)
                if visible:
                    body.append((party, visible))
            if not body:
                continue
            shown += 1
            text.insert("end", team.raid_label(self.cfg, raid) + "\n", "raid")
            for party, visible in body:
                text.insert("end", f"Party {party}\n", "party")
                for c in visible:
                    note = f"   {c['note']}" if c["note"] else ""
                    line = f"{MARK[c['state']]}{c['name']:<18} {c['role']:<7}{note}\n"
                    text.insert("end", line, c["state"])
        if not shown:
            changed = (
                any(diff["counts"][k] for k in team.CHANGE_ORDER) or diff["counts"]["newly_open"]
            )
            text.insert(
                "end",
                "No raid or party has changed."
                if not changed
                else "Nothing to show with these filters.",
                "note",
            )
        elif hidden:
            text.insert("end", f"\n{hidden} unchanged seat(s) hidden.", "same")
        text.configure(state="disabled")

    def draw_players(self, diff):
        self.tree.delete(*self.tree.get_children())
        for p in diff["players"]:
            self.tree.insert(
                "",
                "end",
                values=(p["name"], KIND_TEXT[p["kind"]][0], p["before"], p["after"]),
                tags=(p["kind"],),
            )


def review_changes(parent, cfg, before_doc, after_doc, before_label, after_label, accept_text):
    """Show the changes a load would make and return True if the officer goes ahead."""
    sources = {before_label: before_doc, after_label: after_doc}
    dialog = ChangesWindow(
        parent,
        cfg,
        sources,
        before_label,
        after_label,
        title="Changes from your current schedule",
        confirm=True,
        accept_text=accept_text,
    )
    dialog.window.wait_window()
    return dialog.accepted


def open_compare(parent, cfg, sources, before, after):
    """Open the stand-alone 'compare two rosters' window (not modal)."""
    return ChangesWindow(parent, cfg, sources, before, after, title="Compare rosters")
