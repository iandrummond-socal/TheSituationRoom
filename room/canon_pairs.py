"""The product canon server's `pairs` board (orch#53, P21-35 S5): one line per relay arc, read-only.

The target is the legacy librarian's OUTPUT on the same inputs. What differs, by design: the legacy librarian's process census (a count of librarian processes)
and its "librarian processes" line are gone, because they count the thing this server replaces; `fmt='json'` has no `processes` key.
Everything else, the rows, the seat projection, the text, is the same; the read sources (declarations, relay root, the Claude and Codex
registries, the doorbell heartbeat) are module values so a test pins them. Nothing here writes.
"""
import ctypes
import json
import re
import sys
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

from . import canon_decls
from .canon_decls import RELAY_NAME
from .canon_serve import _deliver, _max_part_chars, _stamp

CC_PROJECTS_ROOT = Path.home() / ".claude" / "projects"
CLAUDE_REGISTRY_ROOT = Path.home() / ".claude" / "sessions"
CODEX_SESSIONS_ROOT = Path.home() / ".codex" / "sessions"
DOORBELL_HEARTBEAT = None       # P49-13: the old relay doorbell's liveness file. No default: unset, _doorbell_heartbeat() answers {}
_RELAY_UUID_RE = re.compile(r"^relay-session:.*\[([0-9a-f]{6,})\]", re.I | re.M)
_ROLLOUT_UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", re.I)
STAMP_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _now():
    return datetime.now(timezone.utc)


def _front_when(s):
    """An ISO-8601 instant as an aware UTC datetime, or None."""
    if not s or not isinstance(s, str):
        return None
    try:
        t = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _age(utc_str, now=None):
    t = _front_when(utc_str)
    if t is None:
        return "—"
    s = max(0, int(((now or _now()) - t).total_seconds()))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def _mtime_utc(p):
    try:
        return datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).strftime(STAMP_FMT)
    except OSError:
        return None


def _utc_from_epoch(seconds):
    try:
        return datetime.fromtimestamp(float(seconds), timezone.utc).strftime(STAMP_FMT)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _md_title(p):
    """The first `# ` line of a message: the present-tense 'what just happened'."""
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for i, ln in enumerate(fh):
                if ln.startswith("# "):
                    return ln[2:].strip()
                if i > 40:
                    break
    except OSError:
        pass
    return ""


def _relay_header_uuid(p):
    try:
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            head = "".join(fh.readline() for _ in range(10))
    except OSError:
        return None
    m = _RELAY_UUID_RE.search(head)
    return m.group(1).lower() if m else None


def _transcript_for(uuid8):
    """{path, mtime_utc, last_line_type, title} for the newest Claude Code transcript whose filename starts with the uuid prefix,
    across every cwd slug. Title: a `summary` record in the first lines, else blank: read, never composed."""
    try:
        cands = [p for p in CC_PROJECTS_ROOT.glob(f"*/{uuid8}*.jsonl") if p.is_file()]
    except OSError:
        cands = []
    if not cands:
        return None
    p = max(cands, key=lambda q: q.stat().st_mtime)
    out = {"path": str(p), "mtime_utc": _mtime_utc(p), "last_line_type": None, "title": ""}
    try:
        with p.open("rb") as fh:
            head = fh.read(65536).decode("utf-8", "replace")
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            tail = fh.read().decode("utf-8", "replace")
        for ln in head.splitlines()[:30]:
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("type") == "summary" and d.get("summary"):
                out["title"] = str(d["summary"]).strip()[:80]
                break
        for ln in reversed(tail.splitlines()):
            if ln.strip():
                try:
                    d = json.loads(ln)
                    out["last_line_type"] = d.get("type") if isinstance(d, dict) else "(unparsed)"
                except ValueError:
                    out["last_line_type"] = "(unparsed)"
                break
    except OSError:
        pass
    return out


def _process_started(pid):
    """Creation time of a RUNNING process as an integer (a Windows FILETIME there; epoch seconds on POSIX), or None. Never
    os.kill(pid, 0): on Windows that terminates. Equal to the registry's `procStart` proves it is the same process and not a
    reused pid."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform != "win32":
        from . import shim
        got = shim.created_at(pid)
        return None if got is None else int(got)

    class FileTime(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return None
        created, exited, kernel, user = FileTime(), FileTime(), FileTime(), FileTime()
        if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return (created.hi << 32) | created.lo
    finally:
        k32.CloseHandle(handle)


def _claude_registry_live():
    """harness_id -> the newest ~/.claude/sessions record whose pid is running AND started at the record's procStart."""
    live = {}
    try:
        files = list(CLAUDE_REGISTRY_ROOT.glob("*.json"))
    except OSError:
        return live
    for p in files:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not rec.get("sessionId"):
            continue
        started = _process_started(rec.get("pid"))
        try:
            if started is None or started != int(rec.get("procStart")):
                continue
        except (TypeError, ValueError):
            continue
        prior = live.get(rec["sessionId"])
        if prior is None or (rec.get("updatedAt") or 0) > (prior.get("updatedAt") or 0):
            live[rec["sessionId"]] = rec
    return live


def _codex_rollouts():
    """thread uuid -> newest rollout mtime (epoch seconds). One walk of ~/.codex/sessions per board."""
    out = {}
    try:
        for p in CODEX_SESSIONS_ROOT.rglob("*.jsonl"):
            m = _ROLLOUT_UUID_RE.search(p.name)
            if not m:
                continue
            try:
                t = p.stat().st_mtime
            except OSError:
                continue
            k = m.group(1).lower()
            if t > out.get(k, 0):
                out[k] = t
    except OSError:
        pass
    return out


def _doorbell_heartbeat():
    if DOORBELL_HEARTBEAT is None:
        return {}
    try:
        d = json.loads(DOORBELL_HEARTBEAT.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _inbox_unread(names, instance):
    """Unread for one instance, from a CASEFOLDED listing of its arc's inbox: `_to_<instance>_` or `_to_all_`, not its own outbound,
    with no `.<instance>.read` marker (and, for directed mail, no legacy `.read`)."""
    want, n = instance.casefold(), 0
    for name in names:
        m = RELAY_NAME.match(name)
        if not m:
            continue
        sender, recipient = m.group(1), m.group(2)
        if sender == want or recipient not in (want, "all") or f"{name}.{want}.read" in names:
            continue
        if recipient != "all" and f"{name}.read" in names:
            continue
        n += 1
    return n


def _seat_projection(sid, rec, registry, rollouts):
    """One declaration: what it STORED, plus where it can be woken as observed right now (observed, never verified)."""
    dec = rec.get("decl") or {}
    seat, hid = str(dec.get("seat") or ""), str(dec.get("harness_id") or "")
    harness = "codex" if seat.upper().startswith("CX") else "claude"
    out = {"sid": sid, "arc": dec.get("arc"), "instance": dec.get("instance") or "", "seat": seat,
           "harness_id": hid, "session": dec.get("session") or "", "harness": harness,
           "what_for": dec.get("what_for") or "", "declared_utc": dec.get("declared_utc"),
           "last_call_utc": rec.get("last_call_utc"),
           "wake_address": None, "address_observed_at": None, "name": None, "address_note": ""}
    if not hid:
        out["address_note"] = "no harness_id declared"
    elif harness == "claude":
        r = registry.get(hid)
        if r is None:
            out["address_note"] = "no running Claude Code process"
        else:
            out["name"] = r.get("name")
            upd = r.get("updatedAt")
            out["address_observed_at"] = _utc_from_epoch(upd / 1000) if isinstance(upd, (int, float)) else None
            bridge = r.get("bridgeSessionId")
            if isinstance(bridge, str) and bridge.startswith("session_"):
                out["wake_address"] = bridge
            else:
                out["address_note"] = "process running, Remote Control not connected"
    else:
        t = rollouts().get(hid.lower())
        if t is None:
            out["address_note"] = "no Codex rollout for this thread"
        else:
            out["wake_address"], out["address_observed_at"] = hid, _utc_from_epoch(t)
    return out


def _arc_seats(arc, store, registry, rollouts, inbox_names):
    """One entry per declared instance on the arc. Several declarations for one instance collapse to the one with a wake address
    (newest otherwise); two with DIFFERENT addresses is shown as ambiguous, because the doorbell refuses to guess between them."""
    groups = {}
    for sid, rec in store.items():
        dec = rec.get("decl") if isinstance(rec, dict) else None
        if not dec or dec.get("arc") != arc or not dec.get("instance"):       # no instance means no relay address, so not a seat
            continue
        p = _seat_projection(sid, rec, registry, rollouts)
        groups.setdefault(p["instance"].casefold(), []).append(p)
    seats = []
    for members in groups.values():
        members.sort(key=lambda e: e.get("declared_utc") or "", reverse=True)
        addressed = [m for m in members if m["wake_address"]]
        distinct = sorted({m["wake_address"] for m in addressed})
        pick = dict(addressed[0] if addressed else members[0])
        pick["declarations"] = len(members)
        pick["ambiguous"] = distinct if len(distinct) > 1 else []
        pick["unread"] = _inbox_unread(inbox_names, pick["instance"])
        seats.append(pick)
    seats.sort(key=lambda e: (e["seat"].upper(), e["instance"].casefold()))
    return seats


def _side(live, token, unread_fn, readd):
    mds = [q for q in live.glob("*.md") if q.is_file()] if live.is_dir() else []
    pool = mds + ([q for q in readd.glob(f"*{token}*.md") if q.is_file()] if readd.is_dir() else [])
    newest = max(pool, key=lambda q: q.stat().st_mtime) if pool else None
    return {"unread": sum(1 for q in mds if unread_fn(q)),
            "newest_utc": _mtime_utc(newest) if newest else None,
            "newest_title": _md_title(newest) if newest else "",
            "newest_file": newest.name if newest else ""}


def _arc_row(d, store, registry, rollouts, now):
    to_cc, to_cw, readd = d / "to-cc", d / "to-cw", d / "read"
    arc, cw = d.name, []
    for sid, rec in store.items():
        if not isinstance(rec, dict):
            continue
        dec = rec.get("decl") or {}
        if dec.get("arc") != arc:
            continue
        cw.append({"sid": sid, "session": dec.get("session") or "", "instance": rec.get("instance") or "unknown",
                   "what_for": dec.get("what_for") or "", "what_for_utc": dec.get("what_for_utc"),
                   "declared_utc": dec.get("declared_utc"), "last_call_utc": rec.get("last_call_utc"),
                   "last_tool": rec.get("last_tool"), "heartbeat": bool(rec.get("heartbeat"))})
    cw.sort(key=lambda e: e.get("declared_utc") or "", reverse=True)
    cc_files = []
    for folder in (to_cw, readd):
        if folder.is_dir():
            cc_files += [p for p in folder.glob("*_cc_*.md") if p.is_file()]
    cc_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    seen_u, cc = set(), []
    for p in cc_files:
        u = _relay_header_uuid(p) or "unknown"
        if u in seen_u:
            continue
        seen_u.add(u)
        tr = _transcript_for(u[:8]) if u != "unknown" else None
        cc.append({"uuid": u, "title": (tr or {}).get("title", ""), "transcript_mtime_utc": (tr or {}).get("mtime_utc"),
                   "last_line_type": (tr or {}).get("last_line_type"), "newest_file": p.name, "newest_file_utc": _mtime_utc(p)})
    mail = {"to_cc": _side(to_cc, "_cw_", lambda q: True, readd),
            "to_cw": _side(to_cw, "_cc_", lambda q: not (q.parent / (q.name + ".read")).exists(), readd)}
    stamps = [e.get("last_call_utc") for e in cw] + [e.get("transcript_mtime_utc") for e in cc] \
        + [mail["to_cc"]["newest_utc"], mail["to_cw"]["newest_utc"]]
    stamps = [s for s in stamps if s]
    flags = [f for f, bad in (("NO-CW", not cw), ("NO-CC", not cc)) if bad]
    for flag, entries, key in (("STALE-CW>2h", cw, "last_call_utc"), ("STALE-CC>2h", cc, "transcript_mtime_utc")):
        if any((lambda t: t is not None and (now - t).total_seconds() > 7200)(_front_when(e.get(key))) for e in entries):
            flags.append(flag)
    try:
        inbox_names = {q.name.casefold() for q in (d / "inbox").iterdir()} if (d / "inbox").is_dir() else set()
    except OSError:
        inbox_names = set()
    return {"arc": arc, "project": arc.split("_", 1)[0], "cw": cw, "cc": cc, "mail": mail,
            "seats": _arc_seats(arc, store, registry, rollouts, inbox_names), "flags": flags,
            "newest_utc": max(stamps) if stamps else ""}


def _pairs_rows(store):
    """One row per relay arc FOLDER (a directory under the relay root holding inbox/, to-cc/ or to-cw/; dot-dirs and _expired
    excluded). There is no other way onto a row."""
    now, registry, cache = _now(), _claude_registry_live(), {}

    def rollouts():
        if "v" not in cache:
            cache["v"] = _codex_rollouts()
        return cache["v"]
    root = canon_decls.relay_root()
    try:
        dirs = sorted(d for d in root.iterdir() if d.is_dir()) if root else []
    except OSError:
        dirs = []
    rows = [_arc_row(d, store, registry, rollouts, now) for d in dirs
            if not d.name.startswith(".") and d.name != "_expired"
            and ((d / "to-cc").is_dir() or (d / "to-cw").is_dir() or (d / "inbox").is_dir())]
    rows.sort(key=lambda r: r["arc"])
    rows.sort(key=lambda r: r["newest_utc"], reverse=True)       # stable: newest first, ties by arc
    return rows


def _pairs_text(doc):
    """One block per arc with a live declaration, one line per declared instance, sorted by recency, what_for never truncated."""
    now, lines, shown = _now(), [], 0
    for r in doc["rows"]:
        seats = r.get("seats") or []
        if not seats:
            continue
        shown += 1
        m = r["mail"]
        legacy = m["to_cc"]["unread"] + m["to_cw"]["unread"]
        lines.append(f"{r['arc']}  · newest {_age(r['newest_utc'], now)}"
                     + (f"  · legacy to-cc {m['to_cc']['unread']} / to-cw {m['to_cw']['unread']}" if legacy else ""))
        for s in seats:
            label = f"{s['seat'] or '?'}/{s['instance'] or '—'}"
            if s["wake_address"]:
                obs = s["address_observed_at"]
                where = f"wake {s['wake_address']} · observed at {obs or '?'}, age {_age(obs, now)}"
            else:
                where = f"NOT WAKEABLE: {s['address_note']}"
            if s["ambiguous"]:
                where = f"AMBIGUOUS, {len(s['ambiguous'])} live addresses: " + ", ".join(s["ambiguous"])
            line = (f"  {label:<10} {s['harness']:<6} {s['name'] or '—':<16} unread {s['unread']:<4} "
                    f"{s['session'] or '?'}  {where}")
            if s["declarations"] > 1:
                line += f"  (+{s['declarations'] - 1} older decl)"
            if s["what_for"]:
                line += f"  · \"{s['what_for']}\""
            lines.append(line)
    if not shown:
        lines.append("(no arc has a live declaration)")
    lines.append("")
    hb = doc.get("doorbell") or {}
    if hb.get("utc"):
        t = _front_when(hb["utc"])
        stale = t is None or (now - t).total_seconds() > 180        # the doorbell rewrites this every 60 s
        lines.append(f"doorbell heartbeat: {'STALE - ' if stale else ''}observed at {hb['utc']}, "
                     f"age {_age(hb['utc'], now)}, pid {hb.get('pid', '?')}")
    else:
        lines.append(f"doorbell heartbeat: none at {DOORBELL_HEARTBEAT}" if DOORBELL_HEARTBEAT else "doorbell heartbeat: none (no heartbeat file is set)")
    lines.append("wake = the address a knock would use, as observed at that time; age is how old that observation "
                 "is. Nothing here is verified by delivery.")
    lines.append(f"generated {doc['generated_utc']} · {doc['ceiling_note']}")
    return "\n".join(lines)


def pairs(fmt: str = "text", part: int = 1) -> str:
    """THE BOARD: one line per relay arc — who is on it (sessions that declared it, CC sessions that wrote in it), how alive each
    is (PASSIVE: call stamps, transcript mtimes, folder mtimes — nothing self-reported), unread mail each way, and the newest
    message title. fmt='json' returns the document the text is rendered from. Rows sorted by newest activity."""
    _stamp("pairs")
    doc = {"generated_utc": _now().strftime(STAMP_FMT), "ceiling_note": f"delivery ceiling {_max_part_chars():,} chars",
           "rows": _pairs_rows(canon_decls.STORE[0].overlay(canon_decls.STORE[0].read())), "doorbell": _doorbell_heartbeat()}
    if str(fmt).strip().lower() == "json":
        return _deliver(json.dumps(doc, indent=1, ensure_ascii=False), "pairs", "fmt='json'", part)
    return _deliver(_pairs_text(doc), "pairs", "", part)
