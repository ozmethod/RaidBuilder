"""Team rosters: share roster proposals through a common folder."""

import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import raid_log
import raid_team as team
from raid_editor import RosterEditor
from raid_gui_layout import (
    fit_window,
    pin_footer,
    scroll_text,
    scroll_tree,
    scrollable_form,
    wrap_label,
)
from raid_helper import RaidHelperError
from raid_team_diff_ui import open_compare, review_changes

HELP_FOLDER = (
    "Choose the shared folder everyone on your team can open, for example a synced "
    "Google Drive, OneDrive or Dropbox folder. Everyone must pick the same one."
)
HELP_GITHUB = (
    "Whoever sets up the team makes a private GitHub repository and an access token "
    "(see the README), then shares one team code. Paste it here and click Apply code."
)


def run_in_background(window, work, done):
    """Run work() off the window's thread, then done(result, error) back on it.

    Shared folders, GitHub and Raid-Helper can take many seconds to answer; the window must not
    freeze meanwhile. error is a message for the officer, or None. done is skipped
    when the window was closed in the meantime.
    """
    box = queue.Queue()

    def task():
        try:
            box.put((work(), None))
        except (team.TeamError, RaidHelperError, OSError) as e:
            box.put((None, str(e)))
        except Exception as e:
            raid_log.write("Background task")
            box.put((None, f"Unexpected problem: {e}"))

    def poll():
        if not window.winfo_exists():
            return
        try:
            result, error = box.get_nowait()
        except queue.Empty:
            window.after(50, poll)
            return
        done(result, error)

    threading.Thread(target=task, name="background-task", daemon=True).start()
    window.after(10, poll)


def edit_settings(parent, regrab=False):
    """Ask for this computer's name and where team files live. Returns the settings or None."""
    current = team.load_settings()
    d = tk.Toplevel(parent)
    d.title("Team settings")
    fit_window(d, (660, 520), (480, 340))
    d.transient(parent)
    d.grab_set()
    outer = ttk.Frame(d, padding=14)
    outer.pack(fill="both", expand=True)
    ttk.Label(outer, text="Team settings", font=("Segoe UI", 14, "bold")).pack(anchor="w")
    holder, body = scrollable_form(outer, horizontal=False)
    holder.pack(fill="both", expand=True, pady=(8, 0))
    body.columnconfigure(1, weight=1)
    name = tk.StringVar(value=current["name"])
    backend = tk.StringVar(value=current["backend"])
    folder = tk.StringVar(value=current["folder"])
    repo, token = tk.StringVar(value=current["repo"]), tk.StringVar(value=current["token"])
    branch, code = tk.StringVar(value=current["branch"]), tk.StringVar()
    ttk.Label(body, text="Your name").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
    ttk.Entry(body, textvariable=name).grid(row=0, column=1, sticky="ew", pady=4)
    wrap_label(
        ttk.Label(
            body,
            text="Your name is shown next to every roster you save.",
            style="Muted.TLabel",
        ),
        520,
    ).grid(row=1, column=0, columnspan=2, sticky="ew")
    choice = ttk.Frame(body)
    choice.grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 2))
    ttk.Label(choice, text="Keep team files in").pack(anchor="w")
    ttk.Radiobutton(
        choice, text="A shared folder (synced or network drive)", variable=backend, value="folder"
    ).pack(anchor="w")
    ttk.Radiobutton(
        choice, text="A private GitHub repository", variable=backend, value="github"
    ).pack(anchor="w")

    folder_box = ttk.Frame(body)
    folder_box.columnconfigure(0, weight=1)
    ttk.Entry(folder_box, textvariable=folder).grid(row=0, column=0, sticky="ew", pady=4)

    def browse():
        chosen = filedialog.askdirectory(
            parent=d, title="Shared team folder", initialdir=folder.get() or None
        )
        if chosen:
            folder.set(chosen)

    ttk.Button(folder_box, text="Browse…", command=browse).grid(row=0, column=1, padx=(6, 0))
    wrap_label(ttk.Label(folder_box, text=HELP_FOLDER, style="Muted.TLabel"), 520).grid(
        row=1, column=0, columnspan=2, sticky="ew"
    )

    git_box = ttk.Frame(body)
    git_box.columnconfigure(1, weight=1)
    ttk.Label(git_box, text="Team code").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
    ttk.Entry(git_box, textvariable=code).grid(row=0, column=1, sticky="ew", pady=4)

    def apply_code():
        try:
            parsed = team.parse_team_code(code.get())
        except team.TeamError as e:
            messagebox.showwarning("Team code", str(e), parent=d)
            return
        repo.set(parsed["repo"])
        token.set(parsed["token"])
        branch.set(parsed["branch"])
        code.set("")

    ttk.Button(git_box, text="Apply code", command=apply_code).grid(row=0, column=2, padx=(6, 0))
    ttk.Label(git_box, text="Repository").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
    ttk.Entry(git_box, textvariable=repo).grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)
    ttk.Label(git_box, text="Access token").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
    ttk.Entry(git_box, textvariable=token, show="•").grid(
        row=2, column=1, columnspan=2, sticky="ew", pady=4
    )
    ttk.Label(git_box, text="Branch (optional)").grid(
        row=3, column=0, sticky="w", pady=4, padx=(0, 8)
    )
    ttk.Entry(git_box, textvariable=branch).grid(row=3, column=1, columnspan=2, sticky="ew", pady=4)

    def copy_code():
        try:
            if not team.valid_repo(repo.get().strip()) or not token.get().strip():
                raise team.TeamError("Fill in the repository and access token first.")
            text = team.make_team_code(repo.get(), token.get(), branch.get())
        except team.TeamError as e:
            messagebox.showwarning("Team code", str(e), parent=d)
            return
        d.clipboard_clear()
        d.clipboard_append(text)
        messagebox.showinfo(
            "Team code copied",
            "The team code is on your clipboard. Send it to your officers privately: "
            "anyone who has it can read and write the team's files.",
            parent=d,
        )

    ttk.Button(git_box, text="Copy team code", command=copy_code).grid(
        row=4, column=1, sticky="w", pady=(6, 0)
    )
    wrap_label(ttk.Label(git_box, text=HELP_GITHUB, style="Muted.TLabel"), 520).grid(
        row=5, column=0, columnspan=3, sticky="ew", pady=(6, 0)
    )

    def show_backend(*_):
        if backend.get() == "github":
            folder_box.grid_remove()
            git_box.grid(row=3, column=0, columnspan=2, sticky="ew")
        else:
            git_box.grid_remove()
            folder_box.grid(row=3, column=0, columnspan=2, sticky="ew")

    backend.trace_add("write", show_backend)
    show_backend()
    saved = {}

    def close():
        d.destroy()
        if regrab:
            parent.grab_set()

    def save():
        if not name.get().strip():
            messagebox.showwarning("Team settings", "Enter your name.", parent=d)
            return
        github = backend.get() == "github"
        if github and not (repo.get().strip() and token.get().strip()):
            messagebox.showwarning(
                "Team settings", "Paste the team code, or enter the repository and token.", parent=d
            )
            return
        if not github and not folder.get().strip():
            messagebox.showwarning("Team settings", "Choose the shared folder.", parent=d)
            return
        try:
            result = team.save_settings(
                name.get(),
                folder.get(),
                backend=backend.get(),
                repo=repo.get(),
                token=token.get(),
                branch=branch.get(),
            )
        except (team.TeamError, OSError) as e:
            messagebox.showerror("Team settings", str(e), parent=d)
            return
        saved.update(result)
        save_button.configure(state="disabled", text="Checking…")

        def checked(_, error):
            if error:
                messagebox.showwarning(
                    "Team settings",
                    f"Saved, but the team files cannot be reached right now:\n\n{error}",
                    parent=d,
                )
            close()

        run_in_background(d, lambda: team.open_repo(result), checked)

    d.protocol("WM_DELETE_WINDOW", close)
    buttons = ttk.Frame(outer)
    save_button = ttk.Button(buttons, text="Save", style="Accent.TButton", command=save)
    save_button.pack(side="right")
    ttk.Button(buttons, text="Cancel", command=close).pack(side="right", padx=6)
    pin_footer(buttons, holder)
    d.wait_window()
    return dict(saved) or None


def ready_settings(parent, regrab=False):
    """Settings with a name and a folder, asking for them first when missing."""
    settings = team.load_settings()
    if not team.is_configured(settings):
        settings = edit_settings(parent, regrab)
        if not settings:
            return None
    return settings


def ask_save_proposal(parent, editor, regrab=False):
    """Ask for a note and save the editor's draft as a proposal. Returns its file name or None."""
    settings = ready_settings(parent, regrab)
    if not settings:
        return None
    try:
        week = team.week_of(editor.original)
        complete = team.roster_complete(editor)
    except team.TeamError as e:
        messagebox.showinfo("Team rosters", str(e), parent=parent)
        return None
    d = tk.Toplevel(parent)
    d.title("Save proposal")
    fit_window(d, (560, 300), (440, 270))
    d.transient(parent)
    d.grab_set()
    outer = ttk.Frame(d, padding=14)
    outer.pack(fill="both", expand=True)
    ttk.Label(outer, text="Save as a proposal", font=("Segoe UI", 14, "bold")).pack(anchor="w")
    body = ttk.Frame(outer)
    body.pack(fill="x")
    wrap_label(
        ttk.Label(
            body,
            text=f"Raid week {week}. Saved by {settings['name']} to {team.describe(settings)}.",
        ),
        500,
    ).pack(fill="x", pady=(4, 6))
    if not complete:
        wrap_label(
            ttk.Label(body, text="Some seats are still open, so this is saved as unfinished."),
            500,
        ).pack(fill="x", pady=(0, 6))
    ttk.Label(body, text="Note for your team (optional)").pack(anchor="w")
    note = tk.StringVar()
    entry = ttk.Entry(body, textvariable=note)
    entry.pack(fill="x", pady=(3, 0))
    entry.focus_set()
    saved, busy = {}, []

    def close():
        d.destroy()
        if regrab:
            parent.grab_set()

    def save():
        if busy:
            return
        try:
            files = team.proposal_files(editor, settings["name"], note.get(), editor.team_parent)
        except team.TeamError as e:
            messagebox.showerror("Could not save proposal", str(e), parent=d)
            return

        def finished(name, error):
            busy.clear()
            if error:
                for b in (save_button, cancel_button):
                    b.configure(state="normal")
                save_button.configure(text="Save proposal")
                messagebox.showerror("Could not save proposal", error, parent=d)
                return
            editor.team_parent = saved["name"] = name
            close()

        busy.append(True)
        cancel_button.configure(state="disabled")
        save_button.configure(state="disabled", text="Saving…")
        run_in_background(d, lambda: team.open_repo(settings).add_proposal(*files), finished)

    # A save that has started is allowed to finish, so its outcome is always known.
    d.protocol("WM_DELETE_WINDOW", lambda: None if busy else close())
    entry.bind("<Return>", lambda _: save())
    buttons = ttk.Frame(outer)
    save_button = ttk.Button(buttons, text="Save proposal", style="Accent.TButton", command=save)
    save_button.pack(side="right")
    cancel_button = ttk.Button(buttons, text="Cancel", command=close)
    cancel_button.pack(side="right", padx=6)
    pin_footer(buttons, body)
    d.wait_window()
    return saved.get("name")


def save_from_editor(dialog):
    """The Save proposal button inside either roster editor."""
    name = ask_save_proposal(dialog.window, dialog.editor, regrab=True)
    if name:
        dialog.status.set("Saved to the team folder. Teammates can see it in Team rosters.")


def load_roster(
    app,
    doc,
    name,
    base,
    *,
    headline,
    source,
    message,
    confirm=None,
    notify=True,
    extra=None,
    review=False,
):
    """Lay a roster (a saved proposal, or the current schedule) onto signups and install it.

    The result replaces the app's schedule exactly as a finished build does. A roster
    with open seats cannot be a schedule, so it opens in the editor instead.
    `confirm(report)` may veto before anything changes. With review=True the officer
    first sees what would change from the current schedule and can cancel.
    Returns True when installed.
    """
    before = base or (app.result, app.last_successful_request)
    result, request, doc = team.with_pugs(*team.with_onyxia(*before, doc), doc)
    when = team.local_label(doc["created_at"])
    try:
        editor = RosterEditor(result, request)
        before_doc = (
            team.build_proposal(RosterEditor(*before), "Current schedule") if review else None
        )
        report = team.import_proposal(editor, doc, name)
        after_doc = team.build_proposal(editor, doc["author"]) if review else None
    except (ValueError, team.TeamError) as e:
        messagebox.showerror("Could not load roster", str(e), parent=app.root)
        return False
    seen = None
    if review:
        seen = (
            editor.cfg,
            {"Your current schedule": before_doc, f"{doc['author']}'s roster, {when}": after_doc},
        )
        labels = list(seen[1])
        if not review_changes(
            app.root, *seen[:1], before_doc, after_doc, *labels, "Load as schedule"
        ):
            return False
    if confirm is not None and not confirm(report):
        return False
    try:
        output = editor.result(headline=headline)
    except ValueError as e:
        messagebox.showinfo(
            "Opening in the editor",
            f"This roster cannot be used as a schedule yet:\n\n{e}\n\n"
            "It is opened in the editor so you can fix that, then Apply changes.",
            parent=app.root,
        )
        # PUGs the roster brought along exist only in the extended signups.
        app.open_editor(
            proposal=(doc, name), base=base if result is before[0] else (result, request)
        )
        return False
    output.update(extra or {}, team_source=source, loaded_as_is=True)
    app.install_result(output, request, message(report))
    app.adopt_recruits(request)
    if seen:
        app.last_changes = (seen[0], seen[1], *list(seen[1]))
    if notify:
        extra = []
        if report["structure_changed"] and base is None:
            extra.append("It opens different raids than the schedule you had.")
        if report["signups_changed"]:
            extra.append("Signups have changed since it was saved.")
        extra.extend(report["unopened"])
        if extra or report["notes"]:
            messagebox.showinfo(
                "Team roster loaded",
                "\n".join([*extra, *report["notes"][:25]]),
                parent=app.root,
            )
    return True


def install_proposal(app, doc, name, base=None, review=False):
    """Load a team proposal as the current schedule."""
    when = team.local_label(doc["created_at"])
    return load_roster(
        app,
        doc,
        name,
        base,
        review=review,
        headline=f"TEAM ROSTER — {doc['author']}, saved {when}"
        + (f" ({doc['note']})" if doc["note"] else "")
        + ". Loaded from the shared folder; not solver-certified optimal.",
        source={
            "proposal": name,
            "author": doc["author"],
            "created_at": doc["created_at"],
            "note": doc["note"],
        },
        message=lambda report: (
            f"Loaded {doc['author']}'s team roster saved {when} ({report['placed']} players)."
        ),
    )


def refresh_signups(app):
    """Reload the Setup tab's events, then lay the current schedule onto the new signups."""
    app.load_team_signups(
        done=lambda: finish_refresh(app),
        failed=lambda: app.status.set("Signups were not refreshed. Nothing was changed."),
    )


def finish_refresh(app):
    base = app.team_base
    fresh, current = base[0], app.result
    if not (current and app.last_successful_request and current["metrics"]["raids"]):
        app.status.set(
            f"Signups refreshed ({len(fresh['planning_rows'])} signups). "
            "No schedule is loaded; Team rosters will use these signups."
        )
        return
    try:
        same_week = team.week_of(current) == team.week_of(fresh)
    except team.TeamError:
        same_week = False
    if not same_week:
        messagebox.showinfo(
            "Refresh signups",
            "These events are for a different raid week than the loaded schedule, "
            "so the schedule was left as it is.",
            parent=app.root,
        )
        return
    try:
        doc = team.build_proposal(
            RosterEditor(current, app.last_successful_request), "Current schedule"
        )
    except ValueError as e:
        messagebox.showerror("Refresh signups", str(e), parent=app.root)
        return
    previous = current.get("team_source")
    stamp = team.iso_time(team.utc_now())

    def confirm(report):
        if not report["signups_changed"]:
            app.status.set("Signups are unchanged. The schedule was left as it is.")
            return False
        if not report["notes"]:
            return True
        return messagebox.askyesno(
            "Refresh signups",
            "The signups have changed. These seats will open:\n\n"
            + "\n".join(report["notes"][:25])
            + "\n\nThe roster is then opened in the editor so you can fill them. Continue?",
            parent=app.root,
        )

    def message(report):
        text = f"Signups refreshed. {report['placed']} of {report['total']} seats kept."
        return " ".join([text, *report["unopened"]])

    load_roster(
        app,
        doc,
        (previous or {}).get("proposal"),
        base,
        headline=f"SIGNUPS REFRESHED {stamp} — the previous roster was laid onto the new "
        "signups; not solver-certified optimal.",
        source=previous,
        message=message,
        confirm=confirm,
        notify=False,
        extra={"refreshed_at": stamp},
    )


def import_notice(report):
    """Plain-words summary of an import, for the editor's status line and a message box."""
    text = f"Loaded {report['placed']} of {report['total']} players from the team proposal."
    extra = []
    if report["structure_changed"]:
        extra.append(
            "It opens different raids than your schedule, so it is now your starting point."
        )
    if report["signups_changed"]:
        extra.append("Signups have changed since it was saved.")
    extra.extend(report["unopened"])
    return text, extra, report["notes"]


class TeamDialog:
    def __init__(self, app):
        self.app = app
        self.docs = {}
        self.week = None
        self.final = None
        self.busy = self.again = False  # team files are being read; refresh once more after
        self.window = window = tk.Toplevel(app.root)
        window.title("Team rosters")
        fit_window(window, (1040, 640), (780, 480))
        window.transient(app.root)
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Team rosters", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        self.where = tk.StringVar()
        wrap_label(ttk.Label(outer, textvariable=self.where), 980).pack(fill="x", pady=(2, 4))
        picker = ttk.Frame(outer)
        picker.pack(fill="x", pady=(0, 8))
        ttk.Label(picker, text="Raid week (Tuesday)").pack(side="left")
        self.week_var = tk.StringVar()
        self.week_box = ttk.Combobox(picker, textvariable=self.week_var, state="readonly", width=22)
        self.week_box.pack(side="left", padx=8)
        self.week_box.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.archived = set()
        self.show_archived = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            picker, text="Show archived", variable=self.show_archived, command=self.refresh
        ).pack(side="left", padx=(8, 0))
        self.archive_button = ttk.Button(picker, text="Archive old raids", command=self.archive_old)
        self.archive_button.pack(side="left", padx=8)
        self.restore_button = ttk.Button(picker, text="Restore week", command=self.restore_week)
        self.restore_button.pack(side="left")

        body = ttk.Panedwindow(outer, orient="horizontal")
        left = ttk.Frame(body)
        right = ttk.Frame(body, padding=(8, 0, 0, 0))
        body.add(left, weight=4)
        body.add(right, weight=3)
        body.pack(fill="both", expand=True)
        ttk.Label(left, text="Proposals, newest first", font=("Segoe UI", 11, "bold")).pack(
            anchor="w"
        )
        holder, self.tree = scroll_tree(
            left,
            columns=("author", "when", "score", "note"),
            show="headings",
            selectmode="browse",
        )
        for key, title, width in (
            ("author", "Author", 110),
            ("when", "Saved", 130),
            ("score", "Score", 70),
            ("note", "Note", 220),
        ):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=50, stretch=key == "note")
        self.tree.tag_configure("final", background="#1f4d2e")
        holder.pack(fill="both", expand=True, pady=(5, 0))
        self.tree.bind("<<TreeviewSelect>>", self.show)
        self.tree.bind("<Double-Button-1>", lambda _: self.import_selected())
        self.title = tk.StringVar(value="Select a proposal")
        ttk.Label(right, textvariable=self.title, font=("Segoe UI", 11, "bold")).pack(anchor="w")
        text_holder, self.detail = scroll_text(
            right, wrap="word", height=12, width=40, relief="flat", font=("Segoe UI", 10)
        )
        text_holder.pack(fill="both", expand=True, pady=(5, 0))
        self.detail.configure(state="disabled")

        self.status = tk.StringVar()
        status = wrap_label(ttk.Label(outer, textvariable=self.status), 980)
        buttons = ttk.Frame(outer)
        self.save_button = ttk.Button(
            buttons, text="Save current schedule…", command=self.save_current
        )
        self.save_button.pack(side="left")
        self.import_button = ttk.Button(
            buttons,
            text="Load as schedule",
            style="Accent.TButton",
            command=self.import_selected,
        )
        self.import_button.pack(side="left", padx=6)
        self.final_button = ttk.Button(buttons, text="Mark as final", command=self.mark_final)
        self.final_button.pack(side="left")
        self.clear_button = ttk.Button(buttons, text="Clear final", command=self.clear_final)
        self.clear_button.pack(side="left", padx=6)
        self.compare_button = ttk.Button(buttons, text="Compare rosters…", command=self.compare)
        self.compare_button.pack(side="left")
        self.last_button = ttk.Button(
            buttons, text="Changes from last load…", command=self.show_last_changes
        )
        self.last_button.pack(side="left", padx=6)
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")
        self.settings_button = ttk.Button(buttons, text="Settings…", command=self.settings)
        self.settings_button.pack(side="right", padx=6)
        ttk.Button(buttons, text="Refresh", command=self.refresh).pack(side="right")
        pin_footer(buttons, body, status)
        self.refresh()

    # ------------------------------------------------------------------
    def context_week(self):
        """The raid week of the loaded schedule or signups, or None."""
        context = self.app.team_context()
        if context is None:
            return None
        try:
            return team.week_of(context[0])
        except team.TeamError:
            return None

    def editor(self):
        """A fresh editor on the current schedule or signups, used for comparing and saving."""
        return RosterEditor(*self.app.team_context())

    def set_detail(self, text):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    def selected_name(self):
        picked = self.tree.selection()
        return picked[0] if picked else None

    def settings(self):
        edit_settings(self.window)
        self.refresh()

    def team_files(self, text, work, done):
        """Run one team-files operation in the background; the window stays usable."""
        self.busy = True
        self.status.set(text)
        self.update_buttons()

        def finished(result, error):
            self.busy = False
            self.update_buttons()
            done(result, error)
            if self.again and not self.busy and self.window.winfo_exists():
                self.refresh()

        run_in_background(self.window, work, finished)

    def refresh(self, select=None):
        """Read the week list and the chosen week's proposals, then show them."""
        if self.busy:
            self.again = True
            return
        self.again = False
        keep = select or self.selected_name()
        settings = team.load_settings()
        self.where.set(
            f"{settings['name'] or 'No name set'}  ·  "
            f"{team.describe(settings) or 'No shared folder or repository set'}"
        )
        own = self.context_week()
        chosen = (self.week_var.get().split() or [""])[0]
        show_archived = self.show_archived.get()
        found = {"weeks": [], "archived": set(), "proposals": [], "problems": [], "final": None}

        def pick(weeks):
            """(weeks to list, the one to show)"""
            if own and own not in weeks:
                weeks = sorted([*weeks, own], reverse=True)
            return weeks, chosen if chosen in weeks else (own or (weeks[0] if weeks else None))

        if not team.is_configured(settings):
            found["weeks"], found["week"] = pick([])
            self.render(
                found, keep, "Choose your name and where the team files are kept in Settings."
            )
            return

        def work():
            repo = team.open_repo(settings)
            archived = repo.archived_weeks()
            weeks = [w for w in repo.weeks() if show_archived or w not in archived]
            weeks, week = pick(weeks)
            found.update(weeks=weeks, week=week, archived=archived)
            if week:
                found["proposals"], found["problems"] = repo.proposals(week)
                found["final"] = repo.current_final(week)
            return found

        def done(_, error):
            if error:
                found.setdefault("week", None)
                if found["week"] is None:
                    found["weeks"], found["week"] = pick([])
                found["proposals"] = []
                self.render(found, keep, error)
            elif not found["week"]:
                self.render(
                    found,
                    keep,
                    "Nothing has been shared yet. Build a schedule and save it to start.",
                )
            else:
                count, bad = len(found["proposals"]), len(found["problems"])
                message = f"Raid week {found['week']}: " + (
                    f"{count} proposal(s)." if count else "nothing saved yet."
                )
                self.render(
                    found, keep, message + (f" {bad} file(s) could not be read." if bad else "")
                )

        self.team_files("Reading the team files…", work, done)

    def render(self, found, keep, message):
        self.archived, self.week, self.final = found["archived"], found["week"], found["final"]
        self.week_box.configure(values=[self.week_label(w) for w in found["weeks"]])
        self.week_var.set(self.week_label(self.week) if self.week else "")
        context = self.app.team_context()
        if context is not None and not found["proposals"] and self.context_week() is None:
            try:
                team.week_of(context[0])
            except team.TeamError as e:
                message = f"{message} {e}"
        self.status.set(message)
        self.tree.delete(*self.tree.get_children())
        self.docs = {}
        for item in found["proposals"]:
            self.docs[item["name"]] = item["doc"]
            doc = item["doc"]
            is_final = bool(self.final and self.final["proposal"] == item["name"])
            self.tree.insert(
                "",
                "end",
                iid=item["name"],
                values=(
                    doc["author"],
                    team.local_label(doc["created_at"]),
                    f"{doc['score']:,}",
                    ("FINAL  " if is_final else "") + doc["note"],
                ),
                tags=("final",) if is_final else (),
            )
        if keep in self.docs:
            self.tree.selection_set(keep)
        elif self.docs:
            self.tree.selection_set(next(iter(self.docs)))
        else:
            self.set_detail("")
            self.title.set("Select a proposal")
        self.update_buttons()

    def week_label(self, week):
        return f"{week}  (archived)" if week in self.archived else week

    def compare_sources(self):
        """{label: roster document} for the compare window: proposals and the current schedule."""
        sources = {}

        def add(label, doc):
            unique, n = label, 2
            while unique in sources:
                unique, n = f"{label} ({n})", n + 1
            sources[unique] = doc
            return unique

        names = {}
        for name, doc in self.docs.items():
            final = bool(self.final and self.final["proposal"] == name)
            label = (
                ("FINAL  " if final else "")
                + f"{doc['author']}, {team.local_label(doc['created_at'])}"
                + (f"  ({doc['note']})" if doc["note"] else "")
            )
            names[name] = add(label, doc)
        current = None
        context = self.app.team_context()
        if (
            context is not None
            and not context[0].get("signups_only")
            and (self.context_week() == self.week)
        ):
            try:
                current = add("Your current schedule", team.build_proposal(self.editor(), "You"))
            except (ValueError, team.TeamError):
                current = None
        return sources, names, current

    def compare(self):
        sources, names, current = self.compare_sources()
        if len(sources) < 2:
            messagebox.showinfo(
                "Compare rosters",
                "Comparing needs two rosters: two saved proposals, or one proposal and a "
                "schedule loaded for this week.",
                parent=self.window,
            )
            return
        after = names.get(self.selected_name()) or next(iter(sources))
        final = self.final["proposal"] if self.final else None
        before = next(
            (
                label
                for label in (names.get(final), current, *names.values())
                if label and label != after
            ),
            None,
        )
        open_compare(self.window, self.app.cfg, sources, before, after)

    def show_last_changes(self):
        if self.app.last_changes:
            cfg, sources, before, after = self.app.last_changes
            open_compare(self.window, cfg, sources, before, after)

    def write_files(self, title, text, work, then=None):
        """Change the team files, then show the week again."""

        def done(result, error):
            if error:
                messagebox.showerror(title, error, parent=self.window)
            self.refresh()
            if not error and then:
                then(result)

        self.team_files(text, work, done)

    def archive_old(self):
        """Archive every finished week in the team files that is not archived yet."""
        settings = ready_settings(self.window)
        if not settings:
            return

        def report(done):
            messagebox.showinfo(
                "Team rosters",
                f"Archived {len(done)} finished week(s): {', '.join(done)}."
                if done
                else "No finished weeks to archive.",
                parent=self.window,
            )

        self.write_files(
            "Team rosters",
            "Archiving finished weeks…",
            lambda: team.open_repo(settings).archive_old(settings["name"]),
            report,
        )

    def restore_week(self):
        settings, week = ready_settings(self.window), self.week
        if not settings or week not in self.archived:
            return
        self.write_files(
            "Team rosters",
            f"Restoring {week}…",
            lambda: team.open_repo(settings).set_archived(week, False, settings["name"]),
        )

    def update_buttons(self):
        """Buttons follow what is loaded; none works while the team files are being used."""
        configured = team.is_configured(team.load_settings())
        ready = configured and self.week is not None
        picked = self.selected_name() in self.docs
        context = self.app.team_context()
        has_schedule = (
            context is not None
            and not context[0].get("signups_only")
            and self.context_week() is not None
        )
        for button, usable in (
            (self.archive_button, configured),
            (self.restore_button, ready and self.week in self.archived),
            (self.save_button, has_schedule),
            (self.compare_button, len(self.docs) + has_schedule >= 2),
            (self.last_button, self.app.last_changes),
            (self.import_button, picked),
            (self.final_button, picked),
            (self.clear_button, ready and self.final and self.final["proposal"]),
            (self.settings_button, True),
        ):
            button.configure(state="normal" if usable and not self.busy else "disabled")
        self.week_box.configure(state="disabled" if self.busy else "readonly")

    def show(self, _=None):
        self.update_buttons()
        name = self.selected_name()
        doc = self.docs.get(name)
        if not doc:
            return
        self.title.set(f"{doc['author']}  ·  {team.local_label(doc['created_at'])}")
        lines = []
        if self.final and self.final["proposal"] == name:
            lines.append(
                f"This is the FINAL roster (marked by {self.final['author']} "
                f"on {team.local_label(self.final['created_at'])})."
            )
        elif self.final and self.final["proposal"]:
            lines.append(f"The final roster is a different proposal ({self.final['author']}).")
        if doc["note"]:
            lines.append(f"Note: {doc['note']}")
        lines.append(f"Score: {doc['score']:,}")
        if not doc["complete"]:
            lines.append("Unfinished: some seats are open.")
        if doc.get("parent"):
            lines.append(f"Based on: {doc['parent']}")
        if self.context_week() == self.week:
            try:
                editor = self.editor()
                if team.signup_fingerprint(editor.rows, editor.cfg) != doc["signup_fingerprint"]:
                    lines.append("Signups have changed since this was saved.")
            except (ValueError, KeyError, TypeError):
                pass
        lines.append("")
        reference = self.docs.get(self.final["proposal"]) if self.final else None
        if reference and reference is not doc:
            changes = team.roster_changes(doc, reference)
            lines.append(
                "Different from the final roster:"
                if changes
                else "Same raids for everyone as the final roster."
            )
            cfg = self.app.cfg
            for who, mine, theirs in changes[:40]:
                lines.append(
                    f"  {who}: {team.seat_text(mine, cfg) or 'not seated'}"
                    f"  (final: {team.seat_text(theirs, cfg) or 'not seated'})"
                )
        if doc["warnings"]:
            lines.append("")
            lines.append("Warnings:")
            lines.extend(f"  {w}" for w in doc["warnings"][:15])
        self.set_detail("\n".join(lines))

    # ------------------------------------------------------------------
    def save_current(self):
        try:
            editor = self.editor()
        except ValueError as e:
            messagebox.showerror("Team rosters", str(e), parent=self.window)
            return
        name = ask_save_proposal(self.window, editor)
        if name:
            self.week_var.set(team.week_of(editor.original))
            self.refresh(select=name)

    def import_selected(self):
        """Open a proposal in the editor, loading the signups it was built on if needed."""
        name = self.selected_name()
        if name not in self.docs or self.busy:
            return
        app, doc, week = self.app, self.docs[name], self.week
        context = app.team_context()
        same_week = context is not None and self.context_week() == week
        live = same_week and context[0] is app.result and not context[0].get("signups_only")
        if (
            app.result
            and not live
            and not messagebox.askyesno(
                "Replace current schedule?",
                f"Load {doc['author']}'s roster as the current schedule? "
                "The schedule you have now will be replaced.",
                parent=self.window,
            )
        ):
            return
        if same_week:
            # Same week already loaded here: use these (live) signups. A schedule that is
            # already there is compared first, and the officer confirms from that view.
            base = None if context[0] is app.result else context
            if install_proposal(app, doc, name, base, review=live) and self.window.winfo_exists():
                self.window.destroy()
            return
        settings = team.load_settings()

        def opened():
            if self.window.winfo_exists():
                self.window.destroy()
                install_proposal(app, doc, name, app.team_base)

        def failed():
            if self.window.winfo_exists():
                self.status.set("The signups could not be loaded. Nothing was changed.")

        def fetched(info, error):
            if error:
                self.status.set("The roster was not loaded.")
                messagebox.showerror("Could not open roster", error, parent=self.window)
                return
            app.load_team_signups(snapshot=info, done=opened, failed=failed)

        self.team_files(
            "Loading the signups saved with this roster…",
            lambda: team.open_repo(settings).week_info(week),
            fetched,
        )

    def mark_final(self):
        name = self.selected_name()
        if name not in self.docs:
            return
        doc = self.docs[name]
        settings = ready_settings(self.window)
        if not settings:
            return
        if not doc["complete"] and not messagebox.askyesno(
            "Mark as final",
            "This proposal still has open seats. Mark it as final anyway?",
            parent=self.window,
        ):
            return
        week = self.week
        self.write_files(
            "Could not mark final",
            "Marking the roster as final…",
            lambda: team.open_repo(settings).set_final(week, name, settings["name"]),
        )

    def clear_final(self):
        settings = ready_settings(self.window)
        if not settings or not self.final:
            return
        week = self.week
        self.write_files(
            "Could not clear final",
            "Clearing the final roster…",
            lambda: team.open_repo(settings).set_final(week, None, settings["name"]),
        )
