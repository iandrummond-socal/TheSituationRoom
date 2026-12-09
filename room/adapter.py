"""The vendor seam (p5 §7.2): one adapter per chair, built once in __main__. The room asks it, never the vendor,
and the room holds the handles: the adapter does vendor mechanics on whichever occupant it is handed (W1).

    a = adapters["x1"]
    echo, handle = a.spawn(SpawnRequest(chair, token, origin, resume=sid, generation=g))   echo is seating's record
    a.deliver(handle, text)   a.nudge(handle, line)   a.interrupt(handle)   a.stop(handle)
    a.state(handle)           ONE string, or None: see STATES
    a.usage(handle)   a.handle_of(row)   a.approvals()   a.observe(sink)   a.capabilities()

A verb an adapter cannot do raises Unsupported, and capabilities() says so first. The contract test holds each
adapter to its own word (p6 §9: anything the second adapter cannot express is a seam defect).

A FRESH chair's first delivery is its ignition (p1 §2.1). `ignition()` writes it for every vendor; the room
(occupancy.py) delivers it, never an adapter.
"""
import dataclasses
import json
import os

from . import config, roomconfig, shim, spawn, steward
from . import roles as role_table
from .transcript import TranscriptTailer, transcript_path

VERBS = ("spawn", "stop", "deliver", "nudge", "interrupt", "observe", "state", "usage", "approvals")
# state(): None       this daemon has no word on the occupant (never started here, or no pane report)
#          unreadable the report is there but could not be read this pass: keep what was last known
#          gone       its pane or app-server has exited
#          and the live ones below, where a pane or app-server is up
LIVE = frozenset({"starting", "idle", "busy", "waiting-approval", "waiting-input"})
STATES = (None, "unreadable", "gone", *sorted(LIVE))
SUPPORTED, BEST_EFFORT, HOOK, UNSUPPORTED, NOT_BUILT = "supported", "best-effort", "hook", "unsupported", "not built"
# A verb at one of these levels is not a call the room can make: calling it raises Unsupported.
REFUSED = frozenset({HOOK, UNSUPPORTED, NOT_BUILT})


class AdapterError(Exception):
    """A named refusal or failure. `status` is the HTTP status the spawn route answers with; `echo` is what
    was done before it failed, when anything was."""

    def __init__(self, detail, echo=None, status=502):
        super().__init__(detail)
        self.detail, self.echo, self.status = detail, echo or None, status


class Unsupported(AdapterError):
    def __init__(self, detail):
        super().__init__(detail, status=501)


@dataclasses.dataclass(frozen=True)
class SpawnRequest:
    chair: str
    token: str
    origin: str                                   # the room's base URL; the MCP endpoint is origin + /mcp
    resume: str = None
    fork: str = None
    generation: int = 1                           # the room's; an adapter only names runtime things with it
    window: str = None                            # the WT window a restored layout puts a pane in (cc2's row 5)
    terminal: bool = False                        # oc#16 b2: the owner's one-spawn diagnostic WT pane; headless otherwise

    @property
    def mode(self):
        return "fork" if self.fork else "resume" if self.resume else "fresh"


POSTURES = config.REPO / "room" / "postures"      # one card per role skill; a role with no card falls back to naming its skill


def ignition(chair, arc, roles, cwd, project):
    """A fresh chair's first delivery (p1 §2.1): only the facts about THIS chair. The rules every chair shares
    are in chair_instructions.md, which each vendor's launch appends, so a policy is written once."""
    held = ", ".join(roles) if roles else "none"
    desk = "You hold DESK: commit and push are yours." if role_table.has_behavior(roles, "commits") else \
           "You do not hold DESK, so commit and push are denied to you."
    project_label = f"{project} (The Rust Room)" if project == "tsar" else project
    skill = role_table.ROLE_TABLE[role_table.role_key(roles[0])]["skill"] if roles else None
    who = f"chair {chair}"
    if project == steward.ROOM_ID and chair == steward.PRIMARY:
        who, skill = f"{roomconfig.STEWARD_LABEL}, the Steward (chair {chair})", "steward"      # the chair id and its OC role stay; the owner's name for it differs
    card = POSTURES / f"{skill}.md" if skill else None
    posture = (f" Read your role's posture card: {card.as_posix()}." if card and card.is_file()      # packaged with room/, so any install has it
               else f" Invoke your role's posture skill: {skill}." if skill else "")
    lead = (" After boot, your first operational action is to ask @OC for your assignment and task list; do no other work before it."
            if role_table.has_behavior(roles, "manages_team") else "")      # P51-2: not left to the skill being installed
    return (f"ROOM IGNITION. You are {who} on arc {arc}, project {project_label}. "
            f"Roles: {held}. {desk} Your working tree is {cwd}. Once your boot ack is accepted, read your mail.{posture}{lead}")


# ---- the Claude pane's witnesses -----------------------------------------------------------------------
# THREE WITNESSES, ONE QUESTION EACH, and no transcript in the gate:
#     up or gone        the shim's own report and its pid
#     past the dialog   status.json carries this session's id and was written after the shim started;
#                       the statusline does not draw behind the dialog
#     idle              `claude agents --json` status for this session id, from the roster pass
# A transcript parse cannot tell a session that has not taken its first turn, a resumed tail or a tool call a
# killed pane never finished from a running turn; the vendor can. A transcript is evidence for a walk receipt,
# never a wake condition.
def pid_alive(pid, created=None):
    """The pane's shim is running: the room's one liveness check, `shim.alive`. With `created` (the report's shim_created) only
    that very process counts, so a reused pid never reads a dead pane as up; a report with none keeps the bare-pid check."""
    return shim.alive(pid, created)


def session_of(report):
    """The session id on the shim's argv (`--session-id` for a spawn, `--resume` for a resume), or None."""
    argv = report.get("argv") or []
    return next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--session-id", "--resume")), None)


def drawn(chair_dir, session_id, since=None):
    """True when THIS pane's statusline has written the chair's status.json: this session's id, written at or
    after `since` (the shim's start). The directory is reused across occupants, and a resume keeps the session
    id, so neither the id nor the file's existence alone says the current pane is past its dialog."""
    path = os.path.join(str(chair_dir), "status.json")
    try:
        with open(path, encoding="utf-8") as fh:
            status = json.load(fh)
        written = os.path.getmtime(path)
    except (OSError, ValueError):
        return False
    if since is None or written < since:
        return False                          # no start time to compare against: never guess past the dialog
    return bool(session_id) and isinstance(status, dict) and status.get("session_id") == session_id


def readiness(report, chair_dir, vendor_status):
    """Is a live pane ready for a turn? True (idle), False (busy), or None (starting: not past its dialog).

    ⚠ "The statusline does not draw behind the dialog" is sampled on one chair, Claude Code 2.1.278; a
    version that draws it there would make the room type into the dialog."""
    if not drawn(chair_dir, session_of(report), since=report.get("started_at")):
        return None
    return vendor_status == "idle"


def pane_witness(chair_dir, vendor=None):
    """The room's word on one pane: {"up": bool, "idle": bool | None}, or None when no pane ever reported.
    `vendor(session_id)` is the vendor's status for that session, or None when it does not list it.
    `up` is None when the report is there but could not be read: say nothing new this pass."""
    try:
        with open(os.path.join(str(chair_dir), "shim.json"), encoding="utf-8") as fh:
            report = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"up": None, "idle": None}
    if report.get("exit_code") is not None or not pid_alive(report.get("shim_pid"), report.get("shim_created")):
        return {"up": False, "idle": None}
    status = vendor(session_of(report)) if vendor else None
    return {"up": True, "idle": readiness(report, chair_dir, status)}


def pane_drawn(chair_dir):
    """`drawn` for the pane whose shim.json is in `chair_dir`: True, False, or None when there is no readable report. Read-only
    evidence for the wake_held row, so a pane `state` calls starting can be told from one whose files cannot be read."""
    try:
        with open(os.path.join(str(chair_dir), "shim.json"), encoding="utf-8") as fh:
            report = json.load(fh)
    except (OSError, ValueError):
        return None
    return drawn(chair_dir, session_of(report), since=report.get("started_at"))


def shim_witness(chair, root=None, vendor=None):
    """pane_witness for a chair's directory under `root` (the live chairs root by default)."""
    return pane_witness(os.path.join(str(root or config.CHAIRS_ROOT), chair), vendor)


class ClaudeAdapter:
    """Lane T: a Claude pane under the room's shim. The room types into it; its approvals are its PreToolUse
    hook; its mid-turn line is the answer to its own PostToolUse, so the room never pushes one. A handle is the
    pane's runtime from spawn (cc2's lane T): {key, generation, dir, shim, child}. A handle from before
    generations has `generation: None` and no recorded process identity."""
    vendor, lane, seat, host = "claude", "T", "CC", "pane"
    wake_busy = "type"                        # G50: a busy, quiet chair is typed into, as before
    SPAWN_MODES = ("fresh", "resume")
    # The most UTF-8 bytes of ONE typed turn (Occupancy.ignite refuses more before typing). Measured on a disposable pane
    # (orch#220 S0 run 3, 10-28): a raw typed burst loses every full 1024-char chunk, so 700 and 900 chars arrived whole and
    # 1200 to 2800 lost their first 1024 or 2048. 901 to 1023 was not probed; 900 sits under it. A bound observed, not proven.
    TYPED_MAX = 900
    TAILER = TranscriptTailer()                     # the tile's reader: Claude's own JSONL, compacted as ever
    # The owner's Stop (oc room:5088): the keys that interrupt a Claude turn in the pane, as MEASURED on a disposable chair
    # (oc room:5100: the proof before the button). Esc is what a person presses.
    INTERRUPT_KEYS = "\x1b"

    @staticmethod
    def transcript_of(row, store, log=None):
        """Where a Claude session's transcript is, for any roster row of this vendor, room chair or not."""
        return transcript_path(row.get("cwd") or "", row.get("session_id") or "")

    def __init__(self, chair, launch=None, inject=None, stop=None, root=None, vendor_status=None, workspace_of=None,
                 keys=None, autocompact_of=None, remote_control_of=None, mods_of=None, model_of=None, desk_of=None, retire=None,
                 permissions_of=None, label_of=None, mail_of=None, chrome_of=None, agent_of=None, lean_of=None):
        self.chair = chair
        # chair -> the room's launch policy (RoomConfig.lean_of): None when the room has no launch_policy.toml, else its bool.
        # Put in the spec only when there is a policy, so no file means the pre-policy launch.
        self.lean_of = lean_of or (lambda chair: None)
        # chair -> True when it launches with the Agent tool (RoomConfig.agent_of: an ENG chair); put in the spec only then.
        self.agent_of = agent_of or (lambda chair: False)
        # chair -> False when it launches without Claude in Chrome (RoomConfig.chrome_of: an owner seat without the Browser grant); put in the spec only then.
        self.chrome_of = chrome_of or (lambda chair: True)
        # chair -> the seat label it will carry (roomconfig.id_label), or None: the session's name, which the owner's Remote
        # Control list shows (oc room:144958). None names it by its key, as before.
        self.label_of = label_of or (lambda chair: None)
        # chair -> the model it runs (RoomConfig.model_of), put in the spec. None sends none, and spawn refuses the
        # launch by name: a chair never inherits a model from a settings file.
        self.model_of = model_of or (lambda chair: None)
        # chair -> the tree room.toml gives it, or None for spawn's own default (the chair's work\).
        self.workspace_of = workspace_of or (lambda chair: None)
        # chair -> its --autocompact window (RoomConfig.autocompact_of), or None for the vendor's default. The room
        # decides it here and hands it to spawn in the spec, so spawn reads no config (occ S1).
        self.autocompact_of = autocompact_of or (lambda chair: None)
        # chair -> True when room.toml gives it Claude's Remote Control (oc#18); else no bridge.
        self.remote_control_of = remote_control_of or (lambda chair: False)
        self.mods_of = mods_of or (lambda chair: False)      # the mods pilot: this seat launches with the room-receipts mod
        self.mail_of = mail_of or (lambda chair: "hook")     # chair -> "hook" or "native": how its mail arrives at THIS launch
        # chair -> True when its roles supply commits: its launch gets the skill directories (config.DESK_DIRS).
        self.desk_of = desk_of or (lambda chair: False)
        self.permissions_of = permissions_of or (lambda chair: ())
        self.launch = launch or spawn.spawn_chair
        self.inject = inject or (lambda handle, text: shim.inject(handle, text, chairs=self.root))
        self._keys = keys or (lambda handle, raw: shim.keys(handle, raw, chairs=self.root))
        self._stopper = stop or shim.stop
        self._retirer = retire or (lambda handle: shim.retire(handle, chairs=self.root))
        self.root = root                             # None: the live chairs root (config.CHAIRS_ROOT)
        self.vendor_status = vendor_status or (lambda session_id: None)

    def capabilities(self):
        return {"spawn": SUPPORTED, "stop": SUPPORTED, "deliver": SUPPORTED, "nudge": HOOK, "interrupt": SUPPORTED,
                "observe": SUPPORTED, "state": SUPPORTED, "usage": SUPPORTED, "approvals": SUPPORTED}

    def handle_of(self, row):
        """The handle a seating row names (spawn.handle_of): its runtime, or, for a row from before generations,
        the chair's one directory and pipe."""
        return spawn.handle_of(dict(row or {}, chair=self.chair), chairs=self.root)

    def spawn(self, req):
        spec = self._spec(req)
        try:
            echo = self.launch(spec)
        except spawn.SpawnError as e:
            # Refused before launch is 400; a launch that failed says what it did, 502.
            raise AdapterError(e.detail, e.echo, 502 if e.echo else 400) from e
        return echo, self.handle_of(echo)

    def _spec(self, req):
        """The launch spec for this chair, from the room's live config: the pane's, and the stream chair's (room/stream.py)."""
        if req.mode not in self.SPAWN_MODES:
            raise Unsupported(f"{self.chair}: a Claude chair's {req.mode} is not built")
        spec = {"chair": req.chair,
                "room_mcp": {"url": f"{req.origin}/mcp"},
                "hook_env": {"ROOM_URL": req.origin, "ROOM_ID": config.PROJECT, "ROOM_CHAIR": req.chair, "ROOM_CHAIR_TOKEN": req.token}}
        if req.resume:
            spec["resume"] = req.resume
        if req.generation:
            spec["generation"] = req.generation      # lane T names this occupant's runtime by it
        if req.window:
            spec["window"] = req.window              # a restored layout's WT window (room/layout.py)
        if req.terminal:
            spec["terminal"] = True                  # this spawn only: a WT pane instead of headless (oc#16 b2)
        ws = self.workspace_of(req.chair)
        if ws:
            spec["workspace"] = ws
        ac = self.autocompact_of(req.chair)
        if ac:
            spec["autocompact"] = ac
        if self.remote_control_of(req.chair):
            spec["remote_control"] = True
        if self.mods_of(req.chair):
            spec["mods"] = True
        if not self.chrome_of(req.chair):
            spec["chrome"] = False
        lean = self.lean_of(req.chair)
        if lean is not None:
            spec["lean"] = lean
        if self.agent_of(req.chair):
            spec["agent"] = True
        mail = self.mail_of(req.chair)          # ONE read: spawn writes this launch's env, hooks and echo from it
        if mail != "hook":
            spec["mail"] = mail
        label = self.label_of(req.chair)
        if label:
            spec["remote_name"] = spawn.key(label, req.generation)       # ENG_cc1.g30: display only, never an address
        if self.desk_of(req.chair):
            spec["desk"] = True
        perms = set(self.permissions_of(req.chair))
        for permission in config.LAUNCH_PERMISSIONS:
            if permission in perms:
                spec[permission] = True
        model = self.model_of(req.chair)
        if model:
            spec["model"] = model
        return spec

    def deliver(self, handle, text):
        """Type a turn into the pane."""
        try:
            return self.inject(handle, text)
        except shim.ShimError as e:
            raise AdapterError(str(e)) from e

    def submit(self, handle):
        """One bare Enter into the pane, no text: the retry for a typed turn that sat unsubmitted (oc#270). -> the shim's echo."""
        try:
            return self._keys(handle, "\r")
        except shim.ShimError as e:
            raise AdapterError(str(e)) from e

    def nudge(self, handle, line):
        raise Unsupported(f"{self.chair}: a Claude chair's mid-turn line is the room's answer to its own PostToolUse "
                          "(/api/chair/posttool); the room cannot push one")

    def interrupt(self, handle):
        """Interrupt the pane's current turn: INTERRUPT_KEYS through the shim, no Enter. -> the shim's echo."""
        try:
            return self._keys(handle, self.INTERRUPT_KEYS)
        except shim.ShimError as e:
            raise AdapterError(str(e)) from e

    def stop(self, handle, others=()):
        """Stop ONE occupant's pane and prove it; `others` are the chair's other live handles, checked to still answer
        afterwards. Takes up to ~15 s (lane T's grace and verification)."""
        if handle.get("generation") is None:
            raise Unsupported(f"{self.chair}: spawned before generations, so the room cannot prove which pane it would "
                              "stop; stop it by hand")
        try:
            return self._stopper(handle, others)
        except shim.ShimError as e:
            raise AdapterError(str(e)) from e

    def exited(self, handle):
        """oc#218: True only when the pane's recorded shim AND vendor process are both gone, each by its (pid, created), so a
        reused pid never reads as the old one alive or dead. A handle that recorded no identity proves nothing: False."""
        shim_id, child = handle.get("shim") or {}, handle.get("child") or {}
        if not all(p.get("pid") and p.get("created") for p in (shim_id, child)):
            return False
        return not shim.alive(shim_id["pid"], shim_id["created"]) and not shim.alive(child["pid"], child["created"])

    def retire(self, handle):
        """Keep ONE occupant's pane as read-only scrollback (oc g59 room:41001): its turn interrupted, every process it
        started ended, input refused (shim.PseudoConsole.retire). -> the shim's echo. Raises, and the caller stops the pane
        instead, when this chair has Remote Control (phone input reaches the process around the shim, cxc2 room:40972), when
        the pane predates generations or its shim predates the verb, or when anything but the vendor is left in its job."""
        if self.remote_control_of(self.chair):
            raise Unsupported(f"{self.chair}: Remote Control reaches the pane around the shim, so it cannot be read-only")
        if handle.get("generation") is None:
            raise Unsupported(f"{self.chair}: spawned before generations, so the room cannot prove which pane it would keep")
        try:
            echo = self._retirer(handle)
        except shim.ShimError as e:
            raise AdapterError(str(e)) from e
        child = (handle.get("child") or {}).get("pid")
        if echo.get("left") != [child]:
            raise AdapterError(f"{handle.get('key')}: retire left {echo.get('left')} in the job, not the vendor alone "
                               f"({child})", echo)
        return echo

    def observe(self, sink):
        """The pane pushes nothing: its record is its transcript, which the tile reads. -> the source."""
        return "transcript"

    def state(self, handle):
        """The pane's three witnesses, said once as one string."""
        seen = pane_witness(handle["dir"], self.vendor_status)
        if seen is None:
            return None
        if seen["up"] is None:
            return "unreadable"
        if not seen["up"]:
            return "gone"
        return "starting" if seen["idle"] is None else "idle" if seen["idle"] else "busy"

    def usage(self, handle):
        """The statusline's context window, from the pane's status.json, or None."""
        try:
            with open(os.path.join(handle["dir"], "status.json"), encoding="utf-8") as fh:
                window = (json.load(fh) or {}).get("context_window")
        except (OSError, ValueError, AttributeError):
            return None
        return {"context_window": window} if window else None

    def approvals(self):
        return "hook"


def build(claude_chairs, fleet, **claude):
    """chair -> its one adapter: a ClaudeAdapter per Claude chair (or what `make(chair, **kw)` builds in its place: the
    stream adapter for a seat that has the flag), and the fleet's own per Codex chair."""
    make = claude.pop("make", None) or ClaudeAdapter
    adapters = {chair: make(chair, **claude) for chair in claude_chairs}
    adapters.update({chair: fleet.adapter(chair) for chair in fleet.names})
    return adapters
