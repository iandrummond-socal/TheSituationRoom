"""The Agent Client Protocol client (ACP): one `opencode acp` process the room talks to.

ACP is JSON-RPC 2.0 over stdio, one JSON object per line. The room is the
client, the OpenCode process is the agent:

    p = AcpProc(["opencode", "acp"], cwd=workspace)
    p.start()
    p.initialize()
    sid = p.new_session(workspace, mcp_servers)
    p.set_model(sid, "opencode-go/subq-savant-1.4-free")
    stop, usage = p.prompt(sid, "read the canon", on_update=print)
    p.cancel(sid)        p.close()

Probed against the real server: initialize answers protocolVersion 1 and the
auth methods; session/new answers a sessionId and configOptions whose `model`
select holds every model the person has; session/set_config_option with
configId "model" selects one; session/prompt streams `session/update`
notifications and ends with a result carrying stopReason and usage.

No room module is imported here: the protocol is the same for any agent, and
this file stays testable on its own (room/tests/test_acp.py runs it against a
fake agent).
"""
import json
import os
import subprocess
import sys
import threading
import time

CREATION = getattr(subprocess, "CREATE_NO_WINDOW", 0)      # no console window on Windows; 0 elsewhere
START_TIMEOUT_S = 20.0
REQUEST_TIMEOUT_S = 30.0
PROMPT_TIMEOUT_S = None                                    # a prompt runs as long as its turn does
STDERR_TAIL = 4000


class AcpError(Exception):
    """The agent refused a request, or the process is unusable. `code` is the JSON-RPC error code when there is one."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class _Pending:
    """A request an `on_request` handler answers later, from another thread (an approval the room holds open)."""

    def __repr__(self):
        return "PENDING"


PENDING = _Pending()


class AcpProc:
    """One agent process and the requests in flight on it. Thread-safe: one reader thread answers, callers wait."""

    def __init__(self, argv, cwd, env=None, popen=subprocess.Popen, clock=time.monotonic):
        self.argv, self.cwd, self.env = list(argv), str(cwd), env
        self._popen, self._clock = popen, clock
        self.proc = None
        self._lock = threading.Lock()
        self._pending = {}                 # id -> {"event", "result", "error"}
        self._next_id = 0
        self._reader = None
        self._closed = False
        self._stderr = []                  # the tail of what the agent wrote to stderr, for a failure message
        self._stderr_lock = threading.Lock()
        self.on_request = None            # agent -> client requests (permission, fs, terminal): callable(method, params) -> result
        self.current_request_id = None    # the id of the agent request being handled right now (set around the handler call)
        self.on_update = None             # session/update notifications: callable(params)
        self.on_close = None              # the process ended: callable(returncode)

    # ---- lifecycle -----------------------------------------------------------------------------------------------
    def start(self, timeout=START_TIMEOUT_S):
        err = subprocess.PIPE
        self.proc = self._popen(self.argv, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=err, text=True, bufsize=1, creationflags=CREATION)
        self._reader = threading.Thread(target=self._read, name="acp-reader", daemon=True)
        self._reader.start()
        threading.Thread(target=self._read_stderr, name="acp-stderr", daemon=True).start()
        return self

    def _read_stderr(self):
        try:
            for line in self.proc.stderr:
                with self._stderr_lock:
                    self._stderr.append(line.rstrip())
                    del self._stderr[:-40]
        except (OSError, ValueError):
            pass

    def stderr_tail(self):
        with self._stderr_lock:
            return "\n".join(self._stderr)[-STDERR_TAIL:]

    @property
    def dead(self):
        return self.proc is None or self.proc.poll() is not None

    def close(self, grace=5.0):
        """Close stdin (the agent's clean end), wait, then kill. Idempotent."""
        if self._closed:
            return self.proc.returncode if self.proc else None
        self._closed = True
        try:
            self.proc.stdin.close()
            self.proc.wait(grace)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            try:
                self.proc.wait(grace)
            except subprocess.TimeoutExpired:
                pass
        return self.proc.returncode

    # ---- the wire ------------------------------------------------------------------------------------------------
    def _read(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                self._dispatch(msg)
        except (OSError, ValueError):
            pass
        finally:
            self._fail_pending("the agent process ended")
            if self.on_close:
                try:
                    self.on_close(self.proc.poll() if self.proc else None)
                except Exception:          # noqa: BLE001 - a listener must not break the reader
                    pass

    def _dispatch(self, msg):
        if "id" in msg and ("result" in msg or "error" in msg):
            with self._lock:
                slot = self._pending.pop(msg["id"], None)
            if slot is not None:
                slot["result"] = msg.get("result")
                slot["error"] = msg.get("error")
                slot["event"].set()
            return
        method, params = msg.get("method"), msg.get("params") or {}
        if msg.get("id") is not None:                      # a request from the agent
            self._answer(msg["id"], method, params)
            return
        if method == "session/update" and self.on_update:
            try:
                self.on_update(params)
            except Exception:              # noqa: BLE001 - a listener must not break the reader
                pass

    def _answer(self, req_id, method, params):
        handler = self.on_request
        try:
            self.current_request_id = req_id
            try:
                result = handler(method, params) if handler else None
            finally:
                self.current_request_id = None
            if result is PENDING:
                return                      # answered later by answer(), from whatever thread decided
            if result is None:
                self._write({"jsonrpc": "2.0", "id": req_id,
                             "error": {"code": -32601, "message": f"the room does not handle {method}"}})
                return
            self._write({"jsonrpc": "2.0", "id": req_id, "result": result})
        except AcpError as exc:
            self._write({"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code or -32000, "message": str(exc)}})

    def answer(self, req_id, result):
        """Answer an agent request the handler deferred. -> True when it was written; False when there is no id."""
        if req_id is None:
            return False
        self._write({"jsonrpc": "2.0", "id": req_id, "result": result})
        return True

    def _write(self, msg):
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise AcpError(f"the agent process is not writable: {exc}") from None

    def _fail_pending(self, why):
        with self._lock:
            slots, self._pending = list(self._pending.values()), {}
        for slot in slots:
            slot["error"] = {"code": -32000, "message": why}
            slot["event"].set()

    def request(self, method, params, timeout=REQUEST_TIMEOUT_S):
        """One request, waiting for its answer. -> result; raises AcpError naming the agent's error."""
        if self.dead:
            raise AcpError(f"the agent process is not running: {method} ({self.stderr_tail()[-300:]})")
        slot = {"event": threading.Event(), "result": None, "error": None}
        with self._lock:
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = slot
        self._write({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        if not slot["event"].wait(timeout):
            with self._lock:
                self._pending.pop(req_id, None)
            raise AcpError(f"the agent did not answer {method} within {timeout}s")
        if slot["error"] is not None:
            error = slot["error"]
            raise AcpError(error.get("message") or str(error), error.get("code"))
        return slot["result"]

    def notify(self, method, params=None):
        self._write({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})})

    # ---- the session verbs -------------------------------------------------------------------------------------
    def initialize(self, capabilities=None, timeout=REQUEST_TIMEOUT_S):
        """The opening handshake. -> the agent's result (protocolVersion, agentCapabilities, authMethods)."""
        return self.request("initialize", {"protocolVersion": 1,
                                           "clientCapabilities": capabilities or {
                                               "fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True}},
                            timeout)

    def new_session(self, cwd=None, mcp_servers=(), timeout=REQUEST_TIMEOUT_S):
        """-> (sessionId, configOptions). mcp_servers is the ACP list (stdio or http entries)."""
        out = self.request("session/new", {"cwd": str(cwd or self.cwd), "mcpServers": list(mcp_servers)}, timeout)
        return out["sessionId"], out.get("configOptions", [])

    def load_session(self, session_id, cwd=None, mcp_servers=(), timeout=REQUEST_TIMEOUT_S):
        out = self.request("session/load", {"sessionId": session_id, "cwd": str(cwd or self.cwd),
                                           "mcpServers": list(mcp_servers)}, timeout)
        return out.get("configOptions", [])

    def set_config_option(self, session_id, config_id, value, timeout=REQUEST_TIMEOUT_S):
        """One select option, `model` included. -> the refreshed configOptions."""
        out = self.request("session/set_config_option", {"sessionId": session_id, "configId": config_id, "value": value},
                           timeout)
        return out.get("configOptions", [])

    def set_model(self, session_id, model_id):
        return self.set_config_option(session_id, "model", model_id)

    def prompt(self, session_id, parts, timeout=PROMPT_TIMEOUT_S):
        """One turn. `parts` is a string or ACP content blocks. -> (stopReason, usage). Updates arrive on on_update."""
        blocks = [{"type": "text", "text": parts}] if isinstance(parts, str) else list(parts)
        out = self.request("session/prompt", {"sessionId": session_id, "prompt": blocks}, timeout)
        return out.get("stopReason"), out.get("usage")

    def cancel(self, session_id):
        self.notify("session/cancel", {"sessionId": session_id})
