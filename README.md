# WoW Forever Raid Builder — consolidated December 22, 2026 release

**Current release override:** Sync comp and Publish Confirm / Cancel are temporarily mothballed. Both buttons show “Not implemented yet” and perform no writes. Check / refresh remains read-only. Historical publishing instructions below describe the retained inactive implementation.

A Python desktop tool for building Barrow Deeps (10-player)
and Hyjal Summit (20-player) raid compositions from Raid-Helper
signups. This release consolidates the scheduling, scoring, solver,
recruitment and GUI changes made during the December 19–22 work sessions.
Normal signup import, optimization and local exports are read-only with
respect to Raid-Helper and Discord. The optional, guarded Raid-Helper
publishing beta can modify native compositions and publish announcements
only through explicit confirmed actions; it is not part of a schedule build.

**Package choices:** the complete source/testing package runs with your
installed Python and preloads private test events. The separate Windows
portable build kit produces a blank-start deployment with a bundled runtime
when run on Windows; it is not itself a ready-to-run compiled application.
The finished deployment ships a separate end-user guide (Application_README.md)
without development history, regression-test instructions, or the backlog.
This source/testing README retains the full development record.

**Current validation:** offline regression and lint checks passed in the
latest code-quality cleanup (see Verification and the change log below).
Report importing and parse refresh have worked in the user's WCL testing;
individual named-character lookup remains a known live-validation issue.
Native Raid-Helper writes and the Windows deployment build still need
live testing.

## Getting started

### Windows — regular installation

1. Install standard 64-bit Python 3.11, 3.12, 3.13 or 3.14 with Tcl/Tk.
2. Extract the ZIP into a folder. Keep all files together.
3. Double-click **Launch_Raid_Builder.bat**. On first launch it creates
   a local virtual environment and installs dependencies (internet required).
   Subsequent launches reuse the environment and check the OR-Tools version.
4. Enter Raid-Helper event URLs, IDs or saved JSON paths (one per line).
   The private testing ZIP preloads the four test events;
   deployment builds always start blank.
5. Click **Build raid schedule**. Review rosters, player schedules, buff
   coverage and role shortages in the Raid rosters tab.
6. Use **Edit raid rosters…** to adjust groups, **Discord export…** to copy
   a roster graphic and ping text, or **Player schedule…**, **Signup warnings…**
   and **Full report…** to review a readable summary or save the full text report.
   Use **Compare rosters…** to explain missed raid assignments and compare a saved baseline with the current roster. For a fresh week, click
   **Reset raid week**; persistent profiles and session settings are kept.

### Folder layout and updating an existing installation

Extract the whole new ZIP into a fresh writable folder. The root now contains
the launcher, README and these subfolders:

- `app/` — Python application and optimizer modules.
- `config/` — `config.json` and `buffs.json`.
- `data/` — persistent player profiles, WCL parse history, export-based
  attendance history and (private testing only) saved WCL credentials. Created as needed.
- `dev/` — private event prefill and credential-saving marker (testing only).
- `tests/` — offline regression tests and internal fixtures (source only).
- `tools/` — dependency and development/build tools (source only).
- `runtime/` — bundled Python in the finished Windows deployment only.
  The source launcher creates a local `.venv/` if needed.

To upgrade, close the old application and back up its folder. Copy its
`player_profiles.json` (or the existing `data/player_profiles.json`) into the
new `data/` folder. Copy `data/attendance_history.json` as well if it exists.
For private testing, also copy saved
`wcl_credentials.json` into `data/`. Do not copy credentials or the private
`dev/` folder to production. Never overwrite a newer profile/credential file
with an older one. Do not share populated attendance or profile files.

If you extract over an old flat installation instead, the application copies
legacy root-level player profiles to `data/` automatically when the new file
is absent. Private WCL credential loading does the same only when the new
testing marker is present. Original files are retained as backups; after
verifying the new data, archive the old copies outside the application.
If both locations already contain data, the organized copy wins; no merging
or overwriting occurs. For a deliberate downgrade, back up the new data and
copy the newer file back to the old version's expected location.

Compare any locally customized settings/buffs with the new files in
`config/` and merge your changes before launching. The new config takes
precedence; an old root config is read only if the corresponding organized
file is missing. This avoids silently replacing new defaults or losing the
old settings file. Do not reuse old launchers that point to flat Python files.

The testing ZIP requires Python with Tkinter and dependencies from
`tools/requirements.txt`. The separate Windows build kit bundles those
dependencies and the runtime for deployment; it must be run on Windows.

### Manual launch / Linux / macOS

Use a Python installation with Tkinter. On Linux the system Tk package
and a graphical session may be necessary.

```sh
python -m pip install -r tools/requirements.txt
python app/raid_gui.py
```

The generated roster is a plan, not a booking.

### Try offline

Use saved Raid-Helper event JSON files you already have. For troubleshooting or
offline testing, paste the saved file paths into the event entry box, one
per line. The Setup file-picker button has been removed; ordinary users
only need to enter Raid-Helper event links or IDs. Scheduling from saved
events requires no network connection once dependencies are installed.

## Starting a new raid week

Use **Reset raid week** beside the Build and Cancel controls. After confirmation,
this clears event IDs/JSON paths, hypothetical PUGs,
all schedule results (including manual edits and incomplete drafts), recruitment
analysis, warning counts, report text, player filters, metrics and progress.
It also clears the Warcraft Logs weekly signup snapshot, without deleting
saved character links or parse scores.
It returns to Setup with blank signup sources and disables actions that require
a successful build. Reset is unavailable while a background worker (schedule build, recruitment
calculation or initial WCL signup load) is running; finish or cancel that
operation first.

Reset retains the local player profile file (identities, aliases, known and
confirmed offspecs, notes, ranks, friend/avoid preferences), current optimizer
settings and scoring weights, raid/buff definitions and signup interpretation
settings. Files previously exported to disk are not deleted. Weekly signup
availability is never restored from profiles.

**Private testing vs deployment:** The private testing ZIP includes
`dev/dev_raid_events.json`, containing the four December 22–28 Raid-Helper event
IDs. The GUI preloads those on launch for testing only. Reset raid week
clears the input fields for the rest of the session; restarting the private
test copy restores the fixture. To test a new week, edit or remove that file.
The Windows deployment build kit excludes the fixture, and the deployment
builder copies only allowlisted files and removes any event IDs from the
deployed config. The GUI ignores legacy config event IDs. Deployment
launches are blank.
The private testing ZIP also includes `dev/dev_wcl_credentials.enabled` to
enable local credential saving independently of the event fixture. Both
testing markers and local credential files are excluded from deployment.

## Current scheduling rules and feature guide

### 1. Weekly lockouts and precise signup availability

| Change | Reason |
| --- | --- |
| A player can attend at most one raid on each night. | Prevents overlapping assignments. |
| A player may complete each raid type only once per lockout week, across all nights and all roster numbers. | Prevents a player from repeating Barrow Deeps or Hyjal Summit even when different groups run. |
| Tuesday is the start of the week, and Monday is the last day. | Matches WoW's weekly reset instead of a calendar-week convention. |
| The Unix startTime timestamp takes precedence over the date string and is converted to the configured event timezone (default America/New_York). If the timestamp is missing, the valid date string is used. | Prevents UTC date rollover from putting an event on the wrong night. |
| Reject events that span different Tuesday–Monday lockout weeks. Map events by their configured weekday, not by input order. | Avoids accidentally mixing different resets or swapping Tuesday and Sunday. |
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
Tentative signups remain included by default and can be excluded. Unknown Raid-Helper spec names or ambiguous event
titles can be corrected via the overrides in `config/config.json`.

### 2. Dynamic raid counts and cancellation

The supplied configuration schedules Tuesday and Sunday (Tuesday–Monday
weekly reset), with five-player parties and these roster constraints:

| Raid | Seats | Minimum occupied seats | Tanks | Healers | Minimum DPS |
| --- | ---: | ---: | ---: | ---: | ---: |
| Barrow Deeps | 10 | 9 | 2 | 2–3 | 5 |
| Hyjal Summit | 20 | 18 | 2–3 | 4–6 | 10 |

All role limits and the occupancy minimum apply together, not instead of
one another. There is no separate DPS maximum beyond capacity and required
support roles. The repeat-raid policy specifically applies to 10-player
raids; changing arbitrary raid sizes is not a supported GUI feature.

- 10-player Barrow Deeps groups have no arbitrary weekly cap. Candidate
  groups are generated from the signup pool for each night, and any
  additional roster may open only when earlier rosters of that type on
  that night are full. All Barrow Deeps groups share the same weekly lockout.
  This allows extra groups without spreading players across half-filled ones.
- Hyjal Summit remains one 20-player candidate group per configured night.
- A raid is ready to run only when all of its seats are filled **and** all configured tank,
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
  The players-needed number covers both missing roles and the 90% minimum
  attendance threshold (not the sum of both). Draft players are not reserved;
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
  when the numbers differ by more than one. A lighter penalty applies
  inside each five-player party. Unknown DPS styles are not invented.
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
during the week, equivalent to a weight-2 buff (base 40 × 2). This is a
preference, not a mandatory requirement for people who cannot attend both.
It is separate from the existing reward for getting each player at least
one raid and does not award points for repeating the same raid type.

### 7. Solver time and meaningful improvements

The optimizer uses OR-Tools CP-SAT. Default maximum is 300 seconds **per
pass** (two normal passes, plus an optional relationship pass capped at 30 seconds by default). Adaptive stopping may finish sooner if a role-complete
best solution has not gained at least 40 cumulative points over 60 seconds,
after a minimum runtime of 60 seconds. Small gains add together toward the
threshold rather than resetting the timer one at a time. A search can also
stop at the configured absolute score gap of 39 points, or at proven
optimality. The report shows elapsed time, score, upper bound and why each
pass stopped. All scheduled raids now satisfy hard role minimums; adaptive plateau stopping operates on viable schedules. The GUI exposes the maximum time, patience,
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
| Player placed in at least one raid | +1,000 |
| Filled raid seat | +300 |
| Available signup assignment | +1,500 |
| Bench signup assignment | +1,450 |
| Late signup assignment | +500 |
| Tentative signup assignment | +0 |
| Player placed in both raid types | +80 |
| Barrow Deeps bench rotation | +40 per consecutive missed eligible BD opportunity, capped at 3 |
| Hyjal Summit bench rotation | +40 per consecutive missed eligible HS opportunity, capped at 3 |
| Combined bench rotation | +40 per consecutive eligible week with fewer than two raids, capped at 3; awarded for receiving both |
| Raid-wide buff base | 40 × effect weight, adjusted for beneficiaries |
| Change from event-specific signed role | −5 |
| Raid melee/ranged imbalance beyond one | −40 per excess |
| Party melee/ranged imbalance beyond one | −2 per excess |
| Same-class tank pair | −80 |
| Same-class healer pair | −40 |
| Party buff base | 1 × effect weight and beneficiary value |

The prior weights from the session are preserved; signup-status
bonuses are independently adjustable. Solving is weighted rather
than a strict ranking of every goal.

### 8. Desktop GUI and dependency compatibility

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

Use **1 additional raid** in PUGs after a successful schedule build.
It replaces the former 10-man-only calculator and separate **Why not another
10-man?** button.

1. Checks each configured raid type and night using the exact normalized
   signups and existing rosters from the successful run, including existing
   PUGs. An already active 20-man on a night cannot be duplicated.
2. Allows legal reshuffles while preserving all existing raid counts and
   at least each previously scheduled player's number of assignments.
3. Requires all existing raids to be full and every raid to satisfy role
   minimums and maximums. The new raid needs at least 9/10 or 18/20 seats
   respectively; there is no cap on additional 10-mans when earlier ones
   are full. Only one extra raid is proposed.
4. Chooses the smallest total number of PUGs across the candidate
   plans. If equally economical, prefer a higher fill percentage, then
   more filled seats in the new raid, then less disruption and improved
   class and melee/ranged balance. The calculator does not optimize the
   full raid/party buff score itself.
5. Automatically adds only the chosen plan's hypothetical players to
   PUGs, each available for the exact required night and raid
   type. A PUG may fill an existing raid to free an eligible real
   player for the additional one. The result message states the target
   raid size, night, occupancy, number and roles of PUGs.
6. Click **Build raid schedule** again. The normal optimizer chooses its
   final rosters and scores all buffs; it is not forced to reproduce the
   calculator's exact witness arrangement.

The calculator is disabled before a successful solve, during runs, and
when setup differs from the last successful run. A completed solve with
zero ready raids and a nonempty signup snapshot may calculate PUGs for
the first viable raid. Each eligible night/type candidate has a 15-second
search limit (at most four searches, normally up to 60 seconds combined).
The minimum is reported as proven only when all competing possibilities
are resolved, or a zero-PUG plan is found. Nothing is added if no
feasible plan is found or the operation is cancelled. A zero-PUG plan
adds nothing and indicates that a legal reshuffle is already possible.

### 10. Interactive roster editor (December 20 update)

After a successful build, open **Raid rosters → Edit raid rosters…**.
The visual editor displays scheduled raids as panels of five-player parties,
with draggable class-colored player cards, tank (shield), healer (cross),
melee (crossed blades), ranged hunter (bow), and caster DPS (wand and spell
sparkle) icons based on the actual assigned spec. Caster/hunter distinctions
are visual only: both still count as ranged DPS for scheduling and scoring.
The cards also show role/spec labels, open seats and
each night's available bench. The bench is divided into **10-man only**,
**larger raid only** (labeled with its configured size, currently 20-man),
and **Both raid sizes**, with a count in each section. Sections combine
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
  signup-status bonus and uses the neutral unknown Parse Night score.
  A ! marker on the card and the roster warnings identify it. Both
  sides of a swap are checked, and declining any required confirmation
  leaves the entire draft unchanged. Apply preserves these overrides in
  the edited schedule; Undo and Reset work normally. Rebuilding the schedule
  uses only real signups. Native Raid-Helper publishing still requires a
  valid live signup; use manual pings/image export or have the player sign up.
- Moves that conflict with another raid assignment prompt for Yes/No.
  Yes gives the new move priority and removes only the affected players'
  conflicting assignments. They appear on the original night's bench if
  no longer assigned that night; a same-night conflict removes the old
  assignment while keeping the new one. No leaves everything unchanged.
  Both sides of a swap are checked, and Undo reverses the whole transaction.
  Actual weekly lockouts, single assignment per night, party/raid capacity,
  and tank/healer maximums remain enforced. Signup scope can be overridden
  only in the manual editor with the separate warning above.
- A confirmed conflict may temporarily leave an earlier 10-man underfilled
  or another raid otherwise incomplete. These are visible draft warnings;
  all existing structural and viability rules must be met before Apply.
- A role shortage or a roster below 90% fill generates a visible warning
  during editing. Such a temporary draft cannot be applied until it meets
  the same role and seat minimums as the scheduler. A valid roster with a
  score loss of 40 points or more requires confirmation; smaller losses,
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

This combines automated composition with manual review. Bench and placement explanations are available in **Compare rosters…** and **Full report…**. Explicit roster pins are still future work.

### Roster comparison and readable reports

From the Raid rosters tab, choose **Compare rosters…** after a successful run.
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
  updating or moving a portable folder.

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
   Both ZIPs omit any saved credentials; deployment also omits the test
   marker and disables the Save credentials button. Credentials are never
   included in profiles, exports, configuration or distributed packages.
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

Queries target Barrow Deeps (WCL zone 3003, 10-player) or Hyjal Summit
(zone 3002, 20-player), with signed specialization and role filters, using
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
section. Choose Tuesday or Sunday and Barrow Deeps or Hyjal Summit. For
Barrow Deeps, the designated roster is Raid 1; additional rosters get no
parse weighting. Parse Night starts disabled. The GUI defaults to Tuesday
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
offspec assignments use a neutral 50, not zero. A known zero remains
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
- A time-limited search may not satisfy every preference. The prior roster is
  retained if no acceptable improvement is found, and the full report shows
  each pair's shared raids, relationship score and the composition-score change.
  Missing/unstable identities and hypothetical PUGs are not scored. The
  manual editor recomputes the preference summary when changes are applied;
  manual edits are not restricted by this automatic score allowance.

### 13. Additional raid planning

The standalone read-only **Why not another 10-man?** button and analysis
window were removed at the raid leader's request. Use the unified
**1 additional raid** calculator described in section 9 instead. It checks
both raid sizes and provides an actionable recommendation, not a separate
diagnostic report. It retains the more restrictive full-existing-roster
requirement, so a failed search does not rule out schedules that would
relax that condition.

### 14. Discord roster export

From **Raid rosters**, select **Discord export…** after building a schedule.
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
generated locally using Pillow. The regular Windows source launcher installs Pillow if
missing; an existing portable runtime may need the updated requirements
installed. The deployment build bundles Pillow. The text export does not need Pillow.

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

Open **Player Management → Attendance history…** to browse saved attendance,
beginning with the most recent Tuesday lockout week containing an exported
running raid. Select an older/newer week, or refresh after re-exporting.
Only running raids with rostered seats appear: cancelled or incomplete
drafts and empty raids are not shown. Each raid night is grouped by its event
date, with each actual roster (including additional Barrow Deeps runs)
shown separately with seats and event bench count.

Selecting a raid shows its verified attendees, grouped by exported party
when recorded, their role/class/spec where available, untracked seat count,
event-specific bench signups and players assigned elsewhere due to a
same-night assignment or weekly lockout. Benches are shared across runs of
one signup event. Older exports do not contain party/spec metadata and show
a flat roster; re-exporting a schedule records available roster details
without changing its attendance semantics. Unverified identities and PUGs
are represented only by aggregate seat counts. Missing signups are not
inferred as attendance or absence. The viewer is read-only and uses
exported presumed attendance, not verified encounter participation.

#### Bench rotation across weeks

On **Setup**, check **Use bench rotation** (on by default) to apply all
three rotation preferences. Uncheck it to ignore attendance history and
award no bench-rotation points for the next schedule. The stored weights in
Settings, saved weekly history and regular participation bonuses are unchanged.
Discord Export still records attendance, and Reset raid week keeps the
checkbox selection for the session. Rebuilding is required to apply a change
to an existing schedule; the manual editor uses the original run's choice.

The optimizer uses the saved history from **strictly earlier Tuesday lockout
weeks**, never the target week or later weeks. Under **Settings → Scoring
weights**, there are three independent weights (default 40 each):

- **Bench rotation — Barrow Deeps:** multiply the weight by the player's
  consecutive missed eligible Barrow Deeps opportunities; award it when
  they receive Barrow Deeps.
- **Bench rotation — Hyjal Summit:** the equivalent independent Hyjal weight.
- **Bench rotation — both raids:** award an additional bonus when a player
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

### 15. Raid-Helper native announcement publishing (guarded beta)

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
   selected original event, and confirm the destination channel ID (defaults
   to the original signup channel; can be changed to your test channel).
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

## December 21, 2026 — change log and rationale

This is the consolidated record of the December 19–20 development session,
including the December 21 refinements. The detailed user-guide sections document
the current behavior; this summary explains what changed and why.

### Rollback: signup-independent Warcraft Logs imports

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

### Latest changes

| Change | Why we made it |
| --- | --- |
| **Small-window roster layout and quieter explanations.** | Below the scaling-adjusted compact-height threshold, replace the four large cards with a single-row summary and hide the redundant page header. Increase minimum height at higher Tk scaling, capped by the screen. Only explain genuine missed weekly raid opportunities, not alternate nights blocked by normal lockouts. |
| **Signup-independent WCL import.** | Import report characters and refresh historic profile links before signups are posted. Save unresolved characters for later review without creating a player identity or availability. Config flag provides a reversible rollout. |
| **Grouped Warcraft Logs report review.** | Show one row per signed character and class across both raids and specs. Assign links once, highlight conflicting saved IDs, and preserve independent raid/spec parse scores. |
| **PUG terminology.** | Rename Extra players and recruits to PUGs throughout the interface and reports, including generated PUG names. Existing data keys and optimizer logic remain unchanged. |
| **Roster comparison and placement explanations.** | Save the current successful schedule as a baseline, rebuild with changed inputs/settings or apply manual edits, then compare attendance, role coverage, eligibility, raid and party buff points, actual player/party changes, and relationship outcomes. Explanations identify observed scheduling constraints without pretending to prove why the optimizer preferred one eligible player over another. |
| **Readable full report.** | Put attendance, incomplete raids, bench explanations and relationship outcomes first; then show parties, assigned specs, offspecs, signup statuses, empty required seats, buff coverage and warnings. The original diagnostics remain available as Technical details; copying or saving uses the selected view. |
| **Encrypted local credentials.** | Use Fernet with a stable shared application key to avoid visible secrets in the local file. Read legacy records and migrate on the next confirmed save; retain No as the default with a milder warning. Deployment saving remains disabled. |
| **Publishing diagnostics.** | Preserve deliberately raised, sanitized API failure and response-size messages instead of replacing them with a generic transport error. Keep retries manual. |
| **Compact Player Management.** | Put launch buttons beside wrapped descriptions, reducing vertical space and keeping scrolling as a fallback. Check the actual viewport at minimum window size. |
| **Cancellation report consistency.** | Reuse the shared role-aware attendance threshold for cancelled-raid messages. No change to roster eligibility or scoring. |
| **Raid-Helper-only workflow.** | Simplify signup loading, player management and export. Retain inactive-source code, test fixtures and saved profile records for future use without exposing them in the app. |
| **Code-quality cleanup.** | Normalize Python formatting and imports, remove unused functions/constants and parameters, share signup defaults, role aliases, input normalization, GUI spec choices and profile defaults. Separate recoverable model errors from process exits, keep deployment archives free of developer/test artifacts, and add repeatable Ruff checks. |
| **Dedicated Player Management tab.** | Keep profiles, Warcraft Logs and relationships together in one place, removing redundant shortcuts from Setup and Player schedule. Their existing dialogs and behavior are unchanged. |
| **Simplified desktop layout.** | Use four main tabs: Setup, Raid rosters, Player Management and Settings. Move signup/optimizer options, scoring weights and Parse Night configuration into Settings; keep the Parse Night toggle and raid choice on Setup. Player schedule, signup warnings and full report open from the raid roster toolbar, preserving their filters and export actions. |
| **WCL weekly signup snapshot.** | Load signup sources once on the first successful WCL open per raid week, then reuse the in-memory snapshot until Reset raid week or application restart. Avoid repeatedly downloading the same events; scheduling still fetches current signups. |
| **WCL quota protection and optional request caching.** | Stop a refresh batch immediately on database/application point exhaustion or HTTP 429, keep saved rows, and show remaining unattempted rows. Reduce redundant API requests using independently switchable session metadata caching and 24-hour recent parse reuse; duplicate ranking queries inside a single refresh share the verified score. |
| **API-only individual character discovery.** | Replace the webpage/HTML fallback (HTTP 403) with official WCL character-server metadata and bounded guild character listings, using existing verified report links as seeds. Exact name, class and realm matches only; no web scraping or saved HTML. |
| **Local WCL credentials for private testing.** | Save the client ID and secret explicitly in the local `data/wcl_credentials.json` file, reload them on opening the dialog, and retain them across week resets and updates. The original unencrypted format is still readable and upgraded when saved. Deployment builds exclude both credentials and the separate testing opt-in marker. |
| **Detailed WCL lookup diagnostics and name retry.** | View and copy the actual API error for each failed row, with player, raid, requested spec/role, metric and character ID. Keep refreshing after character-specific failures, stop on global access/schema errors, and retry named profile URLs using display-name capitalization and lowercase region. No manual ID required for successful URL resolution; report import remains an alternative. |
| **WCL class ID correction.** | Use Warcraft Logs class IDs, not Blizzard class IDs; read and cache WCL class metadata when returned by the API. Restore class-filtered matching (including Ozzy → Ozzy Blinks), clarify unmatched rows and invalidate potentially misclassified legacy parse scores without deleting saved links. |
| **Automatic report-name matching.** | Propose matches using normalized names, partial names, spelling similarity, saved profile aliases and previously linked IDs. Resolve only clear same-class matches, display match reasons, and leave ties for review. Optional class-only suggestions use elimination and require explicit verification. |
| **Import WCL character IDs from a raid report.** | Import ranked characters from one public or unlisted Forever raid report, suggest unique exact name/class matches, manually match aliases and review links before one atomic save. Existing links and parse scores are preserved unless explicitly changed. Avoid individual character ID lookup; no roster building or automatic refresh required. |
| **WCL API endpoint correction (HTTP 404).** | Use the shared public GraphQL API on `www.warcraftlogs.com` as documented by Warcraft Logs Forever; keep Forever character profile URLs as inputs. Distinguish authentication from data-request HTTP errors, and stop the batch on a missing route. Live Forever name/realm lookup still needs verification. |
| **Dark desktop theme.** | Replace bright white panels and inputs with charcoal surfaces, readable cool-gray text, muted blue actions and dark role-specific highlights. Applies to setup, schedules, reports, profiles, parse lookup, roster editors and export/publishing dialogs. System-provided file pickers, message boxes and window title bars may follow Windows settings instead. Exported roster graphics are unchanged. |
| **Warcraft Logs before roster building.** | Load weekly signups directly into the parse dialog, observe real player identities and save their scores before the first optimizer run. No solver runs and no existing schedule is changed. With no signup events entered, manage historical profiles and saved links. |
| **Warcraft Logs lookup reliability.** | Show authentication/current character, elapsed stage time, progress and explicit error messages. Stop promptly; isolate any late responses; use a 20-second HTTP timeout and a 45-second per-stage UI watchdog. Send the ranking metric as a fixed GraphQL enum literal instead of assuming its enum type name. |
| **Warcraft Logs character URL support.** | Accept regular Forever character profile URLs with literal or encoded spaces as well as numeric IDs. Resolve the exact name/server/region using the authenticated API, verify the class and confirm the numeric ID before saving. |
| **Native Raid-Helper announcement publishing (guarded beta).** | Publish verified compositions with roster-only pings and native Confirm/Cancel; check confirmation responses locally. Experimental slot identity writes require a test event; manual export remains available. |
| **Parse Night part B: opt-in roster optimization.** | Concentrate strong saved parses in one selected raid without reducing the normally achieved raid counts, filled seats, ordinary participant count or aggregate signup priority. Match the score to the signed character/spec/role/raid, and account for roster edits. |
| **Parse Night part A: manual Warcraft Logs refresh.** | Persist character-specific median and best raid parse averages and show them in profiles. Keep updates explicitly on demand, independent of scheduling; report import and refreshing parses worked in user testing; named-character resolution needs further live verification. |
| **Low roster priority flag.** | Let raid leaders waive all individual attendance bonuses (first raid, both raids and historical bench rotation) without banning players from raids or changing signup-status or composition weights. The flag is private, persistent by identity, and shared by optimizer and manual editor. |
| **Exact party buff selection and scoring.** | Prevent time-limited solver incumbents from reporting inferior totems or auras and understating composition scores. The scheduler and editor share one exact fixed-party calculation; the current exclusive slots are modeled exactly during search. Existing weights are unchanged. |
| **1 additional raid:** one button checks additional 10- and 20-man options on both nights; the old read-only diagnosis button was removed. | Automatically compare the options and add the minimum number of hypothetical PUGs instead of limiting the calculation to 10-mans or showing a separate analysis. |
| **Signup priority:** Available +1,500, Bench +1,450, Late +500, Tentative +0. All four are adjustable in Settings → Scoring weights. | Prefer players who committed to the event, keep bench players nearly as desirable as Available, and give late or tentative players lower priority. These are weighted preferences, not exclusions. The manual editor uses the same scoring. |
| **Lockout-aware bench:** 10-man only, larger raid only, both, or a separate Lockout conflict section. | Quickly identify substitutes who can actually join without disrupting another night's raid. Signed players blocked by all their relevant weekly lockouts remain reachable for deliberate overrides. Categories and counts update after moves, swaps, undo or reset. The larger-raid heading follows the configured size (currently 20, not 25). |
| **Apply changes confirmation:** score losses of 40 points or more require approval; gains, unchanged scores and losses of 1–39 apply immediately if valid. | Avoid repetitive prompts for minor roster rearrangements while prompting for substantial losses. Compare against the starting draft score for the whole schedule; validity and lockout-conflict checks remain enforced. |
| **Small-window layout audit:** main tabs, roster subtabs and custom dialogs. Screen-fitting dimensions, scrollable forms and sidebars, wrapping action bars, and scrollable displays. | Prevent controls or displays from disappearing below the window on smaller screens or at higher DPI. |
| **Separate Parties, Party buffs and Buff breakdown tabs; scrollable move/swap destination list.** | Give roster displays more room and make long destination names accessible. |
| **Larger selected tabs and progress bar visible only during a run.** | Make the active view obvious and keep build controls and running progress accessible without resizing. |

The 40-point manual Apply confirmation threshold is independent of the
40-point default relationship-pass score-loss allowance and the solver's
40-point meaningful-improvement threshold. Changing either optimizer setting
does not change the manual confirmation rule.

### Features and fixes consolidated during this work session

| Area | Change and rationale |
| --- | --- |
| Weekly scheduling | Tuesday–Monday reset; once per raid type per week, once per night, and event-specific availability. Prevent duplicate lockouts and assignments to unsigned raids. |
| Signup import | Prefer timestamps in the configured event timezone; retain valid signups when another event is marked ABSENT; expose warnings in the GUI. Avoid incorrect weekday mapping and overly broad absences. |
| Alternate characters | Discord profile identity, event-specific class/spec/role, and mixed Marksmanship/Survival Hunter DPS signups normalized to Marksmanship. Keep the signed character authoritative while preferences follow the person. |
| Role rules | Retain each event's signed roles unless a role change is needed; use demonstrated same-class support roles and hardcoded DPS offspecs. Preserve player intent without sacrificing viable raids. |
| Raid count and viability | Unlimited eligible 10-mans, new groups only after preceding groups fill, 90% attendance minimum plus required roles. Incomplete drafts reserve missing-role seats rather than filling them with DPS. Avoid nonviable raids and spreading players too thinly. |
| Composition scoring | Prefer balanced melee/ranged DPS and diverse tanks/healers; weight raid-wide buffs by importance and actual beneficiaries; reward both raid types (+80). Improve utility and participation without hard-forcing compositions. |
| Solver | Shared solver path, automatic CPU worker selection, time-bounded passes and meaningful-improvement stopping. Reduce duplicate logic and time spent on marginal gains. |
| Recruitment | Replace the fixed extra tank/healer button with **1 additional raid**, which checks 10- and 20-man plans automatically. The former read-only diagnosis was removed to simplify the interface. |
| Manual editor | Visual drag-and-drop board with class colors and tank, healer, melee, hunter and caster icons; retain the hidden classic editor. Make roster adjustments easier for non-technical leaders. |
| Conflict handling | Confirm overrides that remove conflicting assignments; return displaced players to the right night's bench; retain undo, reset, validation and live score delta. Allow deliberate manual decisions without breaking eligibility or lockouts. |
| Player profiles and relationships | Save identities, observed/confirmed specs, notes and friend/avoid preferences across weeks. Optimize social preferences within a bounded quality allowance. |
| Discord export | Paste-ready messages with verified pings, class-colored roster graphics, live preview and right-click full-resolution image copy. Make announcements practical without API credentials. |
| Raid-Helper publishing | Preview one combined roster per event, check live IDs and native specs, optionally sync experimentally, and publish with native pings and Confirm/Cancel. Premium and a local server API key are required; live writes still need testing. |
| Weekly reset | Clear current signups, PUGs, schedules, warnings and analysis while preserving profiles, relationships, settings and saved exports. Start the next week without losing durable preferences. |
| Packaging | Private Python test package preloads four test events; deployment build kit starts blank and excludes private event IDs and player profiles. Keep testing convenient without shipping private data. Python 3.11–3.14 are supported by the pinned dependencies. |

**Prior verification (folder-reorganization release):** 154 regression tests passed
with no skips on a real, authenticated virtual X.Org display (dummy video driver
on Linux), including all Tk-dependent tests. The minimum 970×540 roster test
reproduced a four-pixel-tall table before the fix; afterward the empty table
was 137 pixels tall (85 with a long loaded summary). A second Tk scaling 2.0
test exercised the adjusted minimum height. UI tests now edit and save a
profile, exercise real roster moves and undo/reset, and detect asynchronous
Tk callback exceptions. Earlier Coverage.py line coverage (before the folder-only move): profiles UI 84%, classic
roster editor UI 78%, visual roster editor UI 91%, main GUI 76%, WCL UI 53%.
These are execution coverage numbers, not exhaustive interaction or Windows DPI tests.
Credential round trips, legacy conversion, tamper rejection and deployment
exclusion were checked. The existing Windows installer and build kit now
check/install the Fernet dependency; a Windows runtime rebuild has not been run.
Transport error regressions and the role-aware cancellation report passed.
The compact Player Management layout and strengthened viewport test passed on the virtual display.
The supported saved-event worker independently scheduled six full raids,
80 seats and all 40 synthetic players in both raid types. The pre-cleanup demo test
occasionally ended with only 79 of its expected 80 seats under its shortened
test-only early-stop settings. The integration test now allows 25 seconds
per pass with an 8-second minimum and 5-second patience; its exact expected
raid, seat and participation assertions are unchanged. Production solver
defaults remain unchanged. The updated suite passed the demo and the
additional-raid recruitment test. The three new path tests cover legacy configuration fallback,
profile migration without overwriting newer files, and private credential migration. Ruff lint/format checks pass and a
temporary deployment ZIP test verified that private data, bytecode caches,
development caches, and the application regression test are excluded.
A real Windows layout check at normal and higher DPI remains outstanding.
Testing packages contain Python source; no new bundled Windows executable
or runtime distribution was built for these latest edits.

### Folder organization and 24-hour parse reuse

The application now separates modules, config, persistent data, test fixtures and build tools.
Local profiles and testing credentials are copied from old flat locations only when the new
file is absent. Original files are retained for rollback. The WCL recent-parse reuse window
is now 24 hours; metadata cache durations are unchanged. Both source archives retain
the same application logic, and the deployment staging test excludes all local data.

### WCL player summary and Setup simplification (December 22)

Included in the latest Python testing ZIP: remove the Setup JSON
file-picker button (manual saved paths remain supported); replace the main
WCL record-per-row table with a sortable player summary and dynamic raid
columns. Multiple same-raid records are explicitly marked; the user can
switch to the detailed view for exact linking and refresh. The underlying
profile JSON, cache and optimizer matching behavior are unchanged.
Verification: all 159 source regression tests passed without skips on the
authenticated virtual graphical display, including five new WCL table
tests (identity, per-raid scores, multiple records, future columns, sorting,
selected refresh, and actual Tk summary/detail interaction). Both source
trees pass Ruff. The testing ZIP includes these changes; the Windows
build-kit ZIP remains at the prior 154-test release and no Windows runtime
has been built.

### Focused WCL character details (December 22)

In the prior testing build, double-click opened only
the clicked Discord player's detailed records, rather than restoring the
whole roster's per-raid rows. The details button filters to intentionally
selected players, and returning to the summary restores their selection.
Sorting, refresh and link/unlink preserve the scope; Refresh all linked in
details applies only to the displayed players. All 57 WCL regression tests
passed on the virtual graphical display, including the revised double-click
test and a focused-refresh regression.

### Historical profiles included by default (December 22)

The WCL profile-management table always includes saved historical candidates
alongside real weekly signups. Removed the scope checkbox. Current signup
targets are retained separately and exact duplicates are removed; neither
the optimizer nor the persistent data format changes. The existing detail
filter and the 24-hour cache are retained. Including historical records can
make the conservative "Multiple" indicator appear more often; that behavior
will be reviewed separately. The deliberate legacy config rollback still
disables the new profile-based workflow.

**Latest testing release verification:** all 160 regression tests passed
without skips on the authenticated virtual graphical display, including
historical-only profiles, exact deduplication, weekly target preservation,
focused details, saved-only mode and the rollback setting. Both source
trees pass Ruff. The Python testing ZIP includes these changes; the Windows
build-kit archive and bundled runtime have not been rebuilt.

### WCL double-click opens player profiles (December 22)

Included in the latest testing build. Double-clicking a WCL row opens
the existing Player profiles dialog, with the exact source and stable
player ID selected. Closing it restores the WCL window's modal focus and
refreshes its display without switching views. The Character details button
still opens the focused WCL record table for explicit link and refresh
management. The profile save and unsaved-edit confirmation rules are unchanged.
All 67 WCL and GUI layout regression tests passed on the virtual graphical
display, including actual profile opening, saving and returning to the WCL
window. The full 160-test suite passed before this UI change; the new
testing archive was checked for integrity and source consistency.

### Combined WCL parse columns (December 22)

Included in both updated source ZIPs.
This is a display-only change to the player summary:
BD Med/Best and HS Med/Best show the two percentiles together, such as
`45.4 / 77.5`. Future registry entries automatically get a combined column.
Sorting uses median first and best as the tiebreaker, with absent scores
last. The separate values in Character details, stored records, API requests
and optimizer weights are unchanged. All 68 WCL and GUI regression tests
passed on the virtual graphical display.

### Raid editor maximize and zoom (December 22)

Included in both updated source ZIPs.
The visual roster editor supports maximize/restore
and raid-only zoom from 60% to 160%, with buttons, percentage reset and
Ctrl+mouse-wheel. Maximize uses the native window state when available and
otherwise expands to a screen-sized window. Zoom changes only the raid
panels, their icons/text and corresponding hit targets; bench cards and
other controls remain at normal size. No roster, optimizer or lockout
rules changed. All 10 GUI layout tests passed in a virtual graphical
display, including zoomed card swaps, unchanged bench dimensions, zoom
bounds, maximize/restore and small-window/high-DPI control visibility.
Native Windows maximize behavior still needs verification on Windows.

### Extend roster zoom to the bench (December 22)

Included in both updated source ZIPs. Renamed Raid zoom to Board zoom and changed the
renderer to scale the entire scrollable board in one coordinate system.
Bench sections/cards, labels, night headings and the drag preview now scale
with raid cards. Bench layout uses the available width at the selected zoom;
the score sidebar and controls remain fixed. No roster rules or persisted
data changed. All 10 virtual-display GUI tests and 4 bench availability
tests passed, including raid/bench swaps and undo at multiple zoom levels.

### Discord ping-only export (December 22)

Included in both updated source ZIPs. The Discord message preview and copy
action contain verified, deduplicated mentions only; no headings, character
names, roles or specs accompany the pings. Players with no verified ID are
omitted from the message but still appear in the image. Empty messages
disable Copy message without disabling the image or Raid-Helper publication.
The now-redundant mention checkbox was removed. The full-resolution PNG and
native Raid-Helper publication path remain unchanged.

### Compact bench panels and manual signup overrides (December 22)

Included in the December 22 rebuild. The visual editor hides empty bench categories
and packs each remaining border around its own cards, with a compact
generic drop target for an entirely empty bench. Its zoom and hit-target
behavior remain intact.

Manual roster moves into an unsigned event now require a dedicated Yes/No
warning, separate from any lockout conflict confirmation. The approved
assignment is marked in the edited roster and reports, is undoable and can
be reopened, but does not modify signed availability, give signup-priority
points or reuse a WCL parse for the unsigned placement. Native publishing
still validates real live signups. No scheduler rules or persisted profile
formats changed. The 33 focused GUI, bench, lockout, apply, export and
reporting tests passed on a virtual graphical display. Full deployment
and live Raid-Helper checks remain outstanding.

### Mothball guild rank (December 22)

Included in the December 22 rebuild. Removed the rank field, list column, search matching,
and status references from Player profiles. Ordinary profile saves preserve
existing legacy rank metadata; the storage compatibility field remains
unmodified and there is no rank-based optimizer scoring. The former rank
tiebreaker idea is archived below rather than included in the active backlog.
All 81 focused GUI, Warcraft Logs and raid-rule tests passed on a virtual
graphical display, including preserving a saved rank during ordinary edits.

### Bench rotation (December 22)

Included in the December 22 rebuild. The Setup page has an optional **Use bench rotation**
checkbox, enabled by default. It disables all three rotation bonuses for
the run without modifying saved weights or attendance records. Added
independent 40-point bench rotation weights
for Barrow Deeps, Hyjal Summit, and receiving both raid types after missed
opportunities. Credits come only from earlier exported weeks, with a
three-miss cap and independent resets. Re-exports replace snapshots and
cannot influence their own week's solve. Scoring is shared by the solver,
manual roster editor and human-readable report. No change to hard roster
requirements or WCL access. The combined bonus now counts weeks with zero
or one raid received, when both were eligible; only completing both resets
that streak. Low-priority profiles waive the first-raid, both-raid and all
three rotation bonuses. The separate signup-status and composition scores
remain intact. All 174 regression tests passed under a virtual display, including the toggle.

### Export-based attendance history (December 22)

Included in the December 22 rebuild. Added `app/raid_attendance.py` and the versioned
`data/attendance_history.json` store. The Discord Export button records the
latest complete weekly roster/signups snapshot, keyed by the Tuesday event
lockout week. Re-exporting replaces that week's previous snapshot rather
than incrementing attendance counts, including cancellations and removed
runs. Stable verified Discord IDs only; no hypothetical PUGs, unknown
identities, live WCL requests or scoring changes. All 21 focused attendance,
GUI, reset and export tests passed, including corrections, duplicate export
idempotence, other-week preservation, invalid dates, and an all-cancelled
schedule. The attendance and viewer modules are included in both source archive
manifests and the Windows runtime builder allowlist.

### Native publishing toolbar simplification (December 22)

Included in the December 22 rebuild. The Save draft JSON and Open native comp buttons
are mothballed (hidden and disabled) without deleting their implementations.
Check / refresh, experimental sync and verified Confirm / Cancel publication
remain available. Manual composition changes can still be made directly in
Raid-Helper. The deployment user guide reflects the visible workflow.

### Raid-night attendance viewer (December 22)

Included in the December 22 rebuild. Added a read-only raid-night history viewer with
week navigation, refresh, roster details, event benches and assigned-elsewhere
players. Cancelled and incomplete raids are excluded rather than displayed.
Old history format is compatible, and new exports retain verified party
details. WCL verification and guild import remain deferred. All 176 tests
in the full virtual-display suite passed, and the additional populated
attendance dialog/navigation test passed separately.

### End-user deployment documentation and full rebuild (December 22)

The Windows build kit now contains a dedicated Application_README.md for the
finished portable app, with end-user setup, scheduling, profiles, parse
lookups, rotation, exports and upgrade instructions. Development history,
backlog, developer tests and source-package setup instructions remain here
in the private testing/source README rather than shipping to recipients.
The build kit retains its distinct builder instructions. Both source ZIP
manifests now include the attendance module, and the final ZIP integrity
check requires it and the user guide.

### Full rebuild — attendance viewer and streamlined publishing (December 22)

Both source packages include the raid-night attendance viewer, revised
publishing toolbar and updated documentation. The deployment guide contains
only user-facing instructions; development notes remain in this file.
The private testing package includes the four preloaded events and credential
opt-in marker, while the deployment build kit and portable ZIP exclude those
fixtures and all personal data. Windows runtime execution requires the
build kit to be run on Windows. All 177 regression tests passed in a
virtual graphical display and both source archives were checked for integrity.

### Code-quality maintenance

The cleanup was intentionally conservative: no objective weights, buff tables,
lockouts, role requirements, GUI controls or persisted data formats were
redesigned. All Python modules, regression tests, and the Windows build script
use consistent multiline formatting, sorted imports and explicit exception
handling. The formatter was checked to preserve the Python AST.

- `raid_signup_profiles.py` is the single source for signed/absent marks,
  role aliases, and default signup weights. The WCL
  importer now also accepts the short DPS alias `d`, as the optimizer already did.
- Extra-player class/spec choices derive from the existing profile validation
  table; profile creation and migration use the same independent default
  record factory.
- The GUI reuses the shared scrolling table helper. Exclusive party-buff
  matching was moved into a helper with a bucket-local cache; ranking and
  tie-breaks are unchanged.
- Invalid roles, duplicate identities, and unsuccessful solves raise ordinary
  exceptions instead of terminating the process from inside the model. The
  background worker reports errors clearly without catching system-exit or
  interrupt exceptions.
- Removed unreferenced `load_players`, unused status/weight/API-reference
  constants, unused UI fields and imports, and the unused first argument
  to `raid_recruitment.calculate`. Internal callers and tests were updated;
  external scripts importing these internal helpers must update too.
- The build kit retains the smoke-test suite in the source folder. The actual
  user-facing deployment ZIP omits it plus development caches, compiled Python
  caches, temporary profile files, and private test data. Historical source
  archives and personal profiles are not altered.

For contributors only (not needed to run the app):

```bash
python -m pip install ruff==0.17.8
python -m ruff check --config tools/ruff.toml .
python -m ruff format --check --config tools/ruff.toml .
python -m unittest -v tests.test_raid_builder
```

The included `tools/ruff.toml` specifies Python 3.11-compatible formatting and
selected correctness checks. Ruff is not a runtime dependency. Future cleanup
candidates include splitting the large optimizer, main GUI controller, WCL
client and monolithic regression file into smaller modules; that structural
rewrite was deferred to avoid destabilizing the current release.

## To-do / future improvements

- [ ] **Application close with popups open.** Review modal grabs and the main-window X handler; allow graceful exit while protecting unsaved edits.

Completed work is listed separately from proposed features. Priorities and
weights for unfinished features are suggestions for discussion.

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
- [ ] **WCL attendance verification (pinned/deferred).** Add a manual Verify
  attendance with WCL action to the attendance history viewer. Retrieve
  selected-week guild raid reports, match confirmed WCL character links to
  Discord identities, and flag confirmed participants, possible no-shows,
  substitutes and unexpected participants for review. Missing/incomplete logs,
  unlinked alts, duplicate reports and mid-raid swaps are not evidence of
  absence. Keep Discord Export authoritative unless a leader explicitly
  approves an audited correction; preserve the original signup history and
  use approved corrections for future rotation scoring. No implementation yet.
- [ ] **Warcraft Logs guild import (pinned/deferred).** Let a leader enter
  a Forever WCL guild URL and manually import historical raid characters
  over a selectable date range (suggested default: four weeks). Check direct
  guild roster support first; fall back to guild report participants if
  roster retrieval is unsupported. Deduplicate by WCL character ID, suggest
  existing same-class profile matches, and retain unmatched characters as
  candidates until linked to a verified Discord identity. Never infer alt
  ownership, overwrite existing links, or grant raid signup eligibility.
  Share report retrieval and caching with attendance verification, respect
  API quota and avoid redundant lookups. No implementation yet.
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
  minimum-recruitment plans for full versus 90%-filled raids, required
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
  and portable build staging use the organized layout. Old
  player profiles and private credentials migrate without overwriting
  newer data; custom settings are compared/merged manually if both paths
  exist. Windows bundled-runtime validation remains outstanding.
- [ ] **Automated correctness and release checks.** Expand regression cases
  for mixed weeks, cancellations, class/spec changes, duplicate signups,
  preference conflicts and solver timeouts. The Windows portable build kit
  exists; run and validate it on Windows, including visual checks at smaller
  window sizes and different DPI settings, and test the finished package on a
  machine that does not have Python installed.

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
| app/raid_paths.py | Shared portable locations and non-overwriting legacy data migration. |
| app/raid_builder.py | Shared CP-SAT scheduler, signup profiles, rules, scoring and text report. |
| app/raid_helper.py | Raid-Helper API / saved JSON import and Tuesday reset validation. |
| app/raid_gui.py | Tkinter interface and subprocess lifecycle. |
| app/raid_gui_worker.py | Background schedule and recruitment execution, JSON result serialization. |
| app/raid_solver_settings.py | Shared platform-aware CPU worker selection for all optimization paths. |
| app/raid_viability.py | Shared exact role-aware activation, minimum signed-role changes and incomplete-roster drafts. |
| app/raid_signup_profiles.py | Hunter spec normalization and expected role changes. |
| app/raid_recruitment.py | Minimum-PUG optimization across both raid sizes. |
| app/raid_editor.py | Manual draft validation and fixed-roster score evaluation. |
| app/raid_visual_editor_ui.py | Primary class-colored drag-and-drop raid board. |
| app/raid_editor_ui.py | Hidden classic tree editor, shared draft controls and backup. |
| app/player_profiles.py | Versioned local JSON profile storage, confirmed specs and WCL parse cache. |
| app/raid_wcl.py | Public WCL OAuth/query client, signup matching, response and cache validation. |
| app/raid_parse.py | Saved parse matching, Parse Night scoring, neutral fallback and roster summaries. |
| app/raid_wcl_ui.py | Manual character linking and background on-demand parse refresh. |
| app/player_profiles_ui.py | Profile browser and editor. |
| app/player_relationships_ui.py | Source-scoped friend and avoidance pair editor. |
| app/raid_discord.py | Discord-safe text generation and PNG roster rendering. |
| app/raid_attendance.py | Replaceable export-based Tuesday-week attendance snapshots and historical bench rotation scoring. |
| app/raid_attendance_view.py | Read-only raid-night attendance and event bench projections. |
| app/raid_attendance_ui.py | Raid-night attendance history browser. |
| app/raid_discord_ui.py | Discord text and live image preview, clipboard copy and one/all image exports. |
| app/raid_gui_layout.py | Shared screen-fitting window sizes, scrollable forms and wrapping action bars. |
| app/raid_image_clipboard.py | Native full-resolution image clipboard encoding and copy. |
| app/raid_helper_draft.py | Local combined-announcement draft builder. |
| app/raid_helper_draft_ui.py | Combined preview, read-only check, guarded sync and native publication. |
| app/raid_helper_publish.py | Fixed-endpoint API client, verification, native template mapping and confirmation refresh. |
| config/config.json | Raid sizes, role requirements, weight defaults, solver settings, event defaults and mapping overrides. |
| config/buffs.json | Raid and party buff/debuff coverage and benefit rules. |
| tools/requirements.txt | Python dependency declarations. |
| Launch_Raid_Builder.bat | Windows standard installation and launch (source package); deployment uses its bundled-runtime launcher. |
| dev/dev_raid_events.json, dev/dev_wcl_credentials.enabled | Private testing-only prefill and local credential opt-in; not shipped in deployment. |
| tests/test_raid_builder.py | Offline regression checks of key rules and recruitment (source/build-time only). |
| tools/ruff.toml | Optional contributor lint and formatting configuration. |
| README.md | Setup, changes, rationale and known limits. |

## Verification

Run offline regression checks after installing requirements:

```sh
python -m unittest -v tests.test_raid_builder
```

The checks cover private test-fixture prefill, blank deployment and legacy-config GUI startup, weekly reset
(including preservation of saved profile data), signup scope, explicit absence, same-class cross-role
flexibility, hardcoded DPS offspecs, Tuesday reset, missing support-role
recruitment, a full demo week, scheduler rerun with hypothetical
PUGs, and manual roster swaps, bench moves, role edits, invalid-move
rejection, score evaluation and edited export consistency, plus profile
persistence, identity isolation, confirmed offspecs and safe save conflicts.
Relationship tests verify pair persistence, reverse-pair replacement, identity
isolation, friend/avoidance optimization and preservation of the original score,
raid sizes, role coverage and individual participation. Discord tests cover
verified ID provenance, no accidental mass mentions, message length, and PNG
creation; recruitment tests cover available support roles, minimum counts, both raid sizes, and the per-night 20-man limit. Demo expectation: six full raids, 80 seats, 40 players completing
both types (40 invented identities, one 10-man and one 20-man assignment each). Adding the calculated nine new players supports a seventh
raid at 9/10, with all required roles satisfied. The tests use a shortened
solver time to avoid a long test run. Optimizer output can vary across
hardware and time limits. An earlier source revision executed 162 tests (all passed, none skipped) on a virtual
Linux X display, including ping-only message/clipboard checks and board zoom with bench swaps.
Both source trees pass Ruff lint and format checks; both source ZIPs include
these changes. The bundled Windows runtime must be rebuilt on Windows and has not been rebuilt here. The Raid-Helper-only update adds regression
coverage for direct input rejection, inactive profile preservation
and disabled export/browse actions. The latest review additionally tests safe
transport errors and the cancellation report threshold. The release does not claim Windows GUI visual
testing, a fresh live-signup run or fresh authenticated API tests.

The layout regression suite includes screen-size and action-row calculations
and real Tk geometry checks for all four main tabs, roster subtabs and result
windows, and custom dialogs at their minimum window sizes. The roster test
requires usable table height, not just visibility, at Tk scaling 1.5 with
loaded rosters and at scaling 2.0 with an adjusted minimum height. A compact
summary layout restores the full cards as the window grows. Display-dependent
tests are skipped only when no graphical display is available.

Run the suite on a Linux machine with Xvfb installed using
`xvfb-run -a python -m unittest -v tests.test_raid_builder` from the app source folder,
or on Windows with a normal desktop using the same unittest command without
the Xvfb prefix. For development coverage, install coverage separately and
run `python -m coverage run --source=app -m unittest -v tests.test_raid_builder`
under the display, followed by `python -m coverage report`. Neither Xvfb nor
coverage is an application runtime dependency. The actual latest run used
authenticated dummy-driver X.Org on a virtual display; it did not verify
Windows-native DPI behavior or live APIs.

### Role viability regression checks

The shared `raid_viability.py` module checks exact distinct-person role matching. Offline tests cover DPS-only signups, overlapping role eligibility, eight- versus nine-player rosters, additional groups without enough support, draft export exclusion, recruitment, and blocking incomplete manual edits.

Regression checks now also cover mixed Hunter signups in either order, Survival-only signups, same-class demonstrated support roles, and minimum role changes even when the objective would reward unnecessary swaps.

Parse Night regressions check one-target concentration, retention of both full rosters, exact identity/role/zone matching, unknown versus zero, median/best selection, disabled-mode compatibility, error handling, saved-cache worker integration, and manual roster score parity.
