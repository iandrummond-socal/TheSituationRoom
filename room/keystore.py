"""The product's deploy-key store (oc#285 S2): one ed25519 key per GitHub repo under %LOCALAPPDATA%\\TSaR\\keys.

    keystore.list_keys()                 -> [view]                    GET  /api/keys
    keystore.add(owner, repo)            -> view   make a key        POST /api/keys {op: add, owner, repo}
    keystore.register(keyid)             -> view   post .pub to GitHub POST /api/keys {op: register, keyid}
    keystore.verify(keyid)               -> view   git ls-remote     POST /api/keys {op: verify, keyid}
    keystore.fence_loaded()              -> None, or why this process does not refuse the store

Layout: <root>\\<keyid>\\{key, key.pub, meta.json} and <root>\\known_hosts (GitHub's host keys, pinned from `gh api meta`).
keyid = <owner>__<repo>. The root is resolve.key_roots() and nothing a caller or the environment names. meta.json never holds
private bytes; a view is the meta plus the public key line.

No chair reaches the store (rules.py refuses it to every role), so this is the daemon's code, run on the owner's cockpit click.
Same Windows user as the chairs: the fence is the boundary, and the ACL trim below is hygiene, not isolation.

`add` refuses unless this process AND every registered room are proven to refuse the store (`fence_loaded`, and each peer's
/api/identity `key_fence`, from a daemon whose room_id is the registry row's). Only a refused connection counts as a room being
down; a hung, erroring, mismatched or pre-fence answer blocks by room name. The check is made on every add, not remembered, and
it does not prove absence: the Desk's restart and by-hand probe before the first key stay the manual check.
Every gh call names github.com; git authenticates there and nowhere else. Nothing here writes a push grant (S3) or pushes.
"""
import contextlib
import datetime
import getpass
import json
from . import filelock
import os
import pathlib
import re
import shutil
import subprocess

from . import config, local_http, registry, resolve, rules
from .writes import RoomError

OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
HOST_KEY_RE = re.compile(r"(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]+")
SYSTEM32 = r"C:\Windows\System32"
SSH_KEYGEN = SYSTEM32 + r"\OpenSSH\ssh-keygen.exe"
SSH = SYSTEM32 + r"\OpenSSH\ssh.exe"
ICACLS = SYSTEM32 + r"\icacls.exe"
GIT = r"C:\Program Files\Git\cmd\git.exe"
GH = r"C:\Program Files\GitHub CLI\gh.exe"
GH_API = [GH, "api", "--hostname", "github.com"]
CHILD_ENV = ("SystemRoot", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "COMSPEC",
             "PATHEXT", "GH_TOKEN")                     # no GH_HOST: an inherited enterprise host must not redirect gh
TIMEOUT_S = 30
ROLES = {"probe_eng": ("ENG",), "probe_oc": ("OC",), "probe_desk": ("ENG", "DESK")}
run = subprocess.run                                  # module names so a test stands in for the real programs


def root():
    return pathlib.Path(resolve.key_roots()[0])


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def keyid_of(owner, repo):
    if not isinstance(owner, str) or not OWNER_RE.fullmatch(owner):
        raise RoomError(400, f"owner {owner!r} is not a GitHub owner name")
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo) or repo in (".", ".."):
        raise RoomError(400, f"repo {repo!r} is not a GitHub repo name")
    return f"{owner}__{repo}"


def split_keyid(keyid):
    """-> (owner, repo). An owner cannot hold "_", so the first "__" is the split, and keyid_of is the one grammar."""
    owner, sep, repo = keyid.partition("__") if isinstance(keyid, str) else ("", "", "")
    if not sep:
        raise RoomError(400, f"keyid {keyid!r} is not <owner>__<repo>")
    keyid_of(owner, repo)
    return owner, repo


def is_keyid(name):
    try:
        split_keyid(name)
    except RoomError:
        return False
    return True


def _fwd(path):
    return str(path).replace("\\", "/")


def _child_env(**extra):
    env = {k: os.environ[k] for k in CHILD_ENV if k in os.environ}
    env["PATH"] = SYSTEM32 + ";" + os.path.dirname(GIT)
    env.update(extra)
    return env


def _scrub(text):
    return " ".join((text or "").split())[-300:]


def _run(argv, what, **kw):
    """argv list, no shell, a controlled environment, a timeout. -> the CompletedProcess; a program that cannot run is a
    named 502, a program that ran and failed is the caller's to read."""
    kw.setdefault("env", _child_env())
    try:
        return run(argv, capture_output=True, text=True, timeout=TIMEOUT_S, shell=False, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        raise RoomError(502, f"{what} could not run: {type(e).__name__}: {_scrub(str(e))}") from e


@contextlib.contextmanager
def _locked():
    """The one OS lock for every write, so two rooms never interleave. Held for the call, freed at process death."""
    base = root()
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".lock", "a+b") as lock:
        lock.seek(0)
        try:
            filelock.lock(lock.fileno())
        except OSError as e:
            raise RoomError(503, f"the key store is locked by another writer: {e}") from e
        try:
            yield
        finally:
            lock.seek(0)
            filelock.unlock(lock.fileno())


def _replace_text(path, text):
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _meta(keyid):
    path = root() / keyid / "meta.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RoomError(404, f"no key {keyid!r}") from None
    except (OSError, ValueError) as e:
        raise RoomError(500, f"{keyid} meta.json will not read: {e}") from e
    if not isinstance(meta, dict):
        raise RoomError(500, f"{keyid} meta.json is not an object")
    return meta


def _save(keyid, meta):
    _replace_text(root() / keyid / "meta.json", json.dumps(meta, indent=2) + "\n")


def _view(keyid, meta):
    try:
        pub = (root() / keyid / "key.pub").read_text(encoding="utf-8").strip()
    except OSError:
        pub = None
    owner, repo = split_keyid(keyid)
    return dict(meta, keyid=keyid, pub=pub, deploy_keys_url=f"https://github.com/{owner}/{repo}/settings/keys")


def list_keys():
    out = []
    base = root()
    for d in sorted(base.iterdir()) if base.is_dir() else ():
        if d.is_dir() and is_keyid(d.name):
            try:
                out.append(_view(d.name, _meta(d.name)))
            except RoomError as e:
                out.append({"keyid": d.name, "error": e.detail})
    return out


def _fence_failure(probe, what):
    """None when THIS process's rules refuse a Read of `probe` as an ENG, an OC and a Desk; else why not. A fresh Rules
    object, so what is proved is the rules.py this process imported, not a file on disk."""
    ws = str(config.REPO)
    rule = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: ())
    if rule.current() is None:
        return f"the rules did not load: {rule.error}"
    for chair in ROLES:
        v = rule.evaluate("Read", {"file_path": probe}, ws, ws, chair=chair)
        if (v["disposition"], v["class"]) != ("deny", "secret"):
            return (f"{chair.removeprefix('probe_')} is not refused the {what} ({v['disposition']}/{v['class']}): "
                    f"fence not loaded; restart the daemon")
    return None


def fence_loaded():
    return _fence_failure(str(root() / "probe" / "key"), "key store")


def secret_fence_loaded():
    """fence_loaded() for the switchboard's credential folder. The name does not exist, so no token is opened even if the fence
    were open (runbook step 9.2 uses the same name)."""
    return _fence_failure(str(resolve.switchboard_secret_dir() / "room" / "fence_probe_absent.token"), "switchboard credential folder")


_fence_proved = False
_secret_fence_proved = False


def fence_ok():
    """fence_loaded() as a bool for /api/identity, which peers poll: a pass is kept (the fence is code this process already
    imported), a failure is probed again each call."""
    global _fence_proved
    _fence_proved = _fence_proved or fence_loaded() is None
    return _fence_proved


def secret_fence_ok():
    """secret_fence_loaded() as a bool for /api/identity, kept the same way: the switchboard issues room credentials only when
    every room answers true (room/switchboard_creds.py ensure_fleet)."""
    global _secret_fence_proved
    _secret_fence_proved = _secret_fence_proved or secret_fence_loaded() is None
    return _secret_fence_proved


def unfenced_peers():
    """Registered rooms not proven fenced: they answer without `key_fence: true`, answer as another room, or are listening
    but unreadable (hung, erroring, not JSON). Only a refused connection is skipped."""
    bad = []
    for room_id, entry in registry.load().items():
        if room_id == config.PROJECT:
            continue
        try:
            identity = local_http.identity(entry["port"])
        except (OSError, ValueError):
            bad.append(room_id)
            continue
        if identity is not None and not (identity.get("room_id") == room_id and identity.get("key_fence") is True):
            bad.append(room_id)
    return bad


def _guard():
    why = fence_loaded()
    if why:
        raise RoomError(409, why)
    peers = unfenced_peers()
    if peers:
        raise RoomError(409, f"room(s) {peers} are not proven to refuse the key store (running without the fence, unreadable "
                             f"or answering as another room); restart them onto the fenced build before a key is made")


def add(owner, repo):
    keyid = keyid_of(owner, repo)
    _guard()
    with _locked():
        base = root()
        final, work = base / keyid, base / f".new-{keyid}-{os.getpid()}"
        if final.exists():
            raise RoomError(409, f"key {keyid} already exists; it is never overwritten")
        work.mkdir()
        try:
            acl = _run([ICACLS, str(work), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:(OI)(CI)F"], "icacls")
            if acl.returncode:
                raise RoomError(502, f"icacls refused the new key directory: {_scrub(acl.stderr or acl.stdout)}")
            gen = _run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", f"tsar:{keyid}", "-f", str(work / "key")], "ssh-keygen")
            if gen.returncode:
                raise RoomError(502, f"ssh-keygen failed: {_scrub(gen.stderr or gen.stdout)}")
            fp = _run([SSH_KEYGEN, "-l", "-f", str(work / "key.pub")], "ssh-keygen -l")
            fields = fp.stdout.split()
            if fp.returncode or len(fields) < 2 or not fields[1].startswith("SHA256:"):
                raise RoomError(502, f"ssh-keygen -l gave no fingerprint: {_scrub(fp.stderr or fp.stdout)}")
            meta = {"owner": owner, "repo": repo, "fingerprint": fields[1], "created": now(), "status": "unregistered",
                    "read_ok_at": None, "push_ok_at": None, "error": None, "github_key_id": None}
            _replace_text(work / "meta.json", json.dumps(meta, indent=2) + "\n")
            os.rename(work, final)                       # fails if final appeared: never an overwrite
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        return _view(keyid, meta)


def _hosts(base):
    """Pin GitHub's host keys once, from its own published list. An existing pin is never replaced here."""
    known = base / "known_hosts"
    if known.is_file():
        return
    got = _run(GH_API + ["meta", "--jq", ".ssh_keys[]"], "gh api meta")
    keys = [line.strip() for line in got.stdout.splitlines() if line.strip()]
    if got.returncode or not keys or not all(HOST_KEY_RE.fullmatch(k) for k in keys):
        raise RoomError(502, f"GitHub's host keys could not be pinned: {_scrub(got.stderr or got.stdout) or 'no usable keys'}")
    _replace_text(known, "".join(f"github.com {k}\n" for k in keys))


def register(keyid):
    owner, repo = split_keyid(keyid)
    with _locked():
        meta = _meta(keyid)
        if meta.get("status") != "unregistered":
            raise RoomError(409, f"{keyid} is {meta.get('status')}, not unregistered; nothing was posted")
        pub = (root() / keyid / "key.pub").read_text(encoding="utf-8").strip()
        got = _run(GH_API + ["-X", "POST", f"repos/{owner}/{repo}/keys", "-f", f"title=tsar:{keyid}", "-f", f"key={pub}",
                             "-F", "read_only=false"], "gh api")
        if got.returncode:
            meta["error"] = _scrub(got.stderr or got.stdout)
            _save(keyid, meta)
            raise RoomError(502, f"GitHub refused the key for {owner}/{repo}: {meta['error']}")
        try:
            meta["github_key_id"] = json.loads(got.stdout)["id"]
        except (ValueError, KeyError, TypeError):
            meta["github_key_id"] = None
        meta.update(status="pending", error=None)
        _save(keyid, meta)
        return _view(keyid, meta)


def verify(keyid):
    """Read-only proof: `git ls-remote` on the canonical URL through ONE fixed ssh child (this key only, no agent, no
    config file, the pinned host keys). It proves READ auth only; push is proven by a push."""
    owner, repo = split_keyid(keyid)
    with _locked():
        meta = _meta(keyid)
        base = root()
        _hosts(base)
        ssh = (f'"{_fwd(SSH)}" -i "{_fwd(base / keyid / "key")}" -F NUL -o IdentitiesOnly=yes -o IdentityAgent=none '
               f'-o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=yes -o "UserKnownHostsFile={_fwd(base / "known_hosts")}"')
        env = _child_env(GIT_SSH_COMMAND=ssh, GIT_SSH_VARIANT="ssh", GIT_CONFIG_GLOBAL="NUL", GIT_CONFIG_NOSYSTEM="1",
                         GIT_TERMINAL_PROMPT="0")
        got = _run([GIT, "ls-remote", f"git@github.com:{owner}/{repo}.git", "HEAD"], "git ls-remote", env=env,
                   cwd=os.environ.get("TEMP") or SYSTEM32)
        if got.returncode:
            meta["error"] = _scrub(got.stderr or got.stdout) or f"git ls-remote exited {got.returncode}"
        else:
            meta.update(status="verified", read_ok_at=now(), error=None)
        _save(keyid, meta)
        return _view(keyid, meta)


OPS = {"add": (add, ("owner", "repo")), "register": (register, ("keyid",)), "verify": (verify, ("keyid",))}


def post(body):
    """POST /api/keys. Unknown keys are refused by name (§0.4); the answer is the key's view, the echo to check."""
    if not isinstance(body, dict):
        raise RoomError(400, "/api/keys takes a JSON object")
    op = body.get("op")
    if op not in OPS:
        raise RoomError(400, f"op must be one of {list(OPS)}, got {op!r}")
    fn, keys = OPS[op]
    unknown = sorted(set(body) - {"op", *keys})
    missing = [k for k in keys if k not in body]
    if unknown or missing:
        raise RoomError(400, f"/api/keys op {op} takes {list(keys)}; unknown {unknown}, missing {missing}")
    return fn(*(body[k] for k in keys))
