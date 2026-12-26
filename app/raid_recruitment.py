"""Find the minimum hypothetical recruits for one more viable raid."""

from collections import Counter, defaultdict

import raid_viability as viability
from ortools.sat.python import cp_model
from raid_solver_settings import solver_worker_count
from raid_types import base_name, excludes, exclusive_slots, kind_label, offered, repeats

# Representative valid specs; diversity and DPS balance break ties between plans.
CANDIDATES = [
    ("tank", "warrior", "protection", None),
    ("tank", "paladin", "protection", None),
    ("tank", "druid", "feral", None),
    ("healer", "priest", "holy", None),
    ("healer", "shaman", "restoration", None),
    ("healer", "druid", "restoration", None),
    ("healer", "paladin", "holy", None),
    ("dps", "rogue", "combat", "melee"),
    ("dps", "warrior", "fury", "melee"),
    ("dps", "hunter", "marksmanship", "ranged"),
    ("dps", "mage", "fire", "ranged"),
    ("dps", "warlock", "affliction", "ranged"),
]


def calculate(players, cfg, rosters, emit, wanted=None):
    """Preserve existing raid counts and participation; allow legal reshuffling.

    `wanted` is the raid type to add; without it, the cheapest raid of any type is chosen.
    """
    active = [r for r in rosters if not r["cancelled"]]
    counts = Counter((r["night_key"], r["raid_type"]) for r in active)
    previous = Counter(p["player_id"] for r in active for p in r["members"])
    prior_slots = {
        (p["player_id"], r["night_key"], r["raid_type"], r["run"], p["role"])
        for r in active
        for p in r["members"]
    }
    candidates, unresolved = [], False
    planned = already_full = 0
    for night in cfg["nights"]:
        for raid_type, rc in cfg["raids"].items():
            if wanted and raid_type != wanted:
                continue
            # Only plan raids that are on the calendar.
            if not offered(cfg, night, raid_type, players):
                continue
            # Match the scheduler: only some raids may run more than once on a night.
            if not repeats(rc) and counts[night, raid_type]:
                already_full += 1
                continue
            planned += 1
            emit(
                "status",
                message=f"Checking {kind_label(raid_type, rc)} on {cfg['nights'][night]}…",
                stage=1,
            )
            plan, status = _plan(players, cfg, counts, previous, prior_slots, night, raid_type)
            if plan:
                candidates.append(plan)
            if status != cp_model.INFEASIBLE and (not plan or not plan["minimum_proven"]):
                unresolved = True
    if wanted and not planned:
        name = base_name(cfg["raids"][wanted])
        return dict(
            recruits=[],
            feasible=False,
            minimum_proven=True,
            message=(
                f"Every {name} event this week already has its raid, and only one can run per "
                "event. No PUGs were added."
                if already_full
                else f"There is no {name} event this week. No PUGs were added."
            ),
        )
    if not candidates:
        return dict(
            recruits=[],
            feasible=False,
            minimum_proven=not unresolved,
            message=(
                "No valid plan was found within the search limit. No PUGs were added."
                if unresolved
                else "No feasible additional raid plan preserves the existing full raids. No PUGs were added."
            ),
        )
    # Fewest recruits first, then the larger raid, then the least disruptive plan.
    best = min(
        candidates,
        key=lambda p: (
            len(p["recruits"]),
            -p["capacity"],
            p["penalty"],
        ),
    )
    best["minimum_proven"] = not unresolved or len(best["recruits"]) == 0
    # Names must not collide with either signups or previously added extras.
    used = {p.char.casefold() for p in players}
    for rec in best["recruits"]:
        base = f"PUG {rec['role'].upper() if rec['role'] == 'dps' else rec['role'].title()}"
        i = 1
        while f"{base} {i}".casefold() in used:
            i += 1
        rec["name"] = f"{base} {i}"
        used.add(rec["name"].casefold())
    total = len(best["recruits"])
    certainty = "Minimum" if best["minimum_proven"] else "Best found (minimum not proven)"
    roles = Counter(r["role"] for r in best["recruits"])
    breakdown = ", ".join(
        f"{roles[r]} {r.upper() if r == 'dps' else r}"
        for r in ("tank", "healer", "dps")
        if roles[r]
    )
    best["message"] = (
        f"{certainty}: {total} {'PUG' if total == 1 else 'PUGs'}"
        + (f" ({breakdown})" if breakdown else "")
        + f". Extra {best['kind']}: {cfg['nights'][best['night']]}, {best['capacity']} seats. "
        + ("PUGs added to the list. " if total else "No PUGs need to be added. ")
        + "Build the schedule again to apply the plan."
    )
    return best


def _plan(players, cfg, counts, previous, prior_slots, night, raid_type):
    m = cp_model.CpModel()
    nights, raids = cfg["nights"], cfg["raids"]
    target = dict(counts)
    if not repeats(raids[raid_type]) and counts[night, raid_type]:
        return None, cp_model.INFEASIBLE
    target[night, raid_type] = counts[night, raid_type] + 1
    slots = [(n, t, i) for n in nights for t in raids for i in range(1, target.get((n, t), 0) + 1)]
    by_player, entries = defaultdict(list), defaultdict(list)
    role_entries = defaultdict(list)
    for p in players:
        for n, t, i in slots:
            if (n, t) not in p.avail:
                continue
            profile = p.for_event(n, t)
            for role in profile.allowed_roles():
                v = m.NewBoolVar(f"p{p.idx}_{n}_{t}_{i}_{role}")
                by_player[p.idx].append((n, t, i, role, v))
                entries[n, t, i].append((role, profile.cls, profile.dps_style(role), v))
                role_entries[n, t, i].append((profile, role, v))
                m.AddHint(v, int((p.name, n, t, i, role) in prior_slots))
        assigned = by_player[p.idx]
        for group in exclusive_slots(cfg, raids):
            m.Add(sum(v for n, t, i, role, v in assigned if (n, t) in group) <= 1)
        for t in raids:
            m.Add(sum(v for n, tt, i, role, v in assigned if tt == t) <= 1)
        m.Add(sum(v for *_, v in assigned) >= previous[p.name])

    recruits = {}
    penalties = []
    penalty_bound = 0
    for n, t, i in slots:
        rc = raids[t]
        size = rc["size"]
        es = entries[n, t, i]
        # Recruits may fill an existing or newly added raid to free other
        # eligible players for a reshuffle. Each is signed for one event only.
        for j, (role, cls, _spec, style) in enumerate(CANDIDATES):
            v = m.NewIntVar(0, size, f"rec_{n}_{t}_{i}_{j}")
            recruits[n, t, i, j] = v
            es.append((role, cls, style, v))
        total = sum(v for *_, v in es)
        m.Add(total <= size)
        m.Add(total >= viability.minimum_size(rc))
        for role, minimum, maximum in [
            ("tank", rc["min_tanks"], rc["max_tanks"]),
            ("healer", rc["min_healers"], rc["max_healers"]),
            ("dps", rc["min_dps"], size),
        ]:
            m.AddLinearConstraint(sum(v for r, c, s, v in es if r == role), minimum, maximum)
            if role != "dps":
                for cls in sorted({c for r, c, s, v in es if r == role}):
                    duplicate = m.NewIntVar(0, maximum, f"dup_{n}_{t}_{i}_{role}_{cls}")
                    m.AddMaxEquality(
                        duplicate, [0, sum(v for r, c, s, v in es if r == role and c == cls) - 1]
                    )
                    weight = 2 if role == "tank" else 1
                    penalties.append(weight * duplicate)
                    penalty_bound += weight * maximum
        role_counts = {role: sum(v for r, c, s, v in es if r == role) for role in viability.ROLES}
        viability.enforce_minimum_role_changes(
            m, role_entries[n, t, i], rc, role_counts, f"recruit_{n}_{t}_{i}"
        )
        imbalance = m.NewIntVar(0, size, f"mix_{n}_{t}_{i}")
        m.AddAbsEquality(
            imbalance,
            sum(v for r, c, s, v in es if s == "melee")
            - sum(v for r, c, s, v in es if s == "ranged"),
        )
        penalties.append(imbalance)
        penalty_bound += size

    # Match the scheduler: a group cannot be skipped if distinct
    # non-conflicting players satisfy seat and role requirements.
    for n in nights:
        for t, rc in raids.items():
            free = []
            for p in players:
                if (n, t) not in p.avail:
                    continue
                conflicts = [
                    v
                    for nn, tt, i, r, v in by_player[p.idx]
                    if (nn, tt) != (n, t) and excludes(cfg, n, t, nn, tt)
                ]
                if conflicts:
                    f = m.NewBoolVar(f"free_{p.idx}_{n}_{t}")
                    m.Add(sum(conflicts) == 0).OnlyEnforceIf(f)
                    m.Add(sum(conflicts) >= 1).OnlyEnforceIf(f.Not())
                else:
                    f = 1
                free.append((viability.role_mask(p.for_event(n, t).allowed_roles()), f))
            for (nn, tt, _i, j), v in recruits.items():
                if nn == n and tt == t:
                    role = CANDIDATES[j][0]
                    free.append((viability.role_mask([role, "dps"]), v))
            # Non-expandable types have only a single scheduled instance.
            if repeats(rc) or not target.get((n, t), 0):
                viability.enforce_if_viable(
                    m, free, rc, target.get((n, t), 0) + 1, None, f"next_{n}_{t}"
                )

    # Prefer retaining existing night/type/role assignments when equally
    # economical; group numbers can change without affecting participation.
    prior_roles = {(pid, n, t, role) for pid, n, t, i, role in prior_slots}
    kept = [
        v
        for p in players
        for n, t, i, role, v in by_player[p.idx]
        if (p.name, n, t, role) in prior_roles
    ]
    change_penalty = len(prior_roles) - sum(kept)
    change_weight = penalty_bound + 1
    # Lexicographic: fewest recruits, least disruption, balance.
    count_weight = (len(prior_roles) + 1) * change_weight
    m.Minimize(
        count_weight * sum(recruits.values()) + change_weight * change_penalty + sum(penalties)
    )
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 15
    solver.parameters.num_workers = solver_worker_count(cfg["solver"])
    solver.parameters.random_seed = cfg["solver"]["seed"]
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, status
    recs = []
    for (n, t, _i, j), v in recruits.items():
        role, cls, spec, _style = CANDIDATES[j]
        recs.extend(
            dict(role=role, **{"class": cls}, spec=spec, availability=[f"{n}_{t}"])
            for _ in range(solver.Value(v))
        )
    # Every secondary term is nonnegative and smaller than count_weight.
    min_proven = (
        solver.BestObjectiveBound() > (len(recs) - 1) * count_weight + count_weight - 1 + 1e-6
    )
    return dict(
        feasible=True,
        recruits=recs,
        night=night,
        raid_type=raid_type,
        kind=kind_label(raid_type, raids[raid_type]),
        capacity=raids[raid_type]["size"],
        penalty=solver.Value(change_weight * change_penalty + sum(penalties)),
        minimum_proven=min_proven,
    ), status
