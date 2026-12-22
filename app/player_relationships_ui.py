"""Edit symmetric, source-scoped relationship preferences."""

import tkinter as tk
from tkinter import messagebox, ttk

from player_profiles import source_for
from player_profiles_ui import SOURCE_LABELS, active_source_labels
from raid_gui_layout import fit_window, pin_footer, scroll_tree, wrap_label


class RelationshipsDialog:
    def __init__(self, app):
        self.app = app
        self.store = app.profile_store
        w = self.window = tk.Toplevel(app.root)
        w.title("Player relationships")
        fit_window(w, (800, 540), (640, 420))
        w.transient(app.root)
        w.grab_set()
        f = ttk.Frame(w, padding=16)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Player relationships", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        wrap_label(
            ttk.Label(
                f,
                text="Prefer friends in the same raid, or separate players who prefer not to raid together. Preferences apply to Discord IDs, not characters. They never override signup eligibility or lockouts.",
            ),
            700,
        ).pack(fill="x", pady=(4, 8))
        self.source = tk.StringVar(
            value=SOURCE_LABELS[source_for(app.mode.get(), app.csv_path.get())]
        )
        source = ttk.Combobox(
            f,
            textvariable=self.source,
            values=list(active_source_labels().values()),
            state="readonly",
            width=18,
        )
        if len(active_source_labels()) > 1:
            source.pack(anchor="w")
        source.bind("<<ComboboxSelected>>", self.refresh)
        table, self.tree = scroll_tree(
            f, columns=("a", "b", "kind"), show="headings", selectmode="browse", height=7
        )
        for key, label, width in (
            ("a", "Player 1", 250),
            ("b", "Player 2", 250),
            ("kind", "Preference", 110),
        ):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, stretch=False)
        table.pack(fill="both", expand=True, pady=5)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        row = ttk.Frame(f)
        self.a = tk.StringVar()
        self.b = tk.StringVar()
        self.kind = tk.StringVar(value="Prefer together")
        self.entries = []
        for col, (label, var) in enumerate((("Player 1", self.a), ("Player 2", self.b))):
            ttk.Label(row, text=label).grid(row=0, column=col, sticky="w")
            widget = ttk.Combobox(row, textvariable=var, state="readonly", width=12)
            widget.grid(row=1, column=col, sticky="ew", padx=(0, 6))
            self.entries.append(widget)
            row.columnconfigure(col, weight=1)
        ttk.Label(row, text="Preference").grid(row=0, column=2, sticky="w")
        ttk.Combobox(
            row,
            textvariable=self.kind,
            state="readonly",
            values=["Prefer together", "Prefer apart"],
            width=16,
        ).grid(row=1, column=2, sticky="ew")
        buttons = ttk.Frame(f)
        ttk.Button(buttons, text="Add / replace", command=self.save).pack(side="left")
        ttk.Button(buttons, text="Remove selected", command=self.remove).pack(side="left", padx=8)
        ttk.Button(buttons, text="Close", command=w.destroy).pack(side="right")
        self.status = tk.StringVar()
        status = wrap_label(ttk.Label(f, textvariable=self.status), 700)
        pin_footer(buttons, table, status)
        row.pack(side="bottom", fill="x", pady=(5, 0), before=table)
        self.refresh()

    def source_key(self):
        return next(k for k, v in active_source_labels().items() if v == self.source.get())

    def refresh(self, _=None):
        source = self.source_key()
        self.labels = {}
        for uid, p in self.store.data[source].items():
            self.labels[uid] = f"{p.get('label') or p.get('last_name') or uid} [{uid}]"
        self.ids = {label: uid for uid, label in self.labels.items()}
        for widget in self.entries:
            widget.configure(values=sorted(self.ids, key=str.casefold))
        self.a.set("")
        self.b.set("")
        self.tree.delete(*self.tree.get_children())
        self.items = {}
        for p in self.store.relationship_pairs(source):
            i = self.tree.insert(
                "",
                "end",
                values=(
                    self.labels[p["a"]],
                    self.labels[p["b"]],
                    "Prefer together" if p["kind"] == "friend" else "Prefer apart",
                ),
            )
            self.items[i] = p
        self.status.set(
            "Saved locally. Rebuild to apply changes."
            if len(self.labels) >= 2
            else "Build a successful schedule first to populate player profiles."
        )

    def select(self, _=None):
        selected = self.tree.selection()
        if selected and selected[0] in self.items:
            p = self.items[selected[0]]
            self.a.set(self.labels[p["a"]])
            self.b.set(self.labels[p["b"]])
            self.kind.set("Prefer together" if p["kind"] == "friend" else "Prefer apart")

    def save(self):
        try:
            self.store.set_relationship(
                self.source_key(),
                self.ids.get(self.a.get(), ""),
                self.ids.get(self.b.get(), ""),
                "friend" if self.kind.get() == "Prefer together" else "avoid",
            )
        except (ValueError, OSError) as e:
            messagebox.showerror("Could not save relationship", str(e), parent=self.window)
            return
        self.refresh()
        self.app.update_calculate_button()

    def remove(self):
        selected = self.tree.selection()
        if not selected or selected[0] not in self.items:
            return
        p = self.items[selected[0]]
        try:
            self.store.remove_relationship(self.source_key(), p["a"], p["b"])
        except (ValueError, OSError) as e:
            messagebox.showerror("Could not remove relationship", str(e), parent=self.window)
            return
        self.refresh()
        self.app.update_calculate_button()
