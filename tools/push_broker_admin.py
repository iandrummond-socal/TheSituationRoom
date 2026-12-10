"""Explicit setup: prepare as the room user, provision as admin. No secret argv.

On Windows both push services run under their own virtual accounts and provisioning is elevated.
On macOS they are two per-user launchd agents: `install`, `uninstall`, `start`, `stop` and `status`
drive them, and the account/operator verbs use file ownership and mode instead of DACL handles.
"""
import argparse
import contextlib
import ctypes
import datetime
import getpass
import hashlib
import json
import os
import pathlib
import plistlib
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import traceback

from pushbroker import git as brokergit, grants, ipc, keychain, policy, service, telegram


RUN = subprocess.run          # launchctl runner; tests replace it
WINDOWS = os.name == "nt"     # the native service model; a test that simulates Windows patches this


def _windows_service():
    """Whether the Windows service machinery is under test or native. macOS uses launchd for the same functions."""
    return WINDOWS


def _windows_acl():
    """Whether the ACL checks are Windows. macOS uses POSIX ownership and mode."""
    return WINDOWS


def _private_path(path, *, directory=False, key=False):
    """The POSIX form of a held-handle check: a plain path (never a link), this user's, and no one else can
    write it. A key also refuses every group/other permission. -> its lstat. Raises ValueError by shape."""
    info = os.lstat(path)
    if (stat.S_ISLNK(info.st_mode) or bool(stat.S_ISDIR(info.st_mode)) != directory
            or (not directory and info.st_nlink != 1)):
        raise ValueError("link, wrong kind or hard-linked")
    if info.st_uid != os.getuid() or info.st_mode & (0o077 if key else (stat.S_IWGRP | stat.S_IWOTH)):
        raise ValueError("owner or mode")
    return info


def _launchd():
    from room import launchd
    return launchd


def _agents():
    launchd = _launchd()
    return (launchd.PUSH_BROKER, launchd.PUSH_CLIENT)


def elevated():
    if os.name != "nt":
        return                        # a per-user launchd agent needs no elevation
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise policy.Refused("push provisioning requires an elevated Windows administrator")


def write(path, body):
    path = pathlib.Path(path)
    temporary = path.with_suffix(".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump(body, output, indent=2)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _protected_targets(paths):
    for path, account in paths:
        expected = ipc.sid(account)
        ipc.require_protected(path.parent, [expected])
        ipc.require_protected(path, [expected])
        if not path.is_file() or os.path.lexists(path.with_suffix(".new")):
            raise policy.Refused("protected enrollment target unavailable; explicit operator recovery required")


def install(runtime, git_path, ssh_path, room_user, registry):
    elevated()
    if not _windows_service():
        return _install_posix(runtime, git_path, ssh_path, room_user, registry)
    import win32api
    import win32con
    import win32security
    import win32service
    import win32serviceutil
    runtime = pathlib.Path(runtime)
    if runtime != service.ROOT / "app" or runtime.exists():
        raise policy.Refused("installation needs a new absolute machine runtime directory")
    if str(runtime).lower().startswith(str(pathlib.Path(__file__).resolve().parents[1]).lower()):
        raise policy.Refused("service runtime must be outside the development checkout")
    try:
        # The registry path is fixed here, in both protected configs; no request, chair or environment can move it.
        registry = pathlib.Path(registry)
        if not registry.is_absolute():
            raise ValueError("relative registry")
        grants.parse_registry(registry.read_bytes())
        registry = str(registry)
        room_user_sid = ipc.sid(room_user)
        executables = []
        for value in (git_path, ssh_path):
            executable = pathlib.Path(value)
            if not executable.is_absolute():
                raise ValueError("relative executable")
            executable = executable.resolve(strict=True)
            if not executable.is_file():
                raise ValueError("executable is not a file")
            executables.append(str(executable))
        git_path, ssh_path = executables
    except Exception:
        raise policy.Refused("installation user or Git/SSH paths unavailable; no setup performed") from None
    source = pathlib.Path(__file__).resolve().parents[1] / "pushbroker"
    with ipc.InstallTree(service.ROOT) as tree:
        tree.create(runtime)
        shutil.copytree(source, runtime / "pushbroker", ignore=shutil.ignore_patterns("__pycache__"))
        for kind, svc, cls in (("broker", "TSaRPushBroker", "BrokerService"), ("client", "TSaRPushClient", "ClientService")):
            win32serviceutil.InstallService(str(runtime / "pushbroker" / "host") + "." + cls, svc, svc,
                                           userName="NT SERVICE\\" + svc, startType=win32service.SERVICE_AUTO_START)
            manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
            try:
                handle = win32service.OpenService(manager, svc, win32con.WRITE_DAC | win32service.SERVICE_CHANGE_CONFIG)
                try:
                    # Delayed start: the pair comes back after a reboot once the box has settled. Set before the DACL narrows.
                    win32service.ChangeServiceConfig2(handle, win32service.SERVICE_CONFIG_DELAYED_AUTO_START_INFO, True)
                    security = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor("D:P(A;;GA;;;SY)(A;;GA;;;BA)", 1)
                    win32service.SetServiceObjectSecurity(handle, win32security.DACL_SECURITY_INFORMATION, security)
                finally:
                    handle.Close()
            finally:
                manager.Close()
            ipc.protected_directory(service.ROOT / kind, ipc.sid("NT SERVICE\\" + svc), tree)
        credential = secrets.token_hex(32)
        write(service.ROOT / "broker" / "config.json", dict(machine=socket.gethostname(), git=git_path,
              ssh=ssh_path, registry=registry, accounts={}, telegram={"token": "", "user_id": 0},
              clients={"machine_client": {"credential": credential}}))
        write(service.ROOT / "client" / "config.json", dict(client_id="machine_client", credential=credential,
              room_user_sid=room_user_sid, registry=registry))
        tree.grant_code_read((service.ROOT, runtime),
            (ipc.sid("NT SERVICE\\TSaRPushBroker"), ipc.sid("NT SERVICE\\TSaRPushClient")))


def _install_posix(runtime, git_path, ssh_path, room_user, registry):
    """The macOS install: a private runtime tree, both configs, and the two launchd agents loaded.

    There are no per-service accounts here: both agents run as the logged-in user, so that user is the
    room user the client socket accepts. The Windows DACL work has a simpler POSIX analogue: the tree is
    this user's, mode 0700/0600, which ipc.require_protected and require_admin_code accept.
    """
    import pwd
    launchd = _launchd()
    runtime = pathlib.Path(runtime)
    if runtime != service.ROOT / "app" or runtime.exists():
        raise policy.Refused("installation needs a new absolute machine runtime directory")
    if str(runtime).lower().startswith(str(pathlib.Path(__file__).resolve().parents[1]).lower()):
        raise policy.Refused("service runtime must be outside the development checkout")
    try:
        registry = pathlib.Path(registry)
        if not registry.is_absolute():
            raise ValueError("relative registry")
        grants.parse_registry(registry.read_bytes())
        registry = str(registry)
        executables = []
        for value in (git_path, ssh_path):
            executable = pathlib.Path(value)
            if not executable.is_absolute():
                raise ValueError("relative executable")
            executable = executable.resolve(strict=True)
            if not executable.is_file():
                raise ValueError("executable is not a file")
            executables.append(str(executable))
        git_path, ssh_path = executables
        entry = pwd.getpwuid(int(room_user)) if str(room_user).isdigit() else pwd.getpwnam(room_user)
        room_user_sid = str(entry.pw_uid)
    except Exception:
        raise policy.Refused("installation user or Git/SSH paths unavailable; no setup performed") from None
    if room_user_sid != str(os.getuid()):
        raise policy.Refused("the push agents run as the logged-in user; the room user must be that account")
    source = pathlib.Path(__file__).resolve().parents[1] / "pushbroker"
    service.ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(service.ROOT, 0o700)
    for kind in ("broker", "client"):
        (service.ROOT / kind).mkdir(exist_ok=True)
        os.chmod(service.ROOT / kind, 0o700)
    runtime.mkdir(parents=True)
    os.chmod(runtime, 0o700)
    shutil.copytree(source, runtime / "pushbroker", ignore=shutil.ignore_patterns("__pycache__"))
    os.chmod(runtime / "pushbroker", 0o700)
    for path in (runtime / "pushbroker").iterdir():
        if path.is_file():
            os.chmod(path, 0o600)
    credential = secrets.token_hex(32)
    if keychain.available():
        keychain.put(keychain.SERVICE, "client.machine_client", credential)
        credential_value = keychain.reference("client.machine_client")
    else:
        credential_value = credential
    write(service.ROOT / "broker" / "config.json", dict(machine=socket.gethostname(), git=git_path,
          ssh=ssh_path, registry=registry, accounts={}, telegram={"token": "", "user_id": 0},
          clients={"machine_client": {"credential": credential_value}}))
    write(service.ROOT / "client" / "config.json", dict(client_id="machine_client",
          credential=credential_value, room_user_sid=room_user_sid, registry=registry))
    for kind in ("broker", "client"):
        os.chmod(service.ROOT / kind / "config.json", 0o600)
    environment = {"TSAR_PUSH_ROOT": str(service.ROOT)}
    for agent in _agents():
        launchd.install(sys.executable, runtime, env=environment, agent=agent, run=RUN)
    print(f"Push agents installed for the room user {entry.pw_name} ({room_user_sid}) and loaded.")


def reset_room(room_id):
    """Revoke a room's binding and grants first, then drop its credential so the room can register again.
    Offline: both services must be stopped, so no live grant, ask or queued attempt survives the reset."""
    elevated()
    policy.name(room_id)
    _stopped()
    audit, rooms = service.ROOT / "broker" / "audit.db", service.ROOT / "client" / "rooms.json"
    try:
        with contextlib.closing(sqlite3.connect(audit)) as db, db:
            # A literal prefix test: LIKE would read the "_" a room id may hold as a wildcard.
            db.execute("UPDATE grants SET state='ended', reason='room reset' WHERE state='live' AND substr(key, 1, ?) = ?",
                       (len(room_id) + 1, room_id + ":"))
            db.execute("DELETE FROM bindings WHERE room_id=?", (room_id,))
        table = json.loads(rooms.read_text(encoding="utf-8")) if rooms.exists() else {}
        table.pop(room_id, None)
        write(rooms, table)
    except Exception:
        raise policy.Refused("room reset incomplete; repair the cause and re-run reset-room " + room_id +
                             " with both services stopped (it is idempotent). The room's state/push_client.json "
                             "stays in place until it completes") from None
    print("Room reset: binding and grants ended, credential dropped. Delete the room's state/push_client.json, "
          "start both services; the room registers again on its next poll.")


# One whole line: optional KEY=, optional matching quotes, then exactly a Telegram bot token and nothing else.
TOKEN_LINE = re.compile(r"""\s*(?:[A-Za-z_][A-Za-z0-9_]*\s*=\s*)?(["']?)(\d{6,}:[A-Za-z0-9_-]{30,})\1\s*""")
INPUT_FILE_MAX = 4096


def _input_text(path):
    """One operator-named plain file as text: absolute, regular, no link, bounded. Any failure is one fixed refusal."""
    try:
        path = pathlib.Path(path)
        if not path.is_absolute():
            raise ValueError("relative")
        info = os.lstat(path)
        if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or info.st_size > INPUT_FILE_MAX):
            raise ValueError("not a small plain file")
        with path.open("rb") as source:
            raw = source.read(INPUT_FILE_MAX + 1)
        if len(raw) > INPUT_FILE_MAX:
            raise ValueError("grew")
        return raw.decode("utf-8-sig")
    except Exception:
        raise policy.Refused("input file unusable") from None


def _token_from_file(path):
    lines = [line for line in _input_text(path).splitlines() if line.strip() and not line.lstrip().startswith("#")]
    match = TOKEN_LINE.fullmatch(lines[0]) if len(lines) == 1 else None
    if not match:
        raise policy.Refused("token file must hold exactly one whole bot token")
    return match.group(2)


def _ids_from_pairing(path):
    """The phone user id and the room bot's id (the numeric prefix of its token) from the room's Telegram pairing file."""
    try:
        value = json.loads(_input_text(path), object_pairs_hook=_unique_fields)
        user_id, prefix = value["user_id"], re.match(r"(\d+):", value["token"])
        if type(user_id) is not int or user_id <= 0 or not prefix or int(prefix.group(1)) <= 0:
            raise ValueError("shape")
        return user_id, int(prefix.group(1))
    except Exception:
        raise policy.Refused("pairing file unusable") from None


def bot(user_id=None, room_bot_id=None, token_file=None, pairing_file=None):
    elevated()
    if pairing_file is not None:
        if user_id is not None or room_bot_id is not None:
            raise policy.Refused("give a pairing file or both ids, not both")
        user_id, room_bot_id = _ids_from_pairing(pairing_file)
    if type(user_id) is not int or user_id <= 0 or type(room_bot_id) is not int or room_bot_id <= 0:
        raise policy.Refused("fixed Telegram user id and room bot id required")
    token = (_token_from_file(token_file) if token_file is not None
             else getpass.getpass("Broker bot token (protected store only): "))
    response = telegram.api(token, "getMe", {})
    if response.get("id") == room_bot_id or response.get("is_bot") is not True:
        raise policy.Refused("approval bot must differ from room text bot")
    path = service.ROOT / "broker" / "config.json"
    cfg = policy.load(path)
    _protected_targets(((path, "NT SERVICE\\TSaRPushBroker"),))
    if keychain.available():
        keychain.put(keychain.SERVICE, "broker.telegram", token)
        stored_token = keychain.reference("broker.telegram")
    else:
        stored_token = token
    cfg["telegram"] = {"token": stored_token, "user_id": user_id, "bot_id": response["id"], "room_bot_id": room_bot_id}
    write(path, cfg)
    print("Stored directly. Start private phone chat; restart the broker to load it.")


@contextlib.contextmanager
def _account_parent(path, broker_sid):
    if not _windows_acl():
        try:
            _private_path(path, directory=True)
        except Exception as error:
            raise policy.Refused("account directory unavailable" + _failure_site(error)
                                 + "; explicit operator recovery required") from None
        yield
        return
    handle = None
    try:
        try:
            _, con, files, _, _, _ = ipc.windows()
            handle = files.CreateFile(str(path), con.READ_CONTROL | ipc.FILE_READ_ATTRIBUTES,
                con.FILE_SHARE_READ | con.FILE_SHARE_WRITE, None, con.OPEN_EXISTING,
                con.FILE_FLAG_BACKUP_SEMANTICS | ipc.FILE_FLAG_OPEN_REPARSE_POINT, None)
            info = files.GetFileInformationByHandle(handle)
            if (info[0] & con.FILE_ATTRIBUTE_REPARSE_POINT or not info[0] & con.FILE_ATTRIBUTE_DIRECTORY
                    or os.path.normcase(ipc._final(handle)) != os.path.normcase(os.path.normpath(str(path)))):
                raise ValueError("invalid broker directory")
            allowed = ipc.ADMIN_SIDS | {broker_sid}
            ipc._handle_acl(handle, allowed=allowed, readers=allowed)
        except policy.Refused:
            raise
        except Exception as error:
            raise policy.Refused("account directory unavailable" + _failure_site(error)
                                 + "; explicit operator recovery required") from None
        yield
    finally:
        if handle is not None:
            handle.Close()


@contextlib.contextmanager
def _protect_key(path, broker_sid):
    if not _windows_acl():
        try:
            _private_path(path, key=True)
        except Exception as error:
            raise policy.Refused("fresh account key protection unavailable" + _failure_site(error)
                                 + "; explicit operator recovery required") from None
        yield
        return
    handle = None
    try:
        try:
            _, con, files, _, security, _ = ipc.windows()
            handle = files.CreateFile(str(path), con.READ_CONTROL | con.WRITE_DAC | con.WRITE_OWNER |
                ipc.FILE_READ_ATTRIBUTES, con.FILE_SHARE_READ, None, con.OPEN_EXISTING,
                ipc.FILE_FLAG_OPEN_REPARSE_POINT, None)
            info = files.GetFileInformationByHandle(handle)
            expected = ipc.identity(handle)
            final = os.path.normcase(os.path.normpath(str(path)))
            if (info[0] & (con.FILE_ATTRIBUTE_REPARSE_POINT | con.FILE_ATTRIBUTE_DIRECTORY)
                    or info[7] != 1 or os.path.normcase(ipc._final(handle)) != final):
                raise ValueError("invalid fresh key")
            flags = security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
            initial = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT, flags)
            owner = security.ConvertSidToStringSid(initial.GetSecurityDescriptorOwner())
            if owner not in ipc.ADMIN_SIDS | {ipc.current_sid()}:
                raise ValueError("unexpected fresh key owner")
            desired = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;" + broker_sid + ")", 1)
            security.SetSecurityInfo(handle, security.SE_FILE_OBJECT,
                flags | security.PROTECTED_DACL_SECURITY_INFORMATION,
                desired.GetSecurityDescriptorOwner(), None, desired.GetSecurityDescriptorDacl(), None)
            observed = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT, flags)
            acl = observed.GetSecurityDescriptorDacl()
            if (security.ConvertSidToStringSid(observed.GetSecurityDescriptorOwner()) != "S-1-5-32-544"
                    or not observed.GetSecurityDescriptorControl()[0] & 0x1000 or acl is None):
                raise ValueError("fresh key protection not echoed")
            expected_aces = {"S-1-5-18": 0x1f01ff, "S-1-5-32-544": 0x1f01ff, broker_sid: 0x120089}
            if acl.GetAceCount() != len(expected_aces):
                raise ValueError("unexpected fresh key grants")
            for index in range(acl.GetAceCount()):
                ace = acl.GetAce(index)
                principal = security.ConvertSidToStringSid(ace[2])
                if ace[0] != (0, 0) or expected_aces.pop(principal, None) != ace[1]:
                    raise ValueError("fresh key read grant not echoed")
            if expected_aces or ipc.identity(handle) != expected or os.path.normcase(ipc._final(handle)) != final:
                raise ValueError("fresh key identity or grants changed")
        except policy.Refused:
            raise
        except Exception as error:
            raise policy.Refused("fresh account key protection unavailable" + _failure_site(error)
                                 + "; explicit operator recovery required") from None
        yield
    finally:
        if handle is not None:
            handle.Close()


def account(account_id, owner, known_hosts):
    elevated()
    policy.name(account_id)
    owner = policy.destination(owner, "x")[0]
    key = service.ROOT / "broker" / (account_id + ".key")
    if os.path.lexists(key):
        raise policy.Refused("account key exists; rotation needs explicit recovery procedure")
    pin = pathlib.Path(known_hosts).read_bytes()
    lines = [line.split() for line in pin.decode("ascii").splitlines() if line.strip() and not line.startswith("#")]
    if not lines or any(len(line) < 3 or line[0] != "github.com" for line in lines):
        raise policy.Refused("known_hosts must pin github.com")
    path = service.ROOT / "broker" / "config.json"
    cfg = policy.load(path)
    if account_id in cfg["accounts"]:
        raise policy.Refused("account already configured; rotation needs explicit recovery procedure")
    # Exactly one enrolled account per owner; a pre-grant string entry is refused by name until it is re-made.
    service.account_rows({**cfg["accounts"], account_id: {"owner": owner, "key": str(key)}})
    from pushbroker.git import environment, run
    keygen = pathlib.Path(cfg["ssh"]).with_name("ssh-keygen.exe" if os.name == "nt" else "ssh-keygen")
    broker_sid = ipc.sid("NT SERVICE\\TSaRPushBroker")
    # Only a fresh broker-owned key is published; interrupted setup requires operator recovery.
    with _account_parent(key.parent, broker_sid):
        if os.path.lexists(key):
            raise policy.Refused("account key exists; rotation needs explicit recovery procedure")
        if os.path.lexists(path.with_suffix(".new")):
            raise policy.Refused("account configuration publication interrupted; explicit operator recovery required")
        pin_path = key.parent / "known_hosts"
        pin_temporary = pin_path.with_suffix(".new")
        if os.path.lexists(pin_temporary):
            raise policy.Refused("account host pin publication interrupted; explicit operator recovery required")
        existing_pin = os.path.lexists(pin_path)
        if existing_pin and pin_path.read_bytes() != pin:
            raise policy.Refused("account host pin differs; rotation needs explicit recovery procedure")
        run([str(keygen), "-t", "ed25519", "-N", "", "-f", str(key), "-C", "tsar-broker:" + account_id],
            cwd=key.parent, env=environment(key.parent), timeout=30)
        with _protect_key(key, broker_sid):
            if not existing_pin:
                with pin_temporary.open("xb") as output:
                    output.write(pin)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(pin_temporary, pin_path)
            cfg["accounts"][account_id] = {"owner": owner, "key": str(key)}
            write(path, cfg)
    print("Generated in broker only; register the .pub on GitHub as a separate owner action.")


def _plain_key(path, broker_sid):
    """Read only, on one held handle: the account key is a plain single-link file at exactly `path`, owned by administrators,
    its DACL protected, writable by administrators only and readable by the broker (and no one else)."""
    if not _windows_acl():
        try:
            _private_path(path, key=True)
        except Exception as error:
            raise policy.Refused("account key is not the plain protected broker file" + _failure_site(error)
                                 + "; explicit operator recovery required") from None
        return
    handle = None
    try:
        try:
            _, con, files, _, security, _ = ipc.windows()
            handle = files.CreateFile(str(path), con.READ_CONTROL | ipc.FILE_READ_ATTRIBUTES,
                con.FILE_SHARE_READ | con.FILE_SHARE_WRITE, None, con.OPEN_EXISTING, ipc.FILE_FLAG_OPEN_REPARSE_POINT, None)
            info = files.GetFileInformationByHandle(handle)
            if (info[0] & (con.FILE_ATTRIBUTE_REPARSE_POINT | con.FILE_ATTRIBUTE_DIRECTORY) or info[7] != 1
                    or os.path.normcase(ipc._final(handle)) != os.path.normcase(os.path.normpath(str(path)))):
                raise ValueError("invalid account key")
            descriptor = ipc._handle_acl(handle, readers=ipc.ADMIN_SIDS | {broker_sid})
            acl = descriptor.GetSecurityDescriptorDacl()
            readable = any(security.ConvertSidToStringSid(ace[2]) == broker_sid and ace[0][0] == 0 and ace[1] & READ_KEY == READ_KEY
                           for ace in map(acl.GetAce, range(acl.GetAceCount())))
            if not descriptor.GetSecurityDescriptorControl()[0] & 0x1000 or not readable:
                raise ValueError("account key DACL is not the protected broker-read one")
        except policy.Refused:
            raise
        except Exception as error:
            raise policy.Refused("account key is not the plain protected broker file" + _failure_site(error)
                                 + "; explicit operator recovery required") from None
    finally:
        if handle is not None:
            handle.Close()


def migrate(account_id, owner):
    """Convert one legacy account row (id -> key path string) to {owner, key}, for a key this tool already made at broker/<id>.key.
    Offline. It never generates, adopts or rotates a key and never touches a token, pin or any other field."""
    elevated()
    policy.name(account_id)
    owner = policy.destination(owner, "x")[0]
    _stopped()
    path = service.ROOT / "broker" / "config.json"
    key = service.ROOT / "broker" / (account_id + ".key")
    cfg = policy.load(path)
    accounts = cfg.get("accounts")
    if not isinstance(accounts, dict) or account_id not in accounts:
        raise policy.Refused("no account row for that id; migrate only converts an existing row")
    wanted = {"owner": owner, "key": str(key)}
    row = accounts[account_id]
    if row == wanted:
        service.account_rows(accounts)
        print("Account row already migrated; nothing written.")
        return
    if not isinstance(row, str) or os.path.normcase(os.path.normpath(row)) != os.path.normcase(str(key)):
        raise policy.Refused("account row is not the legacy path of this account's broker key; migrate adopts, rotates and "
                             "overwrites nothing")
    _protected_targets(((path, "NT SERVICE\\TSaRPushBroker"),))
    _plain_key(key, ipc.sid("NT SERVICE\\TSaRPushBroker"))
    migrated = {**accounts, account_id: wanted}
    service.account_rows(migrated)              # the whole resulting table, so a second row for the owner refuses here
    write(path, {**cfg, "accounts": migrated})
    print(f"Account row migrated for {account_id}: owner {owner}, key unchanged, every other field untouched.")


def revoke():
    elevated()
    if not _windows_service():
        launchd = _launchd()
        for agent in _agents():
            launchd.stop(agent, run=RUN)
        for agent in _agents():
            if launchd.status(run=RUN, agent=agent)["loaded"]:
                raise policy.Refused(agent.label + " is still loaded; explicit operator recovery required")
        print("Push agents stopped; every grant ended with them (authority is memory only), so none can authorize "
              "a future dispatch.")
        return
    import winerror
    import win32service
    import win32serviceutil
    names = ("TSaRPushClient", "TSaRPushBroker")
    failed = set()
    for name in names:
        try:
            win32serviceutil.StopService(name)
        except Exception as error:
            if getattr(error, "winerror", None) not in (
                    winerror.ERROR_SERVICE_NOT_ACTIVE, winerror.ERROR_SERVICE_CANNOT_ACCEPT_CTRL):
                failed.add(name)
    for name in names:
        try:
            win32serviceutil.WaitForServiceStatus(name, win32service.SERVICE_STOPPED, 15)
        except Exception:
            failed.add(name)
    if failed:
        raise policy.Refused("revocation incomplete for " + ", ".join(name for name in names if name in failed) +
                             "; explicit operator recovery required")
    print("Push services stopped; every grant ended with them (authority is memory only), so none can authorize a future dispatch.")


def start():
    """Start both push services. Windows starts the SCM services; macOS kickstarts the launchd agents."""
    elevated()
    _start_services()
    print("Push services started: broker then client.")


def stop():
    """Stop both push services and confirm it. The same work `revoke` reports, without the grant wording."""
    elevated()
    revoke()


def status():
    """Read-only: what the platform's service manager knows about both push services."""
    elevated()
    if not _windows_service():
        launchd = _launchd()
        rows = {agent.label: launchd.status(run=RUN, agent=agent) for agent in _agents()}
        print(json.dumps(rows, indent=2, sort_keys=True))
        return rows
    rows, missing = _service_rows()
    for name, state, start_type, runs_as, binary, loaded in rows:
        print(f"{name}: {STATES.get(state, state)}, start {STARTS.get(start_type, start_type)}, runs as {runs_as}\n"
              f"  binary {binary}\n  host class {loaded}")
    if missing:
        raise policy.Refused("not registered: " + ", ".join(missing) + "; a partial install needs explicit operator recovery")
    return rows


def uninstall():
    """Remove both push services' registrations. macOS bootouts and deletes the two plists; data stays."""
    elevated()
    if _windows_service():
        raise policy.Refused("uninstall is the launchd command; on Windows use revoke for the services")
    launchd = _launchd()
    out = {agent.label: launchd.uninstall(run=RUN, agent=agent) for agent in _agents()}
    print(json.dumps(out, indent=2, sort_keys=True))
    return out


SERVICES = (("TSaRPushBroker", "BrokerService"), ("TSaRPushClient", "ClientService"))
FIX_COMMITS = ("3e3d564", "6ea06ef")        # the job-object and PROGRAMDATA fixes an updated payload must contain
REQUIRED = {"__init__.py", "host.py", "service.py"}
PAYLOAD_NAME = re.compile(r"[A-Za-z0-9_]+\.(?:py|txt)")
MAX_BLOB, MAX_FILES = 256 * 1024, 32        # one bound per payload file; the listing rides git.run's 64 KiB cap, far above 32 rows
COMMIT_ID = re.compile(r"[0-9a-f]{40}")
READ_EXECUTE = 0x1200a9                     # FILE_GENERIC_READ | FILE_GENERIC_EXECUTE, as ipc.grant_code_read echoes
READ_KEY = 0x120089                         # the broker's read-only grant on an account key (_protect_key)
STATES = {1: "STOPPED", 2: "START_PENDING", 3: "STOP_PENDING", 4: "RUNNING", 5: "CONTINUE_PENDING", 6: "PAUSE_PENDING", 7: "PAUSED"}
STARTS = {0: "BOOT", 1: "SYSTEM", 2: "AUTO", 3: "DEMAND", 4: "DISABLED"}


def _git_blob(git, repo, env, oid):
    """One blob's bytes, unmodified (git.run decodes text), never more than MAX_BLOB."""
    with subprocess.Popen([git, "cat-file", "blob", oid], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:     # the runner has no console: don't open one per blob
        data = process.stdout.read(MAX_BLOB + 1)
        if len(data) > MAX_BLOB:
            process.kill()
            raise policy.Refused("payload file over its size bound")
        if process.wait(30):
            raise policy.Refused("payload file unreadable")
    return data


def _source(commit, repo, git):
    """{name: bytes} of pushbroker/ at an exact, landed commit that contains both fixes, straight from Git's objects.
    Trust: the checkout and this tool are the owner's own, as for install and account; the bytes are checked again once written."""
    if not COMMIT_ID.fullmatch(commit):
        raise policy.Refused("--commit must be a full 40-hex commit id")
    env = brokergit.environment(tempfile.gettempdir())

    def text(*args):
        return brokergit.run([git, *args], cwd=repo, env=env, timeout=30)

    def contains(older, newer, why):
        try:
            text("merge-base", "--is-ancestor", older, newer)
        except brokergit.CommandFailed as error:
            if error.code == 1:
                raise policy.Refused(why) from None
            raise
    try:
        found = text("rev-parse", "--verify", "--quiet", commit + "^{commit}").strip()
    except brokergit.CommandFailed:
        found = ""
    if found != commit:
        raise policy.Refused("commit not found in this checkout")
    for fix in FIX_COMMITS:
        contains(text("rev-parse", "--verify", fix + "^{commit}").strip(), commit, "commit does not contain fix " + fix)
    contains(commit, "refs/heads/main", "commit is not landed on main")
    rows = [row for row in text("ls-tree", "-z", "-l", commit, "pushbroker/").split("\0") if row]
    source = {}
    for row in rows:
        meta, _, path = row.partition("\t")
        fields = meta.split()
        name = path.removeprefix("pushbroker/")
        if (len(fields) != 4 or fields[:2] != ["100644", "blob"] or not PAYLOAD_NAME.fullmatch(name)
                or not fields[3].isdigit() or int(fields[3]) > MAX_BLOB or len(rows) > MAX_FILES):
            raise policy.Refused("pushbroker/ holds an entry outside the flat plain-file payload shape")
        source[name] = _git_blob(git, repo, env, fields[2])
    if not REQUIRED <= set(source):
        raise policy.Refused("commit's pushbroker/ lacks a required file")
    return source


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _installed(app):
    """Read only: ({name: sha256} of app/pushbroker's plain files, [extras]); extras are anything else under app."""
    found, extras = {}, []
    runtime = app / "pushbroker"
    try:
        for entry in os.scandir(app):
            if entry.name != "pushbroker":
                extras.append(entry.name)
        for entry in os.scandir(runtime):
            info = entry.stat(follow_symlinks=False)
            if (stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
                    and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                found[entry.name] = _digest(pathlib.Path(entry.path).read_bytes())
            else:
                extras.append("pushbroker/" + entry.name + "/")
    except OSError:
        raise policy.Refused("installed app unreadable; this action updates, it never installs") from None
    return found, sorted(extras)


def _compare(commit, source, installed, extras):
    """Print every file's source vs installed hash. -> True when the installed tree is exactly the source."""
    print(f"source {commit} vs installed {service.ROOT / 'app'}")
    same = not extras
    for name in sorted(set(source) | set(installed)):
        wanted = _digest(source[name]) if name in source else None
        have = installed.get(name)
        verdict = "same" if wanted == have else "differs" if wanted and have else "missing" if wanted else "EXTRA"
        same = same and verdict == "same"
        print(f"  {name:20} source {(wanted or '-')[:12]:12} installed {(have or '-')[:12]:12} {verdict}")
    for extra in extras:
        print(f"  {extra:20} EXTRA (replaced by an update)")
    return same


def _service_sids():
    return [ipc.sid("NT SERVICE\\" + name) for name, _ in SERVICES]


def _stopped():
    if not _windows_service():
        launchd = _launchd()
        for agent in _agents():
            if launchd.status(run=RUN, agent=agent)["loaded"]:
                raise policy.Refused(agent.label + " is not stopped; stop both agents and confirm first")
        return
    import win32service
    import win32serviceutil
    for name, _ in SERVICES:
        try:
            state = win32serviceutil.QueryServiceStatus(name)[1]
        except Exception:
            raise policy.Refused(name + " state unavailable; both services must be confirmed stopped") from None
        if state != win32service.SERVICE_STOPPED:
            raise policy.Refused(name + " is not stopped; run revoke and confirm both stopped first")


def _registrations():
    """Read only, per service: start type, start name, binary, DACL and the class its host loads. Refuses a registration that
    is not the one the install action made (auto start, its own virtual account, host.py of this runtime).

    On macOS it is the stable shape of the launchd plist (ours, its label and program), not the loaded state: an
    update stops the agents in between its two reads, so runtime state would differ for the wrong reason."""
    if not _windows_acl():
        launchd = _launchd()
        out = {}
        for agent in _agents():
            path = launchd.plist_path(agent)
            if not (path.exists() and launchd.ours(path)):
                raise policy.Refused(agent.label + " is not installed; run install first")
            try:
                data = plistlib.loads(path.read_bytes())
            except (OSError, ValueError, plistlib.InvalidFileException):
                raise policy.Refused(agent.label + " plist unreadable; run install again") from None
            program = data.get("ProgramArguments")
            if (data.get("Label") != agent.label or not isinstance(program, list)
                    or tuple(program[1:]) != agent.argv):
                raise policy.Refused(agent.label + " plist is not the installed one")
            out[agent.label] = (data.get("Label"), tuple(program))
        return out
    import win32api
    import win32con
    import win32security
    import win32service
    out = {}
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        for name, cls in SERVICES:
            handle = win32service.OpenService(manager, name, win32service.SERVICE_QUERY_CONFIG | win32con.READ_CONTROL)
            try:
                config = win32service.QueryServiceConfig(handle)
                descriptor = win32service.QueryServiceObjectSecurity(handle, win32security.DACL_SECURITY_INFORMATION)
                sddl = win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
                    descriptor, 1, win32security.DACL_SECURITY_INFORMATION)
            finally:
                win32service.CloseServiceHandle(handle)
            # pywin32 keeps the class as the default value of the service's PythonClass subkey.
            loaded = win32api.RegQueryValue(win32con.HKEY_LOCAL_MACHINE,
                                            "System\\CurrentControlSet\\Services\\" + name + "\\PythonClass")
            if (config[1] != win32service.SERVICE_AUTO_START or config[7] != "NT SERVICE\\" + name
                    or loaded != str(service.ROOT / "app" / "pushbroker" / "host") + "." + cls):
                raise policy.Refused(name + " registration is not the installed one")
            out[name] = (config[0], config[1], config[3], config[7], sddl)
    finally:
        win32service.CloseServiceHandle(manager)
    return out


def _fingerprint():
    """The protected stores' identity without reading them: root children, then every broker and client file's size,
    mtime and id."""
    names, files = sorted(p.name for p in service.ROOT.iterdir()), {}
    for kind in ("broker", "client"):
        for path in sorted((service.ROOT / kind).iterdir()):
            info = os.stat(path)
            files[str(path)] = (info.st_size, info.st_mtime_ns, info.st_ino)
    return names, files


def _check_code(path, service_sids, directory):
    """One code path of the runtime: plain, admin-owned, writable by administrators only, readable by exactly the two
    services (their read grant present), and no hard-linked file."""
    if not _windows_acl():
        try:
            _private_path(path, directory=directory)
        except Exception as error:
            raise policy.Refused("installed code path is a link, the wrong kind, hard-linked or not private"
                                 + _failure_site(error)) from None
        return
    _, con, files, _, security, _ = ipc.windows()
    handle = files.CreateFile(str(path), ipc.FILE_READ_ATTRIBUTES | con.READ_CONTROL,
        con.FILE_SHARE_READ | con.FILE_SHARE_WRITE, None, con.OPEN_EXISTING,
        con.FILE_FLAG_BACKUP_SEMANTICS | ipc.FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        info = files.GetFileInformationByHandle(handle)
        if (info[0] & con.FILE_ATTRIBUTE_REPARSE_POINT or bool(info[0] & con.FILE_ATTRIBUTE_DIRECTORY) != directory
                or (not directory and info[7] != 1)):
            raise policy.Refused("installed code path is a link, the wrong kind or hard-linked")
        acl = ipc._handle_acl(handle, readers=ipc.ADMIN_SIDS | set(service_sids)).GetSecurityDescriptorDacl()
    finally:
        handle.Close()
    granted = {security.ConvertSidToStringSid(ace[2]) for ace in map(acl.GetAce, range(acl.GetAceCount()))
               if ace[0][0] == 0 and ace[1] & READ_EXECUTE == READ_EXECUTE}
    if not set(service_sids) <= granted:
        raise policy.Refused("service code read grant missing on an installed path")


def _validate_app(app, source, service_sids, loader=False):
    """Read only, on every path of an app tree: exactly the source's files with the source's bytes, each passing _check_code.
    `loader`: the tree is the live `app`, so also run the exact calls the services make when they start."""
    installed, extras = _installed(app)
    if extras or installed != {name: _digest(data) for name, data in source.items()}:
        raise policy.Refused("app tree is not exactly the source payload")
    _check_code(app, service_sids, True)
    _check_code(app / "pushbroker", service_sids, True)
    for name in source:
        _check_code(app / "pushbroker" / name, service_sids, False)
    if loader:
        for path in (service.ROOT, app, app / "pushbroker", app / "pushbroker" / "service.py"):
            ipc.require_admin_code(path)


def update(commit, apply=False, repo=None):
    """Refresh the push runtime's app tree (ProgramData on Windows, Application Support on macOS) from an exact landed
    commit. Report only unless `apply`. Never starts or stops a service, never touches a config, key, pin or enrollment,
    never runs the install action.

    `repo` is the checkout to read commit objects from, as DATA (git cat-file/ls-tree/rev-parse, never a file execution):
    this file's own location by default, or an explicit path for a caller whose own `__file__` is not the checkout (the
    P21-56 elevated runner's vendored copy; revw 476703/477843, orch 477876). The executable bytes this function runs
    stay wherever this file itself was loaded from; only the data-read repo moves."""
    elevated()
    broker = policy.load(service.ROOT / "broker" / "config.json")
    git = pathlib.Path(broker["git"])
    for executable in (git, git.parent):        # the service checks these in its own process; this one runs Git elevated
        ipc.require_admin_code(executable, skip_inherit_only=True)
    app, new, old = service.ROOT / "app", service.ROOT / "app.new", service.ROOT / "app.old"
    source = _source(commit, pathlib.Path(repo) if repo is not None else pathlib.Path(__file__).resolve().parents[1], str(git))
    installed, extras = _installed(app)
    same = _compare(commit, source, installed, extras)
    sids = _service_sids()
    registrations = _registrations()
    if same:
        _validate_app(app, source, sids, loader=True)
        print(f"Installed app matches {commit}; paths and registrations checked; nothing written.")
        return
    # An interrupted run (app.new) is an anomaly and refuses. The prior tree a SUCCESSFUL update keeps at app.old is rotated
    # to a dated name, never deleted. Both are decided here, before the report-only return, so a caller that stops the
    # services between a dry run and an apply (the elevated runner) finds out before it stops anything.
    if os.path.lexists(new):
        raise policy.Refused("app.new exists; explicit operator recovery required")
    rotated = None
    if os.path.lexists(old):
        rotated = old.with_name("app.old." + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        if os.path.lexists(rotated):
            raise policy.Refused(f"{rotated.name} exists; explicit operator recovery required")
    if not apply:
        print((f"Would rotate app.old to {rotated.name} (kept, not deleted). " if rotated else "")
              + "Would replace the app tree. Run again with --apply after both services are stopped.")
        return
    _stopped()
    if rotated:
        try:
            os.replace(old, rotated)
        except Exception as error:
            raise policy.Refused(f"rotating app.old failed{_failure_site(error)}; nothing else changed; explicit operator recovery required") from None
        print(f"Rotated the prior update's app.old to {rotated.name} (kept, not deleted).")
    names, stores = _fingerprint()
    state = ["nothing changed"]
    try:
        state[0] = "app untouched; app.new may exist and is left for operator recovery"
        if _windows_acl():
            with contextlib.closing(ipc.InstallTree.adopt(service.ROOT, sids)) as tree:
                tree.create(new)
                tree.create(new / "pushbroker")
                tree.grant_code_read((new, new / "pushbroker"), sids)   # create() leaves both admin-only; grant before any file
                for name, data in sorted(source.items()):
                    with (new / "pushbroker" / name).open("xb") as output:
                        output.write(data)
                        output.flush()
                        os.fsync(output.fileno())
        else:
            new.mkdir()
            os.chmod(new, 0o700)
            (new / "pushbroker").mkdir()
            os.chmod(new / "pushbroker", 0o700)
            for name, data in sorted(source.items()):
                descriptor = os.open(new / "pushbroker" / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
        _validate_app(new, source, sids)
        if _fingerprint() != (sorted([*names, "app.new"]), stores):
            raise policy.Refused("protected stores or app root changed during the update")
        _stopped()
        os.replace(app, old)
        state[0] = "app is MISSING: the prior tree is at app.old, the new tree at app.new"
        try:
            os.replace(new, app)
        except Exception as error:
            try:
                os.replace(old, app)        # the one restore: back to the prior tree, never a retry of the failed rename
                state[0] = "the prior tree is back at app and the new tree is at app.new"
            except Exception:
                state[0] = "restore failed: app is MISSING, the prior tree is at app.old, the new tree at app.new"
            raise policy.Refused("publishing the new tree failed" + _failure_site(error)) from None
        state[0] = "the new tree is app, the prior tree is kept at app.old, services stopped"
        _validate_app(app, source, sids, loader=True)
        if _registrations() != registrations or _fingerprint() != (sorted([*names, "app.old"]), stores):
            raise policy.Refused("a registration or protected store changed during the update")
    except policy.Refused as error:
        raise policy.Refused(f"{error}; {state[0]}; explicit operator recovery required") from None
    except Exception as error:
        raise policy.Refused(f"update failed{_failure_site(error)}; {state[0]}; explicit operator recovery required") from None
    print(f"Updated app to {commit}; the prior tree is kept at app.old. Services remain STOPPED: start both, then "
          "make a real push and check its receipt. An update is not a push.")


def _service_rows():
    """Read only: [(name, state, start type, start name, binary, loaded class)] for each service, or a named refusal when one is
    not registered (a partial install is recovery, never a thing to build on)."""
    import win32api
    import win32con
    import win32service
    rows, missing = [], []
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        for name, _ in SERVICES:
            try:
                handle = win32service.OpenService(manager, name, win32service.SERVICE_QUERY_CONFIG | win32service.SERVICE_QUERY_STATUS)
            except Exception:
                missing.append(name)
                continue
            try:
                config, status = win32service.QueryServiceConfig(handle), win32service.QueryServiceStatus(handle)
            finally:
                win32service.CloseServiceHandle(handle)
            loaded = win32api.RegQueryValue(win32con.HKEY_LOCAL_MACHINE, "System\\CurrentControlSet\\Services\\" + name + "\\PythonClass")
            rows.append((name, status[1], config[1], config[7], config[3], loaded))
    finally:
        win32service.CloseServiceHandle(manager)
    return rows, missing


def _accounts_state(accounts):
    """-> (legacy ids, migrated ids) of the broker's accounts table, or a fixed refusal. A table that cannot be positively
    classified must never read as 'nothing to migrate': legacy rows are named, modern rows go through the service's own
    whole-table validation."""
    if not isinstance(accounts, dict):
        raise policy.Refused("broker accounts table not recognised; explicit operator recovery required")
    legacy, modern = [], {}
    for account_id, row in accounts.items():
        policy.name(account_id)
        if isinstance(row, str) and row:
            legacy.append(account_id)
        elif isinstance(row, dict):
            modern[account_id] = row
        else:
            raise policy.Refused("broker accounts row not recognised; explicit operator recovery required")
    service.account_rows(modern)
    return sorted(legacy), sorted(modern)


def _config_shape(kind):
    """Names and yes/no only, from a protected config: never a value that could be a credential, token or id."""
    cfg = policy.load(service.ROOT / kind / "config.json")
    print(f"  {kind}\\config.json fields: {', '.join(sorted(cfg))}")
    if isinstance(cfg.get("registry"), str):
        print(f"    registry path: {cfg['registry']}")
    if kind == "broker":
        legacy, migrated = _accounts_state(cfg.get("accounts"))
        for account_id, row in sorted(cfg["accounts"].items()):
            key = service.ROOT / "broker" / (account_id + ".key")
            canonical = row["key"] if isinstance(row, dict) else row
            shape = "legacy string row (needs migrate)" if isinstance(row, str) else f"{{owner, key}} row, owner {row['owner']}"
            print(f"    account {account_id}: {shape}; points at its broker/<id>.key: "
                  f"{os.path.normcase(os.path.normpath(canonical)) == os.path.normcase(str(key))}; key file present: {os.path.lexists(key)}")
        print(f"    accounts recognised: legacy {len(legacy)}, migrated {len(migrated)}")
        enrolled = service.ref_rows(cfg.get("refs"))
        print("    enrolled branches: " + ("; ".join(f"{room}: {', '.join(branches)}" for room, branches in sorted(enrolled.items())) or "none"))
        bot = cfg.get("telegram") if isinstance(cfg.get("telegram"), dict) else {}
        token = bot.get("token")
        token_state = ("keychain" if isinstance(token, str) and token.startswith(keychain.PREFIX)
                       else "inline" if token else "empty")
        print("    telegram set: token " + token_state + ", "
              + ", ".join(f"{field} {bool(bot.get(field))}" for field in ("user_id", "bot_id", "room_bot_id")))


def _room_user_report(account):
    """First line of an inventory that names an account: the client's configured room user SID beside that account's SID.
    A SID is no secret; nothing else from the config is read out. It never raises, so no later refusal can hide it."""
    try:
        configured = policy.load(service.ROOT / "client" / "config.json").get("room_user_sid")
        wanted = ipc.sid(account)
        if not isinstance(configured, str):
            raise ValueError("no room_user_sid")
    except Exception as error:
        print(f"Room user check: unavailable{_failure_site(error)}")
        return
    print(f"Room user check: configured {configured}; {account} is {wanted}; equal {configured == wanted}")


def inventory(commit, room_user=None):
    """Read only: what is installed, in one elevated run. No secret and nothing from inside broker/ or client/ but its shape.
    A partial or mismatched install stops here for recovery; the installed commit is `update` in report-only mode."""
    elevated()
    if room_user is not None:
        _room_user_report(room_user)
    if _windows_service():
        rows, missing = _service_rows()
        print("Services:")
        for name, state, start, runs_as, binary, loaded in rows:
            print(f"  {name}: {STATES.get(state, state)}, start {STARTS.get(start, start)}, runs as {runs_as}\n"
                  f"    binary {binary}\n    host class {loaded}")
        if missing:
            raise policy.Refused("not registered: " + ", ".join(missing) + "; a partial install needs explicit operator recovery")
    else:
        launchd = _launchd()
        print("Agents:")
        rows = {agent.label: launchd.status(run=RUN, agent=agent) for agent in _agents()}
        for label, state in rows.items():
            print(f"  {label}: {'loaded' if state['loaded'] else 'stopped'}, plist installed {state['installed']}"
                  + (f", {state['detail']}" if state["detail"] else ""))
        missing = [label for label, state in rows.items() if not state["installed"]]
        if missing:
            raise policy.Refused("not installed: " + ", ".join(missing) + "; a partial install needs explicit operator recovery")
    _registrations()
    print("Registrations match the installed shape.")
    print("Config shape:")
    for kind in ("broker", "client"):
        _config_shape(kind)
    state = _registry_state({kind: policy.load(service.ROOT / kind / "config.json").get("registry") for kind in ("broker", "client")})
    print(f"    registry state: {state}")
    print(f"    client rooms.json present: {(service.ROOT / 'client' / 'rooms.json').exists()}")
    update(commit)


def _registry_state(values):
    """'ok' (both configs name one absolute registry file that parses), 'missing' (a config has no registry; a named repair,
    not a refusal), or 'differs' / 'invalid'. {kind: the config's registry value or None}."""
    if any(value is None for value in values.values()):
        return "missing"
    texts = list(values.values())
    if not all(isinstance(text, str) and pathlib.Path(text).is_absolute() for text in texts):
        return "invalid"
    if len({os.path.normcase(os.path.normpath(text)) for text in texts}) != 1:
        return "differs"
    try:
        grants.parse_registry(pathlib.Path(texts[0]).read_bytes())
    except (OSError, policy.Refused):
        return "invalid"
    return "ok"


def _registry_arg(registry):
    """The canonical absolute path of a valid room registry file, as text; anything else refuses."""
    value = str(registry)
    try:
        if not pathlib.Path(value).is_absolute() or os.path.normpath(value) != value:
            raise ValueError("not canonical")
        grants.parse_registry(pathlib.Path(value).read_bytes())
    except (OSError, ValueError, policy.Refused):
        raise policy.Refused("registry must be the canonical absolute path of a valid room registry file") from None
    return value


def set_registry(registry):
    """Write the room registry path into both existing service configs that lack it (the 10-15 install predates the setting, and
    both services refuse to start without it). Offline. Equal path: unchanged; a different path refuses. Two files are not one
    transaction: a failure names the completed side and a rerun finishes. Nothing else in a config changes."""
    elevated()
    _stopped()
    value = _registry_arg(registry)
    kinds = ("broker", "client")
    paths = {kind: service.ROOT / kind / "config.json" for kind in kinds}
    _protected_targets(tuple((paths[kind], "NT SERVICE\\TSaRPush" + kind.title()) for kind in kinds))
    configs = {kind: policy.load(paths[kind]) for kind in kinds}
    todo = []
    for kind in kinds:
        current = configs[kind].get("registry")
        if current is None:
            todo.append(kind)
        elif not isinstance(current, str) or os.path.normcase(os.path.normpath(current)) != os.path.normcase(value):
            raise policy.Refused(f"the {kind} config already names a different registry; explicit operator recovery required")
    done = []
    for kind in todo:
        try:
            write(paths[kind], {**configs[kind], "registry": value})
        except Exception as error:
            raise policy.Refused(f"registry not written to the {kind} config{_failure_site(error)}; written to: "
                                 f"{', '.join(done) or 'neither'}; services stay stopped; rerun is safe") from None
        done.append(kind)
    if _registry_state({kind: policy.load(paths[kind]).get("registry") for kind in kinds}) != "ok":
        raise policy.Refused("registry re-read does not show it in both configs; services stay stopped; explicit operator recovery required")
    print("Registry set in: " + (", ".join(done) or "nothing (both configs already named it)") + ". Every other field untouched.")


def _same_path(left, right):
    # These are Windows service paths, so a case-only difference is the same path even when the host
    # (macOS) is case-sensitive: normcase alone is a no-op there.
    return os.path.normcase(os.path.normpath(left)).casefold() == os.path.normcase(os.path.normpath(right)).casefold()


def _carried(old, new):
    """Every room of the old registry file as it stands in the new one: ([room ids], [difference lines], [room_home notes]). port and
    project_dir must match (a grant scope takes its workspace from project_dir); a room only the new file has is no difference. The broker
    and client never read room_home, so a changed one is noted, not refused."""
    rows = {}
    for label, path in (("--from", old), ("--to", new)):
        try:
            raw = pathlib.Path(path).read_bytes()
            grants.parse_registry(raw)
            rows[label] = json.loads(raw.decode("utf-8"))["rooms"]
        except (OSError, policy.Refused):
            raise policy.Refused(f"the {label} registry is unreadable or invalid; nothing written") from None
    differences, notes = [], []
    for room_id, before in sorted(rows["--from"].items()):
        after = rows["--to"].get(room_id)
        if after is None:
            differences.append(f"{room_id}: missing from --to")
            continue
        for field in ("port", "room_home", "project_dir"):
            old_value, new_value = before.get(field), after.get(field)
            if isinstance(old_value, str) and isinstance(new_value, str):
                same = _same_path(old_value, new_value)
            else:
                same = old_value == new_value
            if same:
                continue
            if field == "room_home":
                notes.append(f"{room_id}: room_home {old_value} -> {new_value} (noted)")
            else:
                differences.append(f"{room_id}: {field} {old_value!r} -> {new_value!r}")
    return sorted(rows["--from"]), differences, notes


def _require_carried(old, new, after_stop=False):
    """([room ids], [room_home notes]) when every old room is in the new file with its port and project_dir; else the differences
    print and it refuses."""
    ids, differences, notes = _carried(old, new)
    if differences:
        for line in differences:
            print("  " + line)
        raise policy.Refused("the new registry does not carry every room of the old one with its port and project_dir"
                             + ("; services stay stopped; explicit operator recovery required" if after_stop else "; nothing changed"))
    return ids, notes


def _running():
    """Both services RUNNING, or a refusal naming the one that is not: a deliberate stop is never undone by the start at the end."""
    if not _windows_service():
        launchd = _launchd()
        for agent in _agents():
            if not launchd.status(run=RUN, agent=agent)["loaded"]:
                raise policy.Refused(agent.label + " is not RUNNING; a deliberate stop is never undone; nothing changed")
        return
    import win32service
    import win32serviceutil
    for name, _ in SERVICES:
        try:
            state = win32serviceutil.QueryServiceStatus(name)[1]
        except Exception:
            raise policy.Refused(name + " state unavailable; both services must be confirmed RUNNING; nothing changed") from None
        if state != win32service.SERVICE_RUNNING:
            raise policy.Refused(name + " is not RUNNING; a deliberate stop is never undone; nothing changed")


def _start_services():
    """Start broker then client and wait for RUNNING; a service that does not get there refuses, naming it."""
    if not _windows_service():
        launchd = _launchd()
        failed = []
        for agent in _agents():
            try:
                launchd.start(agent, run=RUN)
            except launchd.LaunchdError:
                failed.append(agent.label)
        if failed:
            raise policy.Refused("did not start: " + ", ".join(failed) + "; explicit operator recovery required")
        return
    import win32service
    import win32serviceutil
    failed = []
    for name, _ in SERVICES:
        try:
            win32serviceutil.StartService(name)
            win32serviceutil.WaitForServiceStatus(name, win32service.SERVICE_RUNNING, 15)
        except Exception:
            failed.append(name)
    if failed:
        raise policy.Refused("did not reach RUNNING: " + ", ".join(failed) + "; both configs already name --to; explicit operator recovery required")


def move_registry(from_registry, to_registry):
    """Point both service configs at another room registry file, once: the broker refuses a room its registry lacks. Refuses unless both
    configs name the same normalized path as --from, --to is a canonical absolute valid registry, and every room of --from is in --to with
    the same port and project_dir (a changed room_home is only noted in the receipt). Then both services stop and are proved STOPPED, continuity is read again, both configs are written and
    re-read, and only then both start. A partial write or failed readback leaves them stopped and names the side that completed.
    Nothing else in a config changes and nothing secret is printed; every grant ends with the stop."""
    elevated()
    old, new = str(from_registry), _registry_arg(to_registry)
    if not pathlib.Path(old).is_absolute():
        raise policy.Refused("--from must be the absolute path a config names")
    if _same_path(old, new):
        raise policy.Refused("--from and --to name the same registry; nothing to move")
    kinds = ("broker", "client")
    paths = {kind: service.ROOT / kind / "config.json" for kind in kinds}
    _protected_targets(tuple((paths[kind], "NT SERVICE\\TSaRPush" + kind.title()) for kind in kinds))

    def configs(after_stop=False):
        loaded = {kind: policy.load(paths[kind]) for kind in kinds}
        for kind in kinds:
            current = loaded[kind].get("registry")
            if not isinstance(current, str) or not _same_path(current, old):
                raise policy.Refused(f"the {kind} config does not name the --from path; nothing written"
                                     + ("; services stay stopped; explicit operator recovery required" if after_stop else ""))
        return loaded
    configs()
    ids, notes = _require_carried(old, new)
    _running()
    revoke()
    _stopped()
    loaded = configs(after_stop=True)
    _require_carried(old, new, after_stop=True)
    done = []
    for kind in kinds:
        try:
            write(paths[kind], {**loaded[kind], "registry": new})
        except Exception as error:
            raise policy.Refused(f"registry not written to the {kind} config{_failure_site(error)}; written to: "
                                 f"{', '.join(done) or 'neither'}; services stay stopped; explicit operator recovery required") from None
        done.append(kind)
    try:
        now = {kind: policy.load(paths[kind]).get("registry") for kind in kinds}
        if _registry_state(now) != "ok" or not _same_path(now["broker"], new):
            raise ValueError("readback differs")
        _require_carried(old, new, after_stop=True)
    except Exception:
        raise policy.Refused(f"readback after the writes failed or does not show --to with every room carried; written to: "
                             f"{', '.join(done)}; services stay stopped; explicit operator recovery required") from None
    _start_services()
    print(f"Registry moved: {old} -> {new}. Both configs re-read at --to; every other field untouched.\n"
          f"Rooms carried ({len(ids)}): {', '.join(ids)}.")
    for note in notes:
        print("  " + note)
    print("Services after: TSaRPushBroker RUNNING, TSaRPushClient RUNNING. Every grant ended with the stop and needs fresh authorization.")


def set_room_user(room_user):
    """Replace only room_user_sid in the client config: the one account allowed on the client pipe, for every room on this box.
    Offline, protected target, nothing else in the file changes, and no credential, binding or grant is touched. Equal: unchanged."""
    elevated()
    try:
        wanted = ipc.sid(room_user)
    except Exception:
        raise policy.Refused("room user account unavailable; nothing written") from None
    _stopped()
    path = service.ROOT / "client" / "config.json"
    _protected_targets(((path, "NT SERVICE\\TSaRPushClient"),))
    config = policy.load(path)
    current = config.get("room_user_sid")
    if not isinstance(current, str) or not current:
        raise policy.Refused("client config has no room_user_sid; explicit operator recovery required")
    if current == wanted:
        print("Room user unchanged: the client config already names that account's SID. Nothing written.")
        return
    updated = {**config, "room_user_sid": wanted}
    try:
        write(path, updated)
    except Exception as error:
        raise policy.Refused(f"room_user_sid not written{_failure_site(error)}; services stay stopped; if client\\config.new remains, "
                             "explicit operator recovery is required; otherwise rerun can finish") from None
    if policy.load(path) != updated:
        raise policy.Refused("client config re-read does not show only the new room_user_sid; services stay stopped; explicit operator recovery required")
    print(f"Room user set: room_user_sid now {wanted}. Every other field untouched. Start both services; grants end with the stop and need fresh authorization.")


def refs(room_id, ref, clear=False):
    """Replace one room's enrolled extra branches in the broker config (main is always allowed and is never listed), or clear them.
    Offline, protected target, nothing else in the file changes. The next tap freezes the new set; no live grant survives the stop."""
    elevated()
    policy.name(room_id)
    if bool(ref) == bool(clear):
        raise policy.Refused("give one or more --ref, or --clear, not both")
    _stopped()
    path = service.ROOT / "broker" / "config.json"
    _protected_targets(((path, "NT SERVICE\\TSaRPushBroker"),))
    cfg = policy.load(path)
    if not isinstance(cfg, dict):
        raise policy.Refused("broker config malformed; explicit operator recovery required")
    try:
        table = {room: list(branches) for room, branches in service.ref_rows(cfg.get("refs")).items()}
    except policy.Refused:
        # Never coerced to empty, --clear included: a table that cannot be read is repaired by hand, not erased by a verb.
        raise policy.Refused("broker refs table malformed; nothing written; explicit operator recovery required") from None
    if clear:
        table.pop(room_id, None)
    else:
        table[room_id] = sorted(ref)
    service.ref_rows(table)                     # the whole resulting table, so a bad ref, a duplicate or main refuses here
    try:
        _, rooms = grants.parse_registry(pathlib.Path(cfg["registry"]).read_bytes())
    except (OSError, KeyError, TypeError, policy.Refused):
        raise policy.Refused("room registry unreadable; nothing written") from None
    if room_id not in rooms:
        raise policy.Refused("room not in registry; nothing written")
    updated = {**cfg, "refs": table}
    try:
        write(path, updated)
    except Exception as error:
        raise policy.Refused(f"refs not written{_failure_site(error)}; services stay stopped; if broker\\config.new remains, "
                             "explicit operator recovery is required; otherwise rerun can finish") from None
    if policy.load(path) != updated:
        raise policy.Refused("broker config re-read does not show only the new refs; services stay stopped; explicit operator recovery required")
    print(f"Enrolled branches for {room_id}: {', '.join(table.get(room_id, [])) or 'none'}. Every other field untouched. "
          "Start both services; the next tap freezes this set.")


def _failure_site(error):
    """Class, numeric winerror and innermost code location of an unexpected failure: never its message, args, paths or source."""
    parts = [type(error).__name__]
    code = getattr(error, "winerror", None)
    if type(code) is int:
        parts.append(f"winerror {code}")
    frames = traceback.extract_tb(error.__traceback__)
    if frames:
        parts.append(f"{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}:{frames[-1].name}")
    return " (" + ", ".join(parts) + ")"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    install_args = commands.add_parser("install")
    for key in ("runtime", "git", "ssh", "room-user", "registry"):
        install_args.add_argument("--" + key, required=True)
    commands.add_parser("reset-room").add_argument("--room-id", required=True)
    update_args = commands.add_parser("update")
    update_args.add_argument("--commit", required=True)
    update_args.add_argument("--apply", action="store_true")
    bot_args = commands.add_parser("bot", allow_abbrev=False)    # `--token <value>` must not abbreviate to `--token-file`
    bot_args.add_argument("--user-id", type=int)
    bot_args.add_argument("--room-bot-id", type=int)
    bot_args.add_argument("--token-file")
    bot_args.add_argument("--pairing-file")
    account_args = commands.add_parser("account")
    account_args.add_argument("--account-id", required=True)
    account_args.add_argument("--owner", required=True)
    account_args.add_argument("--known-hosts", required=True)
    migrate_args = commands.add_parser("migrate")
    migrate_args.add_argument("--account-id", required=True)
    migrate_args.add_argument("--owner", required=True)
    inventory_args = commands.add_parser("inventory")
    inventory_args.add_argument("--commit", required=True)
    inventory_args.add_argument("--room-user")
    commands.add_parser("set-registry").add_argument("--registry", required=True)
    move_args = commands.add_parser("move-registry")
    move_args.add_argument("--from", dest="from_registry", required=True)
    move_args.add_argument("--to", dest="to_registry", required=True)
    commands.add_parser("set-room-user").add_argument("--room-user", required=True)
    refs_args = commands.add_parser("refs")
    refs_args.add_argument("--room-id", required=True)
    refs_args.add_argument("--ref", action="append", default=[])
    refs_args.add_argument("--clear", action="store_true")
    commands.add_parser("revoke")
    commands.add_parser("start")
    commands.add_parser("stop")
    commands.add_parser("status")
    commands.add_parser("uninstall")
    args = vars(parser.parse_args())
    op = args.pop("op")
    if op == "install":
        args["git_path"], args["ssh_path"] = args.pop("git"), args.pop("ssh")
    op = op.replace("-", "_")
    try:
        globals()[op](**args)
    except policy.Refused as error:
        parser.exit(2, "REFUSED: " + str(error) + "\n")
    except Exception as error:
        parser.exit(2, "REFUSED: protected setup failed" + _failure_site(error) + "; raw secret-bearing error withheld\n")


if __name__ == "__main__":
    main()
