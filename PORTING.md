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
  window geometry.
- A seat's full lifecycle on a pty: the shim spawns a child, writes its screen
  to `feed.N.vt`, takes injected keys over a Unix socket, and stops verified.
  Tested with a shell child; not yet with a real vendor CLI.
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

The shell:

```sh
cd frame-rs && cargo run -- --spawn --project-root ..
```

## What is left

Ordered by what a person would hit first:

1. **Installer and first run.** `Setup.exe`, the C# launcher and the PowerShell
   setup are Windows-only. macOS needs a Rust-side first run that writes the
   machine profile (`rooms.json`, `config.json`, canon foundation) and installs
   the frame. This is now the hard blocker for seats, not a nicety: the `tsar`
   canon MCP entry is the installer's job, and without it `find_wallaby` refuses
   every Claude and Codex chair by name.
2. **Vendor seats end to end.** The pty shim has carried the real `claude` binary
   (boot, dialog, keys, statusline, a submitted turn). What is still unmeasured
   is a tool call judged by the room, and the Codex launch path end to end; some
   of its scripts are PowerShell.
3. **Notifications.** The Windows toast path (`frame/toasts.py`) needs a macOS
   replacement (UserNotifications via the Rust shell, or `osascript`).
4. **Push broker.** `pushbroker/ipc.py` uses pywin32 named pipes and Windows
   credentials. It needs a Unix socket and the macOS keychain.
5. **Chrome/layout integration.** `room/layout.py` drives a Chrome app window on
   Windows. The Rust shell replaces that surface.
6. **Test suite.** 3180 tests run on macOS with a scratch registry; about 1000
   fail, most on Windows path, case-folding and win32 assumptions in the tests
   themselves. They are the map of the remaining engine work.
