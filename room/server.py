"""The HTTP/SSE server. Bound to 127.0.0.1 only.

    GET  /                                   web/index.html with <meta name="room-token"> and <meta name="room-web"> injected
    GET  /web/*                              static from web/
    GET  /api/web-version                    {version}: the web code a page would load now (web_version, oc#198)
    GET  /api/identity                       {room_id, boot_id, pid, key_fence, decls_path, models[]}: key_fence is this process proving it refuses
                                             the deploy-key store (keystore.fence_ok); a peer without it blocks a new key.
                                             decls_path is the relay-declarations file this process reads (config.DECLS_PATH)
    GET  /api/keys                           {keys[]}: each deploy key's keyid, repo, fingerprint, status, error and public line
    POST /api/keys {op: add|register|verify, owner+repo | keyid} -> the key's view (oc#285; strict Origin; keystore.py)
    GET  /api/state                          {boot_id, now, cursor, arcs[], roster[], board{}, desk[], tests[], usage, errors{}}
                                             (each arc carries project_name and theme_color, null when unset;
                                             `silence` is {minutes, enabled, source[, error]}, the alarm's setting)
    GET  /api/rooms                          {current, rooms[], steward}: shared registry entries with per-room live status; the Steward's origin
    POST /api/rooms/create                   {display_name, project_dir, canon_foundation?, arc?} -> {room, task_error}
    POST /api/rooms/hide                     {id, hidden} -> {room}
    POST /api/rooms/unregister               {any} -> 403 always: moved to the switchboard and the Steward's room_lifecycle unregister (orch#144 S3)
    POST /api/rooms/start                    {id} -> {room}
    POST /api/rooms/restart                  {id} -> 202 {restarting, op_id, room}: the Scheduler helper restarts the room;
                                             409 by name while that room has an operation in flight
    GET  /api/rooms/restart?id=              {receipt, live}: the helper's durable record and what answers on the port now
    POST /api/project {arc, project_name, theme_color?, repo_root?, canon_foundation?} -> the Project record
    POST /api/arc/identity {arc, project_name?, theme_color?, repo_root?, canon_foundation?} -> the Project record
    POST /api/arc/visibility {arc, hidden}   -> presentation visibility; relay files and history remain
    POST /api/diff/comment {arc, worktree, file, line, snapshot, body} -> a say to the chair bound to that worktree (oc#148)
    POST /api/codeboard {call, arc, args}    -> one Code Map call's result, or its {error, detail} (P52-14; strict Origin)
    GET|HEAD /share/...                      -> a frozen Code Map publication and its viewer's files; the handle is the
                                              credential, no token (P52-12)
    POST /api/file/open {path}               -> {path, kind, action, message, text?}: a local path the owner clicked in the chat; a
                                             directory or an allow-listed file opens in Windows, any other file comes back as
                                             read-only text; only under the configured projects root (oc#184; strict Origin)
    POST /api/silence {minutes, enabled}     -> {minutes, enabled, source}: the silence alarm's override (state/silence.json)
    POST /api/voice {voice}                  -> {voice, source, options, notice}: how OC writes to the owner (state/voice.json); `notice` is the seated OC told on a change
    POST /api/mode {mode}                    -> {mode, source, since, by}: the owner's Live/Away/Dormant slider (state/mode.json; strict Origin)
    GET  /api/stream?since=&arc=&from=&kind=&q=&limit=500   {boot_id, cursor, events[]}
    GET  /api/stream?before=&arc=&from=&kind=&q=&limit=500  {boot_id, cursor, before, events[], more}: newest below `before`
    GET  /api/stream?id=room:<digits>        {boot_id, event}: one event by id, alone; 404 if the log has none
    GET  /api/chair/<instance>/transcript?since=&limit=200  {cursor, session_id, lines[]}
    GET  /api/away?arc=&since=&at=           {arc, watermark, since, kinds}: what changed since a watermark (room/away.py)
    GET  /api/desk/answered?arc=&limit=50    {arc, total, answered[]}: the arc's answered Desk items, newest first
    GET  /api/lists?arc=                     {arc, lists[]}: the open lists (arc empty: every arc), each item with its state (oc#177)
    POST /api/lists/mark {arc, id, item_key, state, comment?} -> {event, id, item_key, state, comment, marked_at, done?}: the owner's
                                             complete|defer|dismiss|open mark and comment on one item (strict Origin)
    GET  /api/progress?arc=                  {arc, progress}: the arc's Progress card (title, rings with their shown pct) or null; read-only (P36-32)
    GET  /api/cmds?arc=                     {arc, batches[]}: the arc's active command batches, newest first; read-only (P23-80)
    POST /api/cmds/clear {arc, id}           -> {event, id, arc, action}: the owner's Completed button clears one active batch (strict Origin)
    GET  /api/directives?arc=                {arc, orders[], goals[], bytes, bound}: the Standing Orders and Current Goals boards (P22-3/4)
    POST /api/directives {arc, board, op, key?, text?, owner?} -> {event, board, op, key, entry, bytes, bound, told}: the owner's
                                             add|edit|remove|done on a board; the arc's OC is told (strict Origin)
    GET  /events                             SSE: hello, append, roster, desk, board, tests, silence, mode; `: heartbeat` every 15 s
    POST /api/broadcast                      -> {path, filename, seq}
    POST /api/desk/answer                    -> {path, filename}
    POST /api/chair/spawn {chair, resume?}   -> 202 {accepted, chair, verb}; 409 {id} while that chair is starting; the one
                                             terminal spawn_result event carries the echo or the refusal (oc#242; browser token)
    GET  /api/spawns                         {running[], latest{chair: {id, verb, state: running|done|interrupted, ...}}}
    POST /api/chair/native/<op> {session_id, ...} -> the op's echo: status|hello|claim|receipt|bound|settled, the mod's native
                                             mail calls (room/native.py; chair token; unknown or missing keys refused by name)
    POST /api/chair/stop {chair, generation} -> {stopping}: release the chair's occupant, generation-fenced (browser token)
    POST /api/chair/recover {chair, generation, action} -> the spawn echo: release a PROVEN-dead occupant, then start fresh
                                             or resume it (oc#218; browser token)
    POST /api/chair/screen {chair, generation, cursor?} -> a feed chunk of THAT generation's pane, read-only (oc#97; browser
                                             token, the room's Origin; a candidate or predecessor too, never a fallback)
    POST /api/seat/name {session_id, name}   -> {session_id, display_name}: a seat's display name, "" clears (browser token)
    POST /api/chair/title {chair, title}     -> {chair, title}: a chair's title, per chair; "" clears (browser token)
    POST /api/roles/limits {role, seam, handoff, hard} -> {role, by, old, new, event}: the owner's live edit of one role's
                                             lifecycle limits, in used tokens (oc#182; browser token)
    POST /api/say {chair, kind, body, attachments?}  -> {seq, id, to, kind} (the owner to a room chair; browser token)
    POST /api/attachment?name=<file>  raw bytes -> {id, path, name, type, bytes}: the owner's paste or drop (browser token)
    (a spawn also declares the chair to the librarian, in a background thread: slice 6)
    GET  /api/approvals                      the question-A instrument's counts
    GET  /api/layouts                        {layouts: [names]}
    POST /api/layout/save {name} · /api/layout/restore {name}   the owner's click (room/layout.py); browser token
    POST /mcp · /api/approve · /api/chair/{posttool,prompt,turnend,receipt}   a CHAIR's calls: its bearer token + X-Room-Chair
    POST /api/letters/deliver                the switchboard's delivery bearer, not the browser token (letters_in.py; 404 when letters_in is off)
    POST /api/steward/prove_call · /prove_event · /api/letters/prove   a sender's proof challenge, before its bearer goes (attest.py; no bearer)
    POST /api/chair/prove {nonce, chair} · /guest/prove {nonce, guest}   a chair's / guest's proof challenge, before its bearer goes (attest.py; no bearer)
    POST /api/steward/event                  a linked room's event, on the steward room only (steward_link.py; its own link bearer, not the browser token)
    GET  /api/steward/{brief,state} · POST /api/steward/{read,say}   the Steward's link bearer, checked first (steward_export.py, steward_link.require)
    POST /api/steward/{push,remote}          the Steward's link bearer: submit a push for this room / read a remote head, through this room's own broker credential (steward_push.py)
    POST /api/steward/push_decide {request, action}   the Steward's link bearer: this room's own push client approves or denies its own Desk ask (G137 P3; push_approval.decide)
    POST /api/push/decide {room, request, action}   the owner's Approve/Deny on another room's waiting push, on the steward room only (browser token, strict Origin; G137 P3)
    POST /api/push/extend {hours, expires_utc}   the owner adds 4 or 24 hours to this room's own live push grant (browser token, strict Origin; P36-63)
    POST /api/steward/recover_seat {}        a linked room asks the steward room to recover its OC seat, on the steward room only (steward_seat.recover; its link bearer names the caller)
    GET  /api/guests                         {guests: [{name, revoked, added, unread, last_seen}]}: the cockpit's guest list (oc#202)
    POST /api/guests {op: add|revoke, name}  -> {guest, fingerprint}: the owner adds or revokes an outside-app guest (browser token)
    GET  /api/remote                         {port, listening, error, devices[]}: the phone page's door and its bearers, never a token (P20-1; browser token)
    POST /api/remote {op: add|revoke, name}  -> {device, token?}: mint (the token shown once) or remove a phone's bearer (strict Origin). The phone's own
                                             four routes live on a SECOND loopback socket (room/remote.py), never on this one
    POST /api/remote {op: port, port}        -> {port}: save the phone door's port (int) or clear it (null), echoed from the file; the listener opens at the next start
    POST /guest/mcp                          a GUEST's JSON-RPC: its own bearer token + X-Room-Guest, never a chair's (oc#202)

AUTH: every POST except a chair's and a guest's own calls (their bearers, above) needs X-Room-Token matching the room's
token AND an Origin that is absent or http://127.0.0.1:<port>. 403 otherwise. Errors are JSON {"error", "detail"} with a real status.
The token SURVIVES a restart (see `__main__.load_or_make_token`), so an open page keeps working
across one; a per-boot secret 403'd the owner's next POST every time the daemon bounced.

CURSOR SEMANTICS, for the page:
· `seq` is a CHANGE cursor, not an identity. An event keeps its `id` for life; a change to it (a
  directed file moved inbox -> read, a new read marker on a broadcast) re-publishes the SAME id
  under a NEW seq. Key your copy on `id`, order by `ts`, replace on re-publish.
· `/api/stream` returns `cursor` = the seq of the LAST event in `events[]`. When `events[]` is
  empty the page is caught up and `cursor` = the store head (so a filtered walk terminates).
  `more` is true when the page was cut at `limit`. `/api/state.cursor` is always the head.
  With `before=`, `cursor` is instead the LOWEST seq returned (the next older page's `before`), or `before` when empty.
· `boot_id` changes on restart and every cursor from the old boot is void: refetch /api/state
  and walk from 0. SSE `id:` lines are `<boot_id>:<seq>`; a reconnect's Last-Event-ID from the
  same boot replays from there, from another boot it is ignored and `hello.replayed_from` is null.
"""
import concurrent.futures
import functools
import hashlib
import hmac
import json
import mimetypes
import os
import queue
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import (attachments, away, clock, cmdtab, codeboard_model, codeboard_share, codemap_graph, config, conversation, db, desk, directives, feed, files, hidden_arcs, huddle, huddle_cross, layout, lists, mcp,
               migrate, names, progress, projectmap, relay, requests, resolve, seatreg, silence, titles, voice, worktrees)
from . import spawn as spawnmod
from . import slowreq, spawnjobs
from .approve import ApprovalError
from . import rollout
from . import guests as guests_mod
from . import arcid, attest, coderef, keystore, local_http, models, peer, registry, room_tasks, service, switchboard_port
from . import remote as remote_mod
from . import native, native_watch
from . import letters_in, steward_export, steward_git, steward_gitops, steward_link, steward_guest, steward_overrule, steward_push, steward_seat, steward_topbar, switchboard_creds
from . import roomconfig
from . import steward, terminal as terminal_host
from .adapter import AdapterError, ClaudeAdapter, Unsupported
from .codex import CodexAdapter
from .occupancy import BadGeneration, Occupancy, Principal, Refused, Stale
from .writes import RoomError, broadcast, desk_answer

CHAIR_RE = re.compile(r"^/api/chair/([A-Za-z0-9][A-Za-z0-9_-]*)/transcript$")
FEED_RE = re.compile(r"^/api/chair/([A-Za-z0-9][A-Za-z0-9_-]*)/feed$")
# R5 / P36-1: the GETs that serve the room's private content need the room token. Everything else a GET reaches stays public by design:
# identity and the room list (frame discovery, attestation), the static pages, the terminal's and the Steward's own gates.
TOAST_GET = frozenset({"/api/state", "/api/phases", "/api/notices"})      # the frame's toast poller may also prove itself (peer.frame_host_owned)
PRIVATE_GET = TOAST_GET | frozenset({
    "/api/stream", "/events", "/api/activity", "/api/projectmap", "/api/conversation", "/api/huddle", "/api/huddle/cross", "/api/guests",
    "/api/keys", "/api/desk/answered", "/api/lists", "/api/cmds", "/api/progress", "/api/directives", "/api/spawns", "/api/away", "/api/approvals", "/api/steward/topbar",
    "/api/remote", "/api/steward/pushlog", "/api/push/status"})
HEAD_RE = re.compile(r"<head[^>]*>", re.I)
TOKEN_META_RE = re.compile(r"""<meta\s+name=["']room-token["'][^>]*>""", re.I)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
EVENT_ID_RE = re.compile(r"room:\d+")
TRANSCRIPT_GRACE_S = 120      # oc#200: a Claude chair's missing transcript is "no activity yet" this long after its spawn
ROOM_STATUS_REFRESH_S = 10
PEER_PROBE_S = 1       # the Steward's per-room identity probe, the switchboard's own bound (switchboard.PROBE_TIMEOUT_S)


def _status_time(stamp):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


class PeerRoomStatuses:
    """Refresh the slow Scheduled Task batch on demand, off the request thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.refreshing = False
        self.last_refresh = 0
        self.error = None
        self.rows = {}                 # id -> (status, observed_at, generation)
        self.generation = 0

    def start(self, peers):
        if not peers:
            return
        with self.lock:
            now = time.time()
            if self.stop.is_set() or self.refreshing or (now - self.last_refresh < ROOM_STATUS_REFRESH_S
                    and all(entry["id"] in self.rows for entry in peers)):
                return
            self.refreshing = True
            generation = {entry["id"]: self.rows.get(entry["id"], (None, None, 0))[2] for entry in peers}
        threading.Thread(target=self._run, args=(peers, generation), name="room-peer-status", daemon=True).start()

    def _run(self, peers, generation):
        try:
            statuses = room_tasks.status_many(peers)
            observed_at = time.time()
            with self.lock:
                if not self.stop.is_set():
                    self.error = None
                    for room_id, status in statuses.items():
                        if self.rows.get(room_id, (None, None, 0))[2] == generation[room_id]:
                            self.rows[room_id] = (status, observed_at, generation[room_id])
        except Exception as e:  # one failed refresh is visible, then retried after the interval
            with self.lock:
                self.error = f"{type(e).__name__}: {e}"
        finally:
            with self.lock:
                self.last_refresh = time.time()
                self.refreshing = False

    @staticmethod
    def probe(peers):
        """Each peer's own answer now, for the Steward's Active Rooms: one concurrent /api/identity per room, PEER_PROBE_S each, the
        source Projects uses. -> {id: fields to lay over the cached status}. An answer for this room is up with its boot and code
        ref; a refusal is down; another room's id on the port is down and says so, whatever the cache holds. A hang or an error
        gives the room no entry, so its cached value stands as unknown."""
        def one(entry):
            try:
                identity = local_http.identity(entry["port"], PEER_PROBE_S)
            except (OSError, ValueError):
                return None
            now = {"observed_at": _status_time(time.time()), "age": 0}
            if identity is None:
                return dict(now, up=False, boot_id=None, code_ref=None, error=None)
            if identity.get("room_id") != entry["id"]:
                return dict(now, up=False, boot_id=None, code_ref=None,
                            error=f"port {entry['port']} reports room_id {identity.get('room_id')!r}, expected {entry['id']!r}")
            return dict(now, up=True, boot_id=identity.get("boot_id"), code_ref=identity.get("code_ref"), error=None)
        if not peers:
            return {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(peers)) as pool:
            return {entry["id"]: fresh for entry, fresh in zip(peers, pool.map(one, peers)) if fresh is not None}

    def set(self, room_id, status):
        with self.lock:
            self.generation += 1
            self.rows[room_id] = (status, time.time(), self.generation)

    def get(self, room_id):
        with self.lock:
            row = self.rows.get(room_id)
            error = self.error
        if row is None:
            return {"up": None, "error": error, "observed_at": None, "age": None}
        status, observed_at, _ = row
        return dict(status, observed_at=_status_time(observed_at),
                    age=max(0, round(time.time() - observed_at, 1)))


def _spawn_age(row):
    """Seconds since the roster row's occupant spawned (its `spawned_at` WH-clock stamp), or None if it has none."""
    at = clock.epoch(relay.written_at_utc(row.get("spawned_at")) or "")
    return None if at is None else time.time() - at
HEARTBEAT_S = 15
REPLAY_MAX = 5000      # events replayed to a reconnecting stream; a bigger gap is left to the client's state reload
BY_VENDOR = {a.vendor: a for a in (ClaudeAdapter, CodexAdapter)}     # a seat outside the room, by its vendor


def web_version(root=None):
    """The web code a page would load now (oc#198): sha256 over the path, size and mtime of every file under web/ except
    web/tests/, so a test-only landing moves nothing. Stats only. An open page compares it with the version it was served
    (<meta name="room-web">) and offers a Refresh; a web-only landing restarts nothing, so nothing else would tell it."""
    root = str(root or config.WEB_DIR)
    h = hashlib.sha256()
    for d, dirs, files in os.walk(root):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        dirs[:] = sorted(x for x in dirs if not (rel == "." and x == "tests"))
        for f in sorted(files):
            try:
                st = os.stat(os.path.join(d, f))
            except FileNotFoundError:
                continue            # cc1#7: gone between the listing and the stat (a landing mid-walk); the next read sees it
            h.update(f"{rel}/{f}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8"))
    return h.hexdigest()[:16]


class RoomServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # socketserver's default backlog is 5, and Windows REFUSES a connect past it: a page opening its ~13 module imports at
    # once lost one, and one failed import means none of the page's JS runs (the frame stuck on "connecting…", cc3 _23).
    request_queue_size = 128

    def __init__(self, addr, store, token, room=None, chairs=None, approvals=None, seating=None, adapters=None,
                 declare=None, occupancy=None):
        super().__init__(addr, Handler)
        self.store, self.token = store, token
        self.room, self.chairs = room, chairs          # the MCP surface; None disables /mcp
        self.approvals, self.seating = approvals, seating
        self.adapters = adapters or {}                 # chair -> its one adapter (room/adapter.py)
        # Who holds each chair (W1). __main__ builds it; a daemon given adapters but no occupancy gets one.
        if occupancy is None and seating is not None and room is not None and chairs is not None and adapters:
            occupancy = Occupancy(seating, self.adapters, chairs, room, approvals)
        self.occupancy = occupancy
        self.declare = declare                         # slice 6: seat the chair with the librarian
        self.spawnjobs = spawnjobs.Jobs(store, room.log, lambda chair: room._arc(chair)) if room is not None else None   # oc#242
        self.origin = f"http://{addr[0]}:{addr[1]}"
        self.activity = None                           # room.activity.Activity, set by __main__ (oc room:5088)
        self.guests = self.guest_room = None           # guests.Guests and guest_room.GuestRoom, set by __main__ (oc#202)
        self.codeboard = self.shares = None            # the Code Map's {call: handler} and its Shares, set by the runtime (P52-14)
        self.peer_statuses = PeerRoomStatuses()
        self.slow = slowreq.SlowWatch()                # its thread starts with the first tracked request
        self.slow.lock = getattr(getattr(room, "log", None), "_lock", None)      # orch#134: a waiter on it is shown its holder
        self.boot_marker = None
        self._terminals, self._terminals_lock = None, threading.Lock()
        self._identity_logged = False
        self._identity_lock = threading.Lock()
        self.code_ref = coderef.launch_ref()           # read once at boot: the launch tree's HEAD, never loaded-bytes proof

    def service_actions(self):
        super().service_actions()
        self.slow.beat()                               # one stamp per serve_forever pass: the accept loop is still turning

    def serve_forever(self, poll_interval=0.5):
        try:
            super().serve_forever(poll_interval)
        finally:
            self.slow.beat_end()                       # a silence after the loop returns is a shutdown, not a stall

    def terminals(self):
        """The Steward daemon's one Terminals (orch#161), built on first use so its token is minted then; its log rows are metadata only."""
        with self._terminals_lock:
            if self._terminals is None:
                self._terminals = terminal_host.Terminals(config.PROJECT_DIR, self._terminal_row)
            return self._terminals

    def _terminal_row(self, event, body, meta):
        if self.room is not None:
            ev = self.room.log.append(frm="room", to=["room"], kind="system", arc=config.ROOM_ARC, body=body, meta={"event": event, **meta})
            db.publish(self.room.log, self.store, ev)

    def server_close(self):
        if self._terminals is not None:
            self._terminals.stop()                     # the shell's job also dies with this process; this is the tidy path
        self.peer_statuses.stop.set()
        self.slow.close()
        super().server_close()


CHAIR_PROVE_REFUSED = "no proof can be given for that chair"      # G81 Track D: the one text for an unknown, malformed or keyless chair
GUEST_PROVE_REFUSED = "no proof can be given for that guest"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "tsar-room/0.1"

    # ---- plumbing ------------------------------------------------------------------------
    def log_message(self, fmt, *args):
        pass  # explicit logging below; the pollers are noisy enough

    def _log(self, status, note=""):
        if self.command == "POST" or status >= 400 or self.path == "/events":
            share = urlsplit(self.path).path.startswith(codeboard_share.PREFIX)      # the router's own parse, an absolute-form target too
            path = codeboard_share.PREFIX + "..." if share else self.path                # a share's path is its credential
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} {self.command} {path} {status} {note}\n")

    def _send(self, status, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self._log(status)

    def _error(self, status, error, detail=""):
        self._send(status, {"error": error, "detail": str(detail)})

    def _web_version(self):
        try:
            return web_version()
        except OSError as e:     # cc1#7: a web file that cannot be stat'd is a named refusal, never an opaque socket error
            raise RoomError(503, f"the web version is unreadable: {type(e).__name__}: {e}") from e

    def _query(self):
        u = urlsplit(self.path)
        return u.path, {k: v[-1] for k, v in parse_qs(u.query, keep_blank_values=True).items()}

    def _int(self, q, key, default, lo=0, hi=None):
        try:
            v = int(q.get(key, default))
        except (TypeError, ValueError):
            raise RoomError(400, f"{key} must be an integer, got {q.get(key)!r}")
        if v < lo or (hi is not None and v > hi):
            raise RoomError(400, f"{key} out of range [{lo}, {hi}]: {v}")
        return v

    # ---- GET -----------------------------------------------------------------------------
    def do_HEAD(self):
        if urlsplit(self.path).path == "/events":
            # cc11#7: the stream never ends, and GET's loop would write a body to a HEAD. The headers are the whole answer.
            if not self._host_ok():
                return
            try:
                self._gate_get("/events")
            except RoomError as e:
                return self._error(e.status, "refused", e.detail)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.close_connection = True
            return
        self.do_GET()

    def _host_ok(self):
        """DNS-rebinding guard: only the loopback names on the room's own port reach any route. On the Steward room the localhost
        name is the terminal's own origin, so it serves the terminal's routes and nothing else: no other document may share it."""
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").lower()
        if host == f"127.0.0.1:{port}":
            return True
        if host == f"localhost:{port}":
            path = urlsplit(self.path).path
            if not steward.is_steward_room() or path == "/terminal" or path.startswith(("/terminal/a/", "/api/terminal/")):
                return True
        self.close_connection = True                    # a POST body may be unread; don't reuse the socket
        self._error(421, "misdirected", f"Host {self.headers.get('Host')!r} is not the room's loopback address")
        return False

    def do_GET(self):
        if not self._host_ok():
            return
        path, q = self._query()
        try:
            self._gate_get(path)
            if path == "/":
                return self._index()
            if path == "/terminal":
                return self._terminal_page()
            if path.startswith("/terminal/a/"):
                return self._terminal_asset(path[len("/terminal/a/"):])
            if path == "/api/terminal/out":
                return self._terminal_out(q)
            if path.startswith("/web/"):
                return self._static(path[len("/web/"):])
            if path.startswith(codeboard_share.PREFIX):
                return self._share(path)
            if path == "/api/web-version":
                return self._send(200, {"version": self._web_version()})
            if path == "/api/rooms":
                entries = registry.load()
                if config.PROJECT == service.ID and config.PROJECT not in entries:
                    entries = {service.ID: service.lookup(service.ID), **entries}      # the builtin Steward holds no registry row
                if config.PROJECT not in entries:
                    raise RoomError(500, f"this daemon's room {config.PROJECT!r} is missing from the registry")
                peers = [entry for room_id, entry in entries.items() if room_id != config.PROJECT]
                self.server.peer_statuses.start(peers)
                fresh = self.server.peer_statuses.probe(peers) if config.PROJECT == service.ID else {}   # the Steward's Active Rooms reads up now
                rooms = []
                for room_id, entry in entries.items():
                    status = (self._local_room_status(entry) if room_id == config.PROJECT
                              else dict(self.server.peer_statuses.get(room_id), **fresh.get(room_id, {})))
                    rooms.append(dict(entry, status=status))
                return self._send(200, {"current": config.PROJECT, "rooms": rooms,
                                        "steward": f"http://{local_http.HOST}:{switchboard_port.PORT}/",
                                        "steward_room": f"http://{local_http.HOST}:{service.PORT}/"})
            if path == "/api/identity":
                self._send(200, {"room_id": config.PROJECT, "boot_id": self.server.store.boot_id,
                                 "pid": os.getpid(), "code_ref": self.server.code_ref, "key_fence": keystore.fence_ok(),
                                 "secret_fence": keystore.secret_fence_ok(), "decls_path": str(config.DECLS_PATH),
                                 "models": [model_id for vendor in models.vendors()
                                            for model_id in models.vendor(vendor).profiles]})
                if self.command == "GET" and self.server.boot_marker is not None:
                    with self.server._identity_lock:
                        if not self.server._identity_logged:
                            self.server._identity_logged = True
                            self.server.boot_marker("first successful /api/identity answer")
                return
            if path == "/api/rooms/restart":
                return self._restart_receipt(q)
            if path in ("/api/steward/brief", "/api/steward/state"):
                return self._steward_export(path.rsplit("/", 1)[1])
            if path == "/api/steward/topbar":
                return self._steward_topbar(q)
            if path == "/api/steward/pushlog":
                return self._steward_pushlog(q)
            if path == "/api/push/status":
                return self._push_status(q)
            if path == "/api/state":
                counts = {}
                if self.server.room is not None:
                    try:
                        counts = self.server.room.log.desk_counts(self.server.room.arc)
                    except Exception as e:                         # noqa: BLE001: a counter never fails /api/state
                        self.server.store.set_error("desk_shadow", f"counts: {type(e).__name__}: {e}")
                state = self.server.store.state()
                state["desk_shadow"].update(counts)
                state["delivery"], state["mail"] = {}, {}      # per chair: native attempts; desired vs active mail mode
                if self.server.room is not None and self.server.room.occupancy is not None:
                    try:
                        state["delivery"] = native_watch.delivery_rows(self.server.room)
                        state["mail"] = native.mail_view(self.server.room)
                    except Exception as e:                     # noqa: BLE001: a cockpit row never fails /api/state
                        self.server.store.set_error("delivery", f"{type(e).__name__}: {e}")
                state["arcs"] = arcid.annotate(state.get("arcs"))      # each arc's project name and theme color
                state["hidden_arcs"] = arcid.annotate(state.get("hidden_arcs"))
                state["room_arc"] = config.ROOM_ARC
                state["room_id"] = config.PROJECT
                state["silence"] = silence.settings(roomconfig.current().silence_quiet_min)
                state["voice"] = voice.settings()
                modes = getattr(self.server.room, "mode", None)
                state["mode"] = modes.get() if modes is not None else None
                # P49-8: this daemon's configured review policy, a snapshot of the machine config's codex_pin taken at import ("full" with a
                # default Codex build pinned, else "limited"). It changes only on a daemon restart and says nothing about a launch's success.
                state["review_mode"] = models.review_mode()
                return self._send(200, state)
            if path == "/api/stream":
                return self._stream(q)
            m = CHAIR_RE.match(path)
            if m:
                return self._transcript(m.group(1), q)
            m = FEED_RE.match(path)
            if m:
                return self._feed(m.group(1), q)
            if path == "/events":
                return self._events()
            if path == "/api/activity":
                return self._activity(q)
            if path == "/api/layouts":
                return self._send(200, {"layouts": layout.names()})
            if path == "/api/phases":
                return self._phases()
            if path == "/api/notices":
                return self._notices(q)
            if path == "/api/codemap":                     # the selected Project's code map, schema 2
                return self._codemap(q)
            if path == "/api/projectmap":                  # the Project map's tree and git views, read from git now
                repo = self._project_repo(q)
                try:
                    out = projectmap.view(q.get("view"), repo, q.get("worktree"))
                    if q.get("view") == "diff":                 # oc#148: who a comment on this worktree would reach
                        out["chair"] = worktrees.owner(repo, q["worktree"])
                    return self._send(200, out)
                except ValueError as e:
                    raise RoomError(400, f"/api/projectmap: {e}")
            if path == "/api/conversation":
                return self._conversation(q)
            if path == "/api/huddle":
                return self._huddle_get(q)
            if path == "/api/huddle/cross":
                return self._huddle_cross_get(q)
            if path == "/api/guests":
                return self._guests_get()
            if path == "/api/remote":
                return self._remote_get(q)
            if path == "/api/keys":
                return self._send(200, {"keys": keystore.list_keys()})
            if path == "/api/desk/answered":
                return self._desk_answered(q)
            if path == "/api/lists":
                return self._lists(q)
            if path == "/api/cmds":
                return self._cmds(q)
            if path == "/api/progress":
                return self._progress(q)
            if path == "/api/directives":
                return self._directives(q)
            if path == "/api/spawns":
                if q or self.server.spawnjobs is None:
                    raise RoomError(400 if q else 503, "/api/spawns takes no query" if q else "spawning is not enabled on this daemon")
                return self._send(200, self.server.spawnjobs.report())
            if path == "/api/away":
                return self._away(q)
            if path == "/api/approvals":
                if self.server.approvals is None:
                    raise RoomError(503, "approvals are not enabled on this daemon")
                return self._send(200, dict(self.server.approvals.report(), rules_error=self.server.approvals.rules.error))
            if path == "/api/approvals/overrules":
                self._authorize()
                if set(q) - {"arc"}:
                    raise RoomError(400, "permission list accepts only arc")
                if self.server.approvals is None:
                    raise RoomError(503, "approvals are not enabled")
                arc = q.get("arc", self.server.room.arc)
                return self._send(200, self.server.approvals.overrules.rows(arc))
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path == "/mcp":
                return self._send(405, {"error": "method not allowed", "detail": "the room MCP is POST-only; "
                                        "no server-initiated stream is offered"}, extra={"Allow": "POST"})
            return self._error(404, "no such route", path)
        except RoomError as e:
            return self._error(e.status, "refused", e.detail)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:  # fail loud, with the type and message, never a blank 500
            return self._error(500, type(e).__name__, e)

    def _gate_get(self, path):
        """R5: a private GET needs the room token. The toast poller (the frame host's own process, which sends no token) may instead be
        proved to be the live frame instance, for the three toast paths only. Refused by name, before any state is read."""
        if path not in PRIVATE_GET and not (CHAIR_RE.match(path) or FEED_RE.match(path)):
            return
        if path in TOAST_GET and not self.headers.get("X-Room-Token") and self._is_frame_host():
            return
        self._authorize()

    def _is_frame_host(self):
        """Whether this connection is the live cockpit frame host process (peer.frame_host_owned), with no Origin header: the poller is
        not a page. Any failed read fails closed."""
        if self.headers.get("Origin") is not None:
            return False
        try:
            pid = peer.owner_pid(self.client_address[1], self.server.server_address[1])
            return pid is not None and peer.frame_host_owned(pid)[0]
        except Exception:                 # noqa: BLE001: the gate fails closed
            return False

    def _from_frame(self):
        """Whether this request's loopback connection is owned by a WebView2 process of the cockpit frame (room/peer.py). The terminal gates use it:
        any other caller, an ambiguous owner or a failed read is refused. The page token no longer asks (_inject_token, owner 938810)."""
        # Windows proves the peer by WebView2 process ancestry (room/peer.py); macOS proves the WebKit helper
        # is responsible to the frame that started this room. Any other caller is refused.
        try:
            pid = peer.owner_pid(self.client_address[1], self.server.server_address[1])
            if pid is None:
                return False
            return peer.frame_owned(pid)[0] if os.name == "nt" else peer.frame_owned_mac(pid, os.getppid())[0]
        except Exception:                 # the gate fails closed; the page still loads, tokenless
            return False

    def _inject_token(self, html):
        """Put a REAL <meta name="room-token"> ELEMENT in the document and return it.

        🔴 The page's placeholder lives inside an HTML COMMENT. A regex that matches it
        substitutes the token INTO the comment, where no browser ever sees it — the page then
        falls back to a localStorage copy that survives a hard reload, so every POST 403s and
        reloading cannot fix it. That was a real failure in front of the owner. `grep -c` "finds" the
        token either way, which is why this must be checked by masking comments, not by grep.

        So: comment spans are blanked (offsets preserved) before looking for a placeholder, and
        when none survives the masking, the element is injected after <head>. The web version this page is served at rides
        beside it (oc#198).
        """
        token = f'<meta name="room-token" content="{self.server.token}">'      # Owner 938810: any loopback GET of the page, no peer test
        meta = f'{token}<meta name="room-web" content="{self._web_version()}"><meta name="room-zone" content="{config.TIME_ZONE}">'   # P49-23: time.js reads the zone from here
        masked = COMMENT_RE.sub(lambda m: " " * len(m.group(0)), html)
        m = TOKEN_META_RE.search(masked)
        if m:
            return html[:m.start()] + meta + html[m.end():]
        h = HEAD_RE.search(masked)
        return html[:h.end()] + meta + html[h.end():] if h else meta + html

    def _index(self):
        index = os.path.join(str(config.WEB_DIR), "index.html")
        try:
            with open(index, "rb") as fh:
                html = fh.read().decode("utf-8", "replace")
        except OSError as e:
            page = ("<!doctype html><meta charset=utf-8><title>TSaR: no page</title>"
                    "<body style='font:14px system-ui;padding:2em'><h1>TSaR daemon is up; the page is not</h1>"
                    f"<p><code>{index}</code> could not be read ({type(e).__name__}). CC2 owns <code>web\\</code>.</p>"
                    "<p>The API answers: <a href='/api/state'>/api/state</a> · <a href='/api/stream?since=0&limit=50'>/api/stream</a>"
                    " · <a href='/events'>/events</a></p></body>")
            return self._send(503, page, "text/html; charset=utf-8")
        return self._send(200, self._inject_token(html), "text/html; charset=utf-8")

    def _notices(self, q):
        """GET /api/notices?after=<seq>: the desktop toasts the frame has not shown. Only the frame's poll counts as a
        pickup and as the heartbeat `say to=desktop` checks; a GET proves a fetch, never that the owner saw a toast."""
        extra = sorted(set(q) - {"after"})
        if extra:
            raise RoomError(400, f"/api/notices takes after only, not {extra}")
        desktop = getattr(self.server.room, "desktop", None)
        if desktop is None:
            raise RoomError(503, "the desktop notice service is absent")
        return self._send(200, {"notices": desktop.feed(self._int(q, "after", 0))})

    def _phases(self):
        """Current DB definitions and effective rulings; a broken export never changes the cards."""
        from .phases import PhaseError
        service = getattr(self.server.room, "phase_ledger", None)
        if service is None:
            raise RoomError(503, "phase import/service is absent")
        try:
            raw = service.api_bytes()
        except PhaseError as error:
            raise RoomError(error.status, str(error)) from None
        return self._send(200, raw)

    CONVERSATION_PARAMS = ("arc", "seat", "limit", "before")
    AWAY_PARAMS = ("arc", "since", "at")

    ANSWERED_PARAMS = ("arc", "limit")

    def _desk_answered(self, q):
        """GET /api/desk/answered?arc=&limit= (phase 14): the Desk's answered view, read-only (room/desk.py build_answered)."""
        extra = sorted(set(q) - set(self.ANSWERED_PARAMS))
        if extra:
            raise RoomError(400, f"/api/desk/answered takes {list(self.ANSWERED_PARAMS)}, not {extra}")
        arc = q.get("arc") or ""
        if not arc:
            raise RoomError(400, "arc is required")
        room = self.server.room
        rows, total = desk.served_answered(self.server.store, room.log if room is not None else None, arc,
                                           self._int(q, "limit", 50, 1, 200))
        return self._send(200, {"arc": arc, "total": total, "answered": rows})

    def _lists(self, q):
        """GET /api/lists?arc= (oc#177): the open lists, newest first, each item with its state. An empty arc is every arc."""
        extra = sorted(set(q) - {"arc"})
        if extra:
            raise RoomError(400, f"/api/lists takes ['arc'], not {extra}")
        arc = q.get("arc") or ""
        return self._send(200, {"arc": arc, "lists": lists.rows(lists.events_of(self.server.store), arc)})

    def _cmds(self, q):
        """GET /api/cmds?arc= (P23-80): the arc's active command batches, newest first. Read-only: no route runs or edits one."""
        extra = sorted(set(q) - {"arc"})
        if extra:
            raise RoomError(400, f"/api/cmds takes ['arc'], not {extra}")
        arc = q.get("arc") or ""
        return self._send(200, {"arc": arc, "batches": cmdtab.rows(cmdtab.events_of(self.server.store), arc)})

    def _progress(self, q):
        """GET /api/progress?arc= (P36-32): the arc's Progress card, or null. Read-only: no route sets or clears one."""
        extra = sorted(set(q) - {"arc"})
        if extra:
            raise RoomError(400, f"/api/progress takes ['arc'], not {extra}")
        arc = q.get("arc") or ""
        return self._send(200, {"arc": arc, "progress": progress.card(progress.events_of(self.server.store), arc)})

    def _directives(self, q):
        """GET /api/directives?arc= (P22-3/4): both boards for one arc and the render's size against its bound."""
        extra = sorted(set(q) - {"arc"})
        if extra or not q.get("arc"):
            raise RoomError(400, f"/api/directives takes ['arc'] and needs it, not {extra}")
        return self._send(200, directives.view(self.server.store, q["arc"], closed=True))

    def _directive_write(self):
        """POST /api/directives {arc, board, op, key?, text?, owner?} (P22-3/4): the owner's write on a board. An unhandled key is a 400
        by name; the answer is the board entry as it now stands, not a status to trust."""
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "a directive write must be a JSON object")
        arc = body.get("arc")
        if not isinstance(arc, str) or not arc or arcid.project(arc) is None:
            raise RoomError(400, f"arc must be a known arc, got {arc!r}")
        try:
            return self._send(200, directives.write(self.server.store, self.server.room.log, arc, "jake",
                                                    {k: v for k, v in body.items() if k != "arc"}))
        except directives.DirectiveError as e:
            raise RoomError(e.status, str(e)) from None

    def _away(self, q):
        """GET /api/away?arc=&since=<rowid>&at=<iso> (P13-5): what changed on the arc since that watermark, in room/away.py's
        four kinds, and the watermark to send next time. No since and at: only the watermark (a first look)."""
        extra = sorted(set(q) - set(self.AWAY_PARAMS))
        if extra:
            raise RoomError(400, f"/api/away takes {list(self.AWAY_PARAMS)}, not {extra}")
        if self.server.room is None:
            raise RoomError(503, "the since-away list reads the room log, which this daemon does not have")
        try:
            return self._send(200, away.summary(self.server.store, self.server.room.log, q.get("arc") or "",
                                                q.get("since"), q.get("at")))
        except away.Bad as e:
            raise RoomError(400, str(e))

    def _project_repo(self, q):
        arc = q.get("arc", config.ROOM_ARC)
        if not arc:
            raise RoomError(400, "arc is required")
        project = arcid.project(arc)
        repo = project.get("repo_root") if project else None
        if not repo:
            raise RoomError(404, f"no repo configured for {arc}")
        return repo

    def _codemap(self, q):
        """GET /api/codemap?arc=: the room's own project as the schema-2 code map (room/codemap_graph.py). Token-gated like the
        other private reads. Only this room's arc (empty is a 400, another arc a 404), no other key, and no root or profile
        from the caller: the repo comes from the arc's project and the profile from this room's identity and project root."""
        self._authorize()
        extra = sorted(set(q) - {"arc"})
        if extra:
            raise RoomError(400, f"/api/codemap takes arc, not {extra}")
        arc = q.get("arc", config.ROOM_ARC)
        if not arc:
            raise RoomError(400, "arc is required")
        if arc != config.ROOM_ARC:
            raise RoomError(404, f"no code map configured for {arc}")
        repo = self._project_repo(q)
        try:
            return self._send(200, codemap_graph.graph(repo, arc, codemap_graph.profile_for(repo)))
        except codemap_graph.CodemapError as e:
            raise RoomError(503, f"/api/codemap: {e}")

    def _conversation(self, q):
        """GET /api/conversation?arc=&seat=OC&limit=1..200&before=<room event id> (oc#41, oc room:17943): the owner's
        Conversation with this arc's OC holder, a page of the log's conv_index in rowid order, oldest->newest.
        -> {identity: {arc, seat, chair}, events, older_before, more}. No OC returns chair null and an empty page;
        multiple OCs are a conflict. An unknown parameter, an invalid limit, or a `before` outside the chair's
        Conversation is a 400 naming it."""
        extra = sorted(set(q) - set(self.CONVERSATION_PARAMS))
        if extra:
            raise RoomError(400, f"/api/conversation takes {list(self.CONVERSATION_PARAMS)}, not {extra}")
        arc = q.get("arc") or ""
        if not arc:
            raise RoomError(400, "arc is required")
        if roomconfig.role_key(q.get("seat")) != "OC":
            raise RoomError(400, f"seat must be OC, got {q.get('seat')!r}")
        cfg = roomconfig.current()
        holders = cfg.holders("OC", arc) if cfg is not None else ()
        if len(holders) > 1:
            raise RoomError(409, f"more than one OC seated on {arc}: {list(holders)}")
        limit = self._int(q, "limit", 50, 1, 200)
        if "before" in q and not q["before"]:
            raise RoomError(400, "before must be a room event id when given, not blank")     # oc#86: blank is not "the newest"
        if not holders:
            return self._send(200, {"identity": {"arc": arc, "seat": "OC", "chair": None}, "events": [],
                                    "older_before": None, "more": False})
        if self.server.room is None:
            raise RoomError(503, "the Conversation reads the room log, which this daemon does not have")
        try:
            events, older, more = conversation.page(self.server.room.log, arc, holders[0], limit, q.get("before"))
        except conversation.NotInConversation as e:
            raise RoomError(400, str(e))
        return self._send(200, {"identity": {"arc": arc, "seat": "OC", "chair": holders[0]}, "events": list(events),
                                "older_before": older, "more": more})

    def _huddle_get(self, q):
        """GET /api/huddle?arc=A -> {arc, members, events}: the arc's ticked chairs and the newest huddle messages, oldest
        first (huddle.PAGE_MAX). An unknown parameter or a missing arc is a 400 naming it."""
        extra = sorted(set(q) - {"arc"})
        if extra:
            raise RoomError(400, f"/api/huddle takes arc, not {extra}")
        arc = q.get("arc") or ""
        if not arc:
            raise RoomError(400, "arc is required")
        return self._send(200, {"arc": arc, "members": huddle.members(arc), "events": huddle.page(self.server.room.log, arc)})

    def _huddle_set(self):
        """POST /api/huddle {arc, members}: replace the arc's ticked chairs. A name that is not a seat, a missing key or an
        extra one is a 400 naming it. -> the echo {arc, members}, read back from what was stored."""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"arc", "members"}:
            raise RoomError(400, "/api/huddle takes exactly {arc, members}")
        try:
            huddle.set_members(body["arc"], body["members"])
        except huddle.HuddleError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"the huddle was not saved: {e}") from e
        echo = {"arc": body["arc"], "members": huddle.members(body["arc"])}
        self.server.store.publish("huddle", echo)
        return self._send(200, echo)

    def _huddle_cross(self):
        """POST /api/huddle/cross {body, rooms}: the owner's one message to the Steward OC, the ticked local seats and the one OC of each
        ticked room (huddle_cross.send). The Steward room only; any other key, a rooms list of anything but room ids, or a refusal
        by name is a 400. -> {id, local, rooms: [{room, address, state, reason?, delivery_id?}]}: queued is not delivered, and a
        room that could not be reached says why while the others still go."""
        if config.PROJECT != service.ID:
            raise RoomError(403, "/api/huddle/cross is the Steward room's; this room is not the Steward")
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"body", "rooms"}:
            raise RoomError(400, "/api/huddle/cross takes exactly {body, rooms}")
        if not isinstance(body["rooms"], list) or not all(isinstance(r, str) and registry.ID.fullmatch(r) for r in body["rooms"]):
            raise RoomError(400, "rooms must be a list of room ids")
        room = self.server.room
        try:
            return self._send(200, huddle_cross.send(room.log, self.server.store, room.arc, body["body"], body["rooms"], mcp.BODY_CAP))
        except huddle.HuddleError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"the cross-room huddle was not recorded: {e}") from e

    def _huddle_cross_get(self, q):
        """GET /api/huddle/cross?arc=A -> {arc, sends: [{id, created, local, rooms, replies}]}: the newest cross-room sends of this
        (Steward) room's arc with the replies the server itself ties to each by marker and full sender address (huddle_cross.threads),
        so the page never decides who belongs. Any other room is a 403, an unknown parameter or another arc a 400 naming it."""
        if config.PROJECT != service.ID:
            raise RoomError(403, "/api/huddle/cross is the Steward room's; this room is not the Steward")
        extra = sorted(set(q) - {"arc"})
        if extra:
            raise RoomError(400, f"/api/huddle/cross takes arc, not {extra}")
        room, arc = self.server.room, q.get("arc") or ""
        if arc != room.arc:
            raise RoomError(400, f"arc must be this room's arc ({room.arc})")
        return self._send(200, {"arc": arc, "sends": huddle_cross.threads(room.log, arc)})

    def _guests(self):
        if self.server.guests is None:
            raise RoomError(503, "guests are not enabled on this daemon")
        return self.server.guests

    def _guests_get(self):
        """GET /api/guests -> {guests: [{name, revoked, added, unread, last_seen}]}: the cockpit's list (oc#202). No token."""
        return self._send(200, {"guests": self._guests().rows()})

    def _guests_set(self):
        """POST /api/guests {op: add|revoke|invite|unseat|reseat, name}: the owner adds, revokes (for good), fetches the join prompt of,
        unseats (credential stops, name kept; P46-38) or reseats (same name, a new token) a guest (oc#202, P23-81).
        The token is written under state\\guests\\ and is never in this answer. A refused name is a 400 that says why; any other
        key is a 400 naming it. -> {guest, fingerprint}: the guest's row, read back from the registry so the echo is the stored
        state (Project Canon 0.4), the new token's fingerprint (an add's or a reseat's; null otherwise), on an add the connector entry (no token in
        it), and on an invite the join prompt (it holds no code, so it can be fetched again)."""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"op", "name"} or body["op"] not in ("add", "revoke", "invite", "unseat", "reseat") \
                or not isinstance(body["name"], str):
            raise RoomError(400, "/api/guests takes exactly {op: add|revoke|invite|unseat|reseat, name: a string}")
        guests = self._guests()
        try:
            out = {"add": guests.add, "revoke": guests.revoke, "invite": guests.invite, "reseat": guests.reseat,
                   "unseat": lambda name: guests.revoke(name, keep_name=True)}[body["op"]](body["name"])
        except guests_mod.GuestError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"the guest was not saved: {e}") from e
        row = next((r for r in guests.rows() if r["name"] == body["name"]), None)
        echo = {"guest": row, "fingerprint": (out or {}).get("fingerprint")}
        if body["op"] == "add":
            echo["connector"] = guests.connector(body["name"])        # the app-config entry for THIS room: carries its ROOM_ID
        if body["op"] == "invite":
            echo.update(prompt=out["prompt"])
        return self._send(200, echo)

    def _remote_get(self, q):
        """GET /api/remote -> {port, listening, error, devices: [{name, fingerprint, added}]}: the phone page's door and its bearers
        (P20-1). Never a digest or a token. `port` is what state\\remote\\port.json names (null: off); `listening` is the live socket."""
        if q:
            raise RoomError(400, "/api/remote takes no query")
        try:
            port = remote_mod.load_port()
        except ValueError as e:
            port = None
            self.server.store.set_error("remote_listener", str(e))
        live = getattr(self.server, "remote", None)
        return self._send(200, {"port": port, "listening": live.port if live is not None else None,
                                "error": (self.server.store.errors.get("remote_listener") or {}).get("detail"), "devices": remote_mod.Devices().rows()})

    def _remote_set(self):
        """POST /api/remote {op: add|revoke, name} (strict Origin; P20-1): mint or remove a phone's bearer. On add the answer
        is the ONE time the token exists outside the phone: {device: {name, fingerprint}, token}; the file holds only its sha256.
        The echo's device row is read back from the store (Project Canon 0.4). Any other key or op is a 400 naming it.
        {op: port, port: int|null} is the door's own setting: see _remote_port."""
        body = self._json_body()
        if isinstance(body, dict) and body.get("op") == "port":
            return self._remote_port(body)
        if not isinstance(body, dict) or set(body) != {"op", "name"} or body["op"] not in ("add", "revoke") or not isinstance(body["name"], str):
            raise RoomError(400, "/api/remote takes exactly {op: add|revoke, name: a string} or {op: port, port: a whole number or null}")
        devices = remote_mod.Devices()
        try:
            out = devices.add(body["name"]) if body["op"] == "add" else devices.revoke(body["name"])
        except remote_mod.RemoteError as e:
            raise RoomError(e.status, e.detail) from e
        except OSError as e:
            raise RoomError(500, f"the device was not saved: {e}") from e
        row = next((r for r in devices.rows() if r["name"] == body["name"]), None)
        echo = {"device": row}
        if body["op"] == "add":
            echo["token"] = out["token"]
        return self._send(200, echo)

    def _remote_port(self, body):
        """POST /api/remote {op: port, port: int|null} (strict Origin): save the phone door's port, or clear it with null. The
        answer is {port}: what state\\remote\\port.json reads back, never the request. Nothing is opened, closed or rebound here:
        the listener's socket is chosen at boot, so the new port (or off) takes effect at the room's next start."""
        if set(body) != {"op", "port"}:
            raise RoomError(400, "/api/remote {op: port} takes exactly {op, port}")
        try:
            port = remote_mod.save_port(body["port"])
        except remote_mod.RemoteError as e:
            raise RoomError(e.status, e.detail) from e
        except (OSError, ValueError) as e:
            raise RoomError(500, f"the port was not saved: {e}") from e
        return self._send(200, {"port": port})

    def _guest_gate(self):
        """The gate for a GUEST's calls: its own bearer token and X-Room-Guest, on its own route, never a chair's token
        (oc#202). One refusal for an unknown name, a wrong token and a revoked guest alike. -> the verified guest name."""
        srv = self.server
        if srv.guests is None or srv.guest_room is None:
            raise RoomError(503, "guests are not enabled on this daemon")
        origin = self.headers.get("Origin")
        if origin is not None and origin.rstrip("/") != srv.origin:
            raise RoomError(403, f"Origin {origin!r} is not {srv.origin}")
        auth = self.headers.get("Authorization") or ""
        try:
            return srv.guests.verify(self.headers.get("X-Room-Guest") or "", auth[7:] if auth.startswith("Bearer ") else "")
        except guests_mod.GuestError as e:
            raise RoomError(403, str(e)) from e

    def _guest_claim(self):
        """POST /guest/claim {guest} (P23-81): the switchboard's join call, which names the guest and nothing secret. The route takes
        no browser: any Origin header is refused, and one text answers every refusal (Guests.claim). An optional `wake` (the
        switchboard's derived address, Guests.check_wake) is shape-checked here: a malformed one is a 400. Any other key, an old
        `code` included, is a 400 naming it."""
        if self.server.guests is None:
            raise RoomError(503, "guests are not enabled on this daemon")
        if self.headers.get("Origin") is not None:
            raise RoomError(403, "this route takes no Origin header")
        body = self._json_body()
        extra = sorted(set(body) - {"guest", "wake"}) if isinstance(body, dict) else []
        if not isinstance(body, dict) or "guest" not in body or extra:
            raise RoomError(400, "/guest/claim takes guest and optionally wake" + (f" (refused: {', '.join(extra)})" if extra else ""))
        wake = body.get("wake")
        try:
            if "wake" in body:
                self.server.guests.check_wake(wake)
        except guests_mod.GuestError as e:
            raise RoomError(400, str(e)) from e
        try:
            return self._send(200, self.server.guests.claim(body["guest"], wake))
        except guests_mod.GuestError as e:
            raise RoomError(403, str(e)) from e

    def _guest_mcp(self):
        """POST /guest/mcp: JSON-RPC from a guest (oc#202). /mcp stays closed to guests."""
        srv = self.server
        name = self._guest_gate()
        msg = self._json_body()
        if isinstance(msg, list):
            out = [r for r in (mcp.handle(srv.guest_room, name, m) for m in msg) if r is not None]
            return self._send(200, out) if out else self._send(202, b"")
        resp = mcp.handle(srv.guest_room, name, msg)
        return self._send(202, b"") if resp is None else self._send(200, resp)

    def _share(self, path):
        """GET and HEAD of /share/... (P52-12): the handle in the path is the whole credential, so no room token is asked and
        the page carries none. Shares serves it, never _static."""
        if self.server.shares is None:
            return self._error(503, "unavailable", "the Code Map is not enabled on this daemon")
        status, ctype, body, headers = self.server.shares.serve(path)
        return self._send(status, body, ctype, headers)

    def _static(self, rel):
        root = os.path.realpath(str(config.WEB_DIR))
        full = os.path.realpath(os.path.join(root, rel.replace("/", os.sep)))
        if not resolve.inside(resolve.real(full), resolve.real(root)):          # the one path-relation owner (oc room:19046)
            return self._error(403, "refused", "path escapes web/")
        if not os.path.isfile(full):
            return self._error(404, "not found", full)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as fh:
            body = fh.read()
        # Every .html under /web/ gets the token too, not just `/`. Without this a pop-out panel
        # page has no token at all and has to keep one in localStorage, which outlives a restart
        # and cannot be cleared by reloading.
        if full.lower().endswith((".html", ".htm")):
            return self._send(200, self._inject_token(body.decode("utf-8", "replace")),
                              "text/html; charset=utf-8")
        return self._send(200, body, ctype)

    def _stream(self, q):
        if "id" in q:
            return self._stream_event(q)
        if "before" in q:
            return self._stream_before(q)
        since = self._int(q, "since", 0)
        limit = self._int(q, "limit", 500, 1, 5000)
        store = self.server.store
        end = store.seq                       # read BEFORE the walk: an empty page may not skip what lands during it
        events = store.events_since(since, limit, arc=q.get("arc") or None, frm=q.get("from") or None,
                                    kind=q.get("kind") or None, q=q.get("q") or None)
        cursor = events[-1]["seq"] if events else end
        return self._send(200, {"boot_id": store.boot_id, "cursor": cursor, "since": since,
                                "events": events, "more": len(events) >= limit})

    def _stream_before(self, q):
        """GET /api/stream?before=<seq>: the newest `limit` matching events below that seq, oldest first, so Messages opens
        at the newest and pages older. `cursor` is the lowest seq returned, the next page's `before`."""
        if "since" in q:
            raise RoomError(400, "/api/stream takes before or since, not both")
        before = self._int(q, "before", 0, 1)
        limit = self._int(q, "limit", 500, 1, 5000)
        store = self.server.store
        events = store.events_before(before, limit, arc=q.get("arc") or None, frm=q.get("from") or None,
                                     kind=q.get("kind") or None, q=q.get("q") or None)
        return self._send(200, {"boot_id": store.boot_id, "cursor": events[0]["seq"] if events else before,
                                "before": before, "events": events, "more": len(events) >= limit})

    def _stream_event(self, q):
        """GET /api/stream?id=room:<digits> (phase 14, oc room:123097): that one event, for the phase modal's evidence chips.
        store.get answers from memory or, for an evicted plumbing event, from SQLite, so an id older than any Stream page still resolves."""
        extra = sorted(set(q) - {"id"})
        if extra:
            raise RoomError(400, f"/api/stream?id= takes id alone, not {extra}")
        eid = q["id"]
        if not EVENT_ID_RE.fullmatch(eid):
            raise RoomError(400, f"id must be room:<digits>, got {eid!r}")
        store = self.server.store
        ev = store.get(eid)
        if ev is None:
            return self._error(404, "not found", f"no event {eid} in the room log")
        return self._send(200, {"boot_id": store.boot_id, "event": ev})

    def _resolve_chair(self, key):
        """A roster row by instance, exact session id, display name, or a session-id prefix of 8+.

        A session id is matched without regard to case: Claude's are lower-case hex, but an OpenCode session is base62
        (`ses_...ByjyZCa5hIGo`) and a caller that lower-cases one — the cockpit did — would not find its own chair."""
        rows = self.server.store.roster
        folded = key.lower()
        for pick in (lambda r: r.get("instance") == key,
                     lambda r: (r.get("session_id") or "").lower() == folded,
                     lambda r: r.get("name") == key,
                     lambda r: len(key) >= 8 and (r.get("session_id") or "").lower().startswith(folded)):
            hits = [r for r in rows if pick(r)]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise RoomError(409, f"{key!r} matches {len(hits)} roster rows; use the session id")
        raise RoomError(404, f"no roster row for {key!r}; roster has {len(rows)} rows")

    def _transcript(self, key, q):
        since = self._int(q, "since", 0)
        limit = self._int(q, "limit", 200, 1, 2000)
        row = self._resolve_chair(key)
        if (row.get("vendor") or "claude") == "opencode":
            # An ACP seat (OpenCode) has no transcript file: its turns stream over the protocol and the room keeps what
            # it said as events. Answering 200 with the reason keeps the panel from drawing a red "unreadable" for a
            # seat that is working exactly as designed.
            return self._send(200, {"cursor": since, "total": 0, "lines": [], "session_id": row.get("session_id"),
                                    "chair": row.get("chair"), "path": None,
                                    "note": "an OpenCode seat streams its conversation; there is no transcript file to read"})
        # The adapter says where its transcript is and which compactor draws it: the room chair's own, or, for a
        # seat outside the room, the adapter of the row's vendor.
        kind = self.server.adapters.get(row.get("chair")) if row.get("origin") == "room" else None
        kind = kind or BY_VENDOR.get(row.get("vendor") or "claude", ClaudeAdapter)
        path = None
        try:
            path = kind.transcript_of(row, self.server.store, self.server.room.log if self.server.room is not None else None)
            r = kind.TAILER.read(path, since, limit)
        except rollout.NotRecorded as e:
            raise RoomError(404, str(e))
        except FileNotFoundError:
            age = _spawn_age(row)
            if row.get("vendor") in (None, "claude") and age is not None and age < TRANSCRIPT_GRACE_S:
                r = {"cursor": since, "total": 0, "lines": []}      # a Claude chair writes none until its first turn: no activity yet
            else:
                raise RoomError(404, f"transcript not found: {path}")
        return self._send(200, {"cursor": r["cursor"], "total": r["total"], "session_id": row.get("session_id"),
                                "chair": row.get("chair"), "path": path, "lines": r["lines"]})

    def _activity(self, q):
        """GET /api/activity?since=<cursor>&chair=<optional> (oc room:5088): the chairs' live text, tool calls and tool
        results, oldest first, from the per-chair rings (room/activity.py). Not the log: nothing here is anyone's mail.
        Live, the same items come as SSE `activity` events on /events. A cursor from another boot_id is void."""
        if self.server.activity is None:
            raise RoomError(503, "the activity stream is not running on this daemon")
        since = self._int(q, "since", 0)
        chair = q.get("chair") or None
        if chair is not None and not roomconfig.CHAIR_ID.fullmatch(chair):
            raise RoomError(400, f"chair must be a chair name, got {chair!r}")
        return self._send(200, self.server.activity.since(since, chair))

    def _interrupt(self):
        """POST /api/chair/interrupt {chair, generation} (oc room:5088): the owner's Stop. The chair's current turn is
        interrupted through its own adapter: a Claude pane gets Esc through the shim, a Codex app-server turn/interrupt.
        Only the generation named (409 once it is not current), with the room's own Origin required, as /api/chair/keys.
        -> the adapter's echo plus the log event naming who stopped it."""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"chair", "generation"}:
            raise RoomError(400, "/api/chair/interrupt takes {chair, generation} and nothing else")
        chair, generation = body["chair"], body["generation"]
        if self.server.occupancy is None or not isinstance(chair, str):
            raise RoomError(404, f"{chair!r} is not a room chair")
        try:
            return self._send(200, self.server.occupancy.interrupt(chair, generation, by="jake"))
        except BadGeneration as e:
            raise RoomError(400, str(e))
        except (Stale, Refused) as e:
            raise RoomError(409, str(e))
        except Unsupported as e:
            raise RoomError(501, e.detail)
        except AdapterError as e:
            raise RoomError(e.status, e.detail)

    def _feed(self, chair, q):
        """GET /api/chair/<chair>/feed?cursor=: a headless chair's live screen as SSE, one `feed` event per chunk
        (room/feed.py). The event id is the cursor, so a reconnecting EventSource resumes from Last-Event-ID. Each event
        names the occupant's generation, which /api/chair/keys must echo back (cxw F1)."""
        try:
            handle = feed.pane_of(self.server.occupancy, chair)
            where, generation = handle["dir"], handle.get("generation")
            cursor = self.headers.get("Last-Event-ID") or q.get("cursor")
            feed.read(where, cursor)                   # a chair with no feed is a 404 before the stream opens
        except feed.FeedError as e:
            raise RoomError(404, str(e))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:                                # each round's first chunk (maybe empty) is also the heartbeat
                for chunk in feed.follow(where, cursor, idle_s=HEARTBEAT_S):
                    self._sse("feed", dict(chunk, generation=generation, readonly_screen=feed.readonly(handle)), chunk["cursor"])
                    cursor = chunk["cursor"]
        except feed.FeedError as e:
            self._sse("feed_error", {"detail": str(e)})
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass

    def _screen(self):
        """POST /api/chair/screen {chair, generation, cursor?}: ONE generation's pane, read-only, for the owner (oc#97). The
        feed route shows only the current occupant, so a candidate that never booted was visible to nobody (oc g60,
        room:42340). This reads the exact generation named, a candidate or predecessor included, and never falls back to
        the current occupant. No keys, no chair paths in the answer. -> one feed chunk plus the chair and generation."""
        body = self._json_body()
        if not isinstance(body, dict) or not {"chair", "generation"} <= set(body) <= {"chair", "generation", "cursor"}:
            raise RoomError(400, "/api/chair/screen takes {chair, generation, cursor?} and nothing else")
        chair, generation, cursor = body["chair"], body["generation"], body.get("cursor")
        if not isinstance(chair, str) or type(generation) is not int or not (cursor is None or isinstance(cursor, str)):
            raise RoomError(400, "/api/chair/screen: chair is a string, generation an integer, cursor a string")
        try:
            chunk = feed.read(feed.pane_at(self.server.occupancy, chair, generation)["dir"], cursor)
        except feed.FeedError as e:
            raise RoomError(404, str(e))
        return self._send(200, dict(chunk, chair=chair, generation=generation))

    def _keys(self):
        """POST /api/chair/keys {chair, generation, keys}: raw keys into a chair's pane, no Enter (answers a vendor
        dialog a headless pane shows to nobody else), and only into the generation whose feed the page shows: 409 once
        it is not current (cxw F1). Unlike every other POST, an ABSENT Origin is refused too: a browser always sends one
        on a fetch POST, a bare local client does not, and this route types into any chair (cxw F2). -> the shim's echo."""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"chair", "generation", "keys"}:
            raise RoomError(400, "/api/chair/keys takes {chair, generation, keys} and nothing else")
        try:
            return self._send(200, feed.keys(self.server.occupancy, body["chair"], body["generation"], body["keys"]))
        except BadGeneration as e:
            raise RoomError(400, str(e))
        except (Stale, Refused) as e:
            raise RoomError(409, str(e))
        except feed.FeedError as e:
            raise RoomError(404, str(e))
        except feed.ShimError as e:
            raise RoomError(502, str(e))

    # ---- the owner's terminal (orch#161, room/terminal.py): its own origin (localhost), its own token, never the room token ----
    def _terminal_ready(self):
        """Every terminal route: the Steward room only, and only under the localhost name (the cockpit lives on 127.0.0.1, a different
        origin, so cockpit script can neither read the terminal frame nor send it a credentialed request). -> the Terminals."""
        if not steward.is_steward_room():
            raise RoomError(404, "no such route")
        if (self.headers.get("Host") or "").lower() != f"localhost:{self.server.server_address[1]}":
            raise RoomError(421, "the terminal is served at localhost only")
        return self.server.terminals()

    def _terminal_refuse(self, terms, reason, detail):
        terms.refuse(reason)
        raise RoomError(403, detail)

    def _terminal_auth(self, post):
        """The terminal token, the exact localhost Origin (a POST must carry it; a GET carries none, so Sec-Fetch-Site must say same-origin), and
        a frame-owned peer. The room token is neither needed nor looked at. Cheap checks first, the process-table read last."""
        terms = self._terminal_ready()
        if not terms.check(self.headers.get("X-Terminal-Token")):
            self._terminal_refuse(terms, "token", "X-Terminal-Token missing or wrong; reload the terminal")
        own = f"http://localhost:{self.server.server_address[1]}"
        origin = self.headers.get("Origin")
        if (post and origin is None) or (origin is not None and origin.rstrip("/") != own):
            self._terminal_refuse(terms, "origin", f"the terminal needs Origin {own}")
        site = self.headers.get("Sec-Fetch-Site")
        if (not post and site is None) or site not in (None, "same-origin"):
            self._terminal_refuse(terms, "fetch-site", "the terminal answers only its own page")
        if not self._from_frame():
            self._terminal_refuse(terms, "peer", "the terminal answers only the cockpit frame")
        return terms

    def _terminal_headers(self):
        return {"Content-Security-Policy": terminal_host.csp(f"http://127.0.0.1:{self.server.server_address[1]}"), "X-Content-Type-Options": "nosniff"}

    def _terminal_page(self):
        """GET /terminal: the page, with the terminal token, to the cockpit pane's iframe only: Sec-Fetch-Dest iframe from the other site
        (a script's fetch is Dest empty and gets nothing; measured in Chromium, orch#161 probe) and a frame-owned peer."""
        terms = self._terminal_ready()
        if self.headers.get("Sec-Fetch-Dest") != "iframe" or self.headers.get("Sec-Fetch-Site") != "cross-site":
            self._terminal_refuse(terms, "page-fetch", "the terminal page loads only as the cockpit pane's frame")
        if not self._from_frame():
            self._terminal_refuse(terms, "peer", "the terminal answers only the cockpit frame")
        return self._send(200, terminal_host.PAGE.replace("{token}", terms.token), "text/html; charset=utf-8", self._terminal_headers())

    def _terminal_asset(self, name):
        self._terminal_ready()
        if name not in terminal_host.ASSETS:
            raise RoomError(404, "no such file")
        rel, ctype = terminal_host.ASSETS[name]
        try:
            with open(os.path.join(str(config.WEB_DIR), *rel.split("/")), "rb") as fh:
                body = fh.read()
        except OSError as e:
            raise RoomError(503, f"the terminal file is unreadable: {type(e).__name__}") from None
        return self._send(200, body, ctype + "; charset=utf-8" if ctype.startswith("text/") else ctype, self._terminal_headers())

    def _terminal_out(self, q):
        """GET /api/terminal/out?session=&cursor=: the output as SSE (out, beat, end), from memory. The token rides a header, so the page reads
        it with fetch, not EventSource; the chair feed's open GET is deliberately not the model."""
        terms = self._terminal_auth(post=False)
        if set(q) - {"session", "cursor"} or "session" not in q:
            raise RoomError(400, "/api/terminal/out takes session and an optional cursor")
        try:
            cursor = int(q["cursor"]) if "cursor" in q else None
        except ValueError:
            raise RoomError(400, "cursor is a non-negative integer") from None
        events = terms.follow(q["session"], cursor)
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for kind, data in events:
                self._sse(kind, data, str(data["cursor"]) if kind == "out" else None)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass

    TERMINAL_BODIES = {"open": {"cols", "rows"}, "in": {"session", "data"}, "resize": {"session", "cols", "rows"}, "close": {"session"}}

    def _terminal_post(self, path):
        """POST /api/terminal/{open,in,resize,close}: each takes exactly its keys and names an unhandled one (canon 0.4)."""
        verb = path[len("/api/terminal/"):]
        if verb not in self.TERMINAL_BODIES:
            return self._error(404, "no such route", path)
        terms = self._terminal_auth(post=True)
        body, keys = self._json_body(), self.TERMINAL_BODIES[verb]
        if not isinstance(body, dict) or set(body) != keys:
            raise RoomError(400, f"/api/terminal/{verb} takes exactly {sorted(keys)}" + (
                f"; it does not handle {sorted(map(str, set(body) - keys))}" if isinstance(body, dict) and set(body) - keys else ""))
        if verb == "open":
            return self._send(200, terms.open(body["cols"], body["rows"]))
        if verb == "in":
            return self._send(200, terms.write(body["session"], body["data"]))
        if verb == "resize":
            return self._send(200, terms.resize(body["session"], body["cols"], body["rows"]))
        return self._send(200, terms.close(body["session"]))

    def _events(self):
        store = self.server.store
        sub = store.subscribe()
        last = self.headers.get("Last-Event-ID") or ""
        replay_from = None
        if last.startswith(store.boot_id + ":"):
            try:
                replay_from = int(last.split(":", 1)[1])
            except ValueError:
                replay_from = None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self._log(200, f"sse open last_event_id={last!r}")
        try:
            missed = store.events_since(replay_from, limit=REPLAY_MAX + 1) if replay_from is not None else []
            if len(missed) > REPLAY_MAX:
                # A gap past one replay page: replaying a capped page then going live would skip the rest. Send none;
                # the client sees hello's cursor ahead of its own, and its backfill reloads state when more than a page is missed.
                replay_from, missed = None, []
            self._sse("hello", {"boot_id": store.boot_id, "cursor": store.seq,
                                "replayed_from": replay_from})
            for ev in missed:
                self._sse("append", ev, f"{store.boot_id}:{ev['seq']}")
            while True:
                try:
                    item = sub.get(timeout=HEARTBEAT_S)
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    continue
                if item is None or sub.dropped:     # dropped by the store after an overflow: close, the client resyncs
                    self.close_connection = True
                    return
                name, data = item
                eid = f"{store.boot_id}:{data['seq']}" if name == "append" else None
                self._sse(name, data, eid)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass
        finally:
            store.unsubscribe(sub)
            self._log(200, "sse closed")

    def _sse(self, name, data, eid=None):
        out = f"event: {name}\n"
        if eid:
            out += f"id: {eid}\n"
        out += "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"
        self.wfile.write(out.encode("utf-8"))
        self.wfile.flush()

    # ---- POST ----------------------------------------------------------------------------
    def _authorize(self):
        tok = self.headers.get("X-Room-Token") or ""
        # bytes, not str: compare_digest raises TypeError on a non-ASCII str, and a header arrives latin-1 decoded
        if not hmac.compare_digest(tok.encode("utf-8"), self.server.token.encode("utf-8")):
            raise RoomError(403, "X-Room-Token missing or stale; reload the page")
        origin = self.headers.get("Origin")
        if origin is not None and origin.rstrip("/") != self.server.origin:
            raise RoomError(403, f"Origin {origin!r} is not {self.server.origin}")

    def _json_body(self, cap=None):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise RoomError(400, "bad Content-Length")
        if n <= 0:
            raise RoomError(400, "empty body")
        cap = cap or config.BODY_MAX_BYTES
        if n > cap:
            raise RoomError(413, f"body over {cap // 1024} KB")
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise RoomError(400, f"body is not JSON: {e}")

    def _chair_gate(self):
        """The gate for a CHAIR's calls (/mcp, the two hooks): its own bearer token and X-Room-Chair,
        never the browser's token. Returns the verified chair."""
        srv = self.server
        if srv.room is None or srv.chairs is None:
            raise RoomError(503, "the room MCP server is not enabled on this daemon")
        origin = self.headers.get("Origin")
        if origin is not None and origin.rstrip("/") != srv.origin:
            raise RoomError(403, f"Origin {origin!r} is not {srv.origin}")
        chair = self.headers.get("X-Room-Chair") or ""
        auth = self.headers.get("Authorization") or ""
        token = auth[7:] if auth.startswith("Bearer ") else ""
        try:
            who = srv.occupancy.principal(chair, token) if srv.occupancy is not None else None
        except Stale as e:
            raise RoomError(409, str(e))       # recorded as stale_occupant_refused; never reaches a tool
        if who is None and srv.occupancy is None:
            g = srv.chairs.verify(chair, token)
            who = Principal(chair, g) if g else None
        if who is None:
            raise RoomError(403, f"chair token missing or wrong for chair {chair!r}")
        return who

    def _still(self, who):
        """R18: the chair gate again, right before a tool runs. The first gate ran before the body was read, and a stalled read lets the
        credential be revoked (or the occupant replaced) in between; the dispatch must not use that earlier answer. Refused by name,
        with the gate's own status. A tool already running is not interrupted: that window is named, not closed."""
        try:
            again = self._chair_gate()
        except RoomError as e:
            raise RoomError(e.status, f"credential no longer valid during the request: {e.detail}") from None
        if again != who:
            raise RoomError(409, f"occupant changed during the request: {who.address} generation {who.generation}")

    def _mcp(self):
        """POST /mcp: JSON-RPC from a chair. Each message is re-gated just before it is dispatched (a batch's later items too)."""
        srv = self.server
        who = self._chair_gate()
        msg = self._json_body()

        def handle(m):
            self._still(who)
            return mcp.handle(srv.room, who, m)
        if isinstance(msg, list):
            out = [r for r in (handle(m) for m in msg) if r is not None]
            return self._send(200, out) if out else self._send(202, b"")
        resp = handle(msg)
        return self._send(202, b"") if resp is None else self._send(200, resp)

    def _posttool(self):
        """POST /api/chair/posttool: a chair's PostToolUse hook asks for its nudge (nudge_contract.md v2).
        cc2's route (the nudge path is his); the gate is the shared chair gate."""
        srv = self.server
        who = self._chair_gate()
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "posttool body must be a JSON object")
        unknown = sorted(set(body) - {"session_id", "tool_name", "tool_use_id", "emitted", "response_id", "agent_id"})
        if unknown:
            raise RoomError(400, f"/api/chair/posttool does not handle {unknown}")
        # A predecessor's nudge is only its own mail (`<chair>.prev`): orders for the chair are its successor's.
        return self._send(200, srv.room.posttool(who.address, body.get("tool_use_id"), body.get("tool_name"),
                                                 generation=who.generation, session=body.get("session_id"),
                                                 emitted=body.get("emitted"), response_id=body.get("response_id"),
                                                 agent_id=body.get("agent_id")))

    def _native(self, op):
        """POST /api/chair/native/<op>: the room-receipts mod's native mail calls (room/native.py). The gate is the shared
        chair gate; the answer is the room's echo of what it recorded, and a refusal is a 4xx naming why."""
        who = self._chair_gate()
        return self._send(200, native.handle(self.server.room, op, who.address, who.generation, self._json_body()))

    def _hook_body(self, name, allowed):
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, f"{name} body must be a JSON object")
        unknown = sorted(set(body) - allowed)
        if unknown:
            raise RoomError(400, f"/api/chair/{name} does not handle {unknown}")
        return body

    def _prompt(self):
        """POST /api/chair/prompt: the UserPromptSubmit hook asks what the room's typed wake carries (room/batches.py)."""
        who = self._chair_gate()
        body = self._hook_body("prompt", {"session_id", "prompt"})
        return self._send(200, self.server.room.prompt(who.address, body.get("prompt"), generation=who.generation,
                                                       session=body.get("session_id")))

    def _stop(self):
        """POST /api/chair/turnend: the Stop hook, which fires only when a turn ends cleanly, acks the batch it carried."""
        who = self._chair_gate()
        body = self._hook_body("turnend", {"session_id", "emitted"})
        return self._send(200, self.server.room.stop(who.address, generation=who.generation, session=body.get("session_id"),
                                                     emitted=body.get("emitted")))

    def _receipt(self):
        """POST /api/chair/receipt: a chair's room-receipts mod posts a batch of usage rows (receipts.py)."""
        who = self._chair_gate()
        return self._send(200, self.server.room.receipt(who.address, self._json_body(), generation=who.generation))

    def _letter_in(self):
        """POST /api/letters/deliver: the switchboard hands this room a letter (room/letters_in.py). Its own delivery bearer, checked
        against this room's local verifier; never the browser token. Off (404) unless config.LETTERS_IN."""
        if not config.LETTERS_IN:
            self.close_connection = True                    # the body is unread
            return self._error(404, "no such route", self.path)
        auth = self.headers.get("Authorization") or ""
        if not switchboard_creds.deliver_ok(auth[7:] if auth.startswith("Bearer ") else "", config.ROOM_HOME):
            raise RoomError(403, "a delivery credential is required")
        room = self.server.room
        if room is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        return self._send(200, letters_in.take(room.log, room.store, self._json_body(), mcp.BODY_CAP))

    def _prove_chair(self):
        """POST /api/chair/prove {nonce, chair} (G81 Track D, attest.CHAIR_CALL): a chair's hook or MCP client asks this port to prove it
        holds the secret its bearer is the other half of, BEFORE the bearer is sent, on the connection the bearer then uses. The chair id
        only SELECTS; one proof per LIVE key of that chair comes back (every generation and the legacy bare key, as the chair gate accepts
        them), so no bearer is needed to pick one and the client accepts when its own is among them. An unknown, malformed or keyless chair
        is the one fixed 403. More live keys than a reply may hold is a named 409, never a cut list. No bearer, no stamp, no side effect:
        the real route still runs the whole chair gate."""
        srv = self.server
        if srv.room is None or srv.chairs is None:
            raise RoomError(503, "the room MCP server is not enabled on this daemon")
        try:
            body = self._json_body()
            nonce = attest.challenge(body, ("chair",))
        except ValueError as e:
            raise RoomError(400, str(e)) from None
        tokens = srv.chairs.live_tokens(body["chair"])
        if not tokens:
            raise RoomError(403, CHAIR_PROVE_REFUSED)
        if len(tokens) > attest.MAX_PROOFS:
            raise RoomError(409, f"that chair holds {len(tokens)} live keys; a proof reply holds at most {attest.MAX_PROOFS}, so none is given")
        return self._send(200, attest.answer_many([attest.derive(t) for t in tokens], attest.CHAIR_CALL, body["chair"], config.PROJECT,
                                                  srv.server_address[1], nonce))

    def _prove_guest(self):
        """POST /guest/prove {nonce, guest} (G81 Track D, attest.GUEST_CALL): the guest connector's proof challenge, before its token
        goes. `guest` only selects whose stored sha256 keys the proof; an unknown, malformed or revoked guest is the one fixed 403. No
        token, no last_seen stamp, no side effect."""
        srv = self.server
        if srv.guests is None or srv.guest_room is None:
            raise RoomError(503, "guests are not enabled on this daemon")
        try:
            body = self._json_body()
            nonce = attest.challenge(body, ("guest",))
        except ValueError as e:
            raise RoomError(400, str(e)) from None
        key = srv.guests.proof_key(body["guest"])
        if key is None:
            raise RoomError(403, GUEST_PROVE_REFUSED)
        return self._send(200, attest.answer(key, attest.GUEST_CALL, body["guest"], config.PROJECT, srv.server_address[1], nonce))

    def _prove(self, kind):
        """POST /api/steward/prove_call, /api/steward/prove_event and /api/letters/prove (room/attest.py, cold review R21): a sender asks this
        port to prove it holds the secret its bearer is the other half of, BEFORE the bearer is sent, on the connection the bearer then
        uses. No bearer and no side effect. The recipient and port in the proof are this room's own, never the caller's; the event
        direction (the steward room only) names a `caller` that selects only that room's own `.in` verifier. Every refusal for a missing,
        short or unknown verifier is the one fixed 403."""
        if (kind == "event" and not steward.is_steward_room()) or (kind == "letters" and not config.LETTERS_IN):
            self.close_connection = True                    # the body is unread
            return self._error(404, "no such route", self.path)
        try:
            body = self._json_body()
            nonce = attest.challenge(body, ("caller",) if kind == "event" else ())
        except ValueError as e:
            raise RoomError(400, str(e)) from None
        port = self.server.server_address[1]
        if kind == "call":
            token = switchboard_creds.read_token(config.ROOM_HOME.joinpath(*steward_link.ROOM_IN))
            direction, sender, recipient = attest.STEWARD_CALL, steward.ROOM_ID, config.PROJECT
        elif kind == "event":
            caller = body["caller"]
            try:
                known = isinstance(caller, str) and registry.ID.fullmatch(caller) and caller != steward.ROOM_ID and caller in registry.load()
            except Exception:
                known = False
            token = known and switchboard_creds.read_token(config.STATE / steward_link.LINK_DIR / f"{caller}.in") or None
            direction, sender, recipient = attest.STEWARD_EVENT, caller, steward.ROOM_ID
        else:
            token = switchboard_creds.read_token(config.ROOM_HOME.joinpath(*switchboard_creds.DELIVER_COPY))
            direction, sender, recipient = attest.LETTER_DELIVERY, "switchboard", config.PROJECT
        if token is None:
            raise RoomError(403, steward_link.REFUSED)
        return self._send(200, attest.answer(token, direction, sender, recipient, port, nonce))

    def _steward_event(self):
        """POST /api/steward/event: a linked room's event for the steward room (steward_link.take_event). Its own link bearer, matched to ONE
        room's verifier before the body is read; the steward room only, and a 404 on any other. Never the browser token."""
        if not steward_link._steward().is_steward_room():
            self.close_connection = True                    # the body is unread
            return self._error(404, "no such route", self.path)
        auth = self.headers.get("Authorization") or ""
        source = steward_link.verify_event(auth[7:] if auth.startswith("Bearer ") else "", config.STATE)
        if source is None:
            raise RoomError(403, steward_link.REFUSED)
        room = self.server.room
        if room is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        return self._send(200, steward_link.take_event(room.log, room.store, source, self._json_body()))

    def _steward_cached(self, q, route, read):
        """A Steward cockpit GET served from caches only (P38, P36-26): `read(room)` runs nothing, calls no room and sends nothing. The room token
        gates it (PRIVATE_GET) and it is the steward room's alone, a 404 on any other. It takes no query."""
        if not steward_link._steward().is_steward_room():
            return self._error(404, "no such route", self.path)
        if q:
            raise RoomError(400, f"{route} takes no query, got {sorted(q)}")
        room = self.server.room
        if room is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        return self._send(200, read(room))

    def _steward_topbar(self, q):
        """GET /api/steward/topbar (P38): the top-bar data, steward_topbar.view: the watch's last scheduled readings and the newest sample per room."""
        return self._steward_cached(q, "/api/steward/topbar", lambda room: steward_topbar.view(self.server.store, getattr(room, "watch", None)))

    def _steward_pushlog(self, q):
        """GET /api/steward/pushlog (P36-26): the all-rooms push and denial log as the Steward last read it, steward_topbar.pushlog_view. A read that
        passed the gates also stamps the page lease (`pushlog_seen`, monotonic seconds): the push collector pulls only while a page is reading."""
        def read(_):
            self.server.pushlog_seen = time.monotonic()
            return steward_topbar.pushlog_view(self.server.store)
        return self._steward_cached(q, "/api/steward/pushlog", read)

    def _push_status(self, q):
        """GET /api/push/status (P36-26 C): THIS room's own broker control view, from the push client's cache and the room's store. The room
        token gates it (PRIVATE_GET); it takes no query and makes no broker call, so it can neither renew nor decide anything."""
        if q:
            raise RoomError(400, f"/api/push/status takes no query, got {sorted(q)}")
        room = self.server.room
        client = getattr(room, "push_client", None)
        if room is None or client is None:
            raise RoomError(503, "push broker unavailable")
        from . import push_approval
        return self._send(200, push_approval.status(client, self.server.store))

    def _steward_export(self, what):
        """GET /api/steward/brief and /state, POST /api/steward/read: this room's own projection for the Steward (steward_export). The link
        gate runs before the body or any state is read; the arc is this room's, never the caller's. The call's one safe-summary record
        (receipt id and kind, never a filter or a result) goes in this room's log; `receipt.logged` says whether that write held.
        That one record also carries `ms` (this handler's entry to the finished build, scrub and fit, read before the record's own append)
        and `sections` ({section name: ms}, brief and state only; a failed section is timed too). `ms` is NOT the request's end-to-end
        duration: it leaves out the wait before this handler ran, the append and the send. A missing record means no recorded completion,
        not that the request never arrived."""
        began = steward_export.CLOCK()
        room_id = steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        if not steward_link.RECEIPT_ID.fullmatch(receipt):
            raise RoomError(400, "X-Steward-Receipt is 32 lowercase hex")
        arc, modes, ledger = config.ROOM_ARC, getattr(room, "mode", None), getattr(room, "phase_ledger", None)
        mode, label = (modes.name() if modes is not None else None), what      # get() is the {mode, source, ...} dict; the export wants the word
        sections = {}
        try:
            if what == "brief":
                data = steward_export.brief(srv.store, arc, room_id, mode, (lambda: json.loads(ledger.api_bytes())) if ledger else None,
                                            timings=sections)
            elif what == "state":
                reqs, approvals = getattr(srv, "requests", None), getattr(srv, "approvals", None)
                data = steward_export.state(srv.store, arc, mode, reqs.snapshot if reqs else None, approvals.overrules if approvals else None,
                                            timings=sections,
                                            roots={"room_id": config.PROJECT, "boot_id": srv.store.boot_id, "code_ref": srv.code_ref,
                                                   "home": str(config.ROOM_HOME), "chairs": str(config.CHAIRS_ROOT), "state": str(config.STATE)})
            else:
                body = self._json_body()
                reqs, client = getattr(srv, "requests", None), getattr(room, "push_client", None)
                from . import push_approval
                data = steward_export.read(srv.store, arc, body, git=lambda only=None: steward_git.view(config.PROJECT_DIR, only=only),
                                           control=((lambda: push_approval.status(client, srv.store)) if client is not None   # cache and store only, no broker call
                                                    else (lambda: {"state": "unavailable", "reason": "push client not running"})),
                                           approvals=lambda n: room.log.by_kind("approval", arc=arc, newest_n=n),
                                           requests=reqs.snapshot if reqs else None,
                                           threads=room.occupancy.live_thread_rows if getattr(room, "occupancy", None) else None,
                                           guests=srv.guests.view if srv.guests is not None else None)
                label = f"read:{body['kind']}"
        except ValueError as e:
            raise RoomError(400, str(e)) from None
        ms = steward_export._ms(began)                     # before the record's own append, which the number must not include
        timing = f" ms={ms}" + (" sections=" + ",".join(f"{name}={took}" for name, took in sections.items()) if sections else "")   # the log tool shows a body, not meta
        try:                                               # db.record's two steps, apart: logged means the append committed
            ev = room.log.append(frm="room", to=["room"], kind="system", arc=arc, body=f"steward {label} {receipt[:8]}{timing}",
                                 meta={"event": "steward_read", "receipt_id": receipt, "kind": label, "ms": ms, "sections": sections})
            logged = True
            db.publish(room.log, srv.store, ev)             # a failed publish stays in log.pending for db.catch_up
        except Exception:                                  # noqa: BLE001: the answer is still the truth; the sender is told the record failed
            logged = False
        return self._send(200, {"receipt": {"id": receipt, "logged": logged}, "data": data})

    def _steward_say(self):
        """POST /api/steward/say {to, body}: the Steward's message to one chair of this room, a native say from the steward room (visible
        as stew@<tag>, the Steward chair's own address, so a reply to it delivers; never the owner or the local OC). The receipt (X-Steward-Receipt) makes it once: a repeat answers the first outcome,
        a half-done one is for the sender to reconcile, a changed one is refused. The echo says logged, never read."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or srv.seating is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"to", "body"}:
            raise RoomError(400, "/api/steward/say takes exactly {to, body}" + (
                f"; it does not handle {sorted(map(str, set(body) - {'to', 'body'}))}" if isinstance(body, dict) and set(body) - {"to", "body"} else ""))
        to, text = body["to"], body["body"]
        if not (isinstance(to, str) and srv.seating.configured(to)):
            raise RoomError(400, f"{to!r} is not a chair of this room; configured: {list(srv.seating.chairs)}")
        if not isinstance(text, str) or not text.strip():
            raise RoomError(400, "body is empty")
        if len(text.encode("utf-8")) > mcp.BODY_CAP:
            raise RoomError(413, f"body is over {mcp.BODY_CAP} bytes")
        try:
            tag = registry.tag_of(service.lookup(steward_link._steward().ROOM_ID))     # the builtin's descriptor: no registry row
        except (KeyError, registry.RegistryError):
            raise RoomError(503, "the steward room will not resolve") from None
        state, first = steward_link.once(room.log, srv.store, receipt, "say", steward_link.action_sha("say", to, {"body": text}))
        if state == steward_link.SAME_DONE:
            return self._send(200, {"receipt": {"id": receipt}, "replayed": True, **first})
        if state != steward_link.NEW:
            raise RoomError(409, "this receipt id " + ("has an intent with no outcome yet; reconcile in the log, do not rerun"
                                                       if state == steward_link.PENDING else "was used for a different action"))
        try:                                               # db.record's two steps, apart: only a failed append proves nothing was logged
            ev = room.log.append(frm=f"stew@{tag}", to=[to], kind="say", arc=room.arc, body=text.strip(),
                                 meta={"event": "steward_say", "via": "steward_link", "receipt_id": receipt})
        except Exception as e:                             # noqa: BLE001: the outcome is recorded, then named to the sender
            steward_link.record_outcome(room.log, srv.store, receipt, "refused", f"not logged: {type(e).__name__}")
            raise RoomError(503, f"the say was not logged ({type(e).__name__})") from None
        detail = f"logged {ev['id']}"
        if not db.publish(room.log, srv.store, ev):          # False: it stays in log.pending for db.catch_up, never logged twice
            detail += "; the live stream was not updated"
        steward_link.record_outcome(room.log, srv.store, receipt, "ok", detail)
        return self._send(200, {"receipt": {"id": receipt}, "outcome": "ok", "detail": detail, "id": ev["id"], "to": ev["to"]})

    def _steward_seat(self):
        """POST /api/steward/seat_missing_role {role}: the Steward asks this room to start or recover the seat holding a required role
        (steward_seat.seat). Its link bearer is checked before the body or any state is read; the room's own seat and occupancy
        checks decide, and the receipt (X-Steward-Receipt) makes it once. The answer echoes the receipt id and the outcome."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or room.seats is None or room.seats.occupancy is None:      # the seat registry (seatreg.Seats), not srv.seating
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        body = self._json_body()
        keys = {"role", "fresh", "vendor", "models"}
        if not isinstance(body, dict) or "role" not in body or set(body) - keys:
            raise RoomError(400, "/api/steward/seat_missing_role takes exactly {role}, and optionally a boolean fresh, a vendor and its models" + (
                f"; it does not handle {sorted(map(str, set(body) - keys))}" if isinstance(body, dict) and set(body) - keys else ""))
        if "fresh" in body and not isinstance(body["fresh"], bool):
            raise RoomError(400, "/api/steward/seat_missing_role: fresh is true or false")
        try:
            out = steward_seat.seat(room.seats, functools.partial(steward_link.once, room.log, srv.store),
                                    functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, body["role"],
                                    fresh=body.get("fresh", False), vendor=body.get("vendor"), models=body.get("models"),
                                    reqs=getattr(srv, "requests", None))
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail) from None
        return self._send(200, {**out, "receipt": {"id": receipt}})

    def _steward_stop_oc(self):
        """POST /api/steward/stop_oc {generation}: the Steward asks this room to stop its OC seat, nothing started (steward_seat.stop_oc,
        orch#260). The link bearer is checked before the body or any state is read. No chair or role is named: the room resolves its
        one OC holder. The answer is acceptance (stopping or abandoned), never the stop's proof, and carries the receipt id."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or room.seats is None or room.seats.occupancy is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"generation"}:
            raise RoomError(400, "/api/steward/stop_oc takes exactly {generation}" + (
                f"; it does not handle {sorted(map(str, set(body) - {'generation'}))}" if isinstance(body, dict) and set(body) - {"generation"} else ""))
        try:
            out = steward_seat.stop_oc(room.seats, functools.partial(steward_link.once, room.log, srv.store),
                                       functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, body["generation"])
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail) from None
        if not out.get("repeat") and getattr(srv, "requests", None) is not None:
            srv.requests.clear_hold(out["seat"], "chair stopped")          # as the cockpit Stop does
        return self._send(200, {**out, "receipt": {"id": receipt}})

    def _steward_seat_op(self):
        """POST /api/steward/seat_op {seat, op, ...} (P37-21): the Steward starts, stops or recovers one named managed seat through the
        room's own seat lifecycle (steward_seat.act). The link bearer is checked before the body or any state is read; exact keys, any
        other refused by name; the receipt (X-Steward-Receipt) makes it once. A start or recover answers when the spawn has, a stop
        is acceptance only."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or room.seats is None or room.seats.occupancy is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        body = self._json_body()
        keys = {"seat", "op", "generation", "force", "action", "resume", "terminal", "to", "at_boot"}
        if not isinstance(body, dict) or not {"seat", "op"} <= set(body) or set(body) - keys:
            raise RoomError(400, "/api/steward/seat_op takes {seat, op} and the op's own keys" + (
                f"; it does not handle {sorted(map(str, set(body) - keys))}" if isinstance(body, dict) and set(body) - keys else ""))
        try:
            out = steward_seat.act(room.seats, functools.partial(steward_link.once, room.log, srv.store),
                                   functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, body["seat"], body["op"],
                                   **{k: v for k, v in body.items() if k not in ("seat", "op")})
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail) from None
        return self._send(200, {**out, "receipt": {"id": receipt}})

    def _steward_guest(self):
        """POST /api/steward/guest {op, name} (P46-8, steward_guest.py): the Steward adds or invites one guest of this room. The link bearer is
        checked before the body or any state is read; exact keys, any other refused by name; an add is once per receipt (X-Steward-Receipt),
        an invite is a read. There is no revoke. The answer is safe metadata and the join prompt, never a token."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or srv.guests is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"op", "name"}:
            raise RoomError(400, "/api/steward/guest takes exactly {op, name}" + (
                f"; it does not handle {sorted(map(str, set(body) - {'op', 'name'}))}" if isinstance(body, dict) and set(body) - {"op", "name"} else ""))
        if body["op"] not in steward_guest.OPS:
            raise RoomError(400, f"op is one of {list(steward_guest.OPS)}, got {body['op']!r}")
        try:
            if body["op"] == "invite":
                out = steward_guest.invite(srv.guests, body["name"])
            else:
                receipt = self.headers.get("X-Steward-Receipt") or ""
                out = steward_guest.add(srv.guests, functools.partial(steward_link.once, room.log, srv.store),
                                        functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, body["name"])
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail) from None
        return self._send(200, out)

    def _steward_overrule(self, which):
        """POST /api/steward/overrule_preview {approval} and /overrule {approval, call_sha256, finding} (steward_overrule.py, orch#262 P36-20):
        the Steward previews one OC-flagged open deny as the owner's Desk card shows it, then issues the owner's one-time, same-call overrule. The
        link bearer is checked before the body or any state is read. The issue is once per receipt (X-Steward-Receipt); the preview is a read."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or getattr(srv, "approvals", None) is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        if not steward_link.RECEIPT_ID.fullmatch(receipt):
            raise RoomError(400, "the receipt id is 32 lowercase hex")
        overrules, body = srv.approvals.overrules, self._json_body()
        if which == "overrule_preview":
            return self._send(200, {**steward_overrule.preview(overrules, room.arc, body), "receipt": {"id": receipt}})
        return self._send(200, steward_overrule.issue(overrules, functools.partial(steward_link.once, room.log, srv.store),
                                                      functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, body))

    def _steward_push(self, which):
        """POST /api/steward/push and /remote (steward_push.py): the Steward asks this room to submit a push, or to read a remote head, over this
        room's own broker credential. The link bearer is checked before the body or any state is read. A push is once per receipt
        (X-Steward-Receipt); a remote read changes nothing and answers the receipt id back."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None or getattr(room, "push_client", None) is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        body = self._json_body()
        try:
            if which == "remote":
                return self._send(200, {"receipt": {"id": receipt}, **steward_push.remote(room.push_client, body, receipt)})
            out = steward_push.push(room.push_client, config.PROJECT_DIR, functools.partial(steward_link.once, room.log, srv.store),
                                    functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, body)
        except steward_push.PushError as e:
            raise RoomError(e.status, e.detail) from None
        return self._send(200, out)

    def _steward_push_decide(self):
        """POST /api/steward/push_decide {request, action} (G137 P3, push_approval.decide): the Steward's owner click, decided by THIS room's own push
        client on its own Desk ask. The link bearer is checked before the body or any state is read. Reachable by no MCP tool and by no ENDPOINTS
        name (steward_link.decide holds the path). The answer carries this room's own room and request beside the decision, and decides nothing twice:
        the broker's first answer wins."""
        steward_link.require(self)
        room = self.server.room
        client = getattr(room, "push_client", None)
        if room is None or client is None:
            raise RoomError(503, "push broker unavailable")
        from . import push_approval
        return self._send(200, push_approval.decide(client, self.server.store, self._json_body()))

    def _push_extend(self):
        """POST /api/push/extend {hours, expires_utc} (P36-63, push_approval.extend): the owner's +4h or +24h on this room's own live grant, from the
        Room window's Push Broker card. Browser token and strict Origin (POST_ROUTES), so no chair reaches it."""
        from . import push_approval
        client = getattr(self.server.room, "push_client", None)
        return self._send(200, push_approval.extend(client, self._json_body()))

    def _push_decide(self):
        """POST /api/push/decide {room, request, action} (G137 P3): the owner's Approve or Deny on another room's waiting push request, from the Steward's
        Push Broker column. The Steward room's alone (a 404 on any other); browser token and strict Origin (POST_ROUTES), so no chair reaches it. One
        link call to that room's own decision route, never a retry; the answer is push_approval.verdict's judgment of the ROOM's echo: confirmed,
        settled, refused or unknown (a timeout or malformed echo is unknown: the page refreshes and reads the outcome)."""
        if not steward_link._steward().is_steward_room():
            return self._error(404, "no such route", self.path)
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"room", "request", "action"}:
            raise RoomError(400, "/api/push/decide takes exactly {room, request, action}" + (
                f"; it does not handle {sorted(map(str, set(body) - {'room', 'request', 'action'}))}" if isinstance(body, dict) and set(body) - {"room", "request", "action"} else ""))
        target, request, action = body["room"], body["request"], body["action"]
        if not (isinstance(target, str) and target != config.PROJECT and target in registry.load()):
            raise RoomError(404, f"unknown room {target}")
        if not (isinstance(request, str) and steward_link.RECEIPT_ID.fullmatch(request)) or action not in steward_link.DECIDE_ACTIONS:
            raise RoomError(400, "request is 32 lowercase hex and action is approve or deny")
        from . import push_approval
        try:
            status, parsed, _ = steward_link.decide(target, request, action)
        except steward_link.StewardLinkError as e:
            # a timeout or a lost reply may have acted; any other kind failed before the request left
            out = {"state": "unknown" if e.kind in ("timeout", "unreachable") else "refused", "detail": f"{e.kind}: {e}"}
        else:
            out = push_approval.verdict(status, parsed, target, request, action)
        return self._send(200, {"room": target, "request": request, "action": action, **out})

    def _steward_git(self):
        """POST /api/steward/git {op, args, expect} (steward_gitops.py): the Steward orders one git op on this room's repo, judged by the
        Steward's own rules file, never this room's rules.toml. The link bearer is checked before the body or any state is read. Once per
        receipt (X-Steward-Receipt). Each action leaves two `steward_override` rows in this room's log, intent and outcome, sharing the receipt id."""
        steward_link.require(self)
        srv, room = self.server, self.server.room
        if room is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""

        def emit(phase, meta):
            """-> whether the row was appended and published (a publish failure stays in log.pending for db.catch_up)."""
            try:
                ev = room.log.append(frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                                     body=f"STEWARD OVERRIDE: {meta['op']} {meta.get('outcome', phase)} (receipt {receipt[:8]})",
                                     meta={"event": steward_gitops.EVENT, "phase": phase, **meta})
                db.publish(room.log, srv.store, ev)
                return True
            except Exception:                  # noqa: BLE001 - the caller says the row was not logged
                return False
        try:
            out = steward_gitops.run(config.PROJECT_DIR, functools.partial(steward_link.once, room.log, srv.store),
                                     functools.partial(steward_link.record_outcome, room.log, srv.store), emit, receipt, self._json_body())
        except steward_gitops.GitOpError as e:
            raise RoomError(e.status, e.detail) from None
        return self._send(200, out)

    def _steward_recover(self):
        """POST /api/steward/recover_seat {}: a linked room asks the steward room to recover its OC seat (steward_seat.recover). The steward
        room only (404 elsewhere). The caller is the room whose `.in` verifier matches the bearer, checked before the body or any state is read."""
        if not steward_link._steward().is_steward_room():
            self.close_connection = True                    # the body is unread
            return self._error(404, "no such route", self.path)
        auth = self.headers.get("Authorization") or ""
        caller = steward_link.verify_event(auth[7:] if auth.startswith("Bearer ") else "", config.STATE)
        if caller is None:
            raise RoomError(403, steward_link.REFUSED)
        srv, room = self.server, self.server.room
        if room is None or room.seats is None or room.seats.occupancy is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        receipt = self.headers.get("X-Steward-Receipt") or ""
        body = self._json_body()
        if body != {}:
            raise RoomError(400, "/api/steward/recover_seat takes exactly {}" + (
                f"; it does not handle {sorted(map(str, body))}" if isinstance(body, dict) else ""))
        try:
            out = steward_seat.recover(room.seats, functools.partial(steward_link.once, room.log, srv.store),
                                       functools.partial(steward_link.record_outcome, room.log, srv.store), receipt, caller)
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail) from None
        return self._send(200, {**out, "receipt": {"id": receipt}})

    def _steward_oc(self):
        """POST /api/steward/oc {room}: the Steward window's card click (orch#140 S2). This, the steward room, reads that room's brief over
        the link for its OC chair and the one live session (pane key) of it, so the card can open the exact OC pane. One brief per click, never polled: each is a record in the
        target's log. The answer echoes the receipt id; anything else, or no single OC, is named, and the page falls back to the cockpit."""
        if not steward_link._steward().is_steward_room():
            raise RoomError(404, "only the steward room asks another room for its OC")
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"room"} or not isinstance(body["room"], str):
            raise RoomError(400, "/api/steward/oc takes exactly {room}" + (
                f"; it does not handle {sorted(map(str, set(body) - {'room'}))}" if isinstance(body, dict) and set(body) - {"room"} else ""))
        target = body["room"]
        if target == config.PROJECT or target not in registry.load():
            raise RoomError(404, f"unknown room {target}")
        receipt = secrets.token_hex(16)
        try:
            status, answer, _ = steward_link.call(target, "brief", receipt_id=receipt)
        except steward_link.StewardLinkError as e:
            raise RoomError(502, f"room {target}: {e.kind}: {e}") from None
        echo = answer.get("receipt") if isinstance(answer, dict) else None
        if status != 200 or not isinstance(echo, dict) or echo.get("id") != receipt:
            raise RoomError(502, f"room {target} answered {status}" + ("" if status != 200 else " without the receipt echo, so its OC is unknown"))
        oc = (answer.get("data") or {}).get("oc") if isinstance(answer.get("data"), dict) else None
        chair, pane = (oc.get("chair"), oc.get("pane")) if isinstance(oc, dict) else (None, None)
        if not (isinstance(chair, str) and chair and isinstance(pane, str) and pane):
            why = next((oc[k] for k in ("unknown", "pane_unknown") if isinstance(oc, dict) and isinstance(oc.get(k), str)), "its brief names no OC")
            raise RoomError(409, f"room {target}: {why}")      # a chair NAME can match several sessions: only the pane key opens one
        return self._send(200, {"room": target, "oc_chair": chair, "oc_pane": pane, "receipt": {"id": receipt}})

    def _approval_action(self, preview=False, dismiss=False):
        if self.server.approvals is None:
            raise RoomError(503, "approvals are not enabled")
        body = self._json_body()
        try:
            if dismiss:
                out = self.server.approvals.overrules.dismiss(body, principal="jake")
            elif preview:
                if not isinstance(body, dict) or set(body) != {"approval"}:
                    raise ValueError("preview accepts exactly one approval id")
                out = self.server.approvals.overrules.preview(body["approval"])
            else:
                out = self.server.approvals.overrules.issue(body, principal="jake")
        except ValueError as e:
            raise RoomError(400, str(e)) from e
        return self._send(200, out)

    def _watched(self, route, handler):
        """Run `handler` under the slow-request diagnostic (room/slowreq.py): one stderr block if it is still running after 30 s."""
        with self.server.slow.track(route):
            return handler()

    def _approve(self):
        """POST /api/approve: a chair's PreToolUse hook asks whether this call may run (p3 §4.2).
        Holds while an escalation waits for its answer, never past config.HOLD_MAX_S. A predecessor or candidate
        is answered here, before the ladder: its room tools pass to the room's own gate, and nothing else runs."""
        srv = self.server
        who = self._chair_gate()
        if srv.occupancy is not None:
            srv.occupancy.heard(who.address)          # oc#81: a tool starting is activity, however long it runs
        if srv.approvals is None:
            raise RoomError(503, "approvals are not enabled on this daemon")
        body = self._json_body()
        if who.role != "current":
            tool = (body or {}).get("tool_name") if isinstance(body, dict) else None
            if isinstance(tool, str) and tool.startswith("mcp__room__"):
                return self._send(200, {"decision": "allow", "rung": "lease", "reason": "ROOM: a room tool; the room's "
                                        "own gate holds the lease", "class": "lease", "rule": "lease", "ask": None})
            if who.role == "prev" and tool == "ToolSearch":     # it only loads a schema; what it finds meets the lease at its own call
                return self._send(200, {"decision": "allow", "rung": "lease", "reason": "ROOM: ToolSearch loads a schema; the "
                                        "lease gates each tool it finds", "class": "lease", "rule": "lease", "ask": None})
            v = srv.approvals.boot_door_verdict(srv.occupancy, who.chair, who.generation, body)   # a candidate's reads
            if v:
                return self._send(200, v)
            why = srv.occupancy.lease_denies(who, tool or "a tool") if srv.occupancy else "handoff lease denies it"
            return self._send(200, {"decision": "deny", "rung": "lease", "reason": f"ROOM: {why}", "class": "lease",
                                    "rule": "lease", "ask": None})
        try:
            return self._send(200, srv.approvals.decide(who.chair, body, generation=who.generation))
        except ApprovalError as e:
            raise RoomError(400, str(e))

    def _spawn(self):
        """POST /api/chair/spawn {chair, resume?: true, terminal?: true}: the owner's click. -> 202 {accepted, chair, verb}.
        The daemon mints the chair's token and hands it to the chair's adapter; the page never sees it.
        A bad body is 400 here, at once. Everything after (a refusal before launch, a launch that failed) is the job's one
        spawn_result event (oc#242, _admit); a chair already starting is 409 with its running id. A chair is headless by
        default (oc#16 b2); `terminal: true` gives THIS spawn a WT pane, for diagnosis, and nothing remembers it."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "spawn body must be a JSON object")
        unknown = sorted(set(body) - {"chair", "resume", "terminal"})
        if unknown:
            raise RoomError(400, f"/api/chair/spawn does not handle {unknown}; it accepts ['chair', 'resume', 'terminal']")
        chair, resume, terminal = body.get("chair"), body.get("resume", False), body.get("terminal", False)
        if not isinstance(terminal, bool):
            raise RoomError(400, f"terminal must be true or false, got {terminal!r}")
        if srv.seating is None or srv.chairs is None or srv.occupancy is None or srv.spawnjobs is None:
            raise RoomError(503, "spawning is not enabled on this daemon")
        if not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(400, f"{chair!r} is not a room chair; configured: {list(srv.seating.chairs)}")
        if not isinstance(resume, bool):
            raise RoomError(400, f"resume must be true or false, got {resume!r}")
        # The occupancy mints this generation's token and hands it only to the chair's adapter: into a pane's MCP
        # config and hook env, or an app-server's environment. Never argv, never the page.
        return self._admit(chair, "resume" if resume else "spawn",
                           lambda: srv.occupancy.spawn(chair, srv.origin, resume=resume, terminal=terminal))

    def _admit(self, chair, verb, call):
        """oc#242: the body has passed its own checks, so the work is ADMITTED: 202 {accepted: id} at once, and `call()` runs
        on a worker (room/spawnjobs.py). Whatever it raises, a refusal included, is the ONE terminal spawn_result event
        (ok: false, with status, error and detail); no error's class is read off how fast it came. A chair already
        starting answers 409 with the running id, so a reloaded page attaches to it instead of making a second pane."""
        srv = self.server

        def work():
            try:
                echo = call()
            except AdapterError as e:
                if e.echo:
                    srv.seating.record(dict(e.echo, pid=None))
                raise spawnjobs.JobFailed(e.status, "refused" if e.status == 400 else "spawn failed", e.detail, e.echo)
            except BadGeneration as e:
                raise spawnjobs.JobFailed(400, "refused", str(e))
            except (Refused, Stale) as e:
                raise spawnjobs.JobFailed(409, "refused", str(e))
            self._declare(echo)
            return echo
        jid, running = srv.spawnjobs.start(chair, verb, work)
        if running:
            return self._send(409, {"error": "already starting", "id": jid, "chair": chair})
        return self._send(202, {"accepted": jid, "chair": chair, "verb": verb})

    def _declare(self, echo):
        """Slice 6: declare the chair to the librarian, in the background. Its session id is known here (spawn
        passes --session-id), and a librarian that is slow or down must not delay the owner's click or fail a pane that
        is already up: the failure lands in errors["librarian"]."""
        srv = self.server
        if srv.declare is not None:
            threading.Thread(target=srv.declare, args=(echo,), name="declare-chair", daemon=True).start()

    def _seated(self, echo):
        self._declare(echo)
        return self._send(200, echo)

    def _migrate(self, verb):
        """POST /api/chair/migrate/start {chair, capabilities} and /abort {chair}: a seat's cutover into its room chair
        (oc `_396`), on the browser token. A refusal is 409 naming every reason."""
        srv = self.server
        body = self._json_body()
        keys = {"chair", "capabilities"} if verb == "start" else {"chair"}
        if not isinstance(body, dict) or sorted(set(body) - keys):
            raise RoomError(400, f"migrate/{verb} accepts {sorted(keys)}")
        chair = body.get("chair")
        if srv.occupancy is None or not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(400, f"{chair!r} is not a room chair")
        m = migrate.Migrations(srv.occupancy, srv.seating, srv.room, srv.approvals)
        try:
            out = m.start(chair, body.get("capabilities")) if verb == "start" else m.abort(chair)
        except migrate.MigrationError as e:
            raise RoomError(409, str(e))
        return self._send(200, out)

    def _handoff(self, cancel=False):
        """POST /api/chair/handoff {chair, doc} and /api/chair/handoff/cancel {chair}: the owner's (or OC's, through
        the cockpit token) warm handoff, W1. It files the chair's handoff REQUEST (requests.Requests, oc#45), the one
        path every handoff takes: -> {request, state}; the request starts the successor when the chair is idle. A
        refusal is 409 naming why (a conflict names the request that stands), with the predecessor still current.
        Cancel withdraws a request not yet started; with none, it stops a starting candidate or closes a lease."""
        srv = self.server
        body = self._json_body()
        keys = {"chair"} if cancel else {"chair", "doc"}
        if not isinstance(body, dict) or sorted(set(body) - keys):
            raise RoomError(400, f"handoff{'/cancel' if cancel else ''} accepts {sorted(keys)}")
        chair = body.get("chair")
        reqs = getattr(srv, "requests", None)
        if srv.occupancy is None or reqs is None or not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(400, f"{chair!r} is not a room chair")
        try:
            if cancel:
                out = reqs.cancel(chair) or srv.occupancy.cancel(chair)
            else:
                out = reqs.file(chair, "cockpit", body.get("doc"))
        except requests.Conflict as e:
            return self._send(409, {"error": "handoff refused", "detail": str(e), "request": e.request})
        except (Refused, requests.Refused) as e:
            raise RoomError(409, str(e))
        return self._send(200, out)

    def _handoff_hold(self):
        """The owner's time-bounded override for the current Claude OC generation (strict browser Origin)."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict) or set(body) - {"chair", "until_turn", "until_pct", "clear"}:
            raise RoomError(400, "handoff hold accepts chair and one target; or chair and clear")
        chair = body.get("chair")
        reqs = getattr(srv, "requests", None)
        if reqs is None or not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(404, f"{chair!r} is not a room chair")
        if chair not in roomconfig.current().holders("OC"):
            raise RoomError(409, "hold not supported for this chair in v1")
        if body.get("clear") is True and set(body) == {"chair", "clear"}:
            old = reqs.clear_hold(chair)
            return self._send(200, {"chair": chair, "cleared": bool(old)})
        if body.get("clear") is not None or ("until_turn" in body) == ("until_pct" in body):
            raise RoomError(400, "set exactly one of until_turn or until_pct; clear takes chair and clear:true")
        try:
            out = reqs.set_hold(chair, until_turn=body.get("until_turn"), until_pct=body.get("until_pct"),
                                expires_at=reqs.clock() + 24 * 3600)
        except requests.Refused as e:
            raise RoomError(409, str(e))
        return self._send(200, out)

    def _target(self):
        """POST /api/chair/target {chair, vendor, models} | {chair, clear: true} (oc#264): the owner's pending pick for the next OC,
        kept until a handoff promotes it. The same body again is the retry. Strict browser Origin."""
        srv = self.server
        body = self._json_body()
        reqs, seats = getattr(srv, "requests", None), getattr(srv.room, "seats", None)
        if not isinstance(body, dict) or "chair" not in body or reqs is None or seats is None:
            raise RoomError(400, "/api/chair/target takes {chair, vendor, models} or {chair, clear: true}")
        chair = body["chair"]
        if not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(404, f"{chair!r} is not a room chair")
        if chair not in roomconfig.current().holders("OC", "*"):
            raise RoomError(409, f"{chair} is not an OC seat: only the OC is replaced this way")
        if set(body) == {"chair", "clear"} and body["clear"] is True:
            if any(r.get("target") for r in reqs.open_for(chair)):
                raise RoomError(409, f"{chair} has a handoff open that carries the pick: cancel it first")
            return self._send(200, {"chair": chair, "cleared": reqs.clear_target(chair, "cancelled by the owner") is not None})
        if srv.occupancy is None or srv.occupancy.ref(chair) is None:
            raise RoomError(409, f"{chair} has no live occupant to hand off; use Switch")
        try:
            launch = roomconfig.chair_row(seats.target_chair(chair, {k: v for k, v in body.items() if k != "chair"}))
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail)
        return self._send(200, {"chair": chair, "target": reqs.set_target(chair, launch["vendor"], launch["models"], launch, by="jake")})

    def _seat_name(self):
        """POST /api/seat/name {session_id, name}: the owner's display name for a seat (oc _870), display only; it never
        changes instance, routing, declarations or the vendor's name. Browser token and the room's own Origin. An empty
        name clears it. -> {session_id, display_name}. Bad name or extra key 400; a session not in the roster 404."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/seat/name takes a JSON object {session_id, name}")
        extra = sorted(set(body) - {"session_id", "name"})
        if extra:
            raise RoomError(400, f"/api/seat/name does not handle {extra}; it takes session_id and name")
        sid, name = body.get("session_id"), body.get("name")
        if not isinstance(sid, str) or not sid:
            raise RoomError(400, "session_id must be a roster row's session_id")
        with srv.store.lock:
            row = next((r for r in srv.store.roster if r.get("session_id") == sid), None)
        if row is None:
            raise RoomError(404, f"no roster row has session_id {sid!r}")
        try:                                    # a room chair's name is kept per chair (P28-7), any other row's per session
            stored = names.set_name(sid, name, chair=row.get("chair") if row.get("origin") == "room" else None)
        except names.NameError_ as e:
            raise RoomError(400, str(e))
        return self._send(200, {"session_id": sid, "display_name": stored})

    def _chair_title(self):
        """POST /api/chair/title {chair, title} (oc room:5029): the owner's title for a chair, per chair so it outlives a
        handoff. Browser token and the room's own Origin. Trimmed, at most 120 characters (longer is refused, never
        cut); "" or blank clears it. -> {chair, title}, the value stored, which the page renders. An extra key or a bad
        title is 400 by name; a chair that is neither configured nor in the roster is 404. Each change is logged."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/chair/title takes a JSON object {chair, title}")
        extra = sorted(set(body) - {"chair", "title"})
        if extra:
            raise RoomError(400, f"/api/chair/title does not handle {extra}; it takes chair and title")
        if "title" not in body:
            raise RoomError(400, "/api/chair/title needs title (\"\" clears it)")
        chair = body.get("chair")
        with srv.store.lock:
            seen = any(r.get("chair") == chair for r in srv.store.roster)
        if not isinstance(chair, str) or not (seen or (srv.seating is not None and srv.seating.configured(chair))):
            raise RoomError(404, f"{chair!r} is not a chair in the room")
        try:
            stored = titles.set_title(chair, body["title"])
        except titles.TitleError as e:
            raise RoomError(400, str(e))
        if srv.room is not None:
            titles.record(srv.room.log, srv.store, srv.room.arc, "jake", chair, stored)
        return self._send(200, {"chair": chair, "title": stored})

    def _seat(self):
        """POST /api/seat {op: add|remove|roles|models|remote_control|permission, ...}: the owner's seat change (oc#50), browser token and the room's own Origin,
        so the principal is the owner and may do anything the room allows. -> the registry's echo, which is live at once.
        A refusal carries seatreg's status and names why; nothing changed."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/seat takes a JSON object {op, name, ...}")
        seats = getattr(srv.room, "seats", None)
        if seats is None:
            raise RoomError(503, "seat changes are not enabled on this daemon")
        try:
            return self._send(200, seats.apply(seatreg.JAKE, body.get("op"),
                                               {k: v for k, v in body.items() if k != "op"}))
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail)

    def _role_limits(self):
        """POST /api/roles/limits {role, seam, handoff, hard}: the owner's live edit of one role's limits (oc#182), browser
        token and the room's own Origin. -> the registry's echo, live at once. A refusal names why; nothing changed."""
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/roles/limits takes a JSON object {role, seam, handoff, hard}")
        extra = sorted(set(body) - {"role", *roomconfig.LIMIT_KEYS})
        if extra:
            raise RoomError(400, f"/api/roles/limits does not handle {extra}; role identity and authority belong in roles.toml")
        seats = getattr(self.server.room, "seats", None)
        if seats is None:
            raise RoomError(503, "role limits are not editable on this daemon")
        try:
            return self._send(200, seats.set_limits(seatreg.JAKE, body.get("role"),
                                                    {k: v for k, v in body.items() if k != "role"}))
        except seatreg.SeatError as e:
            raise RoomError(e.status, e.detail)

    def _stop_chair(self):
        """POST /api/chair/stop {chair, generation}: release a room chair (oc _801), browser token. Only the generation
        named and only the process the room recorded for it; an unknown chair is 404, and an empty chair, an open handoff
        or a stale generation is 409 with nothing stopped. -> {"stopping": generation}; the stop's proof lands in the
        log as occupant_stop_result."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"chair", "generation"}:
            raise RoomError(400, "/api/chair/stop takes {chair, generation} and nothing else")
        chair, generation = body["chair"], body["generation"]
        if srv.occupancy is None or not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(404, f"{chair!r} is not a room chair")
        try:
            out = srv.occupancy.stop(chair, generation)
            if getattr(srv, "requests", None) is not None:
                srv.requests.clear_hold(chair, "chair stopped")
            return self._send(200, out)
        except BadGeneration as e:
            raise RoomError(400, str(e))
        except (Refused, Stale) as e:
            raise RoomError(409, str(e))

    def _recover(self):
        """POST /api/chair/recover {chair, generation, action}: the owner's Resume or Start fresh for a dead seat (oc#218), browser
        token. `generation` is the one the roster showed; the room releases that occupant only on proof its process is gone
        (Occupancy.recover_dead), then starts the chair. Unknown chair 404; a stale generation, a seat not proven dead or a
        handoff open is a 409 spawn_result with nothing touched; a start that fails after the release is the spawn's own
        answer and leaves the chair vacant. -> 202 {accepted, chair, verb} (oc#242): only the body and the chair are checked
        here; the rest is the job's one terminal event, as for /api/chair/spawn."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"chair", "generation", "action"}:
            raise RoomError(400, "/api/chair/recover takes {chair, generation, action} and nothing else")
        chair, generation, action = body["chair"], body["generation"], body["action"]
        if action not in ("fresh", "resume"):
            raise RoomError(400, f"action must be fresh or resume, got {action!r}")
        if type(generation) is not int:
            raise RoomError(400, f"generation must be an integer, got {generation!r}")
        if srv.occupancy is None or srv.spawnjobs is None:
            raise RoomError(503, "spawning is not enabled on this daemon")
        if not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(404, f"{chair!r} is not a room chair")
        return self._admit(chair, action, lambda: srv.occupancy.recover(chair, generation, action, srv.origin))

    # ---- saved layouts (p4 §6.4, Phase 4 row 5): the owner's click, never the daemon at start (oc `_340`) ----
    def _lane_t(self):
        """Each room chair a WT pane hosts -> the handle the room holds for its current occupant."""
        srv = self.server
        if srv.occupancy is None:
            return {}
        refs = {c: srv.occupancy.ref(c) for c, a in (srv.adapters or {}).items() if a.lane == "T"}
        return {c: r.handle for c, r in refs.items() if r is not None and r.handle is not None}

    def _layout(self, verb):
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"name"} or not isinstance(body["name"], str):
            raise RoomError(400, f"/api/layout/{verb} takes {{name}} and nothing else")
        if self.server.room is None:
            raise RoomError(503, "the room is not enabled on this daemon, and a layout is recorded in its log")
        try:
            if verb == "save":
                name = (arcid.load().get(self.server.room.arc) or {}).get("project_name")   # the main window's title
                out = layout.save(body["name"], self._lane_t(), project_name=name)
            else:
                out = layout.restore(body["name"], self._lane_t(), self._resume_into, self.server.origin)
        except layout.LayoutError as e:
            raise RoomError(404 if str(e).startswith("no saved layout") else 400, str(e))
        ev = layout.record(self.server.room.log, self.server.store, self.server.room.arc, verb, out)
        return self._send(200, dict(out, event=ev["id"]))

    def _resume_into(self, chair, window):
        """Restore's `resume`: the occupancy's own resume (it keeps the generation and records the spawn), into
        the WT window the layout saved the chair in. -> the handle the room now holds for it."""
        srv = self.server
        echo = srv.occupancy.spawn(chair, srv.origin, resume=True, window=window)
        return spawnmod.handle_of(echo)

    def _arc_identity(self):
        """Update a Project's identity and paths. Omitted fields keep their stored values."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/arc/identity takes a JSON object {arc, project_name?, theme_color?, "
                                  "repo_root?, canon_foundation?}")
        extra = sorted(set(body) - {"arc", *arcid.FIELDS})
        if extra:
            raise RoomError(400, f"/api/arc/identity does not handle {extra}; it takes arc and {list(arcid.FIELDS)}")
        arc = body.get("arc")
        state = srv.store.state()          # cxqc#11: a hidden arc is still an arc, and its identity stays editable
        known = any(isinstance(a, dict) and a.get("arc") == arc for a in (*state["arcs"], *state["hidden_arcs"]))
        if not isinstance(arc, str) or not known:
            raise RoomError(404, f"no arc {arc!r} in /api/state")
        try:
            out = arcid.set_identity(arc, **{f: body[f] for f in arcid.FIELDS if f in body})
        except arcid.IdentityError as e:
            raise RoomError(400, str(e))
        return self._send(200, {"arc": arc, "configured": arc == config.ROOM_ARC or arc in arcid.load(),
                                **{f: out.get(f) for f in
                                   ("project_name", "theme_color", "repo_root", "canon_foundation")}})

    def _arc_visibility(self):
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/arc/visibility takes {arc, hidden}")
        extra = sorted(set(body) - {"arc", "hidden"})
        if extra:
            raise RoomError(400, f"/api/arc/visibility does not handle {extra}; it takes arc and hidden")
        if set(body) != {"arc", "hidden"}:
            raise RoomError(400, "/api/arc/visibility requires arc and hidden")
        arc, hidden = body["arc"], body["hidden"]
        if not isinstance(arc, str) or not isinstance(hidden, bool):
            raise RoomError(400, "arc must be a string and hidden must be true or false")
        state = self.server.store.state()
        if arc not in {row["arc"] for row in (*state["arcs"], *state["hidden_arcs"])}:
            raise RoomError(404, f"no arc {arc!r} in /api/state")
        if hidden and arc == config.ROOM_ARC:
            raise RoomError(409, f"{arc} is the room's own arc and cannot be hidden")
        if hidden:
            chairs = [name for name, chair in roomconfig.current().chairs.items()
                      if (chair.arc or config.ROOM_ARC) == arc]
            if chairs:
                raise RoomError(409, f"{arc} has live chairs {sorted(chairs)}; remove them before hiding it")
        try:
            hidden_arcs.set_hidden(arc, hidden)
        except OSError as e:
            raise RoomError(500, f"{arc} visibility was not saved: {e}") from e
        self.server.store.publish("arcs", {"arc": arc, "hidden": hidden})
        return self._send(200, {"arc": arc, "hidden": hidden,
                                "retained": "Relay files and room history remain unchanged."})

    def _silence(self):
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/silence takes {minutes, enabled}")
        extra = sorted(set(body) - {"minutes", "enabled"})
        if extra:
            raise RoomError(400, f"/api/silence does not handle {extra}; it takes minutes and enabled")
        if set(body) != {"minutes", "enabled"}:
            raise RoomError(400, "/api/silence requires minutes and enabled")
        try:
            silence.save(body["minutes"], body["enabled"])
        except ValueError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"the silence setting was not saved: {e}") from e
        echo = silence.settings(roomconfig.current().silence_quiet_min)
        self.server.store.publish("silence", echo)
        return self._send(200, echo)

    def _voice(self):
        """POST /api/voice {voice} (P40-1): how this room's OC writes to the owner. -> the stored setting read back, plus `notice`: the
        seated OC told once when the voice CHANGED, or why not. A notice that fails leaves the saved choice standing."""
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/voice takes {voice}")
        extra = sorted(set(body) - {"voice"})
        if extra:
            raise RoomError(400, f"/api/voice does not handle {extra}; it takes voice")
        if "voice" not in body:
            raise RoomError(400, "/api/voice requires voice")
        before = voice.settings()["voice"]
        try:
            voice.save(body["voice"])
        except ValueError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"the voice setting was not saved: {e}") from e
        echo = voice.settings()
        if echo["voice"] == before:
            notice = {"told": None, "why": "the voice did not change"}
        else:
            try:
                notice = voice.tell_oc(self.server.store, self.server.room.log, config.ROOM_ARC, echo["voice"])
            except Exception as e:                     # noqa: BLE001: the choice is saved; the notice failure is named, not raised
                notice = {"told": None, "why": f"the OC could not be told ({type(e).__name__}: {e}); it gets this voice at boot"}
        return self._send(200, {**echo, "notice": notice})

    def _mode(self):
        """POST /api/mode {mode}: the owner's slider (P11-5). -> the stored mode, read back from state/mode.json (canon 0.4)."""
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"mode"}:
            raise RoomError(400, "/api/mode takes exactly {mode: live|away|dormant}")
        modes = getattr(self.server.room, "mode", None)
        if modes is None:
            raise RoomError(503, "the room's mode is not running on this daemon")
        try:
            return self._send(200, modes.set(body["mode"], "jake"))
        except ValueError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"the mode was not saved: {e}") from e

    def _project_create(self):
        """Create a Project record for an immutable arc id; unknown fields and bad values are named."""
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "/api/project takes a JSON object {arc, project_name, theme_color?, repo_root?, "
                                  "canon_foundation?}")
        fields = {"arc", "project_name", "theme_color", "repo_root", "canon_foundation"}
        extra = sorted(set(body) - fields)
        if extra:
            raise RoomError(400, f"/api/project does not handle {extra}; it takes {sorted(fields)}")
        if "arc" not in body or "project_name" not in body:
            raise RoomError(400, "/api/project requires arc and project_name")
        try:
            project = arcid.create(**body)
        except arcid.IdentityError as e:
            raise RoomError(400, str(e))
        return self._send(200, dict(project, arc=body["arc"]))

    @staticmethod
    def _registry_write_moved(route, moved=None):
        """P21-2: with the fleet marker present, refuse a registry or lifecycle write by name before the body is read or anything
        is touched. The cockpit shows this text (`refused: ...`), so it names the replacement. A caller that already took the
        marker's snapshot passes it, so one request never reads the marker twice."""
        if config.registry_writes_moved() if moved is None else moved:
            raise RoomError(403, f"{route} moved to the switchboard, the registry's one writer (machine credential); "
                                 "this room no longer writes the registry")

    def _rooms_create(self):
        self._registry_write_moved("/api/rooms/create")
        body = self._json_body()
        fields = {"display_name", "project_dir", "canon_foundation", "arc"}
        if not isinstance(body, dict) or not {"display_name", "project_dir"} <= set(body) or set(body) - fields:
            raise RoomError(400, "/api/rooms/create takes display_name, project_dir and optional canon_foundation and arc")
        try:
            entry = registry.create(**body)
        except ValueError as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"room registry was not written: {e}") from e
        task_error = None
        try:
            room_tasks.ensure_task(entry["id"])
        except Exception as e:  # the registry write already landed; report that partial result
            task_error = f"{type(e).__name__}: {e}"
        return self._send(200, {"room": entry, "task_error": task_error})

    def _rooms_configure(self):
        """Configure this daemon's room; another room is changed from its own cockpit."""
        body = self._json_body()
        fields = {"id", "display_name", "theme_color", "canon_foundation"}
        if not isinstance(body, dict) or set(body) != fields:
            raise RoomError(400, f"/api/rooms/configure takes {sorted(fields)}")
        if body["id"] != config.PROJECT:
            raise RoomError(403, "open that room to configure it through its own daemon")
        try:
            name, foundation = registry.preflight_configure(body["id"], body["display_name"],
                                                             body["canon_foundation"])
            moved = config.registry_writes_moved()         # the one snapshot for this request
            if moved:
                # The registry half (name, canon foundation) is the switchboard's; the arc identity (theme) stays this room's,
                # so an unchanged name and foundation still saves a theme, and a changed one is refused before anything is written.
                stored = registry.get(body["id"])
                def folder(p):                                  # one folder's spelling is not a change
                    return os.path.normcase(os.path.realpath(p)) if p else None
                if (name, folder(foundation)) != (stored["display_name"], folder(stored.get("canon_foundation"))):
                    self._registry_write_moved("/api/rooms/configure (name and canon foundation)", moved)
            identity = arcid.set_identity(config.ROOM_ARC, project_name=arcid.KEEP if moved else name,
                                          theme_color=body["theme_color"])
            entry = registry.get(body["id"]) if moved else registry.configure(body["id"], name, foundation)
        except (ValueError, arcid.IdentityError) as e:
            raise RoomError(400, str(e)) from e
        except OSError as e:
            raise RoomError(500, f"room configuration was not fully saved: {e}") from e
        return self._send(200, {"room": entry, "identity": identity,
                                "canon_effect": "next ignition", "name_theme_effect": "live"})

    def _room_status(self, room_id):
        if room_id == config.PROJECT:
            return self._local_room_status(service.lookup(room_id))
        return self.server.peer_statuses.get(room_id)

    def _local_room_status(self, entry):
        return {"id": entry["id"], "port": entry["port"], "up": True, "occupied": True,
                "pid": os.getpid(), "task_state": None, "error": None,
                "observed_at": _status_time(time.time()), "age": 0}

    def _rooms_hide(self):
        self._registry_write_moved("/api/rooms/hide")
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"id", "hidden"} or not isinstance(body.get("id"), str):
            raise RoomError(400, "/api/rooms/hide takes ['hidden', 'id']")
        entry = registry.load().get(body["id"])
        if entry is None:
            raise RoomError(404, f"unknown room {body['id']}")
        if not isinstance(body["hidden"], bool):
            raise RoomError(400, "hidden must be true or false")
        entry = registry.set_hidden(body["id"], body["hidden"])
        return self._send(200, {"room": dict(entry, status=self._room_status(body["id"]))})

    def _rooms_unregister(self):
        """orch#144 S3: the old room-token unregister is gone. The switchboard's machine route is the registry's one writer and the
        Steward's room_lifecycle unregister reaches the same core, so this route refuses by name, whatever the fleet marker says, and
        reads no body and touches no registry, task or link."""
        raise RoomError(403, "/api/rooms/unregister moved to the switchboard, the registry's one writer (machine credential), and to "
                             "the Steward's room_lifecycle unregister; this room no longer writes the registry")

    def _restart_receipt(self, q):
        """GET /api/rooms/restart?id=: {receipt, live}. The receipt is the helper's durable record of the room's latest
        restart; live is what answers on the room's port now, read here so a page never needs a cross-origin fetch."""
        entry = registry.load().get(q.get("id") or "")
        if entry is None:
            raise RoomError(404, f"unknown room {q.get('id')!r}")
        live = None
        if entry["id"] == config.PROJECT:
            live = {"room_id": entry["id"], "boot_id": self.server.store.boot_id}
        else:
            try:
                identity = local_http.identity(entry["port"])
                if identity is not None:
                    live = {"room_id": identity.get("room_id"), "boot_id": identity.get("boot_id")}
            except (OSError, ValueError, AttributeError):
                pass                                          # the room is not answering: the page reads live as null
        return self._send(200, {"receipt": room_tasks.read_receipt(entry["id"]), "live": live})

    def _rooms_lifecycle(self, action):
        self._registry_write_moved(f"/api/rooms/{action}")
        body = self._json_body()
        if not isinstance(body, dict) or set(body) != {"id"} or not isinstance(body.get("id"), str):
            raise RoomError(400, f"/api/rooms/{action} takes ['id']")
        entry = registry.load().get(body["id"])
        if entry is None:
            raise RoomError(404, f"unknown room {body['id']}")
        if action == "restart":
            try:
                launched = room_tasks.launch_restart(body["id"])
            except (ValueError, RuntimeError) as e:
                raise RoomError(409, str(e)) from e
            except OSError as e:
                raise RoomError(500, str(e)) from e
            self._send(202, {"restarting": True, "op_id": launched["op_id"], "room": entry})
            self.wfile.flush()
            return
        try:
            with room_tasks.exclusive(body["id"]):
                status = getattr(room_tasks, action)(body["id"])
        except (ValueError, RuntimeError) as e:
            raise RoomError(409, str(e)) from e
        except OSError as e:
            raise RoomError(500, str(e)) from e
        self.server.peer_statuses.set(body["id"], status)
        return self._send(200, {"room": dict(entry, status=self.server.peer_statuses.get(body["id"]))})

    def _attachment(self, q):
        """POST /api/attachment?name=<file name> with the file's raw bytes as the body (oc room:5179): the owner's paste or
        drop, saved by the room (room/attachments.py) under a path a chair can Read. Browser token and the room's own
        Origin. -> {id, path, name, type, bytes}; the message then names the id in /api/say `attachments`. 400 for a kind
        the room does not take, 413 over the cap, both by name."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise RoomError(400, "bad Content-Length")
        if n > attachments.MAX_BYTES:
            raise RoomError(413, f"attachment is {n} bytes, over the {attachments.MAX_BYTES // (1024 * 1024)} MB cap")
        data = self.rfile.read(n) if n > 0 else b""
        try:
            return self._send(200, attachments.save(q.get("name"), self.headers.get("Content-Type"), data))
        except attachments.AttachmentError as e:
            raise RoomError(e.status, e.detail)

    def _say(self):
        """POST /api/say {chair, kind: say|order, body}: the owner to a ROOM chair, into the room log.
        -> {seq, id, to, kind}. The bridge's idle wake or the PostToolUse nudge delivers it."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "say body must be a JSON object")
        unknown = sorted(set(body) - {"chair", "kind", "body", "attachments", "arc"})
        if unknown:
            raise RoomError(400, f"/api/say does not handle {unknown}; it accepts ['arc', 'attachments', 'body', 'chair', 'kind']")
        chair, kind, text = body.get("chair"), body.get("kind", "say"), body.get("body", "")
        if srv.room is None or srv.seating is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        to, arc, prefix = [chair], srv.room.arc, ""
        if chair == huddle.ADDRESS:        # chair "huddle": the owner to everyone ticked in the arc's huddle (oc room:147002)
            arc = body.get("arc", arc)
            try:
                to, prefix = huddle.route(arc, "jake")
            except huddle.HuddleError as e:
                raise RoomError(400, str(e)) from e
        elif "arc" in body:
            raise RoomError(400, "/api/say takes arc only with chair 'huddle'")
        elif not isinstance(chair, str) or not srv.seating.configured(chair):
            raise RoomError(400, f"{chair!r} is not a room chair; configured: {list(srv.seating.chairs)}")
        if kind not in ("say", "order"):
            raise RoomError(400, f"kind must be say or order, got {kind!r}")
        try:
            files = attachments.for_message(body.get("attachments"))     # ids from POST /api/attachment (oc room:5179)
        except attachments.AttachmentError as e:
            raise RoomError(e.status, e.detail)
        if not isinstance(text, str) or not (text.strip() or files):
            raise RoomError(400, "body is empty")
        n = len(text.encode("utf-8"))
        if n > config.JAKE_BODY_CAP:        # The owner's cap, not the chairs' 2000-byte MCP one (oc room:5169)
            raise RoomError(413, f"body is {n} bytes, over JAKE_BODY_CAP ({config.JAKE_BODY_CAP} bytes)")
        # The chair reads the files by path; the body says they are there even when the owner typed nothing.
        text = text.strip() + "".join(f"\n[attachment: {f['name']} ({f['type']}, {f['bytes']} bytes) at {f['path']}]"
                                      for f in files)
        meta = {**({"attachments": files} if files else {}), **({"huddle": True} if prefix else {})}
        ev = db.record(srv.room.log, srv.store, frm="jake", to=to, kind=kind, body=prefix + text.strip(), arc=arc,
                       meta=meta or None)
        with srv.store.lock:
            seq = srv.store.events[ev["id"]]["seq"]
        return self._send(200, {"seq": seq, "id": ev["id"], "to": ev["to"], "kind": kind})

    CODEBOARD_KEYS = ["arc", "args", "call"]
    CODEBOARD_FILE_CALLS = ("asset.put", "transfer.import")      # these carry a whole file as base64; every other call keeps BODY_MAX_BYTES
    CODEBOARD_BODY_MAX = attachments.MAX_BYTES * 4 // 3 + config.BODY_MAX_BYTES
    CODEBOARD_STATUS = {"invalid": 400, "forbidden": 403, "not_found": 404, "conflict": 409, "leased": 409, "unavailable": 503}

    def _codeboard(self):
        """POST /api/codeboard {call, arc, args} (codeboard/src/contracts/bridge.ts): one Code Map call as the owner. The actor is set
        here, never read from the body, and the arc needs a configured repo, as /api/projectmap's does. The answer is the call's
        result, or the contract's ErrorBody under its own status."""
        body = self._json_body(self.CODEBOARD_BODY_MAX)
        if not isinstance(body, dict) or sorted(body) != self.CODEBOARD_KEYS:
            got = sorted(body) if isinstance(body, dict) else type(body).__name__
            raise RoomError(400, f"/api/codeboard takes exactly {self.CODEBOARD_KEYS}, not {got}")
        if not isinstance(body["call"], str) or not isinstance(body["arc"], str):
            raise RoomError(400, "call and arc must be strings")
        if body["call"] not in self.CODEBOARD_FILE_CALLS and int(self.headers["Content-Length"]) > config.BODY_MAX_BYTES:
            raise RoomError(413, f"{body['call']}: body over {config.BODY_MAX_BYTES // 1024} KB")
        self._project_repo({"arc": body["arc"]})
        if self.server.codeboard is None:
            raise RoomError(503, "the Code Map is not enabled on this daemon")
        ctx = codeboard_model.Ctx(body["arc"], {"kind": "human", "id": "jake"})
        out = codeboard_model.dispatch(self.server.codeboard, ctx, body["call"], body["args"])
        return self._send(self.CODEBOARD_STATUS[out["error"]] if "error" in out else 200, out)

    DIFF_COMMENT_KEYS = ("arc", "worktree", "file", "line", "snapshot", "body")
    QUOTE_MAX = 300

    def _diff_comment(self):
        """POST /api/diff/comment {arc, worktree, file, line, snapshot, body} (oc#148): the owner's note on one added line of a
        worktree's diff, as a plain say to the chair the Desk bound to that worktree. It refuses, each by name: a worktree
        with no live binding or whose chair is no longer seated (409), a snapshot that is not the diff as it stands now
        (409), a line that is not an added line of that diff (400), and any key it does not handle (400).
        -> {id, seq, to, kind, worktree, file, line}: the logged say and the chair it went to."""
        srv = self.server
        body = self._json_body()
        if not isinstance(body, dict):
            raise RoomError(400, "diff comment body must be a JSON object")
        unknown = sorted(set(body) - set(self.DIFF_COMMENT_KEYS))
        if unknown:
            raise RoomError(400, f"/api/diff/comment does not handle {unknown}; it accepts {sorted(self.DIFF_COMMENT_KEYS)}")
        arc, worktree, file, line, snapshot, text = (body.get(k) for k in self.DIFF_COMMENT_KEYS)
        for name, value in (("arc", arc), ("worktree", worktree), ("file", file), ("snapshot", snapshot), ("body", text)):
            if not isinstance(value, str) or not value.strip():
                raise RoomError(400, f"{name} must be a non-empty string")
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            raise RoomError(400, "line must be a whole number from 1")
        if srv.room is None:
            raise RoomError(503, "the room is not enabled on this daemon")
        if len(text.encode("utf-8")) > config.JAKE_BODY_CAP:
            raise RoomError(413, f"body is over JAKE_BODY_CAP ({config.JAKE_BODY_CAP} bytes)")
        repo = self._project_repo({"arc": arc})
        try:
            chair = worktrees.owner(repo, worktree)
            diff = projectmap.view("diff", repo, worktree)
        except ValueError as e:
            raise RoomError(400, f"/api/diff/comment: {e}")
        if not chair:
            raise RoomError(409, f"no chair is bound to {worktree}; the Desk binds one when it cuts the worktree")
        if chair not in roomconfig.current().chairs:
            raise RoomError(409, f"{worktree} is bound to {chair}, which is no longer a seated chair")
        if diff["errors"]:
            raise RoomError(502, f"git could not read the diff: {diff['errors'][0]}")
        if snapshot != diff["snapshot"]:
            raise RoomError(409, "the diff changed since you loaded it; reload it and comment again")
        quoted = projectmap.added(diff).get((file, line))
        if quoted is None:
            raise RoomError(400, f"{file}:{line} is not an added line of {worktree}'s diff")
        quoted = quoted if len(quoted) <= self.QUOTE_MAX else quoted[:self.QUOTE_MAX] + "…"
        ev = db.record(srv.room.log, srv.store, frm="jake", to=[chair], kind="say", arc=srv.room.arc,
                       body=f"Diff comment on {worktree}\n{file}:{line}\n> {quoted}\n\n{text.strip()}",
                       meta={"diff_comment": {"worktree": worktree, "file": file, "line": line}})
        with srv.store.lock:
            seq = srv.store.events[ev["id"]]["seq"]
        return self._send(200, {"seq": seq, "id": ev["id"], "to": ev["to"], "kind": "say",
                                "worktree": worktree, "file": file, "line": line})

    def _desk_answer(self):
        payload = self._json_body()
        ask_id = payload.get("ask") if isinstance(payload, dict) else None
        ask = self.server.store.events.get(ask_id) if isinstance(ask_id, str) else None
        if ask and (ask.get("meta") or {}).get("push_approval"):
            from . import push_approval
            client = getattr(self.server.room, "push_client", None)
            return self._send(200, push_approval.answer(client, payload, ask))
        return self._send(200, desk_answer(payload, self.server.store, self.server.room.log))

    def _room_origin(self, route):
        """The one check for a route that refuses an ABSENT Origin as well as a foreign one (occ room:5602 T1): a browser
        always sends one on a fetch POST, a bare local client does not, and these routes type into a chair, rename or
        store something. Every other browser POST takes an absent Origin (`_authorize`)."""
        origin = self.headers.get("Origin")
        if origin is None or origin.rstrip("/") != self.server.origin:
            raise RoomError(403, f"{route} needs Origin {self.server.origin}, got {origin!r}")

    # Every browser POST: path -> (handler(self, query), strict Origin). The table, not a branch per route, so a new
    # route states its Origin rule where it is added and a strict one can never be left out of the check (occ T1).
    POST_ROUTES = {
        "/api/approvals/preview": (lambda h, q: h._approval_action(preview=True), True),
        "/api/approvals/overrule": (lambda h, q: h._approval_action(), True),
        "/api/approvals/dismiss": (lambda h, q: h._approval_action(dismiss=True), True),
        "/api/broadcast": (lambda h, q: h._send(200, broadcast(h._json_body(), h.server.store, h.server.room.log, h.server.guests,
                                                                    h.server.seating)),
                           False),
        "/api/desk/answer": (lambda h, q: h._desk_answer(), True),
        "/api/chair/spawn": (lambda h, q: h._spawn(), False),
        "/api/chair/handoff": (lambda h, q: h._handoff(), False),
        "/api/chair/handoff/cancel": (lambda h, q: h._handoff(cancel=True), False),
        "/api/chair/handoff/hold": (lambda h, q: h._handoff_hold(), True),
        "/api/chair/target": (lambda h, q: h._target(), True),
        "/api/chair/stop": (lambda h, q: h._stop_chair(), False),
        "/api/chair/recover": (lambda h, q: h._recover(), False),
        "/api/chair/migrate/start": (lambda h, q: h._migrate("start"), False),
        "/api/chair/migrate/abort": (lambda h, q: h._migrate("abort"), False),
        "/api/layout/save": (lambda h, q: h._layout("save"), False),
        "/api/layout/restore": (lambda h, q: h._layout("restore"), False),
        "/api/say": (lambda h, q: h._say(), False),
        "/api/seat/name": (lambda h, q: h._seat_name(), True),
        "/api/chair/title": (lambda h, q: h._chair_title(), True),
        "/api/arc/identity": (lambda h, q: h._arc_identity(), True),
        "/api/arc/visibility": (lambda h, q: h._arc_visibility(), True),
        "/api/silence": (lambda h, q: h._silence(), True),
        "/api/voice": (lambda h, q: h._voice(), True),            # P40-1: it sets how OC writes to the owner, so strict
        "/api/mode": (lambda h, q: h._mode(), True),             # P11-5: it idles or wakes the whole room, so strict
        "/api/huddle": (lambda h, q: h._huddle_set(), True),      # it picks who a message to the huddle reaches, so strict
        "/api/huddle/cross": (lambda h, q: h._huddle_cross(), True),      # it posts as the owner into other rooms, so strict
        "/api/guests": (lambda h, q: h._guests_set(), True),      # it mints and revokes a credential, so strict (oc#202)
        "/api/remote": (lambda h, q: h._remote_set(), True),      # it mints and revokes the phone's bearer, so strict (P20-1)
        "/api/project": (lambda h, q: h._project_create(), True),
        "/api/rooms/create": (lambda h, q: h._rooms_create(), True),
        "/api/rooms/configure": (lambda h, q: h._rooms_configure(), True),
        "/api/rooms/hide": (lambda h, q: h._rooms_hide(), True),
        "/api/rooms/unregister": (lambda h, q: h._rooms_unregister(), True),
        "/api/rooms/start": (lambda h, q: h._rooms_lifecycle("start"), True),
        "/api/rooms/restart": (lambda h, q: h._rooms_lifecycle("restart"), True),
        "/api/attachment": (lambda h, q: h._attachment(q), True),
        "/api/chair/keys": (lambda h, q: h._keys(), True),
        "/api/chair/screen": (lambda h, q: h._screen(), True),     # oc#97: screen text can hold a secret, so strict
        "/api/chair/interrupt": (lambda h, q: h._interrupt(), True),
        "/api/seat": (lambda h, q: h._seat(), True),
        "/api/roles/limits": (lambda h, q: h._role_limits(), True),
        "/api/diff/comment": (lambda h, q: h._diff_comment(), True),     # oc#148: it types into a chair, so strict
        "/api/codeboard": (lambda h, q: h._codeboard(), True),           # P52-14: it stores boards as the owner, so strict
        "/api/keys": (lambda h, q: h._send(200, keystore.post(h._json_body())),
                      True),                                             # oc#285: it makes a deploy key and posts it to GitHub, so strict
        "/api/file/open": (lambda h, q: h._send(200, files.open_file(h._json_body())),
                           True),                                        # oc#184: it launches a program and reads disk, so strict
        "/api/lists/mark": (lambda h, q: h._send(200, lists.mark(h._json_body(), h.server.store, h.server.room.log)),
                            True),                                       # oc#177: it stores the owner's mark, so strict
        "/api/cmds/clear": (lambda h, q: h._send(200, cmdtab.clear_by_jake(h._json_body(), h.server.store, h.server.room.log)),
                            True),                                       # orch#173: it clears the owner's batch for the OC too, so strict
        "/api/directives": (lambda h, q: h._directive_write(), True),    # P22-3/4: it stores the owner's directive and tells OC, so strict
        "/api/steward/oc": (lambda h, q: h._steward_oc(), True),         # orch#140 S2: it makes a link call and a record in the target, so strict
        "/api/push/decide": (lambda h, q: h._push_decide(), True),       # G137 P3: it can grant a 24 h push, so strict Origin and the browser token
        "/api/push/extend": (lambda h, q: h._push_extend(), True),       # P36-63: it lengthens a live push grant, so strict Origin and the browser token
    }

    def do_POST(self):
        if not self._host_ok():
            return
        path, q = self._query()
        try:
            if path == "/mcp":
                return self._watched(path, self._mcp)
            if path == "/api/chair/prove":
                return self._prove_chair()
            if path == "/guest/prove":
                return self._prove_guest()
            if path == "/guest/mcp":
                return self._guest_mcp()
            if path == "/guest/claim":
                return self._guest_claim()
            if path == "/api/chair/posttool":
                return self._posttool()
            if path.startswith("/api/chair/native/"):
                return self._native(path[len("/api/chair/native/"):])
            if path == "/api/chair/receipt":
                return self._receipt()
            if path == "/api/chair/prompt":
                return self._prompt()
            if path == "/api/chair/turnend":
                return self._stop()
            if path == "/api/approve":
                return self._watched(path, self._approve)
            if path == "/api/letters/deliver":
                return self._letter_in()
            if path in ("/api/steward/prove_call", "/api/steward/prove_event", "/api/letters/prove"):
                return self._prove({"/api/steward/prove_call": "call", "/api/steward/prove_event": "event"}.get(path, "letters"))
            if path == "/api/steward/event":
                return self._steward_event()
            if path == "/api/steward/read":
                return self._steward_export("read")
            if path == "/api/steward/say":
                return self._steward_say()
            if path == "/api/steward/seat_missing_role":
                return self._steward_seat()
            if path == "/api/steward/stop_oc":
                return self._steward_stop_oc()
            if path == "/api/steward/seat_op":
                return self._steward_seat_op()
            if path in ("/api/steward/overrule_preview", "/api/steward/overrule"):
                return self._steward_overrule(path.rsplit("/", 1)[1])
            if path in ("/api/steward/push", "/api/steward/remote"):
                return self._steward_push(path.rsplit("/", 1)[1])
            if path == "/api/steward/push_decide":
                return self._steward_push_decide()
            if path == "/api/steward/git":
                return self._steward_git()
            if path == "/api/steward/guest":
                return self._steward_guest()
            if path == "/api/steward/recover_seat":
                return self._steward_recover()
            if path.startswith("/api/terminal/"):
                return self._terminal_post(path)       # its own token and origin; the room token is not looked at
            self._authorize()
            route = self.POST_ROUTES.get(path)
            if route is None:
                return self._error(404, "no such route", path)
            handler, strict = route
            if strict:
                self._room_origin(path)
            return handler(self, q)
        except RoomError as e:
            self.close_connection = True      # cc11#7: a refusal can come before the body was read; unread bytes would poison the next request
            return self._error(e.status, "refused", e.detail)
        except Exception as e:
            self.close_connection = True
            return self._error(500, type(e).__name__, e)


def make_server(store, token, host=config.HOST, port=config.PORT, room=None, chairs=None, approvals=None,
                seating=None, adapters=None, declare=None, occupancy=None):
    if host != "127.0.0.1":
        raise ValueError("the room binds 127.0.0.1 only")
    return RoomServer((host, port), store, token, room=room, chairs=chairs, approvals=approvals,
                      seating=seating, adapters=adapters, declare=declare, occupancy=occupancy)
