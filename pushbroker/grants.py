"""Per-room destination grants: the room registry snapshot, the owner's asks, and the 24 h grants only the broker holds."""
import hashlib
import json
import ntpath
import os
import pathlib
import re
import secrets
import threading
from dataclasses import dataclass

from .policy import MAIN, Refused, destination

ROOM = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
MAX_ROOMS = 100
POLL_S = 5
ASK_S = 1800
GRANT_S = 86400
MAX_PENDING = 5
INVALID = "room registry invalid; admission refused"
CALLBACK_REFUSALS = {
    "expired": "Approval expired: the Desk must resubmit for a new ask.",
    "message_mismatch": "Approval message mismatch: tap the original request's buttons.",
    "scope_changed": "Approval scope changed: the Desk must review and resubmit for a new ask.",
    "consumed": "Approval request is no longer pending: the Desk must review and resubmit for a new ask.",
    "refused": "Approval refused: the cause is uncertain. The Desk must review before resubmitting.",
    "processing_failed": "Approval was not recorded: tap again. If it repeats, tell the Desk.",
}
# What the phone shows when a Re-request tap is refused (Telegram's answer text is capped at 200 characters).
RE_REFUSALS = {
    "gone": "Re-request unavailable: the ask is gone (the broker restarted). The Desk must resubmit.",
    "message": "Re-request refused: tap the button on the original request.",
    "pending": "Not expired yet: tap Approve or Deny.",
    "decided": "Already decided or changed: the Desk must resubmit for a new ask.",
    "again": "Already re-requested once: use the newer request or have the Desk resubmit.",
    "scope": "Scope changed: the Desk must review and resubmit for a new ask.",
    "granted": "This room already has a live grant: nothing to approve.",
    "live": "A request for this scope is already pending: use its buttons.",
}
# What the phone shows when an Add 24 hours tap is refused, beside _current's own expired, revoked and bad-registry texts.
ADD_REFUSALS = {
    "gone": "Add time unavailable: the broker restarted and this grant ended. If a newer grant is live, use its own message; otherwise the next push files a new ask.",
    "message": "Add time refused: tap the button on the grant's own message.",
    "ended": "That grant has ended. If a newer grant is live, use its own message; otherwise the next push files a new ask.",
    "early": "Nothing added: more than 24 hours remain. A grant holds at most 48 hours.",
    "failed": "Time was not added: tap again. If it repeats, tell the Desk.",
}
# The room card's extensions (P36-63) and their refusals. The card puts "Nothing added: " in front of each.
ROOM_HOURS = (4, 24)
ROOM_ADD_REFUSALS = {
    "hours": "an extension is 4 or 24 hours",
    "none": "no live grant to extend",
    "changed": "grant changed; refresh and tap again",
    "over": "a grant holds at most 48 hours",
}


def parse_registry(raw):
    """(digest, {room_id: project_dir}) of a whole valid snapshot. The digest is audit data, never authority."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refused(INVALID) from None
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("rooms"), dict)
            or len(data["rooms"]) > MAX_ROOMS):
        raise Refused(INVALID)
    rooms = {}
    for room_id, row in data["rooms"].items():
        if not (isinstance(room_id, str) and ROOM.fullmatch(room_id) and isinstance(row, dict) and row.get("id") == room_id):
            raise Refused(INVALID)
        path = row.get("project_dir")
        # project_dirs are not unique: peer arcs share a project.
        if not isinstance(path, str) or not path:
            raise Refused(INVALID)
        # A drive spelling is Windows text whatever the host: judge and normalize it as Windows does there.
        norm = ntpath if pathlib.PureWindowsPath(path).drive else os.path
        if not norm.isabs(path) or norm.normcase(norm.normpath(path)) != norm.normcase(path):
            raise Refused(INVALID)
        rooms[room_id] = path
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest(), rooms


class Registry:
    """Polled room registry. A bad file keeps the last good snapshot for display only; admission needs a valid one."""

    def __init__(self, path, now):
        self.path, self.now = pathlib.Path(path), now
        self.lock = threading.Lock()
        self.digest = self.rooms = self.last_good = self.error = None
        self._sig, self._next = None, 0

    def refresh(self, force=False):
        with self.lock:
            if not force and self.now() < self._next:
                return
            self._next = self.now() + POLL_S
            try:
                stat = self.path.stat()
            except OSError:
                self.digest = self.rooms = self._sig = None
                self.error = "no room registry"
                return
            sig = (stat.st_mtime_ns, stat.st_size)
            if sig == self._sig and self.rooms is not None:
                return
            try:
                digest, rooms = parse_registry(self.path.read_bytes())
            except (OSError, Refused) as error:
                self.digest = self.rooms = self._sig = None
                self.error = str(error) if isinstance(error, Refused) else INVALID
                return
            self.digest, self.rooms, self._sig, self.error = digest, rooms, sig, None
            self.last_good = (digest, rooms)

    def require(self):
        self.refresh()
        if self.rooms is None:
            raise Refused(self.error or "no room registry")
        return self.digest, self.rooms


@dataclass(frozen=True)
class Scope:
    """What a tap authorizes: the stable tuple. commit_oid and the registry digest are not part of it."""
    room_id: str
    owner: str
    repo: str
    account: str
    workspace: str
    directory_id: tuple
    refs: tuple = ()        # the extra branches enrolled for the room, frozen with the tap; main is always allowed

    @property
    def destination(self):
        return self.owner + "/" + self.repo

    def hash(self):
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True, default=list).encode()).hexdigest()


class Grants:
    """Authority is memory only; the `grants` table is the record. A restart ends every live row."""

    def __init__(self, store, registry, accounts, identity, refs=lambda room: ()):
        """accounts() -> {account_id: {"owner": str, "fp": str}}; identity(path) -> the workspace directory identity;
        refs(room) -> the extra branches enrolled for that room."""
        self.s, self.registry, self.accounts, self.identity, self.refs = store, registry, accounts, identity, refs
        self.asks, self.grants = {}, {}
        with store.lock, store.db:
            store.db.executescript("""
                CREATE TABLE IF NOT EXISTS grants (
                    grant_id TEXT PRIMARY KEY, key TEXT, scope_hash TEXT, approved_utc REAL, expires_utc REAL,
                    state TEXT, reason TEXT);
                CREATE TABLE IF NOT EXISTS bindings (room_id TEXT PRIMARY KEY, owner TEXT, repo TEXT);
            """)
            store.db.execute("UPDATE grants SET state='ended', reason='restart' WHERE state='live'")
            self.bound = {r["room_id"]: (r["owner"], r["repo"]) for r in store.db.execute("SELECT * FROM bindings")}
            self._restart_approvals()

    def _restart_approvals(self):
        """Pending display rows survive, authority never does. Cancel them before the broker serves again."""
        pending = self.s.db.execute("SELECT body FROM outbox WHERE id LIKE '%:approval'").fetchall()
        for row in pending:
            ask = json.loads(row["body"])
            request = ask["attempt_id"]
            if self.outcome(request, ask["room_id"]) is not None:
                continue
            body = json.dumps(dict(ask, status="approval_cancelled", reason="broker restarted; fresh submission required",
                                   completed_utc=self.s.utc()))
            for sink in ("room", "prompt"):
                self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                                  (request + ":" + sink, request, sink, body))

    # -- scope ---------------------------------------------------------------------------------------------

    def _account(self, owner):
        found = [(key, row) for key, row in sorted(self.accounts().items()) if row["owner"].lower() == owner]
        if len(found) != 1:
            raise Refused("owner has no enrolled credential")
        return found[0][0], found[0][1]["fp"]

    def _scope(self, room, owner, repo):
        """The current scope of one claim, from the CURRENT valid snapshot. Only this room's row is read."""
        _, rooms = self.registry.require()
        workspace = rooms.get(room)
        if workspace is None:
            raise Refused("room not in registry")
        account, fp = self._account(owner)
        try:
            directory = tuple(self.identity(workspace))
        except Refused:
            raise
        except Exception:
            raise Refused("room workspace unavailable") from None
        return Scope(room, owner, repo, account, workspace, directory, tuple(self.refs(room))), fp

    def read_account(self, room, owner, repo, ref):
        """The account a grantless remote read runs as: only this room's bound repo and its main or enrolled branches, or a named refusal."""
        owner, repo = destination(owner, repo)
        with self.s.lock:
            bound = self.bound.get(room)
            if bound is None:
                raise Refused("room is not bound to a repo yet; no push has been approved")
            if bound != (owner, repo):
                raise Refused("room is bound to " + "/".join(bound))
            if room not in (self.registry.require()[1] or {}):
                raise Refused("room not in registry")
            if ref != MAIN and ref not in self.refs(room):
                raise Refused("branch not enrolled for this room")
            return self._account(owner)[0]

    # -- grants and asks -----------------------------------------------------------------------------------

    def _end(self, grant, state, reason):
        self.grants.pop(grant["scope"].room_id, None)
        with self.s.db:
            self.s.db.execute("UPDATE grants SET state=?, reason=? WHERE grant_id=? AND state='live'",
                              (state, reason, grant["grant_id"]))
        if reason == "scope changed" or reason.startswith(("account", "room reset")):
            self._drop_asks(grant["scope"].room_id, reason)

    def _drop_asks(self, room, reason):
        for request, ask in self.asks.items():
            # A timed-out ask is already consumed but its Re-request button still works, so it is revoked too (its prompt then answers "decided").
            if ask["scope"].room_id == room and (not ask["consumed"] or ask.get("why") == "expired"):
                self._cancel(ask, reason)

    def _current(self, grant):
        """The live grant, still valid against the current relevant scope, or a named Refused. Revokes on a change."""
        scope = grant["scope"]
        if self.s.now() >= grant["until"]:
            self._end(grant, "ended", "expired")
            raise Refused("grant expired; fresh ask on next push")
        account = "account removed or credential replaced"
        try:
            now, fp = self._scope(scope.room_id, scope.owner, scope.repo)
        except Refused as error:
            if str(error) in (INVALID, "no room registry"):
                raise  # Nothing proceeds on a bad registry; the grant stays until a valid snapshot decides.
            reason = account if str(error).startswith("owner") else "scope changed"
        else:
            if now == scope and fp == grant["fp"]:
                return grant
            reason = account if now == scope else "scope changed"
        self._end(grant, "revoked", reason)
        raise Refused("grant revoked: " + reason)

    def sweep(self):
        """Revalidate every live grant and pending ask against the current snapshot (the 5 s registry poll)."""
        self.registry.refresh()
        if self.registry.rooms is None:
            return
        with self.s.lock:
            for grant in list(self.grants.values()):
                try:
                    self._current(grant)
                except Refused:
                    pass  # _current has already ended it by name.
            for ask in self.asks.values():
                if ask["consumed"]:
                    continue
                if self.s.now() >= ask["expires"]:
                    self._cancel(ask, "expired")
                    continue
                scope = ask["scope"]
                try:
                    now, fp = self._scope(scope.room_id, scope.owner, scope.repo)
                except Refused:
                    now = fp = None
                if now != scope or fp != ask["fp"]:
                    self._cancel(ask, "scope changed")

    def admit(self, room, owner, repo, commit):
        """The live grant for this claim, or a named refusal; with no grant it raises after queuing the one ask."""
        owner, repo = destination(owner, repo)
        with self.s.lock:
            bound = self.bound.get(room)
            if bound is not None and bound != (owner, repo):
                raise Refused("room is bound to " + "/".join(bound))
            scope, fp = self._scope(room, owner, repo)
            grant = self.grants.get(room)
            if grant is not None:
                self._current(grant)
                return self._view(grant)
            self._ask(scope, fp, commit)
            raise Refused("approval pending; resubmit after the tap")

    def _ask(self, scope, fp, commit):
        now = self.s.now()
        live = [a for a in self.asks.values() if not a["consumed"] and a["expires"] > now]
        for ask in live:
            if ask["scope"] == scope:
                if ask["failed"]:
                    # The next explicit push re-sends the one pending ask; nothing retries on its own.
                    ask["failed"] = False
                    raise Refused("approval prompt delivery failed; retry will re-send")
                return
        if len(live) >= MAX_PENDING:
            raise Refused("too many pending approvals")
        request = secrets.token_hex(16)
        self.asks[request] = dict(request_id=request, scope=scope, fp=fp, first_oid=commit, digest=self.registry.digest,
                                  expires=now + ASK_S, message_id=None, consumed=False, failed=False,
                                  expired_shown=False, rerequested=False)

    def unsent(self):
        """Pending asks not yet shown to the owner, for the bot's delivery loop."""
        with self.s.lock:
            now = self.s.now()
            return [dict(a) for a in self.asks.values()
                    if not a["consumed"] and a["message_id"] is None and not a["failed"] and a["expires"] > now]

    def prompt_failed(self, request):
        with self.s.lock:
            ask = self.asks.get(request)
            if ask and not ask["consumed"] and ask["message_id"] is None:
                ask["failed"] = True

    def prompt_error(self, room):
        """A bounded, visible delivery error for this room's pending ask, or None."""
        with self.s.lock:
            now = self.s.now()
            if any(a["failed"] and not a["consumed"] and a["expires"] > now and a["scope"].room_id == room
                   for a in self.asks.values()):
                return "approval prompt delivery failed; the next push re-sends it"
        return None

    def _pending(self, ask, message):
        scope = ask["scope"]
        return dict(attempt_id=ask["request_id"], room_id=scope.room_id, status="approval_pending",
                    destination=scope.destination, commit_oid=ask["first_oid"], workspace=scope.workspace,
                    refs=list(scope.refs), message_id=message,
                    expires_utc=self.s.utc() + max(0, ask["expires"] - self.s.now()))

    def prompt_sent(self, request, message):
        with self.s.lock:
            ask = self.asks.get(request)
            if ask and ask["message_id"] is None:
                if type(message) is not int:
                    raise Refused("approval prompt lacks Telegram message receipt")
                if not ask["consumed"]:
                    with self.s.db:
                        self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                                          (request + ":approval", request, "room", json.dumps(self._pending(ask, message))))
                ask["message_id"] = message
                if ask["consumed"]:
                    prior = self.outcome(request, ask["scope"].room_id)
                    if prior is not None and prior["status"] != "approval_expired":
                        with self.s.db:
                            self.s.db.execute("INSERT OR IGNORE INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                                              (request + ":prompt", request, "prompt", json.dumps(dict(prior, message_id=message))))

    def lookup_pending(self, request):
        with self.s.lock:
            ask = self.asks.get(request)
            if ask is None or ask["consumed"]:
                raise Refused("approval absent or consumed")
            return dict(ask)

    def expired_prompts(self):
        """Asks that timed out while their phone prompt still shows Approve/Deny, for the bot's one edit to a Re-request button."""
        with self.s.lock:
            return [dict(a) for a in self.asks.values()
                    if a["consumed"] and a.get("why") == "expired" and a["message_id"] is not None and not a["expired_shown"]]

    def prompt_expired(self, request):
        with self.s.lock:
            if request in self.asks:
                self.asks[request]["expired_shown"] = True

    def rerequest(self, request, message):
        """The owner's Re-request tap on a timed-out prompt: file one fresh ask for the same frozen scope, or raise the named reason shown on their phone.
        It grants nothing: Approve on the new prompt is still his tap. first_oid is display provenance; the push is whatever the Desk submits next."""
        with self.s.lock:
            ask = self.asks.get(request)
            if ask is None:
                raise Refused(RE_REFUSALS["gone"])
            if ask["message_id"] != message:
                raise Refused(RE_REFUSALS["message"])
            now = self.s.now()
            if not ask["consumed"] and now >= ask["expires"]:
                self._cancel(ask, "expired")
            if not ask["consumed"]:
                raise Refused(RE_REFUSALS["pending"])
            if ask.get("why") != "expired":
                raise Refused(RE_REFUSALS["decided"])
            if ask["rerequested"]:
                raise Refused(RE_REFUSALS["again"])
            scope = ask["scope"]
            try:
                current, fp = self._scope(scope.room_id, scope.owner, scope.repo)
            except Refused:
                raise Refused(RE_REFUSALS["scope"]) from None
            bound = self.bound.get(scope.room_id)
            if current != scope or fp != ask["fp"] or (bound is not None and bound != (scope.owner, scope.repo)):
                raise Refused(RE_REFUSALS["scope"])
            if scope.room_id in self.grants:
                raise Refused(RE_REFUSALS["granted"])
            if any(a["scope"] == scope and not a["consumed"] and a["expires"] > now for a in self.asks.values()):
                raise Refused(RE_REFUSALS["live"])
            self._ask(scope, fp, ask["first_oid"])       # the pending-cap refusal keeps its own name
            ask["rerequested"] = ask["expired_shown"] = True    # shown only now: a refused pre-sweep tap still gets its normal expiry button
            return dict(ask)

    def _granted(self, ask):
        """The room's live grant if THIS ask created it, else None."""
        grant = self.grants.get(ask["scope"].room_id)
        return grant if grant is not None and grant["grant_id"] == ask.get("grant_id") else None

    def grant_expiry(self, request):
        """The current expiry of the unexpired grant this ask created, or None. Read-only."""
        with self.s.lock:
            ask = self.asks.get(request)
            grant = None if ask is None else self._granted(ask)
            return grant["expires_utc"] if grant is not None and self.s.now() < grant["until"] else None

    def extend(self, request, message):
        """The owner's Add 24 hours tap on a grant's own prompt (P36-62): GRANT_S more on that grant's current expiry, or the named refusal
        shown on their phone. The bot redraws that prompt itself."""
        with self.s.lock:
            ask = self.asks.get(request)
            if ask is None:
                raise Refused(ADD_REFUSALS["gone"])
            if ask["message_id"] != message:
                raise Refused(ADD_REFUSALS["message"])
            grant = self._granted(ask)
            if grant is None:
                raise Refused(ADD_REFUSALS["ended"])
            return self._add(grant, ask, 24, ADD_REFUSALS["early"])

    def extend_room(self, room, hours, expires_utc):
        """The owner's +4h or +24h on the room's Push Broker card (P36-63), for the authenticated room's own grant. expires_utc is the
        expiry that card showed: it must still be the grant's, so a repeated tap or a second window adds nothing."""
        with self.s.lock:
            if type(hours) is not int or hours not in ROOM_HOURS:
                raise Refused(ROOM_ADD_REFUSALS["hours"])
            grant = self.grants.get(room)
            if grant is None:
                raise Refused(ROOM_ADD_REFUSALS["none"])
            if grant["expires_utc"] != expires_utc:
                raise Refused(ROOM_ADD_REFUSALS["changed"])
            return self._add(grant, self.asks[grant["request_id"]], hours, ROOM_ADD_REFUSALS["over"], redraw=True)

    def _add(self, grant, ask, hours, over, redraw=False):
        """`hours` more on a grant's current expiry while it then holds no more than twice GRANT_S, else `over`. The caller holds the
        lock. `redraw` queues the grant's phone prompt for the bot in the same transaction, for a tap that was not on the phone."""
        self._current(grant)        # an expired grant ends and a changed scope or account revokes here: never revived
        added = hours * 3600
        if grant["until"] - self.s.now() > 2 * GRANT_S - added:
            raise Refused(over)
        scope, request, expires = ask["scope"], ask["request_id"], grant["expires_utc"] + added
        event = secrets.token_hex(16)
        shown = dict(room_id=scope.room_id, destination=scope.destination, commit_oid=ask["first_oid"])
        body = json.dumps(dict(shown, attempt_id=event, request_id=request, status="grant_extended",
                               previous_expires_utc=grant["expires_utc"], expires_utc=expires, reason=f"the owner added {hours} hours",
                               completed_utc=self.s.utc()), sort_keys=True)
        with self.s.db:
            self.s.db.execute("UPDATE grants SET expires_utc=? WHERE grant_id=?", (expires, grant["grant_id"]))
            self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)", (event + ":room", event, "room", body))
            if redraw:
                # Approved-shaped and naming the original ask: settle() redraws that prompt from the current grant.
                prompt = dict(shown, attempt_id=request, status="approved", message_id=ask["message_id"])
                self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                                  (event + ":prompt", event, "prompt", json.dumps(prompt)))
        grant["until"] += added
        grant["expires_utc"] = expires
        return dict(shown, expires_utc=expires)

    def callback_refusal(self, request, callback, message, failure=None):
        """Called only after the bot authenticates sender/chat. Read a prior callback outcome, or record one fixed refusal.
        Unknown requests and decided requests stay silent. Diagnostic ids never occupy a grant decision's outbox key."""
        if not isinstance(callback, str) or not callback or len(callback) > 256:
            return None
        with self.s.lock:
            ask = self.asks.get(request)
            if ask is None or self.s.db.execute("SELECT 1 FROM outbox WHERE id=?", (request + ":room",)).fetchone():
                return None
            event = hashlib.sha256((request + ":callback:" + callback).encode()).hexdigest()[:32]
            prior = self.s.db.execute("SELECT body FROM outbox WHERE id=?", (event + ":room",)).fetchone()
            if prior is not None:
                return json.loads(prior["body"])["reason"]
            if failure is None:
                return None
            if failure == "processing_failed":
                code = "processing_failed"
            else:
                code = getattr(failure, "reason_code", None)
                if not isinstance(code, str) or code not in CALLBACK_REFUSALS:
                    states = {"expired": self.s.now() >= ask["expires"] or ask.get("why") == "expired",
                              "message_mismatch": ask["message_id"] != message,
                              "consumed": ask["consumed"] and ask.get("why") not in ("expired", "scope changed"),
                              "scope_changed": ask.get("why") == "scope changed"}
                    causes = [name for name, present in states.items() if present]
                    code = causes[0] if len(causes) == 1 else "refused"
            scope = ask["scope"]
            reason = CALLBACK_REFUSALS[code]
            body = json.dumps(dict(attempt_id=event, request_id=request, room_id=scope.room_id,
                                   status="approval_refused", reason_code=code, reason=reason,
                                   destination=scope.destination, commit_oid=ask["first_oid"],
                                   completed_utc=self.s.utc()), sort_keys=True)
            with self.s.db:
                for sink in ("room", "phone"):
                    self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                                      (event + ":" + sink, event, sink, body))
            return reason

    def phone_outcome(self, request, message):
        with self.s.lock:
            row = self.s.db.execute("SELECT body FROM outbox WHERE id=?", (request + ":approval",)).fetchone()
            pending = json.loads(row["body"]) if row else None
            if pending is None or pending["message_id"] != message:
                return None
            return self.outcome(request, pending["room_id"])

    def decide(self, room, request, action):
        """Only the authenticated room runtime's cockpit adapter calls this; actor strings grant nothing."""
        with self.s.lock:
            if action not in ("approve", "deny"):
                raise Refused("invalid approval action")
            prior = self.outcome(request, room)
            if prior is not None:
                return prior
            ask = self.asks.get(request)
            if ask is None or ask["scope"].room_id != room or ask["message_id"] is None:
                raise Refused("approval absent or not displayed")
            try:
                self.consume(request, action, ask["message_id"])
            except Refused:
                prior = self.outcome(request, room)
                if prior is None:
                    raise
            return self.outcome(request, room)

    def consume(self, request, action, message):
        """The owner's tap. Accepted only against the frozen scope, revalidated now; a deny records and closes the ask, and the next push may ask again."""
        with self.s.lock:
            ask = self.asks.get(request)
            if ask is not None and not ask["consumed"] and self.s.now() >= ask["expires"]:
                self._cancel(ask, "expired")
            if (ask is None or ask["consumed"] or type(message) is not int or ask["message_id"] != message
                    or action not in ("approve", "deny")):
                raise Refused("approval expired or mismatched")
            scope = ask["scope"]
            if action == "deny":
                with self.s.db:
                    self._decided(ask, "denied", "denied by the owner")
                ask["consumed"] = True
                return None
            try:
                now, fp = self._scope(scope.room_id, scope.owner, scope.repo)
            except Refused:
                self._cancel(ask, "scope changed")
                raise Refused("approval expired or mismatched") from None
            bound = self.bound.get(scope.room_id)
            if now != scope or fp != ask["fp"] or (bound is not None and bound != (scope.owner, scope.repo)) \
                    or scope.room_id in self.grants:
                self._cancel(ask, "scope changed")
                raise Refused("approval expired or mismatched")
            view = self._grant(scope, fp, ask)
            ask["consumed"] = True
            return view

    def _cancel(self, ask, reason):
        if self.outcome(ask["request_id"], ask["scope"].room_id) is None:
            with self.s.db:
                self._decided(ask, "approval_expired" if reason == "expired" else "approval_cancelled", reason)
        ask["consumed"], ask["why"] = True, reason

    def outcome(self, request, room):
        row = self.s.db.execute("SELECT body FROM outbox WHERE id=?", (request + ":room",)).fetchone()
        result = json.loads(row["body"]) if row else None
        if result is not None and result.get("room_id") != room:
            raise Refused("approval belongs to another room")
        return result

    def _decided(self, ask, status, reason):
        """The room's copy of the owner's tap: one room-sink outbox row keyed by the ask's request id, which is 32 hex so the room's mirror takes it
        as an attempt id. Inside the caller's transaction, so a decision is never durable without it."""
        scope = ask["scope"]
        body = json.dumps(dict(attempt_id=ask["request_id"], room_id=scope.room_id, status=status, destination=scope.destination,
                               commit_oid=ask["first_oid"], reason=reason, completed_utc=self.s.utc()), sort_keys=True)
        self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                          (ask["request_id"] + ":room", ask["request_id"], "room", body))
        if ask["message_id"] is not None and status != "approval_expired":
            prompt = dict(json.loads(body), message_id=ask["message_id"])
            self.s.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                              (ask["request_id"] + ":prompt", ask["request_id"], "prompt", json.dumps(prompt)))

    def prompt_edit_failed(self, request):
        self.s.prompt_edit_failed(request + ":prompt")

    def confirmed(self, request):
        self.s.ack(request + ":prompt", "prompt edited")

    def _grant(self, scope, fp, ask):
        grant = dict(grant_id=secrets.token_hex(16), scope=scope, fp=fp, until=self.s.now() + GRANT_S,
                     approved_utc=self.s.utc(), expires_utc=self.s.utc() + GRANT_S, request_id=ask["request_id"])
        with self.s.db:
            self.s.db.execute("INSERT INTO grants(grant_id,key,scope_hash,approved_utc,expires_utc,state) VALUES(?,?,?,?,?,'live')",
                              (grant["grant_id"], scope.room_id + ":" + scope.destination, scope.hash(),
                               grant["approved_utc"], grant["expires_utc"]))
            self.s.db.execute("INSERT OR REPLACE INTO bindings(room_id,owner,repo) VALUES(?,?,?)",
                              (scope.room_id, scope.owner, scope.repo))
            self._decided(ask, "approved", "approved for 24 hours")
        self.bound[scope.room_id] = (scope.owner, scope.repo)
        self.grants[scope.room_id] = grant
        ask["grant_id"] = grant["grant_id"]         # selects this grant for the Add button on this ask's prompt
        return self._view(grant)

    @staticmethod
    def _view(grant):
        scope = grant["scope"]
        return dict(grant_id=grant["grant_id"], scope=scope, expires_utc=grant["expires_utc"], _until=grant["until"])

    def verify(self, grant_id, room):
        """check_session: the attempt's grant is still this room's live grant and its relevant scope is unchanged."""
        with self.s.lock:
            grant = self.grants.get(room)
            if grant is None or grant["grant_id"] != grant_id:
                raise Refused("original approval grant changed; fresh submission required")
            self._current(grant)
            return self._view(grant)

    def state(self, grant_id, room):
        """How a finished attempt's grant stands now: active, expired, revoked or not-admitted."""
        with self.s.lock:
            if grant_id is None:
                return "not-admitted"
            grant = self.grants.get(room)
            if grant is not None and grant["grant_id"] == grant_id:
                return "expired" if self.s.now() >= grant["until"] else "active"
            row = self.s.db.execute("SELECT reason FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
            return "expired" if row is not None and row["reason"] == "expired" else "revoked"

    def control(self, room):
        """The room's control view (P36-26 C): its live grant and its unconsumed, unexpired asks, with the broker's own times. Read-only:
        nothing here renews, decides, sends or marks anything, and no grant id or key leaves."""
        with self.s.lock:
            now, utc = self.s.now(), self.s.utc()
            grant = self.grants.get(room)
            live = grant if grant is not None and now < grant["until"] else None
            pending = [dict(request_id=request, destination=ask["scope"].destination, commit_oid=ask["first_oid"],
                            expires_utc=utc + (ask["expires"] - now))
                       for request, ask in self.asks.items() if ask["scope"].room_id == room and not ask["consumed"] and ask["expires"] > now]
            return dict(room_id=room, broker_now=utc,
                        grant=None if live is None else dict(destination=live["scope"].destination, approved_utc=live["approved_utc"],
                                                             expires_utc=live["expires_utc"]),
                        pending=pending[:MAX_PENDING])

    # -- revocation ----------------------------------------------------------------------------------------

    def stop(self):
        """Service stop: authority ends with the process."""
        self.revoke(reason="service stop")


    def revoke(self, grant_id=None, reason="admin revoke"):
        """Admin revoke: one grant, or every live grant."""
        with self.s.lock:
            for grant in list(self.grants.values()):
                if grant_id is None or grant["grant_id"] == grant_id:
                    self._end(grant, "revoked", reason)

    def reset_room(self, room):
        """Revoke the binding, its grant and its pending asks. The caller mints any new credential after this."""
        with self.s.lock:
            grant = self.grants.get(room)
            if grant is not None:
                self._end(grant, "revoked", "room reset")
            self._drop_asks(room, "room reset")
            with self.s.db:
                self.s.db.execute("DELETE FROM bindings WHERE room_id=?", (room,))
            self.bound.pop(room, None)
