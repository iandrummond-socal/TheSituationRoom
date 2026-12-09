"""orch#411 / P49-35: where a CLI the room runs lives, for a daemon whose PATH is not the person's.

A Task Scheduler launch carries the PATH its task was made with, and the claude native installer puts claude.exe in ~\\.local\\bin without
ever adding that folder to the User PATH. find() asks the daemon's own PATH, then the machine and user PATH as Windows holds them now
(gh_remote.current_which), then, for claude only, that one folder. None when nobody has it: the caller says so by name.
"""
import pathlib
import sys

from . import gh_remote, preview_setup


def find(name):
    if preview_setup.vendor_selected(name):                    # a friends-preview machine: its recorded, pinned CLI or none, never whatever is on the PATH
        exe = preview_setup.vendor_exe(name)
        return str(exe) if exe else None
    found = gh_remote.current_which(name)
    if found or name != "claude":
        return found
    native = pathlib.Path.home() / ".local" / "bin" / ("claude.exe" if sys.platform == "win32" else "claude")
    return str(native) if native.is_file() else None
