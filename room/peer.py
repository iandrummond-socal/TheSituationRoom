"""Who is on the other end of a loopback connection (P21-60/62, REV 502999): the owning pid, read live from the OS, and whether that
pid belongs to the cockpit frame.

    owner_pid(client_port, server_port) -> the one pid owning the established 127.0.0.1 client socket, else None
    frame_owned(pid)                    -> (True, "") or (False, why): `pid` is msedgewebview2.exe and an ancestor is the frame host (Windows)
    frame_owned_mac(pid, frame_pid)     -> (True, "") or (False, why): `pid` is a WebKit helper responsible to the frame (macOS)
    vendor_ancestor(pid, images)        -> (pid, creation time, image) of the nearest process at or above `pid` running any of `images`, else the why

On Windows both read the TCP table and process list per call; nothing is cached, so a recycled pid is never trusted. The frame host is
`<product_root>\\frame\\.venv\\Scripts\\pythonw.exe`, the exact path the launcher builds (frame_image); a lookalike
frame tree elsewhere does not match. Every parent must have started no later than its child, so a pid the OS
reused for an unrelated process breaks the chain. This proves a frame-owned process, not which page in it made the request: the
caller adds the exact Origin (switchboard.py).

On macOS the web view runs in com.apple.WebKit.* XPC helpers (the socket belongs to the Networking one) whose parent is launchd.
`lsof` names the socket's owner, and the OS records the app that caused each helper as its responsible process; that must be the
frame that started this room. The responsible-process lookup is a private Apple API with no public equivalent, so it is resolved at
call time and an absent one refuses. Nothing is cached.
"""
import ctypes
import json
import os
import pathlib
import socket
import struct
import subprocess
from ctypes import wintypes

from . import machine_config

ESTABLISHED, TCP_TABLE_OWNER_PID_ALL, AF_INET = 5, 5, 2
PROCESS_QUERY_LIMITED_INFORMATION, TH32CS_SNAPPROCESS = 0x1000, 2
WEBVIEW_IMAGE = "msedgewebview2.exe"
MAX_HOPS = 8
INVALID_HANDLE = ctypes.c_void_p(-1).value      # CreateToolhelp32Snapshot's failure value
LSOF = "/usr/sbin/lsof"


def _normal(path):
    return os.path.normcase(os.path.normpath(str(path)))


def frame_image(load=machine_config.load):
    """The one frame executable: `<product_root>\\frame\\.venv\\Scripts\\pythonw.exe`, the same path the launcher builds from its clone
    (TSaR.cs:26-27), normalized and case-folded. product_root is the machine config's (room.init wrote it). None when the config cannot
    say, so the gate fails closed; a launch refuses earlier, by name, through machine_config.require()."""
    try:
        return _normal(pathlib.Path(load()["product_root"]) / "frame" / ".venv" / "Scripts" / "pythonw.exe")
    except (machine_config.MachineConfigError, KeyError, TypeError, OSError):
        return None


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


def _tcp_rows():
    """-> [(state, local port, remote port, pid)] for every IPv4 TCP row on 127.0.0.1."""
    iphlpapi = ctypes.WinDLL("iphlpapi")
    size = wintypes.DWORD(0)
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
    buf = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0) != 0:
        return []
    rows = []
    for i in range(struct.unpack_from("<I", buf, 0)[0]):
        state, local, lport, remote, rport, pid = struct.unpack_from("<6I", buf, 4 + i * 24)
        if socket.inet_ntoa(struct.pack("<I", local)) == "127.0.0.1":
            rows.append((state, socket.ntohs(lport & 0xFFFF), socket.ntohs(rport & 0xFFFF), pid))
    return rows


def owner_pid(client_port, server_port):
    """The pid owning the established client socket `client_port` -> `server_port`; None when there is not exactly one."""
    if os.name != "nt":
        pids = {pid for pid, lport, rport in _lsof_rows() if lport == client_port and rport == server_port}
    else:
        pids = {pid for state, lport, rport, pid in _tcp_rows() if state == ESTABLISHED and lport == client_port and rport == server_port}
    return pids.pop() if len(pids) == 1 else None


# ---- the macOS side: lsof names the socket's owner, and the responsible process names its app -------------------------
def _lsof_rows(run=subprocess.run):
    """-> [(pid, local port, remote port)] for every established TCP connection lsof lists for this user."""
    try:
        done = run([LSOF, "-nP", "-iTCP", "-sTCP:ESTABLISHED", "-F", "pn"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode not in (0, 1):
        return []
    rows, pid = [], None
    for line in (done.stdout or "").splitlines():
        if line.startswith("p"):
            pid = int(line[1:]) if line[1:].isdigit() else None
        elif line.startswith("n") and pid is not None:
            local, _, remote = line[1:].partition("->")
            try:
                rows.append((pid, int(local.rsplit(":", 1)[1]), int(remote.rsplit(":", 1)[1])))
            except (IndexError, ValueError):
                continue
    return rows


def _symbol(name, restype, argtypes):
    """A function from the process's global symbol table (libSystem and the dyld cache), or None. macOS hides these
    libraries from dlopen by path, so the main image is the reliable handle."""
    try:
        function = getattr(ctypes.CDLL(None), name)
    except (OSError, AttributeError):
        return None
    function.restype, function.argtypes = restype, argtypes
    return function


def _responsible(pid):
    """The responsible process of `pid`: for a WebKit XPC helper, the app that owns the web view. A private Apple API
    (Activity Monitor uses the same notion); an absent or failed one raises, and the gate refuses."""
    function = _symbol("responsibility_get_pid_responsible_for_pid", ctypes.c_int32, [ctypes.c_int32])
    if function is None:
        raise OSError("responsible-process lookup unavailable")
    value = function(pid)
    if value <= 0:
        raise OSError("responsible-process lookup failed")
    return value


def _image(pid):
    """The executable path of `pid` (public libproc)."""
    function = _symbol("proc_pidpath", ctypes.c_int, [ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32])
    if function is None:
        raise OSError("process path lookup unavailable")
    buffer = ctypes.create_string_buffer(4096)
    if function(pid, buffer, ctypes.sizeof(buffer)) <= 0:
        raise OSError("process path lookup failed")
    return buffer.value.decode("utf-8", "replace")


def frame_owned_mac(pid, frame_pid, responsible=_responsible, image=_image):
    """-> (True, "") when `pid` is the WebKit helper serving the frame's web view, else (False, the reason).

    `frame_pid` is the process that started this room (the frame spawns it), so a room started any other way has no
    frame to prove and refuses. Any unreadable lookup refuses; nothing here can allow a wrong peer."""
    if type(pid) is not int or pid <= 0 or type(frame_pid) is not int or frame_pid <= 0:
        return False, "no single process owns the connection, or the room has no frame parent"
    try:
        path, owner = image(pid), responsible(pid)
    except Exception:                    # noqa: BLE001: an unavailable private lookup fails closed
        return False, "the peer's process information is unreadable"
    if not isinstance(path, str) or "/com.apple.WebKit." not in path:
        return False, "the calling process is not a WebKit process"
    if owner != frame_pid:
        return False, "the calling process is not under the cockpit frame"
    return True, ""



def _parents():
    """-> {pid: parent pid} from one process snapshot."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE:                  # no snapshot: an empty table, so frame_owned and an ancestor walk refuse by name and nothing raises
        return {}
    out, entry = {}, _ProcessEntry()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[entry.th32ProcessID] = entry.th32ParentProcessID
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def _process(pid):
    """-> (lower-cased image path, creation time as a FILETIME int), or None when the process cannot be opened."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return None
        if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return path.value.lower(), (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        k32.CloseHandle(handle)


def frame_owned(pid, parents=_parents, process=_process, image=frame_image):
    """-> (True, "") when `pid` is a WebView2 process whose ancestry reaches the frame host, else (False, the reason)."""
    info, table, frame = process(pid), parents(), image()
    if info is None or not info[0].endswith("\\" + WEBVIEW_IMAGE):
        return False, "the calling process is not a WebView2 process"
    if frame is None:
        return False, "the cockpit frame's executable cannot be resolved from the machine config"
    child = info[1]
    for _ in range(MAX_HOPS):
        pid = table.get(pid)
        info = process(pid) if pid else None
        if info is None:
            return False, "the calling process is not under the cockpit frame"
        if info[1] > child:
            return False, "the calling process's parent chain is not trustworthy (a parent started after its child)"
        if _normal(info[0]) == frame:
            return True, ""
        child = info[1]
    return False, "the calling process is not under the cockpit frame"


FRAME_STATE = pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "tsar" / "frame"      # the frame's default --state-dir (room/layout.py)


def _marker(state):
    """-> (pid, created) from the frame's instance.json, or None. Only those two fields are read, each a strict nonzero int."""
    try:
        inst = json.loads((pathlib.Path(state or FRAME_STATE) / "instance.json").read_text(encoding="utf-8"))
        pid, created = inst["pid"], inst["created"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    ok = all(type(v) is int and v > 0 for v in (pid, created))
    return (pid, created) if ok else None


def _base_pythonw(frame):
    """The interpreter the frame's venv redirector starts: the pythonw.exe in the pyvenv.cfg `home` folder, normalized, read from the pyvenv.cfg beside the
    registered frame executable. None when it is missing, unreadable or not an absolute home, so the caller refuses."""
    try:
        for line in (pathlib.Path(frame).parent.parent / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home":
                home = pathlib.Path(value.strip())
                return _normal(home / "pythonw.exe") if home.is_absolute() else None
    except (OSError, ValueError):
        pass
    return None


def _started_by_redirector(pid, info, frame, parents, process, base):
    """Whether `pid` (already known to be the marker's process) is the interpreter the venv redirector started: its image is the venv's
    base pythonw.exe, its parent runs the registered frame executable, and that parent started no later than it."""
    base_image = base(frame)
    if base_image is None or _normal(info[0]) != base_image:
        return False
    parent = parents().get(pid)
    parent_info = process(parent) if parent else None
    return parent_info is not None and _normal(parent_info[0]) == frame and parent_info[1] <= info[1]


def frame_host_owned(pid, state=None, process=_process, image=frame_image, parents=_parents, base=_base_pythonw):
    """-> (True, "") when `pid` is the LIVE frame host itself, else (False, the reason). The frame writes its pid and creation time to
    instance.json; the socket's owner must match both and be the frame: the registered frame executable, or (what a venv really runs, since
    its pythonw.exe is a redirector that starts the base interpreter) the base pythonw.exe under that redirector. Another process
    on the same pythonw.exe (other pid), a recycled pid (other creation time), a base pythonw under any other parent and an old
    marker with no `created` all fail. The frame's own toast poller is this process, not a WebView2 child, which is why frame_owned
    cannot admit it. Same-user tampering with instance.json is the
    accepted limit layout.frame_tray names."""
    marker, frame = _marker(state), image()
    if marker is None:
        return False, "the frame's instance marker is absent, malformed or has no creation time"
    if frame is None:
        return False, "the cockpit frame's executable cannot be resolved from the machine config"
    info = process(pid) if type(pid) is int and pid > 0 else None
    if info is None or pid != marker[0] or info[1] != marker[1]:
        return False, "the calling process is not the frame instance"
    if _normal(info[0]) != frame and not _started_by_redirector(pid, info, frame, parents, process, base):
        return False, "the calling process is not the frame instance"
    return True, ""


def vendor_ancestor(pid, images, parents=_parents, process=_process):
    """-> (pid, creation FILETIME, image) of the nearest process at or above `pid` whose image file is one of `images` (e.g.
    ("claude.exe", "codex.exe")), else the reason as a str. The walk stops at the FIRST match of any of them, so a nearer vendor is never
    walked past to a farther one; it gives up after MAX_HOPS parents and refuses a chain with an unreadable process or a parent that
    started after its child (a recycled pid), as frame_owned does."""
    table, child, names = parents(), None, "/".join(images)
    for _ in range(MAX_HOPS + 1):
        info = process(pid) if pid else None
        if info is None:
            return f"no {names} above this connection (a process in its chain cannot be read)"
        if child is not None and info[1] > child:
            return "the connection's parent chain is not trustworthy (a parent started after its child)"
        for image in images:
            if info[0].endswith("\\" + image):
                return pid, info[1], image
        child, pid = info[1], table.get(pid)
    return f"no {names} within {MAX_HOPS} parents of this connection"
