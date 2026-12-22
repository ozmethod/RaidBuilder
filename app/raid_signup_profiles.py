"""Shared signup normalization; never changes a player's event availability."""

import csv

# Retain the legacy implementation for developer regression coverage. Neither
# the GUI nor configuration exposes a way to enable it in normal builds.
CSV_ENABLED = False


def require_signup_mode(mode):
    if mode == "events" or (mode == "csv" and CSV_ENABLED):
        return
    raise ValueError("Use Raid-Helper event links, IDs or saved JSON files.")


SIGNED = {"yes", "y", "x", "1", "true", "signed"}
ABSENT = {"absent", "abs"}
SIGNUP_WEIGHTS = {
    "available": ("confirmed_signup", 1500),
    "bench": ("bench_signup", 1450),
    "late": ("late_signup", 500),
    "tentative": ("tentative_signup", 0),
}
ROLE_ALIASES = {
    "tank": "tank",
    "t": "tank",
    "healer": "healer",
    "heal": "healer",
    "h": "healer",
    "healing": "healer",
    "dps": "dps",
    "dd": "dps",
    "damage": "dps",
    "d": "dps",
}


def read_signup_csv(path):
    """Read signup rows using the same encoding for the CLI and GUI worker."""
    require_signup_mode("csv")
    with open(path, newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def canonical_spec(cls, spec):
    if cls == "hunter" and spec in ("marksman", "marksmanship"):
        return "marksmanship"
    return spec


def normalize_hunter_profiles(profiles):
    """When both Marksman and Survival are signed, use Marksman for both."""
    result = {
        k: (cls, canonical_spec(cls, spec), role) for k, (cls, spec, role) in profiles.items()
    }
    hunter_specs = {
        spec for cls, spec, role in result.values() if cls == "hunter" and role == "dps"
    }
    if {"marksmanship", "survival"} <= hunter_specs:
        result = {
            k: (
                cls,
                "marksmanship"
                if cls == "hunter" and role == "dps" and spec == "survival"
                else spec,
                role,
            )
            for k, (cls, spec, role) in result.items()
        }
    return result


def expected_role_change(a, b):
    """A support/DPS (or two support roles) signup change is intentional."""
    return a[0] == b[0] and a[2] != b[2] and {a[2], b[2]} <= {"tank", "healer", "dps"}
