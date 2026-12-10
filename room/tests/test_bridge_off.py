"""THE relay bridge switch (Phase 4 rows 1-2, cxc `_34` §4): with `config.BRIDGE_ENABLED` off, a full working cycle
writes, moves and marks NOTHING under the relay root, and the work still happens in the room log.

The Room is deliberately handed a relay root anyway: the gates hold even if a wiring passes one.
"""
import os
import pathlib
import tempfile
import unittest

from unittest import mock

from room import bridge, config, db, mcp, relay, writes
from room.tests import ny_clock
from room.desk import build_desk, import_relay
from room.relay import RelayScanner
from room.store import Store

ARC = "T_arc"
SEATED = 1.0


def relay_file(arc_dir, name, kind, body, folder="inbox"):
    p = arc_dir / folder / name
    p.write_text(f"---\nrelay-origin: x\nrelay-written-at: 2026-09-23 15:00:00 ET   [WH clock]\nrelay-kind: {kind}\n---\n\n"
                 f"{body}\n", encoding="utf-8")


def manifest(root):
    """Every file and folder under the relay root: path, size, mtime. The row 2 evidence, in small."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            st = os.stat(os.path.join(d, n))
            out[os.path.relpath(os.path.join(d, n), root)] = (st.st_size, st.st_mtime_ns)
    return out


def setUpModule():
    ny_clock.pin()          # the relay-written-at fixtures are New York stamps (P49-23)


class Base(unittest.TestCase):
    enabled = False

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.root = tmp / "relay"
        self.arc = self.root / ARC
        (self.arc / "inbox").mkdir(parents=True)
        (self.arc / "read").mkdir()
        relay_file(self.arc, "from_cc9_to_jake_1.md", "ask", "- D1: ship it?")          # a relay seat's Desk ask
        relay_file(self.arc, "from_oc_to_c1_5.md", "report", "work order for c1")         # relay mail to a chair
        relay_file(self.arc, "from_jake_to_all_002.md", "report", "an old broadcast")
        self._saved = (config.BRIDGE_ENABLED, config.RELAY_ROOT, config.ROOM_ARC)
        config.BRIDGE_ENABLED, config.RELAY_ROOT, config.ROOM_ARC = self.enabled, self.root, ARC
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs, relay_root=self.root)
        patcher = mock.patch.object(relay.arcid, "load", lambda: [])      # no stored projects from this machine's identity.json
        patcher.start()
        self.addCleanup(patcher.stop)
        self.before = manifest(self.root)

    def tearDown(self):
        config.BRIDGE_ENABLED, config.RELAY_ROOT, config.ROOM_ARC = self._saved
        self.log.close()
        self._tmp.cleanup()

    def call(self, name, args, chair="c1"):
        return mcp.handle(self.room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}})["result"]


class BridgeOff(Base):
    def test_a_full_cycle_writes_nothing_under_the_relay_root(self):
        # an order to a chair, read through its inbox
        db.record(self.log, self.store, frm="jake", to=["c1"], kind="order", arc=ARC, body="build row 3")
        self.assertEqual([e["body"] for e in self.call("inbox", {})["structuredContent"]["events"]], ["build row 3"])
        # a say to a relay seat is refused by name and recorded nowhere; an ask to jake is the Desk. No relay file for either
        n = len(self.log.since(0))
        refused = self.call("say", {"to": "oc", "body": "done"})
        self.assertTrue(refused["isError"])
        self.assertIn("oc is not in the room, and the relay bridge is off", refused["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), n)
        self.assertEqual(self.call("say", {"to": "room", "body": "done"})["structuredContent"]["relayed"], [])
        ask = self.call("ask", {"to": "jake", "items": ["D1: land it?"]})["structuredContent"]
        self.assertEqual(ask["relayed"], [])
        # the relay side, with relay files sitting there: scanned (read-only), never imported, enqueued or marked
        RelayScanner(self.store, root=self.root).scan()
        self.assertEqual(import_relay(self.store, self.log, ARC), ([], []))
        self.assertEqual(bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=SEATED), [])
        self.assertEqual(bridge.relay_out(self.root, ARC, "c1", ["oc"], "say", "x"), [])
        # The owner answers on the Desk, and speaks from the broadcast box: room events, no relay copy
        desk, _ = build_desk(list(self.store.events.values()))
        self.assertEqual([d["ask"] for d in desk], [ask["id"]])
        r = writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual((len(r["answered"]), r["relay_file"], r["filename"]), (1, None, None))
        b = writes.broadcast({"arc": ARC, "target": "all", "kind": "priority", "body": "stop at 5"}, self.store, self.log)
        self.assertEqual((b["filename"], b["to"], b["kind"]), (None, ["room"], "order"))
        # a board op
        self.assertFalse(self.call("board", {"op": "add", "lede": "bridge off"}).get("isError"))
        # 🔴 THE PROOF: the relay tree is exactly as it was, every path, size and mtime
        self.assertEqual(manifest(self.root), self.before)
        kinds = [(e["kind"], e["from"]) for e in self.log.since(0)]
        for want in (("order", "jake"), ("say", "c1"), ("ask", "c1"), ("answer", "jake")):
            self.assertIn(want, kinds)

    def test_an_ask_imported_while_the_bridge_was_on_is_answered_in_the_log_only(self):
        """The switch flips with a relay seat's ask already in the log (it stands for a relay file): the answer is
        room events, and its relay copy is not written."""
        ask = db.record(self.log, self.store, frm="cc9", to=["jake"], kind="ask", arc=ARC, body="- D1: ship it?",
                        meta={"source_file": f"{ARC}/from_cc9_to_jake_1.md"})
        r = writes.desk_answer({"ask": ask["id"], "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual((len(r["answered"]), r["relay_file"]), (1, None))
        self.assertEqual(manifest(self.root), self.before)

    def test_mark_read_moves_nothing(self):
        RelayScanner(self.store, root=self.root).scan()
        ev = next(e for e in self.store.events.values() if e["id"].endswith("from_oc_to_c1_5.md"))
        self.assertEqual(bridge.mark_read(ev, "c1", self.root), "bridge off")
        self.assertEqual(manifest(self.root), self.before)

    def test_the_cockpit_still_has_its_arc(self):
        self.assertEqual([a["arc"] for a in relay.config_arcs()], [ARC])
        self.assertTrue(relay.config_arcs()[0]["writable"])

    def test_a_supersede_is_refused_by_name_and_a_broadcast_needs_the_log(self):
        with self.assertRaises(writes.RoomError) as c:
            writes.broadcast({"arc": ARC, "target": "oc", "body": "x", "supersedes": True}, self.store, self.log)
        self.assertIn("nothing to supersede: the bridge is off", c.exception.detail)
        with self.assertRaises(writes.RoomError) as c:
            writes.broadcast({"arc": ARC, "target": "oc", "body": "x"})
        self.assertEqual(c.exception.status, 503)
        self.assertEqual(manifest(self.root), self.before)

    def test_a_recipient_the_room_cannot_reach_is_refused_by_name_and_nothing_is_recorded(self):
        """Off, a say or ask naming anyone who is neither in the room nor jake is refused, all of it: recording the rest
        would be a success that silently drops one recipient (Project Canon §0.4; cc10 Q2, oc g53 room:35675)."""
        n = len(self.log.since(0))
        for tool, args in (("say", {"to": ["room", "zz"], "body": "x"}), ("ask", {"to": ["zz"], "items": ["D1: y?"]})):
            with self.subTest(tool=tool):
                r = self.call(tool, args)
                self.assertTrue(r["isError"])
                self.assertIn("zz is not in the room, and the relay bridge is off", r["content"][0]["text"])
        self.assertEqual(len(self.log.since(0)), n)
        self.assertEqual(manifest(self.root), self.before)


class BridgeOn(Base):
    """The positive control: the same instrument sees a write when the switch is on."""
    enabled = True

    def test_the_manifest_sees_a_relay_write(self):
        self.assertTrue(self.call("say", {"to": "oc", "body": "done"})["structuredContent"]["relayed"])
        self.assertNotEqual(manifest(self.root), self.before)


if __name__ == "__main__":
    unittest.main()
