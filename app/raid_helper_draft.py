"""Build a local combined preview for native publication or manual export."""

from collections import Counter

from raid_discord import discord_ids

DRAFT_FORMAT = "raid-builder-raid-helper-draft-v1"


def drafts(result):
    """One local combined draft for each (night, raid type) signup pool."""
    pools = {}
    for raid in result.get("rosters", []):
        if not raid["cancelled"] and raid.get("members"):
            pools.setdefault((raid["night_key"], raid["raid_type"]), []).append(raid)
    ids = discord_ids(result)
    sources = result.get("event_sources", {})
    output = []
    for (night, raid_type), raids in pools.items():
        raids = sorted(raids, key=lambda r: r["run"])
        event = sources.get(f"{night}_{raid_type}", {})
        groups = []
        seen = set()
        seen_discord = set()
        warnings = []
        for raid in raids:
            members = {p["player_id"] for p in raid["members"]}
            party_members = Counter(p["player_id"] for g in raid["groups"] for p in g["members"])
            if (
                members != set(party_members)
                or any(n != 1 for n in party_members.values())
                or len(members) != len(raid["members"])
            ):
                raise ValueError(f"{raid['name']}: party membership does not match the roster.")
            parties = {g["number"]: g["members"] for g in raid["groups"]}
            count = (raid["size"] + 4) // 5
            if any(n < 1 or n > count for n in parties) or len(parties) != len(raid["groups"]):
                raise ValueError(f"{raid['name']}: invalid party numbers.")
            for party in range(1, count + 1):
                position = len(groups) + 1
                ps = parties.get(party, [])
                if len(ps) > 5:
                    raise ValueError("Party exceeds five slots.")
                slots = []
                for i, p in enumerate(ps, 1):
                    pid = p["player_id"]
                    did = ids.get(pid)
                    if pid in seen or (did and did in seen_discord):
                        raise ValueError(
                            "A player appears twice in the same combined announcement."
                        )
                    seen.add(pid)
                    if p.get("signup_status") == "unsigned":
                        warnings.append(
                            f"{p['name']}: manual assignment without a signup. Native publishing requires an eligible live signup; use the image/pings export or have the player sign up."
                        )
                    if did:
                        seen_discord.add(did)
                    else:
                        warnings.append(
                            f"{p['name']}: no verified Discord identity; cannot ping or confirm this player."
                        )
                    slots.append(
                        dict(
                            slot_number=i,
                            player_id=pid,
                            discord_user_id=did,
                            name=p["name"],
                            wow_class=p["cls"],
                            wow_spec=p["spec"],
                            role=p["role"],
                            dps_style=p.get("dps_style"),
                            offspec=p.get("offspec", False),
                        )
                    )
                groups.append(
                    dict(
                        position=position,
                        raid_run=raid["run"],
                        party_number=party,
                        name=f"Raid {raid['run']} · Group {party}"
                        if len(raids) > 1
                        else f"Group {party}",
                        open_seats=5 - len(slots),
                        slots=slots,
                    )
                )
        if not event.get("event_id"):
            warnings.append(
                "No source Raid-Helper event ID available; choose a target event later."
            )
        if not event.get("channel_id"):
            warnings.append("No source channel ID available; choose a destination channel later.")
        title = event.get("title") or raids[0]["name"].split(" - Raid ")[0]
        output.append(
            dict(
                format=DRAFT_FORMAT,
                local_only=True,
                night_key=night,
                night=raids[0]["night"],
                raid_type=raid_type,
                title=title,
                source_event=dict(event),
                raid_count=len(raids),
                group_count=len(groups),
                slot_count=5,
                groups=groups,
                player_count=len(seen),
                warnings=warnings,
                announcement_preferences=dict(
                    mentions="signed", confirmation="updatingAndConfirming"
                ),
                integration_status="Local preview; use live composition verification before publishing.",
            )
        )
    return output


def channel_label(event):
    """'#channel-name' of a source event, its numeric ID if the name is unknown, or ''."""
    if not event.get("channel_id"):
        return ""
    name = event.get("channel_name")
    return f"#{name}" if name else event["channel_id"]


def preview_text(draft):
    event = draft["source_event"]
    lines = [
        f"{draft['night']} — {draft['title']}",
        f"{draft['raid_count']} raid(s) · {draft['group_count']} groups · {draft['player_count']} players",
        f"Source event: {event.get('event_id') or 'Not available'}",
        f"Source channel: {channel_label(event) or 'Not available'}",
        "Planned announcement: ping rostered players and allow Confirm / Cancel.",
        "",
    ]
    for group in draft["groups"]:
        lines.append(group["name"])
        for p in group["slots"]:
            lines.append(
                f"  {p['slot_number']}. {p['name']} — {p['role'].title()} · {p['wow_class']} / {p['wow_spec']}"
                + (" [no Discord ID]" if not p["discord_user_id"] else "")
            )
        if group["open_seats"]:
            lines.append(f"  {group['open_seats']} open seat(s)")
        lines.append("")
    if draft["warnings"]:
        lines.extend(["Review before publishing:", *draft["warnings"]])
    return "\n".join(lines)
