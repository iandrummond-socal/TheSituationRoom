"""The frame (p7 §14.2): a native window hosting the cockpit page in WebView2, with a tray icon, a global hotkey and
per-monitor geometry. The daemon and its API do not change and the page is the page; this only hosts it.

Threads: pywebview's GUI loop owns the main thread. The tray's hidden top-level window (pystray's) is the frame's one
message loop for everything else: the hotkey, raise and quit requests from a second launch, and display changes. So
every way of raising the window is one code path, on one thread.

Opt-in until the Phase 4 walk passes (oc _475): room/layout.py still restores the cockpit as a Chrome app window."""
import argparse
import ctypes
import ctypes.wintypes as W
import hashlib
import json
import logging
import os
import pathlib
import queue
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

import pystray
from PIL import Image
from pystray._util import win32 as pw

from . import geometry, startup, toasts
from . import profile as cpu_profile

TITLE = "The Rust Room"
UNRENDERED, RENDER_WAIT_S, RENDER_TRIES = "connecting…", 15, 3     # web/index.html's #conn before its first render
# The one positive marker both home pages carry (P21-62): the cockpit's #conn text, or "steward" once the Steward page's module has
# run and set body[data-steward-ready] (web/switchboard/switchboard.mjs). Static markup alone never counts, and a native error page
# has neither, so each reads null and is never a healthy page.
PAGE_MARK_JS = "document.getElementById('conn')?.textContent ?? (document.body?.dataset?.stewardReady ? 'steward' : null)"
ROOMS_TTL_S = 5     # how long the registered-room origins are reused before the home page's /api/rooms is asked again
RECOVER_POLL_S, RECOVER_MISSING_S = 2, 4
# pywebview turns WebView2's own browser keys off outside debug (edgechromium.py AreBrowserAcceleratorKeysEnabled), so
# F5 did nothing (oc _836). Only the reload keys come back, by a listener the frame puts on every page it loads: turning
# every browser key back on would bring Alt+Left and print with them. Capture phase, so the page cannot swallow them.
RELOAD_KEYS = """if (!window.__frameReload) { window.__frameReload = true; addEventListener("keydown", (e) => {
  if (e.key === "F5" || ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "r")) {
    e.preventDefault(); location.reload(); } }, true); }"""
# Pop-outs (oc#30 (3), oc g48 room:31175): every ↗ in web/ is an <a target="_blank">, and pywebview sends a new-window
# request to the default browser, or would navigate THIS window away (edgechromium.py on_new_window_request). So the frame
# takes that click itself, capture phase, and opens the page as a frame window. Only a link to the page's own origin;
# any other link keeps the browser, and so does a page with no bridge. Probe: _scratch/probes/popout_probe.py.
POPOUT = """if (!window.__framePopout) { window.__framePopout = true; addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest('a[target="_blank"]');
  if (!a || a.origin !== location.origin || !(window.pywebview && window.pywebview.api)) return;
  e.preventDefault(); e.stopPropagation(); window.pywebview.api.popout(a.href); }, true); }"""
# Shift+wheel zooms any page the frame loads (P38-11): CSS zoom on the root, 10% a notch, 50%-200%, kept per page in the
# WebView2 profile and put back on each load. Bubble phase on the window, so a page's own wheel handler (the code map's
# pointer-centred zoom) runs first and its preventDefault is seen here: that page keeps its own zoom. Chromium reports a
# shift+wheel notch on deltaX, hence deltaY || deltaX.
ZOOM_WHEEL = """if (!window.__frameZoom) { window.__frameZoom = true; const KEY = "tsar.zoom:" + location.origin + location.pathname;
  const root = document.documentElement, clamp = (z) => Math.min(2, Math.max(0.5, z));
  try { const saved = parseFloat(localStorage.getItem(KEY)); if (saved) root.style.zoom = clamp(saved); } catch (err) {}
  addEventListener("wheel", (e) => {
    const d = e.deltaY || e.deltaX;
    if (!e.shiftKey || e.ctrlKey || e.altKey || e.defaultPrevented || !d) return;
    e.preventDefault();
    const z = clamp(Math.round((parseFloat(root.style.zoom) || 1) * (d < 0 ? 1.1 : 1 / 1.1) * 100) / 100);
    root.style.zoom = z;
    try { localStorage.setItem(KEY, String(z)); } catch (err) {} }, {passive: false}); }"""
# The native title follows the page's (G2): room/layout.py finds a frame window by its title, as it does a Chrome app
# window. The whole <head> is watched, so a replaced <title> element still reports. Only a room page gets this (install).
TITLE_SYNC = """if (!window.__frameTitle) { window.__frameTitle = true; const api = window.pywebview && window.pywebview.api;
  if (api && api.title) { let last = null; const send = () => { if (document.title !== last) { last = document.title;
    api.title(last); } }; send(); new MutationObserver(send).observe(document.head || document.documentElement,
    {subtree: true, childList: true, characterData: true}); } }"""
TITLE_MAX = 200
# Restore layout's ask (G2, oc g48 room:31525): WM_COPYDATA on the tray's window, dwData the magic ("TS", version 1),
# lpData UTF-8 JSON that is exactly {"url": str}, at most COPYDATA_MAX bytes, no NUL. room/layout.py FRAME_MAGIC and
# FRAME_MAX are the sender's copy; both tests pin the same bytes.
WM_COPYDATA, COPYDATA_MAGIC, COPYDATA_MAX = 0x004A, 0x54530001, 2048
MAX_POPOUTS = 12
FRAME_CLASS = "WindowsForms10.Window"     # a frame window's class prefix, which room/layout.py Win.app_windows accepts
TRAY_UID = 1
WM_HOTKEY, WM_DISPLAYCHANGE, WM_SETTINGCHANGE = 0x0312, 0x007E, 0x001A
WM_SETICON, IMAGE_ICON, LR_LOADFROMFILE = 0x0080, 1, 0x0010
WM_FRAME_INIT, WM_FRAME_RAISE, WM_FRAME_QUIT = 0x8001, 0x8002, 0x8003     # WM_APP + n, on the tray's window
HOTKEY_ID = 0x7A5
SPI_SETWORKAREA, SM_SHUTTINGDOWN, ERROR_ALREADY_EXISTS, SW_RESTORE = 0x002F, 0x2000, 183, 9
SMOKE_CHECKS = ("page_loaded", "webview2", "tray_up", "hotkey_registered", "hidden_to_tray", "geometry_saved",
                "hotkey_raises_and_focuses", "tray_gone", "popout_opens_a_frame_window", "popout_refuses_another_origin",
                "popout_titled_for_layout", "copydata_opens_a_frame_window")

u32, k32, shell32 = ctypes.windll.user32, ctypes.windll.kernel32, ctypes.windll.shell32
u32.GetForegroundWindow.restype = W.HWND
u32.LoadImageW.argtypes = (W.HINSTANCE, W.LPCWSTR, W.UINT, ctypes.c_int, ctypes.c_int, W.UINT)
u32.LoadImageW.restype = W.HANDLE
u32.DestroyIcon.argtypes = (W.HANDLE,)
log = logging.getLogger("frame")


def own_creation_time():
    """This process's creation time as a Windows FILETIME integer, or None when it cannot be read. instance.json carries it so a room
    can tell the live frame from another process that merely runs the same executable (room/peer.py frame_host_owned)."""
    k32.GetCurrentProcess.restype = W.HANDLE
    k32.GetProcessTimes.argtypes = (W.HANDLE, ctypes.POINTER(W.FILETIME), ctypes.POINTER(W.FILETIME),
                                    ctypes.POINTER(W.FILETIME), ctypes.POINTER(W.FILETIME))
    times = [W.FILETIME() for _ in range(4)]
    if not k32.GetProcessTimes(k32.GetCurrentProcess(), *(ctypes.byref(t) for t in times)):
        return None
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


# ---- the hotkey, as text ------------------------------------------------------------------------------------------
MODS = {"ctrl": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000


def parse_hotkey(text):
    """'Ctrl+Alt+R' -> (modifiers, virtual key). One letter, digit or F1-F24 after the modifiers; ValueError otherwise."""
    *mods, key = [p.strip().lower() for p in text.split("+")]
    if not mods or any(m not in MODS for m in mods):
        raise ValueError(f"hotkey {text!r}: modifiers must be some of {'/'.join(MODS)}")
    if len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key[:1] == "f" and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x6F + int(key[1:])
    else:
        raise ValueError(f"hotkey {text!r}: the key must be a letter, a digit or F1-F24")
    bits = 0
    for m in mods:
        bits |= MODS[m]
    return bits, vk


# ---- the tray -----------------------------------------------------------------------------------------------------
class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT), ("guidItem", ctypes.c_byte * 16)]


def tray_rect_hresult(hwnd, uid):
    """0 (S_OK) while the shell holds the icon (hwnd, uid), else E_FAIL. The shell's own answer, not pystray's."""
    n = NOTIFYICONIDENTIFIER(cbSize=ctypes.sizeof(NOTIFYICONIDENTIFIER), hWnd=hwnd, uID=uid)
    rc = W.RECT()
    return shell32.Shell_NotifyIconGetRect(ctypes.byref(n), ctypes.byref(rc)) & 0xFFFFFFFF


def _glyph():
    source = pathlib.Path(__file__).resolve().parents[1] / "logos" / "Icon.png"
    with Image.open(source) as img:
        return img.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)


class Tray(pystray.Icon):
    """pystray's icon, with the frame's messages on its window and one fix. pystray passes `hID=` to a NOTIFYICONDATAW
    whose field is `uID`; ctypes drops the unknown keyword, so every pystray icon is uID 0. Windows 11 keys "show on the
    taskbar" by exe + uID, and this box's Canon Router is also Python313's pythonw.exe at uID 0, so the two would share
    one pin. `_message` sends uID 1. pystray==0.19.5 is pinned, which is what makes overriding a private method safe."""

    def __init__(self, frame, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._frame = frame
        self._pystray_display_change = self._message_handlers[WM_DISPLAYCHANGE]
        # pystray's dispatcher returns int(handler(w, l) or 0): every handler here returns None, never a tuple.
        self._message_handlers.update({
            WM_FRAME_INIT: lambda w, l: frame.register_hotkey(self._hwnd),
            WM_HOTKEY: lambda w, l: frame.raise_() if w == HOTKEY_ID else None,
            WM_FRAME_RAISE: lambda w, l: frame.raise_and_open(),
            WM_FRAME_QUIT: lambda w, l: frame.quit(),
            WM_COPYDATA: lambda w, l: frame.on_copydata(l),
            WM_DISPLAYCHANGE: self._on_display_change_too,
            WM_SETTINGCHANGE: lambda w, l: frame.reclamp() if w == SPI_SETWORKAREA else None})

    @property
    def hwnd(self):
        """The tray's hidden top-level window: where the frame's messages are posted."""
        return self._hwnd

    def _on_display_change_too(self, wparam, lparam):
        """pystray re-adds its icon (against blurring), then the frame re-clamps its window."""
        self._pystray_display_change(wparam, lparam)
        self._frame.reclamp()

    def _message(self, code, flags, **kwargs):
        pw.Shell_NotifyIcon(code, pw.NOTIFYICONDATAW(
            cbSize=ctypes.sizeof(pw.NOTIFYICONDATAW), hWnd=self._hwnd, uID=self._frame.tray_uid, uFlags=flags, **kwargs))


# ---- one frame per state dir ----------------------------------------------------------------------------------------
def state_key(state):
    """12 hex digits of the state dir: what keys a frame's mutex and, under --walk, its shell identity."""
    return hashlib.sha1(str(state).lower().encode()).hexdigest()[:12]


def shell_identity(state, walk):
    """-> (AppUserModelID, tray uID). The normal frame has the toasts' AUMID and TRAY_UID; a --walk frame takes both from
    its state dir, so Windows never groups or pins it with the normal one."""
    if not walk:
        return toasts.AUMID, TRAY_UID
    key = state_key(state)
    return f"{toasts.AUMID}.walk.{key}", TRAY_UID + 1 + int(key[:7], 16)


def claim_instance(state):
    """The mutex handle if this launch is the frame, else None after asking the running one to come forward. Keyed by
    the state dir, so a test's frame and the owner's never collide."""
    name = "Local\\tsar.frame." + state_key(state)
    handle = k32.CreateMutexW(None, False, name)
    if k32.GetLastError() != ERROR_ALREADY_EXISTS:
        return handle
    try:
        inst = json.loads((state / "instance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("another frame holds %s but has not written instance.json yet; not raised", name)
        return None
    u32.AllowSetForegroundWindow(inst["pid"])
    u32.PostMessageW(W.HWND(inst["tray_hwnd"]), WM_FRAME_RAISE, 0, 0)
    log.info("second launch: raised the running frame (pid %s)", inst["pid"])
    return None


def daemon_up(url):
    try:
        urllib.request.urlopen(url, timeout=1).close()
        return True
    except urllib.error.HTTPError:
        return True          # it answered; the page will say what is wrong
    except (urllib.error.URLError, OSError):
        return False


WAITING = """<!doctype html><meta charset="utf-8"><title>The Rust Room</title>
<body style="margin:0;height:100vh;display:grid;place-items:center;background:#15171c;color:#c9d1d9;font:16px system-ui">
<div style="text-align:center"><h2 style="margin:0 0 8px">Waiting for the room</h2>
<div style="opacity:.7">Nothing answers at <code>{url}</code>. Retrying every 2 seconds.</div></div>"""


def popout_target(room_url, url, also=()):
    """`url` if a pop-out may open it in a frame window: the room's own origin (scheme, host and port), or one of the exact
    origins in `also` (the Steward's Projects page, P21-60/62), no credentials. Else None. The one check between a page's click
    and a new window (occ reads it). This list is where a window may open, never who may write to the machine: that is the
    switchboard's own check (frame pid + Origin)."""
    try:
        b = urllib.parse.urlsplit(str(url))
        same = any((b.scheme, b.hostname, b.port) == (a.scheme, a.hostname, a.port)
                   for a in map(urllib.parse.urlsplit, (room_url, *also)))
        return url if same and b.scheme in ("http", "https") and not (b.username or b.password) else None
    except ValueError:                      # a malformed port or host
        return None


class COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [("dwData", ctypes.c_size_t), ("cbData", W.DWORD), ("lpData", ctypes.c_void_p)]


def decode_open(dw_data, raw):
    """Restore's WM_COPYDATA -> the one url it asks the frame to open. ValueError names what is wrong with it; there is
    no other field and no other command. The url's origin is popout()'s to judge, not this."""
    if dw_data != COPYDATA_MAGIC:
        raise ValueError(f"dwData {dw_data:#x} is not {COPYDATA_MAGIC:#x}")
    if not 0 < len(raw) <= COPYDATA_MAX or b"\0" in raw:
        raise ValueError(f"{len(raw)} bytes: empty, over {COPYDATA_MAX}, or holding a NUL")
    try:
        msg = json.loads(raw.decode("utf-8"))
    except ValueError:                          # UnicodeDecodeError and JSONDecodeError are both ValueErrors
        raise ValueError("not UTF-8 JSON") from None
    if not (isinstance(msg, dict) and set(msg) == {"url"} and isinstance(msg["url"], str)):
        raise ValueError('not exactly {"url": str}')
    if any(unicodedata.category(c) == "Cc" for c in msg["url"]):
        raise ValueError("a control character in the url")
    return msg["url"]


def clean_title(text):
    """A page's document.title as a window title: no control or format characters (NUL included), capped."""
    return "".join(c for c in text if unicodedata.category(c)[0] != "C")[:TITLE_MAX]


ROOMS_FETCH_S = 5     # the switchboard's /api/rooms waits ~1 s on each down room (probed concurrently), so 1 s never covered it


def fetch_room_rows(home, timeout=ROOMS_FETCH_S):
    """The registered rooms' rows ({id, port, up, error, ...}) from the home page's own GET /api/rooms (the Steward's public
    list), every port checked; None when it does not answer within `timeout` or answers something else."""
    try:
        with urllib.request.urlopen(urllib.parse.urljoin(home, "/api/rooms"), timeout=timeout) as response:
            rows = json.loads(response.read())["rooms"]
        for row in rows:
            int(row["port"])
        return rows
    except (OSError, ValueError, KeyError, TypeError):
        return None


def room_origin(row):
    return f"http://127.0.0.1:{int(row['port'])}/"


def fetch_room_origins(home):
    """Every registered room's origin, down ones too (a pop-out's authorization); () when the list does not answer, so a pop-out
    to a room is refused rather than guessed."""
    return tuple(room_origin(row) for row in fetch_room_rows(home) or ())


def fetch_steward_origin(home, port):
    """The builtin Steward's origin (P23-2), only while the switchboard at `home` reports its components.steward up on `port`,
    the fixed loopback port; () otherwise, so a pop-out to that port is refused while the Steward isn't serving. It has no
    registry row, so fetch_room_origins never lists it."""
    try:
        with urllib.request.urlopen(urllib.parse.urljoin(home, "/api/health"), timeout=1) as response:
            steward = json.loads(response.read())["components"]["steward"]
        if steward["state"] == "up" and steward["port"] == port:
            return (f"http://127.0.0.1:{port}/",)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return ()


def probe_room(room_id, origin):
    """True when `origin`'s GET /api/identity answers AS `room_id` (a different room id, an unreadable answer or a hang is False). The
    boot it returns is logged as live evidence only; it is never stored or matched (the registry carries no boot)."""
    try:
        with urllib.request.urlopen(urllib.parse.urljoin(origin, "/api/identity"), timeout=1) as response:
            answer = json.loads(response.read())
        up = answer["room_id"] == room_id
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if up:
        log.info("start: %s answers as %s, boot %s", origin, room_id, answer.get("boot_id"))
    return up


def read_last_room(state):
    """The room id the main window last showed (lastroom.json), or None. A bad or unreadable file is ignored loudly, never raised."""
    try:
        room_id = json.loads((state / "lastroom.json").read_text(encoding="utf-8"))["room"]
        if isinstance(room_id, str):
            return room_id
        raise TypeError("room is not a string")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("lastroom.json ignored: %s: %s", type(exc).__name__, exc)
        return None


def registered_room(url, rows):
    """The id of the registered room whose origin (host and port) is `url`'s, else None. `rows` is the registry's {id: row}."""
    try:
        b = urllib.parse.urlsplit(str(url))
        for room_id, row in rows.items():
            if (b.scheme, b.hostname, b.port) == ("http", "127.0.0.1", int(row["port"])):
                return room_id
    except (ValueError, KeyError, TypeError):
        pass
    return None


def pick_home(rows, last, steward_port, probe=probe_room):
    """The window's start page (P21-67 A): the last-used room if it answers, else the first that does (tsar first), else the Steward's
    empty console. The url is built only from a registered port, so an id the registry does not list is never opened."""
    for room_id in dict.fromkeys([last, "tsar", *sorted(rows)]):
        if room_id in rows:
            origin = f"http://127.0.0.1:{int(rows[room_id]['port'])}/"
            if probe(room_id, origin):
                return origin
    return f"http://127.0.0.1:{steward_port}/console"


def install(frame, window):
    """What every page in a frame window gets on each load: F5/Ctrl+R, pop-outs as frame windows and Shift+wheel zoom, and
    then, on a room page only, its title on the native window. Two guards: the title's own failure (a url unreadable
    mid-navigation) never costs the keys, the pop-outs or the zoom. A page mid-navigation gets them back on its next load."""
    try:
        for js in (RELOAD_KEYS, POPOUT, ZOOM_WHEEL):
            window.run_js(js)
    except Exception:     # noqa: BLE001 - raised on pywebview's event thread; logged, never taken out on the window
        log.warning("reload keys, pop-outs and zoom not installed on this load", exc_info=True)
    if "terminal" in frame.quiet:
        try:
            window.run_js(cpu_profile.NO_TERMINAL_JS)
        except Exception:     # noqa: BLE001 - as above: a diagnostic never costs the page its keys
            log.warning("terminal frame not removed on this load", exc_info=True)
    try:
        if frame.titled(window.get_current_url()):
            window.run_js(TITLE_SYNC)
    except Exception:     # noqa: BLE001 - as above
        log.warning("title sync not installed on this load", exc_info=True)


class FrameApi:
    """What a page in the frame may ask of it (pywebview's js_api), one per window: open a room page as a frame window,
    and set its OWN window's title. Nothing else: pywebview exposes every public method here, and skips `_` names, which
    is why the window it is bound to is `_window` and is set by the frame, never by the page."""

    def __init__(self, frame):
        self._frame, self._window, self._title = frame, None, None

    def popout(self, url):
        return self._frame.popout(url)

    def title(self, text):
        """The page's title -> this api's own window, only while that window shows a room page. Unchanged is a no-op."""
        w = self._window
        if w is None or not isinstance(text, str) or not self._frame.titled(w.get_current_url()):
            return False
        text = clean_title(text)
        if text != self._title:
            w.title = text
            self._title = text
        return True


def _wait(pred, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.1)
    return bool(pred())


PROFILE_SETTLE_S = 15      # after the page loads, before the profile starts: the idle page, not its first paint


def cdp(window, method, params="{}"):
    """One DevTools Protocol call on this window's own WebView2, in process: no port opens and no other process can attach. The call
    starts on the UI thread and is awaited here. -> the protocol's JSON answer, as text."""
    from System import Action
    native, started = window.native, {}

    def begin():
        started["task"] = native.webview.CoreWebView2.CallDevToolsProtocolMethodAsync(method, params)
    native.Invoke(Action(begin))
    task = started["task"]
    if not task.Wait(30000):
        raise TimeoutError(f"{method} did not answer within 30 s")
    return task.Result


# ---- the frame ------------------------------------------------------------------------------------------------------
class Frame:
    steward = ()          # the extra origins a pop-out may open; __init__ sets the Steward's, a bare test Frame has none
    page, last_room = None, None      # the window's last validated page (remember_page) and the room id lastroom.json holds
    rooms_fn, _rooms, _rooms_at = None, (), None      # asks for the registered rooms' origins; a bare test Frame lists none
    _rows = ()            # the rows rooms_fn last read (None: the list did not answer); _nav: the toast click being navigated to
    _nav = None
    quiet = frozenset()   # TSAR_FRAME_QUIET (G97 diagnostic): {"host"} no toasts or page watchers, {"terminal"} no terminal iframe; run() sets it
    check = False         # TSAR_FRAME_TRACE=check: run() forces the waiting page and started() takes a short trace of it (trace_check)
    walk, tray_uid = False, TRAY_UID    # --walk, a second frame for a staged walk: its own --url only, no Steward, registry or toasts

    def __init__(self, args, state):
        from room import service, switchboard_port
        self.url, self.state, self.smoke = args.url, state, args.smoke
        self.named_room = getattr(args, "room", "tsar")      # the room whose toast keys toasted.json held before they carried a room id
        self.walk = getattr(args, "walk", False)
        self.tray_uid = shell_identity(state, self.walk)[1]
        self.steward = () if self.walk else (f"http://127.0.0.1:{switchboard_port.PORT}/",)
        self.steward_port = service.PORT
        # the Steward's list: no room has to be the one the window opened on; plus the builtin Steward room while it is up
        self.rooms_fn = None if self.walk else self._read_rooms
        self.hotkey_text, self.hotkey, self.hotkey_ok = args.hotkey, None, False
        try:
            self.hotkey = parse_hotkey(args.hotkey)
        except ValueError as e:
            log.error("%s", e)
        self.quitting, self.waiting, self.hwnd, self.window, self.checks = False, False, None, None, {}
        self.window_icons = []
        self.win_state = None
        self.stop, self.rendered, self.poller = threading.Event(), threading.Event(), None
        self.api, self.popouts, self.pop_lock = FrameApi(self), {}, threading.Lock()     # url -> its frame window
        self.opens = queue.Queue(MAX_POPOUTS)          # Restore's urls, from the tray's WndProc to the opener thread
        self.toast_opens = toasts.Opens(self.open_in_page)   # a toast click's subject, on its way to the page (P14)
        self.geo_path = state / "geometry.json"
        self.broker = None
        self.tray_ready = threading.Event()
        self.tray = Tray(self, "tsar.frame", _glyph(), TITLE, menu=pystray.Menu(
            pystray.MenuItem("Show", lambda: self.raise_(), default=True),
            pystray.MenuItem("Hide", lambda: self.hide()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda item: self.hotkey_label(), None, enabled=False),
            pystray.MenuItem("Quit", lambda: self.quit())))
        startup.record("frame_init")

    def room_origins(self):
        """The registered rooms' origins off the home page's /api/rooms, reused for ROOMS_TTL_S; () (fail closed) when it does not answer."""
        if self.rooms_fn is None:
            return ()
        now = time.monotonic()
        if self._rooms_at is None or now - self._rooms_at >= ROOMS_TTL_S:
            self._rooms, self._rooms_at = self.rooms_fn(), now
        return self._rooms

    def _read_rooms(self):
        """One GET /api/rooms, kept as `_rows` for rooms_up and room_of; -> every registered origin (down rooms too), plus the Steward's."""
        self._rows = fetch_room_rows(self.steward[0])
        return tuple(room_origin(row) for row in self._rows or ()) + fetch_steward_origin(self.steward[0], self.steward_port)

    def rooms_up(self):
        """{room_id: origin} of the registered rooms the switchboard reports up and error-free, off the same cached list as
        room_origins; None while that list does not answer (the toasts' baseline waits for an answer)."""
        self.room_origins()
        if self._rows is None:
            return None
        return {row["id"]: room_origin(row) for row in self._rows
                if isinstance(row.get("id"), str) and row.get("up") is True and row.get("error") is None}

    def room_of(self, url):
        """The registered room whose origin `url` is on, else None."""
        return registered_room(url, {row["id"]: row for row in self._rows or () if "id" in row})

    def live_origins(self):
        """The up rooms' origins to ask whether a room is serving, the room the window shows first. Only a registered room counts: a
        Steward console or an error page that answers while every room is down never does. Under --walk, only the --url origin."""
        if self.walk:
            return [urllib.parse.urljoin(self.url, "/")]
        up = self.rooms_up() or {}
        try:
            here = self.room_of(self.window.get_current_url())
        except Exception:     # noqa: BLE001 - no window yet, or one mid-navigation: the rest still count
            here = None
        return [up[room_id] for room_id in sorted(up, key=lambda r: r != here)]

    def allowed(self, url):
        """`url` if it may be a frame window: the home, the Steward, or a registered room's origin (popout_target). Where a window may
        open, never who may write to the machine (that is the switchboard's own check)."""
        return popout_target(self.url, url, self.steward + self.room_origins())

    def titled(self, url):
        """True if a window showing `url` keeps its page title on the native window: the home's origin or a registered room's, never the
        Steward's own page (layout.py finds room windows by title)."""
        if self.allowed(url) is None:
            return False
        return not self.steward or popout_target(self.steward[0], url) is None

    def hotkey_label(self):
        return f"Hotkey: {self.hotkey_text}" if self.hotkey_ok else f"Hotkey {self.hotkey_text} unavailable"

    # -- on the tray's thread --
    def register_hotkey(self, tray_hwnd):
        """Registered on the tray's own thread: RegisterHotKey binds to the thread that created the window. A combo
        that is taken fails LOUD, in the tooltip, the menu and the log, never as a window that silently has none."""
        if self.hotkey:
            self.hotkey_ok = bool(u32.RegisterHotKey(W.HWND(tray_hwnd), HOTKEY_ID, self.hotkey[0] | MOD_NOREPEAT,
                                                     self.hotkey[1]))
        if not self.hotkey_ok:
            log.error("hotkey %s unavailable (taken, or not a hotkey)", self.hotkey_text)
            self.tray.title = f"{TITLE}: hotkey {self.hotkey_text} unavailable"
        self.tray.update_menu()
        self.tray_ready.set()

    def raise_(self):
        if not self.hwnd:
            return
        self.window.show()
        if u32.IsIconic(W.HWND(self.hwnd)):
            u32.ShowWindow(W.HWND(self.hwnd), SW_RESTORE)     # back to maximized if it was; pywebview's restore() un-maximizes
        u32.SetForegroundWindow(W.HWND(self.hwnd))

    def raise_and_open(self):
        """The tray's raise message (a second launch, a toast click): the frame comes forward, then any toast subject
        waiting for the page is delivered. On the tray's thread, so the window call is never WinRT's."""
        self.raise_()
        self.toast_opens.flush()

    def open_in_page(self, target):
        """Open a toast's subject, (room_id, kind, ident), in the main window. On that room's page: ask it (True once the page took
        it, False while `window.roomOpen` is not defined yet). On another page: navigate the window to the room ONCE (held, so
        nothing reaches the old page's roomOpen) and return False; the target's loaded event delivers it. A room that is no
        longer up, a navigation that failed, or a different room's page loaded in its place drops the click, logged. The args
        are JSON, never spliced text."""
        room_id, kind, ident = target
        self.room_origins()           # the cached room list, so room_of knows the rooms even before the first poll read it
        here = self.window.get_current_url()
        if room_id is None or self.room_of(here) == room_id:
            self._nav = None
            js = f"window.roomOpen ? (window.roomOpen({json.dumps(kind)}, {json.dumps(ident)}), true) : false"
            return self.window.evaluate_js(js) is True
        if self._nav is not None and self._nav[0] == target:
            if here == self._nav[1]:
                return False      # the old page again (its own load event): the navigation has not landed yet
            log.warning("toast click dropped: room %s was not the page loaded for it (%s)", room_id, here)
            self._nav = None
            return True
        origin = (self.rooms_up() or {}).get(room_id)
        if origin is None or self.allowed(origin) is None:
            log.warning("toast click dropped: room %s is not up", room_id)
            return True
        self._nav = (target, here)
        self.toast_opens.hold()
        try:
            self.window.load_url(origin)
        except Exception:     # noqa: BLE001 - a closing WebView2 rejects navigation
            log.warning("toast click dropped: room %s did not load", room_id, exc_info=True)
            self.toast_opens.release()
            self._nav = None
            return True
        return False

    def toast_clicked(self, tag):
        """WinRT's thread: queue the subject and post the raise message; the window is touched on the tray's thread."""
        self.toast_opens.click(tag)
        u32.PostMessageW(W.HWND(self.tray.hwnd), WM_FRAME_RAISE, 0, 0)

    def hide(self):
        self.save_geometry()
        self.window.hide()

    def quit(self):
        self.quitting = True
        self.save_geometry()
        with self.pop_lock:
            pops, self.popouts = list(self.popouts.values()), {}
        for w in pops:                            # a pop-out left open would keep the GUI loop, and the process, alive
            try:
                w.destroy()
            except Exception:     # noqa: BLE001 - one that is already closing; the main window still goes
                log.warning("pop-out not destroyed at quit", exc_info=True)
        self.window.destroy()

    def popout(self, url):
        """A page's ↗, or Restore's ask: open `url` as a frame window, or bring forward the one already showing it (the
        main window, for the frame's own url). -> True, or False when the url is not the room's own or MAX_POPOUTS are
        open (logged; nothing opens)."""
        import webview
        target = self.allowed(url)
        if target is None:
            log.warning("pop-out refused, not the room's or the Steward's origin: %r", url)
            return False
        if target == self.url:
            self.raise_()
            return True
        with self.pop_lock:
            if self.quitting:
                return False
            live = self.popouts.get(target)
            if live is None:
                if len(self.popouts) >= MAX_POPOUTS:
                    log.warning("pop-out refused, %d already open: %s", MAX_POPOUTS, target)
                    return False
                api = FrameApi(self)
                live = api._window = webview.create_window(TITLE, target, js_api=api, text_select=True)
                live.events.loaded += lambda: install(self, live)
                live.events.closed += lambda: self._forget(target, live)
                self.popouts[target] = live
                log.info("pop-out: %s", target)
                return True
        live.restore()
        live.show()
        if live.native is not None:
            u32.SetForegroundWindow(W.HWND(live.native.Handle.ToInt64()))
        return True

    def _forget(self, target, window):
        with self.pop_lock:
            if self.popouts.get(target) is window:
                del self.popouts[target]

    # -- on the tray's thread --
    def on_copydata(self, lparam):
        """WM_COPYDATA (G2): Restore asks for a room page. Copied out of the sender's memory and checked here, then
        queued; the opener thread opens it, never this WndProc. -> 1 queued, or 0 refused (logged; nothing else)."""
        try:
            cds = COPYDATASTRUCT.from_address(lparam)
            if cds.cbData > COPYDATA_MAX or (cds.cbData and not cds.lpData):
                raise ValueError(f"cbData {cds.cbData} is over {COPYDATA_MAX}, or has no data")
            self.opens.put_nowait(decode_open(cds.dwData, ctypes.string_at(cds.lpData, cds.cbData)))
            return 1
        except (ValueError, queue.Full) as e:
            log.warning("restore's open refused: %s", e or "the queue is full")
            return 0

    # -- the opener thread --
    def open_queued(self):
        while True:
            url = self.opens.get()
            try:
                self.popout(url)
            except Exception:     # noqa: BLE001 - one bad open is logged; the next still opens
                log.exception("restore's open failed: %r", url)

    def reclamp(self):
        """A monitor went away, or a resolution, scale or work area changed: pull a shown, non-maximized window back
        inside what is attached now. A maximized one Windows moves itself."""
        if not self.hwnd or not u32.IsWindowVisible(W.HWND(self.hwnd)):
            return
        mons = geometry.monitors()
        rect, maximized = geometry.read(self.hwnd, mons)
        if maximized:
            return
        now = geometry.window_rect(self.hwnd)
        fixed = geometry.clamp(now, [m["work"] for m in mons])
        if fixed != now:
            geometry.move_shown(self.hwnd, fixed)
            log.info("display change: moved %s -> %s", now, fixed)

    # -- the GUI thread (the form's own events) --
    def window_state(self):
        h = W.HWND(self.hwnd)
        return "minimized" if u32.IsIconic(h) else "maximized" if u32.IsZoomed(h) else "normal"

    def on_resize_end(self):
        """WM_EXITSIZEMOVE: a move or resize by hand has ended. Saved now, not only at Quit, so a frame that is killed or
        crashes comes back where it was left (oc _648: every kill tonight cost the owner their maximize)."""
        self.save_quietly()

    def on_size_changed(self):
        """WM_SIZE: a maximize or a restore is saved as it happens. A minimize is not: a minimized window reads as not
        maximized, so saving it would drop a maximized window's maximize."""
        before, self.win_state = self.win_state, self.window_state()
        if self.win_state != before and self.win_state != "minimized":
            self.save_quietly()

    def save_quietly(self):
        try:
            self.save_geometry()
        except Exception:     # noqa: BLE001 - raised inside a .NET event; logged, never taken out on the GUI loop
            log.exception("geometry not saved")

    # -- anywhere --
    def save_geometry(self):
        if not self.hwnd:
            return
        mons = geometry.monitors()
        rect, maximized = geometry.read(self.hwnd, mons)
        geometry.save(self.geo_path, geometry.remember(geometry.load(self.geo_path), mons, rect, maximized))

    def closing(self):
        """The window's close button hides it to the tray; Quit (tray) or a Windows shutdown actually closes it."""
        if self.quitting or u32.GetSystemMetrics(SM_SHUTTINGDOWN):
            self.quitting = True
            self.save_geometry()
            return True
        self.hide()
        return False

    # -- the GUI loop's worker thread --
    def started(self, window):
        _wait(lambda: window.native is not None, 10)
        self.hwnd = window.native.Handle.ToInt64()
        startup.record("gui_started", hwnd=self.hwnd)
        icon_file = pathlib.Path(__file__).resolve().parents[1] / "launcher" / "tsar.ico"
        if not icon_file.is_file():          # launcher/tsar.ico is built locally and never exported; a distro clone tracks this copy
            icon_file = icon_file.parents[1] / "distro" / "preview" / "tsar.ico"
        for kind, size in enumerate((16, 32)):
            icon = u32.LoadImageW(None, str(icon_file), IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if icon:
                self.window_icons.append(icon)
                u32.SendMessageW(W.HWND(self.hwnd), WM_SETICON, kind, W.LPARAM(icon))
            else:
                log.warning("window icon %spx unavailable from %s", size, icon_file)
        mons = geometry.monitors()
        rect, maximized = geometry.choose(geometry.load(self.geo_path), mons)
        geometry.place_hidden(self.hwnd, rect, mons)
        window.show()
        if maximized:
            window.maximize()
        self.win_state = self.window_state()
        startup.record("window_shown", hwnd=self.hwnd, visible=bool(u32.IsWindowVisible(W.HWND(self.hwnd))), state=self.win_state)
        window.native.ResizeEnd += lambda _s, _e: self.on_resize_end()
        window.native.SizeChanged += lambda _s, _e: self.on_size_changed()
        u32.SetForegroundWindow(W.HWND(self.hwnd))
        self.tray_ready.wait(10)
        instance = {"pid": os.getpid(), "created": own_creation_time(), "tray_hwnd": self.tray.hwnd, "window_hwnd": self.hwnd}
        try:
            from .broker import Broker
            self.broker = Broker(self)
            instance["broker"] = self.broker.start()
        except Exception:  # noqa: BLE001 - the frame still displays; broker calls fail closed and name the absence
            log.exception("frame broker unavailable")
        (self.state / "instance.json").write_text(json.dumps(instance), encoding="utf-8")
        log.info("up: %s at %s%s; %s", self.url, rect, " maximized" if maximized else "", self.hotkey_label())
        if self.check or self.smoke or "host" in self.quiet:      # no first-render watch runs: the window being up is this launch's end
            startup.finish("up_unwatched")
        if self.check:                                  # before the toasts: a toast click would navigate the traced window
            return self.run_check(window)
        if "host" in self.quiet:
            log.warning("TSAR_FRAME_QUIET: no toasts, first-render watch or recovery watch in this session")
        else:
            self.start_toasts()
        if self.waiting:
            startup.finish("waiting_page", url=self.url)         # a window on the waiting page: up, but not a rendered cockpit
        while self.waiting and not self.quitting:
            if daemon_up(self.url):
                window.load_url(self.url)
                self.waiting = False
                log.info("the room answered; loaded %s", self.url)
            else:
                time.sleep(2)
        if "host" not in self.quiet:
            threading.Thread(target=self.watch_first_render, args=(window,), daemon=True, name="frame-render").start()
            threading.Thread(target=self.watch_recovery, args=(window,), daemon=True, name="frame-recovery").start()
        try:
            profile_s = cpu_profile.seconds(os.environ)
        except ValueError as exc:                                   # refused by name; the frame runs without a capture
            log.error("no cpu profile: %s", exc)
            profile_s = None
        try:
            watch_input = cpu_profile.input_mode(os.environ)
        except ValueError as exc:                                   # refused by name; the capture runs as before
            log.error("no input observer: %s", exc)
            watch_input = False
        if profile_s:
            threading.Thread(target=self.capture_profile, args=(window, profile_s, watch_input), daemon=True, name="frame-profile").start()
        if self.smoke:
            self.run_smoke(window)

    def trace_check(self, window, url=None):
        """G97 (TSAR_FRAME_TRACE=check|load|inval): trace the idle waiting page for cpu_profile.TRACE_S seconds (check), or start the trace there, load `url`
        and trace cpu_profile.LOAD_S seconds (load), or load `url`, settle INVAL_SETTLE_S and trace INVAL_S seconds with invalidation tracking (inval). Each bucket is folded on arrival (cpu_profile.TraceCheck); <state>/trace_<mode>_<stamp>.json
        carries what answered, the main thread's busy time, long tasks, counts, threads. No raw event. Nothing else runs on the CDP
        between load_url and Tracing.end; that the page was the authenticated cockpit is the Desk's screenshot during the run."""
        inval = self.check == cpu_profile.INVAL
        mode = cpu_profile.INVAL if inval else "load" if url else "check"
        out = {"mode": mode, "start_answered": False, "end_answered": False, "complete": False}
        got, done = cpu_profile.TraceCheck(url or self.url), threading.Event()

        def on_data(_sender, args):
            try:
                got.add(args.ParameterObjectAsJson)
            except Exception as exc:  # noqa: BLE001 - counted by type; the rest of the run goes on
                got.error(exc)

        def attach():
            core = window.native.webview.CoreWebView2
            core.GetDevToolsProtocolEventReceiver("Tracing.dataCollected").DevToolsProtocolEventReceived += on_data
            core.GetDevToolsProtocolEventReceiver("Tracing.tracingComplete").DevToolsProtocolEventReceived += lambda _s, _a: done.set()
        try:
            from System import Action
            if url and not daemon_up(url):
                raise ConnectionError(url)
            time.sleep(3)                                             # the waiting page is up and quiet
            window.native.Invoke(Action(attach))
            if inval:                                                 # =inval: load first, settle, then trace the page as it idles
                window.load_url(url)
                time.sleep(cpu_profile.INVAL_SETTLE_S)
            cdp(window, "Tracing.start", json.dumps({"categories": cpu_profile.INVAL_CATEGORIES if inval else cpu_profile.TRACE_CATEGORIES,
                                                     "transferMode": "ReportEvents"}))
            out["start_answered"] = True
            if url and not inval:
                window.load_url(url)
            time.sleep(cpu_profile.INVAL_S if inval else cpu_profile.LOAD_S if url else cpu_profile.TRACE_S)
            cdp(window, "Tracing.end")
            out["end_answered"] = True
            out["complete"] = done.wait(30)
        except Exception as exc:  # noqa: BLE001 - named by type; a diagnostic never takes the window down
            out["error"] = type(exc).__name__
        out.update(got.report(bool(out["start_answered"] and out["end_answered"] and out["complete"] and "error" not in out)))
        path = self.state / f"trace_{mode}_{time.strftime('%Y%m%d_%H%M%S')}.json"
        path.write_text(json.dumps(out, indent=1), encoding="utf-8")
        log.info("trace %s written: %s (%d events)", mode, path.name, got.kept)

    def run_bisect(self, window, url):
        """G97 (TSAR_FRAME_TRACE=bisect): load `url`, settle, run cpu_profile.BISECT_JS once in the page and write the checked answer to
        <state>/bisect_<stamp>.json. Page-local (every change restored in the script's finally), read-only; a failure is recorded by type."""
        out = {"mode": cpu_profile.BISECT, "complete": False}
        try:
            if not daemon_up(url):
                raise ConnectionError(url)
            time.sleep(3)
            window.load_url(url)
            time.sleep(cpu_profile.INVAL_SETTLE_S)
            answer = json.loads(cdp(window, "Runtime.evaluate", json.dumps({"expression": cpu_profile.BISECT_JS, "returnByValue": True})))
            out.update(cpu_profile.bisect_report(answer["result"]["value"]))
            out["complete"] = "error" not in out
        except Exception as exc:  # noqa: BLE001 - named by type; a diagnostic never takes the window down
            out["error"] = type(exc).__name__
        path = self.state / f"bisect_{time.strftime('%Y%m%d_%H%M%S')}.json"
        path.write_text(json.dumps(out, indent=1), encoding="utf-8")
        log.info("bisect written: %s", path.name)

    def run_check(self, window):
        """=check, =load, =inval or =bisect is a run of its own, never a session: trace, then close the frame, on success or failure. =check never
        navigates; the others navigate once, to the Steward room's page; the Desk starts the normal frame afterward."""
        try:
            if self.check == cpu_profile.BISECT:
                self.run_bisect(window, f"http://127.0.0.1:{self.steward_port}/")
            else:
                self.trace_check(window, f"http://127.0.0.1:{self.steward_port}/" if self.check in (cpu_profile.LOAD, cpu_profile.INVAL) else None)
        finally:
            self.quit()

    def capture_profile(self, window, secs, watch_input=False):
        """G97, opt-in (TSAR_FRAME_TRACE): once the page has loaded and settled, profile the window's own renderer for `secs`, then write
        per-function self-time and the page's fetch timings to <state>/profile_<stamp>.json. Nothing else is kept; see frame/profile.py.
        `watch_input` (TSAR_FRAME_INPUT=1): one unpaused half of the whole `secs`, with the page-local Event Timing / Long Tasks observer."""
        try:
            _wait(lambda: not self.waiting and getattr(self, "page", None), 120)
            time.sleep(PROFILE_SETTLE_S)
            cdp(window, "Profiler.enable")
            cdp(window, "Performance.enable")
            log.info("cpu profile started for %s s on %s", secs, cpu_profile.clean_url(self.page))
            half = secs if watch_input else max(secs // 2, 1)

            def evaluate(expression):
                answer = json.loads(cdp(window, "Runtime.evaluate", json.dumps({"expression": expression, "returnByValue": True})))
                return answer["result"]["value"]
            wall_start, observer_error = time.strftime("%H:%M:%S"), None
            if watch_input:
                try:
                    evaluate(cpu_profile.OBSERVER_JS)
                except Exception as exc:  # noqa: BLE001 - reported by type in the file; the profile still runs
                    observer_error = f"install: {type(exc).__name__}"

            def one_half(name):
                before = json.loads(cdp(window, "Performance.getMetrics"))
                cdp(window, "Profiler.start")
                time.sleep(half)
                stopped = json.loads(cdp(window, "Profiler.stop"))
                after = json.loads(cdp(window, "Performance.getMetrics"))
                return {"half": name, "seconds": half, "profile": cpu_profile.self_time(stopped["profile"]),
                        "per_second": cpu_profile.metric_rates(before, after, half),
                        "animations": cpu_profile.animation_counts(json.loads(evaluate(cpu_profile.ANIMATIONS_JS)))}
            halves = [one_half("normal")]
            if not watch_input:
                paused = evaluate(cpu_profile.PAUSE_JS)      # the second half runs with every animation paused: an A/B for what animation costs
                halves.append(one_half("paused") | {"paused_count": int(paused)})
            out = {"seconds": half * len(halves), "page": cpu_profile.clean_url(self.page), "halves": halves,
                   "fetches": cpu_profile.fetch_rows(json.loads(evaluate(cpu_profile.FETCHES_JS)))}
            if watch_input:
                try:
                    out["input"] = cpu_profile.input_report(json.loads(evaluate(cpu_profile.READ_JS)))
                except Exception as exc:  # noqa: BLE001 - a bad readback is named by type, never the page's words
                    out["input"] = {"error": f"read: {type(exc).__name__}"}
                if observer_error:
                    out["input"]["error_install"] = observer_error
                out["input"]["wall_clock"] = {"start": wall_start, "end": time.strftime("%H:%M:%S")}
            path = self.state / f"profile_{time.strftime('%Y%m%d_%H%M%S')}.json"
            path.write_text(json.dumps(out, indent=1), encoding="utf-8")
            log.info("cpu profile written: %s (%d halves, %s ms sampled)", path.name, len(halves), sum(h["profile"]["total_ms"] for h in halves))
        except Exception:  # noqa: BLE001 - a diagnostic never takes the window down
            log.exception("cpu profile failed")

    def loaded(self):
        """Every page load, the waiting page and each reload included: F5 and Ctrl+R reload it, a ↗ opens a frame
        window, and a room page's title is the window's."""
        startup.record("page_loaded", waiting=self.waiting)
        install(self, self.window)
        self.remember_page(self.window)
        self.toast_opens.ready()          # P14: a toast clicked before the page was up is delivered now

    def remember_page(self, window):
        """The window's last VALIDATED page (an allowed origin, never a native error page): what a recovery reloads, so a window the
        user switched to another room is never pulled back to the start room (P21-67 B). A registered room's page is also the
        next launch's start (lastroom.json)."""
        try:
            current = window.get_current_url()
            if self.allowed(current) is None:
                return
            self.page = current
            if self.walk:
                return                      # a walk never reads the registry, so it records no last room
            from room import registry
            room_id = registered_room(current, registry.load())
            if room_id and room_id != self.last_room:
                (self.state / "lastroom.json").write_text(json.dumps({"room": room_id}), encoding="utf-8")
                self.last_room = room_id
        except Exception:     # noqa: BLE001 - as install(): a failed look never costs the page its keys
            log.warning("last page not remembered on this load", exc_info=True)

    def watch_first_render(self, window):
        """The page is one inline module with ~13 imports. If the daemon refuses one (a full listen backlog, or a restart
        in the middle of the load), none of its JS runs and #conn keeps the markup's own "connecting…" for good. So: if it
        still reads exactly that RENDER_WAIT_S after load, reload, at most RENDER_TRIES times, each logged. Any other text,
        or no #conn at all (the waiting page), is left alone. Reloads and failed looks are counted apart (cxv _027 F1): a
        look that fails mid-navigation is tried again next round and never spends a reload."""
        reloads = failed_looks = 0
        while not self.stop.wait(RENDER_WAIT_S):
            try:
                text = window.evaluate_js(PAGE_MARK_JS)
            except Exception as e:     # noqa: BLE001 - mid-navigation; look again next round
                failed_looks += 1
                if failed_looks > RENDER_TRIES:
                    log.error("could not read the page %d times (%s); leaving it", failed_looks, e)
                    return
                continue
            if text != UNRENDERED:
                if isinstance(text, str) and text.strip():
                    self.rendered.set()      # only the main cockpit's real first render arms recovery
                    log.info("cockpit rendered; recovery armed")
                    startup.finish("rendered", mark=text.strip()[:40])
                if reloads:
                    log.info("page rendered after %d reload(s)", reloads)
                return
            if reloads >= RENDER_TRIES:
                log.error("page still unrendered after %d reloads; leaving it", reloads)
                return
            reloads += 1
            log.warning("page unrendered %ss after load (#conn %r): reload %d of %d", RENDER_WAIT_S, text, reloads,
                        RENDER_TRIES)
            # From inside the page: load_url() to the URL already loaded sets WebView2's Source to the same value,
            # which navigates nowhere. The page context still runs a script when its module graph failed.
            window.run_js("location.reload()")

    def watch_recovery(self, window):
        """After the main cockpit rendered once, rescue a native error page when the daemon answers again.
        A missing #conn must persist; one navigation is allowed per missing-document episode."""
        while not self.stop.wait(RECOVER_POLL_S) and not self.rendered.is_set():
            pass
        missing_since = None
        attempted = False
        while self.rendered.is_set() and not self.stop.wait(RECOVER_POLL_S):
            try:
                text = window.evaluate_js(PAGE_MARK_JS)
            except Exception:  # noqa: BLE001 - WebView2 can reject a look mid-navigation
                text = None
            if isinstance(text, str) and text.strip() and text != UNRENDERED:
                if attempted:
                    log.info("cockpit recovered after navigation")
                missing_since, attempted = None, False
                continue
            if missing_since is None:
                missing_since = time.monotonic()
                log.info("cockpit document missing after render; waiting for the room")
            home = self.page or self.url          # the last validated page, even when the document now shown is an error page
            if attempted or time.monotonic() - missing_since < RECOVER_MISSING_S or not daemon_up(home):
                continue
            attempted = True
            # Assign a different Source: WebView2 may ignore load_url() for the URL it already shows.
            parts = urllib.parse.urlsplit(home)
            query = parts.query + ("&" if parts.query else "") + f"_frame_recover={time.monotonic_ns()}"
            target = urllib.parse.urlunsplit(parts._replace(query=query))
            try:
                window.load_url(target)
                log.warning("cockpit document missing after render; loaded %s", target)
            except Exception:  # noqa: BLE001 - a closing WebView2 rejects navigation
                log.warning("cockpit recovery navigation failed", exc_info=True)

    def run_smoke(self, window):
        """--smoke: the §14.2 probe's readbacks against THIS window, then Quit. Exit code 0 only if every one passes."""
        c = self.checks
        c["page_loaded"] = _wait(lambda: not self.waiting and window.evaluate_js("document.readyState") == "complete", 20)
        c["webview2"] = "Edg/" in (window.evaluate_js("navigator.userAgent") or "")
        c["tray_up"] = (tray_rect_hresult(self.tray.hwnd, self.tray_uid) == 0
                        and tray_rect_hresult(self.tray.hwnd, self.tray_uid + 999) != 0)
        c["hotkey_registered"] = self.hotkey_ok
        import webview
        pop = urllib.parse.urljoin(self.url, "/web/chair.html?chair=smoke&fixtures=1")
        c["popout_opens_a_frame_window"] = self.popout(pop) and _wait(lambda: len(webview.windows) == 2, 15)
        c["popout_refuses_another_origin"] = self.popout("https://example.com/") is False and len(webview.windows) == 2
        live = self.popouts.get(pop)
        c["popout_titled_for_layout"] = live is not None and _wait(lambda: native_text(live, u32.GetClassNameW).startswith(
            FRAME_CLASS) and native_text(live, u32.GetWindowTextW).endswith(" · Shoulder-surf · The Rust Room"), 15)
        ask = urllib.parse.urljoin(self.url, "/web/chair.html?chair=smoke2&fixtures=1")
        c["copydata_opens_a_frame_window"] = (send_copydata(self.tray.hwnd, ask) == 1
                                              and _wait(lambda: ask in self.popouts and len(webview.windows) == 3, 15))
        self.hide()
        c["hidden_to_tray"] = _wait(lambda: not u32.IsWindowVisible(W.HWND(self.hwnd)), 5)
        c["geometry_saved"] = self.geo_path.exists()
        send_keys(*self.hotkey) if self.hotkey else None
        c["hotkey_raises_and_focuses"] = _wait(lambda: u32.IsWindowVisible(W.HWND(self.hwnd))
                                               and u32.GetForegroundWindow() == self.hwnd, 5)
        self.quit()

    def run(self):
        import webview
        self.check = cpu_profile.check_mode(os.environ)
        try:
            self.quiet = cpu_profile.quiet_mode(os.environ)
        except ValueError as exc:                                   # refused by name; the frame runs as normal
            log.error("no quiet mode: %s", exc)
        self.waiting = self.check or not daemon_up(self.url)
        # text_select: pywebview's default False injects body {user-select: none}, so nothing selects (owner room:52375).
        self.window = webview.create_window(TITLE, url=None if self.waiting else self.url,
                                            html=WAITING.format(url=self.url) if self.waiting else None, hidden=True,
                                            js_api=self.api, text_select=True)
        self.api._window = self.window
        self.window.events.closing += self.closing
        self.window.events.loaded += self.loaded
        startup.record("window_created", waiting=bool(self.waiting))
        tray_thread = threading.Thread(target=lambda: self.tray.run(setup=self._tray_setup), daemon=True)
        tray_thread.start()
        threading.Thread(target=self.open_queued, daemon=True, name="frame-opens").start()     # dies with the process
        startup.record("gui_starting")
        webview.start(self.started, self.window, gui="edgechromium", private_mode=False,
                      storage_path=str(self.state / "webview"))
        for icon in self.window_icons:
            u32.DestroyIcon(icon)
        # The GUI loop has returned: the window is gone. Stop the toasts, take the tray down and prove it went.
        self.stop.set()
        if self.broker is not None:
            self.broker.close()
        tray_hwnd = self.tray.hwnd
        self.tray.stop()
        tray_thread.join(5)
        self.checks["tray_gone"] = tray_rect_hresult(tray_hwnd, self.tray_uid) != 0 and not tray_thread.is_alive()
        try:
            inst = json.loads((self.state / "instance.json").read_text(encoding="utf-8"))
            if inst.get("pid") == os.getpid():
                (self.state / "instance.json").unlink()
        except (OSError, ValueError):
            pass
        log.info("down: %s", json.dumps(self.checks) if self.smoke else "quit")
        if not self.smoke:
            return 0
        print(json.dumps(self.checks, indent=2))
        (self.state / "smoke.json").write_text(json.dumps(self.checks, indent=2), encoding="utf-8")
        return 0 if all(self.checks.get(k) is True for k in SMOKE_CHECKS) else 1

    def _tray_setup(self, icon):
        icon.visible = True
        u32.PostMessageW(W.HWND(icon.hwnd), WM_FRAME_INIT, 0, 0)

    def start_toasts(self):
        """Slice 2: a new Desk ask or a phase passing toasts, and a click raises the frame through the tray's raise
        message, so every raise is still one path on one thread. A toast failure never takes the window down with it."""
        if self.walk:                       # the icon file and the AUMID registration are the normal frame's
            log.info("walk: no toasts")
            return
        try:
            # a fixed path: a test's throwaway state dir must not own the registry's icon
            icon = pathlib.Path(os.environ["LOCALAPPDATA"]) / "tsar" / "frame" / "icon.png"
            icon.parent.mkdir(parents=True, exist_ok=True)
            _glyph().save(icon)
            toasts.register_aumid(icon)
            self.poller = toasts.Poller(self.rooms_up, self.state, self.toast_clicked, self.stop, self.named_room)
            self.poller.start()
        except Exception:     # noqa: BLE001 - logged loud; the frame without toasts is still the frame
            log.exception("toasts unavailable")


def native_text(window, getter):
    """A pywebview window's native class name or title, off the OS (u32.GetClassNameW / GetWindowTextW), for --smoke."""
    if window.native is None:
        return ""
    buf = ctypes.create_unicode_buffer(512)
    getter(W.HWND(window.native.Handle.ToInt64()), buf, 512)
    return buf.value


def send_copydata(hwnd, url):
    """Restore's ask as room/layout.py sends it, for --smoke. -> what the tray's WndProc returned (1 queued)."""
    raw = json.dumps({"url": url}).encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    cds = COPYDATASTRUCT(COPYDATA_MAGIC, len(raw), ctypes.cast(buf, ctypes.c_void_p))
    return u32.SendMessageW(W.HWND(hwnd), WM_COPYDATA, 0, ctypes.byref(cds))


def send_keys(mods, vk):
    """Synthesizes the hotkey, for --smoke. Modifiers down, key down/up, modifiers up."""
    class KI(ctypes.Structure):
        _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("ki", KI), ("pad", ctypes.c_byte * 32)]
        _fields_ = [("type", W.DWORD), ("u", _U)]
    mod_vks = [vk_ for bit, vk_ in ((0x2, 0x11), (0x1, 0x12), (0x4, 0x10), (0x8, 0x5B)) if mods & bit]
    seq = [(m, 0) for m in mod_vks] + [(vk, 0), (vk, 2)] + [(m, 2) for m in reversed(mod_vks)]
    arr = (INPUT * len(seq))()
    for i, (key, flags) in enumerate(seq):
        arr[i].type = 1
        arr[i].u.ki = KI(key, 0, flags, 0, 0)
    return u32.SendInput(len(seq), arr, ctypes.sizeof(INPUT))


def main(argv):
    port = os.environ.get("ROOM_PORT", "8787")     # the daemon's own override (room/config.py PORT)
    ap = argparse.ArgumentParser(prog="python -m frame", description=__doc__.split("\n")[0])
    ap.add_argument("--room", default="tsar", help="the room whose toasts toasted.json recorded before keys carried a room id")
    ap.add_argument("--url", help="override the selected room's URL for tests")
    ap.add_argument("--hotkey", default="Ctrl+Alt+R")
    ap.add_argument("--state-dir", help="override this room's frame state folder for tests")
    ap.add_argument("--smoke", action="store_true", help="run the lifecycle readbacks, then quit; exit 0 = all passed")
    ap.add_argument("--walk", action="store_true", help="a second frame for a staged walk, beside the normal one: only --url, "
                    "no Steward, registry or toasts, its own tray and taskbar identity; needs --url and --state-dir")
    args = ap.parse_args(argv)
    if args.walk:
        if not (args.url and args.state_dir):
            ap.error("--walk needs an explicit --url and --state-dir")
        if cpu_profile.check_mode(os.environ) in (cpu_profile.LOAD, cpu_profile.INVAL, cpu_profile.BISECT):
            ap.error(f"--walk refuses {cpu_profile.ENV}=load|inval|bisect: those runs navigate to the Steward")
    state = startup.state_dir(argv)          # the one resolution, shared with the launch record that runs before this module
    state.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=state / "frame.log", level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(process)d %(name)s %(levelname)s %(message)s")
    startup.record("main_begin", state=str(state), walk=args.walk)
    if args.url is None:        # P21-67 A: the window opens on a running room, else the Steward's empty console; the named room is for toasts
        from room import registry, switchboard_port
        try:
            rows = registry.load()
        except registry.RegistryError as exc:
            log.error("registry unreadable, starting on the empty console: %s", exc)
            rows = {}
        args.url = pick_home(rows, read_last_room(state), switchboard_port.PORT)
    startup.record("home_picked", url=args.url)
    shell32.SetCurrentProcessExplicitAppUserModelID(shell_identity(state, args.walk)[0])    # its own taskbar identity, and the toasts' sender
    mutex = claim_instance(state)
    if mutex is None:
        startup.finish("second_instance")
        return 0
    startup.record("mutex_claimed")
    return Frame(args, state).run()
