"""The sealed model catalog (oc#40 slice 1: oc room:11291, 11364, 14165; cxc2 room:11327, 14134): which model ids a
chair of each vendor may run, and what each one can hold.

    models.vendors()                      the registered vendors, in registration order
    models.fallback("claude")             the vendor's model when neither the chair nor its roles name one
    models.profile("claude", model_id)    -> Profile, or UnknownModel naming the vendor and the id

A model id is EXACT and adapter-facing: what the vendor's launch takes, as written. Nothing is inferred from its
spelling (no `[1m]` suffix parsing, no aliases). Capacity comes from the profile alone. `window=None` means the room
does not know it, so every value measured against it (the TCP point, a default autocompact) is None too, and a
caller that needs one fails closed rather than guessing.

A vendor exists here only once it is REGISTERED: roomconfig takes its vendor list from this catalog, so a third
lab's chair is a registration here and an adapter, never a two-vendor branch somewhere else (owner room:13795).
It is sealed: changed by a reviewed commit, never by room.toml, which only picks among these ids.
"""
import dataclasses

from . import config


class UnknownModel(Exception):
    """A vendor or model id the catalog does not hold. The room refuses it at boot and at spawn."""


@dataclasses.dataclass(frozen=True)
class Profile:
    model: str
    window: int = None             # tokens of context, or None: unknown, and nothing is measured against it
    base: str = None               # the underlying model when ids are variants of one (opus-5-5 and its [1m] window); None: the id is its own

    @property
    def tcp_at_k(self):
        """The lifecycle watch's TCP point, in thousands of tokens of THIS model's window, or None when unknown."""
        return None if self.window is None else self.window * (100 - config.CC_TCP_HEADROOM) // 100 // 1000

    @property
    def default_autocompact(self):
        """The --autocompact window a chair on this model gets when room.toml names none (95% of its window), or
        None when the window is unknown."""
        return None if self.window is None else f"{self.window * config.CHAIR_AUTOCOMPACT_PCT // 100 // 1000}k"


@dataclasses.dataclass(frozen=True)
class Vendor:
    name: str
    profiles: dict                  # model id -> Profile
    fallback: str
    autocompact: bool = False       # the vendor's launch takes --autocompact, so a chair on it needs a known window


_CATALOG = {}


def register(name, profiles, fallback, autocompact=False, catalog=None):
    """Add one vendor. Its fallback must be one of its own ids. -> the Vendor. `catalog` is for tests."""
    catalog = _CATALOG if catalog is None else catalog
    table = {p.model: p for p in profiles}
    if fallback not in table:
        raise UnknownModel(f"{name}: fallback {fallback!r} is not one of its models {sorted(table)}")
    if name in catalog:
        raise UnknownModel(f"{name} is registered already")
    catalog[name] = Vendor(name, table, fallback, autocompact)
    return catalog[name]


def vendors(catalog=None):
    return tuple(_CATALOG if catalog is None else catalog)


def vendor(name, catalog=None):
    v = (_CATALOG if catalog is None else catalog).get(name)
    if v is None:
        raise UnknownModel(f"vendor {name!r} is not registered; the catalog holds {list(vendors(catalog))}")
    return v


def fallback(name, catalog=None):
    return vendor(name, catalog).fallback


def profile(name, model_id, catalog=None):
    v = vendor(name, catalog)
    p = v.profiles.get(model_id)
    if p is None:
        raise UnknownModel(f"{name} model {model_id!r} is not in the catalog; it holds {sorted(v.profiles)}")
    return p


def base_of(name, model_id, catalog=None):
    """The underlying model of `model_id`: two ids with one base are one model, whatever their window (P49-8)."""
    p = profile(name, model_id, catalog)
    return p.base or p.model


def selected_vendor():
    """The one vendor a single-vendor machine runs every seat on ("claude" or "codex", from the machine config's `vendors`), or None for
    "both" and for a machine with no such key, which behave as before."""
    return config.VENDORS if config.VENDORS in vendors() else None


def review_mode():
    """"full" when the machine config pins a default Codex build (config.CODEX_PIN) and the machine runs both vendors: a REV seat on the
    other vendor can boot. Otherwise "limited" (P49-8): REV runs on the author's vendor, on a different underlying model. A machine that
    selected one vendor is always limited, pin or not: there is no other vendor to review on."""
    return "full" if config.CODEX_PIN and selected_vendor() is None else "limited"


def reviewer_model(name, author_model, catalog=None):
    """The model a LIMITED reviewer runs for an author on `author_model`: config.DRIFT_MODELS[name], or when that is the author's own
    underlying model, the vendor's first model with another base."""
    reviewer = config.DRIFT_MODELS[name]
    author = base_of(name, author_model, catalog)
    if base_of(name, reviewer, catalog) != author:
        return reviewer
    return next(p.model for p in vendor(name, catalog).profiles.values() if (p.base or p.model) != author)


# ---- the registrations -------------------------------------------------------------------------------------------
# Claude: the model every Claude chair has run since owner 9-24 (room:5288), "claude-opus-5-5". The `[1m]` id is the
# 1M-context variant, a DIFFERENT id with its own profile, not a suffix the room reads. Sonnet's 1M window is measured,
# not remembered: one live `claude -p --model "claude-sonnet-5[1m]"` call read back contextWindow 1000000 (cc7 room:45654);
# the Validator runs on it (owner room:44107).
# Sonnet 5.5: dsk's live CLI read (room:95329) reported contextWindow 1000000 for `claude-sonnet-5-5`; its `[1m]`
# spelling resolves to the same canonical model, so only the plain id is registered.
# Fable 5.2: the docs (models overview: 1M context, 128K output; Claude Code model-config: Fable runs the 1M window by
# default, no `[1m]` spelling) settle it, not a live read. Only the plain id is registered. Never the fallback.
register("claude", (Profile("claude-opus-5-5[1m]", 1_000_000, "claude-opus-5-5"), Profile("claude-opus-5-5", 200_000),
                    Profile("claude-sonnet-5[1m]", 1_000_000), Profile("claude-sonnet-5-5", 1_000_000),
                    Profile("claude-fable-5-2", 1_000_000)),
         fallback="claude-opus-5-5[1m]", autocompact=True)
# Codex: gpt-6.1-sol (owner room:261465, on the pinned codex-cli 0.160.1) is the fallback; gpt-6-sol (oc#93, cxc2
# room:33635) and the interim Sol model (oc room:12095) stay registered as the rollbacks a chair can still name. The
# app-server reports no context capacity, so every window is unknown.
register("codex", (Profile("gpt-5.6-sol"), Profile("gpt-6-sol"), Profile("gpt-6.1-sol"),
                   Profile("gpt-6.1-terra")), fallback="gpt-6.1-sol")

# OpenCode Go: the models a person's OpenCode Go subscription carries, as `opencode models` lists them. The ACP
# usage update reported a 4M context for subq-savant; the other two have no measured window, so none is claimed.
register("opencode", (Profile("opencode-go/subq-savant-1.4-free", 4_194_304),
                      Profile("opencode-go/deepseek-v4.1-flash"),
                      Profile("opencode-go/iceman-contributor-free")),
         fallback="opencode-go/subq-savant-1.4-free")
