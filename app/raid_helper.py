"""
Raid-Helper signup loader.

Fetches events from https://raid-helper.xyz/api/v4/events/<id> (or reads a saved
JSON file) and converts them into normalized player signup rows for the solver.

How events are interpreted
  * raid       : its size ("... 20 Man" -> raid "20") or name in the event title, else in
                 the description, else in the channel name
  * Onyxia     : "Onyxia" or "Ony" there, whatever size is mentioned with it
  * raid night : the weekday the event STARTS on; any day will do (Tuesday -> n1, Sunday
                 -> n2, the others in between). An event takes one night unless its title
                 names two days or says "two nights"; then the later night is busy as
                 well. If night_weekdays isn't set, events are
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

from raid_leads import leaders_of
from raid_signup_profiles import expected_role_change, normalize_hunter_profiles
from raid_types import ONYXIA, base_name, core_types, night_keys, night_name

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


def load_event(ref, retries=3):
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
    return data


# --------------------------------------------------------------------------
# Interpreting events
# --------------------------------------------------------------------------
class UnknownRaidError(RaidHelperError):
    """Some events don't say which raid they are for; `events` describes them."""

    def __init__(self, events):
        self.events = events
        titles = ", ".join(f"'{e['title'] or e['id']}'" for e in events)
        super().__init__(
            f"Can't tell which raid {titles} is for. Put the raid's name or its size, such as "
            f"'20 Man', in the event's title or description on Raid-Helper."
        )


SIZE_WORDS = r"(?:man|mans|player|players)"


def named_raid(text, raids):
    """The one raid whose name appears in the text, or None."""
    core = [
        t
        for t in core_types(raids)
        if re.search(rf"\b{re.escape(base_name(raids[t]).split()[0])}", text, re.I)
    ]
    if len(core) == 1:
        return core[0]
    # "Hyjal, Onyxia after" is a Hyjal event, so Onyxia only counts without the others.
    if not core and ONYXIA in raids and re.search(r"\bony(xia)?\b", text, re.I):
        return ONYXIA
    return None


def sized_raid(text, raids, words=SIZE_WORDS):
    """The one raid whose size ("20 Man") appears in the text, or None."""
    found = {n for n in re.findall(rf"\b(\d+)[\s-]*{words}\b", text, re.I) if n in raids}
    return found.pop() if len(found) == 1 else None


def find_raid(event, raids):
    """(raid type, where it was found), looking at the title, then the event's details."""
    for field, where in (
        ("title", "title"),
        ("displayTitle", "title"),
        ("description", "description"),
        ("channelName", "channel name"),
    ):
        text = str(event.get(field) or "").replace("_", " ")
        name = named_raid(text, raids)
        # Onyxia splits have other sizes. A description may mention any group size in
        # passing, so there the raid's name says more than a number.
        if name == ONYXIA or (name and field == "description"):
            return name, where
        # Channels are often called "tues-20s".
        words = r"(?:s|m|man|mans)" if field == "channelName" else SIZE_WORDS
        raid = sized_raid(text, raids, words) or name
        if raid:
            return raid, where
    return None, ""


def raid_of(event, raids, override=None):
    if override and override.get("raid"):
        return str(override["raid"])
    raid, _ = find_raid(event, raids)
    if raid:
        return raid
    raise UnknownRaidError([describe_event(event)])


def describe_event(event, day=None):
    """What an officer needs to see to recognize the event."""
    return {
        "id": str(event.get("id")),
        "title": str(event.get("title") or event.get("displayTitle") or ""),
        "description": str(event.get("description") or "").strip()[:300],
        "channel": str(event.get("channelName") or ""),
        "date": day.isoformat() if day else "",
    }


DAY_NAMES = (  # Monday first, as in date.weekday()
    r"mon(?:day)?",
    r"tue(?:s(?:day)?)?",
    r"wed(?:s|nesday)?",
    r"thu(?:r|rs|rsday)?",
    r"fri(?:day)?",
    r"sat(?:urday)?",
    r"sun(?:day)?",
)
TWO_NIGHTS = re.compile(r"\b(?:2|two)[\s-]*(?:nights?|days?)\b", re.I)


def later_nights(title, day):
    """(days after the start on which the raid goes on, whether the title fits the date).

    A raid takes one night unless its title names two days ("Tue/Wed") or says so.
    """
    text = title.replace("_", " ")
    named = {i for i, name in enumerate(DAY_NAMES) if re.search(rf"\b{name}\b", text, re.I)}
    if len(named) >= 2:
        if day.weekday() in named:
            return sorted((i - day.weekday()) % 7 for i in named if i != day.weekday()), True
        return [1], False
    return ([1] if TWO_NIGHTS.search(text) else []), True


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


def start_of(event):
    """The event's start as Unix seconds, or None when only a date is known."""
    try:
        return int(event.get("startTime"))
    except (TypeError, ValueError):
        return None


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
    all_nights, raids = list(cfg["nights"]), cfg["raids"]

    # which raid / night is each event?
    info, warnings, unknown = [], [], []
    event_timezone = cfg.get("raid_helper", {}).get("event_timezone", "America/New_York")
    for ev in events:
        ov = overrides.get(str(ev.get("id")), {})
        if not ov.get("raid") and not find_raid(ev, raids)[0]:
            unknown.append(describe_event(ev, date_of(ev, event_timezone, warnings)))
            continue
        info.append(
            {
                "ev": ev,
                "raid": raid_of(ev, raids, ov),
                "found_in": "" if ov.get("raid") else find_raid(ev, raids)[1],
                "date": date_of(ev, event_timezone, warnings),
                "night": ov.get("night"),
            }
        )
    if unknown:
        raise UnknownRaidError(unknown)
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
        by_day = {name.lower(): key for key, name in night_keys(cfg).items()}
        week_nights = list(by_day.values())
        for i in info:
            if not i["night"]:
                i["night"] = by_day[i["date"].strftime("%A").lower()]
            title = str(i["ev"].get("title") or i["ev"].get("displayTitle") or "")
            offsets, fits = later_nights(title, i["date"])
            if not fits:
                warnings.append(
                    f"'{title}' starts on {i['date']:%A}, which is not one of the days in its "
                    "title. It counts as two nights in a row from that day."
                )
            first = week_nights.index(i["night"]) if i["night"] in week_nights else 7
            # A night after the weekly reset cannot overlap with this week's raids.
            i["later"] = {week_nights[first + days]: days for days in offsets if first + days < 7}
        all_nights = sorted({*all_nights, *(i["night"] for i in info)})
    else:
        dates = sorted({i["date"] for i in info if not i["night"]})
        if len(dates) > len(all_nights):
            raise RaidHelperError(
                f"Events fall on {len(dates)} different dates but config has {len(all_nights)} nights: "
                + ", ".join(str(d) for d in dates)
            )
        for i in info:
            if not i["night"]:
                i["night"] = all_nights[dates.index(i["date"])]
    seen = {}
    for i in info:
        key = (i["night"], i["raid"])
        if key in seen:
            raise RaidHelperError(
                f"Two events map to {night_name(cfg, i['night'])} / {raids[i['raid']]['name']}: "
                f"'{seen[key]}' and '{i['ev'].get('title')}'. Only one of each raid can run per night."
            )
        seen[key] = i["ev"].get("title")
    signed_up = {
        (str(su["userId"]), str(su.get("name") or ""))
        for i in info
        for su in i["ev"].get("signUps", [])
        if su.get("userId")
    }
    known = dict(sorted(signed_up))
    for i in info:
        i["leaders"] = leaders_of(i["ev"], signed_up)
    if event_sources is not None:
        # Reuse exactly the same mapping as the signup importer, never URL order.
        for i in info:
            ev = i["ev"]
            event_sources[f"{i['night']}_{i['raid']}"] = {
                "event_id": str(ev.get("id") or ""),
                "channel_id": str(ev.get("channelId") or ""),
                "channel_name": str(ev.get("channelName") or "").strip().lstrip("#"),
                "server_id": str(ev.get("serverId") or ev.get("guildId") or ""),
                "title": str(ev.get("title") or ev.get("displayTitle") or ""),
                "date": i["date"].isoformat(),
                **({"start": start_of(ev)} if start_of(ev) is not None else {}),
                **({"later_nights": i["later"]} if i.get("later") else {}),
                **({"leaders": i["leaders"]} if i["leaders"] else {}),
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
            f"  {ev.get('title')!r} -> {'/'.join(night_name(cfg, k) for k in (n, *i.get('later', {})))} "
            f"({i['date']:%a %d-%m-%Y}), {raids[r]['name']}: "
            f"{counts['signed']} signed, {counts['tentative']} tentative, {counts['bench']} bench, "
            f"{counts['absent']} absent"
            + (f", {counts['skipped']} skipped" if counts["skipped"] else "")
            + (f"; raid found in the {i['found_in']}" if i["found_in"] not in ("", "title") else "")
            + "".join(
                f"; {known.get(p['id'], 'someone not signed up')} "
                + ("posted it" if p["why"] == "posted" else "is named as a leader")
                for p in i["leaders"]
            )
        )

    event_keys = {f"{n}_{r}": (n, r) for n in all_nights for r in raids}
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
                    f"{w['name']}: signed up as {cls}/{spec}/{role} on {night_name(cfg, n)} "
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
