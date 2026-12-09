"""room.chair_env: the environment a Claude or Codex chair's process is started with.

A daemon started from a shell that exports `ANTHROPIC_API_KEY` hands it to every chair, and Claude's own first-run dialog
then offers to spend on it. That is a different auth and billing path from the person's subscription, and the product's
rule is that nothing switches provider or spends silently. So the vendor key variables are removed from a chair's
environment unless the machine config says `chair_api_key: true` — the one place that decision belongs, read per launch
so a change needs no restart.

OpenCode seats are not filtered here: the person picked that vendor and its credentials are its own config's business.
"""
import os

from . import machine_config

KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID")


class EnvError(RuntimeError):
    """The machine config cannot be read to answer whether a key may be used."""


def permitted(file=None):
    """True when the machine config says a chair may run on the daemon's vendor API key. Absent means no; an unreadable
    file refuses by name rather than guessing (a silent yes here spends money)."""
    try:
        return machine_config.load(file).get(machine_config.CHAIR_API_KEY_KEY) is True
    except machine_config.MachineConfigError as exc:
        raise EnvError(f"cannot read {machine_config.FILE} to decide whether a chair may use the vendor API key: {exc}") from None


def child_env(base=None, allow=None):
    """-> the environment for a vendor child: `base` (the daemon's by default) without the vendor key variables, unless
    `allow` (or the machine config) says they stay."""
    env = dict(os.environ if base is None else base)
    if allow if allow is not None else permitted():
        return env
    for name in KEY_VARS:
        env.pop(name, None)
    return env
