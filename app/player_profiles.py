"""Portable local profile store; signup data always owns weekly availability."""

import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path

from raid_paths import DATA_DIR, migrate_local_file
from raid_signup_profiles import SIGNED
from raid_wcl import (
    character_id,
    find_record,
    target_key,
    validate_records,
    validate_report_characters,
    validate_score,
    validate_target,
)

PROFILE_PATH = DATA_DIR / "player_profiles.json"
SOURCE = "raid-helper"  # the only signup source; names the section in the saved file
SPEC_OPTIONS = {
    "tank": {"warrior": ("protection",), "paladin": ("protection",), "druid": ("feral",)},
    "healer": {
        "priest": ("holy", "discipline"),
        "shaman": ("restoration",),
        "druid": ("restoration",),
        "paladin": ("holy",),
    },
    "dps": {
        "mage": ("fire", "arcane", "frost"),
        "warrior": ("fury", "arms"),
        "paladin": ("retribution",),
        "druid": ("balance", "feral"),
        "shaman": ("enhancement", "elemental"),
        "priest": ("shadow",),
        "hunter": ("marksmanship", "survival", "beast mastery"),
        "rogue": ("combat", "assassination", "subtlety"),
        "warlock": ("affliction", "destruction", "demonology"),
    },
}


def require_active_source(source):
    if source != SOURCE:
        raise ValueError("Use Raid-Helper player profiles.")


def normalized(row):
    return {str(k).strip().lower(): v or "" for k, v in row.items() if k}


def eligible_identity(row, source):
    if source != SOURCE:
        return None
    row = normalized(row)
    uid = str(row.get("player", "")).strip().casefold()
    if not uid or uid.startswith("gui-extra-") or row.get("hypothetical") == "yes":
        return None
    if source == "raid-helper" and row.get("profile_id_stable") != "yes":
        return None
    return uid


def validate_offspecs(mapping):
    if not isinstance(mapping, dict):
        raise ValueError("Confirmed offspecs must be a class/role mapping.")
    for cls, roles in mapping.items():
        if not isinstance(roles, dict):
            raise ValueError("Invalid confirmed offspec roles.")
        for role, spec in roles.items():
            if spec not in SPEC_OPTIONS.get(role, {}).get(cls, ()):
                raise ValueError(f"Unsupported confirmed spec: {cls}/{role}/{spec}.")
    return deepcopy(mapping)


def _new_profile(name):
    """Return independent defaults for new and older profile records."""
    return {
        "last_name": name,
        "label": "",
        "rank": "",
        "notes": "",
        "aliases": [],
        "observed": [],
        "confirmed": {},
        "low_priority": False,
        "raid_lead": False,
        "raid_lead_by_officer": False,  # an officer's choice is never changed automatically
        "raid_lead_reason": "",
        "wcl_records": [],
    }


class ProfileStore:
    def __init__(self, path=PROFILE_PATH):
        self.path = (
            migrate_local_file(PROFILE_PATH.name) if Path(path) == PROFILE_PATH else Path(path)
        )
        self.data = {SOURCE: {}}
        self.relationships = {SOURCE: []}
        self.wcl_pending = {SOURCE: []}
        self._loaded_bytes = self.path.read_bytes() if self.path.exists() else None
        if self._loaded_bytes is not None:
            doc = json.loads(self._loaded_bytes.decode("utf-8"))
            if (
                not isinstance(doc, dict)
                or doc.get("version") != 1
                or not isinstance(doc.get("profiles"), dict)
            ):
                raise ValueError("Unrecognized player profile file format.")
            for s, records in doc["profiles"].items():
                if not isinstance(records, dict):
                    raise ValueError("Invalid profile source.")
                if s != SOURCE:
                    # Left by an older version. Carry it through saves untouched.
                    if records:
                        self.data[s] = deepcopy(records)
                    continue
                for uid, p in records.items():
                    if (
                        not isinstance(p, dict)
                        or not isinstance(p.get("aliases", []), list)
                        or not isinstance(p.get("observed", []), list)
                    ):
                        raise ValueError("Invalid player profile record.")
                    if not all(isinstance(v, str) for v in p.get("aliases", [])):
                        raise ValueError("Invalid profile aliases.")
                    if not all(
                        isinstance(v, dict)
                        and all(isinstance(v.get(k), str) for k in ("class", "spec", "role"))
                        for v in p.get("observed", [])
                    ):
                        raise ValueError("Invalid observed specs.")
                    for key in ("last_name", "label", "rank", "notes"):
                        if key in p and not isinstance(p[key], str):
                            raise ValueError("Invalid profile text.")
                    validate_offspecs(p.get("confirmed", {}))
                    if not isinstance(p.get("low_priority", False), bool):
                        raise ValueError("Invalid low roster priority flag.")
                    if not all(
                        isinstance(p.get(k, False), bool)
                        for k in ("raid_lead", "raid_lead_by_officer")
                    ) or not isinstance(p.get("raid_lead_reason", ""), str):
                        raise ValueError("Invalid raid lead flag.")
                    defaults = _new_profile(uid)
                    defaults.update(p)
                    defaults["wcl_records"] = validate_records(defaults["wcl_records"])
                    # Prior releases used Blizzard class IDs. A legacy parse for
                    # any affected class is unverified and must be refreshed.
                    # Preserve character links and all unrelated profile data.
                    for record in defaults["wcl_records"]:
                        score = record["score"]
                        cls = record["target"]["class"]
                        if score and (
                            score.get("verified_class") not in (None, cls)
                            or (score.get("verified_class") is None and cls != "hunter")
                        ):
                            record["score"] = None
                    self.data[s][uid] = defaults
            saved = doc.get("relationships", {})
            if not isinstance(saved, dict):
                raise ValueError("Invalid saved relationships.")
            for source, pairs in saved.items():
                if not isinstance(pairs, list):
                    raise ValueError("Invalid relationship source.")
                if source != SOURCE:
                    if pairs:
                        self.relationships[source] = deepcopy(pairs)
                    continue
                seen = set()
                for pair in pairs:
                    pair = validate_relationship(pair, self.data[source])
                    key = (pair["a"], pair["b"])
                    if key in seen:
                        raise ValueError("Duplicate player relationship.")
                    seen.add(key)
                    self.relationships[source].append(pair)

            pending = doc.get("wcl_pending", {})
            if not isinstance(pending, dict):
                raise ValueError("Invalid pending WCL character list.")
            for source, characters in pending.items():
                if source == SOURCE:
                    self.wcl_pending[source] = validate_report_characters(characters)
                elif characters:
                    self.wcl_pending[source] = deepcopy(characters)

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self._loaded_bytes:
            raise ValueError(
                "Player profile file changed outside this session. Reopen the application before saving."
            )
        fd, temp = tempfile.mkstemp(
            prefix=".player_profiles-", suffix=".json", dir=self.path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "version": 1,
                        "profiles": self.data,
                        "relationships": self.relationships,
                        "wcl_pending": self.wcl_pending,
                    },
                    f,
                    indent=2,
                    ensure_ascii=False,
                )
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, self.path)
            self._loaded_bytes = self.path.read_bytes()
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    def observe(self, rows, source, nights, raids):
        """Remember real identities and observed specs, never saved availability."""
        require_active_source(source)
        before = deepcopy(self.data)
        for raw in rows:
            row = normalized(raw)
            uid = eligible_identity(row, source)
            if uid is None:
                continue
            name = str(row.get("character") or uid).strip()
            p = self.data[source].setdefault(uid, _new_profile(name))
            p["last_name"] = name
            if name not in p["aliases"]:
                p["aliases"].append(name)
            for n in nights:
                for t in raids:
                    col = f"{n}_{t}"
                    if str(row.get(col, "")).strip().lower() not in SIGNED:
                        continue
                    observed = {
                        k: str(row.get(f"{col}_{k}") or row.get(k, "")).strip().lower()
                        for k in ("class", "spec", "role")
                    }
                    if observed["class"] and observed["spec"] and observed not in p["observed"]:
                        p["observed"].append(observed)
        if self.data != before:
            try:
                self.save()
            except Exception:
                self.data = before
                raise

    def update(
        self,
        source,
        uid,
        *,
        label,
        notes,
        confirmed,
        low_priority=None,
        raid_lead=None,
        rank=None,
    ):
        require_active_source(source)
        new = deepcopy(self.data[source][uid])
        new.update(
            label=label.strip(),
            notes=notes.strip(),
            confirmed=validate_offspecs(confirmed),
        )
        # Guild rank is mothballed. Preserve existing legacy metadata on
        # every normal profile save. The explicit keyword remains available
        # for backward compatibility and a potential future reactivation.
        if rank is not None:
            new["rank"] = rank.strip()
        if low_priority is not None:
            if not isinstance(low_priority, bool):
                raise ValueError("Invalid low roster priority flag.")
            new["low_priority"] = low_priority
        if raid_lead is not None:
            if not isinstance(raid_lead, bool):
                raise ValueError("Invalid raid lead flag.")
            if raid_lead != new["raid_lead"]:
                new.update(raid_lead=raid_lead, raid_lead_by_officer=True, raid_lead_reason="")
        old = self.data[source][uid]
        self.data[source][uid] = new
        try:
            self.save()
        except Exception:
            self.data[source][uid] = old
            raise

    def wcl_cache(self, source):
        require_active_source(source)
        return {
            uid: deepcopy(p["wcl_records"])
            for uid, p in self.data[source].items()
            if p.get("wcl_records")
        }

    def pending_wcl_characters(self, source):
        """Only unowned report characters; no inferred player profiles."""
        require_active_source(source)
        linked = {r["character_id"] for records in self.wcl_cache(source).values() for r in records}
        return deepcopy([c for c in self.wcl_pending[source] if c["id"] not in linked])

    def wcl_record(self, source, uid, target):
        require_active_source(source)
        return deepcopy(find_record(self.data[source].get(uid, {}).get("wcl_records", []), target))

    def _save_wcl_records(self, source, uid, records):
        require_active_source(source)
        p = self.data[source][uid]
        old = deepcopy(p.get("wcl_records", []))
        p["wcl_records"] = validate_records(records)
        try:
            self.save()
        except Exception:
            p["wcl_records"] = old
            raise

    def link_wcl(self, source, uid, target, ident):
        require_active_source(source)
        target = validate_target(target)
        ident = character_id(ident)
        records = deepcopy(self.data[source][uid].get("wcl_records", []))
        previous = find_record(records, target)
        if previous and previous["character_id"] == ident:
            return
        records = [r for r in records if target_key(r["target"]) != target_key(target)]
        records.append(dict(target=target, character_id=ident, score=None))
        self._save_wcl_records(source, uid, records)

    def link_wcl_batch(self, source, links, *, report_characters=None):
        """Atomically save reviewed links and optional unresolved report metadata."""
        require_active_source(source)
        pending = {}
        owners = {}
        seen = {}
        for uid, records in self.wcl_cache(source).items():
            for r in records:
                owners.setdefault(r["character_id"], set()).add(uid)
        changed = 0
        for uid, target, ident in links:
            if uid not in self.data[source]:
                raise ValueError("Player profile no longer exists.")
            target = validate_target(target)
            ident = character_id(ident)
            key = (uid, target_key(target))
            if key in seen and seen[key] != ident:
                raise ValueError("Conflicting character assignments for one signup.")
            seen[key] = ident
            if owners.get(ident, set()) - {uid}:
                raise ValueError(
                    f"WCL character ID {ident} is already linked to a different player. Resolve the existing link first."
                )
            owners.setdefault(ident, set()).add(uid)
            records = pending.setdefault(
                uid, deepcopy(self.data[source][uid].get("wcl_records", []))
            )
            previous = find_record(records, target)
            if previous and previous["character_id"] == ident:
                continue
            records[:] = [r for r in records if target_key(r["target"]) != target_key(target)]
            records.append(dict(target=target, character_id=ident, score=None))
            changed += 1
        old_pending = self.wcl_pending[source]
        new_pending = old_pending
        if report_characters is not None:
            incoming = validate_report_characters(report_characters)
            merged = validate_report_characters(old_pending + incoming)
            final_ids = {
                r["character_id"]
                for uid, profile in self.data[source].items()
                for r in pending.get(uid, profile.get("wcl_records", []))
            }
            new_pending = [c for c in merged if c["id"] not in final_ids]
        if not changed and new_pending == old_pending:
            return 0
        validated = {uid: validate_records(records) for uid, records in pending.items()}
        before = {uid: self.data[source][uid]["wcl_records"] for uid in validated}
        try:
            for uid, records in validated.items():
                self.data[source][uid]["wcl_records"] = records
            self.wcl_pending[source] = new_pending
            self.save()
        except Exception:
            for uid, records in before.items():
                self.data[source][uid]["wcl_records"] = records
            self.wcl_pending[source] = old_pending
            raise
        return changed

    def unlink_wcl(self, source, uid, target):
        require_active_source(source)
        records = [
            r
            for r in self.data[source][uid].get("wcl_records", [])
            if target_key(r["target"]) != target_key(target)
        ]
        self._save_wcl_records(source, uid, records)

    def save_wcl_score(self, source, uid, target, ident, score):
        require_active_source(source)
        records = deepcopy(self.data[source][uid].get("wcl_records", []))
        entry = find_record(records, target)
        if not entry or entry["character_id"] != ident:
            raise ValueError("WCL character link changed; refresh again.")
        entry["score"] = validate_score(score, entry["target"])
        self._save_wcl_records(source, uid, records)

    def relationship_pairs(self, source):
        require_active_source(source)
        return deepcopy(self.relationships[source])

    def set_relationship(self, source, a, b, kind):
        require_active_source(source)
        pair = validate_relationship(dict(a=a, b=b, kind=kind), self.data[source])
        old = self.relationships[source]
        self.relationships[source] = [
            p for p in old if (p["a"], p["b"]) != (pair["a"], pair["b"])
        ] + [pair]
        try:
            self.save()
        except Exception:
            self.relationships[source] = old
            raise

    def remove_relationship(self, source, a, b):
        require_active_source(source)
        a, b = sorted((a, b))
        old = self.relationships[source]
        self.relationships[source] = [p for p in old if (p["a"], p["b"]) != (a, b)]
        try:
            self.save()
        except Exception:
            self.relationships[source] = old
            raise

    def low_priority_ids(self, source):
        """Private identity-level flags, scoped to a signup source."""
        require_active_source(source)
        return sorted(uid for uid, p in self.data[source].items() if p.get("low_priority", False))

    def raid_lead_ids(self, source):
        """The people marked as raid leads, whatever character they sign up with."""
        require_active_source(source)
        return sorted(uid for uid, p in self.data[source].items() if p.get("raid_lead", False))

    def not_raid_lead_ids(self, source):
        """The people an officer unticked, so a signup does not make them a raid lead."""
        require_active_source(source)
        return sorted(
            uid
            for uid, p in self.data[source].items()
            if p.get("raid_lead_by_officer") and not p.get("raid_lead")
        )

    def mark_raid_leads(self, source, reasons):
        """Tick raid lead for {user ID: reason}; returns the IDs that are new."""
        require_active_source(source)
        marked = [
            uid
            for uid in sorted(reasons)
            if (p := self.data[source].get(uid))
            and not p["raid_lead"]
            and not p["raid_lead_by_officer"]
        ]
        for uid in marked:
            self.data[source][uid].update(raid_lead=True, raid_lead_reason=reasons[uid])
        if marked:
            try:
                self.save()
            except Exception:
                for uid in marked:
                    self.data[source][uid].update(raid_lead=False, raid_lead_reason="")
                raise
        return marked

    def overrides(self, source):
        require_active_source(source)
        return {
            uid: deepcopy(p["confirmed"])
            for uid, p in self.data[source].items()
            if p.get("confirmed")
        }


def restrict_overrides(rows, source, mapping):
    """Prevent a fallback name or hypothetical ID inheriting a saved profile."""
    if not mapping:
        return {}
    ids = {eligible_identity(row, source) for row in rows}
    return {uid: validate_offspecs(specs) for uid, specs in mapping.items() if uid in ids}


def restrict_flagged(rows, source, ids):
    """Do not inherit flags through fallback names or hypothetical recruits."""
    eligible = {eligible_identity(row, source) for row in rows}
    return sorted(set(ids or ()) & (eligible - {None}))


def validate_relationship(pair, records):
    if not isinstance(pair, dict) or not all(
        isinstance(pair.get(k), str) for k in ("a", "b", "kind")
    ):
        raise ValueError("Invalid player relationship.")
    a, b = sorted((pair["a"], pair["b"]))
    if a == b or a not in records or b not in records:
        raise ValueError("Choose two different known players from the same signup source.")
    if pair["kind"] not in ("friend", "avoid"):
        raise ValueError("Choose a friend or avoidance preference.")
    return dict(a=a, b=b, kind=pair["kind"])


def restrict_relationships(rows, source, pairs):
    ids = {uid for row in rows if (uid := eligible_identity(row, source)) is not None}
    result = []
    seen = set()
    for pair in pairs:
        if pair["a"] not in ids or pair["b"] not in ids:
            continue
        p = validate_relationship(pair, ids)
        key = (p["a"], p["b"])
        if key in seen:
            raise ValueError("Duplicate player relationship.")
        seen.add(key)
        result.append(p)
    return result
