"""Saved room layouts (p4 §6.4, Phase 4 row 5): which WT window holds which chairs, and where every room window sits,
on which monitor. Saved and restored on the owner's click, never by the daemon at start (oc `_340`: restoring after a
reboot resumes Claude chairs, and only the owner's click starts one).

    save(name, chairs)                       -> the layout it wrote to state\\layouts\\<name>.json
    restore(name, chairs, resume, origin)    -> what it placed, resumed, moved to another monitor, or could not do
    record(log, store, arc, verb, result)    -> the room event that says so (the row's receipt is a `room:N`)

A layout is:
    windows   the room's WT windows: a name (`room`, `room-2`), the chairs in it, its rect, its monitor
    cockpit   the cockpit's frame windows and Chrome app windows: the page, its rect, its monitor
    monitors  what was attached when it was saved

Measured 9-23 (`from_cc2_to_oc_132.md`, the probe after it): four monitors, one at 150%; `SetWindowPos` in physical
pixels lands a WT window and a Chrome app window exactly on every one, but moving onto a monitor of another DPI
rescales the window once, so placement checks and asks a second time. A pane's WT window is the owner of its console
window, asked live through the shim (a tab can be dragged to another window).
"""
import ctypes
import json
import os
import pathlib
import subprocess
import time
from ctypes import wintypes

from . import arcid, config, db, shim

LAYOUTS = config.STATE / "layouts"
TITLE = "The Rust Room"                   # every cockpit page's title ends with it (web/panel.js)
CHAIR_PAGE = " · Shoulder-surf · " + TITLE     # a pop-out: "<chair> · Shoulder-surf · The Rust Room"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
# The frame (frame/host.py): its windows are WinForms, titled by their page, and a running one takes Restore's reopen as
# WM_COPYDATA on its tray window. FRAME_MAGIC and FRAME_MAX are host.py's COPYDATA_MAGIC and COPYDATA_MAX, the one wire
# both tests pin. Its default --state-dir holds instance.json.
FRAME_CLASS, FRAME_MAGIC, FRAME_MAX = "WindowsForms10.Window", 0x54530001, 2048
FRAME_STATE = pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "tsar" / "frame"
WM_COPYDATA, SMTO_ABORTIFHUNG = 0x004A, 0x0002
PER_MONITOR_V2 = ctypes.c_void_p(-4)
SWP_NOZORDER, SWP_NOACTIVATE, SW_RESTORE, SW_MAXIMIZE, EDD_GET_DEVICE_INTERFACE_NAME = 0x0004, 0x0010, 9, 3, 0x1
SW_SHOWMINIMIZED, WPF_RESTORETOMAXIMIZED = 2, 2


class LayoutError(Exception):
    pass


class _MONITORINFOEX(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", ctypes.c_wchar * 32)]


class _COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wintypes.DWORD), ("lpData", ctypes.c_void_p)]


class _DISPLAY_DEVICE(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", ctypes.c_wchar * 32), ("DeviceString", ctypes.c_wchar * 128),
                ("StateFlags", wintypes.DWORD), ("DeviceID", ctypes.c_wchar * 128), ("DeviceKey", ctypes.c_wchar * 128)]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT)]


def _box(r):
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


class Win:
    """The OS, in one place. Every call runs per-monitor-v2 DPI aware on its own thread only, so rects are physical
    pixels on every monitor and the daemon's process is left as it was."""

    def __init__(self):
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.shcore = ctypes.WinDLL("shcore")
        self.u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        self.u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        self.u.MonitorFromWindow.restype = wintypes.HMONITOR
        self.u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self.u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        self.u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        self.u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.u.IsWindow.argtypes = [wintypes.HWND]
        self.u.IsIconic.argtypes = [wintypes.HWND]
        self.u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
        self.u.MonitorFromRect.restype = wintypes.HMONITOR
        self.u.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
        self.u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p,
                                               wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]

    def _aware(self, fn):
        old = self.u.SetThreadDpiAwarenessContext(PER_MONITOR_V2)
        try:
            return fn()
        finally:
            self.u.SetThreadDpiAwarenessContext(old)

    def _monitor_id(self, device):
        """EDID model + instance, from the monitor's device interface: stable where DISPLAYn is not."""
        dd = _DISPLAY_DEVICE()
        dd.cb = ctypes.sizeof(dd)
        if self.u.EnumDisplayDevicesW(device, 0, ctypes.byref(dd), EDD_GET_DEVICE_INTERFACE_NAME) and dd.DeviceID:
            parts = dd.DeviceID.split("#")                  # \\?\DISPLAY#GSM76F9#5&3d27d1e&0&UID65795#{guid}
            if len(parts) >= 3:
                return f"{parts[1]}#{parts[2]}"
        return device

    def _info(self, hmon):
        mi = _MONITORINFOEX()
        mi.cbSize = ctypes.sizeof(mi)
        self.u.GetMonitorInfoW(hmon, ctypes.byref(mi))
        x, y = ctypes.c_uint(), ctypes.c_uint()
        self.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(x), ctypes.byref(y))
        return {"id": self._monitor_id(mi.szDevice), "device": mi.szDevice, "bounds": _box(mi.rcMonitor),
                "work": _box(mi.rcWork), "dpi": x.value, "primary": bool(mi.dwFlags & 1)}

    def monitors(self):
        def go():
            out = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
            def cb(h, dc, r, lp):
                out.append(self._info(h))
                return True
            self.u.EnumDisplayMonitors(None, None, cb, 0)
            return out
        return self._aware(go)

    def _placement(self, hwnd):
        """-> (the rect the window restores to, whether it is or will return to maximized), or None when it is no
        window. GetWindowRect of a maximized window is the maximized rect and of a minimized one a -32000 sentinel; the
        placement keeps the rect the owner sized."""
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(wp)
        if not (self.u.IsWindow(hwnd) and self.u.GetWindowPlacement(hwnd, ctypes.byref(wp))):
            return None
        zoomed = wp.showCmd == SW_MAXIMIZE or (wp.showCmd == SW_SHOWMINIMIZED and bool(wp.flags & WPF_RESTORETOMAXIMIZED))
        return _box(wp.rcNormalPosition), zoomed

    def monitor_of(self, hwnd):
        def go():
            p = self._placement(hwnd) if self.u.IsIconic(hwnd) else None
            if p:                                           # a minimized window's own rect is the sentinel
                x, y, w, h = p[0]
                return self._info(self.u.MonitorFromRect(ctypes.byref(wintypes.RECT(x, y, x + w, y + h)), 2))["id"]
            return self._info(self.u.MonitorFromWindow(hwnd, 2))["id"]
        return self._aware(go)

    def rect(self, hwnd):
        """The rect `hwnd` restores to, or None when it is no window. A window that sits normally is read with
        GetWindowRect, as measured; only a maximized or minimized one needs the placement's rect. Known limit: that rect is
        in workspace coordinates, so it is shifted by the taskbar when the taskbar is docked top or left (unobserved here)."""
        def go():
            p = self._placement(hwnd)
            if p is None or p[1] or self.u.IsIconic(hwnd):
                return p and p[0]
            r = wintypes.RECT()
            return _box(r) if self.u.GetWindowRect(hwnd, ctypes.byref(r)) else None
        return self._aware(go)

    def place(self, hwnd, rect):
        """Move and size `hwnd` to `rect` (physical). A move onto a monitor of another DPI rescales the window once
        (measured on the 150% monitor), so a second ask follows when the first did not land. -> the rect it has, or None when the
        window is gone or refused the move."""
        def go():
            if not self.u.IsWindow(hwnd):
                return None
            self.u.ShowWindow(hwnd, SW_RESTORE)            # a maximized window ignores SetWindowPos
            if self.u.IsZoomed(hwnd):                      # minimized from maximized, Restore came back maximized
                self.u.ShowWindow(hwnd, SW_RESTORE)
            for _ in range(3):
                if not self.u.SetWindowPos(hwnd, None, *rect, SWP_NOZORDER | SWP_NOACTIVATE):
                    return None
                time.sleep(0.5)
                r = wintypes.RECT()
                if not self.u.GetWindowRect(hwnd, ctypes.byref(r)):
                    return None
                if _box(r) == tuple(rect):
                    break
            return _box(r)
        return self._aware(go)

    def zoomed(self, hwnd):
        """Whether `hwnd` is maximized, or minimized from maximized."""
        p = self._aware(lambda: self._placement(hwnd))
        return bool(p and p[1])

    def maximize(self, hwnd):
        """Maximize `hwnd` on the monitor it was just placed on."""
        return self._aware(lambda: self.u.ShowWindow(hwnd, SW_MAXIMIZE))

    def app_windows(self):
        """Visible Chrome app windows and frame windows showing a room page: [(hwnd, title)]. Either one's title is the
        page's own; a browser tab's carries " - Google Chrome", so a cockpit open in a tab is not taken for a window of
        its own."""
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, lp):
            t, c = ctypes.create_unicode_buffer(512), ctypes.create_unicode_buffer(128)
            self.u.GetWindowTextW(h, t, 512)
            self.u.GetClassNameW(h, c, 128)
            if (self.u.IsWindowVisible(h) and (c.value == "Chrome_WidgetWin_1" or c.value.startswith(FRAME_CLASS))
                    and t.value.endswith(TITLE)):
                found.append((h, t.value))
            return True
        self.u.EnumWindows(cb, 0)
        return found

    def launch_app(self, url):
        subprocess.Popen([CHROME, f"--app={url}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)

    def owner_pid(self, hwnd):
        """The pid that owns `hwnd`, or 0 when it is no window."""
        pid = wintypes.DWORD()
        return pid.value if self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) else 0

    def send_open(self, hwnd, url):
        """Ask the frame whose tray window is `hwnd` to open `url` (frame/host.py on_copydata). -> True only when it
        queued it; False when it refused, or did not answer within 5 s."""
        raw = frame_message(url)
        buf = ctypes.create_string_buffer(raw, len(raw))
        cds = _COPYDATASTRUCT(FRAME_MAGIC, len(raw), ctypes.cast(buf, ctypes.c_void_p))
        res = ctypes.c_size_t()
        ok = self.u.SendMessageTimeoutW(hwnd, WM_COPYDATA, 0, ctypes.byref(cds), SMTO_ABORTIFHUNG, 5000,
                                        ctypes.byref(res))
        return bool(ok) and res.value == 1


def frame_message(url):
    """The bytes of Restore's ask: exactly {"url": url}, UTF-8. The frame refuses anything over FRAME_MAX."""
    return json.dumps({"url": url}).encode("utf-8")


def frame_tray(win, state=None):
    """The running frame's tray window, off its instance.json, or None when no frame is running. The owner check only
    catches a stale file (a frame killed before it could remove it, its pid or window reused): it is not
    authentication, since any process of the owner's could write that file."""
    try:
        inst = json.loads((pathlib.Path(state or FRAME_STATE) / "instance.json").read_text(encoding="utf-8"))
        pid, hwnd = int(inst["pid"]), int(inst["tray_hwnd"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return hwnd if pid and win.owner_pid(hwnd) == pid else None


def page_of(title, project_name=None):
    """A cockpit window's title -> the page to reopen it at, or None for a page this can't name. The main cockpit is
    TITLE, or exactly "<project_name> · TITLE" when the room's arc has a project name (web/index.html's title). Any
    other "<x> · TITLE" is a panel pop-out, which has no page to reopen."""
    if title == TITLE:
        return "/"
    if title.endswith(CHAIR_PAGE):
        return f"/web/chair.html?chair={title[:-len(CHAIR_PAGE)]}"
    if project_name and title == f"{project_name} · {TITLE}":
        return "/"
    return None


def _where(rect, mon):
    """An absolute rect -> the same rect relative to its monitor's origin: survives the monitors being rearranged."""
    x, y, w, h = rect
    return [x - mon["bounds"][0], y - mon["bounds"][1], w, h]


def _path(name, directory):
    if not name or not all(ch.isalnum() or ch in " -_" for ch in name) or len(name) > 60:
        raise LayoutError(f"a layout name is letters, digits, spaces, - and _ (up to 60), got {name!r}")
    return pathlib.Path(directory or LAYOUTS) / f"{name}.json"


def save(name, chairs, win=None, host=shim.host, directory=None, project_name=None):
    """Read where the room's windows are, off the OS, and write it. `chairs` maps each live lane-T chair to its runtime
    handle; main cockpit titles carry a configured arc's project name, including arcs other than this room's.
    Returns the layout written, with `skipped` naming any chair or window it could not place."""
    win = win or Win()
    mons = {m["id"]: m for m in win.monitors()}
    project_names = {row.get("project_name") for row in arcid.load().values() if row.get("project_name")}
    path = _path(name, directory)
    groups, skipped = {}, []
    for chair, handle in chairs.items():
        try:
            hwnd = host(handle)
        except shim.ShimError as e:
            skipped.append(f"{chair}: its pane did not answer ({e})")
            continue
        if not hwnd:
            skipped.append(f"{chair}: its pane is not in a Windows Terminal window")
            continue
        groups.setdefault(hwnd, []).append(chair)
    windows = []
    for hwnd, members in groups.items():
        rect = win.rect(hwnd)
        if rect is None:                                    # closed between asking its pane and measuring it
            skipped.append(f"{members}: their WT window closed while the layout was being read")
            continue
        mon = win.monitor_of(hwnd)
        if mon not in mons:                                 # a monitor came or went while the layout was being read
            skipped.append(f"{members}: their monitor changed while the layout was being read")
            continue
        windows.append({"name": "room" if not windows else f"room-{len(windows) + 1}", "chairs": members,
                        "monitor": mon, "at": _where(rect, mons[mon]), "maximized": win.zoomed(hwnd)})
    cockpit = []
    for hwnd, title in win.app_windows():
        page, rect = page_of(title, project_name), win.rect(hwnd)
        if page is None and any(page_of(title, other) == "/" for other in project_names):
            page = "/"
        if page is None or rect is None:
            skipped.append(f"cockpit window {title!r}: " + ("no page to reopen it at" if page is None else "it closed"))
            continue
        mon = win.monitor_of(hwnd)
        if mon not in mons:
            skipped.append(f"cockpit window {title!r}: its monitor changed while the layout was being read")
            continue
        cockpit.append({"page": page, "title": title, "monitor": mon, "at": _where(rect, mons[mon]),
                        "maximized": win.zoomed(hwnd)})
    layout = {"name": name, "saved_at": time.time(), "windows": windows, "cockpit": cockpit,
              "monitors": list(mons.values()), "skipped": skipped}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(layout, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return layout


def load(name, directory=None):
    try:
        return json.loads(_path(name, directory).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LayoutError(f"no saved layout named {name!r}") from None


def names(directory=None):
    d = pathlib.Path(directory or LAYOUTS)
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []


def _target(item, mons, report):
    """Where a saved window goes now: its monitor's origin plus its saved offset, or the primary (or, if none says so, the
    first monitor), said by name. -> (the rect, the id of the monitor it is on)."""
    mon = mons.get(item["monitor"])
    if mon is None:
        mon = next((m for m in mons.values() if m["primary"]), next(iter(mons.values())))
        report["fallback"].append(f"{item.get('name') or item.get('page')}: monitor {item['monitor']} is not attached, "
                                  f"so it goes on the primary ({mon['id']})")
        x, y, w, h = item["at"]
        wx, wy, ww, wh = mon["work"]
        return [wx + max(0, min(x, ww - w)), wy + max(0, min(y, wh - h)), min(w, ww), min(h, wh)], mon["id"]
    x, y, w, h = item["at"]
    return [mon["bounds"][0] + x, mon["bounds"][1] + y, w, h], mon["id"]


def _put(win, what, hwnd, target, mon, report, maximized=False):
    """Place the window, then maximize it when it was saved maximized and landed on its monitor `mon`. A layout saved
    before the field existed has no "maximized", which reads as not maximized. The entry's `maximized` is what the window
    is afterwards, and a window that is not what the layout says is also named in `failed`."""
    got = win.place(hwnd, target)
    if got is None:
        report["failed"].append(f"{what}: the window closed or refused the move")
        return
    entry = {"what": what, "target": list(target), "got": list(got), "exact": list(got) == list(target)}
    report["placed"].append(entry)
    on = win.monitor_of(hwnd) == mon
    if maximized and on:
        win.maximize(hwnd)
    entry["maximized"] = win.zoomed(hwnd)
    if maximized and not on:
        report["failed"].append(f"{what}: not maximized, it did not land on its monitor {mon}")
    elif entry["maximized"] != maximized:
        report["failed"].append(f"{what}: " + ("not maximized" if maximized else "still maximized") + " after placing it")


def _restore_window(w, chairs, resume, host, ping, win, mons, report, wt_taken):
    """One saved WT window: bring back any of its chairs whose pane is gone, then place the window its chairs are in."""
    live = {}
    for chair in w["chairs"]:
        h = chairs.get(chair)
        if not (h and ping(h)):
            try:
                h = resume(chair, w["name"])
                report["resumed"].append(f"{chair} into {w['name']}")
            except Exception as e:           # noqa: BLE001 — a chair that won't come back is named, not raised
                report["failed"].append(f"{chair}: could not resume it ({e})")
                continue
        try:
            live[chair] = host(h)
        except shim.ShimError as e:
            report["failed"].append(f"{chair}: its pane did not answer after resume ({e})")
    hwnds = [v for v in live.values() if v]
    if not hwnds:
        report["failed"].append(f"{w['name']}: none of {w['chairs']} is in a WT window to place")
        return
    for chair, hw in live.items():
        if hw and hw != hwnds[0]:
            report["moved"].append(f"{chair} is in a different WT window from the rest of {w['name']}; left where it is")
    if hwnds[0] in wt_taken:
        report["moved"].append(f"{w['name']}: its chairs are in a WT window an earlier entry already placed; left as placed")
        return
    wt_taken.add(hwnds[0])
    _put(win, w["name"], hwnds[0], *_target(w, mons, report), report, w.get("maximized", False))


def _find_app(win, title, taken):
    return next((h for h, t in win.app_windows() if t == title and h not in taken), None)


def _reopen(win, url, page, frame_state, report):
    """A cockpit window that is not open: in the running frame, or as a Chrome app window only when no frame runs.
    A frame that refuses it is a failure, with no Chrome window instead. -> whether it was asked for."""
    tray = frame_tray(win, frame_state)
    if tray is None:
        win.launch_app(url)
        report["fallback"].append(f"cockpit {page}: no frame running, so it opened in Chrome")
        return True
    if win.send_open(tray, url):
        return True
    report["failed"].append(f"cockpit {page}: the frame refused to open it, or did not answer (its frame.log says)")
    return False


def _restore_cockpit(c, origin, win, mons, report, taken, wait, frame_state):
    """One saved cockpit window: the open one with its title, or a fresh one opened at its page; then placed."""
    hwnd = _find_app(win, c["title"], taken)
    if hwnd is None:
        if not _reopen(win, origin.rstrip("/") + c["page"], c["page"], frame_state, report):
            return
        end = time.monotonic() + wait
        while hwnd is None and time.monotonic() < end:
            time.sleep(0.25)
            hwnd = _find_app(win, c["title"], taken)
        if hwnd is None:
            report["failed"].append(f"cockpit {c['page']}: opened, but no window titled {c['title']!r} came up")
            return
    taken.add(hwnd)
    _put(win, c["page"], hwnd, *_target(c, mons, report), report, c.get("maximized", False))


def restore(name, chairs, resume, origin, win=None, host=shim.host, ping=shim.ping, directory=None, wait=10.0,
            frame_state=None):
    """Put the saved layout back. A chair whose pane is alive stays as it is; one that is not is resumed into its saved
    window (`resume(chair, window) -> its new runtime handle`). A closed cockpit window reopens in the frame when one
    runs (`frame_state` is its state dir). Then every window is placed. Nothing is silent: every window lands in
    `placed` (with `exact`), `resumed`, `fallback`, `moved` or `failed`."""
    win = win or Win()
    layout = load(name, directory)
    mons = {m["id"]: m for m in win.monitors()}
    if not mons:
        raise LayoutError("the OS reported no monitors, so nothing can be placed")
    report = {"layout": name, "placed": [], "resumed": [], "fallback": [], "moved": [], "failed": []}
    wt_taken = set()
    for w in layout["windows"]:
        _restore_window(w, chairs, resume, host, ping, win, mons, report, wt_taken)
    taken = set()
    for c in layout["cockpit"]:
        _restore_cockpit(c, origin, win, mons, report, taken, wait, frame_state)
    return report


def record(log, store, arc, verb, result):
    """One room event for a save or a restore, from what it returned. The body is the echo the page shows; the meta
    carries everything a reader needs to call a window placed or not without the echo: a save's monitors (with DPI),
    a restore's every placement (with `exact`) and every flag (`fallback`: a window on the primary, or a cockpit reopened in Chrome; each entry says which)."""
    if verb == "save":
        mons = [{k: m[k] for k in ("id", "device", "bounds", "dpi", "primary")} for m in result["monitors"]]
        body = (f"layout saved {result['name']}: {len(result['windows'])} WT, {len(result['cockpit'])} cockpit, "
                f"{len(result['skipped'])} skipped, on {len(mons)} monitors")
        meta = {"wt": len(result["windows"]), "cockpit": len(result["cockpit"]), "skipped": result["skipped"],
                "monitors": mons}
    else:
        exact = sum(1 for p in result["placed"] if p["exact"])
        flags = {k: result[k] for k in ("resumed", "fallback", "moved", "failed")}
        body = (f"layout restored {result['layout']}: placed {exact}/{len(result['placed'])}"
                + "".join(f", {len(v)} {w}" for w, v in (("resumed", flags["resumed"]), ("fallback", flags["fallback"]),
                                                          ("moved", flags["moved"]), ("failed", flags["failed"])) if v))
        meta = {"exact": exact, "total": len(result["placed"]), "placed": result["placed"], **flags}
    name = result["name"] if verb == "save" else result["layout"]
    return db.record(log, store, frm="room", to=["room"], kind="system", arc=arc, body=body,
                     meta={"event": "layout", "verb": verb, "by": "jake", "name": name, **meta})
