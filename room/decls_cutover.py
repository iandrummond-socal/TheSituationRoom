"""The relay-declarations cutover (orch#53 S5): move the room's reader from the legacy librarian's anchor_sessions.json to canon_decls.json.

    python -m room.decls_cutover import   --source <anchor_sessions.json> [--folder <machine folder>]     (--source is required: no default)
    python -m room.decls_cutover marker   [same]       create decls_moved (refuses unless the import still verifies)
    python -m room.decls_cutover verify   [same]       compare, change nothing
    python -m room.decls_cutover rollback [--folder]   remove decls_moved, only before the first write to the new store
    python -m room.decls_cutover status   [--folder]   marker, first-write flag, and what every room reports

import and marker REFUSE while any canon_librarian.py process runs (every old librarian is stopped first). import copies every record whose
`decl` is a dict, as the source has it, never over an existing file; it reads the copy back and demands equal records AND equal full
roster.load_declarations rows, else it deletes its copy and refuses. rollback holds the writers' lock and refuses by name once the
`decls_written` flag exists. A room reads the machine store (canon_decls.json) with or without the marker; the marker only opens the store's writes. Exit 0 done, 1 refused.
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys

from . import canon_decls, local_http, registry, roster
from .registry_import import RegistryError, _publish

FIND_LIBRARIANS = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -match 'canon_librarian' } "
                   "| ForEach-Object { $_.ProcessId }")


def running_librarians():
    """-> the pids of every python.exe whose command line names canon_librarian. A scan that fails refuses (fail closed)."""
    posix = os.name != "nt"
    argv = ["ps", "-axo", "pid=,command="] if posix else ["powershell", "-NoProfile", "-Command", FIND_LIBRARIANS]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise RegistryError(f"could not scan for running librarians ({type(exc).__name__}); refusing") from exc
    if done.returncode != 0:
        raise RegistryError(f"the librarian scan failed (rc {done.returncode}); refusing")
    if posix:      # ps prints one "<pid> <command line>" per process; the interpreter is not always named python.exe
        return [int(line.split(None, 1)[0]) for line in done.stdout.splitlines()
                if line.strip() and "canon_librarian" in line]
    return [int(line) for line in done.stdout.split() if line.isdigit()]


def _source(source):
    """The declarations file to import from. P49-13: no default; the caller names it, else this refuses by name."""
    if not source:
        raise RegistryError("name the declarations file to import from with --source <anchor_sessions.json>")
    return pathlib.Path(source)


def _need_stopped():
    pids = running_librarians()
    if pids:
        raise RegistryError(f"canon_librarian.py is still running (pids {pids}); stop every old librarian first")


def _load(path):
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RegistryError(f"{path} is missing; there is nothing to import") from exc
    except (OSError, ValueError) as exc:
        raise RegistryError(f"{path} will not read: {exc}") from exc
    if not isinstance(data, dict):
        raise RegistryError(f"{path} is not a JSON object")
    return data


def _subset(data):
    return {sid: rec for sid, rec in data.items() if isinstance(rec, dict) and isinstance(rec.get("decl"), dict)}


def _check(source, decls):
    """Raise unless the new store carries every declaration record of the source, and the room's parser reads both the same."""
    old, new = _subset(_load(source)), _load(decls.path)
    if old != new:
        raise RegistryError(f"{decls.path} and {source} differ in their declaration records")
    if roster.load_declarations(source) != roster.load_declarations(decls.path):
        raise RegistryError(f"roster.load_declarations reads {decls.path} differently from {source}")
    return len(new)


def import_decls(source=None, decls=None):
    source, decls = _source(source), decls or canon_decls.Decls()
    _need_stopped()
    subset = _subset(_load(source))
    with decls.locked():
        _publish(json.dumps(subset).encode("utf-8"), decls.path)
        try:
            count = _check(source, decls)
        except BaseException:
            decls.path.unlink(missing_ok=True)                # ours, just created
            raise
    return {"action": "imported", "records": count, "dest": str(decls.path)}


def verify(source=None, decls=None):
    source, decls = _source(source), decls or canon_decls.Decls()
    return {"action": "verified", "records": _check(source, decls)}


def set_marker(source=None, decls=None):
    source, decls = _source(source), decls or canon_decls.Decls()
    _need_stopped()
    with decls.locked():
        _check(source, decls)
        try:
            os.close(os.open(decls.marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError as exc:
            raise RegistryError(f"{decls.marker} already exists") from exc
    return {"action": "marked", "marker": str(decls.marker)}


def rollback(decls=None):
    decls = decls or canon_decls.Decls()
    with decls.locked():
        if not canon_decls._present(decls.marker):
            raise RegistryError(f"{decls.marker} is absent; there is nothing to roll back")
        if decls.has_written():
            raise RegistryError(f"rollback refused: {decls.written.name} exists, so the new store has been (or may have been) written; "
                                f"nothing is copied back to the old file")
        decls.marker.unlink()
    return {"action": "rolled back", "note": "the marker is gone, so the store refuses writes until it is set again; rooms still read canon_decls.json"}


def status(decls=None):
    decls = decls or canon_decls.Decls()
    rooms = {}
    for room_id, entry in registry.load().items():
        try:
            identity = local_http.identity(entry["port"])
        except (OSError, ValueError) as exc:
            rooms[room_id] = f"unreadable: {type(exc).__name__}"
            continue
        rooms[room_id] = "down" if identity is None else identity.get("decls_path", "no decls_path (old build)")
    return {"marker": canon_decls._present(decls.marker), "first_write_flag": decls.has_written(),
            "store": str(decls.path), "rooms": rooms, "rooms_off_new_path": decls.rooms_off(decls.path)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("action", choices=("import", "verify", "marker", "rollback", "status"))
    parser.add_argument("--source")
    parser.add_argument("--folder")
    args = parser.parse_args(argv)
    decls = canon_decls.Decls(args.folder)
    try:
        report = {"import": lambda: import_decls(args.source, decls), "verify": lambda: verify(args.source, decls),
                  "marker": lambda: set_marker(args.source, decls), "rollback": lambda: rollback(decls),
                  "status": lambda: status(decls)}[args.action]()
    except (RegistryError, canon_decls.DeclError, OSError) as exc:
        print(f"decls_cutover: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
