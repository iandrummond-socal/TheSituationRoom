"""Spawn a Claude chair into a Windows Terminal pane. One function: `spawn_chair(spec) -> echo`.

    from room.spawn import spawn_chair, SpawnError
    echo = spawn_chair({"chair": "c1", "room_mcp": {...}, "hook_env": {...}})

cc1's `POST /api/chair/spawn` calls it; `SpawnError` maps to {error, detail} and never a 200.
🔴 NO SEAT CALLS THIS AGAINST A REAL CLAUDE. The owner's click in the cockpit does. Tests pass `launch=`.

What it does, in order: validate the spec (unknown keys refused BY NAME), write the chair's own
`--settings` and `--mcp-config` files under <chairs root>\\<chair>\\ (config.CHAIRS_ROOT), launch `wt` with the command
as SEPARATE argv elements, then wait for the shim to report in and echo what was actually done.

The chair's config is passed on its launch command and never written into any settings file Claude
already reads: a seat editing Claude's own settings is refused by the classifier as self-modification,
so per-chair config has to be the room's act at spawn.

⚠ The chair's `tsar` canon MCP entry (renamed from its legacy key, orch#96) is copied read-only from ~\\.claude.json at
spawn, so a chair without that entry boots blind: canon is reachable only through it.

Also `python room\\spawn.py statusline <out.json>`: the chair's statusLine command. It copies the
payload Claude hands it on stdin to <out.json>, which is how the room reads per-chair usage for free
(canon/evidence/statusline_usage_schema_2.1.278.md).
"""
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit

if __package__:
    from . import chair_env, cli_path, config, preview_setup
else:            # run as a script (the chair's statusline command), where the repo root is not on sys.path
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
    from room import cli_path, config, preview_setup

if __package__ in (None, ""):          # run as a script for the statusline: no room imports needed then
    stamp = None
else:
    from room.writes import stamp     # the one WH-clock formatter; relay.py parses its format

ROOM = pathlib.Path(__file__).resolve().parent
CHAIRS = config.CHAIRS_ROOT          # beside the repo, not in it (oc _366): one owner for where chairs live
SHIM = ROOM / "shim.py"
HOOK_PRE = ROOM / "hook_pretooluse.py"
HOOK_POST = ROOM / "hook_posttooluse.py"
HOOK_PROMPT = ROOM / "hook_prompt.py"          # UserPromptSubmit: the typed wake carries its mail (room/batches.py)
HOOK_STOP = ROOM / "hook_stop.py"              # Stop: a clean end of turn acks the batch it carried
HOOK_STREAMRX = ROOM / "hook_streamrx.py"      # a stream chair's UserPromptSubmit receipt (Wake C): the prompt's sha256 on stderr
WT_WINDOW = "room"
HOOK_TIMEOUT = 300                      # the hook returns its own decision before this; a timeout fails OPEN
REPORT_TIMEOUT = 15.0
# The chair's permission mode, named in its argv (oc, 07:48, corrected 07:55). One of the values 2.1.278's
# `claude --help` lists: acceptEdits, auto, bypassPermissions, manual, dontAsk, plan. `dontAsk`: the room's PreToolUse
# hook is the only authority, no classifier sits on top of it, and anything that would still PROMPT is denied instead.
# That last part is why it is not `manual` since the chair runs the owner's setup (room:4918): a settings `ask` rule (the
# project's `git push --force`) is evaluated AFTER the room allows, and in `manual` it put a prompt in a pane nobody
# watches (cxc2 room:5282 Q2). dontAsk closes every ask rule, today's and any added later, with no matcher of ours.
PERMISSION_MODE = "dontAsk"
# A chair runs THE OWNER'S SETUP: their user and project settings, hooks (Fable, review_gate and the rest), skills, slash
# commands, auto-memory and the CLAUDE.md chain all load (oc room:4918). Until 9-24 the launch carried
# `--setting-sources local --disable-slash-commands` on a misreading of "zero vestiges of today's harness"
# (Coding_Harness_Canon §2.2), which is about the room's CODE, not the seats' setup. The owner, 9-24 (room:4929):
#   "It was meant to be STANDALONE CODE.  That does NOT MEAN that I wanted all of my preferences/claude code
#    preferences wiped.  It meant that I didn't want THIS CODE DEVELOPMENT PROJECT to rely on PREEXISTING CODE ON MY PC."
# The room stays the approval authority: its `--settings` is a flag source, so its hooks run beside his and its keys
# (statusLine, env, remote control) outrank his user ones, and its PreToolUse deny is final whatever a user rule allows.
# Still the room's, on purpose: `--strict-mcp-config` (a chair's MCP servers are room and the librarian only), and
# `--chrome` (oc#17), whose calls the room's rules send up the ladder.
# The room's common chair text, the same file a Codex chair gets as developerInstructions: appended to Claude's
# own system prompt, never in its place. 2.1.280 records the prompt on a conversation's first request and a
# resume sends that record as-is, so passing it on a resume changes nothing until the session is fresh.
CHAIR_TEXT = ROOM / "chair_instructions.md"

SPEC_KEYS = ("chair", "room_mcp", "hook_env", "resume", "workspace", "generation", "window", "autocompact",
             "remote_control", "terminal", "model", "desk", "remote_name", "mods", "mail", "stream", "chrome", "lean", "agent") + config.LAUNCH_PERMISSIONS
MAILS = ("hook", "native")      # a chair's mail mode for ONE launch: the same snapshot writes its env, its hooks and its echo
# The one mod a seat's `mods` flag loads (mods pilot, oc g182): a fixed folder in the repo, never a path the flag names.
MODS_DIR = ROOM / "mods" / "room-receipts"
# The model the chair runs, REQUIRED (oc#40 slice 1): the room names it (RoomConfig.model_of, via the adapter) and
# spawn refuses a launch without one, so a chair never inherits whatever a settings file says (owner room:5288). The
# grammar only keeps the id one plain argv word; which ids exist is the catalog's word, checked at boot.
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,63}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
# config.AUTOCOMPACT_GRAMMAR, the one room.toml validates; spawn re-checks the seam. A literal, not an import: this file
# also runs as a bare script (statusline), where `from . import config` fails. test_autocompact pins it to config.
AUTOCOMPACT_RE = re.compile(r"^[1-9][0-9]{0,3}k$")
# The session's name (`-n`), which the owner's Remote Control list shows: the seat label and generation, ENG_cc1.g30.
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class SpawnError(Exception):
    """A named refusal or failure. `detail` is what the cockpit shows the owner."""

    def __init__(self, detail, echo=None):
        super().__init__(detail)
        self.detail = detail
        self.echo = echo or {}


def _loopback(url):
    try:
        u = urlsplit(url)
        return u.scheme == "http" and u.hostname == "127.0.0.1" and u.port is not None and not u.username and not u.password
    except ValueError:
        return False


def validate(spec):
    """The spec, checked. Every refusal names the key and what was wrong with it."""
    if not isinstance(spec, dict):
        raise SpawnError("spawn spec must be a JSON object")
    unknown = sorted(set(spec) - set(SPEC_KEYS))
    if unknown:
        raise SpawnError(f"spawn does not handle {unknown}; it accepts {list(SPEC_KEYS)}")
    chair = spec.get("chair")
    if not isinstance(chair, str) or not TOKEN_RE.fullmatch(chair):
        raise SpawnError(f"chair must be a token like c1, got {chair!r}")
    mcp = spec.get("room_mcp")
    if not isinstance(mcp, dict) or not isinstance(mcp.get("url"), str) or not _loopback(mcp["url"]):
        raise SpawnError(f"room_mcp.url must be http://127.0.0.1:<port>/…, got {mcp!r}")
    extra = sorted(set(mcp) - {"url"})
    if extra:           # S3b: `headers` is gone on purpose. The chair's MCP is the stdio shim, whose credential is hook_env, never a file
        raise SpawnError(f"room_mcp does not handle {extra}")
    env = spec.get("hook_env", {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise SpawnError("hook_env must map strings to strings")
    resume = spec.get("resume")
    if resume is not None and (not isinstance(resume, str) or not UUID_RE.fullmatch(resume)):
        raise SpawnError(f"resume must be a session uuid, got {resume!r}")
    ws = spec.get("workspace")
    if ws is not None and (not isinstance(ws, str) or not os.path.isabs(ws)):
        raise SpawnError(f"workspace must be an absolute path, got {ws!r}")
    g = spec.get("generation")
    if g is not None and (type(g) is not int or g < 1):
        raise SpawnError(f"generation must be an integer >= 1 (the room's seating decides it), got {g!r}")
    w = spec.get("window")
    if w is not None and (not isinstance(w, str) or not TOKEN_RE.fullmatch(w)):
        raise SpawnError(f"window must be a WT window name like room or room-2, got {w!r}")
    ac = spec.get("autocompact")
    if ac is not None and (not isinstance(ac, str) or not AUTOCOMPACT_RE.fullmatch(ac)):
        raise SpawnError(f"autocompact must be \"<n>k\" (the caller derives it), got {ac!r}")
    rc = spec.get("remote_control")
    if rc is not None and type(rc) is not bool:
        raise SpawnError(f"remote_control must be true or false, got {rc!r}")
    mods = spec.get("mods")
    if mods is not None and type(mods) is not bool:
        raise SpawnError(f"mods must be true or false (the room-receipts mod), got {mods!r}")
    mail = spec.get("mail", "hook")
    if mail not in MAILS:
        raise SpawnError(f"mail must be one of {list(MAILS)}, got {mail!r}")
    if mail == "native" and spec.get("mods") is not True:
        raise SpawnError("mail native needs mods: the mod is the transport, and a chair without it would get no mail")
    st = spec.get("stream")
    if st is not None and type(st) is not bool:
        raise SpawnError(f"stream must be true or false (a daemon-owned stream-json process, Wake C), got {st!r}")
    if st and (mail == "native" or spec.get("terminal")):
        raise SpawnError("a stream chair has no pane and takes its mail by hook: native mail and a terminal need the pane")
    rn = spec.get("remote_name")
    if rn is not None and (not isinstance(rn, str) or not REMOTE_NAME_RE.fullmatch(rn)):
        raise SpawnError(f"remote_name must be 1-64 of [A-Za-z0-9_.-] (the seat label and generation), got {rn!r}")
    if "chrome" in spec and type(spec["chrome"]) is not bool:
        raise SpawnError(f"chrome must be true or false (Claude in Chrome for this launch; omitted is on), got {spec['chrome']!r}")
    for field, what in (("lean", "the room's launch policy: a lean tool list; omitted is no policy file"),
                        ("agent", "the Agent tool for this launch, read only under a lean policy; omitted is off")):
        if field in spec and type(spec[field]) is not bool:
            raise SpawnError(f"{field} must be true or false ({what}), got {spec[field]!r}")
    d = spec.get("desk")
    if d is not None and type(d) is not bool:
        raise SpawnError(f"desk must be true or false (the chair holds DESK), got {d!r}")
    for permission in config.LAUNCH_PERMISSIONS:
        value = spec.get(permission)
        if value is not None and type(value) is not bool:
            raise SpawnError(f"{permission} must be true or false, got {value!r}")
    t = spec.get("terminal")
    if t is not None and type(t) is not bool:
        raise SpawnError(f"terminal must be true or false (a WT pane for this one spawn), got {t!r}")
    model = spec.get("model")
    if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
        raise SpawnError(f"model must be the chair's model id (the room names it; a launch never inherits one), "
                         f"got {model!r}")
    return spec


# The ONE owner of the occupant formats (occ `_75` #1): build and parse them here, never by hand elsewhere.
def key(chair, generation):
    """`c1.g7`: a generation's key, which names its credential, pipe, files and process. No generation: the bare
    chair, from before generations. The chair stays `c1` for everything else."""
    return chair if generation is None else f"{chair}.g{int(generation)}"


def parse(k):
    """`c1.g7` -> ("c1", 7); a bare `c1` -> ("c1", None). A chair name has no dot (TOKEN_RE), so this is exact."""
    chair, sep, g = k.rpartition(".g")
    return (chair, int(g)) if sep and g.isdigit() else (k, None)


def prev(chair):
    """`c1.prev`: the address of a chair's predecessor while it holds the handoff lease."""
    return f"{chair}.prev"


def chair_of(address):
    """The chair an occupant address names: `c1` and `c1.prev` are both c1's. A chair name has no dot (TOKEN_RE)."""
    return address.partition(".")[0]


def handle_of(row, chairs=None):
    """A seating row -> the runtime handle the adapter's verbs take. A row from before generations has none: it maps
    to today's flat dir, with no recorded process identity (so `shim.stop` refuses it by name)."""
    if row.get("runtime"):
        return row["runtime"]
    chair = row["chair"]
    return {"key": chair, "dir": str(pathlib.Path(chairs or CHAIRS) / chair), "generation": None}


def find_wallaby():
    """The canon MCP's entry (key `tsar`), copied READ-ONLY from the user-level config. Nothing is written back.
    ⚠ Canon's only path: a chair without it boots blind."""
    path = pathlib.Path.home() / ".claude.json"
    try:
        entry = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}).get("tsar")
    except (OSError, ValueError) as e:
        raise SpawnError(f"cannot read the canon MCP entry from {path}: {e}") from e
    if not isinstance(entry, dict) or not entry.get("command"):
        # The entry is the installer's job, and on macOS the installer does not exist yet: say the route, not just the gap,
        # so a seat refused here has one next step instead of a dead end (measured 12-8 on a clone with no install root).
        raise SpawnError(f"no user-level 'tsar' MCP server in {path}; a chair would boot without canon. Write it with "
                         "`python -m room.vendor_mcp --claude --signed-in` (add `--codex` for Codex); from a clone that "
                         "needs --python <interpreter> --forwarder <canon_stdio.py>, because the install root macOS never "
                         "created is where vendor_mcp looks for both")
    return entry


def chair_files(chair, cdir, room_mcp, hook_env, wallaby, python, hooks=(HOOK_PRE, HOOK_POST), remote_control=False,
                desk=False, edit_skills=False, configs=False, use_disk=False, mail="hook", stream=False):
    """Write settings.json and mcp.json. Returns {settings, mcp_config, status}: status.json is NOT
    written here, the chair's statusline writes it once Claude draws its prompt, past the trust dialog
    and before any turn (adapter.readiness reads it as that sign). Both config files are
    passed BY PATH on the launch command: `wt` splits its argv on `;`, and inline JSON is one quoting
    slip from a second command."""
    cdir.mkdir(parents=True, exist_ok=True)
    status = cdir / "status.json"
    q = lambda p: f'"{p}"'
    hook = lambda script: {"type": "command", "command": f"{q(python)} {q(script)}", "timeout": HOOK_TIMEOUT}
    settings = {
        "statusLine": {"type": "command", "command": f"{q(python)} {q(ROOM / 'spawn.py')} statusline {q(status)}"},
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook(hooks[0])]}],
                  "PostToolUse": [{"matcher": "*", "hooks": [hook(hooks[1])]}],
                  "UserPromptSubmit": [{"hooks": [hook(HOOK_PROMPT)]}], "Stop": [{"hooks": [hook(HOOK_STOP)]}]},
        "env": {**hook_env, "ROOM_CHAIR_DIR": str(cdir)},   # the PostToolUse hook keeps its stamp here
        # Auto-memory is the owner's (their setting, default on): a chair in tsar reads the seats' shared MEMORY.md like any seat.
        # Remote Control only where room.toml says `remote_control = true` (oc#18, owner room:5324: OC from their phone).
        # Every other chair registers no bridge (measured 9-23: none for a fresh spawn with both keys off). These are
        # flag-source keys, so they outrank his user `remoteControlAtStartup: true` either way.
        "remoteControlAtStartup": bool(remote_control),
        "disableRemoteControl": not remote_control,
    }
    if stream:
        # Wake C: room/stream.py matches each submitted message to its UserPromptSubmit by this hook's stderr line.
        settings["hooks"]["UserPromptSubmit"].append({"hooks": [hook(HOOK_STREAMRX)]})
    if mail == "native":
        # The mod pulls this chair's mail, so the two mail hooks would be a second path and are not written; Pre and Post
        # stay (they judge and count every tool call). The mod switches on only where ROOM_NATIVE says so. The same `mail`
        # value is the launch's echo, which native.hello reads: no other source decides the mode.
        settings["env"]["ROOM_NATIVE"] = "1"
        del settings["hooks"]["UserPromptSubmit"], settings["hooks"]["Stop"]
    if remote_control:
        # PushNotification skips a phone push while the terminal looks in use, and the room's typed wakes are keyboard
        # input, so a woken chair never paged the owner (cc1 room:144854, oc room:144968).
        settings["env"]["CLAUDE_CODE_DISABLE_NOTIFICATION_PRESENCE_CHECK"] = "1"
    if use_disk:
        # This broadens Claude's own filesystem scope at the next spawn. The room hook still judges every write,
        # including secret and config fences, and a revoke takes effect at the next call (oc g94 room:81811).
        settings["permissions"] = {"additionalDirectories": [DISK_ROOT]}
    elif desk or edit_skills or configs:
        # These are only launch access. The room hook still decides each edit and keeps the secret/config fences.
        dirs = [str(d) for d in config.DESK_DIRS] if desk or edit_skills else []
        if configs:
            dirs += [str(pathlib.Path.home() / ".claude"), str(pathlib.Path.home() / ".codex")]
        settings["permissions"] = {"additionalDirectories": dirs}
    # S3b: the room's MCP is a stdio shim that proves the room before the bearer goes (room/chair_mcp.py). It reads ROOM_URL, ROOM_ID,
    # ROOM_CHAIR and ROOM_CHAIR_TOKEN from the settings `env` above (measured to reach a stdio child, P36-11 D); mcp.json holds no token.
    mcp = {"mcpServers": {"room": {"type": "stdio", "command": python, "args": [str(ROOM / "chair_mcp.py")]},
                          "tsar": wallaby}}
    files = {"settings": cdir / "settings.json", "mcp_config": cdir / "mcp.json", "status": status}
    files["settings"].write_text(json.dumps(settings, indent=1), encoding="utf-8")
    files["mcp_config"].write_text(json.dumps(mcp, indent=1), encoding="utf-8")
    return files


# Chairs without Windows Terminal (oc room:1522, piece 2 of `_scratch\plans\cc5_nowt_plan.md`). True launches the shim
# DETACHED with no console (`shim --headless`): its screen is the feed the daemon serves, and nothing opens on the owner's
# desktop. False is the WT pane. Since oc#16 b2 (P5-7, oc room:26960) it is True: the page draws the feed (the Screen
# view), and a chair that never boots is caught by occupancy's one "has not booted after 5m; open Screen" alarm. A spawn
# whose spec says `terminal: true` still gets a WT pane, for that one spawn only (the owner's diagnostic; never persisted).
HEADLESS = True
HEADLESS_SIZE = "120x40"
# The widest grant `use_disk` makes: the whole filesystem, spelled the way this platform's Claude reads it. A macOS
# chair handed "C:/" gets a directory that does not exist and no grant at all.
DISK_ROOT = "C:/" if sys.platform == "win32" else "/"
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000


SESSION_NAME_MAX = 129      # a remote name (<=64) + "." + a room id (<=64); an application ceiling, not a measured vendor cap


def _session_name(name, room):
    """Claude's `-n` for a launch: the display name, qualified `.<room id>` so two rooms' sessions never read alike in
    the owner's session list. A room id has no dot (registry.ID), so the suffix splits exactly. Refused, never truncated."""
    if room is None:
        return name
    from room import registry        # lazily: this module also runs as a script for the statusline
    if not registry.ID.fullmatch(room):
        raise SpawnError(f"room id {room!r} is not a room id: no session name for it")
    qualified = f"{name}.{room}"
    if len(qualified) > SESSION_NAME_MAX or not re.fullmatch(r"[A-Za-z0-9_.-]+", qualified):
        raise SpawnError(f"session name {qualified!r} must be 1-{SESSION_NAME_MAX} of [A-Za-z0-9_.-]")
    return qualified


# Every chair launch disallows AskUserQuestion. A room whose launch policy is lean (launch_policy.toml, RoomConfig.lean_of)
# also drops the tools no chair there uses, so their schemas never load into its context, and Agent unless the chair holds ENG
# (RoomConfig.agent_of). SendMessage stays: it is the cross-room route.
DISALLOWED = "AskUserQuestion"
LEAN_DISALLOWED = "Artifact,Workflow,ReportFindings,ScheduleWakeup,SendFeedback"


def disallowed(lean, agent):
    """The one --disallowedTools value: AskUserQuestion alone unless the room is lean."""
    return DISALLOWED if not lean else f"{DISALLOWED},{LEAN_DISALLOWED}" + ("" if agent else ",Agent")


def _tools_echo(spec):
    """What this launch disallowed and where that came from: the room's launch policy file when the spec names a policy
    (`lean` present, true or false), else the default."""
    return {"disallowed": disallowed(spec.get("lean", False), spec.get("agent", False)),
            "tools_policy": "launch_policy" if "lean" in spec else "default"}


def vendor_argv(claude, session_id, resume, files, key, model, remote_name=None, autocompact=None, mods=False, *, room=None,
                chrome=True, lean=False, agent=False):
    """Claude's own command line for a chair, the one list a pane (inside the shim) and a stream chair (Wake C) share,
    so the owner's setup, the room's settings and MCP, and the chair text load the same way in both. `model` is required:
    no launch goes out without the model the room named. `room` (the daemon's room id) suffixes the session name.
    `chrome` False launches without Claude in Chrome (an owner seat without the Browser grant). `lean` is the room's launch
    policy: off, the disallow list is AskUserQuestion alone whatever `agent` says; on, `agent` True keeps the Agent tool (an ENG chair)."""
    if not model:
        raise SpawnError("no model: the room names every chair's model (RoomConfig.model_of); none was given")
    return [claude, *(["--resume", session_id] if resume else ["--session-id", session_id]),
            "-n", _session_name(remote_name or key, room),
            "--model", model,                         # the room names it; no settings file decides it (room:5288)
            "--permission-mode", PERMISSION_MODE,
            "--settings", str(files["settings"]),
            "--mcp-config", str(files["mcp_config"]), "--strict-mcp-config",
            # oc#17: Claude in Chrome, named explicitly (2.1.283 has it on by default, and strict MCP does not drop it).
            # No allowedTools entry: every browser call is an ask (rules.toml "browser").
            "--chrome" if chrome else "--no-chrome",
            "--disallowedTools", disallowed(lean, agent),
            "--allowedTools", "mcp__room__*",
            "--append-system-prompt-file", str(CHAIR_TEXT),
            *(["--autocompact", autocompact] if autocompact else []),
            *(["--plugin-dir", str(MODS_DIR)] if mods else [])]


# Wake C: the flags that make `claude` a stream-json process the daemon owns, instead of a pane. Hook events ride the
# stream (the receipt reads them); --verbose is what stream-json output requires.
STREAM_FLAGS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-hook-events")


def build_argv(chair, cdir, workspace, files, session_id, resume, claude, python, nonce, key=None, window=WT_WINDOW,
               headless=False, autocompact=None, model=None, remote_name=None, mods=False, *, room=None, chrome=True,
               lean=False, agent=False):
    """The launch command, one argv element per argument. Never a joined string: `wt` takes a joined
    command as ONE program name and the pane fails with 0x80070002. `key` is the generation's runtime key
    (`c1.g7`): it names the tab and the shim's pipe, so two occupants of one chair never share one, and the session
    unless `remote_name` (the seat label, ENG_cc1.g7) names it for the owner's Remote Control list.
    `headless`: the shim itself, run directly with no terminal around it (`_launch_headless`). `model`: the spec's,
    required: no launch goes out without the model the room named. `room` (the room id) qualifies the shim's pipe so
    two rooms seating one chair name on one box never share it; None leaves the shim on its legacy name."""
    vendor = vendor_argv(claude, session_id, resume, files, key or chair, model, remote_name, autocompact, mods, room=room,
                         chrome=chrome, lean=lean, agent=agent)
    return shim_command(chair, cdir, workspace, vendor, nonce, python, key, window, headless, room)


def shim_command(chair, cdir, workspace, vendor, nonce, python, key=None, window=WT_WINDOW, headless=False, room=None):
    """The shim's own launch command around a READY vendor argv (`vendor`, one element per argument): build_argv's Claude half and a
    Codex pane's (room/codex_spawn.py) share it, so the shim's flags, pipe name and wt form have one writer."""
    key = key or chair
    if room is not None:
        from room import shim            # lazily, as _shim_stop does: this module also runs as a script for the statusline
        pipe = ["--pipe", shim.pipe_name(key, room)]
    else:
        pipe = []
    shim_args = ["--chair", chair, *(["--key", key] if key != chair else []), *pipe,
                 "--dir", str(cdir), "--nonce", nonce, "--cwd", str(workspace), "--", *vendor]
    if headless:
        return [python, str(SHIM), "--headless", "--size", HEADLESS_SIZE, *shim_args]
    title = f"room {chair}" if key == chair else f"room {chair} g{parse(key)[1]}"
    argv = ["wt.exe", "-w", window, "new-tab", "--title", title, "-d", str(workspace), "--", python, str(SHIM), *shim_args]
    bad = [a for a in argv if ";" in a]
    if bad:
        raise SpawnError(f"an argument carries ';', which wt treats as a new command: {bad}")
    return argv


def _launch(argv):
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def _launch_headless(argv, err_path, env=None):
    """The shim with no console, no window and no pipes back to the daemon: its only channels are its named pipe and its
    files, so the daemon ending never reaches it through a closed handle (the Codex app-server dies exactly that way).
    Anything it prints before its own error handling runs lands in `err_path`. `env` (a Codex pane's whole child environment,
    room/codex_spawn.py) is the shim's, and the shim hands it on to its vendor child; None is the daemon's, as every Claude
    launch is. -> the Popen (the room keeps the shim's identity from its report, not this object)."""
    with open(err_path, "ab") as err:
        if sys.platform != "win32":
            # POSIX has no creationflags: a new session detaches the shim the same way.
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=err, stderr=err, close_fds=True, env=env,
                                    start_new_session=True)
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=err, stderr=err, close_fds=True, env=env,
                                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW)


def wait_report(report_path, nonce, timeout):
    """The shim's own report, or None. Only a report carrying THIS spawn's nonce counts."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = json.loads(report_path.read_text(encoding="utf-8"))
            if r.get("nonce") == nonce:
                return r
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    return None


REAP_GRACE_S = 180.0


def _runtime(report, rkey, generation, cdir, orphan=False):
    """The handle `shim.stop` takes, from the shim's own report. `pipe` is the name the shim says it bound; a report with
    none (a shim older than room-qualified names) leaves the handle without one, which means the legacy name.
    `orphan` (R13a): the report was found on disk by the orphan sweep, not tied to a launch by its nonce, so shim.stop
    never force-ends the pid it names: only the shim's own authenticated pipe may stop it."""
    return {"key": rkey, "generation": generation, "dir": str(cdir),
            "shim": {"pid": report["shim_pid"], "created": report.get("shim_created")},
            "child": {"pid": report.get("child_pid"), "created": report.get("child_created")},
            **({"pipe": report["pipe"]} if "pipe" in report else {}), **({"orphan": True} if orphan else {})}


def _shim_stop(runtime):
    from room import shim            # lazily: this module also runs as a script for the statusline
    return shim.stop(runtime)


def reap_late(report_path, nonce, rkey, generation, cdir, grace=REAP_GRACE_S, stop=None):
    """A shim that reports in AFTER the deadline is an orphan: a live vendor session nobody holds, its credential already
    revoked (9-23, oc _560: cc6's g1 and g2 came up at 66 s and 43 s and ran unowned). Watch for its report a while
    longer and stop exactly the pane it names. -> the watcher thread."""
    def watch():
        report = wait_report(report_path, nonce, grace)
        if report is None or report.get("exit_code") is not None:
            return
        try:
            (stop or _shim_stop)(_runtime(report, rkey, generation, cdir))
            print(f"spawn: reaped {rkey}, which reported in after its deadline", file=sys.stderr)
        except Exception as e:                                  # a reap that fails says so; it never raises into the room
            print(f"spawn: could NOT reap {rkey} (reported in after its deadline): {e}", file=sys.stderr)
    t = threading.Thread(target=watch, name=f"reap-{rkey}", daemon=True)
    t.start()
    return t


def spawn_chair(spec, *, launch=None, claude=None, python=None, wallaby=None, chairs=None,
                hooks=(HOOK_PRE, HOOK_POST), report_timeout=REPORT_TIMEOUT, reap_grace=REAP_GRACE_S, reap_stop=None,
                headless=None, trust=None):
    """Spawn or resume one chair. Returns the echo; raises SpawnError, never returns a partial success.

    Keyword arguments exist for tests: `launch(argv)` replaces the real process launch, `headless` overrides HEADLESS,
    `trust(workspace, chairs) -> word` replaces the folder-trust write (a stubbed launch without one writes none, so no test reaches the
    real ~/.claude.json), and the rest replace lookups that would otherwise read this box.
    """
    headless = HEADLESS if headless is None else headless
    validate(spec)
    if spec.get("terminal"):
        headless = False                      # The owner's diagnostic: a WT pane for THIS spawn (oc#16 b2); nothing is stored
    # 🔴 A stubbed launch writing under the real chairs root rotates a live chair's inject.key, and that
    # pane can never be driven again. Tests pass their own root; anything else is refused by name.
    if launch is not None:
        root = pathlib.Path(chairs).resolve() if chairs else None
        if root is None or root == CHAIRS.resolve():
            raise SpawnError("a stubbed launch must pass its own chairs= root: on the real one it would rotate a live chair's inject.key")
        ws = spec.get("workspace")
        if ws and root not in pathlib.Path(ws).resolve().parents:
            raise SpawnError(f"a stubbed launch keeps its workspace under its own root {root}, not {ws}")
    # 🔴 A hook the settings name but the disk lacks would run, and fail, on EVERY tool call the chair
    # makes. Refuse by name before anything is written or launched, so the button can never launch
    # a chair like that, whatever order the hooks land in.
    missing = [str(h) for h in hooks if not pathlib.Path(h).is_file()]
    if missing:
        raise SpawnError(f"hook missing: {', '.join(missing)}")
    chair, resume, generation = spec["chair"], spec.get("resume"), spec.get("generation")
    rkey = key(chair, generation)
    home = pathlib.Path(chairs or CHAIRS) / chair
    # A generation's own files (settings, MCP config, inject.key, shim.json, status.json, the hook's stamp) live in
    # g<N>\, so a successor never rotates its predecessor's key or overwrites its report. The workspace is shared.
    cdir = home / f"g{generation}" if generation else home
    workspace = pathlib.Path(spec.get("workspace") or home / "work")
    claude = claude or cli_path.find("claude")
    if not claude:
        raise SpawnError("no 'claude' on PATH or in %USERPROFILE%\\.local\\bin for the daemon's user")
    python = python or sys.executable
    wallaby = wallaby if wallaby is not None else find_wallaby()

    workspace.mkdir(parents=True, exist_ok=True)
    # P19-27: Claude reads its trust file at its own start, so a folder it has never opened is trusted before the pane opens, or the pane
    # waits at the dialog. Never blocks the launch; the echo carries the word only. A stubbed launch writes none unless a `trust` is passed.
    trusted = None
    if launch is None or trust is not None:
        from room import seat_trust
        trusted = (trust or seat_trust.seat_trust)(workspace, pathlib.Path(chairs or CHAIRS))
    launch_scopes = {name: spec.get(name, False) for name in config.LAUNCH_PERMISSIONS}
    mail = spec.get("mail", "hook")
    files = chair_files(chair, cdir, spec["room_mcp"], _hook_env(spec, claude), wallaby, python, hooks,
                        spec.get("remote_control", False), spec.get("desk", False), mail=mail, **launch_scopes)
    # A fresh injection key per spawn: a pane from an earlier spawn can never be driven by this one.
    (cdir / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")
    session_id = resume or str(uuid.uuid4())
    nonce = secrets.token_hex(8)
    # A restored layout puts the chair back in the WT window it was saved in (room.layout); else the room's window.
    # A headless chair has no window: a layout's window is accepted, ignored, and the echo says so (oc _675 P2).
    window = None if headless else spec.get("window") or WT_WINDOW
    argv = build_argv(chair, cdir, workspace, files, session_id, resume, claude, python, nonce, rkey, window, headless,
                      spec.get("autocompact"), spec["model"], spec.get("remote_name"), spec.get("mods", False),
                      room=config.PROJECT, chrome=spec.get("chrome", True), lean=spec.get("lean", False),
                      agent=spec.get("agent", False))
    report_path = cdir / "shim.json"
    report_path.unlink(missing_ok=True)
    err_path = cdir / "shim.err"

    # `model` is the one the launch named: Claude takes --model as given, so this is the occupant's effective model
    echo = {"chair": chair, "action": "resume" if resume else "spawn", "session_id": session_id, "model": spec["model"],
            "argv": argv, "files": {k: str(v) for k, v in files.items()}, "wt_window": window, "headless": headless,
            "workspace": str(workspace), "pid": None, "child_pid": None, "at": stamp(), "generation": generation,
            **({"mail": mail} if mail != "hook" else {}),      # no key is the hook, as every launch before native was
            **({"trust": trusted} if trusted else {}),
            **_tools_echo(spec)}
    if headless and spec.get("window"):
        echo["window_ignored"] = spec["window"]
    if launch is None:
        # A chair's vendor process never inherits the daemon's API keys unless the machine config permits it (room.chair_env).
        launch = (lambda a: _launch_headless(a, err_path, env=chair_env.child_env())) if headless else _launch
    try:
        launch(argv)
    except OSError as e:
        raise SpawnError(f"could not start {'the shim' if headless else 'wt.exe'}: {e}", echo) from e
    report = wait_report(report_path, nonce, report_timeout)
    if report is None:
        reap_late(report_path, nonce, rkey, generation, cdir, reap_grace, reap_stop)
        where = f"see {err_path}" if headless else f"look at the '{window}' Terminal window, which shows why"
        raise SpawnError(f"{'the shim' if headless else 'wt'} was launched but the shim never reported in within "
                         f"{report_timeout:g}s; {where}", echo)
    if report.get("error"):
        # A headless shim has nobody to print to: its failure is its report (piece 1), so it fails the spawn at once.
        raise SpawnError(f"the shim failed before its vendor ran: {report['error']}", echo)
    if report.get("exit_code") is not None:
        raise SpawnError(f"the vendor exited at once with code {report['exit_code']}", echo)
    echo.update(pid=report["shim_pid"], child_pid=report["child_pid"])
    # The handle the room keeps (OccupantRef.handle, beside session_id in seating) and every lane-T verb takes.
    # Opaque to the room; (pid, created) is the identity `shim.stop` checks before it trusts a pid.
    echo["runtime"] = _runtime(report, rkey, generation, cdir)
    return echo


def _hook_env(spec, claude):
    """The chair's hook_env, plus the update pin when `claude` is the recorded preview exe (preview_setup.VENDOR_ENV). hook_env becomes the `env` of the
    chair's own generated settings, which the vendor process reads at start, so both launch paths (the shim's and the stream's) deliver it to the actual
    process; the user's settings and the daemon's environment are untouched, and any other exe gets the spec's hook_env as it was."""
    return {**spec.get("hook_env", {}), **(preview_setup.pinned_vars(claude) or {})}


def stream_launch(spec, *, claude=None, python=None, wallaby=None, chairs=None, hooks=(HOOK_PRE, HOOK_POST)):
    """Wake C: everything a daemon-owned `claude -p` stream-json chair needs, with nothing started. The pane's spawn_chair
    is untouched (it is the rollback), and this reuses its pieces: validate, chair_files, vendor_argv. -> {argv, cwd, env,
    session_id, cdir, echo}; raises SpawnError. The caller (room/stream.py) starts the process and owns its pipes."""
    validate(spec)
    missing = [str(h) for h in (*hooks, HOOK_STREAMRX) if not pathlib.Path(h).is_file()]
    if missing:
        raise SpawnError(f"hook missing: {', '.join(missing)}")
    chair, resume, generation = spec["chair"], spec.get("resume"), spec.get("generation")
    rkey = key(chair, generation)
    home = pathlib.Path(chairs or CHAIRS) / chair
    cdir = home / f"g{generation}" if generation else home
    workspace = pathlib.Path(spec.get("workspace") or home / "work")
    claude = claude or cli_path.find("claude")
    if not claude:
        raise SpawnError("no 'claude' on PATH or in %USERPROFILE%\\.local\\bin for the daemon's user")
    wallaby = wallaby if wallaby is not None else find_wallaby()
    workspace.mkdir(parents=True, exist_ok=True)
    launch_scopes = {name: spec.get(name, False) for name in config.LAUNCH_PERMISSIONS}
    files = chair_files(chair, cdir, spec["room_mcp"], _hook_env(spec, claude), wallaby, python or sys.executable, hooks,
                        spec.get("remote_control", False), spec.get("desk", False), stream=True, **launch_scopes)
    session_id = resume or str(uuid.uuid4())
    argv = [*vendor_argv(claude, session_id, resume, files, rkey, spec["model"], spec.get("remote_name"),
                         spec.get("autocompact"), spec.get("mods", False), room=config.PROJECT,
                         chrome=spec.get("chrome", True), lean=spec.get("lean", False),
                         agent=spec.get("agent", False)), *STREAM_FLAGS]
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_CHILD_SESSION"}
    env["CLAUDE_CODE_FORCE_SESSION_PERSISTENCE"] = "1"     # -p writes no transcript otherwise, and the tile reads it
    echo = {"chair": chair, "action": "resume" if resume else "spawn", "session_id": session_id, "model": spec["model"],
            "argv": argv, "files": {k: str(v) for k, v in files.items()}, "host": "stream", "workspace": str(workspace),
            "pid": None, "at": stamp(), "generation": generation, **_tools_echo(spec)}
    return {"argv": argv, "cwd": str(workspace), "env": env, "session_id": session_id, "cdir": cdir, "echo": echo}


def statusline(out_path):
    """The chair's statusLine: copy Claude's payload to <out_path>, print one short line for the bar."""
    raw = sys.stdin.read()
    out = pathlib.Path(out_path)
    try:
        data = json.loads(raw)
    except ValueError:
        print("room: statusline payload was not JSON")
        return 0
    data["_room_read_at"] = time.time()
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, out)
    ctx = (data.get("context_window") or {}).get("used_percentage")
    print(f"room {out.parent.name}" + (f" · ctx {ctx:.0f}%" if isinstance(ctx, (int, float)) else ""))
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "statusline":
        sys.exit(statusline(sys.argv[2]))
    print("usage: spawn.py statusline <out.json>   (spawn_chair is called by the daemon, never from here)")
    sys.exit(2)
