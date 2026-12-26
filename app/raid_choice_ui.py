"""Asks which raid an event is for, when Raid-Helper's details do not say."""

import tkinter as tk
from datetime import date
from tkinter import ttk

from raid_gui_layout import CARD, MUTED, fit_window, pin_footer, scrollable_form
from raid_types import base_name


class RaidChoiceDialog:
    """Modal window; `result` is {event id: raid type}, or None when cancelled."""

    def __init__(self, parent, events, raids):
        self.result = None
        self.window = d = tk.Toplevel(parent)
        d.title("Which raid is this?")
        d.transient(parent)
        fit_window(d, (560, 170 + 110 * min(len(events), 4)), (400, 260))
        outer = ttk.Frame(d, padding=12)
        outer.pack(fill="both", expand=True)
        viewport, form = scrollable_form(
            outer, horizontal=False, style="Card.TFrame", background=CARD
        )
        viewport.pack(fill="both", expand=True)
        ttk.Label(
            form,
            text="These events don't say which raid they are for. Choose one for each."
            if len(events) > 1
            else "This event doesn't say which raid it is for. Choose one.",
            style="Card.TLabel",
            wraplength=500,
        ).pack(anchor="w", pady=(0, 10))
        self.choices = {}
        for event in events:
            box = ttk.Frame(form, style="Card.TFrame")
            box.pack(fill="x", pady=(0, 14))
            ttk.Label(
                box,
                text=event["title"] or f"Event {event['id']}",
                style="Card.TLabel",
                font=("Segoe UI", 11, "bold"),
                wraplength=500,
            ).pack(anchor="w")
            details = [f"{date.fromisoformat(event['date']):%A, %B %d}"]
            if event["channel"]:
                details.append(f"#{event['channel']}")
            for text in (" · ".join(details), event["description"]):
                if text:
                    ttk.Label(
                        box, text=text, style="Card.TLabel", foreground=MUTED, wraplength=500
                    ).pack(anchor="w")
            row = ttk.Frame(box, style="Card.TFrame")
            row.pack(anchor="w", pady=(6, 0))
            choice = self.choices[event["id"]] = tk.StringVar(master=d)
            for raid_type, rc in raids.items():
                ttk.Radiobutton(
                    row,
                    text=base_name(rc),
                    value=raid_type,
                    variable=choice,
                    command=self.update,
                ).pack(side="left", padx=(0, 16))
        footer = ttk.Frame(outer)
        self.ok = ttk.Button(
            footer, text="Continue", style="Accent.TButton", command=self.accept, state="disabled"
        )
        self.ok.pack(side="right")
        ttk.Button(footer, text="Cancel", command=d.destroy).pack(side="left")
        pin_footer(footer, viewport)
        d.bind("<Escape>", lambda _: d.destroy())

    def update(self):
        done = all(choice.get() for choice in self.choices.values())
        self.ok.configure(state="normal" if done else "disabled")

    def accept(self):
        self.result = {event_id: choice.get() for event_id, choice in self.choices.items()}
        self.window.destroy()


def ask_raids(root, events, raids):
    """{event id: raid type} for every event, or None if the officer cancelled."""
    # Another pop-up, such as Team rosters, may be waiting for these signups.
    owner = root.grab_current()
    dialog = RaidChoiceDialog(owner.winfo_toplevel() if owner else root, events, raids)
    dialog.window.wait_visibility()
    dialog.window.grab_set()
    dialog.window.focus_set()
    root.wait_window(dialog.window)
    if owner and owner.winfo_exists():
        owner.grab_set()
    return dialog.result
