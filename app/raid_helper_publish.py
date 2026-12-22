"""Guarded native Raid-Helper publication. No credentials on disk, no automatic retries."""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from raid_helper import SPEC_TO_CLASS

API = "https://raid-helper.xyz/api/v4/"
ID = re.compile(r"[1-9][0-9]{14,19}\Z")
ROLES = {
    "tank": "tank",
    "tanks": "tank",
    "healer": "healer",
    "healers": "healer",
    "melee": "dps",
    "ranged": "dps",
    "dps": "dps",
}
STATUS = {"confirmed", "cancelled", "unconfirmed"}


class PublishError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def snowflake(value, label):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise PublishError(f"Missing or invalid {label}.")
    return value


def transport(method, path, body=None, key=None):
    headers = {"Accept": "application/json", "User-Agent": "raid-group-builder/1.0"}
    if key:
        headers["Authorization"] = key
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        req = Request(API + path, data=data, headers=headers, method=method)
        with build_opener(NoRedirect()).open(req, timeout=20) as response:
            raw = response.read(4_000_001)
            if len(raw) > 4_000_000:
                raise PublishError("Raid-Helper response too large.")
            # POST success may be empty; never parse or log raw errors containing secrets.
            result = json.loads(raw) if raw else None
            if isinstance(result, dict) and (result.get("success") is False or result.get("error")):
                raise PublishError(
                    "Raid-Helper reported failure; check permissions, Premium and the live channel."
                )
            return result
    except HTTPError as e:
        raise PublishError(
            f"Raid-Helper returned HTTP {e.code}. Check event, server API key, permissions, Premium and target channel."
        ) from None
    except PublishError:
        raise
    except (URLError, OSError, TimeoutError, ValueError):
        raise PublishError(
            "Raid-Helper request failed or returned an unreadable response. For a write, check the live composition/channel before trying again."
        ) from None


def credential(key):
    key = key.strip()
    if not key or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise PublishError("Enter the server API key locally (obtained using /apikey).")
    return key


def status(value):
    if value is True:
        return "confirmed"
    if value is False:
        return "unconfirmed"
    return value if isinstance(value, str) and value in STATUS else "unknown"


def slots_by_position(comp):
    slots = comp.get("slots")
    if not isinstance(slots, list):
        raise PublishError("The native composition has no readable slots array.")
    result = {}
    for s in slots:
        if not isinstance(s, dict):
            raise PublishError("Invalid native composition slot.")
        pos = (s.get("groupNumber"), s.get("slotNumber"))
        if any(type(v) is not int or v < 1 for v in pos) or pos in result:
            raise PublishError("Invalid or duplicate native slot coordinates.")
        result[pos] = s
    return result


def native_spec(p, classes):
    # Role-based Forever template uses e.g. Tank/Protection1 for paladins,
    # Healer/Restoration1 for shamans, Tank/Guardian for druids.
    expected = (p["wow_class"].lower(), p["wow_spec"].lower())
    choices = []
    for cls in classes:
        name = cls.get("name", "")
        if ROLES.get(name.lower()) != p["role"]:
            continue
        for spec in cls.get("specs", []):
            name2 = spec.get("name", "")
            if SPEC_TO_CLASS.get(name2.lower()) != expected:
                continue
            if expected == ("druid", "feral") and (
                (p["role"] == "tank") != (name2.lower() == "guardian")
            ):
                continue
            choices.append((name, name2))
    if len(choices) != 1:
        raise PublishError(
            f"No unique native template spec for {p['name']} ({p['wow_class']} / {p['wow_spec']} / {p['role']}). Check the event template; no write performed."
        )
    return choices[0]


def plan(draft, comp):
    event = snowflake(draft["source_event"].get("event_id"), "source event ID")
    if comp.get("id") != event:
        raise PublishError("Composition ID does not match the original signup event.")
    classes = comp.get("classes")
    if not isinstance(classes, list) or not classes:
        raise PublishError("Native comp has no class/spec template.")
    old = slots_by_position(comp)
    previous = {}
    for s in old.values():
        uid = s.get("userId")
        if uid:
            if uid in previous:
                raise PublishError(
                    "Duplicate player ID in native comp; repair it in Raid-Helper first."
                )
            previous[uid] = status(s.get("isConfirmed"))
    groups = []
    slots = []
    seen = set()
    for group in draft["groups"]:
        groups.append(dict(position=group["position"], name=group["name"]))
        for p in group["slots"]:
            uid = snowflake(p.get("discord_user_id"), f"verified Discord ID for {p['name']}")
            if uid in seen:
                raise PublishError("Duplicate rostered Discord ID.")
            seen.add(uid)
            cls, spec = native_spec(p, classes)
            state = previous.get(uid, "unconfirmed")
            if state == "unknown":
                raise PublishError(
                    "Unknown confirmation state; inspect the original composition before synchronizing."
                )
            # The API documents read-side userId but not its write semantics.
            # Include the native observed id/userId fields ONLY in experimental sync.
            # Publication is independently gated on a fresh exact-ID GET.
            name = (
                " ".join(p["name"].split()).replace("@", "＠").replace("<", "‹").replace(">", "›")
            )
            slots.append(
                dict(
                    groupNumber=group["position"],
                    slotNumber=p["slot_number"],
                    name=name,
                    className=cls,
                    specName=spec,
                    userId=uid,
                    id=uid,
                    isConfirmed=state,
                )
            )
    if not slots:
        raise PublishError("No rostered players to publish.")
    return dict(groupCount=len(groups), slotCount=5, groups=groups, slots=slots, dividers=[])


def matches(comp, payload):
    if comp.get("groupCount") != payload["groupCount"] or comp.get("slotCount") != 5:
        return False
    groups = comp.get("groups", [])
    if not isinstance(groups, list):
        return False
    if sorted((g.get("position"), g.get("name")) for g in groups) != sorted(
        (g["position"], g["name"]) for g in payload["groups"]
    ):
        return False
    old = slots_by_position(comp)
    expected = {(s["groupNumber"], s["slotNumber"]): s for s in payload["slots"]}
    return set(old) == set(expected) and all(
        all(old[pos].get(key) == s[key] for key in ("userId", "className", "specName"))
        for pos, s in expected.items()
    )


def signature(comp):
    # Detect an intervening comp edit or changed confirmation before overwriting.
    return json.dumps(
        {
            k: comp.get(k)
            for k in (
                "id",
                "groups",
                "slots",
                "classes",
                "groupCount",
                "slotCount",
                "dividers",
                "title",
                "editPermissions",
            )
        },
        sort_keys=True,
    )


def validate_event(draft, event):
    source = draft["source_event"]
    eid = snowflake(source.get("event_id"), "source event ID")
    channel = snowflake(source.get("channel_id"), "source channel ID")
    if event.get("id") != eid or str(event.get("channelId") or "") != channel:
        raise PublishError(
            "Live event ID or source channel differs from the schedule. Rebuild from current signups."
        )
    server = source.get("server_id")
    if server and str(event.get("serverId") or event.get("guildId") or "") != server:
        raise PublishError("Live event server differs from the schedule.")
    signups = event.get("signUps")
    if not isinstance(signups, list):
        raise PublishError("Live event has no signup data.")
    eligible = {}
    for s in signups:
        raw = str(s.get("specName") or s.get("cSpecName") or "").lower()
        if (
            str(s.get("className") or s.get("cClassName") or "").strip().lower() != "absence"
            and raw in SPEC_TO_CLASS
        ):
            eligible.setdefault(s.get("userId"), set()).add(SPEC_TO_CLASS[raw][0])
    for group in draft["groups"]:
        for p in group["slots"]:
            if p["wow_class"].lower() not in eligible.get(p.get("discord_user_id"), set()):
                raise PublishError(
                    f"{p['name']} no longer has an eligible same-class signup in this event. Rebuild the schedule."
                )


class Publisher:
    def __init__(self, request=transport):
        self.request = request

    def inspect(self, draft):
        eid = snowflake(draft["source_event"].get("event_id"), "source event ID")
        validate_event(draft, self.request("GET", f"events/{eid}"))
        comp = self.request("GET", f"comps/{eid}")
        if not isinstance(comp, dict):
            raise PublishError(
                "No native composition found. Open the event's Composition Tool first."
            )
        payload = plan(draft, comp)
        return dict(comp=comp, payload=payload, matched=matches(comp, payload))

    def synchronize(self, draft, checked, key):
        key = credential(key)
        now = self.inspect(draft)
        if signature(now["comp"]) != signature(checked["comp"]):
            raise PublishError("Live comp changed since your check. Refresh before synchronizing.")
        if now["matched"]:
            return now
        eid = draft["source_event"]["event_id"]
        self.request("PATCH", f"comps/{eid}", now["payload"], key)
        after = self.inspect(draft)
        if not after["matched"]:
            raise PublishError(
                "Composition was updated but Raid-Helper did not preserve exact IDs/groups/specs. NO announcement was posted. Open the native Composition Tool and assign the actual signed players, then Check / refresh again."
            )
        return after

    def publish(self, draft, channel, key):
        key = credential(key)
        channel = snowflake(channel, "destination channel ID")
        now = self.inspect(draft)
        if not now["matched"]:
            raise PublishError(
                "Live composition does not exactly match this roster. No announcement posted. Synchronize or correct it in Raid-Helper first."
            )
        eid = draft["source_event"]["event_id"]
        self.request(
            "POST",
            f"comps/{eid}/announcements",
            {
                "channelId": channel,
                "description": "Please confirm or cancel your attendance using the buttons below.",
                "mentions": "signed",
                "confirmation": "updatingAndConfirming",
            },
            key,
        )
        return now


def confirmation_text(checked):
    slots = checked["comp"]["slots"]
    by_uid = {s.get("userId"): status(s.get("isConfirmed")) for s in slots if s.get("userId")}
    expected = checked["payload"]["slots"]
    lines = [
        f"Live composition: {'exact roster match' if checked['matched'] else 'does not match roster'}."
    ]
    counts = {s: 0 for s in ("confirmed", "cancelled", "unconfirmed", "unknown")}
    for s in expected:
        state = by_uid.get(s["userId"], "unknown")
        counts[state] += 1
        lines.append(f"Group {s['groupNumber']} · {s['name']}: {state.title()}")
    return "\n".join([lines[0], " · ".join(f"{v} {k}" for k, v in counts.items()), *lines[1:]])
