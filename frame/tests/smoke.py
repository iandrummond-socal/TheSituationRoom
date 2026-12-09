"""The frame on this box, for real: cxv's F2 list for slice 1, as readbacks from the OS. Throwaway state dirs, a hotkey
the owner does not use, and the fixtures page, so nothing here touches their frame, their geometry or the live daemon's writes.

    frame\\.venv\\Scripts\\python frame\\tests\\smoke.py        exit 0 = every check passed

1. `python -m frame --smoke`, twice: load, WebView2, tray with the window up, hide to tray, the hotkey raises and
   focuses, geometry saved, tray gone after Quit. Python's own exit code, each run.
2. A second launch raises the running frame (minimized -> shown and foreground) and exits; one frame remains.
3. Geometry: moved onto a non-primary monitor, quit, relaunched -> the same rect. Pushed off-screen then a
   WM_DISPLAYCHANGE -> pulled back inside a work area. Saved far off every monitor -> relaunched inside one.
4. Toasts, against a stub daemon: what is open at first run is recorded not toasted; a new Desk ask and a phase passing
   toast (read back from the OS notification history); asks that arrived while closed are one summary; the AUMID is
   registered. A click is attempted through UI Automation and reported as INFO: the shell's toast banner is not in the
   UIA tree on this box (2026-09-23), so the click is the owner's test, not a gate here.
5. The render watchdog: a page whose module import is dropped on first load is reloaded by the frame into 'live'.
6. Recovery: a rendered page loses its stub, reaches the browser error page, then returns live when the stub returns.
   Use --recovery-only to run just that focused case."""
import ctypes
import ctypes.wintypes as W
import http.server
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import winreg

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))    # physical pixels, like the frame
REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from frame import geometry, host, toasts  # noqa: E402
from frame.host import TRAY_UID, WM_FRAME_QUIT, tray_rect_hresult  # noqa: E402

u32 = ctypes.windll.user32
u32.GetForegroundWindow.restype = W.HWND
HOTKEY = "Ctrl+Alt+Shift+F12"
URL = "http://127.0.0.1:8787/?fixtures=1"
WM_DISPLAYCHANGE, SW_MINIMIZE, SW_MAXIMIZE = 0x007E, 6, 3
results = []


def check(name, ok, got=None):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" :: {got}" if got is not None else ""), flush=True)  # noqa: T201


def wait(pred, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.2)
    return bool(pred())


def frame(state, *extra):
    return subprocess.Popen([sys.executable, "-m", "frame", "--state-dir", str(state), "--hotkey", HOTKEY,
                             "--url", URL, *extra], cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def instance(state, seconds=30):
    p = state / "instance.json"
    wait(p.exists, seconds)
    time.sleep(1.0)       # the window has shown and placed itself before instance.json is written; let it settle
    return json.loads(p.read_text(encoding="utf-8"))


def quit_frame(proc, inst):
    u32.PostMessageW(W.HWND(inst["tray_hwnd"]), WM_FRAME_QUIT, 0, 0)
    return proc.wait(20)


def inside_some_work_area(rect):
    return any(w[0] <= rect[0] and w[1] <= rect[1] and rect[2] <= w[2] and rect[3] <= w[3]
               for w in (m["work"] for m in geometry.monitors()))


class StubRoom(http.server.ThreadingHTTPServer):
    """A daemon that serves only what the toasts read: GET /api/state's desk and GET /api/phases' passed, set by the test."""

    def __init__(self):
        self.desk, self.passed = [], []
        room = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                body = (json.dumps({"desk": room.desk}) if path == "/api/state" else
                        json.dumps({"passed": room.passed}) if path == "/api/phases" else
                        "<!doctype html><title>stub room</title><body>stub room</body>")
                self.send_response(200)
                self.send_header("Content-Type", "application/json" if path.startswith("/api/") else "text/html")
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *a):
                pass
        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()


def toast_history():
    """{tag: text} for every toast under the frame's AUMID still in the notification history (the OS's record)."""
    from winrt.windows.ui.notifications import ToastNotificationManager
    return {n.tag: n.content.get_xml() for n in ToastNotificationManager.history.get_history_with_id(toasts.AUMID)}


CLICK_TOAST = r'''
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$A=[System.Windows.Automation.AutomationElement]; $S=[System.Windows.Automation.TreeScope]
$end=(Get-Date).AddSeconds(8)
while((Get-Date) -lt $end){
  foreach($w in $A::RootElement.FindAll($S::Children,[System.Windows.Automation.Condition]::TrueCondition)){
    if($w.Current.Name -ne "New notification"){continue}
    foreach($e in $w.FindAll($S::Descendants,[System.Windows.Automation.Condition]::TrueCondition)){
      if($e.Current.Name -like "*__TITLE__*"){
        $p=$null; if($e.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$p)){$p.Invoke();"invoked";exit}
      }
    }
  }
  Start-Sleep -Milliseconds 250
}
"not found"
'''


def toast_checks(tmp):
    """Slice 2: a new Desk ask and a phase passing toast, what was already open does not, what arrived while closed is one
    summary, and a click raises the frame. Tags carry a per-run nonce so history from other runs cannot satisfy a check."""
    nonce = f"smoke{os.getpid()}"
    ask = lambda n, frm="oc": {"id": f"{nonce}:{n}", "from": frm, "file": f"f{n}.md", "open": 1,   # noqa: E731
                               "items": [{"tag": "A1", "text": f"smoke ask {n}", "state": "open"}]}
    tag = lambda n: f"desk:{nonce}:{n}"[-64:]     # noqa: E731
    stub = StubRoom()
    stub.desk, stub.passed = [ask(1)], [{"phase": f"{nonce}p1"}]
    url = f"http://127.0.0.1:{stub.server_address[1]}/"
    state = tmp / "toasts"
    f = frame(state, "--url", url)
    inst = instance(state)
    check("first poll records what is already open (toasted.json written)", wait((state / "toasted.json").exists, 15))
    check("and toasts none of it", tag(1) not in toast_history())

    u32.ShowWindow(W.HWND(inst["window_hwnd"]), SW_MINIMIZE)
    stub.desk = [ask(1), ask(2, "cc1")]
    check("a new Desk ask toasts, in the OS history under tsar.frame",
          wait(lambda: tag(2) in toast_history(), 15), sorted(t for t in toast_history() if nonce in t))
    check("with who asks and the item", "cc1 asks · 1 item" in toast_history().get(tag(2), "")
          and "smoke ask 2" in toast_history().get(tag(2), ""))
    clicked = subprocess.run(["powershell", "-NoProfile", "-Command", CLICK_TOAST.replace("__TITLE__", "cc1 asks")],
                             capture_output=True, text=True).stdout.strip()
    raised = wait(lambda: not u32.IsIconic(W.HWND(inst["window_hwnd"]))
                  and u32.GetForegroundWindow() == inst["window_hwnd"], 5)
    print(f"INFO toast click by UIA: {clicked}; frame raised and foreground: {raised}", flush=True)  # noqa: T201
    if clicked == "invoked":
        check("clicking the toast raises the frame to the foreground", raised)

    stub.passed = [{"phase": f"{nonce}p1"}, {"phase": f"{nonce}p2", "by": "oc", "at_et": "now"}]
    check("a phase passing toasts", wait(lambda: f"phase:{nonce}p2" in toast_history(), 15))
    check("quits clean", quit_frame(f, inst) == 0)

    from winrt.windows.ui.notifications import ToastNotificationManager
    ToastNotificationManager.history.remove_grouped_tag_with_id("desk:summary", "desk", toasts.AUMID)   # no stale one
    stub.desk = [ask(1), ask(2, "cc1"), ask(3, "cc2"), ask(4, "oc")]
    g = frame(state, "--url", url)
    inst = instance(state)
    check("asks that arrived while closed: ONE summary, not one each",
          wait(lambda: "desk:summary" in toast_history(), 15)
          and tag(3) not in toast_history() and tag(4) not in toast_history(),
          sorted(t for t in toast_history() if nonce in t or t == "desk:summary"))
    quit_frame(g, inst)

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, toasts.AUMID_KEY) as k:
        name, icon = winreg.QueryValueEx(k, "DisplayName")[0], winreg.QueryValueEx(k, "IconUri")[0]
    check("AUMID registered: DisplayName 'The Rust Room', icon on disk", name == "The Rust Room" and pathlib.Path(icon).exists(),
          {"DisplayName": name, "IconUri": icon})

    from winrt.windows.ui.notifications import ToastNotificationManager
    for t, grp in [(tag(2), "desk"), (f"phase:{nonce}p2", "phase"), ("desk:summary", "desk")]:
        ToastNotificationManager.history.remove_grouped_tag_with_id(t, grp, toasts.AUMID)
    stub.shutdown()


def lifecycle(tmp):
    """1. `--smoke` twice: Python's own exit code, each run."""
    for run in (1, 2):
        p = frame(tmp / f"smoke{run}", "--smoke")
        out, _ = p.communicate(timeout=120)
        checks = json.loads(out[out.index("{"):]) if "{" in out else {}
        check(f"--smoke run {run}: python exit 0", p.returncode == 0, {"rc": p.returncode, **checks})


def single_instance(tmp):
    """2. A second launch raises the running one."""
    state = tmp / "single"
    a = frame(state)
    inst = instance(state)
    win = inst["window_hwnd"]
    u32.ShowWindow(W.HWND(win), SW_MINIMIZE)
    wait(lambda: u32.IsIconic(W.HWND(win)), 5)
    b = frame(state)
    check("second launch exits 0 quickly", b.wait(20) == 0, b.returncode)
    check("the running frame came forward: restored, shown, foreground",
          wait(lambda: not u32.IsIconic(W.HWND(win)) and u32.IsWindowVisible(W.HWND(win))
               and u32.GetForegroundWindow() == win, 5),
          {"iconic": bool(u32.IsIconic(W.HWND(win))), "fg_is_frame": u32.GetForegroundWindow() == win})
    check("still exactly one frame (the first) running", a.poll() is None and b.poll() is not None)
    tray = inst["tray_hwnd"]
    check("Quit via the tray's message: exit 0", quit_frame(a, inst) == 0, a.returncode)
    check("tray icon gone after Quit (shell's GetRect fails)", tray_rect_hresult(tray, TRAY_UID) != 0)


def geometry_checks(tmp):
    """3. Restore the same rect; re-clamp on WM_DISPLAYCHANGE; a save off every monitor lands inside one."""
    state = tmp / "geo"
    mons = geometry.monitors()
    target_mon = next((m for m in mons if not m["primary"]), mons[0])
    w = target_mon["work"]
    tw, th = min(1000, w[2] - w[0] - 200), min(700, w[3] - w[1] - 200)     # wholly inside, or restore clamps it
    target = (w[0] + 100, w[1] + 100, w[0] + 100 + tw, w[1] + 100 + th)
    c = frame(state)
    inst = instance(state)
    geometry.move_shown(inst["window_hwnd"], target)
    wait(lambda: geometry.window_rect(inst["window_hwnd"]) == target, 5)
    check(f"moved onto {target_mon['device']}", geometry.window_rect(inst["window_hwnd"]) == target,
          geometry.window_rect(inst["window_hwnd"]))
    check("quit saves it", quit_frame(c, inst) == 0
          and geometry.load(state / "geometry.json").get("last", {}).get("rect") == list(target),
          geometry.load(state / "geometry.json").get("last"))
    d = frame(state)
    inst = instance(state)
    got = geometry.window_rect(inst["window_hwnd"])
    check("relaunch restores the same rect, physical pixels", got == target, {"want": target, "got": got})

    right = max(m["rect"][2] for m in mons)
    geometry.move_shown(inst["window_hwnd"], (right - 200, 100, right + 800, 800))
    u32.SendMessageW(W.HWND(inst["tray_hwnd"]), WM_DISPLAYCHANGE, 0, 0)
    check("off-screen + WM_DISPLAYCHANGE: pulled back inside a work area",
          wait(lambda: inside_some_work_area(geometry.window_rect(inst["window_hwnd"])), 5),
          geometry.window_rect(inst["window_hwnd"]))
    quit_frame(d, inst)

    saved = geometry.load(state / "geometry.json")
    saved["sets"][geometry.key_of(mons)] = saved["last"] = {"rect": [-50000, -50000, -49000, -49300],
                                                           "maximized": False}
    geometry.save(state / "geometry.json", saved)
    e = frame(state)
    inst = instance(state)
    got = geometry.window_rect(inst["window_hwnd"])
    check("saved far off every monitor: relaunch lands inside a work area", inside_some_work_area(got), got)
    check("and quits clean", quit_frame(e, inst) == 0, e.returncode)

    # oc _648: a maximize is saved as it happens, so a KILLED frame (no Quit, no save at exit) still comes back maximized
    saved_max = lambda: geometry.load(state / "geometry.json").get("last", {}).get("maximized")  # noqa: E731
    f = frame(state)
    inst = instance(state)
    u32.ShowWindow(W.HWND(inst["window_hwnd"]), SW_MAXIMIZE)
    check("a maximize is saved while the frame runs", wait(lambda: saved_max() is True, 5), saved_max())
    u32.ShowWindow(W.HWND(inst["window_hwnd"]), SW_MINIMIZE)
    wait(lambda: u32.IsIconic(W.HWND(inst["window_hwnd"])), 5)
    time.sleep(0.5)
    check("a minimize does not drop it", saved_max() is True, saved_max())
    f.kill()
    f.wait(20)
    (state / "instance.json").unlink(missing_ok=True)     # a killed frame never removes its own
    g = frame(state)
    inst = instance(state)
    check("killed, relaunched: back maximized", wait(lambda: u32.IsZoomed(W.HWND(inst["window_hwnd"])), 5),
          bool(u32.IsZoomed(W.HWND(inst["window_hwnd"]))))
    check("and quits clean", quit_frame(g, inst) == 0, g.returncode)


def render_watchdog(tmp):
    """5. The page's one module import is dropped unanswered for as long as the FIRST load lasts (what a refused connect
    does to the real page; Chromium retries a dropped request itself, so every try on that load is dropped): it must sit
    on the markup's 'connecting…', and only the frame's watchdog reloading the page can bring it to 'live'."""
    served = {"module": 0, "dropped": 0, "index": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/m.js"):
                if served["index"] < 2:                   # still the first load: no status line, no body
                    served["dropped"] += 1
                    self.close_connection = True
                    return
                served["module"] += 1
                body, ctype = b"document.getElementById('conn').textContent = 'live';", "text/javascript"
            else:
                # the page's own loads only: the frame's daemon_up() probe also GETs "/", with Python's urllib
                served["index"] += self.path == "/" and "Python-urllib" not in (self.headers.get("User-Agent") or "")
                body = (b'<!doctype html><title>stub</title><span id="conn">' + host.UNRENDERED.encode()
                        + b'</span><script type="module">import "/m.js";</script>')
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state = tmp / "render"
    f = frame(state, "--url", f"http://127.0.0.1:{srv.server_address[1]}/")
    inst = instance(state)
    log = lambda: (state / "frame.log").read_text(encoding="utf-8")     # noqa: E731
    check("a dropped module import: the watchdog reloads it", wait(lambda: "reload 1 of" in log(), host.RENDER_WAIT_S + 10))
    check("and the reloaded page renders", wait(lambda: "page rendered after 1 reload" in log(), host.RENDER_WAIT_S + 10),
          [ln for ln in log().splitlines() if "render" in ln or "reload" in ln][-3:])
    check("dropped on the first load, served after the reload", served["dropped"] >= 1 and served["module"] >= 1
          and served["index"] == 2, served)
    check("quits clean", quit_frame(f, inst) == 0)
    srv.shutdown()


def recovery_watchdog(tmp):
    """The main window returns from WebView2's error page without restarting the frame."""
    served = {"paths": []}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/health"):
                body = b"ok"
            else:
                served["paths"].append(self.path)
                body = (b'<!doctype html><title>recovery stub</title><span id="conn">live</span>'
                        b'<script>setInterval(() => fetch("/health").catch(() => {'
                        b'if (!window.failed) { window.failed = true; location.href = "/offline"; }}), 300)</script>')
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    def start(port):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    srv = start(0)
    port = srv.server_address[1]
    state = tmp / "recovery"
    f = frame(state, "--url", f"http://127.0.0.1:{port}/")
    inst = None
    try:
        inst = instance(state)
        log = lambda: (state / "frame.log").read_text(encoding="utf-8")  # noqa: E731
        check("main cockpit first renders and arms recovery", wait(lambda: "cockpit rendered; recovery armed" in log(),
                                                                 host.RENDER_WAIT_S + 15))
        srv.shutdown()
        srv.server_close()
        srv = None
        check("stub went away and WebView lost its rendered document",
              wait(lambda: "cockpit document missing after render; waiting for the room" in log(), 20))
        time.sleep(host.RECOVER_MISSING_S + 2 * host.RECOVER_POLL_S)  # settle on the native error page, not a blank load
        srv = start(port)
        check("the same frame navigates and returns live when stub returns",
              wait(lambda: "cockpit recovered after navigation" in log(), 20),
              [ln for ln in log().splitlines() if "cockpit" in ln][-4:])
        check("recovery made a distinct-URL request to the stub",
              any("_frame_recover=" in path for path in served["paths"]), served)
        check("recovery frame quits clean", quit_frame(f, inst) == 0)
    finally:
        if f.poll() is None:
            if inst is not None:
                u32.PostMessageW(W.HWND(inst["tray_hwnd"]), WM_FRAME_QUIT, 0, 0)
            try:
                f.wait(20)
            except subprocess.TimeoutExpired:
                f.kill()
                f.wait(20)
        if srv is not None:
            srv.shutdown()
            srv.server_close()


def main():
    with tempfile.TemporaryDirectory(prefix="tsar-frame-smoke-") as tmp:
        tmp = pathlib.Path(tmp)
        if "--recovery-only" in sys.argv:
            recovery_watchdog(tmp)
        else:
            lifecycle(tmp)
            single_instance(tmp)
            geometry_checks(tmp)
            toast_checks(tmp)
            render_watchdog(tmp)
            recovery_watchdog(tmp)
        # A handler that works but raises afterwards only shows in the log (cxv _007 F1): no run may leave one there.
        bad = [f"{p.parent.name}: {ln.strip()}" for p in tmp.glob("*/frame.log")
               for ln in p.read_text(encoding="utf-8").splitlines() if "error occurred" in ln or "Traceback" in ln]
        check(f"no handler errors or tracebacks in {len(list(tmp.glob('*/frame.log')))} frame logs", not bad, bad[:3])
    print(f"\n{sum(results)} of {len(results)} passed")     # noqa: T201 - a test runner's output
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
