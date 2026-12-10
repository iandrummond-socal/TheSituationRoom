"""Role mail (Phase 4 rows 1-2, cc1 `_155`): `@DESK` in `to` reaches whoever the frozen room config says holds DESK,
resolved when the mail is READ, and reaches them exactly as mail naming them does: the inbox serves it, the nudge
carries it mid-turn, the Waker wakes for it. One predicate, `bridge._addressed_to`, so no reader can disagree.

    python -m unittest room.tests.test_roles_delivery
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import batches, bridge, db, mcp, roomconfig
from room import config as room_config
from room.roomconfig import Chair, RoomConfig
from room.store import Store

ARC = "T_arc"
SEATED = 1.0                  # every event recorded now is the occupant's


def config(**roles):
    """cc1 = ("ENG", "DESK") and so on; every chair runs claude."""
    return RoomConfig(chairs={c: Chair("claude", roles=tuple(r), arc=ARC) for c, r in roles.items()})


@mock.patch.object(bridge, "WAKE_FYI_HOLD_S", 0)    # role routing, not bundling: FYI says wake at once here
class Roles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        for c in ("cc1", "cc2", "occ"):
            self.chairs.mint(c)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        was = roomconfig.freeze(config(cc1=("ENG", "DESK"), cc2=("ENG",), occ=("QC",)))
        self.addCleanup(roomconfig.freeze, was)
        saved = room_config.BRIDGE_ENABLED
        room_config.BRIDGE_ENABLED = True      # role mail to a relay seat is what these tests are about; the bridge's default is the machine's
        self.addCleanup(setattr, room_config, "BRIDGE_ENABLED", saved)

    def mail(self, to, kind="say", frm="oc", body="x"):
        return db.record(self.log, self.store, frm=frm, to=to, kind=kind, arc=ARC, body=body)

    def unread(self, chair):
        return [e["id"] for e in bridge.unread(self.store, chair, SEATED)]

    def batch(self, chair):
        return batches.make(self.store, self.log, chair, ARC, SEATED, None, None, "nudge")

    def wakes(self, chair):
        typed = []
        bridge.Waker(lambda c, text: typed.append(text) or {}).pass_(self.store, self.log, chair, ARC, idle=True, since=SEATED)
        return typed

    def inbox(self, chair):
        return [e["id"] for e in mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "inbox", "arguments": {}}})["result"]["structuredContent"]["events"]]

    def test_role_mail_reaches_the_holder_and_nobody_else(self):
        ev = self.mail(["@DESK"])
        self.assertEqual(self.unread("cc1"), [ev["id"]])
        self.assertEqual(self.unread("cc2"), [])                    # an ENG, not the DESK
        self.assertEqual(self.unread("occ"), [])

    def test_the_holder_is_woken_for_role_mail_and_a_non_holder_is_not(self):
        self.mail(["@DESK"])
        self.assertEqual(self.wakes("cc1"), ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertEqual(self.wakes("cc2"), [])

    def test_a_role_held_by_two_chairs_reaches_both(self):
        ev = self.mail(["@ENG"])
        self.assertEqual((self.unread("cc1"), self.unread("cc2"), self.unread("occ")), ([ev["id"]], [ev["id"]], []))

    def test_the_inbox_serves_role_mail_once(self):
        """The SECOND call is the delivery test: served, acked, and not served again."""
        ev = self.mail(["@DESK"])
        self.assertEqual(self.inbox("cc1"), [ev["id"]])
        self.assertEqual(self.inbox("cc1"), [])
        self.assertEqual(self.wakes("cc1"), [])                     # read mail never wakes it after
        self.assertEqual(self.inbox("cc2"), [])

    def test_a_role_order_nudges_its_busy_holder(self):
        ev = self.mail(["@DESK"], kind="order", body="land row 3")
        self.assertEqual(self.batch("cc1")["ids"], [ev["id"]])
        self.assertIsNone(self.batch("cc2"))
        self.assertIn("land row 3", self.room.posttool("cc1")["nudge"])

    def test_the_sender_is_not_handed_its_own_role_mail(self):
        """cc1 holds DESK and writes to @DESK: the `from != chair` exclusion holds for role mail too."""
        self.mail(["@DESK"], frm="cc1")
        self.assertEqual(self.unread("cc1"), [])
        self.assertEqual(self.wakes("cc1"), [])
        self.mail(["@ENG"], frm="cc1", kind="order")
        self.assertIsNone(self.batch("cc1"))
        self.assertEqual(len(self.unread("cc2")), 1)                # the other ENG still gets it

    def test_a_role_resolves_when_the_mail_is_read_not_when_it_was_sent(self):
        ev = self.mail(["@DESK"])
        roomconfig.freeze(config(cc1=("ENG",), cc2=("ENG", "DESK")))  # DESK moved (a restart on a new room.toml)
        self.assertEqual((self.unread("cc1"), self.unread("cc2")), ([], [ev["id"]]))

    def test_role_addresses_ignore_case_but_still_require_a_whole_selector(self):
        for to in (["DESK"], ["@DESKS"], ["x@DESK"], ["@DESK "], ["@"]):
            self.mail(to)
        self.assertEqual(self.unread("cc1"), [])
        self.assertEqual(self.wakes("cc1"), [])
        ev = self.mail(["@desk"])
        self.assertEqual(self.unread("cc1"), [ev["id"]])
        self.assertEqual(self.wakes("cc1"), ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        for chair in ("cc2", "occ"):
            self.assertEqual(self.unread(chair), [])
            self.assertEqual(self.wakes(chair), [])

    def test_before_a_boot_freezes_a_config_a_role_reaches_nobody(self):
        roomconfig.freeze(RoomConfig())
        self.mail(["@DESK"])
        self.assertEqual(self.unread("cc1"), [])

    def test_mail_naming_the_chair_still_arrives_beside_a_role(self):
        ev = self.mail(["cc2", "@DESK"])
        self.assertEqual((self.unread("cc1"), self.unread("cc2")), ([ev["id"]], [ev["id"]]))
        self.assertEqual(len(self.wakes("cc2")), 1)

    def woken_after_prime(self, chair, to):
        """An idle pass with no mail stores the gate token; then `to` arrives. -> the lines the next pass types."""
        typed = []
        waker = bridge.Waker(lambda c, text: typed.append(text) or {})
        self.assertIsNone(waker.pass_(self.store, self.log, chair, ARC, idle=True, since=SEATED))
        self.mail(to)
        waker.pass_(self.store, self.log, chair, ARC, idle=True, since=SEATED)
        return typed

    def test_mail_to_a_label_wakes_its_idle_chair_and_not_another(self):
        """bridge F1 (QCA room:145663): the gate token keys on mail_addresses, so the label must be in it. The label is
        the id's own (oc#200), so there is nothing to publish first."""
        roomconfig.freeze(config(eng_cc1=("ENG",), eng_cc2=("ENG",)))
        self.assertEqual(self.woken_after_prime("eng_cc2", ["ENG_cc2"]), ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertEqual(self.woken_after_prime("eng_cc1", ["ENG_cc2"]), [])

    def test_mail_to_the_old_role_name_wakes_the_qca_holder(self):
        roomconfig.freeze(config(cc1=("ENG",), occ=("QCA",)))
        self.assertEqual(self.woken_after_prime("occ", ["@QC"]), ["#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"])
        self.assertEqual(self.woken_after_prime("cc1", ["@QC"]), [])

    def test_b_chairs_role_mail_stays_on_b(self):
        roomconfig.freeze(RoomConfig(chairs={
            "aoc": Chair("claude", roles=("OC",), arc=ARC),
            "boc": Chair("claude", roles=("OC",), arc="B_arc"),
            "beng": Chair("claude", roles=("ENG",), arc="B_arc"),
        }))
        out = self.room.call("beng", "say", {"to": "@OC", "body": "B needs its OC"})
        ev = self.store.events[out["id"]]
        self.assertEqual((ev["arc"], ev["meta"]["resolved_at_send"]),
                         ("B_arc", {"@OC": ["boc"]}))
        self.assertEqual(self.unread("boc"), [ev["id"]])
        self.assertEqual(self.unread("aoc"), [])

    def test_b_ask_to_room_wide_desk_wakes_a_desk(self):
        typed = []
        waker = bridge.Waker(lambda chair, line: typed.append((chair, line)) or {})
        self.assertIsNone(waker.pass_(self.store, self.log, "cc1", ARC, idle=True, since=SEATED))
        ev = db.record(self.log, self.store, frm="beng", to=["@DESK"], kind="ask", arc="B_arc", body="- D1: B needs a ruling")
        waker.pass_(self.store, self.log, "cc1", ARC, idle=True, since=SEATED)
        self.assertEqual(typed, [("cc1", "#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)")])
        self.assertEqual(self.unread("cc1"), [ev["id"]])


if __name__ == "__main__":
    unittest.main()
