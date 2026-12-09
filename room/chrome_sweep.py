"""oc#279: when a managed seat is REMOVED, stop the throwaway headless test Chromes left on its builder worktrees.

    roots = chrome_sweep.roots_of(chair)          the worktrees bound to `chair`, resolved: read BEFORE the seat is vacated
    report = chrome_sweep.sweep(roots)            -> {"stopped": [pid], "gone": [pid], "failed": [[pid, why]], "skipped": [...]}

Why this and not a walk of the chair's process tree: a Chrome started from a chair's tool shell is in no job and its starter
has exited (run_page.mjs after a hard kill, or the Start-Process form rules.toml allows), so it has no live parent to follow.
What the room relies on instead is the marker: a throwaway Chrome's --user-data-dir sits under a worktree. That is the
convention its launchers follow, not a rule the room enforces: a profile directly in _scratch/wt, or outside every worktree,
is never swept (the safe direction). The marker plus --headless is the whole selection. A Chrome that fails any test is left alone, the owner's own included:
  · image is chrome.exe and the command line was readable;
  · it is a browser (no --type=); renderers, GPU and utility processes are reached only through their browser;
  · exactly one --user-data-dir, in the `=` spelling, resolved strictly inside one of `roots` (a duplicate, a spaced spelling
    or an unclosed quote is ambiguous; the command line is parsed as Windows parses it, CommandLineToArgvW);
  · every --headless switch is `--headless` or `--headless=new`, and there is at least one.
Each stop runs on ONE handle (shim.end_by_identity: creation time checked on the handle that is then terminated), children
before their browser, a child only when it was created after its parent and the parent is still the process first read
(live(pid, created) is checked before any of its children are followed).

SCOPE: terminal cleanup, called from managed-seat removal only. A leaked Chrome stays through plain stops, retires and
handoffs until the chair is finally removed; this is not a routine reclaim.
"""
import ctypes
import json
import subprocess
import sys
from ctypes import wintypes

from . import config, resolve, shim, worktrees

IMAGE = "chrome.exe"
HEADLESS_OK = ("--headless", "--headless=new")
PROFILE = "--user-data-dir"
SAME_TICKS = 10_000                       # 1 ms of FILETIME: WMI's CreationDate is microseconds, a handle's is 100 ns
_CIM = ("Get-CimInstance Win32_Process -Filter \"Name='%IMAGE%'\" | Select-Object ProcessId,ParentProcessId,CommandLine,"
        "@{n='Created';e={$_.CreationDate.ToFileTimeUtc()}} | ConvertTo-Json -Compress")
_OUTCOME = {"stopped": "stopped", "gone": "gone", "reused": "skipped"}       # anything else is a failed stop

_shell32 = ctypes.WinDLL("shell32", use_last_error=True) if sys.platform == "win32" else shim.k32
_shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
_shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
shim.k32.LocalFree.argtypes = [ctypes.c_void_p]


def roots_of(chair, repo=None):
    """The resolved paths of the worktrees bound to `chair`. WorktreeError propagates: the caller reports it."""
    return worktrees.roots_of(chair, str(repo or config.PROJECT_DIR))


def _ps(script):
    """`script`'s stdout, decoded as UTF-8: PowerShell otherwise writes the OEM code page, which a text-mode read decodes
    with the ANSI one. A byte that is not UTF-8 becomes U+FFFD, so one odd command line costs its own row, not the sweep."""
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                           "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); " + script],
                          capture_output=True, encoding="utf-8", errors="replace", timeout=60, check=True).stdout.strip()


def _cim(image):
    """-> [{"ProcessId", "ParentProcessId", "CommandLine", "Created"}] from one CIM read; Created is a FILETIME."""
    out = _ps(_CIM.replace("%IMAGE%", image))
    rows = json.loads(out) if out else []
    return [rows] if isinstance(rows, dict) else rows


def snapshot(image=IMAGE):
    """-> [{"pid", "ppid", "cmd", "created"}] for every `image` process. `created` is read from the process's own handle (the
    FILETIME shim.end_by_identity compares) and must agree with the CreationDate in the SAME CIM row: a pid reused between
    the two reads pairs one process's command line with another's handle, and that row is dropped, never kept."""
    snap = []
    for r in _cim(image):
        try:
            cim_created = int(r["Created"])
        except (KeyError, TypeError, ValueError):
            continue                      # no readable CreationDate: the row's identity is unproven, so it is never kept
        created = _created(r["ProcessId"])
        if created is not None and abs(created - cim_created) <= SAME_TICKS:
            snap.append({"pid": r["ProcessId"], "ppid": r["ParentProcessId"], "cmd": r.get("CommandLine"), "created": created})
    return snap


def _created(pid):
    h = shim.k32.OpenProcess(shim.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        return shim.created_at(h)
    finally:
        shim.k32.CloseHandle(h)


def _balanced(cmd):
    """Whether every quote in `cmd` closes, by the Windows rules: 2n backslashes + quote is n backslashes and a toggle, 2n+1
    is n backslashes and a literal quote. CommandLineToArgvW itself never refuses an open quote."""
    quoted, i = False, 0
    while i < len(cmd):
        if cmd[i] == "\\":
            j = i
            while j < len(cmd) and cmd[j] == "\\":
                j += 1
            if j < len(cmd) and cmd[j] == '"':
                if (j - i) % 2 == 0:
                    quoted = not quoted
                i = j + 1
            else:
                i = j
        elif cmd[i] == '"':
            quoted, i = not quoted, i + 1
        else:
            i += 1
    return not quoted


def _args(cmd):
    """`cmd` as Windows parses it (CommandLineToArgvW), or None when it is empty, unreadable or has an unclosed quote."""
    if not cmd or not _balanced(cmd):
        return None
    n = ctypes.c_int(0)
    argv = _shell32.CommandLineToArgvW(cmd, ctypes.byref(n))
    if not argv:
        return None
    try:
        return [argv[i] for i in range(n.value)]
    finally:
        shim.k32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))


def matches(row, roots):
    """Whether `row` is a throwaway headless browser on a profile under one of `roots`."""
    args = _args(row.get("cmd") or "")
    if not args or any(a.lower().startswith("--type=") for a in args):
        return False
    spellings = [a for a in args if a.lower() == PROFILE or a.lower().startswith(PROFILE + "=")]
    heads = [a.lower() for a in args if a.lower().startswith("--headless")]
    if len(spellings) != 1 or "=" not in spellings[0] or not heads or any(h not in HEADLESS_OK for h in heads):
        return False                      # one profile in the `=` spelling only; the spaced spelling is ambiguity, not a profile
    profile = spellings[0].split("=", 1)[1]
    where = resolve.real(profile) if profile else None
    return bool(where) and any(where != r and resolve.inside(where, r) for r in roots)


def _below(snap, root, live):
    """`root`'s descendants, deepest first: each was created after its parent, and a parent is followed only while it is
    still the process first read (live(pid, created)), so an exited or reused parent authorizes nothing under it."""
    if not live(root["pid"], root["created"]):
        return []
    out = []
    for k in (r for r in snap if r["ppid"] == root["pid"] and r["created"] > root["created"]):
        out += _below(snap, k, live)
        out.append(k)
    return out


def sweep(roots, snap=None, end=shim.end_by_identity, live=shim.alive):
    """Stop the matched Chromes. `snap` (default: now), `end` and `live` are the test seams. -> the report; a failed stop is
    named in "failed" and is never counted as stopped."""
    report = {"stopped": [], "gone": [], "failed": [], "skipped": []}
    if not roots:
        return report
    snap = snapshot() if snap is None else snap
    for browser in (r for r in snap if matches(r, roots)):
        if not live(browser["pid"], browser["created"]):
            report["gone"].append(browser["pid"])
            continue
        for row in [*_below(snap, browser, live), browser]:
            result = end(row["pid"], row["created"])
            if result in _OUTCOME:
                report[_OUTCOME[result]].append(row["pid"])
            else:
                report["failed"].append([row["pid"], result])
    return report
