"""The pane's process: a pseudoconsole between Windows Terminal and the vendor binary.

    python <tsar>\\room\\shim.py --chair c1 --dir <chair dir> --nonce <n> -- <vendor argv...>

`spawn.py` puts this in a WT pane. It sizes a pseudoconsole to its own console, starts the vendor
under it, pumps output to the pane and keys to the child, forwards resizes, and accepts one-line
injections from the daemon over a named pipe. The pane shows exactly what the vendor draws.

`--headless` (oc room:1686, piece 1 of chairs without WT): no console at all. The pseudoconsole has a fixed size, the
vendor's screen goes to <dir>\\feed.<n>.vt for the daemon to serve (room/feed.py), and keys come only over the pipe
(`keys`, `resize`, `text`). Stop, the job and the report are the same as a console pane's.

Run as a bare script from any cwd, so it imports nothing from `room` and computes its paths from its
own location. Stdlib only. Windows only.

🔴 THREE THINGS HERE WERE BOUGHT, NOT DESIGNED:
· `STARTF_USESTDHANDLES` WITH NULL STD HANDLES, ALWAYS (`startup_info`). Without it the child inherits
  the parent's std handles; under any redirected parent its output bypasses the pseudoconsole and a
  TUI that checks isatty() falls back to non-interactive. Receipt: canon/evidence/conpty_probe.py.
· RESIZES ARE FORWARDED (`ResizePseudoConsole`). A pseudoconsole left at its first size while the
  pane changes is the mechanism of the real hcom #119 garbling.
· THE SHIM REPORTS IN BY FILE (`shim.json`). `wt.exe` hands off to the running Terminal and exits, so
  its pid means nothing; the only proof a pane started is the pane saying so.
"""
import argparse
import collections
import ctypes
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes

if __package__:
    from . import config
    CHAIRS = config.CHAIRS_ROOT      # beside the repo, not in it (oc _366): one owner for where chairs live
else:            # the pane's own process: it resolves nothing by room id (--dir names its dir), and importing config here needs a
    CHAIRS = None   # registry row or ROOM_HOME and can fail before main() reports (the G141 M2 source candidate, not an observed cause)

if sys.platform == "win32":
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32 = ctypes.WinDLL("user32", use_last_error=True)
else:
    class _WindowsOnly:
        """A stand-in for a Windows DLL handle: attributes can be set or read, but any real call refuses by name."""

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return _WindowsOnly()

        def __setattr__(self, name, value):
            pass

        def __call__(self, *args, **kwargs):
            raise NotImplementedError("room.shim needs Windows (ConPTY); the macOS seat runtime uses a pty instead")

    k32 = u32 = _WindowsOnly()

k32.GetConsoleWindow.restype = wintypes.HWND
u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetWindow.restype = wintypes.HWND

HPCON = wintypes.HANDLE
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
STARTF_USESTDHANDLES = 0x00000100
STD_INPUT_HANDLE, STD_OUTPUT_HANDLE = -10, -11
INFINITE, WAIT_OBJECT_0 = 0xFFFFFFFF, 0
# Console modes: raw VT keys in, VT sequences out, so the vendor's own escape codes pass through.
ENABLE_PROCESSED_OUTPUT, ENABLE_VIRTUAL_TERMINAL_PROCESSING, DISABLE_NEWLINE_AUTO_RETURN = 0x1, 0x4, 0x8
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x200
UTF8 = 65001


def _code_pages(k, pages):
    """Set the console's (input, output) code pages; returns what they were, so `finally` can put them back.

    🔴 The pumps move RAW BYTES, and ConPTY speaks UTF-8 both ways. A WT pane starts at code page 437 for
    both (measured 9-23, `canon/evidence/console_codepage_probe.py`): the UTF-8 bytes of "─" land in the
    pane's buffer as "ΓöÇ", which is the mojibake the owner read a security prompt through. The input side is
    the same defect in reverse: a key typed or pasted outside ASCII reached the child as 437 bytes."""
    was = (k.GetConsoleCP(), k.GetConsoleOutputCP())
    k.SetConsoleCP(pages[0])
    k.SetConsoleOutputCP(pages[1])
    return was


class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [("Left", wintypes.SHORT), ("Top", wintypes.SHORT), ("Right", wintypes.SHORT), ("Bottom", wintypes.SHORT)]


class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", wintypes.WORD),
                ("srWindow", SMALL_RECT), ("dwMaximumWindowSize", COORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
                ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


k32.CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(HPCON)]
k32.CreatePseudoConsole.restype = ctypes.c_long
k32.ResizePseudoConsole.argtypes = [HPCON, COORD]
k32.ResizePseudoConsole.restype = ctypes.c_long
k32.ClosePseudoConsole.argtypes = [HPCON]
k32.ClosePseudoConsole.restype = None
k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD]
k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                          ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                               wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetStdHandle.argtypes = [wintypes.DWORD]
k32.GetStdHandle.restype = wintypes.HANDLE
k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(CONSOLE_SCREEN_BUFFER_INFO)]
k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
k32.CreateJobObjectW.restype = wintypes.HANDLE
k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.ResumeThread.argtypes = [wintypes.HANDLE]
k32.ResumeThread.restype = wintypes.DWORD
k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.OpenProcess.restype = wintypes.HANDLE
k32.GetCurrentProcess.restype = wintypes.HANDLE
k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4

# One job per generation: the vendor and everything it starts, killed together and nothing else with it. Measured
# 9-23 (`from_cc2_to_oc_129.md`): claude.exe, its stdio MCP server and its conhost all stay inside the job.
CREATE_SUSPENDED, KILL_ON_JOB_CLOSE, EXTENDED_LIMIT_INFORMATION = 0x4, 0x2000, 9
PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_TERMINATE = 0x1000, 0x0001
STOP_GRACE_S = 5.0     # a stopped child gets this long to exit on its console closing, then its job is ended


class _JOB_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _JOB_EXTENDED(ctypes.Structure):
    _fields_ = [("Basic", _JOB_LIMIT), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class ShimError(Exception):
    pass


class ShimTimeout(ShimError):
    """The pane's pipe took a request but did not answer in time: its talk thread keeps running, so the request may still
    land. Distinct from a refusal on the pane's lock, which started nothing."""


class ShimBusy(ShimError):
    """The pane's lock was still held by its previous request, so this one was refused BEFORE any thread started or any byte
    was sent. Unlike ShimTimeout, nothing of this request can land."""


def _check(ok, what):
    if not ok:
        raise ShimError(f"{what} failed, Windows error {ctypes.get_last_error()}")


def current_process():
    """This process as created_at takes it: a handle on Windows, a pid on POSIX."""
    return k32.GetCurrentProcess() if sys.platform == "win32" else os.getpid()


def created_at(handle):
    """A process's creation time (FILETIME, 100 ns ticks). With its pid, unique for the life of the box: a reused
    pid never matches, which is what lets `stop` prove it is killing the process spawn recorded and no other."""
    c, x, k, u = (wintypes.FILETIME() for _ in range(4))
    if not k32.GetProcessTimes(handle, ctypes.byref(c), ctypes.byref(x), ctypes.byref(k), ctypes.byref(u)):
        return None
    return c.dwHighDateTime << 32 | c.dwLowDateTime


STILL_ACTIVE = 259


def alive(pid, created=None):
    """The room's ONE liveness check (occ `_75` #2). True while `pid` is running, and, when `created` is given, only
    while it is still the very process that was created then (a reused pid never matches). OpenProcess and
    GetExitCodeProcess: 🔴 never os.kill(pid, 0), which on Windows is TerminateProcess."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        running = bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == STILL_ACTIVE
        return running and (created is None or created_at(h) == created)
    finally:
        k32.CloseHandle(h)


SYNCHRONIZE, ERROR_INVALID_PARAMETER, ERROR_ACCESS_DENIED = 0x00100000, 87, 5


def _denied_by_identity(pid, created, err, slack=0):
    """The terminate-rights open was denied (error 5): classify only, on a query-only handle that is never used to end
    anything. A readable creation time that differs is another process on a reused pid ("reused"); a match or anything we
    cannot read stays unproven, with the original error."""
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return f"NOT stopped: OpenProcess failed, Windows error {err}"
    try:
        got = created_at(h)
    finally:
        k32.CloseHandle(h)
    if got is not None and abs(got - created) > slack:
        return "reused"
    return f"NOT stopped: OpenProcess failed, Windows error {err}"


def end_by_identity(pid, created, wait_s=5.0, slack=0):
    """End the process (pid, created) and prove it, on ONE handle: opened, its creation time checked on it, terminated
    and waited on through it, so the pid is never resolved twice between the check and the kill (cxc2 room:46742).
    `slack`: ticks a creation time may differ by, for a `created` that came from WMI (its microsecond time) and not from a handle.
    -> "stopped" | "gone" (not running) | "reused" (that pid is another process now) | "NOT stopped: <why>"."""
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
    if not h:
        err = ctypes.get_last_error()
        if err == ERROR_ACCESS_DENIED:
            return _denied_by_identity(pid, created, err, slack)
        return "gone" if err == ERROR_INVALID_PARAMETER else f"NOT stopped: OpenProcess failed, Windows error {err}"
    try:
        got = created_at(h)
        if got is None:                         # an identity we cannot read is unproven, never a reuse (cxc2 47440)
            return "NOT stopped: creation time unavailable"
        if abs(got - created) > slack:
            return "reused"
        code = wintypes.DWORD()
        if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != STILL_ACTIVE:
            return "gone"
        if not k32.TerminateProcess(h, 1):
            err = ctypes.get_last_error()       # before any diagnostic call can replace it
            if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != STILL_ACTIVE:
                return "gone"                   # it exited between the read above and the terminate
            return f"NOT stopped: TerminateProcess failed, Windows error {err}"
        if k32.WaitForSingleObject(h, int(wait_s * 1000)) != WAIT_OBJECT_0:
            return f"NOT stopped: still running {wait_s}s after TerminateProcess"
        return "stopped"
    finally:
        k32.CloseHandle(h)


def host_window():
    """The top-level Windows Terminal window hosting this pane, asked NOW (a tab can be dragged to another window):
    the console window's owner (measured 9-23: two tabs of one WT window share it, another window differs). None
    outside a WT pane."""
    con = k32.GetConsoleWindow()
    return (u32.GetWindow(con, 4) or None) if con else None      # GW_OWNER


def new_job():
    job = k32.CreateJobObjectW(None, None)
    _check(job, "CreateJobObjectW")
    info = _JOB_EXTENDED()
    info.Basic.LimitFlags = KILL_ON_JOB_CLOSE
    _check(k32.SetInformationJobObject(job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)),
           "SetInformationJobObject")
    return job


ntdll = ctypes.WinDLL("ntdll") if sys.platform == "win32" else k32
ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]


def run_in_job(argv, timeout, *, env, data=b"", cwd=None, what="the child"):
    """-> (rc, stdout, stderr), `data` on stdin, started in `cwd` (None: the daemon's) with `env` as its whole environment.
    `what` names the child in the one refusal this raises.
    The child starts suspended and runs only once it is in a job, so nothing it starts can escape it. A timeout ends the whole
    job before the pipes are drained, and the job is KILL_ON_JOB_CLOSE, closed on the way out, so nothing it started outlives
    the run. Shared by fable (a model call) and walk (a headless Chrome)."""
    job = new_job()
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                             env=env, creationflags=CREATE_NO_WINDOW | CREATE_SUSPENDED)
        if not k32.AssignProcessToJobObject(job, int(p._handle)) or ntdll.NtResumeProcess(int(p._handle)):
            p.kill()
            p.communicate()
            raise OSError(f"{what} could not be put in a job and started, so it was stopped before it ran")
        try:
            out, err = p.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired:
            k32.TerminateJobObject(job, 1)   # the whole job: a child still holding the pipes would keep the drain open
            p.communicate()
            raise
        return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    finally:
        k32.CloseHandle(job)


k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
BREAKAWAY_OK, SILENT_BREAKAWAY_OK, CREATE_BREAKAWAY_FROM_JOB, CREATE_NO_WINDOW = 0x800, 0x1000, 0x01000000, 0x08000000


# A retired pane (oc g59 room:41001): the job's members, now. JobObjectBasicProcessIdList; 256 is far above any pane's
# measured tree (9-26: claude.exe, the librarian and its conhost, one tool shell), and `assigned` says if it ever is not.
JOB_BASIC_PROCESS_ID_LIST, JOB_LIST_CAP = 3, 256
RETIRE_SETTLE_S, RETIRE_AGAIN_S = 1.0, 2.0     # Esc's turn to end; then one more sweep for anything born mid-sweep
RETIRED = "retired: this pane is read-only scrollback; nothing typed reaches it"
k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]


class _JOB_PIDS(ctypes.Structure):
    _fields_ = [("assigned", wintypes.DWORD), ("listed", wintypes.DWORD), ("ids", ctypes.c_size_t * JOB_LIST_CAP)]


def job_members(job):
    """The pids in `job` right now. More than the list holds is an error, never a short list."""
    info = _JOB_PIDS()
    _check(k32.QueryInformationJobObject(job, JOB_BASIC_PROCESS_ID_LIST, ctypes.byref(info), ctypes.sizeof(info), None),
           "QueryInformationJobObject(process ids)")
    if info.assigned > info.listed:
        raise ShimError(f"the job has {info.assigned} processes and the list holds {info.listed}")
    return [int(info.ids[i]) for i in range(info.listed)]


def _image(h):
    buf, n = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
    return os.path.basename(buf.value) if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else "?"


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + \
               [(f, ctypes.c_uint64) for f in ("total", "avail", "total_page", "avail_page", "total_virtual",
                                               "avail_virtual", "avail_extended")]


def free_ram():
    """Physical memory free right now, in bytes (GlobalMemoryStatusEx): the retired-pane reaper's floor reads it."""
    m = _MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    _check(k32.GlobalMemoryStatusEx(ctypes.byref(m)), "GlobalMemoryStatusEx")
    return m.avail


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
               [(f, ctypes.c_size_t) for f in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                               "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                                               "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]


k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]


def process_memory():
    """This process's memory counters right now (K32GetProcessMemoryInfo), in bytes: private, working set (and its peak) and
    the pagefile commit (and its peak)."""
    m = _PROCESS_MEMORY_COUNTERS_EX()
    m.cb = ctypes.sizeof(m)
    _check(k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(m), m.cb), "K32GetProcessMemoryInfo")
    return {"private": m.PrivateUsage, "working_set": m.WorkingSetSize, "peak_working_set": m.PeakWorkingSetSize,
            "pagefile": m.PagefileUsage, "peak_pagefile": m.PeakPagefileUsage}


def private_bytes():
    """This process's private bytes right now: the number the room's memory diet is judged by."""
    return process_memory()["private"]


def _in_job(handle):
    r = wintypes.BOOL()
    return bool(k32.IsProcessInJob(handle, None, ctypes.byref(r))) and bool(r.value)


def job_limits():
    """What a child of THIS process would face (M1, oc room:1686): this process's own job's limit flags, and one real
    try at breaking away: a suspended child started with CREATE_BREAKAWAY_FROM_JOB, asked whether it is still in any
    job, then killed. The try answers for nested jobs too, which the flags alone do not. Read-only for the caller."""
    if not _in_job(k32.GetCurrentProcess()):
        return {"in_job": False}
    out = {"in_job": True}
    info = _JOB_EXTENDED()
    if k32.QueryInformationJobObject(None, EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), None):
        f = info.Basic.LimitFlags
        out.update(flags=hex(f), breakaway_ok=bool(f & BREAKAWAY_OK), silent_breakaway_ok=bool(f & SILENT_BREAKAWAY_OK),
                   kill_on_job_close=bool(f & KILL_ON_JOB_CLOSE))
    else:
        out["flags_error"] = f"QueryInformationJobObject failed, Windows error {ctypes.get_last_error()}"
    try:
        p = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=CREATE_BREAKAWAY_FROM_JOB | CREATE_SUSPENDED | CREATE_NO_WINDOW)
    except OSError as e:
        out["breakaway"] = f"refused: {e}"
        return out
    try:
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, p.pid)
        out["breakaway"] = "still in a job" if h and _in_job(h) else "out of every job" if h else "could not ask"
        if h:
            k32.CloseHandle(h)
    finally:
        p.kill()
        p.wait(5)
    return out


def startup_info(attrs):
    """The child's STARTUPINFOEX. 🔴 NULL std handles + STARTF_USESTDHANDLES on EVERY spawn, no flag
    to turn it off: the probe's `detach_std=False` path is the bug, not an option."""
    si = STARTUPINFOEXW()
    si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
    si.StartupInfo.hStdInput = None
    si.StartupInfo.hStdOutput = None
    si.StartupInfo.hStdError = None
    si.lpAttributeList = attrs
    return si


class PseudoConsole:
    """One pseudoconsole and the one child attached to it."""

    def __init__(self, cols, rows):
        in_r, self._in_w = wintypes.HANDLE(), wintypes.HANDLE()
        self._out_r, out_w = wintypes.HANDLE(), wintypes.HANDLE()
        _check(k32.CreatePipe(ctypes.byref(in_r), ctypes.byref(self._in_w), None, 0), "CreatePipe(in)")
        _check(k32.CreatePipe(ctypes.byref(self._out_r), ctypes.byref(out_w), None, 0), "CreatePipe(out)")
        self._hpc = HPCON()
        hr = k32.CreatePseudoConsole(COORD(cols, rows), in_r, out_w, 0, ctypes.byref(self._hpc))
        k32.CloseHandle(in_r)          # the pseudoconsole holds its own references now
        k32.CloseHandle(out_w)
        if hr != 0:
            raise ShimError(f"CreatePseudoConsole returned HRESULT 0x{hr & 0xFFFFFFFF:08X}")
        self.size = (cols, rows)
        self._proc = self._job = None
        self.pid = self.created = None
        self._wlock = threading.Lock()
        self._closed = self._console_closed = False
        self.retired = False           # set by retire(): the pipe and a WT pane's own keys refuse input from then on

    def spawn(self, command, cwd=None, env=None):
        """Start `command` (an argv list or a command line) on this pseudoconsole, in its own job. `env` (a mapping) is the
        child's WHOLE environment; None is the parent's, as before."""
        cmdline = command if isinstance(command, str) else subprocess.list2cmdline(command)
        block, flags = None, EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED
        if env is not None:
            text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
            block, flags = ctypes.create_unicode_buffer(text, len(text)), flags | CREATE_UNICODE_ENVIRONMENT
        size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        buf = (ctypes.c_byte * size.value)()
        attrs = ctypes.cast(buf, ctypes.c_void_p)
        _check(k32.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size)), "InitializeProcThreadAttributeList")
        try:
            _check(k32.UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, self._hpc,
                                                 ctypes.sizeof(HPCON), None, None), "UpdateProcThreadAttribute")
            si = startup_info(attrs)
            pi = PROCESS_INFORMATION()
            # Suspended until it is in its job, so nothing it starts can be born outside it.
            _check(k32.CreateProcessW(None, ctypes.create_unicode_buffer(cmdline), None, None, False, flags,
                                      ctypes.cast(block, ctypes.c_void_p) if block is not None else None, cwd,
                                      ctypes.byref(si.StartupInfo), ctypes.byref(pi)), f"CreateProcessW({cmdline[:120]})")
        finally:
            k32.DeleteProcThreadAttributeList(attrs)
        self._proc, self.pid, self.created = pi.hProcess, pi.dwProcessId, created_at(pi.hProcess)
        try:
            self._job = new_job()
            _check(k32.AssignProcessToJobObject(self._job, pi.hProcess), "AssignProcessToJobObject")
        except ShimError:
            k32.TerminateProcess(pi.hProcess, 1)           # never run a vendor the room could not stop
            k32.CloseHandle(pi.hThread)
            raise
        k32.ResumeThread(pi.hThread)
        k32.CloseHandle(pi.hThread)
        return self.pid

    def end(self, grace=STOP_GRACE_S):
        """End the child and everything in its job: close its console, give it `grace` seconds to go, then end the
        job, which also takes whatever it started. -> the child's exit code."""
        self._close_console()
        code = self.wait(grace)
        k32.TerminateJobObject(self._job, 0)
        return code if code is not None else self.wait(5)

    def retire(self, settle=RETIRE_SETTLE_S, again=RETIRE_AGAIN_S):
        """Make this a retired pane (oc g59 room:41001): refuse input from now on, interrupt the turn (Esc, as Stop does),
        then end every process in the child's job except the child itself, twice, so one born mid-sweep goes too. The
        child and this pseudoconsole stay up as read-only scrollback. The job holds everything the child started, even a
        grandchild whose parent is gone, and not the pseudoconsole's conhost, which this process made before the job.
        -> {"killed": [[pid, image], ...], "left": [the job's pids after]}; "left" is the child alone when it worked."""
        self.retired = True
        self.write(b"\x1b")
        time.sleep(settle)
        killed = self._end_members()
        time.sleep(again)
        killed += self._end_members()
        return {"killed": killed, "left": job_members(self._job)}

    def _end_members(self):
        out = []
        for pid in job_members(self._job):
            if pid == self.pid:
                continue
            h = k32.OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                continue                   # gone between the list and the open
            try:
                image = _image(h)
                if k32.TerminateProcess(h, 1):
                    out.append([pid, image])
            finally:
                k32.CloseHandle(h)
        return out

    def write(self, data):
        with self._wlock:
            n = wintypes.DWORD()
            _check(k32.WriteFile(self._in_w, data, len(data), ctypes.byref(n), None), "WriteFile(pty)")
            return n.value

    def read(self, n=16384):
        """Blocking. b"" means the pseudoconsole closed."""
        buf = (ctypes.c_char * n)()
        got = wintypes.DWORD()
        if not k32.ReadFile(self._out_r, buf, n, ctypes.byref(got), None) or got.value == 0:
            return b""
        return buf.raw[:got.value]

    def resize(self, cols, rows):
        hr = k32.ResizePseudoConsole(self._hpc, COORD(cols, rows))
        if hr != 0:
            raise ShimError(f"ResizePseudoConsole returned HRESULT 0x{hr & 0xFFFFFFFF:08X}")
        self.size = (cols, rows)

    def wait(self, timeout=None):
        """The child's exit code, or None if it is still running after `timeout` seconds."""
        ms = INFINITE if timeout is None else int(timeout * 1000)
        if k32.WaitForSingleObject(self._proc, ms) != WAIT_OBJECT_0:
            return None
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(self._proc, ctypes.byref(code))
        return code.value

    def _close_console(self):
        if not self._console_closed:
            self._console_closed = True
            k32.ClosePseudoConsole(self._hpc)     # ends the child's console; the output read returns EOF

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._close_console()
        # The job goes last: KILL_ON_JOB_CLOSE, so anything of the child's still running ends with the shim.
        for h in (self._in_w, self._proc, self._job):
            if h:
                k32.CloseHandle(h)


def read_key(path):
    """The chair's injection key. One reader for both sides, one error: ShimError naming the path."""
    try:
        return bytes.fromhex(pathlib.Path(path).read_text(encoding="ascii").strip())
    except (OSError, ValueError) as e:
        raise ShimError(f"no usable injection key at {path}: {e}") from e


ROOM_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")      # registry.ID's grammar; test_shim pins that the two agree
PIPE = re.compile(r"\\\\\.\\pipe\\room-[a-z][a-z0-9_]{0,63}-chair-[A-Za-z0-9_.-]{1,64}")


def pipe_name(key, room=None):
    """`key` is the runtime key: `c1.g7` for a generation, or the bare chair for a pane spawned before generations.
    🔴 One pipe per GENERATION: Windows lets many servers share a pipe name, so two occupants of one chair on one
    name would take each other's injections. 🔴 And one per ROOM: a pipe's first instance is exclusive, so two rooms
    that both seat `engi.g3` on one box cannot both listen (the second shim dies with WinError 5). A room id has no `-`,
    so `-chair-` splits the name exactly. `room` None is the legacy name, which only a shim started before this existed
    still listens on."""
    if room is None:
        return rf"\\.\pipe\room-chair-{key}"
    if not ROOM_ID.fullmatch(room):
        raise ShimError(f"room id {room!r} is not a room id: no pipe name for it")
    return rf"\\.\pipe\room-{room}-chair-{key}"


def _pipe_of(target, key):
    """The pipe a runtime handle names: the one its shim REPORTED binding, never a recomputation. A handle with no
    `pipe` (a shim older than room-qualified names, or a bare chair) is the legacy name. A `pipe` that is present and
    not a room pipe name fails here by name: it never falls back to some other listener."""
    if not isinstance(target, dict) or "pipe" not in target:
        return pipe_name(key)
    name = target["pipe"]
    if not isinstance(name, str) or not PIPE.fullmatch(name):
        raise ShimError(f"chair {key!r}: its recorded pipe {name!r} is not a room pipe name")
    return name


def chair_dir(chair):
    return CHAIRS / chair


def _endpoint(target, chairs=None):
    """(key, dir) for a runtime handle (spawn's echo["runtime"]), or for a bare chair: today's flat layout."""
    if isinstance(target, dict):
        return target["key"], pathlib.Path(target["dir"])
    return target, pathlib.Path(chairs or CHAIRS) / target


def _write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def address_of(pipe):
    """(address, family) for a room pipe name. Windows keeps the named pipe. POSIX has none,
    so the same name maps to one short Unix socket path both sides compute alike."""
    if sys.platform == "win32":
        return pipe, "AF_PIPE"
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", pipe.rsplit("\\", 1)[-1])[:80]
    return str(_SOCKET_DIR / f"{name}.sock"), "AF_UNIX"


def listen(key, authkey, pipe=None):
    """Bind the generation's pipe: `pipe` (spawn's room-qualified name) when given, else the legacy name. Done BEFORE the
    shim reports in, so a report means injectable."""
    from multiprocessing.connection import Listener
    if pipe is not None and not PIPE.fullmatch(pipe):
        raise ShimError(f"{pipe!r} is not a room pipe name")
    address, family = address_of(pipe or pipe_name(key))
    if family == "AF_UNIX":
        pathlib.Path(address).parent.mkdir(parents=True, exist_ok=True)
        try:
            pathlib.Path(address).unlink()
        except FileNotFoundError:
            pass
    return Listener(address, family=family, authkey=authkey)


KEYS_MAX = 4096
MIN_SIZE, MAX_SIZE = (20, 5), (500, 200)


# One small handler per kind the pipe serves (occ _105 J3). Each takes (msg, pane) and returns (reply, stop_after), or None
# when the request is not its kind; `_answer` asks them in order and `text` answers whatever is left.
def _on_ping(msg, p):
    return ({"pong": p.key}, False) if msg.get("ping") else None


def _on_host(msg, p):
    # HEADLESS, not "has a feed": a WT pane that tees a feed (oc#16 b1) still has a window for layout to find.
    return ({"key": p.key, "hwnd": None if p.headless else host_window()}, False) if msg.get("host") else None


def _on_stop(msg, p):
    return ({"stopping": p.key}, True) if msg.get("stop") and p.can_stop else None


def _on_retire(msg, p):
    if not msg.get("retire"):
        return None
    try:
        return dict(p.pty.retire(), retired=p.key, child=p.pty.pid), False
    except ShimError as e:
        return {"error": f"retire failed: {e}"}, False


def _on_keys(msg, p):
    if "keys" not in msg:
        return None
    if p.pty.retired:
        return {"error": RETIRED}, False
    keys = msg["keys"]
    if not isinstance(keys, str) or not keys or len(keys) > KEYS_MAX:
        return {"error": f"keys must be a non-empty string of at most {KEYS_MAX} characters"}, False
    return {"chair": p.chair, "key": p.key, "bytes": p.pty.write(keys.encode("utf-8"))}, False


def _on_resize(msg, p):
    if "resize" not in msg:
        return None
    size = msg["resize"]
    ok = isinstance(size, list) and len(size) == 2 and all(type(n) is int for n in size) \
        and all(lo <= n <= hi for n, lo, hi in zip(size, MIN_SIZE, MAX_SIZE))
    if not ok:
        return {"error": f"resize must be [cols, rows] within {list(MIN_SIZE)}..{list(MAX_SIZE)}"}, False
    try:
        p.pty.resize(*size)
    except ShimError as e:
        return {"error": str(e)}, False
    if p.feed:
        p.feed.index()
    return {"chair": p.chair, "key": p.key, "size": list(p.pty.size)}, False


# The wait between a typed line and its Enter. A TUI reads a burst as a paste and takes a CR inside the paste window as a
# newline (oc#270: an ignition sat unsubmitted as "[Pasted text #1 +1 lines]"). One wait for every line: orch#121 found 58
# wakes unsubmitted at 0.05 s plus 0.0002 s a byte. A policy, not a measured threshold: the room's submit checks (occupancy)
# catch what it misses.
SETTLE_S = 0.4


def _on_text(msg, p):
    if p.pty.retired:
        return {"error": RETIRED}, False
    text = msg.get("text")
    if not isinstance(text, str) or not text.strip():
        return {"error": "text must be a non-empty string"}, False
    if "\n" in text or "\r" in text:
        return {"error": "text is one line: it would submit at the first newline"}, False
    raw = text.encode("utf-8")
    n = p.pty.write(raw)
    time.sleep(SETTLE_S)
    n += p.pty.write(b"\r")
    return {"chair": p.chair, "key": p.key, "bytes": n}, False


HANDLERS = (_on_ping, _on_host, _on_stop, _on_retire, _on_keys, _on_resize)
_Pane = collections.namedtuple("_Pane", "pty chair key can_stop feed headless")


def _answer(msg, pty, chair, key, can_stop, feed=None, headless=None):
    """One request -> (reply, stop_after). The kinds the pipe serves, each authenticated by the generation's key:
        {"ping": true}       -> {"pong": key}: this pane is up and answering
        {"host": true}       -> {"key", "hwnd"}: the WT window hosting this pane, asked now (room/layout.py); None headless
        {"stop": true}       -> {"stopping": key}, then the caller ends the child and its job, and serving ends
        {"retire": true}     -> {"retired": key, "child", "killed", "left"}: the turn interrupted, every process of the
                             child's but the child ended, and keys/text refused from then on (PseudoConsole.retire)
        {"keys": raw}        written to the child as-is, no Enter: arrows, Esc or a bare Enter answer a vendor dialog
                             that a headless pane would otherwise show to nobody
        {"resize": [c, r]}   the pseudoconsole's new size; the child redraws for it
        {"text": one line}   typed into the child, then Enter; a newline would submit early, so it is refused
    `feed`: the pane's Feed, re-indexed on a resize. `headless`: no WT window (None: a pane with a feed is headless, the
    only shape before oc#16 b1; a WT pane that tees a feed passes False)."""
    msg = msg if isinstance(msg, dict) else {}
    pane = _Pane(pty, chair, key, can_stop, feed, feed is not None if headless is None else headless)
    for handler in HANDLERS:
        out = handler(msg, pane)
        if out is not None:
            return out
    return _on_text(msg, pane)


def serve_injections(pty, chair, ln, stop, key=None, on_stop=None, feed=None, headless=None):
    """Serve the daemon on this generation's pipe, one request per connection (see `_answer`)."""
    key = key or chair
    with ln:
        while not stop.is_set():
            try:
                conn = ln.accept()
            except Exception:          # a client with the wrong key; keep serving the right one
                continue
            with conn:
                try:
                    reply, stopping = _answer(conn.recv(), pty, chair, key, on_stop is not None, feed, headless)
                    conn.send(reply)
                    if stopping:
                        on_stop()
                        return
                except (EOFError, OSError):
                    pass


_pane_locks = {}                       # key -> the lock its one in-flight request holds (cxw F3, cxc2 F1)
_pane_locks_guard = threading.Lock()


def _pane_lock(key):
    with _pane_locks_guard:
        return _pane_locks.setdefault(key, threading.Lock())


def _call(target, msg, timeout=5.0, chairs=None):
    """One authenticated request on the target's pipe. -> the shim's answer; ShimError naming why, never silence.
    One request per pane at a time: the shim serves one connection at a time anyway, so a call waits (up to `timeout`)
    for the pane's previous request instead of starting a thread beside it. The talking thread holds the pane's lock
    until it finishes, however late: a wedged pane costs ONE thread, and every call after it is refused on its lock
    without starting another, however many arrive at once."""
    from multiprocessing.connection import Client
    key, where = _endpoint(target, chairs)
    pipe = _pipe_of(target, key)
    address, family = address_of(pipe)
    authkey = read_key(where / "inject.key")
    lock = _pane_lock(key)
    if not lock.acquire(timeout=timeout):
        raise ShimBusy(f"chair {key!r} has not answered its last request yet")
    result = {}

    def talk():
        try:
            with Client(address, family=family, authkey=authkey) as c:
                c.send(msg)
                result["echo"] = c.recv()
        except Exception as e:          # noqa: BLE001 — named below, never swallowed
            result["error"] = f"{type(e).__name__}: {e}"
        finally:
            lock.release()

    t = threading.Thread(target=talk, daemon=True)
    try:
        t.start()
    except BaseException:
        lock.release()
        raise
    t.join(timeout)
    if t.is_alive():
        raise ShimTimeout(f"chair {key!r} did not answer within {timeout}s")
    if "error" in result:
        raise ShimError(f"chair {key!r} is not listening on {pipe}:{result['error']}")
    echo = result["echo"]
    if "error" in echo:
        raise ShimError(f"chair {key!r} refused the injection: {echo['error']}")
    return echo


def inject(target, text, timeout=5.0, chairs=None):
    """The daemon's side: type `text` into the pane and press Enter. `target` is a runtime handle, or a bare chair
    for a pane spawned before generations. Returns the shim's echo; raises ShimError, never a silent no-op."""
    return _call(target, {"text": text}, timeout, chairs)


def keys(target, raw, timeout=5.0, chairs=None):
    """Write `raw` to the pane as-is, with no Enter (a dialog's arrow, Esc or Enter). Raises ShimError."""
    return _call(target, {"keys": raw}, timeout, chairs)


def resize(target, cols, rows, timeout=5.0, chairs=None):
    """Resize the pane's pseudoconsole. Raises ShimError."""
    return _call(target, {"resize": [cols, rows]}, timeout, chairs)


def retire(target, timeout=RETIRE_SETTLE_S + RETIRE_AGAIN_S + 5, chairs=None):
    """Retire the target's pane (`PseudoConsole.retire`). -> the shim's echo. Raises ShimError, including when the shim
    is older than this verb: it answers `text must be a non-empty string` and types nothing."""
    return _call(target, {"retire": True}, timeout, chairs)


def host(target, timeout=3.0, chairs=None):
    """The HWND of the WT window hosting the target's pane right now, or None. Raises ShimError if it won't answer."""
    return _call(target, {"host": True}, timeout, chairs).get("hwnd")


def ping(target, timeout=3.0, chairs=None):
    try:
        return _call(target, {"ping": True}, timeout, chairs).get("pong") == _endpoint(target, chairs)[0]
    except ShimError:
        return False


def _identity(runtime, which):
    p = (runtime or {}).get(which) or {}
    return (p["pid"], p["created"]) if p.get("pid") and p.get("created") else None


def _alive_other(o):
    ids = [_identity(o, "shim"), _identity(o, "child")]
    return all(i and alive(*i) for i in ids) and ping(o)


def stop(runtime, others=(), timeout=STOP_GRACE_S + 10):
    """Stop ONE generation's pane: its shim, its vendor and everything in its job, and nothing else.
    `others` are the chair's other live generations' handles, checked afterwards.
    -> {"stopped": key, "verified": {...}, "others_alive": [keys]}. Raises ShimError naming what it could not verify;
    it never answers "stopped" on less than all of it."""
    key, where = _endpoint(runtime)
    shim_id, child_id = _identity(runtime, "shim"), _identity(runtime, "child")
    if not isinstance(runtime, dict) or not shim_id or not child_id:
        raise ShimError(f"{key}: spawned before generations, so no process identity was recorded and the room cannot "
                        "prove which pane it would stop: stop it by hand")
    try:
        _call(runtime, {"stop": True})
        how = "asked on its pipe"
    except ShimError as e:
        if runtime.get("orphan"):       # R13a: a disk report names this pid, and nothing launched it: never force-end it
            raise ShimError(f"{key}: refused: its pipe did not stop it ({e}), and an orphan found on disk is not force-ended "
                            f"(pid {shim_id[0]}); stop it by hand") from None
        how = _end_by_identity(shim_id, e)
    verified = _verify(runtime, where, shim_id, child_id, how, timeout)
    if not (verified["shim_gone"] and verified["child_gone"] and verified["pipe_closed"]):
        raise ShimError(f"{key}: stop NOT verified: {verified}")
    others_alive = [o["key"] for o in others if _alive_other(o)]
    lost = [o["key"] for o in others if o["key"] not in others_alive]
    if lost:
        raise ShimError(f"{key} stopped, but {lost} did not answer afterwards: {verified}")
    return {"stopped": key, "verified": verified, "others_alive": others_alive}


def live_reports(chair_dir):
    """Every generation under one chair's dir whose shim is still running, by its own report: [(generation, report,
    its dir)]. Running means no exit code and `alive(shim_pid, shim_created)`, the recorded identity, never a name. The
    retired-pane reaper's one read of shim.json (oc _209: shim.json has one reader per question, and this is its owner).
    A dir from before generations, or a report that won't parse, is skipped: it cannot prove which process it names."""
    out = []
    for path in pathlib.Path(chair_dir).glob("g*/shim.json"):
        g = path.parent.name[1:]
        if not g.isdigit():
            continue
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if r.get("exit_code") is None and r.get("shim_pid") and r.get("shim_created") \
                and alive(r["shim_pid"], r["shim_created"]):
            out.append((int(g), r, path.parent))
    return out


def _end_by_identity(shim_id, why):
    """A hung shim: end it only if it is still the exact process spawn recorded; its job dies with it. -> how.
    One handle from the identity check through the terminate and the wait (end_by_identity): a pid reused between a
    liveness read and a second open is never ended (R14a). A terminate that did not take raises."""
    out = end_by_identity(*shim_id)
    if out == "stopped":
        return f"terminated by identity after the pipe failed ({why})"
    if out == "gone":
        return f"the recorded shim is not running, so nothing was killed ({why})"
    if out == "reused":
        return f"the recorded shim's pid is another process now, so nothing was killed ({why})"
    raise ShimError(f"the recorded shim could not be ended after the pipe failed ({why}): {out}")


def _verify(runtime, where, shim_id, child_id, how, timeout):
    """Wait for both recorded processes to be gone, then say what is true: each gone, the pipe closed, who stopped it."""
    end = time.monotonic() + timeout
    while time.monotonic() < end and (alive(*shim_id) or alive(*child_id)):
        time.sleep(0.2)
    try:
        report = json.loads((where / "shim.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    return {"how": how, "shim_gone": not alive(*shim_id), "child_gone": not alive(*child_id),
            "pipe_closed": not ping(runtime), "stopped_by": report.get("stopped_by")}


def _console_size(hout):
    info = CONSOLE_SCREEN_BUFFER_INFO()
    if not k32.GetConsoleScreenBufferInfo(hout, ctypes.byref(info)):
        return None
    w = info.srWindow
    return (w.Right - w.Left + 1, w.Bottom - w.Top + 1)


FEED_MAX = 4 * 1024 * 1024        # a segment rolls here; a new viewer replays at most one segment
FEED_KEEP = 2                      # segments kept on disk: the current one and the one before it
FEED_INDEX = "feed.json"           # the current segment and the pane's size; room/feed.py reads it
HEADLESS_SIZE = (120, 40)


def feed_path(here, segment):
    """The ONE place a feed segment's name is made (occ _105 J1): the shim writes it, room/feed.py reads it."""
    return pathlib.Path(here) / f"feed.{int(segment)}.vt"


class Feed:
    """A pane's screen (a headless pane's only surface; a WT pane tees into one too, oc#16 b1): the child's raw VT bytes,
    appended to <dir>\\feed.<segment>.vt, with feed.json naming
    the current segment and the pane's size (room/feed.py reads both). At FEED_MAX it rolls to a new segment and makes
    the child repaint (a resize away and back), so each segment starts from a whole screen and a new viewer replays only
    the current one."""

    def __init__(self, here, pty, max_bytes=FEED_MAX):
        self.here, self.pty, self.max = pathlib.Path(here), pty, max_bytes
        self.segment, self.size, self.fh = 0, 0, None
        self._open()

    def _open(self):
        self.fh = open(feed_path(self.here, self.segment), "ab", buffering=0)
        self.index()
        # Every segment older than the ones kept, not only the one just aged out: a reader can hold a segment open past
        # its roll (Windows then refuses the unlink), and a later roll takes it once the reader has let go (cxw).
        for p in self.here.glob("feed.*.vt"):
            n = p.name[len("feed."):-len(".vt")]
            if n.isdigit() and int(n) <= self.segment - FEED_KEEP:
                try:
                    p.unlink()
                except OSError:
                    pass                           # still held open by a reader: the next roll tries again

    def index(self):
        cols, rows = self.pty.size
        _write_json(self.here / FEED_INDEX, {"segment": self.segment, "cols": cols, "rows": rows})

    def write(self, data):
        self.fh.write(data)
        self.size += len(data)
        if self.size >= self.max:
            self.roll()

    def roll(self):
        self.fh.close()
        self.segment, self.size = self.segment + 1, 0
        self._open()
        cols, rows = self.pty.size
        try:
            self.pty.resize(max(MIN_SIZE[0], cols - 1), rows)
            self.pty.resize(cols, rows)
        except ShimError:
            pass

    def close(self):
        if self.fh:
            self.fh.close()


def run_headless(chair, here, nonce, argv, cwd=None, key=None, size=HEADLESS_SIZE, pipe=None):
    """A pane with no console and no window: the child's screen goes to a Feed in `here`, keys come only over the pipe.
    Stop, the job and the report are the console pane's own (`run`). Returns the child's exit code, or 0 when the room
    stopped it."""
    here, key = pathlib.Path(here), key or chair
    authkey = read_key(here / "inject.key")
    stop, pty, feed = threading.Event(), None, None
    try:
        pty = PseudoConsole(*size)
        feed = Feed(here, pty)
        ln = listen(key, authkey, pipe)
        pty.spawn(argv, cwd)
        return _serve(chair, here, nonce, argv, cwd, key, pty, ln, stop, [lambda: _pump(pty, feed.write)], feed,
                      headless=True, pipe=pipe)
    finally:
        stop.set()
        if pty:
            pty.close()
        if feed:
            feed.close()


class _Tee:
    """A WT pane's output, to two surfaces (oc#16 b1, oc room:22925): the WT pane FIRST, then the generation's Feed, so
    Screen reads and drives the same PTY the owner can still rescue in WT. The PTY, the feed and the pipe are the authority;
    WT is a second surface, never a source. A feed that fails is dropped for the rest of the pane's life and the WT pane
    goes on: the error is kept here for the pane's exit report, never written from the pump (cxc2 room:23013), so it
    cannot race the report's one writer."""

    def __init__(self, pane, feed):
        self.pane, self.feed, self.error = pane, feed, None

    def _drop(self, e):
        self.error, self.feed = f"{type(e).__name__}: {e}", None

    def __call__(self, data):
        self.pane(data)
        if self.feed is not None:
            try:
                self.feed.write(data)
            except OSError as e:
                self._drop(e)

    def index(self):
        """The pane's size changed (WT's window was resized): feed.json follows it."""
        if self.feed is not None:
            try:
                self.feed.index()
            except OSError as e:
                self._drop(e)


def _open_feed(here, pty):
    """A WT pane's Feed, or (None, why): the feed is a second surface, never a condition of the pane, so a WT chair that
    cannot open one (the dir, a lock, the disk) still comes up, and its exit report says why (occ F1, room:23236)."""
    try:
        return Feed(here, pty), None
    except OSError as e:
        return None, f"{type(e).__name__}: {e}"


def _pump(pty, sink):
    while True:
        data = pty.read()
        if not data:
            return
        sink(data)


def _serve(chair, here, nonce, argv, cwd, key, pty, ln, stop, loops, feed=None, headless=None, tee=None, pipe=None):
    """The part both panes share: report in, serve the pipe and run `loops`, wait for the child, report out.
    `headless` (None: a pane with a feed is headless) and `feed` are separate facts since oc#16 b1: a WT pane tees one.
    `tee`: that pane's _Tee, whose dropped-feed error the exit report carries."""
    headless = feed is not None if headless is None else headless
    # (pid, created) for both processes: what `stop` checks before it trusts a pid.
    report = {"chair": chair, "key": key, "nonce": nonce, "shim_pid": os.getpid(),
              "shim_created": created_at(current_process()), "child_pid": pty.pid, "child_created": pty.created,
              "argv": argv, "cwd": cwd or os.getcwd(), "started_at": time.time(), "exited_at": None, "exit_code": None,
              "stopped_by": None, "headless": headless, "feed": feed is not None,
              **({"pipe": pipe} if pipe is not None else {})}      # the bound name, for the handle: legacy shims report none
    stopped = threading.Event()

    def on_stop():
        stopped.set()
        pty.end()

    threads = [threading.Thread(target=f, daemon=True) for f in loops]
    threads.append(threading.Thread(target=serve_injections, args=(pty, chair, ln, stop, key, on_stop, feed, headless),
                                    daemon=True))
    for t in threads:
        t.start()
    _write_json(here / "shim.json", report)      # pipe bound, pumps running: now it is a chair
    code = pty.wait()
    # An exit code cannot tell a room stop from a clean exit (a job-ended child exits 0), so the report says who.
    report.update(exited_at=time.time(), exit_code=code, stopped_by="room" if stopped.is_set() else None)
    if tee is not None and tee.error:
        report["feed_error"] = tee.error
    _write_json(here / "shim.json", report)
    return 0 if stopped.is_set() else code


def run(chair, here, nonce, argv, cwd=None, key=None, pipe=None):
    """The pane's whole life, reporting into `here` (spawn's generation dir). Returns the child's exit code, or 0
    when the room stopped it, so Windows Terminal closes the tab (measured 9-23: WT closes it on a 0)."""
    here, key = pathlib.Path(here), key or chair
    authkey = read_key(here / "inject.key")
    hin, hout = k32.GetStdHandle(STD_INPUT_HANDLE), k32.GetStdHandle(STD_OUTPUT_HANDLE)
    in_mode, out_mode = wintypes.DWORD(), wintypes.DWORD()
    have_console = bool(k32.GetConsoleMode(hin, ctypes.byref(in_mode))) and bool(k32.GetConsoleMode(hout, ctypes.byref(out_mode)))
    if not have_console:
        raise ShimError("the shim needs a real console (a WT pane); stdin/stdout are not one")
    k32.SetConsoleMode(hin, ENABLE_VIRTUAL_TERMINAL_INPUT)
    k32.SetConsoleMode(hout, out_mode.value | ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN)
    code_pages = _code_pages(k32, (UTF8, UTF8))
    stop = threading.Event()
    pty = feed = None
    try:
        pty = PseudoConsole(*(_console_size(hout) or (120, 30)))
        # oc#16 b1: the same child's screen also goes to the generation's Feed, so Screen drives this pane too.
        feed, feed_error = _open_feed(here, pty)
        ln = listen(key, authkey, pipe)
        pty.spawn(argv, cwd)

        def to_pane(data, n=wintypes.DWORD()):
            k32.WriteFile(hout, data, len(data), ctypes.byref(n), None)

        tee = _Tee(to_pane, feed)
        tee.error = feed_error

        def in_pump():
            buf, n = (ctypes.c_char * 4096)(), wintypes.DWORD()
            while not stop.is_set():
                if not k32.ReadFile(hin, buf, 4096, ctypes.byref(n), None) or n.value == 0:
                    return
                if pty.retired:
                    continue                           # a retired pane's own WT keys go nowhere, like the pipe's
                try:
                    pty.write(buf.raw[:n.value])
                except ShimError:
                    return

        def resizer():
            while not stop.wait(0.25):
                size = _console_size(hout)
                if size and size != pty.size:
                    try:
                        pty.resize(*size)
                    except ShimError:
                        continue
                    tee.index()

        return _serve(chair, here, nonce, argv, cwd, key, pty, ln, stop, [lambda: _pump(pty, tee), in_pump, resizer],
                      feed, headless=False, tee=tee, pipe=pipe)
    finally:
        stop.set()
        if pty:
            pty.close()
        if feed:
            feed.close()
        k32.SetConsoleMode(hin, in_mode.value)
        k32.SetConsoleMode(hout, out_mode.value)
        _code_pages(k32, code_pages)


def main(args=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--chair", required=True)
    p.add_argument("--key", default=None, help="the runtime key, c1.g7; the chair itself for a pane before generations")
    p.add_argument("--dir", required=True, help="the chair dir spawn wrote: inject.key in, shim.json out")
    p.add_argument("--nonce", required=True)
    p.add_argument("--cwd", default=None)
    p.add_argument("--pipe", default=None, help="the room-qualified pipe name spawn generated; none is the legacy name")
    p.add_argument("--headless", action="store_true", help="no console: the screen goes to <dir>\\feed.*.vt")
    p.add_argument("--size", default=None, help="headless only: COLSxROWS, default 120x40")
    p.add_argument("argv", nargs=argparse.REMAINDER, help="-- then the vendor command")
    a = p.parse_args(args)
    argv = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
    if not argv:
        p.error("no vendor command after --")
    if a.headless or sys.platform != "win32":
        try:
            cols, rows = (int(n) for n in (a.size or "x".join(map(str, HEADLESS_SIZE))).lower().split("x"))
            return run_headless(a.chair, a.dir, a.nonce, argv, a.cwd, a.key, (cols, rows), a.pipe)
        except Exception as e:       # noqa: BLE001 — nobody sees a headless pane: the report is the only word
            _write_json(pathlib.Path(a.dir) / "shim.json", {"chair": a.chair, "key": a.key or a.chair, "nonce": a.nonce,
                                                            "headless": True, "error": f"{type(e).__name__}: {e}",
                                                            "exit_code": 1, "exited_at": time.time()})
            return 1
    try:
        return run(a.chair, a.dir, a.nonce, argv, a.cwd, a.key, a.pipe)
    except Exception as e:           # noqa: BLE001 — every path, not just ShimError: the pane is all the owner sees
        # The pane stays open on a failure long enough to be read: this line is all the owner gets.
        print(f"\n[room shim] chair {a.chair}: {type(e).__name__}: {e}", flush=True)
        time.sleep(30)
        return 1



# ---- POSIX (macOS, Linux): a pty and a Unix socket where Windows has ConPTY and a named pipe -------------------------
# The pane contract stays PseudoConsole's: size, spawn, read, write, resize, wait, end, retire, close, pid, created,
# retired. The room's own side (Feed, _serve, inject and keys) is shared and unchanged.
if sys.platform != "win32":
    import contextlib
    import errno
    import fcntl
    import pty as _pty
    import shlex
    import signal
    import struct
    import termios

    _SOCKET_DIR = pathlib.Path("/tmp") / f"tsar-{os.getuid()}"

    def _created_at(pid):
        """A process's start time as epoch seconds, from ps. With its pid it is unique for the life of the box."""
        try:
            out = subprocess.run(["ps", "-p", str(int(pid)), "-o", "lstart="], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        if not out:
            return None
        try:
            return int(time.mktime(time.strptime(out, "%a %b %d %H:%M:%S %Y")))     # whole epoch seconds, as a pid's id
        except ValueError:
            return None

    def _zombie(pid):
        try:
            out = subprocess.run(["ps", "-p", str(int(pid)), "-o", "stat="], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        return out.startswith("Z")

    def _alive(pid, created=None):
        if not isinstance(pid, int) or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, OverflowError):   # a pid past C int cannot exist here
            return False
        except PermissionError:
            pass
        if _zombie(pid):
            return False
        return created is None or _created_at(pid) == created

    def _end_by_identity(pid, created, wait_s=5.0, slack=0):
        if not _alive(pid):
            return "gone"
        got = _created_at(pid)
        if created is not None and got is None:
            return f"NOT stopped: no creation time for pid {pid}, so its identity is unproven (recorded {created})"
        if got is not None and abs(got - created) > slack:
            return "reused"

        def send(sig):
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, sig)
                else:
                    os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

        for sig in (signal.SIGTERM, signal.SIGKILL):
            send(sig)
            end = time.monotonic() + wait_s
            while time.monotonic() < end:
                if not _alive(pid):
                    return "stopped"
                time.sleep(0.05)
        return f"NOT stopped: still running {wait_s}s after SIGTERM and SIGKILL"

    def host_window():
        return None

    class _PosixPseudoConsole:
        """One pty and the one child attached to it: the POSIX half of PseudoConsole's contract."""

        def __init__(self, cols, rows):
            self._master, self._slave = _pty.openpty()
            self.size = (cols, rows)
            self._proc = None
            self.pid = self.created = None
            self._wlock = threading.Lock()
            self._closed = False
            self.retired = False
            self._set_size(cols, rows)

        def _set_size(self, cols, rows):
            fcntl.ioctl(self._master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

        def spawn(self, command, cwd=None, env=None):
            argv = shlex.split(command) if isinstance(command, str) else list(command)
            self._proc = subprocess.Popen(argv, stdin=self._slave, stdout=self._slave, stderr=self._slave,
                                          cwd=cwd, env=env, start_new_session=True, close_fds=True)
            os.close(self._slave)
            self._slave = None
            self.pid = self._proc.pid
            self.created = _created_at(self.pid)
            return self.pid

        def write(self, data):
            with self._wlock:
                return os.write(self._master, data)

        def read(self, n=16384):
            """Blocking. b"" means the pty closed."""
            try:
                return os.read(self._master, n)
            except OSError as exc:
                if exc.errno == errno.EIO:       # every slave closed: the child is gone
                    return b""
                raise

        def resize(self, cols, rows):
            self._set_size(cols, rows)
            self.size = (cols, rows)
            with contextlib.suppress(OSError):
                os.killpg(self.pid, signal.SIGWINCH)

        def wait(self, timeout=None):
            if self._proc is None:
                return None
            try:
                return self._proc.wait(timeout)
            except subprocess.TimeoutExpired:
                return None

        def end(self, grace=STOP_GRACE_S):
            if self._proc is not None:
                with contextlib.suppress(OSError):
                    os.killpg(self.pid, signal.SIGTERM)
            code = self.wait(grace)
            if code is None:
                with contextlib.suppress(OSError):
                    os.killpg(self.pid, signal.SIGKILL)
                code = self.wait(5)
            return code

        def retire(self, settle=RETIRE_SETTLE_S, again=RETIRE_AGAIN_S):
            self.retired = True
            self.write(b"\x1b")
            time.sleep(settle)
            killed = self._end_members()
            time.sleep(again)
            killed += self._end_members()
            return {"killed": killed, "left": self._members()}

        def _members(self):
            try:
                out = subprocess.run(["ps", "-o", "pid=", "-g", str(self.pid)], capture_output=True, text=True,
                                     timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                return []
            return [int(line) for line in out.split() if line.isdigit()]

        def _end_members(self):
            killed = []
            for pid in self._members():
                if pid == self.pid:
                    continue
                try:
                    os.kill(pid, signal.SIGKILL)
                    killed.append([pid, ""])
                except ProcessLookupError:
                    pass
            return killed

        def close(self):
            if self._closed:
                return
            self._closed = True
            if self._slave is not None:
                with contextlib.suppress(OSError):
                    os.close(self._slave)
            if self._proc is not None and self._proc.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(self.pid, signal.SIGKILL)
            with contextlib.suppress(OSError):
                os.close(self._master)

    def _free_ram():
        """Physical memory available right now, in bytes: vm_stat on macOS, /proc/meminfo elsewhere."""
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
            page = int(re.search(r"page size of (\d+) bytes", out).group(1)) if "page size of" in out else 4096
            pages = 0
            for line in out.splitlines():
                name, _, value = line.partition(":")
                if name.strip() in ("Pages free", "Pages inactive", "Pages speculative"):
                    pages += int(value.strip().rstrip("."))
            return pages * page
        for line in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
        raise ShimError("cannot read available memory")

    def _process_memory():
        """This process's memory in bytes. POSIX has no per-process PrivateUsage counter: the OS's own peak
        resident set is the stand-in, reported in bytes on macOS and in KiB on Linux."""
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss = rss if sys.platform == "darwin" else rss * 1024
        return {"private": rss, "working_set": rss, "peak_working_set": rss, "pagefile": rss, "peak_pagefile": rss}

    def _private_bytes():
        return _process_memory()["private"]

    def _run_in_job(argv, timeout, *, env, data=b"", cwd=None, what="the child"):
        """POSIX has no job object: the child leads its own new session instead, so a timeout kills the whole
        process group. Same contract as the Windows one: -> (rc, stdout, stderr) with `data` on stdin."""
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                             env=env, start_new_session=True)
        try:
            out, err = p.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(p.pid, signal.SIGKILL)     # the whole group: a child still holding the pipes would keep the drain open
            p.communicate()
            raise
        return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    PseudoConsole = _PosixPseudoConsole
    free_ram = _free_ram
    process_memory = _process_memory
    private_bytes = _private_bytes
    run_in_job = _run_in_job
    created_at = _created_at
    alive = _alive
    end_by_identity = _end_by_identity

if __name__ == "__main__":
    sys.exit(main())
