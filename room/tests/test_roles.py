"""Phase 4 rows 1-2 prerequisites (cxc `_34`, oc `_362`): the frozen room config, roles as addresses and as authority,
the review seats' confinement, `@OC` escalation, per-chair trees, and the migration guard.

    python -m unittest room.tests.test_roles
"""
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from room import __main__ as boot
from room import config, db, mcp, resolve, roles, roomconfig, rules
from room.approve import NO_DECIDER_DENY
from room.adapter import AdapterError, ClaudeAdapter, SpawnRequest
from room.occupancy import Occupancy, Principal
from room.seating import Seating
from room.store import Store
from room.tests import test_slice3 as s3
from room.tests.test_slice3 import ARC, FakeTime

SEAT_TREE = 'C:\\\\seat\\\\tree' if sys.platform == 'win32' else '/tmp/seat/tree'   # a chair's tree, in this platform's spelling
REPO_TREE = r'C:\repo\tree' if sys.platform == 'win32' else '/tmp/repo/tree'        # a repo chair's tree, same

SIX = f'''
[bridge]
enabled = true

[chairs.c1]
vendor = "claude"

[chairs.x1]
vendor = "codex"

[chairs.oc]
vendor = "claude"
roles = ["OC"]

[chairs.cc1]
vendor = "claude"
workspace = '{SEAT_TREE}'
roles = ["ENG", "DESK"]

[chairs.cc2]
vendor = "claude"
roles = ["ENG"]

[chairs.occ]
vendor = "claude"
roles = ["QC"]

[chairs.cxc]
vendor = "codex"
roles = ["REV"]

[chairs.cxw]
vendor = "codex"
roles = ["REV"]
'''
ARC_SIX = (SIX.replace('vendor = "claude"', 'vendor = "claude"\narc = "T_arc"')
           .replace('vendor = "codex"', 'vendor = "codex"\narc = "T_arc"'))

# A test-owned room.toml in the shipped file's SHAPE (occ room:15497, oc room:15576): test chairs and a retired seat not
# walked, the OC chair with Remote Control, trees for the repo chairs, a Codex engineer, a canary. The roster pins read
# this, so a chair added to or dropped from the real room.toml breaks none of them.
ROSTER = r'''
[bridge]
enabled = true

[chairs.t1]
vendor = "claude"
walk = false

[chairs.t2]
vendor = "codex"
walk = false

[chairs.lead]
vendor = "claude"
workspace = 'C:\repo\tree'
roles = ["OC"]
remote_control = true

[chairs.eng1]
vendor = "claude"
workspace = 'C:\repo\tree'
roles = ["ENG", "DESK"]

[chairs.eng2]
vendor = "claude"
workspace = 'C:\repo\tree'
roles = ["ENG"]
walk = false

[chairs.qc]
vendor = "claude"
roles = ["QC"]

[chairs.rev]
vendor = "codex"
roles = ["REV"]

[chairs.cxeng]
vendor = "codex"
workspace = 'C:\repo\tree'
roles = ["ENG"]

[chairs.canary]
vendor = "claude"
walk = false
'''.replace(r"C:\repo\tree", REPO_TREE)


class Frozen(unittest.TestCase):
    """Every case runs under its own frozen config and puts the old one back."""
    TEXT = SIX

    def setUp(self):
        self._was = roomconfig.freeze(roomconfig.parse(self.TEXT))
        self.addCleanup(roomconfig.freeze, self._was)


class Parse(unittest.TestCase):
    def refused(self, text, word):
        with self.assertRaises(roomconfig.RoomConfigError) as cm:
            roomconfig.parse(text)
        self.assertIn(word, str(cm.exception))

    def test_the_six_seats_and_their_roles(self):
        cfg = roomconfig.parse(SIX)
        self.assertEqual(cfg.roles_of("cc1"), ("ENG", "DESK"))
        self.assertEqual((cfg.holders("DESK"), cfg.holders("REV"), cfg.holders("QC")), (("cc1",), ("cxc", "cxw"), ("occ",)))
        self.assertEqual(cfg.vendor_chairs("codex"), ("x1", "cxc", "cxw"))
        self.assertEqual(cfg.chairs["cc1"].workspace, SEAT_TREE)
        self.assertEqual((cfg.roles_of("nobody"), cfg.holders("PM")), ((), ()))

    def test_what_will_not_do_stops_by_name(self):
        base = '[chairs.c1]\nvendor = "claude"\n'
        for text, word in (("", "at least one chair"),
                           (base + "extra = 1\n", "not a key"),
                           ('[chairs.c1]\nvendor = "gpt"\n', "vendor"),
                           ('[chairs.c1]\nvendor = "claude"\nworkspace = "rel/tree"\n', "absolute"),
                           ('[chairs.c1]\nvendor = "claude"\nroles = ["PM"]\n', "not a role"),
                           ('[chairs.c1]\nvendor = "claude"\nroles = "DESK"\n', "list"),
                           ('[chairs.a]\nvendor = "claude"\nroles = ["DESK"]\n[chairs.b]\nvendor = "claude"\nroles = ["DESK"]\n',
                            "DESK on * is held by ['a', 'b']"),
                           ('[chairs.jake]\nvendor = "claude"\n', "not a chair id"),
                           ('[chairs."c.prev"]\nvendor = "claude"\n', "not a chair id"),
                           (base + "[bridge]\nenabled = \"no\"\n", "true or false"),
                           (base + "[bridge]\nswitch = true\n", "not a key"),
                           (base + "walk = \"no\"\n", "walk must be true or false"),
                           ("[chairs\n", "does not parse")):
            with self.subTest(text=text):
                self.refused(text, word)

    def test_the_hash_is_of_the_file_s_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "room.toml"
            p.write_bytes(b"\xef\xbb\xbf" + SIX.encode("utf-8"))     # a BOM changes the bytes, not the meaning
            cfg = roomconfig.load(p)
        import hashlib
        self.assertEqual(cfg.sha256, hashlib.sha256(b"\xef\xbb\xbf" + SIX.encode("utf-8")).hexdigest())
        self.assertEqual(cfg.holders("DESK"), ("cc1",))

    def load_roster(self):
        """The test-owned ROSTER, through the same load() the daemon boots with."""
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "room.toml"
            p.write_text(ROSTER, encoding="utf-8")
            return roomconfig.load(p)

    def test_the_shipped_room_toml_parses_and_holds_a_room_reachable_oc(self):
        """The ONE test that reads the real room.toml (occ room:15497, oc room:15576): it parses under every rule parse
        holds (so canary1's 100k, under the 164k floor, stops it until the chairsetup Edit lands) and a configured chair
        holds OC, so @OC reaches the room. Who else sits in it is the roster's business, never a test's."""
        cfg = roomconfig.load(config.REPO / "room" / "room.toml")
        self.assertTrue(cfg.holders("OC"), "no chair in room.toml holds OC")

    def test_the_roster_shape(self):
        cfg = self.load_roster()
        want = {"t1": (), "t2": (), "lead": ("OC",), "eng1": ("ENG", "DESK"), "eng2": ("ENG",), "qc": ("QCA",),
                "rev": ("REV",), "cxeng": ("ENG",), "canary": ()}
        self.assertEqual({k: c.roles for k, c in cfg.chairs.items()}, want)
        self.assertEqual(cfg.vendor_chairs("codex"), ("t2", "rev", "cxeng"))
        self.assertTrue(cfg.bridge_enabled)
        for chair in ("lead", "eng1", "eng2", "cxeng"):
            self.assertEqual(cfg.chairs[chair].workspace, os.path.normpath(REPO_TREE))
        # No chair names its own window, so every Claude chair takes the 950k default. Only the OC chair has Remote
        # Control (oc#18, owner room:5324).
        self.assertEqual({k: c.autocompact for k, c in cfg.chairs.items() if c.autocompact}, {})
        self.assertEqual([k for k, c in cfg.chairs.items() if c.remote_control], ["lead"])
        for chair in ("t1", "t2", "qc", "rev", "canary"):
            self.assertIsNone(cfg.chairs[chair].workspace)          # their own work\ under the chairs root

    def test_the_walk_projection_is_a_published_definition(self):
        """oc _391, cxc C5: "every configured chair" for a walk is a RULE, published with the hash, not an exemption:
        the chairs whose walk is not false, in file order."""
        cfg = self.load_roster()
        self.assertEqual(cfg.walk(), {"rule": roomconfig.WALK_RULE,
                                      "chairs": ["lead", "eng1", "qc", "rev", "cxeng"], "denominator": 5})
        for chair in ("t1", "t2", "eng2", "canary"):
            self.assertFalse(cfg.chairs[chair].walk, chair)
        summary = cfg.summary()
        self.assertEqual((summary["walk"], summary["sha256"]), (cfg.walk(), cfg.sha256))   # beside the hash
        self.assertTrue(roomconfig.parse('[chairs.a]\nvendor = "claude"\n').chairs["a"].walk)   # the default is walked


class RoleSettings(unittest.TestCase):
    """room.toml owns model/color overrides; the frozen role table owns identity and authority."""
    BASE = '[chairs.a]\nvendor = "claude"\nroles = ["ENG"]\n'
    FULL = '[roles.ENG]\ncolor = "#5B9CFF"\n'

    def test_each_key_is_read_and_reaches_the_cockpit(self):
        cfg = roomconfig.parse(self.BASE + self.FULL)
        want = {"ENG": {"color": "#5B9CFF"}}
        self.assertEqual(cfg.roles, want)
        shown = cfg.summary()["role_table"]
        self.assertEqual(shown["ENG"], {**dict(roomconfig.role_table.ROLE_TABLE["ENG"]), **want["ENG"]})
        self.assertEqual(cfg.summary()["roles"], shown)
        self.assertEqual(set(shown), set(roomconfig.ROLES))
        self.assertEqual(cfg.role_models, {"ENG": {}})              # no models named: the vendor fallback, as before

    def test_no_roles_table_is_exactly_today(self):
        """No room.toml role overrides: all frozen roles still reach Settings, with vendor fallbacks."""
        cfg = roomconfig.parse(self.BASE)
        self.assertEqual((cfg.roles, cfg.role_models, cfg.model_of("a")), ({}, {}, "claude-opus-5-5[1m]"))
        live = roomconfig.load(config.REPO / "room" / "room.toml")
        self.assertEqual(set(live.roles), set(live.role_models))

    def test_the_summary_offers_the_sealed_catalog_only(self):
        catalog = roomconfig.parse(self.BASE).summary()["catalog"]
        self.assertEqual(set(catalog), set(roomconfig.models.vendors()))
        self.assertIn("claude-opus-5-5[1m]", catalog["claude"]["ids"])
        self.assertIn(catalog["claude"]["fallback"], catalog["claude"]["ids"])

    def test_a_value_that_will_not_do_is_refused_by_name(self):
        for line, word in (('name = "Engineer"', "roles.toml"), ('purpose = "Build"', "roles.toml"),
                           ('skill = "engineer"', "roles.toml"), ('permissions = []', "roles.toml"),
                           ('color = "blue"', "#rrggbb"), ('color = "#12345"', "#rrggbb"), ("color = 5", "#rrggbb"),
                           ('icon = "x"', "roles.toml")):
            with self.subTest(line=line):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(self.BASE + f"[roles.ENG]\n{line}\n")
                self.assertIn(word, str(cm.exception))
                self.assertIn("[roles.ENG]", str(cm.exception))

    def test_a_role_set_twice_through_its_alias_is_refused_not_overwritten(self):
        """cc11#8: [roles.QC] is QCA's old name, so both tables set one role and the second used to replace the first."""
        with self.assertRaises(roomconfig.RoomConfigError) as cm:
            roomconfig.parse(self.BASE + '[roles.QC]\ncolor = "#123abc"\n[roles.QCA]\ncolor = "#ffffff"\n')
        self.assertIn("[roles.QCA]", str(cm.exception))
        self.assertIn("already set", str(cm.exception))
        self.assertEqual(roomconfig.parse(self.BASE + '[roles.QC]\ncolor = "#123abc"\n').roles["QCA"]["color"], "#123abc")


class NewSeatDefaults(unittest.TestCase):
    """orch#89 (the owner 552834): [roles.<ROLE>] new_seat is what a NEW seat of the role starts on. These are the exact lines
    the Desk lands in room.toml. It never feeds role_models, so no seated chair's model moves (seatreg pins the add)."""
    BASE = RoleSettings.BASE + '[chairs.q]\nvendor = "claude"\nroles = ["QCA"]\n'
    SEATS = ('[roles.QCA]\nnew_seat = {vendor = "claude", model = "claude-sonnet-5-5"}\n'
             '[roles.REV]\nnew_seat = {vendor = "codex"}\n'
             '[roles.VAL]\nnew_seat = {vendor = "claude", model = "claude-sonnet-5-5"}\n')

    def test_the_defaults_parse_reach_the_cockpit_and_move_no_seated_chair(self):
        cfg, before = roomconfig.parse(self.BASE + self.SEATS), roomconfig.parse(self.BASE)
        want = {"QCA": {"vendor": "claude", "model": "claude-sonnet-5-5"}, "REV": {"vendor": "codex"},
                "VAL": {"vendor": "claude", "model": "claude-sonnet-5-5"}}
        self.assertEqual((cfg.role_seats, cfg.summary()["role_seats"]), (want, want))
        self.assertEqual((before.role_seats, before.summary()["role_seats"]), ({}, {}))
        self.assertEqual((cfg.role_models, cfg.model_of("q")), ({"QCA": {}, "REV": {}, "VAL": {}}, before.model_of("q")))
        self.assertEqual(cfg.model_of("q"), "claude-opus-5-5[1m]")

    def test_a_default_that_will_not_do_is_refused_by_name(self):
        for value, word in (('"claude"', "must be a table"), ('{vendor = "gpt"}', "vendor must be one of"),
                            ('{model = "claude-sonnet-5-5"}', "vendor must be one of"),
                            ('{vendor = "claude", model = "gpt-6-sol"}', "catalog"),
                            ('{vendor = "claude", model = ["claude-sonnet-5-5"]}', "catalog"),
                            ('{vendor = "codex", models = {}}', "not a key here")):
            with self.subTest(value=value):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    roomconfig.parse(self.BASE + f"[roles.QCA]\nnew_seat = {value}\n")
                self.assertIn(word, str(cm.exception))
                self.assertIn("[roles.QCA].new_seat", str(cm.exception))


class BehaviorRouting(unittest.TestCase):
    def cfg(self):
        return roomconfig.RoomConfig(chairs={
            "oc_a": roomconfig.Chair("claude", roles=("OC",), arc="A_arc"),
            "desk_a": roomconfig.Chair("claude", roles=("DESK",), arc="A_arc"),
            "both_a": roomconfig.Chair("claude", roles=("OC", "DESK"), arc="A_arc"),
            "desk_b": roomconfig.Chair("claude", roles=("DESK",), arc="B_arc"),
            "default": roomconfig.Chair("claude", roles=("DESK",)),
        })

    def test_incidents_and_oversight_use_only_the_authoritative_arc(self):
        cfg = self.cfg()
        self.assertEqual(cfg.incident_to("A_arc"), ["both_a", "oc_a"])
        self.assertEqual(cfg.incident_to("B_arc"), ["desk_b"])
        self.assertEqual(cfg.incident_to("B_arc", "desk_b"), ["room"])
        self.assertEqual(cfg.incident_to("C_arc"), ["room"])
        self.assertEqual(cfg.oversight_to("A_arc"), ["both_a", "oc_a", "desk_a"])
        self.assertEqual(cfg.oversight_to("B_arc"), ["desk_b"])
        self.assertEqual(cfg.oversight_to("C_arc"), ["room"])
        self.assertEqual(cfg.incident_to(), ["default"])
        self.assertEqual(cfg.oversight_to(), ["default"])
        self.assertEqual(cfg.holders("DESK", "*"), ("both_a", "default", "desk_a", "desk_b"))
        self.assertEqual(roles.role_scope("DESK", "A_arc"), "*")

    def test_moved_authority_flags_keep_tiers_exclusion_and_dedup(self):
        cfg = roomconfig.RoomConfig(chairs={
            "owner": roomconfig.Chair("claude", roles=("ENG",), arc="A_arc"),
            "backup": roomconfig.Chair("codex", roles=("REV",), arc="A_arc"),
            "both": roomconfig.Chair("claude", roles=("ENG", "REV"), arc="A_arc"),
            "old": roomconfig.Chair("claude", roles=("OC", "DESK"), arc="A_arc"),
            "other": roomconfig.Chair("claude", roles=("ENG", "REV"), arc="B_arc"),
        })
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"]
                 if f not in ("owner_tools", "stands_in_for_escalations"))) for key, row in roles.ROLE_TABLE.items()}
        table["ENG"]["behaviors"] += ("owner_tools",)
        table["REV"]["behaviors"] += ("stands_in_for_escalations",)
        with patch.object(roles, "ROLE_TABLE", table):
            self.assertEqual(cfg.incident_to("A_arc", "both"), ["owner"])
            self.assertEqual(cfg.incident_to("B_arc", "other"), ["room"])
            self.assertEqual(cfg.oversight_to("A_arc"), ["both", "owner", "backup"])
            only = roomconfig.RoomConfig(chairs={"backup": cfg.chairs["backup"], "old": cfg.chairs["old"]})
            self.assertEqual(only.incident_to("A_arc"), ["backup"])

    def test_remote_default_preserves_override_vendor_alias_and_multi_role(self):
        cfg = roomconfig.RoomConfig(chairs={
            "owner": roomconfig.Chair("claude", roles=("OC",)),
            "desk": roomconfig.Chair("claude", roles=("DESK",)),
            "engineer": roomconfig.Chair("claude", roles=("engi", "revw")),
            "codex": roomconfig.Chair("codex", roles=("ENG",)),
            "override": roomconfig.Chair("codex", remote_control=True),
            "plain": roomconfig.Chair("claude"),
        })
        self.assertTrue(cfg.remote_control_of("owner"))
        self.assertTrue(cfg.remote_control_of("desk"))
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "remote_control_default"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["ENG"]["behaviors"] += ("remote_control_default",)
        with patch.object(roles, "ROLE_TABLE", table):
            for chair, want in (("owner", False), ("desk", False), ("engineer", True),
                                ("codex", False), ("override", True), ("plain", False), ("absent", False)):
                with self.subTest(chair=chair):
                    self.assertEqual(cfg.remote_control_of(chair), want)


class Boot(unittest.TestCase):
    def setUp(self):
        self._was = roomconfig.current()
        self._bridge = config.BRIDGE_ENABLED
        self._relay = config.RELAY_ROOT
        self._env = os.environ.pop("ROOM_BRIDGE", None)
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "room.toml"
        config.RELAY_ROOT = pathlib.Path(self._tmp.name) / "relay"    # a bridge that is on needs a relay tree (P49-13)

    def tearDown(self):
        roomconfig.freeze(self._was)
        config.BRIDGE_ENABLED = self._bridge
        config.RELAY_ROOT = self._relay
        os.environ.pop("ROOM_BRIDGE", None)
        if self._env is not None:
            os.environ["ROOM_BRIDGE"] = self._env
        self._tmp.cleanup()

    def test_boot_freezes_the_config_and_sets_the_one_switch(self):
        self.path.write_text(SIX.replace("enabled = true", "enabled = false"), encoding="utf-8")
        cfg = boot.load_config(self.path)
        self.assertIs(roomconfig.current(), cfg)
        self.assertIs(config.BRIDGE_ENABLED, False)

    def test_a_config_that_will_not_do_stops_the_boot_by_name(self):
        self.path.write_text('[chairs.c1]\nvendor = "gpt"\n', encoding="utf-8")
        with self.assertRaises(SystemExit) as cm:
            boot.load_config(self.path)
        self.assertIn("not booting", str(cm.exception))
        self.assertIn("vendor", str(cm.exception))

    def test_an_env_switch_that_disagrees_stops_the_boot(self):
        self.path.write_text(SIX, encoding="utf-8")                 # enabled = true
        os.environ["ROOM_BRIDGE"] = "off"
        with self.assertRaises(SystemExit) as cm:
            boot.load_config(self.path)
        self.assertIn("disagrees", str(cm.exception))
        os.environ["ROOM_BRIDGE"] = "on"                            # agreeing is fine
        self.assertTrue(boot.load_config(self.path).bridge_enabled)


class RoleAddressing(Frozen, s3.LadderRig):
    """@ROLE in `to`: resolved by the room from the frozen config, refused when it reaches nobody, crossing to the
    relay for each holder that is still a relay seat."""
    TEXT = ARC_SIX

    def setUp(self):
        s3.LadderRig.setUp(self)
        Frozen.setUp(self)
        # The distro's bridge is off until boot sets it (P49-13); these cases cross to a relay holder, so the bridge is on.
        bridge = patch.object(config, "BRIDGE_ENABLED", True)
        bridge.start()
        self.addCleanup(bridge.stop)

    def say(self, chair, to, body="x"):
        r = mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": "say", "arguments": {"to": to, "body": body}}})["result"]
        return r

    def inbox(self):
        return sorted(p.name for p in (self.root / ARC / "inbox").iterdir())

    def test_a_role_is_recorded_as_sent_and_crosses_to_its_relay_holder(self):
        r = self.say("c1", "@DESK")
        self.assertFalse(r["isError"], r)
        ev = self.log.since(0)[-1]
        self.assertEqual(ev["to"], ["@DESK"])                               # as sent, never rewritten
        self.assertEqual(ev["meta"]["resolved_at_send"], {"@DESK": ["cc1"]})   # the audit, not the route
        self.assertEqual(self.inbox(), ["from_c1_to_cc1_1.md"])             # cc1 is still a relay seat

    def test_a_holder_seated_in_the_room_gets_no_relay_file(self):
        self.chairs.mint("cxw")                                             # cxw is a room chair now
        self.assertFalse(self.say("c1", "@REV")["isError"])
        self.assertEqual(self.inbox(), ["from_c1_to_cxc_1.md"])             # only the relay holder gets a file

    def test_a_role_and_its_holder_named_twice_is_one_file(self):
        self.assertFalse(self.say("c1", ["cc1", "@DESK"])["isError"])
        self.assertEqual(self.inbox(), ["from_c1_to_cc1_1.md"])

    def test_a_role_only_the_sender_holds_is_refused(self):
        r = self.say("cc1", "@DESK")
        self.assertTrue(r["isError"])
        self.assertIn("only you hold DESK", r["content"][0]["text"])
        self.assertEqual((self.log.since(0), self.inbox()), ([], []))

    def test_a_shared_role_reaches_the_other_holder_not_the_sender(self):
        self.assertFalse(self.say("cxc", "@REV")["isError"])
        self.assertEqual(self.log.since(0)[-1]["meta"]["resolved_at_send"], {"@REV": ["cxw"]})
        self.assertEqual(self.inbox(), ["from_cxc_to_cxw_1.md"])

    def test_an_unheld_or_unknown_role_is_refused_and_nothing_is_written(self):
        roomconfig.freeze(roomconfig.parse('[chairs.c1]\nvendor = "claude"\n'))
        for to, word in (("@QC", "no chair holds QC"), ("@Desk", "no chair holds Desk"), ("@PM", "not a role")):
            with self.subTest(to=to):
                r = self.say("c1", to)
                self.assertTrue(r["isError"])
                self.assertIn(word, r["content"][0]["text"])
        self.assertEqual((self.log.since(0), self.inbox()), ([], []))

    def test_the_lease_says_to_at_oc(self):
        occ = Occupancy(None, {}, self.chairs, self.room)
        prev = Principal("c1", 1, "prev")
        self.assertTrue(occ.say_allowed(prev, ["@OC"]))
        self.assertTrue(occ.say_allowed(prev, ["c1", "@OC"]))
        self.assertFalse(occ.say_allowed(prev, ["@DESK"]))


class Escalation(Frozen, s3.LadderRig):
    """The ladder's L2 is `@OC`: whoever holds OC and is reachable, else a loud deny (oc 214014). An answer from a holder closes it."""
    TEXT = ARC_SIX

    def setUp(self):
        s3.LadderRig.setUp(self)
        Frozen.setUp(self)

    def denied_unasked(self, out):
        """No decider is a deny at L2 by name, and nobody was asked, the owner included."""
        self.assertEqual((out["decision"], out["rung"], out["reason"]), ("deny", "L2", NO_DECIDER_DENY))
        self.assertEqual([e for e in self.log.since(0) if e["kind"] == "ask"], [])

    def test_at_oc_is_asked_in_the_room_and_its_answer_allows(self):
        ft = FakeTime(on_sleep=lambda: self.answer("approve"))
        out = self.call(ft)
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L2"))
        ask = [e for e in self.log.since(0) if e["kind"] == "ask"][-1]
        self.assertEqual(ask["to"], ["@OC"])
        self.assertEqual(ask["meta"]["resolved_at_send"], {"@OC": ["oc"]})

    def test_an_answer_from_a_chair_that_does_not_hold_oc_does_not_close_it(self):
        ft = FakeTime(on_sleep=lambda: self.answer("approve", author="cc2"))
        out = self.call(ft)
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"))     # held to the deadline, unanswered

    def test_no_reachable_holder_is_a_deny_not_an_ask_to_the_owner(self):
        self.store.set_roster([])                                           # oc is not declared anywhere
        self.up.up.clear()
        self.denied_unasked(self.call(FakeTime()))

    def test_a_room_row_for_a_vacant_oc_chair_is_not_reachable(self):
        self.store.set_roster([{"instance": "oc", "arc": ARC, "origin": "room", "state": "vacant"}])
        self.up.up.clear()
        self.denied_unasked(self.call(FakeTime()))

    def test_the_oc_holder_s_own_escalation_is_denied_by_name_not_sent_to_the_owner(self):
        """oc _916: the OC chair has no other OC to ask; a Desk click only blocks the owner, so it is refused at once."""
        out = self.approvals(FakeTime()).decide("oc", {"tool_name": "Write", "tool_input": {"file_path": self.outside},
                                                       "tool_use_id": "tu9", "cwd": str(self.ws)})
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L2"))
        self.assertIn("outside the OC chair's grants", out["reason"])
        self.assertEqual([e for e in self.log.since(0) if e["kind"] == "ask"], [])   # nothing reached the owner's Desk


class ReviewSeats(Frozen):
    """REV and QC write only their own workspace (cxc `_34` §3): out of it is DENIED, never escalated, and since oc#267
    that holds under C:\\projects too (the `own_tree` key), where every other chair now writes freely."""
    PROJECTS = "C:/projects" if os.name == "nt" else "/tmp/projects"
    PROJECT_FILE = PROJECTS + "/sample/zzz_not_a_real_tree/product.py"

    def setUp(self):
        super().setUp()
        # C:/projects is free only where the machine names it as the projects root (P49-21); a distro box names none.
        projects = patch.object(resolve, "PROJECTS_ROOT", self.PROJECTS)
        projects.start()
        self.addCleanup(projects.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = pathlib.Path(self._tmp.name) / "work"
        self.ws.mkdir()
        self.r = rules.Rules(config.RULES)

    def tearDown(self):
        self._tmp.cleanup()

    def ev(self, chair, tool, path):
        return self.r.evaluate(tool, {"file_path": str(path), "content": "x"}, str(self.ws), str(self.ws), chair=chair)

    def test_a_review_seat_is_denied_outside_its_tree_and_free_inside(self):
        outside = pathlib.Path(self._tmp.name) / "product.py"
        for chair in ("cxc", "cxw", "occ"):
            for tool in ("Write", "Edit"):
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(chair, tool, outside)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "review seat"), v)
                    self.assertIn("own workspace", v["why"])
                    self.assertEqual(self.ev(chair, tool, self.ws / "notes.md")["disposition"], "allow")

    def test_a_review_seat_is_denied_under_projects_outside_its_own_workspace(self):
        for chair in ("cxc", "cxw", "occ"):
            for tool in ("Write", "Edit"):
                with self.subTest(chair=chair, tool=tool):
                    v = self.ev(chair, tool, self.PROJECT_FILE)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "review seat"), v)

    def test_an_engineer_outside_its_tree_still_escalates_but_under_projects_is_free(self):
        v = self.ev("cc2", "Write", pathlib.Path(self._tmp.name) / "product.py")
        self.assertEqual(v["disposition"], "escalate")
        v = self.ev("cc2", "Write", self.PROJECT_FILE)
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_reading_stays_free_for_a_review_seat(self):
        v = self.r.evaluate("Read", {"file_path": str(config.REPO / "room" / "mcp.py")}, str(self.ws), str(self.ws),
                            chair="cxc")
        self.assertEqual(v["disposition"], "allow")

    def test_a_review_seat_does_not_commit(self):
        v = self.r.evaluate("Bash", {"command": "git commit -m x -- f"}, str(self.ws), str(self.ws), chair="cxc")
        self.assertEqual(v["disposition"], "deny")

    def test_a_non_desk_commit_is_denied_through_git_options(self):
        """cc5#5: the deny sees the commit past -C, -c and a --flag, as the push deny does."""
        for cmd in (rf"git -C {self.ws} commit -m x -- f", 'git -C "C:\\a b" commit -m x -- f',
                    "git -c user.name=x commit -m x -- f", "git.exe --no-pager commit -m x -- f"):
            for chair in ("cxc", "cc2", "occ"):
                with self.subTest(cmd=cmd, chair=chair):
                    v = self.r.evaluate("Bash", {"command": cmd}, str(self.ws), str(self.ws), chair=chair)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "git commit"), v)


class RepoRootTree(unittest.TestCase):
    """oc `_366`: with the room's secrets outside the repo, a seat rooted at the repo root works in its tree unasked, and
    the secrets are still denied where they now live."""

    def setUp(self):
        self.repo = str(config.REPO)
        self.r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG", "DESK"))

    def ev(self, tool, **ti):
        return self.r.evaluate(tool, ti, self.repo, self.repo, chair="cc1")

    def test_by_default_the_secrets_live_in_the_stored_row_home_not_in_the_repo(self):
        # The overrides hide the default (the isolation runner sets them), so ask a clean interpreter.
        import json, subprocess, sys
        from room import registry
        env = {k: v for k, v in os.environ.items() if k not in ("ROOM_HOME", "ROOM_STATE", "ROOM_CHAIRS_ROOT")}
        out = subprocess.run([sys.executable, "-c", "import json; from room import config; print(json.dumps("
                              "[str(config.REPO), str(config.STATE), str(config.CHAIRS_ROOT)]))"],
                             cwd=str(config.REPO), env=env, capture_output=True, text=True, check=True).stdout
        repo, state, chairs = (pathlib.Path(x) for x in json.loads(out))
        for secret in (state, chairs):
            self.assertFalse(secret.is_relative_to(repo), secret)
            self.assertEqual(secret.parent, pathlib.Path(registry.stored("tsar")["room_home"]))

    def test_the_secrets_are_not_under_the_repo(self):
        for secret in (config.STATE, config.CHAIRS_ROOT):
            with self.subTest(secret=secret):
                self.assertFalse(pathlib.Path(secret).resolve().is_relative_to(pathlib.Path(self.repo).resolve()))

    def test_a_seat_at_the_repo_root_works_in_its_tree(self):
        for tool, ti in (("Write", {"file_path": os.path.join(self.repo, "room", "x.py"), "content": "x"}),
                         ("Edit", {"file_path": os.path.join(self.repo, "canon", "x.md")}),
                         ("Bash", {"command": "git status"}), ("PowerShell", {"command": "git log --oneline -3"}),
                         ("Grep", {"pattern": "x", "path": self.repo}), ("Bash", {"command": "grep -rn Bearer ."})):
            with self.subTest(tool=tool, ti=ti):
                self.assertEqual(self.ev(tool, **ti)["disposition"], "allow", self.ev(tool, **ti))

    def test_the_secrets_are_denied_where_they_now_live(self):
        state, chairs = str(config.STATE), str(config.CHAIRS_ROOT)
        for tool, ti in (("Read", {"file_path": os.path.join(state, "room.token")}),
                         ("Read", {"file_path": os.path.join(state, "chair_tokens.json")}),
                         ("Write", {"file_path": os.path.join(state, "x"), "content": "x"}),
                         ("Grep", {"pattern": "x", "path": state}), ("Grep", {"pattern": "x", "path": chairs}),
                         ("Read", {"file_path": os.path.join(chairs, "c1", "g4", "inject.key")}),
                         ("Bash", {"command": f"cat {os.path.join(state, 'room.token')}"}),
                         ("Bash", {"command": f"grep -r Bearer {os.path.relpath(state, self.repo)}"})):
            with self.subTest(tool=tool, ti=ti):
                self.assertEqual(self.ev(tool, **ti)["disposition"], "deny", self.ev(tool, **ti))


class Trees(Frozen):
    """A chair's tree: room.toml's when it names one, else its last spawn's, else its own work\\."""

    def test_d1_the_daemon_spawns_a_claude_chair_where_seating_says(self):
        """The shared Claude kwargs read seating.workspace for boot-time and live adapters."""
        import ast
        import inspect
        from room import runtime
        src = inspect.getsource(runtime)
        tree = ast.parse(src)
        helpers = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "claude_kw_of"]
        self.assertEqual(len(helpers), 1)
        returns = [node.value for node in ast.walk(helpers[0]) if isinstance(node, ast.Return)]
        self.assertEqual(len(returns), 1)
        kw = returns[0]
        self.assertIsInstance(kw, ast.Call)
        self.assertEqual(ast.unparse(kw.func), "dict")
        workspace = [arg.value for arg in kw.keywords if arg.arg == "workspace_of"]
        self.assertEqual([ast.unparse(value) for value in workspace], ["seating.workspace"])
        self.assertIn("claude_kw = claude_kw_of(roomconfig.current)", src)
        # Wake C: a seat's adapter class is seat_adapter's choice (pane or stream); boot, live and wake all get the
        # same claude_kw. The vendor list beside it is data, so the pin holds the kwargs, not one vendor set.
        self.assertRegex(src, r'seating\.adapters = adapter\.build\([^\n]*vendor_chairs\("claude"\)[^\n]*\n\s*make=seat_adapter, \*\*claude_kw\)')
        self.assertIn("seat_adapter(chair, **claude_kw)", src)
        self.assertIn("seat_adapter(chair, cfg_of=view, **claude_kw_of(view))", src)
        self.assertIn("adapter.ClaudeAdapter(chair, **kw)", src)

    def test_d1_a_chair_with_no_configured_tree_spawns_in_its_recorded_one(self):
        with tempfile.TemporaryDirectory() as d:
            s = Seating(pathlib.Path(d) / "s.json", chairs=("c1",), arc=ARC)
            specs = []
            a = ClaudeAdapter("c1", launch=lambda spec: specs.append(spec) or {"chair": "c1"}, workspace_of=s.workspace)
            a.spawn(SpawnRequest("c1", "tok", "http://o", None, None, generation=1))
            self.assertEqual(specs[-1]["workspace"], s.workspace("c1"))            # never seated: the default tree
            self.assertEqual(specs[-1]["workspace"], str(config.CHAIRS_ROOT / "c1" / "work"))
            s.record({"chair": "c1", "session_id": "s0", "at": "t"})              # a row with NO workspace (cxw's shape
            a.spawn(SpawnRequest("c1", "tok", "http://o", None, None, generation=1))   # live today, cc1 room:6590)
            self.assertEqual(specs[-1]["workspace"], str(config.CHAIRS_ROOT / "c1" / "work"))
            s.record({"chair": "c1", "workspace": "C:\\old\\tree", "session_id": "s", "at": "t", "generation": 1})
            a.spawn(SpawnRequest("c1", "tok", "http://o", None, None, generation=2))
            self.assertEqual(specs[-1]["workspace"], s.workspace("c1"))

    def test_the_configured_tree_wins_and_the_spawn_spec_carries_it(self):
        with tempfile.TemporaryDirectory() as d:
            s = Seating(pathlib.Path(d) / "s.json", chairs=("cc1", "c1"), arc=ARC)
            s.record({"chair": "cc1", "workspace": "C:\\elsewhere", "session_id": "s", "at": "t"})
            self.assertEqual(s.workspace("cc1"), SEAT_TREE)
            self.assertEqual(s.workspace("c1"), str(config.CHAIRS_ROOT / "c1" / "work"))
        specs = []
        a = ClaudeAdapter("cc1", launch=lambda spec: specs.append(spec) or {"chair": "cc1"},
                          workspace_of=lambda chair: roomconfig.current().chairs[chair].workspace)
        a.spawn(SpawnRequest("cc1", "tok", "http://o", None, None, generation=2))
        self.assertEqual(specs[-1]["workspace"], SEAT_TREE)
        b = ClaudeAdapter("c1", launch=lambda spec: specs.append(spec) or {"chair": "c1"},
                          workspace_of=lambda chair: roomconfig.current().chairs[chair].workspace)
        b.spawn(SpawnRequest("c1", "tok", "http://o", None, None, generation=2))
        self.assertNotIn("workspace", specs[-1])                         # spawn's own default, as before

    def test_the_default_chairs_are_the_configured_ones(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(Seating(pathlib.Path(d) / "s.json").chairs, tuple(roomconfig.current().chairs))

    def test_roster_rows_carry_each_configured_chair_arc(self):
        cfg = roomconfig.RoomConfig(chairs={"a": roomconfig.Chair("claude"),
                                           "b": roomconfig.Chair("claude", arc="PROJECT_B")})
        roomconfig.freeze(cfg)
        with tempfile.TemporaryDirectory() as d:
            rows = Seating(pathlib.Path(d) / "s.json").merge([])
        self.assertEqual({r["chair"]: r["arc"] for r in rows}, {"a": config.ROOM_ARC, "b": "PROJECT_B"})


class FailingAdapter:
    host, vendor, lane, seat = "app-server", "fake", "H", "CX"

    def spawn(self, req):
        raise AdapterError("no binary", status=502)

    def state(self, h):
        return None


class SpawnGuards(Frozen):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(d / "room.db")
        self.chairs = mcp.Chairs(d / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(d / "s.json", chairs=("cxc",), arc=ARC)
        self.declared = set()
        self.occ = Occupancy(self.seating, {"cxc": FailingAdapter()}, self.chairs, self.room, stopper=lambda fn: fn(),
                             relay_seated=lambda chair: chair in self.declared)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def test_a_chair_is_not_seated_while_its_relay_seat_is_declared(self):
        self.declared.add("cxc")
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("cxc", "http://o")
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("undeclares first", cm.exception.detail)
        self.assertEqual(self.chairs.generations("cxc"), set())          # nothing minted

    def test_a_spawn_that_never_started_leaves_no_credential(self):
        with self.assertRaises(AdapterError):
            self.occ.spawn("cxc", "http://o")
        self.assertEqual(self.chairs.generations("cxc"), set())          # cxc `_37`: minted, then revoked


if __name__ == "__main__":
    unittest.main()
