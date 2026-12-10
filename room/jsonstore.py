"""The room's small JSON stores (occ _128 N1/N2): one loader with an mtime cache and one atomic writer, for seat names,
arc identity and the lifecycle watch's record of what it has already said.

    data = jsonstore.load(path)             {} when missing or unreadable; a detached deep copy, so nothing the caller
                                            changes, nested or not, reaches the cache
    jsonstore.update(path, fn)              a read-modify-write under one per-path lock: fn(detached copy) edits it in
                                            place or returns a replacement, and the cache and the file move only if the
                                            write succeeded
    data = jsonstore.load(path, strict=True)  the same cache, but a missing, unreadable, unparseable or non-dict file
                                            RAISES (OSError / ValueError) instead of reading as {}: for a caller that
                                            must fail closed, the relay declarations (oc room:18804, cxc2 room:18806)
    jsonstore.write_atomic(path, data)
    jsonstore.peek(path, strict=False)      load() without the copy: the cached object, READ ONLY, for a hot reader of a big file
The cache is keyed by (mtime_ns, size), so an atomic replace is always a miss; a failed read is never cached.
"""
import copy
import hashlib
import json
import os
import threading

_cache = {}
_lock = threading.Lock()
_update_locks = {}


def seen(path):
    """Whether this store was read successfully in this process: after that, a missing file is a deletion, not a
    machine that never had one. The relay declarations use it to tell those apart."""
    with _lock:
        return str(path) in _cache


def load(path, strict=False):
    return copy.deepcopy(peek(path, strict))


def peek(path, strict=False):
    """load() without the copy: the CACHED object itself. READ ONLY, never mutate it or hand it out. For a hot reader
    of a big file that builds its own result (roster.load_declarations, 4.3 MB, every bridge pass)."""
    path = str(path)
    try:
        st = os.stat(path)
    except OSError:
        if strict:
            raise
        return {}
    key = (st.st_mtime_ns, st.st_size)
    with _lock:
        hit = _cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        if strict:
            raise
        return {}
    if not isinstance(data, dict):
        if strict:
            raise ValueError(f"{path} is not a dict")
        data = {}
    with _lock:
        _cache[path] = (key, data)
    return data


def file_sha256(path):
    """The sha256 hex of a file's bytes, or None when it cannot be read. The one owner (occ room:9498, oc room:9540):
    the config grant (rules, approve) and the review ledger (reviews) all hash with it."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def write_atomic(path, data):
    path = str(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)
    with _lock:
        _cache.pop(path, None)


def update(path, fn):
    """Read-modify-write one store, serialized per path. `fn` gets a detached copy (load's, so {} when missing) and edits
    it in place or returns a replacement dict; that is written atomically and returned. `fn` returning False means
    nothing changed: no write. A raise from `fn` or from the write leaves the file and the cache as they were (A2,
    outside review 10-2)."""
    path = str(path)
    with _lock:
        guard = _update_locks.setdefault(path, threading.Lock())
    with guard:
        data = load(path)
        out = fn(data)
        if out is False:
            return data
        data = data if out is None else out
        write_atomic(path, data)
        return data
