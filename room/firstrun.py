"""room.firstrun: what a machine with no Setup.exe needs before a chair can boot (macOS has no installer).

    python -m room.firstrun [--yes] [--universal DIR --universal-docs NAME.md ...]
                            [--vendors claude,codex] [--dry-run] [--app-root DIR]

Six steps, each idempotent and each saying what it did:

    0. the profile      room.init's seven files, only on a machine that has none (it never merges or repairs)
    1. <app root>/python.txt        the interpreter every launcher and MCP entry names (room.install's own file)
    2. <app root>/canon_stdio.py    the canon forwarder, from THIS clone (room.install publishes the installed one; there is
                                    no install root on a machine this has not run on)
    3. switchboard flags            `canon: true`, merged into the owner's file and never guessed over
    4. the switchboard              started detached and PROVED: POST /mcp answers initialize as server `tsar`
    5. the `tsar` entry             written for each selected vendor by room.vendor_mcp, which reads it back

🔴 This module imports only what can load with NO profile: room.init, room.flags, room.install, room.vendor_mcp. resolve
and spawn both import room.config, which binds a room home at import and therefore needs the registry step 0 writes — so
the secret folder is spelled here (a test pins it to resolve's) and the detach is four lines (spawn's own, repeated).
A first run that cannot start until the thing it creates exists is not a first run.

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
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import flags as flag_file
from . import init, install, vendor_mcp

PORT = int(os.environ.get("SWITCHBOARD_PORT", "8780"))          # switchboard_port.PORT, read here so firstrun imports no server
PROVE_TIMEOUT_S = 20.0
VENDOR_DEFAULT = ("claude", "codex")
# A person may run on OpenCode Go alone. That vendor needs no entry here: the seat hands its own MCP servers to the agent
# (room.opencode.mcp_servers), so there is nothing in a vendor config to write and no sign-in to ask about.
VENDORS = ("claude", "codex", "opencode")
MCP_VENDORS = ("claude", "codex")
# spawn's own detach, repeated: spawn imports config, which needs the profile step 0 writes.
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000


class FirstRunError(RuntimeError):
    """A refusal or a failed step, worded for the person. Nothing after the failing step runs."""


def _local_appdata():
    """LOCALAPPDATA as the platform spells it: room/userdirs binds it at `import room`, so a caller that imported this module
    already has it. Repeated here only because the message must name a folder, not a variable."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise FirstRunError("LOCALAPPDATA is not set and this platform has no default for it")
    return base


def tsar_dir():
    """The product's data folder, realpath included: macOS /var is a symlink to /private/var, and two spellings of one
    folder are how the profile ended up in two places."""
    return pathlib.Path(os.path.realpath(_local_appdata())) / "TSaR"


def secret_flags_path():
    """The switchboard's flags file, in resolve.switchboard_secret_dir()'s spelling. resolve imports config, which needs a
    profile; a test pins this to resolve's answer on a seeded machine."""
    return tsar_dir() / "switchboard_secret" / flag_file.FILE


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


def seed_profile(universal, docs, product_root, dry_run=False, init_run=None, bundled=False):
    """-> "seeded" | "already seeded". A machine with neither file gets room.init's seven; a machine with any of them and
    not the rest refuses by name, because init never merges or repairs (its own rule, not this module's). `bundled` arms
    the product's own room trigger, so the switchboard has one room to register on this clone."""
    from . import machine_config, registry
    init_run = init_run or init.run
    seeded = machine_config.path().is_file() and registry.machine_path().is_file()
    if seeded:
        return "already seeded"
    if not universal or not docs:
        raise FirstRunError("this machine has no profile yet, and a profile needs the person's own universal docs: pass "
                            "--universal <folder> --universal-docs <name.md>, or run `python -m room.init` with them")
    if dry_run:
        return "seeded"
    try:
        init_run(str(universal), str(product_root), docs, bundled=bundled)
    except init.InitError as exc:
        raise FirstRunError(f"the profile was not seeded ({exc}); a machine that already holds some of room.init's files "
                            "is never repaired in place") from None
    return "seeded"


def pin_codex_build(dry_run=False, found=None, pin_run=None):
    """Pin the Codex build when the CLI is installed. No Codex seat can boot without one ("no Codex build is pinned"),
    and room.pin_codex is the owner of the pin. -> "no codex on PATH" | "already pinned" | "pinned <version>"."""
    import shutil
    from . import machine_config, pin_codex
    pin_run = pin_run or pin_codex.run
    if found is None:
        found = shutil.which("codex")
    if not found:
        return "no codex on PATH"
    if not machine_config.path().is_file():
        return "no profile yet"
    try:
        if (machine_config.load() or {}).get(machine_config.CODEX_PIN_KEY):
            return "already pinned"
    except machine_config.MachineConfigError as exc:
        raise FirstRunError(f"the machine config cannot be read to check the Codex pin: {exc}") from None
    if dry_run:
        return "pinned"
    try:
        out = pin_run()
    except (pin_codex.PinCodexError, machine_config.MachineConfigError) as exc:
        raise FirstRunError(f"the Codex build was not pinned: {exc}") from None
    return f"pinned {out.get('version')}"


STARTER_DOC = "RULES.md"
STARTER_TEXT = """# Rules

This file was written by the first run so the room has somewhere to keep its rules. It is a starter, not
yours yet: replace the text below with what you actually want every chair to know, or run the first run again
pointing it at your own folder.

Answer these in your own words, and keep what matters:

- What is this project, in one paragraph?
- What must a chair never do without asking you?
- How should a chair talk to you, and how should it commit?
"""


def starter_docs(folder):
    """Write a starter rules file into `folder` (never over one that exists) and return (folder, [name]).
    The person is told it is a starter: a chair will read it and say so, which is the honest outcome."""
    folder = pathlib.Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / STARTER_DOC
    if not path.exists():
        path.write_text(STARTER_TEXT, encoding="utf-8")
    return str(folder), [STARTER_DOC]


def prompt_for_docs(stdin=None, stdout=None, starter_folder=None):
    """Ask a person at a terminal for their universal docs, on a machine with no profile. -> (folder, [names]).
    room.init authors none of that content; this asks where theirs is, and offers a starter if they have none."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    stdout.write("\nThis machine has no profile yet. room.init needs your universal docs (the rules file a chair is\n"
                 "given, in your words) and authors none of them.\n\n")
    stdout.write("Folder holding them (Enter to have a starter written for you): ")
    stdout.flush()
    folder = (stdin.readline() or "").strip()
    if not folder:
        folder = str(starter_folder) if starter_folder else None
        if not folder:
            raise FirstRunError("no folder was given; run again with --universal <folder> --universal-docs <name.md>")
        stdout.write(f"File names (Enter for the starter, {STARTER_DOC}): ")
        stdout.flush()
        names = (stdin.readline() or "").split()
        if names != [STARTER_DOC] and names:
            return folder, names
        written, docs = starter_docs(folder)
        stdout.write(f"A starter {docs[0]} was written in {written}; edit it before a chair relies on it.\n")
        return written, docs
    stdout.write("File names in it, space separated (for example RULES.md): ")
    stdout.flush()
    names = (stdin.readline() or "").split()
    if not names:
        raise FirstRunError("no doc names were given; run again with --universal <folder> --universal-docs <name.md>")
    return folder, names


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


def _detached(argv, log, env=None):
    """spawn._launch_headless's shape, without importing spawn: a new session on POSIX, creation flags on Windows."""
    with open(log, "ab") as stream:
        if sys.platform == "win32":
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, close_fds=True, env=env,
                                    creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW)
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, close_fds=True, env=env,
                                start_new_session=True)


def switchboard_env(product_root):
    """The switchboard's environment. On a machine with no profile the registry has no row, and room/config.py binds
    ROOM_HOME at import from that row — so the switchboard cannot boot before a room exists (measured 12-9: `room 'tsar'
    has no row`). Give it the dev room's default home; once a row exists, ROOM_HOME is left alone and the row answers."""
    env = {**os.environ, "PYTHONPATH": str(product_root)}
    if not env.get("ROOM_HOME"):
        from . import registry
        project = env.get("ROOM_ID", "tsar")
        try:
            registry.stored(project)
        except registry.RegistryError:
            env["ROOM_HOME"] = str(registry.default_home(project))
    return env


AGENT_ENV = ("ROOM_HOME", "ROOM_REGISTRY", "ROOM_MACHINE_CONFIG", "ROOM_ID", "SWITCHBOARD_PORT")


def _agent_env(env):
    """The plist's EnvironmentVariables: only the profile's own variables. A plist is a readable file, so tokens and the
    rest of the daemon's environment never go in it (PATH and PYTHONPATH are added by room.launchd)."""
    return {name: env[name] for name in AGENT_ENV if env.get(name)}


def start_switchboard(app_root, product_root, dry_run=False, port=PORT, login_agent=None, env=None):
    """-> "already up" | "started" | "started (login agent)". On macOS the agent is the preferred start: it is what
    brings the switchboard back after a reboot. A port already served keeps whatever serves it and only installs the
    agent for the next login. `login_agent` None means "yes on macOS, no elsewhere"."""
    login_agent = (sys.platform == "darwin") if login_agent is None else login_agent
    env = env or switchboard_env(product_root)
    if login_agent:
        from . import launchd
        if listening(port):
            try:
                inner = launchd.install(sys.executable, product_root, env=_agent_env(env), dry_run=dry_run)
            except launchd.LaunchdError as exc:
                return f"already up; the login agent was not installed ({exc})"
            return f"already up; login agent {inner['loaded']}"
        if dry_run:
            return "started (login agent)"
        try:
            launchd.install(sys.executable, product_root, env=_agent_env(env))
        except launchd.LaunchdError as exc:
            raise FirstRunError(f"the switchboard's login agent was not installed: {exc}") from None
        wait_for_port(port)
        return "started (login agent)"
    if listening(port):
        return "already up"
    if dry_run:
        return "started"
    argv = [sys.executable, "-m", "room.switchboard"]
    try:
        _detached(argv, pathlib.Path(app_root) / "switchboard.log", env={**env, "PYTHONPATH": str(product_root)})
    except OSError as exc:
        raise FirstRunError(f"the switchboard would not start: {exc}") from exc
    return "started"


def wait_for_port(port=PORT, timeout=PROVE_TIMEOUT_S):
    """Block until something listens on the port, or refuse by name. launchd's own start is quick but not instant."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if listening(port):
            return True
        time.sleep(0.25)
    raise FirstRunError(f"nothing listened on 127.0.0.1:{port} within {timeout:g}s after the login agent was loaded; "
                        f"see {install.default_root() / 'switchboard.log'}")


def run(repo, app_root=None, secret_flags=None, vendors=VENDOR_DEFAULT, dry_run=False, replace_forwarder=False,
        replace_python=False, universal=None, docs=None, vendor_run=None, starter=None, prover=None, profile_run=None,
        bundled=False, login_agent=None, pin_run=None):
    """-> the report. Raises FirstRunError before any vendor write when a step it depends on failed."""
    repo = pathlib.Path(repo)
    out = {"app_root": str(app_root) if app_root else None, "dry_run": dry_run}
    out["profile"] = seed_profile(universal, docs, repo, dry_run, profile_run, bundled)      # step 0: a bare machine gets a profile
    app_root = pathlib.Path(app_root or install.default_root())
    out["app_root"] = str(app_root)
    secret_flags = pathlib.Path(secret_flags or secret_flags_path())
    vendor_run = vendor_run or vendor_mcp.run
    starter = starter or start_switchboard
    prover = prover or prove_canon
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
    wanted = [name for name in vendors if name in MCP_VENDORS]
    out["codex_pin"] = (pin_codex_build(dry_run, pin_run=pin_run) if "codex" in vendors else "not selected")
    out["vendors"] = {name: "not needed: the seat supplies its own MCP servers" for name in vendors if name not in wanted}
    if dry_run:
        out["switchboard"] = "not started (dry run)"
        out["canon"] = "not asked (dry run)"
        out["vendors"] = {name: "not written (dry run)" for name in vendors}
        return out
    out["switchboard"] = starter(app_root, repo, dry_run) if login_agent is None else \
        starter(app_root, repo, dry_run, login_agent=login_agent)
    out["canon"] = prover()
    if wanted:
        out["vendors"].update(vendor_run(set(wanted), python=str(sys.executable),
                                         forwarder=str(app_root / install.STDIO_LAUNCHER), flag=True))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--yes", action="store_true", help="the person agreed to the vendor entries being written")
    parser.add_argument("--vendors", default=",".join(VENDOR_DEFAULT))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--app-root")
    parser.add_argument("--secret-flags")
    parser.add_argument("--repo", help="the clone to run canon from (default: this checkout)")
    parser.add_argument("--starter-docs", action="store_true",
                        help="write a starter rules file under the product's data folder and use it")
    parser.add_argument("--universal", help="the folder of the person's universal docs (a machine with no profile only)")
    parser.add_argument("--universal-docs", nargs="+", metavar="NAME.md")
    parser.add_argument("--bundled-room", action="store_true",
                        help="on a machine with no profile, also arm the product's own room trigger")
    parser.add_argument("--no-login-agent", action="store_true",
                        help="start the switchboard detached instead of as a macOS login agent")
    parser.add_argument("--replace-forwarder", action="store_true")
    parser.add_argument("--replace-python", action="store_true")
    args = parser.parse_args(argv)
    vendors = tuple(v for v in args.vendors.split(",") if v)
    bad = [v for v in vendors if v not in VENDORS]
    if bad or not vendors:
        print(f"firstrun: --vendors takes any of {', '.join(VENDORS)}, got {args.vendors!r}", file=sys.stderr)
        return 2
    repo = pathlib.Path(args.repo) if args.repo else pathlib.Path(__file__).resolve().parent.parent
    try:
        if not args.universal and not args.universal_docs:
            if args.starter_docs:
                if args.dry_run:
                    # A dry run plans the starter, it does not write one: the same answers, no file.
                    args.universal, args.universal_docs = str(tsar_dir() / "universal"), [STARTER_DOC]
                else:
                    args.universal, args.universal_docs = starter_docs(tsar_dir() / "universal")
            elif not args.dry_run and sys.stdin.isatty() and sys.stdout.isatty():
                # the shell opens a Terminal for exactly this; Enter offers a starter instead of a dead end
                args.universal, args.universal_docs = prompt_for_docs(starter_folder=tsar_dir() / "universal")
        if not args.dry_run and any(v in MCP_VENDORS for v in vendors):
            vendor_mcp.signed_in(args.yes, sys.stdin, sys.stdout)      # the same yes as vendor_mcp's own step
        report = run(repo, args.app_root, args.secret_flags, vendors, args.dry_run, args.replace_forwarder,
                     args.replace_python, args.universal, args.universal_docs, bundled=args.bundled_room,
                     login_agent=(False if args.no_login_agent else None))
    except (FirstRunError, vendor_mcp.VendorError) as exc:
        print(f"firstrun: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0 if not any(str(v).startswith("refused") for v in (report.get("vendors") or {}).values()) else 1


if __name__ == "__main__":
    sys.exit(main())
