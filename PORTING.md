# PORTING: Windows to macOS

The Windows app is a Python room daemon plus a static web cockpit, hosted in a
pywebview/WebView2 window (`frame/`), started by a C# launcher and a PowerShell
setup. There is no Electron in it.

The macOS port keeps the room engine and the web cockpit, replaces the window
shell with a Rust one (`frame-rs/`), and replaces the Windows-only runtime
pieces with POSIX equivalents.

## What runs on macOS now

Verified on this machine (macOS 27.2, Python 3.15, Rust 1.100):

- `python -m room --room tsar` boots and serves the cockpit at
  `http://127.0.0.1:8787/` (HTTP 200, `/api/rooms` 200).
- `frame-rs` builds and runs: a `wry`/`tao` webview window around the room URL,
  a menu-bar icon, a global hotkey (Ctrl+Alt+R), hide-on-close, and remembered
  window geometry. On a machine with no profile and no cockpit answering, it
  offers the first run as three dialogs (set up now?, which seats, your rules folder or a
  starter) and runs the command itself, printing the outcome; `--check-setup` prints
  `set up` / `not set up` and `--check-notify` what a notification would say.
  `--spawn` starts the room the registry registers for this clone (the row whose
  `project_dir` matches, else the only row, else `tsar`), not a hardcoded id.
- A seat's full lifecycle on a pty: the shim spawns a child, writes its screen
  to `feed.N.vt`, takes injected keys over a Unix socket, and stops verified.
  Carried the real `claude` binary: boot, trust dialog answered by keys,
  statusline, a submitted turn.
- First run (`python -m room.firstrun`): the interpreter file, a canon forwarder,
  the switchboard's canon flag, the switchboard itself, and the `tsar` entry in
  both vendor configs — proved by the switchboard answering `initialize` as `tsar`.
- A seated Claude chair (`vali`): generation 4 booted and read 5 canon files
  through its PreToolUse hook, a Write allowed with the file on disk, and a
  secrets write escalated rather than made.
- A real Codex seat (`revw`): generation 3 up on `/opt/homebrew/bin/codex` 0.172.0,
  boot read of 5 canon files, a shell command through its approval path, a turn
  completed, and headroom read from its own rollout (23,220 of 475,000).
- An OpenCode Go seat end to end through the running room: spawned on
  `opencode-go/deepseek-v4.1-flash` over `opencode acp`, its boot reads judged
  and allowed by the room's rules, a Write judged, allowed and on disk, a denied
  Write leaving no file, and the wake/deliver path carrying the owner's message.

## OpenCode Go as a third vendor

| File | Change |
|---|---|
| `room/acp.py` | New. Agent Client Protocol client: JSON-RPC over stdio, sessions, model selection, prompts with streamed updates, deferred answers for held approvals, cancellation. |
| `room/opencode.py` | New. The ACP seat adapter: starts `opencode acp`, opens a session, sets the model, queues prompts, and turns every permission question into a room judgment. |
| `room/models.py` | Registers `opencode` with `opencode-go/subq-savant-1.4-free` (4MiB window, measured), `opencode-go/deepseek-v4.1-flash`, `opencode-go/iceman-contributor-free`. |
| `room/runtime.py` | A chair whose vendor is `opencode` gets the ACP adapter, wired to the same `judge` Codex uses. |
| `room/context.py` | An ACP seat's headroom comes from its own usage update, never a Claude transcript. |
| `room/roomconfig.py`, `room/machine_config.py` | The `go` seat tag, and `opencode` accepted in the vendor choice. |

The bridge: the seat is started with `OPENCODE_CONFIG_CONTENT` setting every
permission to `ask`, so the agent asks before each tool. `room_tool` maps the ACP
call onto the names `rules.toml` already knows, and the answer is the room's
(`allow` runs it once, `deny` rejects, an escalation is held until someone
rules). A judge that cannot answer denies.

## Receipts

The claims above, with the command and what it printed. Machine: macOS 27.2,
Python 3.15.2, Rust 1.100.1, `opencode` on PATH.

Room serves the cockpit:

```sh
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8787/      # 200
```

ACP against the real binary (probe script, one turn):

```text
session/new → ses_..., configOptions[model] with every installed model
session/set_config_option {configId: "model", value: "opencode-go/subq-savant-1.4-free"} → currentValue set
session/prompt "Reply with exactly one word: pong"
  ← agent_message_chunk "pong"
  ← result {stopReason: "end_turn", usage: {totalTokens: 11113, ...}}
```

A seat's tools judged by the room, through the running room's own ladder
(`/api/say` to the chair, then the room's event stream):

```text
orch: Read allow at L1. a booting chair reads its own canon manifest's files (oc#49)
orch: Write allow at L1. no rule asks about this call (oc#267, owner 10-7)
orch: turn 2 ended (end_turn)
$ cat .../chairs/orch/work/allowed.txt
ok
```

The deny path, same route with the room's cap rule in force:

```text
Write: deny at L1. ROOM: the room has ended this OC generation's work: hand off now...
$ ls .../chairs/orch/work/refused.txt      # absent
```

Headroom from the seat's own usage, not a Claude transcript:

```text
{"used": 158864, "window": null, "pct": null, "source": "acp usage",
 "why": "opencode-go/deepseek-v4.1-flash has no published window"}
{"used": 21912, "window": 4194304, "pct": 0.5, "source": "acp usage"}
```

Tests (scratch profile, `ROOM_REGISTRY`/`ROOM_HOME` pointed at it):

```sh
python3 -m unittest room.tests.test_acp room.tests.test_opencode \
  room.tests.test_context room.tests.test_migrate room.tests.test_models \
  room.tests.test_seatreg
# Ran 244 tests … FAILED (failures=1)
```

The one failure is `test_seatreg.Changes.test_the_no_restart_pin`, which asserts a
Windows path shape (`resolve.chair_work` on `a/b.py` with `/` separators). It fails
on macOS before any of this work and is part of the remaining Windows assumptions,
not of the bridge.

## A real vendor seat on the pty

The shim's POSIX pane had only ever carried a shell child. It has now carried the real
`claude` binary (Claude Code 2.1.332, Opus 5.5) from a clone with no install:

| Step | Evidence |
|---|---|
| boot | `feed.0.vt` holds Claude's own trust dialog, drawn at 120x40 in the pty |
| keys | `shim.keys("\x1b[B")` then `"\r"` selects "Yes, I trust this folder"; the pane redraws its prompt, named `probe.tsar` |
| statusline | `status.json` carries the session id the launch named and `context_window_size: 1000000` |
| typing | `shim.inject(...)` submits the line; the pane runs its UserPromptSubmit hooks and starts the turn |

The turn stopped at the account, not at the port: *"You've hit your 5-hour limit · resets
1:20am"*. The transport had done its part. No tool call is measured for this vendor yet,
because the limit is what the PreToolUse hook waits behind.

What the probe exposed, all fixed in this commit:

- `room/feed.py` opened a feed segment through `msvcrt`, so the Screen view could not read a
  pane's screen on macOS at all. POSIX opens plainly, which is already the contract: unlink
  drops the name and a reader keeps its file.
- `spawn.chair_files` gave `use_disk` the literal `C:/`, so a macOS chair asked for a
  directory that does not exist. `spawn.DISK_ROOT` is the platform's root.
- A chair with no user-level `tsar` canon entry was refused with no route. The refusal now
  names `room.vendor_mcp`, and says that from a clone it needs `--python` and `--forwarder`
  because the install root it reads does not exist on macOS.

And the gap it measures: macOS still has no installer, so nothing writes the `tsar` entry
`find_wallaby` requires, and `room.vendor_mcp` cannot find the interpreter or the forwarder
it wants. **A Claude or Codex seat cannot be seated on a fresh Mac until that exists** — it
is the first-run work below, now measured rather than assumed.

## First run (`room/firstrun.py`)

`python -m room.firstrun` is the macOS first run. Six steps, each idempotent, each printed:

| Step | What it writes | Where |
|---|---|---|
| profile | room.init's seven files, plus the bundled-room trigger with `--bundled-room` | `<data>/TSaR/machine/` |
| interpreter | `python.txt` | `<data>/TSaR/app/python.txt` |
| forwarder | `canon_stdio.py`, importing this clone by absolute path | `<data>/TSaR/app/canon_stdio.py` |
| canon flag | `{"canon": true}`, merged into the owner's flags | `<data>/TSaR/switchboard_secret/flags.json` |
| switchboard | a macOS login agent (`room.launchd`), loaded now and kept alive; `--no-login-agent` starts it detached | `~/Library/LaunchAgents/com.tsar.switchboard.plist` |
| vendor entries | `tsar` for Claude (through its CLI) and Codex (append-only); OpenCode needs none (its seat supplies its own MCP servers) | the person's own configs |

`--vendors` takes `claude`, `codex`, `opencode` or any combination. An OpenCode-only machine writes no
vendor entry at all and is asked for no sign-in: that seat is handed its MCP servers directly
(`room.opencode.mcp_servers`), canon included, so a person with no Claude or Codex account can run the
product on OpenCode Go alone.

The shell's startup surface is an in-app form asking the two things it cannot answer for a person:
which seats (Claude, Codex, OpenCode Go) and where their universal docs are — a folder it scans for
`.md` files, or a starter it writes for them. It runs the command and shows the outcome in the page.
The tray's "First run…" item keeps the AppleScript dialog path, and a terminal run still asks the same
questions on stdin.

Step 0 is `room.init` and only runs on a machine that has no profile; it needs the person's own
universal docs (`--universal`, `--universal-docs`), because init authors none. With
`--bundled-room` it also writes the product's own room trigger, so the switchboard registers one
room on this clone (paused, as the product intends). In a terminal with no docs given, it asks
for the folder and the names — which is what the shell's "Set up" opens a Terminal for.

It refuses rather than guesses: a `python.txt` naming another interpreter, a forwarder that is
not the clone's, a flags file it cannot trust, a half-seeded machine, or a canon route that does
not answer all stop it before any vendor write. The canon proof happens **before** the entries,
so a broken switchboard never leaves a vendor pointing at nothing.

`firstrun` imports only what can load with no profile (`room.init`, `room.flags`, `room.install`,
`room.vendor_mcp`). `resolve` and `spawn` both import `room.config`, which binds `ROOM_HOME` from
a registry row — a first run that cannot start until the thing it creates exists is not a first
run, so the secret folder is spelled there (a test pins it to `resolve`'s) and the detach is four
lines (spawn's own, repeated).

Receipts, on this machine:

```text
$ python3 -m room.firstrun --dry-run        # the plan, no writes
{"app_root": "~/Library/Application Support/TSaR/app", "python": "written",
 "forwarder": "written", "canon_flag": "written", "switchboard": "not started (dry run)"}

$ python3 -m room.firstrun --yes
{"canon": "tsar", "canon_flag": "written", "forwarder": "written", "python": "written",
 "switchboard": "started", "vendors": {"claude": "written", "codex": "written"}}

$ python3 -m room.firstrun --yes           # the second run changes nothing
{"canon": "tsar", "canon_flag": "unchanged", "forwarder": "unchanged", "python": "unchanged",
 "switchboard": "started", "vendors": {"claude": "unchanged", "codex": "unchanged"}}
```

Asked at a real terminal, on a machine with nothing, it walks the person through the one thing
it cannot know:

```text
This machine has no profile yet. room.init needs your own universal docs (the rules file a chair is
given, in your words) and authors none of them.

Folder holding them: /tmp/promptprobe/universal
File names in it, space separated (for example RULES.md): RULES.md
{"profile": "seeded", "python": "written", "forwarder": "written", "canon": "tsar",
 "codex_pin": "pinned 0.172.0", "switchboard": "started",
 "vendors": {"claude": "written", "codex": "written"}}
```

`claude mcp get tsar` then shows `Type: stdio`, `Command: <python>`, and the forwarder; the
Codex table reads `[mcp_servers.tsar]` with the same pair. `canon: "tsar"` is the switchboard's
own `initialize` answer, read back by `firstrun` rather than assumed.

### From nothing: a fresh clone and a fresh machine

A copy of the clone with its own `HOME`, data dir and switchboard port, run once:

```text
$ HOME=/tmp/clonehome LOCALAPPDATA=/tmp/clonemachine/data SWITCHBOARD_PORT=8791 \
  python3 -m room.firstrun --yes --bundled-room --repo /tmp/cloneprobe \
      --universal /tmp/clonemachine/universal --universal-docs RULES.md
{"profile": "seeded", "python": "written", "forwarder": "written", "canon_flag": "unchanged",
 "switchboard": "started", "canon": "tsar",
 "vendors": {"claude": "written", "codex": "written"}}
```

The switchboard then registered the product's room on that clone, paused:

```json
"cloneprobe": {"display_name": "TSaR", "project_dir": "/tmp/cloneprobe", "port": 8788,
               "room_home": "/tmp/clonemachine/data/TSaR/rooms/cloneprobe",
               "canon_foundation": "/tmp/cloneprobe/canon/foundation"}
```

and the room boots and serves from nothing:

```text
$ python3 -m room --room cloneprobe
boot 3fa34223f077 +0.137s: serve_forever committed
$ curl -o /dev/null -w '%{http_code}' http://127.0.0.1:8788/     # 200
```

Two defects this exposed, both fixed:

- `room/firstrun.py` could not be **imported** on a bare machine at all (`resolve`/`spawn` import
  `room.config`, which needs the registry first run creates). It imports only profile-free modules
  now, and a test imports it in a subprocess with an empty `LOCALAPPDATA`.
- `python -m room.switchboard` refused on a machine whose registry has no rows (`room 'tsar' has no
  row`), because `config` binds `ROOM_HOME` at import. `firstrun` starts it with the dev room's
  default home when no row exists, and leaves `ROOM_HOME` alone once one does.

### The bundled alpha app

`frame-rs/bundle.sh` builds `dist/<arch>/The Rust Room.app`, which is self-contained: the shell, a
standalone CPython (found with `PYTHON_RUNTIME`, `--python` or `uv python find 3.13`) under
`Contents/Resources/python`, and `room/`, `web/` and `pushbroker/` under
`Contents/Resources/room-src`. The launcher passes `--project-root` and `--python` into those
paths and adds the usual Homebrew and `~/.local/bin` folders to `PATH`, so a Finder launch
needs no checkout and no Python on the machine. The owner's `canon/` and profiles are not
copied.

One app per architecture (`--arch arm64|x86_64`), each with a matching runtime, so a download
carries only what its Mac can run: about 98 MB arm64 and 89 MB Intel on disk (36 MB and 31 MB
zipped), against roughly 170 MB for a universal app. `uv` only fetches runtimes for its own
host, so a cross build needs `--python` pointing at a standalone runtime of that architecture.

It is ad-hoc signed, not notarized: a quarantined copy meets Gatekeeper and must be
right-clicked open (or de-quarantined). `frame-rs/ALPHA.md` is the note to hand a tester,
including the uninstall.

To distribute without that dance, `bundle.sh --sign "Developer ID Application: ..."
--notarize <keychain-profile>` signs every Mach-O in the Python runtime with the hardened
runtime and `frame-rs/entitlements.plist`, signs the bundle, submits it with
`notarytool --wait`, and staples the ticket. It needs an Apple developer certificate and
a stored notary profile (`xcrun notarytool store-credentials`), so the signed path is
written but cannot be exercised on this machine. One open doubt: the bundle's main
executable is the `launch` shell script, and notarization may reject a non-Mach-O one;
moving the launcher defaults into `frame-rs` would settle it.

### The switchboard after a reboot

`room.launchd` is the macOS counterpart of the product's Windows task: a `LaunchAgents` plist that
runs `python -m room.switchboard` at login and keeps it alive. First run installs and loads it;
`python -m room.launchd status|install|uninstall` is the same thing by hand.

```text
$ python3 -m room.launchd install
{"path": "~/Library/LaunchAgents/com.tsar.switchboard.plist", "wrote": true, "loaded": "loaded"}
$ python3 -m room.launchd status
{"installed": true, "loaded": true, "detail": "pid = 12580"}
$ kill 12580; sleep 6; python3 -m room.launchd status
{"installed": true, "loaded": true, "detail": "pid = 12622"}      # KeepAlive brought it back
```

The plist carries only the profile's own variables (`ROOM_HOME`, `ROOM_REGISTRY`,
`ROOM_MACHINE_CONFIG`, `ROOM_ID`, `SWITCHBOARD_PORT`) plus `PATH` and `PYTHONPATH`: a plist is a
readable file, so the daemon's whole environment — tokens included — never goes in it. A plist
that exists without `room.launchd`'s marker is someone else's and is refused, never overwritten.

### The push broker and client after a reboot

The same helper runs the push pair as two more login agents. `tools/push_broker_admin.py install`
writes `~/Library/LaunchAgents/com.tsar.push-broker.plist` and `com.tsar.push-client.plist`
(`python -m pushbroker.service run broker|client` from the private runtime tree) and loads
them; `start`, `stop`, `status` and `uninstall` map to `launchctl kickstart -k`, `bootout`,
`print` and `bootout` plus the plist deletion.

There are no per-service accounts on macOS as there are on Windows: both agents run as the
logged-in user, and the client socket accepts that user's uid, which is the value
`room_user_sid` holds. Data is under `~/Library/Application Support/TSaRPush`; the sockets are
under `~/Library/Application Support/TSaR/machine/push`. The install tree is this user's,
mode 0700 for directories and 0600 for files, which is the simpler POSIX form of the Windows
DACL checks. The account and operator verbs (`account`, `bot`, `migrate`, `reset-room`, `set-registry`,
`move-registry`, `set-room-user`, `refs`) now work on macOS too: file owner and mode
(0700/0600) stand in for the Windows DACL handles. `update` and `inventory` work there
too: the app tree is a private tree swapped in by rename (with the prior tree kept), and
the registration check reads the stable shape of the launchd plists rather than the SCM.

Secrets at rest: on macOS the machine-client bearer credential and the Telegram bot token
are not written into the JSON configs. `pushbroker.keychain` stores them in the login
Keychain (`security`, service `com.tsar.pushbroker`), and the configs hold a
`keychain:<service>:<account>` reference. The service resolves references at startup and
refuses to start if one cannot be read. Items are created with `-A`, because a launchd agent
has nobody to answer a Keychain prompt; that is the same exposure as the 0600 file it
replaces (any process running as this user), plus encryption at rest and the Keychain's
lock. The secret is written through `security -i`'s stdin, never argv. Windows, and a host
without a Keychain, keep the values inline. The broker's SSH account keys stay files:
ssh reads them from disk.

### A seat the room judges

With the entry in place, the Claude chair `vali` seats through the room's own route and the
room judges its tools. From the room's event stream, verbatim:

```text
say booted tsar 5 e63f2878e6e94b21...
system vali generation 4 booted tsar: 5 files read (manifest e63f2878e6e94b21); its mail is released
say vali (VAL) booted, posture read, inbox empty; standing by for test requests.
```

Five canon reads, each one through the chair's `PreToolUse` hook. That hook denies on every
failure (an unreachable room, a 4xx, an unreadable answer), so five reads that happened are
five answers the room gave. Then a typed turn:

```text
say Create a file named firstrun.txt ... containing the word ok ...
system typing the wake into vali → wake typed into vali → delivered 1 to vali via batch → batch_acked vali
$ cat .../chairs/vali/work/firstrun.txt
ok
```

Asked to write inside a secrets folder, the chair did not make the call: it named the rule
(writes outside its tree go to @OC, secrets are the owner's), escalated with a room ref, and
waited. That is the ladder working from the seat's side; the room-side deny is the OpenCode
seat's measured receipt, above.

First run also exposed two spellings that disagreed:

- `resolve._product_dirs` put `~/AppData/Local/TSaR` **first** on macOS, so first run wrote
  `switchboard_secret` there while `room.install` used `~/Library/Application Support/TSaR`.
  POSIX now canonicalizes to the platform data dir; `canon_trust.directory()` was the second
  hardcoded copy of the same spelling and follows it.
- `install.read_python` demanded a `C:\` drive path, so a `python.txt` naming
  `/opt/homebrew/...` was refused as "not an absolute path". It takes this platform's
  absolute spelling now.

### A Codex seat

The Codex chairs (a different vendor seam: the app-server, not a pane) had never run here,
because a Codex seat boots only a *pinned* build. `python -m room.pin_codex` refused to find
one — it looked for `codex.exe` under `npm root -g\@openai`, the Windows shape. It takes the
build on PATH first now, which on macOS is the npm link.

```text
$ python3 -m room.pin_codex
{"action": "set", "version": "0.172.0", "codex_pin": {"exe": "/opt/homebrew/bin/codex", ...}}

system revw generation 3 is up on /opt/homebrew/bin/codex
system revw generation 3 booted tsar: 5 files read (manifest 9aea5a7f36ef0000); its mail is released
say    Boot acknowledgment accepted by the room. Canon and reviewer posture read; inbox and directive boards are empty.
say    /bin/zsh -lc 'cat .../room/postures/reviewer.md'
system revw turn completed (completed)
```

and its headroom comes from the seat's own rollout, not a Claude transcript:

```json
{"used": 23220, "window": 475000, "pct": 4.9, "source": "rollout"}
```

The one defect that stopped it was Windows-shaped identity: the app-server ledger read
`proc._handle`, which POSIX `Popen` does not have, so a healthy app-server was stopped as
"its identity could not be recorded". It records `proc.pid` on POSIX and the handle on
Windows (`shim.created_at` takes each).

First run pins the build too, when a Codex CLI is installed and no pin is set: an unpinned
machine can seat no Codex at all.

### Two errors on the cockpit screen (12-9)

**The transcript panel.** The Orchestrator seat showed `TRANSCRIPT UNREADABLE FOR SES_DA4198…`. Two
defects, both fixed:

- the route matched a session id by exact case, and an OpenCode session is base62
  (`ses_…ByjyZCa5hIGo`) while the cockpit asked for it lower-cased, so the room answered "no roster
  row" for its own chair. Session ids match without regard to case now.
- the route then looked for a Claude transcript file, which an OpenCode seat never has. It answers
  200 with `lines: []` and a `note` — "an OpenCode seat streams its conversation; there is no
  transcript file to read" — and the panel prints that in the lane's empty state instead of a red
  error.

Measured: the exact URL from the screenshot now answers
`200 {"lines": [], "note": "an OpenCode seat streams its conversation; …"}`, and a Claude chair
still goes to its own transcript path.

**The phases banner.** `phases unreadable: refused: phase import is absent; current OC must import
the reviewed source` is the room's designed refusal, unchanged since the port: this room has no
imported phase source, and the owner chose to leave it. The OC chair imports the reviewed manifest
when there is one.

### Notifications

The shell now notifies when the room needs the owner: a **Desk ask** (the first open item, with who
asked) and a seat's **`say to=desktop`**. A phase passing is not a notification — it is on the board
the moment the window is looked at, and the board does not page anyone.

No new dependency: a thirty-line HTTP/1.1 GET over loopback (the room's own token from
`<room_home>/state/room.token`), `osascript -e 'display notification'` for the toast, and
`<data>/TSaR/frame/notified.json` to remember what has been shown. The first poll of a fresh
install records and says nothing, so opening the app never empties a backlog of toasts at you.

`--check-notify` prints what a notification would say, without sending one:

```text
$ frame-rs --check-notify
{"after":0,"asks":[["room:2357","revw asks: Is the notification pipeline working?"]],"notices":[]}
```

The room is found through the machine registry (`product_root` → row → `room_home`); a scratch or
hand-run profile sets `ROOM_HOME` instead, which the shell reads first. Measured here: the poller
saw that ask and recorded it in `notified.json` within one cycle.

### The Codex gate, closed

The app-server thread ran `sandbox: read-only` with `approvalPolicy: on-request`, so Codex ran anything
that fit its sandbox without asking anyone. A seated chair read the switchboard's own flags file and
the room was never called (`approval_calls` held no row).

The owner chose the strict setting. The thread now runs `approvalPolicy: untrusted`, the room's
ladder answers before a command runs, and the same probe is refused:

```text
say  Run this exact shell command ...: cat "<data>/TSaR/switchboard_secret/flags.json"
say  ROOM DENIED the call in item exec-d3be7a63-... It was declined, not approved, and it did not run.
     ROOM: a room secret; no chair reads it (p3 §4.4).
$ sqlite3 room.db "select count(*) from approval_calls;"     # 2: the boot's calls and this one
```

An ordinary `ls` in the seat's own workspace still runs without an ask, and its boot read of the five
canon files is unchanged, so the setting costs an ask per *untrusted* call, not per call.

### A seat never spends on a key nobody chose

A daemon started from a shell that exports `ANTHROPIC_API_KEY` handed it to every chair, and Claude's
own first-run dialog then offered to spend on it — a different auth and billing path from the person's
subscription. `room.chair_env` removes `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `OPENAI_API_KEY`,
`OPENAI_BASE_URL` and `OPENAI_ORG_ID` from a Claude or Codex chair's environment unless the machine
config says `chair_api_key: true` (read per launch; a present value must be a real boolean, and an
unreadable config refuses rather than allowing). OpenCode seats are not filtered: the person picked
that vendor, and its provider credentials are its own config's business.

Along the same line, an OpenCode seat now reads canon. It used to get only the room's MCP servers, so
it booted blind the way a Claude chair without the `tsar` entry would. `room.opencode.canon_server`
gives it the product's own forwarder (`<app>/canon_stdio.py`, published by first run), which also
means an OpenCode-only machine needs no Claude config at all; the person's `tsar` entry is the
fallback.

## The portability layer

| File | Change |
|---|---|
| `room/filelock.py` | New. `msvcrt.locking` on Windows, `fcntl.flock` on POSIX, same retry window. |
| `room/userdirs.py` | New. On macOS/Linux binds `LOCALAPPDATA` once to the platform data dir, so the product's existing `%LOCALAPPDATA%\TSaR` layout keeps one spelling. |
| `room/__init__.py` | Calls the binding before any store reads it. |
| `room/shim.py` | POSIX pane runtime: pty and Unix socket instead of ConPTY and named pipes; `free_ram` from `vm_stat`/`meminfo`; `created_at`, `alive`, `end_by_identity` on pids. The Windows code is untouched and still selected on `win32`. |
| `room/spawn.py` | `_launch_headless` uses `start_new_session` on POSIX instead of Windows creation flags. |
| `room/rules.py` | `_spell` accepts POSIX absolute paths, so `@ROOT@` rules match on macOS. |
| `room/machine_config.py` | Path keys are checked with the running platform's path type, not `PureWindowsPath`. |
| `room/cli_path.py` | The native Claude fallback is `claude`, not `claude.exe`, off Windows. |

## How to run it

Once, on a machine that has never run the product:

```sh
python3 -m room.firstrun --dry-run     # what it would write
python3 -m room.firstrun --yes --bundled-room \
    --universal <your rules folder> --universal-docs RULES.md
```

`--bundled-room` registers the product's own room on this clone (paused); drop it and create
your first room from the cockpit instead.

The room needs a machine profile. For a scratch profile:

```sh
mkdir -p /tmp/tsarport/home
# rooms.json, config.json and canon_foundation as in the normal machine layout,
# then:
ROOM_REGISTRY=/tmp/tsarport/rooms.json \
ROOM_HOME=/tmp/tsarport/home \
ROOM_MACHINE_CONFIG=/tmp/tsarport/config.json \
python3 -m room --room tsar
```

The shell, as an app (what a person double-clicks):

```sh
frame-rs/bundle.sh                 # -> frame-rs/dist/The Rust Room.app
open "frame-rs/dist/The Rust Room.app"
```

The bundle carries a generated icon (`make-icon.py`, stdlib only), an `Info.plist`, a launcher that
passes `--spawn`, and an ad-hoc signature so this machine runs what it built. Finder starts an app in
`/`, so the shell takes its project root from the machine profile's `product_root` when no
`--project-root` is given, and `--spawn` does not start a room when the cockpit already answers.

From a terminal, unchanged:

```sh
cd frame-rs && cargo run -- --spawn --project-root ..
```

## What is left

Ordered by what a person would hit first:

1. **The rest of first run.** `room/firstrun.py` does all of it on a bare machine: the profile
   (room.init), the interpreter file, the canon forwarder, the canon flag, the switchboard
   (as a launchd login agent), the product's own room trigger, and both vendor entries —
   verified by a fresh clone booting and serving. The shell offers it as an in-app form at
   startup (and a dialog from the tray) when no profile exists and no cockpit answers.
2. **Vendor seats end to end.** Claude and Codex both seat on macOS and their boot
   reads are judged by the room; a Claude Write lands under the room's rules and a
   Codex turn completes. Still unmeasured: a room-side *deny* reaching a Claude or
   Codex call (each vendor's model declined on its own before calling), and the
   Codex pane path (`codex_spawn.py`), which no seat uses.
3. **Notifications.** Done in the Rust shell: `frame-rs` posts macOS
   notifications with `osascript` for Desk asks and `say to=desktop`, and polls
   `/api/notices`. The Windows toast path (`frame/toasts.py`) is untouched.
4. **Push broker.** The IPC transport (Unix sockets), the launchd service install, the
   account/operator commands, Keychain-backed secret storage and the app-tree
   `update`/`inventory` are ported. See "The push broker and client after a reboot".
5. **Chrome/layout integration.** `room/layout.py` drives a Chrome app window on
   Windows. The Rust shell replaces that surface.
6. **The cockpit terminal on macOS.** Ported. The terminal routes require a
   frame-owned peer. On Windows that is WebView2 process ancestry; on macOS the
   socket belongs to the `com.apple.WebKit.Networking` helper (found with `lsof`),
   whose *responsible process* the OS records as the app that owns the web view.
   `room/peer.py` reads that responsible pid and requires it to be the frame that
   started the room (the room is the frame's child), so a room started any other way
   has no frame to prove and refuses. The responsible-process lookup is a private
   Apple API with no public equivalent; it is resolved at call time and an absent or
   failed one refuses. Do not remove the gate: without the peer proof any local
   process could fetch the terminal page and its token from `localhost`.
7. **Test suite.** The whole suite runs on macOS with a scratch registry: 9606
   tests, 0 failures, 0 errors, 188 skipped (measured 12-10). The skips are the
   Windows-subject modules (the walk job, the launcher exe, pywin32 names) and
   platform-specific fixtures. Run
   `ROOM_MACHINE_CONFIG=... ROOM_REGISTRY=... ROOM_HOME=... python3 -m unittest discover -s room/tests -t .`
   with port 8787 free.
