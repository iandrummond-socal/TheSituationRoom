"""A seat's move from the relay into its room chair (Phase 4 rows 1-2: oc `_379`, `_391`, `_396`; cxc `_34`, `_44`).

    m = Migrations(occupancy, seating, room, approvals)
    m.start(chair, capabilities)   the preflight, then the carry-over mark: every piece of X's mail from `carry_from` on
                                   is kept for X's room chair, whatever surface it arrives by
    (occupancy.spawn)              X's first occupant SEALS the migration-owned set in its seating commit (bridge.seal)
    m.abort(chair)                 before the old window wraps: vacate the chair, hand back only what the migration took,
                                   and publish what the failed successor already read as a reconciliation list

The point of no return is the old seat's WRAP, never the bridge switch: nothing wraps before `carry_over_consumed`.
Correctness never depends on OC holding mail; that only keeps the replay small.
"""
import os
import time
import uuid

from . import bridge, config, db, jsonstore, roster, roomconfig
from .store import MAIL

OPEN = ("started", "sealed")                 # a migration in these states owns X's mail
CAPABILITY_CLASSES = ("persistent", "reconstructible", "session-local")
SEAT_VENDOR = {"CC": "claude", "CX": "codex"}


class MigrationError(Exception):
    """A migration the room will not start or abort, by name. The HTTP answer is 409."""


def declared(chair, arc, own_sessions=(), path=None):
    """The relay declarations of `chair` on `arc`: every seat of that name that is not one of the room's own occupants.
    From the declarations file, so a Codex relay seat counts too (the roster only lists Claude sessions)."""
    target = str(path or config.DECLS_PATH)
    try:
        decls = roster.load_declarations(path)
    except FileNotFoundError:
        # No file: a machine that never had a relay if it was never read, but a deletion after a good read fails closed.
        return None if jsonstore.seen(target) else []
    except (OSError, ValueError):
        return None                          # unreadable: the caller refuses rather than guess
    return [dict(d, harness_id=h) for h, d in decls.items()
            if d.get("instance") == chair and d.get("arc") == arc and h not in own_sessions]


def relay_guard(seating, arc, path=None):
    """occupancy's `relay_seated(chair)` (oc `_362` §6): may this chair NOT be seated now, because its mail would have two
    readers? During a migration, not while the seat the preflight recorded is still declared (the declarations file keeps
    dead sessions' records, so only that recorded seat counts). Outside one, not while any relay seat of the chair's own
    instance is declared: a fresh chair (cc5) has none and is spawnable. A declaration is only a claim: occupancy's
    relay_seated applies this only while the room does not already own the chair. Unreadable declarations refuse
    (fail closed)."""
    def seated(chair):
        row = seating.last(chair) or {}
        m = row.get("migration") or {}
        seats = declared(chair, arc, (), path)
        if seats is None:
            return True
        if m.get("state") in (*OPEN, "aborted"):
            # The recorded old seat only: an aborted migration hands the name back to it, not to a fresh declaration (R1).
            hid = ((m.get("preflight") or {}).get("declaration") or {}).get("harness_id")
            return any(s["harness_id"] == hid for s in seats)
        # Outside a migration the hazard is the same: two readers. A chair is the relay's while a relay seat of its own
        # instance is declared (a fresh chair such as cc5 has none, so it is spawnable; a room-owned chair is never handed
        # back by a declaration, only by an aborted migration to its recorded session).
        return bool(seats)
    return seated


def _entry(x):
    """One reconciliation entry, `{origin, why}` from the bridge (why: nudged_not_read | delivered_not_acked)."""
    return f"{x.get('origin')} ({x.get('why')})" if isinstance(x, dict) else str(x)


def open_migration(seating, chair):
    m = (seating.last(chair) or {}).get("migration") or {}
    return m if m.get("state") in OPEN else None


class Migrations:
    def __init__(self, occupancy, seating, room, approvals=None, clock=time.time, decls_path=None):
        self.occ, self.seating, self.room, self.approvals = occupancy, seating, room, approvals
        self.clock, self.decls_path = clock, decls_path

    def _event(self, chair, event, body, **meta):
        return db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system", arc=self.room.arc,
                         body=body, meta=dict(meta, event=event, chair=chair))

    def own_sessions(self, chair):
        row = self.seating.last(chair) or {}
        return {s for s in (row.get("session_id"), ((row.get("prev") or {}).get("session_id"))) if s}

    # ---- the preflight (cxc `_44` S6, oc `_396` §F): every input the cutover and its abort need, validated per seat ----
    def preflight(self, chair, capabilities):
        cfg, fails = roomconfig.current(), []
        c = cfg.chairs.get(chair)
        seats = declared(chair, self.room.arc, self.own_sessions(chair), self.decls_path)
        if c is None:
            fails.append(f"{chair} is not a configured chair in room.toml")
        if seats is None:
            fails.append("the declarations file cannot be read, so the old seat cannot be named")
            seats = []
        elif not seats:
            fails.append(f"{chair} has no relay declaration on {self.room.arc}: there is no seat to move")
        # The file keeps dead sessions' records: the NEWEST declaration is the seat that moves, the rest are named.
        seats = sorted(seats, key=lambda d: d.get("declared_utc") or "", reverse=True)
        seat = seats[0] if seats else {}
        if c is not None and seat and SEAT_VENDOR.get(seat.get("seat")) not in (None, c.vendor):
            fails.append(f"{chair} is a {seat.get('seat')} seat but room.toml runs it on {c.vendor}")
        ws = self.seating.workspace(chair)
        # A named tree must exist: a typo there would seat the chair somewhere nobody meant. The default one, under the
        # chairs root, does not exist until the first spawn, which makes it (spawn.py, codex.py).
        if not os.path.isdir(ws) and os.path.normcase(os.path.abspath(ws)) != os.path.normcase(
                os.path.abspath(config.CHAIRS_ROOT / chair / "work")):
            fails.append(f"{chair}'s tree {ws} does not exist")
        row = self._relay_row(chair)
        if row is not None and (row.get("status") or row.get("state")) not in ("idle", None):
            fails.append(f"the old seat {chair} is {row.get('status') or row.get('state')}, not idle")
        outstanding = self.approvals.outstanding(chair) if self.approvals else 0
        if outstanding:
            fails.append(f"{chair} has {outstanding} approval(s) or callbacks outstanding")
        if self.occ.live(chair):
            fails.append(f"{chair}'s room chair already has a live occupant")
        if open_migration(self.seating, chair):
            fails.append(f"{chair} already has an open migration")
        fails += self._capabilities(capabilities)
        if not all(hasattr(bridge, f) for f in ("seal", "abort", "carry_floor", "carry_of")):
            fails.append("the bridge's half of the migration (seal, abort, carry_floor, carry_of) is not on this daemon")
        record = {"declaration": seat, "stale_declarations": [s.get("harness_id") for s in seats[1:]],
                  "roles": list(cfg.roles_of(chair)), "vendor": getattr(c, "vendor", None),
                  "workspace": ws, "rules_loaded": bool(self.approvals and self.approvals.rules.current()),
                  "capabilities": capabilities, "old_seat": {k: (row or {}).get(k) for k in ("status", "session_id")}}
        if self.approvals and not record["rules_loaded"]:
            fails.append("rules.toml has never parsed, so the seat's roles would be judged by nothing")
        return fails, record

    def _relay_row(self, chair):
        with self.room.store.lock:
            return roster.relay_row(self.room.store.roster, chair, self.room.arc)

    @staticmethod
    def _capabilities(caps):
        """oc `_396` §F: each capability the seat's remaining duties need, by class. A session-local one bars the
        cutover unless it names its replacement."""
        if not isinstance(caps, list) or not caps:
            return ["required_capabilities is missing: list what the seat's remaining duties need, by class"]
        fails = []
        for cap in caps:
            if not isinstance(cap, dict) or not isinstance(cap.get("name"), str) or cap.get("class") not in CAPABILITY_CLASSES:
                fails.append(f"capability {cap!r} needs a name and a class, one of {list(CAPABILITY_CLASSES)}")
            elif cap["class"] == "session-local" and not cap.get("replacement"):
                fails.append(f"capability {cap['name']!r} is session-local and names no replacement")
        return fails

    # ---- start: the mark ------------------------------------------------------------------------------------
    def start(self, chair, capabilities):
        # The carry reads X's mail from the hot set, so the mail trim is held from before anything is read until
        # `migration_started` is on the log (eviction's migration fold holds it from there). Mail already evicted cannot be
        # carried: that is a refusal, recorded before any seating write (orch#99 S2b).
        store, token = self.room.store, "migrate:" + uuid.uuid4().hex
        held = store.hold_eviction(MAIL, token)
        try:
            fails, record = self.preflight(chair, capabilities)
            if not held:
                fails.append("mail eviction is active, so a carry would miss evicted mail")
            now = self.clock()
            lifetime = None
            if not fails:
                try:
                    lifetime = bridge.relay_lifetime(store, chair, self.room.arc, record["declaration"], now)
                except bridge.BridgeError as e:
                    fails.append(str(e))
            if fails:
                self._event(chair, "migration_refused", f"{chair}: migration not started: " + "; ".join(fails), why=fails)
                raise MigrationError("; ".join(fails))
            # The old seat's own unread backlog is carried too, not only what arrives from here on: the oldest relay file
            # or room event addressed to X that X has not read (bridge.carry_floor, cc2 `_156`).
            floor = bridge.carry_floor(store, chair, lifetime=lifetime)
            carry_from = min(now, floor) if floor is not None else now
            mid = uuid.uuid4().hex
            self.seating.update(chair, migration={"id": mid, "carry_from": carry_from, "state": "started", "preflight": record, "lifetime": lifetime})
            self._event(chair, "migration_started", f"{chair}: migration {mid[:8]} started; its mail from carry_from on is kept "
                        "for its room chair", migration_id=mid, carry_from=carry_from, preflight=record, lifetime=lifetime)
            return {"migration_id": mid, "carry_from": carry_from, "preflight": record, "lifetime": lifetime}
        finally:
            store.release_eviction(MAIL, token)

    # ---- abort: only what the migration took, and the ambiguity named ------------------------------------------
    def abort(self, chair):
        row = self.seating.last(chair) or {}
        m = row.get("migration") or {}
        if m.get("state") == "aborted":
            return dict(m.get("abort") or {}, migration_id=m.get("id"), repeated=True)   # idempotent under its id
        if m.get("state") not in OPEN:
            raise MigrationError(f"{chair} has no open migration to abort (state {m.get('state')!r})")
        vacated = self.occ.vacate(chair, f"migration {m['id'][:8]} aborted")
        if m.get("state") == "started":
            # Never sealed: no occupant took the set, so the relay side has nothing to undo (bridge.abort needs a seal).
            out = {"undelivered": [], "delivered_to_failed_successor": [], "moved_back": [], "markers_removed": [],
                   "mirrored": {}}
        else:
            out = bridge.abort(self.room.store, self.room.log, chair, m["id"], self.room.relay_root)
        ambiguous = list(out.get("delivered_to_failed_successor") or [])
        if ambiguous:
            to = [chair, *roomconfig.current().oc_of(self.room.arc)]
            # Not replayed as fresh orders: the failed successor read these, and whether it acted is unknown.
            body = (f"{chair}: migration {m['id'][:8]} aborted. The failed successor had already read {len(ambiguous)} item(s); "
                    "they are NOT replayed. Reconcile each: " + ", ".join(_entry(x) for x in ambiguous))
            db.record(self.room.log, self.room.store, frm="room", to=to, kind="report", body=body,
                      arc=self.room.arc, meta={"event": "migration_reconcile", "migration_id": m["id"], "items": ambiguous})
            if self.room.relay_root:
                bridge.relay_out(self.room.relay_root, self.room.arc, "room", to, "report", body)
        summary = {k: out.get(k) for k in ("undelivered", "delivered_to_failed_successor", "moved_back", "markers_removed",
                                           "mirrored")}
        self.seating.update(chair, migration=dict(m, state="aborted", abort=summary))
        self._event(chair, "migration_aborted", f"{chair}: migration {m['id'][:8]} aborted; "
                    f"{len(out.get('undelivered') or [])} replayed to the old seat, {len(ambiguous)} to reconcile",
                    migration_id=m["id"], vacated=vacated, **summary)
        return dict(summary, migration_id=m["id"], repeated=False)
