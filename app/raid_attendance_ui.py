"""Read-only raid attendance history browser."""

import tkinter as tk
from datetime import date
from tkinter import ttk

import raid_attendance as attendance
from raid_attendance_view import (
    separate_raids,
    visible_weeks,
    week_label,
    week_raids,
    week_single_raid,
    week_unrostered,
)
from raid_gui_layout import fit_window, scroll_tree, wrap_label
from raid_types import is_separate, kind_label


class AttendanceDialog:
    def __init__(self, app):
        self.window = window = tk.Toplevel(app.root)
        window.title("Attendance history")
        fit_window(window, (1040, 680), (760, 480))
        window.transient(app.root)
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Attendance history", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        wrap_label(
            ttk.Label(
                outer,
                text="Exported rosters represent presumed attendance, not verified participation.",
            )
        ).pack(fill="x", pady=(2, 6))

        nav = ttk.Frame(outer)
        nav.pack(fill="x", pady=(0, 8))
        self.previous = ttk.Button(nav, text="‹ Older", command=lambda: self.navigate(1))
        self.previous.pack(side="left")
        self.week = tk.StringVar()
        self.week_box = ttk.Combobox(nav, textvariable=self.week, state="readonly", width=25)
        self.week_box.pack(side="left", fill="x", expand=True, padx=6)
        self.week_box.bind("<<ComboboxSelected>>", self.show_week)
        self.next = ttk.Button(nav, text="Newer ›", command=lambda: self.navigate(-1))
        self.next.pack(side="left")
        ttk.Button(nav, text="Refresh", command=self.refresh).pack(side="left", padx=(8, 0))

        footer = ttk.Frame(outer)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        self.status = tk.StringVar()
        ttk.Label(footer, textvariable=self.status, wraplength=580).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(footer, text="Close", command=window.destroy).pack(side="right")
        pane = ttk.Panedwindow(outer, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left = ttk.Frame(pane)
        right = ttk.Frame(pane, padding=(8, 0, 0, 0))
        pane.add(left, weight=3)
        pane.add(right, weight=4)
        ttk.Label(left, text="Raid nights", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        holder, self.raids = scroll_tree(
            left, columns=("seats", "bench"), show="tree headings", selectmode="browse"
        )
        for key, title, width in (
            ("#0", "Date / raid", 188),
            ("seats", "Seats", 58),
            ("bench", "Bench*", 64),
        ):
            self.raids.heading(key, text=title)
            self.raids.column(key, width=width, minwidth=42, stretch=key == "#0")
        holder.pack(fill="both", expand=True, pady=(5, 0))
        self.raids.bind("<<TreeviewSelect>>", self.show_raid)
        wrap_label(ttk.Label(left, text="* Bench is shared by all runs of the same event.")).pack(
            fill="x", pady=(5, 0)
        )

        self.detail = tk.StringVar(value="Select a raid")
        ttk.Label(right, textvariable=self.detail, font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.counts = tk.StringVar()
        wrap_label(ttk.Label(right, textvariable=self.counts)).pack(fill="x", pady=(3, 5))
        holder, self.members = scroll_tree(
            right, columns=("player", "detail"), show="headings", selectmode="browse"
        )
        for key, title, width in (
            ("player", "Player", 158),
            ("detail", "Role / signup / assignment", 208),
        ):
            self.members.heading(key, text=title)
            self.members.column(key, width=width, minwidth=80, stretch=True)
        holder.pack(fill="both", expand=True)
        self.weeks = []
        self.items = {}
        self.history = {"weeks": {}}
        self.refresh()

    def refresh(self):
        selected = self.week.get()
        try:
            _, self.history = attendance.read_history(attendance.ATTENDANCE_PATH)
            self.weeks = visible_weeks(self.history)
            # Validate projections before exposing them to the GUI.
            for week in self.weeks:
                week_raids(self.history, week)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.history = {"weeks": {}}
            self.weeks = []
            self.week_box.configure(values=[])
            self.week.set("")
            self.show_week()
            self.status.set(f"Unable to read attendance history: {exc}")
            return
        labels = [week_label(w) for w in self.weeks]
        self.week_box.configure(values=labels)
        if labels:
            self.week.set(selected if selected in labels else labels[0])
        else:
            self.week.set("")
        self.show_week()

    def navigate(self, offset):
        index = self.week_box.current() + offset
        if 0 <= index < len(self.weeks):
            self.week_box.current(index)
            self.show_week()

    def show_week(self, _event=None):
        index = self.week_box.current()
        self.previous.configure(state="normal" if 0 <= index < len(self.weeks) - 1 else "disabled")
        self.next.configure(state="normal" if index > 0 else "disabled")
        self.raids.delete(*self.raids.get_children())
        self.items = {}
        self.show_raid()
        if index < 0:
            self.status.set(
                "No raid attendance recorded yet. Open Discord Export after building a raid schedule."
            )
            return
        raids = week_raids(self.history, self.weeks[index])
        unrostered = week_unrostered(self.history, self.weeks[index])
        nights = {}
        for raid in raids:
            key = (raid["date"], raid["night_key"])
            if key not in nights:
                day = (
                    date.fromisoformat(raid["date"]).strftime("%A, %b %d")
                    if raid["date"]
                    else raid["night_key"]
                )
                nights[key] = self.raids.insert("", "end", text=day, open=True)
            item = self.raids.insert(
                nights[key],
                "end",
                text=raid["name"],
                values=(f"{raid['rostered_count']}/{raid['size']}", len(raid["bench"])),
            )
            self.items[item] = raid
        week = self.weeks[index]
        for kind in separate_raids(self.history, week):
            name = kind_label(kind)
            item = self.raids.insert("", "end", text=f"{name}: unrostered players", values=("", ""))
            self.items[item] = {
                "kind": "unrostered",
                "players": week_unrostered(self.history, week, separate=kind),
                "raid": name,
            }
        if any(not is_separate(r["raid_type"]) for r in raids):
            item = self.raids.insert("", "end", text="Unrostered players", values=("", ""))
            self.items[item] = {"kind": "unrostered", "players": unrostered}
            item = self.raids.insert("", "end", text="Players in only one raid", values=("", ""))
            self.items[item] = {
                "kind": "single",
                "players": week_single_raid(self.history, self.weeks[index]),
            }
        self.status.set(
            f"{len(raids)} raids • {sum(r['rostered_count'] for r in raids)} rostered seats"
        )
        if self.items:
            first = next(iter(self.items))
            self.raids.selection_set(first)
            self.raids.focus(first)
            self.show_raid()

    def show_raid(self, _event=None):
        self.members.delete(*self.members.get_children())
        selection = self.raids.selection()
        raid = self.items.get(selection[0]) if selection else None
        if raid is None:
            self.detail.set("Select a raid")
            self.counts.set("")
            return
        if raid.get("kind") == "single":
            people = raid["players"]
            self.detail.set("Players in only one raid")
            self.counts.set(f"{len(people)} player(s) rostered in exactly one raid this week")
            for person in people:
                where = person["raid"] + (f" ({person['date']})" if person["date"] else "")
                self.members.insert("", "end", values=(person["name"], where))
            return
        if raid.get("kind") == "unrostered":
            people = raid["players"]
            only = raid.get("raid")
            self.detail.set(f"{only}: unrostered players" if only else "Unrostered players")
            self.counts.set(
                f"{len(people)} signed up"
                + (f" for {only} but not in it" if only else " this week but not in any raid")
                if people
                else "Everyone who signed up"
                + (f" for {only}" if only else " this week")
                + " is rostered"
            )
            for person in people:
                detail = person["status"].title()
                if person["raids"]:
                    detail += f" ({person['raids']})"
                self.members.insert("", "end", values=(person["name"], detail))
            return
        self.detail.set(raid["name"])
        self.counts.set(
            f"{raid['rostered_count']}/{raid['size']} seats • {len(raid['bench'])} on event bench"
        )
        for member in sorted(raid["members"], key=lambda m: m["name"].casefold()):
            detail = " / ".join(
                x for x in (member["role"].title(), member["class"], member["spec"]) if x
            )
            self.members.insert("", "end", values=(member["name"], detail))
        if raid["untracked_count"]:
            self.members.insert(
                "",
                "end",
                values=(
                    f"{raid['untracked_count']} untracked seat(s)",
                    "PUGs or unverified identities",
                ),
            )
