"""Background process for the desktop GUI. JSON lines on stdout; no Tk calls."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import traceback
from collections import Counter
from copy import deepcopy
from pathlib import Path

from raid_paths import config_file
from raid_types import (
    ANY_NIGHT,
    base_name,
    both_possible,
    core_types,
    for_events,
    is_separate,
    offered,
    slot_label,
)

AVAILABILITY = {"n1_10", "n1_20", "n2_10", "n2_20"}
SIGNUP_COLUMN = re.compile(r"(n\d[a-z]?)_(10|20|40)")


def emit(kind, **data):
    print(json.dumps({"kind": kind, **data}, ensure_ascii=True), flush=True)


def validate_recruits(recruits, rows, event_sources=()):
    """Signup rows with the PUGs added. "any_20" is Hyjal Summit on every day it runs."""
    columns = {k for k in {*AVAILABILITY, *event_sources} if SIGNUP_COLUMN.fullmatch(k)}
    anywhere = {f"{ANY_NIGHT}_{t}" for t in ("10", "20", "40")}
    seen_names = {str(r.get("character", "")).strip().casefold() for r in rows}
    seen_ids = {str(r.get("player", "")).strip().casefold() for r in rows}
    for i, rec in enumerate(recruits):
        name = rec["name"].strip()
        if not name or name.casefold() in seen_names:
            raise ValueError(
                "PUG names must be nonempty and unique, and not match an existing signup: " + name
            )
        seen_names.add(name.casefold())
        avail = set(rec["availability"])
        if not avail or not all(SIGNUP_COLUMN.fullmatch(a) or a in anywhere for a in avail):
            raise ValueError(f"Select at least one valid raid for {name}.")
        for wildcard in avail & anywhere:
            raid_type = wildcard.rsplit("_", 1)[1]
            avail |= {k for k in columns if k.endswith(f"_{raid_type}")}
        avail -= anywhere
        uid = f"gui-extra-{i + 1}"
        while uid.casefold() in seen_ids:
            uid += "-extra"
        seen_ids.add(uid.casefold())
        row = {
            "player": uid,
            "character": name,
            "class": rec["class"],
            "spec": rec["spec"],
            "role": rec["role"],
        }
        row.update({key: "yes" if key in avail else "" for key in columns | avail})
        row["hypothetical"] = "yes"
        rows.append(row)
    return rows


def serialize_result(
    rb, players, result, cfg, buffs, summary, warnings, report, request, gbuffs=()
):
    import raid_parse as parse
    from raid_attendance import rotation_weights

    mode = parse.settings(cfg)
    instances = result["raid_instances"]
    night_names = cfg["nights"]
    assigned = {p.idx: {} for p in players}

    def member(p, role, n, t):
        return dict(
            name=p.char,
            player_id=p.name,
            cls=p.cls.title(),
            spec=p.spec_for_role(role).title(),
            role=role,
            offspec=role != p.role,
            dps_style=p.dps_style(role),
            signup_status=p.signup_state(n, t) or "unsigned",
            raid_lead=p.raid_lead,
        )

    rosters = []
    drafts = rb.incomplete_rosters(players, result, cfg)
    for n in night_names:
        for rid, rc in instances.items():
            slot = (n, rid)
            if rc["run"] > 1 and slot not in result["active_raids"] and slot not in drafts:
                continue
            if slot in drafts:
                d = drafts[slot]
                rosters.append(
                    dict(
                        night=slot_label(cfg, n, rc["raid_type"]),
                        night_key=n,
                        raid_type=rc["raid_type"],
                        run=rc["run"],
                        name=rc["name"],
                        size=rc["size"],
                        cancelled=True,
                        incomplete=True,
                        free=d["free"],
                        members=[],
                        groups=[],
                        score=0,
                        draft_members=[member(p, r, n, rc["raid_type"]) for p, r in d["members"]],
                        shortages=d["shortages"],
                        draft_vacancies=d["vacancies"],
                        seats_needed=d["seats_needed"],
                    )
                )
                continue
            members = result["slots"].get(slot, [])
            if slot in result["cancelled"]:
                if not offered(cfg, n, rc["raid_type"], players):
                    continue
                rosters.append(
                    dict(
                        night=slot_label(cfg, n, rc["raid_type"]),
                        night_key=n,
                        raid_type=rc["raid_type"],
                        run=rc["run"],
                        name=rc["name"],
                        size=rc["size"],
                        cancelled=True,
                        free=result["cancelled"][slot],
                        groups=[],
                        members=[],
                        score=0,
                    )
                )
                continue
            for p, role in members:
                assigned[p.idx][n, rc["raid_type"]] = dict(
                    raid=rc["short_name"],
                    raid_type=rc["raid_type"],
                    **member(p, role, n, rc["raid_type"]),
                )
            groups = []
            for g, rows in sorted(result["groups"].get(slot, {}).items()):
                if not rows:
                    continue
                gs = sorted(
                    rows,
                    key=lambda x: (
                        {"tank": 0, "healer": 1, "dps": 2}[x[1]],
                        x[0].cls,
                        x[0].char.casefold(),
                    ),
                )
                groups.append(
                    dict(
                        number=g + 1,
                        buff_points=rb.party_effects(
                            rows, gbuffs, cfg["weights"].get("group_buff_base", 1)
                        )[0],
                        members=[member(p, r, n, rc["raid_type"]) for p, r in gs],
                        buffs=[
                            {"name": name, "providers": who}
                            for name, who in result["group_buffs"].get((n, rid, g), [])
                        ],
                    )
                )
            effects = [
                {
                    "name": b["name"],
                    "kind": b.get("kind", "buff"),
                    "covered": sum(rb.provides(p, b, r) for p, r in members)
                    >= b.get("needs_count", 1),
                    "points": rb.raid_buff_score(
                        members, b, rc["size"], cfg["weights"]["buff_base"]
                    ),
                }
                for b in buffs
            ]
            roles = Counter(r for _, r in members)
            rosters.append(
                dict(
                    night=slot_label(cfg, n, rc["raid_type"]),
                    night_key=n,
                    raid_type=rc["raid_type"],
                    run=rc["run"],
                    name=rc["name"],
                    size=rc["size"],
                    cancelled=False,
                    members=[member(p, r, n, rc["raid_type"]) for p, r in members],
                    groups=groups,
                    roles=dict(roles),
                    mix=rb.dps_mix(members),
                    effects=effects,
                    score=sum(e["points"] for e in effects),
                    shortages={
                        role: result["short"].get((n, rid, role), 0)
                        for role in ("tank", "healer", "dps")
                    },
                )
            )
            if parse.target_slot(mode, n, rid):
                rosters[-1]["parse_summary"] = parse.summarize(members, mode)
    people = []
    for p in players:
        a = assigned[p.idx]
        cells = {}
        for n in night_names:
            tonight = [m for (nn, _), m in sorted(a.items()) if nn == n]
            texts = []
            for m in tonight:
                texts.append(
                    f"{m['raid']} — {m['role'].title()} ({m['spec']})"
                    + (" *" if m["offspec"] else "")
                    + (
                        f" [{m['signup_status'].title()} signup]"
                        if m["signup_status"] in ("tentative", "bench", "late")
                        else " [No signup — manual override]"
                        if m["signup_status"] == "unsigned"
                        else ""
                    )
                )
            if texts:
                waiting = rb.benched_types(p, n, list(a), cfg)
                if waiting:
                    texts.append(
                        "Bench for " + ", ".join(base_name(cfg["raids"][t]) for t in waiting)
                    )
                cells[n] = "; ".join(texts)
            elif p.status[n] == "available":
                cells[n] = "Bench"
            elif p.status[n] in ("absent_marked", "absent_inferred"):
                cells[n] = "Unavailable"
            else:
                cells[n] = "No signup"
        signed = rb.core_signups(p)
        possible = both_possible(cfg, signed)
        got = core_types({t for _, t in a})
        both = len(got) == 2
        people.append(
            dict(
                name=p.char,
                player_id=p.name,
                eligible=bool(signed),
                placed=bool(got),
                # Raids tracked on their own: {raid type: is the player in it?}
                separate={
                    t: any(tt == t for _, tt in a)
                    for t in cfg["raids"]
                    if is_separate(t) and any(tt == t for _, tt in {*p.avail, *a})
                },
                both=both,
                both_possible=possible,
                nights=cells,
                warnings=p.warnings,
                low_priority=p.low_priority,
                rotation_credits=p.rotation_credits,
                rotation_points=p.rotation_points(
                    rotation_weights(cfg),
                    {m["raid_type"] for m in a.values() if m["signup_status"] != "unsigned"},
                    cfg["raids"],
                ),
                signups=[
                    dict(
                        night_key=n,
                        raid_type=t,
                        status=p.signup_state(n, t),
                        signed_role=p.for_event(n, t).role,
                        allowed_roles=p.for_event(n, t).allowed_roles(),
                        cls=p.for_event(n, t).cls.title(),
                        spec=p.for_event(n, t).spec.title(),
                    )
                    for n, t in sorted(p.avail)
                ],
            )
        )
    return dict(
        rosters=rosters,
        players=people,
        night_names=night_names,
        raid_rules=cfg["raids"],
        clashes=cfg.get("clashes", []),
        scoring_context={
            "weights": cfg["weights"],
            "relationships": cfg.get("relationships", {}),
            "parse_night": cfg.get("parse_night", {}),
            "bench_rotation_enabled": cfg.get("bench_rotation_enabled", True),
        },
        report=report,
        summary=summary,
        warnings=warnings,
        stats=result["solver_passes"],
        optimal=result["optimal"],
        assumptions={
            "cross_role": request.get("cross_role", cfg.get("allow_cross_role", True)),
            "recruits": request.get("recruits", []),
        },
        metrics=dict(
            raids=sum(not r["cancelled"] for r in rosters),
            filled=sum(len(r["members"]) for r in rosters),
            capacity=sum(r["size"] for r in rosters if not r["cancelled"]),
            placed=sum(p["placed"] for p in people),
            eligible=sum(p["eligible"] for p in people),
            both=sum(p["both"] for p in people),
            both_possible=sum(p["both_possible"] for p in people),
        ),
    )


def load_signup_rows(request):
    import raid_helper as rh

    cfg = request["config"]
    snapshot = request.get("snapshot")
    if snapshot:
        # Signups saved in the team folder with a shared roster; nothing is fetched.
        return (
            [deepcopy(r) for r in snapshot["rows"] if r.get("hypothetical") != "yes"],
            ["Signups from the team folder (saved with a shared roster)"],
            [],
            deepcopy(snapshot["event_sources"]),
        )
    event_sources = {}
    events = []
    refs = request["events"]
    for i, ref in enumerate(refs, 1):
        emit("status", message=f"Loading event {i} of {len(refs)}…", stage=0)
        events.append(rh.load_event(ref))
    settings = cfg.get("raid_helper", {})
    rows, lines, warnings = rh.events_to_rows(
        events,
        cfg,
        overrides=settings.get("overrides"),
        tentative=settings.get("tentative", "include"),
        spec_overrides=settings.get("spec_overrides"),
        event_sources=event_sources,
    )
    return rows, lines, warnings, event_sources


def load_wcl_signups(request):
    from player_profiles import SOURCE

    rows, lines, warnings, event_sources = load_signup_rows(request)
    return dict(
        planning_rows=rows,
        event_sources=event_sources,
        profile_source=SOURCE,
        summary=lines,
        warnings=warnings,
    )


def prepare(request):
    """Load signups and everything the scheduler and editors plan from."""
    import raid_builder as rb

    cfg = request["config"]
    data = json.loads(config_file("buffs.json").read_text(encoding="utf-8"))
    rows, lines, warnings, event_sources = load_signup_rows(request)
    rows = validate_recruits(request.get("recruits", []), rows, event_sources)
    cfg = for_events(cfg, event_sources)
    from player_profiles import (
        SOURCE,
        restrict_flagged,
        restrict_overrides,
        restrict_relationships,
    )

    source = SOURCE
    overrides = restrict_overrides(rows, source, request.get("saved_offspecs", {}))
    low_priority = restrict_flagged(rows, source, request.get("low_priority_ids", []))
    from raid_leads import detected

    # Whoever posted a signup or is named in it leads, unless an officer said otherwise.
    leads = {*request.get("raid_lead_ids", []), *detected(event_sources)}
    leads -= set(request.get("not_raid_lead_ids", []))
    raid_leads = restrict_flagged(rows, source, leads)
    import raid_parse as parse

    records = (
        parse.restrict_records(rows, source, cfg, request.get("wcl_cache", {}))
        if parse.settings(cfg)
        else {}
    )
    from raid_attendance import load_rotation_credits

    rotation, rotation_warning = load_rotation_credits(rows, source, event_sources, cfg)
    if rotation_warning:
        warnings.append(rotation_warning)
    players = rb.players_from_rows(
        rows,
        cfg["nights"],
        cfg["raids"],
        allow_cross_role=request.get("cross_role", cfg.get("allow_cross_role", True)),
        saved_offspecs=overrides,
        low_priority_ids=low_priority,
        raid_lead_ids=raid_leads,
        parse_records=records,
        rotation_credits=rotation,
    )
    if not any(p.avail for p in players):
        raise ValueError("No eligible signups were found.")
    pairs = (
        restrict_relationships(rows, source, request.get("relationship_pairs", []))
        if cfg.get("relationships", {}).get("enabled", True)
        else []
    )
    return dict(
        cfg=cfg,
        data=data,
        rows=rows,
        lines=lines,
        warnings=warnings,
        event_sources=event_sources,
        source=source,
        overrides=overrides,
        low_priority=low_priority,
        raid_leads=raid_leads,
        leads_in_use=bool(leads),
        records=records,
        rotation=rotation,
        players=players,
        pairs=pairs,
    )


def load_team_signups(request):
    """Signups only, with no schedule: the starting point for importing a team roster."""
    ctx = prepare(request)
    return dict(
        signups_only=True,
        rosters=[],
        players=[],
        summary=ctx["lines"],
        warnings=ctx["warnings"],
        metrics=dict(raids=0, filled=0, capacity=0, placed=0, eligible=0, both=0, both_possible=0),
        event_sources=ctx["event_sources"],
        planning_rows=ctx["rows"],
        planning_buffs=ctx["data"],
        planning_relationships=ctx["pairs"],
        planning_offspecs=ctx["overrides"],
        planning_low_priority_ids=ctx["low_priority"],
        planning_raid_lead_ids=ctx["raid_leads"],
        raid_leads_in_use=ctx["leads_in_use"],
        planning_parse_records=ctx["records"],
        planning_rotation_credits=ctx["rotation"],
        profile_source=ctx["source"],
    )


def run(request):
    import raid_builder as rb

    ctx = prepare(request)
    cfg = ctx["cfg"]
    data, rows, lines, warnings = ctx["data"], ctx["rows"], ctx["lines"], ctx["warnings"]
    b, gb = data["buffs"], data.get("group_buffs", [])
    event_sources, source, overrides = ctx["event_sources"], ctx["source"], ctx["overrides"]
    low_priority, records, rotation = ctx["low_priority"], ctx["records"], ctx["rotation"]
    players, pairs = ctx["players"], ctx["pairs"]
    result = rb.solve(
        players,
        cfg,
        b,
        gb,
        pairs,
        on_progress=lambda **update: emit("status", **update),
    )
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        print("\n".join(lines))
        print("\n".join(warnings))
        print(
            f"Cross-role flexibility: {'enabled' if request.get('cross_role', cfg.get('allow_cross_role', True)) else 'disabled'}"
        )
        for rec in request.get("recruits", []):
            print(
                f"PUG: {rec['name']} — {rec['role']} {rec['class']}/{rec['spec']}, {', '.join(rec['availability'])}"
            )
        rb.report(players, result, cfg, b, gb)
    output = serialize_result(
        rb, players, result, cfg, b, lines, warnings, out.getvalue(), request, gbuffs=gb
    )
    output["event_sources"] = event_sources
    output["planning_rows"] = rows
    output["planning_buffs"] = data
    output["relationship_summary"] = result.get("relationship_summary", {})
    output["relationship_optimization"] = result.get("relationship_optimization", {})
    output["planning_relationships"] = pairs
    output["planning_offspecs"] = overrides
    output["planning_low_priority_ids"] = low_priority
    output["planning_raid_lead_ids"] = ctx["raid_leads"]
    output["raid_leads_in_use"] = ctx["leads_in_use"]
    output["planning_parse_records"] = records
    output["planning_rotation_credits"] = rotation
    output["profile_source"] = source
    return output


def ensure_stdio():
    """A windowed packaged build can start with no stdout; use the pipe the GUI gave us."""
    if sys.stdout is None:
        try:
            sys.stdout = io.TextIOWrapper(
                io.FileIO(1, "w", closefd=False), encoding="utf-8", line_buffering=True
            )
        except OSError:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = sys.stdout


def selftest():
    """Check that everything a packaged build needs is really inside it."""
    from zoneinfo import ZoneInfo

    import ortools
    from cryptography.fernet import Fernet
    from ortools.sat.python import cp_model
    from PIL import Image

    model = cp_model.CpModel()
    x = model.NewBoolVar("x")
    model.Add(x == 1)
    status = cp_model.CpSolver().Solve(model)
    Image.new("RGB", (2, 2))
    Fernet(Fernet.generate_key())
    ZoneInfo("America/Chicago")
    cfg = json.loads(config_file("config.json").read_text(encoding="utf-8"))
    for module in ("raid_builder", "raid_team", "raid_wcl", "raid_helper"):
        __import__(module)  # every application module must be inside the build

    return {
        "ortools": ortools.__version__,
        "solved": status == cp_model.OPTIMAL,
        "raids": sorted(cfg["raids"]),
    }


def main():
    ensure_stdio()
    try:
        if sys.argv[1:2] == ["--selftest"]:
            emit("selftest", data=selftest())
            return 0
        request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        if request.get("operation") == "calculate_recruits":
            import raid_builder as rb
            from raid_recruitment import calculate

            cfg = for_events(request["config"], request.get("event_sources", {}))
            players = rb.players_from_rows(
                request["planning_rows"],
                cfg["nights"],
                cfg["raids"],
                allow_cross_role=request.get("cross_role", cfg.get("allow_cross_role", True)),
                saved_offspecs=request.get("planning_offspecs", {}),
                low_priority_ids=request.get("planning_low_priority_ids", []),
            )
            plan = calculate(players, cfg, request["rosters"], emit, request.get("raid_type"))
            emit("recruitment", data=plan)
        elif request.get("operation") == "load_team_signups":
            emit("team_signups", data=load_team_signups(request))
        elif request.get("operation") == "load_wcl_signups":
            emit("wcl_signups", data=load_wcl_signups(request))
        else:
            result = run(request)
            emit("result", data=result)
    except Exception as e:
        if hasattr(e, "events"):  # UnknownRaidError: the app asks, then runs this again
            emit("choose_raid", events=e.events)
            return 0
        # Include worker errors in the GUI, not as raw console tracebacks.
        emit("error", message=str(e) or type(e).__name__, detail=traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
