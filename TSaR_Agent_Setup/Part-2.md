# Setting up TSaR, Part 2 of 2: §9–16 (the person's canon, seeding, the host, the first room, checks)

This continues Part 1 (`Part-1.md`, §1–8) in the SAME PowerShell window, under the rules in `../TSaR_Agent_Setup.md`. Use the person's answers to Q1–Q5 from §2 and the variables you set. If that window was lost, STOP, as the rules say: a new window does not bring the variables back.

## 9. The person's universal canon (Q3)

If the person has their folder, set `$u` to it and `$docs` to their file names in boot order, and print both. A folder path may have spaces; the file names may not (letters, digits, `_`, `.`, `-`, ending `.md`). Example values:
```
$u = "$env:USERPROFILE\Her Stuff\universal"
$docs = @('House_Rules.md', 'How_We_Work.md')
$u
$docs
Get-ChildItem $u
```
If the person has none, do not skip: help them write two or three SHORT files that say something real (how they want the team to work; what "done" means; any standing rules you hear in their answers). First choose the folder and the file names, set `$u` and `$docs` (boot order, the rules file first) and print both with the same lines as above, using those new values, so step 10 never receives them unset. Then make the folder with `New-Item -ItemType Directory -Force $u | Out-Null`. Show each file's complete text and save it into `$u` only after the person approves that text. Init refuses an empty file. Touches: the files in `$u` only.

## 10. Seed the machine, then pin Codex

`room.init` needs `tzdata`, so pip comes first, and it must finish without an error before init runs. Set `$tz` to the IANA name from Q4.
```
cd C:\TSaR
python -m pip install -r requirements.txt
$tz = 'America/Los_Angeles'
$tz
python -m room.init --universal $u --universal-docs $docs --product-root C:\TSaR --time-zone $tz --bundled-room
(Get-Content "$env:LOCALAPPDATA\TSaR\machine\config.json" | ConvertFrom-Json).time_zone
(Get-Content "$env:LOCALAPPDATA\TSaR\machine\bundled_room.json" | ConvertFrom-Json).state
```
Init prints one JSON line whose `action` is `seeded`, writes exactly eight files under `%LOCALAPPDATA%\TSaR`, makes no room, and refuses by name before any write if any already exists (do not delete anything: ask the person). The zone line must echo `$tz` and the last line must be `pending`: `--bundled-room` leaves the request for the person's first room, which the host registers when step 11 first starts it. Recovery only, never part of a fresh setup: a machine that was already seeded changes its zone with `python -m room.set_zone $tz`, never a second init.
Touches, pip: `tzdata`, and on Windows `pywin32` 308 or later, go into the package folder of the Python that `python` runs (step 3's), with pip's own cache and any scripts the packages install. If the person's pip configuration sends them elsewhere, say so. pip's documentation: https://pip.pypa.io/en/stable/user_guide/#running-pip and https://pip.pypa.io/en/stable/cli/pip_install/ Touches, init: exactly these eight, under `%LOCALAPPDATA%\TSaR`: `machine\rooms.json`, `machine\canon_sources.json`, `machine\canon_floor.json`, `machine\canon_decls.json`, `machine\decls_moved`, `switchboard_secret\flags.json`, `machine\config.json` (`universal_root`, `universal_docs`, `product_root`, `time_zone`) and `machine\bundled_room.json` (`state` `pending`). Never open `switchboard_secret\` yourself.

If Q1 was yes, pin the Codex build the person just signed in to. Run it twice:
```
cd C:\TSaR
python -m room.pin_codex
python -m room.pin_codex
```
The first run prints one JSON line with `"action": "set"` and a `codex_pin` naming `exe`, `exe_sha256` and `schema_sha256`; the second must print `"action": "unchanged"`. Any `pin_codex: ...` text is never a pass: STOP and show it to the person. Two kinds:
· A refusal before the write names its cause and writes nothing: no machine config, no `codex.exe` or several, a build that won't answer `--version`, a failed schema generation, or a different pin already set. Add `--replace` only if the person says to change it.
· `wrote the pin to ... but the reader holds ...: the file may have changed` means the write happened and the read-back disagrees. The file's state is unknown: don't re-run, restart or edit anything. Show the person.
Without a pin the room runs LIMITED. A pin set after the host is running takes effect only when the Steward (TSaR's small background service that lists and starts rooms; step 11 installs it) or the room restarts.
Touches: one key, `codex_pin` (`exe`, `exe_sha256`, `schema_sha256`), in `%LOCALAPPDATA%\TSaR\machine\config.json`; every other key is kept.

## 11. Install and start the host

The first start writes the first room's files into `C:\TSaR`, so check the clone is clean before it:
```
git -C C:\TSaR status --porcelain
```
It must print nothing; anything it prints is a failed check: STOP. Then install:
```
cd C:\TSaR
python -m room.install main --start-host
```
This runs for about a minute with no output: tell the person first and do not interrupt it. It publishes the app under `%LOCALAPPDATA%\TSaR\app\<sha>`, records your Python, writes the launchers, registers the Steward task and starts it.
Touches: `%LOCALAPPDATA%\TSaR\app\` (`<sha>\`, `current.txt`, `python.txt`, `tsar_launch.exe`, `canon_stdio.py`) and the Steward's Scheduler task. Then wait for the cockpit's port, checking every 2 seconds for a minute:
```
for ($i = 0; $i -lt 30; $i++) { if ((Test-NetConnection 127.0.0.1 -Port 8780 -WarningAction SilentlyContinue).TcpTestSucceeded) { 'listening'; break }; Start-Sleep 2 }
python -m room.install --status
git -C C:\TSaR rev-parse main
```
Until a room is started the cockpit is the switchboard, on port 8780 (the Steward is on 8781). The first room gets its own page only after step 14 starts it, on the first free port above 8787 that no registered room holds: usually 8788, but read the real port off its Projects row, never assume it. `listening` must print within the minute. `--status` prints one JSON line, `{"current": {"ref": <sha>, "error": null}, "installed": [...]}`, and `current.ref` must equal the commit the last line prints. A `ref` of `null` with an `error` text means no usable version is selected: STOP and show the person the line (a `null` `ref` with a `null` `error` means no version is selected). (Running the install again would change nothing; it is not a step.) Do NOT run `python -m room.host` by hand.

On this first start the host registers the person's first room, paused (step 14). The port can answer before that is finished, so wait for the request's own state, checking every 2 seconds for a minute:
```
for ($i = 0; $i -lt 30; $i++) { $b = Get-Content "$env:LOCALAPPDATA\TSaR\machine\bundled_room.json" -Raw | ConvertFrom-Json; if ($b.state -ne 'pending') { break }; Start-Sleep 2 }
$b.state
$b.reason
```
The state must read `seeded`, with no reason. `failed` (show the person the reason) or still `pending` after the minute is a failed check: STOP. Never edit or delete that file.
Touches, registering that room: one new row in `%LOCALAPPDATA%\TSaR\machine\rooms.json`; a `TSaR` group in the machine's canon sources; the room's home `%LOCALAPPDATA%\TSaR\rooms\tsar\`, which holds its state and secrets (never open it); the five scaffold files in `C:\TSaR` that step 14 lists; and the request file, now `seeded`. It writes nothing to Claude's configuration and starts no room task, seat or AI usage: those wait for Start TSaR.

## 12. The canon tool for Claude (and Codex)

Claude only (Q1 no, LIMITED):
```
python -m room.vendor_mcp --claude --signed-in
claude mcp get tsar
```
Claude and Codex (Q1 yes, FULL): with neither flag it selects both vendors, so name them:
```
python -m room.vendor_mcp --claude --codex --signed-in
claude mcp get tsar
```
`--signed-in` is the person's word that the named tools are signed in. It never overwrites an existing `tsar` entry: a different one is refused by field name. `claude mcp get tsar` must show it connected. Check with that, not with `claude -p`: headless calls need the tool pre-allowed.
It prints one JSON line with an outcome per vendor: `written`, `unchanged` or `refused: <why>`. The vendors are handled one at a time, so a run can write Claude's entry and then refuse Codex's. If any outcome reads `refused`, STOP: show the person the whole line, and treat each vendor by its own outcome.
Touches: Claude's user-scope MCP config, only through `claude mcp add --scope user tsar` (this step never opens `~/.claude.json`; step 14's Start TSaR writes two keys there). For Codex, one `[mcp_servers.tsar]` table is appended to `config.toml` in `$env:CODEX_HOME` when that is set, else in `%USERPROFILE%\.codex`, without rewriting the person's own text.

## 13. Open the cockpit window and check the clock

The cockpit is TSaR's own window, and it is required: step 14's Start TSaR takes a click only from inside it. A page in a plain browser tab is refused with `machine request refused: ...`, and there is no browser fallback.
First wait for the setup you started in step 5, and read its result:
```
if (-not $frame.WaitForExit(600000)) { 'frame setup: still running' } else { $frame.ExitCode }
Get-Content "$env:TEMP\frame-setup.log", "$env:TEMP\frame-setup.err"
```
It passed only when the first line prints `0` and the log carries `frame setup: ready.` The other cases:
· Any other exit code, or no `ready.` line: show the person both logs, then run `& C:\TSaR\frame\setup.cmd` in this window (it is safe to re-run). Go on only when it prints `frame setup: ready.`; `frame setup: could not create the venv ...` or `frame setup: pip install failed.` is a failed check: STOP and show the person.
· `frame setup: still running` after those ten minutes: STOP and show the person both logs. Never start a second setup beside it.
· No `$frame` (this is a new window): losing the window does not show that the step 5 setup stopped. STOP: show the person both logs, and don't run `setup.cmd` until you have confirmed with them that the earlier setup has ended and agreed the remedy.

Only after `ready.`, open the window:
```
& C:\TSaR\frame\run.cmd
```
Never run it over a failed or unfinished setup: `run.cmd` only checks that the window's program exists, which it does as soon as the environment is created, with or without its packages. It starts the window and returns. Use `run.cmd`, never the window's program by hand. No window after 5 minutes is a failed check: STOP and show the person. The window opens on the switchboard's Projects page, which has no zone line yet. The person's first room is already listed there with its paused create (step 11). Nobody clicks Start TSaR yet: that is step 14.
The clock check comes after step 14, in this window: open the room's page from its Projects row (Open). It shows times in the zone the machine config names. Most times on the page carry no zone suffix; the Lists and Walk panels add the zone's name after a time (only `America/New_York` is shortened, to `ET`). Check one named time: compare the newest message time in the room's stream with `Get-Date` and the person's clock.
Touches: `C:\TSaR\frame\.venv\` (setup.cmd; git ignores it, as `frame\.gitignore` is `.venv/`, so step 14's status checks are unaffected); the window's state folder `%LOCALAPPDATA%\tsar\frame\` (window position, the page's saved workspaces, which notifications it has shown, `frame.log`); and one per-user registration, `HKCU\Software\Classes\AppUserModelId\tsar.frame`, so its notifications show as "The Rust Room". Undo that registration with `reg delete "HKCU\Software\Classes\AppUserModelId\tsar.frame" /f`.

## 14. The first room: start it on your own TSaR clone

The person's first room is the TSaR room on their own clone, not a work project: a compatibility or setup problem then shows up on a throwaway before it costs them real work. Step 11 already registered it, paused.

Before this, the person must have told you Claude Code (step 6) and, if Q1 was yes, Codex (step 7) are signed in, and step 12 must have passed. In the cockpit window (reload the page if needed), expect exactly ONE room row on `C:\TSaR` and a paused create the page labels **Start TSaR**. No row, a second row or no **Start TSaR** is a failed check: STOP. The room's seats and any AI vendor usage begin at that click and not before. Tell the person this, then have the PERSON click **Start TSaR** in the cockpit window (the row's own Start button refuses while the create is paused: use the labeled one).
Touches, from the click: Claude's per-project trust and external-import keys for `C:\TSaR` in the person's `~/.claude.json` (or the one in `CLAUDE_CONFIG_DIR` when that is set), written now and not while the create was paused; then the room's Scheduler task and everything it starts.

**Claude's external-import approval.** The room's instruction file `@import`s the person's universal canon from outside the project, and Claude Code asks once per project, at an interactive start, before it loads external imports. Tell the person to expect that one-time approval dialog for the first external `@import`. Create's trust step writes that per-project approval for `C:\TSaR` itself, so it may already be recorded, in which case the dialog won't appear. The key it writes is named by public Claude Code issue reports, not by Claude's documentation, so it is unproved. If Claude still asks, the person approves it; no walk has yet recorded where the prompt appears, so if a seat never acks its boot, look for that prompt first. Claude Code's imports: https://code.claude.com/docs/en/memory#import-additional-files

**Wait, at most 5 minutes from the click.** The room is up when its Projects row reads up with an **Open** button and, on the room's page (Open), its seats ack their boot, the lead seat first. Do not retry or click again. The Create runs about 13 steps, and a refusal at a step is named. If 5 minutes pass without all of that, show the person the Projects row's status, its time and any refusal text, and STOP.

**The team it seats.** The bundled form names no roster, so the room gets the default team: the lead seat (Claude, OC, which decides and coordinates the work) plus one each of DESK (which lands finished changes into the repository), REV (which reviews the lead seat's decisions), VAL (which approves and reports test runs) and QCA (which checks code quality), and no engineer seat (ENG, which builds changes). An ENG seat is added only on request, from the cockpit's seat form. In FULL mode the REV seat runs on Codex. In LIMITED mode it runs on Claude on another model (step 1), and the cockpit shows **Review: LIMITED**. Its id is `tsar` only because the folder is named TSaR. It is an ordinary created room: Create stamps it, and a stamped room seats its own roster.

**If the room never binds.** A room that refuses to start keeps its last refusal, and the switchboard's Projects row shows it as the boot failure, with the time it happened. That time is the last failed start, not proof about the current one. A failure before the room's own registry row resolves (registry, machine config, preflight) writes no new record. The row then shows an older dated refusal if there is one, or reads only "down" if there isn't. Recording is best effort. Show the person the text and its time.

When it is up, `git -C C:\TSaR status --porcelain` shows exactly five lines, all beginning `??`: `AGENTS.md`, `CLAUDE.md`, `canon/BOOT.md`, `canon/changelog/` and `canon/foundation/`. They are the room's own instruction stubs and are expected, not a problem; any other line, or one not beginning `??`, is a failed check: STOP.

## 15. Check it is working

In the cockpit window, in the room `tsar` (the bundled room's form carries no arc, so its id is the slug of the folder name `TSaR`, which is `tsar`; a taken id would get a `_2` suffix, which cannot happen on a fresh machine), message its lead seat: `Call mcp__room__anchor now and list each doc it serves.` It passes only if the seat's list names both `TSaR_Project_Canon.md` and `TSaR_Infrastructure.md` as well as the person's universal docs, with no error.

## 16. If something refuses, and what this does not cover

Most TSaR refusals name their cause and write nothing. Two can leave a partial or unknown effect, and for those you STOP and show the person: a `pin_codex` read-back disagreement after its write (step 10), and a `vendor_mcp` run that wrote one vendor and refused the other (step 12). The ones you may meet:
· `init: ... already exists`: the machine was seeded before. Do not delete files. Ask the person.
· A tzdata refusal: show the person, then, once they agree, run step 10's `python -m pip install -r requirements.txt`.
· A missing machine config at launch: step 10's `room.init`.
· `<rev> (REV) and <oc> (OC) both run on <model>: LIMITED review ... needs the reviewer on a different underlying model`: in LIMITED mode a review seat and the lead seat share one model. If it comes when you add or change a seat, nothing was changed: pick a different model for the review seat. If it stops the room's start, show the person; the text names where to set a different model for one of them.
· The first room's request reading `failed`: step 11, show the person its reason.
· A boot failure on the Projects row: step 14, "If the room never binds".
· `pin_codex: ...`: step 10, read the text. · `vendor_mcp` `refused: ...`: step 12. · `gh_missing`: step 8. · `gh_not_logged_in`: the person logs in to `gh`.
· A canon listing may say "MANIFEST BEHIND DISK ... Filer may be down, check §9". That "§9" belongs to the diagnostic's own document, not to step 9 here. On a new machine it is the normal state, not a failure: ignore it.

Not covered, all optional and outside a first run: the Telegram phone bridge, the push broker (pushing from inside TSaR; push to GitHub by hand until it is set up), the elevated runner, role skills, browser page tests, reboot behaviour. Relay and Telegram are off in a new room.

