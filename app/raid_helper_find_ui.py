"""Window that finds a week's Raid-Helper events and puts them in Signup sources."""

import tkinter as tk
from datetime import timedelta
from tkinter import messagebox, ttk

import raid_helper_find as finder
from raid_gui_layout import CARD, MUTED, fit_window, pin_footer, scrollable_form, wrap_label
from raid_helper import RaidHelperError
from raid_team_ui import run_in_background
from raid_types import base_name


class FindRaidsDialog:
    def __init__(self, app, max_events):
        self.app = app
        self.max_events = max_events
        self.events = []
        self.ticks = {}
        self.busy = False
        settings = finder.load_settings()
        self.window = d = tk.Toplevel(app.root)
        d.title("Find this week's raids")
        fit_window(d, (760, 620), (520, 420))
        d.transient(app.root)
        d.grab_set()
        outer = ttk.Frame(d, padding=14)
        outer.pack(fill="both", expand=True)
        fields = ttk.Frame(outer)
        fields.pack(fill="x")
        fields.columnconfigure(1, weight=1)
        current = finder.current_week(app.cfg["raid_helper"].get("event_timezone", ""))
        weeks = [current + timedelta(days=7 * i) for i in range(-4, 5)]
        self.weeks = {finder.week_label(week, current): week for week in weeks}
        self.week = tk.StringVar(value=finder.week_label(current, current))
        self.key = tk.StringVar(value=settings["api_key"])
        self.server = tk.StringVar(value=settings["server_id"] or finder.server_id_of(app.result))
        self.week_box = ttk.Combobox(
            fields, textvariable=self.week, values=list(self.weeks), state="readonly"
        )
        for row, (label, widget) in enumerate(
            (
                ("Raid week", self.week_box),
                (
                    "Server API key (/apikey)",
                    ttk.Entry(fields, textvariable=self.key, show="*"),
                ),
                ("Discord server ID", ttk.Entry(fields, textvariable=self.server)),
            )
        ):
            ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10))
            widget.grid(row=row, column=1, sticky="ew", pady=3)
        self.find_button = ttk.Button(fields, text="Find raids", command=self.find)
        self.find_button.grid(row=3, column=1, sticky="w", pady=(4, 0))
        self.holder, self.list = scrollable_form(
            outer, horizontal=False, style="Card.TFrame", background=CARD
        )
        self.holder.pack(fill="both", expand=True, pady=8)
        self.status = tk.StringVar(
            value="The key and server ID are saved on this computer after a successful search."
        )
        status = wrap_label(ttk.Label(outer, textvariable=self.status), 700)
        footer = ttk.Frame(outer)
        self.use_button = ttk.Button(
            footer,
            text="Use ticked events",
            style="Accent.TButton",
            command=self.use,
            state="disabled",
        )
        self.use_button.pack(side="right")
        ttk.Button(footer, text="Close", command=d.destroy).pack(side="left")
        pin_footer(footer, self.holder, status)
        d.bind("<Escape>", lambda _: d.destroy())

    def find(self):
        if self.busy:
            return
        try:
            key, server = finder.check_credentials(self.key.get(), self.server.get())
        except RaidHelperError as e:
            messagebox.showerror("Find raids", str(e), parent=self.window)
            return
        week, cfg = self.weeks[self.week.get()], self.app.cfg
        self.set_busy(True)
        self.show([])
        self.status.set("Asking Raid-Helper for the server's events…")

        def done(events, error):
            self.set_busy(False)
            if error:
                self.status.set(error)
                messagebox.showerror("Find raids", error, parent=self.window)
                return
            try:
                finder.save_settings(key, server)
                saved = ""
            except OSError as e:
                saved = f" The key could not be saved: {e}"
            self.show(events)
            self.status.set(
                (
                    f"{len(events)} event(s) in this week. Untick any that are not wanted."
                    if events
                    else "Raid-Helper has no events for this server in that week."
                )
                + saved
            )

        run_in_background(self.window, lambda: finder.find_week(week, server, key, cfg), done)

    def set_busy(self, busy):
        self.busy = busy
        self.find_button.configure(state="disabled" if busy else "normal")
        self.week_box.configure(state="disabled" if busy else "readonly")

    def show(self, events):
        self.events = events
        self.ticks = {}
        for child in self.list.winfo_children():
            child.destroy()
        for event in events:
            tick = self.ticks[event["id"]] = tk.BooleanVar(
                master=self.window, value=event["suggested"]
            )
            raid = (
                base_name(self.app.cfg["raids"][event["raid"]])
                if event["raid"]
                else "Raid not recognized"
            )
            ttk.Checkbutton(
                self.list,
                text=f"{event['date']:%a %b} {event['date'].day} · {raid} · "
                f"{event['title'] or event['id']}",
                variable=tick,
                command=self.update_button,
            ).pack(anchor="w", pady=(6, 0))
            details = [f"{event['signups']} signups"]
            if event["channel"]:
                details.insert(0, f"#{event['channel']}")
            if event["problem"]:
                details.append(event["problem"])
            ttk.Label(
                self.list, text=" · ".join(details), style="Card.TLabel", foreground=MUTED
            ).pack(anchor="w", padx=(24, 0))
        self.update_button()

    def ticked(self):
        return [e for e in self.events if self.ticks[e["id"]].get()]

    def update_button(self):
        self.use_button.configure(state="normal" if self.ticked() else "disabled")

    def use(self):
        events = self.ticked()
        problem = finder.conflict(events)
        if len(events) > self.max_events:
            problem = f"Use at most {self.max_events} events."
        if problem:
            messagebox.showerror("Find raids", problem, parent=self.window)
            return
        self.app.use_events([finder.EVENT_LINK + e["id"] for e in events])
        self.window.destroy()
