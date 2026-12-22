"""Preview, verify and publish native Raid-Helper announcements."""

import json
import os
import queue
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from raid_gui_layout import MUTED, fit_window, pin_footer, wrap_label
from raid_helper_draft import drafts, preview_text
from raid_helper_publish import Publisher, PublishError, confirmation_text, credential, snowflake

# Retain the advanced draft tools for a future release, without exposing
# either button in the current publishing workflow.
SHOW_ADVANCED_DRAFT_TOOLS = False


class RaidHelperDraftDialog:
    def __init__(self, parent, result):
        try:
            self.drafts = drafts(result)
        except ValueError as e:
            messagebox.showerror("Cannot prepare draft", str(e), parent=parent)
            return
        if not self.drafts:
            messagebox.showinfo(
                "No rosters", "Build a schedule with active rosters first.", parent=parent
            )
            return
        self.parent = parent
        self.publisher = Publisher()
        self.checked = None
        self.busy = False
        self.events = queue.Queue()
        self.window = tk.Toplevel(parent)
        self.window.title("Raid-Helper roster publishing")
        fit_window(self.window, (920, 710), (680, 520))
        self.window.transient(parent)
        self.window.grab_set()
        f = ttk.Frame(self.window, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Raid-Helper roster publishing", font=("Segoe UI", 15, "bold")).pack(
            anchor="w"
        )
        wrap_label(
            ttk.Label(
                f,
                text="Native player pings and Confirm / Cancel require Raid-Helper Premium. Check the live composition and confirmation statuses. Sync and publishing are not implemented yet.",
            ),
            850,
        ).pack(fill="x", pady=(4, 8))
        self.combo = ttk.Combobox(
            f,
            state="readonly",
            values=[
                f"{d['night']} · {d['title']} — {d['raid_count']} raid(s)" for d in self.drafts
            ],
        )
        self.combo.pack(fill="x")
        self.combo.current(0)
        self.combo.bind("<<ComboboxSelected>>", self.select)
        fields = ttk.Frame(f)
        fields.pack(fill="x", pady=(6, 0))
        fields.columnconfigure(1, weight=1)
        self.key = tk.StringVar(value=os.environ.get("RAID_HELPER_API_KEY", ""))
        self.channel = tk.StringVar()
        ttk.Label(fields, text="Server API key (/apikey)").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.key_entry = ttk.Entry(fields, textvariable=self.key, show="*")
        self.key_entry.grid(row=0, column=1, sticky="ew")
        ttk.Label(fields, text="Destination channel ID").grid(row=1, column=0, sticky="w", pady=4)
        self.channel_entry = ttk.Entry(fields, textvariable=self.channel)
        self.channel_entry.grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(
            fields, text="Key stays in memory only; source channel is prefilled.", foreground=MUTED
        ).grid(row=2, column=0, columnspan=2, sticky="w")
        frame = ttk.Frame(f)
        frame.pack(fill="both", expand=True, pady=8)
        self.preview = tk.Text(frame, wrap="word", font=("Segoe UI", 10), height=8)
        scroll = ttk.Scrollbar(frame, command=self.preview.yview)
        self.preview.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.preview.pack(side="left", fill="both", expand=True)
        row = ttk.Frame(f)
        self.save_btn = ttk.Button(row, text="Save draft JSON…", command=self.save)
        self.open_btn = ttk.Button(row, text="Open native comp", command=self.open_comp)
        if SHOW_ADVANCED_DRAFT_TOOLS:
            self.save_btn.pack(side="left")
            self.open_btn.pack(side="left")
        self.check_btn = ttk.Button(row, text="Check / refresh", command=self.check)
        self.check_btn.pack(side="left")
        self.sync_btn = ttk.Button(row, text="Sync comp (experimental)", command=self.sync)
        self.sync_btn.pack(side="left")
        self.publish_btn = ttk.Button(row, text="Publish Confirm / Cancel", command=self.publish)
        self.publish_btn.pack(side="left")
        self.close_btn = ttk.Button(row, text="Back to export", command=self.close)
        self.close_btn.pack(side="right")
        self.status = tk.StringVar(value="Check the live composition. Sync and publishing are not implemented yet.")
        status_label = wrap_label(ttk.Label(f, textvariable=self.status), 850)
        pin_footer(row, frame, status_label)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.select()

    def current(self):
        return self.drafts[self.combo.current()]

    def select(self, _=None):
        self.checked = None
        self.channel.set(self.current()["source_event"].get("channel_id", ""))
        self.status.set("Check the live composition. Sync and publishing are not implemented yet.")
        self.render()
        self.buttons()

    def render(self):
        text = preview_text(self.current())
        if self.checked:
            text = confirmation_text(self.checked) + "\n\n" + text
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", text)
        self.preview.configure(state="disabled")

    def buttons(self):
        idle = not self.busy
        enabled = "normal" if idle else "disabled"
        for w in (
            self.check_btn,
            self.close_btn,
            self.key_entry,
            self.channel_entry,
        ):
            w.configure(state=enabled)
        for w in (self.save_btn, self.open_btn):
            w.configure(state=enabled if SHOW_ADVANCED_DRAFT_TOOLS else "disabled")
        self.combo.configure(state="readonly" if idle else "disabled")
        self.sync_btn.configure(state="normal")
        self.publish_btn.configure(state="normal")

    def launch(self, action, work):
        self.busy = True
        self.buttons()
        self.status.set(action + "…")

        def task():
            try:
                self.events.put((action, work(), None))
            except (PublishError, ValueError) as e:
                self.events.put((action, None, str(e)))
            except Exception:
                self.events.put(
                    (
                        action,
                        None,
                        "Unexpected Raid-Helper response. Inspect the live comp/channel before retrying a write.",
                    )
                )

        threading.Thread(target=task, daemon=True).start()
        self.window.after(100, self.poll)

    def poll(self):
        try:
            action, result, error = self.events.get_nowait()
        except queue.Empty:
            self.window.after(100, self.poll)
            return
        self.busy = False
        self.checked = result
        if error:
            self.status.set(error)
            messagebox.showerror("Raid-Helper", error, parent=self.window)
        elif action == "Publishing":
            self.checked = None
            self.status.set(
                "Raid-Helper accepted the announcement request. Check Discord for the message, pings and buttons; refresh to read responses."
            )
            messagebox.showinfo(
                "Request accepted",
                "Check the destination Discord channel for the announcement and Confirm / Cancel buttons.",
                parent=self.window,
            )
        else:
            self.status.set(
                "Exact roster match. Refresh to view confirmations."
                if result["matched"]
                else "Roster differs from native comp. Correct it directly in Raid-Helper."
            )
        self.render()
        self.buttons()

    def check(self):
        draft = self.current()
        self.launch("Checking live composition", lambda: self.publisher.inspect(draft))

    def auth(self):
        try:
            return credential(self.key.get())
        except PublishError as e:
            messagebox.showerror("API key required", str(e), parent=self.window)
            return None

    def sync(self):
        messagebox.showinfo("Raid-Helper", "Not implemented yet", parent=self.window)

    def _sync_native(self):
        if not self.checked or self.checked["matched"]:
            return
        key = self.auth()
        if key is None:
            return
        draft = self.current()
        checked = self.checked
        if not messagebox.askyesno(
            "Replace native composition?",
            f"Event {draft['source_event']['event_id']} · {draft['title']}\n\nReplace the native composition with {draft['player_count']} players in {draft['group_count']} groups? This changes the existing composition and may update a previously synchronized Discord post. "
            "Raid-Helper does not document writing player IDs, so this attempt is experimental. If identity verification fails, nothing new will be announced; you may need to fix the composition in Raid-Helper. Test on a disposable event first.",
            parent=self.window,
        ):
            return
        self.launch("Synchronizing", lambda: self.publisher.synchronize(draft, checked, key))

    def publish(self):
        messagebox.showinfo("Raid-Helper", "Not implemented yet", parent=self.window)

    def _publish_native(self):
        if not self.checked or not self.checked["matched"]:
            return
        key = self.auth()
        if key is None:
            return
        draft = self.current()
        try:
            channel = snowflake(self.channel.get().strip(), "destination channel ID")
        except PublishError as e:
            messagebox.showerror("Check channel", str(e), parent=self.window)
            return
        if not messagebox.askyesno(
            "Publish native announcement?",
            f"Post {draft['title']} ({draft['night']}) to Discord channel {channel}?\n\n"
            f"Ping {draft['player_count']} rostered players and enable Confirm / Cancel. An existing synchronized announcement for this event may be replaced. Requires Premium.",
            parent=self.window,
        ):
            return
        self.launch("Publishing", lambda: self.publisher.publish(draft, channel, key))

    def open_comp(self):
        try:
            eid = snowflake(self.current()["source_event"].get("event_id"), "source event ID")
        except PublishError as e:
            messagebox.showerror("No native composition", str(e), parent=self.window)
            return
        webbrowser.open(f"https://raid-helper.xyz/raidplan/{eid}")

    def save(self):
        path = filedialog.asksaveasfilename(
            parent=self.window,
            defaultextension=".json",
            initialfile="raid_helper_LOCAL_DRAFT.json",
            filetypes=[("Local draft JSON", "*.json")],
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(self.current(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        except OSError as e:
            messagebox.showerror("Could not save draft", str(e), parent=self.window)
            return
        messagebox.showinfo(
            "Local draft saved",
            "This draft is not a Raid-Helper import file and has not been posted.",
            parent=self.window,
        )

    def close(self):
        if self.busy:
            return
        self.key.set("")
        self.window.destroy()
        if self.parent.winfo_exists():
            self.parent.grab_set()
