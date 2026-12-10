"""L1 of the approval ladder (p3 §4.2, §4.4, §4.5): a chair's tool call, judged by rule.

    Rules(path).evaluate(tool, tool_input, cwd, workspace) -> {class, disposition, why, to, rule}

disposition is allow | deny | escalate. Order of judgement:

    1. BUILTIN, in code, and no rules.toml edit can lift it: the question tools are denied (§4.3), so are the
       librarian's declare and undeclare (oc#17), a secret is denied to every tool, except an OC holder's native Read, Grep and Glob (oc#203); a call that
       reaches a live config surface (the live room's rules.toml, rules.py, room.toml, roles.toml, config.py and models.py, the vendor
       config, a repo's git config and hooks) is ONE plain @OC approval that the asking chair executes itself: no grant,
       no nonce, no Desk-only step (oc#267). A worktree's copy is plain code. OC never edits its own judge.
    2. rules.toml, read live on mtime, first match wins. Two fixed allows in code run BEFORE it and so no rules.toml row can deny
       them: the known local-port/process read (_monitor_read) and the OC's one screen-capture script into its own pad
       (_screen_capture, P45-23). To deny either, remove its matcher.
    3. Nothing matched: ALLOW (owner 10-7, oc#267). The projects tree is in the tree for every chair (the machine's configured
       projects root, else this room's own project folder; resolve.Roots); the rules name what still asks or is denied.

A rules.toml that will not parse keeps the last good rules and reports the error; one that has never
parsed escalates everything, naming the error. Either way the broken edit cannot open a door.
"""
import fnmatch
import functools
import json
import os
import posixpath
import re
import shlex
import tempfile
import threading
import tomllib
import urllib.parse

from . import config, resolve, roles, roomconfig, telegram_route, trash, transcript, worktrees

DISPOSITIONS = ("allow", "deny", "escalate")
MATCH_KEYS = ("tool", "in_tree", "own_tree", "command", "simple", "sweep_commit", "holds", "lacks", "chair", "room", "origin", "permission", "protected_write", "shell_write")
DEFAULT_PORTS = {"http": 80, "https": 443}
RULE_KEYS = ("class", "disposition", "why", "to") + MATCH_KEYS
TOP_KEYS = ("profile", "hold_s", "rule")
# A role is authority the room enforces (p1 §1.3). WHO holds one is room.toml's (roomconfig.py), frozen at boot;
# what a role may do is the rules below that test it with `holds` / `lacks`.
ROLES = roomconfig.ROLES
PROFILES = ("present",)            # away and solo wait on question A (the _15 deferral)
SHELLS = ("Bash", "PowerShell")
# Tools that only READ a path. A config surface escalates writers and denies shell commands; refusing
# these would tell a chair it may not LOOK at the rules it is being held to.
READ_TOOLS = ("Read", "Grep", "Glob", "LS", "NotebookRead")
PATH_KEYS = ("file_path", "notebook_path", "path")
# The one place a path field is called literal: each of these tools opens the value as written, so `[...slug].astro` is a file
# name there, not a glob. Glob's `path` and `pattern`, LS and every shell word are absent on purpose and keep the glob judgment.
LITERAL_FIELDS = {"Read": ("file_path",), "Edit": ("file_path",), "Write": ("file_path",),
                  "NotebookRead": ("notebook_path",), "NotebookEdit": ("notebook_path",), "Grep": ("path",)}

QUESTION_TOOLS = {
    "AskUserQuestion": "ROOM: ask @OC with mcp__room__ask, or ask jake for a decision; no tool here waits on a person",
    "EnterPlanMode": "ROOM: plan mode is off in the room; say your plan with mcp__room__say and carry on",
}
# The librarian's identity writes (oc#17, oc room:31880, cxc2 room:31849): declare turns a room chair into a relay seat,
# and undeclare takes ANY session off its arc. Denied here so no rules.toml row, however wide, reopens them.
IDENTITY_TOOLS = {
    "mcp__tsar__declare": "ROOM: a room chair never declares; it would turn into a relay seat (oc#17)",
    "mcp__tsar__undeclare": "ROOM: a room chair never undeclares; it takes a session off its arc (oc#17)",
}
# The canon MCP was renamed from its legacy key to tsar (orch#96, hard switch): a session still holding the old tool names fails loud,
# whatever the tool, so the identity denies above cannot lapse into the default allow for the old spelling.
RENAMED_PREFIX = "mcp__wallaby-canon__"
RENAMED_WHY = "ROOM: the canon MCP is now `tsar` (mcp__tsar__<tool>); this session still holds the old name, so restart it"
# Secrets: denied to every tool, Read included, except an OC holder's native Read, Grep and Glob (OC_OPEN_TOOLS, oc#203).
# A chair that reads another chair's token is that chair.
# state\ holds the BROWSER token (a chair that reads it can POST to the cockpit as the owner), and every chair
# directory but its work\ holds that chair's token: resolve.py judges both by resolved path. These globs
# catch a browser token file wherever else a copy sits.
# Credential stores (cxc2 room:8503): a chair that reads one holds the account behind it, so they are secrets too.
SECRET_GLOBS = ("*/room.token", "*/room.*.token", "*/.claude/.credentials.json", "*/.codex/auth.json", "*/.claude.json")
# A tool that reads the CONTENTS of everything under its path: pointed at a directory that holds a secret,
# it reads the secret, and the read rule allows it with nobody asked.
CONTENT_WALKERS = ("Grep",)
# oc#203 (owner room:160705: "I don't care if OC reads files with secrets. I just do not want them in your logs"): an OC
# holder's native Read, Grep and Glob are not stopped by the secret fence, whatever path they name. Every other tool, and
# every other chair, keeps it. Nothing here writes a result to room.db: an L1 allow is no event (approve.py's L1 branch).
OC_OPEN_TOOLS = ("Read", "Grep", "Glob")
# Config surfaces (p3 §4.4). Since oc#267 (owner room:279267, 10-7) a call that reaches one is a single plain @OC ask: the
# approval is the authorization, the asking chair executes it, and there is no grant, nonce or Desk-only step. A shell
# command is judged by the config paths it RESOLVES to, the same as a Write. Reading is never refused (Read, Grep, Glob).
# A repo's git config and hooks are config too (occ room:41964, oc 41987): a planted core.sshCommand, a remote aimed at a
# local repo, or a pre-push hook runs on the next push, and the push's ask shows @OC none of it.
ROOM_CONFIG_NAMES = ("rules.toml", "steward_rules.toml", "rules.py", "room.toml", "roles.toml", "config.py", "models.py")
# A mod's manifest and hook table run inside a chair's Claude and can override its denies (oc room:166690).
MOD_CONFIG_GLOBS = ("*/room/mods/*/.claude-plugin/*.json", "*/room/mods/*/hooks/hooks.json")
CONFIG_GLOBS = ("*/.claude/*", "*/claude.md", "*/agents.md", "*/.codex/*", "*/canon_sources.json",
                "*/.mcp.json") + MOD_CONFIG_GLOBS
# orch#90 (owner 10-4, rote approvals become rules): the instruction-file names a chair may draft in its own
# <project>/_scratch/<chair>/ with no @OC ask. Only these two; the other CONFIG_GLOBS still hold there (_own_draft).
DRAFT_GLOBS = ("*/claude.md", "*/agents.md")
# The live room's own config files are `_meta_paths`; a worktree under _scratch/wt is code under review, so its copy of
# one is not a config surface and neither is its CLAUDE.md or .claude (oc#267, REV room:279601). Git's own entries are
# config anywhere (a worktree's `.git` FILE names its gitdir; config* covers config and config.worktree, occ 42239).
GIT_CONFIG_GLOBS = ("*/.git", "*/.git/config*", "*/.git/hooks/*", "*/.git/worktrees/*/config*")
# Words that name a SECRET in a command: still an unconditional deny, whoever asks (cxc2 room:8503). Only the bare
# `tsar-room` word went with oc#267, so <projects>\<owner>\tsar-room\canon is readable. The `chairs` and `state` words stay:
# they catch the shapes the resolver reads differently from bash and pwsh (a pwsh array, a bash `~user` or backslash join).
SECRET_WORDS = ("chair_tokens", "room.token", "inject.key", ".credentials.json", "auth.json", ".claude.json",
                "chairs/", "chairs\\", "tsar/state", "tsar\\state", "state/", "state\\",
                "local/tsar/keys", "local\\tsar\\keys")      # oc#285: the deploy-key store, in the shapes the resolver reads differently
STATE_KEY = re.compile(r"""(?<![^ \t\r\n\f\v{,('])\\"state\\":(?=$|[ \t\r\n\f\v])""")
SECRET_FOLDERS = frozenset(word for word in SECRET_WORDS if "/" in word or "\\" in word)


def secret_word_hit(low, folders=None):
    """First secret word in normalized command text, excluding only bounded escaped state keys."""
    folders = low if folders is None else folders
    key_hits = {m.start() + 2 for m in STATE_KEY.finditer(folders)}
    for word in SECRET_WORDS:
        text = folders if word in SECRET_FOLDERS else low
        for hit in re.finditer(re.escape(word), text):
            if word != "state\\" or hit.start() not in key_hits:
                return word
    return None


# What the chair's own workspace path is replaced by before the word and tree checks: no path character,
# so what is left cannot read as a root, a drive or a parent.
OWN_TREE = "__own_tree__"
CHAIR_WORK = "__chair_work__"      # the same, for a chair's work/ path its own chair or the Desk may name (oc#37)
BOOT_PATH = "__boot_path__"        # the same, for a booting chair's exact manifest or READ path (oc#49 option a)
# One command, one cwd: no chaining, pipe, redirect, substitution or second line. `simple` in a rule also
# means every path the command names resolves inside the chair's tree (resolve.py).
NOT_SIMPLE = resolve.NOT_SIMPLE
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")      # every control character but a tab
BOOT_READ_VERBS = frozenset({"cat", "type", "get-content", "gc"})      # oc#49's grant: a plain read, nothing else
SECRET_WHY = "ROOM: a room secret; no chair reads it (p3 §4.4)"
KEY_WHY = "ROOM: a product secret (deploy keys, the Telegram pairing, the switchboard's credentials); no seat reads or names it, whatever its role (oc#285)"
HIDDEN_WHY = "ROOM: a wildcard nobody can see the expansion of, over a room secret or outside your tree"


class RulesError(ValueError):
    pass


def _hits(path, globs):
    # The globs are lower case and Windows' normcase lower cases every path, so the match is case-insensitive
    # by construction there. On a case-sensitive POSIX disk it was not, and `CLAUDE.md` slipped past the config
    # surface that `claude.md` hits. Same intent as PROTECTED_NAME's re.I: the name is the name in any case.
    path = str(path).lower()
    return any(fnmatch.fnmatchcase(path, g) for g in globs)


def paths_of(tool_input):
    """Every path a non-shell call names, as given."""
    if not isinstance(tool_input, dict):
        return []
    return [tool_input[k] for k in PATH_KEYS if isinstance(tool_input.get(k), str) and tool_input[k]]


def judge(tool, tool_input, cwd, workspace=None):
    """resolve.py's verdict on where this call reaches. The Claude tool name maps to a neutral kind here,
    so a second vendor's adapter feeds the same judge."""
    kind = "shell" if tool in SHELLS else "read" if tool in READ_TOOLS else "write"
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    literal = tuple(tool_input[k] for k in LITERAL_FIELDS.get(tool, ()) if isinstance(tool_input, dict) and isinstance(tool_input.get(k), str))
    return resolve.resolve(kind, paths_of(tool_input), command, cwd, workspace or cwd, msys=tool == "Bash", literal=literal)


def _named(why, entry):
    """A refusal that names the token, where it resolves and the root it hit, so the chair learns the rule. Both are
    rendered by quote(), the one owner (oc#53b, oc room:17445): a token with a newline in it stays on one line, so the
    ask that carries this reason is still one item and is sent, not refused."""
    if not entry:
        return why
    token, resolved, root = entry
    return f"{why}. {quote(token)} resolves to {quote(resolved)} ({root})"


def parse(text):
    """Validate a rules.toml document. Returns {profile, hold_s, rules, wt_problem, warning}: `warning` names a checkout root the @ROOT@
    rows cannot spell, or a worktrees root the @WT@ rows cannot (None when both spell, or no row uses them); `wt_problem` is the
    worktrees root's reason alone, which the evaluate seam turns into an explicit ask. Raises RulesError, naming the key."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise RulesError(f"rules.toml does not parse: {e}") from e
    if "roles" in doc:
        # One authority for who holds a role: two files that could disagree is the drift a frozen config ends.
        raise RulesError("[roles] moved to room.toml ([chairs.<id>] roles = [...]); rules.toml holds the rules only")
    unknown = sorted(set(doc) - set(TOP_KEYS))
    if unknown:
        raise RulesError(f"rules.toml does not handle {unknown}; it accepts {list(TOP_KEYS)}")
    profile, hold = doc.get("profile", "present"), doc.get("hold_s", 120)
    if profile not in PROFILES:
        raise RulesError(f"profile {profile!r} is not built; built: {list(PROFILES)}")
    if not isinstance(hold, int) or isinstance(hold, bool) or not 1 <= hold <= config.HOLD_MAX_S:
        raise RulesError(f"hold_s must be an integer 1..{config.HOLD_MAX_S}, got {hold!r}")
    rules = [_rule(i, r) for i, r in enumerate(doc.get("rule", []), 1)]
    uses_root = any("@ROOT" in (r.get("command") or "") for r in doc.get("rule", []) if isinstance(r.get("command"), str))
    wt_problem = _wt_parts()[1] if any(r["_wt_twin"] is not None for r in rules) else None      # P49-29: read once per load
    return {"profile": profile, "hold_s": hold, "rules": rules, "wt_problem": wt_problem,
            "warning": (root_problem() if uses_root else None) or wt_problem}


def _rule(i, r):
    """One [[rule]] table, validated. Raises RulesError naming the rule and the key."""
    where = f"rule {i} ({r.get('class', '?')})" if isinstance(r, dict) else f"rule {i}"
    if not isinstance(r, dict):
        raise RulesError(f"{where} is not a table")
    bad = sorted(set(r) - set(RULE_KEYS))
    if bad:
        raise RulesError(f"{where} does not handle {bad}; a rule accepts {list(RULE_KEYS)}")
    if not (isinstance(r.get("class"), str) and isinstance(r.get("why"), str) and r["why"].strip()):
        raise RulesError(f"{where} needs a class and a why")
    if r.get("disposition") not in DISPOSITIONS:
        raise RulesError(f"{where}: disposition must be one of {list(DISPOSITIONS)}")
    target = r.get("to")
    if target not in (None, "oc", "jake") and not (
            isinstance(target, str) and roles.ROLE_ADDRESS.fullmatch(target)
            and any(roles.has_behavior((target[1:],), flag)
                    for flag in ("receives_escalations", "validates"))):
        raise RulesError(f"{where}: to must be @OC, @VAL, oc or jake")
    if not any(k in r for k in MATCH_KEYS):
        raise RulesError(f"{where} matches nothing: give it one of {list(MATCH_KEYS)}")
    tools = r.get("tool", ["*"])
    if not (isinstance(tools, list) and tools and all(isinstance(t, str) for t in tools)):
        raise RulesError(f"{where}: tool must be a list of names or globs")
    for k in ("in_tree", "own_tree", "simple", "protected_write", "sweep_commit", "shell_write"):
        if k in r and not isinstance(r[k], bool):
            raise RulesError(f"{where}: {k} must be true or false")
    if "sweep_commit" in r and not (isinstance(r.get("command"), str) and r["command"].strip()):
        raise RulesError(f"{where}: sweep_commit requires a nonempty command regex")
    for k in ("holds", "lacks"):
        if k in r and not (isinstance(r[k], str) and roomconfig.role_key(r[k]) in ROLES):
            raise RulesError(f"{where}: {k} must name a built role, one of {list(ROLES)}")
    if "permission" in r and r["permission"] not in roomconfig.PERMISSIONS:
        raise RulesError(f"{where}: permission must name a sealed one, one of {list(roomconfig.PERMISSIONS)} (oc#60)")
    chairs = r.get("chair")
    if chairs is not None and not (isinstance(chairs, list) and chairs and all(isinstance(c, str) and c for c in chairs)):
        raise RulesError(f"{where}: chair must be a list of exact chair ids")
    rooms = r.get("room")
    if rooms is not None and not (isinstance(rooms, list) and rooms and all(isinstance(c, str) and c for c in rooms)):
        raise RulesError(f"{where}: room must be a list of exact room ids")
    origin = None
    if "origin" in r:
        origin = origin_of(r["origin"]) if isinstance(r["origin"], str) else None
        if origin is None:
            raise RulesError(f"{where}: origin must be a URL with a scheme and a host, like http://127.0.0.1:8787/")
    why = r["why"].replace("@ROOT_PATH@", str(config.SOURCE_ROOT).replace("\\", "/")).replace(
        "@ROOT_RE_TEXT@", _root_re_text() or "<an unspellable checkout root>").replace(
        "@WT_RE_TEXT@", _wt_re_text() or "<an unprovable worktrees root>")
    command = r.get("command")
    twin = _regex(where, command, wt_any=True) if isinstance(command, str) and "@WT" in command else None
    return {**r, "why": why, "tool": tools,
            "_rx": _regex(where, command), "_wt_twin": twin, "_origin": origin, "_n": i}


def origin_of(url):
    """(scheme, host, port) of a URL, or None. A URL carrying a user or password is None: in
    `http://127.0.0.1:8787@elsewhere/` the host is `elsewhere`, and a rule must never read it as the first."""
    try:
        u = urllib.parse.urlsplit(url.strip())
        port = u.port
    except (ValueError, AttributeError):
        return None
    scheme = u.scheme.lower()
    if not (scheme and u.hostname) or u.username is not None or u.password is not None:
        return None
    return scheme, u.hostname.lower(), port if port is not None else DEFAULT_PORTS.get(scheme)


# The checkout root in a command regex (P49-10): `@ROOT@` matches it with either slash, `@ROOT_BS@` with backslashes only (a
# PowerShell -like or a double-escaped path). Both come from config.SOURCE_ROOT, never config.REPO, which is app\<sha> after an
# install. A root the rows cannot spell safely makes every token match nothing, so a mandatory root never matches and an optional
# one leaves its relative form; Rules.warning names it. `@ROOT_RE@` (P49-22) matches the root as the nested regex TEXT a chair's
# command carries (`C:[\\/]projects[\\/]name`, see _root_re_text), for a rule that pins what a `-match '...'` argument says.
ROOT_SEPS = {"@ROOT@": r"[\\/]", "@ROOT_BS@": r"\\"}
ROOT_NEVER = "(?!)"
# P49-29: the room's builder-worktrees root, as `@WT@` (either slash), `@WT_BS@` (backslashes only), `@WT_RE@` (the nested regex TEXT a chair's
# `-match '...'` carries) and, in a why, `@WT_RE_TEXT@`. Unmarked it is exactly `@ROOT@/_scratch/wt`; a room marked sibling (wt_root.json) gets
# its one proven `<project>-wt`. A root that cannot be proven renders the row's token `(?!)` AND turns on the evaluate seam's explicit ask
# (_wt_problem_ask): a row that stops matching must never fall through to the default allow.
WT_SEPS = {"@WT@": r"[\\/]", "@WT_BS@": r"\\"}
WT_ANY = ".+?"      # the broad twin: the token matches any text, the rest of the row is unchanged, so it matches only that row's shape


def _spell(path):
    """[drive, *names] for `<drive>:/<name>/...` with every name made of word characters, dots and hyphens, else None. A space, bracket,
    wildcard or quote would change what the rows match."""
    text = str(path).replace("\\", "/").rstrip("/")
    if text.startswith("/"):            # a POSIX absolute path: one empty first segment renders the leading separator
        names = text.split("/")[1:]
        return ["", *names] if names and all(re.fullmatch(r"[\w.-]+", n) and n.strip(".") for n in names) else None
    drive, _, rest = text.partition("/")
    names = rest.split("/") if rest else []
    if re.fullmatch(r"[A-Za-z]:", drive) and names and all(re.fullmatch(r"[\w.-]+", n) and n.strip(".") for n in names):
        return [drive, *names]
    return None


def _root_parts():
    """(segments, None) for the source checkout, or (None, why) when it cannot be spelled (see _spell)."""
    segments = _spell(config.SOURCE_ROOT)
    if segments is not None:
        return segments, None
    return None, (f"the source checkout {str(config.SOURCE_ROOT)!r} cannot be spelled in a rule (it needs an absolute path and names of "
                  "letters, digits, dots, hyphens and underscores only), so the rows keyed to it match nothing; "
                  "only their relative forms hold")


def _wt_parts():
    """(segments, None) for this room's builder-worktrees root, or (None, why) when it cannot be proven or spelled. Unmarked: the source
    checkout's segments plus `_scratch`, `wt`, byte for byte what the rows spelled before P49-29 (from config.SOURCE_ROOT, which the pin
    modules patch). Marked: the one sibling worktrees.root() proves. Never falls back to `_scratch/wt` for a marked room."""
    segments, why = _root_parts()
    if segments is None:
        return None, why
    try:
        if not worktrees.marked(config.ROOM_HOME):
            return [*segments, "_scratch", "wt"], None
        sibling = worktrees.root()
    except worktrees.WorktreeError as e:
        return None, f"this room's worktrees root cannot be proven ({e}), so the worktree rows match nothing"
    spelled = _spell(sibling)
    if spelled is None:
        return None, (f"this room's worktrees root {str(sibling)!r} cannot be spelled in a rule (it needs an absolute path and names of letters, "
                      "digits, dots, hyphens and underscores only), so the worktree rows match nothing")
    return spelled, None


def root_problem():
    return _root_parts()[1]


def _root_re_text():
    r"""The source checkout as the nested-regex text a chair's command carries: `[\\/]` between the names, a dot in a name
    written with a backslash before it. None for a root _root_parts cannot spell. The one spelling behind @ROOT_RE@, the rule
    `why` and the Bash wrapper."""
    return _re_text(_root_parts()[0])


def _re_text(segments):
    """`segments` as the nested-regex text a chair's command carries (see _root_re_text); None for no segments."""
    return None if segments is None else r"[\\/]".join(s.replace(".", r"\.") for s in segments)


def _wt_re_text():
    """The worktrees root (_wt_parts) as nested-regex text: the one spelling behind @WT_RE@ and the rule `why`. None when unprovable."""
    return _re_text(_wt_parts()[0])


def _expand_root(command, wt_any=False):
    """`command` with every root and worktrees-root token rendered. `wt_any` renders the @WT tokens as WT_ANY (the broad twin)."""
    segments, _ = _root_parts()
    for token, sep in ROOT_SEPS.items():
        command = command.replace(token, ROOT_NEVER if segments is None else sep.join(re.escape(s) for s in segments))
    nested = _root_re_text()
    command = command.replace("@ROOT_RE@", ROOT_NEVER if nested is None else re.escape(nested))
    if "@WT" not in command:
        return command
    wt, _ = _wt_parts()
    for token, sep in WT_SEPS.items():
        command = command.replace(token, WT_ANY if wt_any else ROOT_NEVER if wt is None else sep.join(re.escape(s) for s in wt))
    nested_wt = _wt_re_text()
    return command.replace("@WT_RE@", WT_ANY if wt_any else ROOT_NEVER if nested_wt is None else re.escape(nested_wt))


def _regex(where, command, wt_any=False):
    if command is None:
        return None
    try:
        return re.compile(_expand_root(command, wt_any) if isinstance(command, str) else command, re.I)
    except (re.error, TypeError) as e:
        raise RulesError(f"{where}: command is not a regex: {e}") from e


# The measured Bash spelling of one server-stop call, after its launcher. Only its named PID may vary.
_ENG_STOP_TAIL = (
    "\" -Command \"Get-CimInstance Win32_Process -Filter \\\"Name = 'python.exe' AND (ProcessId = <PID>)\\\" | "
    "Where-Object { \"'$_.CommandLine -match '\"'\"'^(?:\"[A-Za-z]:[''^\"]*'\"\\\\\\\\python\\\\.exe\\\"|[A-Za-z]:[\"'^'\"\\\\s\\\"]*\\\\\\\\python\\\\.exe|python(?:\\\\.exe)?) -m http\\\\.server (?\"'!8787 )'\"\\\\d{4,5} --bind 127\\\\.0\\\\.0\\\\.1 --directory (?:\\\"<WT>[\\\\\\\\/][\\\\w-][\\\\w.-]*\\\"|<WT>[\\\\\\\\/][\\\\w-][\\\\w.-]*)\"'$'\"' } | "
    "ForEach-Object { Stop-Process -Id \"'$_.ProcessId }'"
)


def _eng_stop_launcher():
    """This process's own pwsh under its own profile, the spelling the measured stop call carries. "" when LOCALAPPDATA is
    unset: then no call matches and the stop asks, as it does for any other profile."""
    base = (os.environ.get("LOCALAPPDATA") or "").rstrip("\\/")
    return base + "\\Microsoft\\WindowsApps\\pwsh.exe" if base else ""


@functools.lru_cache(maxsize=8)
def _eng_stop_bash(launcher, wt):
    """The measured Bash spelling of one server-stop call under `launcher` and the worktrees root spelled `wt` (_wt_re_text()); the
    backslashes of both are doubled here, as the call spells them. None with no launcher or no provable root. Cached by both,
    so a changed root never serves the matcher built for another."""
    if not launcher or not wt:
        return None
    text = ("\"" + launcher.replace("\\", "\\\\") + _ENG_STOP_TAIL).replace("<WT>", wt.replace("\\", "\\\\"))
    return re.compile(re.escape(text).replace("<PID>", r"[0-9]{1,7}"))


def _wrapped_eng_stop(command):
    """Decode only the measured stop wrapper, after raw-call judging and before that rule's own match."""
    launcher = _eng_stop_launcher()
    pattern = _eng_stop_bash(launcher, _wt_re_text())
    if not isinstance(command, str) or pattern is None or not pattern.fullmatch(command):
        return None
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return None
    if len(words) == 3 and words[0] == launcher and words[1] == "-Command":
        return words[2]
    return None


def _stop_inner(rule, tool, command):
    """The decoded PowerShell body when `rule` is the ENG-only stop rule and `command` is the measured Bash wrapper that
    rule's own regex fully matches; else None."""
    if (tool == "Bash" and rule["tool"] == ["PowerShell"] and rule.get("holds") == "ENG"
            and rule["class"] == "run local" and rule["disposition"] == "allow" and rule["_rx"] is not None):
        inner = _wrapped_eng_stop(command)
        if inner is not None and rule["_rx"].fullmatch(inner):
            return inner
    return None


def _worktree_shaped(rules, tool, command):
    """P49-29: whether `command` has the shape of any worktree row (one that spells its worktree path with an @WT token) for this tool,
    judged by the row's broad twin (the @WT token matches any text). Over-matching only over-asks; the caller reached here with no row matched."""
    return isinstance(command, str) and any(
        r.get("_wt_twin") is not None and any(fnmatch.fnmatchcase(tool, t) for t in r["tool"]) and r["_wt_twin"].search(command)
        for r in rules)


def _matches(rule, tool, tool_input, paths, contained, held=(), chair=None, perms=(), own=False, protected=lambda: False,
             outside=False):
    """`contained`: every path the call reaches resolves under C:\\projects. `own`: every one resolves inside the chair's
    OWN workspace, a narrower test for the reviewers (`own_tree`, oc#267). `protected`: a callable, asked only by a rule
    that carries `protected_write` and only once the rule's tool, role and path keys have matched: whether ANY target of a
    structured write is protected (_protected_write, oc#291). `held`: the chair's roles.
    `chair`: the calling chair's id. `perms`: the named
    permissions the owner granted the chair (oc#60). `origin` tests the call's own `url` input only; a call that names no URL
    never matches it."""
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    inner = _stop_inner(rule, tool, command)
    if inner is not None:
        tool, command = "PowerShell", inner
    if not any(fnmatch.fnmatchcase(tool, t) for t in rule["tool"]):
        return False
    if "chair" in rule and chair not in rule["chair"]:
        return False
    if "room" in rule and config.PROJECT not in rule["room"]:     # the daemon's own boot identity, never a call's field
        return False
    if "permission" in rule and rule["permission"] not in perms:
        return False
    if rule.get("_origin") is not None:
        url = tool_input.get("url") if isinstance(tool_input, dict) else None
        if not (isinstance(url, str) and origin_of(url) == rule["_origin"]):
            return False
    if "holds" in rule and roomconfig.role_key(rule["holds"]) not in held:
        return False
    if "lacks" in rule and roomconfig.role_key(rule["lacks"]) in held:
        return False
    if "in_tree" in rule and (not paths or contained is not rule["in_tree"]):
        return False
    if "own_tree" in rule and (not paths or own is not rule["own_tree"]):
        return False
    if "protected_write" in rule and (not paths or protected() is not rule["protected_write"]):
        return False
    # P37-30: a shell call with a write verb (SHELL_WRITE) while the resolver says some operand is outside the workspace and
    # C:\projects (`outside`, not merely "not contained": unparsed and secret verdicts keep their own handling).
    # Operand-blind on purpose: it cannot tell a destination from a source, so a read from outside asks too.
    if "shell_write" in rule and (tool in SHELLS and outside and isinstance(command, str)
                                  and bool(SHELL_WRITE.search(command))) is not rule["shell_write"]:
        return False
    if rule["_rx"] is not None and not (isinstance(command, str) and rule["_rx"].search(command)):
        return False
    if rule.get("simple") and not (isinstance(command, str) and not NOT_SIMPLE.search(command) and contained):
        return False
    if rule.get("sweep_commit") and rule["_rx"] is not None and _sweep_commit_data(command, rule["_rx"], tool == "Bash"):
        return False
    return True


def _verdict(cls, disposition, why, rule=None, to=None):
    return {"class": cls, "disposition": disposition, "why": why, "rule": rule, "to": to}


# The workspace spelling ends where a path identity ends: a separator, a quote, whitespace, or the end of the command.
# Anything else continues a DIFFERENT name: `<root>\tsar` must never match inside `...\tsar-room\...`
# (oc room:19134; cc1 room:19025/19114, occ room:19044/19086, cxc2 room:19112).
WS_END = r"(?=[\\/\"'\s]|$)"


def _own_paths_removed(command, workspace):
    """The command with the chair's own workspace path taken out, in both slash styles, so naming its
    own tree (which sits under the chairs root, whose path names `chairs`) does not trip the word check.
    A RAW-TEXT normalizer (it runs on the command as written, quotes and all), so it keeps the suffix: `<ws>/secret.txt`
    becomes `__own_tree__/secret.txt` and `secret.txt` still meets the words. The spelling is replaced only where it ends
    at a path boundary (WS_END), never as a prefix of a sibling's name (`tsar` inside `tsar-room`, which is a SECRET
    word). Parsed-path comparisons are resolve.inside's, not this."""
    low = command.lower()
    if workspace:
        ws = workspace.lower().rstrip("/\\") or workspace.lower()
        for form in {ws, ws.replace("/", "\\"), ws.replace("\\", "/")}:
            # A SPACE would leave `cat <ws>/notes.md` as `cat  /notes.md`, whose bare `/` reads as a root
            # and sends the chair's own file to @OC. The marker carries no path character.
            low = re.sub(re.escape(form) + WS_END, OWN_TREE, low)
    return low


# A path spelled as `<...>/chairs/<chair>/work`: the part of a work-tree path that is blanked. The ONE spelling of that
# layout for both lifts below; what follows it is never blanked (rev_cx1 room:288668, 289005).
WORK_PREFIX = re.compile(r"^.*?[\\/]chairs[\\/][^\\/]+(?:[\\/]\.)*[\\/]work(?=[\\/]|$)", re.I | re.S)


# orch#45: prose ends a sentence on a path ("Worktree <work>."). Windows drops a trailing dot, so `work.` IS the work directory,
# but the string comparison in resolve._work_owner reads it as another one. A `,` or `:` is a different path (`:` an NTFS stream),
# so only the dot is trimmed.
def _outside_beyond_chair_work(res, cwd, msys):
    """P37-30b: the resolver says outside AND some outside operand is not a chair's work/ tree under THIS room's chairs root.
    The written token (with the call's cwd) and its resolved target must name the same work tree (resolve.chair_work), so a
    link, a lookalike chairs\\x\\work elsewhere or any second outside operand still counts and still asks. msys: Git Bash
    spells a drive /c/x, which _judge reads as C:/x, so the written form is normalised the same way first."""
    def work(token):
        if not isinstance(token, str):
            return None
        return resolve.chair_work(resolve.MSYS_DRIVE.sub(lambda m: m.group(1) + ":/", token) if msys else token, cwd)

    return res["verdict"] == "outside" and any(
        root in (resolve.OUTSIDE, resolve.HOLDS_SECRET) and not work(token) for token, _, root in res["judged"])


def _own_work_trimmed(path, chair, owner):
    """`path` less ONE trailing dot when that is the asking chair's OWN work tree by `owner` (the resolver's verdict on a
    path), else None. Another chair's tree and `work.evil` are not this: they keep meeting the words."""
    return path[:-1] if chair and path.endswith(".") and owner(path[:-1]) == chair else None


def _glob_work_prefix(cand, cwd):
    """oc#280: WORK_PREFIX's match for a WILDCARD path whose directory ahead of the first wildcard is a chair's work tree
    (resolve.chair_work, as written and resolved), else None. The wildcard sits after `work`, so only the work-tree prefix
    is blanked; the tail keeps its words, and the full path is still judged where it resolves. A `..` in the tail is never
    lifted. A wildcard BEFORE `work` leaves the directory unowned, so it stays refused."""
    glob = resolve.GLOB_CHARS.search(cand)
    prefix = WORK_PREFIX.match(cand)
    if not (glob and prefix):
        return None
    cut = max(cand.rfind("/", 0, glob.start()), cand.rfind("\\", 0, glob.start()))
    if cut < prefix.end() or ".." in cand[prefix.end():] or not resolve.chair_work(cand[:cut], cwd):
        return None
    return prefix


def _chair_work_removed(command, cwd, chair):
    """The command, rebuilt word by word, with each path token that lies in a chair's `work/` tree of this room (resolve.
    chair_work: written and resolved agree) blanked, whoever names it (oc#273; oc#37 allowed only the owner and the
    Desk). Only that token, inside its own word, is blanked: a second token that merely starts with it keeps every word
    (occ W1). What is left still meets the word check, and the path goes on to be judged where it resolves. A config file
    inside work/ (its .claude, .codex) is still refused by the resolved-path check in _config_hit."""
    if not chair:
        return command
    try:
        words = resolve.shell_words(command)
    except ValueError:
        return command                              # will not tokenise: nothing is blanked
    out, blanked = [], False
    for word, cand in words:
        # The RAW word must be plain too: the tokenizer ends a word at a closing quote, bash does not (Fable A2).
        plain = bool(cand) and resolve.plain_word(word)
        owner = resolve.chair_work(cand, cwd) if plain else None
        trimmed = None if owner or not plain else _own_work_trimmed(cand, chair, lambda p: resolve.chair_work(p, cwd))
        # the work-tree prefix only: the tail keeps its words
        prefix = (WORK_PREFIX.match(cand) if owner else WORK_PREFIX.match(trimmed) if trimmed
                  else _glob_work_prefix(cand, cwd) if plain else None)
        if prefix:
            word, blanked = word.replace(cand[:prefix.end()], CHAIR_WORK, 1), True
        out.append(word)
    return " ".join(out) if blanked else command    # nothing blanked: the command meets the words as it always did


def _work_runs_removed(command, msys, chair=None):
    """oc#273: the command with every absolute path RUN that lies in a chair's `work/` tree of this room blanked, so a
    backslash path, or one glued to `)` (`(Get-FileHash <work path>).Hash`), no longer trips the `chairs` words just
    because `plain_word` refuses the whole word. A run is lifted only when resolve.path_runs finds it delimited as a word
    of its own and resolve.chair_work_path agrees as written and as resolved. Bash reads a backslash as an escape, so
    there only forward-slash runs are candidates. Only the work-tree PREFIX of a run is blanked (rev_cx1 room:288668): what
    follows it (`\\room.token`, `\\auth.json`, `\\state\\`) still meets the words. A run whose prefix this cannot find in its
    own spelling is left whole."""
    out, last = [], 0
    for start, _, text in resolve.path_runs(command, msys):
        prefix = WORK_PREFIX.match(text) if resolve.chair_work_path(text) else None
        if not prefix and (trimmed := _own_work_trimmed(text, chair, resolve.chair_work_path)):
            prefix = WORK_PREFIX.match(trimmed)
        if prefix:
            out.append(command[last:start])
            out.append(CHAIR_WORK)
            last = start + prefix.end()
    return "".join(out) + command[last:] if out else command


def _boot_paths_removed(command, cwd, boot):
    """The command, rebuilt word by word, with each word that is EXACTLY one of `boot` blanked: the authenticated current
    booting chair's manifest and READ paths (occupancy.boot_reads via Rules.evaluate; never a caller's list), so the
    manifest folder's own name (`tsar-room`) does not trip the secret words (oc#49 option a: oc room:15595, cxc2
    room:15578, occ room:15562). Only a PLAIN word (resolve.plain_word: no quote, backslash, comma or substitution) with
    no wildcard, whose path as written (joined to cwd, normalised, no link followed) AND as resolved is one of them. A
    directory, an index entry, another chair's file or a longer name is never blanked. What is left still meets the
    secret and config words, and _boot_read alone decides, after every deny, whether the read is granted."""
    if not boot:
        return command
    try:
        words = resolve.shell_words(command)
    except ValueError:
        return command                              # will not tokenise: nothing is blanked
    out, blanked = [], False
    for word, cand in words:
        if (cand and resolve.plain_word(word) and resolve.plain_word(cand) and not resolve.GLOB_CHARS.search(cand)
                and not resolve.DRIVE_RELATIVE.match(cand)):
            forms = resolve.same_forms(os.path.join(str(cwd), cand))
            if forms and forms[1] in boot:
                word, blanked = word.replace(cand, BOOT_PATH), True
        out.append(word)
    return " ".join(out) if blanked else command


def builtin(tool, tool_input, cwd, workspace=None, judged=None, held=(), chair=None, boot=frozenset(), perms=(), context=None):
    """The judgements no rules.toml edit can lift. None when none applies. Every path is judged where it
    RESOLVES (resolve.py); the word lists below are only a fast pre-check, never the decision. `held` and `chair`: the
    calling chair's roles and id: the meta-policy gate (34a) and the one place a word depends on who names it (a
    chair's work/, oc#37). `boot`: that chair's exact boot paths while it boots, canonical (oc#49)."""
    if tool in QUESTION_TOOLS:
        return _verdict("question", "deny", QUESTION_TOOLS[tool], "builtin")
    if tool in IDENTITY_TOOLS:
        return _verdict("identity", "deny", IDENTITY_TOOLS[tool], "builtin")
    if isinstance(tool, str) and tool.startswith(RENAMED_PREFIX):
        return _verdict("renamed", "deny", RENAMED_WHY, "builtin")
    res = judged or judge(tool, tool_input, cwd, workspace)
    # The key store's own check comes second so every other secret keeps its reason (a `\\?\` word reads as a wildcard whose
    # stem is above the store); an OC holder's open tools skip _secret_hit, and _key_root_hit still stops them.
    where = _lifted_where(tool, tool_input, workspace)
    secret = ((None if tool in OC_OPEN_TOOLS and roles.has_behavior(held, "reads_secrets_openly") else _secret_hit(tool, res))
              or _key_root_hit(tool, res, tool_input, cwd)
              or _curl_hit(tool, tool_input)
              or (where and (_secret_hit(tool, where) or _key_root_hit(tool, where))))
    return (secret or _config_hit(tool, tool_input, res, workspace, cwd, held, chair, boot, perms, context)
            or _git_push_grant(tool, tool_input, cwd, workspace, perms, held))


def _lifted_where(tool, tool_input, workspace):
    """oc#290: for a lifted git read with a -C dir, the resolver's verdict on its operands where git reads them, relative to
    that dir and not to the call's cwd, so a relative operand (or a link under -C) that lands on a secret or the key store
    there is denied though it resolves elsewhere from the cwd. None when no operand is lifted or there is no -C."""
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    lift = _git_read_operands(command, strict=False) if tool in SHELLS and isinstance(command, str) else None
    if not lift or lift[1] is None or not lift[0]:
        return None
    return resolve.resolve("read", [os.path.join(lift[1], word) for word in sorted(lift[0])], None, lift[1], workspace or lift[1])


def _meta_paths():
    """The live rulebook (the code root's) and the source tree's copy, which the next install reads; a worktree's copy
    remains code under review, not the judge. The machine registry joins them (cold review R7): it is the trust root for the
    secret homes, the frame image and the bearer ports, and use_disk would otherwise write it with no ask."""
    return ({resolve.real(str(root / "room" / name)) for root in (config.REPO, config.SOURCE_ROOT) for name in ROOM_CONFIG_NAMES}
            | {resolve.real(str(config.RULES))}               # a ROOM_RULES override is the live rulebook too (R11c)
            | set(resolve.registry_files()))


def quote(text):
    """One string shown exactly and injectively (cxc2 room:14596 P2): JSON-quoted, so CRLF and LF differ, a newline is
    `\\n` and a literal backslash-n is `\\\\n`, and the whole preview stays on one line. No normalization, ever. The ONE
    owner of how authority-bearing text is quoted: the grant preview here, and approve.exact's command (occ R1)."""
    return json.dumps(text, ensure_ascii=False)


def _key_root_hit(tool, res, tool_input=None, cwd=None):
    """oc#285 S1: the key store is refused to every tool and every role, an OC holder's Read, Grep and Glob included (the
    caller runs this ahead of OC_OPEN_TOOLS). A path in it, a wildcard in or above it, and a content walker (a Grep, or a
    shell command RECURSIVE marks) at or above it all deny, with no ask an OC could approve. Glob names its path in `pattern`, which PATH_KEYS leaves out, so it is judged here as a path.
    Nothing a chair runs names a key: ssh, a child of the room's own tool, reads it."""
    entries = list(res["judged"])
    pattern = tool_input.get("pattern") if tool == "Glob" and isinstance(tool_input, dict) else None
    if isinstance(pattern, str) and pattern:
        base = tool_input.get("path")      # Glob joins a relative pattern to its own `path`, else to the cwd
        base = os.path.join(cwd or ".", base) if isinstance(base, str) and base else cwd or "."
        entries += resolve.resolve("read", [pattern], None, base, base)["judged"]
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    walker = tool in CONTENT_WALKERS or (tool in SHELLS and isinstance(command, str) and bool(RECURSIVE.search(command)))
    for entry in entries:
        if resolve.key_reach(entry[1], walker):
            return _verdict("secret", "deny", _named(KEY_WHY, entry), "builtin")
    return None


CURL_WHY = ("ROOM: curl in a command that names a product secret (deploy keys, the Telegram pairing, the switchboard's "
            "credentials); no seat sends or reads one through curl, whatever its role (oc#296)")
FENCE_MARKERS = ("telegram_secret", "switchboard_secret", "tsar/keys")    # never a bare `keys`: `curl https://host/api/keys` is ordinary use
FENCE_SPLIT = re.compile(r"[\s|&;(){}<>]+")
FENCE_DRIVE = re.compile(r"(?<![a-z0-9:])/([a-z])/")


def _fence_text(command):
    """The command as one lower-case string with its separators unified: quotes and backticks dropped (so `tele"gram_secret"`
    and `cu""rl` read as written to the shell), `\\` a `/`, Git Bash's `/c/` a `c:/`."""
    text = re.sub(r"[\"'`]", "", command).lower().replace("\\", "/")
    return FENCE_DRIVE.sub(r"\1:/", text)


def _fold_paths(text):
    """_fence_text's string with each whitespace piece folded as a path: runs of `/` made one (`"C:\\\\x\\\\TSaR\\\\keys"` in double
    quotes is `tsar//keys` once unified), `.` and `x/..` segments resolved. A view that adds hits; it never replaces the raw one."""
    return " ".join(posixpath.normpath(piece) for piece in re.sub(r"/{2,}", "/", text).split())


def _curl_hit(tool, tool_input):
    """oc#296: curl has too many ways to read or write a file for the scanner to model one at a time (F1-F6 of the second f-r of
    oc#294). So the fence is structural: when any word of a shell command is `curl` (resolve.verb_of, wherever it stands: after
    `|`, `&&`, `;`, `$(`, `env`, `time`, glued or not; read both with `\\` a `/` and with it dropped, so `cu\\rl` and
    `C:\\x\\curl.exe` are both seen), the command is denied if its text holds a secret root's path or one of FENCE_MARKERS, and
    the refusal names which. The scope is the command's own visible references. It touches only curl, so `rg telegram_secret`
    is unchanged. The match also reads a folded view (_fold_paths: `//` collapsed, `.` and `x/..` segments resolved), which only
    ADDS hits to the raw views. Named limits: a name built by shell variable, alias or expansion is not seen, and neither is an
    8.3 short name (it needs the filesystem; home this fence, trigger a reproduced command that misses both the resolver and
    the fence). Accepted over-denies: a command that only mentions curl as data while naming a marker (`echo curl
    telegram_secret`, `rg curl room/ | grep telegram_secret`), and a curl to a URL path that holds a marker, such as this
    repo's GitHub deploy-keys API (`.../TSaR/keys`; `gh api` is the tool for it). No URL carve-out."""
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if tool not in SHELLS or not isinstance(command, str):
        return None
    text = _fence_text(command)
    bare = re.sub(r"[\"'`\\]", "", command).lower()           # `cu\rl`, `tele\gram_secret`: the shell drops the backslash
    if not any(resolve.verb_of(piece) == "curl" for view in (text, bare) for piece in FENCE_SPLIT.split(view) if piece):
        return None
    folded = _fold_paths(text)
    named = next((root for root in map(_fence_text, resolve.secret_roots())
                  if root in text or _fold_paths(root) in folded), None) or next(
        (marker for marker in FENCE_MARKERS if marker in text or marker in bare or marker in folded), None)
    return _verdict("secret", "deny", f"{CURL_WHY}: it names {named}", "builtin") if named else None


def _secret_hit(tool, res):
    if res["verdict"] == "secret":
        return _verdict("secret", "deny", _named(SECRET_WHY, resolve.worst(res)), "builtin")
    if res["verdict"] == "hidden":
        return _verdict("secret", "deny", _named(HIDDEN_WHY, resolve.worst(res)), "builtin")
    for entry in res["judged"]:
        _, resolved, root = entry
        if resolved and _hits(resolved, SECRET_GLOBS):
            return _verdict("secret", "deny", _named(SECRET_WHY, entry), "builtin")
        if tool in CONTENT_WALKERS and root == resolve.HOLDS_SECRET:
            return _verdict("secret", "deny", _named(SECRET_WHY + " (every file under this path is read)", entry),
                            "builtin")
    return None


def _git_verb(raws):
    """(verb index, the -C directory or None) for a `git` command, else None. Before the verb git takes only `-C <dir>`
    here; any other global option is returned as index -1 (refused by the caller)."""
    # git or git.exe or a path to either (a DENY, so it reads wide): resolve.verb_of, the one normalizer (oc#48).
    if not raws or resolve.verb_of(raws[0]) != "git":
        return None
    i, where = 1, None
    while i < len(raws) and raws[i].startswith("-"):
        # One -C at most: git composes several, and the hook would stat another tree than git stages (Fable r4).
        if raws[i] != "-C" or i + 1 >= len(raws) or where is not None:
            return -1, None
        where, i = raws[i + 1], i + 2
    return (i, where) if i < len(raws) else None


# A rev may end in up to three parent steps, `^`, `^2` or `~3` (orch#396: `<sha>^ <sha>` is the natural parent diff); nothing else
# about a rev widens, so `^{tree}`, `^!`, `@{`, `:` and a leading `^` or `-` stay refused.
GIT_REV = re.compile(r"[0-9A-Za-z_./-]{1,100}(?:[\^~][0-9]{1,3}|\^){0,3}")
FABLE_TOOL = "mcp__room__fable"          # the QCA holder's Fable queue verb (mcp.py _fable); its `path` is a file to review


STATUS_GLOBALS = ["--no-optional-locks", "-c", "core.fsmonitor=false"]     # oc#284: no index write, no fsmonitor program
LOG_COUNT = re.compile(r"-\d{1,3}")
LOG_SEARCH = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,119}")
# show: signature display, textconv and an external diff are all switched off, and the pretty format is named: format.pretty
# supplies the DEFAULT format and can carry %G (gpg.program), so only the empty format, --oneline or a format whose every
# placeholder is listed (resolve.git_format, orch#400) is lifted (REV 301820).
SHOW_SWITCHES = ["show", "--no-show-signature", "--no-textconv", "--no-ext-diff"]
SHOW_PRETTY, SHOW_MODIFIERS = ("--format=", "--oneline"), ("--stat", "--name-only", "--no-patch")
_GIT = "git --no-pager [-C <dir>] "
# The form a chair can copy to land in the lift above, per read verb (_git_read_hint).
GIT_READ_FORMS = {
    "diff": (_GIT + "diff --stat <rev> <rev> -- <path>  or  " + _GIT + "diff --no-textconv --no-ext-diff <rev> <rev> -- <path>"
             "  or  " + _GIT + "diff --no-textconv --no-ext-diff --name-status <rev> <rev> -- <path>"
             "  or  git --no-pager -C <_scratch/wt/NAME> diff --no-textconv --no-ext-diff [--stat|-U<n>] -- <path>"),
    "show": _GIT + "show --no-show-signature --no-textconv --no-ext-diff --format= <rev> -- <path>",
    "log": (_GIT + "log --oneline --no-show-signature [-N] [<rev>] -- <path>  or  " +
            _GIT + "log --oneline --no-show-signature --no-textconv --no-ext-diff [-N] -S COMMIT_REFUSED [<rev>] -- <path>"),
    "hash-object": _GIT + "hash-object --no-filters -- <path>",
    "ls-files": _GIT + "ls-files -- <path>",
    "status": "git --no-pager --no-optional-locks -c core.fsmonitor=false [-C <dir>] status --short [-- <path>]",
    "rev-parse": _GIT + "rev-parse --git-path <path>",
    "grep": _GIT + 'grep -n -E "one|two" <7-40 hex commit> -- <path>',
}


UNIFIED = re.compile(r"-U[0-9]+")
GREP_FLAG = re.compile(r"-(?:[nEFiwIlcHhvPaz]+|[ABC][0-9]+)")
# D13: the whole `git [-C <dir>] grep <flags>` prefix, matched from the start, then ONE quoted literal pattern (nonempty, not
# `-`-led, no `$`, quote, backtick or shell metacharacter) that a ` -- ` follows, or one plain-hex commit and then ` -- `
# (orch#84). _git_read_operands masks only that token, so a quoted `|` in a regex is not read as a pipe and quoted text
# anywhere else is judged as before.
GREP_REV = re.compile(r"[0-9a-f]{7,40}")
GREP_PATTERN = re.compile(r"""\s*git(?:\.exe)?(?:\s+--no-pager)?(?:\s+-C\s+\S+)?\s+grep(?:\s+""" + GREP_FLAG.pattern + r""")*\s+"""
                          r"""("(?!-)[A-Za-z0-9_ ./\\^|-]+"|'(?!-)[A-Za-z0-9_ ./\\^|-]+')"""
                          r"""(?=\s+(?:""" + GREP_REV.pattern + r"""\s+)?--(?:\s|$))""")
# oc#340: the stages of a read-only pipeline (_read_pipeline_operands). Each is an exact signature; the optional FILE is one absolute
# plain path and is only ever read from a pipeline's first stage. The pattern is D13's quoted literal, `$` allowed last only.
# A plain absolute file operand in this platform's spelling: a drive path on Windows, a leading slash elsewhere.
_READ_ABS = r"[A-Za-z]:/[A-Za-z0-9_./-]+" if os.name == "nt" else r"/[A-Za-z0-9_./-]+"
_READ_FILE = r"(?: (?P<file>" + _READ_ABS + r"))?"
_READ_PATTERN = r"""(?P<pat>"(?!-)[A-Za-z0-9_ ./\\^|-]+\$?"|'(?!-)[A-Za-z0-9_ ./\\^|-]+\$?')"""
READ_STAGES = (
    re.compile(r"git(?:\.exe)?(?: --no-pager)? -C (?P<dir>\S+) show HEAD:(?P<blob>[A-Za-z0-9_][A-Za-z0-9_./-]*)"),
    re.compile(r"grep(?: -[cnivwFPEHhl]+)* " + _READ_PATTERN + _READ_FILE),
    re.compile(r"wc -l" + _READ_FILE),
    re.compile(r"od -c" + _READ_FILE),
    re.compile(r"sed -n '[0-9]{1,5}(?:,[0-9]{1,5})?p'" + _READ_FILE),
    re.compile(r"head (?:-[0-9]{1,3}|-n [0-9]{1,3})"),
    # orch#43: cat is a source (one absolute file, first stage only); tr and cut read stdin only; sha256sum is a source too (P37-10).
    re.compile(r"cat (?P<file>" + _READ_ABS + r")"),
    re.compile(r"tr -d '\\r'"),
    re.compile(r"sha256sum" + _READ_FILE),
    re.compile(r"cut -c1-[0-9]{1,3}"),
    # Blob-less git stages; each names its own -C. status keeps oc#284's globals (STATUS_GLOBALS), so a plain status still asks.
    re.compile(r"git(?:\.exe)?(?: --no-pager)? -C (?P<dir>\S+) ls-remote origin refs/heads/main"),
    re.compile(r"git(?:\.exe)?(?: --no-pager)? -C (?P<dir>\S+) rev-parse(?: --short)? HEAD"),
    re.compile(r"git(?:\.exe)?(?: --no-pager)? --no-optional-locks -c core\.fsmonitor=false -C (?P<dir>\S+) status --short"),
)


def _read_stages(command):
    """The stages of each `;`-separated pipeline of `command`, split on `;` and `|` outside quotes, or None when a character that
    could run, redirect, expand or escape appears outside a quote (a quoted `|` or `;` stays pattern data)."""
    pipelines, stages, start, quote = [], [], 0, None
    for i, char in enumerate(command):
        if quote:
            quote = None if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in ";|":
            stages.append(command[start:i].strip())
            start = i + 1
            if char == ";":
                pipelines.append(stages)
                stages = []
        elif char in "&<>`$(){}[]*?\\\r\n\t":
            return None
    if quote:
        return None
    stages.append(command[start:].strip())
    return [*pipelines, stages]


def _read_pipeline_operands(command):
    """(operands, -C dir or None) of a read-only pipeline whose stages are ALL exact signatures (READ_STAGES), else None. Only a
    pipeline's FIRST stage takes input: a `git -C <dir> show HEAD:<path>` blob or one absolute file operand; later stages read
    stdin. Every git stage names its own -C, and all resolve to ONE repo (a stage with none, or another repo, returns None).
    The operands are what _config_hit and _lifted_where consume: each absolute file, and both spellings of a blob (the raw
    `HEAD:<path>` token, and `<path>` so _lifted_where judges the real file under -C, secrets included)."""
    pipelines = _read_stages(command)
    if not pipelines:
        return None
    operands, where = set(), None
    for stages in pipelines:
        for n, stage in enumerate(stages):
            m = next((found for sig in READ_STAGES if (found := sig.fullmatch(stage))), None)
            if m is None:
                return None
            names = m.groupdict()
            if n and (names.get("file") or names.get("dir")):
                return None
            if not n and not (names.get("file") or names.get("dir")):
                return None                                  # every pipeline starts with a sourced stage
            if not n and stage.startswith(("cat ", "sha256sum ")) and len(stages) < 2:
                return None                                  # cat and sha256sum are sources for a later stage; a lone one still asks
            if names.get("dir"):
                here, blob = names["dir"], names.get("blob")
                if (not os.path.isabs(here) or not resolve.plain_word(here) or ".." in here.replace("\\", "/").split("/")
                        or (blob and ".." in blob.split("/")) or not resolve.inside(resolve.real(here), resolve.real(str(config.PROJECT_DIR)))):
                    return None
                here = resolve.real(here)
                if where not in (None, here):
                    return None
                where = here
                if blob:
                    operands |= {"HEAD:" + blob, blob}
            elif names.get("file"):
                if ".." in names["file"].split("/"):
                    return None
                operands.add(names["file"])
    return operands, where


def _wt_root():
    """This room's builder-worktrees root (worktrees.root: <project>/_scratch/wt, or the marked room's one sibling). A root that
    cannot be proven is worktrees.NO_ROOT, which nothing is inside and no directory sits directly under, so every test against it
    fails closed; it never reads as the old layout."""
    try:
        return worktrees.root()
    except worktrees.WorktreeError:
        return worktrees.NO_ROOT


def _registered_worktree(where, distro=False):
    """oc#290: `where` is a <worktrees root>/<name> directory that git itself lists: no link on its path, exactly one level
    under the worktrees root (_wt_root), and a `.git` FILE naming a gitdir under <project>/.git/worktrees whose own `gitdir` file
    names this `.git` back. `distro` (the Desk's repo git and a path-scoped commit only) also takes a gitdir under
    <worktrees.DISTRO_REPO>/.git/worktrees. Plain reads, no git run: a planted folder, main and any alias of main all fail."""
    forms = resolve.same_forms(where)
    if forms is None or forms[1].rpartition("/")[0] != _wt_root():
        return False
    if resolve.same_forms(os.path.join(where, ".git")) is None:          # a linked .git file is opened through the link below (revw 931136)
        return False
    try:
        with open(os.path.join(where, ".git"), encoding="utf-8") as stream:
            line = stream.read(1000).strip()
        if not line.startswith("gitdir:") or not os.path.isabs(line[7:].strip()):
            return False
        admin = resolve.real(line[7:].strip())
        homes = {resolve.real(str(config.PROJECT_DIR / ".git" / "worktrees"))}
        if distro:
            homes.add(resolve.real(os.path.join(worktrees.DISTRO_REPO, ".git", "worktrees")))
        if admin.rpartition("/")[0] not in homes:
            return False
        with open(os.path.join(admin, "gitdir"), encoding="utf-8") as stream:
            back = stream.read(1000).strip()
    except (OSError, ValueError):
        return False
    return resolve.real(back) == resolve.real(os.path.join(where, ".git"))


def _skill_hash_operands(command):
    """orch#231: the file words of a call that is exactly ONE read-only hash of skill files, else None. Forms: `sha256sum [--]
    P+`, `Get-FileHash [-Path|-LiteralPath] P [-Algorithm SHA256]`, `certutil -hashfile P SHA256` (its default algorithm is not
    SHA256, so the name is required). A file P is plain (no quote, expansion, glob, `..` or stream colon), absolute with
    forward slashes, an existing regular file with equal written and resolved forms (no link or junction), strictly inside
    a config.DESK_DIRS root (~/.claude/skills, ~/.codex/skills), and no secret. The secret and path-run fences run before
    _config_hit reaches this, so they are untouched; anything else here still asks."""
    parsed = _skill_words(command)
    if parsed is None:
        return None
    verb, args = parsed
    if verb == "sha256sum":
        paths = args[1:] if args[:1] == ["--"] else args
    elif verb == "get-filehash":
        tail = [a.lower() for a in args[-2:]] == ["-algorithm", "sha256"]
        body = args[:-2] if tail else args
        if body[:1] and body[0].lower() in ("-path", "-literalpath"):
            body = body[1:]
        paths = body if len(body) == 1 else []
    elif verb == "certutil":
        paths = [args[1]] if len(args) == 3 and args[0].lower() == "-hashfile" and args[2].lower() == "sha256" else []
    else:
        return None
    return set(paths) if paths and all(_skill_operand(p, listing=False) for p in paths) else None


LS_FLAGS = frozenset({"-l", "-a", "-la", "-al", "-1"})      # an exact allow-list: no -R, -L or long option


def _skill_list_operands(command):
    """orch#242: the path words of a call that is exactly ONE `ls` of skills paths, else None. Forms: `ls [-l|-a|-la|-al|-1]* P+`
    (the flags are LS_FLAGS, and only before the paths). A path P is as _skill_hash_operands' (plain, absolute, forward slashes,
    no quote, expansion, glob, `..` or stream colon, equal written and resolved forms, no secret) but may be an existing
    directory or file, inside a config.DESK_DIRS root or the root itself. It lists names, sizes and dates and opens no
    contents. Operands outside the roots are not lifted, so one of them keeps the whole call asking."""
    parsed = _skill_words(command)
    if parsed is None or parsed[0] != "ls":
        return None
    args = list(parsed[1])
    while args and args[0] in LS_FLAGS:
        args.pop(0)
    return set(args) if args and all(_skill_operand(p, listing=True) for p in args) else None


def _skill_words(command):
    """(verb, args) of ONE simple command whose every word is plain, else None: the screen both skills reads share."""
    if (not isinstance(command, str) or CONTROL_CHARS.search(command) or NOT_SIMPLE.search(command) or "$" in command):
        return None
    try:
        words = [raw for raw, _ in resolve.shell_words(command)]
    except ValueError:
        return None
    if not words or not all(resolve.plain_word(w) for w in words):
        return None
    return words[0].lower(), words[1:]


def _skill_operand(p, listing):
    """A plain absolute path word naming an existing regular file strictly inside a skills root (a directory, or the root
    itself, too, when `listing`), reached without a link, and no secret."""
    if (p.startswith("-") or not os.path.isabs(p) or resolve.DRIVE_RELATIVE.match(p) or ":" in p[2:]
            or resolve.GLOB_CHARS.search(p) or {".", ".."} & set(p.replace("\\", "/").split("/"))):
        return False
    forms = resolve.same_forms(p)
    if not forms or _hits(forms[1], SECRET_GLOBS) or not (os.path.isfile(forms[1]) or listing and os.path.isdir(forms[1])):
        return False
    return any(resolve.inside(forms[1], r) and (listing or forms[1] != r) for r in (resolve.real(str(d)) for d in config.DESK_DIRS))


def _git_read_operands(command, strict=True, held=(), cwd=None):
    """(The path operands, the -C dir or None) of a frozen read form, else None. Desk context additionally permits
    literal repo-file sha256sum (`--` optional) and the working-tree diff at the root (cwd there, or an explicit absolute
    `-C <project root>` that operands resolve against, with an optional leading `--no-pager`), SP/TAB separators only. `strict`
    False skips only the no-rev form's registered-worktree and inside-the-tree checks, so a call that merely LOOKS like that
    form still has its operands judged under -C by _lifted_where (secrets hold there whether or not the form is lifted).
    After `git|git.exe --no-pager` (the three diff forms below may omit `--no-pager`; the rest require it), in exactly this
    order, with an optional `-C <abs plain dir under C:\\projects>` before the verb:
        diff --stat <rev> <rev> -- <path>+
        diff --no-textconv --no-ext-diff [--stat|--name-status|-U<d>] <rev> <rev> -- <path>+     two revs: a work-tree diff would
            run clean filters; --name-status (P23-244) is taken with two revs only
        diff --no-textconv --no-ext-diff [--stat|-U<d>] <rev> -- <path>+   ONE rev (orch#396): a work-tree diff, so it takes the
            no-rev form's conditions: a registered _scratch/wt -C and operands inside it, off git's entries and the live config
        `-C <dir> --no-pager` is read as `--no-pager -C <dir>` (orch#396); a second --no-pager or any other global still refuses
        diff --no-textconv --no-ext-diff [--stat|-U<d>] -- <path>+  NO revs, a work-tree diff: only with a -C that is a
            registered _scratch/wt worktree (_registered_worktree) and operands that resolve inside it, not onto a git entry
            or a live config file. It may run a filter/process/fsmonitor program the repo's config already names (accepted
            residual, oc#290: seats cannot write repo config, oc#283)
        hash-object --no-filters -- <path>+           raw-file blob ids; no -w, so no object is written
        status --short [-- <path>+]                   needs `--no-optional-locks -c core.fsmonitor=false` before -C
        log --oneline|FORMAT --no-show-signature [-N] [<rev>] -- <path>+     FORMAT (orch#400) is resolve.git_format's
            `--format=<listed placeholders>` or `--pretty=format:<same>`; the same lifts `show`'s --format= slot
        log --oneline --no-show-signature --no-textconv --no-ext-diff [-N] -S <ASCII word> [<rev>] -- <path>+
        rev-parse (--verify [--short] <rev> | --show-toplevel | --git-path <path>)
        show --no-show-signature --no-textconv --no-ext-diff (--format=|--oneline) [--stat|--name-only|--no-patch] <rev> -- <path>+
        ls-files -- <path>+
        grep [-nEFiwIlcHhvPaz | -A<n> | -B<n> | -C<n>]... <pattern> [<hex commit>] -- <path>+     (D13, orch#84) `--no-pager` may be omitted; the pattern is
            one plain word not starting with `-`, or one quoted literal of [A-Za-z0-9_ ./\\^|-] not starting with `-`, read only
            as the pattern token right after the anchored `git [-C <dir>] grep <flags>` prefix (GREP_PATTERN), so a `|` inside it
            is not a pipe and a quote anywhere else is judged as before. Pager residual: an accepted form without --no-pager under
            oc#295, not a guarantee that git will not page.
    A `;`/`|` chain of exact read stages (git -C <dir> show HEAD:<path>, ls-remote origin refs/heads/main, rev-parse [--short] HEAD,
    guarded status --short, cat <abs file>, grep, wc -l, od -c, sed -n 'N,Mp', head -N, and stdin-only tr -d '\r', sha256sum, cut -c1-N)
    is read first, by _read_pipeline_operands, and lifted only when every stage matches and each `;` pipeline starts sourced. Otherwise: no other option, no other -c, no chaining, redirect or substitution, no glob or `:(` magic, no `..` or `:` in a rev, so
    no blob, range or one-sided diff. _config_hit lifts the config hits those operands cause and nothing else: the -C dir,
    the cwd and any other word keep theirs. A word that is also a rev or the dir is not an operand. Git still reads its repo
    config: status refreshes the index through any configured clean/process filter, which --no-optional-locks does not stop.
    Accepted residual, oc#295: without `--no-pager` an inherited GIT_PAGER/PAGER or an existing core.pager/pager.diff could
    run a pager program if a call ever has a tty (the chairs' Bash has none in normal use); the same class as oc#290's
    filter/fsmonitor residual, and those config surfaces stay gated. Revisit if a pager process is seen under a chair."""
    skills = _skill_hash_operands(command) or _skill_list_operands(command)
    if skills:
        return skills, None
    desk = roles.has_behavior(held, "stands_in_for_escalations")
    if (desk or roles.has_behavior(held, "validates")) and cwd is not None:
        # Literal Desk reads lift only file operands; Git's configured filter/fsmonitor/pager residual remains.
        # P37-13: a `validates` holder (VAL) gets only the hash-object read under a registered worktree's -C.
        if "\0" not in command and not any(c.isspace() and c not in " \t" for c in command):
            words = re.split(r"[ \t]+", command.strip(" \t"))
            cut, root, hashing = None, None, False
            if desk and words[0] == "sha256sum":
                cut = 2 if words[1:2] == ["--"] else 1
            elif words[:1] == ["git"]:
                i = 2 if words[1:2] == ["--no-pager"] else 1
                if words[i:i + 1] == ["-C"] and i + 1 < len(words):
                    root, i = words[i + 1], i + 2
                if desk and words[i:i + 3] == ["diff", "--no-textconv", "--no-ext-diff"]:
                    i += 3
                    flags = i
                    if i < len(words) and re.fullmatch(r"-U[0-9]+", words[i]):
                        i += 1
                    if words[i:i + 1] == ["--stat"]:
                        i += 1
                    # With a -C only the one flag the general parser resolves (for the secret fence's base) is admitted.
                    if words[i:i + 1] == ["--"] and (root is None or i - flags < 2):
                        cut = i + 1
                elif words[i:i + 1] == ["hash-object"]:
                    # P37-10: the LF blob id a landing receipt quotes. Operands only, after at most one bare `--` (P37-13): an option
                    # word (-w, --stdin, --path, --no-filters) fails the operand loop below. Without --no-filters git may run a clean
                    # filter the repo config names (oc#290's residual).
                    cut = i + (2 if words[i + 1:i + 2] == ["--"] else 1)
                    hashing = words[cut:cut + 1] != [] and not words[cut].startswith("-")
                    cut = cut if hashing else None
            repo = resolve.same_forms(str(config.PROJECT_DIR))
            bound = repo
            if root is not None:      # operands resolve against the explicit -C: the project root itself, or (hash-object) a registered worktree
                base = _plain_path(root, cwd) if os.path.isabs(root) and ".." not in root.replace("\\", "/").split("/") else None
                if base and repo and base[1] == repo[1]:
                    pass
                elif base and hashing and _registered_worktree(root):
                    bound = base
                else:
                    cut = None        # any other -C is the general grammar's to judge below
            if not desk and bound is repo:
                cut = None            # VAL: the worktree hash form only; everything else keeps its normal verdict
            if cut is not None:
                if root is None:
                    base = resolve.same_forms(str(cwd))
                    if not base or not repo or not resolve.inside(base[1], repo[1]) or (words[0] == "git" and base[1] != repo[1]):
                        return None
                anchor = base[1] if root is not None else cwd
                paths = words[cut:]
                if not paths:
                    return None
                for p in paths:
                    parts = p.replace("\\", "/").split("/")
                    forms = _plain_path(p, anchor)
                    tail = p[2:] if re.match(r"^[A-Za-z]:/", p) else p
                    if (not forms or p.startswith(("-", ":")) or resolve.GLOB_CHARS.search(p)
                            or ":" in tail or any(part.lower() in (".", "..", ".git") for part in parts)
                            or not resolve.inside(forms[1], bound[1]) or forms[1] == bound[1]
                            or not os.path.isfile(forms[1])):
                        return None
                return set(paths), None
    piped = _read_pipeline_operands(command)
    if piped is not None:
        return piped
    quoted = GREP_PATTERN.match(command)
    if quoted:
        command = command[:quoted.start(1)] + "Q" + command[quoted.end(1):]
    if NOT_SIMPLE.search(command) or "$" in command:
        return None
    try:
        words = [raw for raw, _ in resolve.shell_words(command)]
    except ValueError:
        return None
    if len(words) < 3 or words[0].lower() not in ("git", "git.exe"):
        return None
    pager_off = words[1] == "--no-pager"
    i, where, pager_free = 2 if pager_off else 1, None, False
    status_globals = words[i:i + 3] == STATUS_GLOBALS
    if status_globals:
        i += 3
    if i + 1 < len(words) and words[i] == "-C":
        where, i = words[i + 1], i + 2
        if (not os.path.isabs(where) or not resolve.plain_word(where) or ".." in where.replace("\\", "/").split("/")
                or not resolve.inside(resolve.real(where), resolve.real(str(config.PROJECT_DIR)))):
            return None
        if not pager_off and words[i:i + 1] == ["--no-pager"]:          # orch#396: `-C <dir> --no-pager` is `--no-pager -C <dir>`
            pager_off, i = True, i + 1
    rest = words[i:]
    verb = rest[0] if rest else None
    if (verb == "status") != status_globals:
        return None
    revs, paths, in_tree = [], None, False
    if verb == "diff" and rest[:3] == ["diff", "--no-textconv", "--no-ext-diff"] and (
            rest[3:4] == ["--"] or (rest[3:4] and (rest[3] == "--stat" or UNIFIED.fullmatch(rest[3])) and rest[4:5] == ["--"])):
        if where is None or (strict and not _registered_worktree(where)):
            return None
        paths, in_tree, pager_free = rest[4 if rest[3] == "--" else 5:], True, True
    elif verb == "diff" and rest[:2] == ["diff", "--stat"] and len(rest) >= 6 and rest[4] == "--":
        revs, paths, pager_free = rest[2:4], rest[5:], True
    elif verb == "hash-object" and rest[:3] == ["hash-object", "--no-filters", "--"]:
        paths = rest[3:]
    elif verb == "status" and rest[:2] == ["status", "--short"] and (len(rest) == 2 or rest[2] == "--"):
        paths = rest[3:]
    elif verb == "diff" and rest[:3] == ["diff", "--no-textconv", "--no-ext-diff"] and "--" in rest[3:]:
        # orch#396: one optional --stat or -U<n>, then two revs; ONE rev (a work-tree diff) only under a registered worktree.
        # P23-244: --name-status takes the same slot, with two revs only.
        cut = rest.index("--", 3)
        pre = rest[3:cut]
        names = pre[:1] == ["--name-status"]
        if names or pre[:1] == ["--stat"] or (pre and UNIFIED.fullmatch(pre[0])):
            pre = pre[1:]
        if len(pre) == 2 or (len(pre) == 1 and not names and where is not None and (not strict or _registered_worktree(where))):
            revs, paths, in_tree, pager_free = pre, rest[cut + 1:], len(pre) == 1, True
    elif verb == "show" and rest[:4] == SHOW_SWITCHES and len(rest) >= 6 and (rest[4] in SHOW_PRETTY or resolve.git_format(rest[4])):
        cut = 6 if rest[5] in SHOW_MODIFIERS else 5          # an optional modifier, then exactly one rev, then `--`
        if len(rest) > cut + 1 and rest[cut + 1] == "--":
            revs, paths = rest[cut:cut + 1], rest[cut + 2:]
    elif verb == "ls-files" and rest[:2] == ["ls-files", "--"]:
        paths = rest[2:]
    elif verb == "grep":
        n = 1
        while n < len(rest) and GREP_FLAG.fullmatch(rest[n]):
            n += 1
        tail = rest[n + 1:]
        if len(tail) > 1 and GREP_REV.fullmatch(tail[0]) and tail[1] == "--":
            revs, tail = tail[:1], tail[1:]          # orch#84: one commit, read from git's objects, never a path operand
        if tail[:1] == ["--"] and resolve.plain_word(rest[n]) and not rest[n].startswith("-"):
            paths, pager_free = tail[1:], True
    elif verb == "rev-parse":
        if rest == ["rev-parse", "--show-toplevel"]:
            paths = []
        elif len(rest) == 3 and rest[1] == "--git-path":
            paths = rest[2:]
        elif rest[1:2] == ["--verify"]:
            cut = 3 if rest[2:3] == ["--short"] else 2
            if len(rest) == cut + 1:
                revs, paths = rest[cut:], []
    elif (verb == "log" and (rest[1:2] == ["--oneline"] or resolve.git_format(rest[1] if len(rest) > 1 else ""))
          and rest[2:3] == ["--no-show-signature"] and "--" in rest):
        cut = rest.index("--")
        pre = rest[3:cut]
        pickaxe = pre[:2] == ["--no-textconv", "--no-ext-diff"]
        if pickaxe:
            pre = pre[2:]
        if pre and LOG_COUNT.fullmatch(pre[0]):
            pre = pre[1:]
        if pickaxe:
            if len(pre) < 2 or pre[0] != "-S" or not LOG_SEARCH.fullmatch(pre[1]):
                return None
            pre = pre[2:]
        if len(pre) > 1:
            return None
        revs, paths = pre, rest[cut + 1:]
    if paths is None or (not paths and verb not in ("status", "rev-parse")) or not (pager_off or pager_free):
        return None
    if not all(GIT_REV.fullmatch(r) and not r.startswith("-") and ".." not in r for r in revs):
        return None
    if not all(resolve.plain_word(p) and not p.startswith(("-", ":")) and not resolve.GLOB_CHARS.search(p) for p in paths):
        return None
    if in_tree and strict:       # every operand must land inside the registered tree, off git's own entries and the live config
        tree, live = resolve.real(where), _meta_paths()
        for p in paths:
            there = resolve.real(os.path.join(where, p))
            if not resolve.inside(there, tree) or there in live or _hits(there, GIT_CONFIG_GLOBS):
                return None
    return set(paths) - set(revs) - {where}, where


def _git_read_hint(command, token):
    """The copyable form of a read-only git verb, for the reason of a config-gate refusal whose unlifted PATH OPERAND is
    `token` (oc#284). Text only: nothing is granted and the verdict does not change. None for a -C, cwd or rev hit, a
    chained or redirected call, an unrecognised verb or a blame."""
    if NOT_SIMPLE.search(command) or "$" in command:
        return None
    try:
        words = [raw for raw, _ in resolve.shell_words(command)]
    except ValueError:
        return None
    if len(words) < 3 or words[0].lower() not in ("git", "git.exe"):
        return None
    i = 2 if words[1] == "--no-pager" else 1
    if words[i:i + 3] == STATUS_GLOBALS:
        i += 3
    where = None
    if words[i:i + 1] == ["-C"]:
        where, i = words[i + 1:i + 2], i + 2
    verb = words[i] if i < len(words) else None
    form = GIT_READ_FORMS.get(verb)
    rest = words[i + 1:]
    if verb in ("diff", "show", "log"):          # a rev before `--` is not a path; without `--` there is no operand to name
        rest = rest[rest.index("--") + 1:] if "--" in rest else []
    elif verb == "rev-parse":
        rest = rest[1:] if rest[:1] == ["--git-path"] else []
    return form if form and token in rest and token not in (where or []) and not token.startswith("-") else None


def _with_hint(why, command, entry):
    hint = _git_read_hint(command, entry[0]) if isinstance(command, str) else None
    return f"{why} | an allowed read form (other gates still apply): {hint}" if hint else why


WRITERS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
# The git name may be one whole quoted word ('git', "git.exe"); a spliced one (g'i't) is not read: oc#283.
GIT_CONFIG_WRITE = re.compile(r"(?<![\w.-])([\"']?)git(?:\.exe)?\1(?:\s+-C\s+(?:\"[^\"]*\"|'[^']*'|\S+))?\s+config\b"
                              r"(?![^;&|\r\n]*\s(?:--get\S*|--list|-l|--show-origin|--show-scope)(?:\s|$))", re.I)


def _git_config_spans(command, msys):
    """Separate visible command heads, keeping quoted and escaped separators inside their original words."""
    quote, start, i = None, 0, 0
    while i < len(command):
        char, nxt = command[i], command[i + 1:i + 2]
        if quote == "'":
            if char == "'":
                if not msys and nxt == "'":
                    i += 1
                else:
                    quote = None
        elif quote == '"':
            if char == '"':
                if not msys and nxt == '"':
                    i += 1
                else:
                    quote = None
            elif nxt and ((msys and char == "\\" and nxt in "$`\"\\\n") or
                          (not msys and char == "`")):
                i += 1
        elif nxt and ((msys and char == "\\") or (not msys and char == "`")):
            i += 1
        elif char in "'\"":
            quote = char
        elif char in ";&|\r\n":
            yield command[start:i]
            start = i + 1
        i += 1
    yield command[start:]


COMMIT_VALUE = re.compile(r"""(?:'[^']*'|"[^"$`]*"|[A-Za-z0-9._/:@+=-]+)""")


def _sweep_commit_data(command, pattern, msys=False):
    """Release a regex hit only when its sweep-looking text belongs to a value or a pathspec.

    Keep every other byte for the original regex to judge. Unknown command heads and failed
    tokenization retain its denial; this predicate never introduces a new denial.
    """
    try:
        seen = False
        for span in _git_config_spans(command, msys):
            if not pattern.search(span):
                continue
            seen = True
            raws = ["".join(parts) for parts in resolve._glued_words(span)]
            words = [resolve._dequote(raw, msys) for raw in raws]
            if not words or not re.fullmatch(r"git(?:\.exe)?", words[0], re.I):
                return False
            i = 1
            while i < len(words) and words[i].startswith("-"):
                if words[i] in ("-C", "-c"):
                    i += 2
                else:
                    i += 1
            if i >= len(words) or words[i] != "commit":
                return False
            offsets, pos = [], 0
            for raw in raws:
                start = span.find(raw, pos)
                if start < 0 or span[pos:start].strip():
                    return False
                pos = start + len(raw)
                offsets.append((start, pos))
            masked = list(span)

            def blank(index, value=None):
                # Only literal scalar values can leave the original regex's judgment.
                if not COMMIT_VALUE.fullmatch(raws[index] if value is None else value):
                    raise ValueError("unsupported commit value")
                start, end = offsets[index]
                masked[start:end] = " " * (end - start)

            i += 1
            while i < len(words):
                word = words[i]
                if word == "--":
                    start = offsets[i][0]
                    masked[start:] = " " * (len(span) - start)
                    break
                takes = word in ("--message", "--file", "--reuse-message", "--reedit-message", "--template")
                if any(word.startswith(flag + "=") for flag in
                       ("--message", "--file", "--reuse-message", "--reedit-message", "--template")):
                    blank(i, raws[i].partition("=")[2])
                elif word.startswith("-") and not word.startswith("--"):
                    for j, flag in enumerate(word[1:], 1):
                        if flag.lower() == "a":
                            return False
                        if flag in "mFCct":
                            if word[j + 1:]:
                                prefix = word[:j + 1]
                                if not raws[i].startswith(prefix):
                                    return False
                                blank(i, raws[i][len(prefix):])
                            else:
                                takes = True
                            break
                if takes:
                    i += 1
                    if i >= len(words):
                        return False
                    blank(i)
                i += 1
            if pattern.search("".join(masked)):
                return False
        return seen
    except ValueError:
        return False


def _git_config_read(raws, msys):
    """Only the bounded literal query actions and arities exempt a newly recognized config head."""
    if any(re.search(r"[$`()%!<>\r\n]", raw) for raw in raws):
        return False
    words = [resolve._dequote(raw, msys) for raw in raws]
    scopes = {"--local", "--global", "--system", "--worktree"}
    displays = {"--show-origin", "--show-scope"}
    seen, i = set(), 0

    def modifiers(index):
        while index < len(words) and words[index] in scopes | displays:
            word = words[index]
            if word in seen or (word in scopes and seen & scopes):
                return None
            seen.add(word)
            index += 1
        return index

    i = modifiers(i)
    if i is None or i == len(words):
        return False
    action = words[i]
    arities = {"--get": (1, 2), "--get-all": (1, 2), "--get-regexp": (1,),
               "--get-urlmatch": (2,), "--list": (0,), "-l": (0,), "get": (1,), "list": (0,)}
    if action in arities:
        i += 1
        if action in ("get", "list"):
            i = modifiers(i)
            if i is None:
                return False
        operands = words[i:]
        return len(operands) in arities[action] and all(word and not word.startswith("-") for word in operands)
    return len(words[i:]) == 1 and bool(action) and not action.startswith("-") and action != "edit"     # `edit` opens core.editor


# Globals that take the NEXT word as their value; every other `-`-led word before the verb is value-less (_git_config_write).
GIT_VALUE_GLOBALS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"})


def _git_config_write(command, msys=False):
    """Add extra-global/repeated-C config heads; bare/single-C judgments remain the regex floor's."""
    for span in _git_config_spans(command, msys):
        try:
            raws = [raw for raw, _ in resolve.shell_words(span, msys)]
            if not raws or not re.fullmatch(r"([\"']?)git(?:\.exe)?\1", raws[0], re.I):
                continue
            i, directories, extra, malformed = 1, 0, False, False
            while i < len(raws):
                option = resolve._dequote(raws[i], msys)
                if option.startswith("--git-dir="):
                    extra = True
                    malformed |= not resolve._dequote(option.partition("=")[2], msys)
                    i += 1
                elif option in GIT_VALUE_GLOBALS and i + 1 < len(raws):
                    value = resolve._dequote(raws[i + 1], msys)
                    directories += option == "-C"
                    extra |= option != "-C"
                    malformed |= option != "-C" and not value
                    i += 2
                elif option.startswith("-"):
                    extra, i = True, i + 1           # a value-less global: --no-pager, --no-optional-locks, -P, --bare, ...
                else:
                    break
            verb = resolve._dequote(raws[i], msys) if i < len(raws) else None
            # The floor reads only an unquoted `config` after at most one -C, so a quoted verb is this function's too.
            if (extra or directories > 1 or raws[i:i + 1] != ["config"]) and verb == "config":
                if malformed or not _git_config_read(raws[i + 1:], msys):
                    return True
        except ValueError:
            continue
    return False


# The subject: one quoted ASCII word of letters, digits, spaces and . , : - _ / # ( ) + = @ [ ]. Nothing a shell
# expands, escapes, chains or redirects, even inside quotes.
COMMIT_SUBJECT = re.compile(r"""^(["'])([ #()+,\-./0-9:=@A-Z\[\]_a-z]{1,120})\1$""")
OC_CONFIG_WHY = ("ROOM: the OC chair changes a live config surface only by a direct edit of a Claude or Codex config under "
                 "the \"configs\" permission; anything else, hand it to the Desk or the engineer who owns the change (oc#267, oc#300)")
CONFIG_WHY = ("ROOM: config surface; @OC approves this call once and you run it yourself (oc#267, owner 10-7)")
# orch#46: the resolver cannot see through `$W/room/rules.toml` or a loop var, so a write through one reached a config surface
# unasked. An unresolved expansion, a protected name and a redirect or write verb in one command ask instead. The name test is
# textual with no worktree exemption (`$W` hides the real root); a computed name and a read through `$` stay named residuals.
EXPANSION = re.compile(r"\$[\w{(@*#?!]|`")


def _glob_name(glob):
    """A pattern for the name a config glob protects, spelled anywhere in a command: the glob's `*/` root dropped, `*` as one
    path part's characters, either slash, and no word character on either side (so `.git` is not `.gitignore`)."""
    parts = (re.escape(part).replace(r"\*", r"[^/\\\s]*") for part in glob.removeprefix("*/").split("/"))
    return r"(?<![\w.-])" + r"[/\\]".join(parts) + r"(?![\w.-])"


# Derived from the same lists _config_path tests, so the two cannot drift.
PROTECTED_NAME = re.compile("|".join(map(_glob_name, [*ROOM_CONFIG_NAMES, *CONFIG_GLOBS, *GIT_CONFIG_GLOBS])), re.I)
SHELL_WRITE = re.compile(
    r"(?<![-=<>&0-9])>{1,2}(?![=&>])|\bsed\s+-[A-Za-z]*i|\b(?:tee|cp|mv|rm|touch|mkdir|ln|truncate|install)\b|"
    r"\bgit\s+(?:add|commit|checkout|restore|apply|stash|reset|merge)\b|"
    r"\b(?:Set-Content|Add-Content|Out-File|Clear-Content|Remove-Item|Copy-Item|Move-Item|New-Item)\b", re.I)


def _draft_folder(chair):
    """orch#90: <project>/_scratch/<chair>, the caller's own scratch draft location, resolved; None with no chair or when the
    folder is, or sits under, a link. A draft location, not an inert one: Claude Code still loads a nested CLAUDE.md for a
    chair that reads files there (a named residual, HOME _own_draft, TRIGGER a seat acting on another chair's draft)."""
    forms = resolve.same_forms(str(config.PROJECT_DIR / "_scratch" / chair)) if chair else None
    return forms and forms[1]


def _own_draft(path, folder, workspace):
    """A CLAUDE.md or AGENTS.md inside the caller's draft `folder`, but never one in its `workspace` or a folder above it
    (Claude and Codex load those from the working directory upward), and never a file with a second hard link, which IS
    the other file. A stat that fails for any reason but absence keeps the ordinary verdict."""
    if not (folder and workspace and resolve.inside(path, folder) and _hits(path, DRAFT_GLOBS)):
        return False
    if resolve.inside(workspace, posixpath.dirname(path)):
        return False
    try:
        return os.stat(path).st_nlink <= 1
    except FileNotFoundError:
        return True                             # a new draft
    except (OSError, ValueError):
        return False


def _config_path(path, meta, worktree_root, drafts=(None, None)):
    """Whether a RESOLVED path is a live config surface: the live room's own judge and config (`meta`), a repo's git
    entries, or the vendor, mod and project config globs outside _scratch/wt. A worktree's copy of any of them is code
    under review (oc#267, REV room:279601). `drafts`, (the caller's draft folder, its resolved workspace): an own draft
    is not config by its name alone, though any other config glob still holds inside the folder (orch#90)."""
    if path in meta or _hits(path, GIT_CONFIG_GLOBS):
        return True
    shared = resolve.real(str(telegram_route.root()))      # every room's Telegram spool and ledger (oc#274 S2)
    if resolve.inside(path, shared):
        return True
    globs = CONFIG_GLOBS
    if _own_draft(path, *drafts):
        globs = tuple(g for g in CONFIG_GLOBS if g not in DRAFT_GLOBS)
    return _hits(path, globs) and not resolve.inside(path, worktree_root)


def config_surface_test():
    """The judge's own test for a resolved path being a live config surface, bound to the live room's files now."""
    meta, worktree_root = _meta_paths(), _wt_root()
    return lambda path: _config_path(path, meta, worktree_root)


def _copy_targets(command, msys, res, meta):
    """oc#235: a copy or move into a DIRECTORY overwrites destination + source leaf, so `Copy-Item _scratch/config.py room/`
    lands on room/config.py though no operand names it. Rather than model every copy syntax: a copy-family verb (resolve.copies:
    anywhere, bar a simple command led by a reader such as rg) and a judged operand that is a directory holding live meta config
    -> every meta file in it is judged as a target, under the existing config verdict (an ask; the OC chair is denied).
    Additive: _config_hit judges these after the literal operands. Named cost: `cp notes.md room/` asks too. Not covered:
    other verbs (robocopy, xcopy, tar -C ...), a link at the target, and config-glob directories beyond the meta files."""
    try:
        if not resolve.copies(command, msys):
            return []
        tokens = resolve.shell_tokens(command, msys)
    except ValueError:
        return []
    specs = _git_pathspecs(command, msys)
    free = {word for word in specs if tokens.count(word) == specs.count(word)}      # only ever a git pathspec: a read, not a destination
    worktree_root = _wt_root()
    inferred = [(token, m, root) for token, where, root in res["judged"] if token not in free
                for m in sorted(meta) if m.rpartition("/")[0] == where]
    # R11b: the root of a config directory (.claude, .codex, .git/hooks) misses the globs that hold its children, so a copy
    # into it is judged as a copy to path/*. A literal child or subdirectory already hits the glob.
    inferred += [(token, where + "/*", root) for token, where, root in res["judged"]
                 if token not in free and token != "(cwd)" and where and not _config_path(where, meta, worktree_root)
                 and _config_path(where + "/*", meta, worktree_root)]
    return inferred


GIT_READ_VERBS = frozenset({"diff", "status", "log", "ls-files", "show"})
GIT_STAGE_END = frozenset({"&&", "||", "|"})
GIT_STAGE_START = GIT_STAGE_END | {"do", "then", "else"}
PLAIN_SPEC = re.compile(r"[\w./\\:@~^=,+-]+")


def _git_pathspecs(command, msys):
    """P23-117: the words after `--` in each `git [--no-pager] [-C dir] diff|status|log|ls-files|show ...` stage, so
    _copy_targets can tell a pathspec (a read) from a copy destination. A stage starts the command or follows a word ending
    `;` or one of `&& || | do then else`, and ends at a word ending `;` or one of `&& || |`. Every word of the stage must be
    plain; any other character, any parse doubt, returns [] and exempts nothing."""
    try:
        words = [raw for raw, _ in resolve.shell_words(command, msys)]
    except ValueError:
        return []
    out, i = [], 0
    while i < len(words):
        if words[i] != "git" or (i and not (words[i - 1].endswith(";") or words[i - 1] in GIT_STAGE_START)):
            i += 1
            continue
        stage, j = [], i + 1
        while j < len(words) and words[j] not in GIT_STAGE_END:
            stage.append(words[j].removesuffix(";"))
            if words[j].endswith(";"):
                break
            j += 1
        k = 1 if stage[:1] == ["--no-pager"] else 0
        if stage[k:k + 1] == ["-C"] and len(stage) > k + 1:
            k += 2
        if stage[k:k + 1] and stage[k] in GIT_READ_VERBS and "--" in stage[k:]:
            if not all(PLAIN_SPEC.fullmatch(word) for word in stage[k:]):      # the -C dir may be a $VAR; the rest may not
                return []
            out += stage[stage.index("--", k) + 1:]
        i = j + 1
    return out


SPILL_VERBS = {"PowerShell": "copy-item", "Bash": "cp"}


def _own_spill_folder(tool, workspace, context):
    """(written, resolved) of a Claude chair's OWN current-session tool-results folder, any role, else None: the one folder
    _spill_copy reads from and _config_hit's cwd lift names (orch#84; every role since orch#91). The slug and session come
    from the authenticated workspace and the call's session proof, never from the command: chairs share a workspace slug.
    None on a link. The session transcript beside the folder and the slug folder above it are never this folder."""
    ctx = context or {}
    session = ctx.get("occupant_session")
    if (tool not in SHELLS or not workspace or not session or ctx.get("vendor") != "claude"
            or ctx.get("session_id") != session):
        return None
    return resolve.same_forms(os.path.join(str(config.PROJECTS_DIR), transcript.slug(os.path.normpath(workspace)), session,
                                           "tool-results"))


def _spill_copy(tool, command, cwd, workspace, context):
    """orch#18: the source word of a Claude chair's plain `Copy-Item <src> <dst>` (PowerShell) or `cp <src> <dst>` (Bash)
    of its OWN tool-results spill into a file in its own _scratch, else None. Any role since orch#91: a spill is one JSON
    line the native Read cannot page, and an OC's shell read of it is a deny. The slug and session come from the
    authenticated workspace and the call's session proof, never from the command: chairs share a workspace slug. The
    source is one existing regular file directly in <projects>/<slug>/<current occupant session>/tool-results, no link on
    its path; the destination is a new or existing file strictly inside <workspace>/_scratch. The caller lifts only the
    source from the config-surface verdict; the secret judgment runs before it, and the destination is judged as ever.
    The session transcript is not a source (rules f-r F1 on orch#91): its copy gets ordinary judgment.
    Named residual, not a safety claim: the check is on the path, never the content. A spill may hold anything the
    session's tools returned, an OC's permitted oc#203 reads included, and its copy is readable by every chair; the
    original transcripts and tool-results stay readable where they are (orch#102 deferred: HOME the oc#203 secret fence)."""
    root = _own_spill_folder(tool, workspace, context)
    if root is None or not isinstance(command, str) or NOT_SIMPLE.search(command) or "$" in command:
        return None
    try:
        words = [raw for raw, _ in resolve.shell_words(command, tool == "Bash")]
    except ValueError:
        return None
    # PowerShell reads a backslash as a path separator, so the plain-word test sees it as a slash; Bash reads it as an
    # escape and still refuses it. Every other plain_word restriction stands, and the returned word is the one as written.
    slashed = (lambda w: w.replace("\\", "/")) if tool == "PowerShell" else (lambda w: w)
    if (len(words) != 3 or words[0].lower() != SPILL_VERBS[tool] or not all(
            resolve.plain_word(slashed(w)) and not re.search(r"[*?\[\]]|^-", w) for w in words[1:])):
        return None
    src, dst = words[1:]
    if any(resolve.local_form(w) != w or slashed(w).startswith("//") for w in (src, dst)):
        return None                                     # a device or share spelling, as written or once slashed
    src_n, dst_n = slashed(src), slashed(dst)
    if (not os.path.isabs(src_n) or resolve.DRIVE_RELATIVE.match(src_n) or resolve.DRIVE_RELATIVE.match(dst_n)
            or ":" in src_n[2:] or ":" in dst_n[2:] or {".", ".."} & set(re.split(r"[\\/]", src + "/" + dst))):
        return None
    got = resolve.same_forms(src_n)
    if not (got and posixpath.dirname(got[1]) == root[1] and os.path.isfile(src_n)):
        return None
    scratch = os.path.join(str(workspace), "_scratch")
    target = resolve.same_forms(dst_n if os.path.isabs(dst_n) else os.path.join(str(cwd or workspace), dst_n))
    base = resolve.same_forms(scratch)
    if not (base and target and resolve.inside(target[1], base[1]) and target[1] != base[1]
            and not os.path.isdir(target[1])):
        return None
    return src


def _config_hit(tool, tool_input, res, workspace, cwd=None, held=(), chair=None, boot=frozenset(), perms=(), context=None):
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if tool in SHELLS and isinstance(command, str):
        base = cwd or workspace or "."

        def lifted(text):
            text = _boot_paths_removed(text, base, boot)
            text = _chair_work_removed(text, base, chair)
            text = _work_runs_removed(text, tool == "Bash", chair)
            return _own_paths_removed(text, workspace)

        low = lifted(command)
        folders = lifted(resolve.search_folder_view(command, tool == "Bash"))
        if word := secret_word_hit(low, folders):
            return _verdict("secret", "deny", SECRET_WHY + f" (a command naming one); matched {word!r}", "builtin")
        for _, _, run in resolve.path_runs(command, tool == "Bash"):      # a secret FILE name at the end of a path run
            real_run = resolve.real(run)
            if _hits(real_run, SECRET_GLOBS) or resolve.key_reach(real_run):
                return _verdict("secret", "deny", SECRET_WHY + " (a command naming one)", "builtin")
    if tool in READ_TOOLS or (tool == FABLE_TOOL and roles.has_behavior(held, "decides_review_queue")):
        return None
    if tool in SHELLS and isinstance(command, str) and (GIT_CONFIG_WRITE.search(command) or
                                                      _git_config_write(command, tool == "Bash")):
        if roles.has_behavior(held, "no_direct_config_edit"):
            return _verdict("config surface", "deny", OC_CONFIG_WHY + " (git config)", "builtin")
        return _verdict("config surface", "escalate", "ROOM: git config writes a repo's config (a planted core.sshCommand runs "
                        "on the next fetch); @OC approves this call once and you run it yourself (oc#267)", "builtin")
    if (tool in SHELLS and isinstance(command, str) and EXPANSION.search(command) and PROTECTED_NAME.search(command)
            and SHELL_WRITE.search(command)):
        if roles.has_behavior(held, "no_direct_config_edit"):
            return _verdict("config surface", "deny", OC_CONFIG_WHY + " (a write through an expansion)", "builtin")
        return _verdict("config surface", "escalate", CONFIG_WHY + "; the call writes through an expansion beside a config name",
                        "builtin")
    meta, worktree_root = _meta_paths(), _wt_root()
    drafts = (_draft_folder(chair), resolve.real(str(workspace)) if workspace else None)      # orch#90
    lifted = (_git_read_operands(command, held=held, cwd=cwd) or (None,))[0] if tool in SHELLS and isinstance(command, str) else None
    spill = _spill_copy(tool, command, cwd, workspace, context)
    lifted = lifted or ({spill} if spill else None)      # only the verified spill source leaves the config verdict
    inferred = _copy_targets(command, tool == "Bash", res, meta) if tool in SHELLS and isinstance(command, str) else []
    skill_dirs = tuple(resolve.real(str(d)) for d in config.DESK_DIRS)
    # orch#84: a shell left in the caller's own tool-results folder is not by itself a config reach. Only resolve's synthetic
    # cwd entry is skipped; a relative word still resolves into that folder and asks, and its reason names the way out.
    own = _own_spill_folder(tool, workspace, context) if cwd else None
    here = resolve.same_forms(str(cwd)) if own else None
    stuck = own if here and here[1] == own[1] else None
    judged = res["judged"]
    synthetic = judged[0] if stuck and judged and judged[0][0] == "(cwd)" else None
    for entry in [*judged, *inferred]:
        path = entry[1]
        if (entry is synthetic or not (path and _config_path(path, meta, worktree_root, drafts))
                or (lifted and entry[0] in lifted)):
            continue
        single = tool in WRITERS and len(res["judged"]) == 1 and res["verdict"] != "unparsed" and path not in meta
        vendor_config = ("/.claude/" in path or "/.codex/" in path or
                         path.endswith(("/claude.md", "/agents.md", "/.mcp.json")))
        configs_ok = (single and "configs" in perms and vendor_config and "/skills/" not in path and
                      not _hits(path, GIT_CONFIG_GLOBS) and not any(resolve.inside(path, d) for d in skill_dirs))
        if roles.has_behavior(held, "no_direct_config_edit"):
            if configs_ok:
                return _verdict("configs", "allow", "a direct Claude or Codex config edit", "builtin")
            return _verdict("config surface", "deny", _with_hint(_named(OC_CONFIG_WHY, entry), command, entry), "builtin")
        if single:
            if "edit_skills" in perms and any(resolve.inside(path, d) and path != d for d in skill_dirs):
                return _verdict("edit skills", "allow", "a direct edit in a named skills directory", "builtin")
            if configs_ok:
                return _verdict("configs", "allow", "a direct Claude or Codex config edit", "builtin")
        why = _with_hint(_named(CONFIG_WHY, entry), command, entry)
        if stuck and resolve.inside(path, stuck[1]):
            why += " | your shell cwd is its tool-results folder; change back to the configured workspace with cd"
        return _verdict("config surface", "escalate", why, "builtin")
    return None


def _commit_message_file(word, workspace):
    """True when `word` is a literal relative _scratch/...txt naming an existing file inside workspace/_scratch/ with
    no link or junction on its path (oc#131: cxc2 84754, oc 84769)."""
    if not re.fullmatch(r"_scratch(?:/[A-Za-z0-9_.-]+)+\.txt", word) or {".", ".."} & set(word.split("/")):
        return False
    forms = resolve.same_forms(os.path.join(str(workspace), word))
    return (forms is not None and os.path.isfile(forms[1]) and
            resolve.inside(forms[1], resolve.real(os.path.join(str(workspace), "_scratch"))))


PUSH_FORM_WHY = ("Shell git push is denied: use mcp__room__push through the protected broker; "
                 "there is no direct Git fallback. Hand the commit to @DESK if you do not hold push authority.")


WORKTREE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def _git_push_grant(tool, tool_input, cwd, workspace, perms, held=()):
    """A holder's path-scoped commit from its configured tree, or (-C) from a registered worktree of it; pushes use the protected broker."""
    if "git_push" not in perms or tool not in SHELLS:
        return None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or NOT_SIMPLE.search(command) or "$" in command:
        return None
    try:
        words = [raw for raw, _ in resolve.shell_words(command)]
    except ValueError:
        return None
    if not words or words[0].lower() not in ("git", "git.exe"):
        return None
    found = _git_verb(words)
    stash = bool(found) and 0 <= found[0] < len(words) and words[found[0]] == "stash"       # orch#229: git's own subcommand
    if "push" in words[1:] and not stash:
        return _verdict("git push", "deny", PUSH_FORM_WHY, "builtin")
    if _git_read_operands(command, strict=True, held=held, cwd=cwd) is not None:
        return None
    if found is None:
        return None
    i, target = found
    if i < 0 or i >= len(words) or words[i] != "commit":
        return None
    own = resolve.same_forms(str(workspace)) if workspace else None
    in_worktree = False
    if target is not None:
        if (not os.path.isabs(target) or not resolve.plain_word(target) or
                {".", ".."} & set(target.replace("\\", "/").split("/"))):
            return _verdict("git push", "deny", "-C must name this chair's workspace or one of its registered worktrees directly", "builtin")
        # P41-8: a registered _scratch/wt/<name> worktree of this room's own repo (the workspace IS the project root), the same
        # bidirectional test the Desk's stash and checkout use. Anything else falls through to the workspace-only test.
        in_worktree = bool(own and own[1] == resolve.real(str(config.PROJECT_DIR)) and WORKTREE_NAME.fullmatch(os.path.basename(target))
                           and _registered_worktree(target, distro=True))
    else:
        target = cwd
        # P20-7: a shell whose cwd is a registered worktree of this project commits there too, the same test as -C.
        in_worktree = bool(target and own and own[1] == resolve.real(str(config.PROJECT_DIR))
                           and WORKTREE_NAME.fullmatch(os.path.basename(str(target))) and _registered_worktree(str(target), distro=True))
    gitdir = resolve.same_forms(str(target)) if target else None
    if not in_worktree and (not own or not gitdir or gitdir[0] != gitdir[1] or gitdir[1] != own[1]):
        return _verdict("git push", "deny", "git must run in this chair's configured workspace, or -C a registered worktree of it", "builtin")
    tail = words[i + 1:]
    if in_worktree and tail[:1] == ["-F"]:        # git -C reads -F under the worktree, but _commit_message_file judged it under the workspace
        return _verdict("git commit", "deny", "with -C a worktree, commit with -m: git reads -F under the worktree", "builtin")
    if len(tail) < 4 or not (tail[0] == "-m" and COMMIT_SUBJECT.fullmatch(tail[1]) or
                             tail[0] == "-F" and _commit_message_file(tail[1], workspace)):
        return _verdict("git commit", "deny", "a Git Push holder commits named paths with -m, or -F a _scratch .txt, and --",
                        "builtin")
    if tail[2] != "--":
        return _verdict("git commit", "deny", "commit must name paths after --", "builtin")
    paths = tail[3:]
    if not paths or any(not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", p) or
                        {".", ".."} & set(p.split("/")) for p in paths):
        return _verdict("git commit", "deny", "commit paths must be literal relative paths", "builtin")
    return _verdict("git commit", "allow", "a path-scoped commit in this chair's tree", "builtin")


# ---- DESK WORKTREE GIT (orch#14/P21-38; owner room:440526) -------------------------------------------------------------
# The Desk's stash and checkout on any registered _scratch/wt/<name> worktree of this project, chair-bound or not, no longer ask @OC. Like ROUTINE this is code,
# consulted only when rules.toml's `destructive` row escalates: it refines that ask and never lifts a deny, a builtin or a
# chain. Three exact forms, each naming the worktree by an absolute `-C` and nothing else; a pathspec resolves against that
# worktree, never the cwd.
DESK_WT_WHY = "ROOM: the Desk's git in a registered project worktree ({what}): allowed without an ask (orch#14, owner room:440526)"
DESK_WT_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
DESK_WT_SHA = re.compile(r"[0-9a-f]{40}")
DESK_WT_SEGMENT = r"(?!\.{1,2}(?:/|$))[A-Za-z0-9_.][A-Za-z0-9_.-]*"
DESK_WT_PATH = re.compile(DESK_WT_SEGMENT + "(?:/" + DESK_WT_SEGMENT + ")*")


def _desk_worktree_git(tool, tool_input, held):
    """What the Desk's call is, when it is exactly `git -C <registered worktree> stash push -u -m <tag>`, `stash apply
    <40 hex>` or `checkout -- <one plain relative path inside that worktree>`; else None."""
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if (tool not in SHELLS or roomconfig.role_key("DESK") not in held or not isinstance(command, str)
            or NOT_SIMPLE.search(command) or "$" in command):
        return None
    try:
        pairs = resolve.shell_words(command)
    except ValueError:
        return None
    # Raw words, each plain: a quote, backslash or expansion in any word means the call is not one of the exact forms.
    if len(pairs) < 5 or pairs[0][0].lower() not in ("git", "git.exe") or not all(resolve.plain_word(raw) for raw, _ in pairs[1:]):
        return None
    words = [raw for raw, _ in pairs[1:]]
    if words[0] != "-C":
        return None
    target, tail = words[1], words[2:]
    if (not os.path.isabs(target) or {".", ".."} & set(target.replace("\\", "/").split("/"))
            or not _registered_worktree(target)):
        return None
    if len(tail) == 5 and tail[:4] == ["stash", "push", "-u", "-m"] and DESK_WT_TAG.fullmatch(tail[4]):
        return "a tagged stash of a registered project worktree"
    if len(tail) == 3 and tail[:2] == ["stash", "apply"] and DESK_WT_SHA.fullmatch(tail[2]):
        return "a stash apply by sha in a registered project worktree"
    if len(tail) == 3 and tail[:2] == ["checkout", "--"] and DESK_WT_PATH.fullmatch(tail[2]) \
            and tail[2].split("/")[0].lower() != ".git":
        root, forms = resolve.real(target), resolve.same_forms(os.path.join(target, tail[2]))
        if forms and forms[1] != root and resolve.inside(forms[1], root):
            return "a checkout of one path inside a registered project worktree"
    return None


# P20-7 (orch#334; owner 947892, 948065): the Desk's own git in its repo root or a registered worktree of it. Consulted only
# when rules.toml's verdict is an escalate; never lifts a deny or a builtin. commit is _git_push_grant's, push the broker's.
DESK_REPO_VERBS = frozenset({"status", "log", "diff", "add", "mv", "worktree", "branch", "checkout", "switch", "merge",
                             "rebase", "stash", "fetch", "pull"})
DESK_REPO_FORBIDDEN = re.compile(r"--(?:force.*|exec.*|upload-pack.*|receive-pack.*|output.*|git-dir.*|work-tree.*|hard|config.*"
                                 r"|ext-diff|textconv|no-verify)|-[A-Za-z]*[fFDxcMC][A-Za-z]*")
DESK_REPO_WORKTREE_SUBS = frozenset({"add", "remove", "prune", "list", "move"})
DESK_REPO_WHY = "ROOM: the Desk's git in its own repo or a registered worktree of it ({what}): allowed without an ask (orch#334, owner 947892)"


DESK_WT_FLAGS = frozenset({"--detach", "--no-checkout", "--quiet", "-q", "--lock", "-n", "--dry-run", "-v", "--verbose"})


def _desk_worktree_operands(sub, rest, wt_root, target):
    """True when `git worktree <sub> <rest>` names only directories that, resolved against the git cwd `target`, sit directly
    under `wt_root` (add: path, then an optional commit-ish, after flags and `-b <new branch>`; remove: one; move: two;
    list and prune: none)."""
    pos, i = [], 0
    while i < len(rest):
        arg = rest[i]
        if arg == "-b" and sub == "add" and i + 1 < len(rest) and not rest[i + 1].startswith("-"):
            i += 2
        elif arg.startswith("-"):
            if arg not in DESK_WT_FLAGS:
                return False
            i += 1
        else:
            pos.append(arg)
            i += 1
    want = {"add": (1, 2), "remove": (1, 1), "move": (2, 2)}.get(sub, (0, 0))
    if not want[0] <= len(pos) <= want[1]:
        return False
    for path in pos[:{"add": 1, "remove": 1, "move": 2}.get(sub, 0)]:
        if os.name == "nt" and path[:1] == "/":   # Git Bash roots a /-led word at its own install, not the drive os.path.join would keep
            return False
        forms = resolve.same_forms(path if os.path.isabs(path) else os.path.join(str(target), path))
        if not forms or forms[0] != forms[1] or forms[1].rpartition("/")[0] != wt_root:
            return False
    return True


def _desk_repo_git(tool, tool_input, held, cwd, workspace):
    """What the Desk's call is, when it is one plain `git [-C <dir>] <verb> ...` of DESK_REPO_VERBS run in this room's repo
    root (the workspace) or a registered worktree of it (-C, else the cwd); else None. No force, exec, config or output flag,
    no `..` segment, no URL; stash drop/clear and `checkout --` are left to their own rows; worktree paths are
    _scratch/wt/<name> directly."""
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if (tool not in SHELLS or roomconfig.role_key("DESK") not in held or not isinstance(command, str) or not workspace
            or NOT_SIMPLE.search(command) or "$" in command):
        return None
    try:
        pairs = resolve.shell_words(command)
    except ValueError:
        return None
    if not pairs or pairs[0][0].lower() not in ("git", "git.exe") or not all(resolve.plain_word(raw) for raw, _ in pairs[1:]):
        return None
    words = [raw for raw, _ in pairs[1:]]
    target = cwd
    if words[:1] == ["-C"]:
        if len(words) < 3:
            return None
        target, words = words[1], words[2:]
    if not words or words[0] not in DESK_REPO_VERBS or not target or not os.path.isabs(str(target)):
        return None
    if {".", ".."} & set(str(target).replace("\\", "/").split("/")):
        return None
    root, own, forms = resolve.real(str(config.PROJECT_DIR)), resolve.same_forms(str(workspace)), resolve.same_forms(str(target))
    if not own or own[1] != root or not forms or forms[0] != forms[1]:
        return None
    at_root = forms[1] == root and os.path.isdir(os.path.join(root, ".git"))
    home = at_root or _registered_worktree(str(target))
    if not home:       # the distro repo's main checkout or a linked worktree of it: local verbs only, no fetch or pull
        distro = resolve.real(worktrees.DISTRO_REPO)
        at_root = forms[1] == distro and os.path.isdir(os.path.join(distro, ".git"))
        if not (at_root or _registered_worktree(str(target), distro=True)) or words[0] in ("fetch", "pull"):
            return None
    verb, args = words[0], words[1:]
    wt_root = _wt_root()
    for arg in args:
        if DESK_REPO_FORBIDDEN.fullmatch(arg) or "://" in arg or "\\" in arg or ".." in arg.split("/"):
            return None
        if verb == "checkout" and arg.startswith("--"):      # the destructive row matches any `checkout --<word>`
            return None
    if verb == "stash":
        # The stash list is repo-wide: only a read at the shared root; in a worktree a push, a read, or an apply of a named sha.
        ok = bool(args) and (args[0] in ("list", "show") or (not at_root and (args[0] == "push" or (
            len(args) == 2 and args[0] == "apply" and DESK_WT_SHA.fullmatch(args[1])))))
        if not ok:
            return None      # a bare stash, pop, drop and clear keep their rows
    if verb == "worktree":
        if not args or args[0] not in DESK_REPO_WORKTREE_SUBS:
            return None
        if not _desk_worktree_operands(args[0], args[1:], wt_root, target):
            return None
    elif any(os.path.isabs(arg) for arg in args if not arg.startswith("-")):
        return None
    if not home:
        return f"git {verb} in the distro repo's " + ("root" if at_root else "worktree")
    return f"git {verb} in " + ("the project root" if at_root else "a registered project worktree")


# ---- ROUTINE (oc#48; oc room:16220 with cxc2 room:16181/16218) --------------------------------------------------------
# A FROZEN table of routine calls an ENG or QC chair makes without asking: code, not rules.toml, so no rules edit widens it.
# It is consulted ONLY when rules.toml's verdict is escalate: it refines an ask, and never turns a deny into an allow or
# touches a builtin (a secret, a config surface). One class survives oc#267's default-allow: a write into the chair's own
# session scratchpad, which is outside C:\projects and so meets the write-outside-the-tree ask.
ROUTINE_WHY = "ROOM: routine ({what}), a frozen oc#48 class: allowed without an ask (oc room:16220)"
TEST_MODULE = re.compile(r"^room\.tests\.[A-Za-z_]\w*$")      # seam_gate.py's module grammar
SCRATCH_BASE = None          # the Claude scratchpad root's base; None is this process's temp dir (tests set it)


def _plain_path(word, cwd):
    """(written, resolved) canonical forms of a plain path word, or None: equal forms only (no link, no junction). A
    shell word must be plain (oc#37: no backslash, quote, comma or expansion) and not drive-relative or rooted-on-drive
    (`C:x`, and `/x` on Windows), so a Windows path here is written with forward slashes."""
    if not resolve.plain_word(word) or resolve.DRIVE_RELATIVE.match(word) or resolve.rooted_without_drive(word):
        return None
    return resolve.same_forms(os.path.join(str(cwd), word))


def _is(word, cwd, target):
    """A plain path word naming exactly `target` (canonical), as written and as resolved."""
    p = _plain_path(word, cwd)
    return bool(p and p[1] == resolve.real(str(target)))


SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _own_pad(session):
    """A Claude chair's own session scratchpad: the ONE existing directory <temp>/claude/<one segment>/<session>/scratchpad, else
    None. The middle segment is whatever Claude names the project (a slug once, an opaque hex id now), so it is found, never
    guessed; the session is the CURRENT occupant's, from the authenticated context, never taken from the call. Zero or several
    matches, or a folder that will not list, mean no pad, so the caller falls to ordinary judgment. The unique-session folder is
    Claude's convention, not a proof that nobody can create or copy one by hand; callers keep the link and containment checks."""
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        return None
    base = os.path.join(SCRATCH_BASE or tempfile.gettempdir(), "claude")
    try:
        with os.scandir(base) as entries:
            found = [pad for entry in entries if os.path.isdir(pad := os.path.join(entry.path, session, "scratchpad"))]
    except OSError:
        return None
    return found[0] if len(found) == 1 else None


def _routine_scratch(tool, tool_input, workspace, context):
    """oc room:16220: a structured Write/Edit into the chair's OWN Claude session scratchpad, a NEW session-bound
    boundary (not oc#37's work/). The payload's session must BE the chair's current occupant; a predecessor, another
    chair's scratchpad, a link or a Codex chair is not routine. No shell writes: this class is structured tools only."""
    ctx = context or {}
    session = ctx.get("occupant_session")
    if (tool not in ("Write", "Edit", "MultiEdit") or ctx.get("vendor") != "claude" or not workspace or not session
            or ctx.get("session_id") != session):
        return False
    target = (tool_input or {}).get("file_path")
    if not isinstance(target, str) or not os.path.isabs(target) or resolve.DRIVE_RELATIVE.match(target):
        return False
    root = _own_pad(session)
    if root is None or resolve.local_form(target) != target or not resolve.same_forms(root):
        return False                            # no device or share form; the root and its ancestors are not links
    p = resolve.same_forms(target)              # a structured path: no shell word rules, but written must equal resolved
    return bool(p and resolve.inside(p[1], resolve.real(root)) and p[1] != resolve.real(root))


def routine(tool, tool_input, cwd, workspace, held, context=None, chair=None):
    """The ROUTINE class this call matches, or None. Only for an ENG or QC chair, and only the one write class left."""
    if not roles.has_behavior(held, "routine_writes"):
        return None
    if tool not in SHELLS and _routine_scratch(tool, tool_input, workspace, context):
        return "a write into your own session scratchpad"
    return None


RECURSIVE = re.compile(r"(\*\*|\s(?-i:-(?=[A-Za-z]{1,4}\b)[a-z]*[rR])|\s--recursive\b|\s-Recurse\b|\s/s\b|(^|[\s;&|(])(rg|find)(\.exe)?(\s|$))", re.I)

# Only these local metadata reads may bypass the recursive-holder false positive of '-or'.
_MONITOR_PORT = (r"Get-NetTCPConnection -LocalPort [0-9]{1,5}(?:,[0-9]{1,5})* -State Listen "
                 r"-ErrorAction SilentlyContinue \| Format-Table LocalPort,OwningProcess")
_MONITOR_CHROME = (r"\(Get-CimInstance Win32_Process -Filter \"Name = 'chrome\.exe'\" \| "
                   r"Where-Object \{ \$_\.CommandLine -like '\*remote-debugging-port\*' \} \| Measure-Object\)\.Count")
_MONITOR_PYTHON = (r"Get-CimInstance Win32_Process -Filter \"Name = 'python\.exe'\" \| "
                   r"Where-Object \{ \$_\.CommandLine -like '\*http\.server\*' -or "
                   r"\$_\.CommandLine -like '\*seam_run\*' -or \$_\.CommandLine -like '\*unittest\*' \} \| "
                   r"Format-Table ProcessId,CommandLine -AutoSize")
MONITOR_READ = re.compile("(?:" + "|".join((_MONITOR_PORT, _MONITOR_CHROME, _MONITOR_PYTHON,
                          "; ".join((_MONITOR_PORT, _MONITOR_CHROME, _MONITOR_PYTHON))))
                          .replace(" ", r"[ \t]+") + ")", re.I)


def _monitor_read(command):
    """A full known read, not a shell-script allowance; each port is a valid local TCP port."""
    if not isinstance(command, str) or not MONITOR_READ.fullmatch(command):
        return False
    ports = re.search(r"-LocalPort[ \t]+([0-9,]+)", command, re.I)
    return ports is None or all(1 <= int(port) <= 65535 for port in ports[1].split(","))


# P45-23: an OC's whole-screen capture into its own session scratchpad. ONE fixed script, matched whole and never parsed; the only
# variable part is the output path, a short .png directly inside the pad. The resolver cannot locate the script's `$b=` words, so
# any other text keeps the ordinary judgment (it asks @OC, which for an OC chair is a deny). The shot can show anything on the
# screen, a password included, and every chair can read a scratchpad: a named residual (OC's scope ruling, room:1201666).
_SCREEN_HEAD = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
                "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
                "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
                "$g=[System.Drawing.Graphics]::FromImage($bmp); "
                "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); "
                "$bmp.Save('")
_SCREEN_TAIL = "')"
_SCREEN_PATH = re.compile(r"[A-Za-z0-9_./\\:-]+")       # no quote, space, $, backtick, ; or newline can sit in the path
_SCREEN_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\.png")
SCREEN_WHY = "ROOM: the OC's one fixed screen-capture script into its own session scratchpad (P45-23): allowed without an ask"


def _screen_capture(tool, command, workspace, context, held):
    """True for the OC chair's exact capture script whose output is a .png directly in its OWN current-session scratchpad. The
    pad is found from the call's session proof by _own_pad, as _routine_scratch finds it, never from the call."""
    ctx = context or {}
    session = ctx.get("occupant_session")
    if (tool != "PowerShell" or not isinstance(command, str) or not workspace or not session or ctx.get("vendor") != "claude"
            or ctx.get("session_id") != session or "OC" not in {roles.role_key(r) for r in held}):
        return False
    if not (command.startswith(_SCREEN_HEAD) and command.endswith(_SCREEN_TAIL)):
        return False
    out = command[len(_SCREEN_HEAD):-len(_SCREEN_TAIL)]
    folder, _, name = out.replace("\\", "/").rpartition("/")
    if (not _SCREEN_PATH.fullmatch(out) or not _SCREEN_NAME.fullmatch(name) or ".." in folder.split("/") or not os.path.isabs(out)
            or resolve.DRIVE_RELATIVE.match(out) or resolve.local_form(out) != out):
        return False
    root = _own_pad(session)                   # the disk scan comes last, after every text check
    if root is None or not resolve.same_forms(root):
        return False
    written = resolve.same_forms(out)          # written must equal resolved: no link or junction on the path
    return bool(written and posixpath.dirname(written[1]) == resolve.real(root))


# P45-24: a seat's parse-only check of a .ps1 inside the workspace's _scratch. ONE full fixed command, matched whole and never parsed; the only
# variable part is the file path. The resolver reads its spaced `$null`, `$t` and `$e` words as unknown variables and would ask @OC (an OC
# chair's own @OC is a deny); this match lifts ONLY that blanket "cannot be located" ask. Every other judgment runs as for a located call:
# the builtin secret and config refusals, a matching rules.toml deny or escalate, then the default. ParseFile executes nothing and the
# command's only output is an error count, so any role may use it. The path is NOT judged as a path by the resolver, so this matcher owns
# the path fence: a local drive path (its only ':' is the drive's, so no alternate stream), strictly inside the real <workspace>/_scratch, no
# link, an existing file.
_PARSE_HEAD = "$e = $null; $t = $null; [void][System.Management.Automation.Language.Parser]::ParseFile('"
_PARSE_TAIL = "', [ref]$t, [ref]$e); \"parse errors: $($e.Count)\""
_PARSE_PATH = re.compile((r"[A-Za-z]:[\\/][A-Za-z0-9_./\\-]*\.ps1" if os.name == "nt"
                          else r"/[A-Za-z0-9_./\\-]*\.ps1"))


def _parse_only(tool, command, workspace):
    if tool != "PowerShell" or not isinstance(command, str) or not workspace:
        return False
    if not (command.startswith(_PARSE_HEAD) and command.endswith(_PARSE_TAIL)):
        return False
    path = command[len(_PARSE_HEAD):-len(_PARSE_TAIL)]
    if not _PARSE_PATH.fullmatch(path) or ".." in re.split(r"[\\/]", path):
        return False
    base = resolve.same_forms(os.path.join(str(workspace), "_scratch"))
    got = resolve.same_forms(path)              # written must equal resolved: no link or junction on the path
    return bool(base and got and resolve.inside(got[1], base[1]) and got[1] != base[1] and os.path.isfile(got[1])
                and not config_surface_test()(got[1]))      # the resolver may miss the literal, so a live config target (a git hook) is refused here


# P23-252: two read-only PowerShell reads the resolver cannot locate (the formatter's `$_`, a WQL filter's `%`). Each is matched
# whole, and a match lifts ONLY the blanket "cannot be located" ask, as _parse_only does: the builtin secret and config refusals,
# a matching rules.toml deny or escalate, then the default. The matched text is ASCII, and nothing in it expands, chains,
# redirects, leaves this machine or writes. The hash read prints a hash and a path (the Replace text only trims what prints) of
# files in the CALLER'S bound worktree. The process read prints four named columns, and its filter is an allow-list of tokens:
# never CommandLine, since a LIKE on it reads another process's arguments one character at a time (lead2 1337886, orch 1337908).
# A literal holds no quote and only doubled backslashes, so WQL ends each literal where this does.
_HASH_FILE = r"[A-Za-z]:[\\/][A-Za-z0-9_./\\-]*" if os.name == "nt" else r"/[A-Za-z0-9_./\\-]*"
HASH_READ = re.compile(r"Get-FileHash(?: -Algorithm SHA256)? -LiteralPath (?P<files>" + _HASH_FILE + r"(?:, ?" + _HASH_FILE + r")*)"
                       r' \| ForEach-Object \{ \$_\.Hash\.ToLower\(\) \+ " " \+ \$_\.Path\.Replace\("[A-Za-z0-9_.:\\/-]*", ""\) \}',
                       re.I | re.A)
_PROCESS_COLUMN = r"(?:ProcessId|ParentProcessId|Name|CreationDate)"
_WQL_TOKEN = (r" *(?:(?:ProcessId|ParentProcessId|Name|CreationDate|ExecutablePath|AND|OR|NOT|LIKE)\b|[0-9]+\b|[=<>()]"
              r"|'(?:[A-Za-z0-9 _.%:*-]|\\\\)*')")
PROCESS_READ = re.compile(r'Get-CimInstance Win32_Process -Filter "(?:' + _WQL_TOKEN + r')+ *" \| Select-Object '
                          + _PROCESS_COLUMN + r"(?:, ?" + _PROCESS_COLUMN + r")*", re.I | re.A)
# P23-254 (orch 1348473, revw3 1348550): the Desk's restart-quiescence read, for a DESK holder only. It filters on and prints
# CommandLine, which the shape above refuses, so it is equality with this one string and never a pattern.
DESK_QUIET_READ = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' AND (CommandLine LIKE '%-m room%' OR "
                   "CommandLine LIKE '%unittest%' OR CommandLine LIKE '%pytest%')\" | "
                   "Select-Object ProcessId,CreationDate,CommandLine | Format-List")


def _fixed_read(tool, command, held, bound):
    """True for one of the whole reads above, the Desk's own only when `held` (the caller's roles) has DESK. `bound()` -> the
    caller's live-bound worktree roots; a failed lookup is no match. The hash read's files are not judged as paths by the
    resolver once the call is unlocated, so this owns their fence: each an existing file inside a bound root, no `..`, no
    link, not a live config surface."""
    if tool != "PowerShell" or not isinstance(command, str):
        return False
    if PROCESS_READ.fullmatch(command) or (command == DESK_QUIET_READ and "DESK" in held):
        return True
    got = HASH_READ.fullmatch(command)
    if not got:
        return False
    try:
        roots = [resolve.real(root) for root in bound()]
    except (worktrees.WorktreeError, OSError):
        return False
    config_surface = config_surface_test()

    def own(path):
        if ".." in re.split(r"[\\/]", path):
            return False
        forms = resolve.same_forms(path)
        return bool(forms and any(resolve.inside(forms[1], root) for root in roots) and os.path.isfile(forms[1])
                    and not config_surface(forms[1]))
    return all(own(path) for path in re.split(r", ?", got["files"]))


def _reaches_secret_holder(command, res):
    """oc#267: a RECURSIVE command (grep -r, rg, find, -Recurse, dir /s) whose path token or cwd is an ancestor of a room
    secret (the resolver calls it HOLDS_SECRET) reads the secret through the walk. A plain `ls` or `git -C <repo>` of such a
    directory touches no contents, so it is not asked."""
    if not isinstance(command, str) or not RECURSIVE.search(command):
        return False
    return any(root == resolve.HOLDS_SECRET for _, _, root in res["judged"])


DELETE_WALK_LIMIT = 5000      # entries a holder's move reads below a directory before it gives up and the call stays denied


def _delete_paths(res):
    """The resolved-path fences for a structured patch move source (a delete is the broker's, P45-1: no seat deletes by shell or patch)."""
    project = resolve.real(str(config.PROJECT_DIR))
    wts = _wt_root()
    named = [entry for entry in res["judged"] if entry[0] != "(cwd)"]

    def allowed(entry):
        _, resolved, root = entry
        if not (resolved and root in resolve.IN_TREE and resolve.inside(resolved, project)) or resolved in (project, wts):
            return False
        for base in (project, wts):
            if resolve.inside(resolved, base):
                glob = resolve.GLOB_CHARS.search(resolved[len(base) + 1:])
                if glob and "/" not in resolved[len(base) + 1:][:glob.start()]:
                    return False
        glob = resolve.GLOB_CHARS.search(resolved)
        fixed = resolved[:resolved.rfind("/", 0, glob.start())] if glob else resolved       # the real directory a glob starts from
        try:
            kind, main = trash.repo_of(fixed)
            if kind is None or resolve.real(str(main)) != project:
                return False                  # no repo, or a nested repo; a worktree root holds a .git, which reaches_protected refuses
            return not (trash.fenced(fixed, kind, main, lifted=True, delete=True) or trash.reaches_protected(fixed, DELETE_WALK_LIMIT))
        except (trash.TrashError, OSError):
            return False
    return bool(named) and all(allowed(entry) for entry in named)


def _bound_roots(chair):
    """The canonical roots of the worktrees the Desk has live-bound to `chair`. An empty list is a successful lookup of an
    unbound chair. WorktreeError propagates: _protected_write counts a failed lookup as a write that asks."""
    return worktrees.roots_of(chair, str(config.PROJECT_DIR))


def _protected_write(tool, res, bound):
    """oc#291: ANY judged target of a structured write (Edit, Write, MultiEdit, NotebookEdit; shell writes are a separate seam)
    that is a tree under the worktrees root (_wt_root: `_scratch/wt`, or a marked room's sibling, which sits OUTSIDE the project)
    not live-bound to the caller, or main's checkout when the caller holds a live binding (a builder in a worktree has no
    business in main; an unbound engineer working the checkout itself, as another room's do, keeps today's verdict). Ownership comes
    before the `_scratch` drawer allowance and before the inside-the-project test, so another chair's tree or an unbound or
    stale one never inherits either, and the chair's workspace setting exempts nothing. `bound()` -> its worktree roots, []
    for an unbound chair; a lookup that FAILS is not "unbound": it asks, and so does a worktrees root that cannot be proven."""
    if tool not in WRITERS:
        return False
    proj = resolve.real(str(config.PROJECT_DIR))
    wts, drawers = _wt_root(), (resolve.real(f"{proj}/_scratch"), resolve.real(f"{proj}/trash"))
    if wts == worktrees.NO_ROOT:
        return True
    looked = None          # (roots, failed), fetched once and only when a target needs it

    def lookup():
        nonlocal looked
        if looked is None:
            try:
                looked = ([resolve.real(r) for r in bound()], False)
            except (worktrees.WorktreeError, OSError):
                looked = ([], True)
        return looked

    def protected(path):
        if resolve.inside(path, wts):
            return not any(resolve.inside(path, r) for r in lookup()[0])
        if not resolve.inside(path, proj) or any(resolve.inside(path, d) for d in drawers):
            return False
        roots, failed = lookup()
        return failed or bool(roots)
    return any(protected(entry[1]) for entry in res["judged"] if entry[1] and entry[0] != "(cwd)")


class Rules:
    def __init__(self, path=None, roles_of=None, permissions_of=None, bound_of=None):
        """`roles_of(chair)`: the roles a chair holds. `permissions_of(chair)`: the named permissions the owner granted it
        (oc#60). Both the published room config's by default, asked at CALL time, so a grant or revoke from the seat
        registry judges the chair's next call with no restart. `bound_of(chair)`: the worktree roots the Desk bound to it."""
        self.path = str(path or config.RULES)
        self.roles_of = roles_of or (lambda chair: roomconfig.current().roles_of(chair))
        self.permissions_of = permissions_of or (lambda chair: roomconfig.current().permissions_of(chair))
        self.bound_of = bound_of or _bound_roots
        self.boot_reads = None        # set by __main__: chair -> the files its booting occupant may read (oc#49)
        self._lock = threading.Lock()
        self._mtime, self._doc, self.error = None, None, None
        self.warning = None           # a loaded doc's named limit (the checkout root the rows cannot spell); the rules still serve

    def current(self):
        """The parsed rules, re-read when the file's mtime moves. None if it has never parsed."""
        with self._lock:
            try:
                mtime = os.stat(self.path).st_mtime_ns
            except OSError as e:
                self.error = f"rules.toml unreadable: {e}"
                return self._doc
            if mtime != self._mtime:
                self._mtime = mtime
                try:
                    with open(self.path, encoding="utf-8-sig") as fh:
                        self._doc, self.error = parse(fh.read()), None
                        self.warning = self._doc["warning"]
                except (OSError, RulesError) as e:
                    self.error = str(e)        # keep the last good rules; a broken edit opens nothing
            return self._doc

    def hold_s(self):
        doc = self.current()
        return doc["hold_s"] if doc else config.HOLD_DEFAULT_S

    def roles(self, chair):
        """The roles this chair holds, from the frozen room config (room.toml)."""
        return tuple(roles.role_key(r) for r in self.roles_of(chair))

    def _boot_read(self, chair, tool, tool_input, res):
        """oc#49's ONE narrow grant, the same for both vendors (oc room:13100, cxc2 room:13084): while a chair's current
        occupant is booting, it may do an ordinary READ of its canon manifest and the exact READ paths that manifest
        names. A Read, or a plain one-verb shell read (cat, type, Get-Content, gc) with no pipe, redirect or chaining,
        and every path it names is one of those files. No glob, directory, write or index entry. Secrets were already
        refused by builtin(), before this. -> an allow verdict, or None (the ordinary rules decide)."""
        allowed = self._boot_paths(chair)
        if not allowed:
            return None
        if tool == "Read":
            paths = [r for _, r, _ in res["judged"]]
        elif tool in SHELLS:
            command = tool_input.get("command")
            if not isinstance(command, str) or NOT_SIMPLE.search(command):
                return None
            verb = re.sub(r"\.exe$", "", command.split(None, 1)[0] if command.split() else "", flags=re.I).lower()
            if verb not in BOOT_READ_VERBS:
                return None
            paths = [r for t, r, _ in res["judged"] if t != "(cwd)"]
        else:
            return None
        if paths and all(p in allowed for p in paths):
            return _verdict("canon boot read", "allow", "a booting chair reads its own canon manifest's files (oc#49)",
                            "boot grant")
        return None

    def _boot_paths(self, chair):
        """The chair's exact boot paths while its current occupant boots, canonical (resolve.real); empty otherwise. The
        one reader of boot_reads: the word lift and the grant use the same set."""
        paths = self.boot_reads(chair) if chair and self.boot_reads else frozenset()
        return frozenset(resolve.real(p) for p in paths)

    def evaluate(self, tool, tool_input, cwd, workspace=None, chair=None, context=None):
        """`context` is the call's session proof ({session_id, occupant_session, vendor}), injected by Approvals from
        occupancy; only ROUTINE's own-scratch class, the OC screen-capture allow (_screen_capture), the config verdict's
        spill-copy source lift, and its synthetic-cwd skip and hint for a shell left in its own tool-results folder
        (orch#84) read it."""
        verdict, refinable = self._evaluate(tool, tool_input, cwd, workspace, chair, context)
        if not (refinable and verdict["disposition"] == "escalate" and not verdict["to"]):
            return verdict      # a deny, an allow, a builtin (secret/config) verdict, no rules loaded, an unlocated path
        held = self.roles(chair) if chair else ()
        what = routine(tool, tool_input if isinstance(tool_input, dict) else {}, cwd, workspace, held, context, chair)
        if what:
            return _verdict("routine", "allow", ROUTINE_WHY.format(what=what), "ROUTINE")
        what = _desk_repo_git(tool, tool_input, held, cwd, workspace)
        if what:
            return _verdict("desk repo git", "allow", DESK_REPO_WHY.format(what=what), "DESK repo git")
        if verdict["class"] == "destructive":
            what = _desk_worktree_git(tool, tool_input, held)
            if what:
                return _verdict("desk worktree git", "allow", DESK_WT_WHY.format(what=what), "DESK worktree git")
        return verdict

    def _evaluate(self, tool, tool_input, cwd, workspace=None, chair=None, context=None):
        """(verdict, refinable): refinable only for rules.toml's own verdict or its fallthrough, the one place ROUTINE
        may turn an escalate into an allow."""
        tool_input = tool_input if isinstance(tool_input, dict) else {}
        res = judge(tool, tool_input, cwd, workspace)
        hit = builtin(tool, tool_input, cwd, workspace, res, self.roles(chair) if chair else (), chair,
                      self._boot_paths(chair), tuple(self.permissions_of(chair)) if chair else (), context)
        if hit and hit["disposition"] != "allow":
            return hit, False
        if tool in WRITERS and tool_input.get("mutation") in ("delete", "move"):
            perms = tuple(self.permissions_of(chair)) if chair else ()
            if tool_input.get("mutation") == "delete" or not (chair and roles.may_delete(perms) and _delete_paths(res)):
                return _verdict("delete", "deny", "ROOM: patch deletion or move source is denied; use the trash tool. "
                                "A seat holding the Delete permission may move a path inside the room's project, with the "
                                "repository, config and worktree-root fences still enforced; a permanent delete is the owner's "
                                "answer (trash op=request or op=empty).", "builtin"), False
        if hit:
            return hit, False
        grant = self._boot_read(chair, tool, tool_input, res)
        if grant:
            return grant, False                  # oc#49's boot allow: an allow, never ROUTINE's to refine
        doc = self.current()
        if doc is None:
            return _verdict("unjudged", "escalate", f"ROOM: no rules loaded ({self.error}); asking @OC"), False
        if res["verdict"] == "unparsed" and tool not in SHELLS:
            # A path the resolver will not judge (a share, a device, an unknown variable) is never "reading
            # is free": no read rule may allow what nobody located.
            return _verdict("unjudged", "escalate", _named("ROOM: this path cannot be located; asking @OC",
                                                           resolve.worst(res))), False
        if tool == "OpaqueShell":
            return _verdict("unjudged", "escalate", "ROOM: a command nobody can read (an encoded or opaque shell body); asking @OC"), False
        if tool == "PowerShell" and _monitor_read(tool_input.get("command")):
            return _verdict("read-only monitor", "allow", "a known local port/process metadata read", "builtin"), False
        if _screen_capture(tool, tool_input.get("command"), workspace, context, self.roles(chair) if chair else ()):
            return _verdict("screen capture", "allow", SCREEN_WHY, "OC screen capture"), False
        if tool in SHELLS and _reaches_secret_holder(tool_input.get("command"), res):
            return _verdict("unjudged", "escalate", _named("ROOM: this command can read a directory that holds a room secret; asking @OC",
                                                           resolve.worst(res))), False
        if tool in SHELLS and any(entry[2] == resolve.NOT_A_PATH for entry in res["judged"]):
            # A network share or a device in a command can leak the account's hash on connect: it still asks (oc#267).
            return _verdict("unjudged", "escalate", _named("ROOM: a network share or device path in a command; asking @OC",
                                                           resolve.worst(res))), False
        contained = res["verdict"] == "in_tree"
        own = contained and all(entry[2] == resolve.WORKSPACE for entry in res["judged"])
        held = self.roles(chair)
        perms = tuple(self.permissions_of(chair)) if chair else ()
        memo = []                      # the worktree lookup runs at most once per call, only for a rule that carries protected_write

        def protected():
            if not memo:
                memo.append(bool(chair) and _protected_write(tool, res, lambda: self.bound_of(chair)))
            return memo[0]
        command = tool_input.get("command")
        # Unlocated operands (res unparsed) are never "no rule objects": a would-be ALLOW from rules.toml or the default
        # asks @OC instead, and ROUTINE may not refine it. An explicit deny or escalate keeps its own verdict and class,
        # and the ENG-only wrapped stop (matched on its decoded body, not the raw call) keeps its allow (P37-18).
        unlocated = (tool in SHELLS and res["verdict"] == "unparsed" and not _parse_only(tool, command, workspace)    # P45-24
                     and not _fixed_read(tool, command, held, lambda: self.bound_of(chair) if chair else []))         # P23-252, -254
        ask = _verdict("unjudged", "escalate", _named("ROOM: this call cannot be located; asking @OC", resolve.worst(res)),
                       to="@OC") if unlocated else None
        outside = tool in SHELLS and _outside_beyond_chair_work(res, cwd, tool == "Bash")      # once, not per row
        for r in doc["rules"]:
            if _matches(r, tool, tool_input, paths_of(tool_input), contained, held, chair, perms, own, protected, outside):
                why = r["why"]
                if r["class"] == "git push" and r["disposition"] == "deny" and "git_push" in perms:
                    why = PUSH_FORM_WHY
                if unlocated and r["disposition"] == "allow" and _stop_inner(r, tool, command) is None:
                    return ask, False
                return _verdict(r["class"], r["disposition"], why, f"rules.toml #{r['_n']}", r.get("to")), True
        if unlocated:
            return ask, False
        if doc.get("wt_problem") and tool in SHELLS and _worktree_shaped(doc["rules"], tool, command):
            # P49-29: no row judged this call, and a row it would have matched if the worktrees root were provable has the same shape.
            # An unmatched call is otherwise ALLOWED, so a VAL-gated worktree row that stopped matching would become an allow.
            return _verdict("unjudged", "escalate", _named(f"ROOM: {doc['wt_problem']}; asking @OC", None), to="@OC"), False
        return _verdict("default", "allow", "no rule asks about this call (oc#267, owner 10-7)", "default"), False
