"""Shared signup normalization; never changes a player's event availability."""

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
