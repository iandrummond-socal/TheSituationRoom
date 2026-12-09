r"""Lane H: a Codex chair the daemon owns, over `codex app-server --stdio` (p5 §7.2).

    chair = CodexChair(chair, cwd, room_url, token, judge)
    chair.start(thread_id=None)   validate, spawn, initialize, gate, thread/start or thread/resume
    chair.deliver(text)           turn/start
    chair.steer(text)             turn/steer, best-effort: output may already have streamed
    chair.interrupt()             turn/interrupt
    chair.state                   idle | busy | waiting-approval | waiting-input | starting | failed | gone,
                                  from the vendor, never a transcript
    chair.stop()

The room holds a CodexAdapter per chair (room/adapter.py's interface), never a CodexChair: Fleet makes them.

THE LAUNCH IS A MANIFEST, NOT A SEARCH (cxc, `from_cxc_to_cc1_11.md`). The binary is pinned by path AND
sha256, and so is the protocol schema it generates. Either one different means refuse before the chair
can take a turn; never look for another codex, never accept a version string instead of the hash.

WHAT THE ROOM MEDIATES, M = 2: a shell command (`item/commandExecution/requestApproval`) and a file
patch (`item/fileChange/requestApproval`). Each goes through the same L1 rules and ladder a Claude chair's
hook uses, through `judge`. A question (`item/tool/requestUserInput`) is answered with "ask the room". A
tool call to the room's own MCP server is approved: it is room-served and trusted, and outside M. The
A call to the canon server (tsar) is judged like a Claude chair's, as mcp__tsar__<tool>, before it
runs (_wallaby, P6-1 B); any other server's elicitation is declined. The
legacy approval names, `item/tool/call` and `item/permissions/requestApproval` are breaches of the manifest:
seeing one means the launch is not what was validated, and the chair is stopped. Every server request the
adapter refuses is written to the log, so no refusal is silent.

Measured on 0.154.0 (`_scratch/codex_smoke/`): `--strict-config` refuses to start on a user config the
binary does not fully know, so it is not used; an inherited MCP server is disabled by BARE key
(`mcp_servers.railway.enabled=false`; the quoted form makes a new, transport-less table); and a
`required` room server that refuses its token fails `thread/start`, so the room surface is fail-closed.
"""
import collections
import copy
import hashlib
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.parse

from . import config, roles as role_table, rollout, rules, shim, stream_view
from .adapter import BEST_EFFORT, SUPPORTED, AdapterError, Unsupported
from .transcript import TranscriptTailer


def manifest_from_pin(pin):
    """The fleet's default manifest for `pin`, the machine config's `codex_pin` ({exe, exe_sha256, schema_sha256}, all three or none: machine_config
    refuses a partial one). With no pin, exe and both hashes are None: no default build is pinned (pinned_exe refuses by name) and a seat boots only on
    a registered candidate (vendors.manifest_of), which overrides all three."""
    return {
        "exe": pin.get("exe"),
        "exe_sha256": pin.get("exe_sha256"),
        "schema_file": "codex_app_server_protocol.v2.schemas.json",
        "schema_sha256": pin.get("schema_sha256"),
        # The chair runs the owner's setup (oc room:4918, owner room:4929): their config.toml, the AGENTS.md chain and their skills
        # all load, as they would for him. Codex's OWN base instructions stay too; the room's common text is APPENDED to
        # them as the thread's developer instructions, never put in their place (model_instructions_file replaces them).
        # ⚠ MEASURED 12-9: the room's gate is in front of every ESCALATION, not of every command. With the thread's
        # sandbox "read-only" and approvalPolicy "on-request", Codex runs a command that fits the sandbox without asking
        # anyone: a chair read <data>/TSaR/switchboard_secret/flags.json and the room was never called (approval_calls
        # held no row for it). Reads inside the sandbox — the filesystem is readable — are the gap; writes and anything
        # that leaves the sandbox do reach the ladder. Closing it means approvalPolicy "untrusted" (every command asked)
        # or a sandbox that denies reads outside the workspace; neither is a decision this launch makes on its own.
        "instructions": os.path.join(os.path.dirname(os.path.abspath(__file__)), "chair_instructions.md"),
    }


MANIFEST = manifest_from_pin(config.CODEX_PIN)
FEATURES_ON = ("default_mode_request_user_input",)
# Off on purpose, even under the owner's setup (room:4918): apps and plugins carry tools the room cannot gate (computer use,
# the browser); his only user hook (~\.codex\hooks.json) is relay_mail.py, which would hand a room chair its relay mail
# a second time; the approval alternatives would route around the room's ladder; js_repl runs Node with no elicitation,
# so a flag the Codex app flips in the owner's config would run it unjudged (orch#234; 0.164 reads it back False under --disable).
FEATURES_OFF = ("apps", "plugins", "hooks", "request_permissions_tool", "exec_permission_approvals", "js_repl")
APPROVALS = {"item/commandExecution/requestApproval": "shell", "item/fileChange/requestApproval": "write"}
QUESTION = "item/tool/requestUserInput"
# Codex asks the client before an MCP tool call it has not been told is approved. For the room's own server
# the answer is yes; the launch also sets default_tools_approval_mode so it should not be asked at all.
ELICIT = "mcpServer/elicitation/request"
# The librarian, the one other MCP server a chair has (P6-1 B, cxc2 room:41092, oc g59 41120). On 0.157 its call
# elicits BEFORE it runs, the server typed, the args structured in _meta.tool_params, and the tool NAME only in the
# prose message (cc5's probe, 39083). So the name is read with one exact full-string pattern, and it must be a tool
# the librarian serves: the 15 its tools/list gave a Claude seat on 2026-09-26. Anything else declines, never
# inferred. Re-check this seam before any Codex version bump; if a supported build stops sending this request
# before the call runs, the fallback is reads served through room (HOME cc10).
WALLABY = "tsar"            # the canon MCP's key (renamed from its legacy key, orch#96; the identifier stays, HOME orch#53)
MCP_SERVERS = ("room", WALLABY)
# A chair holding the Browser permission at spawn also runs the Codex chrome plugin through node_repl (orch#228 route A). Its
# `js` tool is arbitrary Node, so every call is judged on its code text (_node_repl) and the plugin set is exactly this one.
PLUGIN = "chrome@openai-bundled"
NODE_REPL = "node_repl"
# The keys approve._what() shows ahead of its whole-input JSON fallback; a js call carrying one would hide its code from OC.
PREVIEW_SELECTORS = ("command", "file_path", "notebook_path", "path", "url")
PLUGIN_KEY = re.compile(r"[A-Za-z0-9_@-]+")      # a -c key path is split at its dots as written, so a plugin name needs none
WALLABY_TOOLS = frozenset({"allow", "anchor", "anchor_set", "boot", "canon", "declare", "fetch", "handoff", "now",
                           "pairs", "spec", "tree", "undeclare", "universal", "version"})
ELICIT_TOOL = re.compile(r'Allow the (\S+) MCP server to run tool "([^"\x00-\x1f\x7f]+)"\?')
# The browser plugin's origin gate (orch D48; plugin 26.1021.31345 browser-service.mjs BB): a nested node_repl elicitation, not a js
# call. Recognized only in this exact shape, https origins only; anything else is refused as before.
ORIGIN_MSG = re.compile(r"Allow (.{1,80}) to access (https://[^\s/?#@\\]+)\?")
EMPTY_FORM = {"type": "object", "properties": {}}      # the protocol's form variant requires type and properties (pinned 0.164)
DECLINED = "room/declined"     # the adapter's own notification: a server request it refused, for the log
MEDIATED = "room/mediated"      # and every approval it answered through the ladder, whatever the verdict
ASKED = "room/asked"            # and a question it answered with ASK_THE_ROOM: an answer, and still the owner's to see
EXITED = "room/exited"          # and an app-server that exited without the room stopping it
FAILED = "room/failed"          # and every other failure the room acts on (a systemError, a breach, a start that failed)
RETRYING = "room/retrying"      # and a silent initialize it gives one more app-server (not a failure: the chair may come up)
SECRET_READ = "room/secretRead"             # a finished command names a protected path/credential; no execution proof
SECRET_READ_ERROR = "room/secretReadError"  # and the audit itself failing, said to OC rather than skipped
BROWSER_UNAVAILABLE = "room/browserUnavailable"
AUDITED_KEPT = 512              # finished command ids remembered, so one item is audited once
NAME_FAILED = "room/threadNameFailed"   # and a thread name the room could not set or build (P37-22): cosmetic, so the chair carries on
NAME_TIMEOUT_S = 10             # thread/name/set is a metadata write; a start never waits longer on it
REPLIED = "room/replied"      # and an approval answer the room WROTE to the app-server: id, item, decision, bytes
REPLY_FAILED = "room/replyFailed"   # and an answer it could not write (the app-server is gone): loud, never swallowed
STEERED = "room/steered"       # and what became of the refusal's reason (oc#282): steered into the turn, or why it was not
STDERR_TAIL = 5                # the app-server's last stderr lines a failure carries into the log, redacted
RECENT_KEPT = 20               # oc#244 (c): the notifications before a systemError, as metadata only
DEGRADED = "room/degraded"      # oc#244 (b): a systemError the chair survived, said to OC as mail
RECOVERED = "room/recovered"    # and the first turn that completed after one
PENDING = "pending"             # a recovery attempt's `attempt` until turn/start's reply names its turn
SETTLE_S = 30.0                # a systemError's episode ends at the turn's completion, the thread going idle, or this long
NETWORK_ERROR = "responseStreamDisconnected"   # the one vendor error class a retried systemError may outlive (oc#244, OC room:274345)
CAPACITY_ERRORS = ("serverOverloaded", "responseTooManyFailedAttempts")   # the vendor says no for now, after its own retries: the next wake is the one retry
# These move the chair's turn or state, so one naming another thread (a subagent's) never reaches its handler.
OWN_THREAD_ONLY = ("turn/started", "turn/completed", "thread/status/changed", "error")
# A failure's stderr goes in the room-wide log, so anything token-shaped is cut first: a bearer or token value, and any
# long unbroken key-like run (the room's own tokens are 32+ of these characters). Over-cutting a session id is fine.
SECRET_SHAPED = re.compile(r"(?i)((?:bearer|token|authorization|api[_-]?key)[\"'\s:=]+(?:(?:basic|bearer|digest|negotiate|token)\s+)?)\S+|[A-Za-z0-9_\-]{32,}")
# P36-3: the password in `scheme://user:pass@host` has no keyword and is usually under 32 characters. Cut alone, so a commit
# sha beside it still reads (an approval ask shows only this mask); a user-only `scheme://token@host` is left.
URL_USERINFO = re.compile(r"(://[^\s/:@\"']*:)[^\s/@\"']+(?=@)")


def mask_userinfo(text):
    return URL_USERINFO.sub(r"\1[redacted]", text)
# The legacy approval names answer in a different shape (ReviewDecision) and fired 0 of 2 on this binary: seeing
# one means the launch is not the one measured, so it is a breach, not a path to map.
BREACHES = ("item/tool/call", "item/permissions/requestApproval", "execCommandApproval", "applyPatchApproval")
# thread/status/changed `active` flags: the roster says which wait it is; none of them is idle.
WAITS = {"waitingOnApproval": "waiting-approval", "waitingOnUserInput": "waiting-input"}
ASK_THE_ROOM = ("ROOM: no tool here waits on a person. Ask @OC with mcp__room__ask, or say it with "
                "mcp__room__say, and carry on with what you can do meanwhile.")
THREAD = {"approvalPolicy": "on-request", "approvalsReviewer": "user", "sandbox": "read-only"}
RPC_TIMEOUT_S = 30
# initialize alone: on a starved box (1.1 GiB free, 84% CPU, 10-3 19:50Z) the pinned 0.157 answered at 145 s, so 30 s failed both
# attempts and no Codex chair could start (eng_cc4 room:197015).
INIT_TIMEOUT_S = 180
DONE_KEPT = 64                  # completed turn ids remembered, so a late start reply cannot revive one
RING_KEPT = 64                  # G50: item facts kept per turn for a steer's echo and progress; an overflow reads as unknown
CLAIM_RE = re.compile(r"\[room claim ([^\]\s]+)\]")
USAGE_SOURCE = "codex_app_server"
START_TIMEOUT_S = 120
RESUME_TIMEOUT_S = 300          # resume replays the thread's rollout; a long one outran START_TIMEOUT_S (oc room:48290)
# A shell wrapper Codex puts around the command it runs: `"...\pwsh.exe" -Command "<inner>"`. The inner
# command is what the room judges, unwrapped here rather than taken from Codex's own parse of it.
WRAPPERS = {"pwsh": ("PowerShell", ("-command", "-c")), "powershell": ("PowerShell", ("-command", "-c")),
            "bash": ("Bash", ("-c", "-lc")), "sh": ("Bash", ("-c", "-lc")), "cmd": ("Bash", ("/c",)),
            # POSIX shells Codex wraps with on macOS and Linux (`/bin/zsh -lc '<inner>'`): without these the room
            # judges the wrapper, and a rule about `rm -rf` would never see the command inside it.
            "zsh": ("Bash", ("-c", "-lc")), "dash": ("Bash", ("-c", "-lc")), "ksh": ("Bash", ("-c", "-lc"))}


class CodexError(RuntimeError):
    pass


class NoReply(CodexError):
    """A request the app-server never answered, as opposed to one it refused or died on. `method` says which."""

    def __init__(self, method, timeout, note=""):
        super().__init__(f"{method}: no reply in {timeout}s" + (f" ({note})" if note else ""))
        self.method = method


def _ram_note():
    try:
        return f"{shim.free_ram() / 2**30:.1f} GiB RAM free"
    except Exception:                                   # noqa: BLE001 — a failed reading must not mask the timeout
        return ""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def pinned_exe(manifest=MANIFEST):
    """The manifest's codex path, or a CodexError naming the fix when none is pinned (P49-9: no default build without the machine config's codex_pin)."""
    if not manifest["exe"]:
        raise CodexError("no Codex build is pinned: set codex_pin in the machine config, or register a build and launch the seat on it")
    return manifest["exe"]


def check_binary(manifest=MANIFEST):
    """Refuse a codex that is not the one the manifest names, byte for byte."""
    exe = pinned_exe(manifest)
    if not os.path.isfile(exe):
        raise CodexError(f"the pinned codex is not at {exe}")
    got = sha256_file(exe)
    if got != manifest["exe_sha256"].upper():
        raise CodexError(f"codex at {exe} is sha256 {got}; the manifest pins {manifest['exe_sha256']}")


def check_schema(manifest=MANIFEST, run=subprocess.run):
    """The protocol that binary speaks, pinned by the schema it generates."""
    exe = pinned_exe(manifest)
    with tempfile.TemporaryDirectory() as d:
        r = run([exe, "app-server", "generate-json-schema", "--out", d], capture_output=True,
                text=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        path = os.path.join(d, manifest["schema_file"])
        if r.returncode != 0 or not os.path.isfile(path):
            raise CodexError(f"schema generation failed (rc {r.returncode}): {(r.stderr or '').strip()[:300]}")
        got = sha256_file(path)
    if got != manifest["schema_sha256"].upper():
        raise CodexError(f"{manifest['schema_file']} is sha256 {got}; the manifest pins {manifest['schema_sha256']}")


BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def check_user_config(env):
    """oc#248 (REV room:275553): the launch sets mcp_servers.room.* with -c, and Codex MERGES that into a table of the same
    name in the user's config.toml. A user `room` entry (a guest's stdio server) leaves one table with a command AND a url, and
    the app-server exits "invalid transport" naming a different table (measured, room:275169). Refuse it by name and path, before
    any app-server starts. TOML-parsed, so `[mcp_servers."room"]` and an inline table count too.

    oc#299: returns (present, guests): the names of the servers the file defines, and of those that are guest connectors (args
    hold the adjacent pair `-m room.guest`, whatever the entry is called), for the launch to disable per chair; the user's file
    is never changed. A bare `-c mcp_servers.<name>.enabled=false` for a name the file lacks makes a transport-less table and the
    app-server exits "invalid transport" (measured on 0.160.1, naming another table), so the launch disables only `present`
    names. A guest on a name the chair needs (`room`, the librarian, the browser) or one that is not a bare key (codex splits a
    quoted `-c` key at its dot, measured) is refused by name, not disabled."""
    home = env.get("CODEX_HOME") or os.path.join(env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~"), ".codex")
    path = os.path.join(home, "config.toml")
    try:
        with open(path, "rb") as fh:
            servers = tomllib.load(fh).get("mcp_servers")
    except FileNotFoundError:
        return frozenset(), []
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise CodexError(f"{path} cannot be checked ({type(e).__name__}): the room will not start a Codex chair on a config "
                         "it cannot read") from e
    if isinstance(servers, dict) and "room" in servers:
        raise CodexError(f"{path} defines mcp_servers.room, which the room's own server entry merges into and breaks "
                         "(invalid transport). Rename it, e.g. [mcp_servers.room_guest] and [mcp_servers.room_guest.env], "
                         "then start the chair again")
    servers = servers if isinstance(servers, dict) else {}
    guests = sorted(n for n, s in servers.items() if _is_guest(s))
    for name in guests:
        if name in MCP_SERVERS:
            raise CodexError(f"{path} defines mcp_servers.{name} as a room guest connector, but the chair needs a server of "
                             "that name; rename the guest, then start the chair again")
        if not BARE_KEY.fullmatch(name):
            raise CodexError(f"{path} defines the room guest connector mcp_servers.{name!r}, whose name the launch cannot "
                             "disable per chair (a name outside letters, digits, _ and -); rename it, then start the chair again")
    return frozenset(servers), guests


def user_plugins(env):
    """The plugin names the user's config.toml defines, for a Browser chair's launch to switch off all but PLUGIN. Names
    only; the file is never changed. A name outside PLUGIN_KEY cannot be switched off per chair and is refused by name.
    A plugin enabled by another config layer is caught by _gate_config, which reads the effective config."""
    home = env.get("CODEX_HOME") or os.path.join(env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~"), ".codex")
    path = os.path.join(home, "config.toml")
    try:
        with open(path, "rb") as fh:
            plugins = tomllib.load(fh).get("plugins")
    except FileNotFoundError:
        return frozenset()
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise CodexError(f"{path} cannot be checked ({type(e).__name__}): the room will not start a Codex chair on a config "
                         "it cannot read") from e
    names = frozenset(plugins) if isinstance(plugins, dict) else frozenset()
    bad = sorted(n for n in names if not PLUGIN_KEY.fullmatch(n))
    if bad:
        raise CodexError(f"{path} defines plugins {bad} whose names the launch cannot switch off per chair; rename or remove "
                         "them, then start the chair again")
    return names


def _is_guest(server):
    args = server.get("args") if isinstance(server, dict) else None
    return isinstance(args, list) and any(a == "-m" and b == "room.guest" for a, b in zip(args, args[1:]))


def toml_str(s):
    return json.dumps(str(s))                     # a JSON string is a valid TOML basic string


def room_instructions(manifest=MANIFEST):
    """The room's common chair text: the thread's developerInstructions, appended to Codex's own base."""
    with open(manifest["instructions"], encoding="utf-8") as fh:
        return fh.read().strip()


CHAIR_MCP = str(pathlib.Path(__file__).resolve().parent / "chair_mcp.py")      # the room's MCP for a chair: a stdio shim (S3b)
CHAIR_MCP_VARS = ("ROOM_URL", "ROOM_ID", "ROOM_CHAIR", "ROOM_CHAIR_TOKEN")      # forwarded by NAME from the app-server's environment
CHAIR_MCP_ENV = "[" + ", ".join(f'"{v}"' for v in CHAIR_MCP_VARS) + "]"


def launch_argv(manifest=MANIFEST, present=None, guests=(), browser=False, plugins=()):
    """The exact argv, one config override per argument. The chair token is NOT here: it rides in the
    environment, forwarded to the room's MCP shim by name (env_vars), so it never reaches argv, a process list or a log. `present`: the server names
    the user's file defines (check_user_config). A server in it that is not in MCP_SERVERS is disabled, a bare-key name only; a
    guest is disabled when it is in `present`, or when `present` is None (a caller with no file read), which disables only guests.
    `browser` (the chair holds the Browser permission): the plugins feature is ENABLED explicitly, every plugin in `plugins` but
    PLUGIN is switched off, and node_repl stays on in prompt mode. False is the launch every other chair gets, unchanged."""
    argv = [manifest["exe"], "app-server", "--stdio"]
    for f in FEATURES_ON + (("plugins",) if browser else ()):
        argv += ["--enable", f]
    for f in FEATURES_OFF:
        if not (browser and f == "plugins"):
            argv += ["--disable", f]
    return argv + room_overrides(present, guests, browser, plugins)


def room_overrides(present=None, guests=(), browser=False, plugins=()):
    """The `-c` overrides every room chair launch carries, whichever front end it runs (the app-server's launch_argv and the pane's
    codex_pane.launch_argv_tui): the user's other servers off, the reviewer, the room's MCP and the librarian's approval modes, and a
    Browser chair's plugin set. Arguments as launch_argv's."""
    argv = []
    # Every server the user's file defines that the chair does not need is disabled, a bare-key name only (a non-bare one
    # cannot be disabled per chair, so _gate_config refuses it by name). tsar is in MCP_SERVERS and stays on: the
    # librarian is canon's only path, and every call to it is judged (_wallaby; P6-1 B, oc g59 room:41120).
    extras = [n for n in sorted(present or ()) if n not in MCP_SERVERS and BARE_KEY.fullmatch(n)
              and not (browser and n == NODE_REPL)]
    for name in dict.fromkeys([*extras, *guests]):
        if present is None or name in present:
            argv += ["-c", f"mcp_servers.{name}.enabled=false"]
    argv += ["-c", 'approvals_reviewer="user"',
             # S3b: the room's MCP is the stdio shim, which proves the room before the bearer goes. env_vars NAMES the variables
             # the app-server forwards from its own environment (measured, P36-11 D: exactly those, nothing else); the values,
             # the token included, are never in argv.
             "-c", f"mcp_servers.room.command={toml_str(sys.executable)}",
             "-c", f"mcp_servers.room.args=[{toml_str(CHAIR_MCP)}]",
             "-c", f"mcp_servers.room.env_vars={CHAIR_MCP_ENV}",
             "-c", "mcp_servers.room.required=true",
             # The room's own tools are room-served and trusted (outside M): Codex must not ask anyone about them.
             "-c", 'mcp_servers.room.default_tools_approval_mode="approve"',
             # The librarian's are not: every call elicits first, whatever the owner's config says, and _wallaby judges it.
             "-c", f'mcp_servers.{WALLABY}.default_tools_approval_mode="prompt"']
    if browser:
        for name in sorted(n for n in plugins if n != PLUGIN):
            argv += ["-c", f"plugins.{name}.enabled=false"]
        argv += ["-c", f"plugins.{PLUGIN}.enabled=true",
                 "-c", f"mcp_servers.{NODE_REPL}.enabled=true",
                 # Every js call elicits first, whatever the owner's config says, and _node_repl judges its code text.
                 "-c", f'mcp_servers.{NODE_REPL}.default_tools_approval_mode="prompt"']
    return argv


def redact(text, *known, cap=300):
    """`text` fit for the room-wide log: each `known` secret (the chair's own token) and anything SECRET_SHAPED is cut,
    and the line is capped."""
    for secret in filter(None, known):
        text = text.replace(secret, "[redacted]")
    return SECRET_SHAPED.sub(lambda m: (m.group(1) or "") + "[redacted]", mask_userinfo(text))[:cap]


OPAQUE = "OpaqueShell"         # a tool name no rule covers: the ladder always escalates it


def _encoded(word):
    """PowerShell takes any unambiguous prefix of -EncodedCommand (-e, -en, -enco…), its alias -ec, and
    -EncodedArguments, with - or / in front."""
    w = word.lstrip("-/").lower()
    return bool(w) and (w == "ec" or "encodedcommand".startswith(w) or w.startswith("encodeda"))


def unwrap(command):
    """(tool, what the room judges) for what Codex asks to run. The wrapper's command flag may come after
    other switches (`pwsh -NoProfile -Command …`). A body the room cannot read (`-EncodedCommand`) is OPAQUE,
    so it is asked about and never allowed by a rule. An unrecognised shape is judged whole, as Bash."""
    try:
        words = shlex.split(command, posix=False)
    except ValueError:
        return "Bash", command
    if len(words) < 2:
        return "Bash", command
    base = re.sub(r"\.exe$", "", re.split(r"[\\/]", words[0].strip('"'))[-1], flags=re.I).lower()   # both separators: a Windows
    # path on POSIX and a POSIX path on Windows must name the same wrapper
    tool, flags = WRAPPERS.get(base, (None, ()))
    if not tool:
        return "Bash", command
    if any(_encoded(w) for w in words[1:] if w.startswith(("-", "/"))):
        return OPAQUE, command
    rest = command.lstrip()[len(words[0]):]
    for w in words[1:]:
        at = rest.find(w)
        rest = rest[at + len(w):] if at >= 0 else rest
        if w.lower() in flags:
            inner = rest.strip()
            if len(inner) >= 2 and inner[0] == inner[-1] == '"':
                # Codex escapes every `\` and `"` inside a double-quoted argument (test_codex's measured string): undo
                # both in one pass, so the room judges the command that runs, not `web\\tools\\shot.mjs`.
                return tool, re.sub(r'\\(["\\])', r"\1", inner[1:-1])
            if len(inner) >= 2 and inner[0] == inner[-1] == "'":
                inner = inner[1:-1]
            return tool, inner.replace('\\"', '"')
        if not w.startswith(("-", "/")):
            break                                          # a script path or argument: not a -Command form
    return "Bash", command


def _audit_path_hit(entries, roots, recursive=False, implicit_cwd=False):
    for token, path, root in entries:
        if not path:
            continue
        if root == rules.resolve.SECRET:
            return "protected path"
        if root == rules.resolve.HOLDS_SECRET and recursive and (token != "(cwd)" or implicit_cwd):
            return "recursive protected path"
        glob = rules.resolve.GLOB_CHARS.search(path)
        if glob and root.startswith("hidden (a wildcard in "):
            fixed = path[:path.rfind("/", 0, glob.start())]
            if roots.secret(fixed) or roots.holds_secret(fixed):
                return "protected wildcard"
    return None


def _rg_glob_values(command, msys):
    """The values of a plain single `rg` stage's `-g`/`--glob` filters: patterns, never path operands (oc#329). Anything
    else (a chain, pipe, redirect or substitution, another verb, a word that will not tokenise) names none, so it keeps
    the whole audit. A `-g` that is itself the value of `-e`/`-f`, and every word after `--`, is not a filter."""
    resolver = rules.resolve
    if resolver.NOT_SIMPLE.search(command):
        return []
    try:
        words = resolver.shell_words(command, msys)         # (raw word, its path candidate: a flag's glued value or the word)
    except ValueError:
        return []
    if not words or resolver.verb_of(words[0][0]) != "rg":
        return []
    values, i = [], 1
    while i < len(words):
        raw, cand = words[i]
        if raw == "--":
            break
        if raw in ("-e", "-f"):
            i += 1                                          # its value may be spelled `-g`
        elif raw in ("-g", "--glob") and i + 1 < len(words):
            values.append(words[i + 1][1])
            i += 1
        elif raw.startswith("--glob="):
            values.append(cand)
        i += 1
    return values


def _audit_secret_word(command, tool, cwd, workspace):
    resolver = rules.resolve
    roots = resolver.Roots(workspace)
    msys = tool == "Bash"
    view = resolver.search_folder_view(command, msys)
    parsed_ok, has_targets = resolver.search_scope(command, msys)
    recursive = bool(rules.RECURSIVE.search(view))
    result = resolver.resolve("shell", [], command, cwd, workspace, roots=roots, msys=msys,
                              powershell_check=False)
    judged = list(result["judged"])
    for value in _rg_glob_values(command, msys):
        for j, (token, _, _) in enumerate(judged):
            if token == value:
                del judged[j]                               # one entry per filter: a same-text operand still counts
                break
    hit = _audit_path_hit(judged, roots, recursive, parsed_ok and not has_targets)
    if hit:
        return hit
    # Opaque script text may still name a real absolute protected path, but search patterns are data.
    paths = [path for _, _, path in resolver.path_runs(view, msys)]
    result = resolver.resolve("read", paths, None, cwd, workspace, roots=roots)
    return _audit_path_hit(result["judged"], roots) or rules.secret_word_hit(command.lower(), folders="")


class Reply(dict):
    """An approval's answer plus `after(rpc)`, run by the Rpc that wrote it and only once the write succeeded (oc#282).
    The wire carries nothing but the decision, so what the decision cannot say goes after it."""
    after = None


class Rpc:
    """One owned child speaking JSON-RPC, one object per line, both ways. A server request is answered on
    its own thread, so an approval held on the ladder never stops the reader."""

    def __init__(self, argv, env, cwd, on_notify, on_request, popen=subprocess.Popen, on_exit=None, track=None):
        self.on_notify, self.on_request, self.on_exit = on_notify, on_request, on_exit
        self.closing = False                        # set by close(): an EOF after it is the room's own doing
        self.proc = popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env, cwd=cwd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # oc#104 slice 2: the app-server's identity is on disk before it is spoken to, so a daemon that dies from here
        # on leaves a record the next boot sweeps. One the room cannot record is stopped at once (cxc2 room:46742 #3).
        self.track, self.track_key = track, None
        if track is not None:
            try:
                self.track_key = track.record(self.proc)
            except Exception as e:                  # noqa: BLE001 — any failure: never an app-server nobody tracks
                self.proc.kill()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass
                for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                    pipe.close()
                raise CodexError(f"the app-server (pid {self.proc.pid}) was stopped: its identity could not be "
                                 f"recorded: {e}") from e
        self._next, self._pending, self._lock = 1, {}, threading.Lock()
        self.stderr = []
        self._readers = [threading.Thread(target=self._read, name="codex-rpc", daemon=True),
                         threading.Thread(target=self._drain, name="codex-stderr", daemon=True)]
        for t in self._readers:
            t.start()

    def _drain(self):
        for line in iter(self.proc.stderr.readline, b""):
            self.stderr = (self.stderr + [line.decode("utf-8", "replace").rstrip()])[-50:]

    def _lines(self):
        """stdout's lines to EOF. A pipe close() shut under readline after its 2 s join reads as EOF (cc10#2)."""
        while True:
            try:
                line = self.proc.stdout.readline()
            except (OSError, ValueError):
                return
            if not line:
                return
            yield line

    def _read(self):
        try:
            for line in self._lines():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "method" in msg and "id" in msg:
                    threading.Thread(target=self._answer, args=(msg,), daemon=True).start()
                elif "method" in msg:
                    self.on_notify(msg["method"], msg.get("params") or {})
                else:
                    with self._lock:
                        waiter = self._pending.pop(str(msg.get("id")), None)
                    if waiter:
                        waiter.append(msg)
                        waiter[0].set()
        finally:
            with self._lock:
                for waiter in self._pending.values():
                    waiter[0].set()                 # the child is gone: nobody waits forever
            if self.on_exit:
                self.on_exit(self)

    def _answer(self, msg):
        """Every server request gets a reply: an unanswered one would hold the chair's turn forever."""
        params = msg.get("params") or {}
        try:
            reply = {"id": msg["id"], "result": self.on_request(msg["method"], params)}
        except Exception as e:                      # noqa: BLE001 — the reply is the point
            reply = {"id": msg["id"], "error": {"code": -32601, "message": str(e)}}
        about = {"method": msg["method"], "id": msg["id"], "itemId": params.get("itemId"), "turnId": params.get("turnId")}
        try:
            size = self._send(reply)
        except CodexError as e:
            # The room decided and could not say so: an approval the app-server never saw reads as a hang from outside.
            self._tell(REPLY_FAILED, dict(about, error=str(e)))
            return
        if msg["method"] in APPROVALS:              # the proof the answer left the room, not only that the room decided
            error = (reply.get("error") or {}).get("message")
            self._tell(REPLIED, dict(about, bytes=size, **({"error": error} if error else
                                                           {"decision": (reply["result"] or {}).get("decision")})))
            after = getattr(reply.get("result"), "after", None)
            if after:
                after(self)
        elif msg["method"] == ELICIT:
            after = getattr(reply.get("result"), "after", None)
            if after:
                after(self)

    def _tell(self, method, params):
        """A record of the reply path must never cost the reader its thread."""
        try:
            self.on_notify(method, params)
        except Exception:                           # noqa: BLE001 — telemetry about the send cannot fail the send
            pass

    def _send(self, msg):
        """Write one line to the app-server's stdin -> the bytes written."""
        data = (json.dumps(msg) + "\n").encode("utf-8")
        with self._lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise CodexError(f"app-server is gone: {e}") from e
        return len(data)

    def request(self, method, params, timeout=RPC_TIMEOUT_S):
        with self._lock:
            mid, self._next = self._next, self._next + 1
            waiter = [threading.Event()]
            self._pending[str(mid)] = waiter
        self._send({"id": mid, "method": method, "params": params})
        if not waiter[0].wait(timeout):
            with self._lock:
                self._pending.pop(str(mid), None)
            raise NoReply(method, timeout)
        if len(waiter) < 2:
            raise CodexError(f"{method}: app-server exited ({self.proc.poll()}): {' | '.join(self.stderr[-3:])}")
        reply = waiter[1]
        if "error" in reply:
            raise CodexError(f"{method}: {reply['error'].get('message')}")
        return reply.get("result")

    def notify(self, method, params=None):
        self._send({"method": method, "params": params or {}})

    def close(self):
        """Kill the child, let the readers drain to EOF, then close all three pipes."""
        self.closing = True
        if self.proc.poll() is None:
            # By the pid this room spawned, with its tree: kill() alone leaves the app-server's MCP children running.
            try:
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (subprocess.TimeoutExpired, OSError):   # a hung or unlaunchable taskkill never breaks a close: plain kill
                pass
            self.proc.kill()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        for t in self._readers:
            if t is not threading.current_thread():
                t.join(2)
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass
        if self.track_key is not None and self.proc.poll() is not None:
            # Only a proven exit closes the record; one still running is the next boot's sweep to stop.
            self.track.close(self.track_key)
            self.track_key = None


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def usage_counts(block):
    """-> (usage, all_zero) from one app-server count block, in the receipt's four keys. Codex's input INCLUDES its cached
    input (total = input + output), so input_tokens here is input - cached and the four sum to the total while cache
    writes are 0 (the only case measured; whether a write is inside input is unobserved); reasoning is a subset of
    output and rides inside it. A count the vendor did not send is left out, never written as 0. all_zero is
    True when every component came as 0 while totalTokens did not (probe room:164407): flagged, not trusted."""
    block = block if isinstance(block, dict) else {}
    i, c, w, o, r, t = (_count(block.get(k)) for k in ("inputTokens", "cachedInputTokens", "cacheWriteInputTokens",
                                                        "outputTokens", "reasoningOutputTokens", "totalTokens"))
    use = {}
    if i is not None:
        use["input_tokens"] = max(i - (c or 0), 0)
    if c is not None:
        use["cache_read_input_tokens"] = c
    if w is not None:
        use["cache_creation_input_tokens"] = w
    if o is not None:
        use["output_tokens"] = o
    parts = (i, c, w, o, r)
    return use, bool(t) and all(p == 0 for p in parts if p is not None) and any(p is not None for p in parts)


class CodexChair:
    """One Codex chair. `judge(chair, tool, tool_input, cwd, item_id)` returns the ladder's verdict
    ({decision: allow|deny, rung, ...}): the room's
    own ladder, the one a Claude chair's PreToolUse hook reaches. `on_event(chair, method, params)` sees
    every notification, so the room can put them in the stream. `validate=False` skips the binary and schema
    checks for a caller that has already made them (Fleet checks the binary every spawn and the schema once
    per daemon) and for tests."""

    def __init__(self, chair, cwd, room_url, token, judge, on_event=None, on_thread=None, manifest=MANIFEST,
                 popen=subprocess.Popen, validate=True, env=None, model=None, track=None, browser=False, title=None):
        self.chair, self.cwd, self.room_url, self.token = chair, str(cwd), room_url, token
        self.title = title                                  # the thread's name in the Codex app's list (P37-22); None: left as the app names it
        self.browser, self.plugins = bool(browser), frozenset()   # browser: holds the Browser permission at spawn (route A); plugins: the user's names, read at each start
        self.node_command = None                            # a Browser chair's effective node_repl command, from _gate_config's config/read; named in the browser warning
        self.track = track                                  # a Track: every app-server it starts, recorded
        # The model the room named (oc#40 slice 1). Sent on thread/start AND thread/resume, whose responses both
        # REQUIRE `model` (the pinned v2 schema: ThreadStartResponse and ThreadResumeResponse), so the app-server's
        # own word is checked against it; model_effective is that word, what the roster shows.
        self.model, self.model_effective = model, None
        self.judge, self.on_event, self.on_thread = judge, on_event, on_thread
        self.is_current = None                              # set by the adapter: whether this occupant's generation is the chair's current
        self.screen = None                                  # set by the adapter: this occupant's read-only Screen (stream_view.View)
        self.manifest, self.popen, self.validate = manifest, popen, validate
        self.present, self.guests = None, []                # the user's server names and guest connectors (oc#299), read at each start
        self.base_env = dict(os.environ if env is None else env)
        self.rpc, self.thread_id, self.turn_id, self.rollout = None, None, None, None
        self.state, self.failure, self.usage = "gone", None, None
        self._changes = {}                                  # fileChange item id -> complete current snapshot
        self._dropped = {}                                  # fileChange item id -> why its latest announcement was not kept
        self._audited = set()                               # commandExecution item ids already checked for a secret
        self._done = set()                                  # turn ids already completed
        self._rings, self._ring_seq = {}, 0                 # G50: turn id -> {items, dropped, pinned}; changes under _turns
        self._recent = collections.deque(maxlen=RECENT_KEPT)  # oc#244 (c): what the vendor said last, metadata only
        self._turns = threading.Lock()                      # turn_id and _done change together or not at all
        # oc#244 (b): _fatal = why a vendor error in this turn is not the network kind; _episode = a systemError being waited out;
        # degraded = survived one, its next wake the one retry. All three change under _rec.
        self._rec, self._timer = threading.RLock(), None
        self._fatal, self._episode, self.degraded = None, None, None
        self.on_usage = None                                # (thread_id, [receipt row]): set by the adapter when the room takes receipts
        self._total, self._epoch, self._updates, self._seen_usage, self._compacted = None, 0, 0, False, False
        self._boot = f"{time.time_ns():x}"                  # per occupant: a resume or a restart restarts the count, never reuses a key

    # ---- lifecycle -------------------------------------------------------------------------------
    def start(self, thread_id=None):
        self.state, self.failure = "starting", None
        try:
            if self.validate:
                check_binary(self.manifest)
                check_schema(self.manifest)
            self.present, self.guests = check_user_config(self.base_env)  # every launch, not only a validated one: the fleet spawns with validate=False
            self.plugins = user_plugins(self.base_env) if self.browser else frozenset()
            self._launch(self.launch_env())
            self.rpc.notify("initialized")
            self._gate_config()
            params = dict(THREAD, cwd=self.cwd, developerInstructions=room_instructions(self.manifest))
            if self.model:
                params["model"] = self.model
            if thread_id:
                result = self._resume(dict(params, threadId=thread_id, excludeTurns=True))
            else:
                result = self.rpc.request("thread/start", dict(params, ephemeral=False), timeout=START_TIMEOUT_S)
            thread = (result or {}).get("thread") or {}
            self.thread_id, self.rollout = thread.get("id"), thread.get("path")
            if not self.thread_id:
                raise CodexError(f"thread start returned no thread id: {json.dumps(result)[:200]}")
            if thread_id and not self.rollout:
                self.rollout = self._thread_path(self.thread_id)
            self.model_effective = self._model_check((result or {}).get("model"))
            self._thread_settings_check(result or {})
            self._name_thread()
            if self.on_thread:
                self.on_thread(self.chair, self.thread_id)
            self._gate_mcp()
            if self.state == "starting":
                self.state = "idle"
            return self.thread_id
        except CodexError as e:
            self._fail(str(e))
            raise
        except Exception as e:                      # noqa: BLE001 — OSError, TimeoutExpired: never left `starting`
            why = f"{type(e).__name__} while starting: {e}"
            self._fail(why)
            raise CodexError(why) from e

    def _resume(self, params):
        """thread/resume. A stopped seat's thread is archived at once (P42-3), and the app-server refuses to resume an archived
        one with its own "session <id> is archived" error (measured, 0.164.0): that one error unarchives it and resumes once. Any
        other failure, a second refusal included, stays a failure."""
        try:
            return self.rpc.request("thread/resume", params, timeout=RESUME_TIMEOUT_S)
        except CodexError as e:
            if f"session {params['threadId']} is archived" not in str(e):
                raise
        self.rpc.request("thread/unarchive", {"threadId": params["threadId"]}, timeout=RPC_TIMEOUT_S)
        return self.rpc.request("thread/resume", params, timeout=RESUME_TIMEOUT_S)

    def launch_env(self):
        """The app-server's environment: the base plus the four values the room's MCP shim is forwarded by name (CHAIR_MCP_VARS)."""
        return dict(self.base_env, ROOM_URL=self.room_url.removesuffix("/mcp"), ROOM_ID=config.PROJECT,
                    ROOM_CHAIR=self.chair, ROOM_CHAIR_TOKEN=self.token)

    def _launch(self, env):
        """A fresh app-server and its initialize handshake. A handshake with no reply gets ONE more app-server (cc10,
        oc g57 room:39970): at the 12:50Z restart cxc2's resume hung here and the REV seat stayed down unseen
        (room:39189). Nothing is committed before initialize answers, so the retry doubles nothing; every later step,
        thread/resume included, still fails once. The silent one is said as retrying, never as gone (g58 40065)."""
        for last in (False, True):
            self.rpc = Rpc(launch_argv(self.manifest, self.present, self.guests, self.browser, self.plugins),
                           env, self.cwd, self._notify, self._request,
                           popen=self.popen, on_exit=self._exited, track=self.track)
            try:
                self.rpc.request("initialize", {
                    "clientInfo": {"name": "tsar-room", "title": "TSaR Room", "version": "phase3"},
                    "capabilities": {"experimentalApi": True, "requestAttestation": False,
                                     "mcpServerOpenaiFormElicitation": False, "optOutNotificationMethods": None,
                                     "extensions": {}}}, timeout=INIT_TIMEOUT_S)
                return
            except NoReply as e:
                e = NoReply(e.method, INIT_TIMEOUT_S, _ram_note())      # so the next starvation shows its cause
                if last:
                    raise e
                tail = [redact(line, self.token) for line in self.rpc.stderr[-STDERR_TAIL:]]
                self._emit(RETRYING, {"why": str(e), "stderr": tail})
                self.rpc.close()

    def _thread_path(self, thread_id):
        """The thread's rollout path from a metadata-only thread/read, or None. `thread.path` is optional in the pinned schema
        (string or null, UNSTABLE) and a resume may leave it out: a failed or empty read leaves the rollout unrecorded, which
        the transcript route names, and never fails the spawn."""
        try:
            got = self.rpc.request("thread/read", {"threadId": thread_id, "includeTurns": False})
        except CodexError:
            return None
        return ((got or {}).get("thread") or {}).get("path") or None

    def _name_thread(self):
        """P37-22: the thread's name in the owner's Codex app, one best-effort thread/name/set on start and on resume. Cosmetic, so a
        refusal, a timeout or a dead app-server is a log row naming the chair and thread, never a failed start."""
        if not self.title:
            return
        try:
            self.rpc.request("thread/name/set", {"threadId": self.thread_id, "name": self.title}, timeout=NAME_TIMEOUT_S)
        except Exception as e:                      # noqa: BLE001 — a name must never fail or stall a seat's start
            self._emit(NAME_FAILED, {"thread": self.thread_id, "name": self.title, "why": f"{type(e).__name__}: {e}"})

    def _model_check(self, got):
        """The thread's effective model, as the app-server reported it, or CodexError. The schema requires the field,
        so its absence is a protocol break, not a default; a different id means the request was not honoured. Either
        fails the launch closed rather than run a chair on a model nobody named. With no model requested (a caller
        outside the fleet), the reported one is simply recorded."""
        if not isinstance(got, str) or not got:
            raise CodexError(f"the app-server reported no effective model for the thread (got {got!r}); the pinned "
                             "schema requires one")
        if self.model and got != self.model:
            raise CodexError(f"asked for model {self.model!r}, the app-server runs {got!r}; refusing to run the chair "
                             "on a model the room did not name")
        return got

    def _thread_settings_check(self, result):
        """A resumed thread can retain settings that differ from config/read; check its own required echo."""
        for field, expected in (("approvalsReviewer", "user"), ("approvalPolicy", "on-request")):
            got = result.get(field)
            if got != expected:
                raise CodexError(f"thread {field} must be {expected!r}, got {got!r}")
        sandbox = result.get("sandbox")
        if not isinstance(sandbox, dict) or sandbox.get("type") != "readOnly":
            raise CodexError(f"thread sandbox.type must be 'readOnly', got sandbox {sandbox!r}")

    def _gate_config(self):
        cfg = (self.rpc.request("config/read", {"cwd": self.cwd, "includeLayers": True}) or {}).get("config") or {}
        if cfg.get("approvals_reviewer") != "user":
            raise CodexError(f"effective approvals_reviewer must be 'user', got {cfg.get('approvals_reviewer')!r}")
        features = cfg.get("features") or {}
        wrong = [f for f in FEATURES_ON if features.get(f) is not True] + \
                [f for f in FEATURES_OFF if features.get(f) is not (f == "plugins" and self.browser)]
        if wrong:
            raise CodexError(f"effective config does not match the manifest: features {wrong}")
        if self.browser:      # route A: the effective plugin set, from every config layer, is exactly the chrome plugin
            on = sorted(n for n, s in (cfg.get("plugins") or {}).items() if (s or {}).get("enabled", True))
            if on != [PLUGIN]:
                raise CodexError(f"a Browser chair's plugins must be exactly {[PLUGIN]}; effective config enables {on}")
        wanted = self._servers()
        enabled = sorted(n for n, s in (cfg.get("mcp_servers") or {}).items() if (s or {}).get("enabled", True))
        if enabled != sorted(wanted):
            # room comes from this launch's -c flags; only tsar comes from the owner's config (cc10#3).
            missing, extra = sorted(set(wanted) - set(enabled)), sorted(set(enabled) - set(wanted))
            hint = (f"; {WALLABY} is missing: enable [mcp_servers.{WALLABY}] in ~/.codex/config.toml"
                    if WALLABY in missing else "")
            hint += (f"; extra {extra}: disable each in ~/.codex/config.toml (the launch already disables every bare-key "
                     "server the file defines, so these use a non-bare key or come from another config layer)"
                     if extra else "")
            raise CodexError(f"the chair's MCP servers must be exactly {sorted(wanted)}; effective config enables "
                             f"{enabled}{hint}")
        if self.browser and ((cfg.get("mcp_servers") or {}).get(NODE_REPL) or {}).get("default_tools_approval_mode") != "prompt":
            raise CodexError(f"effective {NODE_REPL} tool approval mode is not prompt: its calls would run unjudged")
        self.node_command = ((cfg.get("mcp_servers") or {}).get(NODE_REPL) or {}).get("command") if self.browser else None

    def _gate_mcp(self):
        """`room` is `required`, so a thread that started has it; any other name the runtime reports as
        live is a server the config gate did not see, and it stops the launch."""
        data = (self.rpc.request("mcpServerStatus/list", {"detail": "toolsAndAuthOnly", "threadId": self.thread_id})
                or {}).get("data") or []
        live = sorted(s.get("name") for s in data if s.get("runtimeStatus") not in (None, "disabled", "notStarted"))
        if [n for n in live if n not in self._servers()]:
            raise CodexError(f"MCP servers other than {sorted(self._servers())} are live on the chair: {live}")
        if self.browser:
            node = next((s for s in data if s.get("name") == NODE_REPL), None)
            status = node.get("runtimeStatus") if node is not None else "missing"
            js = node is not None and "js" in (node.get("tools") or {})
            if status != "connected" or not js:
                self._emit(BROWSER_UNAVAILABLE, dict({"status": status, "js": js}, **self._browser_diagnostics(node)))

    def _browser_diagnostics(self, node):
        """P28-5: why node_repl is not up, for the browser warning. Only what the app-server already told the room: the status
        entry's toolsError, the last 3 stderr lines that name node_repl, and whether the configured command's file exists (an
        absolute path only). Each part is present only when it can be read, and every string is redacted, capped at 200 and
        carries no args, env or cwd. Redaction cuts token shapes only: an env value that is not shaped like one could pass."""
        out = {}
        error = (node or {}).get("toolsError")
        if isinstance(error, str) and error.strip():
            out["error"] = redact(error.strip(), self.token, cap=200)
        lines = [s for s in (getattr(self.rpc, "stderr", None) or []) if isinstance(s, str) and NODE_REPL in s.lower()]
        if lines:
            out["stderr"] = [redact(s, self.token, cap=200) for s in lines[-3:]]
        command = self.node_command
        if isinstance(command, str) and os.path.isabs(command):
            try:
                out["exe_exists"] = os.path.isfile(command)
            except (OSError, ValueError):
                pass
            else:
                out["exe"] = redact(command, self.token, cap=200)
        return out

    def _servers(self):
        """The MCP servers this chair may run: the room's two, and node_repl too for a chair holding Browser."""
        return MCP_SERVERS + ((NODE_REPL,) if self.browser else ())

    def _fail(self, why, method=FAILED, **detail):
        """The chair can take no more turns. The ONE place a failure is said in the log, before the app-server is
        closed: why, what the vendor said (`detail`), and its last stderr lines, redacted. Without it a failure the
        room acted on itself left no row but the roster's "is gone" (cxc2 g4/g5, oc g45 room:29531)."""
        self.state, self.failure = "failed", why
        self._episode = None
        if self._timer:
            self._timer.cancel()
        tail = [redact(line, self.token) for line in (self.rpc.stderr if self.rpc else [])[-STDERR_TAIL:]]
        self._emit(method, dict(detail, why=why, turnId=self.turn_id, stderr=tail))
        if self.rpc:
            self.rpc.close()

    def _emit(self, method, params):
        """Every notification, and every room-side record the adapter makes, goes out through here."""
        if self.on_event:
            self.on_event(self.chair, method, params)

    def _exited(self, rpc):
        """The reader's EOF. An exit the room did not ask for is a failure, said in the log: the roster must never
        show a chair idle whose app-server is gone (oc `_314`)."""
        if rpc.closing or self.dead:
            return
        try:
            rc = rpc.proc.wait(2)
        except subprocess.TimeoutExpired:
            rc = None
        self._fail(f"the app-server exited (rc {rc})", EXITED, rc=rc)

    def stop(self):
        if self.rpc:
            self.rpc.close()
        self.state = "gone" if self.state != "failed" else "failed"

    # ---- driving it --------------------------------------------------------------------------------
    def deliver(self, text):
        self._need_thread()
        with self._rec:
            d = self.degraded
            attempt = d is not None and d["attempt"] is None
            if attempt:                                 # the recovery attempt, in flight before its turn id is known
                d["attempt"] = PENDING
        try:
            # P23-235: a slow reply waits START_TIMEOUT_S, not 30 s (two idle Stew deaths); silence still fails once, never retried
            result = self.rpc.request("turn/start", {"threadId": self.thread_id, "input": _text(text),
                                                     "approvalsReviewer": "user"}, timeout=START_TIMEOUT_S)
        except NoReply as e:
            self._fail(f"turn/start unanswered ({e})")
            raise
        turn = ((result or {}).get("turn") or {}).get("id")
        self._running(turn)
        self._registered(d if attempt else None, turn)
        return turn

    def _registered(self, d, turn):
        """The attempt's turn id, once its start reply names it. A fast turn can finish, or fail, before that reply is
        read, and then the attempt is already settled and there is nothing to register."""
        with self._rec:
            if d is not None and self.degraded is d and d["attempt"] == PENDING:
                d["attempt"] = turn

    def _running(self, turn):
        """A fast turn can complete before its own start reply is read: never mark a finished turn running."""
        with self._turns:
            if turn and turn not in self._done:
                self.turn_id = turn

    @property
    def dead(self):
        """The one test for a chair that can take no more turns: failed, or its app-server gone."""
        return self.state in ("failed", "gone")

    def steer(self, text, turn=None):
        """Best-effort: the model may already have streamed output the steer cannot take back. `turn` is the id the caller
        froze before it claimed the mail (G50): the steer names it, never whatever turn is running when this reads."""
        self._need_thread()
        turn = turn or self.turn_id
        if not turn:
            raise CodexError("no turn is running to steer")
        return self.rpc.request("turn/steer", {"threadId": self.thread_id, "expectedTurnId": turn,
                                               "input": _text(text)})

    def interrupt(self):
        self._need_thread()
        if self.turn_id:
            self.rpc.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id})

    def _need_thread(self):
        if not (self.rpc and self.thread_id) or self.dead:
            raise CodexError(f"{self.chair} has no live thread ({self.state}: {self.failure})")

    # ---- what the vendor tells us ------------------------------------------------------------------
    def _remember(self, method, params):
        """oc#244 (c), REV 272850: one row of METADATA per notification (method, turn, status words, the error's enum name,
        willRetry), never a payload, a prompt or a message: a regex cannot make arbitrary text safe for the room log, so none
        is kept. The row that says why a systemError killed a chair then carries the last RECENT_KEPT of them."""
        if method.lower().endswith("delta"):
            return                                          # a stream of tokens says nothing about why it stopped
        status, turn = params.get("status"), params.get("turn")
        turn = turn if isinstance(turn, dict) else {}
        error = params.get("error") or turn.get("error")
        info = error.get("codexErrorInfo") if isinstance(error, dict) else None
        row = {"at": time.strftime("%H:%M:%S"), "method": method, "turn": params.get("turnId") or turn.get("id"),
               "status": status.get("type") if isinstance(status, dict) else status, "turn_status": turn.get("status"),
               "error_info": info if isinstance(info, str) else next(iter(info), None) if isinstance(info, dict) else None,
               "will_retry": params.get("willRetry")}
        self._recent.append({k: v[:60] if isinstance(v, str) else v for k, v in row.items() if v is not None})

    def _notify(self, method, params):
        self._remember(method, params)
        if "ompact" in method or "ompact" in str((params.get("item") or {}).get("type", "")):
            self._compacted = True                          # a compaction the vendor announced: the next zero-count row's label
        self._ring_note(method, params)
        handler = self._HANDLERS.get(method)
        foreign = self.thread_id and params.get("threadId") not in (None, self.thread_id)
        if handler and not (foreign and method in OWN_THREAD_ONLY):
            handler(self, params)
        self._emit(method, params)

    # ---- G50: the facts a steer is judged by (item starts, the steer's own echo, how a turn ended) -----------------------
    def _ring_note(self, method, params):
        """One small fact per item start/finish and per turn end, in a ring of RING_KEPT per turn: type, whether it started, the
        `[room claim ...]` ids a user message carries, how the turn ended. The room log keeps none of the starts, and no delta
        is kept here. A turn's ring is dropped when it ends unless a steer pinned it (ring_pin), and is bounded either way."""
        item = params.get("item") or {}
        if method in ("item/started", "item/completed"):
            turn, started = params.get("turnId"), method == "item/started"
            fact = {"id": item.get("id"), "type": item.get("type"), "started": started, "end": None, "claims": ()}
            if item.get("type") == "userMessage":
                text = " ".join(c.get("text") or "" for c in item.get("content") or [] if isinstance(c, dict))
                fact["claims"] = tuple(CLAIM_RE.findall(text))
        elif method == "turn/completed":
            turn = (params.get("turn") or {}).get("id")
            fact = {"id": None, "type": "turn", "started": False, "end": (params.get("turn") or {}).get("status"), "claims": ()}
        else:
            return
        if not isinstance(turn, str) or not turn:
            return
        with self._turns:
            self._ring_seq += 1
            ring = self._rings.setdefault(turn, {"items": collections.deque(maxlen=RING_KEPT), "dropped": 0, "pinned": False})
            if len(ring["items"]) == RING_KEPT:
                ring["dropped"] += 1
            ring["items"].append(dict(fact, seq=self._ring_seq))
            if method == "turn/completed" and not ring["pinned"]:
                self._rings.pop(turn, None)

    def ring_pin(self, turn, on=True):
        """Keep (or release) a turn's ring past its end: a steer's evidence can land before its own reply is read."""
        with self._turns:
            ring = self._rings.setdefault(turn, {"items": collections.deque(maxlen=RING_KEPT), "dropped": 0, "pinned": False}) \
                if on else self._rings.get(turn)
            if ring is not None:
                ring["pinned"] = on
            if not on and turn in self._done:
                self._rings.pop(turn, None)

    def ring_view(self, turn):
        """-> (facts oldest first, dropped count) for a turn, or None when none is kept (never inferred from silence)."""
        with self._turns:
            ring = self._rings.get(turn)
            return None if ring is None else (list(ring["items"]), ring["dropped"])

    def _on_status(self, params):
        kind = (params.get("status") or {}).get("type")
        if kind == "systemError":
            self._system_error(redact(json.dumps(params.get("status")), self.token))
        elif self._episode:                                         # waiting a systemError out: only idle ends it
            if kind == "idle":
                self._settle()
        elif not self.dead and self.state != "starting":            # start() says idle once its gates pass
            if kind == "active":
                flags = (params.get("status") or {}).get("activeFlags") or []
                self.state = next((WAITS[f] for f in flags if f in WAITS), "busy")
            elif kind == "idle":
                self.state = "idle"

    # ---- a systemError the chair may outlive (oc#244 b, OC room:274345, REV 271846) --------------------
    def _on_error(self, params):
        """A capacity error or a retried stream drop may leave a systemError survivable. Other errors remain fatal,
        including one arriving while the failed turn is settling or its next-wake recovery is pending."""
        error = params.get("error")
        info = error.get("codexErrorInfo") if isinstance(error, dict) else None
        name = info if isinstance(info, str) else next(iter(info), None) if isinstance(info, dict) else None
        if name in CAPACITY_ERRORS or (params.get("willRetry") is True and name == NETWORK_ERROR):
            return
        why = f"vendor error {name or 'unclassified'}" + ("" if params.get("willRetry") else ", not retried")
        with self._rec:
            self._fatal = why
            if (self._episode or self.degraded) and not self.dead:
                self._fail(f"{why} during recovery from a systemError", recent=list(self._recent))

    def _system_error(self, status):
        with self._rec:
            d = self.degraded
            if d:                                                   # the recovery attempt died too (none in flight: the old failure again)
                return self._attempt_failed("the attempt ended in systemError", self.turn_id)
            if self._episode or self.dead:
                return                                              # the same failure said again: once
            if self._fatal:
                return self._fail("the thread reported systemError", status=status, recent=list(self._recent))
            self._episode, self.state = {"turn": self.turn_id}, "busy"   # busy: not idle (no wake lands), and still live
            self._timer = threading.Timer(SETTLE_S, self._settle, kwargs={"timed_out": True})
            self._timer.daemon = True
            self._timer.start()

    def _settle(self, timed_out=False):
        """The failed turn is over. The chair is degraded, not dead: its next wake is one retry on the same thread. The
        failed turn's input is never replayed. The row goes to OC as mail. A timeout is not evidence the turn ended (REV
        room:275483): when it fires with that turn still the live one, nothing proves it stopped and a retry would start a second
        turn on top of it, so the chair fails loudly instead."""
        with self._rec:
            ep, self._episode = self._episode, None
            if ep is None or self.dead:
                return
            if self._timer:
                self._timer.cancel()
            if timed_out and ep["turn"] and self.turn_id == ep["turn"]:
                return self._fail(f"a systemError, and turn {ep['turn']} neither completed nor went idle in {SETTLE_S:g} s: "
                                  "it may still be running, so no retry is started", recent=list(self._recent))
            with self._turns:
                if ep["turn"]:
                    self._done = (self._done | {ep["turn"]}) if len(self._done) < DONE_KEPT else {ep["turn"]}
                if self.turn_id == ep["turn"]:
                    self.turn_id = None
            self.degraded = {"since": time.strftime("%H:%M:%S"), "turn": ep["turn"], "attempt": None,
                             "spent": {ep["turn"]}}        # spent: turns known failed, never taken for the attempt
            self.state = "idle"
            self._emit(DEGRADED, {"step": "survived", "turn": ep["turn"], "recent": list(self._recent)})

    def _attempt_failed(self, why, turn=None):
        """The one retry on the same thread failed: the chair fails loudly, and a re-ignited seat is `seat op=recover
        action=fresh` (REV room:275565: a bare new thread has no ignition, canon or role). The attempt is cleared first, so a
        second signal for the same failure (the status and the failed turn/completed both come) finds nothing in flight and
        is ignored."""
        with self._rec:
            d = self.degraded
            if self.dead or d is None or d["attempt"] is None:
                return
            d["attempt"] = None
            d["spent"].add(turn)
            return self._fail(f"recovery failed: {why}", recent=list(self._recent))

    def _on_turn_started(self, params):
        with self._rec:
            if not self._episode:
                self._fatal = None                                  # a new turn: errors of the last one no longer count
        self._running((params.get("turn") or {}).get("id"))

    def _on_turn_completed(self, params):
        turn_obj = params.get("turn") or {}
        turn = turn_obj.get("id")
        with self._turns:
            self._done = (self._done | {turn}) if len(self._done) < DONE_KEPT else {turn}
            if turn == self.turn_id:
                self.turn_id = None
        with self._rec:
            d = self.degraded
            if d and d["attempt"] and turn not in d["spent"] and d["attempt"] in (PENDING, turn):
                status = turn_obj.get("status")
                if status == "completed":
                    self.degraded, self._fatal = None, None
                    self._emit(RECOVERED, {"since": d["since"], "turn": turn})
                elif status == "failed":
                    self._attempt_failed("the attempt turn failed", turn)
                else:
                    d["attempt"] = None                             # interrupted: the next wake is the attempt again
            elif self._episode:
                self._settle()

    def _on_item(self, params):
        item = params.get("item") or {}
        if item.get("type") == "fileChange":
            self._patch_snapshot(params, item.get("id"), item.get("changes"))

    def _on_item_done(self, params):
        self._on_item(params)
        item = params.get("item") or {}
        if item.get("type") == "commandExecution":
            self._audit_read(item, params.get("turnId"))

    def _audit_read(self, item, turn):
        """A read-only sandbox reads the whole disk and asks nothing, so a Codex read never reaches the judge (REV room:268565).
        This after-the-fact audit reports named protected paths/credentials, once per finished item except a decline.
        The row names the category, never the command's output or any secret's contents."""
        if item.get("status") == "declined":
            return
        key = item.get("id")
        if key in self._audited:
            return
        if len(self._audited) >= AUDITED_KEPT:
            self._audited.clear()
        self._audited.add(key)
        try:
            tool, command = unwrap(item.get("command") or "")
            word = _audit_secret_word(command, tool, item.get("cwd") or self.cwd, self.cwd)
        except Exception as e:                          # noqa: BLE001 — a check that cannot run is said, never skipped
            self._emit(SECRET_READ_ERROR, {"itemId": key, "turnId": turn, "error": f"{type(e).__name__}: {e}"})
            return
        if word:
            self._emit(SECRET_READ, {"itemId": key, "turnId": turn, "word": word, "status": item.get("status")})

    def _on_patch_updated(self, params):
        """A patch can change after it was announced; the approval judges what it reaches NOW."""
        self._patch_snapshot(params, params.get("itemId"), params.get("changes"))

    def _patch_snapshot(self, params, item, changes):
        thread, turn = params.get("threadId"), params.get("turnId")
        if not item:
            return
        if thread != self.thread_id or turn != self.turn_id:
            self._dropped[item] = ("thread mismatch" if thread != self.thread_id else
                                   "turn mismatch, no turn running" if self.turn_id is None else
                                   "turn mismatch, another turn running")
            return
        self._dropped.pop(item, None)
        old = self._changes.get(item) or {}
        self._changes[item] = {"thread": thread, "turn": turn, "changes": copy.deepcopy(changes),
                               "version": old.get("version", 0) + 1}

    def _on_usage(self, params):
        self.usage = params.get("tokenUsage")
        if self.on_usage is None:
            return
        try:
            self.on_usage(self.thread_id, self._usage_rows(params))
        except Exception as e:                  # noqa: BLE001 — telemetry never costs the chair a notification
            self._emit("room/usageReceiptFailed", {"error": f"{type(e).__name__}: {e}"})

    def _usage_rows(self, params):
        """The receipt rows for one `thread/tokenUsage/updated` (schema v1, room/receipts.py). One `step` per update,
        keyed by boot, epoch and the update's count within it. `total` is the vendor's cumulative figure: a drop is a
        reset or a compaction, recorded as a `compact` row and never subtracted, and the same total twice is NOT a
        duplicate (a zero-use update repeats it). The turn is the one the chair is running, so it is `inferred` unless
        the notification names one. The first update of a chair also leaves a `measure` row naming the params it came
        with, which is the live capture the Codex accounting is waiting on (REV room:165622)."""
        usage = params.get("tokenUsage")
        usage = usage if isinstance(usage, dict) else {}
        total = _count((usage.get("total") or {}).get("totalTokens")) if isinstance(usage.get("total"), dict) else None
        now, rows, stem = int(time.time() * 1000), [], f"codex:{self.chair}.{self.thread_id}:{self._boot}"
        base = {"ts": now, "source": USAGE_SOURCE}
        if not self._seen_usage:
            self._seen_usage = True
            rows.append(dict(base, key=f"{stem}:first", kind="measure",
                             reason=f"first usage event; params {','.join(sorted(params))}; tokenUsage {','.join(sorted(usage))}"[:200]))
        if total is not None and self._total is not None and total < self._total:
            self._epoch, self._updates = self._epoch + 1, 0
            rows.append(dict(base, key=f"{stem}:{self._epoch}:0", kind="compact", reason="reset", epoch=self._epoch,
                             total_tokens=total))
        if total is not None:
            self._total = total
        self._updates += 1
        row = dict(base, key=f"{stem}:{self._epoch}:{self._updates}", kind="step", epoch=self._epoch)
        if total is not None:
            row["total_tokens"] = total
        with self._turns:
            turn = self.turn_id
        named = params.get("turnId")
        if isinstance(named, str) and named:
            row.update(turn_id=named, turn_source="vendor")
        elif turn:
            row.update(turn_id=turn, turn_source="inferred")
        if isinstance(self.model_effective, str):
            row["model"] = self.model_effective
        if _count(usage.get("modelContextWindow")) is not None:
            row["context_window"] = usage["modelContextWindow"]
        use, all_zero = usage_counts(usage.get("last"))
        if use:
            row["usage"] = use
        if all_zero:       # live 10-2: a compaction's own count looks exactly like this; call it that only when one was announced
            row["reason"] = f"zero components with a nonzero total: {'compaction' if self._compacted else 'unknown'}"
        self._compacted = False
        rows.append(row)
        return rows

    _HANDLERS = {"thread/status/changed": _on_status, "turn/started": _on_turn_started,
                 "turn/completed": _on_turn_completed, "item/started": _on_item, "item/completed": _on_item_done,
                 "item/fileChange/patchUpdated": _on_patch_updated, "thread/tokenUsage/updated": _on_usage,
                 "error": _on_error}

    def _request(self, method, params):
        if method in APPROVALS:
            kind = APPROVALS[method]
            try:
                decision, targets, rungs, why = self._approve(kind, params)
            except Exception as e:                 # noqa: BLE001 — a ladder that fails never approves
                decision, targets, rungs = "decline", [], [f"error: {type(e).__name__}"]
                why = f"the room's ladder failed ({type(e).__name__}), so it declined the call unjudged."
            self._mediated(kind, params, decision, targets, rungs)
            reply = Reply(decision=decision)
            if decision == "decline":              # oc#282: the wire carries no reason, so the Rpc steers it after the write
                reply.after = lambda rpc: self._steer_denial(rpc, params, why)
            return reply
        if method == QUESTION:
            self._emit(ASKED, {"turnId": params.get("turnId"), "itemId": params.get("itemId"),
                                                  "questions": [q.get("question") for q in params.get("questions") or []]})
            return {"answers": {q.get("id"): {"answers": [ASK_THE_ROOM]} for q in params.get("questions") or []}}
        if method == ELICIT and params.get("serverName") == "room":
            return {"action": "accept", "content": {}, "_meta": None}
        if method == ELICIT and params.get("serverName") == WALLABY:
            return self._wallaby(params)
        if method == ELICIT and params.get("serverName") == NODE_REPL:
            return self._node_repl(params)
        if method in BREACHES:
            why = f"manifest breach: the app-server sent {method}, whose feature is pinned off"
            self._refused(method, params, why)
            self._fail(why)
            raise CodexError(f"{method} is not served by this room")
        if method == ELICIT:
            self._refused(method, params, f"an elicitation from MCP server {params.get('serverName')!r}, not the room")
            return {"action": "decline", "content": None, "_meta": None}
        self._refused(method, params, "not served by this room")
        raise CodexError(f"{method} is not served by this room")

    def _wallaby(self, params):
        """A canon call, judged as the Claude tool it is (mcp__tsar__<name>, the same rows), before it
        runs. accept only on the ladder's allow. A request it cannot map exactly is declined unjudged, with the why."""
        meta = params.get("_meta") or {}
        args = meta.get("tool_params")
        m = ELICIT_TOOL.fullmatch(params.get("message") or "")
        if meta.get("codex_approval_kind") != "mcp_tool_call" or not isinstance(args, dict):
            why = "a tsar elicitation that is not a tool call with structured args"
        elif not m or m.group(1) != WALLABY:
            said = redact(params.get("message") or "", self.token)
            why = f"a tsar elicitation whose wording does not name it exactly: {said!r}"
        elif m.group(2) not in WALLABY_TOOLS:
            why = f"tsar tool {m.group(2)!r} is not one the canon server serves"
        else:
            tool = f"mcp__{WALLABY}__{m.group(2)}"
            try:
                v = self.judge(self.chair, tool, args, self.cwd, params.get("itemId"))
                decision, rung = ("accept" if v["decision"] == "allow" else "decline"), v.get("rung")
            except Exception as e:                 # noqa: BLE001 — a ladder that fails never approves
                decision, rung = "decline", f"error: {type(e).__name__}"
            self._mediated("wallaby", params, decision, [tool], [rung])
            return {"action": decision, "content": {} if decision == "accept" else None, "_meta": None}
        self._refused(ELICIT, params, why)
        return {"action": "decline", "content": None, "_meta": None}

    def _node_repl(self, params):
        """A node_repl `js` call, judged as mcp__node_repl__js with its WHOLE structured args (the code text and any other key,
        none dropped) before it runs. `js` is arbitrary Node, so the rules never auto-allow it: Browser escalates it to @OC with
        the code visible, no Browser denies it, and a request this cannot map exactly is declined unjudged, with the why."""
        meta = params.get("_meta") or {}
        args = meta.get("tool_params")
        m = ELICIT_TOOL.fullmatch(params.get("message") or "")
        origin, failed = self._origin_ask(params, meta, args) if self.browser else (None, None)
        if origin is not None:
            return self._judge_origin(params, origin)
        if not self.browser:
            why = "node_repl is not served to a chair that did not hold Browser at spawn"
        elif failed:
            why = f"origin ask refused: {failed}"
        elif meta.get("codex_approval_kind") != "mcp_tool_call" or not isinstance(args, dict):
            why = "a node_repl elicitation that is not a tool call with structured args"
        elif not m or m.group(1) != NODE_REPL or m.group(2) != "js":
            why = "a node_repl elicitation whose wording does not name the server and the js tool exactly"
        elif not isinstance(args.get("code"), str) or not args["code"].strip():
            why = "a node_repl js call whose code is not a non-empty string"
        elif hidden := [k for k in PREVIEW_SELECTORS if k in args]:
            why = f"a node_repl js call carrying {', '.join(hidden)}, which the approval card would show instead of the code"
        else:
            tool = f"mcp__{NODE_REPL}__js"
            try:
                v = self.judge(self.chair, tool, args, self.cwd, params.get("itemId"))
                decision, rung = ("accept" if v["decision"] == "allow" else "decline"), v.get("rung")
            except Exception as e:                 # noqa: BLE001 — a ladder that fails never approves
                decision, rung = "decline", f"error: {type(e).__name__}"
            self._mediated("node_repl", params, decision, [tool], [rung])
            return {"action": decision, "content": {} if decision == "accept" else None, "_meta": None}
        self._refused(ELICIT, params, why)
        return {"action": "decline", "content": None, "_meta": None}

    @staticmethod
    def _origin_ask(params, meta, args):
        """-> (origin, failed). The origin the plugin's origin gate asks about, or None for any other shape; when the request is
        origin-shaped (the message or the tool name says so) and a check fails, `failed` is that first check's label, never a value.
        Exact: form mode, the connector, tool and kind the plugin sends, tool_params holding only the origin, the same https
        origin in the message, the meta and the params (no userinfo, path, query or fragment), and requestedSchema absent, null,
        {} or the protocol's empty form (type object, no properties)."""
        m = ORIGIN_MSG.fullmatch(params.get("message") or "")
        if not m and meta.get("tool_name") != "access_browser_origin":
            return None, None
        schema = params.get("requestedSchema")
        for label, ok in (
                ("message", m is not None),
                ("mode", params.get("mode") in (None, "form")),
                ("kind", meta.get("codex_approval_kind") == "mcp_tool_call"),
                ("connector", meta.get("connector_id") == "browser-use" and m is not None and meta.get("connector_name") == m.group(1)),
                ("tool", meta.get("tool_name") == "access_browser_origin"),
                ("tool_params", isinstance(args, dict) and set(args) == {"origin"} and m is not None and args["origin"] == m.group(2)),
                ("meta_origin", m is not None and meta.get("origin") == m.group(2)),
                ("schema", schema in (None, {}, EMPTY_FORM))):
            if not ok:
                return None, label
        try:
            parsed = urllib.parse.urlsplit(m.group(2))
            port = parsed.port
        except ValueError:
            return None, "origin_form"
        host = parsed.hostname
        if parsed.scheme != "https" or not host or parsed.username is not None or parsed.path or parsed.query or parsed.fragment \
                or m.group(2) != "https://" + host + (f":{port}" if port else ""):
            return None, "origin_form"
        return m.group(2), None

    def _judge_origin(self, params, origin):
        """One origin, judged as mcp__node_repl__origin and shown as "<origin> for this Codex conversation": the plugin may keep an
        accepted grant for the seat's conversation (orch D48). A plain accept only, with no persist or reviewer metadata."""
        tool = f"mcp__{NODE_REPL}__origin"
        try:
            v = self.judge(self.chair, tool, {"origin": origin, "for": "this Codex conversation"}, self.cwd, params.get("itemId"))
            decision, rung = ("accept" if v["decision"] == "allow" else "decline"), v.get("rung")
        except Exception as e:                 # noqa: BLE001 — a ladder that fails never approves
            decision, rung = "decline", f"error: {type(e).__name__}"
        self._mediated("node_repl", params, decision, [f"{tool} {origin} for this Codex conversation"], [rung])
        return {"action": decision, "content": {} if decision == "accept" else None, "_meta": None}

    def _refused(self, method, params, why):
        """Every server request the adapter turns down is said in the log, so a refusal is never silent."""
        self._emit(DECLINED, {"method": method, "why": why,
                                                 "turnId": params.get("turnId"), "server": params.get("serverName")})

    def _mediated(self, kind, params, decision, targets, rungs):
        """Every approval the room answers for this chair is in the log, allows at L1 included: a Codex approval
        is a mutation, rare, and its record is the proof the room mediated it (oc `_316`)."""
        self._emit(MEDIATED, {"kind": kind, "decision": decision, "targets": targets,
                                                 "rungs": rungs, "itemId": params.get("itemId"),
                                                 "turnId": params.get("turnId")})

    def _approve(self, kind, params):
        """-> (accept | decline, what was judged, the rung of each judgement, why a decline). accept only when every
        path the change reaches is allowed; anything unknown is a decline, by the adapter itself."""
        cwd, item = params.get("cwd") or self.cwd, params.get("itemId")
        if kind == "shell":
            if params.get("kind", "command") != "command":
                return "decline", [], ["adapter"], "stdin target context unavailable; not a command permission"
            tool, inner = unwrap(params.get("command") or "")
            if not inner:
                return "decline", [], ["adapter"], "the room could not read a command to judge, so it declined it unasked."
            action = {"method": "item/commandExecution/requestApproval", "params": copy.deepcopy(params)}
            v = self.judge(self.chair, tool, {"command": inner}, cwd, item, action_context=action)
            return ("accept" if v["decision"] == "allow" else "decline"), [inner], [v.get("rung")], _why(v)
        snapshot = copy.deepcopy(self._changes.get(item))
        if params.get("grantRoot") is not None:
            return "decline", [], ["adapter"], "session-wide patch grant is unavailable; only one patch may be approved"
        changes = snapshot.get("changes") if snapshot else None
        if (not snapshot or snapshot["thread"] != params.get("threadId") or snapshot["turn"] != params.get("turnId")
                or not isinstance(changes, list) or not changes):
            why = f"complete patch unavailable for this thread, turn and item ({self._unseen(params, snapshot)})"
            self._refused("item/fileChange/requestApproval", params, why)  # the mediated row has no why; a steer can be skipped
            return "decline", [], ["adapter"], why
        for change in changes:
            change_kind = change.get("kind") if isinstance(change, dict) else None
            if (not isinstance(change, dict) or not isinstance(change.get("path"), str) or not change["path"]
                    or not isinstance(change.get("diff"), str) or not isinstance(change_kind, dict)
                    or change_kind.get("type") not in ("add", "update", "delete")
                    or (change_kind.get("move_path") is not None and
                        (change_kind["type"] != "update" or not isinstance(change_kind["move_path"], str)
                         or not change_kind["move_path"]))):
                return "decline", [], ["adapter"], "complete patch bytes or change kind unavailable; no path-only permission"
        paths = list(dict.fromkeys(_reached(changes)))
        checks = []
        for change in changes:
            mutation = change["kind"]
            destination = mutation.get("move_path")
            checks.append({"tool_name": "Write", "tool_input": {
                "file_path": change["path"], "mutation": "move" if destination else mutation["type"]}})
            if destination:
                checks.append({"tool_name": "Write", "tool_input": {"file_path": destination, "mutation": "add"}})
        action = {"method": "item/fileChange/requestApproval", "params": copy.deepcopy(params), "changes": changes,
                  "checks": checks}
        v = self.judge(self.chair, "Write", checks[0]["tool_input"], cwd, item, action_context=action)
        current = self._changes.get(item)
        if current != snapshot or self.thread_id != snapshot["thread"] or self.turn_id != snapshot["turn"]:
            return "decline", paths, [v.get("rung")], "patch changed while held; the approved snapshot cannot run"
        why = _why(v)
        if v["decision"] != "allow":
            why = f"{', '.join(paths)}: {why}"
        return ("accept" if v["decision"] == "allow" else "decline"), paths, [v.get("rung")], why

    def _unseen(self, params, snapshot):
        """Which check left a patch approval without its patch, in fixed words: no ids and no patch bytes."""
        if not snapshot:
            dropped = self._dropped.get(params.get("itemId"))
            return f"announcement dropped: {dropped}" if dropped else "never announced"
        if snapshot["thread"] != params.get("threadId"):
            return "request names another thread"
        if snapshot["turn"] != params.get("turnId"):
            return "request names another turn"
        return "announced changes empty or not a list"

    def _steer_denial(self, rpc, params, why):
        """oc#282: say a decline's reason in the declined turn, because the wire's reply carries only the decision and
        the chair would otherwise see "rejected by user". Runs on the Rpc that wrote the decline, after the write, and
        steers the turn the approval named, never the chair's current one. Once, no retry: a skip or failure is one
        metadata row (never the reason), and the decline stands either way."""
        item, turn, thread = params.get("itemId"), params.get("turnId"), params.get("threadId")
        with self._turns:
            ended = turn in self._done or self.turn_id not in (None, turn)
        if rpc is not self.rpc or self.dead:
            outcome = "skipped: the app-server that asked is no longer this chair's"
        elif self.is_current is not None and not self.is_current():
            outcome = "skipped: this generation is no longer the chair's current occupant"
        elif not turn or not thread or thread != self.thread_id:
            outcome = "skipped: the request named no turn, or another thread"
        elif ended:
            outcome = "skipped: its turn is no longer the running one"
        else:
            text = (f"ROOM DENIED the call in item {item or '(unnamed)'}. It was declined, not approved, and it did not run. "
                    f"{why}")
            try:
                rpc.request("turn/steer", {"threadId": thread, "expectedTurnId": turn, "input": _text(text)})
                outcome = "steered"
            except Exception as e:                  # noqa: BLE001 — the decline is already written; this only reports
                outcome = f"steer failed: {type(e).__name__}"      # the class only: a vendor error can echo the input
        self._emit(STEERED, {"itemId": item, "turnId": turn, "outcome": outcome})


def _why(verdict):
    """The ladder's own words for a deny, fix included (oc#282); with none given, only the rung that declined."""
    return verdict.get("reason") or f"the room's rules declined it at {verdict.get('rung') or 'an unnamed rung'}."


def judge_payload(tool, tool_input, cwd, item_id, session=None):
    """The ladder's payload for a Codex approval (approve.PAYLOAD_KEYS). `session` is the thread id the adapter read
    from its own connection; without one it is left out, and the audit records "unknown" rather than a guess."""
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": cwd, "tool_use_id": item_id}
    if session:
        payload["session_id"] = session
    return payload


def _text(text):
    return [{"type": "text", "text": text, "text_elements": []}]


def _reached(changes):
    """Every path a file change reaches: its own, and an update's move or rename destination."""
    paths = []
    for c in changes or []:
        paths.append(c.get("path"))
        paths.append((c.get("kind") or {}).get("move_path"))
    return [p for p in paths if p]


class Track:
    """One chair generation's view of the Ledger, as Rpc takes it: record(proc) -> key, close(key)."""

    def __init__(self, ledger, chair, generation):
        self.ledger, self.chair, self.generation = ledger, chair, generation

    def record(self, proc):
        return self.ledger.record(proc, self.chair, self.generation)

    def close(self, key):
        self.ledger.close(key)


class Ledger:
    """oc#104 slice 2: every app-server this room started and has not seen exit, by identity, on disk. An app-server
    outlives a daemon that is killed (its stdio just goes quiet), holding its thread, and the next boot's resume then
    meets that thread held: 64608, 35956 and 50668 on 9-26. The next boot sweeps them before it resumes anyone.
    Rows are OPEN only: a proven exit deletes its row. {"<pid>.<created>": {pid, created, chair, generation, boot_id,
    at}}; `created` is the process's creation time, so a reused pid never matches (shim.alive)."""

    def __init__(self, path, boot_id):
        self.path, self.boot_id, self._lock = str(path), boot_id, threading.Lock()

    def track(self, chair, generation):
        """What one CodexChair records its app-servers with (Rpc's `track`)."""
        return Track(self, chair, generation)

    def record(self, proc, chair, generation):
        """-> the row's key. Raises when the identity cannot be read or written: the caller stops that process.
        Windows identifies a process by its handle and POSIX by its pid (room/shim.created_at says which it takes)."""
        identity = int(proc._handle) if sys.platform == "win32" else proc.pid
        created = shim.created_at(identity)
        if not created:
            raise OSError(f"no creation time for pid {proc.pid}")
        key = f"{proc.pid}.{created}"
        with self._lock:
            rows = self._read()
            rows[key] = {"pid": proc.pid, "created": created, "chair": chair, "generation": generation,
                         "boot_id": self.boot_id, "at": time.time()}
            self._write(rows)
        return key

    def close(self, key):
        """A proven exit. A write that fails leaves the row, which the next boot finds gone and closes."""
        with self._lock:
            try:
                rows = self._read()
                if rows.pop(key, None) is not None:
                    self._write(rows)
            except OSError:
                pass

    def sweep(self):
        """At boot, before any resume: every row an EARLIER boot left open is ended by identity (shim.end_by_identity)
        and closed, unless that could not be proven: then it stays open. -> [row + {"result"}]."""
        with self._lock:
            rows = self._read()
        out = []
        for key, row in rows.items():
            if row.get("boot_id") == self.boot_id:
                continue
            result = shim.end_by_identity(row["pid"], row["created"])
            if not result.startswith("NOT"):
                self.close(key)
            out.append(dict(row, result=result))
        return out

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {}

    def _write(self, rows):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=1)
        os.replace(tmp, self.path)


def _archive_children(rpc, parent):
    """Find room-owned subagents by their recorded parent chain, deepest first."""
    rows, cursor, seen = [], None, set()
    while True:
        params = {"limit": 100, "archived": False, "useStateDbOnly": True,
                  "sourceKinds": ["subAgent", "subAgentReview", "subAgentCompact",
                                  "subAgentThreadSpawn", "subAgentOther"]}
        if cursor:
            params["cursor"] = cursor
        page = rpc.request("thread/list", params, timeout=60) or {}
        rows.extend(page.get("data") or [])
        next_cursor = page.get("nextCursor")
        if not next_cursor:
            break
        if next_cursor in seen:
            raise CodexError("thread/list repeated a cursor while finding archive children")
        seen.add(next_cursor)
        cursor = next_cursor
    owned = {r.get("id"): r for r in rows if isinstance(r, dict) and r.get("id")
             and r.get("originator") == "tsar-room"
             and isinstance(r.get("source"), dict) and "subAgent" in r["source"]}
    depth, frontier = {}, {parent}
    while frontier:
        following = {tid for tid, row in owned.items() if row.get("parentThreadId") in frontier
                     and tid not in depth and tid != parent}
        for tid in following:
            depth[tid] = 1 + max((depth.get(owned[tid]["parentThreadId"], 0), 0))
        frontier = following
    return sorted(depth, key=lambda tid: (-depth[tid], tid))


# P42-3: a sweep of this room's own finished threads. Every room on the box shares ~/.codex and the "tsar-room" originator, so the
# originator alone proves nothing: a thread is swept only when its cwd is inside a root THIS room owns, it names no occupant this
# room holds, the app-server reads it as not loaded, and it has been quiet for SWEEP_QUIET_S (a start in flight has no id recorded
# yet). Anything else is left alone and counted by reason. The owner's own Desktop threads fail the originator test.
SWEEP_QUIET_S = 1800
SWEEP_EVERY_S = 6 * 3600
SWEEP_MAX = 200                 # archives per sweep: the rest wait for the next one
SUBAGENT_KINDS = ["subAgent", "subAgentReview", "subAgentCompact", "subAgentThreadSpawn", "subAgentOther"]


def _list_threads(rpc, **extra):
    """Every unarchived thread the app-server lists, paged. Raises on a repeated cursor or a failed page: a partial list is
    never swept."""
    rows, cursor, seen = [], None, set()
    while True:
        params = dict({"limit": 100, "archived": False}, **extra)
        if cursor:
            params["cursor"] = cursor
        page = rpc.request("thread/list", params, timeout=60) or {}
        rows.extend(r for r in page.get("data") or [] if isinstance(r, dict))
        cursor = page.get("nextCursor")
        if not cursor:
            return rows
        if cursor in seen:
            raise CodexError("thread/list repeated a cursor during the archive sweep")
        seen.add(cursor)


def _inside(path, roots):
    try:
        p = os.path.normcase(os.path.realpath(str(path)))
        for root in roots:
            r = os.path.normcase(os.path.realpath(str(root))).rstrip("\\/")
            if p == r or p.startswith(r + os.sep):
                return True
    except (TypeError, ValueError, OSError):
        pass
    return False


def _ancestor_held(row, by_id, live):
    """Whether any ancestor of `row` (its parentThreadId chain) is held, is not in the list (unreadable), or the chain loops: a child
    is never swept under a live or unknowable parent."""
    seen, parent = set(), row.get("parentThreadId")
    while parent:
        if parent in live or parent in seen or parent not in by_id:
            return True
        seen.add(parent)
        parent = by_id[parent].get("parentThreadId")
    return False


def sweep_plan(rows, roots, live, now, quiet_s=SWEEP_QUIET_S):
    """-> (the ids safe to archive, a Counter of why each other row was left). Pure: `rows` are thread/list rows, `roots` the
    directories this room owns, `live` the thread ids this room holds. Every doubt (no id, no cwd, no status, an age that cannot
    be read) leaves the thread."""
    ids, left = [], collections.Counter()
    by_id = {r["id"]: r for r in rows if r.get("id")}
    for r in rows:
        tid = r.get("id")
        status = r.get("status")
        kind = status.get("type") if isinstance(status, dict) else status
        stamp = r.get("updatedAt") or r.get("createdAt")
        if not tid:
            left["no id"] += 1
        elif r.get("originator") != "tsar-room":
            left["another originator"] += 1
        elif not r.get("cwd"):
            left["no cwd"] += 1
        elif not _inside(r["cwd"], roots):
            left["another room's or unowned cwd"] += 1
        elif tid in live:
            left["held by this room"] += 1
        elif _ancestor_held(r, by_id, live):
            left["a parent is held or unreadable"] += 1
        elif kind != "notLoaded":
            left[f"status {kind!r}"] += 1
        elif not isinstance(stamp, (int, float)) or not stamp:
            left["no timestamp"] += 1
        elif now - (stamp / 1000 if stamp > 1e11 else stamp) < quiet_s:
            left["touched recently"] += 1
        else:
            ids.append(tid)
    return ids, left


class Fleet:
    """Codex's factory: one CodexAdapter per chair, and what they share. The binary is checked on every spawn;
    its schema once per daemon, because generating it takes seconds and the binary's hash already pins what
    generated it. It remembers every app-server it started, so a daemon stopping stops them; with a `ledger`, a
    daemon that is killed instead leaves their identities for the next boot's sweep."""

    def __init__(self, names, workspace_of, judge, on_event=None, manifest=MANIFEST, factory=CodexChair,
                 validate=True, model_of=None, ledger=None, manifest_of=None, browser_of=None):
        self.ledger = ledger
        # chair -> whether it holds the Browser permission NOW (read at each spawn). None: no chair does, the launch every
        # chair had before route A. A grant reaches a chair at its next spawn; a revoke bites at once in the per-call judge.
        self.browser_of = browser_of or (lambda chair: False)
        self.receipt = None             # set by __main__: (chair, generation, batch) -> the room's usage-receipt intake
        self.current = None             # set by __main__: (chair, generation) -> whether that generation is the chair's current occupant
        self.screens = None             # set by __main__: the chairs root each generation's read-only Screen lives under (None: no Screen)
        self.names = tuple(names)
        self.workspace_of, self.judge, self.on_event = workspace_of, judge, on_event
        # chair -> the model it runs (RoomConfig.model_of). None: the spawn is refused (a thread never inherits one).
        self.model_of = model_of or (lambda chair: None)
        self.manifest, self.factory, self.validate = manifest, factory, validate
        # The current chair's launch row can change after a rollout or rollback. Resolve it for each spawn.
        self.manifest_of = manifest_of or (lambda chair: self.manifest)
        self.adapters, self.started, self._schema_ok, self._lock = {}, [], False, threading.Lock()
        self.archive_event = None        # (chair, thread_id, result): bound by the room
        self._archive_later = {}          # terminal threads awaiting this chair's next app-server in this run
        self.live_threads = None          # set by the room: () -> the thread ids its occupants hold (Occupancy.live_thread_ids)
        self.own_roots = lambda: ()       # set by the room: the directories besides each chair's workspace this room owns
        self._swept_at, self._sweeping = 0.0, False
        self.restored = False             # set by the room once o.restore() returns: no sweep runs before it
        self._starting = collections.Counter()     # thread ids a start is resuming: held from before thread/resume until it is in `started`

    def active_threads(self):
        """The threads a live app-server or an in-flight resume holds NOW. Never the room's persisted seating ids: a stopped seat's
        thread is only history, and it is the one to archive."""
        with self._lock:
            started = list(self.started)
            held = {t for t, n in self._starting.items() if n > 0}
        return held | {c.thread_id for c in started if c.thread_id and c.rpc is not None and c.rpc.proc.poll() is None}

    def _held_threads(self):
        """Every thread this room holds now: its occupants' (when the room says) and every live app-server's own."""
        return set(self.live_threads() if self.live_threads else ()) | self.active_threads()

    def _live_rpc(self):
        """Any live app-server: thread/archive is store-wide, so it can archive a thread whose own seat has none running."""
        with self._lock:
            started = list(self.started)
        return next((c.rpc for c in started if c.rpc is not None and c.rpc.proc.poll() is None), None)

    def archive_sweep(self, rpc, now=None, dry=False):
        """P42-3: -> {"archive": ids, "left": {reason: n}, "archived": n, "failed": [..]}. Lists every unarchived thread (the default
        kinds, then the subagent kinds, so a child gets the same test as its parent), plans with sweep_plan, and unless `dry` archives
        at most SWEEP_MAX of them, each re-checked against the held set just before its call. Any failure to list stops the sweep
        with nothing archived."""
        now = time.time() if now is None else now
        rows = {r["id"]: r for r in _list_threads(rpc) + _list_threads(rpc, sourceKinds=SUBAGENT_KINDS) if r.get("id")}
        roots = [self.workspace_of(c) for c in self.names] + list(self.own_roots())
        ids, left = sweep_plan(list(rows.values()), roots, self._held_threads(), now)
        out = {"archive": ids, "left": dict(left), "archived": 0, "failed": []}
        if dry:
            return out
        for tid in ids[:SWEEP_MAX]:
            held = self._held_threads()
            if tid in held or _ancestor_held(rows[tid], rows, held):       # a parent resumed since planning still saves its child
                out["left"]["held by this room"] = out["left"].get("held by this room", 0) + 1
                continue
            try:
                rpc.request("thread/archive", {"threadId": tid}, timeout=60)
                out["archived"] += 1
            except Exception as e:  # noqa: BLE001 - sidebar clutter is logged, never allowed to fail a seat
                out["failed"].append(f"{tid}: {type(e).__name__}: {e}")
        return out

    def _sweep_due(self, handle):
        """One background sweep per SWEEP_EVERY_S on a live app-server, never two at once."""
        rpc = getattr(handle, "rpc", None)
        with self._lock:
            if (self._sweeping or rpc is None or self.live_threads is None      # no held-set from the room: never sweep
                    or not self.restored                                        # before o.restore(), later chairs' ids sit only in seating
                    or time.time() - self._swept_at < SWEEP_EVERY_S):
                return
            self._sweeping = True

        def run():
            try:
                out = self.archive_sweep(rpc)
                left = ", ".join(f"{n} {why}" for why, n in sorted(out["left"].items())) or "none"
                failed = f"; {len(out['failed'])} failed: {out['failed'][0]}" if out["failed"] else ""
                self._archive_result("room", "sweep", f"archived {out['archived']} of {len(out['archive'])} finished room threads; left: {left}{failed}")
            except Exception as e:  # noqa: BLE001
                self._archive_result("room", "sweep", f"list failed, nothing archived: {type(e).__name__}: {e}")
            finally:
                with self._lock:
                    self._swept_at, self._sweeping = time.time(), False
        threading.Thread(target=run, name="codex-archive-sweep", daemon=True).start()

    def archive_terminal(self, chair, thread_id, handle=None, later=True):
        """Archive a finished room thread on an existing app-server, never launch one for cleanup."""
        if not thread_id:
            return
        rpc = getattr(handle, "rpc", None)
        if rpc is None or rpc.proc.poll() is not None:
            rpc = self._live_rpc()
        if rpc is None:
            if later:
                with self._lock:
                    self._archive_later.setdefault(chair, set()).add(thread_id)
            self._archive_result(chair, thread_id, "waiting for next app-server" if later else "no app-server; manual sweep")
            return
        try:
            children = _archive_children(rpc, thread_id)
        except Exception as e:
            children = []
            self._archive_result(chair, thread_id, f"child lookup failed; main only: {type(e).__name__}: {e}")
        failed = []
        for tid in [*children, thread_id]:
            try:
                rpc.request("thread/archive", {"threadId": tid}, timeout=60)
            except Exception as e:  # sidebar clutter is logged, never allowed to fail the seat
                failed.append(f"{tid}: {type(e).__name__}: {e}")
        self._archive_result(chair, thread_id, f"failed {', '.join(failed)}" if failed else
                             f"archived with {len(children)} child thread(s)")

    def _archive_result(self, chair, thread_id, result):
        if self.archive_event:
            try:
                self.archive_event(chair, thread_id, result)
            except Exception as e:
                print(f"Codex archive result could not be logged for {thread_id}: {type(e).__name__}", flush=True)

    def archive_waiting(self, chair, handle):
        with self._lock:
            waiting = self._archive_later.pop(chair, set())
        for thread_id in sorted(waiting):
            if thread_id != handle.thread_id:
                self.archive_terminal(chair, thread_id, handle, later=False)
        self._sweep_due(handle)

    def handles(self, chair):
        return chair in self.names

    def adapter(self, chair):
        """The chair's one adapter: made on the first ask, the same object after."""
        if not self.handles(chair):
            raise AdapterError(f"{chair} is not a Codex chair; the fleet holds {list(self.names)}", status=400)
        with self._lock:
            if chair not in self.adapters:
                self.adapters[chair] = CodexAdapter(chair, self)
            return self.adapters[chair]

    def add(self, chair):
        """A Codex seat added live (oc#50, room/seatreg.py, its one caller). -> its adapter."""
        with self._lock:
            if chair not in self.names:
                self.names += (chair,)
        return self.adapter(chair)

    def make(self, chair, model_of=None, manifest=None):
        """oc#264: an adapter of its own for ONE generation (not the chair's singleton), on `model_of`'s model. The chair's
        name joins the fleet, and leaves it with `remove` once no Codex generation of it runs. `manifest`: a registered
        vendor candidate's pins (room/vendors.py); that generation checks and runs ITS binary and schema, never the fleet's."""
        with self._lock:
            if chair not in self.names:
                self.names += (chair,)
        return CodexAdapter(chair, self, model_of, manifest)

    def remove(self, chair):
        """A Codex seat removed live. The registry removes only a vacant seat, so no app-server of it is running."""
        with self._lock:
            self.names = tuple(n for n in self.names if n != chair)
            self.adapters.pop(chair, None)

    def check(self):
        """Raises CodexError, naming both hashes, when the binary or its schema is not the pinned one."""
        with self._lock:
            if self.validate:
                check_binary(self.manifest)
                if not self._schema_ok:
                    check_schema(self.manifest)
                    self._schema_ok = True

    def stop_all(self):
        with self._lock:
            started, self.started = list(self.started), []
        for c in started:
            c.stop()


class CodexAdapter:
    """Lane H (p5 §7.2): Codex chairs on app-servers the daemon owns. A handle is one CodexChair; the room holds
    it (occupancy.py) and hands it to each verb, so two occupants of one chair are two handles, never one slot."""
    vendor, lane, seat, host = "codex", "H", "CX", "app-server"
    wake_busy = "steer"                       # G50: a busy, quiet chair is reached by turn/steer, never a second turn/start
    resumes_at_boot = True         # its app-server dies with the daemon that owns its stdio; its thread does not
    SPAWN_MODES = ("fresh", "resume")
    TAILER = TranscriptTailer(rollout.compact_line)      # the tile's reader: the thread's own rollout

    @staticmethod
    def transcript_of(row, store, log=None):
        """The thread's rollout, as the app-server named it at spawn (meta.rollout). Raises rollout.NotRecorded."""
        return rollout.locate(log, row)

    def __init__(self, chair, fleet, model_of=None, manifest=None):
        self.chair, self.fleet = chair, fleet
        self.model_of = model_of or (lambda chair: fleet.model_of(chair))   # oc#264: a target's adapter carries its own
        self.sink = fleet.on_event
        self.manifest, self._schema_ok = manifest, None       # a target's pins, and the schema identity checked here

    def _manifest(self):
        return self.manifest if self.manifest is not None else self.fleet.manifest_of(self.chair)

    def promoted(self):
        """A target handoff is now current: subsequent starts follow its durable launch row."""
        self.manifest = None

    def _check(self, manifest=None):
        """The fleet's check, or for a candidate generation its OWN pins: binary every spawn, schema once per adapter (one
        adapter is one generation of one identity, so the fleet's or another identity's success is never reused)."""
        manifest = manifest if manifest is not None else self._manifest()
        if manifest is self.fleet.manifest:
            return self.fleet.check()
        if self.fleet.validate:
            check_binary(manifest)
            schema_key = (manifest["exe"], manifest["exe_sha256"], manifest["schema_sha256"])
            if self._schema_ok != schema_key:
                check_schema(manifest)
                self._schema_ok = schema_key

    def capabilities(self):
        return {"spawn": SUPPORTED, "stop": SUPPORTED, "deliver": SUPPORTED, "nudge": BEST_EFFORT,
                "interrupt": SUPPORTED, "observe": SUPPORTED, "state": SUPPORTED, "usage": SUPPORTED,
                "approvals": SUPPORTED}

    def handle_of(self, row):
        """An app-server does not outlive the daemon that owned it: a recorded row has no live handle."""
        return None

    def spawn(self, req):
        """Start (or resume) an occupant on its own fresh app-server. -> (echo, handle). Raises AdapterError naming
        why when a manifest check or a gate refuses; the app-server it started is stopped first. The room decides
        what happens to any other occupant of the chair; this starts one and touches no other."""
        if req.mode not in self.SPAWN_MODES:
            raise Unsupported(f"{self.chair}: a Codex chair's {req.mode} is not built")
        f = self.fleet
        model = self.model_of(self.chair)
        if not model:
            raise AdapterError(f"{self.chair}: no model named for this chair; the room names it (RoomConfig.model_of) "
                               "and a thread never inherits one", status=400)
        cwd = str(f.workspace_of(self.chair))
        os.makedirs(cwd, exist_ok=True)
        manifest = self._manifest()
        try:
            self._check(manifest)
        except CodexError as e:
            raise AdapterError(str(e)) from e

        def judge(chair, tool, tool_input, cwd_, item, **kw):
            # The principal is the chair AND this occupant's generation: a predecessor's app-server asking is
            # fenced by the lease, a stale one refused, and the model never names its own generation. The session is
            # this connection's thread id, read at call time, never anything the model sent.
            return f.judge(chair, tool, tool_input, cwd_, item, generation=req.generation, session=c.thread_id, **kw)

        track = {"track": f.ledger.track(self.chair, req.generation)} if f.ledger is not None else {}
        view = open_screen(self.chair, req.generation, f.screens) if f.screens is not None else None

        def on_event(chair, method, params):
            self._emit(chair, method, params, req.generation)
            if view is not None:
                show_screen(view, chair, method, params, req.generation)
        c = f.factory(self.chair, cwd, f"{req.origin}/mcp", req.token, judge, on_event=on_event,
                      manifest=manifest, validate=False, model=model, title=self._title(req.generation),
                      browser=bool(f.browser_of(self.chair)), **track)
        c.screen = view
        if f.current is not None:
            c.is_current = lambda: f.current(self.chair, req.generation)
        if f.receipt is not None:
            c.on_usage = lambda thread_id, rows: f.receipt(self.chair, req.generation, {
                "v": 1, "session_id": thread_id or "", "counts": {}, "rows": rows})
        if req.resume:                                       # P42-3: the thread being resumed is held through the start, so a sweep never takes it
            with f._lock:
                f._starting[req.resume] += 1
        try:
            try:
                thread = c.start(req.resume)
            except Exception as e:
                c.stop()                                     # never leave an app-server nobody holds
                if isinstance(e, CodexError):
                    raise AdapterError(str(e)) from e
                raise
            with f._lock:
                f.started.append(c)
        finally:
            if req.resume:
                with f._lock:
                    f._starting[req.resume] -= 1
        f.archive_waiting(self.chair, c)
        return ({"chair": self.chair, "action": "resume" if req.resume else "spawn", "session_id": thread, "vendor": self.vendor,
                 "model": c.model_effective,                  # the app-server's own word, checked equal to the request
                 "exe": {"path": manifest["exe"],       # the binary this generation launched (vendors.py)
                         "sha256": manifest["exe_sha256"]},
                 "workspace": cwd, "pid": c.rpc.proc.pid if c.rpc else None, "rollout": c.rollout,
                 "at": config.wh_stamp()}, c)

    def _title(self, generation):
        """P37-22: the thread's name, built by the formatter the Claude chairs' session names use: the chair id upper-cased,
        this adapter's vendor tag, the generation and the room ("REVW-cx.g107.tsar", "STEW-cx.g50.steward"). The id, not the
        display label, so the Steward reads STEW and not Stew. A name the formatter refuses is a log row, never a refused spawn."""
        from . import roomconfig, spawn     # lazily, as spawn._session_name does for registry: spawn also runs as a script
        label = f"{self.chair.upper()}-{roomconfig.VENDOR_TAGS[self.vendor]}"
        try:
            return spawn._session_name(spawn.key(label, generation), config.PROJECT)
        except spawn.SpawnError as e:
            self._emit(self.chair, NAME_FAILED, {"why": str(e), "name": label}, generation)
            return None

    def _emit(self, chair, method, params, generation):
        if self.sink:
            self.sink(chair, method, params, generation)

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except CodexError as e:
            raise AdapterError(str(e)) from e

    def _live(self, h):
        if h is None:
            raise AdapterError(f"{self.chair} has no live app-server in this daemon")
        return h

    def deliver(self, handle, text):
        """A turn: the line becomes turn/start."""
        return {"turn": self._call(self._live(handle).deliver, text)}

    def nudge(self, handle, line):
        """turn/steer into the open turn. Best-effort: output may already have streamed."""
        h = self._live(handle)
        self._call(h.steer, line)
        return {"steered": h.turn_id}

    def turn_of(self, handle):
        """The turn the app-server is running now, or None: what a steer freezes before it claims anything."""
        return self._live(handle).turn_id

    def steer(self, handle, text, turn):
        """turn/steer into `turn` (G50). -> the turn id the reply names. An unanswered request raises AdapterError with
        `unanswered` set (it may have been taken); any other refusal raises it plain (a stale turn is a proven refusal)."""
        try:
            got = self._live(handle).steer(text, turn)
        except NoReply as e:
            err = AdapterError(str(e))
            err.unanswered = True
            raise err from e
        except CodexError as e:
            raise AdapterError(str(e)) from e
        return (got or {}).get("turnId")

    def ring(self, handle, turn):
        return self._live(handle).ring_view(turn)

    def ring_pin(self, handle, turn, on=True):
        self._live(handle).ring_pin(turn, on)

    def interrupt(self, handle):
        h = self._live(handle)
        turn = h.turn_id
        self._call(h.interrupt)
        return {"interrupted": turn}

    def stop(self, handle, others=()):
        """Stop this occupant's app-server, and prove it: the child has exited. Another occupant's app-server is its
        own process, which this never touches."""
        h = self._live(handle)
        h.stop()
        rc = h.rpc.proc.poll() if h.rpc else None
        if h.rpc and rc is None:
            raise AdapterError(f"{self.chair}: the app-server (pid {h.rpc.proc.pid}) did not exit")
        return {"stopped": h.thread_id, "pid": h.rpc.proc.pid if h.rpc else None, "rc": rc}

    def exited(self, handle):
        """oc#218: True only when the app-server this handle started has been seen to exit (its child's return code)."""
        proc = handle.rpc.proc if handle is not None and handle.rpc else None
        return proc is not None and proc.poll() is not None

    def observe(self, sink):
        """Every notification of every occupant goes to sink(chair, method, params, generation). -> the source."""
        self.sink = sink
        return "protocol"

    def state(self, handle):
        """One string. The vendor's word, except that a turn the room started and has not seen complete is busy:
        the vendor's `active` can arrive after turn/start returns, and a wake must not land on that turn."""
        h = handle
        if h is None:
            return None
        if h.dead:
            return "gone"
        if h.state == "idle" and h.turn_id is not None:
            return "busy"
        return h.state

    def usage(self, handle):
        return handle.usage if handle is not None else None

    def approvals(self):
        return "protocol"


def _mcp_body(item):
    error = (item.get("error") or {}).get("message")
    return f"{item.get('server')}.{item.get('tool')} {item.get('status')}" + (f": {error}" if error else "")


# What each finished item says in the log.
ITEM_BODY = {
    "agentMessage": lambda item: item.get("text") or "",
    "userMessage": lambda item: "\n".join(c.get("text", "") for c in item.get("content") or [] if c.get("type") == "text"),
    "commandExecution": lambda item: unwrap(item.get("command") or "")[1],
    "fileChange": lambda item: "\n".join(_reached(item.get("changes"))),      # the same paths the approval judged
    "mcpToolCall": _mcp_body,
}
ITEM_EVENTS = tuple(ITEM_BODY)
ITEM_META = (("status", "status"), ("phase", "phase"), ("exitCode", "exit_code"))


def _item_event(chair, method, params, base, meta):
    item = params.get("item") or {}
    body = ITEM_BODY.get(item.get("type"))
    if body is None:
        return []
    meta = dict(meta, event="item", item=item.get("type"), item_id=item.get("id"), turn=params.get("turnId"))
    meta.update({name: item[key] for key, name in ITEM_META if item.get(key) is not None})
    return [dict(base, kind="say", body=body(item), meta=meta)]


def _mediated_event(chair, method, params, base, meta):
    rungs = [r for r in params.get("rungs") or [] if r]
    meta = dict(meta, event="mediated", kind=params.get("kind"), decision=params.get("decision"),
                targets=params.get("targets"), rungs=rungs, item_id=params.get("itemId"), turn=params.get("turnId"))
    what = "; ".join(params.get("targets") or []) or "(nothing it could judge)"
    return [dict(base, kind="system", meta=meta,
                 body=f"{chair} {params.get('kind')}: {params.get('decision')} at {', '.join(rungs) or '?'}: {what}")]


def _declined_event(chair, method, params, base, meta):
    meta = dict(meta, event="declined", method=params.get("method"), turn=params.get("turnId"))
    return [dict(base, kind="system", body=f"{chair}: the room declined {params.get('method')}: {params.get('why')}",
                 meta=meta)]


def _replied_event(chair, method, params, base, meta):
    meta = dict(meta, event="replied", method=params.get("method"), rpc_id=params.get("id"), item_id=params.get("itemId"),
                turn=params.get("turnId"), decision=params.get("decision"), bytes=params.get("bytes"))
    if params.get("error"):
        meta["error"] = redact(str(params["error"]))
    how = f"error reply: {meta['error']}" if params.get("error") else f"{params.get('decision')}, {params.get('bytes')} bytes"
    return [dict(base, kind="system", meta=meta,
                 body=f"{chair} wrote {params.get('method')} reply {params.get('id')} for item {params.get('itemId')}: {how}")]


def _reply_failed_event(chair, method, params, base, meta):
    meta = dict(meta, event="reply_failed", method=params.get("method"), rpc_id=params.get("id"),
                item_id=params.get("itemId"), turn=params.get("turnId"), error=redact(str(params.get("error"))))
    return [dict(base, kind="system", meta=meta,
                 body=f"{chair}: the room could NOT write its reply {params.get('id')} to {params.get('method')} "
                      f"(item {params.get('itemId')}): {meta['error']}. The app-server never saw the answer.")]


def _steered_event(chair, method, params, base, meta):
    """The outcome only: the reason sent to the chair is the verdict's and already in its own row."""
    meta = dict(meta, event="steered", item_id=params.get("itemId"), turn=params.get("turnId"), outcome=params.get("outcome"))
    return [dict(base, kind="system", meta=meta,
                 body=f"{chair} refusal for item {params.get('itemId')} in turn {params.get('turnId')}: {params.get('outcome')}")]


def _secret_read_event(chair, method, params, base, meta):
    error = method == SECRET_READ_ERROR
    meta = dict(meta, event="secret_read_error" if error else "secret_read", item_id=params.get("itemId"),
                turn=params.get("turnId"), **({"error": redact(str(params.get("error")))} if error else
                                              {"word": params.get("word"), "status": params.get("status")}))
    body = (f"{chair}: the secret-read audit could not check item {params.get('itemId')}: {meta['error']}." if error else
            f"{chair}: finished command names a protected path/credential ({params.get('word')!r}) in item {params.get('itemId')}. Codex reads "
            "are not judged by the room; see that item's command row.")
    return [dict(base, to=["@" + role_table.with_behavior("receives_escalations")[0]], kind="say", meta=meta, body=body)]


def _asked_event(chair, method, params, base, meta):
    questions = [q for q in params.get("questions") or [] if q]
    meta = dict(meta, event="asked", turn=params.get("turnId"), item_id=params.get("itemId"), questions=questions)
    return [dict(base, kind="system", meta=meta,
                 body=f"{chair} asked for a person: {' | '.join(questions) or '(no text)'}. The room answered: ask the room.")]


def _failure_event(chair, method, params, base, meta):
    """An exit the room did not ask for, or any other failure it acted on (CodexChair._fail): why, the vendor's status
    for a systemError, and the app-server's last stderr lines, already redacted."""
    exited = method == EXITED
    tail = params.get("stderr") or []
    meta = dict(meta, event="exited" if exited else "failed", why=params.get("why"), turn=params.get("turnId"),
                stderr=tail, **{k: params[k] for k in ("rc", "status", "recent") if k in params})
    said = f"{chair}: {params.get('why')}." + (f" Vendor status: {params['status']}." if params.get("status") else "")
    said += (" Last stderr: " + " | ".join(tail) + "." if tail else " No stderr.")
    said += _recent_said(params)
    return [dict(base, kind="system", meta=meta, body=f"{said} The chair is gone; resume it from the cockpit.")]


def _retrying_event(chair, method, params, base, meta):
    """A silent initialize the chair is launching one more app-server for (CodexChair._launch). Evidence, not a death:
    the chair may come up, so this row never says it is gone. Only a second silence fails, through _failure_event."""
    tail = params.get("stderr") or []
    meta = dict(meta, event="retrying", why=params.get("why"), stderr=tail)
    said = f"{chair}: {params.get('why')}; retrying once."
    return [dict(base, kind="system", meta=meta, body=said + (" Last stderr: " + " | ".join(tail) + "." if tail else ""))]


def _receipt_failed_event(chair, method, params, base, meta):
    """A usage batch the room's intake refused or could not take (CodexChair._on_usage). Telemetry, so the chair carries on,
    but the loss is a row: a receipt that vanishes with no trace is a write that returns 200 and does nothing."""
    err = redact(str(params.get("error") or ""))
    return [dict(base, kind="system", meta=dict(meta, event="usage_receipt_failed", error=err),
                 body=f"{chair}: a usage receipt was not taken ({err}); that update's tokens are not in the receipts.")]


def _name_failed_event(chair, method, params, base, meta):
    """P37-22: a thread name that could not be built or set. Cosmetic, so the chair carries on, but it is a row, not silence."""
    why = redact(str(params.get("why") or ""))
    return [dict(base, kind="system", meta=dict(meta, event="thread_name_failed", thread=params.get("thread"),
                                                name=params.get("name"), why=why),
                 body=f"{chair}: its Codex thread {params.get('thread') or '(not started)'} was not named {params.get('name') or '(no name)'} ({why}); the app shows its default title.")]


def _turn_error(error):
    """A TurnError (the app-server schema's, 0.154.0) as (message, codexErrorInfo) fit for the log: the message
    redacted, the info a plain string (it is an enum word, or an object such as {"httpConnectionFailed": {...}})."""
    info = error.get("codexErrorInfo")
    return redact(error.get("message") or ""), (info if info is None or isinstance(info, str) else json.dumps(info))


def _vendor_error_event(chair, method, params, base, meta):
    """The app-server's `error` notification: the vendor's own reason, every attempt, retries included. It is logged
    for itself because it arrives before the death: a systemError that kills the chair first means the failed
    turn/completed is never read (cxc2's 401, oc g46 room:29940, 30280)."""
    message, info = _turn_error(params.get("error") or {})
    meta = dict(meta, event="vendor_error", turn=params.get("turnId"), message=message,
                will_retry=params.get("willRetry"), codex_error_info=info)
    retry = "it will retry" if params.get("willRetry") else "it will not retry"
    body = f"{chair}: the vendor reported an error, {retry}: {message}" + (f" ({info})" if info else "")
    return [dict(base, kind="system", body=body, meta=meta)]


def _recovery_event(chair, method, params, base, meta):
    """oc#244 (b): a systemError the chair survived (`survived`), or the first completed turn after it (`recovered`). Mail to
    @OC, not only the log: a recovering OC in another room is visible to its humans (OC room:274345)."""
    step = params.get("step") or "recovered"
    if step == "survived":
        body = (f"{chair} survived a systemError (a vendor error) and is DEGRADED. Its next wake is one retry on the "
                "same thread; the failed turn's input is not replayed." + _recent_said(params))
    else:
        body = f"{chair} recovered: a turn completed after the systemError (degraded since {params.get('since')})."
    return [dict(base, to=["@" + role_table.with_behavior("receives_escalations")[0]], kind="say", meta=dict(meta, event="recovery", step=step, turn=params.get("turn")), body=body)]


def _recent_said(params):
    rows = params.get("recent") or []
    return (" Recent: " + " > ".join(" ".join(f"{k}={v}" for k, v in r.items() if k != "at") + f" @{r.get('at')}"
                                     for r in rows) + ".") if rows else ""


def _turn_event(chair, method, params, base, meta):
    turn = params.get("turn") or {}
    meta = dict(meta, event="turn", turn=turn.get("id"), status=turn.get("status"), duration_ms=turn.get("durationMs"))
    verb = "started" if method == "turn/started" else f"completed ({turn.get('status')})"
    if turn.get("error"):                     # only a failed turn carries one: say why it failed
        meta["error"], meta["codex_error_info"] = _turn_error(turn["error"])
        verb += f": {meta['error']}"
    return [dict(base, kind="system", body=f"{chair} turn {verb}", meta=meta)]


def _browser_unavailable_event(chair, method, params, base, meta):
    status = redact(str(params.get("status")))
    detail = "; js missing" if status == "connected" and not params.get("js") else ""
    why = {k: params[k] for k in ("error", "exe", "exe_exists", "stderr") if k in params}      # P28-5: already redacted by the adapter
    if "error" in why:
        detail += f"; error: {why['error']}"
    if "exe" in why:
        detail += f"; configured exe {'present' if why.get('exe_exists') else 'missing'}: {why['exe']}"
    if why.get("stderr"):
        detail += "; stderr: " + " | ".join(why["stderr"])
    return [dict(base, to=[chair, "@" + role_table.with_behavior("receives_escalations")[0]], kind="say",
                 meta=dict(meta, event="browser_unavailable", server=NODE_REPL, status=status, **why),
                 body=f"{chair}: browser tools unavailable in this startup snapshot: node_repl {status}{detail}. The seat remains usable.")]


EVENTS = {BROWSER_UNAVAILABLE: _browser_unavailable_event,
          "item/completed": _item_event, MEDIATED: _mediated_event, DECLINED: _declined_event,
          REPLIED: _replied_event, REPLY_FAILED: _reply_failed_event, STEERED: _steered_event, SECRET_READ: _secret_read_event,
          SECRET_READ_ERROR: _secret_read_event, ASKED: _asked_event, EXITED: _failure_event, FAILED: _failure_event,
          RETRYING: _retrying_event, DEGRADED: _recovery_event, RECOVERED: _recovery_event,
          "turn/started": _turn_event, "turn/completed": _turn_event, "error": _vendor_error_event,
          "room/usageReceiptFailed": _receipt_failed_event, NAME_FAILED: _name_failed_event}


def room_events(chair, method, params, generation=None):
    """What a Codex notification puts in the room's log: 0..n `db.record` kwargs, the caller adds `arc`.
    Pure: no I/O, no state, so recorded wire replays into the same rows.

    Only finished items, turn boundaries and the vendor's errors are logged. Streaming deltas (most of the wire), reasoning (empty on
    0.154.0), usage and MCP startup are not: they would bury the log. Status changes are the roster row's state.
    `to` is the chair itself, never `room`: the log refuses an empty `to`, and `bridge.unread` skips an event
    from the chair, so the chair's own output is on the log and in its tile and is nobody's mail."""
    make = EVENTS.get(method)
    meta = {"vendor": "codex", "chair": chair}
    if generation is not None:
        meta["generation"] = generation           # two occupants of one chair are told apart by this
    return make(chair, method, params, {"frm": chair, "to": [chair]}, meta) if make else []


# ---- the Screen (G52): a read-only feed of the same finished items the log holds, in the stream chairs' files ----
SCREEN_FAILED = ("failed", "exited", "vendor_error", "reply_failed")
STARTED = {"commandExecution": lambda item: unwrap(item.get("command") or "")[1],
           "fileChange": ITEM_BODY["fileChange"], "mcpToolCall": lambda item: f"{item.get('server')}.{item.get('tool')}"}


def screen_text(chair, method, params, generation=None):
    """The Screen text for one notification, or None when it shows nothing. A started command, patch or tool call is a
    line of its own; every finished one reads from the rows the log takes (`room_events`), so the Screen and the log
    cannot disagree. Mail to OC is not the chair's screen."""
    brief, S = stream_view.brief, stream_view
    if method == "item/started":
        item = params.get("item") or {}
        what = STARTED.get(item.get("type"))
        return f"{S.YELLOW}● {item.get('type')}{S.OFF} {brief(what(item))}\n" if what else None
    out = []
    for row in room_events(chair, method, params, generation):
        meta = row.get("meta") or {}
        if row.get("to") != [chair]:
            continue
        if meta.get("event") == "item":
            if meta.get("item") == "agentMessage":
                out.append(row["body"].strip())
            elif meta.get("item") == "userMessage":
                out.append(f"{S.CYAN}▶ {brief(row['body'])}{S.OFF}")
            else:
                code = f" exit {meta['exit_code']}" if "exit_code" in meta else ""
                out.append(f"{S.DIM}  ⎿ {meta.get('status')}{code}{S.OFF}")
        else:
            out.append(f"{S.RED if meta.get('event') in SCREEN_FAILED else S.DIM}── {brief(row['body'])} ──{S.OFF}")
    return "\n".join(out) + "\n" if out else None


def open_screen(chair, generation, chairs):
    """The chair's Screen files at <chairs>\\<chair>\\g<generation>, the stream convention (spawn.py), or None with one
    loud line: a Screen that cannot open never costs the chair its spawn."""
    home = pathlib.Path(chairs) / chair
    try:
        return stream_view.View(home / f"g{generation}" if generation else home, None)
    except OSError as e:
        print(f"Codex screen for {chair} could not open: {type(e).__name__}: {e}", flush=True)
        return None


def show_screen(view, chair, method, params, generation=None):
    """Write one notification to the Screen. Runs after the room has the event; a failure here is one loud line and
    never reaches the notification's path."""
    try:
        text = screen_text(chair, method, params, generation)
        if text:
            view.show(text)
    except Exception as e:                      # noqa: BLE001 — the Screen is a view; the event is already in the room
        print(f"Codex screen for {chair} dropped a {method}: {type(e).__name__}: {e}", flush=True)
