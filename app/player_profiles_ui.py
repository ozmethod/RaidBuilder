"""Manage local player records without modifying signups."""

import tkinter as tk
from copy import deepcopy
from tkinter import messagebox, ttk

from player_profiles import SPEC_OPTIONS, active_sources
from raid_gui_layout import (
    fit_window,
    pin_footer,
    scroll_text,
    scroll_tree,
    scrollable_form,
    wrap_label,
)

SOURCE_LABELS = {"raid-helper": "Raid-Helper", "csv": "CSV", "demo": "Demo"}


def active_source_labels():
    return {source: SOURCE_LABELS[source] for source in active_sources()}


class ProfilesDialog:
    def __init__(self, app, *, choose=None, parent=None, on_close=None):
        self.app = app
        self.parent = parent
        self.on_close = on_close
        self.store = app.profile_store
        self.key = None
        self.confirmed = {}
        self.snapshot = None
        owner = app.root if parent is None else parent
        self.window = tk.Toplevel(owner)
        self.window.title("Player profiles")
        fit_window(self.window, (1050, 760), (750, 480))
        self.window.transient(owner)
        self.window.grab_set()
        outer = ttk.Frame(self.window, padding=14)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Player profiles", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        wrap_label(
            ttk.Label(
                outer,
                text="Profiles are saved locally across weeks. They never create raid availability.",
            ),
            850,
        ).pack(fill="x", pady=(3, 10))
        pane = ttk.Panedwindow(outer, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left = ttk.Frame(pane)
        right_holder, right = scrollable_form(pane)
        right_holder.viewport.configure(width=470)
        pane.add(left, weight=2)
        pane.add(right_holder, weight=3)
        filters = ttk.Frame(left)
        filters.pack(fill="x")
        self.search = tk.StringVar()
        ttk.Entry(filters, textvariable=self.search, width=8).grid(row=0, column=0, sticky="ew")
        filters.columnconfigure(0, weight=1)
        self.source = tk.StringVar(value="All sources")
        source_filter = ttk.Combobox(
            filters,
            textvariable=self.source,
            state="readonly",
            values=["All sources", *active_source_labels().values()],
            width=13,
        )
        if len(active_sources()) > 1:
            source_filter.grid(row=0, column=1, sticky="e", padx=(5, 0))
        table, self.tree = scroll_tree(
            left, columns=("Source", "Priority"), show="tree headings", selectmode="browse"
        )
        for col, title, w in [
            ("#0", "Player", 145),
            ("Source", "Source", 90),
            ("Priority", "Priority", 70),
        ]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=w, minwidth=55, stretch=False)
        table.pack(fill="both", expand=True, pady=7)
        self.search.trace_add("write", lambda *_: self.refresh())
        self.source.trace_add("write", lambda *_: self.refresh())
        self.tree.bind("<<TreeviewSelect>>", self.select)
        self.title = tk.StringVar(value="Select a player")
        ttk.Label(
            right, textvariable=self.title, font=("Segoe UI", 12, "bold"), wraplength=460
        ).pack(anchor="w")
        self.identity = tk.StringVar()
        ttk.Label(right, textvariable=self.identity, wraplength=460).pack(anchor="w", pady=(2, 8))
        form = ttk.Frame(right)
        form.pack(fill="x")
        self.label = tk.StringVar()
        self.low_priority = tk.BooleanVar(value=False)
        ttk.Label(form, text="Preferred label").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.label).grid(
            row=0, column=1, sticky="ew", padx=(10, 0), pady=3
        )
        form.columnconfigure(1, weight=1)
        self.priority_check = ttk.Checkbutton(
            right, text="Low roster priority", variable=self.low_priority, state="disabled"
        )
        self.priority_check.pack(anchor="w", pady=(8, 2))
        wrap_label(
            ttk.Label(
                right,
                text="Waives first-raid, both-raid and bench-rotation bonuses. They can still be rostered.",
            ),
            440,
        ).pack(fill="x")
        ttk.Label(right, text="Notes (local only)").pack(anchor="w", pady=(8, 2))
        notes, self.notes = scroll_text(
            right, height=3, width=30, wrap="word", font=("Segoe UI", 10)
        )
        notes.pack(fill="x")
        ttk.Label(
            right,
            text="Observed names and specs (not automatically enabled)",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(10, 2))
        observed, self.observed = scroll_text(
            right, height=5, width=30, wrap="word", font=("Segoe UI", 10), state="disabled"
        )
        observed.pack(fill="x")
        ttk.Label(right, text="Saved Warcraft Logs parses", font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(10, 2)
        )
        parsebox, self.parses = scroll_text(
            right, height=4, width=30, wrap="word", font=("Segoe UI", 10), state="disabled"
        )
        parsebox.pack(fill="x")
        ttk.Label(right, text="Confirmed offspecs", font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(10, 2)
        )
        off_table, self.off = scroll_tree(
            right, columns=("Class", "Role", "Spec"), show="headings", height=3, selectmode="browse"
        )
        for col in ("Class", "Role", "Spec"):
            self.off.heading(col, text=col)
            self.off.column(col, width=105, stretch=False)
        off_table.pack(fill="x")
        row = ttk.Frame(right)
        row.pack(fill="x", pady=5)
        self.cls = tk.StringVar()
        self.role = tk.StringVar(value="Dps")
        self.spec = tk.StringVar()
        self.cbox = ttk.Combobox(row, state="readonly", textvariable=self.cls, width=11)
        self.cbox.pack(side="left")
        self.rbox = ttk.Combobox(
            row, state="readonly", textvariable=self.role, values=["Tank", "Healer", "Dps"], width=8
        )
        self.rbox.pack(side="left", padx=4)
        self.sbox = ttk.Combobox(row, state="readonly", textvariable=self.spec, width=14)
        self.sbox.pack(side="left")
        self.cbox.bind("<<ComboboxSelected>>", self.options)
        self.rbox.bind("<<ComboboxSelected>>", self.options)
        off_actions = ttk.Frame(right)
        off_actions.pack(fill="x", pady=(0, 5))
        ttk.Button(off_actions, text="Add / replace", command=self.add).pack(
            side="left", padx=(0, 4)
        )
        ttk.Button(off_actions, text="Remove", command=self.remove).pack(side="left")
        bottom = ttk.Frame(outer)
        self.status = tk.StringVar(value="Profiles appear after a successful schedule build.")
        status = wrap_label(ttk.Label(outer, textvariable=self.status), 850)
        self.save_btn = ttk.Button(
            bottom, text="Save profile", style="Accent.TButton", command=self.save, state="disabled"
        )
        self.save_btn.pack(side="right")
        ttk.Button(bottom, text="Close", command=self.close).pack(side="right", padx=8)
        pin_footer(bottom, pane, status)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh(choose)
        if choose is not None:
            self.select()

    def refresh(self, choose=None):
        target = choose or self.key
        self.items = {}
        self.tree.delete(*self.tree.get_children())
        q = self.search.get().casefold()
        source = self.source.get()
        wanted = None
        for s in active_sources():
            if source != "All sources" and source != SOURCE_LABELS[s]:
                continue
            for uid, p in sorted(
                self.store.data[s].items(),
                key=lambda v: (
                    (v[1].get("label") or v[1].get("last_name") or v[0]).casefold(),
                    v[0],
                ),
            ):
                name = p.get("label") or p.get("last_name") or uid
                if (
                    q
                    not in " ".join(
                        [
                            name,
                            uid,
                            p.get("last_name", ""),
                            "low priority" if p.get("low_priority", False) else "normal priority",
                            *p.get("aliases", []),
                        ]
                    ).casefold()
                ):
                    continue
                i = self.tree.insert(
                    "",
                    "end",
                    text=name,
                    values=(
                        SOURCE_LABELS[s],
                        "Low" if p.get("low_priority", False) else "Normal",
                    ),
                )
                self.items[i] = (s, uid)
                if (s, uid) == target:
                    wanted = i
        if wanted:
            self.tree.selection_set(wanted)
            self.tree.see(wanted)
        elif not self.key and self.tree.get_children():
            self.tree.selection_set(self.tree.get_children()[0])

    def fields(self):
        return (
            self.label.get().strip(),
            self.notes.get("1.0", "end-1c").strip(),
            deepcopy(self.confirmed),
            self.low_priority.get(),
        )

    def dirty(self):
        return self.key is not None and self.snapshot != self.fields()

    def may_discard(self):
        return not self.dirty() or messagebox.askyesno(
            "Discard unsaved edits?",
            "This profile has unsaved changes. Discard them?",
            parent=self.window,
        )

    def select(self, _=None):
        selected = self.tree.selection()
        key = self.items.get(selected[0]) if selected else None
        if not key or key == self.key:
            return
        if not self.may_discard():
            prev = next((i for i, k in self.items.items() if k == self.key), None)
            if prev:
                self.tree.selection_set(prev)
            return
        self.key = key
        source, uid = key
        p = self.store.data[source][uid]
        self.title.set(p.get("last_name") or uid)
        self.identity.set(f"{SOURCE_LABELS[source]} • ID: {uid}")
        self.label.set(p.get("label", ""))
        self.low_priority.set(p.get("low_priority", False))
        self.priority_check.configure(state="normal")
        self.notes.delete("1.0", "end")
        self.notes.insert("1.0", p.get("notes", ""))
        self.observed.configure(state="normal")
        self.observed.delete("1.0", "end")
        self.observed.insert(
            "1.0",
            "Names: "
            + ", ".join(p.get("aliases", []))
            + "\n"
            + "\n".join(
                f"{o['class'].title()} / {o['spec'].title()} ({o['role']})"
                for o in p.get("observed", [])
            ),
        )
        self.observed.configure(state="disabled")
        from raid_wcl import ZONES
        from raid_wcl_ui import format_score

        lines = []
        for entry in p.get("wcl_records", []):
            target = entry["target"]
            score = entry.get("score")
            character = score["character_name"] if score else str(entry["character_id"])
            date = score["updated_at"][:16].replace("T", " ") + " UTC" if score else "Not refreshed"
            lines.append(
                f"{character} · {ZONES[target['raid_type']][2]} · {target['spec'].title()} ({target['role']}) — Median {format_score(score, 'median')}, Best {format_score(score, 'best')} · {date}"
            )
        self.parses.configure(state="normal")
        self.parses.delete("1.0", "end")
        self.parses.insert(
            "1.0",
            "\n".join(lines) if lines else "No linked parses. Use Warcraft Logs parses… on Setup.",
        )
        self.parses.configure(state="disabled")
        self.confirmed = deepcopy(p.get("confirmed", {}))
        classes = sorted(
            {
                o["class"]
                for o in p.get("observed", [])
                if any(o["class"] in m for m in SPEC_OPTIONS.values())
            }
            | set(self.confirmed)
        )
        self.cbox.configure(values=[c.title() for c in classes])
        self.cls.set(classes[0].title() if classes else "")
        self.role.set("Dps")
        self.options()
        self.refresh_off()
        self.snapshot = self.fields()
        self.save_btn.configure(state="normal")
        self.status.set("Edit the profile and save to retain changes.")

    def options(self, _=None):
        specs = SPEC_OPTIONS.get(self.role.get().lower(), {}).get(self.cls.get().lower(), ())
        self.sbox.configure(values=[s.title() for s in specs])
        self.spec.set(specs[0].title() if specs else "")

    def refresh_off(self):
        self.off.delete(*self.off.get_children())
        for c, roles in sorted(self.confirmed.items()):
            for r, s in sorted(roles.items()):
                self.off.insert("", "end", values=(c.title(), r.title(), s.title()))

    def add(self):
        if not self.key:
            return
        c, r, s = self.cls.get().lower(), self.role.get().lower(), self.spec.get().lower()
        if s not in SPEC_OPTIONS.get(r, {}).get(c, ()):
            messagebox.showinfo(
                "Choose a supported spec",
                "Select a class, role and spec first.",
                parent=self.window,
            )
            return
        self.confirmed.setdefault(c, {})[r] = s
        self.refresh_off()
        self.status.set("Offspec added to draft. Save profile, then rebuild the raid schedule.")

    def remove(self):
        sel = self.off.selection()
        if not sel:
            return
        c, r, _ = [x.lower() for x in self.off.item(sel[0], "values")]
        self.confirmed[c].pop(r)
        if not self.confirmed[c]:
            self.confirmed.pop(c)
        self.refresh_off()

    def save(self):
        if not self.key:
            return
        label, notes, confirmed, low_priority = self.fields()
        try:
            self.store.update(
                *self.key,
                label=label,
                notes=notes,
                confirmed=confirmed,
                low_priority=low_priority,
            )
        except (OSError, ValueError) as e:
            messagebox.showerror("Could not save profile", str(e), parent=self.window)
            return
        self.snapshot = self.fields()
        self.refresh(self.key)
        self.app.update_calculate_button()
        self.status.set("Profile saved. Rebuild to apply priority or confirmed offspec changes.")

    def close(self):
        if self.may_discard():
            self.window.destroy()
            if self.parent is not None and self.parent.winfo_exists():
                self.parent.grab_set()
            if self.on_close is not None:
                self.on_close()
