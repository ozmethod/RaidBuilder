# WoW Forever Raid Builder — developer guide

Developer and maintainer documentation: how the scheduler and its rules work, how every
feature is built, how to test and package it, and what is still to do. Raid leaders and
officers who only want to use the program should read **README.md** (the user guide)
instead.

**What it is.** A Python/Tkinter desktop tool that builds Barrow Deeps (10-player),
Hyjal Summit (20-player) and Onyxia (40-player, or splits) raid rosters from Raid-Helper signups with an OR-Tools CP-SAT
optimizer, and then helps officers edit, compare, share, export and track them. Normal
signup import, optimization and local exports only read from Raid-Helper and Discord.
The one exception is the guarded Raid-Helper publishing beta (section 14), which is
currently switched off.

**Contents**

- Development setup
- Scheduling rules and scoring (sections 1–9)
- Roster editor and comparison (section 10)
- Player data: profiles, Warcraft Logs, Parse Night, relationships (sections 11–12)
- Discord export, attendance history, bench rotation (section 13)
- Raid-Helper publishing (section 14)
- Team rosters (section 15)
- The Windows program (section 16)
- Rollback switch, change log, to-do list, file inventory and verification

## Current status

- **Tests:** 359 offline regression tests pass on a virtual X display; ruff lint and
  format checks are clean.
- **Live-validation gaps (nothing below has been tried against the real service):**
  individual named-character lookup on Warcraft Logs, Onyxia parses (zone 3001, size 40), the WCL guild import (and whether
  WCL exposes a character `level`), native Raid-Helper writes, the GitHub team-files
  transport, and the Windows `.exe` build itself.
- **Worked in real use:** WCL report import and parse refresh, schedule building,
  Discord export, roster editing.
- **Switched off on purpose:** Raid-Helper *Check / refresh*, *Sync comp (experimental)*
  and *Publish Confirm / Cancel* (section 14), and the guild-import button in the packaged
  `.exe` (see *Importing a guild's characters*, section 11).

## Development setup

**Requirements.** Python 3.11–3.14 with Tcl/Tk, and the packages in
`tools/requirements.txt` (OR-Tools 9.15.6755 is pinned; Pillow, tzdata and cryptography
are also needed).

```sh
python -m pip install -r tools/requirements.txt
python app/raid_gui.py
```

On Windows, **Launch_Raid_Builder.bat** does the same: it creates a local `.venv`, installs
the requirements (internet needed the first time) and starts the program. On Linux a
graphical session and the system Tk package are needed. The generated roster is a plan,
not a booking.

**Folder layout.**

| Folder | Contents |
| --- | --- |
| `app/` | Python application and optimizer modules |
| `config/` | `config.json` (raids, role limits, weights, solver, event defaults) and `buffs.json` |
| `data/` | Local persistent data, created as needed: player profiles, WCL parse history, attendance history, team settings, and (private testing only) saved WCL credentials. Never distributed |
| `dev/` | Private testing fixtures: `dev_raid_events.json` (preloads test events) and `dev_wcl_credentials.enabled` (allows saving WCL credentials). Never shipped |
| `tests/` | Offline regression tests and fixtures |
| `tools/` | Requirements, ruff config and the PyInstaller recipe |
| `.github/workflows/` | The GitHub Actions job that builds the Windows `.exe` |

**Tests and lint.**

```sh
python -m pip install ruff==0.17.8
python -m ruff check --config tools/ruff.toml app tests
python -m ruff format --check --config tools/ruff.toml app tests
xvfb-run -a python -m unittest -v tests.test_raid_builder   # Linux; drop xvfb-run on Windows
```

Display-dependent tests skip themselves when no display is available. Ruff and Xvfb are
not runtime dependencies. Optimizer output can vary across hardware and time limits, so
the integration tests use shortened solver times.

**Reading and writing offline.** Saved Raid-Helper event JSON files can be pasted into the
event box (one path per line); scheduling from saved events needs no network. The Setup
file-picker button was removed.

**Private testing versus a clean install.** The testing package preloads the events in
`dev/dev_raid_events.json`; Reset raid week clears the boxes for the session and a restart
restores the fixture. A clean install, including the `.exe`, starts blank: the fixture is
never packaged.

**Moving to a new version.** Close the app, back up its folder, and copy `data/` (profiles,
`attendance_history.json`, and in private testing `wcl_credentials.json`) into the new
folder; never overwrite a newer file with an older one. If an old flat installation is
extracted over, the app copies legacy root-level profiles into `data/` when the new file
is absent (and credentials only when the testing marker is present); originals stay as
backups, and if both locations hold data the organised copy wins with no merging. Compare
customised `config/` files by hand: the new config takes precedence, and an old root
config is read only if the organised one is missing. Do not share populated profile or
attendance files.

## Scheduling rules and scoring
### 1. Weekly lockouts and precise signup availability

| Change | Reason |
| --- | --- |
| A player can attend at most one core raid (Barrow Deeps, Hyjal Summit) on each night, counting both nights of a two-night raid. Onyxia is exempt; see *Onyxia* in section 2. | Prevents overlapping assignments. |
| A player may complete each raid type only once per lockout week, across all nights and all roster numbers. | Prevents a player from repeating Barrow Deeps or Hyjal Summit even when different groups run. |
| Tuesday is the start of the week, and Monday is the last day. | Matches WoW's weekly reset instead of a calendar-week convention. |
| The Unix startTime timestamp takes precedence over the date string and is converted to the configured event timezone (default America/New_York). If the timestamp is missing, the valid date string is used. | Prevents UTC date rollover from putting an event on the wrong night. |
| Reject events that span different Tuesday–Monday lockout weeks. Map events by their weekday, not by input order. | Avoids accidentally mixing different resets or swapping Tuesday and Sunday. |
| Blank or missing signups do not confer availability. Signup for a particular raid is required, even if another raid runs that night. An explicit ABSENT mark makes that raid unavailable, not the whole night. A valid signup for another raid that night wins and generates a warning. | Avoids scheduling someone for a raid or date they did not volunteer for. |
| Merge Raid-Helper signups by Discord user ID and retain the individual event's class, spec and role. | Treats the same person as one player without discarding role changes between signups. |

For example, ABSENT for Tuesday Barrow Deeps and signed up for Tuesday
Hyjal means that player is eligible for Hyjal only. ABSENT with no valid
signup that night still means unavailable. The **Signup warnings** button on Raid rosters opens a review window
listing each conflict with the specific night and both raid names; the button
and completion status show the warning count. The **Player schedule**
filter **Signup conflicts** shows affected players. The text report also
retains every conflict. Profile observation, cross-role eligibility and
recruitment all honor the same raid-specific availability.

For example, an event starting Tuesday at 9 PM Eastern may have a
Wednesday UTC date string. The scheduler uses Tuesday, not Wednesday,
for weekday matching, lockout validation and export metadata. A mismatch
between a valid date string and the timestamp's local date is shown in
**Signup warnings** and the text report. A malformed supplied timestamp
is rejected with an explicit error rather than silently assigning the wrong
raid night. A date-only event remains supported.

Signup preference is scored per assigned event: Available +1,500, Bench +1,450,
Late +500 and Tentative +0. Normal confirmed signups and manually entered
available PUGs count as Available. All four priority weights are adjustable under Settings → Scoring weights. These are weighted preferences rather than hard exclusions. Role
minimums, weekly lockouts and fill rules are unchanged. Incomplete drafts
prefer higher-priority signups at the same required role coverage and seat
count. The relationship pass cannot reduce the total signup preference score.
Assigned fallback statuses are shown in the text report and player schedule.
Tentative signups remain included by default and can be excluded. Unknown Raid-Helper spec names can be corrected via
the overrides in `config/config.json`. For events whose raid can't be told, the worker
emits `choose_raid`; the app asks (`raid_choice_ui.py`), adds the picks to the request's
`raid_helper.overrides` and runs it again. Picks last until Clear or Reset raid week, and a
pick that leads to an error is asked again.

### 2. Dynamic raid counts and cancellation

Any raid can be on any day of the Tuesday–Monday week, with five-player parties and these
roster constraints:

| Raid | Seats (all must be filled) | Tanks | Healers | Minimum DPS |
| --- | ---: | ---: | ---: | ---: |
| Barrow Deeps | 10 | 2 | 2–3 | 5 |
| Hyjal Summit | 20 | 2–3 | 4–6 | 10 |
| Onyxia | 40 (runs with 35 or more) | 2–3 | 6–7 | 25 |
| Onyxia, splits of N | N (6–40) | 2–3 | 4–7 | min(N÷2, N−6) |

**Nights.** `night_keys()` in `app/raid_types.py` gives each weekday a key in date order:
`n1` Tuesday, `n1b`–`n1e` Wednesday to Saturday, `n2` Sunday, `n2g` Monday (`n1` and `n2` match
saved history and team rosters). `for_events()` fits the config to a week: only the nights
in use, `event_slots` (raids without an event are not reported as cancelled), and `clashes`,
the pairs of raids one player cannot combine beyond "two core raids on one night". PUGs and
Parse Night use the placeholder night `any`.

**Two-night raids.** One night is the default. `later_nights()` in `raid_helper.py` reads the
title only: two or more weekday names, or "two nights" / "2-night" / "2 days". The event
source then stores `later_nights` (`{night key: days after the start}`), also in attendance
snapshots and team files, and its players are busy on those nights too. If the start day is
not one of the named days, it counts as two nights in a row with a signup warning. A night
after Monday belongs to the next lockout week and is ignored.

**Onyxia.** Raid key `"40"` (kept for any split size); all of its rules live in
`app/raid_types.py`.

- *Recognition:* `find_raid()` in `raid_helper.py` checks title, description, then channel
  name, and the first one that names a single raid wins. "Onyxia" or "Ony" beats an
  "N Man" size, unless Barrow or Hyjal is named too. In a description the raid's name
  beats a size. The import summary says when the title was not the source.
- *Conflicts:* none with the core raids, unless `startTime` is identical, including the
  second night of a two-night raid (an unknown start never conflicts). Once per player per
  week, like any raid type.
- *Splits:* the Setup checkbox replaces `raids["40"]` in the run's request through
  `onyxia_rules(N)`; the saved config is untouched. Split raids repeat like 10-player ones.
- *Solving:* `solve()` puts Onyxia in a model of its own unless a start time ties it to a
  core raid, and `merge_results()` joins the parts. The time limit applies per pass, so
  weeks with Onyxia can take up to twice as long.
- *Fairness:* no part in the first-raid and both-raids bonuses or
  the combined streak. It has its own weight, `bench_rotation_40`, and
  its own attendance entry. `players[].separate` in a result says who signed up and got in.
- *Weeks without Onyxia signups* show no cancelled Onyxia raid.
- *Team rosters:* a proposal stores `onyxia_split`, and loading it switches Setup to match.

All role limits and the full-raid requirement apply together, not instead of
one another. There is no separate DPS maximum beyond capacity and required
support roles. The repeat-raid policy applies to 10-player raids and
Onyxia splits; changing arbitrary raid sizes is not a supported GUI feature.

- 10-player Barrow Deeps groups have no arbitrary weekly cap. Candidate
  groups are generated from the signup pool for each night, and any
  additional roster may open only when earlier rosters of that type on
  that night are full. All Barrow Deeps groups share the same weekly lockout.
  This allows extra groups without spreading players across half-filled ones.
- Hyjal Summit remains one 20-player candidate group per configured night.
- Onyxia is ready with 35 to 40 players (`min_size` in its rules, `viability.minimum_size()`);
  splits must be full. Empty seats are listed by `raid_reporting.open_seats()`.
- Any other raid is ready to run only when all of its seats are filled **and** all configured tank,
  healer and DPS minimums are met. Tank/healer maximums remain hard limits.
- Cancellation is prohibited when distinct eligible players, after other
  assignments and weekly lockouts, can actually meet those seats and roles.
  One flexible player cannot count as both a required tank and healer.
  Extra 10-mans require all preceding groups to be full.
- If no viable roster can be scheduled, the app displays available candidates
  as **Incomplete — not scheduled**. It prioritizes filling required support
  roles in that draft and leaves every missing required-role seat empty.
  Extra DPS cannot fill a missing tank or healer seat. The GUI and report
  show explicit EMPTY rows labeled by required role; any remaining empty
  seats are flexible. For example, a 10-man with one missing tank shows
  at most 9/10 proposed players even if additional DPS are available.
  The players-needed number covers both missing roles and the full-raid
  requirement (not the sum of both). Draft players are not reserved;
  drafts can overlap.
  Incomplete drafts never count toward ready raids, participation or Discord
  exports. Empty inactive primary events retain their existing cancellation label.
- Offspec switching can no longer create a role shortage in a scheduled raid.
  The existing buff, class diversity, DPS mix and participation weights are
  unchanged.

### 3. Offspec flexibility

Tank and healer signups may switch to DPS when needed. The actual DPS
spec is used for buff coverage, party benefits and melee/ranged scoring.

| Original class/role | Hardcoded DPS spec |
| --- | --- |
| Warrior tank | Fury |
| Paladin tank or healer | Retribution |
| Priest healer | Shadow |
| Feral/guardian druid tank | Feral |
| Restoration druid healer | Balance |
| Restoration shaman healer | Elemental |

The core also retains fallback mappings for unusual signups: rogue Combat,
hunter Marksmanship, mage Fire and warlock Destruction. Offspec mappings
remain the hardcoded defaults by agreement; optional leader-confirmed
per-player specs can override them. There is no speculative ability to heal
or tank without a qualifying signup or a confirmed same-class profile role.

A player who signs up as a tank or healer for any eligible event can fill
that demonstrated support role and spec in another event they signed up
for with the same class, including switching between tank and healer if
both have been demonstrated. Event-specific signed roles remain the
default: the optimizer and recruitment calculator enforce the minimum
number of role changes needed for each selected roster to meet all role
limits, and the existing flex penalty applies to every role change when
comparing different viable rosters. This prevents swapping two players'
roles merely to gain buff points. It never grants availability for an
unsigned event, ignores lockouts, or transfers capability to another
character class. Cross-role support flexibility is on by default; disable
it via the checkbox in Settings. Manual roster edits can intentionally change roles.

Hunter exception: if the same player signs both Marksmanship (Marksman)
and Survival on eligible Hunter DPS signups, treat those signups as
Marksmanship/ranged DPS for buff scoring and rosters, regardless of sheet
order. A Survival-only signup remains Survival/melee, and Beast Mastery
is unchanged. Expected same-class role changes and the normalized Hunter
spec pair do not produce signup warnings; genuine other class/spec
differences still do. Applies to Raid-Helper scheduling.

**Consolidation fix:** previously this reverse flexibility was a GUI-only
worker override. Both entry points and the recruitment calculator now use
the same core Player logic; an explicitly absent event is not evidence of
an eligible alternate role.

### 4. Better composition preferences

- Prefer a roughly even melee/ranged DPS mix per raid; the penalty starts
  when the numbers differ by more than one. Unknown DPS styles are not invented.
- Inside a raid, prefer parties of tanks and melee, and parties of healers and ranged. Each
  party loses `weights.party_grouping` (20) for every player on its smaller side
  (`out_of_place()`). It stays below the raid mix penalty (40), so tidy parties never cost the
  raid its balance, and a strong party buff such as Mana Spring can still outweigh it.
- Devotion Aura only has a value for tanks, so it earns nothing in a party without one.
- Prefer different tank classes and a mix of healer classes. The engine
  charges for each same-class pair rather than forbidding duplicates.
  A 2+2 healer mix is preferable to 3+1 when other scores are equal.
- These are soft preferences so the solver will not throw away viable
  assignments just to achieve a perfect class or melee/ranged distribution.
- Party composition is optimized after the initial raid assignment pass,
  starting from that solution but allowing the second pass to improve it.

### 5. Buff accuracy and composition-aware scoring

The buff definitions were expanded/audited for the Forever ruleset:
equivalent effects are grouped to avoid double counting, assigned
specializations determine eligibility, minimum distinct provider counts
are respected, and exclusive party-buff slots (e.g. applicable totems) are
assigned to eligible providers. The file contains 23 raid-wide coverage
categories and 9 party-buff categories.

Raid-wide buffs retain their relative importance weights but now gain
points according to how useful they are to the actual raid composition
instead of awarding the maximum for mere presence. Covered effects score
approximately:

```
floor(buff_base × effect_weight × total_benefit_units / (4 × raid_capacity))
```

Each assigned member's benefit is defined on a 0–4 scale in `config/buffs.json`.
Universal effects retain their full maximum in a full roster; targeted
effects score more when more of the appropriate players are present.
Party buffs have separate weights and beneficiary definitions. The scheduler
enforces an exact party score for the current Shaman water-totem and Paladin
aura slots, even when the search stops early. For interchangeable providers,
the score is the best set of distinct effects that the available providers
can sustain. Nonexclusive effects contribute their full beneficiary value
when present. After each party/relationship solve, a shared exact fixed-party
matching calculator selects the best providers/effects and reconciles the
score before reporting or comparing relationship candidates. This also
handles future slots with differing eligible providers. The report lists
exact party points and any correction to the raw solver score; the solver
upper bound is retained. Scores and recommendations match the manual editor
for unchanged party rosters. No scoring weights or timing settings changed.

For example, one Restoration Shaman with another healer and three casters
scores Mana Spring at 48 points versus Healing Stream at 5 in the default
configuration; an Enhancement Shaman in a purely melee party can correctly
prefer Healing Stream. Multiple Shamans may sustain both water totems, once
each. No live
combat-log validation is included; these are planning heuristics, not an
exact DPS simulation. Encounter-specific utility, resistance and
single-target cooldowns are outside the existing scope.

### 6. Participation: give everyone both raids

Add one 80-point bonus for a player receiving both different raid types
during the week, only if they have a combined missed-opportunity credit: in their latest
eligible week they could have had both and did not (see *Bench rotation across weeks*). With
bench rotation off, nobody gets it. It adds to the combined rotation bonus. This is a
preference, not a mandatory requirement for people who cannot attend both.
It is separate from the existing reward for getting each player at least
one raid and does not award points for repeating the same raid type.

### 7. Solver time and meaningful improvements

The optimizer uses OR-Tools CP-SAT. Default maximum is 300 seconds **per
pass** (two normal passes, plus an optional relationship pass capped at 30 seconds by default). Adaptive stopping may finish sooner if the
best solution has not gained at least 40 cumulative points over 60 seconds,
after a minimum runtime of 60 seconds. Small gains add together toward the
threshold rather than resetting the timer one at a time. A search can also
stop at the configured absolute score gap of 39 points, or at proven
optimality. The report shows elapsed time, score, upper bound and why each
pass stopped. The GUI exposes the maximum time, patience,
meaningful improvement and all weights for adjustment.

The scheduler uses the shared `solve()` routine for both normal passes and
the optional relationship pass, with progress updates. All optimization
paths, including recruitment, share CPU worker
selection. The default `solver.num_workers: 0` detects logical CPUs available
to the process and uses up to 16 workers. On older Python versions the code
falls back to CPU affinity when available, then the OS CPU count (at least
one). To set a manual worker limit, use a positive integer in
`config/config.json`; it will not exceed detected CPU availability. The cap of 16
in automatic mode avoids excessive search overhead on very large machines.
The text report records the number of workers for each scheduling pass.
Time limits, early stopping, objectives and constraints are unchanged;
different worker counts can produce different valid rosters within the
same time limit.

Default scoring in `config/config.json`:

| Goal | Points |
| --- | ---: |
| Missing required tank/healer/DPS (manual draft only) | −10,000 per role shortfall |
| Player placed in at least one core raid they signed up for as more than tentative | +1,000 |
| Filled raid seat | +300 |
| Available signup assignment | +1,500 |
| Bench signup assignment | +1,450 |
| Late signup assignment | +500 |
| Tentative signup assignment | +0 |
| Player placed in both raid types after missing that last time (bench rotation on) | +80 |
| Barrow Deeps bench rotation | +40 per consecutive missed eligible BD opportunity, capped at 3 |
| Hyjal Summit bench rotation | +40 per consecutive missed eligible HS opportunity, capped at 3 |
| Onyxia bench rotation | +40 per consecutive missed eligible Onyxia opportunity, capped at 3 |
| Combined bench rotation | +40 per consecutive eligible week with fewer than two raids, capped at 3; awarded for receiving both |
| Raid-wide buff base | 40 × effect weight, adjusted for beneficiaries |
| Change from event-specific signed role | −5 |
| Raid melee/ranged imbalance beyond one | −40 per excess |
| Party mixes tanks/melee with healers/ranged | −20 per player on the smaller side |
| Same-class tank pair | −80 |
| Same-class healer pair | −40 |
| Party buff base | 1 × effect weight and beneficiary value |

The prior weights from the session are preserved; signup-status
bonuses are independently adjustable. Solving is weighted rather
than a strict ranking of every goal.

### 8. Desktop GUI and dependencies

- Python/Tkinter desktop interface for non-technical raid leaders.
- **Setup:** signup links, IDs, saved event JSON, the Parse Night toggle/
  target raid, and manually entered PUGs.
- **Player Management:** open player profiles, Warcraft Logs parse management,
  and player relationships from one dedicated tab.
- **Settings:** signup options (tentative, cross-role and saved offspecs),
  optimizer timing and relationship preferences, Parse Night metric and
  points per percentile, and inline scoring weights. Click **Apply scoring
  weights** to validate and commit changed weights before building; other
  settings are read directly when building. Settings are retained for the
  session and across raid-week resets, not automatically saved to config/config.json
  for future launches. Edit config/config.json to change persistent defaults.
- **Raid rosters:** roster and party/buff views, plus adjoining Edit raid
  rosters, Discord export, Player schedule, Signup warnings and Full report
  actions. The last three open separate, reusable windows after a schedule
  is available, retain search/filter and export features, and update when
  rosters change. Reset raid week hides these windows and clears their data.
- Runs execute in a separate subprocess so the interface stays responsive.
  Build and Cancel, the progress bar (visible only during a run), elapsed timer and wrapping status
  message stay in a fixed top toolbar across all tabs and window heights;
  only the notebook content resizes. Selected tabs are larger and bolder
  than inactive tabs across both the main and roster notebooks. The initial window fits typical
  laptop screens. A cancelled run retains prior completed results.
- Raid roster, five-player party, buff coverage, player schedule and
  complete report views; text report export, clipboard copy and player search.
- **Small-window layout audit:** custom dialogs now choose a screen-fitting
  initial size. Setup, Settings, PUGs, profile details and
  the roster-editing sidebars have scrollable forms; bottom action bars in
  dialogs reserve their own space and wrap to another row if necessary.
  Tables have vertical and horizontal scrolling, long descriptions wrap,
  and party-specific buffs use a separate roster tab so they do not
  consume the party list's space. The move/swap dialog has a scrollable
  destination list. Discord preview images continue to fit the available
  canvas, with copy/save actions kept below it.
- Updated launcher plus pinned OR-Tools 9.15.6755 to accommodate standard
  Windows x86-64 Python 3.14 as well as 3.11–3.13. tzdata supports timezone
  lookups on Windows. No runtime installer is bundled.
### 9. PUGs and the additional raid calculator

Earlier tests showed how hypothetical tanks/healers could make another
10-man possible. The GUI supports PUGs with explicit role, class,
spec and exact raid availability. They are never added to Raid-Helper.
The old fixed **Add 10-man tank + healer** shortcut has been removed.

Use **1 additional Barrow** or **1 additional Hyjal** in PUGs after a successful schedule
build. Each plans only its own raid (`raid_type` in the worker request). There is no button
for Onyxia; `calculate()` without a wanted type still compares every raid.
It replaces the former 10-man-only calculator and separate **Why not another
10-man?** button.

1. Checks the chosen raid on each of its event nights using the exact normalized
   signups and existing rosters from the successful run, including existing
   PUGs. An already active 20-man on a night cannot be duplicated.
2. Allows legal reshuffles while preserving all existing raid counts and
   at least each previously scheduled player's number of assignments.
3. Requires all existing raids to be full and every raid to satisfy role
   minimums and maximums. The new raid must be completely filled (10/10 or 20/20); there is no cap on additional 10-mans when earlier ones
   are full. Only one extra raid is proposed.
4. Chooses the smallest total number of PUGs across the candidate
   plans. If equally economical, prefer less disruption and improved
   class and melee/ranged balance. The calculator does not optimize the
   full raid/party buff score itself.
5. Automatically adds only the chosen plan's hypothetical players to
   PUGs, each available for the exact required night and raid
   type. A PUG may fill an existing raid to free an eligible real
   player for the additional one. The result message states the target
   raid size, night, number and roles of PUGs.
6. Click **Build raid schedule** again. The normal optimizer chooses its
   final rosters and scores all buffs; it is not forced to reproduce the
   calculator's exact witness arrangement.

The calculator is disabled before a successful solve, during runs, and
when setup differs from the last successful run. A completed solve with
zero ready raids and a nonempty signup snapshot may calculate PUGs for
the first viable raid. Each eligible night/type candidate has a 15-second
search limit (one search per event night of the chosen raid).
The minimum is reported as proven only when all competing possibilities
are resolved, or a zero-PUG plan is found. Nothing is added if no
feasible plan is found or the operation is cancelled. A zero-PUG plan
adds nothing and indicates that a legal reshuffle is already possible.
The standalone "Why not another 10-man?" analysis was removed; the **1 additional**
buttons give an actionable plan instead. They keep the stricter "all existing rosters
must be full" requirement, so a failed search does not rule out schedules that would relax it.

## Roster editor and comparison

### 10. Interactive roster editor

After a successful build, open **Raid rosters → Edit raid rosters…**.
The visual editor displays scheduled raids as panels of five-player parties,
with draggable class-colored player cards, tank (shield), healer (cross),
melee (crossed blades), ranged hunter (bow), and caster DPS (wand and spell
sparkle) icons based on the actual assigned spec. Caster/hunter distinctions
are visual only: both still count as ranged DPS for scheduling and scoring.
The cards also show role/spec labels, open seats and
each night's available bench. The bench is divided into **10-man only**,
**larger raid only** (labeled with its configured size, currently 20-man),
**Onyxia only** and **Both raid sizes**, with a count in each section. Sections combine
signups for that specific night with the current draft's weekly lockouts.
For example, a player signed up for both raids Tuesday who is assigned a
10-man Sunday belongs in Tuesday's **20-man only** section. If all the
player's signed raid types are blocked by assignments on another night,
they appear separately in **Lockout conflict**, excluded from the available
count. They can still be dragged or swapped with the existing explicit
lockout-override confirmation. Selecting a benched player displays which
raid type is locked, even if another type is available.
Players appear once and categories recalculate after every draft edit,
undo or reset. Manual overrides never change actual signup availability.
The visual editor hides empty categories and sizes each remaining panel
to fit its own cards and heading rather than stretching to fill a row.
Panels wrap when space is limited. An entirely empty bench has a small
Drop player here target so rostering changes remain possible. The classic
editor and Move / swap list also show the categories.
Use **Maximize window** to expand the editor and **Restore window** to return
to its previous size. The **Board zoom** controls above the board change raid
and bench panels, player cards, icons, labels and night headings together
from 60% to 160% in 10% steps. Click the percentage to reset to 100%, or hold
Ctrl and scroll the mouse wheel over the board to zoom. Bench categories
wrap to fit the visible width at the chosen scale. The score, sidebar and
other controls retain their normal size; drag-and-drop targets and the
drag preview follow the scaled cards.
**Hide bench** beside the zoom removes every night's bench from the board, including its
drop targets, until it is unticked or the application closes. Move / swap still lists
the bench, and the roster itself is unaffected.
Nights without a scheduled raid are left off the board unless **Show nights without raids**
is ticked (`shown_nights()`, also remembered for the session). A night stays while its raid
is being edited, even if seats become empty.
Scroll horizontally and vertically to reach
other raids; dragging near the board edges scrolls automatically. The old
tree editor is retained as a backup: right-click **Edit raid rosters…** and
choose **Classic roster editor (backup)**, or press Ctrl+Shift+E. Changes apply to a temporary draft
of the exact signup snapshot from the completed run.

- Drag a player onto a party with a free seat, or onto another player to swap
  their assignments. A player can be moved to their night's bench, or a
  benched player can replace a rostered player. The Move / swap selected
  button is an alternative to dragging, including for distant parties.
- Select an assigned player and choose one of their eligible roles. A move
  preserves the assigned role when legal, otherwise uses the destination
  signup's role and associated spec. It never invents offspecs.
- Moving or swapping someone into an unsigned event (including an explicit
  Absence) prompts a separate Yes/No warning, default No. Yes approves
  only the manual assignment, not a signup or actual attendance. The popup
  identifies the character's fallback class/spec and role: use a signed
  profile on the same night if possible, then the same raid type on another
  night, then another signed profile. The unsigned assignment receives no
  signup-status bonus and uses the score for unknown parses on Parse Night.
  A ! marker on the card and the roster warnings identify it. Both
  sides of a swap are checked, and declining any required confirmation
  leaves the entire draft unchanged. Apply preserves these overrides in
  the edited schedule; Undo and Reset work normally. Rebuilding the schedule
  uses only real signups. Native Raid-Helper publishing still requires a
  valid live signup; use manual pings/image export or have the player sign up.
- **The editor never refuses an edit because of a rostering rule.** `rule_issues()` returns
  every broken rule with a severity: tank/healer maximum, a role that is not signed
  or confirmed, the same player in clashing raids, an emptied raid, an unfilled earlier group.
  `move()` and `change_role()` raise `RuleBroken` when an edit makes one worse, and go through
  with `allow_rule_break`. All of them stay in the warnings panel. The role list offers every
  role the class can play (`Player.any_role`, set only by the editor). What still cannot be
  done: a sixth player in a party, more players than the raid size, the same player twice in one raid, a role the class lacks,
  and adding or removing raids.
- Moves that conflict with another raid assignment offer Yes (empty the old seat), No (keep
  both seats, `keep_conflicts`) and Cancel. For the same raid twice on one night there is only
  Yes/No, as both seats cannot be kept. Both sides of a swap are checked, and Undo reverses
  the whole transaction. Automatic scheduling still enforces every rule.
- **Only complete raids lock their players** (`complete_raids()`: every seat and role minimum).
  Someone seated in an unfinished raid stays on the available bench for every other raid they
  signed up for. Placing them there removes the seat in the unfinished raid with no question,
  including any the removal itself would raise (last raid lead, emptied raid); the status line
  says so (`RosterEditor.dropped`). A double seat with an unfinished raid only remains when an
  officer chose to keep both (`tentative_seats()` notices); completing both raids raises the
  `double` rule.
- **Score changes** (`MoveList`) shows `RosterEditor.log`, one `(note, change, reasons)` per undo
  step, leaving out steps that did not change the score. It grows to 14 lines and then scrolls.
  For swaps, `explain()` compares the `causes` of both `evaluate()` results, which split every
  point into raid, player or buff. Equal gains and losses of the two players cancel out, and
  the reasons always add up to the whole change.
- **Apply** lists `apply_problems()` (unfilled raids and broken rules) and asks; `result()`
  refuses such a roster unless called with `allow_problems`. A saved team roster records
  `rules_overridden`, so loading it does not drop those seats. Its `complete` flag stays false,
  so **Load as schedule** opens it in the editor.
- A roster with a score loss of 40 points or more requires confirmation; smaller losses,
  unchanged or improved scores apply immediately. New raids are still created
  by running the optimizer.
- The editor scores each draft using the same existing objective, immediately
  showing total points, difference from the starting roster and raid-buff
  score change. Fixed party buffs are re-evaluated with exact provider-slot
  matching, not a new full scheduling solve. The original score is recalculated
  using the same shared evaluator as the scheduler, so opening the editor
  does not change the reported score simply by recalculating buffs.
- Undo and reset are available. Discard closes without applying. Applying
  refreshes the raid roster, metrics, buff breakdown, player schedule and
  text report. The report identifies edited rosters as manual,
  not solver-certified optimal. Building again runs the normal optimizer
  without treating edits as pinned assignments.

This combines automated composition with manual review. Bench and placement explanations are in **Full report…**. Explicit roster pins are still future work.

### Roster comparison and readable reports

The **Compare rosters…** button was removed from the Raid rosters tab (it is not the
same as **Compare rosters…** in the Team rosters window). The baseline comparison and
"why did a player miss a raid" window it opened is still in the code but has no
button now. The text below describes it as it was.
Without a baseline, the window already explains why eligible players missed
a raid. Click **Save current as baseline**, then change signups, optimizer
settings or preferences, add PUGs, rebuild, or apply manual roster edits.
Reopen the comparison (or keep its window open) to review **Baseline → Current**
counts, changed roles and parties, raid-by-raid changes, and relationship
outcomes. The baseline is an independent in-memory snapshot identified by
Discord player ID rather than character name; it is never overwritten by
a rebuild. Replace it explicitly, clear it, or reset the raid week. Closing
the app also discards it. Copy comparison copies the displayed text.

PUGs, changed signup inputs, scoring context, or player preferences
can change the comparison. Weighted points are not necessarily comparable
if weights change; compare actual raid attendance and effects covered instead.
Explanations use recorded signup availability and supported roles, completed
rosters, and role requirements. Only eligible players who received no raid
or could have received both raid types but received just one are listed. An
alternate signup night for a raid type already completed is not a missed
raid and is not explained; the weekly lockout limits participation to one of
each type. This shorter filter applies to both the readable report and roster
comparison.
When a candidate could potentially have been substituted, the report says
that it cannot prove the exact selection trade-off. Draft raids are not
counted as scheduled; manual edits are not described as solver decisions.
Neither comparison nor explanation invokes a new solve.

**Full report…** defaults to Readable report: week overview, issues to review,
placement explanations, relationships, party rosters, missing effects,
signup warnings, and buff points. Select **Technical details** to see the
original complete solver output and diagnostics. Copy report and Save text
report use whichever view is selected. Reset raid week restores the readable
view and clears the comparison baseline.

## Player data

### 11. Persistent player profiles

Open **Player profiles…** from Player Management. Successful schedule
builds and successful WCL signup loads automatically record real player
identities, observed names, and class/spec/role combinations in the local `data/player_profiles.json` file. Profiles remain available across app restarts
and lockout weeks, including players who did not sign up this week.

- Raid-Helper profiles use the Discord user ID, not the player's current
  displayed name. Name changes add aliases to the same record. A Raid-Helper
  fallback name without a user ID is not treated as a stable identity.
- Only Raid-Helper profiles are displayed and used. Previously saved
  inactive-source records are preserved in the local profile file without
  being displayed, scored or modified.
- Edit a preferred label and notes. The roster still displays the current
  signup name. Guild-rank functionality is mothballed: no rank column,
  field, search or scoring. Legacy rank metadata is retained unchanged.
- Check **Raid lead** for people who can lead. `raid_lead_ids` in the request become
  `Player.raid_lead`; every running raid with at least one earns `weights.raid_lead` (5,000,
  above any single player's signup and first-raid points). It is a reward, not a penalty, so a
  raid without a lead is never less worth running. When any profile has the flag
  (`raid_leads_in_use`), raids without a lead are named in the editor's warnings, the roster
  header and the report. In the editor, a move that takes the last lead out of a raid raises
  `RaidLeadRemoved` and needs confirmation. The flag is per computer, like all profiles: a team
  roster is judged by the flags of whoever loads it. PUGs cannot be raid leads.
- **Automatic raid leads** (`app/raid_leads.py`). Each entry of `event_sources` gets `leaders`:
  "posted" from `leaderId`/`leaderName` and `creator`, "named" from `coLeaders` and from the
  title and description (a leader label followed by names or mentions, or a name followed by
  "(RL)", "is leading" and so on). Written names must match someone signed up that week and
  be unambiguous. Tank, healer, loot and similar leads do not count. The worker counts them in the
  same build; `install_result` then ticks the profiles (`mark_raid_leads`) and stores the
  reason. A change by an officer sets `raid_lead_by_officer`, which is never overridden
  (`not_raid_lead_ids` in the request). Only people with a profile are ticked. The shapes of
  `creator` and `coLeaders` are undocumented here, so IDs, names, records and lists all work.
  The report's event lines say who was found.
- Check **Low roster priority** on the selected profile and save. The flag
  is off by default, including existing profiles. It waives that player's
  at-least-one-raid bonus (`everyone_placed`, normally 1,000 configurable
  points), regular both-raid-types bonus, and all three historical
  bench-rotation bonuses. Signup-status preference, filled seats, buff utility
  and all other composition scoring remain unchanged.
  The player remains eligible for every signed event and can fill required
  seats or roles. The optional existing private Notes field can record the
  reason. The flag follows the stable player identity across weeks and
  alternate characters, respects source namespaces, and is not included
  in Discord exports. Uncheck and save to restore the attendance bonuses. Historical attendance is still recorded while the flag is enabled.
- Observed specs are historical information only. To make an offspec
  usable across weeks, explicitly select an observed class, role and spec
  in the confirmed offspec section, add/replace it and save the profile.
  Remove a confirmed role to restore normal signup-based behavior.
- A confirmed same-class tank/healer spec may be used for another eligible
  signup if cross-role flexibility is enabled and a role change is needed. A confirmed DPS spec may
  override the hardcoded fallback for a tank/healer signup. The current
  signup's class, main spec and role remain authoritative. A different
  class, an unsigned event, or an absence cannot be overridden by the
  optimizer or by saved offspec settings. The separate manual roster-editor
  signup override does not change this rule for automatic scheduling.
- Uncheck **Use confirmed saved offspecs** to ignore confirmed overrides
  for a run. The cross-role checkbox still controls whether demonstrated
  support roles can fill another signed event. Notes and observed specs do not affect
  scoring. The priority flag still applies independently of the offspec
  checkbox. Weekly lockout rules and default solver weights are unchanged.
- A run carries a snapshot of the confirmed offspecs and low-priority
  identities it used; manual roster editing and recruitment calculations
  use the same snapshot. Saving a changed flag or confirmed spec requires
  rebuilding before recruitment calculations can use it. Manual edits to
  an old roster remain tied to its original signup/role/priority snapshot.
- The file is saved atomically and external modifications detected before
  saving are rejected rather than overwriting them. Keep a backup and avoid
  running multiple editors against one file simultaneously. The profile store is local and is not uploaded. Native Raid-Helper
  publishing is a separate, explicitly confirmed operation, not a profile write. The distribution does not
  contain populated player records; retain your existing profile file when
  updating or moving the folder.

Hypothetical PUGs are never saved to the player database. Old observations
never create weekly signup rows, and ordinary solver runs do not record actual
raid attendance. Attendance snapshots are recorded only by Discord Export;
independent WCL attendance verification remains deferred.

#### Warcraft Logs parse data (Parse Night part A)

Open **Warcraft Logs parses…** on Player Management. Signup sources are optional.
When signup sources are provided, on the first successful open for a raid week the app loads them in a
cancellable background process without running the optimizer. Subsequent
opens reuse that signup snapshot for the rest of the session, even if the
Setup sources are edited. A warning explains that Reset raid week is required
to change the WCL signup snapshot. Confirming Reset raid week clears it, and
the next open with real signup sources loads fresh signups. Restarting the
application also starts a fresh session. Failed or cancelled loads are not
cached. The Build raid schedule button still downloads current signups;
its results do not replace the WCL snapshot. This cache does not consume
WCL points or change the separate WCL query and parse-score caches.
The window lists all eligible signed character/class/spec/raid
combinations, not only assigned roster members. Hypothetical PUGs are excluded. Existing rosters and solver settings are untouched.
Historical player profiles and previously linked characters are always
included in the default WCL table, even when weekly signups are loaded.
Exact matching current-week records take precedence over duplicate historical
targets. With no signup sources, the table uses saved profiles alone.
Candidate raid/spec combinations from past signups and saved links do not
establish current availability. Review and confirm matches before saving.
Refresh all linked in the player summary now includes linked historical
records; select only the players you want to refresh to conserve API points.
This allows Parse Night scores to be available for the very first schedule
of the week. The legacy profile-import rollback flag remains available.

1. Create a WCL API client using the [official Forever API documentation](https://www.archon.gg/wow-forever/articles/help/api-documentation).
   Enter its client ID and secret in the dialog, or initialize the fields
   with local environment variables `WCL_CLIENT_ID` and `WCL_CLIENT_SECRET`.
   In the private testing package only, click **Save credentials** and
   confirm the local storage warning (No is the default) to write an encrypted
   record to `data/wcl_credentials.json`. Choosing No
   leaves any existing file unchanged.

   The file contains a versioned Fernet-encrypted credential payload, using
   a fixed application-wide key rather than the user's API key. This protects
   against casual inspection but not someone who can access the source or
   executable and recover the shared key. Do not share the file. No extra
   password is needed. Old unencrypted files still load without modification;
   clicking Save credentials and confirming converts them to the encrypted
   format. Missing files start blank (or use explicitly configured environment
   variables); empty legacy files or missing legacy JSON fields start blank.
   Malformed or damaged files give a nonfatal warning; saving replaces them.
   Loading never triggers a lookup. Retain this file when updating; resetting
   the raid week does not touch it. Keep the built-in key stable across updates.
   The encryption format is portable between copies of this app with the same key.
   Source packages and the `.exe` never contain saved credentials, and credentials are
   never included in profiles, exports or configuration. Saving is allowed only where the
   testing marker is present; the `.exe` build includes the marker by default (set
   `RB_SAVE_WCL_CREDENTIALS=0` when building to leave it out).
2. The default parse table shows one row per Discord player, with columns
   for character/spec, BD Med/Best (Barrow Deeps), HS Med/Best (Hyjal Summit)
   and status. Each raid displays median and best percentiles in one cell,
   for example `45.4 / 77.5`. Click a raid heading to sort numerically by
   median, using best as a tiebreaker; missing values sort last. The stored
   scores and optimizer metrics stay separate. A dash means no candidate for
   the raid (or no value for that metric); Unlinked, Linked, No logs and
   Failed distinguish other states. Multiple means multiple character/spec
   records for that raid; no score is chosen or averaged in that case.
   Double-clicking a player opens the existing Player profiles window with
   that Discord identity selected. Closing the profile returns to the WCL
   table without changing its view. Use **Character details…** to open a
   focused detail table for the selected player(s) when managing WCL links
   and individual raid records. The detail table displays character IDs,
   role, raid, last successful refresh in UTC and lookup status. Sorting and
   refreshing retain this filter. **Back to player summary** returns to one
   row per player, restoring the original player selection.

   Find the actual character's public page in WCL Forever. Select the player
   (or the exact character/raid rows in details), click **Link selected…**,
   and paste the normal Forever
   character profile URL (`/character/us/normal/ozzy%20blinks`, for example),
   a `/character/id/…` URL, or the numeric character ID. Both literal and
   percent-encoded spaces are accepted. Named URLs require the API
   credentials first, and resolve the exact name, server and region in a
   background query, with API-based server and guild discovery if
   the API name lookup does not find it. The app validates the returned name and selected class
   and shows the numeric ID for confirmation before saving. Numeric links
   still work without credentials. Records sharing the same signed name,
   player and class can be linked together. A summary selection spanning
   different characters or conflicting saved IDs asks you to choose the
   exact rows in Character details. Confirm the correct character;
   Raid-Helper's Discord display name may not be a WoW name. Links are saved per signup name/class/spec/role/raid, and can be
   corrected or removed. No fuzzy matching or guessed character names.
3. Click **Refresh selected** or **Refresh all linked**. In the summary,
   Refresh selected refreshes all linked records for the selected players
   in the current scope; in the detailed view, only the selected records.
   Refresh all linked refreshes all visible players' linked records, so in
   the focused detail view it does not look up unrelated players. Return
   to the summary to refresh everyone. The background queue uses
   public OAuth client credentials; no private logs are requested.
   The dialog displays the authentication or character/raid lookup stage,
   elapsed time, completed/total count, and a progress bar during requests.
   **Stop lookup** returns to idle promptly, retaining saved results and
   ignoring late responses. Each HTTP request uses a 20-second network
   timeout; the UI abandons a stage after 45 seconds even if an underlying
   network call is blocked. An abandoned daemon thread may still finish
   its in-flight request, but cannot save data or interact with a new
   lookup. Saved values, last successful refresh in UTC, unlinked entries,
   missing logs, failure details and final success/failure counts remain
   visible. A failure does not replace the last successfully saved score.
   Click **View lookup errors…** for a scrollable, copyable list of failures
   with the WCL message, character ID, signup, raid, spec, role, and metric.
   Character-specific ranking errors no longer stop subsequent lookups;
   global access, quota, and schema failures still stop the batch.
   A `No database points remaining` (or other WCL quota exhaustion) error
   stops the queue immediately. The result distinguishes saved, failed and
   unattempted rows, and advises waiting for the hourly point reset. No
   automatic retry is made. Previously saved scores are retained.

   **Reduce API usage** contains two default-on options:

   - **Cache character, guild and report lookups:** reuse successful metadata
     responses in the running app across WCL dialog opens, isolated by API
     credentials and exact query/variables. Class mappings, character and
     guild metadata expire after one hour; report lists after 10 minutes;
     name misses after five minutes. API errors are not cached. Uncheck to
     send fresh metadata queries.
   - **Reuse parses refreshed within the last 24 hours:** skip still-fresh
     verified scores already saved in player profiles and reuse matching
     cached rank results from the same session. Cached scores keep their
     original timestamp. Uncheck to force fresh rankings. Identical
     character/raid/spec/role/metric queries within one refresh are always
     deduplicated, even when forcing a refresh. No cross-raid or cross-spec
     reuse occurs. The in-memory cache is bounded and does not persist across
     app restarts, but saved player scores do.

   No live quota balance or reset countdown display was added in this update.

4. Open **Player profiles…** to review stored data, including historical
   links and scores. Saved links and parse scores persist across resets and app restarts in
   `data/player_profiles.json`; the in-memory API response cache is session-only. Changing a character link clears the associated
   old score instead of assigning it to the new character.

The API requests go to `https://www.warcraftlogs.com/api/v2/client`, not the
Forever character website host, following the official Forever documentation.
If a valid Forever name/realm query returns no character, the app retries
the same exact name with display-name capitalization and a lowercase region.
If neither resolves, the application uses up to six distinct existing
character links (prefer the selected player, current signups, then older
profiles) to ask
WCL for the characters' server slugs, region slugs and guild IDs. It can
reuse a verified exact existing match, retry with the actual returned
server/region identifiers, or use the documented guild character collection
for up to three observed guilds on the requested realm (four pages of 100
characters per guild). It will not search every character on a server.
Exact name, signed class and realm are required for guild matches; ambiguous
or incomplete searches do not save a link. If the API cannot resolve a player
outside the linked guilds, import a recent report containing that player.
There is no direct website request or saved-character-HTML workflow.
The new discovery queries are tested with simulated API responses; live
Forever support for the metadata and guild character listing still needs
verification. Failed queries show the API error or the discovered server
identifiers and guild count, without exposing credentials.
An HTTP 404 identifies the failing OAuth or GraphQL endpoint, and stops the
lookup rather than repeating the same failure for every character.

##### Importing a guild's characters (source version only)

The button is hidden in the packaged `.exe` (set by `SHOW_GUILD_IMPORT` in `raid_wcl_ui.py`, which is off whenever the program is frozen) until it has been tried against the live API. When running from source, in the Warcraft Logs window, **Import guild
characters (level 60)…** asks for a guild page URL
(`forever.warcraftlogs.com/guild/id/12345`, a `/guild/characters/12345` page, or the
`/guild/<region>/<server>/<name>` form) or the numeric guild ID. It reads the guild's
characters through the API (up to 1,000, ten pages of 100), keeps only level 60 when
WCL reports levels, drops unsupported classes and duplicates, and opens the same
**Review Warcraft Logs character links** screen as the raid-log import, so you
confirm every match and unmatched characters are kept for later review. Nothing is
created or overwritten without that review, and the import never decides who owns an
alt. If WCL rejects the `level` field, the guild is read without it, the window says
all levels are listed, and you should review accordingly. Characters with no level
shown are included and counted in the status line. This reads the guild's character
list, not its report history, so it does not choose a date range. It has been tested
only against simulated API responses; the `level` field and the guild lookup are the
parts that most need a real try.


##### Import characters from a raid log

With real signup sources loaded (no schedule required), open **Warcraft Logs
parses…**, enter the API credentials and click **Import characters from raid
log…**. Paste a public or unlisted Forever report URL or its 16-character code.
Supported report zones are Onyxia's Lair, Barrow Deeps and Hyjal Summit.
The request reads the report's ranked character IDs, names and classes from
the public API. Characters without ranked boss kills may not appear. It does
not use report-local combat actor IDs, and does not fetch parse scores yet.
A report from Hyjal can identify a signed character for both Hyjal and Barrow
Deeps: the character ID is raid-independent, but the parse scores are not.
A suggestion for Barrow does not assert that the character attended Barrow.

The importer now uses Warcraft Logs class IDs and prefers class metadata
from the API. Older cached WCL scores without a verified class are discarded
on profile load, except hunter scores (whose class ID did not change).
Saved links are retained; review previously linked characters and refresh
their scores. Unlink incorrect characters before re-importing them.

The review screen shows one row per Discord identity, signed character name
and class, listing all of that character’s signed raids and specs together.
Different signed names or classes remain separate. Assigning or clearing a
proposal affects every raid/spec target represented by that row. Existing
conflicting IDs are highlighted and must be reviewed rather than silently
merged. The raid-specific parse cache remains separate.
The review screen automatically fills suggested characters for unlinked targets
using same-class matches: exact names, names normalized for spaces, accents,
punctuation and emoji, partial/first names, close spelling, known profile
aliases, and previously confirmed IDs for the same signed name. It compares
both sides and leaves near-ties, conflicting identities and multiple candidate
characters blank. The **Match reason** column explains each proposal.
**Suggest remaining by class…** can optionally propose a match if exactly one
unmatched signup group and one unclaimed report character of that class remain;
this is not proof of identity, so verify such suggestions carefully.
For Discord aliases,
select the character’s grouped signup row, choose the real character from
the class-filtered report list, and click **Assign to selected**. Review or
clear proposed links before selecting **Save links & pending** (or **Save reviewed links** in rollback mode). Existing links
are never automatically replaced; a manually assigned replacement clears only
the affected old parse cache. The same ID cannot be assigned to different
players within the same profile source. Saving is atomic; cancellation or
a failed save leaves existing profiles unchanged.

When profile-based importing is enabled, the bottom of the review window lists
unmatched report characters. **Save links & pending** atomically saves approved
links and retains unmatched character IDs, names, and classes (no parse scores
or new Discord identities). You can save a report with zero known players.
The **Review pending characters (N)…** button reopens the stored candidates
without another WCL API call. After future signups have been loaded, match
their newly observed identities against those saved report characters. Already
linked IDs are removed from the pending list when the review is saved. The
pending list persists across raid-week resets and app restarts. Unknown report
characters never create profiles, and no historical profile or pending character
is treated as signed up. Historical aliases/specs are candidates only; verify
them, especially for players with multiple characters.

After saving, use **Refresh selected** or **Refresh all linked** to retrieve
the raid-specific parse averages. You can import multiple reports sequentially
if one report does not include everyone. This report-import workflow has
offline tests with simulated API results. The user has also reported
successful live report import and parse refresh; this is not a fresh
independent authenticated verification of every query path.

Queries target Barrow Deeps (WCL zone 3003, 10-player), Hyjal Summit
(zone 3002, 20-player) or Onyxia (zone 3001, always the 40-player ranking), with signed specialization and role filters, using
HPS for healers and DPS for other roles. Feral tank maps to WCL Guardian.
Both median and best performance averages are retained; the median is
shown first as a potential consistency measure. A tank DPS parse alone
does not establish tank survivability or overall tank quality. Current
WCL default partition/difficulty are requested; their returned values are
retained when available. Missing logs are null, not zero. Role/spec, actual
character and raid must match before Parse Night scoring. Identical same-class,
same-spec, same-raid signup rows for one Discord identity cannot distinguish
two different characters unless the signup source supplies that distinction.

**Validation status:** OAuth request construction, named URL resolution (including spaces), zone/role filters,
character class checks, missing/zero values, link/cache persistence and
failure handling are tested with simulated responses. Pre-schedule signup loading, request timeout, prompt cancellation, watchdog expiry and late-response isolation also have offline tests. User testing has confirmed that report import and subsequent rank refresh
can return saved parses, but individual named-character linking has not
been demonstrated to work reliably. The API-only metadata/guild discovery
fallback and all ranking variants still need live verification. A refresh
may encounter character-specific ranking failures or quota exhaustion.
Confirm known character/raid values against the Forever UI before relying
on them. The lookup never automatically refreshes any parse data; Part B
uses saved values only when explicitly enabled.

#### Parse Night roster optimization (Part B)

On Setup, after profiles have saved scores from Part A, enable **Build one
high-performance raid using saved Warcraft Logs parses** in the Parse Night
section. Choose the raid, and the night if it runs more than once (default: the first). For
Barrow Deeps and Onyxia splits, the designated roster is Raid 1; additional rosters get no
parse weighting. Parse Night starts disabled. The GUI defaults to
Hyjal, median parse average, and 10 points per percentile (adjustable
from 1 to 1,000). Best average is also selectable. Change the metric and
points per percentile in Settings → Parse Night settings. Click **Build raid schedule**.

The first pass solves ordinary raid assignments without parse scoring.
The second pass optimizes the full schedule and parties, adding parse
points only to the selected roster. It requires that roster to fire and
retains at least the normally achieved raid count and occupied seats per
raid type, ordinary (non-low-priority) distinct players placed, and overall
signup-priority points. Nights and assignments can change. All existing
lockout, signup eligibility, minimum-role, capacity and additional-raid
fullness rules remain hard constraints. Existing buff, composition,
participation and flex weights remain active. Relationship optimization
cannot reduce the resulting parse subtotal. The safeguards are relative
to the best solution actually found in the first pass, not a mathematical
guarantee of the globally maximum possible raid count.

Score = percentile × points per percentile (rounded to the nearest
integer). At weight 10, a 90 parse gives 900 points and a 30 parse gives
300 points. Missing/no-log records, unmatched signed characters or
offspec assignments use a low 30 (`raid_parse.UNKNOWN`), not zero. A known zero remains
zero. Percentiles are compared across signed specifications; healing
uses HPS, tanks/DPS use DPS. These scores are not a guarantee of tank
survivability, healing quality, or future performance. No data for other
raid types or different signup identities is reused.

The chosen roster is marked with a star; its detail and the private
schedule report show the measured average, coverage and score. The
manual editor calculates the same points from the saved run snapshot, so
manual swaps show their actual score impact. The standard Discord export
does not include parse data. Refreshing stored data requires a new build
to use it. If no matching saved scores exist or a viable target cannot
be scheduled within the solver limit with the safeguards, the run fails
with guidance to change the target, increase search time, or disable the
mode rather than silently cancelling other raids. With Parse Night off,
the original scoring is unchanged and no parse records are supplied to
the solver. The recruitment calculator still calculates minimum viable
PUGs independently of parse scores.

No credential or WCL API request is needed to schedule using saved scores.

Offline optimizer checks use simulated saved records. No fresh authenticated
WCL test was performed during the latest cleanup; see Part A for live status.
### 12. Player relationships

Open **Player relationships…** in Player Management once profiles have been populated by a successful
build or WCL signup load (including profiles saved from previous weeks). Choose two players from the same signup
source, select **Prefer together** or **Prefer apart**, and click **Add /
replace**. Select an existing pair to change it or remove it. Each unordered
pair has one saved preference; reverse order does not create another pair.
The preferences are saved automatically to the local profile file. The
existing version-1 profile format is backward-compatible; no migration is
required. Discord IDs identify the people regardless
of which signed-up characters they use.

- Relationships are optional; toggle **Apply player relationship preferences**
  in Settings → Optimizer settings. A friend pair gets +1 per shared raid, an avoidance pair gets −1
  per shared raid. Sharing a raid does not require sharing a five-person party.
  Several requests can conflict and the solver considers their net score.
- After the two normal passes, a third bounded optimization runs only when
  relevant saved pairs are present. It maximizes relationship score and then
  original composition score. It protects active raid instances, every raid's
  seat count, role shortfalls and each previously scheduled player's number of
  assignments. Signup classes, roles, availability and lockouts remain enforced.
- The maximum primary score loss defaults to 40 points (one weight-1 full
  raid buff). This is a total allowance across the whole schedule; each raid's
  raid-wide buff score is also protected by that same bound. Set the allowance
  to zero for strict score preservation. No original scoring weights changed.
- A raid also keeps every important raid-wide buff it had (weight 2 or more in
  `buffs.json`), unless a different raid gains a buff it lacked; each loss needs its own gain
  (`protect_important_buffs()`). The score allowance still applies to such a trade.
- A time-limited search may not satisfy every preference. The prior roster is
  retained if no acceptable improvement is found, and the full report shows
  each pair's shared raids, relationship score and the composition-score change.
  Missing/unstable identities and hypothetical PUGs are not scored. The
  manual editor recomputes the preference summary when changes are applied;
  manual edits are not restricted by this automatic score allowance.

## Discord export, attendance and bench rotation

### 13. Discord roster export

From **Raid rosters**, select **Discord export…** after building a schedule.
With two or more raids, the list ends with **All raids · image only**:
`render_all_rosters()` places every scheduled raid's card in one image, in as many columns
as come closest to 4:3. It has no message or pings. After the raids come two cards from
`left_out()`: people with a signup (tentative and bench included, tagged) and no seat in any
raid, and profiles with a parse on file (`score.status == "ok"`, any raid) that appear in none of the week's signups (an absence on any raid counts as an answer).
Nothing else computes these lists and they are not saved. The entry also appears for a single
raid when there is someone to list. WCL characters without a Discord link have no stored
parse and are not listed.
The dialog includes each active raid and its actual five-player groups,
including manually edited rosters. Select a raid or navigate with
Previous/Next. **Copy message** copies only the rostered players' verified
Discord mentions, separated by spaces (no title, names, group headings,
classes/specs or other text). Duplicate Discord IDs are pinged only once.
Large messages are split between mentions so each fits Discord's standard
2,000-character message limit. Paste each message into Discord separately
and review before sending.

The selected raid image is previewed beside the message. Right-click it and
choose **Copy image** (or click the Copy image button) to put the full-size
image itself on the clipboard, then paste into Discord. Copy the message
separately for player pings; each copy replaces the current clipboard content.
On Windows this uses the native bitmap clipboard with optional PNG data;
on Linux it uses wl-copy or xclip if installed. Platforms without image
clipboard support can still save the PNG normally.

Select **Save image…** for the current raid or **Save all
images…** for every active raid. PNG cards present class-colored player
names, assigned roles/specs, party numbers, and open seats. They are
generated locally using Pillow, which the source launcher installs and the `.exe`
bundles. The text export does not need Pillow.

Discord mentions are generated as `<@user_id>` only for source-provided
Raid-Helper IDs. Unstable fallback names and hypothetical PUGs are
never pinged. Players without a verified ID remain in the roster graphic
but are omitted from the message; the status indicates the omission count.
If nobody can be pinged, the message is empty and Copy message is disabled.
Copying the image alone never includes pings. Actual Discord notifications
depend on Discord's channel, account and notification settings. An image cannot ping players; attach
the PNG and paste the accompanying text to notify them. The application
never posts to Discord automatically.

#### Export-based attendance history

Clicking **Discord export…** records the entire current Raid-Helper schedule,
including applied manual edits, in `data/attendance_history.json`. This is
the current attendance source of truth by design, even if the dialog is
closed without copying or publishing. It records the Tuesday lockout week
from the imported event dates (not the current date), actual rostered
verified Discord IDs, original event-specific signup statuses, cancelled or
incomplete raids, and separate raid instances. Hypothetical PUGs and
unverified names are omitted from individual history. Cancelled/incomplete
drafts never count as attended raids.

Re-exporting a changed week **replaces that week's entire snapshot**,
including removed players, cancelled raids and removed extra raid runs.
Previously saved weeks are preserved and identical re-exports do not rewrite
the file. Export the full schedule for the week, not a partial schedule, as
the latest export is authoritative for that week. If a later successful
schedule has no active raids, Discord export still records the empty roster
snapshot. Reset raid week, copying an image/message, building a schedule,
and editing without re-exporting do not modify attendance history. Failed
history saves warn the user without preventing the normal Discord export.
The local file is excluded from distributed packages.

The snapshot represents presumed attendance based on the exported roster,
not independently verified encounter participation; WCL verification is
deferred.

#### Attendance history viewer

**Player Management → Attendance history…** is a read-only browser of the saved snapshots,
starting with the most recent Tuesday lockout week that has an exported running raid.
Move between weeks with Older / Newer, or Refresh after re-exporting. Cancelled,
incomplete and empty raids are not shown. Each raid night is grouped by event date and
every roster (including extra Barrow Deeps runs) is listed on its own with its seat count
and the event bench count.

- Selecting a raid lists its verified attendees alphabetically with role/class/spec where
  known, plus an untracked-seat line. There is no party grouping, and the window does not
  list the event bench or players assigned elsewhere (the data is still stored in the file).
- **Unrostered players** (last entries of the week's list): everyone who signed up that week
  but is in no raid on any night, alphabetical, with signup status and raid size. Someone
  rostered anywhere that week is excluded. Tentative signups are ignored: a player who was
  only tentative is not listed, and one with other signups is shown by those.
- **Onyxia: unrostered players** (weeks with Onyxia): signed up for Onyxia but not in it. The
  other two entries ignore Onyxia.
- **Players in only one raid:** everyone rostered in exactly one raid that week, with that
  raid and date.
- Older exports have no party or spec metadata and show a flat roster. Unverified identities
  and PUGs appear only as seat counts; missing signups are never read as attendance or
  absence. The viewer never writes and does not use WCL.

#### Bench rotation across weeks

On **Setup**, check **Use bench rotation** (off by default) to apply all
three rotation preferences. Uncheck it to ignore attendance history and
award no bench-rotation points for the next schedule. The stored weights in
Settings, saved weekly history and regular participation bonuses are unchanged.
Discord Export still records attendance, and Reset raid week keeps the
checkbox selection for the session. Rebuilding is required to apply a change
to an existing schedule; the manual editor uses the original run's choice.

The optimizer uses the saved history from **strictly earlier Tuesday lockout
weeks**, never the target week or later weeks. Under **Settings → Scoring
weights**, there are four independent weights (default 40 each):

- **Bench rotation — Barrow Deeps:** multiply the weight by the player's
  consecutive missed eligible Barrow Deeps opportunities; award it when
  they receive Barrow Deeps.
- **Bench rotation — Hyjal Summit:** the equivalent independent Hyjal weight.
- **Bench rotation — Onyxia:** the same for Onyxia, on its own streak.
- **Bench rotation — both raids:** (Barrow Deeps and Hyjal Summit) award an additional bonus when a player
  receives both raid types after receiving zero or one raid in prior weeks
  where they could have attended one of each on distinct nights. Either
  outcome counts as one missed combined opportunity.

Each consecutive-miss count caps at three. An eligible historical opportunity
requires an Available or Bench signup for an active raid on its specific
night. Tentative, Late, Absent, blank, cancelled/incomplete raids and weeks
with no export do not incur missed-opportunity credit. A week with no eligible
opportunity leaves the prior streak unchanged. Attendance clears the streak
for that raid type; only attending both types clears the combined streak.
Re-exporting a prior week recalculates the history from its replacement
snapshot, not from the number of times Discord Export was clicked.

For example, after missing both raids once, assigning a player to BD alone
earns 40 extra points; assigning both earns 120 (40 + 40 + 40). Assigning a
player who missed just HS to BD offers no rotation points for that placement,
but assigning them both earns 80 (40 for HS and 40 combined).
The weights are additive soft preferences, do not change eligibility,
lockouts or roles, and do not award points for an unsigned manual assignment.
A low-priority profile earns none of the participation or rotation bonuses,
including the regular first-raid and both-raid bonuses. Its historical credits
are retained and used again if the flag is removed. Set any weight to zero to disable that component.
The optimizer and editor use the same frozen historical credits for a given
built schedule; the Full Report lists prior misses and awarded points when
applicable. No prior history means neutral scoring. Invalid or unreadable
history is skipped with a warning rather than overwritten.

Keep the local history file when updating installations. No WCL attendance
verification or retroactive inference is required.

## Raid-Helper publishing

### 14. Raid-Helper native announcement publishing (guarded beta)

**Status: switched off.** In the Discord export window, **Check / refresh** and **Sync comp
(experimental)** are hidden and disabled (code retained, flag `SHOW_LIVE_COMP_TOOLS =
False` in `raid_helper_draft_ui.py`), and **Publish Confirm / Cancel** shows "Not
implemented yet" and writes nothing. The raid menu there starts with **All raids** (the
default), which previews every announcement with its own destination channel; when
publishing is turned on, All raids will send each raid's roster to that raid's own signup
channel (the channel box is greyed out), report each announcement separately so one
failure does not hide the others, and a single raid still lets you pick the channel. The
dormant implementation below still requires a Check / refresh and an exact live-composition
match before it will publish; that requirement must be replaced (publish the current roster
directly) when publishing is switched back on. Save-draft JSON and Open-native-comp
buttons are also hidden. Everything after this paragraph describes that dormant
implementation.

The **Discord export…** window still supports copying Discord pings and
formatted text and saving PNG roster cards. Click **Raid-Helper publish…**
for a native combined announcement per original signup event. Multiple
Barrow Deeps rosters are combined into named five-player groups
(Raid 1 · Group 1, Raid 2 · Group 1, etc.); Hyjal and other nights stay separate.

#### Setup and use

1. The server must have Raid-Helper Premium for the updating announcement
   with Confirm/Cancel. As an admin or member with Manage Server permission,
   use `/apikey` on the server and enter the server API key in the masked
   field locally. Alternatively set the local environment variable
   `RAID_HELPER_API_KEY`. Do not paste the key into chat or share it.
   It is not saved to config, profiles, local drafts, or packages.
2. Build a successful schedule from actual Raid-Helper events. Preview the
   selected original event, and confirm the destination channel (defaults
   to the original signup channel; can be changed to your test channel). Channels
   are shown by name when Raid-Helper gave one, else by ID. The box accepts the name of any
   of the week's signup channels or any numeric channel ID; the ID is what is sent.
3. Click **Check / refresh**. Read-only GET requests fetch the event and
   its native comp by the source event ID. The app checks that players
   have verified Discord identities, still have same-class signed
   event entries, and the current composition's native role/spec template
   supports the assigned roles/specs. This step requires no API key.
4. If the composition differs, open the event’s Composition Tool directly
   in Raid-Helper to arrange the actual signed users in the displayed groups
   manually, or try
   **Sync comp (experimental)** first on a disposable event. The latter
   requests a full composition replacement, with explicit confirmation.
   It retains existing confirmation statuses for the same player IDs
   and uses unconfirmed for new assignments. An existing synchronized
   announcement may update when the comp changes. Do not test this on a
   production event without accepting that risk.
5. The documented composition PATCH accepts names, positions and native
   class/spec fields but does not document writing Discord user IDs.
   Experimental sync supplies both observed identity fields and then
   independently reads back the live comp. If IDs, slots, group names,
   classes or specs differ, the app refuses to publish. The attempted
   PATCH may already have modified the native comp; inspect and repair
   it in Raid-Helper before continuing. The manual native comp route
   works without relying on ID writes.
6. Once verified, use **Publish Confirm / Cancel**. Review the channel,
   count and replacement warning. The app rechecks the live comp and
   event, then POSTs the announcement using native options
   `mentions: signed` and `confirmation: updatingAndConfirming`.
   This may replace a prior synchronized announcement for the event.
   Check Discord for the actual message, pings and buttons. **Do not assume
   that `mentions: signed` limits notifications to rostered players** until
   the live mention-scope test below passes.
7. Use **Check / refresh** to view confirmed, cancelled, unconfirmed or
   unknown statuses for the roster. These are current comp responses,
   not permanent attendance records; no automatic roster changes occur.

The official documentation is at
https://raid-helper.xyz/documentation/api. Public GET comp data from the
previous Hyjal example confirmed one-based group/slot coordinates and
the template's Tank/Healer/Melee/Ranged names. The current beta uses
documented fixed HTTPS endpoints, prevents redirects, never sends
credentials with GETs, and never automatically retries a write. A timed-out
write may have succeeded; check the native comp/channel before retrying.
A matching comp is required for a post, and hypothetical/unknown players
cannot be published natively.

**Validation status:** Offline simulated API tests cover native mapping,
readback gating, stale/missing identities, concurrent comp edits,
verified POST payload and sanitized transport-error handling. Live authenticated write, actual pings, button
behavior, confirmation readback and multi-raid group limits still require
a disposable test event and the user's Premium server API key. Do not
assume experimental identity writing is supported. Manual Discord text
and image export remains fully independent of this integration.

**Outstanding mention-scope test:** Create a disposable event with both
rostered and unrostered signed players (including bench players), publish
only in the test channel, and compare the actual Discord mention IDs with
the verified composition. Confirm that rostered players are included and
unrostered signups are excluded; separately check the actual notifications
and Confirm/Cancel buttons. If `mentions: signed` targets the entire signup
list instead, do not use native publishing for production until the mention
option is corrected or a separate explicit roster-only ping is used.

## Team rosters

### 15. Team rosters (shared folder or GitHub)

Several officers can each build or tweak a roster for the same raid week, share
those versions, compare them and agree on a final one. Everything goes through one
ordinary folder that everyone can open (a synced Google Drive, OneDrive or Dropbox
folder, or a network share), or through one private GitHub repository (see
**Using a private GitHub repository** below). Both keep the same files.

**One-time setup, per computer.** On the Raid rosters tab choose **Team rosters…**,
then **Settings…**. Enter your name (it is shown next to every roster you save) and
pick the shared folder with Browse. Everyone must choose the same folder. The
settings are stored locally in `data/team_settings.json`; they are not shared and
no sign-in is needed. The folder must already exist; the application will not
create it, so a folder that has not synced yet is reported instead of silently
replaced by an empty one.

**Using a private GitHub repository.** Officers who do not share a synced folder
can keep the team files in a GitHub repository instead.

1. *Once, by whoever sets the team up:* create a **private** repository on GitHub
   (any name, for example `rosters`). Then create a **fine-grained personal access
   token** (GitHub, Settings, Developer settings): Repository access *Only select
   repositories* with that one repository, and the permission **Contents: Read and
   write**. Nothing else is needed. Choose an expiry date you can live with.
2. In **Team rosters…**, **Settings…**, choose *A private GitHub repository*, enter
   the repository as `owner/name` and paste the token, then click **Copy team code**
   and send the code to your officers privately. The code is the repository name
   and the token, so anyone holding it can read and write the team's files.
3. *Each officer, once:* **Settings…**, enter their name, choose the GitHub option,
   paste the code and click **Apply code**, then Save.

The token is stored in plain text in `data/team_settings.json` on each computer. The
files are written once and never replaced, exactly as with a folder, so the same
rules apply. If the token expires or is revoked the window says so; make a new one
and send a new team code. A branch can be named in Settings; by default the
repository's default branch is used. Each week uses one small file per roster, so
the Contents API limits (about 1,000 files per folder listing) are far away. This
transport has been tested only against a local imitation of the GitHub API, not
against GitHub itself.

**Sharing a roster.** After building a schedule (or editing it in the roster
editor), choose **Save proposal…** in the editor, or **Save current schedule…** in
the Team rosters window. Add an optional note (for example "extra healer on Sunday")
and save. Saving never changes the local schedule.

**Browsing proposals.** The Team rosters window lists the week's proposals, newest
first, with author, time, score and note. Selecting one shows its note, warnings,
whether signups have changed since it was saved and, when a final roster exists,
exactly which players sit in different raids than in the final roster.

**Loading someone else's roster.** Nothing needs to be entered on the Setup tab and
no schedule needs to be built. Open **Team rosters…**, pick the **Raid week** (the
list comes from the shared folder), select a proposal and click **Load as schedule**
(or double-click it). The application loads the signups that were saved with that
week's first shared roster (`week.json`), without contacting Raid-Helper and without
running the solver, and installs the roster as the current schedule exactly as if
Build raid schedule had just finished: the raid list, parties, buffs, players,
signup warnings, full report, comparison and Discord export all use it, the summary
cards and status line are filled in, and **Edit raid rosters…** starts from it. The
report is headed "TEAM ROSTER", raids are labelled "(team roster)"
("(team roster, edited)" once you apply changes to it), and the score is
recalculated here rather than trusted from the file. Your own saved offspecs,
priorities and settings still apply. If a schedule already exists you are asked
before it is replaced.

If you have already loaded or built the same week yourself, your own, current
signups are used instead of the saved ones, so the "signups changed" notice stays
meaningful. Save current schedule stays disabled until there is a schedule to save.
Reset raid week forgets the loaded signups.

**Refresh signups (Setup tab, next to Clear).** Reloads the signups from the event
links in the box, without running the solver, and lays the current schedule onto
them. It is enabled whenever there are event links and nothing is running. If nobody
who is seated changed their signup, the schedule is simply updated with the new
signup data. If the signups of seated players changed (withdrew, no longer signed
for that raid, or now in conflict), the application lists the seats that would open
and asks first; after confirmation the roster opens in the editor so the seats can be
filled and applied. Answering No leaves the schedule untouched. If the signups are
identical nothing changes, and events from a different raid week never touch the
schedule. A refreshed schedule is headed "SIGNUPS REFRESHED" in the report and its
raids are labelled "(signups refreshed)", and it keeps the team roster it came from.
With no schedule loaded, the refresh just loads the signups for Team rosters.

A roster cannot become the schedule while it has open seats, for example when a
player in it is no longer signed up or a required role is empty. In that case the
application explains why and opens the roster editor with the proposal loaded, so the
seats can be filled by hand and applied. Changes you make afterwards and save are
recorded as based on the roster you loaded.

Because the saved signups come from the first save of the week, they can be out of
date if people changed their signups afterwards. Loading never fixes this
automatically (see the signup refresh note in the to-do list); use Setup and Load
signups when that matters.

**Choosing the final roster.** **Mark as final** records the selected proposal as
final; **Clear final** withdraws it. The most recent record wins, and earlier
records are kept as history. Marking a roster final does not export anything to
Discord and does not change the attendance history; export remains a separate step.

**What the "week" is.** One folder per Tuesday lockout week, taken from the dates of
the loaded Raid-Helper events (a Sunday event belongs to the preceding Tuesday).
Team rosters need dated Raid-Helper events from a single raid week; otherwise the
window explains that and the save/import buttons stay disabled.

**PUGs in shared rosters.** PUGs exist only in one officer's list, and their internal IDs
only count positions in it. When a roster with PUGs is loaded, `raid_team.with_pugs()`
matches each one to a local PUG by name and class, or adds it for exactly the raids it is
seated in, and shows it in the PUG list on Setup so a rebuild includes it. PUGs are left
out of the saved signups and of the "signups changed" check.

**If newer signups could open another raid.** The roster still loads as it is, with a
notice naming that raid; rebuild to add it. Manual edits may still not create such a
situation (`RosterEditor.accept_unopened`).

**Team files and the window.** Everything that touches the shared folder or GitHub goes
through `raid_team_ui.run_in_background()`. The buttons are disabled meanwhile, and one
GitHub store is kept per settings so a refresh only downloads new rosters.

**What happens on loading when signups differ.** The loading computer's signups
decide who can be seated. A player who is not in the loaded signups, is no longer
signed up for that night or raid, or would now conflict with another seat is left
out, which leaves the seat open; the roster then opens in the editor (see above) with
a message listing each such player. A seat the original author approved as a manual
signup override stays approved. A roster that opens different raids than the schedule
you had simply replaces it. A proposal that needs a raid the loaded signups cannot
open is refused with an explanation.

**Archiving old weeks.** **Archive old raids**, next to the week picker, checks every
week saved in the team files and archives each one whose lockout is over (its last
day, the Monday after the raid Tuesday, is before today). It reports which weeks it
archived. The current and future weeks are never touched. Archived weeks disappear
from the picker; tick **Show archived** to list them again (marked "(archived)").
Select one and click **Restore week** to bring it back; a restored week is not
archived again by later sweeps. Nothing is deleted: proposals and final records stay
exactly as they were. Archiving is shared with the team, recorded as a small file per
change in the top-level `archive` folder
(`archive/<Tuesday>_<UTC time>_<archive|restore>_<name>.json`), and the newest record
for a week wins. The week of the schedule you currently have loaded stays in the
picker even when archived. Nothing is archived automatically; someone has to click
the button.

**Seeing what changed.** When you click **Load as schedule** while a schedule for the
same week is already loaded, a **Changes from your current schedule** window opens
first. It shows, in colour: players new to the roster (green), dropped (red), moved to other raids (blue), and party or role changes (amber), with the
score before and after. The **By raid and party** tab lists each raid and party with
`+` arrivals, `−` departures and `~` role changes and a note on where each player
came from or went; **By player** lists one row per changed player. **Changes only**
hides the seats that stayed the same. **Load as schedule** goes ahead; **Cancel**
changes nothing. The comparison is against what would actually be installed, so
players who could not be seated are already shown as gone. **Changes from last load…**
in the Team rosters window reopens the comparison for the last roster you loaded.

A seat left unrostered is shown as a purple `?` **Open seat** line in its party (marked
"newly open" when the earlier roster had that seat filled), and a chip counts the
open seats in the roster being compared to. Seats that were already open in both
rosters appear only when **Changes only** is off.

**Compare rosters…** in the Team rosters window opens a stand-alone window for looking
at the differences between any two rosters of the selected week: saved proposals
(the final is marked) and your current schedule. Pick the two in the **From** and
**To** lists, use **Swap** to reverse them, and nothing is loaded or changed. It
starts from the roster you selected compared with the final one (or your current
schedule if nothing is final).

**Folder contents.**

```
<shared folder>/weeks/<Tuesday date>/week.json                 (written by the first save)
<shared folder>/weeks/<Tuesday date>/proposals/<UTC time>_<name>[_<note>].json
<shared folder>/weeks/<Tuesday date>/final/<UTC time>_<name>.json
<shared folder>/archive/<Tuesday date>_<UTC time>_<archive|restore>_<name>.json
```

Files are written once under a unique name and are never edited or overwritten, so
two officers saving at the same time cannot damage each other's work and cloud-sync
conflict copies cannot occur. Names use UTC timestamps. Half-written, hidden or
damaged files are skipped and counted in the window's status line rather than
stopping the list. Each proposal stores the roster, score, warnings, a signup
fingerprint, manual overrides and the loaded events; `week.json` keeps a
signups snapshot for reference.

**Where pop-up windows open.** Every dialog and report window opens on the monitor
that holds the window it came from, centred over it and kept fully on that monitor,
so moving the application to a second monitor moves its pop-ups too. The monitor is
detected through Windows; on other systems the windows are centred over their owner
within the screen. The report windows (Player schedule, Signup warnings, Full report,
comparison) are created once and reused, so `show_window()` places them again each time
they are opened. Standard message boxes and file pickers name their owner window
and follow it. The roster editor's **Maximize window** button fills the usable area of
its monitor (everything except the taskbar) rather than using Windows' own maximized
state, which could draw over the taskbar and hide the bottom row of buttons.

## The Windows program

### 16. A single Windows program for officers (no Python needed)

`Raid_Builder.exe` is the whole application in one file, including the solver, its
libraries and the Python runtime, so officers install nothing. It cannot be built on
a Mac or Linux machine; it has to be built on Windows, by either of these:

**A. On any Windows computer (one person, once per version).** Install Python 3.11 to
3.14 from python.org (tick "Add python.exe to PATH"), then double-click
**`Build_Windows_EXE.bat`**. It creates a private build environment, downloads the
build tools, builds `dist\Raid_Builder.exe` (a few minutes), starts the finished
program in a self-test mode, and only reports success if the test passes. Send that
one file to the officers.

**B. With GitHub Actions (no Python on anyone's computer).** Put the contents of
this folder in a **private** GitHub repository (a separate one from the team rosters
repository; `.gitignore` keeps your `data` folder out). Open the repository's
**Actions** tab, choose **Build Windows EXE**, click **Run workflow**, and download
`Raid_Builder_windows` from the finished run. The same self-test runs on GitHub's
Windows machine and the run fails if it does not pass.

**Using it.** Put `Raid_Builder.exe` in its own folder (for example
`Documents\Raid Builder`; not Program Files). Double-click it. Everything the
application saves (`data` folder: profiles, attendance, team settings, saved
Warcraft Logs key) is created next to the file, so keep that folder when you update:
replace only the `.exe`. To change the shipped settings, put a `config` folder with
`config.json` next to the `.exe`; it overrides the built-in copy.

**Things to expect.**
- The file is large (roughly 100 to 250 MB) because it carries the optimizer, and the
  first start takes several seconds while it unpacks itself.
- Windows SmartScreen shows "Windows protected your PC" for an unsigned program:
  choose **More info**, then **Run anyway**. Some antivirus programs also flag
  single-file Python programs. Signing the file needs a paid certificate. If this is
  a problem, set `RB_ONEDIR=1` before building to get a folder with `Raid_Builder.exe`
  inside it instead of one file; it starts faster and is flagged less often.
- Saving the Warcraft Logs key on each computer works because the build includes the
  same opt-in marker as the private test package. Set `RB_SAVE_WCL_CREDENTIALS=0`
  before building to leave it out.
- `dev_raid_events.json` (your private test event list) is never included.
- How it was checked: the packaging recipe (`tools/raid_builder.spec`) was built and run
  as a Linux program, where a real schedule solved by the packaged program matched the
  one solved from source exactly and the self-test passed. The Windows build itself has
  not been run yet; the self-test step in both build routes exists to catch a
  Windows-only problem before the file is shared.
- Features that are not ready for officers are hidden when the program runs frozen
  (`raid_paths.FROZEN`), such as the guild-import button (`SHOW_GUILD_IMPORT`).

**How the packaged program differs in code.** `raid_paths.py` has a frozen mode: writable
data lives next to the `.exe` and read-only resources come from the bundle; a `config`
folder beside the `.exe` overrides the built-in config. The solver worker is re-launched
as `Raid_Builder.exe --worker <request file>`, and `--selftest` runs a small solve and
writes `selftest_result.txt`. Windowed builds have no stdout, so `ensure_stdio()` supplies
stand-ins.

## Maintenance reference

### Rollback switch: signup-independent Warcraft Logs imports

The profile-based import and pending-character workflow can be turned off
without removing the grouped character-review feature or altering the optimizer.

1. Close the application and back up the local `data/player_profiles.json` file
   (if present), especially before downgrading to an earlier executable.
2. In the application folder, edit `config/config.json`: set
   `warcraft_logs.profile_import_enabled` from `true` to `false`.
3. Reopen the application. The old behavior returns: without signup sources,
   only existing WCL links are shown and an empty target list blocks report
   import. The current-week view uses only signup targets. The pending-character
   button and pending import panel are hidden. The automatic historical
   profile scope is disabled.
4. To restore the new workflow, set the flag back to `true` and restart.

**Implementation notes:** `raid_wcl.py` adds `profile_targets` (historical
review candidates) and `validate_report_characters` (verified report metadata).
`player_profiles.py` adds the optional top-level `wcl_pending` map to the
version-1 profile file and extends `link_wcl_batch` with optional
`report_characters`; both pending metadata and reviewed links use the same
atomic file save. Old profile files load with an empty pending list; the config
flag hides the feature but preserves pending data and all confirmed links.
No existing parse records are converted, and `raid_parse.restrict_records`
still accepts only real current signups and exact signed specs. The WCL UI
switches behavior based on the flag; the pre-existing signup snapshot loading
in `raid_gui.open_wcl` was not changed. No new dependency or external endpoint
is required. Reset raid week still preserves durable player data.

A true downgrade to an older application that predates this feature may drop
the new optional `wcl_pending` field when it next saves profiles; use the
config flag instead whenever possible. If reverting to older source, preserve
a full backup first. Approved links use the existing target schema and remain
compatible. Reverting the workflow does not undo previously approved links.

### Change log and rationale

Newest first. Earlier work is described in the sections above; the table keeps the reason
behind each decision.

| When | Change | Why |
| --- | --- | --- |
| Dec 25 | Parties group tanks with melee and healers with ranged (replaces the preference for mixed parties). Devotion Aura only counts for tanks. | Requested. |
| Dec 25 | A seat on a tentative signup does not earn the first-raid bonus, so tentative players are the last fillers. | Requested. |
| Dec 25 | Onyxia (not splits) can run with 35 players; its empty seats are shown everywhere. Its DPS minimum drops from 30 to 25 to allow that. | Requested. |
| Dec 25 | Parse Night counts players without a parse as a 30 instead of a neutral 50. | Requested. |
| Dec 25 | Relationship preferences cannot cost a raid an important buff unless another raid gains one. | Requested. |
| Dec 25 | The both-raids bonus only goes to players who missed getting both last time, by the bench rotation history. | Requested. |
| Dec 25 | An absence on any raid counts as signing up for the "Did not sign up" list. | Requested. |
| Dec 25 | Swaps in the score change list say why the score changed. | Requested. |
| Dec 25 | The roster editor keeps a list of moves and their score changes. | Requested. |
| Dec 25 | All-raids image lists who was not rostered and who has a parse but did not sign up. Placing someone from an unfinished raid removes them from it. | Requested. |
| Dec 25 | Raid size is a hard limit in the editor again; unfinished raids no longer cause lockout conflicts. | Requested. |
| Dec 25 | The roster editor no longer refuses changes that break a rostering rule, including Apply; it warns and asks. A clashing player can keep both seats. | Requested. |
| Dec 25 | Whoever posted a signup, or is named in it as a leader, is marked as a raid lead automatically. | Requested. |
| Dec 25 | **Raid lead** flag on player profiles; at least one per raid is a high scoring priority, with a warning when an edit removes the last one. | Requested. |
| Dec 25 | Summary cards: **Players signed up** and **Players rostered in 1 / 2 / 3 raids** replace Players placed and Both raids. Counted in `raid_reporting.py`: unique signed-up people without PUGs; seats per player over all scheduled raids, Onyxia and PUGs included. | Requested. |
| Dec 25 | **Find this week's raids** (Setup): lists the server's Raid-Helper events for a raid week and fills in the signup sources. Shown, switched off. | Saves collecting links by hand; waits for a test with a real key. |
| Dec 25 | Raid-Helper publishing shows channel names instead of numeric IDs when known. | Requested. |
| Dec 25 | Discord export: **All raids · image only**, one image of every roster without pings. | Requested. |
| Dec 25 | Roster editor: nights without a scheduled raid are hidden, with a checkbox to show them. | Requested. |
| Dec 25 | **Use bench rotation** is off by default. | Requested. |
| Dec 24 | **1 additional raid** split into Barrow and Hyjal buttons. | Officers choose which raid to add. |
| Dec 24 | Roster editor: **Hide bench** checkbox. | Requested: see more raids at once. |
| Dec 24 | Report windows open on the application's current monitor. | They kept the position they got at startup, on the main monitor. |
| Dec 24 | **Any day, one or two nights:** every raid can be on any weekday, up to 14 events; a raid takes two nights only when its title says so. | Raids are now one night by default and no longer tied to Tuesday and Sunday. |
| Dec 24 | **Onyxia:** 40-player raid, optional splits, no lockout against other raids unless they start together, own parses, own attendance and rotation. Any day of the raid week. | Officers run Onyxia alongside the normal raids and want its attendance kept apart. |
| Dec 24 | Code review fixes: PUGs travel with a shared roster (matched by name and class); a failed or cancelled signup load no longer continues with older signups; the main window keeps updating after an unexpected error; a team roster loads even when newer signups could open another raid; a mistyped GitHub branch is reported; **Players in only one raid** goes by Discord ID; edited team rosters are labelled as edited. | Each was reproduced before it was fixed and has a regression test. |
| Dec 24 | Team files are read and written off the window's thread, and rosters already read are not downloaded again. Unexpected errors go to `data/error_log.txt`. | A slow connection froze the window; the windowed program had nowhere to report errors. |
| Dec 24 | Removed command-line mode (`raid_builder.py` is a module only), CSV signups and the leftovers of partly filled raids. | Unused, or unreachable, code. CSV and demo sections in an old profile file are still carried through saves untouched. |
| Dec 24 | **A raid is ready only when every seat is filled (100%), replacing the 90% rule** (9 of 10, 18 of 20). `raid_viability.ready()` and `raid_viability._demand_vectors()` drive the solver, role-viability checks, recruitment planning, the editor's Apply check and the reports. | Officers want full raids only; a short raid is an incomplete draft, and the recruitment calculator now adds PUGs until the new raid is full. |
| Dec 24 | Attendance viewer: no party grouping, alphabetical, no bench/assigned-elsewhere rows, **Unrostered players** and **Players in only one raid** entries; tentative-only signups do not count as unrostered. | Officers wanted to see who is not getting raids. |
| Dec 24 | Guild import (level 60) in the WCL window, source version only. | Seed profiles from the guild's character list. Hidden in the `.exe` until tried against live WCL. |
| Dec 23 | Discord publishing: Check / refresh and Sync mothballed; **All raids** menu entry; publishing stub. | Publishing assumes the current roster is the one wanted. |
| Dec 23 | Removed the Compare rosters button from the Raid rosters tab (the Team rosters window has its own). | Avoid two things with one name. |
| Dec 23 | Roster editor Maximize fills the monitor's work area. | The bottom button row was hidden behind the Windows taskbar. |
| Dec 22–23 | Team rosters: shared folder or private GitHub, archiving old weeks, changes window, Compare rosters, open seats, Refresh signups; single-file Windows program. | Officers share and agree on rosters without anyone needing Python. |
| Dec 22 | Attendance history (export-based), bench rotation, low roster priority flag, Parse Night, WCL player summary with combined Med/Best columns, folder reorganisation, dark theme, encrypted local credentials. | See the sections above. |
| Dec 22 | Mothballed guild rank (no field, column, search or scoring; stored value preserved). | Not wanted; kept compatible. |
| Dec 22 | Roster editor: board zoom, compact bench panels, manual signup overrides with explicit warnings. | Easier review of large rosters; deliberate overrides without changing signups. |
| Dec 22 | Discord message holds verified pings only. | The graphic already carries names and roles. |
| Dec 19–21 | Weekly lockouts, dynamic raid counts, offspec flexibility, buff scoring, solver stopping rules, PUGs and the 1 additional raid calculator, drag-and-drop editor, profiles and relationships, Discord export. | Core scheduling and tooling. |

**Code-quality conventions.** `raid_signup_profiles.py` is the single source for signed/
absent marks, role aliases and default signup weights; extra-player class/spec choices
derive from the profile validation table; the GUI reuses the shared scrolling-table helper;
recoverable model errors raise ordinary exceptions rather than exiting the process; the
manual Apply confirmation threshold (40 points) is independent of the relationship
allowance (40) and the solver's meaningful-improvement threshold (40). Future cleanup
candidates: split the large optimizer, main GUI controller, WCL client and the monolithic
test file.


## To-do and future work

Completed work is listed separately from proposed features. Priorities are suggestions
for discussion.

### Open now

- [ ] **Try "Find this week's raids" with a real server key.** The button on Setup is shown
  but disabled. Set `raid_helper.find_raids_enabled` to `true` in `config/config.json` to
  use it. Check the server list request (`GET /api/v4/servers/<id>/events`, `Page` header),
  which was written from other projects' descriptions because Raid-Helper's own
  documentation could not be opened, then switch it on by default and add it to `README.md`.
- [ ] **Application close with popups open.** Review modal grabs and the main-window X
  handler; allow graceful exit while protecting unsaved edits.
- [ ] **Build and test the Windows `.exe`** (`Build_Windows_EXE.bat` or the GitHub
  workflow), including layout at normal and high DPI and multi-monitor pop-up placement.
- [ ] **Try the guild import against live WCL**, check whether a character `level` exists,
  then enable the button in the `.exe` (`SHOW_GUILD_IMPORT` in `raid_wcl_ui.py`).
- [ ] **Try the GitHub team transport against a real repository.**
- [ ] **Switch Raid-Helper publishing back on** (see section 14), publishing the current
  roster directly instead of requiring a live-composition match.

### Completed recent priorities

- [x] Interactive drag-and-drop roster editing, undo and live score delta.
- [x] Persistent player profiles, observed aliases/specs and explicitly
  confirmed offspec overrides.
- [x] **Player avoidance preferences.** Stable pair identities, bounded
  soft avoidance, and report outcomes.
- [x] **Preferred raid companions.** Pairwise friend preferences with the
  same bounded optimization and reports. Group-level rules and adjustable
  preference strengths remain possible future extensions.
- [x] **Unified additional raid recruitment.** Check both raid sizes, choose
  the most economical viable plan, and auto-add the necessary players. The
  old read-only diagnosis button has been removed.
- [x] **Discord roster export.** Paste-ready verified pings only, and
  separate class-colored PNG roster cards.

- [x] **Raid-Helper draft scaffold.** Local combined event preview and draft
  JSON with source-event metadata; Discord text/PNG export remains unchanged.

- [x] **Signup-status preference weights.** Available, Bench, Late and
  Tentative are independently weighted in the optimizer and editor.
- [x] **Roster editor refinements.** Raid-specific bench categories,
  role/spec icons, confirmed lockout overrides and a 40-point Apply threshold.
- [x] **Parse Night part A:** manual WCL link and refresh, per-profile parse
  cache and display (simulated API tests; report import and refresh worked
  in user testing; named lookup remains unresolved).
- [x] **Low-priority roster flag.** All per-player attendance bonuses waived;
  signup-status and composition scoring unchanged. Persistent private profile checkbox with optimizer,
  scheduler and editor support.
- [x] **Small-window layout improvements.** Scrollable forms, separate
  party-buff view and bottom action bars that wrap instead of clipping.

### Implemented optimization and next validation

- [x] **Parse Night — roster optimization (Part B).** Target one raid,
  preserve normal scheduling safeguards, show average/coverage, and
  synchronize the editor scoring; verified with saved synthetic parses.
- [ ] **Live WCL validation (Part A follow-up).** Resolve the outstanding
  single-character named-URL lookup problem; compare known characters'
  median/best values against the Forever UI and verify API discovery paths.
  Report importing and refresh already worked in user testing.

### Publishing validation

- [x] **Guarded native Raid-Helper publication and confirmation refresh.** API client and UI implemented; simulated tests passed.
- [ ] **Live Raid-Helper validation.** Use a disposable event and Premium server key to verify identity writes, combined group limits, native mentions and Confirm/Cancel. Manually arranged comp publication is available if identity writes are rejected.
- [ ] **Native mention scope:** On the disposable event, deliberately include signed players who are not rostered. Compare the announcement’s actual mentions to the roster; confirm that `mentions: signed` does not notify unrostered players. Verify the buttons and actual notifications separately. This is a production-publishing prerequisite.

### Team rosters follow-ups

- [ ] **Shared inputs are not shared.** Team rosters share rosters only.
  Attendance history (bench rotation credit), player profiles (offspecs, low
  priority, notes) and the configuration weights are still stored on each computer,
  so two officers can build different schedules from the same signups. Decide
  whether any of these should live in the shared folder (or be exported and
  imported on request). Not a must-fix.
- [ ] **Discord export records attendance for any roster.** Opening the Discord
  export saves that roster as the week's attendance, even when it is not the roster
  marked final. Consider tying the export to the final roster, or asking first when
  it differs. Not a must-fix.
- [ ] **Auto-updating Team rosters window.** The Team rosters window checks for new
  proposals and final records every 15 to 30 seconds and shows a notice when someone
  else saves one, so officers do not have to click Refresh. Everyone still edits their
  own copy; this is not live co-editing (see Long-term).
- [ ] **Signups are not refreshed automatically.** Signups are read once, when the
  schedule is built or a team roster is loaded. Changes after that are handled
  manually with **Refresh signups** on the Setup tab (see Team rosters). A proposal
  shows "Signups have changed since this was saved", but nothing refreshes, merges
  or reminds anyone on its own, and the signups stored in a week's `week.json` are
  those of the first save.
- [x] **GitHub transport.** Done: the same write-once file layout stored in a
  private GitHub repository through the Contents API, with one shared fine-grained
  token distributed as a team code. Still to do: try it against a real repository.

### Long-term

- [ ] **Live shared roster in the desktop app.** One working roster per raid week that
  several officers edit at once: each move is saved as a small write-once change in
  the team files, and every officer's app checks for changes every few seconds and
  applies them, so cards move on screen when a teammate moves them. Needs a rule for
  two officers moving the same player at once (probably last move wins, with a
  notice). Limits of the GitHub transport: updates arrive within seconds rather than
  instantly, one shared token has an hourly request limit that frequent checking
  could reach with more than a few officers online, and many tiny files accumulate.
- [ ] **Web version.** Officers open a link and sign in, and see each other's changes
  instantly, like the shared Google Sheet they use now. The scheduling, scoring,
  signup and team-roster logic would carry over to a server; every screen
  (including the drag-and-drop roster editor) would be rebuilt for the browser. It
  also needs hosting that someone pays for and maintains, officer logins, and a
  database for rosters, attendance and profiles (which would also settle the
  per-machine shared-inputs follow-up above). A single Windows `.exe` of the current
  app is a much smaller step if installing is the real problem.

### Backlog (deferred)

- [x] **Export-based raid history.** Treat opening Discord Export as the
  attendance source of truth. Persist one authoritative, replaceable full
  signup/roster snapshot per Tuesday lockout week in a separate local file;
  do not accumulate repeated exports. Exclude hypothetical and unresolved
  identities and preserve previous weeks and original signup statuses.
- [x] **Attendance history viewer.** Read-only GUI under Player Management,
  grouped by Tuesday lockout week, date and actual exported raid instance,
  excluding cancelled, incomplete and empty rosters entirely. Separate
  Barrow Deeps runs show their own roster and share an event bench count.
  Players assigned to another raid on the same night or locked out by another
  run are listed separately instead of counted as benched. Newly exported
  roster details include verified player names, roles, specs and parties;
  older snapshots show a flat roster. Untracked seats show aggregate counts
  only. Refresh reloads local history, with no WCL requests or changes to
  attendance records.
- [ ] **Possible: "Did not sign up" in attendance history.** Save the Discord export's list of
  players with a parse on file and no signup (`left_out()` in `app/raid_discord.py`) in the
  week's attendance snapshot, and show it as an entry in the Raid Nights menu, so officers can
  see who keeps skipping. Today the list is only worked out in the export and not saved.
- [ ] **WCL attendance verification (pinned/deferred).** Add a manual Verify
  attendance with WCL action to the attendance history viewer. Retrieve
  selected-week guild raid reports, match confirmed WCL character links to
  Discord identities, and flag confirmed participants, possible no-shows,
  substitutes and unexpected participants for review. Missing/incomplete logs,
  unlinked alts, duplicate reports and mid-raid swaps are not evidence of
  absence. Keep Discord Export authoritative unless a leader explicitly
  approves an audited correction; preserve the original signup history and
  use approved corrections for future rotation scoring. No implementation yet.
- [x] **Warcraft Logs guild import (level 60).** Done in part: **Import guild characters
  (level 60)…** in the Warcraft Logs window reads a guild's character list through the
  API from a guild page URL (`forever.warcraftlogs.com/guild/id/12345`, or its
  region/server/name form) or the numeric guild ID, keeps level 60 characters only,
  and opens the same review screen as the raid-log import: suggested matches to
  existing profiles, nothing saved until you confirm, unmatched characters kept for
  later review, no new profiles created, no alt ownership inferred, existing links never
  overwritten. Retrieve parses afterwards with **Refresh all linked**. Not done: choosing
  a date range or reading guild report participants (the roster read is the only
  source), and it has not been tried against the live WCL API (see section 11).
- [x] **Fair bench rotation across lockout weeks.** Independently weight missed
  Barrow Deeps, Hyjal Summit, and combined eligible weeks using verified
  identities and earlier exported snapshots. Cap streaks at three, exclude
  unavailable and cancelled opportunities, and reset individual streaks on
  rostered attendance. The combined streak increases when zero or one raid
  is received and resets only after both are received. Waive all rotation
  bonuses for low-priority players.
  Settings, solver, manual editor and readable report use the same credits.
- [ ] **Roster locks for re-optimization.** Manual moves and swaps are now
  implemented; next allow a leader to pin a
  player to a specific night, raid, role or party, then re-optimize the
  remaining seats. Detect conflicting locks, invalid offspecs and duplicate
  lockouts before solving; do not silently violate roster requirements.
- [x] **Roster comparison and explanations.** Save a baseline run and compare
  different weights, preferences, PUGs or manual changes. Display changes
  in filled seats, roles, placed players, both-raid coverage, buff points,
  player/party assignments and unmet relationship preferences. Explain known
  availability, lockout, role and capacity constraints; avoid claiming
  unproven solver selection reasons.
- [ ] **More flexible recruitment planning.** Allow leaders to compare
  minimum-recruitment plans for different required
  nights, and alternate suitable classes/specs. Show which existing rosters
  would need to change and how much raid quality would be affected.
- [ ] **Late changes and backup plans.** Mark a player unavailable after a
  schedule is built, identify qualified benched replacements and re-optimize
  while minimizing disruption to already announced rosters. Add optional
  contingency lists of players who explicitly signed up as backups.
- [ ] **Saved weekly projects and export presets.** Save/reopen signup
  snapshots, optimizer settings, extras and the last result, with the
  Tuesday reset date attached to each project. Discord-ready per-raid text
  and PNG exports are now implemented; future work may add saved presets.
- [x] **Consolidate the Warcraft Logs parse table to one row per player.**
  The default summary groups stable Discord IDs, exposes a sortable combined
  Med/Best column for every raid in the WCL zone registry, and marks
  multiple character/spec records rather than selecting a higher parse.
  The original record-level detail view remains available with exact
  selection, last-update times, failure status and link management.
  The storage schema and optimizer's exact signup matching are unchanged.
  **Future raid support:** new supported WCL registry entries automatically
  get one combined Med/Best column; investigate validated zone discovery or configuration
  for registering new raids without changing scheduler rules implicitly.
  No automatic discovery of live new raids is implemented yet.
- [x] **Make historical player profiles the default WCL table scope.**
  Removed the checkbox. The WCL table now combines current signups with
  saved profile candidates automatically, deduplicating exact record keys.
  Historical profiles do not establish weekly eligibility. Refresh all
  linked in the summary includes linked historical records; focused details
  remain local to their selected players. The legacy config rollback still
  works. The separate "Multiple" indicator review remains deferred.
- [ ] **Revisit the WCL summary's "Multiple" parse indicator.** Walk through
  actual player examples with multiple character/spec/role records for the
  same raid. Decide which exact parse should be displayed in the summary,
  whether the current signup should take precedence, and how to make
  alternate or historical records obvious without misrepresenting scores.
  Leave the current conservative display and optimizer matching unchanged
  until the desired behavior is agreed.
- [x] **Organize application files into logical folders.** Application modules,
  configuration, persistent data, private development settings, regression
  fixtures and build tools have separate folders. Launchers, worker paths,
  and the build recipe use the organized layout. Old player profiles and private
  credentials migrate without overwriting newer data; custom settings are
  compared/merged manually if both paths exist.
- [ ] **Automated correctness and release checks.** Expand regression cases
  for mixed weeks, cancellations, class/spec changes, duplicate signups,
  preference conflicts and solver timeouts. Run the Windows `.exe` build on Windows
  and test it on a machine without Python, with visual checks at smaller window
  sizes and different DPI settings.

### Mothballed ideas (not planned)

- **Guild rank as a roster tiebreaker (mothballed; not active backlog).** Keep a configurable rank order
  and assign each player a rank, with a neutral default for unknown ranks.
  When two otherwise equivalent eligible candidates compete for a slot, prefer
  the higher-ranked player. Apply rank only after the existing raid quality,
  attendance and both-raid goals are satisfied, preferably as a separate
  lexicographic objective with no decrease in the previous score. Rank must
  not override required roles, availability, lockouts or materially better
  raid compositions. Confirm the rank order and how to resolve a remaining
  tie before implementation.

## File inventory

| File | Purpose |
| --- | --- |
| app/raid_log.py | Local error log (`data/error_log.txt`, rolled over at 500 KB) and the hooks for unhandled errors. |
| app/raid_paths.py | Shared portable locations, frozen-mode paths and non-overwriting legacy data migration. |
| app/raid_builder.py | Shared CP-SAT scheduler, signup profiles, rules, scoring and text report. |
| app/raid_helper.py | Raid-Helper API / saved JSON import and Tuesday reset validation. |
| app/raid_gui.py | Tkinter interface, subprocess lifecycle, `--worker` / `--selftest` entry points. |
| app/raid_gui_worker.py | Background schedule and recruitment execution, JSON result serialization, self-test. |
| app/raid_gui_layout.py | Screen-fitting window sizes, monitor-aware placement, work-area fill, scrollable forms and wrapping action bars. |
| app/raid_solver_settings.py | Shared platform-aware CPU worker selection. |
| app/raid_helper_find.py | Finds a week's events through Raid-Helper's server list; key and server ID in plain text in `data/raid_helper_settings.json`. |
| app/raid_helper_find_ui.py | Window for it: week, key, checklist of events. |
| app/raid_choice_ui.py | Window asking which raid an unclear event is for. |
| app/raid_leads.py | Finds who posted a signup and who its text names as a leader. |
| app/raid_types.py | How raid types relate: Onyxia's rules and splits, conflicts, repeats, core versus separate raids. |
| app/raid_viability.py | Exact role-aware activation, minimum signed-role changes and incomplete-roster drafts. |
| app/raid_signup_profiles.py | Hunter spec normalization, role aliases and signup defaults. |
| app/raid_recruitment.py | Minimum-PUG optimization across both raid sizes. |
| app/raid_editor.py | Manual draft validation and fixed-roster score evaluation. |
| app/raid_visual_editor_ui.py | Primary class-colored drag-and-drop raid board. |
| app/raid_editor_ui.py | Hidden classic tree editor, shared draft controls and backup. |
| app/player_profiles.py | Versioned local JSON profile storage, confirmed specs and WCL parse cache. |
| app/player_profiles_ui.py | Profile browser and editor. |
| app/player_relationships_ui.py | Friend and avoidance pair editor. |
| app/raid_wcl.py | Public WCL OAuth/query client, signup matching, guild roster read, response and cache validation. |
| app/raid_wcl_ui.py | Character linking, raid-log and guild import, on-demand parse refresh. |
| app/raid_parse.py | Saved parse matching, Parse Night scoring and roster summaries. |
| app/raid_discord.py | Discord-safe text generation and PNG roster rendering. |
| app/raid_discord_ui.py | Discord text and image preview, clipboard copy, image exports. |
| app/raid_image_clipboard.py | Native full-resolution image clipboard encoding and copy. |
| app/raid_attendance.py | Replaceable export-based weekly attendance snapshots and bench rotation credits. |
| app/raid_attendance_view.py | Read-only attendance projections (raids, unrostered, single-raid players). |
| app/raid_attendance_ui.py | Attendance history browser. |
| app/raid_helper_draft.py, raid_helper_draft_ui.py, raid_helper_publish.py | Announcement drafts, preview window and the (switched-off) native publishing client. |
| app/raid_team.py | Team rosters: folder and GitHub stores, proposals, final records, archive, diff engine. |
| app/raid_team_ui.py | Team rosters window, settings and Save proposal dialogs. |
| app/raid_team_diff_ui.py | The changes window shown before loading a roster, and the Compare rosters window. |
| config/config.json, config/buffs.json | Raid sizes, role requirements, weights, solver and event defaults; buff rules. |
| tools/requirements.txt, requirements-build.txt, ruff.toml, raid_builder.spec | Dependencies, lint config and the PyInstaller recipe. |
| Build_Windows_EXE.bat, .github/workflows/build-windows-exe.yml | Build the single-file Windows program (section 16). |
| Launch_Raid_Builder.bat | Windows launcher for running from source. |
| dev/ | Private testing fixtures (never shipped). |
| tests/test_raid_builder.py | Offline regression suite. |
| README.md / README_DEV.md | User guide / this developer guide. |

## Verification

```sh
xvfb-run -a python -m unittest -v tests.test_raid_builder     # 359 tests
python -m ruff check --config tools/ruff.toml app tests
python -m ruff format --check --config tools/ruff.toml app tests
```

The suite covers: the private test-fixture prefill and blank start; weekly reset (including
keeping saved profile data); signup scope and explicit absence; cross-role flexibility and
hardcoded offspecs; Tuesday reset; role-viability and recruitment; a full demo week (six
full raids, 80 seats, 40 players in both raid types) and a seventh raid with ten added
PUGs; manual roster edits, undo, invalid moves, score evaluation and export consistency;
profile persistence, identity isolation, confirmed offspecs and safe save conflicts;
relationships; Discord message length, verified IDs and PNG creation; WCL client and
review flows with simulated API responses; Parse Night; attendance snapshots, viewer
and bench rotation; Raid-Helper publishing against simulated APIs; Team rosters, the
GitHub store against a local fake of the API, archiving and the diff engine; packaged-build
support; window placement and layout geometry (screen-size calculations and real Tk checks
at Tk scaling 1.5 and 2.0). To measure coverage, run
`python -m coverage run --source=app -m unittest tests.test_raid_builder` under the display.

**Not covered:** Windows-native DPI and taskbar behaviour, live Warcraft Logs, live
Raid-Helper writes, the real GitHub API, and the Windows build.
