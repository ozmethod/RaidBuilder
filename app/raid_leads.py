"""Who leads a raid, according to its signup: who posted it and who it names as a leader."""

from __future__ import annotations

import re
import unicodedata

USER_ID = re.compile(r"\d{17,20}")
MENTION = re.compile(r"<@!?(\d{17,20})>")
SEPARATOR = r"\s*[:=(\u2013\u2014-]+\s*"
LEAD = r"(?:lead(?:er)?s?|rls?)"
# "Raid leader: Ana", "RL - Ana", "Led by Ana". The word before decides what is being led.
LABEL = re.compile(
    rf"(?:\b(?P<what>[a-z]+)[\s-]+)?\b(?:{LEAD}|(?:led|run|hosted)\s+by)\b"
    rf"(?P<by>\s+(?:is|are|by)\b)?(?P<separator>{SEPARATOR})?",
    re.I,
)
# "Ana (RL)", "Ana - raid lead", "Ana is leading", "Ana will be raid leading".
AFTER_NAME = re.compile(
    rf"(?:\s*[(\u2013\u2014-]\s*|\s+(?:is|will|will\s+be)\s+(?:our\s+|the\s+|your\s+)?)"
    rf"(?:co-?)?(?:raid[\s-]*)?(?:{LEAD}|leading)\b(?!\s+(?:tank|heal|dps))",
    re.I,
)
# Leading the tanks or handing out loot is not leading the raid.
OTHER_LEADS = {
    *("tank", "tanks", "tanking", "heal", "heals", "healer", "healers", "healing"),
    *("dps", "melee", "ranged", "caster", "casters", "loot", "guild", "class", "no", "not"),
}
LISTED = re.compile(r"\s*(?:,|/|&|\+|\band\b)\s*", re.I)


def plain(text):
    """The text with emoji turned into spaces."""
    return "".join(
        " "
        if c in "\ufe0f\u200d" or unicodedata.category(c) in ("So", "Sk") and ord(c) > 127
        else c
        for c in text
    )


def clean(text):
    """The text without Discord formatting, keeping mentions."""
    text = plain(re.sub(r"<a?:\w+:\d+>|:\w+:", " ", str(text or "")))
    return re.sub(r"\*+|__|~~|`+|\|\||^[\s>#\u2022-]+", "", text, flags=re.M)


class Names:
    """Finds signed-up players by the name written in a signup's text."""

    def __init__(self, people):
        found = {}
        for uid, name in people:
            full = plain(str(name or "")).strip()
            # "Ana / Banana" and "Ana (Tuesday)" are usually just called Ana.
            first = re.split(r"\s*[/|(\\]|\s+-\s+", full)[0].strip()
            for key in {full.casefold(), first.casefold()}:
                if len(key) >= 2:
                    found.setdefault(key, {})[uid] = full
        # A name that two people share does not say who is meant.
        self.ids = {k: next(iter(v)) for k, v in found.items() if len(v) == 1}
        keys = sorted(found, key=len, reverse=True)
        self.pattern = (
            re.compile(rf"@?(?<!\w)({'|'.join(map(re.escape, keys))})(?!\w)", re.I)
            if keys
            else None
        )
        self.written = {}
        for people_named in found.values():
            for uid, full in people_named.items():
                self.written[uid] = full

    def at_start(self, text, strict):
        """(user ID or None, the rest of the text) for the person the text starts with."""
        match = MENTION.match(text)
        if match:
            return match[1], text[match.end() :]
        match = self.pattern.match(text) if self.pattern else None
        if not match:
            return None, text
        uid = self.ids.get(match[1].casefold())
        # In a sentence ("the raid lead will post loot") only the exact spelling is a name.
        if strict and uid and not self.written[uid].startswith(match[1]):
            return None, text
        return uid, text[match.end() :]

    def listed(self, text, strict=False):
        """The people in "Ana, Ben (tank) and Cy", stopping where the list ends."""
        ids = []
        text = text.lstrip(" (")
        while text:
            uid, rest = self.at_start(text, strict)
            if uid is None:
                break
            ids.append(uid)
            rest = re.sub(r"^\s*\([^)]*\)", "", rest)
            separator = LISTED.match(rest)
            if not separator:
                break
            text = rest[separator.end() :]
        return ids

    def everywhere(self, line):
        """(user ID, where the name ends) for every person in the line."""
        for match in MENTION.finditer(line):
            yield match[1], match.end()
        for match in self.pattern.finditer(line) if self.pattern else ():
            uid = self.ids.get(match[1].casefold())
            if uid and self.written[uid].startswith(match[1]):
                yield uid, match.end()


def named_leaders(text, names):
    """User IDs of the people the text calls a raid leader."""
    found = []
    lines = [line.strip() for line in clean(text).splitlines() if line.strip()]
    for i, line in enumerate(lines):
        for label in LABEL.finditer(line):
            if (label["what"] or "").lower() in OTHER_LEADS:
                continue
            rest = line[label.end() :].strip()
            if rest:
                found += names.listed(rest, strict=not label["separator"])
            elif label.start() == 0:
                # "Raid leaders:" with one name on each of the next lines.
                for following in lines[i + 1 :]:
                    listed = names.listed(following)
                    if not listed:
                        break
                    found += listed
        found += [uid for uid, end in names.everywhere(line) if AFTER_NAME.match(line, end)]
    return found


def people_in(value, names):
    """User IDs in a Raid-Helper field: an ID, a name, a record, or a list of any of them."""
    if isinstance(value, dict):
        for key in ("id", "userId", "leaderId", "name"):
            if value.get(key):
                return people_in(value[key], names)
        return []
    if isinstance(value, (list, tuple)):
        return [uid for item in value for uid in people_in(item, names)]
    text = str(value or "").strip()
    return USER_ID.findall(text) or names.listed(text)


def leaders_of(event, people):
    """[{"id", "why"}] for one signup. `people` are the (user ID, name) pairs of the week."""
    names = Names(people)
    found = {}
    posted = [
        *people_in(event.get("leaderId") or event.get("leaderName"), names),
        *people_in(event.get("creator"), names),
    ]
    called = people_in(event.get("coLeaders"), names)
    for field in ("title", "displayTitle", "description"):
        called += named_leaders(event.get(field), names)
    for why, ids in (("posted", posted), ("named", called)):
        for uid in ids:
            found.setdefault(uid, why)
    return [{"id": uid, "why": why} for uid, why in found.items()]


def detected(event_sources):
    """{user ID: why they count as a raid lead} over all of the week's signups."""
    reasons = {}
    for _, source in sorted((event_sources or {}).items()):
        title = str(source.get("title") or "a raid")
        for leader in source.get("leaders") or ():
            text = (
                f'Posted the signup "{title}"'
                if leader.get("why") == "posted"
                else f'Named as a leader in the signup "{title}"'
            )
            reasons.setdefault(str(leader.get("id")), text)
    return reasons
