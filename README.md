# WoW Forever Raid Builder — user guide

Raid Builder turns your Raid-Helper signups into a weekly raid plan. It fills the
10-player Barrow Deeps and 20-player Hyjal Summit raids on your two raid nights, puts
players in sensible five-player parties, and gives you a roster you can adjust, share
with the other officers and post to Discord.

It never changes anything in Raid-Helper or Discord. The roster it makes is a plan, not
a booking: you always have the last word.

## Contents

1. [Getting started](#getting-started)
2. [A normal raid week](#a-normal-raid-week)
3. [How the schedule is decided](#how-the-schedule-is-decided)
4. [Reading and editing the roster](#reading-and-editing-the-roster)
5. [Players, profiles and preferences](#players-profiles-and-preferences)
6. [Warcraft Logs parses](#warcraft-logs-parses)
7. [Posting to Discord](#posting-to-discord)
8. [Attendance history and fair rotation](#attendance-history-and-fair-rotation)
9. [Working together: Team rosters](#working-together-team-rosters)
10. [Your files, backups and updates](#your-files-backups-and-updates)
11. [Questions and problems](#questions-and-problems)

## Getting started

**With the single program (`Raid_Builder.exe`).** Put it in a folder of its own, for
example `Documents\Raid Builder` (not Program Files), and double-click it. Nothing else
needs installing. The first start takes a few seconds. Windows may warn that it
"protected your PC" because the program is not code-signed: click **More info**, then
**Run anyway**.

Everything the program saves goes into a `data` folder next to the `.exe`. When a new
version arrives, replace only the `.exe` and keep the `data` folder.

**From the source folder.** If you were given the folder with `app`, `config` and
`Launch_Raid_Builder.bat` instead, install Python 3.11 to 3.14 (with Tcl/Tk) and
double-click **Launch_Raid_Builder.bat**. The first launch sets itself up and needs the
internet; later launches are quick.

The window has four tabs: **Setup**, **Raid rosters**, **Player Management** and
**Settings**. A bar at the top, with the **Build raid schedule** and **Cancel** buttons, a
progress bar and a timer, stays visible on every tab.

## A normal raid week

1. **Setup:** paste the Raid-Helper event links (or IDs), one per line, for the week's
   raids. The week runs Tuesday to Monday, matching the game's weekly reset, so use events
   from a single week.
2. Click **Build raid schedule**. It can take a few minutes; the progress bar shows how it is
   going and **Cancel** stops it. If you cancel, your earlier result is kept.
3. **Raid rosters:** look over the rosters, parties, buffs, who is on the bench and any
   warnings.
4. Click **Edit raid rosters…** to move people around by dragging them.
5. Share and agree on the result with the other officers (**Team rosters…**, below).
6. Click **Discord export…** to copy the pings and the roster picture for the announcement.
7. Next week, click **Reset raid week**. It clears the signups, the schedule and the PUGs
   but keeps your player profiles, settings and history.

If someone changes their signup after you built the schedule, use **Refresh signups**
next to **Clear** on the Setup tab. If everyone seated is unaffected, the schedule simply
updates. If a seated player withdrew, the program lists the seats that would open and asks
before it changes anything, then opens the editor so you can fill them.

## How the schedule is decided

You do not need to know any of this to use the program, but it explains why a roster
looks the way it does.

**Who can be placed**

- A player is only placed in a raid they **signed up for**. A blank signup never counts as
  available, and marking *Absent* for one raid only rules out that raid.
- Everyone can do **one raid per night**, and each raid (Barrow Deeps, Hyjal Summit) only
  **once per week**, because that is how the weekly lockout works.
- Tentative players can be included or left out (Settings).

**What makes a raid happen**

- A raid is "ready" only when **every seat is filled** and it has enough tanks, healers and
  damage dealers. Barrow Deeps needs all 10 seats, with 2 tanks, 2 to 3 healers and at
  least 5 damage dealers. Hyjal Summit needs all 20 seats, with 2 to 3 tanks, 4 to 6 healers
  and at least 10 damage dealers. A raid that is one player short is not scheduled.
- If there are enough people for extra 10-player groups, the program adds them, but only once
  the earlier ones are full.
- If a raid can't be made, it shows as **Incomplete — not scheduled**, with the seats still
  missing. Incomplete drafts are never exported or counted.

**Who gets the seats**

The program gives each possible roster points and picks the best one it can find. The
biggest points come first:

- **signup status:** each seat given to an **Available** player is worth the most, **Bench**
  almost as much, **Late** much less and **Tentative** nothing extra;
- **everyone gets a raid:** a large bonus for each player placed in at least one raid;
- **smaller bonuses and penalties:** getting both raid types, good raid and party buffs, an
  even mix of melee and ranged, different tank and healer classes, and a boost for people who
  missed out in earlier weeks;
- **friends and avoids:** settled last, and only where it costs the roster very little.

All of these are preferences, not strict rules, so it may break a tie in a way you would not.
That is what the editor is for.

**Offspecs.** A tank or healer can be moved to a damage spec when the raid needs it (for
example a Warrior tank to Fury, or a Restoration Shaman to Elemental). Someone who has signed up as a
tank or healer in one raid can also fill that role in another raid they signed up for on the
same class. The program never places someone in a raid they did not sign up for. You can record a player's confirmed offspecs in their profile.

**Buffs and parties.** Each five-player party is arranged so that the raid-wide buffs and the
party buffs (totems, auras and so on) are covered as well as possible for the people who
benefit from them. The buff list lives in `config/buffs.json`.

**How long it thinks.** By default each pass can take up to five minutes, but it stops early
once more thinking is no longer improving the result. You can change this in Settings.

## Reading and editing the roster

**Raid rosters tab.** Shows each raid with its parties, the buff coverage, and each night's
bench. These buttons sit beside it:

- **Edit raid rosters…** for hands-on changes.
- **Discord export…** for the announcement.
- **Player schedule…**, a per-player view of who is where, with filters such as signup
  conflicts.
- **Signup warnings…**, anything odd the program noticed in the signups, such as a timezone
  mismatch or someone signed up for two raids at once.
- **Full report…**, a plain-language report (or the technical details) you can copy or save.

**The editor.** Raids are shown as boards of five-player parties with class-coloured player
cards and role icons (shield for tank, cross for healer, blades for melee, bow or wand for
ranged). The bench below is grouped as *10-man only*, *20-man only*, *Both*, and
*Lockout conflict* (players already used elsewhere this week).

- **Drag** a player onto an open seat to move them, or onto another player to swap. You can
  also use **Move / swap selected**.
- Moving someone into a raid they did not sign up for asks you to confirm first, and is
  marked with a **!**. That choice only applies to this roster.
- Moves that clash with another assignment ask whether the new move should win.
- A live score shows how each change compares with the start. Changes that cost a lot of
  points ask you to confirm. A raid with an empty seat or a missing role can't be applied.
- **Undo**, **Reset** and **Discard** are always available. **Apply** puts your changes
  into the schedule and the reports.
- **Board zoom** (60 to 160 percent, or Ctrl plus the mouse wheel) and **Maximize window**
  help with big rosters.

**PUGs and "1 additional raid".** If there aren't enough players for another raid, add
**PUGs**, pretend players with a role, class and the nights they can come. After a
successful build, **1 additional raid** works out the fewest PUGs that would make one more
raid possible and adds them for you. Build again to include them. PUGs are never saved as
real players and are never pinged.

## Players, profiles and preferences

Under **Player Management**:

- **Player profiles…** keeps one record per Discord person, including their names, the
  classes and specs they have signed up as, and notes. Records fill in by themselves every
  time you build a schedule. Tick **Low roster priority** to take away a player's "everyone
  gets a raid" and rotation bonuses (they can still be placed, just not preferred).
  Confirmed offspecs let the program use a spec you know they can play.
- **Player relationships…** lets you mark two players as **Prefer together** or **Prefer
  apart**. These are gentle: the program tries to honour them without making the rosters
  noticeably worse.
- **Warcraft Logs parses…** and **Attendance history…** are described below.

## Warcraft Logs parses

Optional. It lets the program use players' Warcraft Logs performance, so you can build one
strong "parse night" raid.

1. Get the Warcraft Logs **client ID and secret** from whoever set the program up for your
   group. Paste them into the Warcraft Logs window (the program can remember them on that
   computer).
2. **Link** each player to their character: select them, click **Link selected…** and paste
   the character's Warcraft Logs page address. Or use **Import characters from raid log…**
   with a report link, and confirm the matches it suggests. Nothing is saved until you
   confirm.
3. Click **Refresh selected** or **Refresh all linked** to fetch scores. This uses
   Warcraft Logs allowance, so refresh only the players you need; scores fetched in the last
   24 hours are reused. If the allowance runs out, wait for it to reset (it renews hourly)
   and refresh again.
4. To use the scores, tick **Build one high-performance raid using saved Warcraft Logs
   parses** on Setup and choose the night and raid. The program still fills every raid it
   normally would; it then puts the best-performing players into the one you picked. Players
   without logs count as an average player, not a poor one.

## Posting to Discord

After building, click **Discord export…** on the Raid rosters tab.

- **Copy message** copies the Discord mentions for the rostered players only. Paste it into
  your announcement. Long lists are split to fit Discord's message limit. Players with no
  verified Discord ID, and PUGs, are left out of the message.
- The roster **picture** is previewed beside it. **Copy image** puts it on the clipboard, and
  **Save image…** or **Save all images…** saves it as a file.
- Opening the export also **records the week's attendance**, even if you close it without
  copying anything. Export the full week's roster, not a partial one: the latest export for a
  week replaces the earlier one.

The program never posts to Discord itself; you paste the message and picture.

## Attendance history and fair rotation

**Attendance history…** (Player Management) lists past weeks, raid by raid, as exported. The
list also has two entries per week:

- **Unrostered players:** everyone who signed up that week but was in no raid.
- **Players in only one raid:** everyone who got just one raid that week.

Tentative signups don't count as being left out. History is "presumed attendance" from the
exported roster, not proof someone attended.

**Use bench rotation** (Setup, on by default) uses this history so players who keep missing
out get a boost, up to three weeks' worth. Turn it off to ignore the history for the next
build.

## Working together: Team rosters

Several officers can each build or tweak a roster for the same week, share them, compare
them and agree on one. Click **Team rosters…** on the Raid rosters tab.

**One-time setup (each computer).** Click **Settings…** in that window, enter your name, and
choose where the team shares files:

- **A shared folder** that everyone can open (a synced Google Drive, OneDrive or Dropbox
  folder, or a network share). Everyone picks the same folder.
- **A private GitHub repository.** The person setting it up creates the repository and an
  access token and gives you a **team code**; paste it, click **Apply code**, then Save.
  Keep the code private, since it lets people read and change the team's files.

**Day to day**

- **Save proposal…** (in the editor) or **Save current schedule…** shares your roster, with an
  optional note such as "extra healer on Sunday". Saving never changes your own schedule.
- Pick the **Raid week**, select a proposal and click **Load as schedule** to work from
  someone else's roster. You don't need to enter events or build anything first. If you
  already have a roster for that week, a window shows exactly what would change first: new
  players in green, players leaving in red, moves in blue, role changes in amber and empty
  seats in purple.
- If the roster contains PUGs, they come with it and are added to your PUG list on Setup.
- **Compare rosters…** shows the differences between any two rosters without loading either.
- **Mark as final** records the roster everyone agreed on (**Clear final** withdraws it).
  Marking final does not post or export anything.
- **Archive old raids** tidies away finished weeks. Tick **Show archived** to see them
  again, and use **Restore week** to bring one back. Nothing is deleted.

Files are only ever added, never overwritten, so two officers saving at once can't damage
each other's work. Everyone edits their own copy; the window is not live co-editing.
Attendance history, player profiles and settings stay on each person's own computer.

## Your files, backups and updates

- Your saved information is in the `data` folder beside the program. **Back it up** before
  updating, and copy it into the new version's folder. Don't overwrite a newer file with an
  older one, and don't share populated profile or attendance files.
- `config/config.json` holds the raid definitions and defaults. Changes made in the Settings
  tab last for the session; edit the file to change the defaults.
- The **Settings** tab covers signup options, how long the program may think, the
  relationship setting, parse-night options and every scoring weight (click **Apply scoring
  weights** to commit changes before building).

## Questions and problems

**A player I expected isn't in a raid.** Check **Full report…**, which explains players who
missed a raid, and **Signup warnings…**. Common reasons: they didn't sign up for that raid
or night, they were already placed in another raid that night, they already have that raid
this week, or the roles they signed up for were already full.

**There's an "Incomplete — not scheduled" raid.** There aren't enough players or enough tanks,
healers or damage dealers for it. Add PUGs, use **1 additional raid**, or have more people
sign up.

**The roster wasn't what I wanted.** Drag players in the editor. The score and warnings tell
you what each change costs.

**Wrong day for a raid.** Events are placed on the day they start in the configured timezone
(America/New_York by default). A mismatch is listed under **Signup warnings…**.

**A Warcraft Logs lookup failed.** Open **View lookup errors…** for the reason. A "no
points remaining" message means the hourly allowance is used up. Try **Import characters
from raid log…** if a single character can't be found.

**"Something went wrong" appeared.** The program keeps running. The details are in
`error_log.txt` in the `data` folder; send that file to whoever looks after the program.

**The Team rosters window says a branch doesn't exist.** The branch in **Settings…** is
misspelled. Paste the team code again, or leave the branch empty.

**Windows warns about the program.** That is normal for a program that isn't code-signed.
Choose **More info**, then **Run anyway**.

**Where are the technical details?** In the developer guide, `README_DEV.md`.
