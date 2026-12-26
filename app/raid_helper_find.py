"""Finds a raid week's signup events through Raid-Helper's list of a server's events."""

import json
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from raid_helper import (
    RaidHelperError,
    date_of,
    find_raid,
    load_event,
    lockout_week_start,
)
from raid_helper_publish import API, ID, NoRedirect
from raid_paths import DATA_DIR
from raid_team import atomic_write

SETTINGS_PATH = DATA_DIR / "raid_helper_settings.json"
EVENT_LINK = "https://raid-helper.xyz/event/"
MAX_PAGES = 50
# Raid-Helper allows about 10 requests in 5 seconds.
PAUSE = 0.6


def load_settings(path=None):
    """The server key and ID saved on this computer; empty when missing or damaged."""
    try:
        data = json.loads(Path(path or SETTINGS_PATH).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {key: str(data.get(key) or "").strip() for key in ("api_key", "server_id")}


def save_settings(api_key, server_id, path=None):
    settings = {"api_key": api_key, "server_id": server_id}
    atomic_write(path or SETTINGS_PATH, (json.dumps(settings, indent=2) + "\n").encode("utf-8"))


def check_credentials(api_key, server_id):
    """Both values without surrounding spaces, or an error the officer can act on."""
    api_key, server_id = api_key.strip(), server_id.strip()
    if not api_key or any(not 33 <= ord(c) <= 126 for c in api_key):
        raise RaidHelperError("Enter the server API key. Use /apikey on your Discord server.")
    if not ID.fullmatch(server_id):
        raise RaidHelperError(
            "Enter the Discord server's numeric ID. Right-click the server's name in Discord and "
            "choose Copy Server ID (with Developer Mode on)."
        )
    return api_key, server_id


def server_id_of(result):
    """The Discord server of the loaded events, if they say."""
    for source in ((result or {}).get("event_sources") or {}).values():
        if ID.fullmatch(str(source.get("server_id") or "")):
            return source["server_id"]
    return ""


def fetch_page(server_id, api_key, page):
    """One page of the server's events. The key is sent only to Raid-Helper's own address."""
    request = Request(
        f"{API}servers/{server_id}/events",
        headers={
            "Accept": "application/json",
            "User-Agent": "raid-group-builder/1.0",
            "Authorization": api_key,
            "Page": str(page),
        },
    )
    for attempt in range(3):
        try:
            with build_opener(NoRedirect()).open(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(5)
                continue
            if e.code in (401, 403):
                message = "Raid-Helper refused the API key. Use the server's key (/apikey)."
            elif e.code == 404:
                message = "Raid-Helper does not know this server. Check the server ID and key."
            elif e.code == 429:
                message = "Raid-Helper is busy. Wait a minute and try again."
            else:
                message = f"Raid-Helper answered with error {e.code}. Try again later."
            raise RaidHelperError(message) from None
        except (URLError, OSError, ValueError):
            raise RaidHelperError(
                "Raid-Helper could not be reached or sent an unreadable answer."
            ) from None
    raise AssertionError("unreachable")


def list_events(server_id, api_key, fetch=fetch_page):
    """Every event the server has on Raid-Helper, by ID."""
    events, page = {}, 1
    while page <= MAX_PAGES:
        data = fetch(server_id, api_key, page)
        posted = data.get("postedEvents") if isinstance(data, dict) else None
        if not isinstance(posted, list):
            reason = data.get("reason") or data.get("error") if isinstance(data, dict) else ""
            raise RaidHelperError(
                "Raid-Helper did not send a list of events" + (f": {reason}" if reason else ".")
            )
        before = len(events)
        events.update({str(e["id"]): e for e in posted if isinstance(e, dict) and e.get("id")})
        try:
            pages = int(data.get("pages") or 0)
        except (TypeError, ValueError):
            pages = 0
        # A page that brings nothing new means there is nothing left to read.
        if page >= pages or len(events) == before:
            return list(events.values())
        page += 1
        time.sleep(PAUSE)
    raise RaidHelperError("The server has too many events to go through.")


def current_week(event_timezone):
    """The Tuesday of the raid week that today belongs to."""
    try:
        zone = ZoneInfo(event_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    return lockout_week_start(datetime.now(zone).date())


def week_label(start, current=None):
    end = start + timedelta(days=6)
    note = {0: " (this week)", 7: " (next week)", -7: " (last week)"}.get(
        (start - current).days if current else None, ""
    )
    return f"Tue {start:%b} {start.day} – Mon {end:%b} {end.day}, {end.year}{note}"


def find_week(week, server_id, api_key, cfg, fetch=fetch_page, load=load_event):
    """The server's events in the raid week starting on `week`, in date order.

    Each has id, title, date, channel, signups, raid (type or None), problem (text), and
    suggested: whether it looks like one of the week's raids.
    """
    zone = cfg["raid_helper"].get("event_timezone", "America/New_York")
    wanted = []
    for event in list_events(server_id, api_key, fetch):
        try:
            day = date_of(event, zone)
        except RaidHelperError:
            continue  # no usable date, so it cannot be placed in a week
        if lockout_week_start(day) == week:
            wanted.append((day, event))
    found = []
    for i, (day, event) in enumerate(wanted):
        if i:
            time.sleep(PAUSE)
        problem = ""
        try:
            # The list lacks the description and channel name that can tell the raid.
            event = {**event, **load(event["id"])}
        except RaidHelperError:
            problem = "could not be loaded"
        signups = event.get("signUps")
        found.append(
            {
                "id": str(event["id"]),
                "title": str(event.get("title") or event.get("displayTitle") or ""),
                "date": day,
                "start": str(event.get("startTime") or ""),
                "channel": str(event.get("channelName") or ""),
                "signups": len(signups)
                if isinstance(signups, list)
                else event.get("signUpCount") or 0,
                "raid": find_raid(event, cfg["raids"])[0],
                "problem": problem,
            }
        )
    found.sort(key=lambda e: (e["date"], e["start"], e["title"]))
    taken = set()
    for event in found:
        slot = event["date"], event["raid"]
        event["suggested"] = bool(event["raid"] and not event["problem"] and slot not in taken)
        if event["raid"] and slot in taken:
            event["problem"] = event["problem"] or "same raid and day as another event"
        elif event["suggested"]:
            taken.add(slot)
    return found


def conflict(events):
    """Why these events cannot be used together, or ''."""
    counts = Counter((e["date"], e["raid"]) for e in events if e["raid"])
    if any(count > 1 for count in counts.values()):
        return "Two ticked events are the same raid on the same day. Untick one of them."
    return ""
