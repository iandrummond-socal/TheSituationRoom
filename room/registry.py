"""room/registry.py v1.0: the shared, non-secret index of independent rooms."""

import contextlib
import json
import os
import pathlib
import re
import socket
import tempfile
import time

from . import filelock


TSAR_PORT = 8787
REPLACE_RETRY_S, REPLACE_RETRY_STEP_S = 1.0, 0.05      # _write's retry of a replace blocked by a reader's open handle
FIELDS = frozenset({"id", "display_name", "project_dir", "arc", "port", "room_home", "canon_foundation", "hidden"})
ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_ROOMS = 100


class RegistryError(ValueError):
    """The registry cannot be read or changed safely."""


def machine_path():
    """Where the machine registry lives once imported (P21-1 contract §1a): %LOCALAPPDATA%\\TSaR\\machine\\rooms.json."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return pathlib.Path(base) / "TSaR" / "machine" / "rooms.json"


MARKER = "registry_writes_via_switchboard"


def marker_path():
    """The fleet marker (P21-2 contract §4/§6), beside the machine registry. An empty file; its contents are never read."""
    return machine_path().parent / MARKER


def writes_moved():
    """Whether this room must refuse registry and lifecycle writes, one snapshot: the marker exists -> True, definitely missing ->
    False, and any other answer from the filesystem (a denied or unreadable lookup) -> True, so an unreadable marker refuses."""
    try:
        marker_path().lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


PATH = pathlib.Path(os.environ.get("ROOM_REGISTRY") or machine_path())


def _path(value, field, *, exists=False):
    if not isinstance(value, str) or not pathlib.Path(value).is_absolute():
        raise RegistryError(f"{field} must be an absolute path")
    path = pathlib.Path(value).resolve(strict=False)
    if exists and not path.is_dir():
        raise RegistryError(f"{field} must be an existing directory: {path}")
    return str(path)


def _key(value):
    return os.path.normcase(os.path.normpath(value))


def same_path(first, second):
    """Whether two absolute paths name one place under the registry's own normalization (resolved, then case and separators folded);
    a relative or non-string value is a RegistryError."""
    return _key(_path(first, "path")) == _key(_path(second, "path"))


def _row(room_id, row):
    """Validate one entry before the registry-wide collision pass."""
    if not isinstance(room_id, str) or not ID.fullmatch(room_id) or not isinstance(row, dict):
        raise RegistryError(f"invalid room id or entry: {room_id!r}")
    if set(row) != FIELDS or row["id"] != room_id:
        raise RegistryError(f"{room_id}: entry fields must be {sorted(FIELDS)} and id must match its key")
    if not isinstance(row["display_name"], str) or not row["display_name"].strip():
        raise RegistryError(f"{room_id}: display_name is required")
    if not isinstance(row["arc"], str) or not ID.fullmatch(row["arc"].lower()):
        raise RegistryError(f"{room_id}: invalid arc")
    if type(row["port"]) is not int or not 1024 <= row["port"] <= 65535:
        raise RegistryError(f"{room_id}: port must be 1024-65535")
    if type(row["hidden"]) is not bool:
        raise RegistryError(f"{room_id}: hidden must be boolean")
    for field in ("project_dir", "room_home", "canon_foundation"):
        if field == "canon_foundation" and row[field] is None:
            continue
        canonical = _path(row[field], field)
        if _key(canonical) != _key(row[field]):
            raise RegistryError(f"{room_id}: {field} must be canonical: {canonical}")


def _validate(data):
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("rooms"), dict):
        raise RegistryError("rooms.json needs version 1 and a rooms object")
    rows = data["rooms"]
    if len(rows) > MAX_ROOMS:
        raise RegistryError(f"rooms.json exceeds {MAX_ROOMS} rooms")
    seen = {field: set() for field in ("id", "arc", "port", "room_home")}
    tags = {}
    for room_id, row in rows.items():
        _row(room_id, row)
        tag = tag_of(row)
        if tag in tags:
            raise RegistryError(f"{tags[tag]} and {room_id}: duplicate derived project tag: {tag}")
        tags[tag] = room_id
        for field in seen:
            value = _key(row[field]) if field == "room_home" else row[field]
            if value in seen[field]:
                raise RegistryError(f"{room_id}: duplicate {field}: {row[field]}")
            seen[field].add(value)
    _retired(data.get("retired_homes", []), seen["room_home"])
    return rows


def _retired(homes, live):
    """Validate retired_homes against the live homes' keys: canonical, and neither repeated nor a live room's home."""
    if not isinstance(homes, list):
        raise RegistryError("retired_homes must be a list")
    retired = set()
    for home in homes:
        canonical = _path(home, "retired_homes entry")
        if _key(canonical) != _key(home):
            raise RegistryError(f"retired_homes entry must be canonical: {canonical}")
        if _key(home) in retired or _key(home) in live:
            raise RegistryError(f"retired_homes entry is duplicated or a live room's home: {home}")
        retired.add(_key(home))


def _read(path):
    if not path.is_file():
        raise RegistryError(f"{path} is missing; the registry is created only by `python -m room.registry_import`")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryError(f"{path} will not read: {exc}") from exc
    _validate(data)
    return data


def load(path=None):
    """Read the registry; a missing file refuses by name, and no row is ever invented."""
    return _read(pathlib.Path(path or PATH))["rooms"]


def get(room_id, path=None):
    try:
        return load(path)[room_id]
    except KeyError as exc:
        raise RegistryError(f"unknown room {room_id!r}") from exc


def stored(room_id, path=None):
    """A room's STORED row, the only source of a daemon's home: the registry must exist and validate, and the row must be in it."""
    path = pathlib.Path(path or PATH)
    rows = _read(path)["rooms"]
    if room_id not in rows:
        raise RegistryError(f"room {room_id!r} has no row in {path}")
    return rows[room_id]


def bound_home(room_id):
    """The home a daemon writes: the ROOM_HOME env when set (every --room daemon and test subprocess sets it), else the
    stored row's. An empty or relative env refuses; it never becomes the working directory. stored() runs only without the env."""
    value = os.environ.get("ROOM_HOME")
    if value is None:
        return stored(room_id)["room_home"]
    if not pathlib.Path(value).is_absolute():
        raise RegistryError(f"ROOM_HOME must be an absolute path, got {value!r}")
    return value


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a+b") as lock:
        lock.seek(0)
        filelock.lock(lock.fileno())
        try:
            yield
        finally:
            lock.seek(0)
            filelock.unlock(lock.fileno())


def _write(path, data):
    if not path.is_file():      # a writer changes the registry; only the import creates it
        raise RegistryError(f"{path} is missing; the registry is created only by `python -m room.registry_import`")
    _validate(data)
    fd, temp = tempfile.mkstemp(prefix="rooms-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        _replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _replace(temp, path):
    """os.replace, retried on PermissionError for about REPLACE_RETRY_S: the readers open rooms.json without the writer lock, and on
    Windows an open handle (a daemon's read, a scanner) without delete-share blocks the replace for a moment. Only this error is
    retried; after the last try the original is raised and the caller's cleanup still removes the temp."""
    deadline = time.monotonic() + REPLACE_RETRY_S
    while True:
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(REPLACE_RETRY_STEP_S)


def _port_free(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _slug(value):
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    slug = slug[:64].rstrip("_") or "project"
    return slug if slug[0].isalpha() else f"project_{slug[:56]}"


def tag_of(row):
    """The address tag is derived from the fixed arc, never a registry field."""
    return _slug(row["arc"])


def default_home(room_id):
    """A new room's home: <LOCALAPPDATA>\\TSaR\\rooms\\<room id>, canonical, never beside a repo. Refused when LOCALAPPDATA
    is unset, or when the path already exists as a file."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise RegistryError("LOCALAPPDATA is not set; a new room's home cannot be placed")
    home = _path(str(pathlib.Path(base) / "TSaR" / "rooms" / room_id), "room_home")
    if os.path.lexists(home) and not os.path.isdir(home):
        raise RegistryError(f"room_home exists and is not a folder: {home}")
    return home


def valid_display_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 40:
        raise RegistryError("display_name must be 1-40 characters")
    return value.strip()


def _nested(inner, outer):
    """True when the normalized path `inner` is `outer` or inside it."""
    try:
        return os.path.commonpath([inner, outer]) == outer
    except ValueError:                  # another drive
        return False


def _refuse_steward(room_id, arc, project_dir):
    """A new room never takes the builtin Steward's id, arc or tag, and its project folder never sits inside or above the
    Steward's home (P23-2 plan r3 §1.4). Its port, 8781, is below every port create picks. Read and validation are left
    alone, so a legacy row never breaks the machine-wide read."""
    from . import service                   # imported here: service imports this module
    if service.ID in (room_id, tag_of({"arc": arc})):
        raise RegistryError(f"{service.ID!r} is the builtin Steward's reserved id; give this room another arc")
    home = _key(str(pathlib.Path(os.environ["LOCALAPPDATA"]) / "TSaR" / "rooms" / service.ID))     # default_home's layout
    if _nested(_key(project_dir), home) or _nested(home, _key(project_dir)):
        raise RegistryError(f"project_dir may not be inside or above the builtin Steward's home: {project_dir}")


def _retired_reuse(home):
    """P36-35: what a fresh listing of a retired home allows -> "absent", "empty", "retained room.log" (exactly one ordinary file by
    that name: the orphaned run task logs there, and it is daemon stdout outside the state\\ and chairs\\ fence), or None when anything
    else is in it (a state or chairs folder, any other entry, a link or a directory) or it cannot be listed."""
    try:
        with os.scandir(home) as found:
            entries = list(found)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return None
    if not entries:
        return "empty"
    if len(entries) == 1 and entries[0].name.lower() == "room.log" and entries[0].is_file(follow_symlinks=False):
        return "retained room.log"
    return None


def _home_burned(data, room_id):
    """P46-24: True when `room_id`'s default home is a retired one that _retired_reuse will not allow (it lists more than room.log: a booted
    room's state\\ and chairs\\ hold secrets). create() then takes the next generated id on a fresh home. Only the home's names are listed."""
    home = default_home(room_id)
    return any(_key(h) == _key(home) for h in data.get("retired_homes", [])) and _retired_reuse(home) is None


def create(display_name, project_dir, canon_foundation=None, arc=None, path=None, notes=None, base=None):
    """Register an existing project with a generated id, arc, home and available port. A given `arc` is kept as typed and
    its lowercase (fullmatch ID, as _row reads a stored arc) becomes the room id; it may share a registered project_dir.
    Without an arc, a registered project_dir is refused, and a generated id whose retired home cannot be reused is skipped (_home_burned).
    `base` (no arc only) is the name the generated id starts from, in place of the folder's; a given arc ignores it.
    An explicit arc whose home is retired and unusable keeps the named refusal below. A retired home that _retired_reuse allows leaves retired_homes in the
    write that adds the row, and a line saying so goes on the `notes` list when one is passed."""
    path = pathlib.Path(path or PATH)
    name = valid_display_name(display_name)
    project_dir = _path(project_dir, "project_dir", exists=True)
    foundation = _path(canon_foundation, "canon_foundation", exists=True) if canon_foundation else None
    if arc is not None and (not isinstance(arc, str) or not arc.isascii() or not ID.fullmatch(arc.lower())):
        raise RegistryError(f"arc must be letters, digits and underscore, starting with a letter, up to 64 characters: {arc!r}")
    with _locked(path):
        data = _read(path)
        rooms = data["rooms"]
        if len(rooms) >= MAX_ROOMS:
            raise RegistryError(f"at most {MAX_ROOMS} rooms")
        shared = [i for i, r in rooms.items() if _key(r["project_dir"]) == _key(project_dir)]
        if arc is None:
            if shared:
                raise RegistryError(f"project_dir is already registered: {project_dir}")
            base = _slug(base or pathlib.Path(project_dir).name)
            room_id = base
            n = 2
            while room_id in rooms or any(r["arc"] == room_id or tag_of(r) == tag_of({"arc": room_id})
                                         for r in rooms.values()) or _home_burned(data, room_id):
                room_id, n = f"{base[:60]}_{n}", n + 1
            arc = room_id
        else:
            room_id = arc.lower()
            if room_id in rooms or any(r["arc"] == arc or tag_of(r) == tag_of({"arc": arc}) for r in rooms.values()):
                raise RegistryError(f"arc is already in use as a room id, arc or derived tag: {arc}")
            if "tsar" in shared:
                raise RegistryError(f"a second arc on tsar's project_dir is not supported: {project_dir}")
        _refuse_steward(room_id, arc, project_dir)
        home = default_home(room_id)
        if any(_key(r["room_home"]) == _key(home) for r in rooms.values()):
            raise RegistryError(f"room_home is already registered: {home}")
        was_retired = any(_key(h) == _key(home) for h in data.get("retired_homes", []))
        reuse = _retired_reuse(home) if was_retired else None
        if was_retired and reuse is None:
            raise RegistryError(f"room_home is retired, its files still hold secrets: {home}")
        if any(_nested(_key(home), d) or _nested(d, _key(home))
               for d in (_key(r["project_dir"]) for r in (*rooms.values(), {"project_dir": project_dir}))):
            raise RegistryError(f"room_home may not be inside or above a registered project folder: {home}")
        if not was_retired and pathlib.Path(home).exists() and any(pathlib.Path(home).iterdir()):
            raise RegistryError(f"room_home already contains data: {home}")
        used_ports = {r["port"] for r in rooms.values()}
        port = next((p for p in range(TSAR_PORT + 1, 65536) if p not in used_ports and _port_free(p)), None)
        if port is None:
            raise RegistryError("no free room port")
        entry = {"id": room_id, "display_name": name, "project_dir": project_dir, "arc": arc,
                 "port": port, "room_home": home, "canon_foundation": foundation, "hidden": False}
        rooms[room_id] = entry
        if was_retired:
            data["retired_homes"] = [h for h in data["retired_homes"] if _key(h) != _key(home)]
        _write(path, data)
        if was_retired and notes is not None:       # after the write: a failed write never claims a reuse that did not happen
            notes.append(f"retired room home reused ({reuse})")
        return dict(entry)


def homes(path=None):
    """Every home whose state\\ and chairs\\ no seat may read: the live rooms' and the retired ones', from ONE validated read."""
    data = _read(pathlib.Path(path or PATH))
    return [row["room_home"] for row in data["rooms"].values()] + list(data.get("retired_homes", []))


def retired_homes(path=None):
    """Homes of removed rooms whose files stay on disk: their state\\ and chairs\\ stay secret to every seat (resolve._homes)."""
    return list(_read(pathlib.Path(path or PATH)).get("retired_homes", []))


def _sharing(rows, project_dir):
    """The ids of the rows on this project folder, in file order: the first is its designated owner."""
    key = _key(project_dir)
    return [i for i, r in rows.items() if _key(r["project_dir"]) == key]


def peer_blocker(room_id, rows):
    """Why `room_id` cannot be removed from `rows`, or None: it is the designated owner of a project folder that peers still share."""
    sharing = _sharing(rows, rows[room_id]["project_dir"])
    if sharing[0] == room_id and len(sharing) > 1:
        return f"{room_id} is the designated owner of its project folder; unregister its peers first: {', '.join(sharing[1:])}"
    return None


def shared_role(project_dir, arc, path=None):
    """This arc's role on its project folder: "owner" (first listed), "peer", or "sole" (alone, or not in the registry).
    One validated read; a malformed or unreadable registry raises, it is never read as sole."""
    rows = _read(pathlib.Path(path or PATH))["rooms"]
    sharing = _sharing(rows, project_dir)
    if len(sharing) < 2 or arc not in {rows[i]["arc"] for i in sharing}:
        return "sole"
    return "owner" if rows[sharing[0]]["arc"] == arc else "peer"


def remove(room_id, path=None):
    """Drop one room's registry row and return it. tsar is never removable. The room's files, home and task stay, and its
    home joins retired_homes in the same write, so no moment leaves its secrets unfenced."""
    if room_id == "tsar":
        raise RegistryError("tsar is the product's own room and cannot be unregistered")
    path = pathlib.Path(path or PATH)
    with _locked(path):
        data = _read(path)
        if room_id not in data["rooms"]:
            raise RegistryError(f"unknown room {room_id!r}")
        blocked = peer_blocker(room_id, data["rooms"])
        if blocked:
            raise RegistryError(blocked)
        removed = data["rooms"].pop(room_id)
        retired = data.setdefault("retired_homes", [])
        if _key(removed["room_home"]) not in {_key(h) for h in retired}:
            retired.append(removed["room_home"])
        _write(path, data)
        return dict(removed)


def _move_plan(data, room_id, new_home, back):
    """-> (row, old home, new home) for a move of `room_id`'s home, or RegistryError naming why not. A forward move goes to a
    home nothing has used; a `back` move returns to one of the registry's retired homes that is gone from disk (the place a
    forward move renamed away from). Either way the target is absent, outside every project folder and no room's live home."""
    rows = data["rooms"]
    if room_id not in rows:
        raise RegistryError(f"unknown room {room_id!r}")
    row, new = rows[room_id], _path(new_home, "room_home")
    old = row["room_home"]
    if _key(new) == _key(old):
        raise RegistryError(f"{room_id}: its room_home is already {old}")
    if any(_key(r["room_home"]) == _key(new) for r in rows.values()):
        raise RegistryError(f"room_home is a registered room's home: {new}")
    if back != (_key(new) in {_key(h) for h in data.get("retired_homes", [])}):
        raise RegistryError(f"{room_id}: {new} " + ("is not a retired home to move back to" if back else
                                                    "is retired, its files still hold secrets"))
    if any(_nested(_key(new), d) or _nested(d, _key(new)) for d in (_key(r["project_dir"]) for r in rows.values())):
        raise RegistryError(f"room_home may not be inside or above a registered project folder: {new}")
    if not os.path.isdir(old):
        raise RegistryError(f"{room_id}: its current home is not a folder: {old}")
    if os.path.lexists(new):
        raise RegistryError(f"the target exists: {new}")
    return row, old, new


def check_move(room_id, new_home, back=False, path=None):
    """The refusals of move_home that need no stopped room, read-only: -> (old home, new home), or RegistryError."""
    path = pathlib.Path(path or PATH)
    _, old, new = _move_plan(_read(path), room_id, new_home, back)
    return old, new


def move_home(room_id, new_home, proved, back=False, path=None):
    """Rename a room's home folder to `new_home` and point its row there, in one registry lock. `proved(row)` -> (True, evidence) |
    (False, why) is asked immediately before the rename, and anything but True refuses with nothing changed; a rename that fails
    (an open handle under the home) is no proof of anything and also changes nothing. The old home joins retired_homes in the
    write that flips the row, so no moment leaves its secrets unfenced; a `back` move takes the target out of retired_homes and
    leaves the abandoned home out of it (it is gone from disk). A registry write that fails after the rename renames it back, and
    says so if that fails too. -> (the row as written, the proof's evidence)."""
    path = pathlib.Path(path or PATH)
    with _locked(path):
        data = _read(path)
        row, old, new = _move_plan(data, room_id, new_home, back)
        ok, evidence = proved(dict(row))
        if ok is not True:
            raise RegistryError(f"{room_id}: not proved stopped, nothing moved: {evidence}")
        os.makedirs(os.path.dirname(new), exist_ok=True)
        try:
            os.rename(old, new)
        except OSError as exc:
            raise RegistryError(f"{room_id}: the rename failed, nothing changed: {exc}") from None
        retired = [h for h in data.get("retired_homes", []) if not (back and _key(h) == _key(new))]
        if not back:
            retired.append(old)
        data["retired_homes"], row["room_home"] = retired, new
        try:
            _write(path, data)
        except Exception as exc:
            try:
                os.rename(new, old)
            except OSError as undo:
                raise RegistryError(f"{room_id}: the registry write failed ({exc}) and the home could not be renamed back ({undo}); "
                                    f"the files are at {new}, the row still says {old}") from None
            raise
        return dict(row), evidence


def _set(room_id, field, value, path):
    if field == "arc":
        raise RegistryError(f"{room_id}: arc is fixed; its derived project tag cannot change")
    path = pathlib.Path(path or PATH)
    with _locked(path):
        data = _read(path)
        if room_id not in data["rooms"]:
            raise RegistryError(f"unknown room {room_id!r}")
        data["rooms"][room_id][field] = value
        _write(path, data)
        return dict(data["rooms"][room_id])


def set_hidden(room_id, hidden, path=None):
    if type(hidden) is not bool:
        raise RegistryError("hidden must be boolean")
    return _set(room_id, "hidden", hidden, path)


def preflight_configure(room_id, display_name, canon_foundation):
    """Validate a room's editable fields before either persistent record changes."""
    from . import service                   # imported here: service imports this module
    if room_id == service.ID:
        raise RegistryError(f"{service.ID!r} is the builtin Steward, not a registry room: it is not configured here")
    name = valid_display_name(display_name)
    if canon_foundation is not None and not isinstance(canon_foundation, str):
        raise RegistryError("canon_foundation must be an absolute path or null")
    foundation = _path(canon_foundation, "canon_foundation", exists=True) if canon_foundation else None
    if room_id == "tsar" and foundation is None:
        raise RegistryError("tsar's canon foundation cannot be cleared")
    return name, foundation


def configure(room_id, display_name, canon_foundation, path=None):
    """Set one room's display name and next-ignition canon; its project directory stays fixed."""
    name, foundation = preflight_configure(room_id, display_name, canon_foundation)
    path = pathlib.Path(path or PATH)
    with _locked(path):
        data = _read(path)
        if room_id not in data["rooms"]:
            raise RegistryError(f"unknown room {room_id!r}")
        entry = data["rooms"][room_id]
        entry.update(display_name=name, canon_foundation=foundation)
        _write(path, data)
        return dict(entry)
