"""An OpenCode Go seat: `opencode acp`, driven over the Agent Client Protocol (room/acp.py).

The fourth adapter beside the Claude pane, the Claude stream and Codex's app-server.
The room hands it verbs through the vendor seam (room/adapter.py) and it never lets the
vendor's shape leak out:

    a = OpenCodeAdapter(chair, ...)
    echo, handle = a.spawn(SpawnRequest(...))     # starts opencode acp, opens a session, picks the model
    a.deliver(handle, text)                       # one prompt turn, queued
    a.state(handle)  a.usage(handle)  a.interrupt(handle)  a.stop(handle)

Permissions (the agent asking the client before it runs a tool) go to the room's own
ladder, never to a policy invented here: `judge` is runtime's, the same call Codex's
app-server and a Claude chair's PreToolUse hook reach. The agent asks about each tool;
the room answers allow, deny, or an ask it holds until someone rules. So a seat obeys
rules.toml, the secret fences and the usage brake exactly as the other vendors do.

The agent is told to ask (OPENCODE_CONFIG_CONTENT sets every tool to "ask"), and
`room_tool` names the call the way rules.toml knows it (Bash, Read, Write, Edit, Grep,
Glob, LS, WebFetch), so one rule set judges all four vendors.
"""
import collections
import json
import os
import pathlib
import subprocess
import sys
import threading

from . import acp, adapter, config, spawn
from .adapter import AdapterError, SUPPORTED, Unsupported

# Every permission category the agent has, told to ask: a call the room never sees is a call the room cannot judge.
ASK_KEYS = ("bash", "edit", "patch", "read", "glob", "grep", "list", "webfetch", "websearch", "task", "skill", "todowrite")
STOP_GRACE_S = 5.0
ASK_WAIT_S = 300.0        # how long the agent waits for the room's answer before the request is cancelled (the room's own hold ends by 240s)


class SeatError(Exception):
    pass


def canon_server(python):
    """The canon MCP entry for an ACP seat. The product's own forwarder when first run published it — vendor-independent,
    which is what an OpenCode-only machine needs (it has no Claude config to copy `tsar` from) — else the user-level entry
    a Claude install wrote, and then the seat refuses by name if that is missing too."""
    from . import install, spawn
    try:
        recorded = install.read_python()
        forwarder = install.default_root() / install.STDIO_LAUNCHER
        if forwarder.is_file():
            return {"name": "tsar", "command": recorded, "args": [str(forwarder)]}
    except install.InstallError:
        pass                                    # no install root yet: fall through to the person's own entry
    entry = spawn.find_wallaby()
    out = {"name": "tsar", "command": entry["command"], "args": [str(a) for a in entry.get("args") or []]}
    if entry.get("env"):
        out["env"] = [{"name": k, "value": str(v)} for k, v in sorted(entry["env"].items())]
    return out


def mcp_servers(spec):
    """The room's MCP server as ACP stdio entries: the same chair_mcp.py shim, handed the launch's ROOM_* values, and the
    canon server every chair reads its rules from."""
    python = spec.get("python") or sys.executable
    env = spec.get("hook_env") or {}
    return [{"name": "room", "command": python, "args": [str(config.REPO / "room" / "chair_mcp.py")],
             "env": [{"name": k, "value": v} for k, v in sorted(env.items())]},
            canon_server(python)]


def permission_config():
    """The agent's config, as OPENCODE_CONFIG_CONTENT: every tool asks the client first. Inline, so no file lands in the
    person's project or in the user's global config."""
    return json.dumps({"permission": {key: "ask" for key in ASK_KEYS}})


def seat_env(base=None):
    """The seat's whole environment: the daemon's, with every ROOM_* stripped (a vendor never inherits the room's
    identity) and the ask-everything config added."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if not k.startswith("ROOM_")}
    env["OPENCODE_CONFIG_CONTENT"] = permission_config()
    return env


def _path_of(tool_call):
    """The one path an ACP tool call names: its raw input's path/filePath, else its first location."""
    raw = tool_call.get("rawInput") or {}
    for key in ("path", "filePath", "file_path"):
        if isinstance(raw.get(key), str) and raw[key]:
            return raw[key]
    locations = tool_call.get("locations") or []
    first = locations[0] if locations and isinstance(locations[0], dict) else {}
    return first.get("path") if isinstance(first.get("path"), str) else None


def room_tool(tool_call):
    """An ACP tool call as the room names it: (tool_name, tool_input), the shapes rules.toml, resolve.py and the secret
    fences already read. The mapping is by the call's own kind and name, never guessed from its title.

        read  / read      -> Read      {file_path}
        edit  / write     -> Write     {file_path, content}
        edit  / edit      -> Edit      {file_path, old_string, new_string}
        edit  / patch     -> Edit      {file_path, new_string}
        bash  / shell|bash-> Bash      {command}
        search/search     -> Grep      {pattern, path} (the search kind also covers glob/LS)
        fetch / webfetch  -> WebFetch  {url, prompt}
        other             -> the call's own name, its raw input as given
    """
    raw = tool_call.get("rawInput") if isinstance(tool_call.get("rawInput"), dict) else {}
    name = (tool_call.get("name") or "").lower()
    kind = (tool_call.get("kind") or "").lower()
    path = _path_of(tool_call)
    if kind == "execute" or name in ("shell", "bash"):
        return "Bash", {"command": raw.get("command") or tool_call.get("title") or "", "cwd": raw.get("cwd")}
    if name == "write" or (kind == "edit" and name not in ("edit", "patch")):
        return "Write", {"file_path": path, "content": raw.get("content") or ""}
    if name == "patch" or (raw.get("patch") and path):
        return "Edit", {"file_path": path, "old_string": "", "new_string": raw.get("patch") or raw.get("content") or ""}
    if kind == "edit" or name in ("edit", "multiedit"):
        return "Edit", {"file_path": path, "old_string": raw.get("oldString") or raw.get("old_string") or "",
                        "new_string": raw.get("newString") or raw.get("new_string") or raw.get("content") or ""}
    if name == "grep" or kind == "search":
        return "Grep", {"pattern": raw.get("pattern") or "", "path": raw.get("path") or path}
    if name == "glob":
        return "Glob", {"pattern": raw.get("pattern") or "", "path": raw.get("path") or path}
    if name == "list":
        return "LS", {"path": raw.get("path") or path}
    if name in ("webfetch", "websearch") or kind == "fetch":
        return "WebFetch", {"url": raw.get("url") or "", "prompt": raw.get("query") or raw.get("prompt") or ""}
    if kind == "read" or name == "read":
        return "Read", {"file_path": path}
    return tool_call.get("name") or "Other", dict(raw)


def _option(options, kind):
    """The option id of the given kind (allow_once, reject_once), else None."""
    for option in options or []:
        if option.get("kind") == kind:
            return option.get("optionId")
    return None


def _refuse_all(chair, tool, tool_input, cwd, item_id, generation=None, session=None):
    """The judge a seat with none is wired with: no allow is ever the default."""
    return {"decision": "deny", "reason": "this seat has no room judge wired, so nothing is allowed", "rung": None}


class OpenCodeSeat(dict):
    """One seat's ACP process. It IS a dict {key, generation, dir}, the shape every seat reader knows."""
    __hash__, __eq__, __ne__ = object.__hash__, object.__eq__, object.__ne__
    readonly_screen = True                       # there is no pty behind the Screen

    def __init__(self, chair, generation, prepared, emit, popen=subprocess.Popen, judge=None):
        super().__init__(key=spawn.key(chair, generation), generation=generation, dir=str(prepared["cdir"]))
        self.chair, self.generation, self.prepared, self.emit = chair, generation, prepared, emit
        self.proc = acp.AcpProc(prepared["argv"], prepared["cwd"], env=prepared["env"], popen=popen)
        self.judge = judge or _refuse_all
        self.session_id = None
        self.model = prepared.get("model")
        self.state = "starting"
        self.lock = threading.Lock()
        self.queue = collections.deque()         # prompts sent and not yet started, oldest first
        self.worker = None
        self.sent = 0
        self.last_usage = None
        self.last_text = []
        self.tool_calls = []                     # the calls the agent announced, newest last (bounded)
        self.failure = None

    # ---- lifecycle ---------------------------------------------------------------------------------------------
    def start(self):
        self.proc.on_update, self.proc.on_request, self.proc.on_close = self._update, self._request, self._exited
        self.proc.start()
        self.proc.initialize()
        self.session_id, _options = self.proc.new_session(self.prepared["cwd"], self.prepared["mcp_servers"])
        if self.model:
            self.proc.set_model(self.session_id, self.model)
        with self.lock:
            self.state = "idle"          # initialized, seated and modelled: the handshake is the proof it can answer
        return self

    @property
    def dead(self):
        return self.proc.dead

    def _live(self):
        if self.dead or self.state == "gone":
            raise SeatError(f"{self['key']}: no live ACP process in this daemon ({self.failure or self.proc.stderr_tail()[-300:]})")
        return self

    def send(self, text):
        """Queue one turn and start the worker if it is idle. -> {key, msg}."""
        self._live()
        with self.lock:
            self.sent += 1
            mid = self.sent
            self.queue.append((mid, text))
            self.state = "busy"
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._work, name=f"acp-{self.chair}", daemon=True)
                self.worker.start()
        return {"key": self["key"], "msg": mid}

    def _work(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.state = "idle" if not self.dead else "gone"
                    return
                mid, text = self.queue.popleft()
                self.last_text = []
            try:
                stop, usage = self.proc.prompt(self.session_id, text)
            except acp.AcpError as exc:
                self.failure = str(exc)
                self.emit("acp_prompt_failed", f"{self.chair}: {exc}", generation=self.generation, msg=mid)
                with self.lock:
                    self.state = "gone" if self.dead else "idle"
                continue
            with self.lock:
                self.last_usage = usage
            self.emit("acp_turn", f"{self.chair}: turn {mid} ended ({stop})", generation=self.generation, msg=mid,
                      stop=stop)

    def interrupt(self):
        if self.session_id:
            self.proc.cancel(self.session_id)
        return {"cancelled": self.session_id}

    def stop(self):
        with self.lock:
            self.queue.clear()
            self.state = "gone"
        rc = self.proc.close(STOP_GRACE_S)
        return {"stopped": self.prepared.get("session_id"), "pid": self.proc.proc.pid if self.proc.proc else None, "rc": rc}

    # ---- what the agent asks and tells -------------------------------------------------------------------------
    def _update(self, params):
        update = params.get("update") or {}
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text = ((update.get("content") or {}).get("text")) or ""
            if text:
                self.last_text.append(text)
        elif kind == "tool_call":
            self.tool_calls.append({"name": update.get("name"), "kind": update.get("kind"),
                                    "title": update.get("title"), "id": update.get("toolCallId")})
            del self.tool_calls[:-50]

    def _request(self, method, params):
        """Answer the agent's own request. A permission question is the room's to decide, and it can take minutes
        (an escalation is held until someone rules), so it is decided on its own thread: the reader keeps
        reading, and the agent waits for the one answer that belongs to its request."""
        if method != "session/request_permission":
            return None
        request_id = self.proc.current_request_id
        params = dict(params, _requestId=request_id)
        threading.Thread(target=self._decide, args=(params,), name=f"acp-ask-{self.chair}", daemon=True).start()
        return acp.PENDING                    # answered later by _decide, never by this return

    def _decide(self, params):
        """One permission question: the room judges it, and the agent gets allow-once or reject. A refusal, an
        unreachable judge or an unreadable answer is a REJECT: this path never fails open."""
        request_id = params.get("_requestId")
        tool = params.get("toolCall") or {}
        options = params.get("options") or []
        name, tool_input = room_tool(tool)
        close = _option(options, "allow_once")
        reject = _option(options, "reject_once") or _option(options, "reject_always")
        try:
            verdict = self.judge(self.chair, name, tool_input, self.prepared["cwd"], tool.get("toolCallId"),
                                 generation=self.generation, session=self.session_id)
            decision = verdict.get("decision")
            reason = verdict.get("reason") or ""
            rung = verdict.get("rung")
        except Exception as exc:               # noqa: BLE001 - a judge that cannot answer must never allow
            decision, reason, rung = "deny", f"the room could not judge this call: {type(exc).__name__}: {exc}", None
        allowed = decision == "allow"
        self.emit("acp_permission", f"{self.chair}: {name} {decision} at {rung or '-'}. {reason}"[:900],
                  generation=self.generation, tool=name, decision=decision, rung=rung)
        # ACP's RequestPermissionResponse is {outcome: {outcome: "selected", optionId}} or {outcome: {outcome: "cancelled"}}.
        if allowed and close:
            answer = {"outcome": {"outcome": "selected", "optionId": close}}
        elif reject:
            answer = {"outcome": {"outcome": "selected", "optionId": reject}}
        else:
            answer = {"outcome": {"outcome": "cancelled"}}
        self.proc.answer(request_id, answer)


    def _exited(self, rc):
        with self.lock:
            was, self.state = self.state, "gone"
            unstarted = [mid for mid, _ in self.queue]
        if was != "gone":
            self.failure = f"opencode exited (rc {rc})"
            self.emit("acp_exited", f"{self.chair}: {self.failure}: {self.proc.stderr_tail()[-300:]}", generation=self.generation,
                      rc=rc, unstarted=unstarted)


class OpenCodeAdapter(adapter.ClaudeAdapter):
    """The vendor seam over an OpenCodeSeat. It inherits the spec builder (chair, room MCP, workspace, model,
    generation) and replaces everything that touches a pane."""
    vendor, lane, seat, host = "opencode", "S", "OC", "acp"
    wake_busy = "type"                            # a busy, quiet chair is still woken by a delivered turn
    SPAWN_MODES = ("fresh", "resume")
    TYPED_MAX = None                             # a prompt is not typed into a pane

    def __init__(self, chair, emit=None, popen=subprocess.Popen, acp_argv=("opencode", "acp"), judge=None, **kw):
        super().__init__(chair, **kw)
        self._emit = emit or (lambda *a, **k: None)
        self._popen = popen
        self._acp_argv = list(acp_argv)
        self._judge = judge or _refuse_all
        self._handle = None

    def capabilities(self):
        return {"spawn": SUPPORTED, "stop": SUPPORTED, "deliver": SUPPORTED, "nudge": SUPPORTED, "interrupt": SUPPORTED,
                "observe": SUPPORTED, "state": SUPPORTED, "usage": SUPPORTED, "approvals": SUPPORTED}

    def _emitter(self, chair):
        """The room's event sink, bound to this chair: stream_event(chair, event, text, **meta), as the seat calls it."""
        return lambda event, text, **meta: self._emit(chair, event, text, **meta)

    def handle_of(self, row):
        return None                              # a process does not outlive the daemon that owns its pipes

    def spawn(self, req):
        spec = self._spec(req)
        home = pathlib.Path(self.root or config.CHAIRS_ROOT) / req.chair
        cdir = home / f"g{req.generation}" if req.generation else home
        workspace = pathlib.Path(spec.get("workspace") or home / "work")
        workspace.mkdir(parents=True, exist_ok=True)
        cdir.mkdir(parents=True, exist_ok=True)
        spec["python"] = sys.executable
        prepared = {"argv": list(self._acp_argv), "cwd": str(workspace), "env": seat_env(), "cdir": cdir,
                    "mcp_servers": mcp_servers(spec), "model": spec.get("model"), "session_id": None,
                    "echo": {"chair": req.chair, "action": req.mode, "model": spec.get("model"), "host": "acp",
                             "argv": list(self._acp_argv), "workspace": str(workspace), "pid": None,
                             "generation": req.generation, "files": {}}}
        seat = OpenCodeSeat(req.chair, req.generation, prepared, self._emitter(req.chair), popen=self._popen, judge=self._judge)
        try:
            seat.start()
        except (acp.AcpError, OSError, SeatError) as exc:
            if not seat.dead:
                seat.stop()
            raise AdapterError(f"{spawn.key(req.chair, req.generation)}: {exc}", prepared["echo"]) from exc
        prepared["session_id"] = seat.session_id
        self._handle = seat
        return dict(prepared["echo"], session_id=seat.session_id, pid=seat.proc.proc.pid), seat

    def _live(self, handle):
        if handle is None or handle.dead:
            raise AdapterError(f"{self.chair} has no live ACP process in this daemon")
        return handle

    def deliver(self, handle, text):
        try:
            return self._live(handle).send(text)
        except SeatError as exc:
            raise AdapterError(str(exc)) from exc

    def nudge(self, handle, line):
        """A mid-turn line is another turn in this vendor's protocol: it waits for the running one."""
        return self.deliver(handle, line)

    def interrupt(self, handle):
        return self._live(handle).interrupt()

    def stop(self, handle, others=()):
        h = self._live(handle)
        out = h.stop()
        if not h.dead:
            raise AdapterError(f"{self.chair}: the opencode process (pid {h.proc.proc.pid}) did not exit")
        return out

    def exited(self, handle):
        return handle is not None and handle.dead

    def retire(self, handle):
        raise Unsupported(f"{self.chair}: an ACP seat has no pane to keep as scrollback")

    def state(self, handle):
        if handle is None:
            return None
        if handle.dead:
            return "gone"
        return handle.state

    def usage(self, handle):
        usage = handle.last_usage if handle is not None else None
        if not usage:
            return None
        return {"context_window": usage.get("totalTokens"), "used": usage.get("totalTokens"),
                "input": usage.get("inputTokens"), "output": usage.get("outputTokens"),
                "cached": usage.get("cachedReadTokens")}

    def approvals(self):
        return "acp"
