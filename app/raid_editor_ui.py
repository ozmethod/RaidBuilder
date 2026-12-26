"""Tkinter roster editing dialog. Edits are drafts until Apply is pressed."""

import tkinter as tk
from tkinter import messagebox, ttk

from raid_editor import (
    LOCKED_BENCH_GROUP,
    AssignmentConflict,
    RaidLeadRemoved,
    RosterEditor,
    RuleBroken,
    UnsignedAssignment,
)
from raid_gui_layout import (
    ACCENT,
    CARD,
    CONTROL,
    HEALER_ROW,
    SELECT,
    TANK_ROW,
    fit_window,
    pin_footer,
    scroll_text,
    scroll_tree,
    scrollable_form,
    wrap_label,
)


def move_with_confirmation(editor, source, target, parent):
    args = (source[1], source[0], target[0], target[1])
    approvals = {}
    while True:
        try:
            editor.move(*args, **approvals)
            return True
        except UnsignedAssignment as e:
            if not messagebox.askyesno(
                "Player did not sign up — proceed?", str(e), parent=parent, default="no"
            ):
                return False
            approvals["allow_unsigned"] = True
        except AssignmentConflict as e:
            title = "Resolve raid assignment conflicts?"
            if e.can_keep:
                answer = messagebox.askyesnocancel(title, str(e), parent=parent, default="cancel")
                if answer is None:
                    return False
            else:
                answer = messagebox.askyesno(title, str(e), parent=parent, default="no")
                if not answer:
                    return False
            approvals["resolve_conflicts" if answer else "keep_conflicts"] = True
        except RaidLeadRemoved as e:
            if not messagebox.askyesno(
                "No raid lead left — proceed?",
                str(e),
                parent=parent,
                default="no",
                icon="warning",
            ):
                return False
            approvals["allow_no_lead"] = True
        except RuleBroken as e:
            if not confirm_rule_break(e, parent):
                return False
            approvals["allow_rule_break"] = True


def moved_text(dropped):
    """The status line after a move."""
    return " ".join(
        [f"{note} (unfinished)." for note in dropped]
        + ["Draft updated. Review the score and warnings before applying."]
    )


def confirm_rule_break(error, parent):
    return messagebox.askyesno(
        "Raid rule broken — proceed?", str(error), parent=parent, default="no", icon="warning"
    )


class MoveList:
    """The moves that changed the draft score, oldest first.

    Grows with its text and only gets a scrollbar once it reaches MAX_LINES.
    """

    MAX_LINES = 14
    MAX_REASONS = 6

    def __init__(self, parent, width):
        ttk.Label(parent, text="Score changes", font=("Segoe UI", 12, "bold")).pack(
            anchor="w", pady=(10, 0)
        )
        self.holder, self.text = scroll_text(
            parent, wrap="word", height=1, width=width, relief="flat", font=("Segoe UI", 10)
        )
        self.scrollbar = next(
            w for w in self.holder.winfo_children() if isinstance(w, ttk.Scrollbar)
        )
        self.scrollbar.grid_remove()
        self.holder.pack(fill="x")
        self.text.tag_configure("up", foreground="#7ddc9a")
        self.text.tag_configure("down", foreground="#ff8f8f")
        self.text.tag_configure("reason", foreground="#a7bdcf", lmargin1=14, lmargin2=26)
        self.text.bind("<Configure>", self.resize)
        self.size = None

    def show(self, log):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        lines = [entry for entry in log if entry[1]]
        for i, (note, change, reasons) in enumerate(lines):
            self.text.insert("end", "\n" * (i > 0) + f"{change:+,}", "up" if change > 0 else "down")
            self.text.insert("end", f"  {note}")
            for points, reason in self.shortened(reasons):
                self.text.insert("end", f"\n{points:+,}  {reason}", "reason")
        if not lines:
            self.text.insert("end", "No score changes yet.")
        self.text.configure(state="disabled")
        self.size = None
        self.resize()
        self.text.see("end")

    def shortened(self, reasons):
        """The largest reasons, with the small rest added up in one line."""
        if len(reasons) <= self.MAX_REASONS:
            return reasons
        rest = reasons[self.MAX_REASONS - 1 :]
        total = sum(points for points, _ in rest)
        return [*reasons[: self.MAX_REASONS - 1], (total, f"{len(rest)} smaller changes")]

    def resize(self, event=None):
        """Fit the height to the wrapped text."""
        width = self.holder.winfo_width()  # unlike the text's, not changed by the scrollbar
        if width < 20 or width == self.size:
            return
        self.size = width
        needed = self.text.count("1.0", "end", "update", "displaylines")
        needed = needed[0] if isinstance(needed, tuple) else needed or 1
        self.text.configure(height=min(needed, self.MAX_LINES))
        if needed > self.MAX_LINES:
            self.scrollbar.grid()
        else:
            self.scrollbar.grid_remove()
        self.text.see("end")


class RosterEditorDialog:
    def __init__(self, app, proposal=None, base=None):
        self.app = app
        self.base = base  # (signups-only result, request) when no schedule was built
        self.editor = RosterEditor(*(base or (app.result, app.last_successful_request)))
        self.import_report = self.load_proposal(proposal)
        self.window = tk.Toplevel(app.root)
        self.window.title("Edit raid rosters")
        fit_window(self.window, (1090, 700), (820, 520))
        self.window.transient(app.root)
        self.window.grab_set()
        outer = ttk.Frame(self.window, padding=14)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Edit raid rosters", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        wrap_label(
            ttk.Label(
                outer,
                text="Drag a player to a party or bench. Drop onto another player to swap. Select a player to change role.",
            ),
            1000,
        ).pack(fill="x", pady=(4, 10))
        content = ttk.Panedwindow(outer, orient="horizontal")
        content.pack(fill="both", expand=True)
        left, self.tree = scroll_tree(
            content, columns=("Role", "Spec", "Seats"), show="tree headings", selectmode="browse"
        )
        right_holder, right = scrollable_form(content)
        right_holder.viewport.configure(width=300)
        content.add(left, weight=4)
        content.add(right_holder, weight=2)
        for col, title, width in [
            ("#0", "Raid / party / player", 315),
            ("Role", "Role", 75),
            ("Spec", "Class / spec", 150),
            ("Seats", "Seats", 60),
        ]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, minwidth=50, stretch=False)
        for tag, color in [
            ("tank", TANK_ROW),
            ("healer", HEALER_ROW),
            ("bench", CARD),
            ("raid", CONTROL),
            ("night", SELECT),
        ]:
            self.tree.tag_configure(tag, background=color)
        self.nodes = {}
        self.drag = None
        self.tree.bind("<ButtonPress-1>", self.press, add="+")
        self.tree.bind("<B1-Motion>", self.motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self.release, add="+")
        self.tree.bind("<<TreeviewSelect>>", self.selection)
        ttk.Label(right, text="Draft score", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.score = tk.StringVar()
        ttk.Label(
            right, textvariable=self.score, font=("Segoe UI", 22, "bold"), foreground=ACCENT
        ).pack(anchor="w")
        self.delta = tk.StringVar()
        ttk.Label(right, textvariable=self.delta, wraplength=280).pack(anchor="w", pady=(0, 12))
        ttk.Separator(right).pack(fill="x", pady=6)
        ttk.Label(right, text="Selected player", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.selected = tk.StringVar(value="Select a rostered player.")
        ttk.Label(right, textvariable=self.selected, wraplength=280).pack(anchor="w", pady=4)
        self.role = tk.StringVar()
        self.role_box = ttk.Combobox(right, state="disabled", textvariable=self.role, values=[])
        self.role_box.pack(fill="x", pady=4)
        self.role_box.bind("<<ComboboxSelected>>", self.change_role)
        self.move_btn = ttk.Button(
            right, text="Move / swap selected…", state="disabled", command=self.pick_destination
        )
        self.move_btn.pack(fill="x", pady=(4, 10))
        ttk.Separator(right).pack(fill="x", pady=6)
        ttk.Label(right, text="Roster warnings", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        warnings, self.warning = scroll_text(
            right, wrap="word", height=6, width=30, relief="flat", font=("Segoe UI", 10)
        )
        warnings.pack(fill="x")
        self.moves = MoveList(right, width=30)
        self.status = tk.StringVar(value="No changes yet.")
        status = wrap_label(ttk.Label(outer, textvariable=self.status), 1000)
        buttons = ttk.Frame(outer)
        self.undo_btn = ttk.Button(buttons, text="Undo", command=self.undo)
        self.undo_btn.pack(side="left")
        ttk.Button(buttons, text="Reset draft", command=self.reset).pack(side="left", padx=6)
        self.apply_btn = ttk.Button(
            buttons, text="Apply changes", style="Accent.TButton", command=self.apply
        )
        self.apply_btn.pack(side="right")
        ttk.Button(buttons, text="Save proposal…", command=self.save_proposal).pack(
            side="right", padx=8
        )
        ttk.Button(buttons, text="Discard / close", command=self.window.destroy).pack(
            side="right", padx=8
        )
        pin_footer(buttons, content, status)
        self.refresh()
        self.announce_import()

    def refresh(self):
        selected = self.nodes.get(self.tree.selection()[0]) if self.tree.selection() else None
        self.tree.delete(*self.tree.get_children())
        self.nodes = {}
        selected_item = None
        ed = self.editor

        def insert(parent, text, values=(), tags=(), node=None):
            nonlocal selected_item
            i = self.tree.insert(parent, "end", text=text, values=values, tags=tags, open=True)
            if node is not None:
                self.nodes[i] = node
                if node == selected:
                    selected_item = i
            return i

        for n, night in ed.cfg["nights"].items():
            night_item = insert("", night, tags=("night",))
            for rid, rc in ed.instances.items():
                if (n, rid) not in ed.active:
                    continue
                parties = sorted(p for p in ed.layout if p[:2] == (n, rid))
                count = sum(len(ed.layout[p]) for p in parties)
                raid = insert(
                    night_item, rc["name"], values=("", "", f"{count}/{rc['size']}"), tags=("raid",)
                )
                for party in parties:
                    rows = ed.layout[party]
                    g = insert(
                        raid,
                        f"Party {party[2] + 1}",
                        values=("", "", f"{len(rows)}/{ed.gsize}"),
                        node=(party, None),
                    )
                    for pid, role in sorted(
                        rows,
                        key=lambda r: (
                            (0 if r[1] == "tank" else 1 if r[1] == "healer" else 2),
                            ed.by_id[r[0]].char.casefold(),
                        ),
                    ):
                        p = ed.profile(pid, party)
                        insert(
                            g,
                            "! " + p.char if ed.is_unsigned(pid, party) else p.char,
                            values=(
                                role.title(),
                                f"{p.cls.title()} / {p.spec_for_role(role).title()}",
                                "",
                            ),
                            tags=(role,),
                            node=(party, pid),
                        )
            bench = (n, None, None)
            groups = ed.bench_groups(n)
            locked = len(dict(groups).get(LOCKED_BENCH_GROUP, []))
            free = sum(len(ids) for _, ids in groups) - locked
            b = insert(
                night_item,
                "Bench / available" + (f" ({locked} locked)" if locked else ""),
                values=("", "", str(free)),
                tags=("bench",),
                node=(bench, None),
            )
            for label, ids in groups:
                section = insert(
                    b, label, values=("", "", str(len(ids))), tags=("bench",), node=(bench, None)
                )
                for pid in ids:
                    p = ed.by_id[pid]
                    insert(
                        section,
                        p.char,
                        values=(p.role.title(), f"{p.cls.title()} / {p.spec.title()}", ""),
                        tags=("bench",),
                        node=(bench, pid),
                    )
        if selected_item:
            self.tree.selection_set(selected_item)
            self.tree.see(selected_item)
        baseline = ed.baseline
        current = ed.current
        self.score.set(f"{current['score']:,}")
        self.delta.set(
            f"{current['score'] - baseline['score']:+,} vs starting roster\nRaid buff points: {current['points']['buff_base'] - baseline['points']['buff_base']:+,}"
        )
        self.warning.configure(state="normal")
        self.warning.delete("1.0", "end")
        self.warning.insert(
            "1.0", "\n".join(current["warnings"]) or "No role shortages or raids that are not full."
        )
        self.warning.configure(state="disabled")
        self.moves.show(ed.log)
        self.undo_btn.configure(state="normal" if ed.history else "disabled")
        self.apply_btn.configure(state="normal" if ed.layout != ed.original_layout else "disabled")
        self.selection()

    def selection(self, _=None):
        node = self.nodes.get(self.tree.selection()[0]) if self.tree.selection() else None
        if not node or node[1] is None:
            self.selected.set("Select a player.")
            self.role_box.configure(state="disabled", values=[])
            self.role.set("")
            self.move_btn.configure(state="disabled")
            return
        party, pid = node
        ed = self.editor
        self.selected.set(ed.by_id[pid].char)
        self.move_btn.configure(state="normal")
        if party[1] is None:
            lockout = ed.bench_lockout_text(pid, party[0])
            if lockout:
                self.selected.set(ed.by_id[pid].char + "\n" + lockout)
            self.role_box.configure(state="disabled", values=[])
            self.role.set("Benched")
            return
        if ed.is_unsigned(pid, party):
            self.selected.set(ed.by_id[pid].char + "\nNo signup — manual override")
        role = next(r for p, r in ed.layout[party] if p == pid)
        self.role_box.configure(state="readonly", values=[r.title() for r in ed.roles(pid, party)])
        self.role.set(role.title())

    def press(self, event):
        i = self.tree.identify_row(event.y)
        node = self.nodes.get(i)
        self.drag = (node, event.x, event.y) if node and node[1] is not None else None

    def motion(self, event):
        if not self.drag:
            return
        if abs(event.x - self.drag[1]) + abs(event.y - self.drag[2]) > 6:
            self.tree.configure(cursor="fleur")
            if event.y < 24:
                self.tree.yview_scroll(-1, "units")
            elif event.y > self.tree.winfo_height() - 24:
                self.tree.yview_scroll(1, "units")

    def release(self, event):
        d = self.drag
        self.drag = None
        self.tree.configure(cursor="")
        if not d or abs(event.x - d[1]) + abs(event.y - d[2]) <= 6:
            return
        if (
            not 0 <= event.x < self.tree.winfo_width()
            or not 0 <= event.y < self.tree.winfo_height()
        ):
            return
        target = self.nodes.get(self.tree.identify_row(event.y))
        if target:
            self.do_move(d[0], target)
        else:
            self.status.set("Drop onto a party, a player, or the bench for that night.")

    def do_move(self, source, target):
        try:
            if not move_with_confirmation(self.editor, source, target, self.window):
                self.status.set("Move cancelled. Roster unchanged.")
                return
        except ValueError as e:
            self.status.set(str(e))
            messagebox.showwarning("Move not made", str(e), parent=self.window)
            return
        self.status.set(moved_text(self.editor.dropped))
        self.refresh()

    def selected_node(self):
        return self.nodes.get(self.tree.selection()[0]) if self.tree.selection() else None

    def pick_destination(self):
        """Keyboard-friendly alternative to dragging, including distant groups."""
        source = self.selected_node()
        if not source or source[1] is None:
            return
        options = []
        ed = self.editor
        for party in sorted(ed.layout):
            n, rid, g = party
            label = f"{ed.cfg['nights'][n]} / {ed.instances[rid]['name']} / Party {g + 1}"
            options.append((label, (party, None)))
            for pid, _ in ed.layout[party]:
                if pid != source[1]:
                    options.append((label + " — swap " + ed.by_id[pid].char, (party, pid)))
        n = source[0][0]
        if source[0][1] is not None:
            options.append((ed.cfg["nights"][n] + " / Bench", ((n, None, None), None)))
            for label, ids in ed.bench_groups(n):
                for pid in ids:
                    options.append(
                        (
                            ed.cfg["nights"][n]
                            + " / Bench / "
                            + label
                            + " — swap "
                            + ed.by_id[pid].char,
                            ((n, None, None), pid),
                        )
                    )
        d = tk.Toplevel(self.window)
        d.title("Move or swap player")
        d.transient(self.window)
        d.grab_set()
        fit_window(d, (760, 420), (400, 260))
        f = ttk.Frame(d, padding=12)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Choose a destination").pack(anchor="w")
        holder = ttk.Frame(f)
        holder.pack(fill="both", expand=True, pady=8)
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        choices = tk.Listbox(
            holder,
            exportselection=False,
            selectmode="browse",
            width=1,
            height=8,
            font=("Segoe UI", 10),
        )
        ys = ttk.Scrollbar(holder, orient="vertical", command=choices.yview)
        xs = ttk.Scrollbar(holder, orient="horizontal", command=choices.xview)
        choices.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        choices.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        for label, _ in options:
            choices.insert("end", label)
        if options:
            choices.selection_set(0)

        def close():
            d.destroy()
            self.window.grab_set()

        def accept():
            selected = choices.curselection()
            if not selected:
                return
            target = options[selected[0]][1]
            close()
            self.do_move(source, target)

        d.protocol("WM_DELETE_WINDOW", close)
        buttons = ttk.Frame(f)
        ttk.Button(buttons, text="Move / swap", command=accept).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=close).pack(side="right", padx=5)
        pin_footer(buttons, holder)
        choices.bind("<Double-Button-1>", lambda _: accept())
        choices.bind("<Return>", lambda _: accept())

    def change_role(self, _=None):
        node = self.selected_node()
        if not node or node[1] is None or node[0][1] is None:
            return
        try:
            role = self.role.get().lower()
            try:
                self.editor.change_role(node[1], node[0], role)
            except RuleBroken as e:
                if confirm_rule_break(e, self.window):
                    self.editor.change_role(node[1], node[0], role, allow_rule_break=True)
        except ValueError as e:
            messagebox.showwarning("Role not changed", str(e), parent=self.window)
        self.refresh()

    def load_proposal(self, proposal):
        """Fill the draft from a team proposal (raises before any window exists)."""
        if not proposal:
            return None
        import raid_team

        doc, name = proposal
        return raid_team.import_proposal(self.editor, doc, name)

    def save_proposal(self):
        from raid_team_ui import save_from_editor

        save_from_editor(self)

    def announce_import(self):
        """Tell the officer what a team proposal brought in, once the window is up."""
        if not self.import_report:
            return
        from raid_team_ui import import_notice

        text, extra, notes = import_notice(self.import_report)
        self.status.set(" ".join([text, *extra]))
        if notes or extra:
            detail = "\n".join([text, *extra, "", *(["Left open:"] if notes else []), *notes[:25]])
            self.window.after(
                150,
                lambda: messagebox.showinfo("Team proposal loaded", detail, parent=self.window),
            )

    def undo(self):
        self.editor.undo()
        self.status.set("Undid last edit.")
        self.refresh()

    def reset(self):
        self.editor.reset()
        self.status.set("Restored starting roster.")
        self.refresh()

    def apply(self):
        delta = self.editor.current["score"] - self.editor.baseline["score"]
        problems = self.editor.apply_problems()
        if problems or delta <= -40:
            text = f"Score change: {delta:+,} points.\n\n"
            if problems:
                more = len(problems) - 15
                text += "This roster is not complete or breaks raid rules:\n\n"
                text += "\n".join(f"• {p}" for p in problems[:15])
                text += f"\n…and {more} more" * (more > 0) + "\n\n"
            if not messagebox.askyesno(
                "Apply these changes?",
                text + "Apply the edited schedule anyway?",
                parent=self.window,
                default="no",
                icon="warning",
            ):
                return
        try:
            edited = self.editor.result(allow_problems=bool(problems))
        except ValueError as e:
            messagebox.showwarning("Changes not applied", str(e), parent=self.window)
            return
        if self.base:
            self.app.last_successful_request = self.base[1]
            self.app.adopt_recruits(self.base[1])
        self.app.result = edited
        self.window.destroy()
        self.app.render()
        self.app.status.set(
            f"Manual roster edits applied ({delta:+,} score points). Exports use the edited roster."
        )
