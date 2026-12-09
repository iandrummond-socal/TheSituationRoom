"""The room's configuration (Phase 4 rows 1-2: cxc `_34` §1, oc `_362`): which chairs exist, the vendor each runs,
the tree it works in, the roles it holds, and whether the relay bridge is on.

    cfg = roomconfig.load(path)     -> RoomConfig, or RoomConfigError naming what is wrong
    roomconfig.current()            what every reader asks, per operation: one immutable snapshot
    roomconfig.freeze(cfg)          publish a new snapshot (the seat registry, seatreg.py; a test)
    cfg.chairs["cc1"]               Chair(vendor, workspace, roles)
    cfg.roles_of("cc1")             ("ENG", "DESK")
    cfg.holders("DESK")             ("cc1",)
    cfg.sha256                      room.toml's hash, in the boot event and /api/state

WHO THE CHAIRS ARE is the seat registry's (oc#50, room/seatreg.py): room.toml's [chairs] SEEDS it once, when it is absent
or empty, and is ignored after that, so a seat added from the cockpit is never reverted by a restart (cxc2 room:22987).
The registry publishes each change here, and every reader sees it on its next call, with no restart. A reader never keeps
current(), .chairs or RESERVED past one operation (cxc2 room:13210). [bridge] and [silence] are still room.toml's, read at
boot. room.toml is a config surface (rules.py CONFIG_GLOBS): a chair's edit escalates to @OC as a one-off grant.

A ROLE is authority the room enforces and resolves, never a claim a sender makes: `@DESK` reaches whoever this file says
holds DESK at the moment the mail is read.
"""
import dataclasses
import hashlib
import os
import re
import tomllib

from . import arcid, config, models, roles as role_table
from .roles import ROLES, ROLE_ALIASES, ROLE_ADDRESS, PERMISSIONS, RETIRED_PERMISSIONS, role_key

VENDOR_TAGS = {"claude": "cc", "codex": "cx", "opencode": "go"}   # a seat id's vendor tag: claude -> cc, codex -> cx, opencode -> go
SEAT_ID = re.compile(r"(?P<role>oc|eng|desk|qca|rev|val)_(?P<tag>cc|cx)(?P<n>[1-9][0-9]*)?")
LEGACY_OC_LABEL = "OC_cc"          # what bare `oc` was called whatever its vendor; still read inbound for it (oc#247)
NEW_ROOM_OC = "orch"               # the chair id a New Room's OC is seeded as (P45-13); the old bare `oc` spellings still reach it
STEWARD_LABEL = "Stew"             # what the Steward room's OC is called to the owner
STEWARD_ID = "stew"                # the Steward room's OC chair id; `oc`, `oc@steward` and OC_cc/OC_cx still reach it
STEWARD_OLD_ID = "oc"              # what that chair was called before the rename: it stays in the log, mail and events


def _in_steward_room():
    from . import steward              # steward imports this module, so the import waits for the call
    return steward.is_steward_room()


def canonical_chair(chair):
    """The key a log-derived fold or lookup files `chair` under: the Steward room's old `oc` is `stew` once `stew` is a registered
    chair there, another project's room's old `oc` is `orch` once `orch` holds its OC and `oc` is gone (_renamed_oc, G113), and every
    other name in every other room is itself. It carries NO authority and no live gate asks it: it only
    keeps events written under the old id (acks, claims, epochs) in the same bucket as the new one."""
    if chair == STEWARD_OLD_ID and STEWARD_ID in current().chairs and _in_steward_room():
        return STEWARD_ID
    if chair == STEWARD_OLD_ID and _renamed_oc(NEW_ROOM_OC):      # G113: another room's OC moved oc -> orch; its old events are orch's
        return NEW_ROOM_OC
    return chair


def id_label(chair, cfg=None):
    """Current table stems use the configured vendor and display format; legacy labels and raw ids stay compatible."""
    cfg = current() if cfg is None else cfg
    seat = cfg.chairs.get(chair) if isinstance(chair, str) else None
    if chair == STEWARD_ID and _in_steward_room():       # before the stem: STEW's name stem would label it "STEW [CX]"
        return STEWARD_LABEL
    stem = new_stem(chair) if seat is not None else None
    if stem is not None:
        return role_table.DISPLAY_FORMAT.format(NAME=stem.upper(), n=chair[len(stem):],
                                               LAB=VENDOR_TAGS[seat.vendor].upper())
    if chair == STEWARD_ID and _in_steward_room():
        return STEWARD_LABEL
    if chair == "oc":
        seat = cfg.chairs.get("oc")
        return STEWARD_LABEL if _in_steward_room() else f"OC_{VENDOR_TAGS.get(seat.vendor, 'cc') if seat else 'cc'}"
    m = SEAT_ID.fullmatch(chair) if isinstance(chair, str) else None
    return f"{m['role'].upper()}_{m['tag']}{m['n'] or ''}" if m else None


def new_id(chair, stem):
    """A role stem's optional number: the first seat is bare, subsequent seats start at two."""
    return isinstance(chair, str) and isinstance(stem, str) and bool(
        re.fullmatch(re.escape(stem) + r"(?:[2-9]|[1-9][0-9]+)?", chair))


def new_stem(chair):
    return next((row["name"].lower() for row in role_table.ROLE_TABLE.values()
                 if new_id(chair, row["name"].lower())), None)


def remote_label(chair, cfg=None):
    """Remote Control's restricted name uses the selected launch row, not a display label."""
    cfg = current() if cfg is None else cfg
    seat = cfg.chairs.get(chair)
    if seat is not None and new_stem(chair) is not None:
        return f"{chair.upper()}-{VENDOR_TAGS[seat.vendor]}"
    return id_label(chair, cfg)


def _renamed_oc(chair):
    """-> True for the OC of a room other than tsar and the Steward, seated as `orch` with no bare `oc` chair beside it: a New Room's
    seed or a hand rename. tsar's own `orch` and a room that still holds `oc` are never touched."""
    chairs = current().chairs
    seat = chairs.get(chair)
    return (chair == NEW_ROOM_OC and seat is not None and "OC" in seat.roles and "oc" not in chairs
            and config.PROJECT != "tsar" and not _in_steward_room())


def labels_of(chair):
    """The address spellings that name `chair` besides its id: its label, or (). Bare `oc` also keeps `OC_cc`, the spelling
    that named it before its label followed its vendor (oc#247), while it is in the registry."""
    label = id_label(chair)
    names = (label,) if label and label != chair else ()
    seat = current().chairs.get(chair)
    if seat is not None and new_stem(chair) is not None:
        names += (chair.upper(),)
    if chair == "oc" and chair in current().chairs and LEGACY_OC_LABEL not in names:
        names += (LEGACY_OC_LABEL,)
    if _renamed_oc(chair):                      # P45-13: a non-tsar room's OC seated as `orch` still answers to what named `oc`
        names += tuple(a for a in ("oc", *(f"OC_{t}" for t in VENDOR_TAGS.values())) if a not in names)
    if chair == "oc" and chair in current().chairs and _in_steward_room():
        names += (STEWARD_LABEL.lower(), *(f"OC_{t}" for t in VENDOR_TAGS.values() if f"OC_{t}" not in names))   # stew@steward; the old OC_cx too
    if chair == STEWARD_ID and chair in current().chairs and _in_steward_room():
        names += (STEWARD_OLD_ID, *(f"OC_{t}" for t in VENDOR_TAGS.values()))     # mail to the old spellings still reaches it
    return names


def split_address(address):
    """Split an own-room direct address; selectors keep their existing syntax."""
    if not isinstance(address, str) or "@" not in address:
        return address, False
    if address.startswith("@"):
        if "@" in address[1:]:
            raise RoomConfigError(f"{address}: qualified role selectors are not built until P21-3")
        return address, False
    match = QUALIFIED_ADDRESS.fullmatch(address)
    if match is None:
        raise RoomConfigError(f"{address}: not an address; use name@{config.ROOM_TAG}")
    name, tag = match.groups()
    if tag != config.ROOM_TAG:
        raise RoomConfigError(f"{address}: foreign project tag; cross-room delivery is not built until P21-3")
    if name in RESERVED or name == "huddle":
        raise RoomConfigError(f"{address}: only a local chair or live guest may have a project-qualified address")
    return name, True


def qualified_names(name):
    """Own-tag direct spellings, shared by chair and guest mail readers."""
    return tuple(f"{a}@{config.ROOM_TAG}" for a in (name, *labels_of(name)) if CHAIR_ID.fullmatch(a))


def resolve_address(address):
    """THE resolver every inbound reader asks (oc#185, oc#200): the chair whose label `address` is, else the address
    itself (a chair id, a role, room, jake). The chair id stays the durable key. Events keep the address as sent; a reader
    resolves when it queries."""
    address, _ = split_address(address)
    if not isinstance(address, str):
        return address
    chairs = current().chairs
    if address == LEGACY_OC_LABEL and "oc" in chairs:
        return "oc"
    return next((c for c in chairs if address in labels_of(c) and c != address), address)


def address_names(chair):
    """Every address that resolve_address sends to `chair`, as one frozenset: what a reader scanning many events asks once,
    instead of resolving each address of each event. The chair's own id is in it only when it is also a label; a reader
    tests the literal id first."""
    return frozenset((*labels_of(chair), *qualified_names(chair))) if chair in current().chairs else frozenset()
# A chair's vendor is any vendor the sealed model catalog registers (models.vendors()), never a fixed pair here.
# THE name grammar (occ W3): a chair, a relay instance the room writes to, a spawn token, room, the owner. Every room check of
# a name uses it (mcp, writes, server; spawn.TOKEN_RE is a pinned literal, since spawn also runs as a bare script).
# RESERVED is a separate rule, for a SEAT name only. The relay's own filename parsers (relay.FILE_RE, desk.ASK_FILE_RE)
# read files other seats wrote and keep the unbounded form, so a long instance name is never silently dropped.
CHAIR = r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}"
CHAIR_ID = re.compile(CHAIR)
QUALIFIED_ADDRESS = re.compile(rf"({CHAIR})@([a-z][a-z0-9_]{{0,63}})")
PHONE = "phone"                                   # `say to=phone`: the owner's Telegram chat (telegram.py), never a chair
DESKTOP = "desktop"                               # `say to=desktop`: a Windows toast on the owner's desktop (desktop.py), never a chair
RESERVED = {"room", "jake", "all", "doorbell", PHONE, DESKTOP}   # the room's own authors: never a chair (silence.NOT_CHAIRS)
AUTOCOMPACT = re.compile(config.AUTOCOMPACT_GRAMMAR)   # Claude's --autocompact window: up to 9999k tokens
# A window small enough to fire twice back to back is worse than none: the base prompt plus the segment auto-compact
# preserves is a floor the next turn starts from, and a window near it compacts again immediately. Measured on
# canary1: a ~46k base plus a 35.8k preserved segment is ~82k, which filled 82% of a 100k window and fired twice
# (cc6 `_116`). Two of that is the smallest window that cannot repeat it.
AUTOCOMPACT_FLOOR_K = 164
# The TCP point and the default window are PER CHAIR (oc#40 slice 1, oc room:11339): each is measured against the
# chair's own effective model's profile (models.Profile.tcp_at_k, .default_autocompact), never one module constant,
# so a chair on a 200k model gets neither 950k nor the 900k TCP point of a 1M one. oc#40 replaces oc#50's `model`
# placeholder and its empty MODELS with the sealed catalog (room/models.py) and a per-vendor `models` table.
TOP_KEYS, BRIDGE_KEYS = ("bridge", "chairs", "silence", "roles", "walk", "retention"), ("enabled",)
# [retention] (G31, room/checkpoints.py): `mode` is the default for every room that reads this file, `rooms` a table of room id -> mode
# that WINS for that room (the [walk] hosts pattern), so one shared file can hold the default off and tsar's shadow. A missing key is off.
# `on` is parsed and refused by the slice that reads it: it acts as `shadow`.
RETENTION_KEYS, RETENTION_MODES = ("mode", "rooms"), ("off", "shadow", "on")
# [walk] hosts (walk390, room/walk.py): room id -> the exact hostnames that room's mobile walk may load as a page. A host name,
# lowercase, never an IP literal, a port or a wildcard. A room with no entry walks nothing.
WALK_KEYS = ("hosts",)
WALK_HOST = re.compile(r"(?=.*[a-z])[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
CHAIR_KEYS = ("vendor", "workspace", "roles", "walk", "autocompact", "remote_control", "models", "permissions", "arc", "mods",
              "mail", "stream", "exe", "team")
# A team (P51): a team id is the chair's `team` and the `@team_<id>` address. Only ENG and LEAD seats are members.
TEAM_ID = re.compile(r"[a-z][a-z0-9]{0,15}")
TEAM_ADDRESS = re.compile(r"@team_(?P<id>" + TEAM_ID.pattern + r")")      # the address of a team's seats, LEAD included
TEAM_ROLES = ("ENG", "LEAD")
# A registered vendor candidate's id (room/vendors.py): the only value a launch row's `exe` takes. Never a path.
EXE_ID = re.compile(r"codex-\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?-[0-9a-f]{8}")
MAILS = ("hook", "native")
# Role identity and authority live in roles.toml; room.toml supplies only color, models and new_seat.
ROLE_KEYS = ("color", "models", "new_seat")
# [roles.<ROLE>] new_seat (orch#89, owner 552834): the vendor, and optionally the model, a NEW seat of that role starts on.
# Copied into the added seat's own row (seatreg._with_new_seat), so it never moves a chair that is already seated.
NEW_SEAT_KEYS = ("vendor", "model")
ROLE_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
# [silence] quiet_min: how long the room may be quiet before OC is woken (oc#33). A named config knob, so the live proof
# can stage a short threshold through the governed path and restore it, never a code edit (oc room:11620, cxc2 room:11659).
SILENCE_KEYS, SILENCE_QUIET_MIN, SILENCE_QUIET_RANGE = ("quiet_min",), 30, (1, 24 * 60)
# What "every configured chair" means for a Phase walk (oc _391, cxc C5): a definition, published beside the hash.
WALK_RULE = "the configured chairs whose walk is true (room.toml)"
# oc#182 (note room:131904): each role's lifecycle limits in used tokens, live room state (config.ROLE_LIMITS) that
# the owner edits from Settings > Roles. seam = find a seam, handoff = hand off now, hard = the room closes the chair's work.
LIMIT_KEYS = ("seam", "handoff", "hard")


class RoomConfigError(Exception):
    """room.toml will not do. The daemon does not boot on it: a room that cannot say who its chairs are serves nobody."""


@dataclasses.dataclass(frozen=True)
class Chair:
    vendor: str
    workspace: str = None          # None: its own work\ under config.CHAIRS_ROOT, beside the repo
    roles: tuple = ()
    walk: bool = True              # in a Phase walk's denominator
    autocompact: str = None        # Claude's --autocompact window ("<n>k"); unset: its model's default_autocompact
    remote_control: bool = False   # a Claude chair the owner can reach by Claude's Remote Control; OC and DESK have it by role
    # vendor -> model id: this chair's own override, per vendor, because a chair may change vendor (cxc2 room:14134)
    models: dict = dataclasses.field(default_factory=dict)
    permissions: tuple = ()        # the PERMISSIONS names the owner granted it (oc#60); rules.toml says what each allows
    arc: str = None                 # None is the room's own arc, including every pre-project registry row
    mods: bool = False             # a Claude chair launched with the room-receipts mod (--plugin-dir); the mods pilot, off by default
    mail: str = "hook"             # how its mail arrives at its NEXT launch: "hook" (the hooks) or "native" (the mod pulls; needs mods)
    stream: bool = False           # Wake C (oc#245): a Claude chair run as a daemon-owned `claude -p` stream-json process, no pane. Off: the pane
    exe: str = None                # a Codex generation's registered vendor candidate id (room/vendors.py); None: the fleet's pinned binary
    team: str = None               # P51: the id of the team this seat belongs to (state\teams.json), None: no team; checked by check_teams


@dataclasses.dataclass(frozen=True)
class RoomConfig:
    chairs: dict = dataclasses.field(default_factory=dict)
    bridge_enabled: bool = False      # P49-13: the relay bridge is off unless room.toml's [bridge] enabled says true
    sha256: str = None
    path: str = None
    silence_quiet_min: int = SILENCE_QUIET_MIN
    registry: str = None           # the seat registry the chairs come from (seatreg.py); None: room.toml's own
    role_models: dict = dataclasses.field(default_factory=dict)     # role -> {vendor: model id}
    role_seats: dict = dataclasses.field(default_factory=dict)      # role -> {vendor, model?}: a NEW seat's default (orch#89)
    roles: dict = dataclasses.field(default_factory=dict)           # role -> {color}, room.toml's display overrides
    role_limits: dict = dataclasses.field(default_factory=dict)     # role -> {seam, handoff, hard}; empty: the defaults
    lean_tools: object = None      # this room's launch policy (load_launch): None with no launch_policy.toml, else its bool
    walk_hosts: dict = dataclasses.field(default_factory=dict)      # room id -> (hostname, ...): [walk] hosts
    retention_mode: str = "off"                                     # [retention] mode: the default for a room with no entry
    retention_rooms: dict = dataclasses.field(default_factory=dict)  # [retention.rooms]: room id -> mode, the exact room wins

    def retention_for(self, room_id):
        """The retention mode of `room_id`: its own [retention.rooms] entry, else [retention] mode, else off."""
        return self.retention_rooms.get(room_id, self.retention_mode)

    def roles_of(self, chair):
        c = self.chairs.get(chair)
        return c.roles if c else ()

    def arc_of(self, chair):
        c = self.chairs.get(chair)
        return (c.arc or config.ROOM_ARC) if c else None

    def holders(self, role, arc=None):
        """The chairs holding `role` on `arc`. OC is the arc's owner seat, so its holders are whichever owner role the arc has:
        OC, or STEW in the Steward room (roles.OWNER_ROLES). Every owner gate and the "@OC" escalation selector resolve here."""
        role = role_key(role)
        wanted = role_table.OWNER_ROLES if role == "OC" else (role,)
        arc = config.ROOM_ARC if arc is None else arc
        return tuple(sorted(chair for chair, c in self.chairs.items()
                            if set(wanted) & set(c.roles) and (arc == "*" or (c.arc or config.ROOM_ARC) == arc)))

    def team_holders(self, team, arc=None):
        """The chairs on team `team` on `arc` (default: the room's own), LEAD included. A team never spans arcs (check_teams), so
        a team id read against another arc reaches nobody. Every `@team_<id>` delivery site resolves here."""
        arc = config.ROOM_ARC if arc is None else arc
        return tuple(sorted(chair for chair, c in self.chairs.items()
                            if c.team == team and (arc == "*" or (c.arc or config.ROOM_ARC) == arc)))

    def oc_of(self, arc=None):
        """Who OC is on `arc`: its holders, else the relay seat named "oc". The room's one literal "oc" fallback (occ D3),
        for a report or an ask that must reach an OC when no chair holds the role."""
        arc = config.ROOM_ARC if arc is None else arc
        return tuple(dict.fromkeys(h for role in role_table.with_behavior("owner_tools")
                                   for h in self.holders(role, arc))) or ("oc",)

    def incident_to(self, arc=None, exclude=None):
        """Who a room incident SAY reaches (oc 214014): the OC holders, else the DESK holders, else the room's own log;
        never the owner. `exclude` is the chair the incident is about, which cannot answer it."""
        arc = config.ROOM_ARC if arc is None else arc
        for flag in ("owner_tools", "stands_in_for_escalations"):
            who = list(dict.fromkeys(h for role in role_table.with_behavior(flag)
                                     for h in self.holders(role, arc) if h != exclude))
            if who:
                return who
        return ["room"]

    def oversight_to(self, arc=None):
        """Who a report to both authorities reaches: the OC holders and the DESK holders together (once each), else the
        room's own log. incident_to's sibling, for a report either may act on."""
        arc = config.ROOM_ARC if arc is None else arc
        return list(dict.fromkeys(h for flag in ("owner_tools", "stands_in_for_escalations")
                                  for role in role_table.with_behavior(flag)
                                  for h in self.holders(role, arc))) or ["room"]

    def walk(self):
        """The walk projection: the rule, the chairs it yields and their count, as one published fact."""
        chairs = [k for k, c in self.chairs.items() if c.walk]
        return {"rule": WALK_RULE, "chairs": chairs, "denominator": len(chairs)}

    def vendor_chairs(self, vendor):
        return tuple(chair for chair, c in self.chairs.items() if c.vendor == vendor)

    def model_of(self, chair, vendor=None):
        """THE owner of which model a chair runs (oc room:11291): the chair's own [chairs.<id>.models] entry for that
        vendor, else the one model its roles name for it, else the vendor's sealed fallback. `vendor` defaults to the
        chair's own. parse has already refused an unknown id and a role conflict, so this never guesses. None for a
        chair this config does not name."""
        c = self.chairs.get(chair)
        if c is None:
            return None
        return _resolve(chair, c, vendor or c.vendor, self.role_models)

    def profile_of(self, chair):
        """The catalog profile of the model this chair runs (its capacity), or None for a chair not named here."""
        c = self.chairs.get(chair)
        return models.profile(c.vendor, self.model_of(chair)) if c else None

    def autocompact_of(self, chair):
        """The --autocompact window this chair launches with: its own room.toml key, else its MODEL's default. None
        for a chair on a vendor whose launch takes no window, or a chair this config does not name."""
        c = self.chairs.get(chair)
        if c is None or not models.vendor(c.vendor).autocompact:
            return None
        return c.autocompact or self.profile_of(chair).default_autocompact

    def remote_control_of(self, chair):
        """Whether this chair launches with Remote Control: its explicit flag, or a Claude chair whose roles supply
        remote_control_default. False for a chair this config does not name."""
        c = self.chairs.get(chair)
        return bool(c and (c.remote_control or (c.vendor == "claude"
                          and role_table.has_behavior(c.roles, "remote_control_default"))))

    def mods_of(self, chair):
        """Whether this chair launches with the room-receipts mod: its own flag. False for a chair this config does not name."""
        c = self.chairs.get(chair)
        return bool(c and c.mods)

    def chrome_of(self, chair):
        """Whether this chair launches with Claude in Chrome. An owner seat (OC/STEW) launches with it only while it holds
        the Browser permission, read from permissions_of at each launch, never cached; without the grant it launches
        without. Every other chair, and a chair this config does not name, keeps it (owner 433031, 900388)."""
        c = self.chairs.get(chair)
        if c and role_table.is_owner(c.roles):
            return "browser" in self.permissions_of(chair)
        return True

    def lean_of(self, chair):
        """The room's launch policy for any chair: None when it has no launch_policy.toml (the pre-policy launch), else
        whether its chairs launch with the lean tool list. A false is a policy too: the spec records where it came from."""
        return self.lean_tools

    def agent_of(self, chair):
        """Whether this chair launches with the Agent tool: only a chair holding ENG, whatever else it holds or how its role
        is spelled. Every other chair, one with no roles and one this config does not name launch without it."""
        c = self.chairs.get(chair)
        return bool(c and any(role_table.role_key(role) == "ENG" for role in c.roles))

    def stream_of(self, chair):
        """Whether this chair is built as a stream chair (room/stream.py): its own flag, read when the adapter is built (a daemon
        start or a seat added), so a change takes a room restart. False for a chair this config does not name."""
        c = self.chairs.get(chair)
        return bool(c and c.stream)

    def mail_of(self, chair):
        """The mail mode this chair's NEXT launch takes: "hook" or "native". The desired mode, never the running one (that is
        the launch's own record, native.active_mail). "hook" for a chair this config does not name."""
        c = self.chairs.get(chair)
        return c.mail if c else "hook"

    def permissions_of(self, chair):
        """The named permissions this chair holds (oc#60). () for a chair this config does not name. The Steward's own chair, present
        in the Steward room, holds every permission inherently (owner 890254); its stored list is not read."""
        c = self.chairs.get(chair)
        if c and chair == STEWARD_ID and _in_steward_room():
            return tuple(PERMISSIONS)
        return c.permissions if c else ()

    def reseed_permissions(self, held, old_roles, new_roles):
        """`held` after a role change (oc#204, REV room:161951): the defaults of each role gained are added, and the
        defaults of each role lost are removed unless a role the seat still holds supplies them. A permission neither
        gained nor lost is untouched, so a revoke of a default survives a later role edit. A default is a SEED written
        into the seat's list, never a union at evaluation, so it stays revocable."""
        def defaults(roles):
            return [p for r in roles for p in role_table.ROLE_TABLE[role_key(r)]["permissions"]]
        old, new = set(old_roles), set(new_roles)
        kept = defaults(new)
        lost = set(defaults(old - new)) - set(kept)
        return tuple(dict.fromkeys([p for p in held if p not in lost] + defaults(new - old)))

    def limits_of(self, chair):
        """This chair's lifecycle limits {seam, handoff, hard}: the lowest of each across every role it holds, so no
        role order dodges a stricter set (oc room:131965). None for a chair this config does not name."""
        c = self.chairs.get(chair)
        return limits_for(c.roles, self.role_limits) if c else None

    def limit_errors(self, chairs=None):
        """One line per chair (of `chairs`, default all) whose hard stop is at or above its model's ceiling, [] when none."""
        out = []
        for name in sorted(self.chairs if chairs is None else chairs):
            c = self.chairs.get(name)
            profile = self.profile_of(name) if c else None
            if profile is None or profile.tcp_at_k is None:
                continue                             # an unknown window (every Codex model today) has no ceiling
            hard, ceiling = self.limits_of(name)["hard"], profile.tcp_at_k * 1000
            if hard >= ceiling:
                out.append(f"{name} ({', '.join(c.roles) or 'no role'}): hard stop {hard // 1000}k is at or above "
                           f"{profile.model}'s ceiling {ceiling // 1000}k ({100 - config.CC_TCP_HEADROOM}% of its window)")
        return out

    def summary(self):
        """What /api/state shows: the hash, the switch, and every field of every chair. Built from the dataclass
        rather than a hand-written list, so a field added to Chair reaches the cockpit without a second edit —
        the `autocompact` key reached room.toml and not /api/state exactly that way (occ S2)."""
        return {"path": self.path, "sha256": self.sha256, "bridge_enabled": self.bridge_enabled, "walk": self.walk(),
                "silence_quiet_min": self.silence_quiet_min, "registry": self.registry,
                "role_models": {r: dict(m) for r, m in self.role_models.items()},
                "role_seats": {r: dict(s) for r, s in self.role_seats.items()},
                "roles": {r: {**dict(t), **self.roles.get(r, {})} for r, t in role_table.ROLE_TABLE.items()},
                "role_table": {r: {**dict(t), **self.roles.get(r, {})} for r, t in role_table.ROLE_TABLE.items()},
                "role_limits": {r: dict(v) for r, v in (self.role_limits or default_limits()).items()},
                "role_keys": list(ROLES),               # every role the room enforces: the roster's seat form (cc7#1)
                # the ids Settings > Roles may offer: the sealed catalog's, never a free field (oc#40 slice 2)
                "catalog": {v: {"ids": sorted(models.vendor(v).profiles), "fallback": models.fallback(v)}
                            for v in models.vendors()},
                "permissions": dict(PERMISSIONS),       # name -> label: what a roster card offers as checkboxes (oc#60)
                "launch_permissions": list(config.LAUNCH_PERMISSIONS),
                "chairs": {k: chair_row(c) for k, c in self.chairs.items()}}


_current = RoomConfig()


def current():
    return _current


def freeze(cfg):
    """Set the one config every reader asks. -> the one it replaced (a test restores it)."""
    global _current
    was, _current = _current, cfg
    return was


def _only(table, allowed, where):
    unknown = sorted(set(table) - set(allowed))
    if unknown:
        raise RoomConfigError(f"{where}: {unknown} is not a key here; it takes {list(allowed)}")


def check_autocompact(where, ac, profile):
    """A room.toml `autocompact` for a chair on `profile` (its effective model), or refuse it by name: the grammar, the
    double-fire floor, and above THAT model's TCP point. "auto" is refused, never translated: it is the vendor's
    window, which the room cannot hold above TCP (cxc2 room:9044, room:10084), and room.toml must say the window a
    chair actually gets. A model whose window the catalog does not know takes no window at all: nothing can be held
    above an unknown TCP point, so it fails closed (cxc2 room:14134)."""
    tcp = profile.tcp_at_k
    if tcp is None:
        raise RoomConfigError(f"{where}: model {profile.model} has no known window in the catalog, so the room cannot "
                              "place an autocompact window above its TCP point. Pick a model with a known window.")
    if isinstance(ac, str) and ac.lower() == "auto":
        raise RoomConfigError(
            f"{where}: autocompact \"auto\" is the vendor's own window, which the room cannot hold above the TCP "
            f"point ({tcp}k). Name \"<n>k\" above {tcp}k, or leave the key out for {profile.default_autocompact}.")
    if not (isinstance(ac, str) and AUTOCOMPACT.fullmatch(ac)):
        raise RoomConfigError(f"{where}: autocompact must be \"<n>k\" (like \"950k\"), got {ac!r}")
    k = int(ac[:-1])
    if k < AUTOCOMPACT_FLOOR_K:
        raise RoomConfigError(
            f"{where}: autocompact {ac} is under the {AUTOCOMPACT_FLOOR_K}k floor. A window that small fires "
            f"twice back to back: the base prompt plus the preserved segment is ~82k, so it is already most of "
            f"the window when the first compaction ends. Name more than {tcp}k.")
    if k <= tcp:
        raise RoomConfigError(
            f"{where}: autocompact {ac} is at or below the TCP point ({tcp}k: {100 - config.CC_TCP_HEADROOM}% of "
            f"{profile.model}'s {profile.window // 1000}k). The chair would compact before the lifecycle watch tells "
            f"it to land its receipts. Auto-compact is the backstop above TCP, so name more than {tcp}k.")


def _models(table, where):
    """A `models` table: {registered vendor: an exact catalog id for it}, or refuse it by name. Every id is checked
    against the catalog here, at boot, whatever vendor the chair runs today (it may change vendor)."""
    if not isinstance(table, dict):
        raise RoomConfigError(f"{where}.models must be a table: vendor = \"<model id>\"")
    for vendor, model in table.items():
        try:
            models.profile(vendor, model)
        except models.UnknownModel as e:
            raise RoomConfigError(f"{where}.models: {e}") from e
    return dict(table)


def _resolve(chair, c, vendor, role_models):
    """model_of's one rule: the chair's own entry, else the ONE model its roles name for `vendor`, else the vendor's
    fallback. Roles naming different models for one vendor, with no chair entry to settle it, is a conflict: never
    first-wins or last-wins (cxc2 room:14134). Identical role defaults coalesce."""
    if vendor in c.models:
        return c.models[vendor]
    named = {r: role_models[r][vendor] for r in c.roles if vendor in role_models.get(r, {})}
    if len(set(named.values())) > 1:
        raise RoomConfigError(f"[chairs.{chair}]: its roles name different {vendor} models ({named}). Name the one it "
                              f"runs in [chairs.{chair}.models] {vendor} = \"<id>\", or give the roles one model.")
    return next(iter(named.values()), None) or models.fallback(vendor)


def _new_seat(seat, where):
    """A role's `new_seat` table: a registered vendor and, when named, an exact catalog id for it, or refuse it by name."""
    where = f"{where}.new_seat"
    if not isinstance(seat, dict):
        raise RoomConfigError(f"{where} must be a table: {{vendor = \"<vendor>\", model = \"<model id>\"}}")
    _only(seat, NEW_SEAT_KEYS, where)
    vendor, model = seat.get("vendor"), seat.get("model")
    if not isinstance(vendor, str) or vendor not in models.vendors():
        raise RoomConfigError(f"{where}: vendor must be one of {list(models.vendors())}, got {vendor!r}")
    ids = models.vendor(vendor).profiles
    if "model" in seat and not (isinstance(model, str) and model in ids):
        raise RoomConfigError(f"{where}: model must be a {vendor} id in the catalog {sorted(ids)}, got {model!r}")
    return dict(seat)


def _roles(table):
    """room.toml's models/colors/new-seat defaults, refusing table-owned fields rather than silently ignoring them."""
    if not isinstance(table, dict):
        raise RoomConfigError("[roles] must be a table of [roles.<ROLE>] tables")
    role_models, role_seats, shown = {}, {}, {}
    for role, t in table.items():
        where = f"[roles.{role}]"
        role = role_key(role)
        if role not in ROLES:
            raise RoomConfigError(f"{where}: {role!r} is not a role; the room enforces {list(ROLES)}")
        if role in shown:
            raise RoomConfigError(f"{where}: {role} is already set by another [roles.*] table (QC is QCA's old name)")
        if not isinstance(t, dict):
            raise RoomConfigError(f"{where} must be a table")
        moved = sorted(set(t) - set(ROLE_KEYS))
        if moved:
            raise RoomConfigError(f"{where}: {moved} belong in roles.toml; room.toml keeps only models, color and new_seat")
        role_models[role] = _models(t.get("models", {}), where)
        if "new_seat" in t:
            role_seats[role] = _new_seat(t["new_seat"], where)
        color = t.get("color")
        if color is not None and not (isinstance(color, str) and ROLE_COLOR.fullmatch(color)):
            raise RoomConfigError(f"{where}: color must be \"#rrggbb\", got {color!r}")
        shown[role] = {"color": color} if color is not None else {}
    return role_models, role_seats, shown


def parse_chair(chair, c):
    """One [chairs.<id>] table -> Chair, or refuse it by name. Every per-chair key is checked here, the cross-chair rules
    stay in parse (occ a4679aa, room:10300). The seat registry reads its rows and checks an added seat through it too."""
    where = f"[chairs.{chair}]"
    if not CHAIR_ID.fullmatch(chair) or chair.lower() in RESERVED:
        raise RoomConfigError(f"{where}: not a chair id (letters, digits, _ and -, at most 32; not "
                              f"{', '.join(sorted(RESERVED))})")
    if not isinstance(c, dict):
        raise RoomConfigError(f"{where} must be a table")
    if "model" in c:
        # oc#50 seeded state\seats.json (R7) with oc#40's old placeholder, `"model": null`, per row. Only that exact legacy
        # value is read, as "no override"; chair_row writes `models` only, so rows converge on their next write, with no
        # migration step (oc g41 room:27475, cxc2 room:27502).
        if "models" in c:
            raise RoomConfigError(f"{where}: carries both `model` and `models`; a chair names its models only in `models`")
        if c["model"] is not None:
            raise RoomConfigError(f"{where}: `model` is retired; name the chair's model per vendor in "
                                  f"`models` (for example models = {{{c.get('vendor') or 'claude'} = \"<id>\"}})")
        c = {k: v for k, v in c.items() if k != "model"}
    _only(c, CHAIR_KEYS, where)
    vendor = c.get("vendor")
    if vendor not in models.vendors():
        raise RoomConfigError(f"{where}: vendor must be a registered one, {list(models.vendors())}, got {vendor!r}")
    ws = c.get("workspace")
    if ws is not None and not (isinstance(ws, str) and os.path.isabs(ws)):
        raise RoomConfigError(f"{where}: workspace must be an absolute path, got {ws!r}")
    arc = c.get("arc")
    if arc is not None and not (isinstance(arc, str) and arcid.ARC_RE.fullmatch(arc)):
        raise RoomConfigError(f"{where}: arc must match {arcid.ARC_RE.pattern}, got {arc!r}")
    roles = c.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
        raise RoomConfigError(f"{where}: roles must be a list of role names")
    roles = [role_key(r) for r in roles]
    unknown = sorted(set(roles) - set(ROLES))
    if unknown:
        raise RoomConfigError(f"{where}: {unknown} is not a role; the room enforces {list(ROLES)}")
    walk = c.get("walk", True)
    if not isinstance(walk, bool):
        raise RoomConfigError(f"{where}: walk must be true or false, got {walk!r}")
    ac = c.get("autocompact")
    rc = c.get("remote_control", False)
    if not isinstance(rc, bool):
        raise RoomConfigError(f"{where}: remote_control must be true or false, got {rc!r}")
    if rc and vendor != "claude":
        raise RoomConfigError(f"{where}: remote_control is Claude's Remote Control; a {vendor} chair has none")
    mods = c.get("mods", False)
    if not isinstance(mods, bool):
        raise RoomConfigError(f"{where}: mods must be true or false, got {mods!r}")
    if mods and vendor != "claude":
        raise RoomConfigError(f"{where}: mods are Claude Code's; a {vendor} chair has none")
    mail = c.get("mail", "hook")
    if mail not in MAILS:
        raise RoomConfigError(f"{where}: mail must be one of {list(MAILS)}, got {mail!r}")
    if mail == "native" and not (vendor == "claude" and mods):
        raise RoomConfigError(f"{where}: mail native needs a Claude chair with mods on (the mod is the transport)")
    stream = c.get("stream", False)
    if not isinstance(stream, bool):
        raise RoomConfigError(f"{where}: stream must be true or false, got {stream!r}")
    if stream and (vendor != "claude" or mail == "native"):
        raise RoomConfigError(f"{where}: stream is a Claude chair with hook mail (no pane, so no mod and no native mail)")
    own = _models(c.get("models", {}), where)
    perms = c.get("permissions", [])
    if not isinstance(perms, list) or not all(isinstance(p, str) for p in perms):
        raise RoomConfigError(f"{where}: permissions must be a list of permission names")
    perms = [p for p in perms if p not in RETIRED_PERMISSIONS]
    unknown = sorted(set(perms) - set(PERMISSIONS))
    if unknown:
        raise RoomConfigError(f"{where}: {unknown} is not a permission; the room grants {list(PERMISSIONS)}")
    exe = c.get("exe")
    if exe is not None and not (vendor == "codex" and isinstance(exe, str) and EXE_ID.fullmatch(exe)):
        raise RoomConfigError(f"{where}: exe is a registered Codex vendor candidate id, got {exe!r} on a {vendor} chair")
    team = c.get("team")
    if team is not None and not (isinstance(team, str) and TEAM_ID.fullmatch(team)):
        raise RoomConfigError(f"{where}: team must be a team id ({TEAM_ID.pattern}) or null, got {team!r}")
    # autocompact is checked against the model the chair resolves to, which needs the roles' models: check_capacity
    return Chair(vendor, os.path.normpath(ws) if ws else None, tuple(dict.fromkeys(roles)), walk, ac, rc, own,
                 tuple(dict.fromkeys(perms)), arc, mods, mail, stream, exe, team)


def check_teams(chairs, teams):
    """The one membership rule (P51), run on every seat change over the chair set it would leave, with `teams` = state\\teams.json's
    {id: {arc, ...}}: a seat's team exists and is on the seat's own arc, only ENG and LEAD seats are members, and a team has at
    most one LEAD. A team with no LEAD is legal (the seat was removed or never attached): nobody on it has team authority."""
    leads = {}
    for name, chair in chairs.items():
        if chair.team is None:
            continue
        team = teams.get(chair.team)
        if team is None:
            raise RoomConfigError(f"{name} is on team {chair.team!r}, which does not exist; create it first")
        arc = chair.arc or config.ROOM_ARC
        if team["arc"] != arc:
            raise RoomConfigError(f"{name} is on {arc} but team {chair.team!r} is on {team['arc']}: a team never spans arcs")
        if not chair.roles or set(chair.roles) - set(TEAM_ROLES):
            raise RoomConfigError(f"{name} holds {list(chair.roles) or 'no role'}: only {'/'.join(TEAM_ROLES)} seats are on a "
                                  f"team; take it off team {chair.team!r} first")
        if "LEAD" in chair.roles:
            leads.setdefault(chair.team, []).append(name)
    for team, held in leads.items():
        if len(held) > 1:
            raise RoomConfigError(f"team {team!r} would have two LEADs, {sorted(held)}: a team has one")


def check_one_holder(chairs):
    """Role cardinality is allocation policy, independent of its behaviors."""
    owners = {}
    for name, chair in chairs.items():
        for role in role_table.OWNER_ROLES:
            if role in chair.roles:
                owners.setdefault(chair.arc or config.ROOM_ARC, {}).setdefault(role, []).append(name)
    for arc, by_role in owners.items():
        if len(by_role) > 1:
            raise RoomConfigError(f"{arc} has two owner roles, {sorted(by_role)}: an arc has one owner seat")
        if "STEW" in by_role and not _in_steward_room():
            raise RoomConfigError(f"STEW on {arc} is held by {sorted(by_role['STEW'])}: STEW is the Steward room's owner role only")
    for role, row in role_table.ROLE_TABLE.items():
        maximum = row.get("max_holders")
        if maximum is None:
            continue
        groups = {}
        for name, chair in chairs.items():
            if role in chair.roles:
                arc = role_table.role_scope(role, chair.arc or config.ROOM_ARC)
                groups.setdefault(arc, []).append(name)
        for arc, held in groups.items():
            if len(held) > maximum:
                raise RoomConfigError(f"{role} on {arc} is held by {sorted(held)}: "
                                      f"{'one ' + role if maximum == 1 else str(maximum) + ' ' + role} "
                                      f"per {row['scope']}")


def chair_row(c):
    """A Chair as the registry stores it: every field, roles and permissions as lists. parse_chair() reads it back."""
    row = {**dataclasses.asdict(c), "roles": list(c.roles), "permissions": list(c.permissions)}
    if row["exe"] is None:
        del row["exe"]                 # most rows run the fleet's binary: they stay byte-for-byte what they were
    if row["team"] is None:
        del row["team"]                # no team: the row is what it was before teams
    return row


def default_limits():
    """Lifecycle seeds from roles.toml; stored live limits stay authoritative."""
    return {r: dict(zip(LIMIT_KEYS, row["limits"])) for r, row in role_table.ROLE_TABLE.items()}


def limits_for(roles, role_limits=None):
    """The lowest of each limit across `roles` (a chair with none takes ENG's). An empty table is the defaults."""
    table = role_limits or default_limits()
    sets = [table[role_key(r)] for r in roles if role_key(r) in table] or [table[role_table.FALLBACK_ROLE]]
    return {k: min(s[k] for s in sets) for k in LIMIT_KEYS}


# A Codex seat's runway, as a percent of the window its rollout reports. A policy, not a measured vendor boundary: the one
# compaction sampled (10-7) fired near 91.5%. Configured limits above a window are unreachable (350k vs 258,400).
CODEX_CEILING_PCT = {"seam": 70, "handoff": 80, "hard": 85}


def effective_limits(lim, vendor, window):
    """(limits, basis): `lim` lowered to the Codex ceilings of a usable `window`; every other case keeps `lim` and says why.
    `limits` holds only LIMIT_KEYS (the hold maps every key it is given); `basis` is {source, window, reason}. A usable
    window is a positive int, never a bool."""
    if vendor != "codex":
        return dict(lim), {"source": "configured", "window": None, "reason": None}
    if type(window) is not int or window <= 0:
        return dict(lim), {"source": "configured", "window": None, "reason": "no usable context window: configured limits kept"}
    out = {k: min(lim[k], window * CODEX_CEILING_PCT[k] // 100) for k in LIMIT_KEYS}
    return out, {"source": "window" if out != lim else "configured", "window": window, "reason": None}


def check_limits(role, lim):
    """One role's limits -> {seam, handoff, hard}, or refuse them by name: whole token counts, 0 < seam < handoff < hard."""
    where = f"{role}'s limits"
    if role_key(role) not in ROLES:
        raise RoomConfigError(f"{role!r} is not a role; the room enforces {list(ROLES)}")
    if not isinstance(lim, dict):
        raise RoomConfigError(f"{where} must be {{{', '.join(LIMIT_KEYS)}}}")
    _only(lim, LIMIT_KEYS, where)
    missing = [k for k in LIMIT_KEYS if k not in lim]
    if missing:
        raise RoomConfigError(f"{where}: {missing} missing; it takes all of {list(LIMIT_KEYS)}")
    bad = [k for k in LIMIT_KEYS if type(lim[k]) is not int]
    if bad:
        raise RoomConfigError(f"{where}: {bad} must be whole token counts")
    if not 0 < lim["seam"] < lim["handoff"] < lim["hard"]:
        raise RoomConfigError(f"{where}: need 0 < seam < handoff < hard, got {lim['seam']}, {lim['handoff']}, "
                              f"{lim['hard']}")
    return {k: lim[k] for k in LIMIT_KEYS}


def check_capacity(chairs, role_models):
    """Every chair's model resolves and its window fits it: the cross-chair half of a chair's config, needing the roles'
    models. The ONE call for room.toml's parse and the seat registry's add, roles change and boot (cc7 room:27507), so a
    seat added at runtime is held to what startup holds a room.toml chair to (cxc2 room:27479)."""
    for chair, c in chairs.items():
        _capacity(chair, c, role_models)


def _capacity(chair, c, role_models):
    """The chair's model resolves (a role conflict refuses here), and its window, if any, fits that model. A chair on
    a vendor whose launch takes a window needs a model with a known one: its default is measured against it."""
    where = f"[chairs.{chair}]"
    for vendor in models.vendors():
        _resolve(chair, c, vendor, role_models)             # every vendor: a conflict is refused even if not run today
    profile = models.profile(c.vendor, _resolve(chair, c, c.vendor, role_models))
    takes = models.vendor(c.vendor).autocompact
    if c.autocompact is not None:
        if not takes:
            raise RoomConfigError(f"{where}: autocompact is a launch window a {c.vendor} chair does not take")
        check_autocompact(where, c.autocompact, profile)
    elif takes and profile.default_autocompact is None:
        raise RoomConfigError(f"{where}: model {profile.model} has no known window, so the room has no default "
                              "autocompact for it. Pick a model with a known window.")


def parse(text, path=None, sha256=None):
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise RoomConfigError(f"room.toml does not parse: {e}") from e
    _only(doc, TOP_KEYS, "room.toml")
    bridge = doc.get("bridge", {})
    if not isinstance(bridge, dict):
        raise RoomConfigError("[bridge] must be a table")
    _only(bridge, BRIDGE_KEYS, "[bridge]")
    enabled = bridge.get("enabled", False)
    if not isinstance(enabled, bool):
        raise RoomConfigError(f"[bridge] enabled must be true or false, got {enabled!r}")
    silence = doc.get("silence", {})
    if not isinstance(silence, dict):
        raise RoomConfigError("[silence] must be a table")
    _only(silence, SILENCE_KEYS, "[silence]")
    quiet_min = silence.get("quiet_min", SILENCE_QUIET_MIN)
    lo, hi = SILENCE_QUIET_RANGE
    if isinstance(quiet_min, bool) or not isinstance(quiet_min, int) or not lo <= quiet_min <= hi:
        raise RoomConfigError(f"[silence] quiet_min must be a whole number of minutes, {lo} to {hi}, got {quiet_min!r}")
    table = doc.get("chairs", {})
    if not isinstance(table, dict) or not table:
        raise RoomConfigError("[chairs] must name at least one chair: [chairs.<id>] vendor = \"claude\" | \"codex\"")
    chairs = {chair: parse_chair(chair, c) for chair, c in table.items()}
    check_one_holder(chairs)
    role_models, role_seats, roles = _roles(doc.get("roles", {}))
    check_capacity(chairs, role_models)
    retention_mode, retention_rooms = _retention(doc.get("retention", {}))
    return RoomConfig(chairs, enabled, sha256 or hashlib.sha256(text.encode("utf-8")).hexdigest(), path,
                      silence_quiet_min=quiet_min, role_models=role_models, role_seats=role_seats, roles=roles,
                      walk_hosts=_walk_hosts(doc.get("walk", {})), retention_mode=retention_mode, retention_rooms=retention_rooms)


def _retention(table):
    """[retention] -> (mode, {room id: mode}), refusing any mode but off | shadow | on, and any key but mode and rooms, by name."""
    if not isinstance(table, dict):
        raise RoomConfigError("[retention] must be a table")
    _only(table, RETENTION_KEYS, "[retention]")
    rooms = table.get("rooms", {})
    if not isinstance(rooms, dict):
        raise RoomConfigError("[retention] rooms must be a table: <room id> = \"off\" | \"shadow\" | \"on\"")
    mode = table.get("mode", "off")
    for where, value in [("[retention] mode", mode), *((f"[retention.rooms] {r}", m) for r, m in rooms.items())]:
        if value not in RETENTION_MODES:
            raise RoomConfigError(f"{where} must be one of {', '.join(RETENTION_MODES)}, got {value!r}")
    return mode, dict(rooms)


def _walk_hosts(walk):
    """[walk] hosts -> {room id: (hostname, ...)}, refusing anything but exact lowercase host names by name."""
    if not isinstance(walk, dict):
        raise RoomConfigError("[walk] must be a table")
    _only(walk, WALK_KEYS, "[walk]")
    table = walk.get("hosts", {})
    if not isinstance(table, dict):
        raise RoomConfigError("[walk] hosts must be a table: <room id> = [\"host\", ...]")
    out = {}
    for room, hosts in table.items():
        if not isinstance(hosts, list) or not all(isinstance(h, str) and WALK_HOST.fullmatch(h) for h in hosts):
            raise RoomConfigError(f"[walk.hosts] {room} must be a list of lowercase host names (no IP, port, scheme or "
                                  f"wildcard), got {hosts!r}")
        out[room] = tuple(hosts)
    return out


LAUNCH_POLICY = "launch_policy.toml"      # beside the room's state\ in its ROOM_HOME, never in the shared package


def load_launch(path):
    """This room's launch policy, <ROOM_HOME>/launch_policy.toml:  [launch] / lean_tools = true | false.  -> the bool, or None
    when the room has no such file (the pre-policy launch). A file that is there and unreadable, unparseable, not a [launch]
    table, naming another key or a non-bool value stops the boot by name: a policy that cannot be read is never taken for none."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise RoomConfigError(f"{LAUNCH_POLICY} unreadable at {path}: {e}") from e
    try:
        doc = tomllib.loads(raw.decode("utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise RoomConfigError(f"{LAUNCH_POLICY} does not parse: {e}") from e
    _only(doc, ("launch",), LAUNCH_POLICY)
    table = doc.get("launch")
    if not isinstance(table, dict):
        raise RoomConfigError(f"{LAUNCH_POLICY} must hold a [launch] table: lean_tools = true | false")
    _only(table, ("lean_tools",), f"{LAUNCH_POLICY} [launch]")
    lean = table.get("lean_tools")
    if type(lean) is not bool:
        raise RoomConfigError(f"{LAUNCH_POLICY} [launch] lean_tools must be true or false, got {lean!r}")
    return lean


def load(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        raise RoomConfigError(f"room.toml unreadable at {path}: {e}") from e
    return parse(raw.decode("utf-8-sig"), str(path), hashlib.sha256(raw).hexdigest())
