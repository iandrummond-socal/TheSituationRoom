"""oc#190: a chair proposes a memory, OC rules, the Desk's call writes it (room/memory.py). A temp folder stands in for the
project's memory folder; the live one is never read or written here.

    python -m unittest room.tests.test_memory
"""
import hashlib
import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from room import db, mcp, memory, roles, roomconfig
from room.store import Store

ARC = "HARNESS_tsar"
LINE = "- [Push by deploy key](push-key.md) — tsar pushes over the deploy key"


def proposal(**over):
    a = {"name": "push-key", "description": "tsar pushes over its deploy key", "type": "reference",
         "body": "The Desk pushes tsar over the github-deploy key.", "index": LINE}
    return {k: v for k, v in dict(a, **over).items() if v is not None}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(os.path.realpath(self._tmp.name))     # the real spelling: /var is a link on macOS
        self.mem = self.dir / "memory"
        self.mem.mkdir()
        (self.mem / "MEMORY.md").write_text("- [Old](old.md) — an old one\n", encoding="utf-8")
        (self.mem / "old.md").write_text("---\nname: old\n---\n\nSomething  already\nsaid.\n", encoding="utf-8")
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC),
            "dsk": roomconfig.Chair("claude", roles=("DESK",), arc=ARC),
            "both": roomconfig.Chair("claude", roles=("DESK", "OC"), arc=ARC),
            "cc6": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)})))
        self.store = Store()
        self.log = db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)
        self.room.memory = memory.Memory(self.room, root=str(self.mem))

    def call(self, chair="cc6", **a):
        return self.room.call(chair, "memory", a)

    def refused(self, word, chair="cc6", **a):
        with self.assertRaises(mcp.ToolError) as cm:
            self.call(chair, **a)
        self.assertIn(word, str(cm.exception))

    def accepted(self, **over):
        pid = self.call(op="propose", **proposal(**over))["id"]
        self.call("oc", op="rule", id=pid, verdict="accept", why="belongs")
        return pid

    def said(self, pid):
        return [e for e in self.store.bucket(("event", memory.EVENT)) if e["meta"].get("proposal") == pid]


class Propose(Base):
    def test_a_proposal_pins_its_bytes_and_is_said_to_oc(self):
        out = self.call(op="propose", **proposal())
        data = memory.render("push-key", "tsar pushes over its deploy key", "reference",
                             "The Desk pushes tsar over the github-deploy key.")
        self.assertEqual((out["sha"], out["base"], out["state"]), (hashlib.sha256(data).hexdigest(), "absent", "proposed"))
        ev = self.store.events[out["id"]]
        self.assertEqual((ev["from"], ev["to"], ev["kind"]), ("cc6", ["both", "oc"], "say"))     # every OC holder
        self.assertIn(data.decode(), ev["body"])
        self.assertFalse((self.mem / "push-key.md").exists())

    def test_each_check_refuses_by_name(self):
        for word, over in (("not a memory name", {"name": "Push_Key"}), ("not a memory name", {"name": "memory"}),
                           ("description is one", {"description": "two\nlines"}),
                           ("over 200", {"description": "x" * 201}), ("type must be", {"type": "lore"}),
                           ("can't be empty", {"body": "  "}), ("over 6144", {"body": "x" * 6145}),
                           ("linking push-key.md once", {"index": "- [x](other.md) — y"}),
                           ("replaces names", {"replaces": "old"}), ("nothing to replace", {"replaces": "push-key"}),
                           ("unknown fields", {"why": "x"}), ("an exact duplicate", {"body": "Something already said."})):
            with self.subTest(over=over):
                self.refused(word, op="propose", **proposal(**over))
        self.assertEqual(self.store.bucket(("event", memory.EVENT)), ())

    def test_an_existing_name_needs_replaces(self):
        self.refused("give replaces: 'old'", op="propose", **proposal(name="old", index="- [Old](old.md) — new"))
        out = self.call(op="propose", **proposal(name="old", index="- [Old](old.md) — new", replaces="old"))
        self.assertEqual(out["base"], hashlib.sha256((self.mem / "old.md").read_bytes()).hexdigest())

    def test_an_open_proposal_holds_its_name_and_its_body(self):
        self.call(op="propose", **proposal())
        self.refused("already has an open proposal", op="propose", **proposal(body="different words"))
        self.refused("an open proposal already says", op="propose",
                     **proposal(name="other", index="- [O](other.md) — o"))

    def test_a_link_on_the_folder_is_refused(self):
        with patch.object(memory.resolve, "same_forms", return_value=None):
            self.refused("link or reparse point", op="propose", **proposal())


class Rule(Base):
    def test_accept_without_a_local_writer_is_refused_before_record_and_can_retry(self):
        arc = "A_arc"
        roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=arc),
            "cc6": roomconfig.Chair("claude", roles=("ENG",), arc=arc)}))
        pid = self.call(op="propose", **proposal())["id"]
        cfg = roomconfig.current()
        chairs = {"oc": cfg.chairs["oc"], "cc6": cfg.chairs["cc6"],
                  "other": roomconfig.Chair("claude", roles=("DESK",), arc="B_arc"),
                  "default": roomconfig.Chair("claude", roles=("DESK",))}
        roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
        before = self.said(pid)
        self.refused(f"no DESK on {arc} to write accepted memory {pid}", "oc",
                     op="rule", id=pid, verdict="accept", why="belongs")
        self.assertEqual(self.said(pid), before)
        self.assertEqual(self.room.memory._get(pid)["state"], "proposed")
        chairs["local"] = roomconfig.Chair("claude", roles=("DESK",), arc=arc)
        roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
        out = self.call("oc", op="rule", id=pid, verdict="accept", why="retry")
        self.assertEqual(self.store.events[out["id"]]["to"], ["cc6", "local"])

    def test_reject_needs_no_writer(self):
        pid = self.call(op="propose", **proposal())["id"]
        cfg = roomconfig.current()
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"oc": cfg.chairs["oc"], "cc6": cfg.chairs["cc6"]}))
        self.assertEqual(self.call("oc", op="rule", id=pid, verdict="reject", why="duplicate")["state"], "rejected")

    def test_writer_behavior_uses_stored_proposal_arc_and_dedups_proposer(self):
        pid = self.call(op="propose", **proposal())["id"]
        chairs = dict(roomconfig.current().chairs)
        chairs["oc"] = roomconfig.Chair("claude", roles=("OC",), arc="B_arc")
        chairs["other"] = roomconfig.Chair("claude", roles=("ENG",), arc="B_arc")
        chairs["cc6"] = roomconfig.Chair("claude", roles=("ENG", "REV"), arc=ARC)
        roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "writes_memory"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["ENG"]["behaviors"] += ("writes_memory",)
        table["REV"]["behaviors"] += ("writes_memory",)
        with patch.object(roles, "ROLE_TABLE", table):
            out = self.room.memory.rule("oc", pid, "accept", "belongs")
        event = self.store.events[out["id"]]
        self.assertEqual((event["arc"], event["to"]), (ARC, ["cc6"]))

    def test_only_an_oc_rules_and_an_accept_is_said_to_the_desk(self):
        pid = self.call(op="propose", **proposal())["id"]
        self.refused("only an OC rules", "dsk", op="rule", id=pid, verdict="accept", why="x")
        out = self.call("oc", op="rule", id=pid, verdict="accept", why="it belongs")
        self.assertEqual(out["state"], "accepted")
        self.assertEqual(self.store.events[out["id"]]["to"], ["cc6", "both", "dsk"])
        self.refused("is accepted, not open", "oc", op="rule", id=pid, verdict="reject", why="x")

    def test_a_reject_frees_the_name_and_the_body(self):
        pid = self.call(op="propose", **proposal())["id"]
        self.call("oc", op="rule", id=pid, verdict="reject", why="redundant with CLAUDE.md")
        self.assertEqual(self.call(op="propose", **proposal())["state"], "proposed")

    def test_an_accept_over_a_moved_target_is_refused(self):
        (self.mem / "old.md").write_text("x", encoding="utf-8")
        pid = self.call(op="propose", **proposal(name="old", index="- [Old](old.md) — new", replaces="old"))["id"]
        (self.mem / "old.md").write_text("moved", encoding="utf-8")
        self.refused("reject it", "oc", op="rule", id=pid, verdict="accept", why="x")


class Write(Base):
    @staticmethod
    def index_fails():
        real = memory._atomic

        def atomic(path, data):
            if path.endswith("MEMORY.md"):
                raise OSError("the index is locked")
            real(path, data)
        return patch.object(memory, "_atomic", atomic)

    def test_only_a_desk_that_is_not_oc_writes(self):
        pid = self.accepted()
        for chair in ("cc6", "oc", "both"):
            self.refused("only a DESK chair that does not hold OC", chair, op="write", id=pid)

    def test_the_write_is_the_accepted_bytes_and_the_line(self):
        pid = self.accepted()
        out = self.call("dsk", op="write", id=pid)
        self.assertEqual(out["state"], "written")
        sha = self.store.events[pid]["meta"]["sha"]
        self.assertEqual(hashlib.sha256((self.mem / "push-key.md").read_bytes()).hexdigest(), sha)
        self.assertEqual((self.mem / "MEMORY.md").read_text(encoding="utf-8"), f"- [Old](old.md) — an old one\n{LINE}\n")
        self.assertEqual(self.store.events[out["id"]]["to"], ["cc6", "dsk", "both", "oc"])
        self.refused("is written; only an accepted", "dsk", op="write", id=pid)

    def test_a_replace_swaps_its_line(self):
        pid = self.accepted(name="old", index="- [Old](old.md) — rewritten", replaces="old", body="Newer words.")
        self.call("dsk", op="write", id=pid)
        self.assertEqual((self.mem / "MEMORY.md").read_text(encoding="utf-8"), "- [Old](old.md) — rewritten\n")
        self.assertIn("Newer words.", (self.mem / "old.md").read_text(encoding="utf-8"))

    def test_unruled_and_rejected_proposals_are_not_written(self):
        pid = self.call(op="propose", **proposal())["id"]
        self.refused("is proposed; only an accepted", "dsk", op="write", id=pid)
        self.call("oc", op="rule", id=pid, verdict="reject", why="no")
        self.refused("is rejected", "dsk", op="write", id=pid)
        self.refused("not a memory proposal", "dsk", op="write", id="room:999")
        self.assertFalse((self.mem / "push-key.md").exists())

    def test_a_target_that_moved_after_the_accept_fails_loudly_and_writes_nothing(self):
        pid = self.accepted()
        (self.mem / "push-key.md").write_text("someone else", encoding="utf-8")
        out = self.call("dsk", op="write", id=pid)
        self.assertEqual(out["state"], "failed")
        self.assertIn("push-key.md exists", out["detail"])
        self.assertEqual((self.mem / "push-key.md").read_text(encoding="utf-8"), "someone else")
        self.assertNotIn(LINE, (self.mem / "MEMORY.md").read_text(encoding="utf-8"))
        self.assertIn("FAILED", self.store.events[out["id"]]["body"])

    def test_a_write_that_does_not_read_back_fails(self):
        """The red control on the read-back: the file lands with other bytes than the payload."""
        pid = self.accepted()
        real = memory._atomic
        with patch.object(memory, "_atomic", lambda p, d: real(p, d + b"x" if p.endswith("push-key.md") else d)):
            out = self.call("dsk", op="write", id=pid)
        self.assertEqual(out["state"], "failed")
        self.assertIn("not the written", out["detail"])
        self.assertNotIn(LINE, (self.mem / "MEMORY.md").read_text(encoding="utf-8"))

    def test_a_file_without_its_line_is_partial_and_the_retry_writes_only_the_line(self):
        """REV room:141391: two files can't be replaced as one."""
        pid = self.accepted()
        with self.index_fails():
            out = self.call("dsk", op="write", id=pid)
        self.assertEqual((out["state"], out["detail"]), ("partial", "the index is locked"))
        self.assertIn("PARTIAL", self.store.events[out["id"]]["body"])
        self.refused("already has an open proposal", op="propose", **proposal(replaces="push-key", body="other words"))
        written = (self.mem / "push-key.md").stat().st_mtime_ns
        self.assertEqual(self.call("dsk", op="write", id=pid)["state"], "written")
        self.assertEqual((self.mem / "push-key.md").stat().st_mtime_ns, written)          # the file is not written twice
        self.assertEqual((self.mem / "MEMORY.md").read_text(encoding="utf-8").splitlines().count(LINE), 1)

    def test_a_partial_retry_over_a_moved_file_fails(self):
        pid = self.accepted()
        with self.index_fails():
            self.call("dsk", op="write", id=pid)
        (self.mem / "push-key.md").write_text("someone else", encoding="utf-8")
        out = self.call("dsk", op="write", id=pid)
        self.assertEqual(out["state"], "failed")
        self.assertIn("not the written", out["detail"])
        self.assertNotIn(LINE, (self.mem / "MEMORY.md").read_text(encoding="utf-8"))

    def test_state_survives_a_restart(self):
        pid = self.accepted()
        store = Store()
        db.replay(self.log, store)
        self.room.store = store
        self.room.memory = memory.Memory(self.room, root=str(self.mem))
        self.assertEqual([(p["id"], p["state"]) for p in self.call(op="list")["proposals"]], [(pid, "accepted")])
        self.assertEqual(self.call("dsk", op="write", id=pid)["state"], "written")


class Folder(unittest.TestCase):
    def test_the_folder_is_claudes_for_the_repo(self):
        with patch.object(memory.config, "PROJECT_DIR", pathlib.Path(r"C:\projects\sample\tsar")), \
                patch.object(memory.config, "PROJECTS_DIR", pathlib.Path(r"C:\h\.claude\projects")):
            self.assertEqual(memory.folder(), os.path.join(r"C:\h\.claude\projects", "C--projects-sample-tsar", "memory"))


if __name__ == "__main__":
    unittest.main()
