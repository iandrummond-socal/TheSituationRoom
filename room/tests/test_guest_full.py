"""oc#229 (P17-9): guests are full room members. The guest's tools call the room's shared services under the verified guest id:
scoped to its arc, never a Room._* handler, never an authority tool."""
import hashlib
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import canon, config, db, guest_room, hidden_seats, mcp, roomconfig
from room.roomconfig import Chair, RoomConfig
from room.tests.test_guests import ARC, CHAIRS, Base, rpc

OTHER = "OTHER_ARC"


class GuestFull(Base):
    def setUp(self):
        super().setUp()
        _, self.token = self.add()

    def g(self, tool, args=None):
        return self.result("cowork", self.token, tool, args)

    def ok(self, tool, args=None):
        res = self.g(tool, args)
        self.assertFalse(res["isError"], res)
        return res["structuredContent"]

    def refused(self, tool, args=None):
        res = self.g(tool, args)
        self.assertTrue(res["isError"], (tool, args, res))
        return res["content"][0]["text"]

    def elsewhere(self, body="elsewhere"):
        return db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=OTHER, body=body)

    def chair(self, chair, tool, **args):
        return mcp.handle(self.room, chair, rpc("tools/call", name=tool, arguments=args))["result"]


class QualifiedGuestMail(GuestFull):
    def test_qualified_guest_mail_is_direct_only_and_history_keeps_spelling(self):
        to = "cowork@" + config.ROOM_TAG
        sent = self.chair("cc1", "say", to=to, body="qualified")
        self.assertFalse(sent["isError"], sent)
        event_id = sent["structuredContent"]["id"]
        self.assertEqual(self.store.events[event_id]["to"], [to])
        self.chair("cc1", "say", to="room", body="not directed")
        self.assertEqual([e["id"] for e in self.ok("inbox")["events"]], [event_id])
        self.assertEqual(self.ok("inbox")["events"], [])
        self.assertEqual([e["id"] for e in self.ok("history")["events"]], [event_id])

    def test_guest_qualified_targets_keep_existing_restrictions(self):
        self.add("second")
        to = "second@" + config.ROOM_TAG
        out = self.ok("say", {"to": to, "body": "x"})
        self.assertEqual(self.store.events[out["id"]]["to"], [to])
        for address in ("cowork@" + config.ROOM_TAG, "cc2@foreign", "@OC@" + config.ROOM_TAG,
                        "phone@" + config.ROOM_TAG, "unknown@" + config.ROOM_TAG):
            with self.subTest(address=address):
                before = len(self.store.all_events())
                self.refused("say", {"to": address, "body": "x"})
                self.assertEqual(len(self.store.all_events()), before)
        self.guests.revoke("second")
        before = len(self.store.all_events())
        self.refused("say", {"to": to, "body": "x"})
        self.assertEqual(len(self.store.all_events()), before)
        with mock.patch.object(hidden_seats, "load", return_value={"cc2"}):
            self.refused("say", {"to": "cc2@" + config.ROOM_TAG, "body": "x"})
        self.assertIn("no tool", self.refused("seat", {"op": "add", "name": "cc2"}))

    def test_guest_cannot_qualify_a_relay_seated_chair(self):
        self.room.occupancy = mock.Mock(relay_seated=lambda chair: chair == "cc2")
        before = len(self.store.all_events())
        self.refused("say", {"to": "cc2@" + config.ROOM_TAG, "body": "x"})
        self.assertEqual(len(self.store.all_events()), before)


class Ask(GuestFull):
    def test_an_ask_to_a_role_is_a_decision_from_the_guest_and_the_answer_comes_back_in_its_inbox(self):
        out = self.ok("ask", {"to": "@OC", "items": ["D1: ship it?"]})
        ev = self.store.events[out["id"]]
        self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["body"]), ("cowork", ["@OC"], "ask", "- D1: ship it?"))
        self.assertEqual(ev["meta"]["ask_type"], "decision")
        self.assertTrue(ev["meta"]["guest"])
        ans = self.chair("oc", "answer", ref=out["id"], disposition="answered", body="yes")
        self.assertFalse(ans.get("isError"), ans)
        mail = self.ok("inbox")["events"]
        self.assertEqual([(e["kind"], e["from"], e["body"]) for e in mail], [("answer", "oc", "yes")])

    def test_a_bad_item_and_an_address_a_guest_may_not_use_are_refused_and_record_nothing(self):
        before = len(self.store.all_events())
        for args in ({"to": "@OC", "items": []}, {"to": "@OC", "items": ["no tag"]}, {"to": "all", "items": ["D1: x"]},
                     {"to": "phone", "items": ["D1: x"]}, {"to": "@OC", "items": ["D1: x"], "from": "oc"}):
            self.refused("ask", args)
        self.assertEqual(len(self.store.all_events()), before)

    def test_a_guest_item_with_an_options_line_reaches_the_desk_and_a_malformed_one_is_refused(self):
        from room import desk
        out = self.ok("ask", {"to": "@OC", "items": ["D1: ship it?\n  options: yes | no"]})
        self.assertEqual(desk.parse_ask(self.store.events[out["id"]]["body"])[0][0]["options"], ["yes", "no"])
        before = len(self.store.all_events())
        self.assertIn("ask: item D1", self.refused("ask", {"to": "@OC", "items": ["D1: x\n  options: only"]}))
        self.assertEqual(len(self.store.all_events()), before)

    def test_a_guest_may_say_and_ask_the_room_and_the_owner(self):
        for to in ("room", "jake"):
            self.ok("say", {"to": to, "body": "x"})
            self.ok("ask", {"to": to, "items": ["A1: x"]})

    def test_a_chair_removed_from_the_roster_is_refused(self):
        with mock.patch.object(hidden_seats, "load", return_value={"cc2"}):
            self.assertIn("cc2", self.refused("say", {"to": "cc2", "body": "x"}))


class Reads(GuestFull):
    def test_log_is_the_guests_arc_only_in_the_tail_and_in_a_filtered_page(self):
        mine = db.record(self.log, self.store, frm="cc1", to=["cc2"], kind="say", arc=ARC, body="needle in my arc")
        far = db.record(self.log, self.store, frm="cc1", to=["cc2"], kind="say", arc=OTHER, body="needle elsewhere")
        tail = self.ok("log", {"limit": 200})
        self.assertTrue(tail["tail"])
        self.assertIn(mine["id"], [e["id"] for e in tail["events"]])
        self.assertNotIn(far["id"], [e["id"] for e in tail["events"]])
        page = self.ok("log", {"q": "needle"})
        self.assertEqual([e["id"] for e in page["events"]], [mine["id"]])
        # a chair's own log still sees every arc: the extraction left it alone
        res = self.chair("cc1", "log", q="needle")["structuredContent"]
        self.assertEqual({e["id"] for e in res["events"]}, {mine["id"], far["id"]})

    def test_a_cursor_from_another_boot_is_refused_as_a_chair_is(self):
        self.assertIn("since without boot", self.refused("log", {"since": 3}))

    def test_rows_are_the_guests_arc_only(self):
        self.chair("cc1", "note", ruling="mine", refs=["room:1"])
        far = ledger_note(self, OTHER)
        text = [r["text"] for r in self.ok("rows")["rows"]]
        self.assertIn("mine", text)
        self.assertNotIn(far, text)
        self.assertIn("kind must be", self.refused("rows", {"kind": "bogus"}))

    def test_status_names_who_holds_every_role_including_the_desk(self):
        was = roomconfig.freeze(RoomConfig(chairs={**{c: Chair("claude", roles=("OC",) if c == "oc" else ("ENG",), arc=ARC)
                                                      for c in CHAIRS}, "dsk": Chair("claude", roles=("DESK",), arc=ARC)}))
        self.addCleanup(roomconfig.freeze, was)
        self.store.roster = [{"chair": "cc1", "arc": ARC, "status": "idle", "unread": 0, "declared": True},
                             {"chair": "ghost", "hidden": True, "hidden_why": "test chair"}]
        out = self.ok("status")
        self.assertEqual(out["roles"]["DESK"], ["dsk"])
        self.assertEqual(out["roles"]["OC"], ["oc"])
        self.assertEqual((out["you"], out["arc"]), ("cowork", ARC))
        self.assertEqual([r["chair"] for r in out["roster"]], ["cc1"])
        self.assertEqual(out["hidden"], [{"chair": "ghost", "why": "test chair"}])
        self.assertNotIn("usage", out)


def ledger_note(case, arc):
    """A note row in another arc, written as the ledger writes it; -> its text."""
    from room import ledger
    ledger.record(case.log, case.store, "cc9", "cc9", 1, arc, {"ruling": "elsewhere row", "why": ""}, ["room:1"])
    return "elsewhere row"


class Board(GuestFull):
    def test_the_guest_adds_claims_and_completes_items_under_its_own_id(self):
        key = self.ok("board", {"op": "add", "lede": "wire the poller", "summary": "s"})["key"]
        self.assertEqual(key, "cowork#1")
        ev = self.store.events[self.ok("board", {"op": "claim", "key": key})["id"]]
        self.assertEqual((ev["from"], ev["meta"]["owner"], ev["arc"]), ("cowork", "cowork", ARC))
        self.ok("board", {"op": "done", "key": key})
        shown = self.ok("board", {"op": "show"})
        self.assertEqual(shown["built"]["counts"], {"cowork": 1})

    def test_the_rules_a_chair_meets_hold_and_verify_and_arc_are_not_the_guests(self):
        key = self.ok("board", {"op": "add", "lede": "x"})["key"]
        self.assertIn("home and a trigger", self.refused("board", {"op": "defer", "key": key}))
        self.assertIn("unknown board key", self.refused("board", {"op": "done", "key": "nope#9"}))
        self.assertIn("verify", self.refused("board", {"op": "verify", "key": key}))
        self.assertIn("arc", self.refused("board", {"op": "add", "lede": "x", "arc": OTHER}))
        self.assertIn("belong to show", self.refused("board", {"op": "add", "lede": "x", "last": 2}))
        self.ok("board", {"op": "skip", "key": key, "home": "P99", "trigger": "never"})

    def test_a_chairs_board_still_works_through_the_shared_writer(self):
        res = self.chair("cc1", "board", op="add", lede="chair item")
        self.assertEqual(res["structuredContent"]["key"], "cc1#1")


class Note(GuestFull):
    def test_a_note_is_the_guests_own_row_with_the_chairs_rules(self):
        out = self.ok("note", {"ruling": "use checkin", "refs": ["room:1"]})
        ev = self.store.events[out["id"]]
        self.assertEqual((ev["from"], ev["meta"]["chair"], ev["meta"]["roles"], ev["meta"]["guest"]), ("cowork", "cowork", [], True))
        self.refused("note", {"ruling": "no ref"})
        self.assertIn("over your", self.refused("note", {"ruling": "x" * (config.ROW_CHARS + 1), "refs": ["room:1"]}))
        self.ok("note", {"retire": [out["id"]]})

    def test_a_guest_cannot_flag_a_denied_call_for_the_owner(self):
        self.assertIn("does not take ['jake_needed']", self.refused("note", {"ruling": "x", "refs": ["room:1"], "jake_needed": ["room:2"]}))

    def test_a_guest_cannot_retire_or_supersede_a_chairs_note(self):
        row = self.chair("cc1", "note", ruling="chair ruling", refs=["room:1"])["structuredContent"]["id"]
        self.assertIn("not yours", self.refused("note", {"retire": [row]}))
        self.assertIn("not yours", self.refused("note", {"ruling": "x", "refs": [row], "supersedes": [row]}))


class Canon(GuestFull):
    def test_a_canon_doc_comes_back_with_its_hash_and_relative_path(self):
        names = sorted(p.name for p in (config.PROJECT_DIR / "canon" / "foundation").glob("*.md"))
        self.assertTrue(names, "the real foundation has docs")
        rel = "foundation/" + names[0]
        out = self.ok("canon", {"path": rel})
        data = (config.PROJECT_DIR / "canon" / rel).read_bytes()
        self.assertEqual((out["path"], out["size"], out["sha256"]), (rel, len(data), hashlib.sha256(data).hexdigest()))

    def test_traversal_absolute_odd_and_wrong_extension_paths_are_refused_by_name(self):
        for bad in ("../README.md", "foundation/../../x.md", "/etc/passwd.md", "C:/x.md", "foundation\\a.md", "a//b.md",
                    "foundation/.md", ".git/config.md", "foundation/a.md:stream", "foundation/a.md.", "x.py", "foundation",
                    "", "foundation/CON.exe", "../tsar-room/state/room.token", "_scratch/x.md"):
            self.refused("canon", {"path": bad})
        self.refused("canon", {"path": 7})
        self.refused("canon", {})

    def test_a_file_over_the_cap_is_refused_not_cut(self):
        with self.assertRaises(canon.CanonError):
            canon.read_repo_canon("foundation/Coding_Harness_Canon.md", cap=10)

    def test_a_junction_or_symlink_on_any_component_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            (root / "canon" / "real").mkdir(parents=True)
            (root / "canon" / "real" / "ok.md").write_text("fine", encoding="utf-8")
            (root / "outside").mkdir()
            (root / "outside" / "secret.md").write_text("secret", encoding="utf-8")
            junction = root / "canon" / "link"
            if os.name == "nt":
                done = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(root / "outside")], capture_output=True)
                if done.returncode != 0:
                    self.skipTest("no junction on this box")
            else:
                try:
                    junction.symlink_to(root / "outside", target_is_directory=True)   # the POSIX form of a junction
                except OSError:
                    self.skipTest("no symlink on this box")
            with mock.patch.object(config, "REPO", root), mock.patch.object(config, "PROJECT_DIR", root):
                self.assertEqual(canon.read_repo_canon("real/ok.md")["text"], "fine")
                with self.assertRaises(canon.CanonError):
                    canon.read_repo_canon("link/secret.md")
                try:
                    os.symlink(root / "outside" / "secret.md", root / "canon" / "real" / "sym.md")
                except OSError:
                    return                      # a file symlink needs a privilege this box may not give
                with self.assertRaises(canon.CanonError):
                    canon.read_repo_canon("real/sym.md")


class Closed(GuestFull):
    def test_every_room_authority_tool_is_refused_by_name_and_none_is_in_the_table(self):
        authority = [t for t in mcp.Room.TOOLS if t not in guest_room.GuestRoom.TOOLS]
        self.assertGreater(len(authority), 15)
        for tool in authority:
            self.assertIn(repr(tool), self.refused(tool, {}))

    def test_the_guest_module_never_reaches_a_room_handler_or_forges_a_chair(self):
        src = pathlib.Path(guest_room.__file__).read_text(encoding="utf-8")
        for needle in ("Room._", "self.room._", "self.room.call", "_me(", "relay_plan", "relay_out", "Principal"):
            self.assertNotIn(needle, src, needle)


if __name__ == "__main__":
    unittest.main()
