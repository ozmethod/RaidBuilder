"""Discord player pings and original, class-colored roster cards."""

import re
from functools import partial
from pathlib import Path

from raid_reporting import empty_text, open_seats
from raid_types import base_name

ROLE_LABELS = {"tank": "Tank", "healer": "Healer", "dps": "DPS"}
CLASS_COLORS = {
    "warrior": "#c79c6e",
    "paladin": "#f58cba",
    "druid": "#ff9f35",
    "priest": "#eeeeee",
    "shaman": "#409bff",
    "mage": "#64d8ed",
    "warlock": "#ad91e5",
    "hunter": "#abd473",
    "rogue": "#fff569",
}
LIMIT = 2000


def discord_ids(result):
    """{player id: Discord ID} for signups with a verified Raid-Helper user ID only."""
    ids = {}
    if result.get("profile_source") != "raid-helper":
        return ids
    for row in result.get("planning_rows", []):
        row = {str(k).lower().strip(): str(v or "").strip() for k, v in row.items() if k}
        uid = row.get("player", "")
        if not uid or uid.startswith("gui-extra-") or row.get("hypothetical") == "yes":
            continue
        if row.get("profile_id_stable") == "yes" and re.fullmatch(r"[1-9][0-9]{14,19}", uid):
            ids[uid] = uid
    return ids


def units(s):
    return len(s.encode("utf-16-le")) // 2


def party_list(raid):
    return sorted(raid.get("groups", []), key=lambda g: g["number"])


def messages(result, raid):
    """Return only verified roster mentions, once per Discord ID.

    An active raid without verified IDs still has one empty message so the
    image can be selected and copied. Never substitute unverified names.
    """
    if raid["cancelled"]:
        return []
    ids = discord_ids(result)
    mentions = dict.fromkeys(
        f"<@{ids[p['player_id']]}>" for p in raid["members"] if p["player_id"] in ids
    )
    chunks = []
    body = ""
    for mention in mentions:
        candidate = f"{body} {mention}" if body else mention
        if units(candidate) > LIMIT:
            chunks.append(body)
            body = mention
        else:
            body = candidate
    return [*chunks, body]


def font(size, bold=False):
    from PIL import ImageFont

    choices = [
        "segoeuib.ttf" if bold else "segoeui.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
    ]
    for name in choices:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def fitted(d, text, f, width):
    """The text on one line, shortened to the width."""
    text = " ".join(str(text).split())
    if d.textlength(text, font=f) <= width:
        return text
    while text and d.textlength(text + "…", font=f) > width:
        text = text[:-1]
    return text + "…"


def render_roster_image(raid, week=""):
    """Render the full-resolution roster card in memory."""
    from PIL import Image, ImageDraw

    groups = party_list(raid)
    if raid["cancelled"] or not groups:
        raise ValueError("Select an active raid with assigned parties.")
    empty = open_seats(raid)
    # A party with nobody in it is still part of the raid.
    groups += [
        dict(number=party, members=[])
        for party in empty
        if party not in {g["number"] for g in groups}
    ]
    groups.sort(key=lambda g: g["number"])

    big = font(39, True)
    subtitle = font(21)
    heading = font(23, True)
    namefont = font(22, True)
    detail = font(17)
    W = 1220
    pad = 36
    gap = 20
    cardw = (W - 2 * pad - gap) // 2
    cardh = 320
    H = 152 + ((len(groups) + 1) // 2) * (cardh + gap) + 44
    im = Image.new("RGB", (W, H), "#101924")
    d = ImageDraw.Draw(im)
    fit = partial(fitted, d)

    d.text((pad, 26), fit(raid["name"], big, W - 2 * pad), font=big, fill="#f3f6fa")
    d.text(
        (pad, 76),
        fit(raid["night"] + (f"  |  {week}" if week else ""), subtitle, W - 2 * pad),
        font=subtitle,
        fill="#a7bdcf",
    )
    roles = raid.get("roles", {})
    line = f"{len(raid['members'])}/{raid['size']} players   •   {roles.get('tank', 0)} tanks   •   {roles.get('healer', 0)} healers   •   {roles.get('dps', 0)} DPS"
    d.text((pad, 110), line, font=subtitle, fill="#e2e9ef")
    if empty:
        d.text(
            (pad + d.textlength(line, font=subtitle), 110),
            f"   •   {empty_text(raid)}",
            font=subtitle,
            fill="#facc73",
        )
    for i, g in enumerate(groups):
        x = pad + (i % 2) * (cardw + gap)
        y = 152 + (i // 2) * (cardh + gap)
        d.rounded_rectangle(
            (x, y, x + cardw, y + cardh), radius=16, fill="#192737", outline="#33485b", width=2
        )
        d.text((x + 18, y + 14), f"GROUP {g['number']}", font=heading, fill="#b5cee1")
        for j in range(5):
            if j >= len(g["members"]) + empty.get(g["number"], 0):
                break  # the raid has no more seats than this
            yy = y + 51 + j * 51
            d.rounded_rectangle((x + 12, yy, x + cardw - 12, yy + 45), radius=7, fill="#243548")
            if j >= len(g["members"]):
                d.text((x + 25, yy + 10), "Open seat", font=detail, fill="#90a4b7")
                continue
            p = g["members"][j]
            color = CLASS_COLORS.get(p["cls"].lower(), "#f2f4f7")
            d.rounded_rectangle((x + 18, yy + 8, x + 24, yy + 37), radius=3, fill=color)
            d.text(
                (x + 35, yy + 1), fit(p["name"], namefont, cardw - 140), font=namefont, fill=color
            )
            d.text(
                (x + 35, yy + 25),
                fit(f"{p['cls']} / {p['spec']}", detail, cardw - 140),
                font=detail,
                fill="#c3d2df",
            )
            lab = ROLE_LABELS.get(p["role"], p["role"].title())
            d.text(
                (x + cardw - 22 - d.textlength(lab, font=detail), yy + 13),
                lab,
                font=detail,
                fill="#f3f6fa",
            )
    return im


def left_out(result, profiles):
    """Who is missing from the week's raids: (signed up but not rostered, no signup).

    `profiles` are the saved player profiles by Discord ID. Someone counts for the second
    list if any raid's Warcraft Logs parse is on file for them and they appear in none of
    the week's signups: marking absent for one raid is an answer too. PUGs are never listed.
    """
    rows = {
        str(r.get("player", "")).strip().casefold()
        for r in result.get("planning_rows", [])
        if r.get("hypothetical") != "yes"
    }
    seated = {
        m["player_id"].casefold()
        for r in result["rosters"]
        if not r["cancelled"]
        for m in r["members"]
    }
    nights = result.get("night_names", {})
    unrostered = []
    for p in result.get("players", []):
        uid = p["player_id"].casefold()
        if uid not in rows:
            continue
        signups = p.get("signups", [])
        if not signups or uid in seated:
            continue
        raids = [
            f"{str(nights.get(s['night_key'], s['night_key']))[:3]} "
            + base_name(result["raid_rules"][s["raid_type"]]).split()[0]
            for s in signups
        ]
        states = {str(s.get("status", "")) for s in signups}
        state = states.pop() if len(states) == 1 else ""
        unrostered.append(
            dict(
                name=p["name"],
                cls=signups[0]["cls"],
                detail=", ".join(dict.fromkeys(raids)),
                tag=state.title() if state in ("tentative", "bench", "late") else "",
            )
        )
    no_signup = []
    for uid, profile in profiles.items():
        parses = [
            r["target"]
            for r in profile.get("wcl_records", [])
            if (r.get("score") or {}).get("status") == "ok"
        ]
        if not parses or uid.casefold() in rows:
            continue
        no_signup.append(
            dict(
                name=profile.get("label") or profile.get("last_name") or uid,
                cls=parses[0]["class"],
                detail=f"{parses[0]['class']} / {parses[0]['spec']}".title(),
                tag="",
            )
        )

    def by_name(person):
        return person["name"].casefold()

    return sorted(unrostered, key=by_name), sorted(no_signup, key=by_name)


def render_people_image(title, note, people):
    """A card in the style of the rosters that lists people in two columns."""
    from PIL import Image, ImageDraw

    pad, gap, step, W = 36, 20, 51, 1220
    column = (W - 2 * pad - gap) // 2
    rows = -(-len(people) // 2)
    im = Image.new("RGB", (W, 152 + rows * step + 24 + 44), "#101924")
    d = ImageDraw.Draw(im)
    small, namefont = font(17), font(22, True)
    d.text((pad, 26), f"{title} ({len(people)})", font=font(39, True), fill="#f3f6fa")
    d.text((pad, 76), fitted(d, note, font(21), W - 2 * pad), font=font(21), fill="#a7bdcf")
    d.rounded_rectangle(
        (pad, 122, W - pad, 122 + rows * step + 24),
        radius=16,
        fill="#192737",
        outline="#33485b",
        width=2,
    )
    for i, person in enumerate(people):
        # Read down the first column, then the second.
        x = pad + (i // rows) * (column + gap)
        y = 135 + (i % rows) * step
        color = CLASS_COLORS.get(person["cls"].lower(), "#f2f4f7")
        d.rounded_rectangle((x + 12, y, x + column - 12, y + 45), radius=7, fill="#243548")
        d.rounded_rectangle((x + 18, y + 8, x + 24, y + 37), radius=3, fill=color)
        room = column - 140
        d.text(
            (x + 35, y + 1), fitted(d, person["name"], namefont, room), font=namefont, fill=color
        )
        d.text(
            (x + 35, y + 25), fitted(d, person["detail"], small, room), font=small, fill="#c3d2df"
        )
        tag = person["tag"]
        d.text(
            (x + column - 24 - d.textlength(tag, font=small), y + 13),
            tag,
            font=small,
            fill="#facc73",
        )
    return im


def people_cards(unrostered, no_signup):
    """The cards for the all-raids image; a list with nobody in it gets none."""
    cards = []
    if unrostered:
        note = "Signed up this week, but not in any raid"
        cards.append(render_people_image("Not rostered", note, unrostered))
    if no_signup:
        note = "Raided before (parse on file), no signup or absence this week"
        cards.append(render_people_image("Did not sign up", note, no_signup))
    return cards


def _columns(sizes, count):
    """(x column, y) for each card, always adding to the shortest column, and the height."""
    heights, spots = [0] * count, []
    for _, h in sizes:
        column = heights.index(min(heights))
        spots.append((column, heights[column]))
        heights[column] += h
    return spots, max(heights)


def render_all_rosters(raids, week="", missing=((), ())):
    """One image with the roster card of every scheduled raid, in schedule order.

    `missing` is what left_out() returns; those lists follow the raids.
    """
    from PIL import Image

    cards = [render_roster_image(r, week) for r in raids if r["members"] and not r["cancelled"]]
    if not cards:
        raise ValueError("There is no scheduled raid to show.")
    cards += people_cards(*missing)
    sizes = [card.size for card in cards]
    width = max(w for w, _ in sizes)

    def shape(count):
        """How far this many columns is from a picture that reads well in Discord (4:3)."""
        ratio = count * width / _columns(sizes, count)[1]
        return max(ratio / (4 / 3), (4 / 3) / ratio)

    count = min(range(1, len(cards) + 1), key=shape)
    spots, height = _columns(sizes, count)
    # The cards bring their own margins, so they can sit edge to edge.
    image = Image.new("RGB", (count * width, height), "#101924")
    for card, (column, y) in zip(cards, spots, strict=True):
        image.paste(card, (column * width, y))
    return image


def roster_image(raid, path, week=""):
    """Save the same full-resolution image used by preview/copy."""
    render_roster_image(raid, week).save(Path(path), format="PNG")
