"""A chair's own handoff request (oc#45 slice 1: _scratch/plans/oc45/design.md; oc room:12349, 15576; cxc2 room:12393,
15550; occ room:12415/12444).

    reqs = Requests(room, occupancy, origin)
    reqs.file(chair, source, doc)      -> {request, state[, joined]}; Refused or Conflict by name. source: self | cockpit
                                          | lifecycle. The room tool, the cockpit route and the lifecycle watch all file
                                          here; nothing else calls occupancy.handoff.
    reqs.cancel(chair)                 a pending request -> cancelled; None when there is none
    reqs.poke(chair)                   a turn ended: a pending request may start now
    reqs.pass_()                       each bridge pass: start, observe, alarm, retention
    reqs.restore()                     at boot, AFTER occupancy.restore
    reqs.reviews() / put_review(k, r)  P13-6's pending drift reviews (room/drift.py), in this file's own `reviews` table

THE DOCUMENT is the caller's by an authenticated-namespace rule, never by a claimed owner (oc room:15576): under the
chair's own work\\ (resolve.chair_work), or directly in <its tree>\\_scratch\\handoff\\ named <chair>_*.md. The
lifecycle orders <chair>_<full session>.md there; the old root handoff_<session8>.md remains accepted for pending orders.
It is read ONCE
(snapshot.snapshot_doc), its bytes kept at rest in the room's state (<STATE>\\requests\\<id>.doc) and re-verified before
the start and at restore; a mismatch fails the request closed. Events carry the id, kind, state, sha256 and size, never
the contents.

ONE request per {chair, generation}: the same kind and document again joins it; anything else is a visible
`request_conflict` and the first stands.

STATES  pending -> starting -> activated -> acked -> wrapped
        side exits: cancelled (pending only) · refused (occupancy said no) · failed (the start failed, the occupant
        changed, the bytes changed, or a restart caught it starting) · ack_timeout (occupancy.not_going posts the one alarm;
        the lease stays and the ack still counts)
        recovery (oc g61 room:43474/43519): starting -> recovering when its FIRST candidate fails, then -> pending
        (attempt 2, a fresh candidate) only on that candidate's recorded, proven stop; an unproven stop, a second
        failure, or a restart that cannot prove the stop -> failed, the OC told and one A1 on the owner's Desk
`starting` is written BEFORE occupancy.handoff is called: it is the intent, and the claim that one thread starts it.
Every later state is read off the log, carried by the request id: occupant_candidate, occupant_activated,
occupant_candidate_failed, the successor's say to <chair>.prev citing the sha (its ack), handoff_lease_closed. So a
restart replays the same evidence and never starts a second candidate: a request still `starting` after a boot has
failed, because occupancy.restore burned its candidate.
"""
import copy
import datetime
import hashlib
import math
import os
import secrets
import threading
import time

from . import commands, config, db, handoff_override, handoff_status, jsonstore, resolve, roles, roomconfig, steward_emit
from .adapter import AdapterError
from .occupancy import LEASE_IDLE_S, RECONCILE_MAX_S, Refused as OccupancyRefused
from .snapshot import SnapshotError, snapshot_doc

KINDS = ("handoff",)                      # slice 2 adds "tcp"
SOURCES = ("self", "cockpit", "lifecycle")
TERMINAL = frozenset({"wrapped", "cancelled", "refused", "failed"})


class Refused(Exception):
    """A request the room will not take, by name: HTTP 409, or the room tool's error."""


class Conflict(Refused):
    """Another request already holds this chair and generation; it stands."""

    def __init__(self, why, request):
        super().__init__(why)
        self.request = request


def _rowid(event_id):
    return int(str(event_id).split(":", 1)[1])


class Requests:
    def __init__(self, room, occupancy, origin, path=None, docs=None, chairs_root=None, clock=time.time):
        self.room, self.occ, self.origin, self.clock = room, occupancy, origin, clock
        self.path, self.docs = str(path or config.REQUESTS), str(docs or config.REQUEST_DOCS)
        self.chairs_root = chairs_root
        self._lock = threading.RLock()
        self._cursor = {}                  # request id -> the log rowid its evidence is read to (a restart re-reads)
        self._handoff_closed = set()       # accepted closures only; a restart re-derives these from steward_emit's log
        self.status_of = lambda chair: None  # wired to live roster, turn and transcript in __main__

    # ---- the record ----------------------------------------------------------------------------------------------
    def _all(self):
        return copy.deepcopy(jsonstore.load(self.path).get("requests") or {})

    def _cached(self):
        """The cached request table, READ ONLY: get and open_for select from it and copy only what they return, so the
        hot roster and bridge readers do not deep-copy every request ever filed (jsonstore.peek)."""
        return jsonstore.peek(self.path).get("requests") or {}

    def _save(self, reqs):
        data = jsonstore.load(self.path)
        data["requests"] = reqs
        jsonstore.write_atomic(self.path, data)

    def _holds(self):
        return dict(jsonstore.peek(self.path).get("holds") or {})

    def _hold_event(self, chair, event, body, **meta):
        db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system", arc=self.room._arc(chair),
                  body=body, meta=dict(meta, event=event, chair=chair))

    def hold_for(self, chair):
        """Current effective override, or None. A safety exit is durable and logged once."""
        with self._lock:
            hold = self._holds().get(chair)
            if not hold:
                return None
            signals = self.status_of(chair)
            if signals is None:
                return None  # no roster yet during boot; never treat the hold as active
            active, why = handoff_override.status(hold, **signals)
            if active:
                return copy.deepcopy(hold)  # callers never receive jsonstore.peek's cached object
            self._clear_hold(chair, why)
            return None

    def _clear_hold(self, chair, why):
        data = jsonstore.load(self.path)
        hold = (data.get("holds") or {}).pop(chair, None)
        if hold:
            jsonstore.write_atomic(self.path, data)
            self._hold_event(chair, "handoff_override_cleared", f"{chair}: the owner's handoff hold ended: {why}",
                             generation=hold["generation"], session=hold["session"], why=why)
        return hold

    def clear_hold(self, chair, why="cleared by the owner"):
        with self.occ.chair_lock(chair), self._lock:
            return self._clear_hold(chair, why)

    def set_hold(self, chair, *, until_turn=None, until_pct=None, expires_at=None):
        """The owner's SET: cancel every pending request and install the hold in one replace."""
        with self.occ.chair_lock(chair), self._lock:
            cur = self.occ.ref(chair)
            signals = self.status_of(chair)
            if cur is None or signals is None or (until_turn is None) == (until_pct is None):
                raise self._refuse(chair, "cockpit", "hold needs a live chair and exactly one turn or context target")
            if (type(expires_at) not in (int, float) or not math.isfinite(expires_at) or
                    expires_at <= self.clock()):
                raise self._refuse(chair, "cockpit", "hold expiry must be in the future")
            probe = {"chair": chair, "generation": cur.generation, "session": cur.session_id,
                     "until_turn": None, "until_pct": None, "expires_at": expires_at, "by": "jake"}
            active, why = handoff_override.status(probe, **signals)
            if not active:
                raise self._refuse(chair, "cockpit", f"hold refused: {why}")
            if until_turn is not None and (type(until_turn) is not int or until_turn <= signals["turn"]):
                raise self._refuse(chair, "cockpit", "hold turn must exceed the current turn")
            safety = signals.get("safety", handoff_override.SAFETY_PCT)   # status() above already refused an unusable one
            if until_pct is not None and (type(until_pct) not in (int, float) or not math.isfinite(until_pct) or
                                          until_pct <= signals["pct"] or until_pct >= safety):
                raise self._refuse(chair, "cockpit", f"hold context target must exceed current use and stay below {safety:g}%")
            hold = {"chair": chair, "generation": cur.generation, "session": cur.session_id,
                    "until_turn": until_turn, "until_pct": until_pct, "expires_at": expires_at, "by": "jake"}
            if self.occ.ref(chair, "candidate") or self.occ.ref(chair, "prev"):
                raise self._refuse(chair, "cockpit", "a handoff candidate already started")
            data = jsonstore.load(self.path)
            reqs = data.get("requests") or {}
            opened = [r for r in reqs.values() if r["chair"] == chair and r["generation"] == cur.generation
                      and r["state"] not in TERMINAL]
            started = [r for r in opened if r["state"] != "pending"]
            if started:
                raise self._refuse(chair, "cockpit", f"handoff request {started[0]['id']} already started")
            cancelled = []
            for r in opened:
                r["state"] = "cancelled"
                r["why"] = "the owner set a handoff hold before it started"
                r["ended_at"] = self.clock()
                r["marks"].append({"state": "cancelled", "at": self.clock()})
                cancelled.append(r["id"])
            data.setdefault("holds", {})[chair] = hold
            jsonstore.write_atomic(self.path, data)
        for rid in cancelled:
            self._event(reqs[rid], "request_cancelled", f"{chair}: handoff request {rid} cancelled by the owner's hold")
        self._hold_event(chair, "handoff_override_set", f"{chair}: the owner held the handoff until "
                         f"{'turn ' + str(until_turn) if until_turn is not None else str(until_pct) + '% context'}; "
                         f"cancelled {', '.join(cancelled) or 'no request'}", generation=cur.generation,
                         session=cur.session_id, cancelled=cancelled)
        return {"hold": hold, "cancelled_requests": cancelled}

    # ---- a live OC's pending replacement target (oc#264): the owner's pick, held until a handoff promotes it ------------------
    def set_target(self, chair, vendor, models, launch, note=None, by=None):
        """Record the pick (`launch` is its validated chair_row) and order the OC to hand off. Setting it again is the retry.
        The registry, adapters and seating wait for the promotion. `note`: the order's own words, for a target the owner did not
        pick (a vendor update's candidate binary, P11-14), so neither the event nor the order claims he did.
        `by` (P37-19) is who picked it: only server._target passes "jake", and the same-vendor REV/OC check at promotion is
        waived for that alone; None or any other value is checked. It rides the target frozen into the handoff request."""
        with self._lock:
            data = jsonstore.load(self.path)
            row = {"vendor": vendor, "models": dict(models), "launch": launch, "rev": int(self.clock() * 1000),
                   "at": self.clock(), "by": by}
            data["targets"] = {**(data.get("targets") or {}), chair: row}
            jsonstore.write_atomic(self.path, data)
        model = launch["models"].get(vendor) or "the default model"
        self._hold_event(chair, "oc_target_pending", note or f"the owner picked {vendor} ({model}) for the next {chair}; it stays "
                         "pending until a handoff promotes it", vendor=vendor, models=row["models"], rev=row["rev"])
        db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="say", arc=self.room._arc(chair),
                  body=(f"{note} Finish what you are on, then hand off now. If its boot fails you stay in charge." if note else
                        f"The owner is replacing you: your successor boots on {vendor} ({model}). Finish what you are on, then hand "
                        f"off now. If its boot fails you stay in charge."),
                  meta={"event": "oc_target_order", "chair": chair, "rev": row["rev"]})
        return row

    def clear_target(self, chair, why, rev=None):
        """Drop the pending target (`rev`: only if it is still that pick). -> the dropped row, or None."""
        with self._lock:
            data = jsonstore.load(self.path)
            row = (data.get("targets") or {}).get(chair)
            if row is None or (rev is not None and row["rev"] != rev):
                return None
            data["targets"] = {c: t for c, t in data["targets"].items() if c != chair}
            jsonstore.write_atomic(self.path, data)
        self._hold_event(chair, "oc_target_cleared", f"{chair}: the pending {row['vendor']} target is gone: {why}",
                         vendor=row["vendor"], rev=row["rev"], why=why)
        return row

    def target_for(self, chair):
        """The owner's pending target for `chair` {vendor, models, launch, rev, at}, or None. A copy."""
        with self._lock:
            return copy.deepcopy((jsonstore.peek(self.path).get("targets") or {}).get(chair))

    # ---- the drift review's pending records (P13-6, room/drift.py): before filing, so no request state -------------
    def reviews(self):
        with self._lock:
            return dict(jsonstore.load(self.path).get("reviews") or {})

    def put_review(self, key, rec):
        """`rec` None drops the record. -> the record already under `key`, which then stands, or None."""
        with self._lock:
            data = jsonstore.load(self.path)
            table = data["reviews"] = dict(data.get("reviews") or {})     # load's copy is shallow: never edit its cache
            if rec is not None and key in table:
                return table[key]
            if rec is None:
                table.pop(key, None)
            else:
                table[key] = rec
            jsonstore.write_atomic(self.path, data)
        return None

    # ---- a late drift verdict held for the generation that follows the one it reviewed (oc#225), keyed by its request ----
    def late(self):
        with self._lock:
            return dict(jsonstore.load(self.path).get("late") or {})

    def put_late(self, key, rec):
        """Hold `rec` (sent False), dropping every row already sent so the table does not grow."""
        with self._lock:
            data = jsonstore.load(self.path)
            table = {k: v for k, v in (data.get("late") or {}).items() if not v.get("sent")}
            table[key] = dict(rec, sent=False)
            data["late"] = table
            jsonstore.write_atomic(self.path, data)

    def claim_late(self, key):
        """Mark the row sent, durably, BEFORE its say: a restart or a second activation then finds it sent. -> the row, or
        None when it is gone or already claimed."""
        with self._lock:
            data = jsonstore.load(self.path)
            table = dict(data.get("late") or {})
            row = table.get(key)
            if row is None or row.get("sent"):
                return None
            table[key] = dict(row, sent=True)
            data["late"] = table
            jsonstore.write_atomic(self.path, data)
            return row

    def get(self, rid):
        with self._lock:
            return copy.deepcopy(self._cached().get(rid))

    def snapshot(self):
        """Every request record, copied under the lock: the read-only view the Steward's state export projects."""
        with self._lock:
            return list(self._all().values())

    def open_for(self, chair):
        """The chair's requests not yet finished, oldest first."""
        with self._lock:
            return copy.deepcopy(sorted((r for r in self._cached().values()
                                         if r["chair"] == chair and r["state"] not in TERMINAL),
                                        key=lambda r: r["created_at"]))

    def _mark(self, r, state, **fields):
        """One durable transition and its event. -> the request as written. A request already in a terminal state is never
        moved (a cancel that landed between a caller's read and this write stands): it is returned as stored, no event."""
        with self._lock:
            reqs = self._all()
            r = reqs[r["id"]]
            if r["state"] in TERMINAL and state != r["state"]:
                return r
            r.update(fields, state=state)
            r["marks"].append({"state": state, "at": self.clock()})
            if state in TERMINAL:
                r["ended_at"] = self.clock()
            self._save(reqs)
        why = f": {r['why']}" if fields.get("why") else ""
        self._event(r, f"request_{state}", f"{r['chair']}: {r['kind']} request {r['id']} is {state}{why}")
        return r

    def _update(self, r, **fields):
        with self._lock:
            reqs = self._all()
            reqs[r["id"]].update(fields)
            self._save(reqs)
            return reqs[r["id"]]

    def _request_arc(self, r):
        return r.get("arc") or self.room._arc(r["chair"])

    def _event(self, r, event, body, **meta):
        return db.record(self.room.log, self.room.store, frm="room", to=[r["chair"]], kind="system", arc=self._request_arc(r),
                         body=body, meta=dict(meta, event=event, chair=r["chair"], request=r["id"], kind=r["kind"],
                                              state=r["state"], generation=r["generation"],
                                              sha256=r["doc"]["sha256"], size=r["doc"]["size"]))

    def _refuse(self, chair, source, why):
        db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system", arc=self.room._arc(chair),
                  body=f"{chair}: a handoff request was refused: {why}",
                  meta={"event": "request_refused", "chair": chair, "source": source, "why": why})
        return Refused(why)

    # ---- the bytes at rest -----------------------------------------------------------------------------------------
    def _doc_path(self, rid):
        return os.path.join(self.docs, f"{rid}.doc")

    def _keep(self, rid, data):
        os.makedirs(self.docs, exist_ok=True)
        path = self._doc_path(rid)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)

    def _bytes_ok(self, r):
        try:
            with open(self._doc_path(r["id"]), "rb") as fh:
                data = fh.read()
        except OSError:
            return False
        return len(data) == r["doc"]["size"] and hashlib.sha256(data).hexdigest() == r["doc"]["sha256"]

    # ---- whose document --------------------------------------------------------------------------------------------
    def _owned(self, chair, cur, doc, source):
        if not isinstance(doc, str) or not doc.strip():
            raise self._refuse(chair, source, "handoff document missing: no path given")
        ws = os.path.abspath(str(self.occ.seating.workspace(chair)))
        path = os.path.abspath(doc if os.path.isabs(doc) else os.path.join(ws, doc))
        nc = os.path.normcase
        parent, base = nc(os.path.dirname(path)), os.path.basename(path).lower()   # the name namespace folds on every OS; the path does not
        if resolve.chair_work_path(path, self.chairs_root) == chair:       # a structured path, as given (oc room:16388)
            return path
        if (parent == nc(os.path.join(ws, "_scratch", "handoff")) and base.startswith(chair.lower() + "_")
                and base.endswith(".md")):
            return path
        if cur.session_id and parent == nc(ws) and base == f"handoff_{str(cur.session_id)[:8]}.md".lower():
            return path                     # pending orders written before the full-id lifecycle path was installed
        raise self._refuse(chair, source, f"handoff document {path} is not {chair}'s: it goes in {chair}'s own work "
                                          f"folder, in {os.path.join(ws, '_scratch', 'handoff')} named {chair}_*.md, "
                                          f"or at {ws} named handoff_<your session, 8>.md for an older order")

    # ---- filing ---------------------------------------------------------------------------------------------------
    def file(self, chair, source, doc, kind="handoff", changelog=None, cap=None):
        """`changelog`: an OC handoff's PROPOSED digest (ledger.digest), named in the filed event so the Desk finds it
        without opening the doc (oc room:73633). `cap`: a chair's own doc= is held to it (oc#187); a room-rendered
        document, and the cockpit and Desk routes, keep HANDOFF_DOC_CAP."""
        if kind not in KINDS:
            raise Refused(f"a {kind!r} request is not built yet; the room takes {list(KINDS)}")
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
        cur = self.occ.ref(chair)
        if cur is None:
            raise self._refuse(chair, source, f"{chair} has no occupant to hand off")
        path = self._owned(chair, cur, doc, source)
        try:
            snap = snapshot_doc(path, cap or config.HANDOFF_DOC_CAP)
        except SnapshotError as e:
            raise self._refuse(chair, source, f"handoff {e}") from None
        g = cur.generation
        with self._lock:
            if source != "cockpit" and self.hold_for(chair):
                raise self._refuse(chair, source, "the owner is holding this generation's handoff; ask the owner to clear it")
            reqs = self._all()
            for r in sorted(reqs.values(), key=lambda r: r["created_at"]):
                if r["chair"] != chair or r["generation"] != g or r["state"] in TERMINAL:
                    continue
                if r["kind"] == kind and r["doc"]["sha256"] == snap["sha256"]:
                    if source != r["source"] and source not in r.get("joined_by", []):
                        r.setdefault("joined_by", []).append(source)
                        self._save(reqs)
                    return {"request": r["id"], "state": r["state"], "joined": True}
                self._event(r, "request_conflict", f"{chair}: {source} asked for a {kind} request (sha256 "
                            f"{snap['sha256'][:16]}), but {r['id']} ({r['kind']}, {r['state']}) holds generation {g}; "
                            "it stands", by=source, other_kind=kind, other_sha256=snap["sha256"])
                raise Conflict(f"{chair} generation {g} already has request {r['id']} ({r['kind']}, {r['state']}); "
                               "it stands", r["id"])
            rid = f"rq-{chair}-g{g}-{secrets.token_hex(4)}"
            self._keep(rid, snap["bytes"])
            now = self.clock()
            r = {"id": rid, "kind": kind, "source": source, "chair": chair, "arc": self.room._arc(chair), "generation": g,
                 "session_id": cur.session_id, "created_at": now, "state": "pending",
                 "marks": [{"state": "pending", "at": now}], "doc": {"path": path, "sha256": snap["sha256"],
                                                                      "size": snap["size"]},
                 "candidate": None, "why": None, "target": self.target_for(chair)}   # oc#264: frozen at filing
            r["oc_exchange"] = roles.is_owner(roomconfig.current().roles_of(chair))
            reqs[rid] = r
            if source == "cockpit":
                data = jsonstore.load(self.path)
                old_hold = (data.get("holds") or {}).pop(chair, None)
                data["requests"] = reqs
                jsonstore.write_atomic(self.path, data)
                if old_hold:
                    self._hold_event(chair, "handoff_override_cleared",
                                     f"{chair}: the owner's handoff hold ended: the owner requested a handoff from the cockpit",
                                     generation=old_hold["generation"], session=old_hold["session"],
                                     why="the owner requested a handoff from the cockpit")
            else:
                self._save(reqs)
            ev = self._event(r, "request_filed", f"{chair} generation {g}: {kind} request {rid} filed by {source} "
                             f"({path}, sha256 {snap['sha256'][:16]})"
                             + (f"; proposed changelog digest {changelog}" if changelog else ""),
                             source=source, path=path, changelog=changelog)
            self._update(r, from_row=_rowid(ev["id"]))
        self.poke(chair)
        if r["oc_exchange"]:        # G28 S2: the filing is durable; an OC's handoff refreshes the Steward's brief (a no-wake event)
            steward_emit.emit(self.room.log, self.room.store, r["arc"], "handoff", {"chair": chair, "request_ref": rid})
        r = self.get(rid)
        return {"request": rid, "state": r["state"]}

    def cancel(self, chair, by="cockpit"):
        """The cockpit's cancel (or an OC's `seat cancel_handoff`, `by` it), for a request that has not activated (pending, starting or recovering): it is TERMINAL, never a
        failure to retry. -> {cancelled_request: id}, or None when the chair has no such request, or its successor was
        activated first (the route then closes a lease as it always has). One section under the chair's lock, then the
        request's (the room's order, as set_hold): activation takes the same lock, so exactly one of them wins; a candidate
        already reserved is removed here, and handoff's `wanted` refuses one not yet reserved (oc#286)."""
        with self.occ.chair_lock(chair), self._lock:
            open_ = [r for r in self.open_for(chair) if r["state"] in ("pending", "starting", "recovering")]
            if not open_:
                return None
            r = open_[0]
            if r["state"] != "pending":
                cur = self.occ.ref(chair)
                if cur is None or cur.generation != r["generation"]:
                    return None                       # the successor was activated first; _observe will see it
            who = "from the cockpit" if by == "cockpit" else f"by {by} via room seat tool"
            r = self._mark(r, "cancelled", why=f"cancelled {who} before it activated")
            if self.occ.ref(chair, "candidate") is not None:
                self.occ.cancel(chair)
        return {"cancelled_request": r["id"]}

    # ---- starting ---------------------------------------------------------------------------------------------------
    def _idle(self, chair):
        outstanding = self.occ.approvals.outstanding(chair) if getattr(self.occ, "approvals", None) else 0
        return self.occ.state(chair) == "idle" and not outstanding

    def _boots_while_busy(self, chair):
        return roles.has_behavior(roomconfig.current().roles_of(chair), "ledger_handoff")

    def poke(self, chair, *_):
        """A turn ended (activity.on_turn_end's shape), or a request was just filed: try the chair's pending one."""
        for r in self.open_for(chair):
            if r["state"] == "pending":
                self._try_start(r)

    def _try_start(self, r):
        chair = r["chair"]
        with self._lock:
            r = self.get(r["id"])
            if r is None or r["state"] != "pending":
                return r                          # another thread claimed it
            if self.hold_for(chair):
                return self._mark(r, "cancelled", why="the owner's handoff hold superseded this pending request")
            cur = self.occ.ref(chair)
            if cur is None or cur.generation != r["generation"]:
                return self._mark(r, "failed", why="the occupant that filed it no longer holds the chair")
            if not self._bytes_ok(r):
                return self._mark(r, "failed", why="its snapshot bytes changed at rest")
            busy_ok = self._boots_while_busy(chair)
            if not busy_ok and not self._idle(chair):
                return r                          # it waits for the chair's turn end
            r = self._mark(r, "starting")         # the intent and the claim, durable before the spawn
        record = {"path": r["doc"]["path"], "sha256": r["doc"]["sha256"], "bytes": r["doc"]["size"], "request": r["id"],
                  "oc_exchange": r.get("oc_exchange", False)}
        try:
            self.occ.handoff(chair, self.origin, record, busy_ok=busy_ok, target=(r.get("target") or {}).get("launch"),
                             target_by=(r.get("target") or {}).get("by"), wanted=lambda: (self.get(r["id"]) or {}).get("state") == "starting")
        except OccupancyRefused as e:
            if not busy_ok and not self._idle(chair):
                return self._mark(r, "pending", why=None)       # it went busy between the check and the start
            return self._mark(r, "refused", why=str(e))
        except AdapterError as e:
            # The log decides, so a start that did activate is never reported failed (Fable F1, oc g42 room:27724). A
            # candidate's refused ignition no longer raises here: _advance retries it each pass (oc#88).
            r = self._observe(r)
            return r if r["state"] != "starting" else self._mark(r, "failed", why=e.detail)
        return self._observe(r)

    # ---- the evidence ----------------------------------------------------------------------------------------------
    def _observe(self, r):
        """Read the log after this request's cursor and move it on what happened, in order."""
        rid, chair, prev = r["id"], r["chair"], f"{r['chair']}.prev"
        for ev in self.room.log.since(self._cursor.get(rid, r.get("from_row", 0))):
            row = _rowid(ev["id"])
            self._cursor[rid] = row
            r = self.get(rid)
            if r["state"] in TERMINAL:
                break
            m = ev.get("meta") or {}
            mine = m.get("request") == rid
            if mine and m.get("event") == "occupant_candidate":
                r = self._update(r, candidate=m.get("generation"))
            elif mine and m.get("event") == "occupant_activated" and r["state"] == "starting":
                r = self._mark(r, "activated", successor=m.get("generation"), activated_at=self.clock(),
                               activated_row=row)
                if r.get("target"):         # oc#264: promoted. A newer pick (another rev) stays pending.
                    self.clear_target(chair, f"promoted at generation {m.get('generation')}", r["target"]["rev"])
            elif (m.get("event") == "occupant_candidate_failed" and m.get("chair") == chair and r["state"] == "starting"
                  and r.get("candidate") is not None and m.get("generation") == r["candidate"]):
                if r.get("attempt", 1) >= 2:
                    r = self._fail_final(r, f"its second candidate did not activate: {m.get('why')}")
                else:
                    r = self._mark(r, "recovering", failed_candidate=r["candidate"],
                                   why=f"its candidate did not activate ({m.get('why')}); one fresh retry once its stop "
                                       "is proven")
                    self._tell_oc(r, f"{chair} generation {r['candidate']} did not activate ({m.get('why')}). It is "
                                     "being stopped; a fresh candidate starts once the stop is proven.")
            elif (r["state"] == "recovering" and m.get("event") == "occupant_stopped" and m.get("chair") == chair
                  and m.get("generation") == r.get("failed_candidate")):
                # The retry is gated on PROOF, for this exact generation: the failure is recorded before its stop runs
                # (cxc2 room:43498, oc g61 43519). An unproven stop, or bytes changed at rest, fails closed.
                if not (m.get("stop") or {}).get("proven"):
                    r = self._fail_final(r, f"generation {r['failed_candidate']}'s stop was not proven: "
                                            f"{(m.get('stop') or {}).get('not stopped', m.get('stop'))}")
                elif not self._bytes_ok(r):
                    r = self._fail_final(r, "its snapshot bytes changed at rest")
                else:
                    # from_row moves past the lineage, so a restart's replay starts after it and never re-reads the
                    # first candidate's failure as the retry's.
                    r = self._mark(r, "pending", attempt=2, candidate=None, retry_of=r["failed_candidate"], why=None,
                                   from_row=row)
            elif (r["state"] in ("activated", "ack_timeout") and ev.get("from") == chair and prev in (ev.get("to") or [])
                  and ev.get("kind") in ("say", "report") and r["doc"]["sha256"][:16] in (ev.get("body") or "")
                  and (not r.get("oc_exchange") or m.get("handoff_generation") == r.get("successor"))):
                r = self._mark(r, "acked", ack=ev["id"], acked_at=m.get("handoff_at", self.clock()))
                self.occ.close_lease(chair, "handoff done", on_ack=True)  # an away/dormant OC keeps its lease
            elif (r.get("oc_exchange") and r["state"] == "acked" and not r.get("exchange_result")
                  and ev.get("from") == prev and ev.get("to") == [chair]
                  and m.get("handoff_generation") == r["generation"]
                  and m.get("handoff_result", {}).get("request") == rid
                  and m["handoff_result"].get("sha256") == r["doc"]["sha256"][:16]
                  and m["handoff_result"].get("successor") == r.get("successor")
                  and m["handoff_result"].get("status") in ("confirmed", "corrected")
                  and row > _rowid(r["ack"])):
                r = self._update(r, exchange_result=ev["id"], exchange_status=m["handoff_result"]["status"])
            elif (m.get("event") == "handoff_lease_closed" and m.get("chair") == chair
                  and m.get("generation") == r["generation"] and r["state"] in ("activated", "ack_timeout", "acked")):
                r = self._mark(r, "wrapped", why=m.get("why"), exchange=m.get("exchange"))
        return r

    def exchange_result_meta(self, who, to, body):
        """Only a live predecessor's unquoted first line can carry the result control."""
        chair, generation = getattr(who, "chair", None), getattr(who, "generation", None)
        if getattr(who, "role", None) != "prev" or to != [chair]:
            return {}
        old, cur = self.occ.ref(chair, "prev"), self.occ.ref(chair)
        if old is None or old.generation != generation or cur is None:
            return {}
        for r in self.open_for(chair):
            if not r.get("oc_exchange") or r["generation"] != generation or r.get("successor") != cur.generation:
                continue
            if self.occ.exchange_unavailable(chair, r["id"], generation, cur.generation):
                return {}
            prefix = f"handoff exchange {r['id']} {r['doc']['sha256'][:16]}: "
            line = body.splitlines()[0] if body else ""
            result = line.removeprefix(prefix) if line.startswith(prefix) else ""
            status = ("confirmed" if result == "confirmed" else "corrected" if
                      result.startswith("corrected — ") and result[len("corrected — "):].strip() else None)
            if status:
                return {"handoff_result": {"request": r["id"], "sha256": r["doc"]["sha256"][:16],
                                           "successor": cur.generation, "status": status}}
        return {}

    def _exchange_prompt(self, r, recipient, body, stage):
        commands.say_command(self.room.log, self.room.store, principal="room", arc=self._request_arc(r), kind="say",
                             to=[recipient], refs=[r["ack"]], body=body, stamped_body=body,
                             command_id=f"handoff:{r['id']}:{stage}", generation=r["successor"],
                             meta={"event": "handoff_exchange_prompt", "request": r["id"], "stage": stage})

    def _reconcile_pass(self, r, rec):
        """orch#178: the exchange is done and the predecessor's lease is open for its ledger reconcile. It ends reconciled (nothing keyed
        left), or fail-loud: the predecessor is gone, the reconcile's own clock ran out, or it went quiet. An unreadable ledger never reads
        as reconciled: it holds the lease until the clock ends it."""
        chair, generation = r["chair"], r["generation"]
        status = self.occ.reconcile_status(chair, generation)
        if self.occ.exchange_unavailable(chair, r["id"], generation, r.get("successor")):
            why = "predecessor detached or exited"
        elif not status["error"] and not status["keyed"]:
            self.occ.end_reconcile(chair, "reconciled", True, status)
            return
        elif self.clock() >= rec["at"] + RECONCILE_MAX_S:
            why = f"reconcile clock expired ({RECONCILE_MAX_S // 60} min)" + (f"; ledger unreadable: {status['error']}" if status["error"] else "")
        elif self.occ.lease_idle(chair, rec["at"]):
            why = "predecessor quiet" + (f"; ledger unreadable: {status['error']}" if status["error"] else "")
        else:
            return
        self.occ.end_reconcile(chair, why, False, status)

    def _exchange_pass(self, r):
        chair = r["chair"]
        rec = self.occ.reconcile_open(chair, r["id"], r["generation"], r.get("successor"))
        if rec:
            return self._reconcile_pass(r, rec)
        unavailable = self.occ.exchange_unavailable(chair, r["id"], r["generation"], r.get("successor"))
        if unavailable:
            self.occ.finish_exchange(chair, r["id"], r["generation"], r.get("successor"), "incomplete", unavailable)
            return
        if r["state"] != "acked":
            return
        if self.clock() >= r["acked_at"] + 3 * LEASE_IDLE_S:
            reason = "hard ceiling (3x lease interval)"
        elif self.occ.lease_idle(chair, r["acked_at"]):
            reason = "predecessor quiet"
        elif r.get("exchange_result"):
            done = self.occ.finish_exchange(chair, r["id"], r["generation"], r["successor"], r["exchange_status"],
                                            "result durably addressed to successor", result=r["exchange_result"])
            if done and done.get("reconciling"):
                self._exchange_prompt(r, f"{chair}.prev",
                                      f"The exchange is complete, and your lease stays open to reconcile your ledger window before you "
                                      f"retire: read it with ledger_unhomed kind=pending, give every blocking landing a ledger "
                                      f"update (ledger_update: check or defer it; evidence and authority required), then `wrap`. "
                                      f"Keyless landings are listed and do not block. You have {RECONCILE_MAX_S // 60} min; a window "
                                      "left open is posted to your successor and the owner's seats as UNRECONCILED.", "reconcile")
            return
        else:
            marker = f"handoff exchange {r['id']} {r['doc']['sha256'][:16]}: "
            self._exchange_prompt(r, f"{chair}.prev",
                                  f"Your successor g{r['successor']} acknowledged handoff {r['id']}. Ask it 1-2 questions "
                                  "whose answers you know about current rulings, open holds or assignments. Confirm or "
                                  "correct its answers with room ids, and answer its own questions. After both sides "
                                  "finish (including an explicit no-questions answer), say directly to the current chair "
                                  f"with first line: {marker}confirmed OR {marker}corrected — <nonempty corrections>. "
                                  "Your lease is read/mail/say only, with no ruling authority, until the exchange is done; "
                                  "then you reconcile your ledger window before you retire (ledger_unhomed kind=pending). Wrap is held until the "
                                  "validated result is durably addressed to the successor; quiet expiry or the hard "
                                  "ceiling ends it as incomplete.", "prev")
            self._exchange_prompt(r, chair,
                                  f"Begin the OC handoff exchange with {chair}.prev: answer its state questions and ask "
                                  "your own, or explicitly say you have none. Apply its cited corrections. You remain "
                                  "current and keep orchestrating during the exchange.", "current")
            return
        self.occ.finish_exchange(chair, r["id"], r["generation"], r["successor"], "incomplete", reason)

    # ---- recovery: one fresh candidate after a proven stop (oc g61 room:43474, amended 43519) ------------------------
    def _oc(self, r):
        cfg = roomconfig.current()
        arc = self._request_arc(r)
        return list(dict.fromkeys(h for role in roles.with_behavior("owner_tools")
                                 for h in cfg.holders(role, arc))) or [r["chair"]]

    def _tell_oc(self, r, text, event="handoff_recovery", to=None):
        db.record(self.room.log, self.room.store, frm="room", to=to or self._oc(r), kind="say", arc=self._request_arc(r),
                  body=text,
                  meta={"event": event, "chair": r["chair"], "request": r["id"],
                        "attempt": r.get("attempt", 1), "candidate": r.get("failed_candidate") or r.get("candidate")})

    def _fail_final(self, r, why):
        """The request fails and ONE say tells the OC holders and the DESK holders (oc 214014; no ask on the owner's Desk).
        The predecessor is still current and still rules; the Desk's authority path is the OC cap's (b), never this."""
        r = self._mark(r, "failed", why=why)
        lineage = ", ".join(f"g{g}" for g in (r.get("retry_of"), r.get("candidate") or r.get("failed_candidate")) if g)
        kept = "; the owner's pending target stays and they can retry or cancel it" if r.get("target") else ""
        self._tell_oc(r, f"{r['chair']}'s handoff request {r['id']} failed ({lineage or 'no candidate'}): {why}{kept}",
                      event="handoff_failed", to=roomconfig.current().oversight_to(self._request_arc(r)))
        return r

    # ---- the pass and the boot -------------------------------------------------------------------------------------
    def _handoff_alerts(self):
        """Project OC episodes from the same evidence as the read. No recovery is performed; transport dedups by request."""
        failures = [e for e in self.room.store.bucket(*(("event", name) for name in (
            "request_failed", "request_refused", "handoff_exchange_incomplete", "handoff_unreconciled")))
                    if e.get("from") == "room" and ((e.get("meta") or {}).get("event") != "handoff_unreconciled"
                                                    or e["meta"].get("reconciled") is False)]
        if not failures:
            return
        direct = {(e.get("arc"), e["meta"].get("chair"), e["meta"].get("request")) for e in failures
                  if e["meta"].get("request")}
        windows = {(e.get("arc"), e["meta"].get("chair"), e["meta"].get("generation"), e["meta"].get("successor"))
                   for e in failures if e["meta"].get("event") == "handoff_unreconciled"}
        with self._lock:
            candidates = [copy.deepcopy(r) for r in self._cached().values() if r.get("oc_exchange") and
                          r["id"] not in self._handoff_closed and (
                              (self._request_arc(r), r["chair"], r["id"]) in direct or
                              (r.get("successor") is not None and
                               (self._request_arc(r), r["chair"], r["generation"], r["successor"]) in windows))]
        arcs = {}
        for r in candidates:
            arc = self._request_arc(r)
            closing = hashlib.sha256(f"handoff:{arc}:{r['id']}:closed".encode("utf-8")).hexdigest()[:32]
            if steward_emit.accepted(self.room.store, closing):
                with self._lock:
                    self._handoff_closed.add(r["id"])
                continue
            if arc not in arcs:
                arcs[arc] = handoff_status.evidence(self.room.store, arc)
            events = arcs[arc]
            alert = handoff_status.fold(r, events)["alert"]
            if alert["state"] == "none":
                continue
            opening = hashlib.sha256(f"handoff:{arc}:{r['id']}:open".encode("utf-8")).hexdigest()[:32]
            for phase, status, ref in (("open", "failed", alert["opened"]),
                                       ("closed", alert["resolution"], alert["closed"])):
                if ref is None or (phase == "closed" and not steward_emit.accepted(self.room.store, opening)):
                    continue
                source = next(e for e in events if e["id"] == ref)
                stamp = int(datetime.datetime.fromisoformat(source["ts"].replace("Z", "+00:00")).timestamp())
                ident = hashlib.sha256(f"handoff:{arc}:{r['id']}:{phase}".encode("utf-8")).hexdigest()[:32]
                steward_emit.emit(self.room.log, self.room.store, arc, "handoff_status",
                                  {"chair": r["chair"], "request_ref": r["id"], "status": status, "evidence_ref": ref},
                                  event_id=ident, now=stamp)

    def pass_(self):
        now = self.clock()
        with self._lock:
            # Records are never removed, so only what the loop below acts on is copied: the unfinished, and the finished
            # whose document is due to go.
            reqs = copy.deepcopy([r for r in self._cached().values() if r["state"] not in TERMINAL or
                                  r.get("doc_kept", True) and now - r.get("ended_at", now) > config.REQUEST_KEEP_S])
            held_chairs = list(self._holds())
        for chair in held_chairs:
            self.hold_for(chair)
        for r in reqs:
            if r["state"] == "pending":
                self._try_start(r)
            elif r["state"] not in TERMINAL:
                r = self._observe(r)
                # The handoff-ack detector: its phase clock is the promotion. occupancy.not_going owns the threshold,
                # the recipients and the one event per generation (oc#88, oc g41 room:27453).
                if r["state"] == "activated" and self.occ.not_going(r["chair"], r.get("successor"), "handoff ack",
                                                                     r["activated_at"], request=r["id"]):
                    r = self._mark(r, "ack_timeout", why=f"no ack from generation {r.get('successor')}; the one "
                                                         "not-going alarm is posted")
                if r.get("oc_exchange") and r["state"] in ("activated", "ack_timeout", "acked"):
                    self._exchange_pass(r)
                elif r["state"] == "acked" and self.occ.lease_idle(r["chair"], r["marks"][-1]["at"]):
                    # oc#181: an OC predecessor stays up after the ack, and ends with its wrap or its quiet
                    self.occ.close_lease(r["chair"], f"prev idle {LEASE_IDLE_S // 60} min")
            else:                                       # finished, and selected above because its document is due
                try:
                    os.remove(self._doc_path(r["id"]))
                except FileNotFoundError:
                    pass
                self._update(r, doc_kept=False)
        self._handoff_alerts()

    def restore(self):
        """At boot, after occupancy.restore: each unfinished request re-reads its evidence from where it was filed. One
        still `starting` has failed (its candidate died with the daemon, and nothing starts a second one); bytes that
        changed at rest fail it closed."""
        with self._lock:
            reqs = [r for r in self._all().values() if r["state"] not in TERMINAL]
        for r in reqs:
            if not self._bytes_ok(r):
                self._mark(r, "failed", why="its snapshot bytes changed at rest")
                continue
            r = self._observe(r)
            if r["state"] == "starting" and r.get("attempt", 1) >= 2:
                self._fail_final(r, "the daemon restarted during its one retry; the predecessor stays current")
            elif r["state"] == "starting":
                self._mark(r, "failed", why="the daemon restarted before its candidate was activated; the predecessor "
                                            "stays current")
            elif r["state"] == "recovering":
                # The replay found no proven stop for the failed candidate: the lineage does not prove it, so no retry.
                self._fail_final(r, f"the daemon restarted before generation {r.get('failed_candidate')}'s stop was "
                                    "proven; no retry")
