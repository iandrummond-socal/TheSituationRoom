"""A local path the owner clicked in the chat (oc#184, widened by oc#191).

    files.open_file(body) -> {path, kind, action, message}      (RoomError, by name)

POST /api/file/open {path}. The path is a drive path on this machine; the owner's own click launches it with Windows' default
action, scripts and executables included, and a directory opens in Explorer. A share, a device, a relative path and an
alternate data stream are refused, and so is a credential: a room secret (`state\\`, a chair's token files) or a key or
.env file by name, wherever it is (`_sensitive`). Links resolve first, so neither a junction nor a link with an innocent
name gets past a refusal.

`via: "list"` (oc#277) is the Lists policy, for a path a CHAIR wrote and the owner clicked in a list: a folder opens in Explorer,
a file opens in its default app only when the RESOLVED target's extension is a document type, and any other file is
revealed in Explorer with the file selected, never run. `check_path` is the shared fence, also used when a list is
published. Every other caller keeps the behavior above.
"""
import os
import re
import subprocess

from . import resolve
from .writes import RoomError

PATH_MAX = 1024
KEYS = ("path", "via")
VIAS = ("list",)
DOC_EXT = frozenset((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv", ".rtf", ".odt",
                     ".png", ".jpg", ".jpeg", ".gif", ".webp"))
# A path that names the local disk in this platform's spelling: a drive path on Windows, a leading slash on POSIX.
DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]" if os.name == "nt" else r"^/")
CONTROL = re.compile(r"[\x00-\x1f]")
ENV_TEMPLATE = (".example", ".sample", ".template", ".dist")          # they hold no secrets and the owner opens them
SECRET_EXT = frozenset((".pem", ".key", ".ppk", ".p12", ".pfx", ".jks", ".keystore"))
SECRET_NAMES = frozenset(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", ".npmrc", ".pypirc", ".git-credentials"))
SECRET_DIRS = frozenset((".ssh", ".aws", ".gnupg"))
launch = subprocess.Popen                                 # a module name so a test can stand in for Explorer
startfile = getattr(os, "startfile", None)               # a module name so a test can stand in for Windows' launcher


def _sensitive(*paths):
    """True when any spelling of the path (as written, links resolved) names a key, a .env file or a credential directory."""
    for path in paths:
        parts = [p.lower() for p in re.split(r"[\\/]", path) if p]
        name = parts[-1] if parts else ""
        if SECRET_DIRS.intersection(parts) or name in SECRET_NAMES or os.path.splitext(name)[1] in SECRET_EXT:
            return True
        if (name.endswith(".env") or name.startswith(".env.")) and not name.endswith(ENV_TEMPLATE):
            return True
    return False


def check_path(path, roots=None):
    """The fence every open and every published list link goes through -> the resolved target (links and junctions
    followed). It refuses by name a path that is not a drive path, a stream, a room secret and a credential file. Whether the
    target exists is not asked here: a list may name a file written after it is published. The secret roots are read for
    this path, unless a caller judging a batch passes the resolve.Roots(None) it read for that batch."""
    if not isinstance(path, str) or not path.strip():
        raise RoomError(400, "path must be a non-empty string")
    if len(path) > PATH_MAX or CONTROL.search(path):
        raise RoomError(400, "path is too long or holds a control character")
    if not DRIVE_PATH.match(path):
        raise RoomError(400, f"{path!r} is not a drive path (a share, a device or a relative path is never opened)")
    if os.name == "nt" and ":" in path[2:]:
        raise RoomError(400, f"{path!r} names an alternate data stream")
    target = os.path.realpath(path)                        # links and junctions resolve BEFORE any secret test
    if (roots or resolve.Roots(None)).secret(resolve.real(target)):
        raise RoomError(403, f"cannot open {path!r}: it is a room secret")
    if _sensitive(path, target):
        raise RoomError(403, f"cannot open {path!r}: it is a credential file")
    return target


def open_file(body):
    if not isinstance(body, dict):
        raise RoomError(400, "a file open must be a JSON object")
    unknown = sorted(set(body) - set(KEYS))
    if unknown:
        raise RoomError(400, f"/api/file/open does not handle {unknown}; it accepts {list(KEYS)}")
    via = body.get("via")
    if via is not None and via not in VIAS:                # strict: a non-string or an unknown policy never falls back to the open one
        raise RoomError(400, f"via must be one of {list(VIAS)}, got {via!r}")
    path = body.get("path")
    target = check_path(path)
    if not os.path.exists(target):
        raise RoomError(404, f"{path!r} does not exist")
    if not (os.path.isdir(target) or os.path.isfile(target)):
        raise RoomError(400, f"{path!r} is not a regular file or a directory")
    if via == "list" and os.path.isfile(target) and os.path.splitext(target)[1].lower() not in DOC_EXT:
        return _reveal(target)
    if startfile is None:
        raise RoomError(501, "this daemon has no Windows launcher")
    try:
        startfile(target, cwd=os.path.dirname(target))     # a clicked script's relative paths resolve beside it, as in Explorer
    except OSError as e:
        raise RoomError(502, f"Windows could not open {target!r}: {e}")
    return {"path": target, "kind": "dir" if os.path.isdir(target) else "file", "action": "default_app",
            "message": "opened in its default app"}


def _reveal(target):
    """The Lists policy for a file that is not a document: show it in Explorer, selected, and run nothing. argv, no shell."""
    try:
        launch(["explorer.exe", f"/select,{target}"], shell=False)
    except OSError as e:
        raise RoomError(502, f"Explorer could not show {target!r}: {e}")
    ext = os.path.splitext(target)[1].lower() or "no extension"
    return {"path": target, "kind": "file", "action": "reveal",
            "message": f"shown in Explorer, not opened ({ext} is not a document type)"}
