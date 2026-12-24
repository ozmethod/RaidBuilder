"""Read-only, raid-night-centered projections of exported attendance history."""

from datetime import date, timedelta


def week_label(week):
    start = date.fromisoformat(week)
    end = start + timedelta(days=6)
    return f"{start:%b %d, %Y} – {end:%b %d, %Y}"


def running_raids(snapshot):
    """Cancelled and incomplete drafts have never been attendance events."""
    return [
        raid
        for raid in snapshot["raids"]
        if not raid["cancelled"]
        and not raid.get("incomplete", False)
        and raid["rostered_count"] > 0
    ]


def visible_weeks(history):
    return sorted(
        (week for week, snapshot in history["weeks"].items() if running_raids(snapshot)),
        reverse=True,
    )


def week_raids(history, week):
    """List running raid instances and event-specific bench/lockout information.

    Multiple raids on the same event share the event's bench; the same person
    is never counted as benched simply because they ran a different instance.
    """
    snapshot = history["weeks"][week]
    players = snapshot["players"]
    raids = running_raids(snapshot)
    by_night, by_type = {}, {}
    for raid in raids:
        n, t = raid["night_key"], raid["raid_type"]
        for uid in raid["attendee_ids"]:
            by_night[uid, n] = raid
            by_type[uid, t] = raid

    def event_date(raid):
        n, t = raid["night_key"], raid["raid_type"]
        source = snapshot["events"].get(f"{n}_{t}", {})
        day = source.get("date", "")
        if day:
            date.fromisoformat(day)
        return day

    def label(raid):
        name = raid["name"]
        if str(raid["raid_type"]) == "10" and "raid " not in name.casefold():
            name += f" — Raid {raid['run']}"
        return name

    def player_name(uid):
        return players.get(uid, {}).get("name", uid)

    output = []
    for raid in sorted(
        raids, key=lambda r: (event_date(r), r["night_key"], r["raid_type"], r["run"])
    ):
        n, t = raid["night_key"], raid["raid_type"]
        roster = set(raid["attendee_ids"])
        details = raid.get("roster_details", {})
        members = []
        for uid in roster:
            detail = details.get(uid, {})
            members.append(
                {
                    "player_id": uid,
                    "name": detail.get("name") or player_name(uid),
                    "party": detail.get("party"),
                    "role": detail.get("role", ""),
                    "class": detail.get("class", ""),
                    "spec": detail.get("spec", ""),
                }
            )
        members.sort(
            key=lambda member: (
                member["party"] is None,
                member["party"] or 0,
                member["name"].casefold(),
            )
        )
        bench, elsewhere = [], []
        for uid, person in players.items():
            if uid in roster:
                continue
            signup = next(
                (s for s in person["signups"] if (s["night_key"], s["raid_type"]) == (n, t)),
                None,
            )
            if signup is None:
                continue
            other = by_night.get((uid, n)) or by_type.get((uid, t))
            entry = {"name": player_name(uid), "status": signup["status"]}
            if other is not None:
                day = event_date(other)
                entry["assignment"] = label(other) + (
                    f" ({day})" if other["night_key"] != n and day else ""
                )
                elsewhere.append(entry)
            else:
                bench.append(entry)
        for entries in (bench, elsewhere):
            entries.sort(key=lambda entry: entry["name"].casefold())
        output.append(
            {
                "date": event_date(raid),
                "night_key": n,
                "name": label(raid),
                "raid_type": t,
                "run": raid["run"],
                "size": raid["size"],
                "rostered_count": raid["rostered_count"],
                "untracked_count": raid.get("untracked_count", 0),
                "members": members,
                "bench": bench,
                "elsewhere": elsewhere,
            }
        )
    return output


def week_unrostered(history, week):
    """Players who signed up for something this week but sit in no running raid all week.

    Returns [{"name", "status", "raids"}] sorted by name. Anyone rostered in any
    raid on any night of the week is left out, even if benched for another raid.
    Tentative signups are ignored: someone who was only tentative is not listed.
    """
    snapshot = history["weeks"][week]
    raids = running_raids(snapshot)
    if not raids:
        return []
    rostered = {uid for raid in raids for uid in raid["attendee_ids"]}
    output = []
    for uid, person in snapshot["players"].items():
        # A tentative signup never counts as being left out of that raid.
        signups = [s for s in person["signups"] if str(s["status"]).casefold() != "tentative"]
        if uid in rostered or not signups:
            continue
        output.append(
            {
                "name": person.get("name", uid),
                "status": signups[0]["status"],
                "raids": ", ".join(sorted({f"{s['raid_type']}-man" for s in signups})),
            }
        )
    output.sort(key=lambda entry: entry["name"].casefold())
    return output


def week_single_raid(history, week):
    """Players who were rostered in exactly one raid all week, with that raid.

    Returns [{"name", "raid", "date"}] sorted by name.
    """
    seen = {}  # by player ID: two people can share a character name
    for raid in week_raids(history, week):
        for member in raid["members"]:
            seen.setdefault(member["player_id"], []).append((member["name"], raid))
    output = [
        {"name": entries[0][0], "raid": entries[0][1]["name"], "date": entries[0][1]["date"]}
        for entries in seen.values()
        if len(entries) == 1
    ]
    output.sort(key=lambda entry: entry["name"].casefold())
    return output
