"""Where the product's per-user data lives, on every platform.

TSaR's layout is spelled in Windows names throughout (`%LOCALAPPDATA%\\TSaR\\...`).
Windows provides LOCALAPPDATA itself. On macOS and Linux bind_environment() sets it
once, before any store reads it, to the platform's own data directory, so the
product keeps one spelling of its paths instead of a branch in every module.

macOS   ~/Library/Application Support
Linux   $XDG_DATA_HOME, else ~/.local/share
"""
import os
import sys


def local_appdata():
    """The per-user data base, without the product's TSaR folder."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return base
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support")
    if sys.platform == "win32":
        return os.path.join(home, "AppData", "Local")
    return os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")


def bind_environment():
    """Set LOCALAPPDATA on a platform that does not, unless a caller already chose one."""
    if sys.platform != "win32" and not os.environ.get("LOCALAPPDATA"):
        os.environ["LOCALAPPDATA"] = local_appdata()
