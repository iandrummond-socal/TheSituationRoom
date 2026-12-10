"""Lists (oc#177): titled, numbered results a chair hands the owner, each item markable complete, deferred or dismissed from the cockpit.

The log is the store. A publish or close is a `system` line with meta.event "list", a mark is one with meta.event
"list_mark"; both are records, not mail, so they wake nobody, and boot replay refiles them like any event. A mark may
carry the owner's comment on the item in its meta; it wakes nobody either. The one delivery is `list_done`: when a mark leaves
every item complete, deferred or dismissed, the room says the whole snapshot, once, to the publisher and the arc's OC.

    lists.check_publish(args, previous)   the `list` tool's publish arguments -> (title, items with keys), ListError by name
    lists.fold(events)                    {(arc, id): list} from the list and list_mark events IN LOG ORDER
    lists.rows(events, arc=None)          the open lists, newest publish first, each item carrying its state and comment
    lists.mark(body, store, log)          the cockpit's POST body -> the recorded mark (RoomError, by name)

An item's identity is its key: the publisher's, else a minted one. A mark and a comment belong to (arc, list id, key),
never to a position. A republish carries them only for a key present in it; a key it drops loses both for good, so a key
added back later starts open and uncommented.
"""
import os
import re
import uuid
from urllib.parse import unquote, urlsplit

from . import db, files, roomconfig
from .writes import RoomError

EVENT, MARK_EVENT, DONE_EVENT = "list", "list_mark", "list_done"
STATES = ("complete", "defer", "dismiss", "open")
DISPOSITIONS = STATES[:-1]                                  # every state but open: the owner has ruled on the item
KEY_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")
BAD_LINK_CHARS = re.compile(r"[\s\x00-\x1f\x7f]")
MAX_ITEMS, MAX_BYTES, COMMENT_MAX, DONE_BODY_MAX, MAX_LINKS = 50, 30_000, 2000, 6000, 6
LIMITS = {"title": 120, "lede": 200, "description": 1000, "link_label": 30, "link": 2000, "label": 30, "url": 2000}
ITEM_KEYS = ("key", "lede", "description", "links", "link", "link_label")     # link + link_label = the one-link shorthand


class ListError(ValueError):
    """A list call the room refuses. The message names what is wrong."""


def _text(value, name, required=False):
    if value is None or value == "":
        if required:
            raise ListError(f"{name} is required")
        return ""
    if not isinstance(value, str):
        raise ListError(f"{name} must be a string")
    value = value.strip()
    if required and not value:
        raise ListError(f"{name} is required")
    if len(value) > LIMITS[name]:
        raise ListError(f"{name} is over {LIMITS[name]} characters")
    return value


def _link(value, name="link"):
    """One target: an http(s) address, or a local file or folder as a drive path or file:///C:/... (kept as the drive
    path). A local one goes through files.check_path, so a share, a stream, a room secret or a credential is refused here,
    by name, not when the owner clicks. Whether it exists is not asked: it may be written after the list."""
    link = _text(value, name)
    if not link:
        return link
    parts = urlsplit(link)
    if parts.scheme in ("http", "https"):
        if not parts.netloc or BAD_LINK_CHARS.search(link):
            raise ListError(f"{name} must be one http or https address with a host and no spaces, got {link[:60]!r}")
        return link
    if parts.scheme == "file":
        if parts.netloc or parts.query or parts.fragment:
            raise ListError(f"{name}: a file: address names a local drive path (file:///C:/...), got {link[:60]!r}")
        link = unquote(parts.path)
        if os.name == "nt":
            link = link.lstrip("/")          # file:///C:/x -> C:/x; on POSIX the path stays absolute
    elif not files.DRIVE_PATH.match(link):
        raise ListError(f"{name} must be an http or https address or a local drive path (C:\\...), got {link[:60]!r}")
    try:
        files.check_path(link)
    except RoomError as e:
        raise ListError(f"{name}: {e.detail}") from e
    return link


def _links(raw, n):
    """An item's links -> [{label, url}], in the publisher's order. `links` or the one-link shorthand (link, link_label), not both."""
    shorthand = raw.get("link") not in (None, "") or raw.get("link_label") not in (None, "")
    given = raw.get("links")
    if shorthand and given is not None:
        raise ListError(f"item {n}: give links or the link/link_label shorthand, not both")
    if given is None:
        given = [{"label": raw.get("link_label"), "url": raw.get("link")}] if shorthand else []
    if not isinstance(given, list) or len(given) > MAX_LINKS:
        raise ListError(f"item {n}: links must be a list of at most {MAX_LINKS}")
    out = []
    for m, link in enumerate(given, 1):
        if not isinstance(link, dict) or set(link) - {"label", "url"}:
            raise ListError(f"item {n} link {m} must be an object with label and url")
        url = _link(link.get("url"), "url")
        if not url:
            raise ListError(f"item {n} link {m}: url is required")
        out.append({"label": _text(link.get("label"), "label"), "url": url})
    return out


def check_publish(args):
    """The publish arguments -> (title, items); every item leaves with a key, the publisher's or a minted one."""
    title = _text(args.get("title"), "title", required=True)
    items = args.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ListError(f"items must be a list of 1 to {MAX_ITEMS} items")
    out, seen = [], set()
    for n, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise ListError(f"item {n} must be an object")
        unknown = sorted(set(raw) - set(ITEM_KEYS))
        if unknown:
            raise ListError(f"item {n} does not take {unknown}; it takes {list(ITEM_KEYS)}")
        key = raw.get("key")
        if key is not None:
            if not isinstance(key, str) or not KEY_RE.fullmatch(key):
                raise ListError(f"item {n}: key must be 1 to 40 letters, digits, . _ or -")
            if key in seen:
                raise ListError(f"duplicate item key {key!r}")
            seen.add(key)
        out.append({"key": key, "lede": _text(raw.get("lede"), "lede", required=True),
                    "description": _text(raw.get("description"), "description"), "links": _links(raw, n)})
    for item in out:
        while item["key"] is None:                       # a minted key never collides with one the publisher chose
            minted = "i" + uuid.uuid4().hex[:8]
            if minted not in seen:
                item["key"] = minted
                seen.add(minted)
    if len(repr(out).encode("utf-8")) > MAX_BYTES:
        raise ListError(f"a list is capped at {MAX_BYTES} bytes")
    return title, out


def fold(events):
    """{(arc, id): {"id", "arc", "title", "owner", "event", "seq", "items", "marks", "notes", "times"}} for the open lists.
    `events` are the list and list_mark events in log order: a mark or a comment counts only for a key the list holds now,
    and a mark whose meta names a comment sets it ("" clears it; no `comment` key leaves the old one). `times` holds the
    mark event's own ts for each key whose latest mark is a disposition; a mark to open clears it."""
    lists = {}
    for ev in events:
        meta = ev.get("meta") or {}
        kind, ident = meta.get("event"), (ev.get("arc"), meta.get("id"))
        if kind == EVENT and meta.get("op") == "close":
            lists.pop(ident, None)
        elif kind == EVENT and meta.get("op") == "publish":
            before = lists.get(ident)
            keys = {i["key"] for i in meta["items"]}
            keep = lambda held: {k: v for k, v in (held or {}).items() if k in keys}
            lists[ident] = {"id": ident[1], "arc": ident[0], "title": meta["title"], "items": meta["items"],
                            "owner": before["owner"] if before else meta["chair"], "event": ev["id"],
                            "seq": ev.get("seq") or 0,
                            "marks": keep(before and before["marks"]), "notes": keep(before and before["notes"]),
                            "times": keep(before and before["times"])}
        elif kind == MARK_EVENT and ident in lists and meta.get("item_key") in {i["key"] for i in lists[ident]["items"]}:
            lst, key = lists[ident], meta["item_key"]
            lst["marks"][key] = meta["state"]
            if meta["state"] in DISPOSITIONS and ev.get("ts"):
                lst["times"][key] = ev["ts"]
            else:
                lst["times"].pop(key, None)
            if meta.get("comment"):
                lst["notes"][key] = meta["comment"]
            elif "comment" in meta:
                lst["notes"].pop(key, None)
    return lists


def _with_links(item):
    """An item as stored -> an item with `links`: a list published before oc#277 holds one link and link_label."""
    if "links" in item:
        return item
    old = {k: v for k, v in item.items() if k not in ("link", "link_label")}
    return dict(old, links=[{"label": item.get("link_label") or "", "url": item["link"]}] if item.get("link") else [])


def rows(events, arc=None):
    """The open lists as the cockpit and a chair read them: newest publish first, each item with its state."""
    out = []
    for lst in sorted(fold(events).values(), key=lambda x: -x["seq"]):
        if arc and lst["arc"] != arc:
            continue
        items = [dict(_with_links(i), state=lst["marks"].get(i["key"], "open"), comment=lst["notes"].get(i["key"], ""),
                      **({"marked_at": lst["times"][i["key"]]} if i["key"] in lst["times"] else {}))
                 for i in lst["items"]]
        out.append({"id": lst["id"], "arc": lst["arc"], "title": lst["title"], "by": lst["owner"], "event": lst["event"],
                    "items": items, "counts": {s: sum(i["state"] == s for i in items) for s in STATES}})
    return out


def events_of(store):
    return store.bucket(("event", EVENT), ("event", MARK_EVENT))


MARK_KEYS = ("arc", "id", "item_key", "state")


def _finished(lst):
    return all(lst["marks"].get(i["key"], "open") in DISPOSITIONS for i in lst["items"])


def _done_body(lst):
    """The completion the publisher reads: a header and one line per item (lede 120, comment 240), cut at DONE_BODY_MAX;
    the whole snapshot is in the event's meta."""
    def clip(text, n):
        return text if len(text) <= n else text[:n - 1] + "…"
    counts = {s: sum(lst["marks"].get(i["key"], "open") == s for i in lst["items"]) for s in DISPOSITIONS}
    out = [f"List done: {lst['title']} · {counts['complete']} complete, {counts['defer']} deferred, {counts['dismiss']} dismissed"]
    for i in lst["items"]:
        note = lst["notes"].get(i["key"])
        out.append(f"· {lst['marks'][i['key']]} · {clip(i['lede'], 120)}" + (f" — {clip(note, 240)}" if note else ""))
    text = "\n".join(out)
    return text if len(text) <= DONE_BODY_MAX else text[:DONE_BODY_MAX - 1] + "…"


def _announce_done(lst, log, store):
    """The one delivery: a room say to the publisher and the arc's OC (deduped), carrying the whole snapshot."""
    items = [{"key": i["key"], "lede": i["lede"], "state": lst["marks"][i["key"]], "comment": lst["notes"].get(i["key"], "")}
             for i in lst["items"]]
    to = list(dict.fromkeys([lst["owner"], *roomconfig.current().oc_of(lst["arc"])]))
    return db.record(log, store, frm="room", to=to, kind="say", arc=lst["arc"], body=_done_body(lst),
                     meta={"event": DONE_EVENT, "id": lst["id"], "title": lst["title"], "publisher": lst["owner"], "items": items})


def mark(body, store, log):
    """POST /api/lists/mark {arc, id, item_key, state, comment?} -> {event, id, item_key, state, comment, marked_at}: the owner's
    mark on one item, recorded as a system line. `comment` (<= COMMENT_MAX) sets his comment on the item, "" clears it, and
    leaving it out keeps the old one; the echo names the comment and the mark's recorded time ("" for open) as they now
    stand. A mark that leaves every item complete, deferred or dismissed also delivers list_done once (`done`: its event).
    It refuses, by name, a key it does not handle, a list that is not open in that arc, an item the list does not hold, a
    state outside complete|defer|dismiss|open, and a comment that is not a string or is too long."""
    if not isinstance(body, dict):
        raise RoomError(400, "a list mark must be a JSON object")
    known = MARK_KEYS + ("comment",)
    unknown = sorted(set(body) - set(known))
    if unknown:
        raise RoomError(400, f"/api/lists/mark does not handle {unknown}; it accepts {list(known)}")
    arc, ident, key, state = (body.get(k) for k in MARK_KEYS)
    for name, value in zip(MARK_KEYS, (arc, ident, key, state)):
        if not isinstance(value, str) or not value:
            raise RoomError(400, f"{name} must be a non-empty string")
    if state not in STATES:
        raise RoomError(400, f"state must be one of {list(STATES)}, got {state!r}")
    comment = body.get("comment")
    if "comment" in body:
        if not isinstance(comment, str):
            raise RoomError(400, "comment must be a string")
        comment = comment.strip()
        if len(comment) > COMMENT_MAX:
            raise RoomError(400, f"comment is over {COMMENT_MAX} characters")
    lst = fold(events_of(store)).get((arc, ident))
    if lst is None:
        raise RoomError(404, f"{ident!r} is not an open list in {arc}")
    if key not in {i["key"] for i in lst["items"]}:
        raise RoomError(404, f"list {ident!r} has no item {key!r}")
    meta = {"event": MARK_EVENT, "id": ident, "item_key": key, "state": state, "by": "jake"}
    if "comment" in body:
        meta["comment"] = comment
    ev = db.record(log, store, frm="room", to=["room"], kind="system", arc=arc,      # from the room: no Conversation files it
                   body=f"list mark: {state} · {lst['title']}", meta=meta)
    now = fold(events_of(store))[(arc, ident)]
    out = {"event": ev["id"], "id": ident, "item_key": key, "state": state, "comment": now["notes"].get(key, ""),
           "marked_at": now["times"].get(key, "")}
    if _finished(now) and not _finished(lst):
        out["done"] = _announce_done(now, log, store)["id"]
    return out
