"""Manual roster draft and exact fixed-roster scoring. No scheduling search."""

import contextlib
import io
import json
from collections import Counter, defaultdict
from copy import copy, deepcopy

import raid_builder as rb
import raid_parse as parse
import raid_types
import raid_viability as viability
from player_profiles import SPEC_OPTIONS
from raid_attendance import rotation_weights
from raid_gui_worker import serialize_result
from raid_paths import config_file

ROLES = ("tank", "healer", "dps")
LOCKED_BENCH_GROUP = "Lockout conflict"
POINT_LABELS = {
    "everyone_placed": "Players placed",
    "raid_lead": "Raids with a raid lead",
    "fill_slot": "Seats filled",
    "confirmed_signup": "Signup status priority points",
    "both_raids": "Both raid types",
    "bench_rotation_10": "Barrow Deeps bench rotation",
    "bench_rotation_20": "Hyjal Summit bench rotation",
    "bench_rotation_both": "Combined bench rotation",
    "bench_rotation_40": "Onyxia bench rotation",
    "parse_night": "Parse Night performance",
    "buff_base": "Raid buffs/debuffs",
    "group_buff_base": "Party buffs",
    "role_shortfall": "Missing roles",
    "flex_penalty": "Signed-role changes",
    "raid_dps_balance": "Raid DPS balance",
    "party_grouping": "Melee and ranged parties",
    "tank_class_diversity": "Tank diversity",
    "healer_class_diversity": "Healer diversity",
}


# Bonuses each player brings; in a swap, equal ones of the two players cancel out.
PERSONAL_POINTS = {
    *("confirmed_signup", "everyone_placed", "both_raids", "flex_penalty", "parse_night"),
    *(key for key in POINT_LABELS if key.startswith("bench_rotation_")),
}


class AssignmentConflict(ValueError):
    """A proposed move needs explicit approval to remove other assignments."""

    def __init__(self, conflicts, can_keep=False):
        self.conflicts = tuple(conflicts)
        self.can_keep = can_keep  # False when it would be the same raid twice that night
        lines = ["This move conflicts with existing raid assignments:"]
        for conflict in self.conflicts:
            name, old, new, reason, bench = conflict
            lines.append(
                f"• {name}: {old} conflicts with {new} ({reason}). "
                + (
                    "Move to that night's bench."
                    if bench
                    else "Remove from this raid; player stays assigned that night."
                )
            )
        lines.append("")
        if can_keep:
            lines += [
                "Yes: move, and empty the old seat.",
                "No: move, and keep the old seat too. This breaks the rule above.",
                "Cancel: change nothing.",
            ]
        else:
            lines += ["The old seat will be emptied.", "", "Proceed with the move?"]
        super().__init__("\n".join(lines))


class UnsignedAssignment(ValueError):
    """An editor-only assignment requires separate, explicit approval."""

    def __init__(self, warnings):
        self.warnings = tuple(warnings)
        super().__init__(
            "The following players did not sign up for the requested raid:\n\n"
            + "\n".join(f"• {warning}" for warning in self.warnings)
            + "\n\nTheir availability is not confirmed. This does not change their signups, "
            "and they receive no signup-priority points for that raid. Confirm attendance separately."
            "\n\nProceed anyway?"
        )


class RaidLeadRemoved(ValueError):
    """A move that takes the last raid lead out of a raid needs explicit approval."""

    def __init__(self, raids):
        self.raids = tuple(raids)
        super().__init__(
            "This move leaves no raid lead in:\n\n"
            + "\n".join(f"• {raid}" for raid in self.raids)
            + "\n\nMove anyway?"
        )


class RuleBroken(ValueError):
    """An edit that breaks a rostering rule needs explicit approval."""

    def __init__(self, issues):
        self.issues = tuple(issues)
        super().__init__(
            "This change breaks a raid rule:\n\n"
            + "\n".join(f"• {issue}" for issue in self.issues)
            + "\n\nMake the change anyway?"
        )


class RosterEditor:
    """Draft of existing active raids; layout keys are (night, raid ID, group)."""

    def __init__(self, result, request):
        self.original = result
        self.request = deepcopy(request)
        self.cfg = raid_types.for_events(self.request["config"], result.get("event_sources", {}))
        for roster in result["rosters"]:
            if not roster["cancelled"]:
                self.cfg = raid_types.with_night(self.cfg, roster["night_key"])
        self.rows = deepcopy(result["planning_rows"])
        self.players = rb.players_from_rows(
            self.rows,
            self.cfg["nights"],
            self.cfg["raids"],
            allow_cross_role=request.get("cross_role", self.cfg.get("allow_cross_role", True)),
            saved_offspecs=result.get("planning_offspecs", {}),
            low_priority_ids=result.get("planning_low_priority_ids", []),
            raid_lead_ids=result.get("planning_raid_lead_ids", []),
            parse_records=result.get("planning_parse_records", {}),
            rotation_credits=result.get("planning_rotation_credits", {}),
        )
        for p in self.players:
            p.any_role = True
        self.by_id = {p.name: p for p in self.players}
        data = result.get("planning_buffs")
        if data is None:
            data = json.loads(config_file("buffs.json").read_text(encoding="utf-8"))
        self.buffs, self.gbuffs = data["buffs"], data.get("group_buffs", [])
        self.data = data
        self.instances, self.by_type = rb.raid_instances(self.players, self.cfg)
        self.active = set()
        self.layout = {}
        self.gsize = self.cfg.get("group_size", 5)
        # A signups-only result has no schedule yet; a team proposal supplies the raids.
        signups_only = bool(result.get("signups_only"))
        for roster in result["rosters"]:
            if roster["cancelled"]:
                continue
            n, t, run = roster["night_key"], roster["raid_type"], roster["run"]
            rid = self.by_type[t][run - 1]
            self.active.add((n, rid))
            for g in range(-(-roster["size"] // self.gsize)):
                self.layout[n, rid, g] = []
            for group in roster["groups"]:
                self.layout[n, rid, group["number"] - 1] = [
                    (p["player_id"], p["role"]) for p in group["members"]
                ]
        self.original_layout = deepcopy(self.layout)
        self.history = []
        # (what changed, score change, reasons for a swap) for every step in history
        self.log = []
        self.dropped = []
        # shared proposal this draft was imported from (kept through Apply and re-saves)
        self.team_parent = (result.get("team_source") or {}).get("proposal")
        self.signups_only = signups_only
        self.accept_unopened(self.layout)
        if not signups_only:
            self.validate(
                self.layout,
                rules=False,
                approved_unsigned={
                    tuple(key) for key in result.get("manual_unsigned_overrides", [])
                },
            )
        self.baseline = self.evaluate(self.layout)
        self.current = self.baseline

    def viable_unopened(self, layout):
        """Raids that are not open although unassigned signups could fill them."""
        pools = self.free_pools(layout)
        return {
            (n, rid)
            for n in self.cfg["nights"]
            for rid, rc in self.instances.items()
            if (n, rid) not in self.active
            and viability.pool_can_fill(
                [p.allowed_roles() for p in pools[n, rc["raid_type"]]], rc, rc["run"]
            )
        }

    def accept_unopened(self, layout):
        """Take a starting roster as it is, even if newer signups could open more raids.

        Manual edits may not create that situation, but a roster that begins with it
        (for example a team roster from before those signups) must stay usable.
        """
        self.accepted_unopened = self.viable_unopened(layout)

    def unopened_notices(self, layout):
        return [
            f"{self.cfg['nights'][n]} / {self.instances[rid]['name']}: the current signups could "
            "fill this raid too. Rebuild the schedule to add it."
            for n, rid in sorted(self.accepted_unopened & self.viable_unopened(layout))
        ]

    @contextlib.contextmanager
    def trial_structure(self, layout, active):
        """Judge drafts against another set of raids, then restore this editor's own."""
        saved = self.active, self.original_layout
        self.active, self.original_layout = set(active), layout
        try:
            yield
        finally:
            self.active, self.original_layout = saved

    def add_night(self, night):
        """Make room for a raid on a day none of the loaded events uses."""
        if night not in self.cfg["nights"]:
            self.cfg = raid_types.with_night(self.cfg, night)
            for p in self.players:
                p.status.setdefault(night, "none")

    def adopt(self, layout, active):
        """Start over from a roster that opens different raids (a team proposal)."""
        self.active = set(active)
        self.original_layout = deepcopy(layout)
        self.layout = deepcopy(layout)
        self.history = []
        self.log = []
        self.accept_unopened(layout)
        self.baseline = self.evaluate(self.layout)
        self.current = self.baseline

    def seats(self, raids=None):
        """{player: [(night, raid type) they are seated in]}, or only in the given raids"""
        found = defaultdict(list)
        for (n, rid, _), members in self.layout.items():
            if raids is not None and (n, rid) not in raids:
                continue
            for pid, _ in members:
                found[pid].append((n, self.instances[rid]["raid_type"]))
        return found

    def complete_raids(self, layout):
        """The raids that are ready to run: enough players and every required role filled.

        Only these lock their players. A seat in an unfinished raid is still tentative.
        """
        members = defaultdict(list)
        for (n, rid, _), rows in layout.items():
            members[n, rid] += rows
        return {k for k, rows in members.items() if viability.ready(rows, self.instances[k[1]])}

    def waiting_for(self, pid, night, seats=None, locking=None):
        """Raids signed up for that night which the player's seats still allow.

        Someone in Onyxia can still be on the bench for Hyjal Summit, and the reverse.
        So can someone whose own raid is unfinished, except for that raid itself.
        """
        seats = self.seats() if seats is None else seats
        locking = self.seats(self.complete_raids(self.layout)) if locking is None else locking
        seated = seats.get(pid, [])
        return [
            t
            for t in rb.benched_types(self.by_id[pid], night, locking.get(pid, []), self.cfg)
            if (night, t) not in seated
        ]

    def bench(self, night):
        seats, locking = self.seats(), self.seats(self.complete_raids(self.layout))
        return sorted(
            (p.name for p in self.players if self.waiting_for(p.name, night, seats, locking)),
            key=lambda pid: (self.by_id[pid].char.casefold(), pid),
        )

    def bench_eligibility(self, pid, night):
        """Signed raid types split into immediately available and override-only."""
        signed = set(self.waiting_for(pid, night))
        locking = self.seats(self.complete_raids(self.layout))
        locked = {t for n, t in locking.get(pid, []) if n != night}
        return signed - locked, signed & locked

    def bench_lockout_text(self, pid, night):
        """Describe the conflicting raid types in the selected-player panel."""
        open_, locked = self.bench_eligibility(pid, night)
        lines = []
        if locked:
            names = [raid_types.kind_label(t, self.cfg["raids"][t]) for t in sorted(locked)]
            lines.append("Lockout: " + ", ".join(names) + " (override only)")
        if any(raid_types.is_separate(t) for t in open_) and raid_types.core_types(open_):
            lines.append("Also on the bench for Onyxia")
        complete = self.complete_raids(self.layout)
        lines.extend(
            f"In unfinished {self.label(n, rid)}"
            for (n, rid, _), members in sorted(self.layout.items())
            if (n, rid) not in complete and any(p == pid for p, _ in members)
        )
        return "\n".join(lines)

    def bench_groups(self, night):
        """Partition by current eligibility; keep conflicts reachable for overrides."""
        core = raid_types.core_types(self.cfg["raids"])
        sizes = sorted({self.cfg["raids"][t]["size"] for t in core})
        groups = {size: [] for size in sizes}
        separate = {t: [] for t in self.cfg["raids"] if raid_types.is_separate(t)}
        multiple = []
        locked_only = []
        for pid in self.bench(night):
            types, _ = self.bench_eligibility(pid, night)
            available = {self.cfg["raids"][t]["size"] for t in raid_types.core_types(types)}
            if len(available) == 1:
                groups[next(iter(available))].append(pid)
            elif available:
                multiple.append(pid)
            elif types:
                separate[next(iter(types))].append(pid)
            else:
                locked_only.append(pid)
        result = [(f"{size}-man only", groups[size]) for size in sizes]
        if len(sizes) > 1:
            label = "Both raid sizes" if len(sizes) == 2 else "Multiple raid sizes"
            result.append((label, multiple))
        result.extend(
            (f"{raid_types.kind_label(t, self.cfg['raids'][t])} only", ids)
            for t, ids in separate.items()
            if ids
        )
        if locked_only:
            result.append((LOCKED_BENCH_GROUP, locked_only))
        return result

    def profile(self, pid, party):
        n, rid, _ = party
        t = self.instances[rid]["raid_type"]
        p = self.by_id[pid]
        if (n, t) in p.avail:
            return p.for_event(n, t)
        # For an explicitly approved unsigned destination, prefer an actual
        # signup on the same night, then the same raid type on another night.
        # Never manufacture a new class/spec or WCL score.
        if not p.avail:
            raise ValueError(f"{p.char} has no usable signups for a character profile.")
        source = min(p.avail, key=lambda key: (key[0] != n, key[1] != t, key))
        view = copy(p.for_event(*source))
        view.parse_records = []
        return view

    def is_unsigned(self, pid, party):
        n, rid, _ = party
        return (
            rid is not None and (n, self.instances[rid]["raid_type"]) not in self.by_id[pid].avail
        )

    def unsigned_assignments(self, layout):
        return {
            (pid, n, self.instances[rid]["raid_type"])
            for (n, rid, _), members in layout.items()
            for pid, _ in members
            if (n, self.instances[rid]["raid_type"]) not in self.by_id[pid].avail
        }

    def unsigned_warning(self, pid, party, role):
        n, rid, _ = party
        t = self.instances[rid]["raid_type"]
        p = self.profile(pid, party)
        status = "marked absent" if p.marks.get((n, t)) == "absent" else "did not sign up"
        return (
            f"{p.char}: {status} for {self.cfg['nights'][n]} / {self.instances[rid]['name']}. "
            f"Manual override uses {p.cls.title()} / {p.spec_for_role(role).title()} ({role})."
        )

    def unsigned_warnings(self, layout):
        unsigned = self.unsigned_assignments(layout)
        return [
            self.unsigned_warning(pid, party, role)
            for party, members in sorted(layout.items())
            for pid, role in members
            if (pid, party[0], self.instances[party[1]]["raid_type"]) in unsigned
        ]

    def roles(self, pid, party):
        """Signed and confirmed roles first, then the others this class can play."""
        p = self.profile(pid, party)
        allowed = p.allowed_roles()
        return allowed + [r for r in ROLES if r not in allowed and p.cls in SPEC_OPTIONS[r]]

    def _role_at(self, pid, role, party, source):
        p = self.profile(pid, party)
        # A role chosen by hand is kept while the player stays in the same raid.
        return role if role in p.allowed_roles() or source[:2] == party[:2] else p.role

    def move(
        self,
        pid,
        source,
        target,
        swap_pid=None,
        *,
        resolve_conflicts=False,
        keep_conflicts=False,
        allow_unsigned=False,
        allow_no_lead=False,
        allow_rule_break=False,
    ):
        """Move or swap atomically. A bench reference is (night,None,None).

        Every move is possible except into a full party or a full raid.
        One that breaks a rule raises an exception that says so, until it is approved.
        `dropped` then has a line for every seat given up in an unfinished raid.
        """
        if source == target and swap_pid in (None, pid):
            return
        draft = deepcopy(self.layout)
        placements = []

        def remove(who, loc):
            if loc[1] is None:
                if who not in self.bench(loc[0]):
                    raise ValueError("That player is not on this night's bench.")
                return None
            for i, (p, r) in enumerate(draft[loc]):
                if p == who:
                    draft[loc].pop(i)
                    return r
            raise ValueError("Player is no longer in the selected party.")

        def add(who, role, loc, origin):
            if loc[1] is not None:
                if any(p == who for p, _ in draft[loc]):
                    raise ValueError("That player is already in this party.")
                draft[loc].append((who, self._role_at(who, role, loc, origin)))
                placements.append((who, loc))

        if source[1] is None and target[1] is None:
            raise ValueError("That player is already on the bench.")
        role = remove(pid, source)
        if swap_pid is not None:
            if swap_pid == pid:
                raise ValueError("A player cannot swap with themselves.")
            other = remove(swap_pid, target)
            add(swap_pid, other, source, target)
        add(pid, role, target, source)
        conflicts, can_keep = [], True
        seated = {(who, n, rid) for (n, rid, _), rows in self.layout.items() for who, _ in rows}
        complete = self.complete_raids(draft)
        # The roster to compare with: leaving an unfinished raid is not worth a question.
        start, dropped = deepcopy(self.layout), []
        for who, dest in placements:
            n, rid, _ = dest
            raid_type = self.instances[rid]["raid_type"]
            for party, rows in draft.items():
                if party == dest:
                    continue
                pn, prid, _ = party
                old_type = self.instances[prid]["raid_type"]
                same_night = raid_types.clash(self.cfg, n, raid_type, pn, old_type)
                same_type = old_type == raid_type
                if not (same_night or same_type) or not any(p == who for p, r in rows):
                    continue
                same_raid = pn == n and same_type
                if not same_raid and {(who, n, rid), (who, pn, prid)} <= seated:
                    continue  # both seats were approved earlier
                if not same_raid and (pn, prid) not in complete:
                    # An unfinished raid does not lock its players; it just loses them.
                    for rows_of in (draft, start):
                        rows_of[party] = [(p, r) for p, r in rows_of[party] if p != who]
                    dropped.append(f"{self.by_id[who].char} left {self.label(pn, prid)}")
                    continue
                can_keep = can_keep and not same_raid
                old = f"{self.cfg['nights'][pn]} / {self.instances[prid]['name']}"
                new = f"{self.cfg['nights'][n]} / {self.instances[rid]['name']}"
                reason = "same-night assignment" if same_night else "same raid-type lockout"
                conflicts.append((self.by_id[who].char, old, new, reason, not same_night))
                if not (keep_conflicts and can_keep):
                    draft[party] = [(p, r) for p, r in rows if p != who]
        # Signup approval and lockout approval are independent. Neither
        # changes actual signups.
        previous_unsigned = self.unsigned_assignments(self.layout)
        proposed_unsigned = self.unsigned_assignments(draft)
        new_unsigned = proposed_unsigned - previous_unsigned
        self.validate(draft, rules=False, approved_unsigned=proposed_unsigned)
        if new_unsigned and not allow_unsigned:
            raise UnsignedAssignment(
                [
                    self.unsigned_warning(who, dest, next(r for p, r in draft[dest] if p == who))
                    for who, dest in placements
                    if (who, dest[0], self.instances[dest[1]]["raid_type"]) in new_unsigned
                ]
            )
        if conflicts and not (resolve_conflicts or keep_conflicts and can_keep):
            raise AssignmentConflict(conflicts, can_keep)
        lost = self.with_lead(start) - self.with_lead(draft)
        if lost and not allow_no_lead:
            raise RaidLeadRemoved(
                f"{self.cfg['nights'][n]} / {self.instances[rid]['name']}"
                for n, rid in sorted(lost)
            )
        # Keeping both seats was already approved as a broken rule of its own.
        self.approve_rules(
            draft, allow_rule_break, start=start, known={pid, swap_pid} if conflicts else ()
        )
        self.commit(
            draft,
            approved_unsigned=proposed_unsigned,
            note=self.move_text(pid, source, target, swap_pid, draft),
            explain=swap_pid is not None,
        )
        self.dropped = dropped

    def short_label(self, n, rid):
        """'Tue Barrow 1': a raid's name for the narrow list of moves."""
        rc = self.instances[rid]
        name = raid_types.base_name(self.cfg["raids"][rc["raid_type"]]).split()[0]
        number = f" {rc['run']}" if len(self.by_type[rc["raid_type"]]) > 1 else ""
        return f"{self.cfg['nights'][n][:3]} {name}{number}"

    def move_text(self, pid, source, target, swap_pid, draft):
        """'Ana: bench → Tue Hyjal', with any other seat the move emptied."""
        inside = source[1] is not None and source[:2] == target[:2]

        def place(loc):
            if loc[1] is None:
                return "bench"
            return f"party {loc[2] + 1}" if inside else self.short_label(*loc[:2])

        name = self.by_id[pid].char
        if swap_pid is None:
            text = f"{name}: {place(source)} → {place(target)}"
        else:
            other = self.by_id[swap_pid].char
            text = f"{name} ({place(source)}) ↔ {other} ({place(target)})"
        if inside:
            text += f" in {self.short_label(*source[:2])}"
        for who, origin in ((pid, source), (swap_pid, target)):
            old, new = (
                {k[:2] for k, rows in layout.items() if any(p == who for p, _ in rows)}
                for layout in (self.layout, draft)
            )
            for raid in sorted(old - new - {origin[:2]}):
                text += f"; {self.by_id[who].char} left {self.short_label(*raid)}"
        return text

    def approve_rules(self, draft, approved, *, start=None, known=()):
        """Ask about newly broken rules; `known` players' double seats were asked already."""
        before = self.rule_issues(self.layout if start is None else start)
        new = [
            text
            for key, (severity, text) in self.rule_issues(draft).items()
            if not (key[0] == "double" and key[1] in known)
            and severity > before.get(key, (0, ""))[0]
        ]
        if new and not approved:
            raise RuleBroken(new)

    def change_role(self, pid, party, role, *, allow_rule_break=False):
        if role not in self.roles(pid, party):
            raise ValueError(f"{self.by_id[pid].char}'s class has no {role} spec.")
        draft = deepcopy(self.layout)
        draft[party] = [(p, role if p == pid else r) for p, r in draft[party]]
        self.approve_rules(draft, allow_rule_break)
        old = next(r for p, r in self.layout[party] if p == pid)
        where = self.short_label(*party[:2])
        self.commit(draft, note=f"{self.by_id[pid].char}: {old} → {role} in {where}")

    def explain(self, before, after):
        """Why the score differs between two evaluations: [(points, reason)], largest first.

        The points add up to the whole difference. Gains and losses that cancel out,
        such as both players' equal signup points, are left out.
        """
        old, new = before["causes"], after["causes"]
        raids = {k[1] for k in {*old, *new} if k[1] and old.get(k) != new.get(k)}
        changes = []
        for key in {**old, **new}:
            a, text_a = old.get(key, (0, ""))
            b, text_b = new.get(key, (0, ""))
            if a == b:
                continue
            kind, raid, subject = key
            # What can cancel out: the same bonus of two people, or a buff changing parties.
            pool = (kind,) if kind in PERSONAL_POINTS else key
            if kind == "group_buff_base":
                pool = kind, subject[0]
            text = self.reason(kind, subject, a, b, text_b or text_a)
            if raid and len(raids) > 1:
                text += f", {self.short_label(*raid)}"
            changes.append((pool, b - a, text))
        reasons = []
        for pool, change, text in changes:
            opposite = next((r for r in reasons if r[0] == pool and r[1] == -change), None)
            if opposite:
                reasons.remove(opposite)
            else:
                reasons.append((pool, change, text))
        reasons.sort(key=lambda r: (-abs(r[1]), r[2]))
        return [(change, text) for _, change, text in reasons]

    def reason(self, kind, subject, old, new, detail):
        better = new > old
        if kind == "group_buff_base":
            name, party = subject
            verb = "gained" if not old else "lost" if not new else "more use of"
            if old and new and not better:
                verb = "less use of"
            return f"party {party + 1} {verb} {name}"
        if kind == "buff_base":
            if old and new:
                return f"{subject} is {'more' if better else 'less'} useful to this raid"
            return f"raid {'gained' if better else 'lost'} {subject}"
        if kind == "party_grouping":
            change = "separates" if better else "mixes"
            return f"party {subject + 1} {change} tanks/melee and healers/ranged more"
        if kind == "raid_dps_balance":
            return f"raid melee/ranged mix is {'more' if better else 'less'} even"
        if kind in ("tank_class_diversity", "healer_class_diversity"):
            role = kind.split("_")[0]
            return f"{'fewer' if better else 'more'} {role}s share a class"
        if kind == "role_shortfall":
            return f"a required {subject} is {'no longer ' if better else ''}missing"
        if kind == "fill_slot":
            return f"{'more' if better else 'fewer'} seats filled"
        if kind == "raid_lead":
            return "raid lead gained" if better else "no raid lead left"
        name = self.by_id[subject].char
        if kind == "confirmed_signup":
            return f"{name}'s {detail} signup {'counts' if better else 'no longer counts'}"
        if kind == "everyone_placed":
            return f"{name} {'now has a raid' if better else 'has no raid now'}"
        if kind == "both_raids":
            return f"{name} {'now has' if better else 'no longer has'} both raids"
        if kind == "flex_penalty":
            return f"{name} {'no longer plays' if better else 'plays'} off-role as {detail}"
        if kind == "parse_night":
            return f"{name}'s parse {'counts' if better else 'no longer counts'}"
        return f"{name}'s bench rotation bonus {'counts' if better else 'no longer counts'}"

    def commit(self, draft, *, approved_unsigned=None, note="Roster changed", explain=False):
        self.validate(draft, rules=False, approved_unsigned=approved_unsigned)
        evaluated = self.evaluate(draft)
        if draft != self.layout:
            self.history.append(self.layout)
            reasons = self.explain(self.current, evaluated) if explain else []
            self.log.append((note, evaluated["score"] - self.current["score"], reasons))
            self.layout = draft
            self.current = evaluated

    def undo(self):
        if self.history:
            self.layout = self.history.pop()
            self.log.pop()
            self.current = self.evaluate(self.layout)

    def reset(self):
        # Going back to the starting roster is always allowed, even when that
        # starting roster is an unfinished team proposal.
        self.commit(
            deepcopy(self.original_layout),
            approved_unsigned=self.unsigned_assignments(self.original_layout),
            note="Reset to the starting roster",
        )

    def validate(self, layout, *, rules=True, allow_draft=False, approved_unsigned=None):
        """Raise for a roster that cannot exist and, with rules, for any broken rule.

        The editor itself checks without rules: it warns about those instead.
        """
        if approved_unsigned is None:
            approved_unsigned = self.unsigned_assignments(self.layout)
        if self.unsigned_assignments(layout) - approved_unsigned:
            raise ValueError("An unsigned raid assignment needs explicit approval.")
        if set(layout) != set(self.original_layout):
            raise ValueError("Manual editing cannot create or remove raids or parties.")
        seats, types = defaultdict(set), defaultdict(set)
        totals = Counter()
        counts = defaultdict(Counter)
        for party, members in layout.items():
            n, rid, _ = party
            t = self.instances[rid]["raid_type"]
            if len(members) > self.gsize:
                raise ValueError("Party is full. Drop onto a player to swap instead.")
            totals[n, rid] += len(members)
            for pid, role in members:
                p = self.profile(pid, party)
                if not rules:
                    p.spec_for_role(role)  # raises for a role the class does not have
                    if (n, t) in seats[pid]:
                        raise ValueError(f"{p.char} is already in that raid.")
                    seats[pid].add((n, t))
                    continue
                if role not in p.allowed_roles():
                    raise ValueError(f"{p.char} cannot play {role} for that raid.")
                if any(raid_types.clash(self.cfg, n, t, *seat) for seat in seats[pid]):
                    raise ValueError(f"{p.char} is already assigned to a raid that night.")
                if t in types[pid]:
                    kind = raid_types.kind_label(t, self.cfg["raids"][t])
                    raise ValueError(f"{p.char} already has a {kind} raid this lockout week.")
                seats[pid].add((n, t))
                types[pid].add(t)
                counts[n, rid][role] += 1
        for n, rid in self.active:
            rc = self.instances[rid]
            if totals[n, rid] > rc["size"]:
                raise ValueError(
                    f"{self.label(n, rid)} is full ({rc['size']} players). "
                    "Drop onto a player to swap instead."
                )
            if not rules:
                continue
            for role in ("tank", "healer"):
                if counts[n, rid][role] > rc["max_" + role + "s"]:
                    raise ValueError(f"{rc['name']} would exceed its {role} limit.")
        if rules and not allow_draft:
            issues = self.structural_issues(layout)
            if issues:
                raise ValueError(issues[0])

    def with_lead(self, layout):
        """The raids that have at least one raid lead in them."""
        return {
            (n, rid)
            for (n, rid, _), members in layout.items()
            if any(self.by_id[pid].raid_lead for pid, _ in members)
        }

    def rule_issues(self, layout):
        """{rule: (how badly it is broken, what to tell the officer)}

        Comparing the severity shows whether an edit broke a rule or only left it broken.
        Empty seats and missing roles are ordinary warnings, see evaluate().
        """
        issues = {}
        totals, counts = Counter(), defaultdict(Counter)
        for party, members in sorted(layout.items()):
            n, rid, _ = party
            totals[n, rid] += len(members)
            for pid, role in members:
                counts[n, rid][role] += 1
                p = self.profile(pid, party)
                if role not in p.allowed_roles():
                    issues["role", pid, n, rid, role] = (
                        1,
                        f"{p.char}: {role} is not a signed or confirmed role "
                        f"({self.label(n, rid)}).",
                    )
        complete = self.complete_raids(layout)
        for pid, first, second, reason in self.double_seats(layout):
            if {first, second} <= complete:
                issues["double", pid, *first, *second] = (
                    1,
                    f"{self.by_id[pid].char} is in {self.label(*first)} and "
                    f"{self.label(*second)}: {reason}.",
                )
        for n, rid in sorted(self.active):
            rc = self.instances[rid]
            total = totals[n, rid]
            for role in ("tank", "healer"):
                have, limit = counts[n, rid][role], rc["max_" + role + "s"]
                if have > limit:
                    issues["max", n, rid, role] = (
                        have - limit,
                        f"{self.label(n, rid)}: {have} {role}s, but the limit is {limit}.",
                    )
            if not total:
                issues["empty", n, rid] = 1, f"{self.label(n, rid)}: nobody is left in this raid."
            if rc["run"] > 1:
                prev = self.by_type[rc["raid_type"]][rc["run"] - 2]
                if totals[n, prev] < viability.minimum_size(rc):
                    kind = raid_types.kind_label(rc["raid_type"], rc)
                    issues["earlier", n, rid] = (
                        1,
                        f"{self.cfg['nights'][n]}: Earlier {kind} groups should be full while "
                        "later groups are open.",
                    )
        return issues

    def double_seats(self, layout):
        """(player, raid, raid, reason) for everyone seated in two raids that clash."""
        seats = defaultdict(list)
        for (n, rid, _), members in sorted(layout.items()):
            t = self.instances[rid]["raid_type"]
            for pid, _ in members:
                for pn, prid in seats[pid]:
                    old = self.instances[prid]["raid_type"]
                    if raid_types.clash(self.cfg, n, t, pn, old):
                        yield pid, (pn, prid), (n, rid), "both raids are at the same time"
                    elif old == t:
                        reason = "only one of these is allowed per lockout week"
                        yield pid, (pn, prid), (n, rid), reason
                seats[pid].append((n, rid))

    def tentative_seats(self, layout):
        """Notices about double seats that only matter once the unfinished raid fills up."""
        complete = self.complete_raids(layout)
        return [
            f"{self.by_id[pid].char} is also in {self.label(*second)}, besides "
            f"{self.label(*first)}. Free one seat before both raids are complete."
            for pid, first, second, _ in self.double_seats(layout)
            if not {first, second} <= complete
        ]

    def label(self, n, rid):
        return f"{self.cfg['nights'][n]} / {self.instances[rid]['name']}"

    def structural_issues(self, layout):
        """Every broken rule, plus raids the benched players could fill."""
        issues = [text for _, text in self.rule_issues(layout).values()]
        issues.extend(
            f"{self.label(n, rid)}: the benched players could fill this unopened raid. Rebuild the schedule to add it."
            for n, rid in sorted(self.viable_unopened(layout) - self.accepted_unopened)
        )
        return issues

    def free_counts(self, layout):
        return {k: len(v) for k, v in self.free_pools(layout).items()}

    def free_pools(self, layout):
        assignments = defaultdict(list)
        for (n, rid, _), members in layout.items():
            for pid, _ in members:
                assignments[pid].append((n, self.instances[rid]["raid_type"]))
        return {
            (n, t): [
                p.for_event(n, t)
                for p in self.players
                if (n, t) in p.avail
                and not any(
                    (nn, tt) != (n, t) and raid_types.excludes(self.cfg, n, t, nn, tt)
                    for nn, tt in assignments[p.name]
                )
            ]
            for n in self.cfg["nights"]
            for t in self.by_type
        }

    def evaluate(self, layout):
        w = self.cfg["weights"]
        points = {k: 0 for k in POINT_LABELS}
        # The same points split into their causes: {(kind, raid, subject): (points, text)}.
        causes = {}

        def add(kind, value, raid=None, subject=None, text=""):
            points[kind] += value
            if value:
                causes[kind, raid, subject] = value, text

        slots, groups, group_buffs = defaultdict(list), defaultdict(dict), {}
        short, warnings, assigned_types = {}, [], defaultdict(set)
        rotation_types = defaultdict(set)
        first_raid = {}  # who has a seat in a core raid that earns the first-raid bonus
        for party, rows in layout.items():
            n, rid, g = party
            members = [(self.profile(pid, party), role) for pid, role in rows]
            slots[n, rid].extend(members)
            groups[n, rid][g] = members
            value, active = rb.party_effects(members, self.gbuffs, w["group_buff_base"])
            group_buffs[n, rid, g] = active
            points["group_buff_base"] += value
            names = {name for name, _ in active}
            for b in self.gbuffs:
                gain = b.get("weight", 1) * sum(rb.group_value(p, b, r) for p, r in members)
                if b["name"] in names and gain:
                    causes["group_buff_base", (n, rid), (b["name"], g)] = (
                        w["group_buff_base"] * gain,
                        "",
                    )
            add(
                "party_grouping",
                -w.get("party_grouping", rb.PARTY_GROUPING_WEIGHT) * rb.out_of_place(members),
                (n, rid),
                g,
            )
            for p, role in members:
                t = self.instances[rid]["raid_type"]
                assigned_types[p.name].add(t)
                if not raid_types.is_separate(t) and self.by_id[p.name].earns_first_raid(n, t):
                    first_raid[p.name] = True
                if (n, t) in self.by_id[p.name].avail:
                    rotation_types[p.name].add(t)
                if role != p.role:
                    add("flex_penalty", -w["flex_penalty"], (n, rid), p.name, role)
        for n, rid in sorted(self.active):
            rc = self.instances[rid]
            members = slots[n, rid]
            here = n, rid
            add("fill_slot", w["fill_slot"] * len(members), here)
            if any(p.raid_lead for p, _ in members):
                add("raid_lead", w.get("raid_lead", rb.RAID_LEAD_WEIGHT), here)
            elif self.original.get("raid_leads_in_use"):
                warnings.append(f"{self.cfg['nights'][n]} / {rc['name']}: no raid lead.")
            for p, _ in members:
                bonus = p.signup_bonus(n, rc["raid_type"], w)
                add("confirmed_signup", bonus, here, p.name, p.signup_state(n, rc["raid_type"]))
            for b in self.buffs:
                value = rb.raid_buff_score(members, b, rc["size"], w["buff_base"])
                add("buff_base", value, here, b["name"])
            mix = rb.dps_mix(members)
            add(
                "raid_dps_balance",
                -w.get("raid_dps_balance", 40) * max(0, abs(mix["melee"] - mix["ranged"]) - 1),
                here,
            )
            counts = Counter(r for _, r in members)
            for role in ROLES:
                missing = max(
                    0,
                    rc["min_" + ("dps" if role == "dps" else role + "s")] - counts[role],
                )
                if missing:
                    short[n, rid, role] = missing
                    warnings.append(
                        f"{self.cfg['nights'][n]} / {rc['name']}: missing {missing} {role}."
                    )
                    add("role_shortfall", -w["role_shortfall"] * missing, here, role)
                if role != "dps":
                    cls = Counter(
                        p.cls for p, r in members if r == role and p.cls not in ("", "unknown")
                    )
                    weight = w.get(role + "_class_diversity", 80 if role == "tank" else 40)
                    add(
                        role + "_class_diversity",
                        -weight * sum(c * (c - 1) // 2 for c in cls.values()),
                        here,
                    )
            empty = rc["size"] - len(members)
            if empty > 0:
                raid = f"{self.cfg['nights'][n]} / {rc['name']}"
                warnings.append(
                    f"{raid}: can run with {len(members)}/{rc['size']} players, {empty} empty seats."
                    if viability.ready(members, rc)
                    else f"{raid}: only {len(members)}/{rc['size']} seats."
                )
        mode = parse.settings(self.cfg)
        if mode:
            target = mode["night"], mode["raid_type"]
            for p, role in slots.get(target, []):
                add("parse_night", parse.points(p, role, mode), target, p.name)
        for pid, types in assigned_types.items():
            if pid in first_raid:
                add("everyone_placed", self.by_id[pid].participation_bonus(w), None, pid)
            if set(raid_types.core_types(self.by_type)) <= types:
                add("both_raids", self.by_id[pid].both_participation_bonus(self.cfg), None, pid)
        for pid, types in rotation_types.items():
            for key, value in (
                self.by_id[pid]
                .rotation_points(rotation_weights(self.cfg), types, self.by_type)
                .items()
            ):
                add(key, value, None, pid)
        # Party numbers are kept as manually arranged. The optimizer orders
        # parties by size only to break search symmetry; labels do not affect score.
        free = self.free_counts(layout)
        cancelled = {
            (n, rid): free[n, rc["raid_type"]]
            for n in self.cfg["nights"]
            for rid, rc in self.instances.items()
            if rc["run"] == 1 and (n, rid) not in self.active
        }
        raw = dict(
            raid_instances=self.instances,
            active_raids=self.active,
            slots=slots,
            groups=groups,
            group_buffs=group_buffs,
            short=short,
            cancelled=cancelled,
            optimal=False,
            solver_passes=[],
        )
        pairs = self.original.get("planning_relationships", [])
        if pairs:
            raw["relationship_summary"] = rb.relationship_summary(self.players, slots, pairs)
        structural = self.structural_issues(layout)
        return dict(
            score=sum(points.values()),
            points=points,
            causes=causes,
            warnings=warnings
            + self.unsigned_warnings(layout)
            + structural
            + self.tentative_seats(layout)
            + self.unopened_notices(layout),
            structural_warnings=structural,
            raw=raw,
        )

    def apply_problems(self):
        """What is wrong with the draft as a schedule: unfilled raids and broken rules."""
        problems = []
        for n, rid in sorted(self.active):
            rc = self.instances[rid]
            members = self.current["raw"]["slots"].get((n, rid), [])
            if viability.ready(members, rc):
                continue
            missing = [
                f"missing {count} {role}"
                for role in ROLES
                if (count := self.current["raw"]["short"].get((n, rid, role), 0))
            ]
            seats = f"{len(members)}/{rc['size']} seats"
            problems.append(f"{self.label(n, rid)}: {', '.join([seats, *missing])}.")
        problems += [text for _, text in self.rule_issues(self.layout).values()]
        return problems + self.tentative_seats(self.layout)

    def result(self, headline=None, *, allow_problems=False):
        """Rebuild every view and export from the same edited draft.

        allow_problems accepts a roster the officer approved despite apply_problems().
        headline replaces the "manually edited" score comparison in the report, for a
        roster that was loaded as a whole (a team proposal) rather than edited by hand.
        """
        raw = self.current["raw"]
        for n, rid in self.active:
            if not allow_problems and not viability.ready(
                raw["slots"].get((n, rid), []), self.instances[rid]
            ):
                raise ValueError(
                    "Incomplete roster: every raid needs enough players and every required role covered before applying. Add PUGs or rebuild if necessary."
                )
        self.validate(self.layout, rules=not allow_problems)
        unsigned_warnings = self.unsigned_warnings(self.layout)
        previous_warnings = set(self.original.get("manual_unsigned_warnings", []))
        warnings = [
            w for w in self.original.get("warnings", []) if w not in previous_warnings
        ] + unsigned_warnings
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            if headline:
                print(headline)
                print(f"Score: {self.current['score']:,}")
                for k, label in POINT_LABELS.items():
                    print(f"  {label}: {self.current['points'][k]:,}")
            else:
                print("MANUALLY EDITED SCHEDULE — not solver-certified optimal")
                print(f"Recalculated original score: {self.baseline['score']:,}")
                print(
                    f"Edited score: {self.current['score']:,} ({self.current['score'] - self.baseline['score']:+,})"
                )
                for k, label in POINT_LABELS.items():
                    before = self.baseline["points"][k]
                    after = self.current["points"][k]
                    print(f"  {label}: {after:,} ({after - before:+,})")
            for line in self.original.get("summary", []):
                print(line)
            for line in warnings:
                print(line)
            for rec in self.request.get("recruits", []):
                print(
                    f"PUG: {rec['name']} — {rec['role']} {rec['class']}/{rec['spec']}, {', '.join(rec['availability'])}"
                )
            rb.report(self.players, raw, self.cfg, self.buffs, self.gbuffs)
        output = serialize_result(
            rb,
            self.players,
            raw,
            self.cfg,
            self.buffs,
            self.original.get("summary", []),
            warnings,
            out.getvalue(),
            self.request,
            gbuffs=self.gbuffs,
        )
        output.update(
            planning_rows=self.rows,
            planning_buffs=self.data,
            event_sources=deepcopy(self.original.get("event_sources", {})),
            planning_offspecs=self.original.get("planning_offspecs", {}),
            planning_low_priority_ids=self.original.get("planning_low_priority_ids", []),
            planning_raid_lead_ids=self.original.get("planning_raid_lead_ids", []),
            raid_leads_in_use=self.original.get("raid_leads_in_use", False),
            planning_parse_records=self.original.get("planning_parse_records", {}),
            planning_rotation_credits=self.original.get("planning_rotation_credits", {}),
            planning_relationships=self.original.get("planning_relationships", []),
            relationship_summary=raw.get("relationship_summary", {}),
            profile_source=self.original.get("profile_source", "raid-helper"),
            manual_edit=True,
            manual_unsigned_overrides=sorted(self.unsigned_assignments(self.layout)),
            manual_unsigned_warnings=unsigned_warnings,
            team_source=self.original.get("team_source"),
            manual_score=self.current["score"],
            manual_breakdown=self.current["points"],
        )
        return output
