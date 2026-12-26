"""Raid scheduler: signup rules, scoring, the optimizer passes and the text report.

Used by the solver process (raid_gui_worker) and the roster editor.

Signup row fields:
    player, character, class, spec, role, n1_10, n1_20, n2_10, n2_20
  role: tank | healer | dps
  raid columns: "yes" (signed up), "ABSENT" (unavailable for this raid), or blank.

Rules:
  * One raid per player per night.
  * One completion of each raid type per player per week.
  * 10-player raids may have multiple rosters per night; every earlier
    roster must be full before another opens. All share one lockout.
  * Scheduled raids require every seat filled and every minimum role; activation is
    mandatory if distinct non-conflicting signups can meet these requirements.
  * Availability is raid-specific. A valid signup wins over an ABSENT mark
    on another raid sheet that night; the conflict is reported. Blank or
    ABSENT sheets never grant eligibility.
  * Raid-specific signup profiles retain class/spec/role while sharing identity.
  * Mixed Hunter Marksman/Survival signups use Marksmanship.
  * Selected rosters minimize changes from signed roles; demonstrated same-class support is available if needed.
  * Prefer roughly even melee and ranged DPS in each raid and, more lightly, party.
  * Prefer different tank classes and a diverse healer class mix in each raid.
  * Raid-wide buffs score according to who benefits from the assigned raid composition.
  * Tanks and healers may switch to a predetermined DPS spec; buff scoring
    uses the role and specialization assigned to each raid.
  * All scheduled raids meet configured tank/healer/DPS minimums.
    Incomplete recruitment drafts do not reserve players.
  * Weighted goals: place everyone at least once, fill slots, and award one
    bonus per player assigned to both raid types; also optimize buffs and roles.
"""

import math
import threading
import time
from collections import Counter, defaultdict
from copy import copy
from functools import lru_cache, partial
from itertools import combinations

import raid_parse as parse
import raid_types
import raid_viability as viability
from ortools.sat.python import cp_model
from raid_attendance import rotation_awards, rotation_weights
from raid_signup_profiles import (
    ABSENT,
    ROLE_ALIASES,
    SIGNED,
    SIGNUP_WEIGHTS,
    canonical_spec,
    normalize_hunter_profiles,
)
from raid_solver_settings import solver_worker_count

# Fixed DPS offspecs by class. Feral tank is a special case below.
DPS_OFFSPECS = {
    "warrior": "fury",
    "paladin": "retribution",
    "priest": "shadow",
    "druid": "balance",
    "shaman": "elemental",
    # Defaults for any unusual tank/healer signup in these DPS classes.
    "rogue": "combat",
    "hunter": "marksmanship",
    "mage": "fire",
    "warlock": "destruction",
}


# --------------------------------------------------------------------------
# Loading and interpreting signups
# --------------------------------------------------------------------------
RAID_LEAD_WEIGHT = 5000


class Player:
    any_role = False  # the roster editor may seat someone in any role of their class

    def __init__(
        self,
        idx,
        row,
        nights,
        raids,
        allow_cross_role=False,
        confirmed_offspecs=None,
        low_priority=False,
        raid_lead=False,
        parse_records=None,
        rotation_credits=None,
    ):
        self.idx = idx
        self.name = row["player"].strip()
        self.char = row["character"].strip()
        self.cls = row["class"].strip().lower()
        self.spec = canonical_spec(self.cls, row["spec"].strip().lower())
        role = row["role"].strip().lower()
        if role not in ROLE_ALIASES:
            raise ValueError(f"Unknown role '{role}' for {self.name}")
        self.role = ROLE_ALIASES[role]
        self.warnings = []
        self.allow_cross_role = allow_cross_role
        self.confirmed_offspecs = confirmed_offspecs or {}
        self.low_priority = low_priority
        self.raid_lead = raid_lead
        self.parse_records = parse_records or []
        self.rotation_credits = rotation_credits or {}

        # marks[(night, raid)] -> 'yes' | 'absent' | ''
        self.marks = {}
        self.profiles = {}
        self.signup_states = {}  # per event, not per player or per night
        for n in nights:
            for r in raids:
                v = (row.get(f"{n}_{r}") or "").strip().lower()
                self.marks[(n, r)] = "yes" if v in SIGNED else ("absent" if v in ABSENT else "")
                if self.marks[(n, r)] == "yes":
                    status = (row.get(f"{n}_{r}_status") or "available").strip().lower()
                    self.signup_states[(n, r)] = (
                        status if status in ("tentative", "bench", "late") else "available"
                    )
                    cls = (row.get(f"{n}_{r}_class") or self.cls).strip().lower()
                    spec = (row.get(f"{n}_{r}_spec") or self.spec).strip().lower()
                    role = (row.get(f"{n}_{r}_role") or self.role).strip().lower()
                    if role not in ROLE_ALIASES:
                        raise ValueError(f"Unknown role '{role}' for {self.name} on {n}_{r}")
                    self.profiles[(n, r)] = (cls, spec, ROLE_ALIASES[role])

        # A Hunter who signs both specs is treated as Marksmanship for all
        # of their Marksman/Survival DPS signups, independent of event order.
        self.profiles = normalize_hunter_profiles(self.profiles)
        if (
            self.cls == "hunter"
            and self.spec == "survival"
            and any(
                cls == "hunter" and spec == "marksmanship" and role == "dps"
                for cls, spec, role in self.profiles.values()
            )
        ):
            self.spec = "marksmanship"

        # Decide each night's status
        self.status = {}  # night -> available | absent_marked | absent_inferred | none
        self.avail = set()  # (night, raid) the player may be placed in
        signed_nights = [n for n in nights if any(self.marks[(n, r)] == "yes" for r in raids)]
        for n in nights:
            marks = [self.marks[(n, r)] for r in raids]
            if "yes" in marks:
                self.status[n] = "available"
                for r in raids:
                    if self.marks[(n, r)] == "yes":
                        self.avail.add((n, r))
                if "absent" in marks:
                    signed = ", ".join(
                        raids[r]["name"] for r in raids if self.marks[(n, r)] == "yes"
                    )
                    absent = ", ".join(
                        raids[r]["name"] for r in raids if self.marks[(n, r)] == "absent"
                    )
                    self.warnings.append(
                        f"{nights[n]}: signed up for {signed}, ABSENT for {absent}. "
                        "Signup retained; absent raids remain unavailable."
                    )
            elif "absent" in marks:
                self.status[n] = "absent_marked"
            elif signed_nights:
                self.status[n] = "absent_inferred"  # signed up other night, silent here
            else:
                self.status[n] = "none"

    def participation_bonus(self, weights):
        """One per-person participation bonus, waived for low-priority profiles."""
        return 0 if self.low_priority else weights["everyone_placed"]

    def earns_first_raid(self, night, raid_type):
        """Whether a seat in this raid counts for that bonus: not on a tentative signup."""
        return self.signup_state(night, raid_type) != "tentative"

    def both_participation_bonus(self, cfg):
        """The two-raid bonus: only for someone bench rotation says missed it last time.

        Without rotation there is no history to go by, so nobody gets it.
        """
        missed = self.effective_rotation_credits.get("both")
        used = cfg.get("bench_rotation_enabled", True)
        return cfg["weights"]["both_raids"] if missed and used else 0

    @property
    def effective_rotation_credits(self):
        """Keep history intact but waive every rotation bonus for low priority."""
        return {} if self.low_priority else self.rotation_credits

    def rotation_points(self, weights, assigned_types, raid_types):
        return rotation_awards(self.effective_rotation_credits, weights, assigned_types, raid_types)

    def signup_state(self, night, raid_type):
        return self.signup_states.get((night, raid_type), "")

    def signup_bonus(self, night, raid_type, weights):
        state = self.signup_state(night, raid_type)
        if state not in SIGNUP_WEIGHTS:
            return 0
        key, default = SIGNUP_WEIGHTS[state]
        return weights.get(key, default)

    def for_event(self, night, raid_type):
        """View of this player as signed up for a particular raid; same identity."""
        profile = self.profiles.get((night, raid_type), (self.cls, self.spec, self.role))
        if profile == (self.cls, self.spec, self.role):
            return self
        view = copy(self)
        view.cls, view.spec, view.role = profile
        return view

    def learned_roles(self):
        """Learn demonstrated same-class support roles for other signed events."""
        if not self.allow_cross_role:
            return {}
        learned = {}
        for key in sorted(self.avail):
            cls, spec, role = self.profiles[key]
            if cls == self.cls and role in ("tank", "healer"):
                learned.setdefault(role, spec)
        for role, spec in self.confirmed_offspecs.get(self.cls, {}).items():
            if role in ("tank", "healer"):
                learned[role] = spec
        return learned

    def allowed_roles(self):
        roles = [self.role]
        if self.role != "dps":
            roles.append("dps")
        return roles + [r for r in self.learned_roles() if r not in roles]

    def spec_for_role(self, role):
        """Return the spec actually played in this assignment, not the signup spec."""
        if role == self.role:
            return self.spec
        learned = self.learned_roles()
        if role in learned:
            return learned[role]
        if role == "dps" and self.role in ("tank", "healer"):
            confirmed = self.confirmed_offspecs.get(self.cls, {}).get("dps")
            if confirmed:
                return confirmed
            if self.cls == "druid" and self.spec in ("feral", "guardian"):
                return "feral"
            if self.cls in DPS_OFFSPECS:
                return DPS_OFFSPECS[self.cls]
        if self.any_role:
            from player_profiles import SPEC_OPTIONS

            specs = SPEC_OPTIONS.get(role, {}).get(self.cls)
            if specs:
                return specs[0]
        raise ValueError(
            f"No offspec mapping for {self.char}: {self.cls}/{self.spec} ({self.role} -> {role})"
        )

    def dps_style(self, role):
        """Melee/ranged as actually assigned in Forever (Survival is melee)."""
        if role != "dps":
            return None
        spec = self.spec_for_role(role)
        if self.cls in ("warrior", "paladin", "rogue"):
            return "melee"
        if self.cls in ("mage", "warlock", "priest"):
            return "ranged"
        if self.cls == "hunter":
            if spec == "survival":
                return "melee"
            if spec in ("beast mastery", "beastmastery", "marksmanship"):
                return "ranged"
        elif self.cls == "druid":
            if spec in ("feral", "guardian"):
                return "melee"
            if spec == "balance":
                return "ranged"
        elif self.cls == "shaman":
            if spec == "enhancement":
                return "melee"
            if spec == "elemental":
                return "ranged"
        return None  # Do not invent a DPS style for an unknown class/spec.

    def label(self):
        return f"{self.char} ({self.cls.title()}/{self.spec.title()})"


def players_from_rows(
    rows,
    nights,
    raids,
    allow_cross_role=False,
    saved_offspecs=None,
    low_priority_ids=(),
    raid_lead_ids=(),
    parse_records=None,
    rotation_credits=None,
):
    players, seen = [], set()
    low_priority_ids = set(low_priority_ids or ())
    raid_lead_ids = set(raid_lead_ids or ())
    for i, row in enumerate(rows):
        row = {k.strip().lower(): (v or "") for k, v in row.items() if k}
        p = Player(
            i,
            row,
            nights,
            raids,
            allow_cross_role=allow_cross_role,
            confirmed_offspecs=(saved_offspecs or {}).get(row["player"].strip().casefold(), {}),
            low_priority=row["player"].strip().casefold() in low_priority_ids,
            raid_lead=row["player"].strip().casefold() in raid_lead_ids,
            parse_records=(parse_records or {}).get(row["player"].strip().casefold(), []),
            rotation_credits=(rotation_credits or {}).get(row["player"].strip().casefold(), {}),
        )
        if p.name.lower() in seen:
            raise ValueError(f"Duplicate player row: {p.name} (use one row per player)")
        seen.add(p.name.lower())
        players.append(p)
    return players


def provides(player, buff, role=None):
    role = player.role if role is None else role
    assigned_spec = player.spec_for_role(role)
    for prov in buff["providers"]:
        if prov["class"] != player.cls:
            continue
        if prov.get("role") and prov["role"] != role:
            continue
        spec = prov.get("spec")
        if spec:
            specs = [spec] if isinstance(spec, str) else spec
            if assigned_spec not in specs:
                continue
        return True
    return False


def group_value(player, gb, role=None):
    """Assigned role/spec benefit (first matching rule wins)."""
    role = player.role if role is None else role
    assigned_spec = player.spec_for_role(role)
    for rule in gb.get("benefits", []):
        if rule.get("class") and rule["class"] != player.cls:
            continue
        spec = rule.get("spec")
        if spec:
            specs = [spec] if isinstance(spec, str) else spec
            if assigned_spec not in specs:
                continue
        if rule.get("role") and rule["role"] != role:
            continue
        if rule.get("dps_style") and rule["dps_style"] != player.dps_style(role):
            continue
        return rule.get("value", 1)
    return 0


def party_effects(members, buffs, weight):
    """Maximize the existing party-buff terms over fixed members.

    Independent exclusive slots use an exact small matching DP; a provider
    can sustain only one effect in each slot. Nonexclusive effects stack
    only once each, as in the scheduling model.
    """
    # Stable provider tie-breaks across solver and GUI member ordering.
    members = sorted(members, key=lambda entry: (entry[0].name, entry[1]))
    active, total, buckets = [], 0, defaultdict(list)
    for b in buffs:
        providers = [i for i, (p, r) in enumerate(members) if provides(p, b, r)]
        if not providers:
            continue
        points = weight * b.get("weight", 1) * sum(group_value(p, b, r) for p, r in members)
        if b.get("slot"):
            buckets[b["slot"]].append((b["name"], providers, points))
        else:
            active.append((b["name"], [members[i][0].char for i in providers]))
            total += points
    for effects in buckets.values():
        points, assignments = _exclusive_party_effects(effects)
        total += points
        active.extend((name, [members[i][0].char]) for name, i in assignments)
    return total, active


def _exclusive_party_effects(effects):
    """Choose the highest-scoring distinct provider assignments for one slot."""

    @lru_cache(None)
    def choose(j, used):
        if j == len(effects):
            return 0, ()
        best = choose(j + 1, used)
        name, providers, points = effects[j]
        for i in providers:
            if used & (1 << i):
                continue
            score, tail = choose(j + 1, used | (1 << i))
            if score + points > best[0]:
                best = score + points, ((name, i),) + tail
        return best

    return choose(0, 0)


def party_buff_score_term(model, entries, buffs, capacity, weight, name):
    """Score party utility from membership, not arbitrary incumbent buff choices.

    Current exclusive slots have identical provider sets within each slot;
    their exact reward is the sum of the best min(provider count, effects)
    benefits. Future slots with different eligibility retain explicit matching,
    and fixed-roster evaluation still repairs any unfinished matching.
    """
    if not weight:
        return 0
    terms, buckets = [], defaultdict(list)
    for bi, buff in enumerate(buffs):
        providers = tuple(i for i, (p, role, _) in enumerate(entries) if provides(p, buff, role))
        if not providers:
            continue
        values = [
            weight * buff.get("weight", 1) * group_value(p, buff, role) for p, role, _ in entries
        ]
        upper = capacity * max(values, default=0)
        if not upper:
            continue
        raw = sum(v * entry[2] for v, entry in zip(values, entries) if v)
        if buff.get("slot"):
            buckets[buff["slot"]].append((bi, providers, raw, upper))
            continue
        active = model.NewBoolVar(f"party_covered_{name}_{bi}")
        model.AddMaxEquality(active, [entries[i][2] for i in providers])
        score = model.NewIntVar(0, upper, f"party_score_{name}_{bi}")
        model.Add(score == raw).OnlyEnforceIf(active)
        model.Add(score == 0).OnlyEnforceIf(active.Not())
        terms.append(score)

    for slot, effects in buckets.items():
        if len(effects) <= 5 and all(e[1] == effects[0][1] for e in effects):
            count = model.NewIntVar(0, min(capacity, len(effects)), f"party_slots_{name}_{slot}")
            model.AddMinEquality(count, [len(effects), sum(entries[i][2] for i in effects[0][1])])
            # With k interchangeable providers, any k distinct effects are
            # possible. The best subset is exact even in a feasible incumbent.
            max_count = min(capacity, len(effects))
            upper = sum(e[3] for e in effects)
            best = [0]
            for k in range(1, max_count + 1):
                top = model.NewIntVar(0, upper, f"party_top_{name}_{slot}_{k}")
                model.AddMaxEquality(
                    top,
                    [sum(e[2] for e in subset) for subset in combinations(effects, k)],
                )
                best.append(top)
            score = model.NewIntVar(0, upper, f"party_slot_score_{name}_{slot}")
            model.AddElement(count, best, score)
            terms.append(score)
        else:
            # Heterogeneous eligibility or a large slot: actual matching, not just
            # provider count. Exact post-solve evaluation covers this case.
            by_provider = defaultdict(list)
            for bi, providers, raw, upper in effects:
                choices = []
                for i in providers:
                    chosen = model.NewBoolVar(f"party_provider_{name}_{bi}_{i}")
                    model.Add(chosen <= entries[i][2])
                    choices.append(chosen)
                    by_provider[i].append(chosen)
                active = model.NewBoolVar(f"party_covered_{name}_{bi}")
                model.Add(sum(choices) == active)
                score = model.NewIntVar(0, upper, f"party_score_{name}_{bi}")
                model.Add(score == raw).OnlyEnforceIf(active)
                model.Add(score == 0).OnlyEnforceIf(active.Not())
                terms.append(score)
            for i, choices in by_provider.items():
                model.Add(sum(choices) <= entries[i][2])
    return sum(terms)


RAID_BENEFIT_MAX = 4


def raid_buff_score(members, buff, capacity, base):
    """Score covered raid-wide effects using actual role/spec beneficiaries.

    Normalize by configured raid capacity so a universally useful effect
    keeps its old maximum value at either raid size. Buff definitions without
    beneficiary rules retain the legacy fixed coverage score.
    """
    if sum(provides(p, buff, role) for p, role in members) < buff.get("needs_count", 1):
        return 0
    maximum = base * buff.get("weight", 1)
    if "benefits" not in buff:
        return maximum
    units = sum(group_value(p, buff, role) for p, role in members)
    return maximum * units // (RAID_BENEFIT_MAX * capacity)


def raid_buff_score_term(model, entries, buff, capacity, base, name):
    """CP-SAT term equivalent to raid_buff_score; one reward per effect."""
    maximum = base * buff.get("weight", 1)
    if not maximum:
        return 0
    providers = [v for p, role, v in entries if provides(p, buff, role)]
    need = buff.get("needs_count", 1)
    cov = model.NewBoolVar(f"cov_{name}")
    model.Add(sum(providers) >= need).OnlyEnforceIf(cov)
    model.Add(sum(providers) < need).OnlyEnforceIf(cov.Not())
    if "benefits" not in buff:
        return maximum * cov
    beneficiaries = []
    for p, role, v in entries:
        value = group_value(p, buff, role)
        if not isinstance(value, int) or not 0 <= value <= RAID_BENEFIT_MAX:
            raise ValueError(f"Raid buff benefit must be an integer 0–4: {buff['name']}")
        if value:
            beneficiaries.append(value * v)
    upper = RAID_BENEFIT_MAX * capacity
    covered_units = model.NewIntVar(0, upper, f"buff_units_{name}")
    model.Add(covered_units == sum(beneficiaries)).OnlyEnforceIf(cov)
    model.Add(covered_units == 0).OnlyEnforceIf(cov.Not())
    if maximum % upper == 0:
        return (maximum // upper) * covered_units
    score = model.NewIntVar(0, maximum, f"buff_score_{name}")
    model.AddDivisionEquality(score, maximum * covered_units, upper)
    return score


# --------------------------------------------------------------------------
# Solver
# --------------------------------------------------------------------------
def dps_balance_penalty(model, entries, capacity, name, weight):
    """Penalty for DPS imbalance beyond one, permitting odd counts and flexibility."""
    if not weight:
        return 0
    melee = sum(v for p, role, v in entries if p.dps_style(role) == "melee")
    ranged = sum(v for p, role, v in entries if p.dps_style(role) == "ranged")
    excess = model.NewIntVar(0, capacity, f"dps_imbalance_{name}")
    model.AddMaxEquality(excess, [0, melee - ranged - 1, ranged - melee - 1])
    return -weight * excess


PARTY_GROUPING_WEIGHT = 20


def party_side(player, role):
    """'front' for tanks and melee, 'back' for healers and ranged, None if unknown."""
    if role in ("tank", "healer"):
        return "front" if role == "tank" else "back"
    return {"melee": "front", "ranged": "back"}.get(player.dps_style(role))


def out_of_place(members):
    """How many of a party's members stand on the other side from most of it."""
    sides = Counter(party_side(p, role) for p, role in members)
    return min(sides["front"], sides["back"])


def party_grouping_penalty(model, entries, capacity, name, weight):
    """CP-SAT term for out_of_place()."""
    if not weight:
        return 0
    sides = {
        side: sum(v for p, role, v in entries if party_side(p, role) == side)
        for side in ("front", "back")
    }
    odd = model.NewIntVar(0, capacity // 2, f"out_of_place_{name}")
    model.AddMinEquality(odd, [sides["front"], sides["back"]])
    return -weight * odd


def role_class_diversity_penalty(model, entries, role, max_count, name, weight):
    """Penalize each pair of same-class players assigned to this raid role.

    This convex penalty prefers 2+2 over 3+1 healers when only two classes
    are available. A repeated class is allowed, never a hard constraint.
    """
    if not weight or max_count < 2:
        return 0
    by_class = defaultdict(list)
    for p, assigned_role, var in entries:
        if assigned_role == role and p.cls not in ("", "unknown"):
            by_class[p.cls].append(var)
    penalties = []
    for cls, variables in sorted(by_class.items()):
        upper = min(max_count, len(variables))
        if upper < 2:
            continue
        count = model.NewIntVar(0, upper, f"{role}_class_count_{name}_{cls}")
        model.Add(count == sum(variables))
        pair_counts = [k * (k - 1) // 2 for k in range(upper + 1)]
        pairs = model.NewIntVar(0, pair_counts[-1], f"{role}_class_pairs_{name}_{cls}")
        model.AddElement(count, pair_counts, pairs)
        penalties.append(pairs)
    return -weight * sum(penalties)


def role_class_mix(members, role):
    counts = defaultdict(int)
    for p, assigned_role in members:
        if assigned_role == role:
            counts[p.cls.title() or "Unknown"] += 1
    return ", ".join(f"{count} {cls}" for cls, count in sorted(counts.items())) or "none"


def dps_mix(members):
    counts = {style: 0 for style in ("melee", "ranged", "unknown")}
    for p, role in members:
        if role == "dps":
            counts[p.dps_style(role) or "unknown"] += 1
    return counts


def raid_instances(players, cfg):
    """Expand repeatable raids (10-man, Onyxia splits) into enough rosters for signups.

    Keep original signup keys stable; instance keys are solver-internal.
    """
    instances, by_type = {}, {}
    for r, rc in cfg["raids"].items():
        limit = 1
        several = raid_types.repeats(rc)
        if several:
            count = max(
                (sum((n, r) in p.avail for p in players) for n in cfg["nights"]),
                default=0,
            )
            limit = max(1, -(-count // rc["size"]))
        by_type[r] = []
        for i in range(1, limit + 1):
            key = r if i == 1 else f"{r}__run{i}"
            if key in instances or (i > 1 and key in cfg["raids"]):
                raise ValueError(f"Duplicate raid instance key: {key}")
            instances[key] = dict(
                rc,
                raid_type=r,
                run=i,
                name=rc["name"] + (f" - Raid {i}" if several else ""),
                short_name=raid_types.base_name(rc) + (f" #{i}" if several else ""),
            )
            by_type[r].append(key)
    return instances, by_type


def both_raids_bonus(model, assignments_by_type, weight, name):
    """One bonus for completing all configured raid types, never per raid.

    Assignment lists contain mutually exclusive variables for each weekly
    raid type (the lockout constraints enforce at most one). A player missing
    any type's availability cannot earn the bonus.
    """
    if not weight or len(assignments_by_type) < 2 or not all(assignments_by_type.values()):
        return 0
    got = []
    for raid_type, vs in assignments_by_type.items():
        g = model.NewBoolVar(f"got_{name}_{raid_type}")
        model.Add(g == sum(vs))
        got.append(g)
    both = model.NewBoolVar(f"both_{name}")
    model.AddMinEquality(both, got)
    return weight * both


class ImprovementTracker:
    """Track cumulative improvement since the last meaningful gain."""

    def __init__(self, minimum_points, patience_seconds, minimum_runtime):
        if minimum_points <= 0 or patience_seconds <= 0 or minimum_runtime < 0:
            raise ValueError(
                "Early-stop settings require positive points/patience and nonnegative runtime"
            )
        self.minimum_points = minimum_points
        self.patience_seconds = patience_seconds
        self.minimum_runtime = minimum_runtime
        self.anchor_score = None
        self.anchor_time = None
        self.best_score = None

    def observe(self, score, elapsed):
        if self.best_score is not None and score < self.best_score:
            return
        self.best_score = score
        if self.anchor_score is None or score >= self.anchor_score + self.minimum_points:
            self.anchor_score, self.anchor_time = score, elapsed

    def stalled(self, elapsed):
        return (
            self.anchor_time is not None
            and elapsed >= self.minimum_runtime
            and elapsed - self.anchor_time >= self.patience_seconds
        )


class ProgressCallback(cp_model.CpSolverSolutionCallback):
    def __init__(self, tracker, start, lock):
        super().__init__()
        self.tracker, self.start, self.lock = tracker, start, lock

    def on_solution_callback(self):
        score = self.objective_value
        with self.lock:
            self.tracker.observe(score, time.monotonic() - self.start)


def solve_with_progress(solver, model, settings):
    """Stop asynchronous search on a plateau, including periods with no callbacks."""
    early = settings.get("early_stop", {})
    start = time.monotonic()
    if not early.get("enabled", False):
        return solver.Solve(model), False
    tracker = ImprovementTracker(
        early.get("minimum_improvement_points", 40),
        early.get("patience_seconds", 60),
        early.get("minimum_runtime_seconds", 60),
    )
    done = threading.Event()
    lock = threading.Lock()
    stopped = threading.Event()
    cb = ProgressCallback(tracker, start, lock)

    def watch():
        # Callback-only checking misses long periods without new incumbents.
        while not done.wait(0.25):
            with lock:
                stalled = tracker.stalled(time.monotonic() - start)
            if stalled and not done.is_set():
                stopped.set()
                solver.stop_search()
                return

    watcher = threading.Thread(target=watch, name="raid-solver-progress", daemon=True)
    watcher.start()
    try:
        status = solver.Solve(model, cb)
    finally:
        done.set()
        watcher.join()
    return status, stopped.is_set()


def solve_once(
    players,
    cfg,
    buffs,
    gbuffs,
    use_groups=True,
    hint=None,
    relationship_pairs=None,
    baseline=None,
    parse_baseline=None,
):
    nights, W = list(cfg["nights"]), cfg["weights"]
    rotation_w = rotation_weights(cfg)
    raids, by_type = raid_instances(players, cfg)
    m = cp_model.CpModel()
    x = {}  # (pidx, night, raid, role) -> BoolVar
    by_slot = defaultdict(list)  # (night, raid) -> [(player, role, var)]
    by_player = defaultdict(list)
    profiles = {}
    for p in players:
        for n, raid_type in sorted(p.avail):
            if raid_type not in by_type:
                continue  # solved separately; see solve()
            signed = p.for_event(n, raid_type)
            for r in by_type[raid_type]:
                profiles[(p.idx, n, r)] = signed
                for role in signed.allowed_roles():
                    v = m.NewBoolVar(f"x_{p.idx}_{n}_{r}_{role}")
                    x[(p.idx, n, r, role)] = v
                    by_slot[(n, r)].append((signed, role, v))
                    by_player[p.idx].append((n, r, role, v))

    obj = []
    signup_terms = []
    parse_mode = parse.settings(cfg)
    parse_terms = []
    normal_placed = []
    core = raid_types.core_types(by_type)
    # one core raid per player per night; Onyxia only excludes a raid starting with it
    for p in players:
        for group in raid_types.exclusive_slots(cfg, by_type):
            vs = [v for n, r, role, v in by_player[p.idx] if (n, raids[r]["raid_type"]) in group]
            if vs:
                m.Add(sum(vs) <= 1)

    # weekly raid lockout: one assignment per raid type, across all nights and roles
    for p in players:
        for r in by_type:
            vs = [v for (n, rr, role, v) in by_player[p.idx] if raids[rr]["raid_type"] == r]
            if vs:
                m.Add(sum(vs) <= 1)

    # Count eligible players who are not booked into a different raid
    # on this night, or the same raid TYPE on a different night.
    # Assignments to another instance on the same night are part of
    # this pool, not external conflicts.
    free_signups = {}
    free_role_pool = {}
    role_checks = defaultdict(dict)
    for n in nights:
        for r in by_type:
            free = []
            role_pool = []
            for p in players:
                if (n, r) not in p.avail:
                    continue
                conflicts = [
                    v
                    for nn, rr, _, v in by_player[p.idx]
                    if (nn, raids[rr]["raid_type"]) != (n, r)
                    and raid_types.excludes(cfg, n, r, nn, raids[rr]["raid_type"])
                ]
                available = m.NewBoolVar(f"free_{p.idx}_{n}_{r}")
                if conflicts:
                    m.Add(sum(conflicts) == 0).OnlyEnforceIf(available)
                    m.Add(sum(conflicts) >= 1).OnlyEnforceIf(available.Not())
                else:
                    m.Add(available == 1)
                free.append(available)
                role_pool.append(
                    (viability.role_mask(p.for_event(n, r).allowed_roles()), available)
                )
            free_signups[(n, r)] = free
            free_role_pool[(n, r)] = role_pool

    raid_active, totals = {}, {}
    raid_buff_terms = defaultdict(list)
    for n in nights:
        for r, rc in raids.items():
            entries = by_slot[(n, r)]
            total = sum(v for _, _, v in entries)
            totals[(n, r)] = total
            active = m.NewBoolVar(f"active_{n}_{r}")
            raid_active[(n, r)] = active
            # A raid runs full (Onyxia: with at least its minimum) or not at all.
            m.Add(total <= rc["size"] * active)
            m.Add(total >= viability.minimum_size(rc) * active)

            raid_type, run = rc["raid_type"], rc["run"]
            if run > 1:
                previous = by_type[raid_type][run - 2]
                # An additional roster may open only after all previous ones.
                m.AddImplication(active, raid_active[(n, previous)])
            # Require activation only if a distinct-player role matching
            # can fill previous rosters and the next viable roster.
            viability.enforce_if_viable(
                m,
                free_role_pool[(n, raid_type)],
                rc,
                run,
                active,
                f"viable_{n}_{raid_type}",
                role_checks[(n, raid_type)],
            )

            obj.append(W["fill_slot"] * total)
            if parse.target_slot(parse_mode, n, r):
                parse_terms.extend(parse.points(p, role, parse_mode) * v for p, role, v in entries)
            obj.append(
                dps_balance_penalty(
                    m, entries, rc["size"], f"{n}_{r}", W.get("raid_dps_balance", 40)
                )
            )
            leads = [v for p, _, v in entries if p.raid_lead]
            if leads:
                # A reward for the first raid lead, not a penalty for having none: a raid
                # without one must stay as worthwhile to run as before.
                has_lead = m.NewBoolVar(f"lead_{n}_{r}")
                m.Add(has_lead <= sum(leads))
                obj.append(W.get("raid_lead", RAID_LEAD_WEIGHT) * has_lead)
            cnt = {
                role: sum(v for _, rl, v in entries if rl == role)
                for role in ("tank", "healer", "dps")
            }
            m.Add(cnt["tank"] <= rc["max_tanks"])
            m.Add(cnt["healer"] <= rc["max_healers"])
            obj.append(
                role_class_diversity_penalty(
                    m,
                    entries,
                    "tank",
                    rc["max_tanks"],
                    f"{n}_{r}",
                    W.get("tank_class_diversity", 80),
                )
            )
            obj.append(
                role_class_diversity_penalty(
                    m,
                    entries,
                    "healer",
                    rc["max_healers"],
                    f"{n}_{r}",
                    W.get("healer_class_diversity", 40),
                )
            )
            for role, key in (
                ("tank", "min_tanks"),
                ("healer", "min_healers"),
                ("dps", "min_dps"),
            ):
                m.Add(cnt[role] >= rc[key] * active)
            viability.enforce_minimum_role_changes(m, entries, rc, cnt, f"{n}_{r}")
            # buff / debuff coverage
            for bi, b in enumerate(buffs):
                term = raid_buff_score_term(
                    m, entries, b, rc["size"], W["buff_base"], f"{n}_{r}_{bi}"
                )
                obj.append(term)
                raid_buff_terms[(n, r)].append(term)

    for p in players:
        if not by_player[p.idx]:
            continue
        # "Got a raid" and "got both raids" are about the core raids only.
        in_core, firm = [], []
        for n, r, _, v in by_player[p.idx]:
            t = raids[r]["raid_type"]
            if not raid_types.is_separate(t):
                in_core.append(v)
                if p.earns_first_raid(n, t):
                    firm.append(v)
        if firm:
            first = m.NewBoolVar(f"first_raid_{p.idx}")
            m.AddMaxEquality(first, firm)
            obj.append(p.participation_bonus(W) * first)
        if in_core:
            pl = m.NewBoolVar(f"placed_{p.idx}")
            m.AddMaxEquality(pl, in_core)
            if not p.low_priority:
                normal_placed.append(pl)
        assignments_by_type = {
            r: [v for (n, rr, role, v) in by_player[p.idx] if raids[rr]["raid_type"] == r]
            for r in by_type
        }
        core_assignments = {t: vs for t, vs in assignments_by_type.items() if t in core}
        obj.append(
            both_raids_bonus(m, core_assignments, p.both_participation_bonus(cfg), str(p.idx))
        )
        for t, vs in assignments_by_type.items():
            key = f"bench_rotation_{t}"
            bonus = rotation_w.get(key, 0) * p.effective_rotation_credits.get(t, 0)
            if bonus and vs:
                obj.append(bonus * sum(vs))
        combined = rotation_w["bench_rotation_both"]
        obj.append(
            both_raids_bonus(
                m,
                core_assignments,
                combined * p.effective_rotation_credits.get("both", 0),
                f"rotation_{p.idx}",
            )
        )
        # Reward event-specific signup priority without changing eligibility.
        for n, r, role, v in by_player[p.idx]:
            bonus = p.signup_bonus(n, raids[r]["raid_type"], W)
            if bonus:
                signup_terms.append(bonus * v)
                obj.append(bonus * v)
            # Every deviation from the event-specific signed role is a flex.
            if role != profiles[(p.idx, n, r)].role:
                obj.append(-W["flex_penalty"] * v)

    # ---- subgroup planning (groups of five inside each raid) ----
    grp_vars, party_buff_terms = {}, []
    if use_groups:
        gsize = cfg.get("group_size", 5)
        for n in nights:
            for r, rc in raids.items():
                entries = by_slot[(n, r)]
                G = -(-rc["size"] // gsize)
                # Party membership is indexed by assigned role, so a
                # flexed player supplies and receives buffs as their DPS spec.
                grp = {g: {} for g in range(G)}
                for p, role, assignment in entries:
                    key = (p.idx, role)
                    gv = []
                    for g in range(G):
                        var = m.NewBoolVar(f"g_{p.idx}_{role}_{n}_{r}_{g}")
                        grp[g][key] = var
                        gv.append(var)
                    m.Add(sum(gv) == assignment)
                for g in range(G):
                    m.Add(sum(grp[g].values()) <= gsize)
                for g in range(G - 1):
                    m.Add(sum(grp[g].values()) >= sum(grp[g + 1].values()))
                grp_vars[(n, r)] = grp
                for g in range(G):
                    # Tanks and melee together, healers and ranged together.
                    # Strong party buffs can still win out.
                    party_entries = [
                        (profiles[(pidx, n, r)], role, v) for (pidx, role), v in grp[g].items()
                    ]
                    obj.append(
                        party_grouping_penalty(
                            m,
                            party_entries,
                            gsize,
                            f"{n}_{r}_party{g}",
                            W.get("party_grouping", PARTY_GROUPING_WEIGHT),
                        )
                    )
                    term = party_buff_score_term(
                        m,
                        party_entries,
                        gbuffs,
                        gsize,
                        W["group_buff_base"],
                        f"{n}_{r}_{g}",
                    )
                    obj.append(term)
                    party_buff_terms.append(term)

    if parse_mode:
        obj.extend(parse_terms)
        target = (parse_mode["night"], parse_mode["raid_type"])
        m.Add(raid_active[target] == 1)
        if parse_baseline is not None:
            # Preserve the normal raid pass's achieved raid counts and seats
            # per type (not necessarily their original night), and ordinary
            # unique participation. Do not create an incentive to bench people
            # solely to concentrate parses.
            for t in by_type:
                keys = [key for key in totals if raids[key[1]]["raid_type"] == t]
                m.Add(
                    sum(raid_active[key] for key in keys)
                    >= sum(key in parse_baseline["active_raids"] for key in keys)
                )
                m.Add(
                    sum(totals[key] for key in keys)
                    >= sum(len(parse_baseline["slots"].get(key, [])) for key in keys)
                )
            old_normal = {
                p.idx
                for (_, r), members in parse_baseline["slots"].items()
                if not raid_types.is_separate(raids[r]["raid_type"])
                for p, _ in members
                if not p.low_priority
            }
            m.Add(sum(normal_placed) >= len(old_normal))
            old_signup = sum(
                p.signup_bonus(n, raids[r]["raid_type"], W)
                for (n, r), members in parse_baseline["slots"].items()
                for p, _ in members
            )
            m.Add(sum(signup_terms) >= old_signup)
        if baseline is not None:
            # Social preferences cannot undo the performance concentration.
            old_parse = parse.summarize(baseline["slots"].get(target, []), parse_mode)
            m.Add(sum(parse_terms) >= old_parse["points"])
    primary = sum(obj)
    if baseline is not None:
        budget = cfg.get("relationships", {}).get("max_score_loss", 40)
        floor = round(baseline["solver_stats"]["score"]) - budget
        upper = max(floor, math.ceil(baseline["solver_stats"]["bound"]))
        primary_var = m.NewIntVar(floor, upper, "protected_primary_score")
        m.Add(primary_var == primary)
        for slot, total in totals.items():
            members = baseline["slots"].get(slot, [])
            m.Add(total == len(members))
            m.Add(raid_active[slot] == int(slot in baseline["active_raids"]))
            if members:
                old_buff = sum(
                    raid_buff_score(members, b, raids[slot[1]]["size"], W["buff_base"])
                    for b in buffs
                )
                m.Add(sum(raid_buff_terms[slot]) >= old_buff - budget)
        protect_important_buffs(m, by_slot, baseline["slots"], buffs)
        old_signup_priority = sum(
            p.signup_bonus(n, raids[r]["raid_type"], W)
            for (n, r), members in baseline["slots"].items()
            for p, _ in members
        )
        if signup_terms:
            m.Add(sum(signup_terms) >= old_signup_priority)
        old_counts = Counter(p.idx for members in baseline["slots"].values() for p, _ in members)
        for idx, count in old_counts.items():
            m.Add(sum(v for *_, v in by_player[idx]) >= count)
        ids = {p.name.casefold(): p.idx for p in players}
        rel = []
        for i, pair in enumerate(relationship_pairs or []):
            a, b = ids.get(pair["a"]), ids.get(pair["b"])
            if a is None or b is None:
                continue
            for slot, entries in by_slot.items():
                av = [v for p, _, v in entries if p.idx == a]
                bv = [v for p, _, v in entries if p.idx == b]
                if not av or not bv:
                    continue
                together = m.NewBoolVar(f"relationship_{i}_{slot[0]}_{slot[1]}")
                m.Add(together <= sum(av))
                m.Add(together <= sum(bv))
                m.Add(together >= sum(av) + sum(bv) - 1)
                rel.append(together if pair["kind"] == "friend" else -together)
        # One relationship point outranks any allowed primary-score difference.
        m.Maximize(sum(rel) * (upper - floor + 1) + primary_var)
        for slot, groups in grp_vars.items():
            for g, variables in groups.items():
                old = {(p.idx, r) for p, r in baseline["groups"].get(slot, {}).get(g, [])}
                for key, var in variables.items():
                    m.AddHint(var, int(key in old))
    else:
        m.Maximize(primary)
    if hint:
        for key, v in x.items():
            m.AddHint(v, hint.get(key, 0))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = cfg["solver"]["time_limit_seconds"]
    solver.parameters.relative_gap_limit = cfg["solver"].get("relative_gap", 0.0)
    solver.parameters.absolute_gap_limit = cfg["solver"].get("absolute_gap_points", 0.0001)
    solver.parameters.random_seed = cfg["solver"]["seed"]
    solver.parameters.num_workers = solver_worker_count(cfg["solver"])
    if baseline is not None:
        solver.parameters.max_time_in_seconds = cfg.get("relationships", {}).get(
            "time_limit_seconds", 30
        )
        solver.parameters.relative_gap_limit = 0
        solver.parameters.absolute_gap_limit = 0
        status, stalled = solver.Solve(m), False
    else:
        status, stalled = solve_with_progress(solver, m, cfg["solver"])
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if baseline is not None:
            return None
        if parse_mode:
            raise ValueError(
                "No viable Parse Night schedule found within the search limit while preserving normal raid counts and seats. Try another target/night, more time, or turn Parse Night off."
            )
        raise ValueError("No solution found.")

    objective, bound = solver.ObjectiveValue(), solver.BestObjectiveBound()
    # CP-SAT may report OPTIMAL when a configured gap is met, without proving
    # exact integer optimality. Keep the two cases distinct in the report.
    optimal = bound - objective < 1 - 1e-6
    if optimal:
        reason = "optimality proven"
    elif status == cp_model.OPTIMAL:
        reason = "configured optimality gap reached"
    elif stalled:
        reason = "no meaningful improvement within patience window"
    else:
        reason = "time limit or search stopped"
    if baseline is not None:
        reason = (
            "relationship search proven optimal" if optimal else "relationship search time limit"
        )
        objective = solver.Value(primary_var)
        bound = baseline["solver_stats"]["bound"]
        optimal = bound - objective < 1 - 1e-6
    result = {
        "optimal": optimal,
        "slots": defaultdict(list),
        "short": {},  # scheduled raids always meet their role minimums; editor drafts may not
        "solver_stats": {
            "pass": "Relationships"
            if baseline is not None
            else ("Parties" if use_groups else "Raids"),
            "seconds": solver.WallTime(),
            "workers": solver.parameters.num_workers,
            "score": objective,
            "bound": bound,
            "reason": reason,
        },
    }
    result["raid_instances"] = raids
    result["active_raids"] = {k for k, active in raid_active.items() if solver.Value(active)}
    # Potential additional groups that never opened are not cancelled events.
    result["cancelled"] = {
        (n, r): sum(solver.Value(v) for v in free_signups[(n, raids[r]["raid_type"])])
        for (n, r), active in raid_active.items()
        if raids[r]["run"] == 1 and not solver.Value(active)
    }
    result["xvals"] = {k: solver.Value(v) for k, v in x.items()}
    for (pidx, n, r, role), v in x.items():
        if solver.Value(v):
            result["slots"][(n, r)].append((profiles[(pidx, n, r)], role))
    # subgroup membership and active group buffs
    result["groups"] = {}
    result["group_buffs"] = {}
    for (n, r), grp in grp_vars.items():
        result["groups"][(n, r)] = {g: [] for g in grp}
        for g, members in grp.items():
            for (pidx, role), var in members.items():
                if solver.Value(var):
                    result["groups"][(n, r)][g].append((profiles[(pidx, n, r)], role))
    if parse_mode:
        result["parse_summary"] = parse.summarize(
            result["slots"].get((parse_mode["night"], parse_mode["raid_type"]), []),
            parse_mode,
        )
    if use_groups:
        model_party_points = solver.Value(sum(party_buff_terms))
        finalize_party_buffs(result, gbuffs, W["group_buff_base"], model_party_points)
    return result


def finalize_party_buffs(result, gbuffs, weight, model_party_points):
    """Recalculate exact recommendations and score without changing membership.

    Retain the solver's bound: improved buff choices are feasible in its
    original model. Store raw score separately for transparent diagnostics.
    """
    exact_points = 0
    for (n, raid), groups in result["groups"].items():
        for group, members in groups.items():
            points, active = party_effects(members, gbuffs, weight)
            exact_points += points
            result["group_buffs"][(n, raid, group)] = active
    stats = result["solver_stats"]
    delta = exact_points - model_party_points
    stats.update(
        raw_score=stats["score"],
        raw_party_buff_points=model_party_points,
        party_buff_points=exact_points,
        party_buff_correction=delta,
    )
    stats["score"] += delta
    result["optimal"] = stats["bound"] - stats["score"] < 1 - 1e-6
    if result["optimal"] and stats["pass"] == "Parties":
        stats["reason"] = "optimality proven"


IMPORTANT_BUFF_WEIGHT = 2


def has_buff(members, buff):
    return sum(provides(p, buff, role) for p, role in members) >= buff.get("needs_count", 1)


def protect_important_buffs(model, by_slot, old_slots, buffs):
    """A raid keeps its important buffs, unless a different raid gains one it lacked.

    Each buff lost needs its own gain. Buffs of weight 1 are not important, but gaining
    one does count.
    """
    lost, gained = {}, {}
    for slot, members in old_slots.items():
        if not members:
            continue
        lost[slot], gained[slot] = [], []
        for i, buff in enumerate(buffs):
            had = has_buff(members, buff)
            if had and buff.get("weight", 1) < IMPORTANT_BUFF_WEIGHT:
                continue
            covered = model.NewBoolVar(f"keeps_{slot[0]}_{slot[1]}_{i}")
            providers = [v for p, role, v in by_slot[slot] if provides(p, buff, role)]
            model.Add(sum(providers) >= buff.get("needs_count", 1)).OnlyEnforceIf(covered)
            if had:
                lost[slot].append(1 - covered)
            else:
                gained[slot].append(covered)
    all_gained = [v for terms in gained.values() for v in terms]
    model.Add(sum(v for terms in lost.values() for v in terms) <= sum(all_gained))
    for slot, terms in lost.items():
        model.Add(sum(terms) <= sum(all_gained) - sum(gained[slot]))


def relationship_summary(players, slots, pairs):
    names = {p.name.casefold(): p.char for p in players}
    memberships = [{p.name.casefold() for p, _ in members} for members in slots.values()]
    details = []
    for pair in pairs:
        a, b = pair["a"], pair["b"]
        shared = sum(a in raid and b in raid for raid in memberships)
        details.append(
            dict(
                **pair,
                names=[names.get(a, a), names.get(b, b)],
                shared=shared,
                both_placed=any(a in r for r in memberships) and any(b in r for r in memberships),
            )
        )
    return dict(
        score=sum(d["shared"] * (1 if d["kind"] == "friend" else -1) for d in details),
        details=details,
    )


def optimize_relationships(players, cfg, buffs, gbuffs, baseline, pairs):
    if not pairs or not cfg.get("relationships", {}).get("enabled", True):
        return baseline
    budget = cfg.get("relationships", {}).get("max_score_loss", 40)
    if not isinstance(budget, int) or not 0 <= budget <= 1000000:
        raise ValueError("Relationship score allowance must be an integer from 0 to 1,000,000.")
    initial = relationship_summary(players, baseline["slots"], pairs)
    start = time.monotonic()
    candidate = solve_once(
        players,
        cfg,
        buffs,
        gbuffs,
        hint=baseline["xvals"],
        relationship_pairs=pairs,
        baseline=baseline,
    )
    base_score = baseline["solver_stats"]["score"]
    result = baseline
    if candidate is not None:
        proposed = relationship_summary(players, candidate["slots"], pairs)
        if (proposed["score"], candidate["solver_stats"]["score"]) > (
            initial["score"],
            base_score,
        ):
            result = candidate
    final = relationship_summary(players, result["slots"], pairs)
    passes = list(baseline.get("solver_passes", [baseline["solver_stats"]]))
    if candidate is not None:
        passes.append(candidate["solver_stats"])
    else:
        passes.append(
            dict(
                pass_="Relationships",
                seconds=time.monotonic() - start,
                score=base_score,
                bound=baseline["solver_stats"]["bound"],
                reason="no feasible preference result; retained baseline",
                workers=solver_worker_count(cfg["solver"]),
            )
        )
    if candidate is None:
        passes[-1]["pass"] = passes[-1].pop("pass_")
    result["solver_passes"] = passes
    result["relationship_summary"] = final
    result["relationship_optimization"] = dict(
        before=initial["score"],
        after=final["score"],
        budget=budget,
        base_score=base_score,
        final_score=result["solver_stats"]["score"],
        changed=result is not baseline,
    )
    return result


def solve(players, cfg, buffs, gbuffs, pairs=(), *, on_progress=None):
    """Solve raids that affect each other together, and independent ones on their own.

    Onyxia only shares a model with the core raids when it starts at the same time as
    one of them. Otherwise the two cannot influence each other, and smaller searches
    give better rosters in the same time.
    """
    groups = [
        types
        for types in raid_types.solve_together(cfg)
        # Onyxia is only solved in weeks it has signups; the core raids always are.
        if raid_types.core_types(types) or any(t in types for p in players for _, t in p.avail)
    ]
    mode = parse.settings(cfg)
    if mode and mode["night"] == raid_types.ANY_NIGHT:
        raise ValueError("The Parse Night raid is not among this week's events.")
    parts = []
    for types in groups or [list(cfg["raids"])]:
        part = dict(cfg, raids={t: rc for t, rc in cfg["raids"].items() if t in types})
        if mode and mode["raid_type"] not in types:
            part["parse_night"] = {"enabled": False}
        label = " and ".join(raid_types.base_name(rc) for rc in part["raids"].values())
        progress = on_progress
        if on_progress is not None and len(groups) > 1:
            progress = partial(labelled_progress, on_progress, label)
        result = solve_group(players, part, buffs, gbuffs, pairs, on_progress=progress)
        if len(groups) > 1:
            for stats in result["solver_passes"]:
                stats["pass"] = f"{label}: {stats['pass']}"
        parts.append(result)
    if mode and not any("parse_summary" in part for part in parts):
        raise ValueError("Nobody signed up for the Parse Night raid. Choose another target.")
    return parts[0] if len(parts) == 1 else merge_results(parts, players, pairs)


def labelled_progress(on_progress, label, *args, message="", **kwargs):
    on_progress(*args, message=f"{label}: {message}", **kwargs)


def merge_results(parts, players, pairs):
    """One schedule from raids that were solved independently."""
    merged = dict(parts[0])
    for key in ("raid_instances", "slots", "short", "cancelled", "xvals", "groups", "group_buffs"):
        merged[key] = defaultdict(list) if key == "slots" else {}
        for part in parts:
            merged[key].update(part[key])
    merged["active_raids"] = set().union(*(part["active_raids"] for part in parts))
    merged["optimal"] = all(part["optimal"] for part in parts)
    merged["solver_passes"] = [stats for part in parts for stats in part["solver_passes"]]
    totals = [part["solver_stats"] for part in parts]
    merged["solver_stats"] = dict(
        totals[0],
        **{k: sum(s[k] for s in totals) for k in ("seconds", "score", "bound")},
    )
    for part in parts:
        if "parse_summary" in part:
            merged["parse_summary"] = part["parse_summary"]
    if any("relationship_summary" in part for part in parts):
        merged["relationship_summary"] = relationship_summary(players, merged["slots"], pairs)
        changes = [
            p["relationship_optimization"] for p in parts if "relationship_optimization" in p
        ]
        merged["relationship_optimization"] = dict(
            {
                k: sum(c[k] for c in changes)
                for k in ("before", "after", "budget", "base_score", "final_score")
            },
            changed=any(c["changed"] for c in changes),
        )
    return merged


def solve_group(players, cfg, buffs, gbuffs, pairs=(), *, on_progress=None):
    """Shared raid, party, and optional relationship passes for CLI and GUI.

    on_progress, if provided, receives keyword arguments stage and message.
    The callback reports each stage without coupling the solver to Tkinter.
    """
    if on_progress is not None:
        on_progress(stage=1, message="Optimizing raid assignments…")
    mode = parse.settings(cfg)
    if mode:
        n, t = mode["night"], mode["raid_type"]
        eligible = [p.for_event(n, t) for p in players if (n, t) in p.avail]
        if not any(
            parse.actual_percentile(p, p.role, t, mode["metric"]) is not None for p in eligible
        ):
            raise ValueError(
                "No matching saved parses for the selected raid/night. Refresh Warcraft Logs data or turn Parse Night off."
            )
    normal_cfg = dict(cfg, parse_night={"enabled": False}) if mode else cfg
    first = solve_once(players, normal_cfg, buffs, gbuffs, use_groups=False)
    if on_progress is not None:
        on_progress(
            stage=2,
            message=f"Raid assignments complete ({first['solver_stats']['seconds']:.1f}s). "
            + ("Optimizing Parse Night and parties…" if mode else "Optimizing parties…"),
        )
    second = solve_once(
        players,
        cfg,
        buffs,
        gbuffs,
        use_groups=True,
        hint=first["xvals"],
        **({"parse_baseline": first} if mode else {}),
    )
    second["solver_passes"] = [first["solver_stats"], second["solver_stats"]]
    if pairs and cfg.get("relationships", {}).get("enabled", True):
        if on_progress is not None:
            on_progress(stage=3, message="Balancing player relationship preferences…")
        return optimize_relationships(players, cfg, buffs, gbuffs, second, pairs)
    return second


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------
STATUS_TEXT = {
    "available": "signed up",
    "absent_marked": "ABSENT (marked)",
    "absent_inferred": "assumed out (no signup)",
    "none": "-",
}


def core_signups(p):
    """(night, raid type) signups that count towards getting a raid; not Onyxia."""
    return {(n, t) for n, t in p.avail if not raid_types.is_separate(t)}


def benched_types(p, night, seats, cfg):
    """Raids signed up for this night that the player's (night, raid type) seats still allow."""
    return [
        t
        for t in cfg["raids"]
        if (night, t) in p.avail and not any(raid_types.clash(cfg, night, t, *s) for s in seats)
    ]


def incomplete_rosters(players, result, cfg):
    """One uncommitted recruitment draft per event, from currently free signups."""
    assigned = defaultdict(list)
    for (n, r), members in result["slots"].items():
        for p, _ in members:
            assigned[p.idx].append((n, result["raid_instances"][r]["raid_type"]))
    drafts = {}
    for n in cfg["nights"]:
        for rid, rc in result["raid_instances"].items():
            if (n, rid) in result["active_raids"]:
                continue
            t = rc["raid_type"]
            run = rc["run"]
            if run > 1:
                previous = t if run == 2 else f"{t}__run{run - 1}"
                if len(result["slots"].get((n, previous), [])) < viability.minimum_size(rc):
                    continue
            pool = [
                p.for_event(n, t)
                for p in players
                if (n, t) in p.avail
                and not any(raid_types.excludes(cfg, n, t, nn, tt) for nn, tt in assigned[p.idx])
            ]
            if not pool:
                continue
            members = viability.draft_members(
                pool,
                rc,
                prefer=lambda p, n=n, t=t: p.signup_bonus(n, t, cfg["weights"]),
            )
            if not members:
                continue
            counts = Counter(role for _, role in members)
            shortages = {
                r: max(0, v - counts[r]) for r, v in zip(viability.ROLES, viability.minimums(rc))
            }
            vacancies = [r for r in viability.ROLES for _ in range(shortages[r])]
            vacancies += ["flex"] * (rc["size"] - len(members) - len(vacancies))
            drafts[n, rid] = dict(
                members=members,
                free=len(pool),
                shortages=shortages,
                vacancies=vacancies,
                seats_needed=max(
                    sum(shortages.values()), viability.minimum_size(rc) - len(members)
                ),
            )
    return drafts


def report(players, result, cfg, buffs, gbuffs):
    nights, raids = cfg["nights"], result["raid_instances"]
    assigned = defaultdict(dict)  # pidx -> (night, raid type) -> (raid, role, actual profile)
    for (n, r), lst in result["slots"].items():
        for p, role in lst:
            assigned[p.idx][n, raids[r]["raid_type"]] = (r, role, p)

    print("=" * 70)
    print("RAID GROUPS" + ("" if result["optimal"] else "  (best found; not proven optimal)"))
    print("=" * 70)
    for stats in result.get(
        "solver_passes", [result["solver_stats"]] if "solver_stats" in result else []
    ):
        workers = f"; {stats['workers']} solver worker(s)" if "workers" in stats else ""
        print(
            f"  {stats['pass']} solve: {stats['seconds']:.1f}s — {stats['reason']}; "
            f"score {stats['score']:.0f}, upper bound {stats['bound']:.2f}{workers}"
        )
        if "party_buff_points" in stats:
            print(
                f"    Exact party buffs: {stats['party_buff_points']} pts"
                f" (fixed-roster correction {stats['party_buff_correction']:+d})"
            )
    mode = parse.settings(cfg)
    if mode:
        target = (mode["night"], mode["raid_type"])
        summary = parse.summarize(result["slots"].get(target, []), mode)
        print(f"\nPARSE NIGHT — {nights[mode['night']]} / {raids[mode['raid_type']]['name']}")
        print("  " + parse.describe(summary))
        print(
            f"  Missing or unmatched assigned specs count as a low {parse.UNKNOWN:.0f}; only this roster earns parse points."
        )
        print("  Parse values are saved WCL averages, not a guarantee of performance.")
    preferences = result.get("relationship_summary")
    if preferences:
        print("\nPLAYER RELATIONSHIPS")
        meta = result.get("relationship_optimization")
        if meta:
            print(
                f"  Relationship score: {meta['before']} → {meta['after']}; primary score change {meta['final_score'] - meta['base_score']:+.0f} (allowed loss {meta['budget']})"
            )
        else:
            print(f"  Relationship score: {preferences['score']}")
        for d in preferences["details"]:
            outcome = (
                f"{d['shared']} shared raid(s)"
                if d["both_placed"]
                else "one or both players not placed"
            )
            print(f"  {d['kind'].title()}: {' / '.join(d['names'])} — {outcome}")
    drafts = incomplete_rosters(players, result, cfg)
    for n, nlabel in nights.items():
        for r, rc in raids.items():
            if rc["run"] > 1 and (n, r) not in result["active_raids"] and (n, r) not in drafts:
                continue
            lst = result["slots"].get((n, r), [])
            cancelled = result.get("cancelled", {})
            if (n, r) in drafts:
                d = drafts[n, r]
                members = d["members"]
                print(f"\n### {nlabel} - {rc['name']} [INCOMPLETE — NOT SCHEDULED]")
                missing = ", ".join(f"{v} {k}" for k, v in d["shortages"].items() if v) or "none"
                print(
                    f"  Proposed {len(members)}/{rc['size']} seats; {d['seats_needed']} more player(s) needed to fill the raid and meet role minimums; missing roles: {missing}."
                )
                print("  Candidate players (not reserved; other drafts may overlap):")
                for role in viability.ROLES:
                    for p, assigned_role in members:
                        if assigned_role == role:
                            print(
                                f"    {p.char} ({p.cls.title()}/{p.spec_for_role(role).title()}, {role})"
                            )
                    for _ in range(d["shortages"][role]):
                        print(f"    EMPTY — {role.upper()} needed")
                for _ in range(d["vacancies"].count("flex")):
                    print("    EMPTY — flexible seat")
                continue
            if (n, r) in cancelled:
                if not raid_types.offered(cfg, n, rc["raid_type"], players):
                    continue
                print(f"\n### {nlabel} - {rc['name']}   [CANCELLED]")
                print(
                    f"  {cancelled[(n, r)]} eligible signup(s) available after other assignments; {rc['size']} role-qualified players needed."
                )
                continue
            print(f"\n### {nlabel} - {rc['name']}   [{len(lst)}/{rc['size']}]")
            counts = {
                role: sum(1 for _, rl in lst if rl == role) for role in ("tank", "healer", "dps")
            }
            print(
                f"  Roles: {counts['tank']} tanks / {counts['healer']} healers / {counts['dps']} dps"
            )
            states = Counter(p.signup_state(n, rc["raid_type"]) for p, _ in lst)
            print(
                f"  Signup status: {states['available']} available, {states['bench']} bench, {states['late']} late, {states['tentative']} tentative"
                + (f", {states['']} no signup (manual override)" if states[""] else "")
            )
            print(f"  Tank classes: {role_class_mix(lst, 'tank')}")
            print(f"  Healer classes: {role_class_mix(lst, 'healer')}")
            mix = dps_mix(lst)
            unknown = f" / {mix['unknown']} unclassified" if mix["unknown"] else ""
            print(f"  DPS mix: {mix['melee']} melee / {mix['ranged']} ranged{unknown}")
            for g, members in result["groups"].get((n, r), {}).items():
                if not members:
                    continue
                order = {"tank": 0, "healer": 1, "dps": 2}
                members = sorted(members, key=lambda t: (order[t[1]], t[0].cls, t[0].char))
                desc = []
                for p, role in members:
                    flex = " *OFFSPEC*" if p.role != role else ""
                    spec = p.spec_for_role(role)
                    status = p.signup_state(n, rc["raid_type"])
                    label = (
                        f" [{status.title()} signup]"
                        if status in ("tentative", "bench", "late")
                        else ""
                    )
                    desc.append(f"{p.char} ({p.cls.title()}/{spec.title()}, {role}){flex}{label}")
                print(f"  Group {g + 1}: " + "; ".join(desc))
                mix = dps_mix(members)
                unknown = f" / {mix['unknown']} unclassified" if mix["unknown"] else ""
                print(f"     DPS mix: {mix['melee']} melee / {mix['ranged']} ranged{unknown}")
                act = result["group_buffs"].get((n, r, g), [])
                if act:
                    print(
                        "     group buffs: "
                        + ", ".join(f"{nm} [{'/'.join(who)}]" for nm, who in act)
                    )
            missing = []
            parts = []
            for kind in ("buff", "debuff"):
                group = [b for b in buffs if b.get("kind", "buff") == kind]
                have = 0
                for b in group:
                    need = b.get("needs_count", 1)
                    if sum(1 for p, role in lst if provides(p, b, role)) >= need:
                        have += 1
                    else:
                        missing.append(b["name"])
                parts.append(f"{have}/{len(group)} {kind}s")
            print("  Coverage: " + ", ".join(parts))
            base = cfg["weights"]["buff_base"]
            scores = [(b, raid_buff_score(lst, b, rc["size"], base)) for b in buffs]
            print(f"  Composition-weighted raid buff/debuff score: {sum(s for _, s in scores)}")
            for kind in ("buff", "debuff"):
                scored = [
                    f"{b['name']} [{s} pts]"
                    for b, s in scores
                    if b.get("kind", "buff") == kind
                    and sum(provides(p, b, role) for p, role in lst) >= b.get("needs_count", 1)
                ]
                if scored:
                    print(f"    Weighted {kind}s: " + "; ".join(scored))
            if missing:
                print(f"    Missing: {', '.join(missing)}")
            for role in ("tank", "healer", "dps"):
                s = result["short"].get((n, r, role))
                if s:
                    print(f"  !! SHORT {s} {role}(s) - not enough signups for this role")

    print("\n" + "=" * 70)
    print("PLAYER SUMMARY")
    print("=" * 70)
    nkeys = list(nights)
    head = f"{'Player':<22}{'Main':<8}" + "".join(f"{nights[n]:<48}" for n in nkeys)
    print(head)
    unplaced, benched = [], []
    for p in players:
        cells = []
        for n in nkeys:
            tonight = [(t, *seat) for (nn, t), seat in sorted(assigned[p.idx].items()) if nn == n]
            texts = []
            for t, r, role, signed in tonight:
                flex = " offspec" if role != signed.role else ""
                texts.append(
                    f"{raids[r]['short_name']} as {role} ({signed.spec_for_role(role).title()}{flex})"
                    + (" [no signup — manual override]" if (n, t) not in p.avail else "")
                )
            waiting = benched_types(p, n, list(assigned[p.idx]), cfg)
            if texts:
                if waiting:
                    texts.append(
                        "bench for "
                        + ", ".join(raid_types.base_name(cfg["raids"][t]) for t in waiting)
                    )
                cells.append(" + ".join(texts))
            elif p.status[n] == "available":
                if all((n, r) in result.get("cancelled", {}) for nn, r in p.avail if nn == n):
                    cells.append("CANCELLED (signed up)")
                else:
                    cells.append("BENCH (" + STATUS_TEXT["available"] + ")")
                    benched.append((p, n))
            else:
                cells.append(STATUS_TEXT[p.status[n]])
        shown = p.char if len(p.char) <= 20 else p.char[:19] + "~"
        signup_role = (
            "varies" if len({profile[2] for profile in p.profiles.values()}) > 1 else p.role
        )
        print(f"{shown:<22}{signup_role:<8}" + "".join(f"{c:<48}" for c in cells))
        if core_signups(p) and not any(not raid_types.is_separate(t) for _, t in assigned[p.idx]):
            unplaced.append(p)
        for w in p.warnings:
            print(f"   warning ({p.char}): {w}")

    nothing = [p for p in players if not p.avail]
    print()
    if unplaced:
        print("NOT PLACED IN ANY RAID: " + ", ".join(p.char for p in unplaced))
    else:
        print("Everyone who signed up and was available is in at least one raid.")
    for t in cfg["raids"]:
        if raid_types.is_separate(t) and any(
            raids[r]["raid_type"] == t for _, r in result["active_raids"]
        ):
            name = raid_types.base_name(cfg["raids"][t])
            out = [
                p.char
                for p in players
                if any(tt == t for _, tt in p.avail)
                and not any(tt == t for _, tt in assigned[p.idx])
            ]
            print(
                f"SIGNED UP FOR {name.upper()} BUT NOT IN IT: " + ", ".join(out)
                if out
                else f"Everyone who signed up for {name} is in it."
            )
    if nothing:
        print("No usable signups (absent / blank): " + ", ".join(p.char for p in nothing))
    both = [p for p in players if len(raid_types.core_types({t for _, t in assigned[p.idx]})) == 2]
    want_both = [p for p in players if raid_types.both_possible(cfg, p.avail)]
    print(f"Players who got both raids: {len(both)} (of {len(want_both)} who could)")
    each_bonus = cfg["weights"]["both_raids"]
    actual_bonus = sum(p.both_participation_bonus(cfg) for p in both)
    print(
        f"Both-raid completion bonus: {actual_bonus} points ({each_bonus} per player who missed getting both last time)"
    )
    rotation_totals = Counter()
    for p in players:
        got = {t for n, t in assigned[p.idx] if (n, t) in p.avail}
        rotation_totals.update(p.rotation_points(rotation_weights(cfg), got, cfg["raids"]))
    if cfg.get("bench_rotation_enabled", True):
        print(f"Bench rotation bonus: {sum(rotation_totals.values()):,} points")
    else:
        print("Bench rotation: disabled for this run.")
    missing_both = [p.char for p in want_both if p not in both]
    if missing_both:
        print("Eligible for both but did not get both: " + ", ".join(missing_both))
