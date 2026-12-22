"""
Raid-Helper signup loader.

Fetches events from https://raid-helper.xyz/api/v4/events/<id> (or reads a saved
JSON file) and converts them into normalized player signup rows for the solver.

How events are interpreted
  * raid size  : read from the event title ("... 20 Man" -> raid "20")
  * raid night : the weekday the event STARTS on, matched against config["night_weekdays"]
                 (Tuesday -> n1, Sunday -> n2). An event that runs into a second night is
                 still one event on its start day. If night_weekdays isn't set, events are
                 ranked by date instead. Override per event in
                 config["raid_helper"]["overrides"] if the detection is wrong.
  * identity   : Discord userId, so the same person on several sheets is one player
  * class      : Raid-Helper only gives a *spec* ("Retribution", "Restoration1"),
                 so the WoW class comes from SPEC_TO_CLASS below
  * role       : taken from the spec definitions in the event (Tanks/Healers/Dps)
  * profile    : class/spec/role preserved separately for each signed-up event
  * lockout    : startTime (Unix seconds) converted to configured event_timezone
                 determines the local Tuesday-Monday week; mixed weeks rejected.
                 The date string is a fallback only when startTime is missing.
  * Absence    -> ABSENT for that raid sheet only
  * Tentative  -> counted as signed up (config: "tentative": "exclude" to ignore)
  * Bench     -> counted as signed up, with lower assignment preference
  * Late      -> counted as signed up; separate assignment preference
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from raid_signup_profiles import expected_role_change, normalize_hunter_profiles

API_URL = "https://raid-helper.xyz/api/v4/events/"

# Raid-Helper spec name -> (WoW class, spec name used in buffs.json).
# Raid-Helper adds a "1" to duplicate spec names, so Restoration1 / Holy1 /
# Protection1 are the second class's version. Inferred from the icon IDs in the
# WoW Forever template - verify once, and fix with "spec_overrides" in config.json.
SPEC_TO_CLASS = {
    # warrior
    "arms": ("warrior", "arms"),
    "fury": ("warrior", "fury"),
    "protection": ("warrior", "protection"),
    # paladin
    "holy1": ("paladin", "holy"),
    "protection1": ("paladin", "protection"),
    "retribution": ("paladin", "retribution"),
    # druid
    "balance": ("druid", "balance"),
    "feral": ("druid", "feral"),
    "guardian": ("druid", "feral"),  # bear tank = feral tree
    "restoration": ("druid", "restoration"),
    # rogue
    "assassination": ("rogue", "assassination"),
    "combat": ("rogue", "combat"),
    "subtlety": ("rogue", "subtlety"),
    # hunter
    "beastmastery": ("hunter", "beast mastery"),
    "marksmanship": ("hunter", "marksmanship"),
    "marksman": ("hunter", "marksmanship"),
    "survival": ("hunter", "survival"),
    # mage
    "arcane": ("mage", "arcane"),
    "fire": ("mage", "fire"),
    "frost": ("mage", "frost"),
    # warlock
    "affliction": ("warlock", "affliction"),
    "demonology": ("warlock", "demonology"),
    "destruction": ("warlock", "destruction"),
    # priest
    "discipline": ("priest", "discipline"),
    "holy": ("priest", "holy"),
    "shadow": ("priest", "shadow"),
    "smite": ("priest", "holy"),
    # shaman
    "elemental": ("shaman", "elemental"),
    "enhancement": ("shaman", "enhancement"),
    "restoration1": ("shaman", "restoration"),
}

ROLE_MAP = {
    "tanks": "tank",
    "tank": "tank",
    "healers": "healer",
    "healer": "healer",
    "dps": "dps",
}


class RaidHelperError(Exception):
    pass


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------
def event_id(ref):
    m = re.search(r"(\d{15,})", str(ref))
    if not m:
        raise RaidHelperError(f"Can't find an event id in '{ref}'")
    return m.group(1)


def load_event(ref, save_dir=None, retries=3):
    """ref = event id, raid-helper URL, or path to a saved .json file."""
    if os.path.isfile(str(ref)):
        with open(ref, encoding="utf-8") as f:
            return json.load(f)
    eid = event_id(ref)
    url = API_URL + eid
    last = None
    data = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "raid-group-builder/1.0",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.load(resp)
            break
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} from {url}"
            if e.code in (404, 403):  # not worth retrying
                break
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(1.5 * (attempt + 1))
    else:
        data = None
    if data is None:
        raise RaidHelperError(f"Could not fetch event {eid} ({last})")
    if "signUps" not in data:
        raise RaidHelperError(f"Event {eid} has no 'signUps' (API said: {str(data)[:200]})")
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)
        with open(os.path.join(save_dir, f"{eid}.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    return data


# --------------------------------------------------------------------------
# Interpreting events
# --------------------------------------------------------------------------
def raid_of(event, raids, override=None):
    if override and override.get("raid"):
        return str(override["raid"])
    title = event.get("title") or event.get("displayTitle") or ""
    m = re.search(r"(\d+)\s*[- ]?\s*(?:man|mans|player|players)\b", title, re.I)
    if m and m.group(1) in raids:
        return m.group(1)
    raise RaidHelperError(
        f"Can't tell which raid '{title}' is for (expected e.g. '20 Man' in the title). "
        f"Set raid_helper.overrides.{event.get('id')}.raid in config.json"
    )


def date_of(event, event_timezone="America/New_York", warnings=None):
    """Prefer the absolute start timestamp; a date-only export is a fallback."""
    text_date = None
    if event.get("date"):
        try:
            text_date = datetime.strptime(event["date"], "%d-%m-%Y").date()
        except (ValueError, TypeError):
            pass

    timestamp = event.get("startTime")
    if timestamp is not None and timestamp != "":
        try:
            tz = ZoneInfo(event_timezone)
        except (ZoneInfoNotFoundError, ValueError, TypeError) as e:
            raise RaidHelperError(
                f"Unknown event timezone '{event_timezone}'; install tzdata if needed"
            ) from e
        try:
            # The API supplies Unix seconds, not a local wall-clock time.
            if isinstance(timestamp, bool):
                raise ValueError("boolean timestamp")
            local_date = datetime.fromtimestamp(int(timestamp), timezone.utc).astimezone(tz).date()
        except (ValueError, TypeError, OverflowError, OSError) as e:
            raise RaidHelperError(
                f"Event {event.get('id')} has an invalid startTime timestamp; correct the event data."
            ) from e
        if warnings is not None and text_date is not None and text_date != local_date:
            warnings.append(
                f"{event.get('title') or event.get('id')}: date string {text_date:%d-%m-%Y} differs "
                f"from startTime in {event_timezone} ({local_date:%d-%m-%Y}); using the timestamp's local date."
            )
        return local_date
    if text_date is not None:
        return text_date
    raise RaidHelperError(f"Event {event.get('id')} has no valid startTime or date (DD-MM-YYYY)")


def lockout_week_start(day):
    """WoW weekly reset: Tuesday through the following Monday, local event dates."""
    return day - timedelta(days=(day.weekday() - 1) % 7)


def spec_roles(event):
    """specName -> role, from the event's own class/spec definitions."""
    out = {}
    for cls in event.get("classes", []):
        for sp in cls.get("specs", []):
            role = ROLE_MAP.get(str(sp.get("roleName", "")).lower())
            if role:
                out[sp["name"].lower()] = role
    return out


def events_to_rows(
    events,
    cfg,
    overrides=None,
    tentative="include",
    spec_overrides=None,
    event_sources=None,
):
    """Return (rows, summary_lines, warnings); optionally collect matched event metadata."""
    overrides = overrides or {}
    spec_map = dict(SPEC_TO_CLASS)
    for k, v in (spec_overrides or {}).items():
        spec_map[k.lower()] = (v[0], v[1]) if isinstance(v, list) else (v, k.lower())
    night_keys, raids = list(cfg["nights"]), cfg["raids"]

    # which raid / night is each event?
    info, warnings = [], []
    event_timezone = cfg.get("raid_helper", {}).get("event_timezone", "America/New_York")
    for ev in events:
        ov = overrides.get(str(ev.get("id")), {})
        info.append(
            {
                "ev": ev,
                "raid": raid_of(ev, raids, ov),
                "date": date_of(ev, event_timezone, warnings),
                "night": ov.get("night"),
            }
        )
    weeks = {lockout_week_start(i["date"]) for i in info}
    if len(weeks) > 1:
        ranges = ", ".join(
            f"{d:%Y-%m-%d} through {d + timedelta(days=6):%Y-%m-%d}" for d in sorted(weeks)
        )
        raise RaidHelperError(
            "Events span multiple Tuesday-Monday lockout weeks: "
            + ranges
            + ". Run the builder separately for each lockout week."
        )
    weekdays = {str(w).lower(): k for k, w in (cfg.get("night_weekdays") or {}).items()}
    if weekdays:
        for i in info:
            if not i["night"]:
                day = i["date"].strftime("%A").lower()
                if day not in weekdays:
                    raise RaidHelperError(
                        f"'{i['ev'].get('title')}' starts on {i['date']:%A %d-%m-%Y}, which isn't one of the "
                        f"raid days in config night_weekdays ({', '.join(weekdays)}). "
                        f"Set raid_helper.overrides.{i['ev'].get('id')}.night to force it."
                    )
                i["night"] = weekdays[day]
    else:
        dates = sorted({i["date"] for i in info if not i["night"]})
        if len(dates) > len(night_keys):
            raise RaidHelperError(
                f"Events fall on {len(dates)} different dates but config has {len(night_keys)} nights: "
                + ", ".join(str(d) for d in dates)
            )
        for i in info:
            if not i["night"]:
                i["night"] = night_keys[dates.index(i["date"])]
    seen = {}
    for i in info:
        key = (i["night"], i["raid"])
        if key in seen:
            raise RaidHelperError(
                f"Two events map to {cfg['nights'][i['night']]} / {raids[i['raid']]['name']}: "
                f"'{seen[key]}' and '{i['ev'].get('title')}'. Use overrides in config.json."
            )
        seen[key] = i["ev"].get("title")
    if event_sources is not None:
        # Reuse exactly the same mapping as the signup importer, never URL order.
        for i in info:
            ev = i["ev"]
            event_sources[f"{i['night']}_{i['raid']}"] = {
                "event_id": str(ev.get("id") or ""),
                "channel_id": str(ev.get("channelId") or ""),
                "server_id": str(ev.get("serverId") or ev.get("guildId") or ""),
                "title": str(ev.get("title") or ev.get("displayTitle") or ""),
                "date": i["date"].isoformat(),
            }

    people, summary = {}, []
    if weeks:
        start = next(iter(weeks))
        summary.append(
            f"  Lockout week: {start:%a %d-%m-%Y} through {start + timedelta(days=6):%a %d-%m-%Y}"
        )
    for i in sorted(info, key=lambda x: (x["night"], x["raid"])):
        ev, n, r = i["ev"], i["night"], i["raid"]
        roles_by_spec = spec_roles(ev)
        counts = {"signed": 0, "absent": 0, "tentative": 0, "bench": 0, "skipped": 0}
        for su in ev.get("signUps", []):
            cname = str(su.get("className") or su.get("cClassName") or "")
            status = cname.strip().lower()
            uid = str(su.get("userId") or su.get("name"))
            who = people.setdefault(
                uid,
                {
                    "name": su.get("name", uid),
                    "marks": {},
                    "profiles": {},
                    "statuses": {},
                    "stable_id": bool(su.get("userId")),
                },
            )
            col = f"{n}_{r}"
            if status == "absence":
                who["marks"][col] = "ABSENT"
                counts["absent"] += 1
                continue
            if status == "tentative" and tentative == "exclude":
                counts["tentative"] += 1
                continue
            spec_raw = str(su.get("specName") or su.get("cSpecName") or "")
            if not spec_raw:
                warnings.append(
                    f"{su.get('name')}: no spec on '{ev.get('title')}' ({cname}) - skipped"
                )
                counts["skipped"] += 1
                continue
            if spec_raw.lower() not in spec_map:
                raise RaidHelperError(
                    f"Unknown spec '{spec_raw}' (player {su.get('name')}). Add it to SPEC_TO_CLASS "
                    f"in raid_helper.py or to raid_helper.spec_overrides in config.json"
                )
            cls, spec = spec_map[spec_raw.lower()]
            role = ROLE_MAP.get(str(su.get("roleName") or "").lower()) or roles_by_spec.get(
                spec_raw.lower()
            )
            if not role:
                warnings.append(f"{su.get('name')}: can't tell role for spec {spec_raw} - skipped")
                counts["skipped"] += 1
                continue
            who["profiles"][col] = (cls, spec, role)
            who["marks"][col] = "yes"
            who["statuses"][col] = (
                status if status in ("tentative", "bench", "late") else "available"
            )
            counts[status if status in ("tentative", "bench") else "signed"] += 1
        summary.append(
            f"  {ev.get('title')!r} -> {cfg['nights'][n]} ({i['date']:%a %d-%m-%Y}), {raids[r]['name']}: "
            f"{counts['signed']} signed, {counts['tentative']} tentative, {counts['bench']} bench, "
            f"{counts['absent']} absent"
            + (f", {counts['skipped']} skipped" if counts["skipped"] else "")
        )

    event_keys = {f"{n}_{r}": (n, r) for n in night_keys for r in raids}
    cols = list(event_keys)
    rows = []
    for uid, w in people.items():
        profiles = normalize_hunter_profiles(w["profiles"])
        first = next(iter(profiles.values()), ("unknown", "", "dps"))
        for col, profile in profiles.items():
            if profile != first and not expected_role_change(first, profile):
                n, r = event_keys[col]
                cls, spec, role = profile
                warnings.append(
                    f"{w['name']}: signed up as {cls}/{spec}/{role} on {cfg['nights'][n]} "
                    f"{raids[r]['name']} but as {'/'.join(first)} elsewhere "
                    "- retaining this event-specific signup"
                )
        row = {
            "player": uid,
            "character": w["name"],
            "class": first[0],
            "spec": first[1],
            "role": first[2],
            "profile_id_stable": "yes" if w["stable_id"] else "no",
        }
        for c in cols:
            row[c] = w["marks"].get(c, "")
            if c in profiles:
                row[f"{c}_class"], row[f"{c}_spec"], row[f"{c}_role"] = profiles[c]
                row[f"{c}_status"] = w["statuses"].get(c, "available")
        rows.append(row)
    return rows, summary, warnings


def load_rows(refs, cfg, save_dir=None, event_sources=None):
    rh = cfg.get("raid_helper", {})
    events = [load_event(r, save_dir=save_dir) for r in refs]
    return events_to_rows(
        events,
        cfg,
        overrides=rh.get("overrides"),
        tentative=rh.get("tentative", "include"),
        spec_overrides=rh.get("spec_overrides"),
        event_sources=event_sources,
    )
