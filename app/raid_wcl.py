"""On-demand Warcraft Logs Forever public character rankings. No scheduler I/O."""

import base64
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.fernet import Fernet, InvalidToken
from raid_paths import DEV_DIR, migrate_local_file
from raid_paths import ROOT as APP_ROOT
from raid_signup_profiles import ROLE_ALIASES, SIGNED, canonical_spec, normalize_hunter_profiles

REQUEST_TIMEOUT_SECONDS = 20
LOOKUP_WATCHDOG_SECONDS = 45
RECENT_PARSE_SECONDS = 24 * 60 * 60
METADATA_CACHE_SECONDS = 3600
REPORT_CACHE_SECONDS = 600
NEGATIVE_CACHE_SECONDS = 300

TOKEN_URL = "https://www.warcraftlogs.com/oauth/token"
# Forever character pages use the Forever host, but the documented public
# GraphQL service for Forever is on the main Warcraft Logs host.
API_URL = "https://www.warcraftlogs.com/api/v2/client"
ZONES = {
    "10": (3003, 10, "Barrow Deeps"),
    "20": (3002, 20, "Hyjal Summit"),
    # Always the 40-player ranking, also when Onyxia is run as splits.
    "40": (3001, 40, "Onyxia"),
}
REPORT_ZONES = {z[0] for z in ZONES.values()}
# WCL's own gameData.classes IDs, NOT Blizzard's in-game class IDs.
CLASS_IDS = dict(
    druid=2, hunter=3, mage=4, paladin=6, priest=7, rogue=8, shaman=9, warlock=10, warrior=11
)
ROLES = {"tank": "Tank", "healer": "Healer", "dps": "DPS"}
TARGET_FIELDS = ("signup_name", "class", "spec", "role", "raid_type")

CREDENTIALS_FILE = "wcl_credentials.json"
CREDENTIALS_TEST_MARKER = "dev_wcl_credentials.enabled"
# Deliberately shared by all installations. This only prevents casual
# inspection, not decryption by someone with access to the application.
# Keep it stable across updates so previous credential files remain readable.
CREDENTIALS_FORMAT = "fernet-v1"
CREDENTIALS_KEY = b"TrgZvtOlxfR8-d2Lm4zMNmT6jMDpQ9VwGBjU4oxP_aw="


def local_credentials_enabled(root=APP_ROOT):
    """Only the private test package ships the explicit opt-in marker."""
    marker = Path(root) / "dev" / CREDENTIALS_TEST_MARKER
    # A packaged build carries the marker inside the executable instead of next to it.
    return marker.is_file() or (
        Path(root) == APP_ROOT and (DEV_DIR / CREDENTIALS_TEST_MARKER).is_file()
    )


def load_local_credentials(root=APP_ROOT, environ=None):
    """Return (client ID, secret, nonfatal warning). No network calls; migrate old local credentials if needed."""
    env = os.environ if environ is None else environ
    fallback = (env.get("WCL_CLIENT_ID", ""), env.get("WCL_CLIENT_SECRET", ""), "")
    if not local_credentials_enabled(root):
        return fallback
    try:
        path = migrate_local_file(CREDENTIALS_FILE, root)
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return fallback
    except (OSError, UnicodeError):
        return "", "", "Could not read wcl_credentials.json. Enter credentials and save again."
    if not raw.strip():
        return "", "", ""
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
        encrypted = "format" in data or "encrypted_credentials" in data
        if encrypted:
            if data.get("format") != CREDENTIALS_FORMAT:
                raise ValueError
            token = data.get("encrypted_credentials")
            if not isinstance(token, str):
                raise ValueError
            data = json.loads(Fernet(CREDENTIALS_KEY).decrypt(token.encode("ascii")))
            if not isinstance(data, dict) or set(data) != {"client_id", "client_secret"}:
                raise ValueError
        values = [data.get(k, "") for k in ("client_id", "client_secret")]
        if not all(isinstance(v, str) for v in values):
            raise ValueError
        warning = (
            "Existing credentials are unencrypted. Click Save credentials to encrypt them."
            if not encrypted and any(values)
            else ""
        )
        return values[0], values[1], warning
    except (ValueError, TypeError, InvalidToken):
        return "", "", "Malformed wcl_credentials.json. Enter credentials and save to replace it."


def save_local_credentials(client_id, client_secret, root=APP_ROOT):
    """Explicit encrypted save, with atomic replacement and no partial file."""
    if not local_credentials_enabled(root):
        raise ValueError(
            "Local credential saving is available only in the private testing version."
        )
    if not isinstance(client_id, str) or not isinstance(client_secret, str):
        raise ValueError("Credentials must be text.")
    payload = json.dumps(
        dict(client_id=client_id, client_secret=client_secret), ensure_ascii=False
    ).encode("utf-8")
    token = Fernet(CREDENTIALS_KEY).encrypt(payload).decode("ascii")
    root = Path(root) / "data"
    root.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=root,
            prefix=".wcl_credentials.",
            suffix=".tmp",
            delete=False,
        ) as f:
            temp = Path(f.name)
            json.dump(
                dict(format=CREDENTIALS_FORMAT, encrypted_credentials=token),
                f,
                ensure_ascii=False,
                indent=2,
            )
            f.write("\n")
        os.replace(temp, root / CREDENTIALS_FILE)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class WCLError(ValueError):
    def __init__(self, message, stop=False):
        super().__init__(message)
        self.stop = stop


class WCLQuotaError(WCLError):
    def __init__(self, message):
        super().__init__(message, True)


def is_quota_error(message):
    text = str(message).casefold()
    return any(x in text for x in ("quota", "rate limit", "points limit", "too many requests")) or (
        "points" in text
        and any(
            x in text
            for x in (
                "no database points",
                "no application points",
                "no user points",
                "no points remaining",
                "remaining",
                "exhausted",
                "insufficient",
                "not enough",
                "limit reached",
                "limit exceeded",
                "ran out",
            )
        )
    )


class WCLRequestCache:
    """Bounded, thread-safe session cache. Only successful responses are saved."""

    def __init__(self, limit=256, clock=time.monotonic):
        self._items = OrderedDict()
        self._limit = limit
        self._clock = clock
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            expires, value = entry
            if self._clock() >= expires:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return deepcopy(value)

    def put(self, key, value, ttl):
        with self._lock:
            self._items[key] = (self._clock() + ttl, deepcopy(value))
            self._items.move_to_end(key)
            while len(self._items) > self._limit:
                self._items.popitem(last=False)


def recent_parse(score, target, now=None):
    """Recognize only verified, successfully retrieved scores within the 24-hour window."""
    if not isinstance(score, dict) or score.get("verified_class") != target["class"]:
        return False
    try:
        score = validate_score(score, target)
        age = (
            (now or datetime.now(timezone.utc)) - datetime.fromisoformat(score["updated_at"])
        ).total_seconds()
        return 0 <= age < RECENT_PARSE_SECONDS
    except (ValueError, TypeError, KeyError):
        return False


def character_id(value):
    """Only numeric IDs or canonical Forever character ID URLs; never fetch supplied URLs."""
    value = str(value).strip()
    if not re.fullmatch(r"[0-9]+", value):
        url = urlsplit(value)
        match = re.fullmatch(r"/character/id/([0-9]+)/?", url.path)
        if url.scheme != "https" or url.netloc.lower() != "forever.warcraftlogs.com" or not match:
            raise ValueError("Use a numeric WCL character ID or a Forever /character/id/… URL.")
        value = match[1]
    ident = int(value)
    if not 0 < ident <= 2147483647:
        raise ValueError("Invalid WCL character ID.")
    return ident


def character_reference(value):
    """Parse numeric IDs or Forever character URLs. Named URLs resolve through GraphQL."""
    value = str(value).strip()
    try:
        return character_id(value)
    except ValueError:
        pass
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Invalid WCL character URL.")
    try:
        url = urlsplit(value)
    except ValueError:
        raise ValueError("Invalid WCL character URL.") from None
    if url.scheme != "https" or url.netloc.lower() != "forever.warcraftlogs.com":
        raise ValueError("Use a numeric ID or a character URL from forever.warcraftlogs.com.")
    match = re.fullmatch(r"/character/([a-zA-Z]{2,3})/([a-zA-Z0-9-]+)/([^/]+)/?", url.path)
    if not match:
        raise ValueError("Use a Forever /character/region/server/name or /character/id/ID URL.")
    region, server, name = match.groups()
    if region.lower() == "id" or re.search(r"%(?![0-9a-fA-F]{2})", name):
        raise ValueError("Invalid WCL character URL.")
    try:
        name = unquote(name, encoding="utf-8", errors="strict")
    except UnicodeError:
        raise ValueError("Invalid character name encoding.") from None
    if (
        not name.strip()
        or name != name.strip()
        or len(name) > 100
        or any(ch in "/\\?#%" or ord(ch) < 32 or ord(ch) == 127 for ch in name)
    ):
        raise ValueError("Invalid character name in WCL URL.")
    return dict(name=name, serverSlug=server.lower(), serverRegion=region.upper())


def report_code(value):
    """Accept a Forever report URL or its 16-character code; never visit input URLs."""
    value = str(value).strip()
    if re.fullmatch(r"[A-Za-z0-9]{16}", value):
        return value
    url = urlsplit(value)
    match = re.fullmatch(r"/reports/([A-Za-z0-9]{16})/?", url.path)
    if url.scheme != "https" or url.netloc.lower() != "forever.warcraftlogs.com" or not match:
        raise ValueError(
            "Paste a Forever raid report URL (forever.warcraftlogs.com/reports/…) or its 16-character code."
        )
    return match[1]


def guild_reference(value):
    """A guild ID, or a Warcraft Logs guild page URL, as {"id": n} or region/server/name."""
    value = str(value).strip()
    if re.fullmatch(r"\d{1,9}", value) and int(value) > 0:
        return {"id": int(value)}
    url = urlsplit(value)
    if url.scheme == "https" and (url.netloc or "").lower() in GUILD_HOSTS:
        path = url.path.rstrip("/")
        by_id = re.fullmatch(r"/guild/(?:[a-z]+/)?(\d{1,9})(?:/.*)?", path)
        if by_id and int(by_id[1]) > 0:
            return {"id": int(by_id[1])}
        named = re.fullmatch(r"/guild/([A-Za-z]{2,8})/([^/]+)/([^/]+)", path)
        if named and named[1].casefold() not in {"id", "characters", "reports", "rankings"}:
            return {
                "serverRegion": named[1].upper(),
                "serverSlug": unquote(named[2]).casefold(),
                "name": unquote(named[3]).replace("+", " "),
            }
    raise ValueError(
        "Paste a Warcraft Logs guild page URL (for example forever.warcraftlogs.com/guild/id/12345) "
        "or the guild's numeric ID."
    )


def name_tokens(name):
    """Treat separators, accents, punctuation and emoji as name formatting."""
    folded = unicodedata.normalize("NFKD", str(name).casefold())
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    return tuple(re.findall(r"[^\W_]+", plain, flags=re.UNICODE))


def normalized_name(name):
    return "".join(name_tokens(name))


def report_name_match(a, b):
    """Return a similarity score and an explanation, not a verified identity."""
    a, b = str(a).strip(), str(b).strip()
    if a and a.casefold() == b.casefold():
        return 100, "Exact name"
    left, right = name_tokens(a), name_tokens(b)
    x, y = "".join(left), "".join(right)
    if not x or not y:
        return 0, ""
    if x == y:
        return 98, "Normalized name"
    # Common Discord suffixes, composite names and WoW names with spaces.
    if any(len(token) >= 4 and (token == x or token == y) for token in set(left) & set(right)):
        return 91, "Partial name"
    if any(len(token) == 3 and (token == x or token == y) for token in set(left) & set(right)):
        return 85, "Short name match"
    short, long = sorted((x, y), key=len)
    if len(short) >= 4 and long.startswith(short) and len(short) / len(long) >= 0.30:
        return 90, "Name prefix"
    shared = set(left) & set(right)
    if any(len(token) >= 4 for token in shared):
        return 85, "Shared name"
    if min(len(x), len(y)) >= 5:
        similarity = SequenceMatcher(None, x, y, autojunk=False).ratio()
        if similarity >= 0.80:
            return round(65 + similarity * 25), "Similar name"
    return 0, ""


def report_candidate_score(uid, target, char, cache, profiles=None):
    """Class is mandatory; current names outrank historical aliases."""
    if target["class"] != char["class"]:
        return 0, ""
    matching_prior = {
        r["character_id"]
        for r in cache.get(uid, [])
        if r["target"]["class"] == target["class"]
        and normalized_name(r["target"]["signup_name"]) == normalized_name(target["signup_name"])
    }
    if matching_prior:
        if matching_prior == {char["id"]}:
            return 110, "Previously linked"
        return 0, ""  # Don't guess another ID for a previously linked signup name.
    score, label = report_name_match(target["signup_name"], char["name"])
    profile = (profiles or {}).get(uid, {})
    for alias in [
        profile.get("label", ""),
        profile.get("last_name", ""),
        *profile.get("aliases", []),
    ]:
        alt, _ = report_name_match(alias, char["name"])
        # Profile aliases describe a Discord user, not necessarily the current character.
        alt = min(94, alt - 5) if alt else 0
        if alt > score:
            score, label = alt, "Profile alias"
    return score, label


def report_owners(cache):
    owners = {}
    for uid, records in cache.items():
        for r in records:
            owners.setdefault(r["character_id"], set()).add(uid)
    return owners


def report_target_groups(targets):
    """Group the same signed name/class/identity across specs and raids."""
    groups = {}
    for i, (uid, t) in enumerate(targets):
        key = (uid, t["class"], normalized_name(t["signup_name"]) or t["signup_name"].casefold())
        groups.setdefault(key, []).append(i)
    return groups


def suggest_report_matches(targets, characters, cache, profiles=None):
    """Only propose mutual, clearly best matches; do not replace saved links."""
    groups = report_target_groups(targets)
    owners = report_owners(cache)
    candidates = {}
    # Include already-linked groups in ambiguity detection, but do not replace them.
    for key, indices in groups.items():
        uid, _cls, _ = key
        existing = {
            r["character_id"]
            for i in indices
            if (r := find_record(cache.get(uid, []), targets[i][1]))
        }
        if len(existing) > 1:
            continue
        scored = {}
        for char in characters:
            ident = char["id"]
            if owners.get(ident, set()) - {uid} or (existing and ident not in existing):
                continue
            score, label = max(
                (
                    report_candidate_score(uid, targets[i][1], char, cache, profiles)
                    for i in indices
                ),
                default=(0, ""),
            )
            if score >= 80:
                scored[ident] = (score, label)
        if scored:
            candidates[key] = scored
    result = {}
    for key, scored in candidates.items():
        ranked = sorted(scored.items(), key=lambda p: -p[1][0])
        ident, (score, label) = ranked[0]
        # Distinct candidates close in score require human review. Exact names
        # and confirmed historical IDs outrank weaker similarities.
        if len(ranked) > 1 and score - ranked[1][1][0] < 5:
            continue
        rivals = [other[ident][0] for k, other in candidates.items() if k != key and ident in other]
        if rivals and score - max(rivals) < 5:
            continue
        uid = key[0]
        for i in groups[key]:
            if not find_record(cache.get(uid, []), targets[i][1]):
                result[i] = (ident, label)
    return result


def suggest_class_only_matches(targets, characters, cache, proposals):
    """Optional weak suggestions: only one remaining group and report character of a class.
    Explicitly requested in the UI; previous assignments and links remain protected.
    """
    groups = report_target_groups(targets)
    owners = report_owners(cache)
    used = set(proposals.values()) | set(owners)
    remaining = {}
    for key, indices in groups.items():
        if any(
            i in proposals or find_record(cache.get(key[0], []), targets[i][1]) for i in indices
        ):
            continue
        # Avoid guessing a different character when the signed name has any prior link.
        if any(
            r["target"]["class"] == key[1] and normalized_name(r["target"]["signup_name"]) == key[2]
            for r in cache.get(key[0], [])
        ):
            continue
        remaining.setdefault(key[1], []).append(indices)
    matched = {}
    for cls, items in remaining.items():
        available = [c["id"] for c in characters if c["class"] == cls and c["id"] not in used]
        if len(items) == 1 and len(available) == 1:
            for i in items[0]:
                matched[i] = (available[0], "Class only — verify")
    return matched


def target_key(target):
    return tuple(str(target[k]).strip().casefold() for k in TARGET_FIELDS)


def validate_target(target):
    if not isinstance(target, dict) or not all(
        isinstance(target.get(k), str) and target[k].strip() for k in TARGET_FIELDS
    ):
        raise ValueError("Invalid parse signup target.")
    out = {k: target[k].strip() for k in TARGET_FIELDS}
    for k in TARGET_FIELDS[1:]:
        out[k] = out[k].lower()
    if out["class"] not in CLASS_IDS or out["role"] not in ROLES or out["raid_type"] not in ZONES:
        raise ValueError("Unsupported parse signup class, role or raid.")
    return out


def signup_targets(rows, source, cfg):
    """All actual signed players (including benched), matching scheduler signup normalization."""
    from player_profiles import eligible_identity, normalized

    seen = set()
    result = []
    for raw in rows:
        row = normalized(raw)
        uid = eligible_identity(row, source)
        if uid is None:
            continue
        name = str(row.get("character") or uid).strip()
        profiles = {}
        for n in cfg["nights"]:
            for raid in cfg["raids"]:
                col = f"{n}_{raid}"
                if raid not in ZONES or str(row.get(col, "")).strip().lower() not in SIGNED:
                    continue
                cls, spec, role = (
                    str(row.get(f"{col}_{k}") or row.get(k, "")).strip().lower()
                    for k in ("class", "spec", "role")
                )
                profiles[(n, raid)] = (cls, canonical_spec(cls, spec), ROLE_ALIASES.get(role, role))
        for (_, raid), (cls, spec, role) in normalize_hunter_profiles(profiles).items():
            try:
                t = validate_target(
                    dict(signup_name=name, **{"class": cls}, spec=spec, role=role, raid_type=raid)
                )
            except ValueError:
                continue
            key = (uid, target_key(t))
            if key not in seen:
                seen.add(key)
                result.append((uid, t))
    return sorted(result, key=lambda v: (v[1]["signup_name"].casefold(), v[0], target_key(v[1])))


def profile_targets(profiles, cfg):
    """Historical review candidates, never weekly availability or raid eligibility.

    Keep exact saved names/specs; use observed specs with the last signed name
    only as review candidates. Never create a Discord identity from a WCL ID.
    """
    result = {}
    raids = [raid for raid in cfg["raids"] if raid in ZONES]

    def add(uid, target):
        try:
            target = validate_target(target)
        except ValueError:
            return
        result.setdefault((uid, target_key(target)), (uid, target))

    for uid, profile in profiles.items():
        records = profile.get("wcl_records", [])
        for record in records:
            t = record["target"]
            add(uid, t)
            for raid in raids:
                # Identity is independent of raid; a new link still needs review.
                add(uid, dict(t, raid_type=raid))
        name = profile.get("last_name", "").strip()
        if not name:
            continue
        for observed in profile.get("observed", []):
            cls = observed["class"].strip().lower()
            role = ROLE_ALIASES.get(
                observed["role"].strip().lower(), observed["role"].strip().lower()
            )
            spec = canonical_spec(cls, observed["spec"].strip().lower())
            for raid in raids:
                add(
                    uid,
                    dict(signup_name=name, **{"class": cls}, spec=spec, role=role, raid_type=raid),
                )
    return sorted(
        result.values(), key=lambda v: (v[1]["signup_name"].casefold(), v[0], target_key(v[1]))
    )


def validate_report_characters(characters):
    """Minimal verified report metadata; no scores, signups or Discord IDs."""
    if not isinstance(characters, list):
        raise ValueError("Invalid pending WCL characters.")
    found = {}
    for char in characters:
        if (
            not isinstance(char, dict)
            or type(char.get("id")) is not int
            or not isinstance(char.get("name"), str)
            or not char["name"].strip()
            or char.get("class") not in CLASS_IDS
        ):
            raise ValueError("Invalid pending WCL character.")
        ident = character_id(char["id"])
        entry = dict(id=ident, name=char["name"].strip(), **{"class": char["class"]})
        if ident in found and found[ident]["class"] != entry["class"]:
            raise ValueError("Conflicting classes for a WCL character ID.")
        found[ident] = entry
    return sorted(found.values(), key=lambda v: (v["name"].casefold(), v["id"]))


def metric_for(target):
    return "hps" if target["role"] == "healer" else "dps"


def spec_for(target):
    spec = target["spec"]
    if target["class"] == "druid" and target["role"] == "tank" and spec == "feral":
        spec = "guardian"
    return "".join(word.title() for word in spec.split())


def percentile(value):
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("Invalid WCL percentile.")
    return float(value)


def validate_score(score, target):
    if score is None:
        return None
    if not isinstance(score, dict):
        raise ValueError("Invalid stored WCL score.")
    if score.get("status") not in ("ok", "no_logs"):
        raise ValueError("Invalid WCL score status.")
    if not isinstance(score.get("character_name"), str) or not score["character_name"].strip():
        raise ValueError("Invalid WCL character name.")
    if (
        score.get("metric") != metric_for(target)
        or score.get("zone_id") != ZONES[target["raid_type"]][0]
        or score.get("size") != ZONES[target["raid_type"]][1]
        or score.get("query_spec") != spec_for(target)
    ):
        raise ValueError("WCL score does not match signup target.")
    if not isinstance(score.get("updated_at"), str):
        raise ValueError("Invalid WCL refresh date.")
    date = datetime.fromisoformat(score["updated_at"])
    if date.tzinfo is None:
        raise ValueError("WCL refresh date must have timezone.")
    best, median = percentile(score.get("best")), percentile(score.get("median"))
    if score["status"] == "ok" and median is None and best is None:
        raise ValueError("Missing WCL averages.")
    if score["status"] == "no_logs" and (best is not None or median is not None):
        raise ValueError("Unexpected no-logs score.")
    return dict(score, best=best, median=median)


def validate_records(records):
    if not isinstance(records, list):
        raise ValueError("Invalid WCL profile records.")
    out = []
    seen = set()
    for entry in records:
        if not isinstance(entry, dict):
            raise ValueError("Invalid WCL profile record.")
        t = validate_target(entry.get("target"))
        key = target_key(t)
        if key in seen:
            raise ValueError("Duplicate WCL signup link.")
        seen.add(key)
        ident = character_id(entry.get("character_id"))
        out.append(dict(target=t, character_id=ident, score=validate_score(entry.get("score"), t)))
    return out


def find_record(records, target):
    return next((r for r in records if target_key(r["target"]) == target_key(target)), None)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request_json(url, payload, headers):
    """Fixed HTTPS endpoints; never follow redirects with credentials."""
    try:
        req = Request(url, data=payload, headers=headers, method="POST")
        with build_opener(NoRedirect()).open(req, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read(4_000_000))
    except HTTPError as e:
        code = e.code
        stage = "OAuth token request" if url == TOKEN_URL else "public GraphQL request"
        if code == 404:
            raise WCLError(
                f"WCL HTTP 404 during {stage} at {url}. The API route was not found.", True
            ) from None
        if code in (401, 403):
            raise WCLError(
                f"WCL HTTP {code} during {stage}. Check client credentials and API access.", True
            ) from None
        if code == 429:
            raise WCLQuotaError(
                "WCL rate limit reached; wait for the hourly point reset."
            ) from None
        raise WCLError(
            f"WCL HTTP error {code} during {stage}.", code >= 500 or 300 <= code < 400
        ) from None
    except TimeoutError:
        raise WCLError(
            "Warcraft Logs request timed out. Try refreshing one row later.", True
        ) from None
    except URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise WCLError(
                "Warcraft Logs request timed out. Try refreshing one row later.", True
            ) from None
        raise WCLError("Could not connect to WCL. Check network access.", True) from None
    except OSError:
        raise WCLError("Could not connect to WCL. Check network access.", True) from None
    except (ValueError, UnicodeError):
        raise WCLError(
            "Unexpected WCL response; no saved scores changed for this lookup.", True
        ) from None
    if not isinstance(data, dict):
        raise WCLError("Unexpected WCL response.", True)
    return data


QUERY = """query Parse($id: Int!, $zone: Int!, $size: Int!, $spec: String!, $role: RoleType!) {
 characterData { character(id: $id) { id name classID zoneRankings(zoneID: $zone, size: $size, metric: METRIC_LITERAL, specName: $spec, role: $role) } }
}"""

RESOLVE_QUERY = """query ResolveCharacter($name: String!, $serverSlug: String!, $serverRegion: String!) {
 characterData { character(name: $name, serverSlug: $serverSlug, serverRegion: $serverRegion) { id name classID } }
}"""

# Official WCL schema: character.server, server.region and character.guilds.
CHARACTER_SERVER_FIELDS = "id name classID server { id name slug region { slug compactName } }"
GUILD_CHARACTERS_QUERY = (
    """query GuildCharacters($guild: Int!, $page: Int!) {
 characterData { characters(guildID: $guild, limit: 100, page: $page) {
  has_more_pages data { """
    + CHARACTER_SERVER_FIELDS
    + """ }
 } }
}"""
)
GUILD_BY_ID_QUERY = """query GuildLookup($id: Int!) {
 guildData { guild(id: $id) { id name } }
}"""
GUILD_BY_NAME_QUERY = """query GuildLookup($name: String!, $serverSlug: String!, $serverRegion: String!) {
 guildData { guild(name: $name, serverSlug: $serverSlug, serverRegion: $serverRegion) { id name } }
}"""
GUILD_ROSTER_QUERY = """query GuildRoster($guild: Int!, $page: Int!) {
 characterData { characters(guildID: $guild, limit: 100, page: $page) {
  has_more_pages data { id name classID level }
 } }
}"""
# The same read without the level field, used only if WCL rejects `level`.
GUILD_ROSTER_NO_LEVEL_QUERY = GUILD_ROSTER_QUERY.replace("classID level", "classID")
ROSTER_LEVEL = 60
MAX_ROSTER_PAGES = 10
GUILD_HOSTS = {
    "forever.warcraftlogs.com",
    "www.warcraftlogs.com",
    "classic.warcraftlogs.com",
    "warcraftlogs.com",
}
MAX_LOOKUP_SEEDS = 6
MAX_LOOKUP_GUILDS = 3
MAX_GUILD_PAGES = 4


def server_matches(char, ref):
    """Match the public realm label against actual API metadata, not guessed slugs."""
    server = char.get("server") or {}
    if not isinstance(server, dict):
        return False
    region = server.get("region") or {}
    if not isinstance(region, dict):
        return False
    desired = normalized_name(ref["serverSlug"])
    labels = {normalized_name(server.get("name", "")), normalized_name(server.get("slug", ""))}
    valid = {desired, "forever" + desired, desired + "forever"}
    return bool(labels & valid) and ref["serverRegion"].casefold() in {
        str(region.get("slug", "")).casefold(),
        str(region.get("compactName", "")).casefold(),
    }


def exact_character_match(char, ref, class_id):
    return (
        isinstance(char, dict)
        and isinstance(char.get("name"), str)
        and char["name"].casefold() == ref["name"].casefold()
        and type(char.get("id")) is int
        and 0 < char["id"] <= 2147483647
        and char.get("classID") == class_id
        and server_matches(char, ref)
    )


REPORT_QUERY = """query ImportRaidCharacters($code: String!) {
 reportData { report(code: $code, allowUnlisted: true) {
   code title zone { id name } rankedCharacters { id name classID }
 } }
}"""


class WCLClient:
    def __init__(
        self, client_id, client_secret, request=request_json, cache=None, cache_metadata=True
    ):
        if not client_id.strip() or not client_secret.strip():
            raise WCLError("Enter your WCL client ID and secret.", True)
        self._credentials = (client_id.strip(), client_secret.strip())
        self._request = request
        self._token = None
        self.class_ids = dict(CLASS_IDS)
        self._class_metadata_read = False
        self._cache = cache
        self._cache_metadata = cache_metadata
        self._cache_scope = hashlib.sha256(json.dumps(self._credentials).encode()).hexdigest()
        self._parse_cache = {}
        self.last_cache_hit = False

    def authenticate(self):
        basic = base64.b64encode(":".join(self._credentials).encode()).decode()
        data = self._request(
            TOKEN_URL,
            urlencode({"grant_type": "client_credentials"}).encode(),
            {
                "Authorization": "Basic " + basic,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise WCLError("WCL did not return an access token.", True)
        self._token = token

    def _graphql(self, query, variables):
        # Cache only known read-only metadata operations, not ranking queries.
        operation = query.split("(", 1)[0].strip()
        cacheable = self._cache_metadata and operation in {
            "query ResolveCharacter",
            "query LinkedCharacterMetadata",
            "query GuildCharacters",
            "query ImportRaidCharacters",
        }
        key = (self._cache_scope, "metadata", query, json.dumps(variables, sort_keys=True))
        if cacheable and self._cache is not None:
            cached = self._cache.get(key)
            if cached is not None:
                self.class_ids = dict(cached["classes"])
                self._class_metadata_read = True
                return cached["response"]
        if self._token is None:
            self.authenticate()
        class_key = (self._cache_scope, "class_ids")
        if self._cache is not None and self._cache_metadata and not self._class_metadata_read:
            cached_classes = self._cache.get(class_key)
            if cached_classes is not None:
                self.class_ids = dict(cached_classes)
                self._class_metadata_read = True
        if not self._class_metadata_read:
            # Read the API's own class slug mapping in the same request as the
            # user's lookup. No separate network round trip or per-player cost.
            query = query.rstrip()[:-1] + " gameData { classes { id slug } } }"
        data = self._request(
            API_URL,
            json.dumps(dict(query=query, variables=variables)).encode(),
            {"Authorization": "Bearer " + self._token, "Content-Type": "application/json"},
        )
        if not self._class_metadata_read and not data.get("errors"):
            metadata = (data.get("data") or {}).get("gameData")
            if metadata is not None:
                try:
                    classes = metadata["classes"]
                    mapping = {
                        str(c["slug"]).casefold(): c["id"]
                        for c in classes
                        if str(c["slug"]).casefold() in CLASS_IDS
                    }
                    if (
                        set(mapping) != set(CLASS_IDS)
                        or any(type(v) is not int or v <= 0 for v in mapping.values())
                        or len(set(mapping.values())) != len(mapping)
                    ):
                        raise ValueError("Invalid class mapping.")
                    self.class_ids = mapping
                    if self._cache is not None and self._cache_metadata:
                        self._cache.put(class_key, mapping, METADATA_CACHE_SECONDS)
                except (KeyError, TypeError, ValueError):
                    raise WCLError(
                        "WCL class metadata did not identify all supported classes; no scores or links changed.",
                        True,
                    ) from None
            self._class_metadata_read = True
        if (
            cacheable
            and self._cache is not None
            and not data.get("errors")
            and isinstance(data.get("data"), dict)
        ):
            body = data["data"]
            char_data = body.get("characterData")
            # Avoid caching missing or malformed top-level payloads.
            valid = False
            ttl = METADATA_CACHE_SECONDS
            if operation == "query ImportRaidCharacters":
                report_data = body.get("reportData")
                valid = isinstance(report_data, dict) and isinstance(
                    report_data.get("report"), dict
                )
                ttl = REPORT_CACHE_SECONDS
            elif isinstance(char_data, dict):
                if operation == "query ResolveCharacter":
                    valid = "character" in char_data and (
                        char_data["character"] is None or isinstance(char_data["character"], dict)
                    )
                    if valid and char_data["character"] is None:
                        ttl = NEGATIVE_CACHE_SECONDS
                elif operation == "query GuildCharacters":
                    collection = char_data.get("characters")
                    valid = (
                        isinstance(collection, dict)
                        and isinstance(collection.get("data"), list)
                        and type(collection.get("has_more_pages")) is bool
                    )
                else:
                    valid = all(f"c{i}" in char_data for i in range(len(variables)))
            if valid:
                self._cache.put(key, dict(response=data, classes=self.class_ids), ttl)
        return data

    def error_messages(self, data):
        """Expose WCL's diagnostic messages, not the full payload or credentials."""
        errors = data.get("errors")
        messages = []
        for entry in errors[:8] if isinstance(errors, list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("message"), str):
                continue
            msg = entry["message"]
            # Never expose credentials even if the remote service echoes them.
            for secret in (
                *self._credentials,
                self._token,
                base64.b64encode(":".join(self._credentials).encode()).decode(),
            ):
                if secret and len(secret) >= 4:
                    msg = msg.replace(secret, "[redacted]")
            msg = " ".join(msg.split())[:1200]
            if msg:
                messages.append(msg)
        return " | ".join(messages) or "WCL did not provide an error message."

    def resolve(
        self, reference, target, progress=lambda label: None, cancelled=lambda: False, known_ids=()
    ):
        """Resolve a named Forever URL to the numeric ID stored in player profiles."""
        target = validate_target(target)
        variables = character_reference(reference)
        if isinstance(variables, int):
            raise ValueError("Use a named Forever character URL for lookup.")
        data = self._graphql(RESOLVE_QUERY, variables)
        try:
            if data.get("errors"):
                raise WCLError(
                    "WCL rejected the character lookup: " + self.error_messages(data), True
                )
            char = data["data"]["characterData"]["character"]
            if char is None:
                if cancelled():
                    raise WCLError("Lookup cancelled.")
                progress("Retrying exact WCL character name")
                # WCL's examples use lowercase region codes. Forever profile
                # URLs typically use lowercase names; retry display-name case.
                # This is only a retry of the exact name, never fuzzy matching.
                retry = dict(
                    variables,
                    name=variables["name"].title(),
                    serverRegion=variables["serverRegion"].lower(),
                )
                data = self._graphql(RESOLVE_QUERY, retry)
                if data.get("errors"):
                    raise WCLError(
                        "WCL rejected the character lookup retry: " + self.error_messages(data),
                        True,
                    )
                char = data["data"]["characterData"]["character"]
            if char is None:
                return self.resolve_from_links(variables, target, known_ids, progress, cancelled)
            if char["classID"] != self.class_ids[target["class"]]:
                actual = next(
                    (k for k, v in self.class_ids.items() if v == char["classID"]),
                    str(char["classID"]),
                )
                raise WCLError(
                    f"WCL found {char.get('name', 'the character')}, but its class ({actual}) does not match the selected signup ({target['class']})."
                )
            if (
                not isinstance(char["name"], str)
                or char["name"].casefold() != variables["name"].casefold()
            ):
                raise WCLError(
                    "Warcraft Logs returned a different character name. Verify the URL or import a raid report containing the character."
                )
            if type(char["id"]) is not int:
                raise ValueError("Invalid character ID.")
            return dict(
                id=character_id(char["id"]),
                name=char["name"],
                server=variables["serverSlug"],
                region=variables["serverRegion"],
            )
        except WCLError:
            raise
        except (KeyError, TypeError, ValueError):
            raise WCLError(
                "Unexpected WCL character lookup response; no links changed.", True
            ) from None

    def resolve_from_links(self, ref, target, known_ids, progress, cancelled):
        """Use only the supported API and existing linked character IDs as seeds."""
        ids = list(dict.fromkeys(character_id(i) for i in known_ids))[:MAX_LOOKUP_SEEDS]
        name = ref["name"]

        def fail(detail):
            raise WCLError(
                f"WCL could not resolve {name}: {detail}. No link changed. Import a recent raid report containing this character."
            )

        if not ids:
            fail(
                "the name queries returned no match and no existing character links are available for API discovery"
            )

        def check():
            if cancelled():
                raise WCLError("Lookup cancelled.")

        def result(c):
            return dict(
                id=c["id"], name=c["name"], server=ref["serverSlug"], region=ref["serverRegion"]
            )

        check()
        progress("Discovering actual WCL servers and guilds from linked characters")
        vars = {f"id{i}": ident for i, ident in enumerate(ids)}
        params = ", ".join(f"${k}: Int!" for k in vars)
        fields = " ".join(
            f"c{i}: character(id: $id{i}) {{ {CHARACTER_SERVER_FIELDS} guilds {{ id name }} }}"
            for i in range(len(ids))
        )
        data = self._graphql(
            f"query LinkedCharacterMetadata({params}) {{ characterData {{ {fields} }} }}", vars
        )
        if data.get("errors"):
            fail("API discovery failed: " + self.error_messages(data))
        rows = (data.get("data") or {}).get("characterData") or {}
        chars = [
            c
            for i, ident in enumerate(ids)
            if isinstance(c := rows.get(f"c{i}"), dict)
            and c.get("id") == ident
            and server_matches(c, ref)
        ]
        class_id = self.class_ids[target["class"]]
        exact = {c["id"]: c for c in chars if exact_character_match(c, ref, class_id)}
        if len(exact) > 1:
            fail("multiple linked IDs match that name")
        if exact:
            return result(next(iter(exact.values())))
        # Only try server/region spellings that the API actually returned.
        attempted = {
            (ref["serverSlug"], ref["serverRegion"], ref["name"]),
            (ref["serverSlug"], ref["serverRegion"].lower(), ref["name"].title()),
        }
        variants = []
        for c in chars:
            server = c["server"]
            region = server["region"]
            slug = server.get("slug")
            r = region.get("slug")
            if isinstance(slug, str) and slug and isinstance(r, str) and r:
                for n in (name, name.title()):
                    variant = (slug, r, n)
                    if variant not in attempted:
                        attempted.add(variant)
                        variants.append(variant)
        for slug, region, n in variants[:4]:
            check()
            progress(f"Looking up character using API server {slug} / {region}")
            data = self._graphql(RESOLVE_QUERY, dict(name=n, serverSlug=slug, serverRegion=region))
            if data.get("errors"):
                fail("API name lookup failed: " + self.error_messages(data))
            c = (data.get("data") or {}).get("characterData", {}).get("character")
            if c is not None:
                if c.get("name", "").casefold() != name.casefold() or c.get("classID") != class_id:
                    fail("the API returned a different name or class")
                try:
                    if type(c["id"]) is not int:
                        raise ValueError
                    ident = character_id(c["id"])
                except (TypeError, ValueError, KeyError):
                    fail("invalid character ID")
                return result(dict(c, id=ident))
        # The documented guild character collection can still find players
        # when named character queries on the shared endpoint return null.
        # Use only observed guilds on the requested realm; no server-wide crawl.
        guilds = {}
        for c in chars:
            for guild in c.get("guilds") or []:
                if isinstance(guild, dict) and type(guild.get("id")) is int and guild["id"] > 0:
                    entry = guilds.setdefault(
                        guild["id"], [str(guild.get("name") or guild["id"]), 0]
                    )
                    entry[1] += 1
        matches = {}
        partial = False
        for guild, (label, _count) in sorted(guilds.items(), key=lambda pair: -pair[1][1])[
            :MAX_LOOKUP_GUILDS
        ]:
            for page in range(1, MAX_GUILD_PAGES + 1):
                check()
                progress(f"Searching WCL guild {label} (page {page})")
                data = self._graphql(GUILD_CHARACTERS_QUERY, dict(guild=guild, page=page))
                if data.get("errors"):
                    fail("guild character lookup failed: " + self.error_messages(data))
                collection = (data.get("data") or {}).get("characterData", {}).get("characters")
                if (
                    not isinstance(collection, dict)
                    or not isinstance(collection.get("data"), list)
                    or type(collection.get("has_more_pages")) is not bool
                ):
                    fail("the API did not return a guild character list")
                for c in collection["data"]:
                    if exact_character_match(c, ref, class_id):
                        matches[c["id"]] = c
                if len(matches) > 1:
                    fail("multiple guild characters match the name, class and realm")
                if not collection["has_more_pages"]:
                    break
                if page == MAX_GUILD_PAGES:
                    partial = True
        if len(matches) == 1 and not partial:
            return result(next(iter(matches.values())))
        metadata = (
            ", ".join(
                sorted(
                    {
                        f"{c['server'].get('slug', '?')} / {c['server']['region'].get('slug', '?')}"
                        for c in chars
                    }
                )
            )
            or "none matched requested realm"
        )
        fail(
            f"API servers: {metadata}; matching guilds: {len(guilds)}; {'guild search limit reached' if partial else 'no exact verified character found'}"
        )

    def guild_roster(self, reference, level=ROSTER_LEVEL, progress=None, cancelled=None):
        """Read a guild's characters from WCL, keeping only the given level when WCL reports it.

        Returns a report-shaped dict so the existing review screen can use it. If WCL
        rejects the `level` field the roster is read without it, and the result says so.
        """
        progress = progress or (lambda message: None)
        cancelled = cancelled or (lambda: False)
        ref = guild_reference(reference)

        def check():
            if cancelled():
                raise WCLError("Guild import cancelled.")

        def fail(message):
            text = self.error_messages(message) if isinstance(message, dict) else str(message)
            if is_quota_error(text):
                raise WCLQuotaError("WCL points quota reached. " + text)
            raise WCLError(f"WCL guild lookup failed: {text}", True)

        check()
        progress("Looking up the guild")
        if "id" in ref:
            data = self._graphql(GUILD_BY_ID_QUERY, dict(id=ref["id"]))
        else:
            data = self._graphql(GUILD_BY_NAME_QUERY, dict(ref))
        if data.get("errors"):
            fail(data)
        try:
            guild = data["data"]["guildData"]["guild"]
        except (KeyError, TypeError):
            raise WCLError("Unexpected WCL guild response. No profiles changed.", True) from None
        if not isinstance(guild, dict) or type(guild.get("id")) is not int or guild["id"] <= 0:
            raise WCLError("Guild not found. Check the guild URL or ID. No profiles changed.")
        guild_id, guild_name = guild["id"], str(guild.get("name") or guild["id"])
        classes = {v: k for k, v in self.class_ids.items()}
        found, skipped = {}, dict(level=0, class_=0, unknown_level=0)
        with_level, truncated, page = True, False, 1
        while page <= MAX_ROSTER_PAGES:
            check()
            progress(f"Reading {guild_name} roster, page {page}")
            query = GUILD_ROSTER_QUERY if with_level else GUILD_ROSTER_NO_LEVEL_QUERY
            data = self._graphql(query, dict(guild=guild_id, page=page))
            if data.get("errors"):
                text = self.error_messages(data)
                if with_level and "level" in text.casefold() and not is_quota_error(text):
                    with_level = False  # WCL has no level field here: read the rest without it
                    continue
                fail(data)
            try:
                collection = data["data"]["characterData"]["characters"]
                rows, more = collection["data"], collection["has_more_pages"]
                if not isinstance(rows, list) or type(more) is not bool:
                    raise TypeError
            except (KeyError, TypeError):
                raise WCLError(
                    "Unexpected WCL roster response. No profiles changed.", True
                ) from None
            for char in rows:
                if not isinstance(char, dict) or type(char.get("id")) is not int or char["id"] <= 0:
                    continue
                name = char.get("name")
                cls = classes.get(char.get("classID"))
                if not isinstance(name, str) or not name.strip() or cls is None:
                    skipped["class_"] += 1
                    continue
                if with_level:
                    value = char.get("level")
                    if type(value) is int and value != level:
                        skipped["level"] += 1
                        continue
                    if type(value) is not int:
                        skipped["unknown_level"] += 1
                found[char["id"]] = dict(
                    id=character_id(char["id"]), name=name.strip(), **{"class": cls}
                )
            if not more:
                break
            page += 1
        else:
            truncated = True
        if not found:
            raise WCLError(
                f"No level {level} characters found for guild {guild_name}."
                if with_level
                else f"No supported characters found for guild {guild_name}."
            )
        return dict(
            kind="guild",
            code=f"guild-{guild_id}",
            title=guild_name,
            zone=f"Guild roster, level {level} only"
            if with_level
            else "Guild roster (WCL gave no level, so all levels are listed)",
            characters=sorted(found.values(), key=lambda x: (x["name"].casefold(), x["id"])),
            skipped=skipped,
            level_filtered=with_level,
            truncated=truncated,
        )

    def report_characters(self, reference):
        """One report query obtains canonical character IDs, not report-local actor IDs."""
        code = report_code(reference)
        data = self._graphql(REPORT_QUERY, dict(code=code))
        if data.get("errors"):
            raise WCLError(
                "WCL rejected the report query. Check API access, report visibility or quota.", True
            )
        try:
            report = data["data"]["reportData"]["report"]
            if report is None:
                raise WCLError(
                    "Report not found or inaccessible. Use a public or unlisted Forever raid report."
                )
            if report["code"] != code:
                raise ValueError("Report code mismatch.")
            zone = report["zone"]
            if not isinstance(zone, dict) or zone.get("id") not in REPORT_ZONES:
                raise WCLError(
                    "Choose an Onyxia, Barrow Deeps or Hyjal Summit report. This report is not a supported Forever raid."
                )
            if not isinstance(report["rankedCharacters"], list):
                raise ValueError("Invalid character list.")
            classes = {v: k for k, v in self.class_ids.items()}
            found = {}
            for char in report["rankedCharacters"]:
                if char is None:
                    continue
                if not isinstance(char, dict):
                    raise ValueError("Invalid character record.")
                cls = classes.get(char.get("classID"))
                if cls is None:
                    continue
                name = char["name"]
                if not isinstance(name, str) or not name.strip() or type(char["id"]) is not int:
                    raise ValueError("Invalid character record.")
                ident = character_id(char["id"])
                entry = dict(id=ident, name=name.strip(), **{"class": cls})
                if ident in found and found[ident] != entry:
                    raise ValueError("Conflicting character ID.")
                found[ident] = entry
            if not found:
                raise WCLError(
                    "No ranked characters found in this report. Choose a report with ranked boss kills."
                )
            return dict(
                code=code,
                title=str(report.get("title") or code),
                zone=str(zone.get("name") or zone["id"]),
                characters=sorted(found.values(), key=lambda x: (x["name"].casefold(), x["id"])),
            )
        except WCLError:
            raise
        except (KeyError, TypeError, ValueError):
            raise WCLError("Unexpected WCL report response. No links changed.", True) from None

    def fetch(self, ident, target, reuse_recent=False):
        ident = character_id(ident)
        target = validate_target(target)
        self.last_cache_hit = False
        zone, size, _ = ZONES[target["raid_type"]]
        variables = dict(
            id=ident,
            zone=zone,
            size=size,
            metric=metric_for(target),
            spec=spec_for(target),
            role=ROLES[target["role"]],
        )
        # The zoneRankings metric enum varies by WCL schema/version. A fixed
        # enum literal is accepted without declaring the enum's type name.
        # Only two code-defined values are permitted; no user string is embedded.
        metric = variables.pop("metric")
        query = QUERY.replace("METRIC_LITERAL", metric)
        key = (
            self._cache_scope,
            "parse",
            ident,
            zone,
            size,
            variables["spec"],
            variables["role"],
            metric,
            target["class"],
        )
        # Duplicate rows within one explicit refresh always share the same
        # result, even when the user has disabled cross-refresh caching.
        cached = self._parse_cache.get(key)
        if cached is None and reuse_recent and self._cache is not None:
            cached = self._cache.get(key)
        if cached is not None and recent_parse(cached, target):
            self.last_cache_hit = True
            self._parse_cache[key] = deepcopy(cached)
            return deepcopy(cached)
        data = self._graphql(query, variables)
        if data.get("errors"):
            messages = self.error_messages(data)
            lower = messages.lower()
            quota = is_quota_error(lower)
            if quota or any(
                x in lower
                for x in ("unauthorized", "not authenticated", "invalid token", "forbidden")
            ):
                detail = "WCL ranking access or rate limit error"
                stop = True
            elif any(
                x in lower
                for x in (
                    "unknown argument",
                    "unknown type",
                    "cannot query field",
                    "variable",
                    "enum",
                    "validation error",
                )
            ):
                detail = "WCL rejected the ranking query schema or argument"
                stop = True
            else:
                # A character-specific rejection should not prevent refreshing
                # the remaining characters. Global errors still stop a batch.
                detail = "WCL rejected the ranking query"
                stop = False
            partial = data.get("data")
            char_data = partial.get("characterData") if isinstance(partial, dict) else None
            char = char_data.get("character") if isinstance(char_data, dict) else None
            character = char.get("name") if isinstance(char, dict) else None
            context = f"{target['signup_name']} | {character or 'Character'} (ID {ident}) | {ZONES[target['raid_type']][2]} | {target['class'].title()} / {target['spec'].title()} ({variables['role']}) | WCL spec {variables['spec']}, metric {metric.upper()}"
            if quota:
                raise WCLQuotaError(
                    f"{context} — {detail}: {messages}. Wait for the hourly point reset."
                )
            raise WCLError(f"{context} — {detail}: {messages}", stop)
        try:
            char = data["data"]["characterData"]["character"]
            if char is None:
                raise WCLError("Character ID not found on WCL Forever.")
            if char["id"] != ident or char["classID"] != self.class_ids[target["class"]]:
                raise WCLError(
                    f"Character ID/class does not match the signed-up character ({target['class'].title()}). Review or unlink this stored ID."
                )
            rankings = char["zoneRankings"]
            if isinstance(rankings, str):
                rankings = json.loads(rankings)
            if not isinstance(rankings, dict) or not isinstance(rankings.get("rankings"), list):
                raise ValueError("Malformed raid rankings.")
            rows = rankings["rankings"]
            # WCL returns empty rankings or rows with zero kills for unlogged encounters.
            if not all(isinstance(r, dict) for r in rows):
                raise ValueError("Malformed rankings.")
            no_logs = not rows or all(r.get("totalKills") == 0 for r in rows)
            best = median = None
            if not no_logs:
                if (
                    "bestPerformanceAverage" not in rankings
                    or "medianPerformanceAverage" not in rankings
                ):
                    raise ValueError("Average fields missing.")
                best = percentile(rankings["bestPerformanceAverage"])
                median = percentile(rankings["medianPerformanceAverage"])
                if best is None and median is None:
                    no_logs = True
            score = dict(
                status="no_logs" if no_logs else "ok",
                character_name=char["name"],
                verified_class=target["class"],
                best=best,
                median=median,
                metric=metric,
                zone_id=zone,
                size=size,
                query_spec=variables["spec"],
                updated_at=datetime.now(timezone.utc).isoformat(),
                partition=rankings.get("partition"),
                difficulty=rankings.get("difficulty"),
            )
            score = validate_score(score, target)
            self._parse_cache[key] = deepcopy(score)
            if self._cache is not None:
                self._cache.put(key, score, RECENT_PARSE_SECONDS)
            return score
        except WCLError:
            raise
        except (KeyError, TypeError, ValueError):
            raise WCLError("Unexpected WCL ranking data; saved values retained.", True) from None
