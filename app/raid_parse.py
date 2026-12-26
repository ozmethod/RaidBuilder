"""Pure Parse Night scoring over saved, verified signup-specific WCL data."""

from raid_types import ANY_NIGHT, is_separate, night_keys
from raid_wcl import ZONES, find_record, signup_targets, target_key, validate_records

DEFAULT_WEIGHT = 10
UNKNOWN = 30.0  # no parse for this spec: assume a low one


def settings(cfg):
    p = cfg.get("parse_night", {})
    if not p.get("enabled", False):
        return None
    n, t = p.get("night"), p.get("raid_type")
    if (
        n not in {ANY_NIGHT, *cfg["nights"], *night_keys(cfg)}
        or t not in cfg["raids"]
        or t not in ZONES
    ):
        raise ValueError("Choose a valid Parse Night raid and night.")
    if not is_separate(t) and cfg["raids"][t]["size"] != ZONES[t][1]:
        raise ValueError("Parse Night raid size does not match the stored WCL zone.")
    w = p.get("weight", DEFAULT_WEIGHT)
    if type(w) is not int or not 1 <= w <= 1000:
        raise ValueError("Parse weight must be a whole number from 1 to 1,000.")
    metric = p.get("metric", "median")
    if metric not in ("median", "best"):
        raise ValueError("Choose median or best parse average.")
    return dict(night=n, raid_type=t, weight=w, metric=metric)


def restrict_records(rows, source, cfg, mapping):
    """Restrict cached records to current, stable, signed identity and exact profile."""
    targets = {}
    for uid, t in signup_targets(rows, source, cfg):
        targets.setdefault(uid, set()).add(target_key(t))
    output = {}
    for uid, keys in targets.items():
        matching = [
            r for r in validate_records(mapping.get(uid, [])) if target_key(r["target"]) in keys
        ]
        if matching:
            output[uid] = matching
    return output


def actual_percentile(player, role, raid_type, metric):
    # An alternate role/spec requires its own verified character link.
    # We cannot assume that a different signup maps to the same alt.
    if role != player.role or player.spec_for_role(role) != player.spec:
        return None
    t = dict(
        signup_name=player.char,
        **{"class": player.cls},
        spec=player.spec,
        role=role,
        raid_type=raid_type,
    )
    record = find_record(getattr(player, "parse_records", []), t)
    score = record.get("score") if record else None
    return score.get(metric) if score and score.get("status") == "ok" else None


def target_slot(p, night, raid):
    # First instance of the chosen type only. Additional 10-mans get no parse weight.
    return bool(p and night == p["night"] and raid == p["raid_type"])


def points(player, role, p):
    value = actual_percentile(player, role, p["raid_type"], p["metric"])
    # Fixed-point integer objective with deterministic half-up rounding.
    return int((UNKNOWN if value is None else value) * p["weight"] + 0.5)


def summarize(members, p):
    if not p:
        return None
    values = [
        actual_percentile(player, role, p["raid_type"], p["metric"]) for player, role in members
    ]
    known = [v for v in values if v is not None]
    return dict(
        metric=p["metric"],
        weight=p["weight"],
        known=len(known),
        total=len(values),
        average=round(sum(known) / len(known), 2) if known else None,
        effective_average=round(sum(UNKNOWN if v is None else v for v in values) / len(values), 2)
        if values
        else None,
        points=sum(points(player, role, p) for player, role in members),
    )


def describe(summary):
    if not summary:
        return ""
    mean = "—" if summary["average"] is None else f"{summary['average']:.1f}"
    return f"{summary['metric'].title()} parse avg {mean} · {summary['known']}/{summary['total']} known · {summary['points']:,} parse points"
