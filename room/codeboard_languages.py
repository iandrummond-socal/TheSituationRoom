"""Code Map language services (P52-13): definitions, references, hover and symbols from an install-managed server.

    LanguageServices(catalog, read, checkout, head)
        read(ctx, {rev, path}) -> SourceFile       P52-3's source.read handler
        checkout(ctx, repo) -> str                 P52-3's Source.checkout
        head(ctx) -> Rev                           P52-3's Targets.head
    handlers() -> {"lsp.status", "lsp.query"}
    sweep()    retire the servers nobody has asked for a while
    close()    retire every server and start no more

A server reads the checkout on disk, not the revision asked about. So it answers for a file only when the checkout's copy
is that revision's, and a returned location is kept only when the same holds for the location's file. Anything else is
`mismatch`, or omitted and counted in `detail`. Those location checks, up to FILES source reads, run after the server's
deadline.

Hover text is the exception: it is the server's reading of the checkout, and what it says about names declared in other
files is neither compared with the revision nor passed through the source service. Its `detail` says so. The mismatch
`lsp.status` reports compares commits only, so uncommitted edits do not show there.

One server per (checkout, language), started on the first question, one question at a time, in its own kill-on-close
Windows job: retiring it ends everything it started. A server that fails to start, stops answering or ends is retired
and reported failed until one starts again.
"""
import contextlib
import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

from . import shim
from .codeboard_language_catalog import LANGUAGES, Unavailable, language_of
from .codeboard_model import CodeboardError

STARTUP_S, REQUEST_S, IDLE_S = 30, 20, 600
FIRST_S = 120                                       # a fresh server's first question also waits for the project to load
HOVER_NOTE = "hover text comes from the checkout on disk and may not match this revision for names declared elsewhere"
SERVERS = 4
MESSAGE_BYTES = 8 << 20
FILE_BYTES = MESSAGE_BYTES // 2
LOCATIONS, FILES, SYMBOLS, HOVER_CHARS, STDERR_BYTES = 200, 100, 2000, 8000, 2000
# The child's whole environment: these, copied when present, and ENV_SET. No PATH.
ENV_ALLOW = ("SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA")
# A server runs bare names (pyright: `python`) from the checkout, where Windows would otherwise look for them first.
ENV_SET = {"NoDefaultCurrentDirectoryInExePath": "1"}
METHODS = {"definition": "textDocument/definition", "references": "textDocument/references",
           "hover": "textDocument/hover", "symbols": "textDocument/documentSymbol"}
SYMBOL_KINDS = ("file", "module", "namespace", "package", "class", "method", "property", "field", "constructor", "enum",
                "interface", "function", "variable", "constant", "string", "number", "boolean", "array", "object", "key",
                "null", "enum member", "struct", "event", "operator", "type parameter")
CAPABILITIES = {"workspace": {"configuration": True, "workspaceFolders": True},
                "textDocument": {"definition": {"linkSupport": True},
                                 "hover": {"contentFormat": ["markdown", "plaintext"]},
                                 "documentSymbol": {"hierarchicalDocumentSymbolSupport": True}}}


class Failed(Exception):
    """The server process is gone or unusable. The message finishes the sentence "the ... server ..."."""


class Refused(Exception):
    """The server answered one question with an error. It stays up."""


def _frame(stream):
    """One LSP message, None at the end of the stream."""
    length = None
    while True:
        line = stream.readline(1024)
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    if length is None or not 0 <= length <= MESSAGE_BYTES:
        raise ValueError(f"a message of {length} bytes")
    data = stream.read(length)
    return json.loads(data) if len(data) == length else None


class Server:
    """One language-server child and the JSON-RPC spoken with it. One caller asks at a time."""

    def __init__(self, launch, root):
        self.launch, self.root = launch, root
        self.folder = {"uri": Path(root).as_uri(), "name": os.path.basename(root)}
        self.why, self._last, self._stderr = None, 0, b""
        self.fresh = True                                    # no question asked of it yet
        self._replies = queue.Queue()
        self._writing, self._ending = threading.Lock(), threading.Lock()
        env = {key: value for key, value in os.environ.items() if key.upper() in ENV_ALLOW} | ENV_SET
        self._job = None
        try:
            if os.name == "nt":
                # Suspended until it is in the job, so nothing it starts can be outside it.
                self._job = shim.new_job()
                self.process = subprocess.Popen(launch.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.PIPE, cwd=launch.cwd, env=env,
                                                creationflags=shim.CREATE_NO_WINDOW | shim.CREATE_SUSPENDED)
                if (not shim.k32.AssignProcessToJobObject(self._job, int(self.process._handle))
                        or shim.ntdll.NtResumeProcess(int(self.process._handle))):
                    self.process.kill()
                    raise OSError("the language server could not be put in a job, so it was stopped before it ran")
            else:
                # A new session makes the child the leader of its own process group: kill() ends the whole group,
                # so nothing a server starts outlives it, as the Windows job guarantees. The pid is the group id,
                # so no syscall here can race a child that has already exited.
                self.process = subprocess.Popen(launch.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.PIPE, cwd=launch.cwd, env=env,
                                                start_new_session=True)
                self._job = self.process.pid
            self._draining = threading.Thread(target=self._drain, name="codeboard-lsp", daemon=True)
            self._draining.start()
            threading.Thread(target=self._read, name="codeboard-lsp", daemon=True).start()
        except BaseException:
            if os.name == "nt" and self._job is not None:
                shim.k32.CloseHandle(self._job)              # kill-on-close: this also ends a child already running
            self._job = None
            raise

    @property
    def alive(self):
        return self._job is not None and self.process.poll() is None

    def kill(self, why="was retired"):
        with self._ending:
            job, self._job = self._job, None
            if job is None:
                return
            self.why = why
            if os.name == "nt":
                shim.k32.TerminateJobObject(job, 1)
                shim.k32.CloseHandle(job)
            else:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(job, signal.SIGKILL)
        self.process.wait(timeout=10)
        with contextlib.suppress(OSError):
            self.process.stdin.close()

    @contextlib.contextmanager
    def deadline(self, seconds):
        """Past it the server is retired, which also frees a caller stuck writing to it or waiting on it."""
        timer = threading.Timer(seconds, self.kill, [f"did not answer within {seconds} s and was retired"])
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()

    def initialize(self):
        self.request("initialize", {"processId": os.getpid(), "rootUri": self.folder["uri"],
                                    "workspaceFolders": [self.folder], "capabilities": CAPABILITIES,
                                    "initializationOptions": self.launch.options})
        self.notify("initialized", {})

    def ask(self, uri, language_id, text, method, params):
        """Open the file as it is now, ask, close it: the server keeps no copy that could go stale."""
        self.notify("textDocument/didOpen",
                    {"textDocument": {"uri": uri, "languageId": language_id, "version": 1, "text": text}})
        try:
            return self.request(method, {"textDocument": {"uri": uri}, **params})
        finally:
            if self.alive:
                with contextlib.suppress(Failed):            # it may end right after answering: the answer stands
                    self.notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    def request(self, method, params):
        self._last += 1
        self._send({"id": self._last, "method": method, "params": params})
        while True:
            reply = self._replies.get()
            if reply is None:
                self._replies.put(None)
                raise Failed(self._gone())
            if reply.get("id") != self._last:
                continue
            if "error" in reply:
                raise Refused(str((reply["error"] or {}).get("message", "an unnamed error"))[:500])
            return reply.get("result")

    def notify(self, method, params):
        self._send({"method": method, "params": params})

    def _send(self, message):
        data = json.dumps({"jsonrpc": "2.0", **message}).encode("utf-8")
        try:
            with self._writing:
                self.process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
                self.process.stdin.flush()
        except (OSError, ValueError):
            raise Failed(self._gone()) from None

    def _gone(self):
        self._draining.join(1)                              # its last words may still be in the pipe
        said = self._stderr.decode("utf-8", "replace").strip()
        return (self.why or "stopped unexpectedly") + (f": {said[-500:]}" if said else "")

    def _read(self):
        why = "stopped unexpectedly"
        try:
            while (message := _frame(self.process.stdout)) is not None:
                if not isinstance(message, dict) or not isinstance(message.get("error") or {}, dict):
                    raise ValueError("not a JSON-RPC message")
                if "method" not in message:
                    self._replies.put(message)
                elif "id" in message:                       # the server asking us; notifications are dropped
                    self._send({"id": message["id"], "result": self._reply(message)})
        except Failed:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as err:
            why = f"sent an unreadable message ({err}) and was retired"
        finally:
            try:
                self.kill(why)                              # with nobody reading it, it is dead whatever ended the read
            finally:
                self._replies.put(None)                     # whoever is waiting is woken even if the kill raised
                self.process.stdout.close()

    def _reply(self, message):
        method = message["method"]
        if method == "workspace/configuration":
            return [None] * len(message["params"]["items"])  # its own defaults
        if method == "workspace/workspaceFolders":
            return [self.folder]
        if method == "workspace/applyEdit":
            return {"applied": False}                        # source is read-only here
        return None

    def _drain(self):
        try:
            while chunk := self.process.stderr.read1(STDERR_BYTES):
                self._stderr = (self._stderr + chunk)[-STDERR_BYTES:]
        except (OSError, ValueError):
            pass
        finally:
            self.process.stderr.close()


class _Slot:
    def __init__(self):
        self.turn = threading.Lock()                        # held for one question, startup included
        self.server, self.starting, self.failure = None, False, None
        self.users, self.used = 0, 0.0


def _lines(text):
    return text.lstrip("﻿").splitlines()


def _inside(root, path):
    """`path` relative to `root` with forward slashes once links are followed, None when it is outside."""
    root, path = os.path.realpath(root), os.path.realpath(path)
    if not os.path.normcase(path).startswith(os.path.normcase(root) + os.sep):
        return None
    return path[len(root) + 1:].replace(os.sep, "/")


def _current(root, path):
    """The checkout's copy of `path` now, None when there is no readable file of a size we would send."""
    full = os.path.join(root, path)
    if _inside(root, full) is None:
        return None
    try:
        if os.path.getsize(full) > FILE_BYTES:
            return None
        with open(full, "rb") as handle:
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return None


def _in_checkout(root, uri):
    parts = urllib.parse.urlsplit(uri)
    local = urllib.parse.unquote(parts.path)
    if parts.scheme != "file" or parts.netloc:
        return None
    if re.match(r"/[A-Za-z]:", local):
        local = local[1:]                                   # a Windows drive URI: /C:/x -> C:/x
    elif not local.startswith("/"):
        return None
    return _inside(root, local)


def _span(path, span):
    return {"path": path, "startLine": span["start"]["line"] + 1, "startColumn": span["start"]["character"] + 1,
            "endLine": span["end"]["line"] + 1, "endColumn": span["end"]["character"] + 1}


def _symbols(path, items, left):
    """CodeSymbols from DocumentSymbol or SymbolInformation rows; `left` is a one-item budget shared down the tree."""
    out = []
    for item in items or []:
        if left[0] <= 0 or not item["name"]:
            continue
        left[0] -= 1
        span = item.get("selectionRange") or item.get("range") or item["location"]["range"]
        kind = item["kind"]
        symbol = {"name": item["name"], "location": _span(path, span),
                  "kind": SYMBOL_KINDS[kind - 1] if 0 < kind <= len(SYMBOL_KINDS) else "symbol"}
        if children := _symbols(path, item.get("children"), left):
            symbol["children"] = children
        out.append(symbol)
    return out


def _hover(contents):
    if isinstance(contents, list):
        return "\n\n".join(filter(None, map(_hover, contents)))
    if isinstance(contents, dict):
        return contents.get("value", "")
    return contents or ""


def _answer(status, detail="", locations=(), symbols=(), hover=""):
    extra = {key: value for key, value in (("detail", detail), ("hover", hover)) if value}
    return {"status": status, "locations": list(locations), "symbols": list(symbols), **extra}


class LanguageServices:
    def __init__(self, catalog, read, checkout, head, clock=time.monotonic):
        self.catalog, self.read, self.checkout, self.head, self.clock = catalog, read, checkout, head, clock
        self._lock = threading.Lock()
        self._slots, self._closed = {}, False               # {(checkout, language): _Slot}

    def handlers(self):
        return {"lsp.status": self.status, "lsp.query": self.query}

    # ---- lifecycle --------------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def _serving(self, root, language):
        """The live server for (root, language), the caller's alone until the block ends."""
        self.sweep()
        with self._lock:
            slot = self._slots.setdefault((os.path.normcase(root), language), _Slot())
            slot.users += 1
        try:
            if not slot.turn.acquire(timeout=STARTUP_S + REQUEST_S):
                raise Unavailable(f"the {language} server is busy")
            try:
                if slot.server is None or not slot.server.alive:
                    self._start(slot, root, language)
                server = slot.server
                try:
                    yield server
                except Failed as err:
                    slot.failure = str(err)
                    server.kill(slot.failure)                # failed in use: not offered to the next question
                    raise
            finally:
                slot.turn.release()
        finally:
            with self._lock:
                slot.users -= 1
                slot.used = self.clock()

    def _start(self, slot, root, language):
        launch = self.catalog.resolve(language)
        with self._lock:
            victim = self._make_room(slot)
            gone, slot.server, slot.starting = slot.server, None, True
        try:
            if victim:
                victim.kill("was retired to make room")
            if gone:
                gone.kill()                                 # it exited by itself; its job still holds what it started
            server = Server(launch, root)
            with self._lock:
                slot.server = server                        # published first, so close() can end a slow start
                if self._closed:
                    server.kill()
            with server.deadline(STARTUP_S):
                server.initialize()
            slot.failure = None
        except Exception as err:                             # whatever stopped it, a server that did not start is not served
            slot.failure = f"failed to start: {err}"
            if slot.server:
                slot.server.kill(slot.failure)
            raise Unavailable(f"the {language} server {slot.failure}") from None
        finally:
            slot.starting = False

    def _make_room(self, wanted):
        """Under the lock: -> the server to retire so that `wanted` can start, None when there is room."""
        if self._closed:
            raise Unavailable("language services are shut down")
        others = [slot for slot in self._slots.values()
                  if slot is not wanted and (slot.starting or slot.server and slot.server.alive)]
        if len(others) < SERVERS:
            return None
        idle = [slot for slot in others if not slot.users]
        if not idle:
            raise Unavailable(f"all {SERVERS} language servers are busy")
        oldest = min(idle, key=lambda slot: slot.used)
        server, oldest.server = oldest.server, None
        return server

    def sweep(self):
        with self._lock:
            old = []
            for slot in self._slots.values():
                if slot.server and not slot.users and self.clock() - slot.used > IDLE_S:
                    old.append(slot.server)
                    slot.server = None
        for server in old:
            server.kill("was retired after being idle")

    def close(self):
        with self._lock:
            self._closed = True
            servers = [slot.server for slot in self._slots.values() if slot.server]
        for server in servers:
            server.kill()

    # ---- calls ------------------------------------------------------------------------------------------------------
    def status(self, ctx, args):
        rev = args["rev"]
        root = os.path.normcase(self.checkout(ctx, rev["repo"]))
        mismatch = self._mismatch(ctx, rev)
        servers = []
        for language in LANGUAGES:
            with self._lock:
                slot = self._slots.get((root, language)) or _Slot()
                server = slot.server
            if slot.starting:
                row = {"state": "starting"}
            elif server and server.alive:
                row = {"state": "ready"}
            else:
                try:
                    self.catalog.resolve(language)
                    # one still in its slot but not alive ended by itself: idle and make-room retirement take it out
                    failure = slot.failure or server and (server.why or "stopped unexpectedly")
                    row = ({"state": "failed", "detail": failure} if failure
                           else {"state": "ready", "detail": "starts on the first question"})
                except Unavailable as err:
                    row = {"state": "unavailable", "detail": str(err)}
            servers.append({"language": language, **row, **({"mismatch": mismatch} if mismatch else {})})
        return {"servers": servers}

    def _mismatch(self, ctx, rev):
        at = self.head(ctx).get("commit", "")
        if rev.get("commit") == at:
            return ""
        asked = f"commit {rev['commit'][:12]}" if "commit" in rev else "a saved snapshot"
        return (f"you are reading {asked}; the checkout is at {at[:12]}. A server reads the checkout, so it answers only "
                "for files that are the same in both, and may miss results from files that are not")

    def query(self, ctx, args):
        rev, path, what = args["rev"], args["path"], args["query"]
        if what != "symbols" and not ("line" in args and "column" in args):
            raise CodeboardError("invalid", f"a {what} query needs line and column")
        named = language_of(path)
        if named is None:
            return _answer("unavailable", f"no language server covers {path}")
        language, language_id = named
        pinned = self.read(ctx, {"rev": rev, "path": path})
        if pinned["status"] != "ok":
            return _answer("unavailable", f"{path} at this revision is {pinned['status']}")
        root = self.checkout(ctx, rev["repo"])
        text = _current(root, path)
        if text is None or _lines(text) != _lines(pinned["text"]):
            return _answer("mismatch", f"the checkout's copy of {path} is not this revision's; a server reads the "
                                       "checkout, so it answers nothing")
        params = {}
        if what != "symbols":
            params["position"] = {"line": args["line"] - 1, "character": args["column"] - 1}
        if what == "references":
            params["context"] = {"includeDeclaration": True}
        try:
            with self._serving(root, language) as server:
                allowed, server.fresh = FIRST_S if server.fresh else REQUEST_S, False
                with server.deadline(allowed):
                    uri = Path(root, path).as_uri()
                    result = server.ask(uri, language_id, text, METHODS[what], params)
        except Unavailable as err:
            return _answer("unavailable", str(err))
        except (Failed, Refused) as err:
            return _answer("unavailable", f"the {language} server {'refused: ' if isinstance(err, Refused) else ''}{err}")
        try:
            if what == "symbols":
                left = [SYMBOLS]
                found = _symbols(path, result, left)
                return _answer("ok", f"only the first {SYMBOLS} symbols are listed" if left[0] <= 0 else "",
                               symbols=found)
            if what == "hover":
                said = _hover((result or {}).get("contents"))[:HOVER_CHARS]
                return _answer("ok", HOVER_NOTE if said else "", hover=said)
            return self._locations(ctx, rev, root, path, result)
        except (KeyError, TypeError, AttributeError):
            return _answer("unavailable", f"the {language} server sent a result in an unexpected shape")

    def _locations(self, ctx, rev, root, path, result):
        items = [result] if isinstance(result, dict) else result or []
        kept, outside, differing, same = [], 0, 0, {os.path.normcase(path): path}
        for item in items[:LOCATIONS]:
            found = _in_checkout(root, item.get("uri") or item["targetUri"])
            if found is None:
                outside += 1
                continue
            key = os.path.normcase(found)
            if key not in same:
                same[key] = found if len(same) < FILES and self._same(ctx, rev, root, found) else None
            if same[key] is None:
                differing += 1
                continue
            kept.append(_span(same[key], item.get("range") or item["targetSelectionRange"]))
        notes = [f"{count} {why}" for count, why in (
            (outside, "outside the checkout (library or standard-library files) not shown"),
            (differing, "in files that could not be matched to this revision not shown"),
            (len(items) - LOCATIONS, f"past the first {LOCATIONS} not shown")) if count > 0]
        return _answer("ok", "; ".join(notes), locations=kept)

    def _same(self, ctx, rev, root, path):
        try:
            pinned = self.read(ctx, {"rev": rev, "path": path})
        except CodeboardError:                              # a path the source service will not serve
            return False
        text = _current(root, path)
        return pinned["status"] == "ok" and text is not None and _lines(text) == _lines(pinned["text"])
