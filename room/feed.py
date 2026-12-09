"""A chair's live screen, read from the files its shim writes (room/shim.py `Feed`): a headless chair's only surface, and
a WT chair's too since its shim tees into one (oc#16 b1).

    chunk = feed.read(gen_dir, cursor=None)
    -> {"cursor": "<segment>:<offset>", "data": <base64 of raw VT bytes>, "reset": bool, "cols": int, "rows": int}
    for chunk in feed.follow(gen_dir, cursor, stop): ...      the SSE route's loop
    feed.pane_of(occupancy, chair) / feed.keys(occupancy, chair, generation, raw)   the chair -> its pane, for the routes
    feed.pane_at(occupancy, chair, generation) / feed.tail_text(gen_dir)            ONE generation's pane, read-only (oc#97)

The cursor is opaque to the page: it sends back the last one it got. `reset` means start a fresh terminal before writing
`data`: the first read, a cursor from an older segment (the feed rolled; the new segment starts from a whole screen), or a
cursor the feed cannot honour. Nothing here writes; a missing feed is FeedError naming the path, never an empty success.
"""
import base64
import json
import os
import pathlib
import re
import sys
import time

from . import shim
from .shim import ShimError           # the routes catch it from here (occ _105 J4)

CHUNK_MAX = 256 * 1024
POLL_S = 0.02                     # an idle poll is one stat and one seek (Reader); the echo of a key waits at most this (oc#78)
ROLES = ("current", "candidate", "prev")      # occupancy.ROLES: every occupant a chair can hold at once
TEXT_TAIL = 4096                  # what OC reads of a pane (tail_text): the last screenful or so of bytes
# VT sequences that draw nothing readable: CSI (cursor, colour, mode), OSC (a window title, ended by BEL or ST), and the
# two-byte escapes. Cutting them leaves a TUI's words in order, not its layout: enough to tell a dialog from an error.
VT = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class FeedError(Exception):
    pass


def pane_of(occupancy, chair):
    """The runtime handle of the chair's current occupant when it has a pane (a lane-T dict with its dir), else
    FeedError naming why: no room, no occupant, or an app-server chair (Codex) with no screen to show."""
    ref = occupancy.ref(chair) if occupancy is not None else None
    handle = _pane(ref)
    if handle is None:
        raise FeedError(f"{chair!r} has no occupant with a pane")
    return handle


def _pane(ref):
    """The pane dict of an occupant, or None. A Codex app-server has no pane, only a read-only Screen (`screen`, a
    stream_view.View): it answers as a dict here, and stays a non-dict everywhere else that reads `handle["dir"]`."""
    handle = getattr(ref, "handle", None)
    if isinstance(handle, dict) and handle.get("dir"):
        return handle
    view = getattr(handle, "screen", None)
    if view is not None:
        return {"dir": str(view.dir), "generation": ref.generation, "readonly_screen": True}
    return None


def readonly(handle):
    """True when no terminal sits behind this handle's Screen: a stream chair carries it as a class attribute, a Codex view's
    pane dict as a key. The one answer for keys() to refuse on and for the feed event to tell the page."""
    return bool(getattr(handle, "readonly_screen", False) or (isinstance(handle, dict) and handle.get("readonly_screen")))


def pane_at(occupancy, chair, generation, roles=ROLES):
    """The pane of the chair's occupant in exactly `generation`, whichever role it holds: current, a candidate that has
    not booted, or a predecessor (oc#97: oc g60 hung unbooted and no seat could see it, room:42340). Read under the chair
    lock, at read time. FeedError names the generation asked for and the ones the chair holds, and never falls back to
    the current occupant: a screen shown as the wrong generation's is worse than none. `roles` narrows what may be read:
    OC's tool passes candidate and prev only, never a working chair's current pane (occ room:43866, oc g61 43873)."""
    if type(generation) is not int:
        raise FeedError(f"generation must be an integer, got {generation!r}")
    if occupancy is None:
        raise FeedError(f"{chair!r} has no room")
    held = []
    with occupancy.chair_lock(chair):
        for role in ROLES:
            ref = occupancy.ref(chair, role)
            if ref is None:
                continue
            held.append(f"{role} {ref.generation}")
            handle = _pane(ref)
            if ref.generation == generation and handle is not None:
                if role not in roles:
                    raise FeedError(f"{chair!r} generation {generation} is its {role} occupant; only a "
                                    f"{' or '.join(roles)} generation may be read here")
                return handle
    raise FeedError(f"{chair!r} generation {generation} has no pane here; the chair holds "
                    f"{', '.join(held) or 'no occupant'}")


def tail_text(here, max_bytes=TEXT_TAIL):
    """The last `max_bytes` of the pane's current segment as plain text: VT sequences and control characters cut, line
    breaks kept. For OC's `screen` tool, which reads words, not a layout. FeedError when there is no feed."""
    r = Reader(here)
    try:
        segment, _, _ = r.index()
        fh = r._segment(segment)
        try:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - max_bytes))
            raw = fh.read(max_bytes)
        except OSError as e:
            raise FeedError(f"feed segment {segment} unreadable at {here}: {e}") from e
    finally:
        r.close()
    text = VT.sub(b"", raw).decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    return CONTROL.sub("", text)[-max_bytes:]


def keys(occupancy, chair, generation, raw):
    """Raw keys into the chair's pane (shim `keys`), no Enter, and only into `generation`: the one whose feed the owner was
    looking at. The generation is checked and the keys are sent under the chair lock (occupancy.current_ref, occ W1),
    so a respawn or handoff in between is Stale and an Enter meant for one occupant's dialog never lands on the next
    one's (cxw F1). -> the shim's echo. FeedError (no pane) / occupancy's Stale, Refused, BadGeneration / ShimError."""
    pane_of(occupancy, chair)                            # a chair with no pane at all is FeedError (404), as before
    with occupancy.current_ref(chair, generation, "keys") as cur:
        handle = _pane(cur)
        if handle is None:
            raise FeedError(f"{chair!r} has no occupant with a pane")
        if readonly(cur.handle) or readonly(handle):
            raise FeedError(f"{chair!r} is a stream or Codex chair: its Screen is read-only (there is no terminal behind it); "
                            "say or wake it instead")
        return shim.keys(cur.handle, raw)


def _open_shared(path):
    """A segment opened for reading WITH delete sharing: a reader that keeps a segment open (J2) never stops the shim from
    pruning it, which a plain open() does on Windows (cxw's unlink race). POSIX has no share modes to ask for: unlink
    drops the name and a reader holding the file keeps reading it, so a plain open is already the contract."""
    if sys.platform != "win32":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    GENERIC_READ, SHARE_ALL, OPEN_EXISTING, INVALID = 0x80000000, 0x1 | 0x2 | 0x4, 3, wintypes.HANDLE(-1).value
    h = k32.CreateFileW(str(path), GENERIC_READ, SHARE_ALL, None, OPEN_EXISTING, 0, None)
    if h == INVALID or h is None:
        raise OSError(ctypes.get_last_error(), f"cannot open {path}")
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        k32.CloseHandle(wintypes.HANDLE(h))         # not yet the CRT's: close the raw handle (cxc2 H1)
        raise
    try:
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)                                # the fd owns the handle now: closing it closes both
        raise


def _parse(cursor):
    try:
        seg, off = str(cursor).split(":")
        seg, off = int(seg), int(off)
        return (seg, off) if seg >= 0 and off >= 0 else None
    except ValueError:
        return None


class Reader:
    """One viewer's reader of one feed. It re-reads the index only when the index file changes, and keeps the current
    segment open until the segment number moves (occ _105 J2): a 100 ms poll of an idle pane then costs one stat and
    one seek, not a JSON parse and a reopen. The layout's names are the shim's own (J1)."""

    def __init__(self, here):
        self.here = pathlib.Path(here)
        self._ix_stamp, self._ix = None, None
        self._seg, self._fh = None, None

    def index(self):
        """(segment, cols, rows), parsed again only when the index file's size or mtime moves."""
        path = self.here / shim.FEED_INDEX
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
            if stamp != self._ix_stamp:
                ix = json.loads(path.read_text(encoding="utf-8"))
                self._ix = int(ix["segment"]), int(ix.get("cols") or 0), int(ix.get("rows") or 0)
                self._ix_stamp = stamp
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise FeedError(f"no feed at {self.here}: {type(e).__name__}: {e}") from e
        return self._ix

    def _segment(self, n):
        if self._seg != n:
            self.close()
            try:
                self._fh = _open_shared(shim.feed_path(self.here, n))
            except OSError as e:
                raise FeedError(f"feed segment {n} unreadable at {self.here}: {e}") from e
            self._seg = n
        return self._fh

    def read(self, cursor=None, max_bytes=CHUNK_MAX):
        """The bytes after `cursor` in the current segment, up to `max_bytes`."""
        segment, cols, rows = self.index()
        at = _parse(cursor) if cursor is not None else None
        reset = at is None or at[0] != segment
        offset = 0 if reset else at[1]
        fh = self._segment(segment)
        try:
            size = fh.seek(0, 2)
            if offset > size:                     # a cursor past the end is not this feed's: start over
                offset, reset = 0, True
            fh.seek(offset)
            data = fh.read(max_bytes)
        except OSError as e:
            self.close()
            raise FeedError(f"feed segment {segment} unreadable at {self.here}: {e}") from e
        return {"cursor": f"{segment}:{offset + len(data)}", "data": base64.b64encode(data).decode("ascii"),
                "reset": reset, "cols": cols, "rows": rows}

    def close(self):
        if self._fh:
            self._fh.close()
        self._seg, self._fh = None, None


def read(here, cursor=None, max_bytes=CHUNK_MAX):
    """One read with a reader of its own, closed after: the route's check that a feed exists."""
    r = Reader(here)
    try:
        return r.read(cursor, max_bytes)
    finally:
        r.close()


def follow(here, cursor=None, stop=None, poll=POLL_S, clock=time.monotonic, idle_s=None):
    """Chunks as they arrive: the first read always, then only reads that carry bytes or a reset. Ends when `stop` is
    set, or after `idle_s` with nothing new (None: never). FeedError ends it too, raised to the caller. One Reader for
    its whole life, closed when it ends, so the shim can prune a segment this viewer has moved past."""
    r = Reader(here)
    try:
        first, quiet_since = True, clock()
        while not (stop and stop.is_set()):
            chunk = r.read(cursor)
            if first or chunk["data"] or chunk["reset"]:
                first, quiet_since = False, clock()      # stamped before the yield: the consumer's time is not news
                yield chunk
            elif idle_s is not None and clock() - quiet_since >= idle_s:
                return
            cursor = chunk["cursor"]
            if not chunk["data"]:
                (stop.wait(poll) if stop else time.sleep(poll))
    finally:
        r.close()
