"""Each seat's context in use and its headroom, from the vendor's own numbers (oc `_666`, the owner: "no visuals on ...
context/headroom per window").

    rows = context.annotate(rows, store, handles)      handles: chair -> its occupant's runtime handle, or None
    row["context"] = {"used", "window", "pct", "read_at", "source"} (+ "why" when the window is unknown)
                   | {"error": "<why there is no number>"}
    Both shapes also carry "seam" and "limit" (its handoff point) from the chair's live limits (oc#182) for a seat with
    a role.

WHERE EACH NUMBER COMES FROM, best first, and nothing is guessed:
    a room Claude chair   its statusline payload (status.json in its generation dir): Claude Code's own context_window,
                          size included; dropped when its session_id names another session than the row's
    a room Codex chair    the newest `token_count` in its rollout (last_token_usage, model_context_window); else the
                          app-server's live `thread/tokenUsage/updated` (codex.CodexChair.usage)
    any other Claude row  the newest assistant line of its transcript: message.usage, input + cache creation + cache
                          read. The window comes from the model id (`window_of`); when the id does not settle it (a model
                          that runs at 200k or 1M), window and pct are None and `why` says so
    anything else         {"error": ...} naming what was missing
A row the tiles do not draw (hidden) is not read. Files are tail-read and cached on (size, mtime), so a pass that finds
nothing new reads nothing.
"""
import json
import os
from datetime import datetime, timezone

from . import models, roomconfig
from .transcript import transcript_path

TAIL_BYTES = 512 * 1024
STANDARD, EXTENDED = 200_000, 1_000_000
STATUS_LAG_S = 30              # a transcript this much newer than the statusline's read is read too (_fresher)
WINDOW_FRESH_S = 3600          # a window read older than this is not used to lower a limit (lifecycle's FRESH_S)
_tails = {}


def limits_with_window(lim, vendor, ctx, now):
    """(limits, basis) for one seat: roomconfig.effective_limits on the window `ctx` reports, the ONE answer the display,
    the lifecycle watch and the hard stop share. A window with no readable read_at, or older than WINDOW_FRESH_S at epoch
    `now`, is stale: the configured limits are kept and the basis says so."""
    ctx = ctx if isinstance(ctx, dict) else {}
    window = ctx.get("window")
    if vendor == "codex" and type(window) is int and window > 0:
        try:
            read = datetime.fromisoformat(str(ctx.get("read_at")).replace("Z", "+00:00"))
            age = now - (read if read.tzinfo else read.replace(tzinfo=timezone.utc)).timestamp()
        except ValueError:
            age = None
        if age is None or age > WINDOW_FRESH_S:
            out, basis = roomconfig.effective_limits(lim, vendor, None)
            return out, dict(basis, reason="context window reading stale: configured limits kept")
    return roomconfig.effective_limits(lim, vendor, window)


def iso(ts):
    """Epoch seconds, or an ISO string as given, -> ISO UTC; None stays None."""
    if ts is None or isinstance(ts, str):
        return ts
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return None


def _tail_find(path, match):
    """The newest JSON line in the last TAIL_BYTES of `path` for which match(d) is true, or None. Cached on the file's
    (size, mtime), so an unchanged file costs a stat."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, match.__name__)
    hit = _tails.get(key)
    if hit and hit[0] == (st.st_size, st.st_mtime_ns):
        return hit[1]
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, st.st_size - TAIL_BYTES))
            raw = fh.read()
    except OSError:
        return None
    found = None
    for line in reversed(raw.splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue                              # the first line of a tail read is usually cut
        if isinstance(d, dict) and match(d):
            found = d
            break
    _tails[key] = ((st.st_size, st.st_mtime_ns), found)
    return found


def claude_turn(d):
    m = d.get("message") if d.get("type") == "assistant" else None
    return isinstance(m, dict) and isinstance(m.get("usage"), dict) and m.get("model") != "<synthetic>"


def codex_count(d):
    p = d.get("payload") or {}
    return d.get("type") == "event_msg" and p.get("type") == "token_count" and isinstance(p.get("info"), dict)


def codex_limits(d):
    p = d.get("payload") or {}
    return d.get("type") == "event_msg" and p.get("type") == "token_count" and isinstance(p.get("rate_limits"), dict)


def window_of(model, used):
    """(window, why): a model's context window from its id, or (None, why) when the id does not settle it."""
    m = (model or "").lower()
    if "[1m]" in m:
        return EXTENDED, None
    if m.startswith("claude-haiku"):
        return STANDARD, None
    if m.startswith("claude-"):
        if used is not None and used > STANDARD:
            return EXTENDED, None                 # past 200k in use: only the 1M window holds it
        return None, f"{model} runs at 200k or 1M, and its transcript does not say which"
    return None, f"no window known for model {model!r}"


def _shape(used, window, read_at, source, why=None):
    pct = round(100.0 * used / window, 1) if used is not None and window else None
    out = {"used": used, "window": window, "pct": pct, "read_at": iso(read_at), "source": source}
    if why:
        out["why"] = why
    return out


def from_status(status, read_at):
    """A statusline payload -> context, or None when it carries no context_window."""
    cw = status.get("context_window") if isinstance(status, dict) else None
    if not isinstance(cw, dict) or not cw.get("context_window_size"):
        return None
    # The schema nests current_usage in context_window (U6); a top-level one is kept for payloads that still carry it.
    size, cu = int(cw["context_window_size"]), cw.get("current_usage")
    if not isinstance(cu, dict):
        cu = status.get("current_usage")
    if isinstance(cu, dict):
        used, basis = sum(int(cu.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                        "cache_read_input_tokens")), "components"
    elif isinstance(cw.get("used_percentage"), (int, float)):
        used, basis = round(size * cw["used_percentage"] / 100), "percentage"
    else:
        return None
    return {**_shape(used, size, status.get("_room_read_at") or read_at, "statusline"), "basis": basis}


def read_status(where):
    """(payload, mtime) of a generation dir's status.json, or (None, None)."""
    path = os.path.join(str(where), "status.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), os.path.getmtime(path)
    except (OSError, ValueError):
        return None, None


def from_transcript(path):
    """The error shapes carry `path`, so a closed chair's event can name the file it tried (oc#226)."""
    if not os.path.isfile(path):
        return {"error": f"transcript not found: {path}", "path": path}
    d = _tail_find(path, claude_turn)
    if d is None:
        return {"error": f"no assistant turn with usage in the last {TAIL_BYTES // 1024} KB of {path}", "path": path}
    m = d["message"]
    u = m["usage"]
    used = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    window, why = window_of(m.get("model"), used)
    return _shape(used, window, d.get("timestamp"), "transcript", why)


def from_rollout(path):
    d = _tail_find(path, codex_count)
    if d is None:
        return None
    info = d["payload"]["info"]
    last = info.get("last_token_usage") or {}
    return _shape(last.get("total_tokens"), info.get("model_context_window"), d.get("timestamp"), "rollout")


def from_app_server(usage, now):
    if not isinstance(usage, dict) or not isinstance(usage.get("last"), dict):
        return None
    return _shape(usage["last"].get("totalTokens"), usage.get("modelContextWindow"), now, "app-server")


def _epoch(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _fresher(got, row):
    """The statusline reading `got`, or this session's transcript reading when that is the newer one. status.json has its own
    writer and can freeze while the chair works on (runtime.cap_state; cxqc room:133840), and the hard stop reads the transcript,
    so a lifecycle watch on a frozen statusline would be blind to what the hard stop sees (orch#130). The transcript is read only
    when its file is newer than the statusline's read_at by STATUS_LAG_S, and wins only when its own newest assistant line is: the window stays
    the statusline's, which is the vendor's own number. The same session's file (transcript_path takes the row's session id)."""
    if not (row.get("session_id") and row.get("cwd")):
        return got
    path = transcript_path(row["cwd"], row["session_id"])
    seen = _epoch(got.get("read_at"))
    try:
        if seen is None or os.path.getmtime(path) <= seen + STATUS_LAG_S:
            return got
    except OSError:
        return got
    t = from_transcript(path)
    stamp = _epoch(t.get("read_at"))
    if t.get("used") is None or stamp is None or stamp <= seen:
        return got
    return {**_shape(t["used"], got.get("window"), t["read_at"], "transcript"), "basis": "transcript"}


def context_of(row, handle, now):
    vendor = row.get("vendor")
    if vendor == "opencode":
        # An ACP seat reports its own usage after each turn (session/prompt's result), and its window comes from the
        # sealed catalog: it has no statusline payload and writes no Claude transcript, so neither is read.
        usage = getattr(handle, "last_usage", None) if handle is not None else None
        used = (usage or {}).get("totalTokens")
        if type(used) is not int or used <= 0:
            return {"error": "the ACP seat has reported no token count yet"}
        window = None
        try:
            window = models.profile("opencode", row.get("model")).window if row.get("model") else None
        except models.UnknownModel:
            window = None
        return {**_shape(used, window, iso(now), "acp usage"), "basis": "acp usage",
                **({"why": f"{row.get('model')} has no published window"} if window is None else {})}
    if vendor == "codex":
        if handle is None or isinstance(handle, dict):
            return {"error": "a Codex seat on the relay: the room knows no rollout for it"}
        # The handles are taken before the rows (roster_pass), so a handoff between them pairs the predecessor's thread with
        # the successor's row (oc#281, as the Claude branch below guards): another thread's count is dropped, never read.
        thread, sid = getattr(handle, "thread_id", None), row.get("session_id")
        if not thread or not sid or thread != sid:
            return {"error": f"the handle's thread ({thread or 'none'}) is not this row's session ({sid or 'none'})"}
        path = getattr(handle, "rollout", None)
        got = (from_rollout(path) if path else None) or from_app_server(getattr(handle, "usage", None), now)
        return {**got, "rollout": path} if got and path else got or {"error": "the app-server has reported no token count yet"}
    if isinstance(handle, dict) and handle.get("dir"):
        status, mtime = read_status(handle["dir"])
        # The handles are taken before the rows are built, so an activation between them pairs the predecessor's payload
        # with the successor's row (oc g85 room:72971). Another session's number is dropped: none beats a wrong one.
        theirs = isinstance(status, dict) and status.get("session_id") and row.get("session_id") \
            and status["session_id"] != row["session_id"]
        got = None if theirs else from_status(status, mtime)
        if got:
            return _fresher(got, row)
    if row.get("session_id") and row.get("cwd"):
        return from_transcript(transcript_path(row["cwd"], row["session_id"]))
    return {"error": "no session: nothing to read"} if row.get("state") in (None, "vacant") else \
        {"error": "no statusline payload and no transcript known for this seat"}


def annotate(rows, handles=None, now=None):
    """The roster rows with `context` added to each drawn row. `handles` maps a room chair to its occupant's handle."""
    handles = handles or {}
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    out = []
    for r in rows:
        if r.get("hidden"):
            out.append(r)
            continue
        h = handles.get(r.get("chair")) if r.get("origin") == "room" else None
        try:
            ctx = context_of(r, h, now)
        except Exception as e:                    # noqa: BLE001 — one seat's bad file never blanks the roster
            ctx = {"error": f"{type(e).__name__}: {e}"}
        role = roomconfig.role_key(r.get("role"))
        if role in roomconfig.ROLES:
            cfg = roomconfig.current()
            lim = cfg.limits_of(r.get("chair")) or roomconfig.limits_for((role,), cfg.role_limits)
            lim, basis = limits_with_window(lim, r.get("vendor"), ctx, now)
            ctx = {**ctx, "seam": lim["seam"], "limit": lim["handoff"],     # the hard stop stays off (oc room:132091)
                   "limit_source": basis["source"], "limit_reason": basis["reason"]}
        out.append({**r, "context": ctx})
    return out


def handles_of(occupancy, chairs):
    """chair -> its current occupant's runtime handle (a lane-T dict or a CodexChair), or None."""
    if occupancy is None:
        return {}
    out = {}
    for c in chairs:
        ref = occupancy.ref(c)
        out[c] = getattr(ref, "handle", None)
    return out
