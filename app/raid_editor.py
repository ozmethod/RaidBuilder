"""Manual roster draft and exact fixed-roster scoring. No scheduling search."""

import contextlib
import io
import json
from collections import Counter, defaultdict
from copy import copy, deepcopy

import raid_builder as rb
import raid_parse as parse
import raid_viability as viability
from raid_attendance import rotation_weights
from raid_gui_worker import serialize_result
from raid_paths import config_file

ROLES = ("tank", "healer", "dps")
LOCKED_BENCH_GROUP = "Lockout conflict"
POINT_LABELS = {
    "everyone_placed": "Players placed",
    "fill_slot": "Seats filled",
    "confirmed_signup": "Signup status priority points",
    "both_raids": "Both raid types",
    "bench_rotation_10": "Barrow Deeps bench rotation",
    "bench_rotation_20": "Hyjal Summit bench rotation",
    "bench_rotation_both": "Combined bench rotation",
    "parse_night": "Parse Night performance",
    "buff_base": "Raid buffs/debuffs",
    "group_buff_base": "Party buffs",
    "role_shortfall": "Missing roles",
    "flex_penalty": "Signed-role changes",
    "raid_dps_balance": "Raid DPS balance",
    "party_dps_balance": "Party DPS balance",
    "tank_class_diversity": "Tank diversity",
    "healer_class_diversity": "Healer diversity",
}


class AssignmentConflict(ValueError):
    """A proposed move needs explicit approval to remove other assignments."""

    def __init__(self, conflicts):
        self.conflicts = tuple(conflicts)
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
        lines.extend(
            [
                "",
                "The requested move will take priority. Removed seats stay empty.",
                "Any missing roles or required seats must be fixed before applying the schedule.",
                "",
                "Proceed with the move?",
            ]
        )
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


class RosterEditor:
    """Draft of existing active raids; layout keys are (night, raid ID, group)."""

    def __init__(self, result, request):
        self.original = result
        self.request = deepcopy(request)
        self.cfg = self.request["config"]
        self.rows = deepcopy(result["planning_rows"])
        self.players = rb.players_from_rows(
            self.rows,
            self.cfg["nights"],
            self.cfg["raids"],
            allow_cross_role=request.get("cross_role", self.cfg.get("allow_cross_role", True)),
            saved_offspecs=result.get("planning_offspecs", {}),
            low_priority_ids=result.get("planning_low_priority_ids", []),
            parse_records=result.get("planning_parse_records", {}),
            rotation_credits=result.get("planning_rotation_credits", {}),
        )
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
        # shared proposal this draft was imported from (kept through Apply and re-saves)
        self.team_parent = (result.get("team_source") or {}).get("proposal")
        self.signups_only = signups_only
        self.accept_unopened(self.layout)
        if not signups_only:
            self.validate(
                self.layout,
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

    def adopt(self, layout, active):
        """Start over from a roster that opens different raids (a team proposal)."""
        self.active = set(active)
        self.original_layout = deepcopy(layout)
        self.layout = deepcopy(layout)
        self.history = []
        self.accept_unopened(layout)
        self.baseline = self.evaluate(self.layout)
        self.current = self.baseline

    def bench(self, night):
        assigned = {
            pid for (n, _, _), members in self.layout.items() if n == night for pid, _ in members
        }
        return sorted(
            (
                p.name
                for p in self.players
                if p.name not in assigned and any(n == night for n, _ in p.avail)
            ),
            key=lambda pid: (self.by_id[pid].char.casefold(), pid),
        )

    def bench_eligibility(self, pid, night):
        """Signed raid types split into immediately available and override-only."""
        signed = {t for n, t in self.by_id[pid].avail if n == night}
        locked = {
            self.instances[rid]["raid_type"]
            for (n, rid, _), members in self.layout.items()
            if n != night and any(p == pid for p, _ in members)
        }
        return signed - locked, signed & locked

    def bench_lockout_text(self, pid, night):
        """Describe the conflicting raid types in the selected-player panel."""
        _, locked = self.bench_eligibility(pid, night)
        sizes = sorted({self.cfg["raids"][t]["size"] for t in locked})
        return (
            "Lockout: " + ", ".join(f"{size}-man" for size in sizes) + " (override only)"
            if sizes
            else ""
        )

    def bench_groups(self, night):
        """Partition by current eligibility; keep conflicts reachable for overrides."""
        sizes = sorted({rc["size"] for rc in self.cfg["raids"].values()})
        groups = {size: [] for size in sizes}
        multiple = []
        locked_only = []
        for pid in self.bench(night):
            types, _ = self.bench_eligibility(pid, night)
            available = {self.cfg["raids"][t]["size"] for t in types}
            if len(available) == 1:
                groups[next(iter(available))].append(pid)
            elif available:
                multiple.append(pid)
            else:
                locked_only.append(pid)
        result = [(f"{size}-man only", groups[size]) for size in sizes]
        if len(sizes) > 1:
            label = "Both raid sizes" if len(sizes) == 2 else "Multiple raid sizes"
            result.append((label, multiple))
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
        return self.profile(pid, party).allowed_roles()

    def _role_at(self, pid, role, party):
        p = self.profile(pid, party)
        return role if role in p.allowed_roles() else p.role

    def move(
        self,
        pid,
        source,
        target,
        swap_pid=None,
        *,
        resolve_conflicts=False,
        allow_unsigned=False,
    ):
        """Move or swap atomically. A bench reference is (night,None,None)."""
        if source == target and swap_pid is None:
            return
        if source == target and swap_pid == pid:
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

        def add(who, role, loc):
            if loc[1] is not None:
                draft[loc].append((who, self._role_at(who, role, loc)))
                placements.append((who, loc))

        if source[1] is None and target[1] is None:
            raise ValueError("Drag a benched player onto a raid party or rostered player.")
        if (source[1] is None or target[1] is None) and source[0] != target[0]:
            raise ValueError("Use the bench for the player's current raid night.")
        role = remove(pid, source)
        if swap_pid is not None:
            if swap_pid == pid:
                raise ValueError("A player cannot swap with themselves.")
            other = remove(swap_pid, target)
            add(swap_pid, other, source)
        add(pid, role, target)
        conflicts = []
        for who, dest in placements:
            n, rid, _ = dest
            raid_type = self.instances[rid]["raid_type"]
            for party, rows in draft.items():
                if party == dest:
                    continue
                pn, prid, _ = party
                same_night = pn == n
                same_type = self.instances[prid]["raid_type"] == raid_type
                if not (same_night or same_type) or not any(p == who for p, r in rows):
                    continue
                old = f"{self.cfg['nights'][pn]} / {self.instances[prid]['name']}"
                new = f"{self.cfg['nights'][n]} / {self.instances[rid]['name']}"
                reason = "same-night assignment" if same_night else "same raid-type lockout"
                conflicts.append((self.by_id[who].char, old, new, reason, not same_night))
                draft[party] = [(p, r) for p, r in rows if p != who]
        # Signup approval and lockout approval are independent. Neither
        # changes actual signups, capacity limits, roles, or weekly lockouts.
        previous_unsigned = self.unsigned_assignments(self.layout)
        proposed_unsigned = self.unsigned_assignments(draft)
        new_unsigned = proposed_unsigned - previous_unsigned
        allow_draft = bool(conflicts or self.current.get("structural_warnings"))
        self.validate(draft, allow_draft=allow_draft, approved_unsigned=proposed_unsigned)
        if new_unsigned and not allow_unsigned:
            raise UnsignedAssignment(
                [
                    self.unsigned_warning(who, dest, next(r for p, r in draft[dest] if p == who))
                    for who, dest in placements
                    if (who, dest[0], self.instances[dest[1]]["raid_type"]) in new_unsigned
                ]
            )
        if conflicts and not resolve_conflicts:
            raise AssignmentConflict(conflicts)
        self.commit(draft, allow_draft=allow_draft, approved_unsigned=proposed_unsigned)

    def change_role(self, pid, party, role):
        if role not in self.roles(pid, party):
            raise ValueError("That role is not supported by the player's signups.")
        draft = deepcopy(self.layout)
        draft[party] = [(p, role if p == pid else r) for p, r in draft[party]]
        self.commit(draft)

    def commit(self, draft, *, allow_draft=False, approved_unsigned=None):
        self.validate(
            draft,
            allow_draft=allow_draft or bool(self.current.get("structural_warnings")),
            approved_unsigned=approved_unsigned,
        )
        evaluated = self.evaluate(draft)
        if draft != self.layout:
            self.history.append(self.layout)
            self.layout = draft
            self.current = evaluated

    def undo(self):
        if self.history:
            self.layout = self.history.pop()
            self.current = self.evaluate(self.layout)

    def reset(self):
        # Going back to the starting roster is always allowed, even when that
        # starting roster is an unfinished team proposal.
        self.commit(
            deepcopy(self.original_layout),
            allow_draft=True,
            approved_unsigned=self.unsigned_assignments(self.original_layout),
        )

    def validate(self, layout, *, allow_draft=False, approved_unsigned=None):
        if approved_unsigned is None:
            approved_unsigned = self.unsigned_assignments(self.layout)
        if self.unsigned_assignments(layout) - approved_unsigned:
            raise ValueError("An unsigned raid assignment needs explicit approval.")
        if set(layout) != set(self.original_layout):
            raise ValueError("Manual editing cannot create or remove raids or parties.")
        nights, types = defaultdict(set), defaultdict(set)
        totals = Counter()
        counts = defaultdict(Counter)
        for party, members in layout.items():
            n, rid, _ = party
            t = self.instances[rid]["raid_type"]
            if len(members) > self.gsize:
                raise ValueError("Party is full. Drop onto a player to swap instead.")
            for pid, role in members:
                p = self.profile(pid, party)
                if role not in p.allowed_roles():
                    raise ValueError(f"{p.char} cannot play {role} for that raid.")
                if n in nights[pid]:
                    raise ValueError(f"{p.char} is already assigned to a raid that night.")
                if t in types[pid]:
                    raise ValueError(f"{p.char} already has a {t}-man raid this lockout week.")
                nights[pid].add(n)
                types[pid].add(t)
                totals[n, rid] += 1
                counts[n, rid][role] += 1
        for n, rid in self.active:
            rc = self.instances[rid]
            if totals[n, rid] > rc["size"]:
                raise ValueError("An edited raid must remain within its capacity.")
            for role in ("tank", "healer"):
                if counts[n, rid][role] > rc["max_" + role + "s"]:
                    raise ValueError(f"{rc['name']} would exceed its {role} limit.")
        if not allow_draft:
            issues = self.structural_issues(layout)
            if issues:
                raise ValueError(issues[0])

    def structural_issues(self, layout):
        """Temporary structural deficits may be repaired in a confirmed override draft."""
        totals = Counter()
        for (n, rid, _), members in layout.items():
            totals[n, rid] += len(members)
        issues = []
        for n, rid in sorted(self.active):
            rc = self.instances[rid]
            if not totals[n, rid]:
                issues.append(
                    f"{self.cfg['nights'][n]} / {rc['name']}: an edited raid must remain active."
                )
            if rc["run"] > 1:
                prev = self.by_type[rc["raid_type"]][rc["run"] - 2]
                if totals[n, prev] != rc["size"]:
                    issues.append(
                        f"{self.cfg['nights'][n]}: Earlier 10-man groups must remain full while later groups are open."
                    )
        issues.extend(
            f"{self.cfg['nights'][n]} / {self.instances[rid]['name']}: This move would make an unopened raid role-viable. Rebuild the schedule instead."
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
                    (nn == n and tt != t) or (nn != n and tt == t) for nn, tt in assignments[p.name]
                )
            ]
            for n in self.cfg["nights"]
            for t in self.by_type
        }

    def evaluate(self, layout):
        w = self.cfg["weights"]
        points = {k: 0 for k in POINT_LABELS}
        slots, groups, group_buffs = defaultdict(list), defaultdict(dict), {}
        short, warnings, assigned_types = {}, [], defaultdict(set)
        rotation_types = defaultdict(set)
        for party, rows in layout.items():
            n, rid, g = party
            members = [(self.profile(pid, party), role) for pid, role in rows]
            slots[n, rid].extend(members)
            groups[n, rid][g] = members
            value, active = rb.party_effects(members, self.gbuffs, w["group_buff_base"])
            group_buffs[n, rid, g] = active
            points["group_buff_base"] += value
            mix = rb.dps_mix(members)
            points["party_dps_balance"] -= w.get("party_dps_balance", 2) * max(
                0, abs(mix["melee"] - mix["ranged"]) - 1
            )
            for p, role in members:
                t = self.instances[rid]["raid_type"]
                assigned_types[p.name].add(t)
                if (n, t) in self.by_id[p.name].avail:
                    rotation_types[p.name].add(t)
                if role != p.role:
                    points["flex_penalty"] -= w["flex_penalty"]
        for n, rid in sorted(self.active):
            rc = self.instances[rid]
            members = slots[n, rid]
            points["fill_slot"] += w["fill_slot"] * len(members)
            points["confirmed_signup"] += sum(
                p.signup_bonus(n, rc["raid_type"], w) for p, _ in members
            )
            points["buff_base"] += sum(
                rb.raid_buff_score(members, b, rc["size"], w["buff_base"]) for b in self.buffs
            )
            mix = rb.dps_mix(members)
            points["raid_dps_balance"] -= w.get("raid_dps_balance", 40) * max(
                0, abs(mix["melee"] - mix["ranged"]) - 1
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
                    points["role_shortfall"] -= w["role_shortfall"] * missing
                if role != "dps":
                    cls = Counter(
                        p.cls for p, r in members if r == role and p.cls not in ("", "unknown")
                    )
                    points[role + "_class_diversity"] -= w.get(
                        role + "_class_diversity", 80 if role == "tank" else 40
                    ) * sum(c * (c - 1) // 2 for c in cls.values())
            if len(members) < rc["size"]:
                warnings.append(
                    f"{self.cfg['nights'][n]} / {rc['name']}: only {len(members)}/{rc['size']} seats."
                )
        mode = parse.settings(self.cfg)
        if mode:
            points["parse_night"] = parse.summarize(
                slots.get((mode["night"], mode["raid_type"]), []), mode
            )["points"]
        points["everyone_placed"] = sum(
            self.by_id[pid].participation_bonus(w) for pid in assigned_types
        )
        points["both_raids"] = sum(
            self.by_id[pid].both_participation_bonus(w)
            for pid, types in assigned_types.items()
            if len(types) == len(self.by_type)
        )
        for pid, types in rotation_types.items():
            for key, value in (
                self.by_id[pid]
                .rotation_points(rotation_weights(self.cfg), types, self.by_type)
                .items()
            ):
                points[key] += value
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
            warnings=warnings
            + self.unsigned_warnings(layout)
            + structural
            + self.unopened_notices(layout),
            structural_warnings=structural,
            raw=raw,
        )

    def result(self, headline=None):
        """Rebuild every view and export from the same edited draft.

        headline replaces the "manually edited" score comparison in the report, for a
        roster that was loaded as a whole (a team proposal) rather than edited by hand.
        """
        raw = self.current["raw"]
        for n, rid in self.active:
            if not viability.ready(raw["slots"].get((n, rid), []), self.instances[rid]):
                raise ValueError(
                    "Incomplete roster: every seat must be filled and every required role covered before applying. Add PUGs or rebuild if necessary."
                )
        self.validate(self.layout)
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
