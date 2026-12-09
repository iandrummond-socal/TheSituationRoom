"""room.firstrun: what a machine with no Setup.exe needs before a chair can boot (macOS has no installer).

    python -m room.firstrun [--yes] [--vendors claude,codex] [--dry-run] [--app-root DIR]

Five steps, each idempotent and each saying what it did:

    1. <app root>/python.txt        the interpreter every launcher and MCP entry names (room.install's own file)
    2. <app root>/canon_stdio.py    the canon forwarder, from THIS clone (room.install publishes the installed one; there is
                                    no install root on a machine this has not run on)
    3. switchboard flags            `canon: true`, merged into the owner's file and never guessed over
    4. the switchboard              started detached and PROVED: POST /mcp answers initialize as server `tsar`
    5. the `tsar` entry             written for each selected vendor by room.vendor_mcp, which reads it back

Nothing is written to a vendor config unless the person said yes: `--yes`, or a typed yes on a terminal. A machine that
already has the right files is left alone. The canon proof comes BEFORE the entries, so a broken switchboard never leaves
a vendor pointing at a route that is not there.

Why a forwarder from the clone rather than room.install's: `canon_stdio_launch.py` deliberately refuses to fall back to a
checkout, and it needs `current.txt` naming an installed version. A machine running the clone has no version to name, so
this publishes a forwarder that imports the clone by absolute path and says so in its own docstring. Install once and
room.install's launcher replaces this file.
"""
import argparse
import json
import os
import pathlib
import socket
import sys
import time
import urllib.error
import urllib.request

from . import flags as flag_file
from . import install, resolve, spawn, vendor_mcp

PORT = int(os.environ.get("SWITCHBOARD_PORT", "8780"))          # switchboard_port.PORT, read here so firstrun imports no server
PROVE_TIMEOUT_S = 20.0
VENDOR_DEFAULT = ("claude", "codex")


class FirstRunError(RuntimeError):
    """A refusal or a failed step, worded for the person. Nothing after the failing step runs."""


def forwarder_text(repo):
    """The canon forwarder's source: standalone (stdlib only) and honest about being the clone's, not an installed version."""
    return (f'"""The canon forwarder room.firstrun published from a clone (no install root on this machine).\n\n'
            f'It puts {repo} first on sys.path and runs room.canon_stdio there. `room.install` replaces this file with the\n'
            f'installed launcher once a version exists; nothing else reads it.\n"""\n'
            f"import sys\n\n"
            f"REPO = {str(repo)!r}\n"
            f"sys.path.insert(0, REPO)\n\n"
            f"from room.canon_stdio import main  # noqa: E402\n\n"
            f"raise SystemExit(main())\n")


def enable_canon(path, dry_run=False):
    """Set `canon: true` in the switchboard's flags file, keeping every other key. -> "written" | "unchanged".
    An unreadable or invalid file refuses by name: a flag is the owner's file, never repaired silently."""
    path = pathlib.Path(path)
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise FirstRunError(f"{path} cannot be read as flags ({type(exc).__name__}); fix or remove it and run again") from None
    if not isinstance(current, dict):
        raise FirstRunError(f"{path} is not a JSON object of flags; fix or remove it and run again")
    unknown = sorted(set(current) - set(flag_file.SWITCHBOARD_KEYS))
    if unknown:
        raise FirstRunError(f"{path} names flags this build does not know ({', '.join(unknown)}); fix it and run again")
    not_bool = sorted(name for name, value in current.items() if not isinstance(value, bool))
    if not_bool:
        raise FirstRunError(f"{path} has a flag that is not true or false ({', '.join(not_bool)}); fix it and run again")
    if current.get("canon") is True:
        return "unchanged"
    wanted = {**current, "canon": True}
    if dry_run:
        return "written"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(wanted, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    flag_file.load(path, flag_file.SWITCHBOARD_KEYS)        # the owner's loader is the judge: a bad write fails here
    return "written"


def write_text(path, text, dry_run=False, replace=False):
    """-> "written" | "unchanged" | "different". A file that already holds other text is not replaced unless `replace`."""
    path = pathlib.Path(path)
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == text:
                return "unchanged"
        except (OSError, UnicodeDecodeError):
            return "different"
        if not replace:
            return "different"
    if dry_run:
        return "written"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return "written"


def listening(port=PORT, host="127.0.0.1", timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def prove_canon(port=PORT, timeout=PROVE_TIMEOUT_S):
    """POST /mcp's initialize and demand the product's own answer. -> the server name. Raises FirstRunError naming what came back."""
    deadline = time.monotonic() + timeout
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "room.firstrun", "version": "1"}}}).encode("utf-8")
    last = None
    while time.monotonic() < deadline:
        if listening(port):
            try:
                request = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=body, method="POST",
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=5) as answer:       # noqa: S310 — loopback, our own port
                    payload = json.loads(answer.read(1 << 20).decode("utf-8"))
                name = ((payload.get("result") or {}).get("serverInfo") or {}).get("name")
                if name == "tsar":
                    return name
                last = f"the route answered as {name!r}, not 'tsar'"
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
        time.sleep(0.25)
    raise FirstRunError(f"the switchboard's canon route did not answer on 127.0.0.1:{port}"
                        f"{f' ({last})' if last else ''}; canon is off or the switchboard is not up")


def start_switchboard(app_root, product_root, dry_run=False, port=PORT):
    """-> "already up" | "started". A fresh start is detached, logs beside the app root, and is proved by the caller."""
    if listening(port):
        return "already up"
    if dry_run:
        return "started"
    argv = [sys.executable, "-m", "room.switchboard"]
    try:
        # PYTHONPATH rather than a cwd: _launch_headless takes an environment and detaches the same way on both platforms.
        spawn._launch_headless(argv, pathlib.Path(app_root) / "switchboard.log",
                               env={**os.environ, "PYTHONPATH": str(product_root)})
    except OSError as exc:
        raise FirstRunError(f"the switchboard would not start: {exc}") from exc
    return "started"


def run(repo, app_root=None, secret_flags=None, vendors=VENDOR_DEFAULT, dry_run=False, replace_forwarder=False,
        replace_python=False, vendor_run=None, starter=None, prover=None):
    """-> the report. Raises FirstRunError before any vendor write when a step it depends on failed."""
    repo = pathlib.Path(repo)
    app_root = pathlib.Path(app_root or install.default_root())
    secret_flags = pathlib.Path(secret_flags or (resolve.switchboard_secret_dir() / flag_file.FILE))
    vendor_run = vendor_run or vendor_mcp.run
    starter = starter or start_switchboard
    prover = prover or prove_canon
    out = {"app_root": str(app_root), "dry_run": dry_run}
    python_file = app_root / "python.txt"
    out["python"] = write_text(python_file, str(sys.executable) + "\n", dry_run, replace=replace_python)
    if out["python"] == "different":
        raise FirstRunError(f"{python_file} already names another interpreter (an install's own); use that install, or pass "
                            "--replace-python to point it at this one")
    out["forwarder"] = write_text(app_root / install.STDIO_LAUNCHER, forwarder_text(repo), dry_run, replace=replace_forwarder)
    if out["forwarder"] == "different":
        raise FirstRunError(f"{app_root / install.STDIO_LAUNCHER} already holds a different forwarder (an install's own?); "
                            "pass --replace-forwarder to publish this clone's")
    out["canon_flag"] = enable_canon(secret_flags, dry_run)
    if dry_run:
        out["switchboard"] = "not started (dry run)"
        out["canon"] = "not asked (dry run)"
        out["vendors"] = {name: "not written (dry run)" for name in vendors}
        return out
    out["switchboard"] = starter(app_root, repo, dry_run)
    out["canon"] = prover()
    out["vendors"] = vendor_run(set(vendors), python=str(sys.executable), forwarder=str(app_root / install.STDIO_LAUNCHER),
                                flag=True)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--yes", action="store_true", help="the person agreed to the vendor entries being written")
    parser.add_argument("--vendors", default=",".join(VENDOR_DEFAULT))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--app-root")
    parser.add_argument("--secret-flags")
    parser.add_argument("--repo", help="the clone to run canon from (default: this checkout)")
    parser.add_argument("--replace-forwarder", action="store_true")
    parser.add_argument("--replace-python", action="store_true")
    args = parser.parse_args(argv)
    vendors = tuple(v for v in args.vendors.split(",") if v)
    bad = [v for v in vendors if v not in VENDOR_DEFAULT]
    if bad or not vendors:
        print(f"firstrun: --vendors takes {' and '.join(VENDOR_DEFAULT)}, got {args.vendors!r}", file=sys.stderr)
        return 2
    repo = pathlib.Path(args.repo) if args.repo else pathlib.Path(__file__).resolve().parent.parent
    try:
        if not args.dry_run:
            vendor_mcp.signed_in(args.yes, sys.stdin, sys.stdout)      # the same yes as vendor_mcp's own step
        report = run(repo, args.app_root, args.secret_flags, vendors, args.dry_run, args.replace_forwarder,
                     args.replace_python)
    except (FirstRunError, vendor_mcp.VendorError) as exc:
        print(f"firstrun: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0 if not any(str(v).startswith("refused") for v in (report.get("vendors") or {}).values()) else 1


if __name__ == "__main__":
    sys.exit(main())
