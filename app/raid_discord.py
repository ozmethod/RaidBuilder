"""Discord player pings and original, class-colored roster cards."""

import re
from pathlib import Path

import raid_signup_profiles as signup_profiles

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
    """Only use verified Raid-Helper userId provenance or explicit CSV discord_id."""
    ids = {}
    source = result.get("profile_source")
    for row in result.get("planning_rows", []):
        row = {str(k).lower().strip(): str(v or "").strip() for k, v in row.items() if k}
        uid = row.get("player", "")
        if not uid or uid.startswith("gui-extra-") or row.get("hypothetical") == "yes":
            continue
        did = (
            uid
            if source == "raid-helper" and row.get("profile_id_stable") == "yes"
            else row.get("discord_id", "")
            if source == "csv" and signup_profiles.CSV_ENABLED
            else ""
        )
        if re.fullmatch(r"[1-9][0-9]{14,19}", did):
            ids[uid] = did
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


def render_roster_image(raid, week=""):
    """Render the full-resolution roster card in memory."""
    from PIL import Image, ImageDraw, ImageFont

    groups = party_list(raid)
    if raid["cancelled"] or not groups:
        raise ValueError("Select an active raid with assigned parties.")

    def font(size, bold=False):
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

    def fit(text, f, width):
        text = " ".join(str(text).split())
        if d.textlength(text, font=f) <= width:
            return text
        while text and d.textlength(text + "…", font=f) > width:
            text = text[:-1]
        return text + "…"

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
    for i, g in enumerate(groups):
        x = pad + (i % 2) * (cardw + gap)
        y = 152 + (i // 2) * (cardh + gap)
        d.rounded_rectangle(
            (x, y, x + cardw, y + cardh), radius=16, fill="#192737", outline="#33485b", width=2
        )
        d.text((x + 18, y + 14), f"GROUP {g['number']}", font=heading, fill="#b5cee1")
        for j in range(5):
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


def roster_image(raid, path, week=""):
    """Save the same full-resolution image used by preview/copy."""
    render_roster_image(raid, week).save(Path(path), format="PNG")
