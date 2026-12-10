"""Secrets at rest: on macOS the push services keep their secrets in the login Keychain, not in a readable JSON file.

A config value is either the secret itself (Windows, or a host without a Keychain) or a reference
`keychain:<service>:<account>`. The service resolves references once, at startup; a reference that cannot
be read is a refusal, never an empty credential. The admin tool is the only writer.

The item is created with `-A` (any application may read it without a warning), because a launchd agent
has no one to answer a Keychain prompt. That is the same exposure as the 0600 file it replaces: any
process running as this user can read it. It adds encryption at rest and the Keychain's own lock.
The secret is sent on `security -i`'s stdin, never in argv, so `ps` cannot see it.
"""
import copy
import pathlib
import re
import subprocess
import sys

from .policy import Refused

PREFIX = "keychain:"
SERVICE = "com.tsar.pushbroker"
SECURITY = "/usr/bin/security"
_NAME = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")


def available():
    """Whether this host has the macOS Keychain path. Elsewhere configs keep their secrets inline."""
    return sys.platform == "darwin" and pathlib.Path(SECURITY).exists()


def reference(account, service=SERVICE):
    if not _NAME.fullmatch(str(service)) or not _NAME.fullmatch(str(account)):
        raise Refused("keychain names are letters, digits, dot, dash and underscore")
    return f"{PREFIX}{service}:{account}"


def parse(value):
    """-> (service, account) for a reference, else None. A malformed reference refuses: it never reads as a plain value."""
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return None
    service, _, account = value[len(PREFIX):].partition(":")
    if not _NAME.fullmatch(service) or not _NAME.fullmatch(account):
        raise Refused("malformed keychain reference")
    return service, account


def _command(run, argv, **kwargs):
    try:
        return run(argv, capture_output=True, text=True, timeout=30, **kwargs)
    except (OSError, subprocess.SubprocessError):
        raise Refused("keychain command unavailable") from None


def get(service, account, run=subprocess.run):
    done = _command(run, [SECURITY, "find-generic-password", "-s", service, "-a", account, "-w"])
    value = (done.stdout or "").rstrip("\n") if done.returncode == 0 else ""
    if not value:
        raise Refused("keychain item unreadable; add it again with the push admin tool")
    return value


def put(service, account, secret, run=subprocess.run):
    """Store or replace one item. The secret goes on stdin through `security -i`, never on argv."""
    if (not isinstance(secret, str) or not secret
            or any(character.isspace() or character in "\"'\\" for character in secret)):
        raise Refused("keychain secret is empty or holds characters the command cannot carry safely")
    if not _NAME.fullmatch(service) or not _NAME.fullmatch(account):
        raise Refused("keychain name invalid")
    command = f"add-generic-password -U -A -s {service} -a {account} -w {secret}\n"
    done = _command(run, [SECURITY, "-i"], input=command)
    if done.returncode != 0:
        raise Refused("keychain write refused")


def delete(service, account, run=subprocess.run):
    done = _command(run, [SECURITY, "delete-generic-password", "-s", service, "-a", account])
    if done.returncode != 0:
        raise Refused("keychain item not deleted")


def resolve(value, run=subprocess.run):
    found = parse(value)
    return value if found is None else get(*found, run=run)


def hydrate(cfg, kind, run=subprocess.run):
    """A copy of one service's config with every secret reference read from the Keychain.

    Plain values are kept as they are, so a Windows or test config is unchanged. A reference that
    cannot be read raises, and the service refuses to start rather than running with no credential.
    """
    cfg = copy.deepcopy(cfg)
    if kind == "broker":
        telegram = cfg.get("telegram")
        if isinstance(telegram, dict) and "token" in telegram:
            telegram["token"] = resolve(telegram["token"], run=run)
        clients = cfg.get("clients")
        if isinstance(clients, dict):
            for row in clients.values():
                if isinstance(row, dict) and "credential" in row:
                    row["credential"] = resolve(row["credential"], run=run)
    elif kind == "client":
        if "credential" in cfg:
            cfg["credential"] = resolve(cfg["credential"], run=run)
    return cfg
