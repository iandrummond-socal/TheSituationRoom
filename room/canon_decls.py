"""The product canon server's relay declarations (orch#53, P21-35 S5): `declare` and `undeclare`, and the store they write.

The store is canon_decls.json in the machine folder, in the SAME schema as the legacy librarian's anchor_sessions.json for every key the room reads
({sid: {"decl": {...}, "instance", "last_call_utc", "last_tool", "heartbeat"}}), so roster.load_declarations parses it unchanged. It is
not canon_sessions.json: SessionStore.mint keeps only sids that have a verifier, so imported records would be dropped on the first mint.

Who may write: a VERIFIED session (the /mcp gate puts it in canon_sessions.CURRENT). `declare` writes only the caller's own sid, so an
imported sid, which no credential owns, can never be declared onto; recovery is a new owned session declaring the same harness_id and
instance. `undeclare` keeps the legacy librarian's reach (any sid in the store, because a retired seat's window cannot retire itself) and stamps
`undeclared_by`, the verified caller, beside `undeclared_utc`.

When writes are allowed (decided under the cross-process lock, the same one rollback holds, so a writer that passed its precheck cannot
write after rollback removed the marker): the `decls_moved` marker exists AND every registered room answers /api/identity as itself with
decls_path equal to this store. A down, wrong-id, unreadable or old-build room blocks, by name. The first write creates and fsyncs the
`decls_written` flag BEFORE writing the store; rollback (room.decls_cutover) refuses once that flag exists. A crash between the two
leaves the flag, so rollback stays refused.

Liveness: every tool call by a declared, verified session stamps its record (last_call_utc, last_tool, heartbeat), in memory at once
and on disk at most every PERSIST_EVERY seconds through the same lock, marker and first-write flag, merging only those three fields
onto a fresh read; `pairs` merges the unsaved stamps over what it reads. The legacy librarian swallows a failed stamp save; here an ordinary tool's
failed save fails the call by name (a named divergence), while boot, which never refuses, turns it into a warning line.
"""
import contextlib
from . import filelock
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import canon_serve, canon_sessions, local_http, registry
from .canon_serve import _group, _stamp
from .canon_sessions import StoreError, _read, _write

MACHINE = canon_serve.MACHINE
RELAY_NAME = re.compile(r"^from_([A-Za-z0-9][A-Za-z0-9_-]*)_to_([A-Za-z0-9][A-Za-z0-9_-]*)_[0-9]+\.md$", re.I)
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")             # RELAY_NAME's token charset
LOCK_WAIT_S = 10.0
PERSIST_EVERY = 60                         # a declared seat's activity stamps reach disk at most this often, as in the legacy librarian
HEARTBEAT_TOOLS = frozenset({"anchor", "now"})      # counted as calls, flagged heartbeat: alive, not working
_THREAD = threading.Lock()                 # msvcrt locks are per handle: one writer thread at a time keeps them honest


class DeclError(RuntimeError):
    """A declaration write that was refused, by name."""


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm(path):
    return os.path.normcase(os.path.normpath(path)) if isinstance(path, str) and path else None


def rooms_off_new_path(path):
    """-> the registered rooms NOT proven to read `path`: they answer as another room, answer without that decls_path, or do not
    answer (down, hung, unreadable). Unlike keystore.unfenced_peers, a refused connection counts: a room that is not running holds
    no path to report."""
    want, off = _norm(str(path)), []
    try:
        rooms = registry.load()
    except registry.RegistryError as exc:
        raise DeclError(f"declarations are refused: the room registry is unreadable: {exc}") from exc
    for room_id, entry in rooms.items():
        try:
            identity = local_http.identity(entry["port"])
        except (OSError, ValueError):
            off.append(room_id)
            continue
        if identity is None or identity.get("room_id") != room_id or _norm(identity.get("decls_path")) != want:
            off.append(room_id)
    return off


def _present(path):
    """True when `path` exists, False when it is definitely missing; any other answer from the filesystem raises."""
    try:
        Path(path).lstat()
    except FileNotFoundError:
        return False
    return True


class Decls:
    """The declaration store and its three companions: the marker, the first-write flag and the lock file."""

    def __init__(self, folder=None, rooms_off=None, clock=time.monotonic):
        self.clock, self.sids, self.stamps, self.persisted = clock, None, {}, None
        self.folder = Path(folder or MACHINE)
        self.path, self.marker = self.folder / "canon_decls.json", self.folder / "decls_moved"
        self.written, self.lockfile = self.folder / "decls_written", self.folder / "canon_decls.lock"
        self.rooms_off = rooms_off or rooms_off_new_path

    @contextlib.contextmanager
    def locked(self):
        with _THREAD:
            self.folder.mkdir(parents=True, exist_ok=True)
            with open(self.lockfile, "a+b") as handle:
                deadline = time.monotonic() + LOCK_WAIT_S
                while True:
                    try:
                        handle.seek(0)
                        filelock.lock(handle.fileno(), blocking=False)
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise DeclError(f"{self.lockfile.name} is held by another process; try again") from exc
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    handle.seek(0)
                    filelock.unlock(handle.fileno())

    def read(self):
        return _read(self.path)

    def has_written(self):
        return _present(self.written)

    def mutate(self, change):
        """Run `change(data)` -> (result, dirty) on the store read fresh from disk, under the lock; save when dirty. Refuses, by name,
        before reading when the marker is absent or any room is off the new path."""
        with self.locked():
            if not _present(self.marker):
                raise DeclError("declarations are not served here yet: the decls_moved marker is absent (the cutover has not run)")
            off = self.rooms_off(self.path)
            if off:
                raise DeclError(f"declarations are refused until every room reports the new decls path; not reporting it: {off}")
            data = self.read()
            result, dirty = change(data)
            if dirty:
                self._save(data)
                self.sids = set(data)
            return result

    def _save(self, data):
        """The first-write flag, fsynced, BEFORE the store is written; the caller holds the lock."""
        fd = os.open(self.written, os.O_CREAT | os.O_WRONLY)
        try:
            os.write(fd, b"1")
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            _write(self.path, data)
        except OSError as exc:
            raise StoreError(f"the declaration store could not save {self.path.name}: {type(exc).__name__}") from exc

    def known(self):
        """The sids that have a record in the store: a cache for stamp, never write authority (a flush re-reads the file)."""
        if self.sids is None:
            self.sids = set(self.read())
        return self.sids

    def stamp(self, sid, tool):
        """Record a call by `sid` as that seat's activity (the legacy librarian's passive liveness): in memory on every call, on disk at most every
        PERSIST_EVERY seconds. Only a sid that already has a record; a session that never declared is not on the board."""
        if sid not in self.known():
            return
        self.stamps[sid] = {"last_call_utc": now_utc(), "last_tool": tool, "heartbeat": tool in HEARTBEAT_TOOLS}
        if self.persisted is None or self.clock() - self.persisted >= PERSIST_EVERY:
            self.flush()

    def overlay(self, data):
        """`data` with the unsaved activity stamps merged onto the records it has. Never creates a record and touches no other field."""
        for sid, fields in list(self.stamps.items()):                # a snapshot: another request thread may stamp a new sid meanwhile
            if isinstance(data.get(sid), dict):
                data[sid].update(fields)
        return data

    def flush(self):
        """Save the activity stamps under the rollback lock: only when the marker exists, onto a fresh read of the store, only the three
        stamp fields of records that are still there (an undeclare made since is not overwritten, an undeclared arc is not revived),
        with the first-write flag fsynced first. A failed save raises StoreError."""
        with self.locked():
            if not _present(self.marker):
                return
            data = self.read()
            self._save(self.overlay(data))
            self.sids, self.persisted = set(data), self.clock()


STORE = [None]                                               # the Decls, bound by the switchboard route
SESSIONS = [None]                                            # the SessionStore (its record carries the client's self-reported name)


def bind(decls):
    STORE[0] = decls


def bind_sessions(sessions):
    SESSIONS[0] = sessions


def stamp(tool):
    """The canon_serve.DECL_STAMP seam: the call's tool on the VERIFIED session's declaration, and nothing without one."""
    sid = canon_sessions.CURRENT.get()
    if sid is not None:
        STORE[0].stamp(sid, tool)


def decl_apply(rec, session="", arc="", what_for="", seat="", instance="", harness_id=""):
    """Merge a declaration into a record: ONLY the fields given. what_for_utc moves only when the intent text changes; declared_utc
    on every declaration. `decl["instance"]` is the relay seat token; `rec["instance"]` is the client's self-reported name."""
    for field, value in (("arc", arc.strip().strip("\\/")), ("instance", instance.strip())):
        if value and not TOKEN.fullmatch(value):             # both become path parts under the relay root
            raise DeclError(f"{field} {value!r} is not a relay name: letters, digits, '_' and '-', starting with a letter or digit")
    now = now_utc()
    d = rec.get("decl") or {}
    if session:
        d["session"] = session.strip()
    if arc:
        d["arc"] = arc.strip().strip("\\/")
        d.pop("undeclared_from_arc", None)                   # declaring onto an arc reverses an earlier undeclare
        d.pop("undeclared_utc", None)
        d.pop("undeclared_by", None)
    if seat:
        d["seat"] = seat.strip().upper()
    if instance:
        d["instance"] = instance.strip().lower()
    if harness_id:
        d["harness_id"] = harness_id.strip()
    if what_for and what_for.strip() != d.get("what_for"):
        d["what_for"] = " ".join(what_for.split())
        d["what_for_utc"] = now
    d["declared_utc"] = now
    rec["decl"] = d
    return d


def relay_root():
    root = (_group("mailbox") or {}).get("root")
    return Path(root) if root else None


def decl_lines(rec):
    """The declaration block of a declare payload. Never refuses and never truncates what_for. The newest-handoff session check
    the legacy librarian ran is not ported (named omission, S5 follow-up)."""
    d = rec.get("decl") or {}
    if not (d.get("session") or d.get("arc") or d.get("what_for") or d.get("seat") or d.get("instance")):
        return ["⚠ UNDECLARED — declare(sid, session=, arc=, what_for=, seat=, instance=) before your first turn ends."]
    who = f"{d.get('seat') or '(no seat)'}/{d.get('instance') or '(no token)'}"
    out = [f"DECLARED {d.get('session') or '(no session)'} · arc {d.get('arc') or '(no arc)'} · "
           f"seat {who} · \"{d.get('what_for') or '(no what_for)'}\" · "
           f"desktop {rec.get('instance') or 'unknown'}"]
    if d.get("harness_id"):
        out.append(f"harness {d['harness_id']}")
    if arc := d.get("arc"):
        root = relay_root()
        if root is None:
            out.append("⚠ ARC NOT CHECKED — canon_sources.json has no 'mailbox' group, so the relay root cannot be derived (stored anyway)")
        elif not (root / arc).is_dir():
            out.append(f"⚠ ARC NOT ON DISK — {root / arc} (stored anyway; the arc may be created next)")
    n_words = len((d.get("what_for") or "").split())
    if n_words > 20:
        out.append(f"⚠ what_for is {n_words} words; the spec asks for twenty or fewer. Not cut.")
    return out


def seed_broadcast_markers(arc, instance):
    """Mark every EXISTING broadcast in `arc`'s inbox as already read by a BRAND-NEW `instance` -> (seeded, note), note "" on success.
    A new seat token otherwise inherits the arc's whole broadcast history as unread, and the doorbell's latch then never wakes it for
    ordinary mail. Broadcasts only, never directed mail, never the seat's own outbound; it writes markers and moves nothing."""
    root = relay_root()
    if root is None:
        return 0, "relay root unresolved ('mailbox' group absent) — no markers seeded"
    inbox = root / arc / "inbox"
    if not inbox.is_dir():
        return 0, f"no inbox on disk for arc '{arc}' — no markers seeded"
    want = instance.casefold()
    try:
        names = {p.name.casefold() for p in inbox.iterdir()}
    except OSError as exc:
        return 0, f"inbox unreadable ({type(exc).__name__}) — no markers seeded"
    seeded = failed = 0
    for name in sorted(names):
        m = RELAY_NAME.match(name)
        if not m or m.group(2) != "all" or m.group(1) == want or f"{name}.{want}.read" in names:
            continue
        try:
            (inbox / f"{name}.{want}.read").touch()
            seeded += 1
        except OSError:
            failed += 1
    return seeded, (f"{failed} marker(s) could not be written" if failed else "")


def boot_declaration(sid, session, arc, what_for):
    """The declaration block of a boot payload for the attached session `sid`, as the legacy librarian's boot prints it. With session, arc or
    what_for it records them (no seat, instance or harness_id, no broadcast seeding: as the legacy librarian's boot) through the same gated write
    as declare; with none it shows the sid's existing declaration, else the UNDECLARED line. Boot never refuses, so a refused or
    failed read or write is a ⚠ line under the block naming why (declare itself stays loud)."""
    decls, warning = STORE[0], ""
    try:
        if session or arc or what_for:
            session_rec = SESSIONS[0].get(sid) or {}

            def change(data):
                rec = data.get(sid)
                if not isinstance(rec, dict):
                    rec = data[sid] = {"last_call_utc": now_utc(), "last_tool": "boot", "heartbeat": False}
                rec["instance"] = session_rec.get("instance") or "unknown"
                decl_apply(rec, session, arc, what_for)
                return rec, True
            rec = decls.mutate(change)
        else:
            rec = decls.read().get(sid)
    except (DeclError, StoreError, OSError) as exc:
        warning = f"⚠ DECLARATION NOT RECORDED — {exc}" if session or arc or what_for else f"⚠ DECLARATIONS UNREADABLE — {exc}"
        rec = None
    return decl_lines(rec if isinstance(rec, dict) else {}) + ([warning] if warning else [])


def _own(tool):
    """-> (decls, verified sid, "") or (None, None, the ERROR text)."""
    verified = canon_sessions.CURRENT.get()
    if verified is None:
        return None, None, f"ERROR: {tool} needs a verified session: initialize, then send Mcp-Session-Id with its credential."
    return STORE[0], verified, ""


def declare(sid: str = "", session: str = "", arc: str = "", what_for: str = "",
            seat: str = "", instance: str = "", harness_id: str = "") -> str:
    """DECLARE or amend this session's identity for the pairs() board: session= the track session as the ignition names it ·
    arc= the relay folder name (<PROJECT>_<arc>) · what_for= the intent in twenty words or fewer · seat= your ROLE (OC, CC, CX) ·
    instance= your RELAY TOKEN, unique on the arc (cw, cc, cx, c2) · harness_id= your Claude Code session id, the stem of your
    transcript filename. Only the fields you pass change. `sid` is your own session id (empty means it); a declaration is written
    only to the session that holds the credential. Never refuses to store: an arc not on disk is stored WITH a warning line.

    DECLARE AT THE THREE MOMENTS IDENTITY IS ESTABLISHED OR LOST: ignition, handoff, and POST-COMPACTION re-entry.

    `seat` IS A ROLE MANY AGENTS MAY HOLD; `instance` IS THE ONE THAT IDENTIFIES YOU. `harness_id` IS WHAT JOINS THIS RECORD TO THE
    HOOKS, and is stored only when you pass it."""
    _stamp("declare")
    decls, verified, error = _own("declare")
    if error:
        return error
    if sid not in ("", verified):
        return "ERROR: declare writes only the calling session's own record; sid names another session."
    if not (session or arc or what_for or seat or instance or harness_id):
        return "ERROR: declare() needs at least one of session=, arc=, what_for=, seat=, instance=, harness_id=."
    session_rec = SESSIONS[0].get(verified) or {}

    def change(data):
        rec = data.get(verified)
        if not isinstance(rec, dict):
            rec = data[verified] = {}
        prior = rec.get("decl") or {}
        was = (str(prior.get("arc") or "").casefold(), str(prior.get("instance") or "").casefold())
        rec["instance"] = session_rec.get("instance") or "unknown"
        d = decl_apply(rec, session, arc, what_for, seat, instance, harness_id)
        now = (str(d.get("arc") or "").casefold(), str(d.get("instance") or "").casefold())
        rec.update(last_call_utc=now_utc(), last_tool="declare", heartbeat=False)
        return (rec, now if all(now) and now != was else None), True

    rec, new_seat = decls.mutate(change)
    lines = [f"===== DECLARED · {verified} ====="] + decl_lines(rec)
    if new_seat:                                             # after the save: a failed write seeds nothing
        seeded, note = seed_broadcast_markers(rec["decl"]["arc"], rec["decl"]["instance"])
        if note:
            lines.append(f"⚠ backlog seeding: {note}")
        elif seeded:
            lines.append(f"seeded {seeded} existing broadcast(s) as already-read for '{rec['decl']['instance']}' — a new token does not "
                         f"inherit the arc's broadcast history, which would disarm its ordinary-mail doorbell")
    return "\n".join(lines)


def undeclare(sid: str = "") -> str:
    """UNDECLARE a session: take it OFF its relay arc so nothing routes to it — no mail notices, no dashboard row, no doorbell wake.
    Use it at HANDOFF for the outgoing seat, and to retire a seat whose window is gone. `sid` may be ANY declared session's id, not
    only your own; the caller must hold a verified session, and its sid is recorded as `undeclared_by`.

    The record is KEPT. `arc` is removed, and `undeclared_from_arc`, `undeclared_utc` and `undeclared_by` record where it was, when
    and who. `seat`, `instance` and `harness_id` stay for history. The owning session reverses it with declare(arc=...); a retired
    sid imported from the legacy librarian has no owner here, so its seat comes back by a new session declaring the same harness_id and instance.
    It does not touch `last_call_utc`. A static pin in the Codex bridge's relay_mail.json bypasses this."""
    _stamp("undeclare")
    decls, verified, error = _own("undeclare")
    if error:
        return error
    if not sid:
        return "ERROR: undeclare() requires sid= - the session id of the seat to take off its arc."

    def change(data):
        rec = data.get(sid)
        if not isinstance(rec, dict):
            return f"ERROR: no session record for sid '{sid}' on disk. Nothing to undeclare.", False
        d = rec.get("decl")
        if not isinstance(d, dict) or not d.get("arc"):
            was = d.get("undeclared_from_arc") if isinstance(d, dict) else None
            note = f" It was taken off {was} at {d.get('undeclared_utc')}." if was else ""
            return f"===== NOT ON AN ARC · {sid} =====\nNothing changed.{note}", False
        prior = d.pop("arc")
        d.update(undeclared_from_arc=prior, undeclared_utc=now_utc(), undeclared_by=verified)
        who = f"{d.get('seat') or '(no seat)'}/{d.get('instance') or '(no token)'}"
        return (f"===== UNDECLARED · {sid} =====\n"
                f"Removed from arc {prior} (was seat {who}, harness_id {d.get('harness_id') or '(none)'}). Record kept."), True

    return decls.mutate(change)
