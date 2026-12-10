"""Broker/client service runtime. All provisioning is an explicit admin operation."""
import hashlib
import hmac
import json
import math
import os
import pathlib
import secrets
import re
import sys
import threading
import time
import queue

from . import git, grants, ipc, keychain, policy, store, telegram
from .policy import Refused


if os.name == "nt":
    ROOT = pathlib.Path(os.environ.get("ProgramData", "C:/ProgramData")) / "TSaRPush"
else:
    # The push services' data root on POSIX: the per-user application data directory, TSaRPush beside the
    # room's TSaR. TSAR_PUSH_ROOT overrides it for a scratch profile or a test.
    _BASE = (pathlib.Path.home() / "Library" / "Application Support" if sys.platform == "darwin"
             else pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local" / "share"))
    ROOT = pathlib.Path(os.environ.get("TSAR_PUSH_ROOT") or (_BASE / "TSaRPush"))

# The Steward is the product's own client, not a registry room: it may enrol for the accounts read only (it has no registry row, so grants still refuse its pushes).
# A literal because the installed broker package is copied alone and cannot import room.*; a test pins it equal to room.service.ID.
STEWARD = "steward"


def account_rows(raw):
    """{account_id: {"owner", "key"}} with exactly one enrolled account per owner; the old string rows are refused."""
    if not isinstance(raw, dict):
        raise Refused("broker accounts malformed")
    rows, owners = {}, set()
    for account_id, row in raw.items():
        policy.name(account_id)
        if not isinstance(row, dict) or set(row) != {"owner", "key"} or not isinstance(row["key"], str):
            raise Refused("account entry needs owner and key; re-run admin account")
        owner = policy.destination(row["owner"], "x")[0]
        if owner in owners:
            raise Refused("one enrolled account per owner")
        owners.add(owner)
        rows[account_id] = {"owner": owner, "key": row["key"]}
    return rows


MAX_REFS = 8


def ref_rows(raw):
    """{room_id: sorted tuple of the extra branches that room may push}; main is always allowed and never listed. No table is none."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise Refused("broker refs malformed")
    rows = {}
    for room, refs in raw.items():
        policy.name(room)
        if not isinstance(refs, list) or not refs or len(refs) > MAX_REFS:
            raise Refused("broker refs malformed")
        branches = [policy.ref(branch) for branch in refs]      # every element is a string before the duplicate test hashes it
        if len(set(branches)) != len(branches):
            raise Refused("broker refs malformed")
        rows[room] = tuple(sorted(branches))
        if policy.MAIN in rows[room]:
            raise Refused("main is always allowed and is not enrolled")
    return rows


class Accounts:
    """The broker config's account and enrolled-branch tables, reloaded when config.json changes. A bad file empties both: fail closed."""

    def __init__(self, path, now=time.monotonic):
        self.path, self.now = pathlib.Path(path), now
        self.rows, self.refs, self._sig, self._next, self._fps, self.error = {}, {}, None, 0, {}, None
        self.refresh(force=True)

    def refresh(self, force=False):
        if not force and self.now() < self._next:
            return
        self._next = self.now() + grants.POLL_S
        try:
            stat = self.path.stat()
            sig = (stat.st_mtime_ns, stat.st_size)
            if sig != self._sig:
                cfg = policy.load(self.path)
                if not isinstance(cfg, dict):
                    raise Refused("broker config malformed")
                self.rows, self.refs, self._sig, self.error = account_rows(cfg.get("accounts")), ref_rows(cfg.get("refs")), sig, None
        except OSError:
            self.rows, self.refs, self._sig, self.error = {}, {}, None, "broker accounts unreadable"
        except Refused as error:
            self.rows, self.refs, self._sig, self.error = {}, {}, None, str(error)

    def refs_for(self, room):
        """The extra branches enrolled for one room, as the grant scope freezes them."""
        self.refresh()
        return self.refs.get(room, ())

    def get(self, account_id):
        self.refresh()
        row = self.rows.get(account_id)
        return row["key"] if row else None

    def labels(self):
        """[{"label", "owner"}] sorted by label: the enrolled accounts' opaque ids and their owners and nothing else (no key, path or fingerprint).
        A bad file raises its named error, so an unreadable list is a refusal and never an empty answer."""
        self.refresh()
        if self.error:
            raise Refused(self.error)
        return [{"label": label, "owner": row["owner"]} for label, row in sorted(self.rows.items())]

    def view(self):
        """{account_id: {"owner", "fp"}}; fp changes when the credential file is replaced. A bad file raises its named error."""
        self.refresh()
        if self.error:
            raise Refused(self.error)
        return {i: {"owner": row["owner"], "fp": self._fp(row["key"])} for i, row in self.rows.items()}

    def _fp(self, key):
        try:
            stat = os.stat(key)
            sig = (stat.st_mtime_ns, stat.st_size)
            if self._fps.get(key, (None,))[0] != sig:
                self._fps[key] = (sig, hashlib.sha256(pathlib.Path(key).read_bytes()).hexdigest())
            return self._fps[key][1]
        except OSError:
            return "missing"


READ_HEADROOM_S = 2


def read_reason(error):
    """The fixed reason set of a failed head read; git's own text is never echoed."""
    text = str(error)
    if isinstance(error, git.CommandFailed):
        return "remote unreachable or refused"
    if "timeout" in text:
        return "timeout"
    return {"account credential not enrolled": "credential not enrolled",
            "remote head answer ambiguous": "ambiguous answer"}.get(text, "read failed")


STAGE_WARNING = "TSaRPushBroker: staging cleanup failed; finished push folders may remain in broker staging"


def log_warning(text):
    """One warning in the Windows Application log, where the service's own start failure goes."""
    import servicemanager
    servicemanager.LogWarningMsg(text)


class Broker:
    def __init__(self, db, grants, engine, capture=ipc.capture, warn=log_warning):
        self.db, self.grants, self.engine, self.capture, self.warn = db, grants, engine, capture, warn
        self.locks, self._locks = {}, threading.Lock()

    def _lock(self, room):
        with self._locks:
            return self.locks.setdefault(room, threading.Lock())

    def submit(self, room, body, actor, enqueue, deadline=None):
        actor = actor if isinstance(actor, dict) else {}
        attempt = self.db.begin(room, body, actor)
        grant = {}
        try:
            if deadline is not None:
                ipc.remaining(deadline)
            owner, repo, commit, ref, expect = policy.target(body)
            grant = self.grants.admit(room, owner, repo, commit)
            if ref != policy.MAIN and ref not in grant["scope"].refs:
                raise Refused("branch not enrolled for this room")
            self.db.pin(attempt, grant["grant_id"], grant["scope"], self.grants.registry.digest, ref, expect)
            if deadline is not None:
                ipc.remaining(deadline)
            enqueue(dict(attempt=attempt, room=room, commit=commit, grant=grant, ref=ref, expect=expect))
            return {"attempt_id": attempt, "room_id": room, "destination": owner + "/" + repo, "commit_oid": commit, "ref": ref,
                    "status": "pending", "completed": False, "durable": True, "receipt_kind": "submission"}
        except queue.Full:
            return self._finish(attempt, room, grant, "refused", "broker execution queue full; no retry")
        except Refused as error:
            return self._finish(attempt, room, grant, "refused", str(error))

    def read_head(self, room, body, actor, deadline):
        """The remote head of the room's bound repo for main or an enrolled branch: {head, oid} | {absent} | {failed, reason}.
        Needs no grant and writes no outbox row. A request the broker refuses before the read is a named error, never `failed`."""
        try:
            ipc.remaining(deadline)
            owner, repo, branch = policy.read_target(body)
            account = self.grants.read_account(room, owner, repo, branch)
        except Refused as error:
            self.db.read(room, body, actor, "refused", reason=str(error))
            raise
        try:
            # The read stops READ_HEADROOM_S early so cleanup, the audit row and the reply still fit inside the deadline.
            found = self.engine.remote_head(f"git@github.com:{owner}/{repo}.git", account, branch, deadline - READ_HEADROOM_S)
            answer = {"status": "head", "oid": found} if found else {"status": "absent"}
        except Refused as error:
            answer = {"status": "failed", "reason": read_reason(error)}
        except Exception:
            answer = {"status": "failed", "reason": "read failed"}
        self.db.read(room, body, actor, answer["status"], oid=answer.get("oid"), reason=answer.get("reason"))
        return {**answer, "destination": owner + "/" + repo, "ref": branch}

    def _finish(self, attempt, room, grant, status, reason, **observed):
        metadata = {key: grant[key] for key in ("grant_id", "expires_utc") if key in grant}
        return self.db.finish(attempt, status, reason, **observed, **metadata,
                              completion_state=self.grants.state(grant.get("grant_id"), room),
                              admission_only=True, may_complete_after_expiry=True)

    def prune(self, attempt):
        """P23-245: remove the stage of an attempt whose result is recorded. Never raises: cleanup changes no result and stops no recovery."""
        try:
            if self.db.terminal(attempt):
                self.engine.prune(attempt)
        except Exception:
            self._warn_stage()

    def _warn_stage(self):
        try:
            self.warn(STAGE_WARNING)            # fixed text: no id, path or filesystem error string leaves
        except Exception:
            pass                                # best-effort

    def execute(self, job):
        attempt, room, commit, grant = job["attempt"], job["room"], job["commit"], job["grant"]
        scope = grant["scope"]
        dest = policy.Destination(scope.room_id, scope.owner, scope.repo, scope.account,
                                  pathlib.Path(scope.workspace), scope.directory_id)
        dispatched = False
        def finish(status, reason, **observed):
            result = self._finish(attempt, room, grant, status, reason, **observed)
            self.prune(attempt)                 # reached only once the result and its outbox rows are committed
            return result
        def check_session():
            self.grants.verify(grant["grant_id"], room)
        try:
            with self._lock(room):
                # A waiting request does not inherit its old admission after expiry/revoke.
                check_session()
                deadline = self.engine.now() + git.ATTEMPT_S
                folder = self.engine.root / attempt
                folder.mkdir()
                captured = folder / "input.bundle"
                self.capture(dest.bundle(commit), captured, dest.directory_id, dest.workspace)
                stage = self.engine.stage(captured, commit, attempt, deadline)
                check_session()
                def dispatch():
                    nonlocal dispatched
                    with self.db.lock:
                        check_session()
                        self.db.dispatched(attempt)
                        dispatched = True
                output = self.engine.push(dest, commit, stage, check_session, dispatch, deadline,
                                          ref=job.get("ref", policy.MAIN), expect=job.get("expect"))
                status = output.pop("status")
                return finish(status, output.pop("reason", "GitHub nonforce main receipt"), **output)
        except Refused as error:
            return finish("unknown" if dispatched else "refused", str(error))
        except Exception:
            # Never expose credential-bearing API/process/filesystem exception strings.
            return finish("unknown" if dispatched else "failed", "broker internal operation failed")

    def reject(self, room, body, reason):
        if not isinstance(room, str) or room not in (self.grants.registry.rooms or {}):
            room = "unknown"
        return self.db.finish(self.db.begin(room, body, {}), "refused", reason)

    def recover(self):
        self.engine.sweep_reads()
        for attempt in self.db.unfinished():
            observed = None
            if attempt["repo"] and attempt["account"] and attempt["dispatched"] is not None:
                try:
                    stage = self.engine.root / attempt["id"] / "repo.git"
                    observed = self.engine.head(stage, f"git@github.com:{attempt['repo']}.git", attempt["account"],
                                                 self.engine.now() + git.GIT_S, attempt["ref"] or policy.MAIN)
                except Refused:
                    pass  # An unavailable remote cannot resolve a historical uncertain outcome.
            self.db.finish(attempt["id"], "unknown", "broker restarted; read-only reconciliation, no push retry",
                           after_oid=observed, readback="observed" if observed else "unavailable")
        # Only after that loop: its read-back needs each unfinished attempt's repo.git.
        try:
            stages = self.engine.stages()
        except Exception:
            stages = ()
            self._warn_stage()
        for attempt in stages:
            self.prune(attempt)


class BrokerRuntime:
    def __init__(self, cfg, root, stop):
        self.cfg, self.root, self.stop = cfg, root, stop
        self.db = store.Store(root / "audit.db")
        self.accounts = Accounts(root / "config.json")
        registry = grants.Registry(cfg["registry"], time.monotonic)
        self.grants = grants.Grants(self.db, registry, self.accounts.view, ipc.directory_identity, self.accounts.refs_for)
        self.engine = git.Engine(root / "staging", cfg["git"], cfg["ssh"], root / "known_hosts", self.accounts)
        self.engine.root.mkdir(exist_ok=True)
        self.broker = Broker(self.db, self.grants, self.engine)
        self.bot = telegram.Bot(self.grants, cfg["telegram"]["token"], cfg["telegram"]["user_id"])
        self.queue = queue.Queue(maxsize=16)
        self._bot_lock = threading.RLock()
        self.bot_error = None
        self.error = None

    def worker(self):
        while not self.stop.is_set():
            try:
                job = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.broker.execute(job)
            except Exception:
                self.error = "broker worker failed; durable unfinished attempt requires reconciliation"
            finally:
                self.queue.task_done()

    def sweeper(self):
        """The 5 s registry/account poll: revoke what a changed relevant scope no longer authorizes."""
        while not self.stop.wait(grants.POLL_S):
            try:
                self.grants.sweep()
            except Exception:
                self.error = "grant sweep failed; admission still revalidates each push"

    def background(self):
        try:
            with ipc.bot_lock(self.root / "approval-poll.lock"):
                self._background_locked()
        except Exception:
            if not self.stop.is_set():
                with self._bot_lock:
                    self.bot_error = "approval bot unavailable; service restart required"

    def _send_prompts(self):
        for ask in self.grants.unsent():
            if self.stop.is_set():
                return
            try:
                self.bot.prompt(ask)
            except Exception:
                # The ask stays pending; the next push for it re-sends once (contract 2.7 item 5).
                self.grants.prompt_failed(ask["request_id"])
        for ask in self.grants.expired_prompts():
            if self.stop.is_set():
                return
            self.bot.expire_prompt(ask)

    def _background_locked(self):
        while not self.stop.is_set():
            try:
                self._send_prompts()
                self.bot.poll()
                for row in self.db.outbox():
                    if row["sink"] == "phone":
                        self.db.ack(row["id"], self.bot.mirror(row))
                    elif row["sink"] == "prompt":
                        receipt = self.bot.settle(json.loads(row["body"]))
                        if receipt is None:
                            self.db.prompt_edit_failed(row["id"])
                        else:
                            self.db.ack(row["id"], receipt)
                self.error = None
            except Refused as error:
                self.error = str(error)
                self.stop.wait(2)
            except Exception:
                self.error = "approval or mirror worker failed; no automatic grant"
                self.stop.wait(2)

    def request(self, message):
        policy.fields(message, ("op", "room_id", "body", "actor", "deadline"))
        ipc.remaining(message["deadline"])
        room = policy.name(message["room_id"])
        op = message["op"]
        if op == "push":
            return self.broker.submit(room, message["body"], message["actor"], self.queue.put_nowait,
                                      deadline=message["deadline"])
        if op == "remote_head":
            return self.broker.read_head(room, message["body"], message["actor"], message["deadline"])
        if op == "accounts":                      # a read for the Create form's dropdown: label and owner only, no grant, nothing written
            policy.fields(message["body"], ())
            return {"accounts": self.accounts.labels()}
        if op == "approval_decide":
            policy.fields(message["body"], ("request_id", "action"))
            request = message["body"]["request_id"]
            if not isinstance(request, str) or not re.fullmatch(r"[0-9a-f]{32}", request):
                raise Refused("invalid approval request")
            return self.grants.decide(room, request, message["body"]["action"])
        if op == "grant_extend":
            policy.fields(message["body"], ("hours", "expires_utc"))
            hours, shown = message["body"]["hours"], message["body"]["expires_utc"]
            # Compared, never converted: math.isfinite raises on an integer too large for a float, and that would end the service.
            if type(shown) not in (int, float) or not -math.inf < shown < math.inf:
                raise Refused("invalid grant extension")
            # A refusal is an answer, not an error: the room can then tell "nothing was added" from a reply it lost.
            try:
                extended = self.grants.extend_room(room, hours, shown)
            except Refused as error:
                return {"status": "refused", "room_id": room, "hours": hours, "reason": str(error)}
            return {"status": "extended", "room_id": room, "hours": hours, "expires_utc": extended["expires_utc"]}
        if op == "poll":
            policy.fields(message["body"], ())
            rows = [r for r in self.db.outbox() if r["sink"] == "room" and json.loads(r["body"])["room_id"] == room]
            with self._bot_lock:
                bot_error = self.bot_error
            self.accounts.refresh()
            try:
                control = self.grants.control(room)          # P36-26 C: this room's grant and asks; a failure is its own value, never the poll's
            except Exception:
                control = {"unavailable": "broker control snapshot failed"}
            return {"events": rows[:10],
                    "phone_error": bot_error or self.accounts.error or self.grants.prompt_error(room)
                    or self.db.prompt_error(room) or self.bot.edit_error or self.error,
                    "control": control}
        if op == "ack":
            policy.fields(message["body"], ("event_id", "receipt"))
            allowed = {r["id"] for r in self.db.outbox() if r["sink"] == "room" and json.loads(r["body"])["room_id"] == room}
            event = message["body"]["event_id"]
            if not isinstance(event, str) or event not in allowed:      # an unhashable id would end the service, not refuse
                raise Refused("mirror event not enrolled for room")
            self.db.ack(event, message["body"]["receipt"])
            return {"acked": event}
        raise Refused("unknown push client operation")

    def serve(self):
        self.broker.recover()
        for target, name in ((self.worker, "broker-push-worker"), (self.background, "broker-approval-bot"),
                             (self.sweeper, "broker-grant-sweeper")):
            threading.Thread(target=target, daemon=True, name=name).start()
        peer = ipc.sid("NT SERVICE\\TSaRPushClient")
        if os.name == "nt":
            _, _, _, pipes, _, types = ipc.windows()
            errors = (Refused, types.error)
        else:
            errors = (Refused, OSError)
        while not self.stop.is_set():
            handle = ipc.pipe_server(ipc.BROKER_PIPE, peer)
            try:
                conn = ipc.accept(handle, self.stop)     # a POSIX socket accept hands over the connection; a pipe returns None
                handle = conn if conn is not None else handle
                hello = ipc.receive(handle)
                if ipc.peer_sid(handle) != peer:
                    raise Refused("broker pipe client service identity mismatch")
                policy.fields(hello, ("client_id", "credential", "deadline"))
                ipc.remaining(hello["deadline"])
                policy.name(hello["client_id"])
                configured = self.cfg["clients"].get(hello["client_id"])
                if (configured is None or not isinstance(hello["credential"], str)
                        or not hmac.compare_digest(configured["credential"], hello["credential"])):
                    self.broker.reject("unknown", {}, "protected client authentication refused")
                    raise Refused("protected client authentication refused")
                ipc.send(handle, {"connected": hello["client_id"]}, deadline=hello["deadline"])
                while not self.stop.is_set():
                    message = ipc.receive(handle, timeout=30, stop=self.stop, wait_idle=True)
                    try:
                        reply = {"result": self.request(message)}
                    except Refused as error:
                        if isinstance(message, dict) and message.get("op") == "push":
                            reply = {"result": self.broker.reject(message.get("room_id"), message.get("body"), str(error))}
                        else:
                            reply = {"error": str(error)}
                    reply_deadline = message.get("deadline", time.monotonic() + 10) if isinstance(message, dict) else time.monotonic() + 10
                    ipc.send(handle, reply, deadline=reply_deadline)
            except errors:
                self.error = "protected client disconnected or refused"
            finally:
                ipc.close(handle)


class PreForward(Refused):
    """A client-service refusal made before any byte went to the broker. The reply carries it as `unforwarded`; no other error does."""


class ClientRuntime:
    """Authenticates a room by its bearer credential and forwards the room identity bound to it."""

    def __init__(self, cfg, stop, rooms_path=None):
        self.cfg, self.stop = cfg, stop
        self.rooms_path = pathlib.Path(rooms_path or ROOT / "client" / "rooms.json")
        self.lock = threading.Lock()
        self.broker = None

    @staticmethod
    def _digest(credential):
        return hashlib.sha256(credential.encode("utf-8")).hexdigest()

    def _rooms(self):
        try:
            if not self.rooms_path.exists():
                return {}
            table = json.loads(self.rooms_path.read_text(encoding="utf-8"))
            if not isinstance(table, dict) or not all(isinstance(v, str) for v in table.values()):
                raise ValueError("shape")
            return table
        except (OSError, ValueError):
            raise Refused("room credential store unreadable") from None

    def _write(self, table):
        temporary = self.rooms_path.with_suffix(".new")
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(table, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.rooms_path)

    def authenticate(self, room_id, credential):
        """Only the digest is stored; the stored digest itself is never accepted as a credential."""
        digest = self._rooms().get(room_id)
        # Issued credentials are hex; a lone surrogate would not encode, and that error would end the service.
        if (digest is None or not isinstance(credential, str) or not credential or not credential.isascii()
                or not hmac.compare_digest(digest, self._digest(credential))):
            raise Refused("room authentication refused")

    def register(self, room_id):
        """First contact of a room in the registry, or of the Steward, mints its credential, returned once. Never replaced here.
        The registry is parsed first either way, so an unreadable one still refuses the Steward too."""
        with self.lock:
            try:
                _, rooms = grants.parse_registry(pathlib.Path(self.cfg["registry"]).read_bytes())
            except OSError:
                raise Refused("no room registry") from None
            if room_id not in rooms and room_id != STEWARD:
                raise Refused("room not in registry")
            table = self._rooms()
            if room_id in table:
                raise Refused("room already registered; admin reset-room required")
            credential = secrets.token_hex(32)
            try:
                self._write({**table, room_id: self._digest(credential)})
            except OSError:
                raise Refused("room credential store unwritable") from None
            return {"credential": credential}

    def forward(self, message):
        # Only a refusal raised here, before the broker is touched, is PreForward: the one service error the room may treat as definite.
        try:
            policy.fields(message, ("room_id", "credential", "op", "body", "actor", "deadline"))
            ipc.remaining(message["deadline"])
            room = policy.name(message["room_id"])
            if message["op"] == "register":
                policy.fields(message["body"], ())
            elif message["op"] not in ("push", "poll", "ack", "remote_head", "accounts", "approval_decide", "grant_extend"):
                raise Refused("unknown push client operation")
            else:
                self.authenticate(room, message["credential"])
        except Refused as error:
            raise PreForward(str(error)) from None
        deadline = min(message["deadline"], time.monotonic() + 10)
        message = dict(message, deadline=deadline)
        if message["op"] == "register":
            return self.register(room)
        try:
            if self.broker is None:
                self.broker = ipc.connect(ipc.BROKER_PIPE, ipc.sid("NT SERVICE\\TSaRPushBroker"), deadline=deadline)
                ipc.send(self.broker, {"client_id": self.cfg["client_id"], "credential": self.cfg["credential"],
                                      "deadline": deadline}, deadline=deadline)
                if ipc.receive(self.broker, deadline=deadline, stop=self.stop).get("connected") != self.cfg["client_id"]:
                    raise Refused("protected session bind failed")
            ipc.send(self.broker, {k: message[k] for k in ("op", "room_id", "body", "actor", "deadline")}, deadline=deadline)
            reply = ipc.receive(self.broker, deadline=deadline, stop=self.stop)
            ipc.remaining(deadline)
        except Exception:
            if self.broker is not None:
                ipc.close(self.broker)
            self.broker = None
            raise Refused("protected broker connection lost; no retry") from None
        if "error" in reply:
            raise Refused(reply["error"])
        return reply["result"]

    def serve(self):
        errors = (Refused,)
        if os.name == "nt":
            _, _, _, pipes, _, types = ipc.windows()
            errors = (Refused, types.error)
        else:
            errors = (Refused, OSError)
        while not self.stop.is_set():
            handle = ipc.pipe_server(ipc.CLIENT_PIPE, self.cfg["room_user_sid"])
            try:
                conn = ipc.accept(handle, self.stop)     # a POSIX socket accept hands over the connection; a pipe returns None
                handle = conn if conn is not None else handle
                message = ipc.receive(handle)
                if ipc.peer_sid(handle) != self.cfg["room_user_sid"]:
                    raise Refused("room process user SID mismatch")
                try:
                    result = self.forward(message)
                    ipc.send(handle, {"result": result}, deadline=message["deadline"])
                except Refused as error:
                    reply_deadline = message.get("deadline", time.monotonic() + 10) if isinstance(message, dict) else time.monotonic() + 10
                    reply = {"error": str(error)}
                    if isinstance(error, PreForward):
                        reply["unforwarded"] = True
                    ipc.send(handle, reply, deadline=reply_deadline)
            except errors:
                if self.broker is not None:
                    ipc.close(self.broker)
                    self.broker = None
            finally:
                ipc.close(handle)


def service_classes():
    import servicemanager
    import win32service
    import win32serviceutil
    class Base(win32serviceutil.ServiceFramework):
        def __init__(self, args):
            super().__init__(args)
            self.stop = threading.Event()

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            self.stop.set()
            if hasattr(self, "runtime"):
                runtime = self.runtime
                if isinstance(runtime, BrokerRuntime):
                    runtime.grants.stop()
                elif runtime.broker is not None:
                    runtime.broker.Close()
                    runtime.broker = None

        def SvcDoRun(self):
            root = ROOT / self.kind
            try:
                expected = ipc.sid("NT SERVICE\\" + self._svc_name_)
                if ipc.current_sid() != expected:
                    raise Refused("push service not running under its protected identity")
                ipc.require_protected(root, [expected])
                ipc.require_protected(root / "config.json", [expected])
                runtime = pathlib.Path(__file__).resolve().parent
                for path in (ROOT, ROOT / "app", runtime, pathlib.Path(__file__)):
                    ipc.require_admin_code(path)
                cfg = policy.load(root / "config.json")
                if not isinstance(cfg.get("registry"), str) or not pathlib.PureWindowsPath(cfg["registry"]).is_absolute():
                    raise Refused("installed room registry path not absolute")
                if self.kind == "broker":
                    for key in ("git", "ssh"):
                        executable = pathlib.Path(cfg[key])
                        if not executable.is_absolute():
                            raise Refused("installed Git/SSH path not absolute")
                        ipc.require_admin_code(executable, skip_inherit_only=True)
                        ipc.require_admin_code(executable.parent, skip_inherit_only=True)
                    ref_rows(cfg.get("refs"))
                    for account_id, row in account_rows(cfg["accounts"]).items():
                        if pathlib.Path(row["key"]) != root / (account_id + ".key"):
                            raise Refused("account credential outside broker storage")
                        ipc.require_protected(row["key"], [expected])
                    ipc.require_protected(root / "known_hosts", [expected])
                    bot_cfg = cfg["telegram"]
                    if bot_cfg["bot_id"] == bot_cfg["room_bot_id"]:
                        raise Refused("broker bot must differ from room text bot")
                elif (root / "rooms.json").exists():
                    ipc.require_protected(root / "rooms.json", [expected])
                self.runtime = BrokerRuntime(cfg, root, self.stop) if self.kind == "broker" else ClientRuntime(cfg, self.stop)
                self.runtime.serve()
            except Exception:
                servicemanager.LogErrorMsg(self._svc_name_ + ": protected runtime unavailable; no fallback")
                raise
    class BrokerService(Base):
        _svc_name_ = "TSaRPushBroker"
        _svc_display_name_ = "TSaR protected GitHub push broker"
        kind = "broker"
    class ClientService(Base):
        _svc_name_ = "TSaRPushClient"
        _svc_display_name_ = "TSaR protected push client session"
        kind = "client"
    return BrokerService, ClientService


def run(kind, stop=None):
    """POSIX entry: serve one push service in the foreground as this user; launchd keeps it alive.

    The Windows SCM host is service_classes(). launchd runs a plain program, so this repeats the same
    startup checks SvcDoRun makes (identity, protected stores, installed code, config) and serves until
    SIGTERM. It is not used on Windows.
    """
    if os.name == "nt":
        raise SystemExit("the POSIX runner is for launchd; Windows uses pushbroker.host")
    if kind not in ("broker", "client"):
        raise SystemExit("usage: python -m pushbroker.service run broker|client")
    if stop is None:
        stop = threading.Event()
        import signal
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                signal.signal(signum, lambda *_: stop.set())
    root = ROOT / kind
    expected = ipc.sid("NT SERVICE\\TSaRPush" + kind.title())     # the uid on POSIX
    if ipc.current_sid() != expected:
        raise Refused("push service not running under its protected identity")
    ipc.require_protected(root, [expected])
    ipc.require_protected(root / "config.json", [expected])
    runtime = pathlib.Path(__file__).resolve().parent
    for path in (ROOT, runtime, pathlib.Path(__file__)):
        ipc.require_admin_code(path)
    cfg = policy.load(root / "config.json")
    registry = cfg.get("registry") if isinstance(cfg, dict) else None
    if not isinstance(registry, str) or not pathlib.Path(registry).is_absolute():
        raise Refused("installed room registry path not absolute")
    cfg = keychain.hydrate(cfg, kind)         # Keychain references become the secrets; a bad one refuses here
    runtime_object = BrokerRuntime(cfg, root, stop) if kind == "broker" else ClientRuntime(cfg, stop)
    try:
        runtime_object.serve()
    finally:
        if isinstance(runtime_object, BrokerRuntime):
            runtime_object.grants.stop()
        elif runtime_object.broker is not None:
            ipc.close(runtime_object.broker)
            runtime_object.broker = None


if os.name == "nt":
    # SCM resolves module attributes only in a provisioned runtime with its dependency.
    try:
        BrokerService, ClientService = service_classes()
    except ImportError:
        pass


if __name__ == "__main__":
    if sys.argv[1:2] == ["run"] and len(sys.argv) == 3:
        run(sys.argv[2])
    else:
        raise SystemExit("usage: python -m pushbroker.service run broker|client")
