"""Manual Warcraft Logs refresh and character matching for this week's signups."""

import queue
import threading
import time
import tkinter as tk
from collections import Counter
from tkinter import messagebox, simpledialog, ttk

import raid_log
from player_profiles import require_active_source
from raid_gui_layout import (
    VACANT_ROW,
    fit_window,
    pin_footer,
    scroll_text,
    scroll_tree,
    scrollable_form,
    wrap_label,
)
from raid_paths import FROZEN
from raid_types import for_events
from raid_wcl import (
    LOOKUP_WATCHDOG_SECONDS,
    ZONES,
    WCLClient,
    WCLError,
    WCLQuotaError,
    WCLRequestCache,
    character_reference,
    guild_reference,
    load_local_credentials,
    local_credentials_enabled,
    metric_for,
    profile_targets,
    recent_parse,
    report_candidate_score,
    report_code,
    report_owners,
    report_target_groups,
    save_local_credentials,
    signup_targets,
    spec_for,
    suggest_class_only_matches,
    suggest_report_matches,
    target_key,
)


def format_score(score, field):
    if not score:
        return "—"
    if score["status"] == "no_logs":
        return "No logs"
    value = score.get(field)
    return "—" if value is None else f"{value:.1f}"


def parse_table_columns(detailed=False, zones=None):
    """Build raid columns from the current WCL registry, not raid sizes."""
    if detailed:
        return [
            ("player", "Character / profile", 145),
            ("spec", "Class/spec", 150),
            ("role", "Role", 70),
            ("raid", "Raid", 125),
            ("character", "Character", 165),
            ("median", "Median", 70),
            ("best", "Best", 70),
            ("updated", "Updated (UTC)", 155),
            ("status", "Status", 225),
        ]
    zones = ZONES if zones is None else zones
    return [
        ("player", "Player", 145),
        ("character", "Character / spec", 205),
        *[
            (
                f"{raid}:med_best",
                f"{zone_initials(zone[2])} Med/Best",
                145,
            )
            for raid, zone in zones.items()
        ],
        ("status", "Status", 230),
    ]


def zone_initials(name):
    """'BD' for Barrow Deeps; a single word such as Onyxia stays readable."""
    words = name.split()
    return "".join(word[0].upper() for word in words) if len(words) > 1 else name


def parse_record_status(record, failed=False):
    if failed:
        return "Failed"
    if not record:
        return "Unlinked"
    score = record.get("score")
    if not score:
        return "Ready to refresh"
    return "No logs" if score["status"] == "no_logs" else "Saved"


def parse_table_summary(targets, records, errors, weekly=None, zones=None):
    """Return display rows and exact record indices. Never mix or rank alts."""
    zones = ZONES if zones is None else zones
    groups = {}
    for i, (uid, _) in enumerate(targets):
        groups.setdefault(uid, []).append(i)
    profile_mode = weekly is not None
    weekly = set(weekly or ())
    rows = []
    for uid, indices in groups.items():
        # Prefer the current signup display name over an old alias.
        current = [i for i in indices if (uid, target_key(targets[i][1])) in weekly]
        name = targets[(current or indices)[0]][1]["signup_name"]
        descriptions = set()
        linked_ids = set()
        for i in indices:
            t = targets[i][1]
            record = records[i]
            descriptions.add(
                (
                    t["signup_name"].casefold(),
                    t["class"],
                    t["spec"],
                    t["role"],
                )
            )
            if record:
                linked_ids.add(record["character_id"])
        if len(descriptions) == 1 and len(linked_ids) <= 1:
            t = targets[indices[0]][1]
            names = {
                records[i]["score"]["character_name"]
                for i in indices
                if records[i] and records[i].get("score")
            }
            character = next(iter(names)) if len(names) == 1 else ""
            if not character and linked_ids:
                character = f"ID {next(iter(linked_ids))}"
            spec = f"{t['class'].title()} / {t['spec'].title()}"
            character_text = f"{character} · {spec}" if character else spec
        else:
            character_text = "Multiple — see details"
        values = [name, character_text]
        for raid in zones:
            matching = [i for i in indices if targets[i][1]["raid_type"] == raid]
            if len(matching) > 1:
                values.append("Multiple")
            elif not matching:
                values.append("—")
            else:
                i = matching[0]
                record = records[i]
                score = record.get("score") if record else None
                if score:
                    if score["status"] == "no_logs":
                        values.append("No logs")
                    else:
                        values.append(
                            f"{format_score(score, 'median')} / {format_score(score, 'best')}"
                        )
                else:
                    status = parse_record_status(record, i in errors)
                    label = "Linked" if status == "Ready to refresh" else status
                    values.append(label)
        statuses = Counter(parse_record_status(records[i], i in errors) for i in indices)
        status = " · ".join(f"{count} {label.lower()}" for label, count in statuses.items())
        if profile_mode and not current:
            status = "Profile only · " + status
        rows.append((f"p:{uid}", indices, tuple([*values, status])))
    # Disambiguate identical display names explicitly without merging identities.
    name_counts = Counter(values[0].casefold() for _, _, values in rows)
    rows = [
        (iid, indices, (f"{values[0]} ({iid[2:]})", *values[1:]))
        if name_counts[values[0].casefold()] > 1
        else (iid, indices, values)
        for iid, indices, values in rows
    ]
    return sorted(rows, key=lambda row: (row[2][0].casefold(), row[0]))


def parse_sort_rows(rows, column, reverse=False, numeric=False, combined=False):
    """Sort saved percentiles numerically, with missing/ambiguous values last."""
    if combined:
        # Missing median sorts after saved medians; best breaks equal-median ties.
        # Missing values stay last in either direction.
        direction = -1 if reverse else 1
        scored, missing = [], []
        for row in rows:
            try:
                median, best = (
                    None if part.strip() == "—" else float(part.strip())
                    for part in row[2][column].split("/")
                )
            except (ValueError, TypeError, AttributeError):
                missing.append(row)
                continue
            if median is None and best is None:
                missing.append(row)
                continue
            key = (
                median is None,
                direction * (median or 0),
                best is None,
                direction * (best or 0),
            )
            scored.append((key, row))
        return [row for _, row in sorted(scored, key=lambda v: v[0])] + missing
    if not numeric:
        return sorted(rows, key=lambda row: str(row[2][column]).casefold(), reverse=reverse)
    scored, missing = [], []
    for row in rows:
        try:
            scored.append((float(row[2][column]), row))
        except (ValueError, TypeError):
            missing.append(row)
    return [row for _, row in sorted(scored, key=lambda v: v[0], reverse=reverse)] + missing


# Guild import is untested against the live WCL API, so it is offered only when
# running from source, never in the packaged .exe.
SHOW_GUILD_IMPORT = not FROZEN


class WCLDialog:
    def __init__(self, app, result=None, config=None, saved_only=False):
        self.app = app
        self.store = app.profile_store
        result = app.result if result is None else result
        self.source = result["profile_source"]
        require_active_source(self.source)
        if config is None:
            config = for_events(
                app.last_successful_request["config"], result.get("event_sources", {})
            )
        self.profile_import_enabled = (
            config.get("warcraft_logs", {}).get("profile_import_enabled", True) is True
        )
        self.saved_only = saved_only
        self.config = config
        self.targets = [
            (uid, t)
            for uid, t in signup_targets(result["planning_rows"], self.source, config)
            if uid in self.store.data[self.source]
        ]
        self.week_targets = list(self.targets)
        if self.profile_import_enabled:
            # Current signups win exact duplicates. Historical candidates are
            # for WCL management only and never become weekly availability.
            combined = {(uid, target_key(t)): (uid, t) for uid, t in self.week_targets}
            for uid, t in profile_targets(self.store.data[self.source], config):
                combined.setdefault((uid, target_key(t)), (uid, t))
            self.targets = list(combined.values())
        elif saved_only:
            self.targets = [
                (uid, record["target"])
                for uid, records in self.store.wcl_cache(self.source).items()
                for record in records
            ]
        self.window = tk.Toplevel(app.root)
        self.window.title("Warcraft Logs • Parse data")
        fit_window(self.window, (1180, 720), (750, 480))
        self.window.transient(app.root)
        self.window.grab_set()
        self.running = False
        self.stop = threading.Event()
        self.events = queue.Queue()
        self.errors = {}
        if not isinstance(getattr(app, "wcl_lookup_cache", None), WCLRequestCache):
            app.wcl_lookup_cache = WCLRequestCache()
        self.lookup_cache = app.wcl_lookup_cache
        self.cache_metadata = tk.BooleanVar(value=True)
        self.reuse_recent = tk.BooleanVar(value=True)
        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Warcraft Logs parse data", font=("Segoe UI", 16, "bold")).pack(
            anchor="w"
        )
        wrap_label(
            ttk.Label(
                outer,
                text=(
                    "Current signups and saved player profiles are included automatically. "
                    "Historical profiles do not establish raid availability. Enable Parse Night on Setup to use matching saved scores."
                    if self.profile_import_enabled
                    else "Link the actual signed character, then refresh public parses for this week’s signups. Median and best averages are stored locally; no automatic lookups. Enable Parse Night on Setup to use saved scores for one roster."
                ),
            ),
            1100,
        ).pack(fill="x", pady=(3, 8))
        body, form = scrollable_form(outer)
        self.body = body
        body.pack(fill="both", expand=True)
        local_save = local_credentials_enabled()
        client_id, secret, warning = load_local_credentials()
        self.client_id = tk.StringVar(value=client_id)
        self.secret = tk.StringVar(value=secret)
        self.credential_status = tk.StringVar(value=warning)
        credentials = ttk.LabelFrame(
            form,
            text="WCL API credentials" + (" (local testing)" if local_save else " (not saved)"),
            padding=8,
        )
        credentials.pack(fill="x")
        credentials.columnconfigure(1, weight=1)
        for i, (label, var, masked) in enumerate(
            (("Client ID", self.client_id, False), ("Client secret", self.secret, True))
        ):
            ttk.Label(credentials, text=label).grid(
                row=i, column=0, sticky="w", padx=(0, 8), pady=3
            )
            ttk.Entry(credentials, textvariable=var, show="*" if masked else "").grid(
                row=i, column=1, sticky="ew", pady=3
            )
        if local_save:
            ttk.Button(credentials, text="Save credentials", command=self.save_credentials).grid(
                row=2, column=0, sticky="w", pady=(6, 0)
            )
            ttk.Label(credentials, textvariable=self.credential_status, wraplength=600).grid(
                row=2, column=1, sticky="ew", pady=(6, 0)
            )
        cache_options = ttk.LabelFrame(form, text="Reduce API usage", padding=6)
        cache_options.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(
            cache_options,
            text="Cache character, guild and report lookups",
            variable=self.cache_metadata,
        ).pack(anchor="w")
        ttk.Checkbutton(
            cache_options,
            text="Reuse parses refreshed within the last 24 hours",
            variable=self.reuse_recent,
        ).pack(anchor="w")
        self.summary_help = (
            "Double-click a player to open their profile. Use Character details to manage "
            "individual raid records, or select players to refresh all their linked records."
        )
        self.table_help = ttk.Label(form, text=self.summary_help, wraplength=700)
        self.table_help.pack(anchor="w", pady=8)
        actions = ttk.Frame(form)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Button(actions, text="View lookup errors…", command=self.show_errors).pack(side="left")
        self.buttons = []
        if self.profile_import_enabled:
            self.pending_button = ttk.Button(
                actions, text="Review pending characters…", command=self.review_pending
            )
            self.pending_button.pack(side="left", padx=6)
            self.buttons.append(self.pending_button)
        self.detailed_view = False
        self.detail_uids = set()
        self.row_groups = {}
        self.sort_column = "player"
        self.sort_reverse = False
        self.view_button = ttk.Button(actions, text="Character details…", command=self.toggle_view)
        self.view_button.pack(side="left", padx=6)
        self.buttons.append(self.view_button)
        table, self.tree = scroll_tree(
            form, columns=(), show="headings", selectmode="extended", height=12
        )
        self.configure_table()
        self.tree.bind("<Double-1>", self.open_player_profile)
        table.pack(fill="both", expand=True)
        footer = ttk.Frame(outer)
        footer_buttons = [("Import characters from raid log…", self.import_report)]
        if SHOW_GUILD_IMPORT:
            footer_buttons.append(("Import guild characters (level 60)…", self.import_guild))
        footer_buttons += [
            ("Link selected…", self.link),
            ("Unlink selected", self.unlink),
            ("Refresh selected", lambda: self.refresh(False)),
            ("Refresh all linked", lambda: self.refresh(True)),
        ]
        for label, command in footer_buttons:
            b = ttk.Button(footer, text=label, command=command)
            b.pack(side="left", padx=3)
            self.buttons.append(b)
        self.close_btn = ttk.Button(footer, text="Close", command=self.close)
        self.close_btn.pack(side="right")
        self.status = tk.StringVar()
        self.progress = ttk.Progressbar(outer, mode="determinate")

        pin_footer(footer, body, wrap_label(ttk.Label(outer, textvariable=self.status), 1100))
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.render()
        self.status.set(
            f"{len(self.row_groups)} players · {len(self.targets)} current and historical raid/spec records. Only linked records can be refreshed."
            if self.profile_import_enabled and self.targets
            else f"{len(self.row_groups)} players · {len(self.targets)} saved links. Load signup sources to add new characters."
            if saved_only
            else f"{len(self.row_groups)} players · {len(self.targets)} signed raid/spec records. Only linked records can be refreshed."
            if self.targets
            else "No eligible character signups with stable player IDs were found."
        )

    def review_pending(self):
        if self.running:
            return
        characters = self.store.pending_wcl_characters(self.source)
        if not characters:
            messagebox.showinfo(
                "No pending characters",
                "There are no saved unmatched report characters.",
                parent=self.window,
            )
            return
        ReportImportDialog(
            self,
            dict(zone="Saved report characters", title="Pending review", characters=characters),
        )

    def new_client(self):
        metadata = getattr(self, "cache_metadata", None)
        cache = getattr(self, "lookup_cache", None)
        return WCLClient(
            self.client_id.get(),
            self.secret.get(),
            cache=cache,
            cache_metadata=metadata is None or bool(metadata.get()),
        )

    def save_credentials(self):
        if not messagebox.askyesno(
            "Save API credentials?",
            "Your credentials will be encrypted using a shared application key. "
            "This protects against casual inspection, but is not secure against someone "
            "with access to the application. Please keep the file private.\n\n"
            "Save locally?",
            icon="warning",
            default="no",
            parent=self.window,
        ):
            return
        try:
            save_local_credentials(self.client_id.get(), self.secret.get())
        except (OSError, ValueError):
            self.credential_status.set(
                "Could not save data/wcl_credentials.json. Check that the test folder is writable."
            )
        else:
            self.credential_status.set("Saved locally in data/wcl_credentials.json (encrypted).")

    def configure_table(self):
        columns = parse_table_columns(self.detailed_view)
        self.tree.configure(columns=[key for key, _, _ in columns])
        for key, label, width in columns:
            self.tree.heading(key, text=label, command=lambda col=key: self.sort_by(col))
            self.tree.column(key, width=width, minwidth=55, stretch=False)
        self.tree.xview_moveto(0)

    def sort_by(self, column):
        self.sort_reverse = not self.sort_reverse if column == self.sort_column else False
        self.sort_column = column
        self.render()

    def visible_record_indices(self):
        if not self.detailed_view:
            return list(range(len(self.targets)))
        return [i for i, (uid, _) in enumerate(self.targets) if uid in self.detail_uids]

    def set_table_view(self, detailed, selected=None, *, select_records=True):
        if self.running or self.detailed_view == detailed:
            return
        indices = self.selections() if selected is None else selected
        if detailed:
            if not indices:
                messagebox.showinfo(
                    "Select a player",
                    "Select or double-click a player to view their records.",
                    parent=self.window,
                )
                return
            self.detail_uids = {self.targets[i][0] for i in indices}
            # The view is filtered by identity, not row number, so sorting and
            # refresh do not bring unrelated players back into the detail view.
            indices = [i for i, (uid, _) in enumerate(self.targets) if uid in self.detail_uids]
            names = list(dict.fromkeys(self.targets[i][1]["signup_name"] for i in indices))
            label = (
                names[0]
                if len(self.detail_uids) == 1
                else f"{len(self.detail_uids)} selected players"
            )
            self.table_help.configure(
                text=f"Character details — {label}. Refresh all linked applies only to the players shown."
            )
        else:
            # Return to the focused players even if the user cleared the detail selection.
            indices = self.visible_record_indices()
            self.detail_uids.clear()
            self.table_help.configure(text=self.summary_help)
        self.tree.selection_remove(*self.tree.selection())
        self.detailed_view = detailed
        self.sort_column = "player"
        self.sort_reverse = False
        self.configure_table()
        self.view_button.configure(
            text="Back to player summary" if detailed else "Character details…"
        )
        self.render()
        selected_rows = [
            iid for iid, group in self.row_groups.items() if set(group).intersection(indices)
        ]
        if selected_rows:
            if select_records:
                self.tree.selection_set(selected_rows)
            self.tree.see(selected_rows[0])

    def toggle_view(self):
        self.set_table_view(not self.detailed_view)

    def open_player_profile(self, event):
        if self.running:
            return "break"
        iid = self.tree.identify_row(event.y)
        indices = self.row_groups.get(iid, [])
        if indices:
            from player_profiles_ui import ProfilesDialog

            uid, _ = self.targets[indices[0]]
            ProfilesDialog(
                self.app, choose=(self.source, uid), parent=self.window, on_close=self.render
            )
        return "break"

    def detailed_rows(self, records, weekly):
        for i in self.visible_record_indices():
            uid, t = self.targets[i]
            record = records[i]
            score = record.get("score") if record else None
            label = (
                f"{score['character_name']} ({record['character_id']})"
                if score
                else str(record["character_id"])
                if record
                else "Unlinked"
            )
            status = parse_record_status(record, i in self.errors)
            if status == "Failed":
                status = "Failed — View lookup errors"
            if self.profile_import_enabled and (uid, target_key(t)) not in weekly:
                status = "Profile only · " + status
            yield (
                str(i),
                [i],
                (
                    t["signup_name"],
                    f"{t['class'].title()} / {t['spec'].title()}",
                    t["role"].title(),
                    ZONES[t["raid_type"]][2],
                    label,
                    format_score(score, "median"),
                    format_score(score, "best"),
                    score["updated_at"][:16].replace("T", " ") if score else "—",
                    status,
                ),
            )

    def render(self):
        selected = self.tree.selection()
        for item in self.tree.get_children():
            self.tree.delete(item)
        weekly = {(uid, target_key(t)) for uid, t in self.week_targets}
        records = [self.store.wcl_record(self.source, uid, t) for uid, t in self.targets]
        if self.detailed_view:
            rows = list(self.detailed_rows(records, weekly))
        else:
            rows = parse_table_summary(
                self.targets, records, self.errors, weekly if self.profile_import_enabled else None
            )
        columns = parse_table_columns(self.detailed_view)
        keys = [key for key, _, _ in columns]
        index = keys.index(self.sort_column)
        metric = self.sort_column.rsplit(":", 1)[-1]
        rows = parse_sort_rows(
            rows,
            index,
            reverse=self.sort_reverse,
            numeric=metric in ("median", "best"),
            combined=metric == "med_best",
        )
        self.row_groups = {iid: indices for iid, indices, _ in rows}
        for key, label, _ in columns:
            arrow = (" ▼" if self.sort_reverse else " ▲") if key == self.sort_column else ""
            self.tree.heading(key, text=label + arrow)
        for iid, indices, values in rows:
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=values,
                tags=("lookup_error",) if any(i in self.errors for i in indices) else (),
            )
        self.tree.tag_configure("lookup_error", background=VACANT_ROW)
        if selected:
            self.tree.selection_set([i for i in selected if self.tree.exists(i)])
        if self.profile_import_enabled:
            count = len(self.store.pending_wcl_characters(self.source))
            self.pending_button.configure(text=f"Review pending characters ({count})…")

    def error_report(self):
        messages = []
        for i, error in sorted(self.errors.items()):
            uid, t = self.targets[i]
            record = self.store.wcl_record(self.source, uid, t) or {}
            score = record.get("score") or {}
            label = score.get("character_name") or "Character"
            messages.append(
                f"{t['signup_name']} | {label} (ID {record.get('character_id', 'unknown')}) | {ZONES[t['raid_type']][2]} | {t['class'].title()} / {t['spec'].title()} ({t['role']}) | WCL spec {spec_for(t)}, metric {metric_for(t).upper()}\n{error}"
            )
        return "\n\n".join(messages) or "No row lookup errors in this session."

    def show_errors(self):
        report = self.error_report()
        dialog = tk.Toplevel(self.window)
        dialog.title("Warcraft Logs lookup errors")
        fit_window(dialog, (850, 500), (480, 300))
        dialog.transient(self.window)
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame, text="Lookup errors (current session)", font=("Segoe UI", 13, "bold")
        ).pack(anchor="w", pady=(0, 8))
        holder, output = scroll_text(frame, wrap="word", height=12)
        holder.pack(fill="both", expand=True)
        output.insert("1.0", report)
        output.configure(state="disabled")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(8, 0))

        def copy():
            dialog.clipboard_clear()
            dialog.clipboard_append(report)

        ttk.Button(buttons, text="Copy errors", command=copy).pack(side="left")

        def close():
            dialog.destroy()
            self.window.grab_set()

        ttk.Button(buttons, text="Close", command=close).pack(side="right")
        dialog.grab_set()
        dialog.protocol("WM_DELETE_WINDOW", close)

    def selections(self):
        return sorted({i for iid in self.tree.selection() for i in self.row_groups[iid]})

    def refine_character_selection(self, selected):
        """Avoid accidentally applying one character ID to multiple alts."""
        if not selected:
            return False
        if len(selected) == 1:
            return True
        identities = {
            (
                self.targets[i][0],
                self.targets[i][1]["class"],
                self.targets[i][1]["signup_name"].strip().casefold(),
            )
            for i in selected
        }
        ids = {
            record["character_id"]
            for i in selected
            if (record := self.store.wcl_record(self.source, *self.targets[i]))
        }
        if len(identities) == 1 and (self.detailed_view or len(ids) <= 1):
            return True
        if not self.detailed_view:
            self.set_table_view(True, selected, select_records=False)
            self.tree.see(str(selected[0]))
        messagebox.showinfo(
            "Select one character",
            "Select the exact character/raid rows in Character details. Different characters and conflicting saved IDs must be reviewed separately.",
            parent=self.window,
        )
        return False

    def begin_lookup(self, label, total=1):
        self.running = True
        # Each operation owns its own queue and cancel flag, so a late
        # response after a timeout or cancel cannot write to a new operation.
        self.stop = threading.Event()
        self.events = queue.Queue()
        self.stage = label
        self.stage_started = time.monotonic()
        self.completed = 0
        self.saved = 0
        self.failed = 0
        self.total = total
        self.last_error = ""
        self.quota_limited = False
        self.reused = 0
        self.skipped_recent = 0
        for b in self.buttons:
            b.configure(state="disabled")
        self.close_btn.configure(text="Stop lookup")
        self.progress.configure(maximum=max(1, total), value=0)
        self.progress.pack(side="bottom", fill="x", pady=(3, 0), before=self.body)
        self.tick_status()
        return self.events, self.stop

    def tick_status(self):
        elapsed = time.monotonic() - self.stage_started
        self.status.set(f"{self.stage} · {self.completed}/{self.total} completed · {elapsed:.0f}s")
        return elapsed

    def change_stage(self, label):
        self.stage = label
        self.stage_started = time.monotonic()

    def end_lookup(self, message):
        self.stop.set()
        self.running = False
        for b in self.buttons:
            b.configure(state="normal")
        self.close_btn.configure(text="Close")
        self.progress.pack_forget()
        self.status.set(message)

    def abort_if_stalled(self):
        if self.stop.is_set():
            self.end_lookup(f"Stopped. {self.saved} saved; other scores unchanged.")
            return True
        if self.tick_status() >= LOOKUP_WATCHDOG_SECONDS:
            self.end_lookup(
                f"Timed out during {self.stage}. {self.saved} saved; other scores unchanged. Try one row again later."
            )
            return True
        return False

    def link(self):
        if self.running:
            return
        selected = self.selections()
        if not selected:
            return
        if not self.refine_character_selection(selected):
            return
        raw = simpledialog.askstring(
            "Link WCL character",
            "Paste the actual Forever character URL (including names with spaces) or numeric character ID. Named URLs require your WCL API credentials.",
            parent=self.window,
        )
        if raw is None:
            return
        try:
            ref = character_reference(raw)
            if isinstance(ref, int):
                self.confirm_link(selected, ref, f"character ID {ref}")
                return
            client = self.new_client()
        except (OSError, ValueError) as e:
            messagebox.showerror("Could not link", str(e), parent=self.window)
            return
        self.start_link_lookup(selected, raw, client)

    def start_link_lookup(self, selected, raw, client):
        ref = character_reference(raw)
        events, stop = self.begin_lookup("Authenticating with WCL")
        uid, target = self.targets[selected[0]]
        cache = self.store.wcl_cache(self.source)
        current = list(dict.fromkeys(u for u, _ in self.targets))
        # Prefer this player's existing links, then current-week players; use
        # distinct IDs only, and favor previously refreshed links for discovery.
        others = [r for u in current if u != uid for r in cache.get(u, [])]
        others.sort(key=lambda r: not bool(r.get("score")))
        historical = [
            r for u, records in cache.items() if u != uid and u not in current for r in records
        ]
        historical.sort(key=lambda r: not bool(r.get("score")))
        known_ids = list(
            dict.fromkeys(r["character_id"] for r in [*cache.get(uid, []), *others, *historical])
        )

        def stage(label):
            events.put(("stage", label))

        def work():
            try:
                client.authenticate()
                if stop.is_set():
                    return
                events.put(
                    (
                        "stage",
                        f"Looking up {ref['name']} on {ref['serverRegion']} / {ref['serverSlug']}",
                    )
                )
                result = client.resolve(
                    raw, target, progress=stage, cancelled=stop.is_set, known_ids=known_ids
                )
            except WCLError as e:
                events.put(("link_error", str(e)))
            except Exception:
                raid_log.write("Warcraft Logs task")
                events.put(
                    ("link_error", "Unexpected character lookup failure. Existing links retained.")
                )
            else:
                events.put(("link_result", result))

        threading.Thread(target=work, daemon=True).start()
        self.window.after(100, lambda: self.poll_link(selected))

    def poll_link(self, selected):
        if self.abort_if_stalled():
            return
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                self.window.after(100, lambda: self.poll_link(selected))
                return
            if event[0] == "stage":
                self.change_stage(event[1])
                continue
            if event[0] == "link_error":
                self.end_lookup(event[1])
                messagebox.showerror("Could not link", event[1], parent=self.window)
                return
            self.end_lookup("Character found. Confirm the match.")
            result = event[1]
            self.confirm_link(
                selected,
                result["id"],
                f"{result['name']} ({result['region']} / {result['server']}, ID {result['id']})",
            )
            return

    def import_report(self):
        if self.running:
            return
        if not self.targets and getattr(self, "profile_import_enabled", False) is not True:
            messagebox.showinfo(
                "No signup rows",
                "Load signup sources first so report characters can be matched.",
                parent=self.window,
            )
            return
        raw = simpledialog.askstring(
            "Import characters from raid log",
            "Paste a public or unlisted Forever Onyxia, Barrow Deeps or Hyjal Summit report URL or its report code. The import looks up IDs only; you will review all links before saving.",
            parent=self.window,
        )
        if raw is None:
            return
        try:
            code = report_code(raw)
            client = self.new_client()
        except ValueError as e:
            messagebox.showerror("Could not import", str(e), parent=self.window)
            return
        events, stop = self.begin_lookup("Authenticating with WCL")

        def work():
            try:
                client.authenticate()
                if stop.is_set():
                    return
                events.put(("stage", f"Retrieving ranked characters for report {code}"))
                result = client.report_characters(code)
            except WCLError as e:
                events.put(("report_error", str(e)))
            except Exception:
                raid_log.write("Warcraft Logs task")
                events.put(
                    ("report_error", "Unexpected report lookup failure. Existing links retained.")
                )
            else:
                if not stop.is_set():
                    events.put(("report_result", result))

        threading.Thread(target=work, daemon=True).start()
        self.window.after(100, self.poll_report)

    def import_guild(self):
        if self.running:
            return
        if not self.targets and getattr(self, "profile_import_enabled", False) is not True:
            messagebox.showinfo(
                "No signup rows",
                "Load signup sources first so guild characters can be matched.",
                parent=self.window,
            )
            return
        raw = simpledialog.askstring(
            "Import guild characters",
            "Paste your Warcraft Logs guild page URL (for example "
            "forever.warcraftlogs.com/guild/id/12345) or the guild's numeric ID. Only level 60 "
            "characters are listed when WCL reports levels. Nothing is saved until you review the matches.",
            parent=self.window,
        )
        if raw is None:
            return
        try:
            guild_reference(raw)
            client = self.new_client()
        except ValueError as e:
            messagebox.showerror("Could not import", str(e), parent=self.window)
            return
        events, stop = self.begin_lookup("Authenticating with WCL")

        def work():
            try:
                client.authenticate()
                if stop.is_set():
                    return
                result = client.guild_roster(
                    raw,
                    progress=lambda message: events.put(("stage", message)),
                    cancelled=stop.is_set,
                )
            except WCLError as e:
                events.put(("report_error", str(e)))
            except Exception:
                raid_log.write("Warcraft Logs task")
                events.put(
                    ("report_error", "Unexpected guild lookup failure. Existing links retained.")
                )
            else:
                if not stop.is_set():
                    events.put(("report_result", result))

        threading.Thread(target=work, daemon=True).start()
        self.window.after(100, self.poll_report)

    def poll_report(self):
        if self.abort_if_stalled():
            return
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                self.window.after(100, self.poll_report)
                return
            if event[0] == "stage":
                self.change_stage(event[1])
                continue
            if event[0] == "report_error":
                self.end_lookup(event[1])
                messagebox.showerror("Could not import report", event[1], parent=self.window)
                return
            result = event[1]
            self.end_lookup(report_summary(result))
            ReportImportDialog(self, result)
            return

    def confirm_link(self, selected, ident, label):
        if not messagebox.askyesno(
            "Confirm character",
            f"Use {label} for all {len(selected)} selected raid/spec records? Changing an existing link clears its old parse cache.",
            parent=self.window,
        ):
            self.status.set("Link cancelled; existing links retained.")
            return
        try:
            for i in selected:
                uid, target = self.targets[i]
                self.store.link_wcl(self.source, uid, target, ident)
                self.errors.pop(i, None)
        except (OSError, ValueError) as e:
            messagebox.showerror("Could not link", str(e), parent=self.window)
            self.status.set("Link not fully saved.")
        else:
            self.status.set(f"Linked {label}. Click Refresh selected to retrieve parses.")
        self.render()

    def unlink(self):
        if self.running:
            return
        selected = self.selections()
        if not selected:
            return
        if (
            not self.detailed_view
            and len(selected) > 1
            and not self.refine_character_selection(selected)
        ):
            return
        if not messagebox.askyesno(
            "Remove links?",
            f"Remove links and stored parses for all {len(selected)} selected raid/spec records?",
            parent=self.window,
        ):
            return
        try:
            for i in selected:
                uid, t = self.targets[i]
                self.store.unlink_wcl(self.source, uid, t)
                self.errors.pop(i, None)
        except (OSError, ValueError) as e:
            messagebox.showerror("Could not unlink", str(e), parent=self.window)
        self.render()

    def refresh(self, all_linked):
        if self.running:
            return
        jobs = []
        skipped_recent = 0
        linked = 0
        reuse = getattr(self, "reuse_recent", None)
        reuse = bool(reuse.get()) if reuse is not None else False
        if all_linked:
            indices = (
                self.visible_record_indices()
                if getattr(self, "detailed_view", False)
                else range(len(self.targets))
            )
        else:
            indices = self.selections()
        for i in indices:
            uid, target = self.targets[i]
            record = self.store.wcl_record(self.source, uid, target)
            if record:
                linked += 1
                if reuse and recent_parse(record.get("score"), target):
                    skipped_recent += 1
                    self.errors.pop(i, None)
                else:
                    jobs.append((i, uid, target, record["character_id"]))
        if not jobs:
            if linked:
                self.render()
                self.status.set(
                    f"All {skipped_recent} linked rows have recent saved parses. No API requests sent; uncheck reuse to force refresh."
                )
            else:
                self.status.set("No linked rows selected. Link the actual characters first.")
            return
        try:
            client = self.new_client()
        except WCLError as e:
            self.status.set(str(e))
            return
        events, stop = self.begin_lookup("Authenticating with WCL", len(jobs))
        self.skipped_recent = skipped_recent
        for i, _, _, _ in jobs:
            self.errors.pop(i, None)

        def work():
            try:
                try:
                    client.authenticate()
                except WCLQuotaError as e:
                    events.put(("auth_quota", str(e)))
                    return
                except WCLError as e:
                    events.put(("auth_error", str(e)))
                    return
                except Exception:
                    raid_log.write("Warcraft Logs task")
                    events.put(("auth_error", "Unexpected authentication failure."))
                    return
                for index, uid, target, ident in jobs:
                    if stop.is_set():
                        break
                    events.put(
                        (
                            "stage",
                            f"Fetching {target['signup_name']} — {ZONES[target['raid_type']][2]}",
                        )
                    )
                    try:
                        score = client.fetch(ident, target, reuse_recent=reuse)
                    except WCLQuotaError as e:
                        events.put(("quota_error", index, str(e)))
                        break
                    except WCLError as e:
                        events.put(("error", index, str(e)))
                        if e.stop:
                            break
                    except Exception:
                        raid_log.write("Warcraft Logs task")
                        events.put(
                            ("error", index, "Unexpected lookup failure. Saved score retained.")
                        )
                        break
                    else:
                        events.put(
                            (
                                "score",
                                index,
                                uid,
                                target,
                                ident,
                                score,
                                client.last_cache_hit is True,
                            )
                        )
            finally:
                events.put(("done",))

        threading.Thread(target=work, daemon=True).start()
        self.window.after(100, self.poll)

    def poll(self):
        if self.abort_if_stalled():
            return
        done = False
        changed = False
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == "done":
                done = True
            elif kind == "stage":
                self.change_stage(event[1])
            elif kind in ("auth_error", "auth_quota"):
                self.last_error = event[1]
                self.quota_limited = kind == "auth_quota"
            elif kind in ("error", "quota_error"):
                if kind == "quota_error":
                    self.quota_limited = True
                _, idx, error = event
                self.errors[idx] = error
                self.last_error = error
                self.failed += 1
                self.completed += 1
                changed = True
            elif kind == "score":
                _, idx, uid, target, ident, score, cached = event
                try:
                    self.store.save_wcl_score(self.source, uid, target, ident, score)
                except (OSError, ValueError) as e:
                    self.errors[idx] = str(e)
                    self.last_error = str(e)
                    self.failed += 1
                    self.stop.set()
                else:
                    self.saved += 1
                    if cached:
                        self.reused += 1
                self.completed += 1
                changed = True
            self.progress.configure(value=self.completed)
            if self.stop.is_set():
                break
        if changed:
            self.render()
        if done or self.stop.is_set():
            pending = self.total - self.completed
            detail = f"Refresh {'stopped — WCL quota exhausted' if self.quota_limited else 'finished'}: {self.saved} saved, {self.failed} failed, {pending} not attempted."
            if self.skipped_recent or self.reused:
                detail += f" {self.skipped_recent + self.reused} recent/duplicate rows reused."
            if self.quota_limited:
                detail += " Wait for the hourly point reset before retrying."
            if self.failed:
                detail += " See View lookup errors for affected rows and WCL details."
            elif self.last_error:
                detail += " " + self.last_error
            self.end_lookup(detail)
        else:
            self.tick_status()
            self.window.after(100, self.poll)

    def close(self):
        if self.running:
            self.stop.set()
            self.status.set("Stopping; any late response will be ignored…")
            return
        self.secret.set("")
        self.window.destroy()
        self.app.update_calculate_button()


def report_summary(result):
    """One status line for a finished report or guild read, including anything skipped."""
    count = len(result["characters"])
    if result.get("kind") != "guild":
        return f"Retrieved {count} ranked characters. Review suggested links."
    skipped = result["skipped"]
    notes = []
    if result["level_filtered"]:
        if skipped["level"]:
            notes.append(f"{skipped['level']} below level 60 left out")
        if skipped["unknown_level"]:
            notes.append(f"{skipped['unknown_level']} with no level shown included")
    else:
        notes.append("WCL gave no level data, so all levels are listed")
    if skipped["class_"]:
        notes.append(f"{skipped['class_']} of unsupported class left out")
    if result["truncated"]:
        notes.append("only the first 1,000 characters were read")
    return (
        f"Retrieved {count} guild characters"
        + (f" ({'; '.join(notes)})" if notes else "")
        + ". Review suggested links."
    )


class ReportImportDialog:
    """Review every proposed report link, including manual alias matches."""

    def __init__(self, parent, report):
        self.parent = parent
        self.profile_import_enabled = getattr(parent, "profile_import_enabled", False) is True
        self.report = report
        self.targets = parent.targets
        # Review character identity once; retain all per-raid/spec indices for saving.
        self.groups = {
            indices[0]: indices for indices in report_target_groups(self.targets).values()
        }
        self.characters = {c["id"]: c for c in report["characters"]}
        self.cache = parent.store.wcl_cache(parent.source)
        self.existing = {
            i: parent.store.wcl_record(parent.source, uid, t)
            for i, (uid, t) in enumerate(self.targets)
        }
        self.profiles = parent.store.data[parent.source]
        matches = suggest_report_matches(
            self.targets, report["characters"], self.cache, self.profiles
        )
        self.proposals = {i: ident for i, (ident, _) in matches.items()}
        self.reasons = {i: reason for i, (_, reason) in matches.items()}
        self.window = tk.Toplevel(parent.window)
        self.window.title("Review Warcraft Logs character links")
        fit_window(self.window, (1220, 700), (690, 440))
        self.window.transient(parent.window)
        self.window.grab_set()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer, text="Review report character matches", font=("Segoe UI", 16, "bold")
        ).pack(anchor="w")
        wrap_label(
            ttk.Label(
                outer,
                text=f"{report['zone']} · {report['title']} · {len(self.characters)} "
                + ("guild characters" if report.get("kind") == "guild" else "ranked characters"),
            ),
            1050,
        ).pack(fill="x", pady=(3, 4))
        wrap_label(
            ttk.Label(
                outer,
                text=(
                    "Review one row per character. A match applies to all listed raids and specs. Unmatched report characters can be saved for later review. Profile matches do not establish availability."
                    if self.profile_import_enabled
                    else "Review one row per signed character. A match applies to all listed raids and specs; parse scores are refreshed separately. Different characters and classes remain separate."
                ),
            ),
            1050,
        ).pack(fill="x", pady=(0, 8))
        body, form = scrollable_form(outer)
        body.pack(fill="both", expand=True)
        holder, self.tree = scroll_tree(
            form,
            columns=(
                "Signup",
                "Player ID",
                "Class/spec",
                "Raids",
                "Current ID(s)",
                "Proposed character",
                "Match reason",
            ),
            show="headings",
            selectmode="extended",
            height=12,
        )
        for col, width in zip(self.tree["columns"], (135, 120, 180, 195, 130, 200, 255)):
            self.tree.heading(col, text=col)
            self.tree.column(col, width=width, minwidth=70, stretch=False)
        holder.pack(fill="both", expand=True)
        self.tree.tag_configure("conflict", background=VACANT_ROW)
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        ttk.Label(form, text="Character from this report (select one signup character)").pack(
            anchor="w", pady=(8, 3)
        )
        self.choice = ttk.Combobox(form, state="readonly", width=45)
        self.choice.pack(fill="x")
        buttons = ttk.Frame(form)
        buttons.pack(fill="x", pady=5)
        self.assign_button = ttk.Button(
            buttons, text="Assign to selected", command=self.assign, state="disabled"
        )
        self.assign_button.pack(side="left")
        ttk.Button(buttons, text="Clear selected proposals", command=self.clear).pack(
            side="left", padx=5
        )
        ttk.Button(
            buttons, text="Suggest remaining by class…", command=self.suggest_remaining
        ).pack(side="left", padx=5)
        if self.profile_import_enabled:
            ttk.Label(
                form, text="Unmatched report characters (kept for later review on save)"
            ).pack(anchor="w", pady=(6, 3))
            holder, self.pending_text = scroll_text(form, wrap="word", height=4)
            holder.pack(fill="x")
        self.status = tk.StringVar()
        footer = ttk.Frame(outer)
        self.apply_button = ttk.Button(
            footer,
            text="Save links & pending" if self.profile_import_enabled else "Save reviewed links",
            style="Accent.TButton",
            command=self.apply,
        )
        self.apply_button.pack(side="left")
        ttk.Button(footer, text="Cancel", command=self.close).pack(side="right")
        pin_footer(footer, body, wrap_label(ttk.Label(outer, textvariable=self.status), 1050))
        self.render()

    def character_label(self, ident):
        c = self.characters[ident]
        return f"{c['name']} ({ident})"

    def render(self):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for i, indices in self.groups.items():
            uid, t = self.targets[i]
            specs = sorted({self.targets[j][1]["spec"].title() for j in indices})
            raids = sorted({ZONES[self.targets[j][1]["raid_type"]][2] for j in indices})
            current = {self.existing[j]["character_id"] for j in indices if self.existing[j]}
            proposed = {self.proposals[j] for j in indices if j in self.proposals}
            current_label = ", ".join(str(ident) for ident in sorted(current)) or "—"
            if current and any(not self.existing[j] for j in indices):
                current_label += " (partial)"
            proposal_label = (
                ", ".join(self.character_label(ident) for ident in sorted(proposed)) or "—"
            )
            if len(current) > 1:
                reason = "Conflicting saved IDs — choose one"
                if len(proposed) == 1 and all(j in self.proposals for j in indices):
                    reason = "Resolve conflicting IDs on save"
            elif len(proposed) > 1:
                reason = "Conflicting proposals — choose one character"
            elif proposed:
                reason = " / ".join(
                    dict.fromkeys(self.reasons[j] for j in indices if j in self.reasons)
                )
            else:
                reason = " / ".join(dict.fromkeys(self.unmatched_reason(j) for j in indices))
            self.tree.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    t["signup_name"],
                    uid,
                    f"{t['class'].title()} / {', '.join(specs)}",
                    ", ".join(raids),
                    current_label,
                    proposal_label,
                    reason,
                ),
                tags=("conflict",) if len(current) > 1 or len(proposed) > 1 else (),
            )
        if selected:
            self.tree.selection_set(selected)
        self.selection_changed()
        matched = sum(any(i in self.proposals for i in group) for group in self.groups.values())
        unmatched = sum(
            any(i not in self.proposals and not self.existing[i] for i in group)
            for group in self.groups.values()
        )
        conflicts = sum(
            len({self.existing[i]["character_id"] for i in group if self.existing[i]}) > 1
            and not (
                all(i in self.proposals for i in group)
                and len({self.proposals[i] for i in group}) == 1
            )
            for group in self.groups.values()
        )
        self.status.set(
            f"{matched} characters proposed · {unmatched} still need links"
            + (f" · {conflicts} saved-link conflicts" if conflicts else "")
            + ". Review before saving."
        )
        pending = []
        if getattr(self, "profile_import_enabled", False) is True:
            pending = self.unmatched_report_characters()
            self.pending_text.configure(state="normal")
            self.pending_text.delete("1.0", "end")
            self.pending_text.insert(
                "1.0",
                "\n".join(f"{c['name']} — {c['class'].title()} (ID {c['id']})" for c in pending)
                if pending
                else "All report characters are already linked or proposed.",
            )
            self.pending_text.configure(state="disabled")
        self.apply_button.configure(state="normal" if matched or pending else "disabled")

    def unmatched_report_characters(self):
        replaced = {(self.targets[i][0], target_key(self.targets[i][1])) for i in self.proposals}
        claimed = {
            r["character_id"]
            for uid, records in self.cache.items()
            for r in records
            if (uid, target_key(r["target"])) not in replaced
        } | set(self.proposals.values())
        return sorted(
            (c for ident, c in self.characters.items() if ident not in claimed),
            key=lambda c: (c["name"].casefold(), c["id"]),
        )

    def unmatched_reason(self, i):
        uid, t = self.targets[i]
        old = self.existing[i]
        if old:
            found = self.characters.get(old["character_id"])
            if found and found["class"] != t["class"]:
                return f"Stored ID is {found['class'].title()} — review"
            return "Already linked"
        same_class = [c for c in self.characters.values() if c["class"] == t["class"]]
        if not same_class:
            return "No matching class in report"
        owners = report_owners(self.cache)
        ranked = sorted(
            (
                (report_candidate_score(uid, t, c, self.cache, self.profiles)[0], c)
                for c in same_class
            ),
            key=lambda v: (-v[0], v[1]["name"].casefold()),
        )
        score, char = ranked[0]
        if score >= 80:
            if owners.get(char["id"], set()) - {uid}:
                return f"{char['name']} — linked elsewhere"
            return f"{char['name']} — competing match"
        return "No clear name match"

    def indices(self):
        return [i for row in self.tree.selection() for i in self.groups[int(row)]]

    def selection_changed(self, _=None):
        indices = self.indices()
        keys = {(self.targets[i][0], self.targets[i][1]["class"]) for i in indices}
        self.options = []
        if len(self.tree.selection()) == 1 and len(keys) == 1:
            uid, cls = next(iter(keys))
            owners = report_owners(self.cache)
            for i, ident in self.proposals.items():
                owners.setdefault(ident, set()).add(self.targets[i][0])
            eligible = [
                c
                for c in self.characters.values()
                if c["class"] == cls and not owners.get(c["id"], set()) - {uid}
            ]

            def rank(c):
                return max(
                    report_candidate_score(uid, self.targets[i][1], c, self.cache, self.profiles)[0]
                    for i in indices
                )

            eligible.sort(key=lambda c: (-rank(c), c["name"].casefold(), c["id"]))
            self.options = [c["id"] for c in eligible]
        self.choice.configure(values=[self.character_label(i) for i in self.options])
        self.choice.set("")
        proposed = {self.proposals[i] for i in indices if i in self.proposals}
        if len(proposed) == 1:
            ident = next(iter(proposed))
            if ident in self.options:
                self.choice.current(self.options.index(ident))
        self.assign_button.configure(state="normal" if self.options else "disabled")

    def assign(self):
        indices = self.indices()
        position = self.choice.current()
        if len(self.tree.selection()) != 1 or not indices or not 0 <= position < len(self.options):
            return
        ident = self.options[position]
        uid = self.targets[indices[0]][0]
        cls = self.characters[ident]["class"]
        if any(self.targets[i][0] != uid or self.targets[i][1]["class"] != cls for i in indices):
            return
        owners = {
            other
            for other, records in self.cache.items()
            if any(r["character_id"] == ident for r in records)
        }
        owners.update(self.targets[i][0] for i, value in self.proposals.items() if value == ident)
        if owners - {uid}:
            messagebox.showwarning(
                "Character already linked",
                "This character is linked or proposed for a different player. Clear the conflicting proposal or unlink the old record first.",
                parent=self.window,
            )
            return
        for i in indices:
            self.proposals[i] = ident
            self.reasons[i] = "Manual match"
        self.render()

    def clear(self):
        for i in self.indices():
            self.proposals.pop(i, None)
            self.reasons.pop(i, None)
        self.render()

    def suggest_remaining(self):
        matches = suggest_class_only_matches(
            self.targets, list(self.characters.values()), self.cache, self.proposals
        )
        if not matches:
            messagebox.showinfo(
                "No unique class-only matches",
                "No remaining class has exactly one unmatched signup character and one unused report character.",
                parent=self.window,
            )
            return
        count = sum(any(i in matches for i in group) for group in self.groups.values())
        if not messagebox.askyesno(
            "Suggest class-only matches?",
            f"Suggest {count} additional character matches using only class and elimination? These names may be unrelated if someone did not attend the report. Verify every class-only proposal before saving.",
            parent=self.window,
        ):
            return
        for i, (ident, reason) in matches.items():
            self.proposals[i] = ident
            self.reasons[i] = reason
        self.render()

    def apply(self):
        changes = [
            (i, ident)
            for i, ident in sorted(self.proposals.items())
            if not self.existing[i] or self.existing[i]["character_id"] != ident
        ]
        profile_mode = getattr(self, "profile_import_enabled", False) is True
        unresolved = self.unmatched_report_characters() if profile_mode else []
        if not changes and not unresolved:
            self.parent.status.set("No new report links to save.")
            self.close()
            return
        replacements = sum(self.existing[i] is not None for i, _ in changes)
        changed_indices = {i for i, _ in changes}
        groups = report_target_groups(self.targets)
        count = sum(any(i in changed_indices for i in group) for group in groups.values())
        weak = sum(
            any(
                i in changed_indices
                and getattr(self, "reasons", {}).get(i, "").startswith("Class only")
                for i in group
            )
            for group in groups.values()
        )
        caution = (
            f" Verify the {weak} class-only matches carefully; class is not proof of identity."
            if weak
            else ""
        )
        pending_note = (
            f" Keep {len(unresolved)} unmatched report characters for later review. No new player profiles will be created."
            if profile_mode
            else ""
        )
        if not messagebox.askyesno(
            "Save reviewed links?",
            f"Save matches for {count} characters ({len(changes)} raid/spec links)? {replacements} existing links will be replaced (their old parse scores cleared). No other links or scores will change.{pending_note}{caution}",
            parent=self.window,
        ):
            return
        links = [(*self.targets[i], ident) for i, ident in changes]
        try:
            if profile_mode:
                count = self.parent.store.link_wcl_batch(
                    self.parent.source, links, report_characters=list(self.characters.values())
                )
            else:
                count = self.parent.store.link_wcl_batch(self.parent.source, links)
        except (OSError, ValueError) as e:
            messagebox.showerror("Could not save report links", str(e), parent=self.window)
            return
        for i, _ in changes:
            self.parent.errors.pop(i, None)
        self.parent.render()
        self.parent.status.set(
            f"Saved {count} raid/spec links."
            + (
                f" {len(self.parent.store.pending_wcl_characters(self.parent.source))} characters pending review."
                if profile_mode
                else ""
            )
            + " Click Refresh all linked to retrieve parses."
        )
        self.close()

    def close(self):
        self.window.destroy()
        self.parent.window.grab_set()
