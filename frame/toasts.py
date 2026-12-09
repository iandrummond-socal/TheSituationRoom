"""Toasts (p7 §14.2, slice 2): the frame tells the owner when the room is waiting on THEM, and nothing else.

Two events toast (oc _490): a new ask on the Desk, and a phase passing. Messages, reports, tests and approvals never
do; the stream is for watching. Both come from a read-only poll of what the daemon already serves (GET /api/state's
`desk`, GET /api/phases' `passed`; GETs carry no token), so a toast and the Desk read the same rows and cannot disagree.
A third source is an OC's `say to=desktop`: GET /api/notices (room/desktop.py), whose poll is also the heartbeat that lets the room accept one.

Every room the switchboard lists as up is polled, and every key, tag and click carries its room id ("<room>/desk:room:5").
What has been toasted is kept in toasted.json. A first-ever run seeds the rooms up at the frame's first room list silently (the
page shows what is open); a later launch folds whatever arrived while the frame was closed into ONE summary toast. A room first
seen after that baseline is never seeded silently: its open asks toast (a summary past LATE_CAP). A click raises the frame through its
one raise path, then opens the toast's subject in the page (`subject`, `Opens`). The AUMID is registered per user under HKCU\\Software\\Classes\\AppUserModelId\\tsar.frame so the toast
says "The Room"; README.md names the key and how to remove it."""
import collections
import json
import logging
import os
import pathlib
import queue
import threading
import urllib.request
import winreg
from xml.sax.saxutils import escape

AUMID, DISPLAY_NAME = "tsar.frame", "The Rust Room"
AUMID_KEY = r"Software\Classes\AppUserModelId\tsar.frame"
POLL_S = 5
LATE_CAP = 3          # a room first seen after the baseline toasts up to this many open asks one each, more as one summary
NOTE_MAX = 200        # a desktop notice's preview length
SEEDED = "seeded"    # a room's marker key: its first poll has been taken
log = logging.getLogger("frame.toasts")


# ---- pure: what to toast ----------------------------------------------------------------------------------------------
def desk_key(row):
    return f"desk:{row['id']}"


def phase_key(entry):
    return f"phase:{entry['phase']}"


def subject(tag):
    """What a toast's tag is about, for its click to open: ("phase", n), ("desk", <ask id>) or ("desk", None) for the
    summary, which stands for a set of asks. None for any other tag. An ask id holds a colon (room:N): only the leading
    `desk:` is stripped."""
    kind, _, rest = tag.partition(":")
    if kind == "phase":
        return ("phase", int(rest)) if rest.isascii() and rest.isdigit() else None
    if kind == "desk" and rest:
        return ("desk", None) if rest == "summary" else ("desk", rest)
    return None


def split_tag(tag):
    """-> (room_id, rest): a room-keyed tag or key is "<room>/<rest>"; a bare one has no room (None). Registry ids hold no "/"."""
    room_id, sep, rest = tag.partition("/")
    return (room_id, rest) if sep else (None, tag)


def route(tag):
    """What a toast's click opens, as (room_id, kind, ident), or None for a tag that is about nothing (see subject)."""
    room_id, rest = split_tag(tag)
    target = subject(rest)
    return None if target is None else (room_id, *target)


def plan_late(room_id, seen, desk, passed):
    """-> (toasts, silent) for a room first seen AFTER the baseline: its open asks are waiting on the owner and are never seeded
    silently (up to LATE_CAP toast one each, more are one summary); its passed phases are history, recorded without a toast."""
    fresh_desk = [r for r in desk if desk_key(r) not in seen]
    silent = {phase_key(p) for p in passed if phase_key(p) not in seen}
    if len(fresh_desk) > LATE_CAP:
        return [{"tag": "desk:summary", "group": "desk", "title": f"{room_id}: {len(fresh_desk)} waiting",
                 "body": "Open Desk asks.", "covers": {desk_key(r) for r in fresh_desk}}], silent
    return [_desk_toast(r) for r in fresh_desk], silent


def plan(seen, desk, passed, first_poll, seeded):
    """-> (toasts, seed). A toast is {tag, group, title, body, covers}: `covers` are the keys it stands for, and they
    count as seen only once the notifier has taken it (cxv _014 F1), so a toast that fails to deliver is retried, not lost.
    seed: keys recorded WITHOUT a toast, which happens only on a first-ever run (no toasted.json): what is already open is
    on the page. first_poll with a seeded file: what arrived while the frame was closed is one summary, never one each."""
    fresh_desk = [r for r in desk if desk_key(r) not in seen]
    fresh_phases = [p for p in passed if phase_key(p) not in seen]
    if first_poll and not seeded:
        return [], {desk_key(r) for r in fresh_desk} | {phase_key(p) for p in fresh_phases}
    toasts = [{"tag": phase_key(p), "group": "phase", "title": f"Phase {p['phase']} passed",
               "body": f"Recorded by {p.get('by', '?')} at {p.get('at_et', p.get('at', ''))}",
               "covers": {phase_key(p)}} for p in fresh_phases]
    if first_poll and len(fresh_desk) > 1:
        who = ", ".join(sorted({r.get("from") or "?" for r in fresh_desk}))
        toasts.append({"tag": "desk:summary", "group": "desk", "title": f"{len(fresh_desk)} new Desk asks",
                       "body": f"While the frame was closed. From {who}.", "covers": {desk_key(r) for r in fresh_desk}})
    else:
        toasts += [_desk_toast(r) for r in fresh_desk]
    return toasts, set()


def note_key(n):
    return f"note:{n['id']}"


def plan_notes(seen, notices):
    """-> toasts for the room's desktop notices (`say to=desktop`) not yet seen. The preview is capped here; the log keeps the body.
    Nothing is seeded silently: the room refuses a send while this frame is not polling, so a notice is always fresh."""
    return [{"tag": note_key(n), "group": "note", "title": f"{n.get('from') or '?'} says", "body": (n.get("body") or "")[:NOTE_MAX],
             "covers": {note_key(n)}} for n in notices if note_key(n) not in seen]


def _desk_toast(r):
    """One Desk ask: who asks, how many open items, and the first open item's text."""
    first = next((i for i in r.get("items", []) if i.get("state") == "open"), {})
    n = r.get("open", 1)
    return {"tag": desk_key(r), "group": "desk", "title": f"{r.get('from') or '?'} asks · {n} item{'s' if n != 1 else ''}",
            "body": (first.get("text") or r.get("file") or "")[:200], "covers": {desk_key(r)}}


# ---- Windows ------------------------------------------------------------------------------------------------------
def register_aumid(icon_png):
    """Per user, no admin, no installer: without it the toast says 'tsar.frame'. Rewritten at every start."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUMID_KEY) as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, DISPLAY_NAME)
        winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, str(icon_png))


def toast_xml(title, body):
    return ('<toast><visual><binding template="ToastGeneric">'
            f"<text>{escape(title)}</text><text>{escape(body)}</text>"
            "</binding></visual></toast>")


def activation(tag, on_click):
    """The click handler for the toast tagged `tag`: it hands its own tag to on_click. It runs on WinRT's thread."""
    return lambda _sender, _args: on_click(tag)


class Opens:
    """A toast click's road to the page (P14). `click` is the WinRT thread's only act: it queues the subject. `flush`
    (the tray's raise handler) and `ready` (the page's loaded event) move the queue to `send`, which returns True once the
    page took it. Until the page is up, or when send raises or returns False, the subjects wait, in order, for the next
    flush. Nothing here touches the window off the thread that calls flush. A subject is (room_id, kind, ident). `hold` (send
    is about to navigate the window to the subject's room) stops delivery until `ready`, the target page's loaded event, so
    no flush in between reaches the OLD page's roomOpen; `release` undoes a hold whose navigation did not start."""

    def __init__(self, send):
        self._send, self._queue, self._pending = send, queue.SimpleQueue(), []
        self._ready, self._lock = False, threading.Lock()

    def click(self, tag):
        target = route(tag)
        if target is not None:
            self._queue.put(target)
        return target

    def hold(self):
        self._ready = False       # no lock: send calls this from inside flush, which holds it

    def release(self):
        self._ready = True

    def ready(self):
        self._ready = True
        self.flush()

    def flush(self):
        with self._lock:
            while not self._queue.empty():
                self._pending.append(self._queue.get_nowait())
            while self._ready and self._pending:
                try:
                    taken = self._send(self._pending[0])
                except Exception:     # noqa: BLE001 - mid-navigation: kept, and the next flush tries again
                    log.warning("toast click not delivered to the page, will retry", exc_info=True)
                    return
                if not taken:
                    return
                self._pending.pop(0)


class Toaster:
    """Shows toasts under the AUMID and calls on_click when one is clicked while the frame runs. Recent notifications
    are HELD: the Activated handler lives on the WinRT object, and one Python lets go of can be collected before the owner
    clicks it (why this calls winrt directly and not windows-toasts, which drops it)."""

    def __init__(self, on_click):
        from winrt.windows.ui.notifications import ToastNotificationManager
        self._manager = ToastNotificationManager
        self._notifier = ToastNotificationManager.create_toast_notifier_with_id(AUMID)
        self._on_click = on_click
        self._held = collections.deque(maxlen=50)

    def show(self, t):
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import ToastNotification
        doc = XmlDocument()
        doc.load_xml(toast_xml(t["title"], t["body"]))
        n = ToastNotification(doc)
        n.tag, n.group = t["tag"][-64:], t["group"]           # the shell caps a tag at 64 chars
        n.add_activated(activation(t["tag"], self._on_click))
        self._held.append(n)
        self._notifier.show(n)

    def history_tags(self):
        return [n.tag for n in self._manager.history.get_history_with_id(AUMID)]


# ---- the poller ---------------------------------------------------------------------------------------------------
def fetch(url):
    with urllib.request.urlopen(url, timeout=3) as r:
        return json.loads(r.read().decode("utf-8"))


class Poller(threading.Thread):
    """Every POLL_S: for each room `rooms_fn` says is up, GET its Desk and phase ledger, toast what is new, record it. A room
    that does not answer a tick is skipped silently (the page already shows it is gone) and its keys are untouched. Keys are
    "<room>/<key>"; a room's "<room>/seeded" marker says its first poll was taken. The BASELINE is the first tick on which
    `rooms_fn` answered (None = it did not): on a first-ever run the rooms up then are seeded silently, and it is never
    re-established for a room that was late or whose fetch failed then. Such a room, and any room first seen after, toasts
    its open asks (plan_late) and gets its marker only once every toast was taken."""

    def __init__(self, rooms_fn, state, on_click, stop, named="tsar"):
        super().__init__(daemon=True, name="frame-toasts")
        self.rooms_fn, self.path, self.stop = rooms_fn, pathlib.Path(state) / "toasted.json", stop
        self.fresh = not self.path.exists()
        try:
            loaded = set(json.loads(self.path.read_text(encoding="utf-8"))) if not self.fresh else set()
        except ValueError:
            loaded = set()
        self.seen = {k if "/" in k else f"{named}/{k}" for k in loaded}      # a bare key is the named room's, from before rooms
        if any("/" not in k for k in loaded):
            self.seen.add(f"{named}/{SEEDED}")
        self.baseline = None
        self.toaster = Toaster(on_click)
        self.shown, self.failed = 0, set()

    def tick(self):
        """One poll. Returns False when the room list did not answer (nothing changes). A toast's keys become seen only after
        the notifier takes it; one that fails stays unseen, so the next tick tries again. Its error is logged once."""
        rooms = self.rooms_fn()
        if rooms is None:
            return False
        first = self.baseline is None
        if first:
            self.baseline = frozenset(rooms)
        delivered = set()
        for room_id, origin in rooms.items():
            try:
                desk = fetch(origin.rstrip("/") + "/api/state").get("desk") or []
                passed = fetch(origin.rstrip("/") + "/api/phases").get("passed") or []
            except (OSError, ValueError):
                continue
            delivered |= self._room(room_id, desk, passed, first and room_id in self.baseline, len(rooms) > 1)
            delivered |= self._notes(room_id, origin, len(rooms) > 1)
        if delivered or first:
            self.seen |= delivered
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(self.seen)), encoding="utf-8")
            os.replace(tmp, self.path)
        return True

    def _room(self, room_id, desk, passed, baseline, multi):
        """One answered room's poll -> the keys (prefixed) to record: what its toasts covered and what is recorded silently."""
        prefix = f"{room_id}/"
        mine = {k[len(prefix):] for k in self.seen if k.startswith(prefix)}
        late = False
        if SEEDED in mine:
            toasts, silent = plan(mine, desk, passed, baseline, True)
        elif baseline and self.fresh:
            toasts, silent = plan(mine, desk, passed, True, False)
            silent = silent | {SEEDED}
        else:
            toasts, silent = plan_late(room_id, mine, desk, passed)
            late = True
        delivered, all_taken = self._show(room_id, toasts, multi)
        delivered |= {prefix + k for k in silent}
        if late and all_taken:
            delivered.add(prefix + SEEDED)
        return delivered

    def _notes(self, room_id, origin, multi):
        """One room's desktop notices. This GET is also the heartbeat the room checks before it accepts `say to=desktop`, so it
        is asked every tick; a room whose daemon predates the route answers an error and is skipped, like any room that fails."""
        try:
            notices = fetch(origin.rstrip("/") + "/api/notices").get("notices") or []
        except (OSError, ValueError):
            return set()
        prefix = f"{room_id}/"
        mine = {k[len(prefix):] for k in self.seen if k.startswith(prefix)}
        return self._show(room_id, plan_notes(mine, notices), multi)[0]

    def _show(self, room_id, toasts, multi):
        """Show a room's toasts under room-keyed tags -> (the keys the taken ones cover, whether every toast was taken)."""
        delivered, all_taken = set(), True
        for t in toasts:
            t = dict(t, tag=f"{room_id}/{t['tag']}", covers={f"{room_id}/{k}" for k in t["covers"]})
            if multi and not t["title"].startswith(f"{room_id}: "):
                t["title"] = f"{room_id}: {t['title']}"
            try:
                self.toaster.show(t)
            except OSError as e:
                if t["tag"] not in self.failed:
                    log.error("toast %s not delivered, will retry: %s", t["tag"], e)
                self.failed.add(t["tag"])
                all_taken = False
                continue
            self.failed.discard(t["tag"])
            delivered |= t["covers"]
            self.shown += 1
            log.info("toast %s: %s", t["tag"], t["title"])
        return delivered, all_taken

    def run(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(POLL_S)
