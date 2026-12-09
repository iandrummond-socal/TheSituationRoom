"""One room's runtime: what `python -m room` acquires, as a callable start and stop (P23-2 F1).

    rt = runtime.start(port)    bound, pollers and boot resume running, not yet serving
    rt.serve()                  serve_forever on this thread, until rt.stop() from another thread or a KeyboardInterrupt
    rt.stop()                   end the serve loop, then the pollers, sessions, Codex fleet and listener, in that order

Import it only once the room's identity is bound (room.__main__._select_room): config freezes it at first import.
"""
import dataclasses
import functools
import hashlib
import json
import re
import secrets
import sys
import threading
import time
import traceback
import typing

import os

from . import eviction, flags as flag_file, guest_room, guests as guests_mod, push_client
from . import receipts as receipts_mod, spool as receipt_spool
from . import roles as role_table
from . import checkpoints, desktop, disk_watch, codeboard_model, codeboard_remote, codeboard_share, codeboard_source, codeboard_store, codeboard_targets, codeboard_transfer
from . import codeboard_activity, codeboard_index, codeboard_language_catalog, codeboard_languages, codeboard_questions, codeboard_semantic, codeboard_tools
from . import (activity, adapter, agenthours, opencode, anchor, arcid, auth_lapse, bridge, canon, changelog, codex, commands, config, context, db, deletes, drift, fable, frame_client, gates, handoff_override, ledger, letters_out, lifecycle, mcp,
               memory, migrate, mode, native, native_watch, occupancy, pager, prompts, prune_rules, remote, requests, reviews, roomconfig, roster_seed, runner_poll, second_read, seatreg, silence, steward, steward_emit, steward_heal, steward_link, steward_pushpull, steward_seat, steward_settings, steward_timers, steward_vacancy, steward_watch, stream, telegram, utilization,
               vendors, worktrees)
from .approve import Approvals, cap_input
from .board import import_files as import_boards
from .desk import import_dirty_relay
from .relay import RelayScanner, config_arcs
from .roster import build_roster, claude_needed, enrich_room_rows, load_declarations, own_rows
from .rules import Rules
from .seating import Seating
from .seats import annotate as annotate_seats, declared as declared_instances
from .server import make_server
from .store import Store
from .testboard import TestBoard
from .usage import build_usage
from .writes import annotate_arcs


TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def codex_manifest_of(chair, cfg_of=roomconfig.current):
    """The current Codex chair's registered executable, read again for each start or resume."""
    row = cfg_of().chairs.get(chair)
    if row is None or row.vendor != "codex":
        raise adapter.AdapterError(f"{chair}: no current Codex launch row", status=503)
    if row.exe is None:
        return codex.MANIFEST
    try:
        return vendors.manifest_of(row.exe)
    except vendors.VendorError as e:
        raise adapter.AdapterError(f"{chair}: candidate {row.exe} cannot launch: {e}", status=503) from e


def load_or_make_token(path):
    """The browser token. Returns (token, note). It SURVIVES a restart, with ONE rotation per token file (R3).

    🔴 An open page cannot refetch its token: it arrives in a `<meta>` injected at serve time, and
    serving it over an open GET would hand it to the attacker it exists to stop. So a token that
    changed per boot would strand every page already open, with no recovery but a reload.

    R3 stopped the page storing the token, which left old copies in browser profiles as live credentials. So the
    first boot with no `<path>.r3` marker makes a fresh token whatever is on disk, writes it, THEN the marker; a
    crash between the two just rotates again. A write error aborts the boot. After that only a well-formed token
    is reused, and anything else is replaced, never trusted. The pre-state-folder copy is never read: it was one of
    the old credentials.
    """
    marker = path.with_name(path.name + ".r3")
    rotating = not marker.exists()
    if not rotating:
        try:
            existing = path.read_text(encoding="utf-8").strip()
        except OSError:
            existing = ""
        if TOKEN_RE.match(existing):
            return existing, "reused (survives restart; open pages keep working)"
    token = secrets.token_urlsafe(32)
    canon.write_atomic(str(path), token.encode("utf-8"))
    canon.write_atomic(str(marker), b"r3\n")
    return token, "rotated (R3 one-time; reload every open page)" if rotating else "regenerated (the file was not a valid token)"


def poller(name, interval, fn, store, stop, done=None):
    """Run fn() every `interval` seconds; an exception is recorded under `name`, never swallowed silently. `done()` runs
    on this thread once the loop has exited, after the last fn() returned: never beside an in-flight fn()."""
    last_tb = None
    try:
        while not stop.is_set():
            t0 = time.monotonic()
            try:
                fn()
                store.set_error(name, None)
            except Exception as e:
                store.set_error(name, f"{type(e).__name__}: {e}")
                sys.stderr.write(f"{time.strftime('%H:%M:%S')} poller {name}: {type(e).__name__}: {e}\n")
                # The repr alone cost a morning: an IndexError with no line looked like the parser and was
                # the Desk builder. Log where it happened, once per distinct failure, not every second.
                tb = traceback.format_exc()
                if tb != last_tb:
                    sys.stderr.write(tb)
                    last_tb = tb
            stop.wait(max(0.05, interval - (time.monotonic() - t0)))
    finally:
        if done is not None:
            done()


def load_config(path, launch_path=None):
    """room.toml plus this room's launch policy (<ROOM_HOME>/launch_policy.toml), frozen for this boot. -> the RoomConfig.
    A config that will not do stops the boot, by name."""
    try:
        cfg = roomconfig.load(path)
        cfg = dataclasses.replace(cfg, lean_tools=roomconfig.load_launch(
            launch_path or config.ROOM_HOME / roomconfig.LAUNCH_POLICY))
    except roomconfig.RoomConfigError as e:
        raise SystemExit(f"room: not booting: {e}") from e
    if not config.dev_room():
        try:
            seeded = None if steward.is_steward_room() else roster_seed.load(config.ROOM_HOME, str(config.PROJECT_DIR), cfg)     # P46-3: the roster Create Room wrote, if any
        except roomconfig.RoomConfigError as e:
            raise SystemExit(f"room: not booting: {e}") from e
        chairs = (steward.seed_chairs(config.PROJECT_DIR, cfg) if steward.is_steward_room() else seeded
                  or {roomconfig.NEW_ROOM_OC: roomconfig.Chair(vendor="claude", workspace=str(config.PROJECT_DIR), roles=("OC",), remote_control=True)})
        cfg = dataclasses.replace(cfg, bridge_enabled=False, chairs=chairs)
    env = os.environ.get("ROOM_BRIDGE")
    if env is not None and (env.strip().lower() != "off") != cfg.bridge_enabled:
        # Two sources for one switch is the silent disagreement a frozen config exists to end.
        raise SystemExit(f"room: not booting: ROOM_BRIDGE={env!r} disagrees with {path} "
                         f"[bridge] enabled = {str(cfg.bridge_enabled).lower()}; unset one")
    if cfg.bridge_enabled and config.RELAY_ROOT is None:
        # P49-13: the relay tree has no default. A bridge that is on must be told where it is, before anything scans None.
        raise SystemExit(f"room: not booting: {path} [bridge] enabled = true but ROOM_RELAY_ROOT names no relay tree; set it or turn the bridge off")
    roomconfig.freeze(cfg)
    config.BRIDGE_ENABLED = cfg.bridge_enabled       # read at call time by every gate (bridge, desk, writes)
    return cfg


def load_seats(cfg, path=None):
    """The chairs, from the seat registry (oc#50), which room.toml's [chairs] seeds once. -> (the published RoomConfig,
    the boot event's line). A registry that will not read stops the boot, by name: it is never reseeded over."""
    try:
        cfg, note = seatreg.boot(cfg, path)
    except roomconfig.RoomConfigError as e:
        raise SystemExit(f"room: not booting: {e}") from e
    roomconfig.freeze(cfg)
    return cfg, note


def seat_services(room):
    """Callbacks shared by production seat wiring and its isolated composition check."""
    return {"close_mail": lambda name, arc: bridge.close_directed(room.store, room.log, name, arc),
            "directed_mail": lambda name: bridge.directed_unread(room.store, name),
            "guest_names": lambda: room.guests.names(strict=True)}


def _codeboard_project(ctx):
    """-> (repo name, repo root) of the caller's arc. The name is the root folder's: boards and pins store it, so it must not
    follow the editable project_name."""
    root = (arcid.project(ctx.arc) or {}).get("repo_root")
    if not root:
        raise codeboard_model.CodeboardError("not_found", f"no repo configured for {ctx.arc}")
    return os.path.basename(root), root


CODEBOARD_RUNTIME = config.REPO / "codeboard-runtime"       # beside the running code; the install stages it


def _codeboard_chairs(arc):
    """The chairs a person's board question on `arc` may go to."""
    cfg = roomconfig.current()
    return {chair for chair in cfg.chairs if cfg.arc_of(chair) == arc}


class CodeboardServices(typing.NamedTuple):
    handlers: dict              # the Code Map's services as the one {call: handler} map codeboard_model.dispatch takes
    tool: object                # the chairs' codeboard tool over them, fn(ctx, arguments)
    shares: object              # what both listeners serve /share/ from
    semantic: object            # the semantic workers a stop has to close
    languages: object           # the language servers a stop has to close and a poller sweeps


def _codeboard_map_read(log, store, ctx, receipt):
    """One room row for one Code Map overview: what it cost (codeboard_index's receipt). It is a measurement, so a row
    that cannot be written is the store's error under this name, and the read goes on."""
    try:
        db.record(log, store, frm="room", to=["room"], kind="system", arc=ctx.arc,
                  body=f"codeboard map.overview by {ctx.actor['id']}: cache {receipt['cache']}, {receipt['total_s']} s",
                  meta={"event": "codeboard_map_read", "actor": ctx.actor, **receipt})
        store.set_error("codeboard_map_read", None)
    except Exception as e:  # noqa: BLE001: a measurement must not fail the read
        store.set_error("codeboard_map_read", f"{type(e).__name__}: {e}")


def codeboard_services(log, store):
    """-> CodeboardServices (P52-14). A call no service here answers is dispatch's own "unavailable"."""
    boards = codeboard_store.Boards(log, store, lambda ctx, sources: source.quote(ctx, sources))
    source = codeboard_source.Source(boards, _codeboard_project)
    targets = codeboard_targets.Targets(boards, source, codeboard_remote.Remote(codeboard_remote.LocalPulls()))
    semantic = codeboard_semantic.Semantic(
        source.compare, source.read_many, node=CODEBOARD_RUNTIME / "node" / "node.exe",
        runtime=CODEBOARD_RUNTIME / "semantic")
    overview = codeboard_index.MapIndex(source.tree, source.read_many, semantic.index, targets.head,
                                        report=functools.partial(_codeboard_map_read, log, store))
    transfer = codeboard_transfer.Transfer(boards, source)
    shares = codeboard_share.Shares(boards, transfer, config.WEB_DIR)
    activity = codeboard_activity.Activity(boards)
    questions = codeboard_questions.Questions(boards, source.quote, _codeboard_chairs)
    catalog = codeboard_language_catalog.Catalog(config.REPO / "codeboard" / "runtime-manifest.json", CODEBOARD_RUNTIME)
    languages = codeboard_languages.LanguageServices(catalog, source.read, source.checkout, targets.head)
    handlers = {}
    for service in (boards, source, targets, semantic, overview, transfer, shares, activity, questions, languages):
        own = service.handlers()
        twice = sorted(handlers.keys() & own.keys())
        if twice:
            raise RuntimeError(f"two Code Map services answer {twice}")
        handlers.update(own)
    return CodeboardServices(handlers, functools.partial(codeboard_tools.call, handlers, activity), shares, semantic, languages)


def steward_vacant_alarm(log, store, o, oc, how, since):
    """The Steward's OC seat is vacant or dead while letters and check-ins would wait for it: the named row, the ask the owner's pager sends
    and his Desk shows, then one say to each linked room's OC (steward_vacancy, off this thread). The envelope, with its measured unread
    count, is frozen here before any send. Nothing here seats anything."""
    names = {oc, *roomconfig.address_names(oc)}
    floor = o.since_of(oc, store)
    waiting = sum(1 for e in bridge.unread(store, oc, bridge.NO_CUTOFF if floor is None else floor, o.generation(oc))
                  if names.intersection(e.get("to") or ()))
    env = steward_vacancy.envelope(oc, how, since, waiting)
    meta = {"event": "steward_oc_vacant", "chair": oc, "how": how, "since": since, "episode": env["id"]}
    db.record(log, store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC, body=f"Stew's seat {oc} is {how}", meta=meta)
    db.record(log, store, frm="room", to=["jake"], kind="ask", arc=config.ROOM_ARC,
              body=f"- A1: {env['body']} Recover it, or have a linked room's OC call steward_recover.", meta=meta)

    def record(room, state, reason, receipt):
        db.record(log, store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC,
                  body=f"Stew {how} notice to {room or 'the rooms'}: {state}",
                  meta={"event": "steward_oc_vacant_notice", "episode": env["id"], "room": room, "state": state, "reason": reason,
                        "receipt_id": receipt})
    steward_vacancy.start(env, record)


class Stopped(Exception):
    """The stop flag was set while the runtime was starting: start releases what it acquired and raises this."""


RELEASE = (("o", "stop_all"), ("fleet", "stop_all"), ("remote", "close"), ("codeboard", "close"), ("languages", "close"),
           ("srv", "server_close"))    # sessions, the Codex fleet, the phone's listener, the Code Map's workers and servers, the listener


def _release(stop, held):
    """Stop the pollers, then each holder in `held` in RELEASE order. A failed step is printed and never skips the rest.
    -> True when every step returned."""
    stop.set()
    clean = True
    for name, method in RELEASE:
        if name in held:
            try:
                getattr(held[name], method)()
            except Exception:                   # noqa: BLE001 — printed whole; the later holders still release
                clean = False
                sys.stderr.write(f"room stop: {name}.{method} failed\n{traceback.format_exc()}")
    return clean


def _check(stop, after):
    if stop.is_set():
        raise Stopped(f"stop requested; start unwound after {after}")


def start(port, stop=None, *, started=None, started_at=None):
    """Boot this room on `port`. -> its Runtime: bound, pollers and boot resume running, nothing served yet.

    `stop` is the one stop flag: every poller runs until it is set, and start checks it after each acquisition. Any raise,
    Stopped included, releases what was acquired before it propagates. `started`/`started_at` are the process's own entry
    stamps for the boot markers (now, when not given)."""
    stop = stop if stop is not None else threading.Event()
    held = {}
    try:
        return _boot(port, stop, held, time.monotonic() if started is None else started,
                     started_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    except BaseException:
        _release(stop, held)
        raise


class Runtime:
    """A started room. serve() runs the listener on the calling thread; stop() may come from any thread, and acts once."""

    def __init__(self, srv, stop, held):
        self.srv, self.stop_flag, self._held = srv, stop, held
        self._lock = threading.Lock()
        self._loop = "idle"                     # idle -> serving -> done; "serving" only once serve() is committed to the loop
        self._stopped = False

    def serve(self):
        """Serve until stopped. -> False, having served nothing, when stop() came first. The commit sits inside the try, so
        an interrupt between it and the loop still leaves "done", never a "serving" that no loop will end."""
        try:
            with self._lock:
                if self.stop_flag.is_set():
                    return False
                self._loop = "serving"
            self.srv.boot_marker("serve_forever committed")     # committed under the lock, not proof the loop is running
            self.srv.serve_forever(poll_interval=0.5)
        finally:
            with self._lock:
                self._loop = "done"
        return True

    def stop(self, timeout=10.0):
        """End a running serve loop, then release in RELEASE order. CPython's shutdown() waits for serve_forever to exit and
        hangs if it never runs, so it is called only when serve() committed to the loop under the lock; a committed loop
        not yet entered exits at once on the pending request. The wait is still bounded by `timeout`."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self.stop_flag.set()
            serving = self._loop == "serving"
        if serving:
            ender = threading.Thread(target=self.srv.shutdown, name="room-shutdown", daemon=True)
            ender.start()
            ender.join(timeout)
            if ender.is_alive():
                sys.stderr.write(f"room stop: the serve loop did not confirm shutdown in {timeout:g}s; releasing anyway\n")
        if not _release(self.stop_flag, self._held):
            raise RuntimeError("room stop incomplete: a release step failed (printed above)")
        print("room stopped", flush=True)


def _timed(marker, name, work):
    """Run `work()` between `<name> start` and `<name> end` markers; return (its result, the span in ms).
    A raise propagates with no end marker, as a failed boot stage does elsewhere."""
    marker(f"{name} start")
    began = time.monotonic()
    result = work()
    ms = round((time.monotonic() - began) * 1000)
    marker(f"{name} end")
    return result, ms


def _boot(port, stop, held, started, started_at):
    cfg, seats_note = load_seats(load_config(config.ROOM_CONFIG))
    # The bridge's relay side is one argument: with it None, nothing here reads or writes the relay tree.
    relay_root = config.RELAY_ROOT if cfg.bridge_enabled else None
    store = Store()
    def boot_marker(stage):
        suffix = f" at={started_at}" if stage == "python entry" else ""
        print(f"boot {store.boot_id} +{time.monotonic() - started:.3f}s: {stage}{suffix}", flush=True)

    boot_marker("python entry")
    store.config = lambda: roomconfig.current().summary()
    # oc#182 (oc room:132035): a hard stop at or over its model's ceiling never stops the boot; it is named here instead.
    store.set_error("role_limits", "; ".join(cfg.limit_errors()) or None)
    config.SCRATCH.mkdir(parents=True, exist_ok=True)
    config.STATE.mkdir(parents=True, exist_ok=True)
    config.load_flags()                         # T3: a bad flags.json refuses this room's boot by name; the switchboard never reads it
    main_port = port == config.PORT
    token_path = config.TOKEN_PATH if main_port else config.STATE / f"room.{port}.token"
    token, token_note = load_or_make_token(token_path)
    # `log` exists further down, so the recorder is bound after it; Seating holds the hook either way.
    seating = Seating()

    relay = RelayScanner(store, relay_root) if relay_root is not None else None       # P49-13: bridge off, no scanner exists to scan None

    def relay_pass():
        relay.scan()
        with store.lock:
            annotate_arcs(store.arcs, relay_root)
        # Phase 4 row 3: each arc's relay Desk files go into the LOG, once each (the files stay, row 6). The Desk
        # itself is folded from the log in board_pass, so it keeps working with this pass off (the bridge off).
        diags = import_dirty_relay(store, log, relay.dirty_arcs)
        store.set_error("desk_import", "; ".join(diags) if diags else None)

    roster_rows = {"rows": []}
    unread_counts = bridge.UnreadCounts()       # the roster's per-chair unread count, recomputed only when its inputs move (P37-17)

    def usage_now(handles=None):
        """The usage card's collection. The steward room's also carries its own recorded step tokens (P23-2 N4)."""
        usage = build_usage(handles)
        if steward.is_steward_room():
            usage["room_tokens"] = receipts_mod.room_tokens(store.bucket(("event", receipts_mod.EVENT)),
                                                            store.bucket(("event", "usage_receipt_failed")),
                                                            store.bucket(("event", "receipts_silent")))
        return usage

    def roster_pass():
        # oc _666: each drawn row's context and headroom, and the usage windows, from the occupants' own sources.
        handles = context.handles_of(occ.get("o"), seating.chairs)
        agents = build_roster(store) if config.dev_room() or claude_needed(roomconfig.current().chairs, occ.get("o")) else []
        if not config.dev_room():
            agents = own_rows(agents, seating, occ.get("o"))
        rows = context.annotate(annotate_seats(seating.merge(agents), store), handles)
        activity.annotate(rows, act.get("a"), lifecycle.turn_of)     # oc room:4945: each row's current turn, or None
        roster_rows["rows"] = rows
        recoverer = occ.get("o")
        if recoverer is not None:             # oc#218: a detached room seat carries what may be done for it, from the proof
            for row in rows:
                if row.get("origin") == "room" and row.get("state") == "detached" and row.get("chair"):
                    row["recover"] = recoverer.recovery(row["chair"])
        req = reqs.get("r")
        if req is not None:
            for row in rows:
                if row.get("chair"):
                    row["handoff_override"] = req.hold_for(row["chair"])
                    row["oc_target"] = req.target_for(row["chair"])        # oc#264: the owner's pending pick, or None
        if recoverer is not None:             # oc#262: the inbox's own unread count and the handoff phase, on the shared rows
            enrich_room_rows(
                rows, lambda c: unread_counts(store, c, arc_of(c), recoverer.since_of(c, store), recoverer.generation(c)),
                recoverer.handoff_phase,
                lambda c: next(iter(req.open_for(c)), None) if req is not None else None)
        store.set_roster(rows)
        store.set_usage(usage_now(handles))
        # outage fix (oc g191): the room-receipts mod's spool is read here, on this tick. Its own try: a bad spool costs
        # receipts, never the roster, and the problem is named under `receipts` in the room's errors.
        sp = spoolers.get("reader")
        if sp is not None:
            try:
                got = receipt_spool.run_pass(
                    sp, spoolers["silence"], handles, {r["chair"]: r.get("turn") for r in rows if r.get("chair")},
                    lambda chair: roomconfig.current().mods_of(chair), arc_of, time.monotonic(), spoolers["on_silent"],
                    reach=spoolers["reach"])
                problems = (got["errors"] + [f"{c}: spool at its cap, loss UNKNOWN" for c in got["at_cap"]]
                            + [f"{c}: receipts silent, loss UNKNOWN" for c in got["silent"]])
                store.set_error("receipts", "; ".join(problems) or None)
            except Exception as e:             # noqa: BLE001 — named in errors, the roster already set
                store.set_error("receipts", f"{type(e).__name__}: {e}")
        # oc _883: the lifecycle watch reads the rows just built; it only notifies, and its failure never costs the roster
        w = watch.get("w")
        if w is not None:
            try:
                w.pass_(rows)
                store.set_error("lifecycle", None)
            except Exception as e:             # noqa: BLE001 — named in errors, the roster already set
                store.set_error("lifecycle", f"{type(e).__name__}: {e}")

    board_gate, desk_gate = gates.BoardGate(store), gates.DeskGate(store)

    def board_pass():
        commands.deliver_pending(log, store)       # the idle owner of db.catch_up: a failed publish recovers with no say traffic
        # Phase 4 row 3: the board and the Desk, both folded from the LOG. Relay seats' board files are imported once
        # per change first. Never gated on the bridge: a room ask to jake is a Desk row with no relay file at all.
        problems = []
        if config.dev_room():
            try:        # a relay board's owner and arc are its seat's declared ones (oc#26)
                decls, why = load_declarations(), []
            except Exception as e:  # noqa: BLE001 — named in the board's error line, never silent
                decls, why = {}, [f"declarations unreadable: {type(e).__name__}"]
            problems = why + import_boards(store, log, decls=decls)[1]
        with store.lock:
            roster = list(store.roster)
        board_gate.run(roster, problems)           # R2: each folds only when its inputs moved (room/gates.py)
        desk_gate.run()
        # A landing moves main's HEAD. Render after the board and Desk, under its own error key.
        if changes is not None:
            changelog.pass_safely(changes, store)

    testboards = {config.ROOM_ARC: TestBoard(store)}

    def known_arcs():
        with store.lock:
            relay_arcs = {row["arc"] for row in store.arcs}
        return sorted({config.ROOM_ARC, *arcid.load(), *relay_arcs})

    def tests_pass():
        for arc in known_arcs():
            testboards.setdefault(arc, TestBoard(store, arc=arc)).pass_()

    def reviews_pass():
        for arc in known_arcs():
            reviews.pass_(store, arc=arc)

    store.set_usage(usage_now())

    # The durable log: replay it into the stream, then record this boot in it. A boot row is what
    # answers "when did the daemon restart, and how often" from the log alone — the question this
    # morning's unexplained death could not answer.
    log = db.Log(config.ROOM_DB)
    eviction.register(store, log)               # orch#99: before the replay, so every event feeds the folds the Store may then drop
    boot_marker("db.replay start")
    replay_began = time.monotonic()
    replayed = db.replay(log, store)
    eviction.settle(store)
    replay_ms = round((time.monotonic() - replay_began) * 1000)     # db.replay + eviction.settle, the interval the two markers bound
    boot_marker("db.replay end")
    _check(stop, "the replay")
    configured = roomconfig.current().retention_for(config.PROJECT)
    retention = checkpoints.effective(configured)    # G31 slice 1: shadow only, nothing deleted
    shadow_ms = None                            # retention off: the shadow never runs, so no span is claimed
    if retention != "off":
        _, shadow_ms = _timed(boot_marker, "checkpoints.run_shadow", lambda: checkpoints.run_shadow(log, store, configured))
    (hours, changes), hours_ms = _timed(boot_marker, "hours and changes", lambda: (
        agenthours.Tracker(log),
        changelog.Watch(log, store) if changelog.has_git(config.PROJECT_DIR) else None))     # no repo (the steward room): no main to render
    db.record(log, store, frm="room", to=["room"], kind="system",
              body=f"daemon boot {store.boot_id}" + ("" if config.BRIDGE_ENABLED else ", relay bridge OFF"),
              meta={"event": "boot", "boot_id": store.boot_id, "replayed": replayed, "replay_ms": replay_ms,
                    "shadow_ms": shadow_ms, "hours_ms": hours_ms,
                    "hot_events": store.memory()["hot_events"], "bridge": config.BRIDGE_ENABLED,
                    "config_sha256": cfg.sha256, "state": str(config.STATE), "chairs_root": str(config.CHAIRS_ROOT),
                    "walk": cfg.walk(), "seats": seats_note})
    # Off, the arc list comes from config, or the cockpit's arc picker is empty. The relay assets stay untouched.
    if not config.BRIDGE_ENABLED:
        store.set_arcs(config_arcs())

    # G125: no relay scan before the server binds. The cold scan (minutes over a large relay tree) is the "relay" poller's first
    # pass, started after the bind below; until it ends arcs, relay rows and relay mail are empty, and this error says so. The
    # poller clears the key when that pass succeeds and replaces it with the failure when it does not.
    if relay_root is not None:
        store.set_error("relay", "first relay scan running: arcs, relay rows and relay mail fill in when it ends")

    # Walk observation 6: one `detached` row per death, written by the roster pass that sees it, and the OC told.
    def arc_of(chair):
        return roomconfig.current().arc_of(chair) or config.ROOM_ARC

    def on_detach(chair, sid, was):
        db.record(log, store, frm="room", to=[chair], kind="system", arc=arc_of(chair),
                  body=f"{chair} is gone: session {sid} was {was}",
                  meta={"event": "detached", "chair": chair, "session_id": sid, "was": was})
        if occ.get("o") is not None:
            occ["o"].tell_death(chair, sid, was)
    seating.on_detach = on_detach

    # The file bridge (slice 4), for the room's own chairs only: relay mail to a chair is ENQUEUED as
    # a room event and read (nudge_contract_v1 §1), and a chair whose pane is up gets one WAKE line.
    chairs = mcp.Chairs(config.CHAIR_TOKENS)
    # Who holds each chair (W1): built below, once the room and the ladder exist. The pollers start first, so
    # they reach it through this holder and do nothing until it is there.
    occ = {}
    watch = {}                                  # set once the room exists; the roster pass reads it at call time
    spoolers = {}                               # the receipt spool's reader and silence watch, the same way
    act = {}                                    # the activity stream, once the adapters exist; read the same way
    reqs = {}                                   # the chairs' handoff requests (oc#45), once the server's origin is known
    modes = mode.Mode(store, log, config.ROOM_ARC)            # P11-5: Live, Away or Dormant (room/mode.py)
    db.JAKE_MAIL = modes.jake_mail                            # The owner's mail in Dormant puts the room back to Live first
    waker = bridge.Waker(lambda address, text: occ["o"].deliver(address, text), mode=modes.name)
    # oc#96 slice 2: the owner's words typed into an OC pane from their phone or its keyboard, into the log (room/prompts.py).
    tailer = prompts.Tailer(log, store, config.ROOM_ARC, typing=lambda: occ["o"].typing)
    lapses = {}                                 # the Remote Control lapse detector, once the phone exists (below)

    def bridge_pass():
        o = occ.get("o")
        if o is None:
            return
        started = time.monotonic()
        try:
            failed = []
            for chair in sorted(chairs.names()):
                try:
                    o.pass_(chair, store, log, arc_of(chair), relay_root, waker)
                except Exception as e:  # noqa: BLE001 — one chair cannot block later chairs
                    failed.append(f"{chair}: {type(e).__name__}: {e}")
            if reqs.get("r") is not None:
                reqs["r"].pass_()
            if watch.get("room") is not None:             # a native chair whose mail stopped moving is fenced, loudly (S2)
                try:
                    native_watch.watch_pass(watch["room"])
                    store.set_error("native_watch", None)
                except Exception as e:  # noqa: BLE001 — named in errors; the chairs and the tailer still ran
                    store.set_error("native_watch", f"{type(e).__name__}: {e}")
            sessions = list(prompts.oc_sessions(o))
            if lapses.get("d") is not None:               # G15 Fix A r2: its own error key, so a failure never costs the tailer
                try:
                    lapses["d"].pass_(sessions)
                    store.set_error("auth_lapse", None)
                except Exception as e:  # noqa: BLE001
                    store.set_error("auth_lapse", f"{type(e).__name__}: {e}")
            tailer.pass_(sessions)                        # last: a failure here is the pass's error, after the chairs
            if failed:
                raise RuntimeError("bridge chairs failed: " + "; ".join(failed))
        finally:
            o.bridge_pass_done(time.monotonic() - started)

    def native_pass():
        """The native mail mod's control files, one request-and-answer round per tick, then the hook-return reconcile. Each
        part is its own try and its own error key: a bad control dir never costs the reconcile, or the other way round."""
        nroom, o = watch.get("room"), occ.get("o")
        if nroom is None or o is None:
            return
        got = native.tick(nroom, context.handles_of(o, seating.chairs), lambda chair: roomconfig.current().mods_of(chair))
        for key in ("native_ctl", "native_reconcile"):
            store.set_error(key, got[key])

    from .phases import service_for as phase_service
    phase_ledger = phase_service(log, store, config.ROOM_ARC, config.PROJECT_DIR, config.PROJECT, config.PHASES, config.dev_room())
    for name, fn in (("roster", roster_pass), ("board", board_pass), ("bridge", bridge_pass),      # the relay poller starts after the bind
                     ("native", native_pass), ("tests", tests_pass), ("reviews", reviews_pass),
                     ("phases", phase_ledger.poll)):
        threading.Thread(target=poller, args=(name, config.INTERVALS[name], fn, store, stop),
                         name=f"poll-{name}", daemon=True).start()
    _check(stop, "the pollers")
    if retention != "off":
        threading.Thread(target=poller, args=("retention_ckpt", 600, checkpoints.Checkpointer(log, store).pass_, store, stop),
                         name="poll-retention-ckpt", daemon=True).start()

    room = mcp.Room(store, log, config.ROOM_ARC, chairs=chairs, relay_root=relay_root)
    room.phase_ledger = phase_ledger
    room.push_client = push_client.Client(log, store, config.ROOM_ARC, config.PROJECT,
                                         config.STATE / "push_client.json")
    watch["w"] = lifecycle.Watch(room)
    watch["room"] = room
    if room.receipts.registered:                                                # the Store's fold saw every receipt at replay
        receipt_events = lambda: ()                                             # noqa: E731
    else:
        receipt_events = lambda: store.bucket(("event", receipts_mod.EVENT))    # noqa: E731
        room.receipts.prime(receipt_events())                                   # row keys: the log's newest, before any scan

    def receipts_silent(chair, generation, state):
        db.record(log, store, frm="room", to=[chair], kind="system", arc=arc_of(chair),
                  body="receipts silent: loss UNKNOWN, count not claimed",
                  meta={"event": "receipts_silent", "chair": chair, "generation": generation,
                        "turns_seen": state.get("turns_seen")})
    spoolers.update(reader=receipt_spool.Spool(room.receipts, events=receipt_events),
                    silence=receipt_spool.Silence(), on_silent=receipts_silent, reach=receipt_spool.Reach())
    approvals = Approvals(room, Rules(), workspace_of=seating.workspace)
    seating.roles_of = approvals.rules.roles
    room.on_post = approvals.saw_post
    room.desk_lease = approvals.desk_lease
    threading.Thread(target=poller, args=("rules", config.INTERVALS["roster"], approvals.rules_pass, store, stop),
                     name="poll-rules", daemon=True).start()          # cc1#3: a refused rules.toml reload shows in errors

    # Lane H (codex.py): chairs the daemon owns as app-servers. An approval reaches the same ladder a Claude
    # chair's hook does; a finished item or turn goes in the log; a wake becomes a turn.
    def judge(chair, tool, tool_input, cwd, item_id, generation=None, session=None, *, action_context=None, policy_deny=None):
        # A Codex occupant's approval, with the generation its app-server was started as: a predecessor is held to
        # its lease and a stale one refused, before the ladder, exactly as a Claude pane's hook is at the gate.
        o = occ.get("o")
        payload = codex.judge_payload(tool, tool_input, cwd, item_id, session)
        v = approvals.boot_door_verdict(o, chair, generation, payload)   # a booting candidate's reads, before guard
        if v:
            return v
        refused = o.guard(chair, generation, tool) if o is not None and generation is not None else None
        if refused:
            return refused
        return approvals.decide(chair, payload, generation=generation, action_context=action_context,
                                policy_deny=policy_deny)

    def codex_event(chair, method, params, generation=None):
        for ev in codex.room_events(chair, method, params, generation):
            db.record(log, store, arc=arc_of(chair), **ev)
            if generation is not None:
                o.boot_vendor_error(chair, generation, ev.get("meta") or {})
        if generation is not None:
            o.heard_codex(chair, generation)      # G50: every notification is life (S1), before anything reads the quiet clock
            if method == "item/completed" and (params.get("item") or {}).get("type") in ("commandExecution", "fileChange", "mcpToolCall"):
                o.want_steer(chair, generation)   # S3: a tool boundary; the Waker, not this sink, sends
        a = act.get("a")
        if a is not None:
            try:
                a.codex(chair, method, params, generation)
                store.set_error("activity_codex", None)
            except Exception as e:             # noqa: BLE001 — named in errors; the log above is already written
                store.set_error("activity_codex", f"{chair}: {type(e).__name__}: {e}")
        item = (params.get("item") or {}) if method == "item/completed" else {}
        if item.get("type") in ("commandExecution", "fileChange") and item.get("status") == "completed":
            approvals.saw_post(chair, item.get("id"))      # the `ran` row, as a Claude chair's PostToolUse gives

    def boot_notes(chair):
        """An OC-role occupant's boot slice of the room's projection (oc#96); any other chair's own notes, or None when
        it has none (note 73581). Fails open: a render error never blocks a boot."""
        if role_table.has_behavior(approvals.rules.roles(chair), "owns_conversation"):
            return ledger.boot_context(store, arc_of(chair), log=log)
        return ledger.boot_context(store, arc_of(chair), chair, log=log)

    def ignite(chair, cwd):
        project, sources = canon.project_for_arc(arc_of(chair))
        text = adapter.ignition(chair, arc_of(chair), approvals.rules.roles(chair), cwd, project=project)
        if not sources.get("foundation"):
            text += " No foundation canon is configured yet; begin with the universal canon in your manifest."
        return text

    def chair_manifest(chair, generation, identity=None, sop=None):
        project, sources = canon.project_for_arc(arc_of(chair))
        seat = roomconfig.current().chairs.get(chair)
        return canon.manifest(project, chair, generation, sources=sources,
                              context=boot_notes(chair),
                              workspace=seating.workspace(chair), vendor=seat.vendor if seat else None,
                              roles=approvals.rules.roles(chair), identity=identity, sop=sop)

    # The seam (p5 §7.2): one adapter per chair, built once, here. The room holds every occupant's handle, and
    # the spawn route, the roster, the waker and event ingestion ask the Occupancy, never a vendor. Both vendors take
    # their tree from seating.workspace, the one rule the approvals and lifecycle also judge by (occ D1).
    # Every chair's model is model_of's answer (oc#40 slice 1), handed to both vendors' launches. Each launch asks the live
    # registry (oc#50), never the boot's snapshot: a seat added later launches by its own row.
    model_of = lambda chair: roomconfig.current().model_of(chair)             # noqa: E731
    fleet = codex.Fleet(cfg.vendor_chairs("codex"), seating.workspace, judge, model_of=model_of,
                        ledger=codex.Ledger(config.CODEX_LEDGER, store.boot_id), manifest_of=codex_manifest_of,
                        browser_of=lambda chair: "browser" in roomconfig.current().permissions_of(chair))
    held["fleet"] = fleet
    _check(stop, "the Codex fleet")
    fleet.screens = config.CHAIRS_ROOT
    fleet.receipt = lambda chair, generation, body: room.receipts.take(chair, arc_of(chair), generation, body)   # noqa: E731
    fleet.current = lambda chair, generation: occ.get("o") is not None and (occ["o"].generation(chair) or 1) == generation   # noqa: E731
    def stream_event(chair, event, text, generation=None, **meta):
        """A stream chair's receipt, alert or exit (room/stream.py), as one system event to the room's incident readers."""
        db.record(log, store, frm="room", to=roomconfig.current().oversight_to(arc_of(chair)), kind="system", arc=arc_of(chair),
                  body=text, meta=dict(meta, event=event, chair=chair, **({"generation": generation} if generation else {})))

    def seat_adapter(chair, cfg_of=roomconfig.current, **kw):
        """One chair's adapter by its vendor: the Claude pane or stream, or an OpenCode ACP seat. The ACP seat is
        wired to the same `judge` the Codex app-server uses, so one rule set answers every vendor's tool calls."""
        row = cfg_of().chairs.get(chair)
        if row is not None and row.vendor == "opencode":
            return opencode.OpenCodeAdapter(chair, emit=stream_event, judge=judge, **kw)
        return claude_adapter(chair, cfg_of=cfg_of, **kw)

    def claude_adapter(chair, cfg_of=roomconfig.current, **kw):
        """A seat with `stream = true` in `cfg_of()` is built as a daemon-owned stream-json process (Wake C); every other seat is a pane."""
        if cfg_of().stream_of(chair):
            return stream.StreamAdapter(chair, emit=stream_event, **kw)
        return adapter.ClaudeAdapter(chair, **kw)

    def claude_kw_of(cfg_of):
        """What a Claude adapter reads, per chair, from `cfg_of()`: the live registry (boot, a seat added later), or the
        registry with ONE launch row swapped in (oc#264). A new reader is added here once, for both paths."""
        return dict(vendor_status=seating.vendor_status, workspace_of=seating.workspace,
                    autocompact_of=lambda chair: cfg_of().autocompact_of(chair),
                    remote_control_of=lambda chair: cfg_of().remote_control_of(chair),
                    mods_of=lambda chair: cfg_of().mods_of(chair), model_of=lambda chair: cfg_of().model_of(chair),
                    chrome_of=lambda chair: cfg_of().chrome_of(chair),
                    agent_of=lambda chair: cfg_of().agent_of(chair),
                    lean_of=lambda chair: cfg_of().lean_of(chair),
                    mail_of=lambda chair: cfg_of().mail_of(chair),
                    desk_of=lambda chair: role_table.has_behavior(roomconfig.current().roles_of(chair), "commits"),
                    permissions_of=lambda chair: roomconfig.current().permissions_of(chair),
                    label_of=lambda chair: roomconfig.remote_label(chair, cfg_of()))

    claude_kw = claude_kw_of(roomconfig.current)
    seating.adapters = adapter.build((*cfg.vendor_chairs("claude"), *cfg.vendor_chairs("opencode")), fleet,
                                     make=seat_adapter, **claude_kw)
    for a in seating.adapters.values():
        a.observe(codex_event)                  # a pane pushes nothing (its transcript is read); an app-server does

    def make_adapter(chair, row):
        """oc#50: a seat added live gets the adapter a boot-time chair of its vendor gets, wired the same way."""
        a = fleet.add(chair) if row.vendor == "codex" else seat_adapter(chair, **claude_kw)
        a.observe(codex_event)
        return a

    def drop_adapter(chair, row):
        if row.vendor == "codex":
            fleet.remove(chair)

    def drop_built(chair, a):
        """oc#264: an adapter no generation runs on. A Codex name leaves the fleet only when the registry row is not Codex."""
        seat = roomconfig.current().chairs.get(chair)
        if getattr(a, "vendor", None) == "codex" and seat is not None and seat.vendor != "codex":
            fleet.remove(chair)

    def build_launch_adapter(chair, launch):
        """oc#264: an adapter bound to ONE launch row (a target's, or a recorded predecessor's): model, mail, mods,
        autocompact, remote control and stream come from that row, not the registry's current row. A bad row raises."""
        row = roomconfig.parse_chair(chair, launch)

        def view():
            cfg = roomconfig.current()
            return dataclasses.replace(cfg, chairs={**cfg.chairs, chair: row})
        if row.vendor == "codex":
            # P11-14: a registered candidate id picks the generation's own pins (hash rechecked here and again per spawn);
            # a row without one is the fleet's pinned binary. An unregistered id raises, so the handoff is refused by name.
            a = fleet.make(chair, lambda c: view().model_of(c), vendors.manifest_of(row.exe) if row.exe else codex.MANIFEST)
        else:
            a = seat_adapter(chair, cfg_of=view, **claude_kw_of(view))
        a.observe(codex_event)
        return a

    # The activity stream (oc room:5088): one tailer thread over the seated Claude chairs; Codex arrives by codex_event.
    # The OC chair's final text of each turn goes to the owner's Conversation (§2).
    def conversation_holders():
        current = roomconfig.current()
        return tuple(dict.fromkeys(h for role in role_table.with_behavior("owns_conversation")
                                   for h in current.holders(role, "*")))

    final = activity.final_responses(log, store, arc_of, conversation_holders)

    def turn_end(chair, generation, turn, text):
        final(chair, generation, turn, text)
        if reqs.get("r") is not None:
            try:
                reqs["r"].poke(chair)            # a pending handoff request starts on its chair's turn end (oc#45)
                store.set_error("requests", None)
            except Exception as e:             # noqa: BLE001 — named in errors; the bridge pass tries again
                store.set_error("requests", f"{chair}: {type(e).__name__}: {e}")
    act["a"] = activity.Activity(store, seating.adapters, turn_end)
    room.turn_of = act["a"].turn               # oc room:4945: a chair's say/ask/answer carries its turn
    threading.Thread(target=poller, args=("activity", config.INTERVALS["activity"], act["a"].pass_, store, stop),
                     name="poll-activity", daemon=True).start()
    # oc#33 (oc g19 room:11543, 11588, 11620): the silence alarm, in the daemon tick, which owns board, turn and occupancy
    # truth. It wakes only the seated OC, and only a live ROOM occupant can be woken (its wake is db.record mail, which
    # never crosses to a relay seat; Fable room:11301). The summary says how each quiet chair is seated. It judges
    # nothing until the boot resume is done (Fable F1). The threshold defaults to room.toml
    # [silence] quiet_min (frozen at boot); the owner's cockpit override, state/silence.json, is read each pass (P12-4).
    def seat_of(chair):
        return ("room chair" if approvals.room_reachable(chair) else
                "relay seat" if approvals.reachable(chair) else "not seated")
    settled = threading.Event()
    def owner_holders():
        current = roomconfig.current()
        return tuple(dict.fromkeys(h for role in role_table.with_behavior("owner_tools")
                                   for h in current.holders(role, config.ROOM_ARC)))

    quiet = silence.Silence(store, log, config.ROOM_ARC, reachable=approvals.room_reachable, seat_of=seat_of,
                            turn_at=act["a"].last_at, quiet_s=cfg.silence_quiet_min * 60, ready=settled.is_set,
                            mode=modes.name)
    threading.Thread(target=poller, args=("silence", config.INTERVALS["silence"], quiet.pass_, store, stop),
                     name="poll-silence", daemon=True).start()
    # oc#100 v1 (oc g63 room:45905): an open A-item on the owner's Desk pages their phone through the DESK chair, once.
    pages = pager.Pager(store, log, config.ROOM_ARC, reachable=approvals.room_reachable, ready=settled.is_set,
                       mode=modes.name)
    threading.Thread(target=poller, args=("pager", config.INTERVALS["pager"], pages.pass_, store, stop),
                     name="poll-pager", daemon=True).start()
    steward_emit.arm()                          # G28 S2: from here a room's asks, refusals, alarms and OC handoffs reach the Steward
    if steward.is_steward_room():               # P23-7 A: the Steward's check-in to its current OC, at the owner's cadence
        checkin = steward_timers.CheckIn(
            lambda oc, body, meta: db.record(log, store, frm="room", to=[oc], kind="say", arc=config.ROOM_ARC, body=body, meta=meta),
            lambda ev, holders: steward_timers.activity_after(log, ev, holders),
            lambda: roomconfig.current().holders("OC", config.ROOM_ARC),
            lambda: steward_settings.load().values,
            lambda oc: occ["o"].seat_state(oc) if "o" in occ and settled.is_set() else None,   # unknown until occupancy is built and the boot resume is settled
            lambda oc, how, since: steward_vacant_alarm(log, store, occ["o"], oc, how, since),
            heal=steward_heal.Heal(                                   # P23-235: Stew's seat comes back on its own, then the alarm
                lambda oc, guard: steward_heal.resume(occ["o"], srv.origin, oc, guard), lambda oc: occ["o"].stop_epoch(oc),
                lambda text, meta: db.record(log, store, frm="room", to=["room"], kind="system", arc=config.ROOM_ARC, body=text,
                                             meta=meta),
                left_vacant=lambda oc: occ["o"].own_vacancy(oc)))
        threading.Thread(target=poller, args=("steward_checkin", steward_timers.POLL_S, checkin.pass_, store, stop),
                         name="poll-steward-checkin", daemon=True).start()
        # P36-15/16: the one resource watch. The phone is built below, so the send looks it up when it fires. Wakes no chair.
        room.watch = steward_watch.Watch(
            [steward_watch.Check("memory", steward_watch.memory_check(), config.WATCH_MEMORY_S),
             steward_watch.Check("disk", disk_watch.DiskCheck().readings, config.WATCH_DISK_S, disk_watch.probe_pick)],
            log, store, config.ROOM_ARC, lambda text, ref: room.phone.send(text, ref))
        # P36-26 2b: the model-free pull that keeps each paired room's push control fresh, only while a page reads /api/steward/pushlog.
        steward_pushpull.start(log, store, config.ROOM_ARC, lambda: getattr(held.get("srv"), "pushlog_seen", None), stop, poller)
    else:                                    # P23-7 B: tell the Steward when a required role has sat empty past grace
        grace = steward_timers.Grace(steward_seat.missing, lambda: steward_settings.load().values, steward_link.send_event)
        threading.Thread(target=poller, args=("steward_grace", steward_timers.POLL_S, grace.pass_, store, stop),
                         name="poll-steward-grace", daemon=True).start()
    # oc#201 (room:159831): the owner's Telegram chat. Inbound is a poll of the Bot API; outbound is `say to=phone`.
    # oc#274: one owner, one phone. Every room sends through the machine's one pairing and drains its own spool;
    # whichever daemon holds the bot's poll lock polls it.
    room.phone = telegram.Telegram(store, log, config.ROOM_ARC,
                                   lambda: sorted(owner_holders()),
                                   room_id=config.PROJECT)
    room.deletes = room.phone.deletes = deletes.Deletes(store, log, config.ROOM_ARC, room.phone.send, config.PROJECT)     # P45-1
    room.rules = room.phone.rules = prune_rules.Rules(store, log, config.ROOM_ARC, room.phone.send, config.PROJECT)     # P45-2
    if steward.is_steward_room():               # the watch's send reads room.phone, so its poller starts only now
        threading.Thread(target=poller, args=("steward_watch", config.INTERVALS["watch"], room.watch.pass_, store, stop),
                         name="poll-steward-watch", daemon=True).start()
    lapses["d"] = auth_lapse.Detector(log, store, config.ROOM_ARC, lambda: sorted(owner_holders()), modes.name, room.phone.send)
    try:
        room.phone.migrate()                    # oc#289 12a: an old per-room telegram.json becomes the machine's pairing, once
    except (OSError, ValueError) as e:
        print(f"telegram pairing migration failed: {telegram.scrub(e)}", flush=True)
    threading.Thread(target=poller, args=("telegram", telegram.POLL_S, room.phone.pass_, store, stop, room.phone._release),
                     name="poll-telegram", daemon=True).start()
    room.desktop = desktop.Desktop(store, log, config.ROOM_ARC)      # `say to=desktop`: the frame's toasts
    threading.Thread(target=poller, args=("desktop", desktop.PICKUP_S // 3, room.desktop.pass_, store, stop),
                     name="poll-desktop", daemon=True).start()
    o = occupancy.Occupancy(seating, seating.adapters, chairs, room, approvals, ignition=ignite,
                            relay_seated=migrate.relay_guard(seating, config.ROOM_ARC),
                            # oc#49: a fresh canon manifest every launch, resume and handoff (+, oc#96, an OC's boot
                            # slice of the room's projection; any other chair's own notes)
                            canon=chair_manifest, hours=hours, mode=modes.name)
    o.archive_codex = fleet.archive_terminal
    fleet.live_threads, fleet.own_roots = o.live_thread_ids, lambda: (config.CHAIRS_ROOT,)      # P42-3: the sweep's held set and roots
    o.appserver_threads = fleet._held_threads                                                   # and the Steward's ids-only read
    o.active_threads = fleet.active_threads                      # the archive guard: live app-servers and in-flight resumes, never seating history
    fleet.archive_event = lambda chair, thread_id, result: o._event(
        chair, "codex_thread_archive", f"{chair} thread {thread_id}: {result}", thread_id=thread_id, result=result)
    approvals.rules.boot_reads = o.boot_reads    # the one narrow read grant while an occupant boots (rules.py)
    o.build_adapter, o.drop_adapter = build_launch_adapter, drop_built      # oc#264: per-generation adapters; restore() rebuilds a predecessor's
    held["o"] = o                               # before restore(): a restore that raises midway still stops what it started
    o.restore()                                 # an open lease never survives a boot
    _check(stop, "o.restore()")
    fleet.restored = True                       # P42-3: the Codex archive sweep may run only from here
    room.occupancy = o
    # The push mirror starts only now: a broker tap row is mailed to the seated DESK, which needs the occupancy.
    room.push_client.desk_of = lambda: [c for c in roomconfig.current().holders("DESK", config.ROOM_ARC) if o.ref(c) is not None]
    threading.Thread(target=poller, args=("push_broker", 5, room.push_client.mirror, store, stop),
                     name="poll-push-broker", daemon=True).start()
    waker.payload, waker.sent = o.wake_payload, o.wake_sent      # a Codex wake carries its mail in the turn (batches.py)
    room.anchor_service = anchor.Anchor(store, log, config.ROOM_ARC, o, act["a"],
                                        owner_holders, settled.is_set)
    threading.Thread(target=poller, args=("anchor", config.INTERVALS["activity"],
                                           room.anchor_service.pass_, store, stop),
                     name="poll-anchor", daemon=True).start()
    room.runner_poll = runner_poll.RunnerPoll(log, store, config.ROOM_ARC)   # P21-56: durable receipt for each nonce
    threading.Thread(target=poller, args=("runner", config.INTERVALS["runner"], room.runner_poll.pass_, store, stop),
                     name="poll-runner", daemon=True).start()
    if config.LETTERS_OUT:                      # T3 S2c3b: settle the letters handed to the switchboard
        threading.Thread(target=poller, args=("letters_out", letters_out.PASS_EVERY_S, lambda: letters_out.watch_pass(log, store), store, stop),
                         name="poll-letters-out", daemon=True).start()
    room.frame_approvals = approvals
    room.frame_client = frame_client.FrameClient()
    # oc#96: the room renders a handoff document from its log (handoff next=...), and snapshots an OC's at a compaction.
    room.render_handoff = lambda chair, g, nxt, oc, review=None: ledger.handoff_doc(
        log, store, arc_of(chair), chair, g, nxt, str(seating.workspace(chair)), oc=oc, drift=review)
    watch["w"].snapshot = lambda seat, sid, n: ledger.snapshot(
        store, arc_of(seat), seat, getattr(o.ref(seat), "generation", None), str(seating.workspace(seat)), n)

    def session_of(chair):
        # oc#48: the current occupant's session and vendor, for ROUTINE's own-scratch class. Never a candidate or prev.
        ref = o.ref(chair)
        vendor = "codex" if ref and isinstance(ref.handle, codex.CodexChair) else "claude"
        if not ref or not ref.session_id:
            return None
        handle, stamp = ref.handle, None
        if vendor == "codex":
            stamp = getattr(handle, "_boot", None)
            if not isinstance(stamp, str) or re.fullmatch(r"[a-f\d]+", stamp) is None:
                stamp = None
        elif not isinstance(handle, stream.StreamProc):
            child = ((ref.echo or {}).get("runtime") or {}).get("child") or {}
            if type(child.get("pid")) is int and child["pid"] > 0 and type(child.get("created")) is int and child["created"] > 0:
                stamp = {"pid": child["pid"], "created": child["created"]}
        digest = None
        if stamp:
            descriptor = json.dumps({"vendor": vendor, "stamp": stamp},
                                    sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            digest = hashlib.sha256(descriptor.encode("utf-8")).hexdigest()
        return {"occupant_session": ref.session_id, "vendor": vendor, "generation": ref.generation,
                "launch_sha256": digest}

    approvals.session_of = session_of

    def cap_state(chair):
        # The hard stop's one input (oc#182), composed by approve.cap_input: the occupant's own used tokens, read now from
        # the count it writes itself, its transcript (Claude) or its rollout or app-server (Codex). Never a Claude chair's
        # statusline: status.json has its own writer, which can freeze below the hard stop while the chair works on (cxqc
        # room:133840). The grace is floored at this daemon's start, as oc#81's quiet clock is (occ room:44416).
        ref, now = o.ref(chair), time.time()
        if ref is None or ref.booting is not None or not ref.session_id:
            return None
        seat = roomconfig.current().chairs.get(chair)          # the chair's own vendor: a Claude seat reads no rollout,
        vendor = seat.vendor if seat is not None else "claude"   # and an ACP seat has neither statusline nor transcript
        row = {"vendor": vendor, "session_id": ref.session_id, "cwd": str(seating.workspace(chair)), "state": "occupied",
               **({"model": roomconfig.current().model_of(chair)} if vendor == "opencode" else {})}
        handle = None if vendor == "claude" else getattr(ref, "handle", None)
        return cap_input(ref, context.context_of(row, handle, now), o._started, now, row["cwd"], vendor)

    approvals.cap_state = cap_state
    room.capped, room.cap_why = approvals.capped, approvals.cap_why
    seating.witness = o.state
    room.since_of = lambda address: o.since_of(address, store)
    occ["o"] = o
    # Retired panes (oc g59 room:41001): the RAM floor and an earlier daemon's leftover panes, after restore().
    threading.Thread(target=poller, args=("retired", config.INTERVALS["retired"], o.reap, store, stop),
                     name="poll-retired", daemon=True).start()

    # Chair utilization (owner room:130687, oc note room:130846): a 300 s recommendation to OC, never an action.
    def util_blockers(chair):
        why = []
        try:
            if chair in worktrees.bound(str(config.PROJECT_DIR)).values():
                why.append("worktree")
        except worktrees.WorktreeError:
            why.append("worktrees unreadable")
        if chair in utilization.owned_rows(store, config.ROOM_ARC):
            why.append("board row")
        if approvals.outstanding(chair):
            why.append("approval")
        if o.pending(chair) or bridge.unread(store, chair, o.since_of(chair, store), o.generation(chair)):
            why.append("mail")
        lease = ((seating.last(chair) or {}).get("prev") or {}).get("lease_open")
        if lease or (reqs.get("r") is not None and reqs["r"].open_for(chair)):
            why.append("handoff")
        return why

    def util_stamp(chair):
        ref = o.ref(chair)
        return max(act["a"].last_at(chair) or 0, ref.since if ref is not None else 0) or None

    idle = utilization.Utilization(
        store, log, config.ROOM_ARC,
        chairs_of=lambda: [c for c in roomconfig.current().chairs if arc_of(c) == config.ROOM_ARC],
        roles_of=lambda c: roomconfig.current().roles_of(c), state_of=o.state, stamp_of=util_stamp, blockers_of=util_blockers,
        claims_of=lambda: silence.claims(store, config.ROOM_ARC),
        oc_of=owner_holders, reachable=approvals.room_reachable, ready=settled.is_set)
    threading.Thread(target=poller, args=("utilization", config.INTERVALS["utilization"], idle.pass_, store, stop),
                     name="poll-utilization", daemon=True).start()
    # oc#50: the one owner of seat changes, for the cockpit's route and OC's room tool alike.
    room.seats = seatreg.Seats(o, seating.adapters, make_adapter, drop_adapter,
                               record=lambda to, body, meta: db.record(log, store, frm="room", to=to, kind="system",
                                                                       arc=arc_of(meta.get("seat")), body=body, meta=meta),
                               errors=store.set_error, arcs_changed=lambda: store.publish("arcs", {}),
                               **seat_services(room))
    o.publish = lambda chair, launch, check, by=None: room.seats.publish_target(chair, roomconfig.parse_chair(chair, launch), check, by)
    srv = make_server(store, token, port=port, room=room, chairs=chairs, approvals=approvals, seating=seating,
                      adapters=seating.adapters, occupancy=o)
    held["srv"] = srv
    code = codeboard_services(log, store)
    held["codeboard"], held["languages"] = code.semantic, code.languages
    srv.codeboard, room.codeboard, srv.shares = code.handlers, code.tool, code.shares
    threading.Thread(target=poller, args=("codeboard_lsp", 60, code.languages.sweep, store, stop),
                     name="poll-codeboard-lsp", daemon=True).start()
    srv.boot_marker = boot_marker
    boot_marker("server bound")
    _check(stop, "the server bind")
    if relay_root is not None:                  # bridge off: the relay is not read. Its first pass is the cold scan, now off the boot path
        threading.Thread(target=poller, args=("relay", config.INTERVALS["relay"], relay_pass, store, stop), name="poll-relay", daemon=True).start()
    room.seats.origin = srv.origin
    if steward.is_steward_room():               # P23-6A: the second read, once the seats can start its reviewer; boot voids an open one
        room.reads = second_read.Reads(
            config.STATE / second_read.FILE,
            lambda to, kind, body, meta: db.record(log, store, frm="room", to=to, kind=kind, arc=config.ROOM_ARC, body=body, meta=meta),
            room.seats.lifecycle, o.ref, o.vacancy, o.generation, lambda: roomconfig.current().holders("OC", config.ROOM_ARC))
    srv.activity = act["a"]
    # Every handoff is a request (oc#45): the chair's own tool, the cockpit route and the lifecycle file here, and it
    # spawns the successor from this daemon. It re-reads its evidence AFTER o.restore() has closed any open lease.
    reqs["r"] = requests.Requests(room, o, srv.origin)
    boot_marker("requests set up")

    def vendor_note(event, text, **meta):
        """P11-14: a vendor rollout's step, one system event to the room's oversight readers (old and new binaries, who filed it)."""
        db.record(log, store, frm="room", to=roomconfig.current().oversight_to(config.ROOM_ARC), kind="system", arc=config.ROOM_ARC,
                  body=text, meta=dict(meta, event=event))
    room.vendor_service = vendors.Service(
        vendors.RoomOps(roomconfig.current, o, lambda: reqs.get("r"), lambda: store.recent(5000)), vendor_note)
    threading.Thread(target=poller, args=("vendors", config.INTERVALS["board"], room.vendor_service.pass_, store, stop),
                     name="poll-vendors", daemon=True).start()
    boot_marker("vendor service started")

    def hold_signals(chair):
        row = next((r for r in roster_rows["rows"] if r.get("chair") == chair and r.get("origin") == "room"), None)
        cur = o.ref(chair)
        if row is None or cur is None:
            return None
        ctx = row.get("context") or {}
        now = time.time()
        age = lifecycle._age_s(ctx.get("read_at"), now) if ctx.get("read_at") else None
        # The owner's hold keeps its own turn clause (until_turn), so the hold still reads the occupant's turn
        if chair in roomconfig.current().vendor_chairs("claude"):
            last = act["a"].last_read(chair)
            turn = (last[1] or None) if last and last[0] == cur.session_id else None   # another session's isn't ours
            fresh = bool(last) and last[2] <= config.CAP_STALE_S
        else:
            turn = act["a"].turn(chair, cur.session_id, cur.generation)
            fresh = turn is not None
        vendor = row.get("vendor")
        return {"generation": cur.generation, "session": cur.session_id, "turn": turn,
                "turn_fresh": fresh, "pct": ctx.get("pct"), "context_age": age, "now": now,
                "compactions": watch["w"].compactions_of(vendor, ctx, row.get("cwd"), cur.session_id),
                "safety": handoff_override.safety_pct(vendor)}

    reqs["r"].status_of = hold_signals
    watch["w"].hold_for = reqs["r"].hold_for
    approvals.hold_for = reqs["r"].hold_for
    reqs["r"].restore()
    boot_marker("requests restored")
    _check(stop, "the requests restore")
    # P13-6: an OC's handoff is checked by the other vendor before it files; one the restart cut short files unverified.
    room.drift = drift.Drift(room, reqs["r"], room.render_handoff)
    room.drift.restore()
    boot_marker("drift restored")
    o.on_activated = room.drift.release          # oc#225: a late verdict held for the next generation goes out when it is current
    # oc#186: QCA's Fable decisions, carried out one at a time by the daemon; one the restart cut short runs again.
    room.mode = modes
    room.fable = fable.Fable(room)
    room.fable.restore()
    boot_marker("fable restored")
    room.fable.start()                          # its worker thread has no stop: a failed in-process start leaves it (named residual)
    boot_marker("fable started")
    _check(stop, "the fable start")
    # oc#189: each rendered move of main marks the code it changed as due for QCA.
    threading.Thread(target=poller, args=("fable_due", config.INTERVALS["reviews"], room.fable.mark, store, stop),
                     name="poll-fable-due", daemon=True).start()
    room.declared = lambda arc: declared_instances(arc=arc)     # oc#208: the live declarations, read per send
    # oc#202: guests, outside apps that talk to the room through their own route. A guest name may not be a relay address
    # visible now: a declared instance, or a sender or recipient the relay bridge has carried on this arc.
    def relay_names():
        seen = set(declared_instances(arc=config.ROOM_ARC))
        for e in store.bucket(("relay", config.ROOM_ARC)):
            seen.add(e.get("from"))
            seen.update(guests_mod.to_of(e))
        return seen
    room.guests = srv.guests = guests_mod.Guests(store, log, relay_names=relay_names)
    srv.guest_room = guest_room.GuestRoom(room, room.guests)
    # oc#227: a codex_queue guest's unread mail is nudged once per batch (room/guests.py wake_pass); the others are never pushed
    threading.Thread(target=poller, args=("guest_wake", guests_mod.WAKE_POLL_S, room.guests.wake_pass, store, stop),
                     name="poll-guest_wake", daemon=True).start()
    room.memory = memory.Memory(room)          # oc#190: memories proposed, ruled by OC, written on the Desk's call
    room.requests = srv.requests = reqs["r"]
    room.seats.requests = reqs["r"]
    boot_marker("guests and memory set up")
    srv.remote = remote.start(store, room, seating, srv.shares)       # P20-1: the phone page's own loopback socket; None is off or failed, said on the error board
    if srv.remote is not None:
        held["remote"] = srv.remote
    print(f"TSaR room  boot_id={store.boot_id}  http://{config.HOST}:{port}/", flush=True)
    why = (store.errors.get("remote_listener") or {}).get("detail")
    print(f"  remote  {f'{remote.HOST}:{srv.remote.port}' if srv.remote is not None else why or 'off'}", flush=True)
    print(f"  token   {token_path}  [{token_note}]", flush=True)
    print(f"  config  {cfg.path}  sha256 {cfg.sha256[:16]}  chairs {', '.join(cfg.chairs)}", flush=True)
    print(f"  seats   {seats_note}", flush=True)
    print(f"  relay   {relay_root or 'OFF: the bridge is off, nothing is scanned or written'}"
          f"  ({len(store.events)} events at start)", flush=True)
    print(f"  boards  {config.BOARDS_DIR or 'none set (ROOM_BOARDS_DIR): no relay boards are imported'}", flush=True)
    print(f"  log     {config.ROOM_DB}  ({replayed} room events replayed)", flush=True)
    print(f"  rules   {config.RULES}  ({approvals.rules.error or 'loaded'})", flush=True)
    print(f"  chairs  {', '.join(seating.chairs)}  ({config.SEATING})", flush=True)
    print(f"  decls   {config.DECLS_PATH}", flush=True)
    print(f"  {flag_file.describe('room', config.FLAGS)}", flush=True)
    print(f"  web     {config.WEB_DIR}", flush=True)
    boot_marker("banner printed")
    # The server is bound, so an app-server's MCP connect waits in the backlog until serve_forever takes it.
    def boot_resume():
        try:
            if stop.is_set():                   # a stop during start resumes no one; settled still sets below
                return
            # oc#104 slice 2: an earlier daemon's app-servers are ended BEFORE any resume, or the resume meets its
            # thread still held (room:47011: the boot resume waited on orphan 50668 until the Desk killed it). A chair
            # whose orphan could not be proven stopped is not resumed this boot (cxc2 room:46742 #1): the duplicate.
            try:
                swept = fleet.ledger.sweep()
            except (OSError, ValueError) as e:  # unreadable ledger: no sweep, said; each Codex start then fails loudly
                store.set_error("codex_sweep", f"{type(e).__name__}: {e}")
                swept = None                    # swept() records it unreadable: no recovery reads that as a clean sweep
            if stop.is_set():                   # the sweep can block: a stop during it still resumes no one
                return
            o.resume_at_boot(srv.origin, skip=o.swept(swept), stop=stop)   # blocking; a stop now keeps later chairs down
        finally:
            settled.set()                       # resumed or failed on the record: reachability is now what it is
    threading.Thread(target=boot_resume, name="boot-resume", daemon=True).start()
    boot_marker("boot-resume thread started")
    return Runtime(srv, stop, held)
