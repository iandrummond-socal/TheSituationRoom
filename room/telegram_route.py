"""oc#274 S2: the Telegram bridge's shared spool, so one poller serves every room (the owner's phone is one chat).

    root()                       the machine spool, <machine folder>\\telegram by default (see root()): no token ever lives here, only the owner's words and counters
    PollLock(root, botid)        one poller per BOT: a non-blocking OS lock held for the daemon's life, freed at its death
    offset / seed_offset         the bot's getUpdates offset, shared, seeded once from the old per-room file
    account(botid, uid)          "<botid>_<uid>": routes, inbox and watermarks are per bot AND paired user, so ids of
                                 independent bots (or two pairings of one bot) never collide
    route(text, reply_mid, ...)  which room the owner's text is for: reply-to > leading @room > newest running sender (a live Steward
                                 counts) > the one running room > rejected; a leading @name that is no registered room is
                                 REJECTED, never delivered to a fallback
    put / pending / done         the inbox: <account>/inbox/<room>/<update_id>.json, drained by that room's own daemon

The daemon owns every write here; rules.py denies a chair's mutation. A file is written whole (jsonstore.write_atomic).
"""
import contextlib
import json
from . import filelock
import os
import re
import stat
import time

import pathlib

from . import jsonstore, registry

ROUTES_MAX = 200
_AT = re.compile(r"@([A-Za-z0-9_]+)[:,]?(?:\s+(.*))?\Z", re.S)
_SAFE = re.compile(r"[A-Za-z0-9_]+\Z")


def root():
    """The spool's own location, independent of where the registry lives: TELEGRAM_ROOT, else beside a synthetic registry
    (ROOM_REGISTRY, test rooms keep their own spool), else the machine folder's own telegram spool."""
    if os.environ.get("TELEGRAM_ROOT"):
        return pathlib.Path(os.environ["TELEGRAM_ROOT"])
    if os.environ.get("ROOM_REGISTRY"):
        return pathlib.Path(os.environ["ROOM_REGISTRY"]).parent / "telegram"
    return registry.machine_path().parent / "telegram"          # P49-13: no fixed machine spool; beside the machine registry


def account(botid, uid):
    return f"{botid}_{uid}"


def read_int(path, default=0):
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return default


class PollLock:
    """The right to long-poll one bot. try_acquire() never blocks; the lock is kept until release() or the process dies, so a
    dead poller is replaced by the next room's pass. Scoped to the bot id: a room on its own bot polls that bot."""
    def __init__(self, shared, botid):
        self.path, self.botid, self.fd = shared / botid / "poll.lock", botid, None

    @property
    def held(self):
        return self.fd is not None

    def try_acquire(self):
        if self.fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            filelock.lock(fd, blocking=False)
        except OSError:
            os.close(fd)
            return False
        self.fd = fd
        return True

    def release(self):
        if self.fd is not None:
            with contextlib.suppress(OSError):
                filelock.unlock(self.fd)
            os.close(self.fd)
            self.fd = None


def offset(shared, botid):
    return read_int(shared / botid / "offset")


def save_offset(shared, botid, value):
    jsonstore.write_atomic(shared / botid / "offset", int(value))


def seed_offset(shared, botid, old):
    """Under the poll lock, before the first poll: this bot's old per-room offset file `old` becomes the shared offset, once."""
    if (shared / botid / "offset").exists() or old is None:
        return
    value = read_int(old, None)
    if value is not None:
        save_offset(shared, botid, value)


@contextlib.contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        filelock.lock(fd)            # retries for ~10 s, then raises OSError
        try:
            yield
        finally:
            filelock.unlock(fd)
    finally:
        os.close(fd)


def _sent(shared, acct):
    try:
        data = json.loads((shared / acct / "routes.json").read_text(encoding="utf-8"))
        return [(int(m), r) for m, r in data["sent"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def record_sent(shared, acct, message_id, room_id):
    """A message a room sent to the phone: replies to it, and 'the room that last sent', route by this ledger (newest 200)."""
    with locked(shared / acct / "routes.lock"):
        sent = [*_sent(shared, acct), (int(message_id), room_id)][-ROUTES_MAX:]
        jsonstore.write_atomic(shared / acct / "routes.json", {"sent": sent})


def route(shared, acct, text, reply_mid, rooms, live, builtin=()):
    """-> (room, text for the room, how) or (None, reason, "rejected"). `rooms` are the registered ids, `live` the ones whose
    daemon is running now (oc#289 12b). `builtin` are reserved ids that are no registry row (the Steward): addressed explicitly
    (checked before `rooms`), or, while live, the newest sender of unaddressed text; never the "only room" fallback, which counts
    registered rooms only. An explicit address (reply-to, leading @name) always goes to that room or builtin, running or not.
    Unaddressed text goes to the newest room or live builtin that sent to the phone, else the one running room, else is rejected
    naming the running rooms: there is no default room, and nobody's poll lock decides. An explicit @name that is no registered
    room is a typo, not text."""
    sent = _sent(shared, acct)
    if reply_mid is not None:
        for mid, room in reversed(sent):
            if mid == reply_mid and (room in builtin or room in rooms):
                return room, text, "reply"
    text = text.strip()
    m = _AT.match(text)
    if m:
        by_name = {r.lower(): r for r in (*rooms, *builtin)}     # the typed case is forgiven; the registry's spelling is delivered
        by_name.update({r.lower(): r for r in builtin})          # a builtin id wins over a same-named row
        if m.group(1).lower() in by_name:
            return by_name[m.group(1).lower()], (m.group(2) or "").strip() or text, "prefix"
        return None, f"@{m.group(1)} is not a registered room (rooms: {', '.join(sorted((*rooms, *builtin)))})", "rejected"
    if text.startswith("@"):
        return None, f"{text.split()[0]} is not a room address (write @room, then a space, then the text)", "rejected"
    running = sorted(r for r in rooms if r in live)
    senders = {*running, *(r for r in builtin if r in live)}        # a live builtin (the Steward) can be the last sender too
    for _, room in reversed(sent):
        if room in senders:
            return room, text, "last sender"
    if len(running) == 1:
        return running[0], text, "only room"
    if not running:
        return None, "no registered room is running", "rejected"
    return None, f"no default room ({', '.join(running)} are running); write @room, then the text", "rejected"


def _check(room):
    if not _SAFE.match(room or ""):
        raise ValueError(f"room id {room!r} is not a plain name")
    return room


def put(shared, acct, room, update_id, envelope):
    """One inbound for `room`, written whole. The same update_id is the same file, so a replay rewrites it. OSError propagates:
    the caller leaves the offset where it was."""
    jsonstore.write_atomic(shared / acct / "inbox" / _check(room) / f"{int(update_id):020d}.json", envelope)


def _mark(shared, acct, room):
    return read_int(shared / acct / f"mark_{room}")


def pending(shared, room):
    """-> [(acct, update_id, path, envelope or None)] for `room`, every account, oldest first per account. A file at or
    below the room's watermark was delivered before: it comes back with envelope None, to be deleted unread."""
    out = []
    for acct_dir in sorted(p for p in shared.glob("*_*") if (p / "inbox" / _check(room)).is_dir()):
        mark = _mark(shared, acct_dir.name, room)
        for path in sorted((acct_dir / "inbox" / room).glob("*.json")):
            try:
                uid = int(path.stem)
                env = None if uid <= mark else json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue                                        # half-seen or unreadable: the next pass reads it again
            out.append((acct_dir.name, uid, path, env))
    return out


def done(shared, acct, room, update_id, path):
    """After the room recorded it: the watermark first, then the file goes."""
    if update_id > _mark(shared, acct, room):
        jsonstore.write_atomic(shared / acct / f"mark_{room}", int(update_id))
    with contextlib.suppress(OSError):
        path.unlink()


def _queue_children(path):
    try:
        return sorted(path.iterdir())
    except FileNotFoundError:
        return []


def _queue_counter(path, what):
    """Unlike the poller's forgiving read_int, observation must distinguish missing from broken."""
    try:
        with path.open(encoding="utf-8") as stream:
            text = stream.read().strip()
            modified = os.fstat(stream.fileno()).st_mtime
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeError):
        raise ValueError(f"Telegram {what} is unreadable") from None
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"Telegram {what} is malformed")
    return int(text), _queue_time(modified)


def _queue_time(stamp):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def queue_snapshot(shared=None):
    """Metadata only: never open an envelope. Times are file mtimes, not message/delivery times.

    Each account/room watermark applies only to its own files; identical ids in other accounts stay
    separate rows. Delivered means a retained file is covered by its watermark, awaiting cleanup.
    This is a moving snapshot, not a delivery history, and takes no poll or routing lock.
    """
    shared = root() if shared is None else shared
    try:
        folders = [p for p in _queue_children(shared) if p.is_dir()]
        bot_ids = {p.name for p in folders if re.fullmatch(r"[0-9]+", p.name)}
        accounts = [p for p in folders if re.fullmatch(r"[0-9]+_[0-9]+", p.name)]
        bot_ids.update(p.name.split("_")[0] for p in accounts)
        bots = {}
        for bot_id in sorted(bot_ids):
            value, modified = _queue_counter(shared / bot_id / "offset", "offset")
            bots[bot_id] = {"bot_id": bot_id, "saved_offset": value, "offset_updated_at": modified, "updates": []}
        for account_dir in accounts:
            updates = bots[account_dir.name.split("_")[0]]["updates"]
            for room_dir in _queue_children(account_dir / "inbox"):
                if not room_dir.is_dir() or not _SAFE.fullmatch(room_dir.name):
                    continue
                mark, _ = _queue_counter(account_dir / f"mark_{room_dir.name}", "room watermark")
                for path in _queue_children(room_dir):
                    if path.suffix != ".json" or not re.fullmatch(r"[0-9]+", path.stem):
                        continue
                    try:
                        info = path.stat()
                    except FileNotFoundError:                 # a room drained this file during observation
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    uid = int(path.stem)
                    updates.append({"update_id": uid, "dest_room": room_dir.name,
                                    "state": "delivered" if uid <= (mark if mark is not None else 0) else "queued",
                                    "spool_updated_at": _queue_time(info.st_mtime)})
        return {"bots": list(bots.values())}
    except OSError:
        raise ValueError("Telegram queue metadata is unreadable") from None
