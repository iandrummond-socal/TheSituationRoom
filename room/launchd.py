"""room.launchd: the switchboard as a login agent on macOS (the product has a Windows scheduled task for this).

    python -m room.launchd status | install | uninstall [--python P] [--repo DIR] [--dry-run]

`~/Library/LaunchAgents/com.tsar.switchboard.plist` runs `<python> -m room.switchboard` at login, keeps it alive
(KeepAlive: a switchboard that dies silently is worse than one that restarts), and logs beside the app root. The
plist carries the environment first run was given, because the switchboard resolves its profile from it.

Pure stdlib and no room imports: `import room.config` binds a room home, and this module must be usable before any
room exists. `launchctl` is the only external command, and it is injectable for tests.

Refusals are by name and write nothing: a plist that exists without this module's marker is someone else's and is
never overwritten, and a label already loaded under another plist is not replaced silently.
"""
import argparse
import json
import os
import pathlib
import plistlib
import subprocess
import sys

LABEL = "com.tsar.switchboard"
MARKER = "room.launchd"                      # in the plist's Comment: what makes a file ours to replace
LOG = "switchboard.log"


class LaunchdError(RuntimeError):
    """A refusal or a failed step, worded for the person."""


def home() -> pathlib.Path:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise LaunchdError("LOCALAPPDATA is not set; there is no app root to log beside")
    return pathlib.Path(base) / "TSaR"


def plist_path() -> pathlib.Path:
    return pathlib.Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def document(python, repo, env=None):
    """-> the plist as a dict. `env` is the environment the switchboard needs (PYTHONPATH, and a profile's ROOM_*
    when first run was given one); PATH is copied so the daemon finds git and the vendor CLIs."""
    environment = {"PATH": os.environ.get("PATH", "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"),
                   "PYTHONPATH": str(repo), **(env or {})}
    return {"Label": LABEL,
            "Comment": f"{MARKER}: The Rust Room's switchboard; written by python -m room.launchd",
            "ProgramArguments": [str(python), "-m", "room.switchboard"],
            "WorkingDirectory": str(repo),
            "EnvironmentVariables": environment,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ProcessType": "Background",
            "StandardOutPath": str(home() / "app" / LOG),
            "StandardErrorPath": str(home() / "app" / LOG)}


def _text(data):
    return plistlib.dumps(data)


def ours(path) -> bool:
    """True when the file is this module's (its Comment carries the marker). An unreadable file is not ours."""
    try:
        data = plistlib.loads(pathlib.Path(path).read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False
    return MARKER in str(data.get("Comment", ""))


def install(python, repo, env=None, dry_run=False, path=None, run=subprocess.run):
    """Write the agent and load it. -> {"path", "wrote": bool, "loaded": "loaded"|"already loaded"}.
    Refuses when the path holds a plist that is not ours."""
    path = pathlib.Path(path or plist_path())
    if path.exists() and not ours(path):
        raise LaunchdError(f"{path} exists and was not written by this module; remove it yourself if it is stale")
    if dry_run:
        return {"path": str(path), "wrote": False, "loaded": "not loaded (dry run)"}
    path.parent.mkdir(parents=True, exist_ok=True)
    (home() / "app").mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(_text(document(python, repo, env)))
    os.replace(tmp, path)
    return {"path": str(path), "wrote": True, "loaded": load(path, run=run)}


def _launchctl(*argv, run=subprocess.run):
    try:
        return run(["launchctl", *argv], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LaunchdError(f"launchctl {argv[0]} failed to run: {exc}") from exc


def domain():
    return f"gui/{os.getuid()}"


def load(path, run=subprocess.run):
    """bootstrap the agent in this session; an agent already loaded from this plist is left alone. -> "loaded"|"already loaded"."""
    if status(run=run, path=path)["loaded"]:
        return "already loaded"
    done = _launchctl("bootstrap", domain(), str(path), run=run)
    if done.returncode != 0:
        text = ((done.stderr or "") + (done.stdout or "")).strip()
        if "already bootstrapped" in text or "37:" in text:          # EALREADY: loaded by another path or an earlier boot
            return "already loaded"
        raise LaunchdError(f"launchctl bootstrap refused ({done.returncode}): {text[:300]}")
    return "loaded"


def uninstall(path=None, run=subprocess.run):
    """bootout, then remove the file if it is ours. -> {"removed": bool, "unloaded": bool}."""
    path = pathlib.Path(path or plist_path())
    unloaded = False
    if status(run=run, path=path)["loaded"]:
        done = _launchctl("bootout", f"{domain()}/{LABEL}", run=run)
        unloaded = done.returncode == 0
    removed = False
    if path.exists() and ours(path):
        path.unlink()
        removed = True
    return {"removed": removed, "unloaded": unloaded}


def status(run=subprocess.run, path=None):
    """-> {"installed": the plist is ours, "loaded": launchctl knows the label, "detail": pid or state}."""
    path = pathlib.Path(path or plist_path())
    out = {"installed": bool(path.exists() and ours(path)), "loaded": False, "detail": None}
    done = _launchctl("print", f"{domain()}/{LABEL}", run=run)
    if done.returncode == 0:
        out["loaded"] = True
        pid = state = None
        for line in (done.stdout or "").splitlines():
            line = line.strip()
            if pid is None and line.startswith("pid = "):
                pid = line
            elif state is None and line.startswith("state = "):
                state = line
        out["detail"] = pid or state            # a running agent's pid says more than "running"
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("action", choices=("status", "install", "uninstall"))
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--repo", default=str(pathlib.Path(__file__).resolve().parent.parent))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "install":
            out = install(args.python, pathlib.Path(args.repo), dry_run=args.dry_run)
        elif args.action == "uninstall":
            out = uninstall()
        else:
            out = status()
    except LaunchdError as exc:
        print(f"launchd: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
