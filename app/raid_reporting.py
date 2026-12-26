"""Human-facing summaries of completed snapshots; no additional optimization."""

from collections import Counter, defaultdict

from raid_types import base_name, clash, is_separate

ROLES = ("tank", "healer", "dps")


def role_name(role):
    return "DPS" if role == "dps" else role.title()


def raid_label(raid):
    return f"{raid['night']} — {raid['name']}"


def raid_key(raid):
    return (raid["night_key"], raid["raid_type"], raid["run"])


def active_raids(result):
    return [r for r in result.get("rosters", []) if not r["cancelled"]]


def assignments(result):
    placed = defaultdict(list)
    for raid in active_raids(result):
        parties = {
            m["player_id"]: g["number"] for g in raid.get("groups", []) for m in g["members"]
        }
        for m in raid["members"]:
            placed[m["player_id"]].append((raid, m, parties.get(m["player_id"])))
    return placed


def shortages(raid):
    return ", ".join(
        f"{count} {role_name(role)}" for role, count in raid.get("shortages", {}).items() if count
    )


def open_seats(raid):
    """{party number: empty seats} of a scheduled raid, including parties nobody is in."""
    left = max(0, raid["size"] - len(raid["members"]))
    filled = {g["number"]: len(g["members"]) for g in raid.get("groups", [])}
    seats = {}
    for party in range(1, -(-raid["size"] // 5) + 1):
        seats[party] = min(left, max(0, 5 - filled.get(party, 0)))
        left -= seats[party]
    return {party: count for party, count in seats.items() if count}


def empty_text(raid):
    """'4 empty seats', or '' for a full raid."""
    count = max(0, raid["size"] - len(raid["members"]))
    return f"{count} empty seat{'s' * (count != 1)}" if count else ""


def roster_state(raid):
    if raid.get("incomplete"):
        missing = shortages(raid)
        return f"Not running — draft {len(raid.get('draft_members', []))}/{raid['size']}" + (
            f"; missing {missing}" if missing else ""
        )
    if raid["cancelled"]:
        return "Cancelled — not running" + (
            f"; {raid['free']} eligible signups remained after other assignments"
            if "free" in raid
            else ""
        )
    roles = Counter(m["role"] for m in raid["members"])
    return (
        f"{len(raid['members'])}/{raid['size']} seats "
        f"({roles['tank']} tanks, {roles['healer']} healers, {roles['dps']} DPS)"
        + (f", {empty_text(raid)}" if empty_text(raid) else "")
    )


def lead_text(result, raid):
    """'Raid lead: Ana', 'No raid lead', or '' while nobody is marked as a raid lead."""
    names = [m["name"] for m in raid["members"] if m.get("raid_lead")]
    if names:
        return ("Raid leads: " if len(names) > 1 else "Raid lead: ") + ", ".join(names)
    return "No raid lead" if result.get("raid_leads_in_use") else ""


def players_signed_up(result):
    """How many different people signed up for any raid this week. PUGs did not sign up."""
    pugs = {
        row.get("player")
        for row in result.get("planning_rows", [])
        if row.get("hypothetical") == "yes"
    }
    return len({p["player_id"] for p in result.get("players", []) if p.get("signups")} - pugs)


def players_by_raid_count(result):
    """How many rostered players are in exactly 1, 2 and 3 of the scheduled raids.

    Three is the most: each player gets each raid (Barrow, Hyjal, Onyxia) once a week.
    """
    counts = Counter(len(seats) for seats in assignments(result).values())
    return [counts[n] for n in (1, 2, 3)]


def metrics(result):
    raids = active_raids(result)
    all_members = [m for r in raids for m in r["members"]]
    role_counts = Counter(m["role"] for m in all_members)
    people = result.get("players", [])
    relationships = result.get("relationship_summary", {}).get("details", [])
    return {
        "Raids running": len(raids),
        "Filled seats": len(all_members),
        "Seats in running raids": sum(r["size"] for r in raids),
        "Tanks assigned": role_counts["tank"],
        "Healers assigned": role_counts["healer"],
        "DPS assigned": role_counts["dps"],
        "Different players placed": sum(p["placed"] for p in people),
        "Eligible players": sum(p["eligible"] for p in people),
        "Players with both raid types": sum(p["both"] for p in people),
        "Players eligible for both types on different nights": sum(
            p["both_possible"] for p in people
        ),
        "Available signup assignments": sum(
            m.get("signup_status") == "available" for m in all_members
        ),
        "Raid-wide effects covered": sum(e["covered"] for r in raids for e in r.get("effects", [])),
        "Raid-wide buff points": sum(r.get("score", 0) for r in raids),
        "Party buff points": sum(
            g.get("buff_points", 0) for r in raids for g in r.get("groups", [])
        ),
        "Friend pairs with no shared raid": sum(
            d["kind"] == "friend" and not d["shared"] for d in relationships
        ),
        "Avoid pairs sharing a raid": sum(
            d["kind"] != "friend" and d["shared"] > 0 for d in relationships
        ),
    }


def separate_counts(result):
    """{raid name: (players in it, players who signed up)} for raids tracked on their own."""
    counts = {}
    for t, rc in result.get("raid_rules", {}).items():
        people = [p["separate"][t] for p in result.get("players", []) if t in p.get("separate", {})]
        if is_separate(t) and people:
            counts[base_name(rc)] = (sum(people), len(people))
    return counts


def missed_raid_explanations(result, person, placed):
    """Explain observed constraints, not counterfactual solver decisions."""
    own = placed.get(person["player_id"], [])
    rules = {"clashes": result.get("clashes", [])}
    # Alternate nights for a completed raid type are not missed attendance.
    completed_types = {r["raid_type"] for r, _, _ in own}
    lines = []
    for signup in person.get("signups", []):
        n, t = signup["night_key"], signup["raid_type"]
        if t in completed_types:
            continue
        name = result.get("raid_rules", {}).get(t, {}).get("name", t)
        label = f"{result.get('night_names', {}).get(n, n)} — {name}"
        candidates = [r for r in active_raids(result) if (r["night_key"], r["raid_type"]) == (n, t)]
        same_night = next(
            (r for r, _, _ in own if clash(rules, n, t, r["night_key"], r["raid_type"])),
            None,
        )
        if same_night:
            reason = f"Already scheduled for {same_night['name']} that night."
        elif not candidates:
            reason = "No running raid of this type on that night."
        else:
            rules = result.get("raid_rules", {}).get(t, {})
            available = []
            for r in candidates:
                if len(r["members"]) >= r["size"]:
                    continue
                counts = Counter(m["role"] for m in r["members"])
                missing = {role for role, count in r.get("shortages", {}).items() if count}
                for role in signup["allowed_roles"]:
                    if missing and role not in missing:
                        continue
                    if role in ("tank", "healer") and counts[role] >= rules.get(
                        f"max_{role}s", r["size"]
                    ):
                        continue
                    available.append(role)
            if all(len(r["members"]) >= r["size"] for r in candidates):
                reason = "All running groups are full; joining would require replacing someone."
            elif not available:
                reason = "Open seats do not match the player's eligible roles or are reserved for required roles."
            else:
                reason = (
                    "A possible seat appears open; the final schedule chose a different allocation."
                )
            reason += (
                " These are observations about the edited roster, not a solver decision."
                if result.get("manual_edit")
                else " The exact selection trade-off is not proven."
            )
            if signup["status"] != "available":
                reason += f" Signed up as {signup['status']}, which may affect priority."
            if person.get("low_priority"):
                reason += " Low-priority profile: first-raid, both-raid and bench-rotation bonuses are waived."
        lines.append(f"{label}: {reason}")
    if not person.get("signups") and not own:
        lines.append("No eligible signup for this schedule.")
    return lines


def assignment_text(entries):
    return (
        "; ".join(
            f"{raid_label(r)} · {role_name(m['role'])} ({m['cls']} / {m['spec']})"
            + (f", party {g}" if g is not None else "")
            for r, m, g in sorted(entries, key=lambda e: raid_key(e[0]))
        )
        or "Not rostered"
    )


def relationship_text(result):
    details = result.get("relationship_summary", {}).get("details", [])
    if not details:
        return ["No active relationship preferences for this schedule."]
    lines = []
    for d in details:
        if d["kind"] == "friend":
            outcome = f"Together in {d['shared']} raid(s)" if d["shared"] else "Not together"
            if not d["both_placed"]:
                outcome += " (one or both players were not rostered)"
            preference = "Prefer together"
        else:
            outcome = (
                f"Together in {d['shared']} raid(s) — preference unmet"
                if d["shared"]
                else "No shared raid"
            )
            preference = "Prefer apart"
        lines.append(f"{' / '.join(d['names'])}: {preference} — {outcome}.")
    return lines


def explanation_lines(result):
    placed = assignments(result)
    lines = []
    for p in sorted(result.get("players", []), key=lambda p: (p["placed"], p["name"].casefold())):
        own = placed.get(p["player_id"], [])
        # A player who received at least one raid and could not legally
        # receive both types met their weekly attendance opportunity.
        # Onyxia is judged on its own.
        met_core = not p["eligible"] or (p["placed"] and (p["both"] or not p["both_possible"]))
        if met_core and all(p.get("separate", {}).values()):
            continue
        lines.append(f"{p['name']} — {assignment_text(own)}")
        lines.extend(f"  • {reason}" for reason in missed_raid_explanations(result, p, placed))
    return lines or [
        "Every eligible player received at least one raid, and everyone eligible for both types received both."
        + (" Everyone who signed up for Onyxia is in it." if separate_counts(result) else "")
    ]


def readable_report(result):
    totals = metrics(result)
    lines = [
        "WEEK AT A GLANCE",
        f"{totals['Raids running']} raids running • {totals['Filled seats']}/{totals['Seats in running raids']} seats filled",
        f"{totals['Different players placed']}/{totals['Eligible players']} eligible players rostered in Barrow Deeps or Hyjal Summit",
        f"{totals['Players with both raid types']}/{totals['Players eligible for both types on different nights']} players received both raid types",
        *[f"{got}/{of} players in {name}" for name, (got, of) in separate_counts(result).items()],
        f"{totals['Tanks assigned']} tanks • {totals['Healers assigned']} healers • {totals['DPS assigned']} DPS assignments",
        "Manual roster edit — not a fresh optimization."
        if result.get("manual_edit")
        else (
            "Solver reported an optimal result."
            if result.get("optimal")
            else "Best schedule found within the solver's limits; not proven optimal."
        ),
        "",
        "NEEDS ATTENTION",
    ]
    issues = [
        f"• {raid_label(r)}: {roster_state(r)}"
        for r in result.get("rosters", [])
        if r["cancelled"] or len(r["members"]) < r["size"]
    ]
    issues.extend(
        f"• {raid_label(r)}: no raid lead"
        for r in active_raids(result)
        if lead_text(result, r) == "No raid lead"
    )
    unplaced = [p["name"] for p in result.get("players", []) if p["eligible"] and not p["placed"]]
    if unplaced:
        issues.append(
            "• Eligible players with no raid: " + ", ".join(sorted(unplaced, key=str.casefold))
        )
    warnings = list(result.get("warnings", []))
    warnings.extend(
        f"{p['name']}: {w}" for p in result.get("players", []) for w in p.get("warnings", [])
    )
    if warnings:
        issues.append(f"• {len(warnings)} signup warning(s); see Signup warnings for details.")
    lines.extend(
        issues
        or ["No incomplete raids, empty seats, unplaced eligible players or signup warnings."]
    )
    rotation_labels = {
        "bench_rotation_10": "Barrow Deeps",
        "bench_rotation_20": "Hyjal Summit",
        "bench_rotation_both": "Both raids",
        "bench_rotation_40": "Onyxia",
    }
    if not result.get("scoring_context", {}).get("bench_rotation_enabled", True):
        lines.extend(["", "BENCH ROTATION", "Disabled for this run."])
    elif any(p.get("rotation_credits") for p in result.get("players", [])):
        lines.extend(["", "BENCH ROTATION"])
        for key, label in rotation_labels.items():
            points = sum(
                p.get("rotation_points", {}).get(key, 0) for p in result.get("players", [])
            )
            lines.append(f"{label}: {points:,} bonus points")
        for p in result.get("players", []):
            if p.get("rotation_credits"):
                misses = ", ".join(
                    f"{label}: {p['rotation_credits'][key.removeprefix('bench_rotation_')]}"
                    for key, label in rotation_labels.items()
                    if p["rotation_credits"].get(key.removeprefix("bench_rotation_"))
                )
                points = sum(p.get("rotation_points", {}).values())
                lines.append(
                    f"• {p['name']} — prior missed opportunities: {misses}; awarded {points:,} points."
                    + (
                        " Attendance bonuses waived (low priority)."
                        if p.get("low_priority")
                        else ""
                    )
                )
    lines.extend(
        [
            "",
            "PLAYER PLACEMENT EXPLANATIONS",
            *explanation_lines(result),
            "",
            "RELATIONSHIP PREFERENCES",
            *relationship_text(result),
            "",
            "RAID ROSTERS",
        ]
    )
    for r in result.get("rosters", []):
        lines.extend(["", raid_label(r), roster_state(r)])
        groups = r.get("groups", [])
        for g in groups:
            lines.append(f"Party {g['number']}")
            for m in g["members"]:
                state = m.get("signup_status", "available")
                extras = ("; offspec" if m.get("offspec") else "") + (
                    "; no signup — manual override"
                    if state == "unsigned"
                    else f"; {state} signup"
                    if state != "available"
                    else ""
                )
                lines.append(
                    f"  {m['name']} — {role_name(m['role'])}, {m['cls']} / {m['spec']}{extras}"
                )
            if g.get("buffs"):
                lines.append("  Party effects: " + ", ".join(b["name"] for b in g["buffs"]))
        if not r["cancelled"]:
            for party, count in open_seats(r).items():
                lines.append(f"Empty seats in party {party}: {count}")
        for m in r.get("draft_members", []):
            lines.append(f"  Draft: {m['name']} — {role_name(m['role'])}, {m['cls']} / {m['spec']}")
        if r.get("incomplete"):
            vacancies = Counter(r.get("draft_vacancies", []))
            if vacancies:
                lines.append(
                    "  Empty seats: "
                    + ", ".join(
                        f"{count} {role_name(role) if role != 'flex' else 'open'}"
                        for role, count in vacancies.items()
                    )
                )
            lines.append("  Draft players are not reserved and may appear in other drafts.")
        if not r["cancelled"]:
            covered = [e["name"] for e in r.get("effects", []) if e["covered"]]
            missing = [e["name"] for e in r.get("effects", []) if not e["covered"]]
            lines.append(
                f"Raid-wide effects: {len(covered)} covered; {len(missing)} missing. Raid buff points: {r.get('score', 0)}."
            )
            if missing:
                lines.append("Missing raid-wide effects: " + ", ".join(missing))
            mix = r.get("mix", {})
            if mix:
                lines.append(
                    f"DPS mix: {mix.get('melee', 0)} melee / {mix.get('ranged', 0)} ranged."
                )
            if r.get("parse_summary"):
                from raid_parse import describe

                lines.append("Parse Night: " + describe(r["parse_summary"]))
    if warnings:
        lines.extend(["", "SIGNUP WARNINGS", *[f"• {w}" for w in warnings]])
    lines.extend(
        [
            "",
            "SCORING",
            f"Raid-wide buff points: {totals['Raid-wide buff points']}",
            f"Party buff points: {totals['Party buff points']}",
            "Points are planning weights, not a measure of actual damage or healing. Use Technical details for solver timings, scoring diagnostics and the original detailed output.",
        ]
    )
    return "\n".join(lines)


def comparison_report(baseline, current):
    if baseline is None:
        return "\n".join(
            [
                "PLAYER PLACEMENT EXPLANATIONS",
                "Save the current schedule as a baseline, then rebuild or edit it to compare changes.",
                "",
                *explanation_lines(current),
                "",
                "RELATIONSHIP PREFERENCES",
                *relationship_text(current),
            ]
        )
    before, after = metrics(baseline), metrics(current)
    lines = [
        "BASELINE → CURRENT",
        "Positive or negative changes show differences, not necessarily improvements.",
    ]
    if baseline.get("scoring_context") != current.get("scoring_context"):
        lines.append(
            "Scoring settings changed. Compare actual attendance and coverage; weighted buff points may not be directly comparable."
        )
    if baseline.get("assumptions") != current.get("assumptions"):
        lines.append("Roster assumptions or PUGs changed.")
    if baseline.get("planning_rows") != current.get("planning_rows") or baseline.get(
        "event_sources"
    ) != current.get("event_sources"):
        lines.append("Signup inputs changed; some differences may be due to availability.")
    if any(
        baseline.get(k) != current.get(k)
        for k in (
            "planning_low_priority_ids",
            "planning_raid_lead_ids",
            "planning_offspecs",
            "planning_relationships",
            "planning_parse_records",
        )
    ):
        lines.append("Player profiles, relationship preferences or parse data changed.")
    lines.extend(["", "ATTENDANCE AND RAID QUALITY"])
    for label, old in before.items():
        new = after[label]
        lines.append(
            f"{label}: {old} → {new}" + (f" ({new - old:+d})" if new != old else " (unchanged)")
        )
    lines.extend(["", "RAID-BY-RAID CHANGES"])
    b = {raid_key(r): r for r in baseline.get("rosters", [])}
    a = {raid_key(r): r for r in current.get("rosters", [])}
    for key in sorted(b.keys() | a.keys()):
        old, new = b.get(key), a.get(key)
        lines.append(raid_label(new or old))
        lines.append("  Baseline: " + (roster_state(old) if old else "No group"))
        lines.append("  Current:  " + (roster_state(new) if new else "No group"))
        if old and new and not old["cancelled"] and not new["cancelled"]:
            lines.append(f"  Raid buff points: {old.get('score', 0)} → {new.get('score', 0)}")
            lines.append(
                f"  Party buff points: {sum(g.get('buff_points', 0) for g in old.get('groups', []))} → {sum(g.get('buff_points', 0) for g in new.get('groups', []))}"
            )
            old_effects = {e["name"] for e in old.get("effects", []) if e["covered"]}
            new_effects = {e["name"] for e in new.get("effects", []) if e["covered"]}
            if new_effects - old_effects:
                lines.append("  Effects gained: " + ", ".join(sorted(new_effects - old_effects)))
            if old_effects - new_effects:
                lines.append("  Effects lost: " + ", ".join(sorted(old_effects - new_effects)))
    lines.extend(["", "CHANGED PLAYER ASSIGNMENTS"])
    bp, ap = assignments(baseline), assignments(current)
    people = {p["player_id"]: p for p in baseline.get("players", []) + current.get("players", [])}
    changed = 0
    for pid, person in sorted(people.items(), key=lambda kv: (kv[1]["name"].casefold(), kv[0])):
        old, new = assignment_text(bp.get(pid, [])), assignment_text(ap.get(pid, []))
        if old != new:
            changed += 1
            lines.extend([person["name"], f"  Baseline: {old}", f"  Current:  {new}"])
    if not changed:
        lines.append("No player assignments changed.")
    lines.extend(
        [
            "",
            "CURRENT PLAYER PLACEMENT EXPLANATIONS",
            *explanation_lines(current),
            "",
            "BASELINE RELATIONSHIP PREFERENCES",
            *relationship_text(baseline),
            "",
            "CURRENT RELATIONSHIP PREFERENCES",
            *relationship_text(current),
        ]
    )
    return "\n".join(lines)
