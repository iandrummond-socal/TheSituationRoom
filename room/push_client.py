"""Room adapter to the protected client service; this never holds a GitHub credential."""
import json
import os
import pathlib
import re
import threading
import time

from pushbroker import ipc, policy
from . import db

# The only refusal texts the mirror error may name (oc#285). Any other Refused is "refused": a reply's error text is not
# validated, so it is never echoed.
MIRROR_REASONS = {
    "protected enrollment unavailable or malformed": "enrollment unreadable",
    "push room binding mismatch": "room binding mismatch",
    "room authentication refused": "room auth refused",
    "room not in registry": "room not in registry",
    "room registry invalid; admission refused": "registry invalid",
    "protected broker connection lost; no retry": "broker connection lost",
    "protected push client unavailable; no direct Git fallback": "client service unreachable",
    "push mirror belongs to another room": "wrong room",
    "push mirror acknowledgment not echoed": "ack not echoed",
    "push approval publication pending": "approval publication pending",
}


# The only reasons a refused first registration may name (P45-14): the client service's fixed texts, never an echoed reply.
REGISTER_REASONS = {
    "room already registered; admin reset-room required": "room already registered; reset needed",
    "room not in registry": "room not in registry",
    "no room registry": "no room registry",
}
TAP_WORDS = {"approved": "APPROVED", "denied": "DENIED", "approval_refused": "REFUSED"}

CONTROL_KEYS = {"room_id", "broker_now", "grant", "pending"}
GRANT_KEYS = {"destination", "approved_utc", "expires_utc"}
PENDING_KEYS = {"request_id", "destination", "commit_oid", "expires_utc"}
MAX_PENDING = 5
_REQUEST = re.compile(r"[0-9a-f]{32}\Z")


def _time(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf")


def _destination(value):
    """Whether `value` is an owner/repo the broker itself would accept: exactly one slash, then the broker's own per-component rule."""
    parts = value.split("/") if isinstance(value, str) else ()
    try:
        policy.destination(*parts)
    except (policy.Refused, TypeError):             # TypeError: not exactly two parts
        return False
    return True


def _oid(value):
    try:
        policy.oid(value)
    except policy.Refused:
        return False
    return True


def control_projection(raw, room_id):
    """The broker's control snapshot for THIS room as exactly the fixed shape, or None for anything else (P36-26 C). A wrong room, a stray key,
    a wrong type or too many requests is refused whole: nothing partial is ever cached."""
    if not isinstance(raw, dict) or set(raw) != CONTROL_KEYS or raw["room_id"] != room_id or not _time(raw["broker_now"]):
        return None
    grant, pending = raw["grant"], raw["pending"]
    if grant is not None:
        if not (isinstance(grant, dict) and set(grant) == GRANT_KEYS and _destination(grant["destination"])
                and _time(grant["approved_utc"]) and _time(grant["expires_utc"])):
            return None
        grant = {key: grant[key] for key in sorted(GRANT_KEYS)}
    if not isinstance(pending, list) or len(pending) > MAX_PENDING:
        return None
    rows = []
    for row in pending:
        if not (isinstance(row, dict) and set(row) == PENDING_KEYS and isinstance(row["request_id"], str) and _REQUEST.match(row["request_id"])
                and _destination(row["destination"]) and _oid(row["commit_oid"]) and _time(row["expires_utc"])):
            return None
        rows.append({key: row[key] for key in sorted(PENDING_KEYS)})
    return {"room_id": room_id, "broker_now": raw["broker_now"], "grant": grant, "pending": rows}


def tap_text(result, desk):
    """The say a broker tap row becomes. An approval is a grant, not a finished push, so it never asks for a replay."""
    head = (f"push approval {TAP_WORDS[result['status']]} [decision {result['attempt_id']}]: room {result['room_id']}, "
            f"repo {result.get('destination')}, first commit {str(result.get('commit_oid'))[:12]}. ")
    if result["status"] == "approval_refused":
        tail = (f"Request {result.get('request_id')}: {result.get('reason')} "
                "No grant was opened by this callback; no push was submitted.")
    elif result["status"] == "denied":
        tail = "Stop; the owner denied this push. Resubmit only if the owner asks."
    else:
        tail = ("This is a grant, not a finished push. If a Create Room owns this push, only Resume in that flow; no seat resubmits it. "
                "Otherwise the chair that filed it rechecks current intent and scope, then resubmits the refused request once, "
                "with the ref and expect its mirrored request records. Never replay an ambiguous or pending push.")
    return head + tail + ("" if desk else " No Desk seated; this is the room's record.")


class PipeConnectError(Exception):
    """The native connect to the client pipe failed; winerror is the numeric code, None when it carries none."""
    def __init__(self, cause):
        super().__init__(type(cause).__name__)
        self.winerror = getattr(cause, "winerror", None)
        self.stage = getattr(cause, "stage", None)      # the connect stage that failed, when ipc.connect named one


# Pipe absent (the service is not installed or not running) and pipe busy (another caller holds the one instance).
QUIET_PIPE_ERRORS = (2, 231)
CONNECT_STAGES = ("wait", "open", "owner")      # the ipc.connect stages a mirror error may name
AMBIGUOUS = "push acknowledgment unavailable; submission outcome ambiguous; do not resubmit blindly"
# The local refusals ipc raises before a request is written; any other unsent refusal is named generically, never echoed.
PRE_FORWARD = frozenset(("room authentication refused", "room credential store unreadable"))     # the texts an `unforwarded` reply may carry
UNSENT_REASONS = frozenset(("push pipe server identity mismatch", "push submit deadline expired", "push submit deadline invalid"))


def connect_detail(error):
    """The fixed text for a failed connect: a listed stage and a numeric code, never the cause's own text."""
    stage = error.stage if error.stage in CONNECT_STAGES else "unknown"
    code = error.winerror if isinstance(error.winerror, int) else None
    return f"connect stage {stage}, winerror {code}"


def before_send(call, *args, **kwargs):
    """call() runs before any byte of the request is written, so its refusal is marked unsent: the client service never
    saw the request (orch#68). The mark is set here, by phase, never read from a reply."""
    try:
        return call(*args, **kwargs)
    except policy.Refused as error:
        error.unsent = True
        raise


def push_failure(error):
    """A push that failed before its first byte was written is named; after that it may have reached the broker, so it
    stays ambiguous and is never replayed."""
    if isinstance(error, PipeConnectError):
        cause = f"protected push client unreachable ({connect_detail(error)})"
    elif isinstance(error, policy.Refused) and getattr(error, "unsent", False) is True:
        cause = str(error) if str(error) in UNSENT_REASONS else "push connect refused"
    elif isinstance(error, policy.Refused) and getattr(error, "unforwarded", False) is True and str(error) in PRE_FORWARD:
        return unsent(f"push refused before forwarding: {error}; the broker never saw it; fix the cause, then resubmit once")
    else:
        return policy.Refused(AMBIGUOUS)
    return unsent(f"push not submitted: {cause}; nothing was sent; report before resubmit")


def unsent(text):
    """A Refused for a push that provably never reached the broker; steward_push reads the mark, never the text."""
    error = policy.Refused(text)
    error.unsent = True
    return error


def unavailable(text):
    """A Refused for a broker that could not be reached to register or poll. Only this kind is quiet while the room has never
    used the broker; it stays a plain Refused so the error line a cockpit shows is unchanged."""
    error = policy.Refused(text)
    error.unreachable = True
    return error


class Client:
    def __init__(self, log, store, arc, room_id, config_path, transport=None):
        self.log, self.store, self.arc, self.room_id = log, store, arc, room_id
        self.path, self.transport = pathlib.Path(config_path), transport or self._pipe
        self.desk_of = lambda: []           # the seated DESK chairs; the daemon sets it once the occupancy exists
        self.active = None                  # None until read; True once this room has pushed or been mirrored a push, and then for good
        self._control = {"data": None, "at": None, "reason": "no broker control read yet"}      # P36-26 C: the last safe snapshot and why it is not fresh
        self.wall = time.time               # epoch seconds: push_approval's event age compares it to a log timestamp
        self.mono = time.monotonic          # the control snapshot's receive time and age: a clock step never moves an interval
        self._control_lock = threading.Lock()
        self._poll_gen = object()           # replaced by control_decided: a poll that began before it never publishes its snapshot

    def _control_seen(self, result, began=None):
        """Cache what a successful poll said about this room's grant and asks. Never raises: a snapshot problem is its own state and the
        event mirror and its acks go on. `began` is the _poll_gen read before the poll was sent: a decision recorded since then makes
        this snapshot older than the cache, so it is dropped and the next poll (5 s) publishes."""
        with self._control_lock:
            if began is not None and began is not self._poll_gen:
                return
            if not isinstance(result, dict) or "control" not in result:
                self._control = {"data": None, "at": None, "reason": "the broker does not report control state (older broker)"}
                return
            raw = result["control"]
            if isinstance(raw, dict) and set(raw) == {"unavailable"}:
                self._control = dict(self._control, reason="the broker could not read this room's control state")
                return
            data = control_projection(raw, self.room_id)
            if data is None:
                self._control = dict(self._control, reason="the broker's control state was malformed or for another room")
                return
            self._control = {"data": data, "at": self.mono(), "reason": None}

    def control_decided(self, request):
        """The broker has decided this request (a validated terminal receipt): it is no longer pending, so the cached view stops saying it is.
        Only that row goes; the grant, age and reason stay as polled, and a poll already in flight is dropped (see _control_seen)."""
        with self._control_lock:
            self._poll_gen = object()
            data = self._control["data"]
            if data is not None:
                self._control = dict(self._control, data=dict(data, pending=[p for p in data["pending"] if p["request_id"] != request]))

    def control_extended(self, expires_utc):
        """The broker has added time to this room's grant (a matched echo): the cached view carries the new expiry. Age and reason stay
        as polled, so a stale view stays stale, and a poll already in flight is dropped (see _control_seen)."""
        with self._control_lock:
            self._poll_gen = object()
            data = self._control["data"]
            if data is not None and data["grant"] is not None:
                self._control = dict(self._control, data=dict(data, grant=dict(data["grant"], expires_utc=expires_utc)))

    def _control_failed(self, reason):
        self._control = dict(self._control, reason=reason)

    def control_view(self):
        """What the cockpit may show, from the cache only (no broker call): state observed (last poll fine), last-observed (an older snapshot
        kept after a failed or unusable poll, never proof of an active grant) or unavailable (nothing safe held)."""
        held = self._control
        if held["data"] is None:
            return {"state": "unavailable", "reason": held["reason"], "data": None, "age_s": None}
        age = max(0.0, self.mono() - held["at"])
        return {"state": "observed" if held["reason"] is None else "last-observed", "reason": held["reason"], "data": held["data"], "age_s": age}

    def config(self):
        cfg = policy.load(self.path)
        if isinstance(cfg, dict):
            cfg.pop("repos", None)          # a room enrolled before the schema change still carries it; it selects nothing here
        policy.fields(cfg, ("room_id", "credential"))
        if cfg["room_id"] != self.room_id:
            raise policy.Refused("push room binding mismatch")
        if not isinstance(cfg["credential"], str) or not cfg["credential"]:
            raise policy.Refused("push room enrollment malformed")
        return cfg

    def register(self):
        """First contact: the client service mints this room's credential once; it is written here and never again."""
        deadline = time.monotonic() + 10
        result = self.transport({"room_id": self.room_id, "credential": None, "op": "register", "body": {},
                                 "actor": {}, "deadline": deadline})
        credential = result.get("credential") if isinstance(result, dict) else None
        if not isinstance(credential, str) or not credential:
            raise policy.Refused("push registration returned no credential")
        temporary = self.path.with_suffix(".new")
        with temporary.open("x", encoding="utf-8") as output:
            json.dump({"room_id": self.room_id, "credential": credential}, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.path)

    def _pipe(self, message):
        deadline = message["deadline"]
        before_send(ipc.remaining, deadline)
        try:
            handle = before_send(ipc.connect, ipc.CLIENT_PIPE, ipc.sid("NT SERVICE\\TSaRPushClient"), deadline=deadline)
        except policy.Refused:
            raise
        except Exception as error:
            raise PipeConnectError(error) from None
        try:
            ipc.send(handle, message, deadline=deadline)
            reply = ipc.receive(handle, deadline=deadline)
            ipc.remaining(deadline)
            if not isinstance(reply, dict) or "result" not in reply:
                refused = policy.Refused((reply or {}).get("error", "push service returned no receipt"))
                # The service sets the marker only for a refusal made before it touched the broker; the text must also be a listed one.
                refused.unforwarded = isinstance(reply, dict) and reply.get("unforwarded") is True and reply.get("error") in PRE_FORWARD
                raise refused
            return reply["result"]
        finally:
            ipc.close(handle)

    def call(self, op, body, actor=None, deadline=None):
        deadline = time.monotonic() + 10 if deadline is None else deadline
        try:
            if not self.path.exists():
                raise policy.Refused("push room not registered with the broker yet")
            cfg = self.config()
        except policy.Refused as error:
            if op == "push":                # a poll's unsent mark means unreachable (quiet while idle), so only a push is marked here
                error.unsent = True
            raise
        try:
            before_send(ipc.remaining, deadline)
            return self.transport({"room_id": self.room_id, "credential": cfg["credential"],
                                   "op": op, "body": body, "actor": actor or {}, "deadline": deadline})
        except Exception as error:
            if op == "push":
                raise push_failure(error) from None
            if isinstance(error, policy.Refused):
                raise
            refused = policy.Refused("protected push client unavailable; no direct Git fallback")
            refused.detail = connect_detail(error) if isinstance(error, PipeConnectError) else f"pipe io {type(error).__name__}"
            refused.unsent = isinstance(error, PipeConnectError)
            raise refused from None

    def record(self, result, request=None, actor=None):
        self.active = True
        attempt = result.get("attempt_id") if isinstance(result, dict) else None
        if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt):
            raise policy.Refused("push result has no broker attempt id")
        if result.get("room_id") != self.room_id:
            raise policy.Refused("push mirror belongs to another room")
        from . import push_approval
        approval_receipt = None
        try:
            if result.get("status") == "approval_pending":
                return push_approval.record(self, result)
            if result.get("status") in push_approval.TERMINAL:
                approval_receipt = push_approval.record(self, result)
        except push_approval.RoomError:
            raise policy.Refused("push approval publication pending") from None
        event_key = "push_submission" if request is not None or result.get("status") == "pending" else "push_attempt"
        meta = {"event": "push_broker", event_key: attempt, "result": result}
        if request is not None:
            owner, repo, commit, *_ = policy.target(request)
            meta.update(request={"owner": owner, "repo": repo, "commit_oid": commit, **{key: request[key] for key in ("ref", "expect") if key in request}},
                        actor={key: actor[key] for key in ("chair", "generation", "session")},
                        actor_attestation="room")
        # The owner's tap on an approval prompt rides the same outbox: one say to the seated DESK, who resubmits the refused push.
        tap = request is None and result.get("status") in TAP_WORDS
        desk = self.desk_of() if tap else []

        def write(tx):
            sql = ("SELECT rowid FROM events WHERE arc=? AND json_extract(meta_json,'$.push_submission')=?" if event_key == "push_submission" else
                   "SELECT rowid FROM events WHERE arc=? AND json_extract(meta_json,'$.push_attempt')=?")
            existing = tx.query(sql,
                                (self.arc, attempt))
            if existing:
                return None, existing[0][0]
            if tap:
                event = tx.event(frm="room", to=desk or ["room"], kind="say", arc=self.arc, body=tap_text(result, desk), meta=meta)
            else:
                event = tx.event(frm="room", to=["room"], kind="system", arc=self.arc,
                                 body="push broker: " + json.dumps(result, sort_keys=True),
                                 meta=meta)
            return event, event["source"]["rowid"]
        try:
            event, rowid = self.log.transact(write)
            if event:
                if not db.publish(self.log, self.store, event):
                    raise policy.Refused("publication unavailable")
            else:
                with self.log.pub_lock:
                    if rowid in self.log.pending:
                        raise policy.Refused("publication still pending")
        except Exception:
            raise policy.Refused("room receipt unavailable; broker attempt " + attempt +
                                 " may already be pending/complete; no retry") from None
        return approval_receipt or "room:" + str(rowid)

    def submit(self, body, actor):
        """Bounded durable acknowledgment only; lost acknowledgment is never resubmitted."""
        self.active = True                  # before the transport: from here a broker failure is never idle
        owner, repo, commit, ref, _ = before_send(policy.target, body)
        sent = {"owner": owner, "repo": repo, "commit_oid": commit, **{key: body[key] for key in ("ref", "expect") if key in body}}
        result = self.call("push", sent, actor, deadline=time.monotonic() + 10)
        if (not isinstance(result, dict) or result.get("room_id") != self.room_id
                or not isinstance(result.get("attempt_id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", result["attempt_id"])
                or result.get("destination") != owner + "/" + repo or result.get("commit_oid") != commit
                or result.get("ref", ref) != ref or result.get("status") == "pending" and ref != policy.MAIN and "ref" not in result
                or result.get("status") == "pending" and result.get("durable") is not True):
            raise policy.Refused("invalid durable push acknowledgment; outcome ambiguous; no retry")
        return result

    def read_head(self, body, actor):
        """The broker's read of one ref's remote head. It changes nothing, so a failure here is plain and a retry is safe."""
        owner, repo, ref = policy.read_target(body)
        result = self.call("remote_head", {"owner": owner, "repo": repo, "ref": ref}, actor)
        status = result.get("status") if isinstance(result, dict) else None
        if (status not in ("head", "absent", "failed") or result.get("destination") != owner + "/" + repo or result.get("ref") != ref
                or status == "head" and not (isinstance(result.get("oid"), str) and policy.OID.fullmatch(result["oid"]))
                or status == "failed" and not isinstance(result.get("reason"), str)):
            raise policy.Refused("invalid remote head answer")
        return {key: result[key] for key in ("status", "destination", "ref", "oid", "reason") if key in result}

    def accounts(self, actor):
        """The broker's enrolled accounts as [{"label", "owner"}]: a read that changes nothing, so a retry is safe. Anything but exactly those
        two string keys per row is refused, so a key, path or fingerprint a broker sent by mistake never reaches a caller."""
        result = self.call("accounts", {}, actor)
        rows = result.get("accounts") if isinstance(result, dict) and set(result) == {"accounts"} else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) and set(r) == {"label", "owner"} and all(isinstance(v, str) for v in r.values())
                                                  and policy.NAME.fullmatch(r["label"]) for r in rows):
            raise policy.Refused("invalid accounts answer")
        return [dict(r) for r in rows]

    def receipt(self, result, request=None, actor=None):
        receipt = self.record(result, request=request, actor=actor)
        return dict(result, room_receipt=receipt, mirrors="broker outbox; phone delivery not inferred")

    def pass_(self):
        if not self.path.exists():
            self._control_failed("push client registration not confirmed")        # a refusal or quiet exit below must not leave a good snapshot "observed"
            try:
                self.register()
            except policy.Refused as error:
                raise unavailable(f"push broker registration refused ({REGISTER_REASONS.get(str(error), 'reason not shown')}); "
                                  "delivery status unknown") from None
            except PipeConnectError as error:
                if error.winerror in QUIET_PIPE_ERRORS:
                    return  # No client service yet, or its pipe is busy: nothing to mirror, retried in 5 s.
                where = f"stage {error.stage}, " if error.stage else ""
                raise unavailable(f"push client pipe connect failed ({where}winerror {error.winerror}); delivery status unknown") from None
            except Exception as error:
                raise unavailable(f"push broker registration failed ({type(error).__name__}); delivery status unknown") from None
        stage, unreachable = "poll", True
        try:
            began = self._poll_gen
            result = self.call("poll", {})
            self._control_seen(result, began)
            stage = "decode"
            events = result["events"]       # an answer with no events field is as good as none: quiet while idle, labelled as before
            unreachable = False
            if not isinstance(events, list):
                raise ValueError("events is not a list")
            if events:
                self.active = True          # before any decode or record: a first event is never idle
            for event in events:
                stage = "decode"
                body = json.loads(event["body"])
                stage = "record"
                receipt = self.record(body)
                stage = "ack"
                echoed = self.call("ack", {"event_id": event["id"], "receipt": receipt})
                if echoed.get("acked") != event["id"]:
                    raise policy.Refused("push mirror acknowledgment not echoed")
        except (policy.Refused, OSError, ValueError, KeyError) as error:
            if stage == "poll":             # quiet while idle only if the poll provably never reached the client service
                unreachable = getattr(error, "unsent", False) is True
                self._control_failed("the broker could not be reached for this room's control state" if unreachable
                                     else "the broker's control read failed or was refused")
            reason = (MIRROR_REASONS.get(str(error), "refused") if isinstance(error, policy.Refused)
                      else "os error" if isinstance(error, OSError) else "bad data")
            detail = getattr(error, "detail", None)
            text = f"push broker mirror unavailable ({stage}: {reason}{f' [{detail}]' if detail else ''}); delivery status unknown"
            raise (unavailable if unreachable else policy.Refused)(text) from None
        if result.get("phone_error"):
            if result["phone_error"] == "approval message edit failed; the decision stands":
                raise policy.Refused("push broker approval message edit failed; the decision stands") from None
            raise policy.Refused("push broker phone mirror unavailable; phone delivery status unknown") from None

    def idle(self):
        """True while this room has never pushed or been mirrored a push. Read once from its log; a failed read is never idle."""
        if self.active is None:
            try:
                sql = "SELECT 1 FROM events WHERE arc=? AND json_extract(meta_json,'$.event')='push_broker' LIMIT 1"
                self.active = bool(self.log.transact(lambda tx: tx.query(sql, (self.arc,))))
            except Exception:
                self.active = True
        return not self.active

    def mirror(self):
        """pass_, except that an idle room's unreachable broker is no error: it has nothing to mirror. Everything else raises."""
        try:
            self.pass_()
        except policy.Refused as error:
            if not getattr(error, "unreachable", False) or not self.idle():
                raise
