"""room/machine_config.py (P49-2, G134): the machine-local first-run inputs, one strict file beside the machine registry.

    %LOCALAPPDATA%\\TSaR\\machine\\config.json        a JSON object of known keys: `universal_root`, `product_root`, `universal_docs`, and
                                                     the optional `gh_account` (P49-7: the GitHub login Create makes repos under), `codex_home`
                                                     (P49-9: the folder of the person's Codex side installs) and `codex_pin` (P49-9: the default
                                                     Codex build, {exe, exe_sha256, schema_sha256}, all three or refused) and `projects_root`
                                                     (P49-21: the one folder every chair may reach; absent means only the room's own project)
                                                     and `time_zone` (P49-23: the machine's working zone, an IANA name; absent means UTC)
                                                     and `vendors` (public distro: claude, codex or both, what the person selected; absent means today's behaviour)

    path()   the file: ROOM_MACHINE_CONFIG when set (a test or scratch profile), else beside rooms.json
    load()   -> {key: value}; {} when the file is absent, so every caller keeps its own default

It holds a value only when nothing else already owns it. The registry, the canon sources and floor, the relay declarations and the
switchboard flags each have their own file and are NOT repeated here; a key arrives with the item that needs it.

Strict, like flags.py: a file that cannot be read, is not UTF-8 JSON, is not an object, names a key this code does not know, or holds a
value that is not valid for its key REFUSES the load by name (a path key takes an absolute path; `universal_docs` takes the person's own
universal doc names, see check_docs; `gh_account` takes a GitHub login; each key's own check is in CHECKS). A silent no-op is this project's signature defect (Project Canon 0.4), and
a bad file must never read as "no file". The messages name the file and the key, never more of its text.
"""
import json
import os
import pathlib
import re
import zoneinfo

from . import registry

FILE = "config.json"
PATH_KEYS = ("universal_root", "product_root")  # each value is an absolute path; product_root is the clone the launcher and frame run from
DOCS_KEY = "universal_docs"                     # the names of the person's universal canon docs, in boot order; the first is their rules doc
GH_KEY = "gh_account"                           # optional: absent means Create observes the product gh profile's login (gh_remote.Gh)
CODEX_HOME_KEY = "codex_home"                   # optional (P49-9): the folder of the person's Codex side installs, one <version> folder each (vendors.register)
CODEX_PIN_KEY = "codex_pin"                     # optional (P49-9): the default Codex build, {exe, exe_sha256, schema_sha256}; absent means no default build is pinned
PROJECTS_ROOT_KEY = "projects_root"             # optional (P49-21): an absolute folder every chair may reach; absent means the room's own project tree only (resolve.Roots)
ZONE_KEY = "time_zone"                          # optional (P49-23): the machine's working zone, an IANA name ("America/Chicago"); absent means DEFAULT_ZONE
DEFAULT_ZONE = "UTC"                            # a machine that names no zone reads and stamps UTC; it needs no zone data (config binds timezone.utc)
ZONE_NAME = re.compile(r"UTC|[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)+")    # SHAPE only: whether the zone exists is a ZoneInfo lookup (preflight, set_zone), which a tzdata-less load must not need
REQUIRED = (*PATH_KEYS, DOCS_KEY)               # the keys a launch point needs present (require()); load() never demands them
VENDORS_KEY = "vendors"                         # optional (public distro): the coding vendor(s) the person selected, claude, codex or both; absent means today's two-vendor behaviour
VENDOR_CHOICES = ("claude", "codex", "opencode", "both")
CHAIR_API_KEY_KEY = "chair_api_key"             # optional: may a chair run on the daemon's vendor API key (ANTHROPIC_*, OPENAI_*) instead of the person's sign-in? absent means no
KEYS = (*REQUIRED, GH_KEY, CODEX_HOME_KEY, CODEX_PIN_KEY, PROJECTS_ROOT_KEY, ZONE_KEY, VENDORS_KEY, CHAIR_API_KEY_KEY)
DOC_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.md")      # a plain file name: no folder, no separator, no space
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}")    # a GitHub login; never starts with "-": it goes into gh's argv and must not read as a flag
SHA256 = re.compile(r"[0-9A-Fa-f]{64}")
PIN_KEYS = ("exe", "exe_sha256", "schema_sha256")


class MachineConfigError(ValueError):
    """The machine config cannot be trusted. The message names the file and the key."""


def path():
    override = os.environ.get("ROOM_MACHINE_CONFIG")
    return pathlib.Path(override) if override else registry.machine_path().parent / FILE


def check_docs(value):
    """-> the doc names as a list, or ValueError naming why: a non-empty list of unique (case-folded) plain .md file names."""
    if not isinstance(value, list) or not value:
        raise ValueError("must be a non-empty list of file names")
    seen = set()
    for name in value:
        if not isinstance(name, str) or not DOC_NAME.fullmatch(name):
            raise ValueError(f"{name!r} is not a plain .md file name (letters, digits, _ . -; no folder)")
        if name.casefold() in seen:
            raise ValueError(f"{name!r} is listed twice")
        seen.add(name.casefold())
    return list(value)


def check_path(value):
    if not isinstance(value, str) or not pathlib.Path(value).is_absolute():
        raise ValueError("must be an absolute path")
    return value


def check_login(value):
    if not isinstance(value, str) or not LOGIN.fullmatch(value):
        raise ValueError("must be a GitHub login")
    return value


def check_zone(value):
    if not isinstance(value, str) or not ZONE_NAME.fullmatch(value):
        raise ValueError('must be an IANA zone name such as "America/Chicago", or "UTC"')
    return value


def check_known_zone(value):
    """check_zone plus the real lookup, for a WRITER (room.init, room.set_zone): -> the name, or ValueError naming why. UTC needs no zone data."""
    check_zone(value)
    if value != DEFAULT_ZONE:
        try:
            zoneinfo.ZoneInfo(value)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"{value!r} is not a zone this Python knows (an IANA name such as \"America/Chicago\"; a Windows Python also needs `pip install tzdata`)") from None
    return value


def check_pin(value):
    """-> the pin as given, or ValueError naming why: exactly exe (an absolute path), exe_sha256 and schema_sha256 (64 hex each). A partial pin is refused."""
    if not isinstance(value, dict):
        raise ValueError(f"must be an object with {', '.join(PIN_KEYS)}")
    unknown, missing = sorted(set(value) - set(PIN_KEYS)), [name for name in PIN_KEYS if name not in value]
    if unknown or missing:
        raise ValueError(f"must hold exactly {', '.join(PIN_KEYS)}" + (f" (missing {', '.join(missing)})" if missing else "") + (f" (unknown {', '.join(map(repr, unknown))})" if unknown else ""))
    if not isinstance(value["exe"], str) or not pathlib.Path(value["exe"]).is_absolute():
        raise ValueError("exe must be an absolute path")
    for name in PIN_KEYS[1:]:
        if not isinstance(value[name], str) or not SHA256.fullmatch(value[name]):
            raise ValueError(f"{name} must be 64 hex characters")
    return value


def check_vendors(value):
    if value not in VENDOR_CHOICES:
        raise ValueError(f"must be one of {list(VENDOR_CHOICES)}")
    return value


def check_flag(value):
    """A true/false switch. `"true"` is refused: a flag that reads as one thing to a machine and another to a person is
    how a silent change slips in."""
    if not isinstance(value, bool):
        raise ValueError("must be true or false")
    return value


CHECKS = {**dict.fromkeys(PATH_KEYS, check_path), DOCS_KEY: check_docs, GH_KEY: check_login, CODEX_HOME_KEY: check_path, CODEX_PIN_KEY: check_pin,
          PROJECTS_ROOT_KEY: check_path, ZONE_KEY: check_zone, VENDORS_KEY: check_vendors, CHAIR_API_KEY_KEY: check_flag}


def load(file=None):
    """-> the validated {key: value} dict, {} when the file is absent. Anything else wrong raises MachineConfigError."""
    file = pathlib.Path(file) if file else path()
    try:
        raw = file.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise MachineConfigError(f"{FILE} at {file} is unreadable ({type(exc).__name__}); the process will not boot") from None
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MachineConfigError(f"{FILE} at {file} is not valid UTF-8 JSON") from None
    if not isinstance(document, dict):
        raise MachineConfigError(f"{FILE} at {file} must be a JSON object")
    for key, value in document.items():
        if key not in KEYS:
            raise MachineConfigError(f"{FILE} at {file} has the unknown key {key!r}; it takes {sorted(KEYS)}")
        try:
            CHECKS[key](value)
        except ValueError as exc:
            raise MachineConfigError(f"{FILE} at {file}: {key} {exc}") from None
    return document


def set_key(key, value, file=None):
    """The one writer for a key of an existing config.json (bundled_room.widen, room.set_zone, room.pin_codex). -> the value the reader holds after the write.
    Refuses by name, before any write, a key this code does not know, a value its check refuses, and an absent or unreadable file. Keeps every other
    key and its order, replaces the file in one os.replace after the reader has accepted the temp file, and treats a different read-back as an error."""
    if key not in KEYS:
        raise MachineConfigError(f"{key!r} is not a {FILE} key; it takes {sorted(KEYS)}")
    try:
        CHECKS[key](value)
    except ValueError as exc:
        raise MachineConfigError(f"{FILE}: {key} {exc}") from None
    where = pathlib.Path(file) if file else path()
    document = load(where)
    if not where.is_file():
        raise MachineConfigError(f"{FILE} is missing at {where}; run `python -m room.init` first")
    temp = where.with_name(f".{where.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps({**document, key: value}, indent=2) + "\n", encoding="utf-8", newline="\n")
        load(temp)
        os.replace(temp, where)
    finally:
        temp.unlink(missing_ok=True)
    held = load(where).get(key)
    if held != value:
        raise MachineConfigError(f"wrote {key} to {where} but the reader holds {held!r}")
    return held


def require(file=None):
    """load(), then refuse an absent file or a missing REQUIRED key by name. A launch point calls this; config.py's import never does."""
    where = pathlib.Path(file) if file else path()
    document = load(where)
    if not where.is_file():
        raise MachineConfigError(f"{FILE} is missing at {where}; run `python -m room.init` first")
    missing = [key for key in REQUIRED if key not in document]
    if missing:
        raise MachineConfigError(f"{FILE} at {where} lacks {', '.join(missing)}")
    return document
