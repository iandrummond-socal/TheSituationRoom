"""G81 Track D S2: the canon first-contact trust key, the independent secret that lets a forwarder prove the switchboard BEFORE it sends an
`initialize` (attest.CANON_INIT). It stops a squatter on a down switchboard's port from minting a session credential and serving forged
canon; it is NOT isolation from other processes running as the same user (the folder is fenced from chairs' tools by resolve.secret_roots).

    ensure()    the switchboard's only write: mint the file when it is absent, never replace one that is there
    read()      -> attest.ProofKey of the key, read fresh each call; TrustError says missing | unreadable | malformed

The file is 64 lowercase hex in <directory()>/canon_trust.key. The key never goes in env, argv, a log line, an error
text or a tool result: errors name a class, and in memory it exists only as attest.derive(key). A holder of the key can impersonate the
switchboard and issue forged session credentials, so it is as strong as the fence around the folder.
"""
import os
import pathlib
import re
import secrets
import sys

from . import attest

FILE = "canon_trust.key"
KEY = re.compile(r"[0-9a-f]{64}")


class TrustError(RuntimeError):
    """The key cannot be used. `kind` is missing, unreadable, malformed or unwritable; the text never holds the key."""

    def __init__(self, kind):
        super().__init__(f"canon trust key unavailable: {kind}")
        self.kind = kind


def _local_appdata():
    """LOCALAPPDATA as the platform spells it, with no room import (room/userdirs.local_appdata holds the same table; a test
    pins this to it). `~/AppData/Local` is a Windows shape and not a Mac's folder."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return base
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support")
    if sys.platform == "win32":
        return os.path.join(home, "AppData", "Local")
    return os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")


def directory():
    """%LOCALAPPDATA%\\TSaR\\switchboard_secret in resolve.switchboard_secret_dir()'s profile spelling, computed here with the stdlib only:
    resolve imports config, which needs a room, and the forwarder runs on a box with none (P49-26). A test pins it to resolve's."""
    return pathlib.Path(os.path.realpath(os.path.join(_local_appdata(), "TSaR", "switchboard_secret")))


def _text(path):
    try:
        raw = path.read_text(encoding="ascii")
    except FileNotFoundError:
        raise TrustError("missing") from None
    except (OSError, UnicodeDecodeError):
        raise TrustError("unreadable") from None
    if not KEY.fullmatch(raw):
        raise TrustError("malformed")
    return raw


def read():
    """-> the key as an attest.ProofKey. Read fresh every time: a rotation by hand needs no restart."""
    return attest.derive(_text(directory() / FILE))


def ensure():
    """A valid file is used as it is; a present but bad one raises TrustError and is never replaced. When the file is absent: write a
    uniquely named exclusive temp, os.link it to the final name (which never replaces), read the final back, and remove only our own
    temp. FileExistsError means another switchboard won the race and its bytes are the key. Any other filesystem error raises
    TrustError('unwritable'): nothing is used."""
    folder = directory()
    final = folder / FILE
    try:
        _text(final)
        return
    except TrustError as exc:
        if exc.kind != "missing":
            raise
    tmp = folder / f"{FILE}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32))
        try:
            os.link(tmp, final)
        except FileExistsError:
            pass
    except OSError:
        raise TrustError("unwritable") from None
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    _text(final)
