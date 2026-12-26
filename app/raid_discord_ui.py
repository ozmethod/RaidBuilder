"""Preview/copy Discord pings and full-resolution raid images."""

import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from player_profiles import SOURCE
from raid_discord import (
    discord_ids,
    left_out,
    messages,
    render_all_rosters,
    render_roster_image,
    roster_image,
)
from raid_gui_layout import fit_window, pin_footer, wrap_label
from raid_image_clipboard import copy_image

ALL_RAIDS = "all"  # stands for a raid's index in the drop-down's items


class DiscordExportDialog:
    def __init__(self, app, selected=None):
        self.app = app
        self.result = app.result
        self.raids = [(i, r) for i, r in enumerate(self.result["rosters"]) if r["members"]]
        if not self.raids:
            return
        store = getattr(app, "profile_store", None)
        profiles = store.data[SOURCE] if store else {}
        self.missing = left_out(self.result, profiles)
        self.window = tk.Toplevel(app.root)
        self.window.title("Discord roster export")
        fit_window(self.window, (1240, 800), (820, 520))
        self.window.transient(app.root)
        self.window.grab_set()
        f = ttk.Frame(self.window, padding=14)
        f.pack(fill="both", expand=True)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Discord roster export", font=("Segoe UI", 16, "bold")).pack(
            side="left"
        )
        ttk.Button(top, text="Raid-Helper publish…", command=self.open_raid_helper_draft).pack(
            side="right"
        )
        wrap_label(
            ttk.Label(
                f,
                text="Copy the message for player pings. Right-click the roster image to copy it separately.",
            ),
            800,
        ).pack(fill="x", pady=(2, 10))
        controls = ttk.Frame(f)
        controls.pack(fill="x", pady=(8, 0))
        self.selection = tk.StringVar()
        self.combo = ttk.Combobox(controls, textvariable=self.selection, state="readonly")
        self.combo.pack(side="left", fill="x", expand=True)
        self.combo.bind("<<ComboboxSelected>>", self.render)
        ttk.Button(controls, text="Previous", command=lambda: self.step(-1)).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(controls, text="Next", command=lambda: self.step(1)).pack(
            side="left", padx=(6, 0)
        )
        frame = ttk.Panedwindow(f, orient="horizontal")
        frame.pack(fill="both", expand=True, pady=8)
        left = ttk.Frame(frame)
        right = ttk.Frame(frame, padding=(10, 0, 0, 0))
        frame.add(left, weight=3)
        frame.add(right, weight=4)
        ttk.Label(left, text="Discord message", font=("Segoe UI", 11, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        self.preview = tk.Text(left, wrap="word", font=("Segoe UI", 10), width=28, height=8)
        scroll = ttk.Scrollbar(left, command=self.preview.yview)
        self.preview.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.preview.pack(side="left", fill="both", expand=True)
        ttk.Label(right, text="Raid image", font=("Segoe UI", 11, "bold")).pack(
            anchor="w", pady=(0, 4)
        )
        self.image_canvas = tk.Canvas(
            right, background="#101924", highlightthickness=0, width=380, height=300
        )
        self.image_canvas.pack(fill="both", expand=True)
        self.full_image = None
        self.image_key = None
        self.image_photo = None
        self.image_error = ""
        self.image_canvas.bind("<Configure>", self.fit_preview)
        self.image_menu = tk.Menu(self.window, tearoff=False)
        self.image_menu.add_command(label="Copy image", command=self.copy_raid_image)
        self.image_menu.add_command(label="Save image…", command=self.save_image)
        self.image_canvas.bind("<Button-3>", self.show_image_menu)
        self.image_canvas.bind("<Control-Button-1>", self.show_image_menu)
        self.status = tk.StringVar()
        status = wrap_label(ttk.Label(f, textvariable=self.status), 800)
        row = ttk.Frame(f)
        self.copy_message_button = ttk.Button(
            row, text="Copy message", style="Accent.TButton", command=self.copy
        )
        self.copy_message_button.pack(side="left")
        self.copy_image_button = ttk.Button(row, text="Copy image", command=self.copy_raid_image)
        self.copy_image_button.pack(side="left", padx=6)
        ttk.Button(row, text="Save image…", command=self.save_image).pack(side="left", padx=6)
        ttk.Button(row, text="Save all images…", command=self.save_all).pack(side="left")
        ttk.Button(row, text="Close", command=self.window.destroy).pack(side="right")
        pin_footer(row, frame, status)
        self.selected = selected
        self.refresh()

    def open_raid_helper_draft(self):
        from raid_helper_draft_ui import RaidHelperDraftDialog

        RaidHelperDraftDialog(self.window, self.result)

    def refresh(self):
        old = self.combo.current()
        self.items = []
        labels = []
        for i, r in self.raids:
            parts = messages(self.result, r)
            for j, part in enumerate(parts):
                self.items.append((i, r, part))
                labels.append(
                    f"{r['night']} · {r['name']}"
                    + (f" (message {j + 1}/{len(parts)})" if len(parts) > 1 else "")
                )
        if len(self.raids) > 1 or any(self.missing):
            self.items.append((ALL_RAIDS, None, ""))
            labels.append("All raids · image only")
        self.combo.configure(values=labels)
        preferred = next((j for j, (i, r, p) in enumerate(self.items) if i == self.selected), 0)
        self.combo.current(old if 0 <= old < len(self.items) else preferred)
        self.render()

    def current(self):
        return self.items[self.combo.current()]

    def render(self, _=None):
        _, r, part = self.current()
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", part)
        self.preview.configure(state="disabled")
        raid_index = self.current()[0]
        if self.image_key != raid_index:
            self.image_key = raid_index
            self.full_image = None
            self.image_error = ""
            try:
                self.full_image = (
                    render_all_rosters([r for _, r in self.raids], self.week_label(), self.missing)
                    if raid_index == ALL_RAIDS
                    else render_roster_image(r, self.week_label())
                )
            except (OSError, ValueError, ImportError) as e:
                self.image_error = str(e)
        self.copy_image_button.configure(
            state="normal" if self.full_image is not None else "disabled"
        )
        self.fit_preview()
        if raid_index == ALL_RAIDS:
            self.copy_message_button.configure(state="disabled")
            unrostered, no_signup = map(len, self.missing)
            self.status.set(
                "All raids in one image, without pings. Select a raid for its pings. "
                f"Signed up but not rostered: {unrostered}. "
                f"Parse on file but no signup: {no_signup}."
            )
            return
        ids = discord_ids(self.result)
        missing = sum(p["player_id"] not in ids for p in r["members"])
        self.copy_message_button.configure(state="normal" if part else "disabled")
        if not part:
            self.status.set(
                "No verified Discord IDs to ping for this raid. The image is still available."
            )
        elif missing:
            self.status.set(
                f"{missing} roster player(s) omitted from pings (no verified Discord ID)."
            )
        else:
            self.status.set("Copy the player pings and roster image separately.")

    def fit_preview(self, _=None):
        c = self.image_canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10:
            return
        if self.full_image is None:
            c.create_text(
                w / 2,
                h / 2,
                text=self.image_error or "No image available",
                fill="#f1f5f9",
                width=max(1, w - 32),
                justify="center",
            )
            return
        from PIL import Image, ImageTk

        preview = self.full_image.copy()
        preview.thumbnail((max(1, w - 16), max(1, h - 16)), Image.Resampling.LANCZOS)
        self.image_photo = ImageTk.PhotoImage(preview, master=self.window)
        c.create_image(w / 2, h / 2, image=self.image_photo)

    def show_image_menu(self, event):
        if self.full_image is None:
            return
        try:
            self.image_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.image_menu.grab_release()

    def copy_raid_image(self):
        if self.full_image is None:
            return
        try:
            copy_image(self.full_image, self.window.winfo_id())
        except (OSError, ValueError, TimeoutError, RuntimeError) as e:
            messagebox.showerror("Could not copy image", str(e), parent=self.window)
            return
        except Exception as e:
            messagebox.showerror(
                "Could not copy image", f"{e}\nUse Save raid image instead.", parent=self.window
            )
            return
        self.status.set(
            "Image of all raids copied. Paste into Discord."
            if self.image_key == ALL_RAIDS
            else "Full-resolution raid image copied. Paste into Discord. Copy message separately for pings."
        )

    def step(self, delta):
        self.combo.current(max(0, min(len(self.items) - 1, self.combo.current() + delta)))
        self.render()

    def copy(self):
        part = self.current()[2]
        if not part:
            return
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(part)
        self.status.set("Player pings copied. Paste into Discord.")

    def week_label(self):
        return next(
            (
                s.strip().removeprefix("Lockout week: ")
                for s in self.result.get("summary", [])
                if s.strip().startswith("Lockout week: ")
            ),
            "",
        )

    def save_all(self):
        directory = filedialog.askdirectory(
            parent=self.window, title="Choose folder for the raid images"
        )
        if not directory:
            return
        paths = []
        for _i, r in self.raids:
            stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", r["night"] + "_" + r["name"]).strip("_")
            path = Path(directory) / f"{stem}.png"
            j = 2
            while path.exists() or path in [p for _, p in paths]:
                path = Path(directory) / f"{stem}_{j}.png"
                j += 1
            paths.append((r, path))
        saved = 0
        try:
            for r, path in paths:
                roster_image(r, path, self.week_label())
                saved += 1
        except (OSError, ValueError, ImportError) as e:
            messagebox.showerror(
                "Could not export all images",
                f"Saved {saved} of {len(paths)} images. {e}",
                parent=self.window,
            )
            return
        self.status.set(
            f"Saved {saved} raid images. Select each raid message to copy its mentions."
        )

    def save_image(self):
        raid_index, r, _ = self.current()
        everything = raid_index == ALL_RAIDS
        title = "All_raids" if everything else r["night"] + "_" + r["name"]
        stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", title).strip("_")
        path = filedialog.asksaveasfilename(
            parent=self.window,
            defaultextension=".png",
            initialfile=stem + ".png",
            filetypes=[("PNG image", "*.png")],
        )
        if not path:
            return
        try:
            if everything:
                raids = [raid for _, raid in self.raids]
                render_all_rosters(raids, self.week_label(), self.missing).save(path, format="PNG")
            else:
                roster_image(r, path, self.week_label())
        except (OSError, ValueError, ImportError) as e:
            messagebox.showerror("Could not export roster image", str(e), parent=self.window)
            return
        self.status.set(
            "Image of all raids saved. Attach it in Discord."
            if everything
            else "Raid image saved. Attach it in Discord and paste the message separately."
        )
