"""Shared exact role-aware feasibility for a pool of raid-specific signups."""

from collections import Counter
from functools import lru_cache

ROLES = ("tank", "healer", "dps")
MASKS = range(1, 8)


def capacity(rc):
    return int(rc["size"])


def minimum_size(rc):
    """The fewest players the raid runs with: all of its seats, except for Onyxia."""
    return int(rc.get("min_size", rc["size"]))


def minimums(rc):
    return (rc["min_tanks"], rc["min_healers"], rc["min_dps"])


def maximums(rc):
    return (rc["max_tanks"], rc["max_healers"], capacity(rc))


def role_mask(roles):
    return sum(1 << i for i, r in enumerate(ROLES) if r in roles)


@lru_cache(maxsize=128)
def _demand_vectors(size, mins, maxs, run):
    """All role totals that make `run` raids of `size` players."""

    full = {
        (a, b, size - a - b)
        for a in range(mins[0], maxs[0] + 1)
        for b in range(mins[1], maxs[1] + 1)
        if mins[2] <= size - a - b <= maxs[2]
    }

    vectors = {(0, 0, 0)}
    for _ in range(run):
        vectors = {tuple(a + b for a, b in zip(x, y)) for x in vectors for y in full}
    return tuple(sorted(vectors))


def demands(rc, run):
    # Whoever can fill a bigger raid can also fill the smallest one that may run.
    return _demand_vectors(minimum_size(rc), minimums(rc), maximums(rc), run)


def needs(vector, mask):
    return sum(vector[i] for i in range(3) if mask & (1 << i))


def pool_can_fill(pool, rc, run):
    """Hall's matching criterion: distinct people, not independent role counts."""
    counts = Counter(role_mask(roles) for roles in pool)
    totals = {mask: sum(c for k, c in counts.items() if k & mask) for mask in MASKS}
    return any(
        all(totals[mask] >= needs(vector, mask) for mask in MASKS) for vector in demands(rc, run)
    )


def enforce_if_viable(model, pool, rc, run, active, name, cache=None):
    """If any exact role-demand vector is matchable, require active.

    pool contains (eligible-role mask, indicator or count); eligibility
    expressions exclude other-night lockouts and conflicting same-night raids.
    """
    cache = {} if cache is None else cache
    for vector in demands(rc, run):
        checks = []
        for mask in MASKS:
            required = needs(vector, mask)
            if not required:
                continue
            key = (mask, required)
            if key not in cache:
                n = sum(v for rm, v in pool if rm & mask)
                b = model.NewBoolVar(f"{name}_mask{mask}_need{required}")
                model.Add(n >= required).OnlyEnforceIf(b)
                model.Add(n < required).OnlyEnforceIf(b.Not())
                cache[key] = b
            checks.append(cache[key].Not())
        model.AddBoolOr(([active] if active is not None else []) + checks)


def ready(members, rc):
    """Enough players (every seat, or Onyxia's minimum) and every role minimum met."""
    counts = Counter(r for _, r in members)
    return minimum_size(rc) <= len(members) <= capacity(rc) and all(
        counts[r] >= v for r, v in zip(ROLES, minimums(rc))
    )


def draft_members(pool, rc, prefer=lambda p: 0):
    """Best local partial roster, with seats reserved for all required roles.

    An unfilled required role consumes capacity just like an assigned player.
    Surplus DPS cannot occupy a missing tank/healer seat. Each player is
    used at most once; no draft assignment is committed.
    """
    mins = minimums(rc)
    maxs = maximums(rc)
    size = capacity(rc)
    states = {(0, 0, 0): ((0, 0), ())}
    for p in sorted(pool, key=lambda p: (p.char.casefold(), p.name)):
        next_states = dict(states)
        preferred = prefer(p)
        for counts, (cost_so_far, assignments) in states.items():
            if sum(counts) >= size:
                continue
            for role in p.allowed_roles():
                if role not in ROLES:
                    continue
                i = ROLES.index(role)
                if counts[i] >= maxs[i]:
                    continue
                new = list(counts)
                new[i] += 1
                new = tuple(new)
                if sum(max(count, minimum) for count, minimum in zip(new, mins)) > size:
                    continue  # keep space for every still-missing required role
                cost = (cost_so_far[0] - preferred, cost_so_far[1] + (role != p.role))
                if new not in next_states or cost < next_states[new][0]:
                    next_states[new] = (cost, assignments + ((p, role),))
        states = next_states

    def key(item):
        counts, (cost, _assignments) = item
        return (
            sum(min(counts[i], mins[i]) for i in (0, 1)),
            min(counts[2], mins[2]),
            sum(counts),
            -cost[0],
            -cost[1],
        )

    return list(max(states.items(), key=key)[1][1])


def enforce_minimum_role_changes(model, entries, rc, counts, name):
    """For a fixed selected roster, require minimum signed-role deviations.

    A selected player assigned to A can move to any allowed B. Each such
    residual edge costs (B != signed) - (A != signed). An improving cycle
    preserves role counts; an improving path starts at a surplus role and
    ends at a role below its cap. With only three roles, checking simple
    paths and cycles is an exact min-cost flow optimality certificate.
    It cannot remove any otherwise viable roster: a minimum-cost role
    allocation always exists. The main score still chooses between rosters.
    """
    from itertools import permutations, product

    edges = {}
    for p, assigned, x in entries:
        for alternative in p.allowed_roles():
            if alternative == assigned:
                continue
            delta = int(alternative != p.role) - int(assigned != p.role)
            edges.setdefault((assigned, alternative, delta), []).append(x)
    if not edges:
        return
    present = {}
    for (a, b, cost), variables in edges.items():
        flag = model.NewBoolVar(f"{name}_role_edge_{a}_{b}_{cost}")
        model.AddMaxEquality(flag, variables)
        present[a, b, cost] = flag

    surplus, room = {}, {}
    for role, minimum, maximum in zip(ROLES, minimums(rc), maximums(rc)):
        surplus[role] = model.NewBoolVar(f"{name}_{role}_surplus")
        room[role] = model.NewBoolVar(f"{name}_{role}_room")
        model.Add(counts[role] > minimum).OnlyEnforceIf(surplus[role])
        model.Add(counts[role] <= minimum).OnlyEnforceIf(surplus[role].Not())
        model.Add(counts[role] < maximum).OnlyEnforceIf(room[role])
        model.Add(counts[role] >= maximum).OnlyEnforceIf(room[role].Not())

    def forbid_improvement(route, cycle=False):
        pairs = list(zip(route, route[1:]))
        if cycle:
            pairs.append((route[-1], route[0]))
        possible = [
            [(cost, present[a, b, cost]) for cost in (-1, 0, 1) if (a, b, cost) in present]
            for a, b in pairs
        ]
        for edge_set in product(*possible):
            if sum(cost for cost, _ in edge_set) >= 0:
                continue
            clause = [flag.Not() for _, flag in edge_set]
            if not cycle:
                clause += [surplus[route[0]].Not(), room[route[-1]].Not()]
            model.AddBoolOr(clause)

    for length in (2, 3):
        for route in permutations(ROLES, length):
            forbid_improvement(route)
            if route[0] == min(route):  # one rotation per directed cycle
                forbid_improvement(route, cycle=True)
