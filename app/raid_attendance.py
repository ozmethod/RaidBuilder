"""Local Tuesday-week attendance snapshots, sourced from explicit Discord exports."""

import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from raid_discord import discord_ids
from raid_helper import lockout_week_start
from raid_paths import DATA_DIR
from raid_types import both_possible, core_types, for_events

ATTENDANCE_PATH = DATA_DIR / "attendance_history.json"


ROTATION_WEIGHTS = {
    "bench_rotation_10": 40,
    "bench_rotation_20": 40,
    "bench_rotation_both": 40,
    "bench_rotation_40": 40,  # Onyxia: its own streak, never part of the others
}
MAX_MISSES = 3
ROTATION_STATUSES = {"available", "bench"}


def scheduled_week(sources):
    """Determine the Tuesday lockout week from actual event dates."""
    if not sources:
        raise ValueError("The schedule has no dated Raid-Helper events.")
    try:
        weeks = {
            lockout_week_start(date.fromisoformat(event["date"])) for event in sources.values()
        }
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError("The schedule contains an invalid event date.") from e
    if len(weeks) != 1:
        raise ValueError("The schedule spans multiple lockout weeks.")
    return weeks.pop().isoformat()


def export_snapshot(result):
    """Return the week and full roster/signup snapshot; never infer from today's date."""
    if result.get("profile_source") != "raid-helper":
        return None
    sources = result.get("event_sources", {})
    week = scheduled_week(sources)
    ids = discord_ids(result)
    players = {}
    for p in result["players"]:
        uid = ids.get(p["player_id"])
        if uid:
            players[uid] = {
                "name": p["name"],
                "signups": sorted(
                    (
                        {
                            "night_key": s["night_key"],
                            "raid_type": s["raid_type"],
                            "status": s["status"],
                        }
                        for s in p["signups"]
                    ),
                    key=lambda s: (s["night_key"], s["raid_type"]),
                ),
            }

    raids = []
    seen_lockouts = set()
    for r in sorted(result["rosters"], key=lambda r: (r["night_key"], r["raid_type"], r["run"])):
        key = f"{r['night_key']}_{r['raid_type']}"
        if r["cancelled"] and key not in sources:
            # Unposted, inactive placeholder from the scheduler, not an event.
            continue
        members = [] if r["cancelled"] else r["members"]
        attendees = sorted(ids[p["player_id"]] for p in members if p["player_id"] in ids)
        for uid in attendees:
            lockout = (uid, r["raid_type"])
            # An officer may keep both seats in the editor; the scheduler never does.
            if lockout in seen_lockouts and not result.get("manual_edit"):
                raise ValueError("Duplicate player/raid-type lockout in exported schedule.")
            seen_lockouts.add(lockout)
        # Preserve verified roster names and party assignments for the history
        # viewer. Older snapshots without these details remain readable.
        parties = {
            ids[m["player_id"]]: g["number"]
            for g in r.get("groups", [])
            for m in g["members"]
            if m["player_id"] in ids
        }
        details = {
            ids[m["player_id"]]: {
                "name": m.get("name")
                or players.get(ids[m["player_id"]], {}).get("name", ids[m["player_id"]]),
                "party": parties.get(ids[m["player_id"]]),
                "role": m.get("role", ""),
                "class": m.get("cls", ""),
                "spec": m.get("spec", ""),
            }
            for m in members
            if m["player_id"] in ids
        }
        raids.append(
            {
                "night_key": r["night_key"],
                "raid_type": r["raid_type"],
                "run": r["run"],
                "name": r["name"],
                "size": r["size"],
                # Applied with nobody in it: that raid is not happening.
                "cancelled": r["cancelled"] or not r["members"],
                "incomplete": r.get("incomplete", False),
                "rostered_count": len(members),
                "attendee_ids": attendees,
                "roster_details": details,
                "untracked_count": len(members) - len(attendees),
            }
        )
    return week, {
        "source": "discord_export",
        "events": {
            k: {
                "event_id": event.get("event_id", ""),
                "date": event["date"],
                **({"start": event["start"]} if event.get("start") is not None else {}),
                **({"later_nights": event["later_nights"]} if event.get("later_nights") else {}),
            }
            for k, event in sorted(sources.items())
        },
        "players": players,
        "raids": raids,
    }


def read_history(path):
    """Read the versioned local file without silently replacing damaged history."""
    path = Path(path)
    original = path.read_bytes() if path.exists() else None
    if original is None:
        return original, {"version": 1, "weeks": {}}
    try:
        doc = json.loads(original.decode("utf-8"))
        if (
            not isinstance(doc, dict)
            or doc.get("version") != 1
            or not isinstance(doc.get("weeks"), dict)
        ):
            raise ValueError("Unrecognized attendance format.")
        for week, snapshot in doc["weeks"].items():
            day = date.fromisoformat(week)
            if day.isoformat() != week or day.weekday() != 1 or not isinstance(snapshot, dict):
                raise ValueError("Invalid attendance week.")
            if not all(
                isinstance(snapshot.get(k), dict) for k in ("events", "players")
            ) or not isinstance(snapshot.get("raids"), list):
                raise ValueError("Invalid attendance snapshot.")
    except (TypeError, ValueError) as e:
        raise ValueError("Attendance history is invalid; the existing file was not changed.") from e
    return original, doc


def record_export(result, path=None):
    """Replace the current Tuesday week's complete snapshot; keep every other week.

    Identical exports do not rewrite the file. The current schedule, not an
    accumulation of exports or the current clock date, is the authority.
    """
    exported = export_snapshot(result)
    if exported is None:
        return None
    week, snapshot = exported
    path = ATTENDANCE_PATH if path is None else Path(path)
    original, doc = read_history(path)
    old = doc["weeks"].get(week)
    if old is not None and {k: v for k, v in old.items() if k != "recorded_at"} == snapshot:
        return week, "unchanged"
    doc["weeks"][week] = {
        **snapshot,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".attendance_history-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        current = path.read_bytes() if path.exists() else None
        if current != original:
            raise ValueError("Attendance history changed during the save. Re-export to retry.")
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return week, "updated" if old is not None else "recorded"


def rotation_credits(history, target_week, raid_types):
    """Count consecutive missed eligible opportunities, excluding this and future weeks.

    A skipped/unavailable week is neutral. Attendance resets the corresponding
    raid streak. Only completing both resets the combined streak, which grows
    when an eligible player receives zero or one of two possible raids.
    Onyxia has a streak of its own and plays no part in the combined one.
    """
    types = set(raid_types)
    core = set(core_types(types))
    credits = {}
    for week, snapshot in sorted(history["weeks"].items()):
        if week >= target_week:
            break
        rules = for_events(
            {"nights": {}, "raids": dict.fromkeys(sorted(types))}, snapshot.get("events", {})
        )
        active = set()
        attended = {}
        for raid in snapshot["raids"]:
            if raid["cancelled"] or raid.get("incomplete", False):
                continue
            t, n = raid["raid_type"], raid["night_key"]
            if t not in types:
                continue
            active.add((n, t))
            for uid in raid["attendee_ids"]:
                attended.setdefault(uid, set()).add(t)
        for uid in set(snapshot["players"]) | attended.keys():
            info = credits.setdefault(uid, {})
            got = attended.get(uid, set())
            eligible = {
                (s["night_key"], s["raid_type"])
                for s in snapshot["players"].get(uid, {}).get("signups", [])
                if s["status"] in ROTATION_STATUSES and (s["night_key"], s["raid_type"]) in active
            }
            for t in types:
                if t in got:
                    info[t] = 0
                elif any(r == t for _, r in eligible):
                    info[t] = min(MAX_MISSES, info.get(t, 0) + 1)
            if len(core) >= 2 and core <= got:
                info["both"] = 0
            elif both_possible(rules, eligible):
                info["both"] = min(MAX_MISSES, info.get("both", 0) + 1)
    return {
        uid: {k: v for k, v in info.items() if v}
        for uid, info in credits.items()
        if any(info.values())
    }


def rotation_weights(cfg):
    """Effective rotation weights for the run, without altering saved weights."""
    enabled = cfg.get("bench_rotation_enabled", True)
    return {
        key: cfg["weights"].get(key, default) if enabled else 0
        for key, default in ROTATION_WEIGHTS.items()
    }


def load_rotation_credits(rows, source, event_sources, cfg):
    """Only verified current Discord identities can earn historical credits."""
    if source != "raid-helper" or not event_sources:
        return {}, None
    # The both-raids bonus depends on the same history as the rotation weights.
    enabled = cfg.get("bench_rotation_enabled", True)
    if not enabled or not any([*rotation_weights(cfg).values(), cfg["weights"]["both_raids"]]):
        return {}, None
    try:
        week = scheduled_week(event_sources)
        _, history = read_history(ATTENDANCE_PATH)
        credits = rotation_credits(history, week, cfg["raids"])
        ids = discord_ids({"profile_source": source, "planning_rows": rows})
        return {pid.casefold(): credits[uid] for pid, uid in ids.items() if uid in credits}, None
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
        return {}, f"Bench rotation disabled for this run: {e}"


def rotation_awards(credits, weights, assigned_types, raid_types):
    """Exact point breakdown; the combined bonus requires both core raid types."""
    types = set(core_types(raid_types))
    assigned = set(assigned_types)
    return {
        key: weights.get(key, default) * credits.get(t, 0)
        if (types <= assigned and len(types) >= 2 if t == "both" else t in assigned)
        else 0
        for key, default in ROTATION_WEIGHTS.items()
        for t in [key.removeprefix("bench_rotation_")]
    }
