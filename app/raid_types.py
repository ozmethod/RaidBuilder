"""How raid types relate: which exclude each other, repeat, or are tracked on their own.

Raids can be on any day and take one night, or two when the title says so. Barrow Deeps
and Hyjal Summit are the core raids: one per player per night, and
together they make up the "first raid" and "both raids" goals. Onyxia is separate:
it only gets in the way of another raid that starts at the very same time, and its
attendance never counts towards the core raids (or the other way round).
"""

from copy import deepcopy

ONYXIA = "40"
SEPARATE = frozenset({ONYXIA})

ONYXIA_RULES = {
    "name": "Onyxia (40)",
    "size": 40,
    "min_size": 35,  # may run with up to five empty seats; splits have to be full
    "min_tanks": 2,
    "max_tanks": 3,
    "min_healers": 6,
    "max_healers": 7,
    "min_dps": 25,
}
SPLIT_MIN_TANKS = 2
SPLIT_MIN_HEALERS = 4
DEFAULT_SPLIT = 30
SPLIT_SIZES = (SPLIT_MIN_TANKS + SPLIT_MIN_HEALERS, 40)


def is_separate(raid_type):
    return str(raid_type) in SEPARATE


def core_types(raid_types):
    return [t for t in raid_types if not is_separate(t)]


def repeats(rc):
    """Whether several groups of this raid may run on the same night."""
    return rc["size"] == 10 or bool(rc.get("split"))


def base_name(rc):
    return rc["name"].split(" (")[0]


def kind_label(raid_type, rc=None):
    """'10-man', '20-man' or 'Onyxia' (whatever size its splits are)."""
    if is_separate(raid_type):
        return base_name(rc) if rc else "Onyxia"
    return f"{rc['size'] if rc else raid_type}-man"


def split_size(text):
    """The '# of Raiders' entry as a number, or ValueError with a message for the officer."""
    low, high = SPLIT_SIZES
    try:
        size = int(str(text).strip())
    except ValueError:
        size = 0
    if not low <= size <= high:
        raise ValueError(
            f"Onyxia splits: enter the number of raiders per group, {low} to {high} "
            f"({SPLIT_MIN_TANKS} tanks and {SPLIT_MIN_HEALERS} healers are the minimum)."
        )
    return size


def onyxia_rules(size=None):
    """The normal 40-player raid, or split groups of `size` players."""
    if size is None:
        return dict(ONYXIA_RULES)
    # Healers and tanks stay within the full raid's limits, and at least half of a
    # group (as in the other raids) is DPS unless the minimum support leaves less room.
    return dict(
        ONYXIA_RULES,
        name=f"Onyxia ({size}-man split)",
        size=size,
        min_size=size,
        min_tanks=SPLIT_MIN_TANKS,
        min_healers=SPLIT_MIN_HEALERS,
        min_dps=min(size // 2, size - SPLIT_MIN_TANKS - SPLIT_MIN_HEALERS),
        split=size,
    )


def onyxia_split(cfg):
    """The split size in use, or None for one normal raid."""
    return cfg["raids"].get(ONYXIA, {}).get("split")


def with_onyxia(cfg, size):
    """A copy of cfg whose Onyxia is run as one raid (None) or as splits of `size`."""
    rules = onyxia_rules(size)
    if size is None and not onyxia_split(cfg):
        return cfg
    cfg = deepcopy(cfg)
    cfg["raids"][ONYXIA] = rules
    return cfg


WEEK = ("Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "Monday")
# Stands for whichever night a raid runs, where that is open (PUGs, Parse Night).
ANY_NIGHT = "any"


def night_keys(cfg):
    """{night key: weekday} for every day of the raid week, in date order.

    Tuesday and Sunday keep the keys n1 and n2 that saved history and team rosters use.
    The others sort in between: Thursday is 'n1c'.
    """
    named = {str(day).title(): key for key, day in (cfg.get("night_weekdays") or {}).items()}
    if not named:
        return dict(cfg["nights"])
    keys, latest = {}, "n0"
    for i, day in enumerate(WEEK):
        if day in named:
            latest = named[day]
        keys[named.get(day, f"{latest}{'abcdefg'[i]}")] = day
    return keys


def night_name(cfg, night):
    return night_keys(cfg).get(night) or cfg["nights"].get(night, night)


def slot_label(cfg, night, raid_type):
    """The day a raid runs, or both days of a two-night raid ('Tuesday/Wednesday')."""
    return "/".join(night_name(cfg, n) for n in nights_of(cfg, night, raid_type))


def availability_text(cfg, keys):
    """Readable form of a PUG's availability: 'Hyjal Summit (Tue, Wed), Onyxia (any day)'."""
    parts = []
    for t, rc in cfg["raids"].items():
        days = {k.rsplit("_", 1)[0] for k in keys if k.rsplit("_", 1)[1] == t}
        if ANY_NIGHT in days:
            parts.append(f"{base_name(rc)} (any day)")
        elif days:
            names = [name[:3] for n, name in night_keys(cfg).items() if n in days]
            parts.append(f"{base_name(rc)} ({', '.join(names)})")
    return ", ".join(parts)


def for_events(cfg, event_sources):
    """A copy of cfg fitted to the week's events.

    Sets the nights raids run on, the later nights of raids whose title names two, the
    night for a Parse Night left open, and which raids one player cannot combine.
    """
    if not event_sources:
        return cfg
    used = {key.rsplit("_", 1)[0] for key in event_sources}
    names = {n: night_name(cfg, n) for n in used}
    cfg = {**cfg, "nights": dict(sorted(names.items())), "event_slots": sorted(event_sources)}
    mode = cfg.get("parse_night") or {}
    if mode.get("night") == ANY_NIGHT:
        nights = [n for n in cfg["nights"] if f"{n}_{mode.get('raid_type')}" in event_sources]
        if nights:
            cfg["parse_night"] = {**mode, "night": nights[0]}
    # {slot: {night key: days after the first night}}
    later = {
        slot: dict(source["later_nights"])
        for slot, source in event_sources.items()
        if isinstance(source.get("later_nights"), dict) and source["later_nights"]
    }
    cfg["later_nights"] = later

    def starts(slot):
        start = (event_sources.get(slot) or {}).get("start")
        if start is None:
            return set()
        return {start + 86400 * days for days in (0, *later.get(slot, {}).values())}

    slots = [(n, t) for n in cfg["nights"] for t in cfg["raids"] if f"{n}_{t}" in event_sources]
    clashes = []
    for i, (n, a) in enumerate(slots):
        for nn, b in slots[i + 1 :]:
            if a == b:
                continue
            first, second = f"{n}_{a}", f"{nn}_{b}"
            if is_separate(a) or is_separate(b):
                blocked = starts(first) & starts(second)
            else:
                blocked = n != nn and {*nights_of(cfg, n, a)} & {*nights_of(cfg, nn, b)}
            if blocked:
                clashes.append(sorted((first, second)))
    cfg["clashes"] = sorted(clashes)
    return cfg


def with_night(cfg, night):
    """A copy of cfg that also has this night, for a roster from other events."""
    if night in cfg["nights"]:
        return cfg
    nights = {**cfg["nights"], night: night_name(cfg, night)}
    return {**cfg, "nights": dict(sorted(nights.items()))}


def nights_of(cfg, night, raid_type):
    """Every night the raid takes: its own and, for a two-night raid, the later one."""
    return [night, *cfg.get("later_nights", {}).get(f"{night}_{raid_type}", {})]


def offered(cfg, night, raid_type, players):
    """Whether this raid is on the calendar at all, so that not running it is worth a mention."""
    if any((night, raid_type) in p.avail for p in players):
        return True
    if "event_slots" in cfg:
        return f"{night}_{raid_type}" in cfg["event_slots"]
    return not is_separate(raid_type)


def clash(cfg, night, raid_type, other_night, other_type):
    """Whether two raids overlap for a player, leaving the weekly lockout aside.

    Core raids overlap when they share a night. Onyxia only overlaps with a raid that has
    the identical start time; an unknown start never blocks.
    """
    if night == other_night and (
        raid_type == other_type or not (is_separate(raid_type) or is_separate(other_type))
    ):
        return True
    pair = sorted((f"{night}_{raid_type}", f"{other_night}_{other_type}"))
    return pair in cfg.get("clashes", [])


def excludes(cfg, night, raid_type, other_night, other_type):
    """Whether holding (other_night, other_type) rules out (night, raid_type).

    Covers the weekly lockout of each raid type and overlapping raids.
    """
    return raid_type == other_type or clash(cfg, night, raid_type, other_night, other_type)


def exclusive_slots(cfg, raid_types):
    """Groups of (night, raid type) of which one player can hold at most one."""
    core = core_types(raid_types)
    slots = [(n, t) for n in cfg["nights"] for t in core]
    nights = sorted({night for n, t in slots for night in nights_of(cfg, n, t)})
    groups = [{(n, t) for n, t in slots if night in nights_of(cfg, n, t)} for night in nights]
    for pair in cfg.get("clashes", []):
        group = {tuple(slot.rsplit("_", 1)) for slot in pair}
        if any(is_separate(t) for _, t in group) and all(t in raid_types for _, t in group):
            groups.append(group)
    return groups


def both_possible(cfg, slots):
    """Whether one player could do two different core raids out of these signups."""
    slots = [(n, t) for n, t in slots if not is_separate(t)]
    return any(not excludes(cfg, n, t, nn, tt) for n, t in slots for nn, tt in slots)


def solve_together(cfg):
    """Raid types grouped so that types in different groups never affect each other."""
    core = core_types(cfg["raids"])
    groups = [core] if core else []
    for t in cfg["raids"]:
        if not is_separate(t):
            continue
        pairs = [{slot.rsplit("_", 1)[1] for slot in pair} for pair in cfg.get("clashes", [])]
        if any(t in pair and pair & set(core) for pair in pairs):
            groups[0].append(t)
        else:
            groups.append([t])
    return groups
