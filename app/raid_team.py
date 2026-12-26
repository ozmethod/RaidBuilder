"""Team rosters: roster proposals shared through a common folder.

Rules the format is built around (details in the README, "Team rosters"):

* The unit is one WoW lockout week, named by its Tuesday (the same key the
  attendance history uses). Weekly lockouts and one-raid-per-night span every
  event of the week, so a roster cannot be judged one event at a time.
* Every file is written once under a unique name and never edited. Officers
  cannot overwrite each other and a file-sync client has nothing to conflict on.
* "Final" is a log of choices, not a mutable file; the newest record wins.
* Timestamps are UTC. The author name is whatever the officer typed in Settings.

Folder layout inside the shared folder::

    weeks/2026-12-22/week.json                 events + signup snapshot (first save)
    weeks/2026-12-22/proposals/<time>_<name>_<note>.json
    weeks/2026-12-22/final/<time>_<name>.json  "this proposal is final" (or "cleared")

The storage class only knows a few operations (create, list, read, check), so a
different transport can replace the shared folder without touching the rules.
There are two: an ordinary folder (FolderStore, for a synced or network drive) and
a private GitHub repository reached through GitHub's web API with one shared
access token (GitHubStore). The repository holds the same layout as the folder.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import raid_types
import raid_viability as viability
from raid_attendance import scheduled_week
from raid_paths import DATA_DIR

SCHEMA = 1
SETTINGS_PATH = DATA_DIR / "team_settings.json"
GITHUB_API = "https://api.github.com"
TEAM_CODE_PREFIX = "RBTEAM1:"
SETTING_KEYS = ("name", "backend", "folder", "repo", "branch", "token")
PROPOSAL_KIND = "raid-roster-proposal"
FINAL_KIND = "raid-roster-final"
ARCHIVE_KIND = "raid-week-archive"
WEEK_KIND = "raid-week"
ROLES = ("tank", "healer", "dps")
MAX_FILE_BYTES = 2_000_000
MAX_NAME_CHARS = 40
MAX_NOTE_CHARS = 200


class TeamError(ValueError):
    """A shared-folder or proposal problem, worded for an officer to read."""


# --------------------------------------------------------------------------
# Time, names and settings
# --------------------------------------------------------------------------
def utc_now():
    return datetime.now(timezone.utc)


def iso_time(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_stamp(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%MZ")


def parse_time(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError) as e:
        raise TeamError(f"Invalid time stamp: {text!r}.") from e


def local_label(text):
    """A stored UTC stamp as the officer's local clock time."""
    try:
        when = parse_time(text).astimezone()
    except TeamError:
        return str(text)
    return f"{when:%b} {when.day}, {when.strftime('%I:%M %p').lstrip('0')}"


def slug(text, limit):
    """Lower-case letters, digits and single hyphens only; safe in any file name."""
    ascii_text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:limit].strip("-")


def valid_week(week):
    """A lockout week is named by its Tuesday: an ISO date that really is a Tuesday."""
    try:
        day = date.fromisoformat(week)
    except (TypeError, ValueError):
        return False
    return day.isoformat() == week and day.weekday() == 1


def atomic_write(path, data):
    """Replace a local file all at once (for this machine's own settings)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def load_settings(path=None):
    """This computer's team settings. Missing or damaged files give empty values."""
    try:
        data = json.loads(Path(path or SETTINGS_PATH).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    settings = {key: str(data.get(key) or "").strip() for key in SETTING_KEYS}
    if settings["backend"] not in ("folder", "github"):
        settings["backend"] = "folder"
    return settings


def save_settings(name, folder, path=None, *, backend="folder", repo="", token="", branch=""):
    settings = {
        "name": str(name).strip(),
        "backend": backend if backend in ("folder", "github") else "folder",
        "folder": str(folder).strip(),
        "repo": str(repo).strip().strip("/"),
        "branch": str(branch).strip(),
        "token": str(token).strip(),
    }
    if len(settings["name"]) > MAX_NAME_CHARS:
        raise TeamError(f"Use a name of {MAX_NAME_CHARS} characters or fewer.")
    atomic_write(path or SETTINGS_PATH, (json.dumps(settings, indent=2) + "\n").encode("utf-8"))
    return settings


def is_configured(settings):
    """True when a name and a usable place to keep files have been entered."""
    if not settings.get("name"):
        return False
    if settings.get("backend") == "github":
        return bool(settings.get("repo") and settings.get("token"))
    return bool(settings.get("folder"))


def describe(settings):
    """Where files go, in words, for the Team rosters window."""
    if settings.get("backend") == "github":
        return f"GitHub repository {settings['repo']}" if settings.get("repo") else ""
    return settings.get("folder", "")


def make_team_code(repo, token, branch=""):
    """One string an officer pastes to join the team: repository, token and branch."""
    doc = {"repo": str(repo).strip(), "token": str(token).strip(), "branch": str(branch).strip()}
    raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    return TEAM_CODE_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii")


def parse_team_code(text):
    text = "".join(str(text).split())
    if not text.startswith(TEAM_CODE_PREFIX):
        raise TeamError("That is not a team code. It should start with " + TEAM_CODE_PREFIX)
    try:
        raw = base64.urlsafe_b64decode(text[len(TEAM_CODE_PREFIX) :] + "=" * (-len(text) % 4))
        doc = json.loads(raw.decode("utf-8"))
        repo, token, branch = (str(doc[k]).strip() for k in ("repo", "token", "branch"))
    except (ValueError, KeyError, TypeError) as e:
        raise TeamError("That team code is damaged. Copy it again in full.") from e
    if not valid_repo(repo) or not token:
        raise TeamError("That team code is incomplete.")
    return {"repo": repo, "token": token, "branch": branch}


def valid_repo(repo):
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(repo)))


# --------------------------------------------------------------------------
# Shared-folder store
# --------------------------------------------------------------------------
def publish(temp, candidate):
    """Give a finished temp file its final name; fail rather than replace a file."""
    try:
        os.link(temp, candidate)
        return
    except FileExistsError:
        raise
    except (OSError, NotImplementedError, AttributeError):
        pass  # no hard links on this file system
    if candidate.exists():
        raise FileExistsError(str(candidate))
    os.replace(temp, candidate)


def relative_parts(rel):
    """A shared path split into safe parts; anything that could escape is refused."""
    parts = rel.split("/")
    if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
        raise TeamError(f"Invalid shared path: {rel!r}")
    return parts


class FolderStore:
    """Write-once files in an ordinary folder (a synced or network drive)."""

    def __init__(self, root):
        self.root = Path(root)

    def check(self):
        if not str(self.root).strip() or str(self.root) == ".":
            raise TeamError("Choose the shared folder in Team settings first.")
        if not self.root.is_dir():
            raise TeamError(
                f"The shared folder was not found: {self.root}\n"
                "Check that it is synced or connected, or choose it again in Settings."
            )
        probe = self.root / f".write-test-{secrets.token_hex(4)}"
        try:
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as e:
            raise TeamError(
                f"Cannot write to the shared folder ({e.strerror or e}): {self.root}"
            ) from e

    def path(self, rel):
        return self.root.joinpath(*relative_parts(rel))

    def create(self, rel, data, *, unique=False):
        """Write a new file and return its relative path.

        An existing file is never replaced. With unique=True a taken name gets
        -2, -3... appended; otherwise FileExistsError tells the caller it exists.
        """
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            stem, suffix = os.path.splitext(target.name)
            for attempt in range(1, 100):
                candidate = (
                    target if attempt == 1 else target.with_name(f"{stem}-{attempt}{suffix}")
                )
                try:
                    publish(temp, candidate)
                except FileExistsError:
                    if not unique:
                        raise
                    continue
                return "/".join(candidate.relative_to(self.root).parts)
            raise TeamError("Could not find an unused file name; try again.")
        finally:
            Path(temp).unlink(missing_ok=True)

    def listdir(self, rel):
        """Visible file names in a folder; hidden and half-written files are ignored."""
        folder = self.path(rel)
        try:
            names = [
                p.name
                for p in folder.iterdir()
                if p.is_file() and not p.name.startswith(".") and not p.name.endswith(".part")
            ]
        except FileNotFoundError:
            return []
        except OSError as e:
            raise TeamError(f"Cannot read the shared folder ({e.strerror or e}).") from e
        return sorted(names)

    def listdirs(self, rel):
        """Visible sub-folder names of a folder."""
        try:
            return sorted(
                p.name
                for p in self.path(rel).iterdir()
                if p.is_dir() and not p.name.startswith(".")
            )
        except FileNotFoundError:
            return []
        except OSError as e:
            raise TeamError(f"Cannot read the shared folder ({e.strerror or e}).") from e

    def read(self, rel):
        path = self.path(rel)
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise TeamError(f"{path.name} is too large to be a roster file.")
            return path.read_bytes()
        except FileNotFoundError as e:
            raise TeamError(
                f"{path.name} is not in the shared folder (it may still be syncing)."
            ) from e
        except OSError as e:
            raise TeamError(f"Cannot read {path.name} ({e.strerror or e}).") from e


class GitHubStore:
    """Write-once files in a private GitHub repository, through the Contents API.

    The repository holds the same layout as the shared folder. One shared access
    token (fine-grained, limited to this repository, Contents read and write) is
    all the application needs; nobody signs in. Git cannot hold empty folders, so
    a folder exists once the first file in it has been written. Files are only
    ever created: the API refuses to replace a file unless it is given the old
    file's version, and this class never gives one.
    """

    def __init__(self, repo, token, branch="", api=None, timeout=20):
        self.repo = str(repo).strip().strip("/")
        self.token = str(token).strip()
        self.branch = str(branch).strip()
        self.api = (api or GITHUB_API).rstrip("/")
        self.timeout = timeout
        self.cache = {}  # files never change once written, so reads can be remembered

    # -- plumbing ---------------------------------------------------------
    def request(self, method, path, body=None, raw=False, query=None):
        url = f"{self.api}/repos/{self.repo}{path}"
        params = dict(query or {})
        if self.branch and method == "GET":
            params["ref"] = self.branch  # writes name the branch in their body instead
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RaidBuilder-TeamRosters",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            try:
                return e.code, e.read()
            finally:
                e.close()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise TeamError(
                f"Cannot reach GitHub ({reason}). Check the internet connection and try again."
            ) from e

    @staticmethod
    def message(payload):
        try:
            return str(json.loads(payload).get("message", "")).strip()
        except (ValueError, AttributeError):
            return ""

    def fail(self, status, payload, action):
        detail = self.message(payload)
        if status == 401:
            return TeamError(
                "GitHub rejected the access token. It may have expired or been removed. "
                "Ask whoever set up the team for a new team code."
            )
        if status == 403 and "rate limit" in detail.lower():
            return TeamError("GitHub says too many requests were made. Wait a few minutes.")
        if status == 403:
            return TeamError(
                f"The token is not allowed to {action} in {self.repo}. It needs the "
                "Contents permission set to Read and write for this repository."
            )
        if status == 404:
            where = f"{self.repo}" + (f" (branch {self.branch})" if self.branch else "")
            return TeamError(
                f"GitHub could not find {where}. Check the repository name and that the "
                "token was given access to it."
            )
        if status >= 500:
            return TeamError(f"GitHub is having problems (error {status}). Try again shortly.")
        return TeamError(f"GitHub refused to {action} (error {status}: {detail or 'no details'}).")

    def contents(self, rel):
        parts = relative_parts(rel) if rel else []
        return "/contents/" + urllib.parse.quote("/".join(parts)) if parts else "/contents"

    # -- the store interface ---------------------------------------------
    def check(self):
        if not valid_repo(self.repo):
            raise TeamError("Enter the repository as owner/name, for example myguild/raid-rosters.")
        if not self.token:
            raise TeamError("Enter the team's GitHub access token in Team settings first.")
        status, payload = self.request("GET", "")
        if status != 200:
            raise self.fail(status, payload, "open the repository")
        try:
            permissions = json.loads(payload).get("permissions")
        except (ValueError, AttributeError):
            permissions = None
        if isinstance(permissions, dict) and permissions.get("push") is False:
            raise TeamError(
                f"The token can only read {self.repo}. It needs the Contents permission "
                "set to Read and write."
            )
        if self.branch:
            # Listing files on a missing branch looks the same as an empty repository.
            status, payload = self.request(
                "GET", "/branches/" + urllib.parse.quote(self.branch, safe="")
            )
            if status == 404:
                raise TeamError(
                    f"{self.repo} has no branch named {self.branch}. Correct the branch in "
                    "Settings, or leave it empty to use the repository's main branch."
                )
            if status != 200:
                raise self.fail(status, payload, "read the branch")

    def create(self, rel, data, *, unique=False):
        """Write a new file and return its relative path; never replaces a file."""
        parts = relative_parts(rel)
        stem, suffix = os.path.splitext(parts[-1])
        content = base64.b64encode(data).decode("ascii")
        for attempt in range(1, 100):
            name = parts[-1] if attempt == 1 else f"{stem}-{attempt}{suffix}"
            candidate = "/".join([*parts[:-1], name])
            body = {"message": f"Raid Builder: {candidate}", "content": content}
            if self.branch:
                body["branch"] = self.branch
            for retry in range(5):
                status, payload = self.request("PUT", self.contents(candidate), body)
                if status != 409:  # 409: another officer committed at the same moment
                    break
                time.sleep(0.25 * (retry + 1))
            if status in (200, 201):
                self.cache[candidate] = bytes(data)
                return candidate
            if status == 422 and "sha" in self.message(payload):
                if not unique:
                    raise FileExistsError(candidate)
                continue
            if status == 409:
                raise TeamError("GitHub was busy saving someone else's change. Try again.")
            raise self.fail(status, payload, "save a file")
        raise TeamError("Could not find an unused file name; try again.")

    def entries(self, rel):
        status, payload = self.request("GET", self.contents(rel))
        if status == 404:
            return []  # nothing there yet (also what an empty repository answers)
        if status != 200:
            raise self.fail(status, payload, "list files")
        try:
            listing = json.loads(payload)
        except ValueError as e:
            raise TeamError("GitHub sent an answer that could not be understood.") from e
        return [x for x in listing if isinstance(x, dict)] if isinstance(listing, list) else []

    def listdir(self, rel):
        return sorted(
            e["name"]
            for e in self.entries(rel)
            if e.get("type") == "file"
            and not e["name"].startswith(".")
            and not e["name"].endswith(".part")
        )

    def listdirs(self, rel):
        return sorted(
            e["name"]
            for e in self.entries(rel)
            if e.get("type") == "dir" and not e["name"].startswith(".")
        )

    def read(self, rel):
        if rel in self.cache:
            return self.cache[rel]
        relative_parts(rel)
        status, payload = self.request("GET", self.contents(rel), raw=True)
        name = rel.rsplit("/", 1)[-1]
        if status == 404:
            raise TeamError(f"{name} was not found in the repository (it may not have saved).")
        if status != 200:
            raise self.fail(status, payload, "read a file")
        if len(payload) > MAX_FILE_BYTES:
            raise TeamError(f"{name} is too large to be a roster file.")
        self.cache[rel] = payload
        return payload


def parse_json(data, label):
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as e:
        raise TeamError(f"{label} is not a readable roster file.") from e
    if not isinstance(doc, dict):
        raise TeamError(f"{label} is not a roster file.")
    return doc


def dump_json(doc):
    return (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


# --------------------------------------------------------------------------
# File contents
# --------------------------------------------------------------------------
def is_pug(player_id):
    return str(player_id).startswith("gui-extra-")


def real_signups(rows):
    """Rows of people who really signed up; PUGs are each officer's own what-if entries."""
    return [r for r in rows if r.get("hypothetical") != "yes"]


def person_key(entry):
    """Who a roster entry is, comparable between computers.

    PUG IDs only count positions in one officer's list, so PUGs go by name and class.
    """
    if is_pug(entry["player_id"]):
        return f"pug:{entry['name'].casefold()}:{str(entry.get('class', '')).lower()}"
    return entry["player_id"]


def signup_fingerprint(rows, cfg):
    """A short hash of who signed up for what; changes when signups change."""
    cols = [f"{n}_{r}" for n in cfg["nights"] for r in cfg["raids"]]
    canon = sorted(
        [
            str(row.get("player", "")),
            str(row.get("class", "")).lower(),
            str(row.get("spec", "")).lower(),
            str(row.get("role", "")).lower(),
            *[str(row.get(c, "")).strip().lower() for c in cols],
        ]
        for row in real_signups(rows)
    )
    return hashlib.sha256(json.dumps(canon, separators=(",", ":")).encode()).hexdigest()[:16]


def event_summary(sources):
    return {
        key: {
            "event_id": str(src.get("event_id", "")),
            "title": str(src.get("title", "")),
            "date": str(src.get("date", "")),
            **({"start": src["start"]} if isinstance(src.get("start"), int) else {}),
            **({"later_nights": src["later_nights"]} if src.get("later_nights") else {}),
            **({"leaders": src["leaders"]} if src.get("leaders") else {}),
        }
        for key, src in sorted(sources.items())
    }


def week_of(result):
    """The Tuesday lockout week of the loaded events, or a clear reason there is none."""
    try:
        return scheduled_week(result.get("event_sources", {}))
    except ValueError as e:
        raise TeamError(
            "Team rosters need dated Raid-Helper events from a single raid week. " + str(e)
        ) from e


def roster_entries(editor):
    """Everyone seated in the editor's current draft, with readable details."""
    entries = []
    for party, members in sorted(
        editor.layout.items(), key=lambda kv: (kv[0][0], str(kv[0][1]), kv[0][2])
    ):
        n, rid, g = party
        rc = editor.instances[rid]
        for pid, role in members:
            p = editor.profile(pid, party)
            entries.append(
                {
                    "night": n,
                    "raid_type": rc["raid_type"],
                    "run": rc["run"],
                    "party": g + 1,
                    "player_id": pid,
                    "name": p.char,
                    "role": role,
                    "class": p.cls,
                    "spec": p.spec_for_role(role),
                }
            )
    return entries


def roster_complete(editor):
    """True when the draft could be applied: every open raid is viable and well formed."""
    raw = editor.current["raw"]
    return not editor.current.get("structural_warnings") and all(
        viability.ready(raw["slots"].get((n, rid), []), editor.instances[rid])
        for n, rid in editor.active
    )


def build_proposal(editor, author, note="", parent=None, now=None):
    now = now or utc_now()
    result = editor.original
    author = str(author).strip()
    if not author:
        raise TeamError("Enter your name in Team settings first.")
    return {
        "schema": SCHEMA,
        "kind": PROPOSAL_KIND,
        "week": week_of(result),
        "author": author[:MAX_NAME_CHARS],
        "created_at": iso_time(now),
        "note": str(note).strip()[:MAX_NOTE_CHARS],
        "parent": parent,
        "events": event_summary(result.get("event_sources", {})),
        "signup_fingerprint": signup_fingerprint(editor.rows, editor.cfg),
        "complete": roster_complete(editor),
        "score": int(editor.current["score"]),
        "warnings": [str(w) for w in editor.current.get("warnings", [])][:25],
        "roster": roster_entries(editor),
        "onyxia_split": raid_types.onyxia_split(editor.cfg),
        # Rules the author knowingly broke in the editor; loading must not undo them.
        "rules_overridden": bool(
            editor.rule_issues(editor.layout) or editor.tentative_seats(editor.layout)
        ),
        "unsigned_overrides": [
            list(item) for item in sorted(editor.unsigned_assignments(editor.layout))
        ],
    }


def build_week_info(editor, author, now=None):
    result = editor.original
    return {
        "schema": SCHEMA,
        "kind": WEEK_KIND,
        "week": week_of(result),
        "created_at": iso_time(now or utc_now()),
        "created_by": str(author).strip()[:MAX_NAME_CHARS],
        "events": event_summary(result.get("event_sources", {})),
        "signup_fingerprint": signup_fingerprint(editor.rows, editor.cfg),
        "signups": deepcopy(real_signups(editor.rows)),
    }


def proposal_file_name(doc):
    note = slug(doc.get("note", ""), 40)
    return (
        f"{file_stamp(parse_time(doc['created_at']))}_{slug(doc['author'], 24) or 'officer'}"
        + (f"_{note}" if note else "")
        + ".json"
    )


def need(doc, key, kind, label):
    value = doc.get(key)
    if not isinstance(value, kind) or isinstance(value, bool) and kind is not bool:
        raise TeamError(f"{label} has an invalid {key!r}.")
    return value


def validate_proposal(doc, label="This proposal"):
    """Check a file written by someone else before any of it is used."""
    if doc.get("kind") != PROPOSAL_KIND:
        raise TeamError(f"{label} is not a roster proposal.")
    if doc.get("schema") != SCHEMA:
        raise TeamError(
            f"{label} was saved by a newer version of the app (schema {doc.get('schema')})."
        )
    if not valid_week(doc.get("week")):
        raise TeamError(f"{label} has an invalid week.")
    parse_time(doc.get("created_at"))
    if not need(doc, "author", str, label).strip():
        raise TeamError(f"{label} has no author.")
    split = doc.get("onyxia_split")
    if split is not None:
        try:
            if type(split) is not int:
                raise ValueError
            raid_types.split_size(split)
        except ValueError:
            raise TeamError(f"{label} has an invalid Onyxia split size.") from None
    roster = need(doc, "roster", list, label)
    for e in roster:
        if not isinstance(e, dict):
            raise TeamError(f"{label} has an invalid roster entry.")
        for key, kind in (
            ("night", str),
            ("raid_type", str),
            ("player_id", str),
            ("name", str),
            ("role", str),
        ):
            if not isinstance(e.get(key), kind) or not e[key]:
                raise TeamError(f"{label} has a roster entry without {key!r}.")
        for key in ("run", "party"):
            if type(e.get(key)) is not int or e[key] < 1:
                raise TeamError(f"{label} has a roster entry with an invalid {key!r}.")
        if e["role"] not in ROLES:
            raise TeamError(f"{label} has an unknown role {e['role']!r}.")
    overrides = doc.get("unsigned_overrides", [])
    if not isinstance(overrides, list) or any(
        not isinstance(x, list) or len(x) != 3 or not all(isinstance(i, str) for i in x)
        for x in overrides
    ):
        raise TeamError(f"{label} has invalid manual overrides.")
    return doc


def validate_final(doc, label="A final record"):
    if doc.get("kind") != FINAL_KIND or doc.get("schema") != SCHEMA:
        raise TeamError(f"{label} is not a final-roster record.")
    parse_time(doc.get("created_at"))
    if (
        not isinstance(doc.get("author"), str)
        or doc.get("proposal") is not None
        and not isinstance(doc.get("proposal"), str)
    ):
        raise TeamError(f"{label} is invalid.")
    return doc


ARCHIVE_NAME = re.compile(
    r"^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2}T\d{6}\.\d{6}Z)_(archive|restore)_.*\.json$"
)


def week_end(week):
    """The last day of a raid week's lockout: the Monday after its Tuesday."""
    return date.fromisoformat(week) + timedelta(days=6)


def can_archive(week, today=None):
    """A week can be archived once its lockout's last day (Monday) is in the past."""
    return valid_week(week) and week_end(week) < (today or date.today())


# --------------------------------------------------------------------------
# Repository: weeks, proposals and the final log
# --------------------------------------------------------------------------
def name_order(name):
    """Sort key putting 'x.json' before 'x-2.json' (the plain text order gets this wrong)."""
    stem = name[: -len(".json")] if name.endswith(".json") else name
    base, _, tail = stem.rpartition("-")
    if base and tail.isdigit():
        return base, int(tail)
    return stem, 1


class TeamRepo:
    def __init__(self, store):
        self.store = store

    def week_path(self, week, *parts):
        if not valid_week(week):
            raise TeamError(f"Invalid raid week: {week!r}.")
        return "/".join(("weeks", week, *parts))

    def ensure_week(self, week, info):
        """Create the week's folder the first time anyone saves. Returns True if created."""
        try:
            self.store.create(self.week_path(week, "week.json"), dump_json(info))
        except FileExistsError:
            return False
        return True

    def add_proposal(self, doc, week_info=None):
        validate_proposal(doc)
        week = doc["week"]
        if week_info is not None:
            self.ensure_week(week, week_info)
        return self.store.create(
            self.week_path(week, "proposals", proposal_file_name(doc)), dump_json(doc), unique=True
        ).rsplit("/", 1)[1]

    def weeks(self):
        """Raid weeks that have anything saved, newest first."""
        return sorted(
            (name for name in self.store.listdirs("weeks") if valid_week(name)), reverse=True
        )

    def archive_states(self):
        """{week: "archive" or "restore"} from the newest record of each week.

        One folder listing, no file reads.

        Archiving is a log like the final roster: every archive or restore adds a file
        named <week>_<UTC stamp>_<archive|restore>_<name>.json and the newest one wins.
        """
        newest = {}
        for name in self.store.listdir("archive"):
            found = ARCHIVE_NAME.match(name)
            if not found or not valid_week(found.group(1)):
                continue
            key = (found.group(2), *name_order(name))
            if found.group(1) not in newest or key > newest[found.group(1)][0]:
                newest[found.group(1)] = (key, found.group(3))
        return {week: state for week, (_, state) in newest.items()}

    def archived_weeks(self):
        return {week for week, state in self.archive_states().items() if state == "archive"}

    def archive_old(self, author, now=None, today=None):
        """Archive every finished week that was never archived or restored. Returns the weeks.

        A week an officer has restored is left alone, so restoring sticks.
        """
        seen = self.archive_states()
        done = []
        for week in sorted(self.weeks()):
            if week not in seen and can_archive(week, today):
                self.set_archived(week, True, author, now=now, today=today)
                done.append(week)
        return done

    def set_archived(self, week, archived, author, now=None, today=None):
        """Archive (or restore) a week. Only finished weeks can be archived."""
        now = now or utc_now()
        author = str(author).strip()
        if not author:
            raise TeamError("Enter your name in Team settings first.")
        if not valid_week(week):
            raise TeamError(f"Invalid raid week: {week!r}.")
        if archived and not can_archive(week, today):
            raise TeamError(
                f"Week {week} is not over until {week_end(week).isoformat()}, so it "
                "cannot be archived yet."
            )
        doc = {
            "schema": SCHEMA,
            "kind": ARCHIVE_KIND,
            "week": week,
            "archived": bool(archived),
            "author": author[:MAX_NAME_CHARS],
            "created_at": iso_time(now),
        }
        stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%M%S.%fZ")
        state = "archive" if archived else "restore"
        who = slug(author, 24) or "officer"
        return self.store.create(
            f"archive/{week}_{stamp}_{state}_{who}.json", dump_json(doc), unique=True
        )

    def week_info(self, week):
        """The week.json written by the first save: events and the signups they were built on."""
        label = f"The {week} week file"
        doc = parse_json(self.store.read(self.week_path(week, "week.json")), label)
        if (
            doc.get("kind") != WEEK_KIND
            or doc.get("schema") != SCHEMA
            or doc.get("week") != week
            or not isinstance(doc.get("signups"), list)
            or not isinstance(doc.get("events"), dict)
        ):
            raise TeamError(f"{label} is not a usable Team rosters file.")
        return doc

    def proposals(self, week):
        """(proposals newest first, problems). One bad file never hides the others."""
        found, problems = [], []
        folder = self.week_path(week, "proposals")
        for name in self.store.listdir(folder):
            if not name.endswith(".json"):
                continue
            try:
                doc = validate_proposal(parse_json(self.store.read(f"{folder}/{name}"), name), name)
                if doc["week"] != week:
                    raise TeamError(f"{name} belongs to week {doc['week']}.")
            except TeamError as e:
                problems.append(str(e))
                continue
            found.append({"name": name, "doc": doc})
        found.sort(
            key=lambda item: (item["doc"]["created_at"], *name_order(item["name"])), reverse=True
        )
        return found, problems

    def load_proposal(self, week, name):
        folder = self.week_path(week, "proposals")
        return validate_proposal(parse_json(self.store.read(f"{folder}/{name}"), name), name)

    def finals(self, week):
        folder = self.week_path(week, "final")
        records, problems = [], []
        for name in self.store.listdir(folder):
            if not name.endswith(".json"):
                continue
            try:
                doc = validate_final(parse_json(self.store.read(f"{folder}/{name}"), name), name)
            except TeamError as e:
                problems.append(str(e))
                continue
            records.append({"name": name, **doc})
        records.sort(key=lambda r: (r["created_at"], *name_order(r["name"])))
        return records, problems

    def current_final(self, week):
        """The newest final record, or None if nothing is final (or it was cleared)."""
        records, _ = self.finals(week)
        return records[-1] if records and records[-1]["proposal"] else None

    def set_final(self, week, proposal, author, note="", now=None):
        """Record the final choice (proposal=None clears it). Earlier records stay as history."""
        now = now or utc_now()
        author = str(author).strip()
        if not author:
            raise TeamError("Enter your name in Team settings first.")
        if proposal is not None and proposal not in self.store.listdir(
            self.week_path(week, "proposals")
        ):
            raise TeamError(f"{proposal} is not in the shared folder (it may still be syncing).")
        doc = {
            "schema": SCHEMA,
            "kind": FINAL_KIND,
            "week": week,
            "proposal": proposal,
            "author": author[:MAX_NAME_CHARS],
            "created_at": iso_time(now),
            "note": str(note).strip()[:MAX_NOTE_CHARS],
        }
        # Microseconds keep two quick changes in the right order.
        stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%M%S.%fZ")
        who = slug(author, 24) or "officer"
        return self.store.create(
            self.week_path(week, "final", f"{stamp}_{who}.json"), dump_json(doc), unique=True
        )


_github_stores = {}  # the one GitHub store in use, by its settings


def open_repo(settings):
    """A checked repository for this computer's settings."""
    if settings.get("backend") == "github":
        # Keep the store: files never change once written, so what was read stays read
        # and a refresh only downloads rosters that are new.
        key = (GITHUB_API, *(settings.get(k, "") for k in ("repo", "token", "branch")))
        store = _github_stores.get(key) or GitHubStore(*key[1:])
        _github_stores.clear()
        _github_stores[key] = store
    else:
        store = FolderStore(settings.get("folder", ""))
    store.check()
    return TeamRepo(store)


def save_proposal(repo, editor, author, note="", parent=None, now=None):
    """Write the editor's current draft as a new proposal; returns its file name."""
    return repo.add_proposal(*proposal_files(editor, author, note, parent, now))


def proposal_files(editor, author, note="", parent=None, now=None):
    """(proposal, week info) to write for the editor's current draft."""
    now = now or utc_now()
    return build_proposal(editor, author, note, parent, now), build_week_info(editor, author, now)


# --------------------------------------------------------------------------
# Comparing and importing
# --------------------------------------------------------------------------
def placements(doc):
    out = {}
    for e in doc["roster"]:
        item = out.setdefault(person_key(e), {"name": e["name"], "seats": set()})
        item["seats"].add((e["night"], e["raid_type"]))
    return out


def seat_text(seats, cfg):
    if not seats:
        return "not rostered"
    return "; ".join(
        f"{cfg['nights'].get(n, n)} {cfg['raids'].get(t, {}).get('name', t)}"
        for n, t in sorted(seats)
    )


def roster_changes(doc, other):
    """Players whose raids differ between two proposals: [(name, doc seats, other seats)]."""
    a, b = placements(doc), placements(other)
    changes = []
    for pid in sorted(set(a) | set(b), key=lambda p: (a.get(p) or b[p])["name"].casefold()):
        mine, theirs = a.get(pid, {}).get("seats", set()), b.get(pid, {}).get("seats", set())
        if mine != theirs:
            changes.append(((a.get(pid) or b[pid])["name"], mine, theirs))
    return changes


ROLE_ORDER = {"tank": 0, "healer": 1, "dps": 2}
CHANGE_ORDER = ("new", "dropped", "moved", "adjusted")


def raid_label(cfg, key):
    """'Tuesday Barrow Deeps' (plus ' #2' for a second run) for a (night, raid type, run) key."""
    night, raid_type, run = key
    name = cfg["raids"].get(raid_type, {}).get("name", raid_type)
    return f"{raid_types.night_name(cfg, night)} {name}" + (f" #{run}" if run > 1 else "")


def seat_map(doc):
    """{person: {(night, raid type, run): (party, role)}} and {person: name}."""
    seats, names = {}, {}
    for e in doc["roster"]:
        pid = person_key(e)
        names[pid] = e["name"]
        seats.setdefault(pid, {})[e["night"], e["raid_type"], e["run"]] = (
            e["party"],
            e["role"],
        )
    return seats, names


def diff_rosters(before, after, cfg):
    """What changed from one roster to another, ready to draw.

    Returns {"counts", "players", "raids", "score"}. `players` lists everyone who
    changed (kind new / dropped / moved / adjusted) with readable before and after
    text. `raids` is, per raid, per party, the players there with a state:
    same, in (arrived), out (left), role (same seat, new role).
    """
    b_seats, b_names = seat_map(before)
    a_seats, a_names = seat_map(after)
    players, counts = [], dict.fromkeys((*CHANGE_ORDER, "unchanged"), 0)
    parties = {}  # (raid key, party) -> cells

    def cell(raid, party, pid, name, role, state, note=""):
        parties.setdefault((raid, party), []).append(
            {"player_id": pid, "name": name, "role": role, "state": state, "note": note}
        )

    def where(seats, raid):
        party, role = seats[raid]
        return f"{raid_label(cfg, raid)}, party {party} ({role})"

    for pid in sorted(set(b_seats) | set(a_seats)):
        b, a = b_seats.get(pid, {}), a_seats.get(pid, {})
        name = a_names.get(pid) or b_names[pid]
        if not b:
            kind = "new"
        elif not a:
            kind = "dropped"
        elif set(a) != set(b):
            kind = "moved"
        elif a != b:
            kind = "adjusted"
        else:
            kind = "unchanged"
        counts[kind] += 1
        if kind != "unchanged":
            players.append(
                {
                    "player_id": pid,
                    "name": name,
                    "kind": kind,
                    "before": "; ".join(where(b, r) for r in sorted(b)) or "not rostered",
                    "after": "; ".join(where(a, r) for r in sorted(a)) or "not rostered",
                }
            )
        for raid in sorted(set(a) | set(b)):
            was, now = b.get(raid), a.get(raid)
            others_before = ", ".join(raid_label(cfg, r) for r in sorted(b) if r != raid)
            others_after = ", ".join(raid_label(cfg, r) for r in sorted(a) if r != raid)
            if was and now and was[0] == now[0]:
                if was[1] == now[1]:
                    cell(raid, now[0], pid, name, now[1], "same")
                else:
                    cell(raid, now[0], pid, name, now[1], "role", f"{was[1]} to {now[1]}")
            elif was and now:
                cell(raid, was[0], pid, name, was[1], "out", f"to party {now[0]}")
                cell(raid, now[0], pid, name, now[1], "in", f"from party {was[0]}")
            elif now:
                note = f"from {others_before}" if others_before else "new to the roster"
                cell(raid, now[0], pid, name, now[1], "in", note)
            else:
                note = f"now in {others_after}" if others_after else "no longer rostered"
                cell(raid, was[0], pid, name, was[1], "out", note)
    players.sort(key=lambda p: (CHANGE_ORDER.index(p["kind"]), p["name"].casefold()))
    counts["open"] = counts["newly_open"] = 0
    group = cfg.get("group_size", 5)

    def seated(doc, raid):
        taken = {}
        for e in doc["roster"]:
            if (e["night"], e["raid_type"], e["run"]) == raid:
                taken[e["party"]] = taken.get(e["party"], 0) + 1
        return taken

    for raid in sorted({r for (r, _) in parties}):
        now, was = seated(after, raid), seated(before, raid)
        if not now:
            continue  # the raid is not run in the "to" roster, so it has no seats to fill
        size = cfg["raids"].get(raid[1], {}).get("size", group * len(now))
        if raid_types.is_separate(raid[1]):
            size = raid_types.onyxia_rules(after.get("onyxia_split"))["size"]
        for party in range(1, -(-size // group) + 1):
            capacity = min(group, size - (party - 1) * group)
            vacant = capacity - now.get(party, 0)
            if vacant <= 0:
                continue
            was_vacant = capacity - was.get(party, 0) if was else 0
            fresh = max(0, vacant - was_vacant)
            for i in range(vacant):
                new = i >= vacant - fresh
                parties.setdefault((raid, party), []).append(
                    {
                        "player_id": None,
                        "name": "Open seat",
                        "role": "",
                        "state": "open",
                        "note": "newly open" if new else "still open",
                        "new": new,
                    }
                )
            counts["open"] += vacant
            counts["newly_open"] += fresh
    raids = {}
    for (raid, party), cells in sorted(parties.items()):
        cells.sort(
            key=lambda c: (
                {"out": 1, "open": 2}.get(c["state"], 0),
                ROLE_ORDER.get(c["role"], 9),
                c["name"].casefold(),
            )
        )
        raids.setdefault(raid, []).append((party, cells))
    return {
        "counts": counts,
        "players": players,
        "raids": sorted(raids.items()),
        "score": (before.get("score"), after.get("score")),
    }


def proposal_structure(editor, doc):
    """Open raids and empty parties the proposal needs, mapped onto this editor's raids."""
    active = set()
    for e in doc["roster"]:
        if e["night"] not in {*editor.cfg["nights"], *raid_types.night_keys(editor.cfg)}:
            raise TeamError(f"The proposal uses an unknown night ({e['night']}).")
        editor.add_night(e["night"])
        rids = editor.by_type.get(e["raid_type"])
        if not rids or e["run"] > len(rids):
            name = editor.cfg["raids"].get(e["raid_type"], {}).get("name", e["raid_type"])
            raise TeamError(
                f"The proposal runs {name} (run {e['run']}), which the signups loaded now "
                "cannot open. Load the same signups the proposal was built on."
            )
        active.add((e["night"], rids[e["run"] - 1]))
    layout = {}
    for n, rid in sorted(active, key=lambda k: (k[0], str(k[1]))):
        for g in range(-(-editor.instances[rid]["size"] // editor.gsize)):
            layout[n, rid, g] = []
    return layout, active


def with_onyxia(result, request, doc):
    """(result, request) set up for the way the proposal runs Onyxia: whole or as splits.

    Seats in another size of Onyxia do not carry over, so the current ones are cleared.
    """
    split = doc.get("onyxia_split")
    if (
        not any(raid_types.is_separate(e["raid_type"]) for e in doc["roster"])
        or raid_types.onyxia_split(request["config"]) == split
    ):
        return result, request
    cfg = raid_types.with_onyxia(request["config"], split)
    rosters = [r for r in result["rosters"] if not raid_types.is_separate(r["raid_type"])]
    return {**result, "rosters": rosters}, {**request, "config": cfg}


def with_pugs(result, request, doc):
    """Bring a proposal's PUGs along: (result, request, doc) ready for the editor.

    A PUG already in the loaded list (same name and class) is reused. Others are added
    for exactly the raids the roster seats them in. Nothing passed in is changed.
    """
    pugs = {}
    for e in doc["roster"]:
        if is_pug(e["player_id"]):
            pugs.setdefault(person_key(e), []).append(e)
    if not pugs:
        return result, request, doc
    rows = deepcopy(result["planning_rows"])
    recruits = deepcopy(request.get("recruits", []))
    local = {
        f"pug:{r['character'].casefold()}:{r['class'].lower()}": r
        for r in rows
        if r.get("hypothetical") == "yes"
    }
    names = {str(r["character"]).casefold() for r in rows}
    ids = {str(r["player"]).casefold() for r in rows}
    new_ids = {}
    for key, seats in pugs.items():
        first, wanted = seats[0], [f"{e['night']}_{e['raid_type']}" for e in seats]
        row = local.get(key)
        if row is None:
            name, n = first["name"], 2
            while name.casefold() in names:
                name, n = f"{first['name']} {n}", n + 1
            number = len(ids) + 1
            while f"gui-extra-{number}" in ids:
                number += 1
            row = {
                "player": f"gui-extra-{number}",
                "character": name,
                **{k: str(first.get(k, "")).lower() for k in ("class", "spec", "role")},
                "hypothetical": "yes",
            }
            names.add(name.casefold())
            ids.add(row["player"])
            rows.append(row)
            recruits.append(
                {"name": name, **{k: row[k] for k in ("class", "spec", "role")}, "availability": []}
            )
        for e, column in zip(seats, wanted, strict=True):
            if not row.get(column):
                row[column] = "yes"
                for k in ("class", "spec", "role"):
                    row[f"{column}_{k}"] = str(e.get(k, "")).lower()
        for rec in recruits:
            if rec["name"].casefold() == row["character"].casefold():
                rec["availability"] = sorted({*rec["availability"], *wanted})
        new_ids.update((e["player_id"], row["player"]) for e in seats)
    doc = deepcopy(doc)
    for e in doc["roster"]:
        e["player_id"] = new_ids.get(e["player_id"], e["player_id"])
    doc["unsigned_overrides"] = [
        [new_ids.get(pid, pid), n, t] for pid, n, t in doc.get("unsigned_overrides", [])
    ]
    return {**result, "planning_rows": rows}, {**request, "recruits": recruits}, doc


def import_proposal(editor, doc, name=None):
    """Load a proposal into the roster editor as a draft. Returns a report dict.

    Players who can no longer be seated (not in the loaded signups, no longer
    signed up, or in conflict) are left out with a note, so an officer can fill
    the open seats by hand. A seat the original author approved as a manual
    override stays approved. Same raids as the current draft: the import is one
    undoable step. Different raids: the proposal becomes the starting point.
    """
    validate_proposal(doc)
    structure, active = proposal_structure(editor, doc)
    cfg = editor.cfg
    approved = {tuple(item) for item in doc.get("unsigned_overrides", [])}
    allowed = approved | editor.unsigned_assignments(editor.layout)
    notes, placed, carried = [], 0, []
    layout = deepcopy(structure)
    order = sorted(
        doc["roster"],
        key=lambda e: (e["night"], e["raid_type"], e["run"], e["party"], e["player_id"]),
    )
    with editor.trial_structure(structure, active):
        for e in order:
            pid, n, t = e["player_id"], e["night"], e["raid_type"]
            rid = editor.by_type[t][e["run"] - 1]
            party = (n, rid, e["party"] - 1)
            who = e["name"]
            where = f"{cfg['nights'][n]} / {editor.instances[rid]['name']}"
            if party not in layout:
                notes.append(
                    f"{who}: party {e['party']} does not exist in {where}; seat left open."
                )
                continue
            player = editor.by_id.get(pid)
            if player is None:
                notes.append(f"{who}: not in the loaded signups; seat in {where} left open.")
                continue
            unsigned = (n, t) not in player.avail
            if unsigned and (pid, n, t) not in allowed:
                notes.append(f"{who}: no longer signed up for {where}; seat left open.")
                continue
            if unsigned and not player.avail:
                notes.append(f"{who}: has no usable signups; seat in {where} left open.")
                continue
            trial = deepcopy(layout)
            trial[party].append((pid, e["role"]))
            try:
                editor.validate(
                    trial,
                    rules=not doc.get("rules_overridden"),
                    allow_draft=True,
                    approved_unsigned=allowed,
                )
            except ValueError as exc:
                notes.append(f"{who}: {str(exc).rstrip('.')}; seat in {where} left open.")
                continue
            layout = trial
            placed += 1
            if unsigned:
                carried.append(f"{who} ({where})")
    structure_changed = set(layout) != set(editor.original_layout)
    if structure_changed:
        editor.adopt(layout, active)
    else:
        editor.accept_unopened(layout)
        editor.commit(layout, approved_unsigned=allowed, note="Loaded a team roster")
    editor.team_parent = name
    return {
        "placed": placed,
        "total": len(doc["roster"]),
        "notes": notes,
        "overrides": carried,
        "structure_changed": structure_changed,
        "unopened": editor.unopened_notices(layout),
        "signups_changed": doc.get("signup_fingerprint") != signup_fingerprint(editor.rows, cfg),
    }
