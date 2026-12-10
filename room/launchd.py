"""room.launchd: the product's per-user agents on macOS (the product has Windows services and a scheduled task for this).

    python -m room.launchd status | install | uninstall [--python P] [--repo DIR] [--dry-run]

`~/Library/LaunchAgents/<label>.plist` runs one agent at login and keeps it alive (KeepAlive: an agent that
dies silently is worse than one that restarts), and logs beside the app root. The plist carries the
environment first run was given, because the process resolves its profile from it.

Three agents share this module: the switchboard (`com.tsar.switchboard`), the push broker
(`com.tsar.push-broker`) and the push client (`com.tsar.push-client`). The push pair is installed by
`tools/push_broker_admin.py`, which reuses `document`, `install`, `start`, `stop`, `status` and `uninstall`
with its own `Agent`.

Pure stdlib and no room imports: `import room.config` binds a room home, and this module must be usable
before any room exists. `launchctl` is the only external command, and it is injectable for tests.

Refusals are by name and write nothing: a plist that exists without this module's marker is someone
else's and is never overwritten, and a label already loaded under another plist is not replaced silently.
"""
import argparse
import dataclasses
import json
import os
import pathlib
import plistlib
import subprocess
import sys

MARKER = "room.launchd"                      # in the plist's Comment: what makes a file ours to replace


class LaunchdError(RuntimeError):
    """A refusal or a failed step, worded for the person."""


@dataclasses.dataclass(frozen=True)
class Agent:
    """One login agent: its launchd label, the module argv after the python executable, and its log name."""
    label: str
    argv: tuple
    log: str


SWITCHBOARD = Agent("com.tsar.switchboard", ("-m", "room.switchboard"), "switchboard.log")
PUSH_BROKER = Agent("com.tsar.push-broker", ("-m", "pushbroker.service", "run", "broker"), "push-broker.log")
PUSH_CLIENT = Agent("com.tsar.push-client", ("-m", "pushbroker.service", "run", "client"), "push-client.log")
LABEL = SWITCHBOARD.label
LOG = SWITCHBOARD.log


def home() -> pathlib.Path:
    """The product's app root. LOCALAPPDATA when a caller set it (room.userdirs does on macOS),
    else the platform's own data directory: macOS is ~/Library/Application Support."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        if sys.platform == "darwin":
            base = str(pathlib.Path.home() / "Library" / "Application Support")
        else:
            raise LaunchdError("LOCALAPPDATA is not set; there is no app root to log beside")
    return pathlib.Path(base) / "TSaR"


def plist_path(agent=SWITCHBOARD) -> pathlib.Path:
    return pathlib.Path.home() / "Library" / "LaunchAgents" / f"{agent.label}.plist"


def document(python, repo, env=None, agent=SWITCHBOARD):
    """-> the plist as a dict. `env` is the environment the agent needs (PYTHONPATH, and a profile's ROOM_*
    when first run was given one); PATH is copied so the process finds git and the vendor CLIs."""
    environment = {"PATH": os.environ.get("PATH", "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"),
                   "PYTHONPATH": str(repo), **(env or {})}
    return {"Label": agent.label,
            "Comment": f"{MARKER}: {agent.label}; written by python -m room.launchd",
            "ProgramArguments": [str(python), *agent.argv],
            "WorkingDirectory": str(repo),
            "EnvironmentVariables": environment,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ProcessType": "Background",
            "StandardOutPath": str(home() / "app" / agent.log),
            "StandardErrorPath": str(home() / "app" / agent.log)}


def _text(data):
    return plistlib.dumps(data)


def ours(path) -> bool:
    """True when the file is this module's (its Comment carries the marker). An unreadable file is not ours."""
    try:
        data = plistlib.loads(pathlib.Path(path).read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False
    return MARKER in str(data.get("Comment", ""))


def install(python, repo, env=None, dry_run=False, path=None, run=subprocess.run, agent=SWITCHBOARD):
    """Write the agent and load it. -> {"path", "wrote": bool, "loaded": "loaded"|"already loaded"}.
    Refuses when the path holds a plist that is not ours."""
    path = pathlib.Path(path or plist_path(agent))
    if path.exists() and not ours(path):
        raise LaunchdError(f"{path} exists and was not written by this module; remove it yourself if it is stale")
    if dry_run:
        return {"path": str(path), "wrote": False, "loaded": "not loaded (dry run)"}
    path.parent.mkdir(parents=True, exist_ok=True)
    (home() / "app").mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(_text(document(python, repo, env, agent)))
    os.replace(tmp, path)
    return {"path": str(path), "wrote": True, "loaded": load(path, run=run, agent=agent)}


def _launchctl(*argv, run=subprocess.run):
    try:
        return run(["launchctl", *argv], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LaunchdError(f"launchctl {argv[0]} failed to run: {exc}") from exc


def domain():
    return f"gui/{os.getuid()}"


def load(path, run=subprocess.run, agent=SWITCHBOARD):
    """bootstrap the agent in this session; an agent already loaded from this plist is left alone. -> "loaded"|"already loaded"."""
    if status(run=run, path=path, agent=agent)["loaded"]:
        return "already loaded"
    done = _launchctl("bootstrap", domain(), str(path), run=run)
    if done.returncode != 0:
        text = ((done.stderr or "") + (done.stdout or "")).strip()
        if "already bootstrapped" in text or "37:" in text:          # EALREADY: loaded by another path or an earlier boot
            return "already loaded"
        raise LaunchdError(f"launchctl bootstrap refused ({done.returncode}): {text[:300]}")
    return "loaded"


def start(agent=SWITCHBOARD, run=subprocess.run, path=None):
    """(Re)start an agent: load its plist if it is not loaded, then kickstart -k so a running instance restarts."""
    path = pathlib.Path(path or plist_path(agent))
    if not status(run=run, path=path, agent=agent)["loaded"]:
        load(path, run=run, agent=agent)
    done = _launchctl("kickstart", "-k", f"{domain()}/{agent.label}", run=run)
    if done.returncode != 0:
        text = ((done.stderr or "") + (done.stdout or "")).strip()
        raise LaunchdError(f"launchctl kickstart refused ({done.returncode}): {text[:300]}")
    return "started"


def stop(agent=SWITCHBOARD, run=subprocess.run):
    """Stop and unload the agent for this session. The plist stays, so the next login (or load) starts it again."""
    done = _launchctl("bootout", f"{domain()}/{agent.label}", run=run)
    if done.returncode != 0:
        text = ((done.stderr or "") + (done.stdout or "")).strip()
        if "No such process" in text or "113:" in text or done.returncode == 113:
            return "not loaded"
        raise LaunchdError(f"launchctl bootout refused ({done.returncode}): {text[:300]}")
    return "stopped"


def uninstall(path=None, run=subprocess.run, agent=SWITCHBOARD):
    """bootout, then remove the file if it is ours. -> {"removed": bool, "unloaded": bool}."""
    path = pathlib.Path(path or plist_path(agent))
    unloaded = False
    if status(run=run, path=path, agent=agent)["loaded"]:
        done = _launchctl("bootout", f"{domain()}/{agent.label}", run=run)
        unloaded = done.returncode == 0
    removed = False
    if path.exists() and ours(path):
        path.unlink()
        removed = True
    return {"removed": removed, "unloaded": unloaded}


def status(run=subprocess.run, path=None, agent=SWITCHBOARD):
    """-> {"installed": the plist is ours, "loaded": launchctl knows the label, "detail": pid or state}."""
    path = pathlib.Path(path or plist_path(agent))
    out = {"installed": bool(path.exists() and ours(path)), "loaded": False, "detail": None}
    done = _launchctl("print", f"{domain()}/{agent.label}", run=run)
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
