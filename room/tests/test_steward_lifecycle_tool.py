"""orch#143 S3: the Steward's room_lifecycle tool: admission first, one receipt per mutation, an unverified reply stays unknown, and
status is a fresh read that writes no intent. The switchboard call (steward_link.forward) is mocked.

    python -m unittest room.tests.test_steward_lifecycle_tool
"""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, mcp, registry, roomconfig, steward, steward_link as link
from room.store import Store

ARC = "ARC_ONE"
TOML = f'[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "{ARC}"\n[chairs.eng]\nvendor = "codex"\nroles = ["ENG"]\narc = "{ARC}"\n'
RID = "0123456789abcdef0123456789abcdef"
OP = "fedcba9876543210fedcba9876543210"
CID = "aabbccddeeff00112233445566778899"
# Paths the echoed reply is compared with through registry.same_path: a drive path is not absolute on POSIX, so the
# fixtures are spelled per platform and realpath'd (the registry also insists on a canonical absolute path).
PROJECT = "C:/work/proj" if os.name == "nt" else os.path.realpath("/tmp/work/proj")
PROJECT_TWO = "C:/work/two" if os.name == "nt" else os.path.realpath("/tmp/work/two")
FOUNDATION = "C:/canon/A" if os.name == "nt" else os.path.realpath("/tmp/canon/A")
DERIVED = os.path.join(PROJECT, "canon", "foundation")
# The Windows spellings below prove the registry's case-and-separator normalization; on POSIX the equivalent is a
# dot segment, which the same resolver folds to the same canonical path.
FOUNDATION_EQ = "c:\\CANON\\a" if os.name == "nt" else FOUNDATION + "/./"
FOUNDATION_DOT = "C:/canon/./A/" if os.name == "nt" else FOUNDATION + "/./"
DERIVED_EQ = "c:\\WORK\\proj\\canon\\foundation" if os.name == "nt" else DERIVED + "/./"
OLD_HOME = "C:/old/alpha-room" if os.name == "nt" else os.path.realpath("/tmp/old/alpha-room")

FULL = {"canon_foundation": FOUNDATION, "arc": "Proj", "scaffold": True, "start_now": False, "owner": "octo", "repo": "proj", "git_name": "Octo Cat",
        "git_email": "octo@example.com", "gh_confirm": {"login": "octo-cat_1"}, "account": "main", "roster": ["DESK", "VAL"], "desk_grants": ["delete"],
        "guest": "briefcx", "guest_thread": "t1", "oc_vendor": "codex"}      # every Create-form field, each of the type the form posts


class Tool(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        was = roomconfig.freeze(roomconfig.parse(TOML.replace(ARC, "T_arc")))
        self.addCleanup(roomconfig.freeze, was)
        for patch in (mock.patch.object(steward, "is_steward_room", return_value=True),):
            patch.start()
            self.addCleanup(patch.stop)
        self.reply = None
        forward = mock.patch.object(link, "forward", side_effect=self.answer)
        self.fake = forward.start()
        self.addCleanup(forward.stop)

    def answer(self, body, path, timeout=None):
        if self.reply is not None:
            return self.reply(body)
        if body["op"] == "create":      # no room in the request: the registry generates the id from the arc, or the folder name
            return 200, self.created(body)
        if body["op"] == "status":
            return 200, {"op": "status", "room": body["room"], "op_id": body.get("op_id"), "completion": "ok", "receipt": {}, "live": {}}
        if body["op"] == "create_status":
            return 200, {"op": "create_status", "create_id": body["create_id"], "result": self.view(body["create_id"])}
        if body["op"] == "gh_account":
            return 200, {"op": "gh_account", "result": {"login": "octo-cat_1", "credential": "stored"}}
        if body["op"] == "accounts":
            return 200, {"op": "accounts", "result": {"accounts": [{"label": "acct1", "owner": "acme"}]}}
        if body["op"] == "discard":
            return 200, self.discarded(body)
        if body["op"] == "resume":
            return 200, self.resumed(body)
        rest ={"restart": {"restarting": True, "op_id": OP}, "start": {"room": {"id": body["room"]}},
                "stop": {"room": {"id": body["room"]}, "stopped": True, "proof": "six checks passed"},
                "hide": {"room": {"id": body["room"], "hidden": body.get("hidden")}},
                "unregister": {"room": {"id": body["room"]}, "credential": "revoked", "steward_link": {"room": body["room"], "state": "revoked", "left": []},
                               "note": "registration removed; files and scheduled task kept"},
                "configure": {"room": {"id": body["room"], "display_name": str(body.get("display_name")).strip(),
                                       "canon_foundation": body.get("canon_foundation")}, "canon_effect": "next ignition"}}[body["op"]]
        return (202 if body["op"] == "restart" else 200), {
            "op": body["op"], "room": body["room"], "receipt_id": body["receipt_id"], "reason": body["reason"], "boot_id_before": "b0",
            "op_id": OP if body["op"] == "restart" else None, "result": rest}

    @staticmethod
    def view(create_id, **over):
        """create_flow.view's shape: the record id, its room, the outcome word, the watch and each step's own state and echo."""
        return {"create_id": create_id, "room_id": "proj", "outcome": "waiting", "watch": None, "steps": [{"step": "check", "state": "done"}], **over}

    @staticmethod
    def receipt(create_id, **over):
        """create_discard.view's shape for a clean final discard: the create id, its room (or None), the outcome word, what stays and what was undone."""
        return {"create_id": create_id, "room_id": "proj", "outcome": "discarded", "state": "done", "residuals": [],
                "kept": ["project folder C:/work/proj (holds .git; the owner removes it)"], "blocked": None, "undone": {"room": "unregistered"}, **over}

    def discarded(self, body, **over):
        """The Steward route's discard answer: the request echoed, no boot and no op id, and the receipt view as the result."""
        result = over.pop("result") if "result" in over else self.receipt(body["create_id"])
        return {"op": "discard", "create_id": body["create_id"], "receipt_id": body["receipt_id"], "reason": body["reason"], "boot_id_before": None,
                "op_id": None, "result": result, **over}

    def discard(self, **args):
        return self.room.call("oc", "room_lifecycle", {"op": "discard", "reason": "stuck create", "create_id": CID, **args})

    def resumed(self, body, **over):
        """The Steward route's resume answer: the request echoed, no boot and no op id, and the create's flow view as the result."""
        result = over.pop("result") if "result" in over else self.view(body["create_id"])
        return {"op": "resume", "create_id": body["create_id"], "receipt_id": body["receipt_id"], "reason": body["reason"], "boot_id_before": None,
                "op_id": None, "result": result, **over}

    def resume(self, **args):
        return self.room.call("oc", "room_lifecycle", {"op": "resume", "reason": "retry seats", "create_id": CID, **args})

    def created(self, body, row=None, **over):
        arc = body.get("arc") or "proj"
        row = {"id": arc.lower(), "display_name": body["display_name"].strip(), "project_dir": body["project_dir"], "arc": arc, "port": 8801,
               "canon_foundation": body.get("canon_foundation") or None, "hidden": False, **(row or {})}
        return {"op": "create", "room": row["id"], "receipt_id": body["receipt_id"], "reason": body["reason"], "boot_id_before": None, "op_id": None,
                "result": {"room": row, "task_error": None, "scaffold": {"group": "g"} if body.get("scaffold") is True else None,
                           "create_id": CID, "outcome": "running", "steps": [{"step": "check", "state": "done"}], **over}}

    def use(self, chair="oc", **args):
        return self.room.call(chair, "room_lifecycle", {"room": "alpha", "op": "restart", "reason": "stuck", **args})

    def create(self, **args):
        return self.room.call("oc", "room_lifecycle", {"op": "create", "reason": "new project", "display_name": " Proj ",
                                                       "project_dir": PROJECT, **args})

    def outcomes(self):
        return [e["meta"] for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_action"]

    def test_admission_comes_first(self):
        with mock.patch.object(steward, "is_steward_room", return_value=False), self.assertRaisesRegex(mcp.ToolError, "only the Steward room"):
            self.use()
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.use(chair="eng")
        self.fake.assert_not_called()

    def test_inputs_are_checked_before_any_call(self):
        for args in ({"op": "reboot"}, {"room": "steward"}, {"room": 5}, {"reason": ""}, {"reason": "x" * 201}, {"receipt_id": "abc"},
                     {"force": True}, {"op": "status", "reason": "x"}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.use(**args)
        self.fake.assert_not_called()

    def test_a_restart_sends_the_fixed_path_and_exact_body_and_records_what_status_needs(self):
        out = self.use(receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "restart", "room": "alpha", "receipt_id": RID, "reason": "stuck"}, link.ROOM_PATH, 60))
        self.assertEqual((out["receipt_id"], out["answer"]["op_id"], out["steward_logged"]), (RID, OP, True))
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"op_id": OP, "before": "b0"}))

    def test_hide_and_configure_send_every_field_and_record_ok_with_no_op_id(self):
        out = self.use(op="hide", hidden=True, receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "hide", "room": "alpha", "receipt_id": RID, "reason": "stuck", "hidden": True}, link.ROOM_PATH, 20))
        self.assertEqual(out["answer"]["result"]["room"]["hidden"], True)
        rid2 = "1" * 32
        self.use(op="configure", display_name=" Alpha ", canon_foundation=None, receipt_id=rid2)
        self.assertEqual(self.fake.call_args.args[0], {"op": "configure", "room": "alpha", "receipt_id": rid2, "reason": "stuck",
                                                      "display_name": " Alpha ", "canon_foundation": None})
        self.assertEqual([(o["outcome"], json.loads(o["detail"])) for o in self.outcomes()],
                         [("ok", {"op_id": None, "before": "b0"})] * 2)

    def test_unregister_sends_the_common_four_with_the_unregister_ceiling_and_records_ok(self):
        out = self.use(op="unregister", receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "unregister", "room": "alpha", "receipt_id": RID, "reason": "stuck"}, link.ROOM_PATH, 120))
        self.assertEqual((out["receipt_id"], out["answer"]["result"]["credential"], "outcome" in out), (RID, "revoked", False))
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"op_id": None, "before": "b0"}))      # the fake answers boot b0 for every op

    def reply_unregister(self, **over):
        self.reply = lambda b: (200, {"op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"], "boot_id_before": None,
                                      "op_id": None, "result": {"room": {"id": "alpha"}, "credential": "revoked",
                                                                "steward_link": {"room": "alpha", "state": "revoked", "left": []}, **over}})

    def test_an_unregister_that_left_a_credential_or_link_file_is_partial_recorded_and_replayed_not_green(self):
        cases = ({"credential": "NOT revoked: the verifier would not go"},
                 {"steward_link": {"room": "alpha", "state": "partly revoked", "left": ["room_out"]}})
        for n, over in enumerate(cases):
            rid = f"{n + 5:032x}"
            self.reply_unregister(**over)
            out = self.use(op="unregister", receipt_id=rid)
            self.assertEqual(out["outcome"], "partial", over)
            self.assertTrue(out["detail"].startswith("row removed; credential NOT revoked" if n == 0 else "steward link partly revoked, left ['room_out']"),
                            out["detail"])
            self.assertEqual(self.outcomes()[-1]["outcome"], "partial")
            replay = self.use(op="unregister", receipt_id=rid)                       # never rerun: the first outcome, partial, still says what is left
            self.assertEqual((replay["replayed"], replay["outcome"], replay["detail"]), (True, "partial", out["detail"]))
        self.assertEqual(self.fake.call_count, 2)

    def test_an_unregister_whose_credential_files_were_already_absent_is_ok_not_partial(self):
        self.reply_unregister(credential="absent")
        out = self.use(op="unregister", receipt_id=RID)
        self.assertNotIn("outcome", out)
        self.assertEqual(self.outcomes()[-1]["outcome"], "ok")

    def test_an_unregister_reply_without_the_removed_row_or_with_a_missing_null_or_malformed_revoke_result_stays_unknown(self):
        row, link = {"id": "alpha"}, {"room": "alpha", "state": "revoked", "left": []}
        for n, result in enumerate(({"room": {"id": "beta"}, "credential": "revoked", "steward_link": link},       # another room's row
                                    {"room": row, "steward_link": link}, {"room": row, "credential": "revoked"}, {},    # missing keys
                                    {"room": row, "credential": None, "steward_link": link},                              # present but null
                                    {"room": row, "credential": "revoked", "steward_link": None},
                                    {"room": row, "credential": "fine", "steward_link": link},                            # a credential word no writer says
                                    {"room": row, "credential": 5, "steward_link": link},
                                    {"room": row, "credential": "revoked", "steward_link": {}},                           # a link of the wrong shape
                                    {"room": row, "credential": "revoked", "steward_link": {**link, "room": "beta"}},
                                    {"room": row, "credential": "revoked", "steward_link": {**link, "state": "gone"}},
                                    {"room": row, "credential": "revoked", "steward_link": {**link, "left": "room_out"}},
                                    {"room": row, "credential": "revoked", "steward_link": {k: v for k, v in link.items() if k != "left"}})):
            self.reply = lambda b, result=result: (200, {"op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"],
                                                         "boot_id_before": None, "op_id": None, "result": result})
            with self.subTest(n=n), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun"):
                self.use(op="unregister", receipt_id=f"{n + 20:032x}")
        self.assertEqual(self.outcomes(), [])

    def test_an_unregister_takes_no_registry_fields_and_a_refusal_is_recorded_not_partial(self):
        with self.assertRaises(mcp.ToolError):
            self.use(op="unregister", hidden=True)
        self.fake.assert_not_called()
        self.reply = lambda b: (409, {"error": "room alpha is not provably down (up=True); stop it and try again"})
        with self.assertRaisesRegex(mcp.ToolError, "unregister of alpha refused .409.: room alpha is not provably down"):
            self.use(op="unregister", receipt_id=RID)
        self.assertEqual(self.outcomes()[-1]["outcome"], "refused")

    def reply_move(self, **over):
        """The switchboard's move answer for room alpha: the row now at the registry's default home, the old one as `from`."""
        new = registry.default_home("alpha")
        result = {"room": {"id": "alpha", "room_home": new}, "from": OLD_HOME, "to": new, "tasks": {"id": "alpha", "run": "migrated"},
                  "started": "ok", "boot_id_before": "b0", **over}
        self.reply = lambda b: (200, {"op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"],
                                      "boot_id_before": "b0", "op_id": None, "result": result})
        return new

    def test_move_home_sends_the_common_four_with_its_ceiling_and_records_ok(self):
        self.reply_move()
        out = self.use(op="move_home", receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "move_home", "room": "alpha", "receipt_id": RID, "reason": "stuck"}, link.ROOM_PATH, 600))
        self.assertNotIn("outcome", out)
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"op_id": None, "before": "b0"}))

    def test_move_home_undo_names_the_home_it_returns_to_and_move_home_takes_none(self):
        new = self.reply_move(**{"from": registry.default_home("alpha"), "to": OLD_HOME,
                                 "room": {"id": "alpha", "room_home": OLD_HOME}})
        out = self.use(op="move_home_undo", home=OLD_HOME, receipt_id=RID)
        self.assertEqual(self.fake.call_args.args[0], {"op": "move_home_undo", "room": "alpha", "receipt_id": RID, "reason": "stuck",
                                                      "home": OLD_HOME})
        self.assertNotIn("outcome", out)
        self.assertNotEqual(new, OLD_HOME)
        before = self.fake.call_count
        for args in ({"op": "move_home", "home": OLD_HOME}, {"op": "move_home_undo"}, {"op": "move_home_undo", "home": 5},
                     {"op": "move_home_undo", "home": ""}, {"op": "move_home_undo", "home": "old/alpha-room"}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.use(receipt_id="2" * 32, **args)
        self.assertEqual(self.fake.call_count, before)

    def test_a_5xx_on_a_move_keeps_a_capped_error_text_and_the_receipt_stays_pending(self):
        self.reply = lambda b: (500, {"error": "tasks not moved: " + "the helper task would not move. " * 20})
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun; it said: tasks not moved: the helper") as raised:
            self.use(op="move_home", receipt_id=RID)
        self.assertEqual(len(str(raised.exception).split("it said: ")[1]), 200)
        self.assertEqual(self.outcomes(), [])
        self.reply = lambda b: (500, ["not", "a", "dict"])
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun$"):
            self.use(op="move_home", receipt_id="3" * 32)

    def test_a_move_whose_room_did_not_come_back_is_partial_and_names_the_start(self):
        self.reply_move(started="failed: task would not start")
        out = self.use(op="move_home", receipt_id=RID)
        self.assertEqual(out["outcome"], "partial")
        self.assertTrue(out["detail"].startswith("home moved to "), out["detail"])
        self.assertIn("start: failed: task would not start", out["detail"])
        self.assertEqual(self.outcomes()[-1]["outcome"], "partial")

    def test_a_move_reply_that_does_not_echo_the_move_stays_unknown(self):
        new = registry.default_home("alpha")
        bad = ({"to": "C:/elsewhere/alpha"}, {"from": new}, {"room": {"id": "alpha", "room_home": "C:/elsewhere/alpha"}},
               {"room": {"id": "beta", "room_home": new}}, {"tasks": None}, {"started": None}, {"from": None})
        for n, over in enumerate(bad):
            self.reply_move(**over)
            with self.subTest(over=over), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun"):
                self.use(op="move_home", receipt_id=f"{n + 40:032x}")
        self.assertEqual(self.outcomes(), [])

    def test_a_create_names_no_room_sends_only_what_was_given_and_records_the_created_id(self):
        out = self.create(receipt_id=RID, arc="Proj")
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "create", "receipt_id": RID, "reason": "new project", "display_name": " Proj ",
                                      "project_dir": PROJECT, "arc": "Proj"}, link.ROOM_PATH, 120))
        self.assertEqual((out["room"], out["answer"]["result"]["room"]["id"]), ("proj", "proj"))
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"created": "proj", "create_id": CID}))
        self.assertEqual((out["create_id"], out["create_outcome"]), (CID, "running"))      # the flow's own words, beside the receipt's
        self.assertEqual(self.create(receipt_id=RID, arc="Proj")["replayed"], True)      # the first outcome, with the id; nothing is sent again
        self.assertEqual(self.fake.call_count, 1)

    def test_a_create_checks_its_own_fields_before_any_call(self):
        for args in ({"display_name": None}, {"project_dir": 5}, {"arc": 5}, {"canon_foundation": 5}, {"scaffold": "yes"}, {"room": "alpha"},
                     {"hidden": True}, {"force": True}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.create(**args)
        for missing in ("display_name", "project_dir"):
            with self.subTest(missing=missing), self.assertRaises(mcp.ToolError):
                self.room.call("oc", "room_lifecycle", {"op": "create", "reason": "r", **{k: "x" for k in ("display_name", "project_dir") if k != missing}})
        self.fake.assert_not_called()

    def test_a_create_reply_that_does_not_echo_the_request_stays_unknown_and_names_how_to_reconcile(self):
        bad = ({"row": {"display_name": "Other"}}, {"row": {"project_dir": os.path.join(PROJECT, "elsewhere")}}, {"row": {"id": "Proj"}},
               {"row": {"id": "bad id"}}, {"row": {"arc": "proj_two"}}, {"row": {"canon_foundation": "C:/canon/A"}},
               {"row": {"port": "8801"}}, {"task_error": 5})
        for n, over in enumerate(bad):
            row = over.pop("row", None)
            self.reply = lambda b, row=row, over=over: (200, self.created(b, row, **over))
            with self.subTest(n=n, row=row, over=over), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*rooms tool.*not proof.*do not rerun"):
                self.create(receipt_id=f"{n + 20:032x}")
        self.reply = lambda b: (200, {k: v for k, v in self.created(b).items() if k != "boot_id_before"})
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
            self.create(receipt_id="3" * 32)
        self.assertEqual(self.outcomes(), [])

    def test_the_scaffold_echo_binds_an_explicit_true_or_false_and_accepts_either_answer_when_the_key_was_omitted(self):      # orch 1005377: omitted = the folder decides
        made = {"group": "g"}
        self.reply = lambda b: (200, self.created(b, scaffold=made))
        self.create(receipt_id="6" * 32)                                                  # omitted, a scaffold was made: the request's own default
        self.reply = lambda b: (200, self.created(b, scaffold=None))
        self.create(receipt_id="7" * 32)                                                  # omitted, none made (an existing repo already complete)
        for n, (asked, answered) in enumerate((({"scaffold": False}, made), ({"scaffold": True}, None))):
            self.reply = lambda b, answered=answered: (200, self.created(b, scaffold=answered))
            with self.subTest(asked=asked), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.create(receipt_id=f"{n + 8:032x}", **asked)

    def test_an_omitted_canon_foundation_echoes_as_null_or_the_scaffolded_projects_own_default_and_nothing_else(self):
        """qc_a 1008968: Registry.prepare gives a scaffolded project canon_foundation = <project_dir>/canon/foundation when the request named none, so the
        row reads that, not null. The fixture takes the server's word here (the row override), never derives it from the request."""
        for n, row in enumerate(({"canon_foundation": DERIVED}, {"canon_foundation": DERIVED_EQ}, {})):
            self.reply = lambda b, row=row: (200, self.created(b, row, scaffold={"group": "g"}))
            self.create(receipt_id=f"{n + 80:032x}", scaffold=True)      # the default, the same place under the registry's normalization, and null: all the request's own
        for n, other in enumerate((os.path.join(os.path.dirname(PROJECT), "other", "canon", "foundation"),
                                   os.path.join(PROJECT, "canon"), FOUNDATION)):
            self.reply = lambda b, other=other: (200, self.created(b, {"canon_foundation": other}, scaffold={"group": "g"}))
            with self.subTest(other=other), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.create(receipt_id=f"{n + 90:032x}", scaffold=True)
        self.reply = lambda b: (200, self.created(b, {"canon_foundation": DERIVED}, scaffold={"group": "g"}))
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):      # a named foundation is still compared to itself, never to the default
            self.create(receipt_id="a" * 32, canon_foundation=FOUNDATION)
        self.reply = lambda b: (200, self.created(b, {"canon_foundation": DERIVED}, scaffold=None))
        for n, asked in enumerate(({"scaffold": False}, {})):      # revw 1009241: no scaffold made, so the default is not the registry's to set: null only
            with self.subTest(asked=asked), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.create(receipt_id=f"{n + 176:032x}", **asked)

    def test_a_create_whose_arc_foundation_and_scaffold_were_asked_for_is_echoed_against_them(self):
        self.create(receipt_id="4" * 32, arc="Proj", canon_foundation=FOUNDATION, scaffold=True)
        self.reply = lambda b: (200, self.created(b, {"canon_foundation": FOUNDATION_EQ}))
        self.create(receipt_id="5" * 32, arc="Proj", canon_foundation=FOUNDATION)      # the registry's own normalization, not a string compare
        self.assertEqual([o["outcome"] for o in self.outcomes()], ["ok", "ok"])

    def test_a_create_whose_task_was_not_ensured_is_partial_with_the_id_first_and_replays_as_partial(self):
        self.reply = lambda b: (200, self.created(b, task_error="OSError: schtasks failed"))
        out = self.create(receipt_id=RID)
        self.assertEqual((out["outcome"], out["room"]), ("partial", "proj"))
        self.assertTrue(out["detail"].startswith(f"created proj; create {CID}; task not ensured: OSError"), out["detail"])
        self.assertEqual(self.outcomes()[-1]["outcome"], "partial")
        replay = self.create(receipt_id=RID)
        self.assertEqual((replay["replayed"], replay["outcome"], replay["detail"]), (True, "partial", out["detail"]))
        self.assertEqual(self.fake.call_count, 1)

    def test_a_create_whose_flow_failed_after_the_row_is_a_known_partial_naming_the_create_and_the_step(self):
        """revw 1006790 (2): create_core answers 200 with outcome failed once the row exists; that is an echoed receipt, never unknown and never green."""
        steps = [{"step": "check", "state": "done"}, {"step": "git", "state": "failed", "reason": "git_step: history exists, not made by this create"}]
        self.reply = lambda b: (200, self.created(b, outcome="failed", steps=steps))
        out = self.create(receipt_id=RID)
        self.assertEqual((out["outcome"], out["room"], out["create_id"], out["create_outcome"]), ("partial", "proj", CID, "failed"))
        self.assertEqual(out["detail"], f"created proj; create {CID}; git failed: git_step: history exists, not made by this create")
        self.assertEqual(self.outcomes()[-1]["outcome"], "partial")
        self.assertEqual(self.create(receipt_id=RID)["detail"], out["detail"])      # the replay names the create too

    def test_a_create_answer_without_the_flows_id_outcome_and_steps_stays_unknown(self):
        for n, over in enumerate(({"create_id": None}, {"create_id": "short"}, {"create_id": CID.upper()}, {"outcome": "great"}, {"outcome": None},
                                  {"steps": None}, {"steps": ["check"]})):
            self.reply = lambda b, over=over: (200, self.created(b, **over))
            with self.subTest(over=over), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun"):
                self.create(receipt_id=f"{n + 60:032x}")
        self.assertEqual(self.outcomes(), [])

    def test_a_create_with_the_whole_form_sends_every_field_and_digests_each_one(self):
        out = self.create(receipt_id=RID, **FULL)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "create", "receipt_id": RID, "reason": "new project", "display_name": " Proj ", "project_dir": PROJECT,
                                      **FULL}, link.ROOM_PATH, 120))
        self.assertEqual((out["room"], out["create_id"]), ("proj", CID))
        for key, other in (("start_now", True), ("owner", "else"), ("repo", "else"), ("git_name", "Else"), ("git_email", "e@example.com"),
                           ("gh_confirm", {"login": "else"}), ("account", "other"), ("roster", ["DESK"]), ("desk_grants", ["configs"]),
                           ("guest", "else"), ("guest_thread", "t2"), ("oc_vendor", "claude")):
            with self.subTest(key=key), self.assertRaisesRegex(mcp.ToolError, "different action"):      # the same receipt for a changed field is refused
                self.create(receipt_id=RID, **{**FULL, key: other})

    def test_the_create_fields_are_exactly_the_routes_so_a_field_one_takes_is_never_dropped_by_the_other(self):
        """§0.4: the tool and the Steward route name the same fields, so no key is sent and ignored, or taken by the route and unreachable here."""
        from room import switchboard_steward
        self.assertEqual(set(mcp.CREATE_ARGS), switchboard_steward.CREATE_FIELDS)
        self.assertEqual(set(FULL) | {"display_name", "project_dir"}, switchboard_steward.CREATE_FIELDS)      # and this test's full form misses none

    def test_a_create_form_field_of_the_wrong_type_is_refused_before_any_call(self):
        bad = (("start_now", "no"), ("start_now", None), ("scaffold", "yes"), ("owner", 5), ("repo", None), ("git_name", ["a"]), ("git_email", 1), ("account", True),
               ("guest", 3), ("guest_thread", 3), ("oc_vendor", 3), ("oc_vendor", None), ("arc", 5), ("roster", "DESK"), ("roster", [5]), ("desk_grants", "delete"), ("desk_grants", [None]),
               ("gh_confirm", "octo"), ("gh_confirm", None), ("gh_confirm", {"login": 5}), ("gh_confirm", {"login": "a", "extra": "b"}), ("gh_confirm", {}),
               ("gh_confirm", {"login": ""}), ("gh_confirm", {"login": "x" * 40}))      # gh_confirm is {login}: remote_step reads it as that object and nothing else
        for key, value in bad:
            with self.subTest(key=key, value=value), self.assertRaisesRegex(mcp.ToolError, "wrong type"):
                self.create(**{key: value})
        self.fake.assert_not_called()

    def test_create_status_and_gh_account_are_reads_with_no_room_no_receipt_and_no_intent(self):
        out = self.room.call("oc", "room_lifecycle", {"op": "create_status", "create_id": CID})
        self.assertEqual((out["op"], out["create_id"], out["result"]["outcome"]), ("create_status", CID, "waiting"))
        self.assertEqual(self.fake.call_args.args, ({"op": "create_status", "create_id": CID}, link.ROOM_PATH, 20))
        out = self.room.call("oc", "room_lifecycle", {"op": "gh_account"})
        self.assertEqual(out["result"], {"login": "octo-cat_1", "credential": "stored"})
        self.assertEqual(self.fake.call_args.args, ({"op": "gh_account"}, link.ROOM_PATH, 45))
        self.assertEqual([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_intent"], [])

    def test_the_two_reads_check_their_inputs_before_any_call(self):
        for args in ({"op": "create_status"}, {"op": "create_status", "create_id": "abc"}, {"op": "create_status", "create_id": CID, "room": "alpha"},
                     {"op": "create_status", "create_id": CID, "reason": "x"}, {"op": "gh_account", "create_id": CID}, {"op": "gh_account", "room": "alpha"},
                     {"op": "gh_account", "reason": "x"}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.room.call("oc", "room_lifecycle", args)
        self.fake.assert_not_called()

    def test_a_read_answer_without_its_echo_is_unknown_and_a_refusal_keeps_its_words(self):
        bad = {"create_status": ({}, {"op": "create_status", "create_id": OP, "result": self.view(OP)}, {"op": "create_status", "create_id": CID, "result": self.view(OP)},
                                 {"op": "create_status", "create_id": CID, "result": self.view(CID, outcome="great")},
                                 {"op": "create_status", "create_id": CID, "result": self.view(CID, steps="x")}, {"op": "status", "create_id": CID, "result": self.view(CID)}),
               "gh_account": ({}, {"op": "gh_account", "result": {"login": "octo"}}, {"op": "gh_account", "result": {"login": "bad login", "credential": "stored"}},
                              {"op": "gh_account", "result": {"login": "octo", "credential": "stored", "token": "x"}},
                              {"op": "gh_account", "result": {"login": "octo", "credential": "file"}})}
        for op, bodies in bad.items():
            for body in bodies:
                self.reply = lambda b, x=body: (200, x)
                with self.subTest(op=op, body=body), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                    self.room.call("oc", "room_lifecycle", {"op": op, **({"create_id": CID} if op == "create_status" else {})})
        self.reply = lambda b: (404, {"error": f"no create record {CID}"})
        with self.assertRaisesRegex(mcp.ToolError, f"create_status refused \\(404\\): no create record {CID}"):
            self.room.call("oc", "room_lifecycle", {"op": "create_status", "create_id": CID})
        self.reply = lambda b: (409, {"error": "gh_not_logged_in: gh is not logged in"})
        with self.assertRaisesRegex(mcp.ToolError, "gh_account refused \\(409\\): gh_not_logged_in"):
            self.room.call("oc", "room_lifecycle", {"op": "gh_account"})

    def test_accounts_is_a_read_of_exactly_op_and_answers_label_and_owner_rows_only(self):
        """orch#363: no room, receipt or intent; an extra key is refused before any call; the echo is an object of only `accounts`, rows exactly string
        label and owner; a refusal (an unreadable broker is the route's named 502) keeps its words."""
        out = self.room.call("oc", "room_lifecycle", {"op": "accounts"})
        self.assertEqual(out, {"op": "accounts", "result": {"accounts": [{"label": "acct1", "owner": "acme"}]}})
        self.assertEqual(self.fake.call_args.args, ({"op": "accounts"}, link.ROOM_PATH, 20))
        self.assertEqual([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_intent"], [])
        calls = self.fake.call_count
        for args in ({"op": "accounts", "room": "alpha"}, {"op": "accounts", "reason": "x"}, {"op": "accounts", "create_id": CID}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.room.call("oc", "room_lifecycle", args)
        self.assertEqual(self.fake.call_count, calls)
        row = {"label": "acct1", "owner": "acme"}
        for result in ({}, {"accounts": "x"}, {"accounts": [row], "token": "x"}, {"accounts": [{"label": "a"}]}, {"accounts": [{**row, "fp": "f"}]},
                       {"accounts": [{"label": "a", "owner": 3}]}, {"accounts": [row, "x"]}):
            self.reply = lambda b, x=result: (200, {"op": "accounts", "result": x})
            with self.subTest(result=result), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.room.call("oc", "room_lifecycle", {"op": "accounts"})
        self.reply = lambda b: (200, {"op": "gh_account", "result": {"accounts": [row]}})
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
            self.room.call("oc", "room_lifecycle", {"op": "accounts"})
        self.reply = lambda b: (502, {"error": "accounts: the steward room answered 409 with no usable account list"})
        with self.assertRaisesRegex(mcp.ToolError, "accounts answered 502, so the result is unknown: accounts: the steward room answered 409"):
            self.room.call("oc", "room_lifecycle", {"op": "accounts"})

    def test_creates_is_a_read_of_exactly_op_and_answers_only_id_room_folder_outcome_and_ts_rows(self):
        """P46-22: no room, receipt or intent; an extra key is refused before any call; the echo is exactly creates + skipped, at most 20 rows of exactly the
        five fields (a 32-hex id, a string-or-null room, a string folder, a known outcome, a finite ts), newest first; the route's own refusal keeps its words."""
        row = {"create_id": CID, "room_id": "alpha", "project_dir": "C:/p/alpha", "outcome": "green", "ts": 1700000000.5}
        good = {"creates": [row, {**row, "create_id": "b" * 32, "room_id": None, "outcome": "failed", "ts": 1699999999}], "skipped": 1}
        self.reply = lambda b: (200, {"op": "creates", "result": good})
        out = self.room.call("oc", "room_lifecycle", {"op": "creates"})
        self.assertEqual(out, {"op": "creates", "result": good})
        self.assertEqual(self.fake.call_args.args, ({"op": "creates"}, link.ROOM_PATH, 20))
        self.assertEqual([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_intent"], [])
        calls = self.fake.call_count
        for args in ({"op": "creates", "room": "alpha"}, {"op": "creates", "reason": "x"}, {"op": "creates", "create_id": CID}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.room.call("oc", "room_lifecycle", args)
        self.assertEqual(self.fake.call_count, calls)
        bad = ({}, {"creates": [row]}, {"creates": [row], "skipped": -1}, {"creates": [row], "skipped": True}, {"creates": [row], "skipped": 0, "form": {}},
               {"creates": [{**row, "steps": []}], "skipped": 0}, {"creates": [{k: v for k, v in row.items() if k != "ts"}], "skipped": 0},
               {"creates": [{**row, "create_id": "nope"}], "skipped": 0}, {"creates": [{**row, "room_id": 7}], "skipped": 0},
               {"creates": [{**row, "project_dir": None}], "skipped": 0}, {"creates": [{**row, "outcome": "exploded"}], "skipped": 0},
               {"creates": [{**row, "ts": float("inf")}], "skipped": 0}, {"creates": [{**row, "ts": True}], "skipped": 0},
               {"creates": [{**row, "ts": 1}, {**row, "ts": 2}], "skipped": 0}, {"creates": [row] * 21, "skipped": 0}, {"creates": ["x"], "skipped": 0})
        for result in bad:
            self.reply = lambda b, x=result: (200, {"op": "creates", "result": x})
            with self.subTest(result=result), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.room.call("oc", "room_lifecycle", {"op": "creates"})
        self.reply = lambda b: (200, {"op": "accounts", "result": good})
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
            self.room.call("oc", "room_lifecycle", {"op": "creates"})
        self.reply = lambda b: (500, {"error": "the create records will not list (PermissionError)"})
        with self.assertRaisesRegex(mcp.ToolError, "creates answered 500, so the result is unknown: the create records will not list"):
            self.room.call("oc", "room_lifecycle", {"op": "creates"})

    def test_a_pending_create_reconciles_by_listing_rooms_and_the_digest_covers_every_field(self):
        self.reply = lambda b: (200, {})
        with self.assertRaises(mcp.ToolError):
            self.create(receipt_id=RID, arc="Proj")
        self.reply = None
        with self.assertRaisesRegex(mcp.ToolError, "no outcome.*rooms tool.*not proof.*do not rerun"):
            self.create(receipt_id=RID, arc="Proj")
        for args in ({"arc": "Other"}, {}, {"arc": "Proj", "scaffold": True}, {"arc": "Proj", "canon_foundation": FOUNDATION},
                     {"arc": "Proj", "project_dir": PROJECT_TWO}, {"arc": "Proj", "display_name": "Two"}):
            with self.subTest(args=args), self.assertRaisesRegex(mcp.ToolError, "different action"):
                self.create(receipt_id=RID, **args)

    def test_registry_ops_check_their_own_fields_before_any_call(self):
        for args in ({"op": "hide"}, {"op": "hide", "hidden": "yes"}, {"op": "hide", "hidden": True, "display_name": "A"},
                     {"op": "configure", "display_name": "A"}, {"op": "configure", "canon_foundation": None},
                     {"op": "configure", "display_name": 5, "canon_foundation": None},
                     {"op": "configure", "display_name": "A", "canon_foundation": 5},
                     {"op": "restart", "hidden": True}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.use(**args)
        self.fake.assert_not_called()

    def test_a_registry_reply_that_does_not_echo_the_request_stays_unknown(self):
        wrong = (("hide", {"hidden": True}, {"id": "alpha", "hidden": False}, None),
                 ("hide", {"hidden": True}, {"id": "beta", "hidden": True}, None),
                 ("configure", {"display_name": "A", "canon_foundation": None}, {"id": "alpha", "display_name": "B", "canon_foundation": None}, "next ignition"),
                 ("configure", {"display_name": "A", "canon_foundation": None}, {"id": "alpha", "display_name": "A", "canon_foundation": "C:/x"}, "next ignition"),
                 ("configure", {"display_name": "A", "canon_foundation": "C:/x"}, {"id": "alpha", "display_name": "A", "canon_foundation": None}, "next ignition"),
                 ("configure", {"display_name": "A", "canon_foundation": "C:/canon/A"}, {"id": "alpha", "display_name": "A", "canon_foundation": "C:/canon/B"}, "next ignition"),
                 ("configure", {"display_name": "A", "canon_foundation": "C:/canon/A"}, {"id": "alpha", "display_name": "A", "canon_foundation": "canon/A"}, "next ignition"),
                 ("configure", {"display_name": "A", "canon_foundation": "C:/canon/A"}, {"id": "alpha", "display_name": "A", "canon_foundation": 5}, "next ignition"),
                 ("configure", {"display_name": "A", "canon_foundation": None}, {"id": "alpha", "display_name": "A", "canon_foundation": None}, "now"))
        for n, (op, extra, row, effect) in enumerate(wrong):
            self.reply = lambda b, row=row, effect=effect: (200, {
                "op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"], "boot_id_before": None, "op_id": None,
                "result": {"room": row, **({"canon_effect": effect} if effect else {})}})
            with self.subTest(n=n), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun"):
                self.use(op=op, receipt_id=f"{n:032x}", **extra)
        self.assertEqual(self.outcomes(), [])

    def test_a_set_foundation_echoes_as_the_same_place_under_the_registrys_normalization_and_a_clear_echoes_null(self):
        for n, (asked, echoed) in enumerate(((FOUNDATION, FOUNDATION_EQ), (FOUNDATION, FOUNDATION_EQ), (FOUNDATION_DOT, FOUNDATION),
                                             (None, None))):
            self.reply = lambda b, echoed=echoed: (200, {
                "op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"], "boot_id_before": None, "op_id": None,
                "result": {"room": {"id": "alpha", "display_name": "A", "canon_foundation": echoed}, "canon_effect": "next ignition"}})
            with self.subTest(asked=asked, echoed=echoed):
                out = self.use(op="configure", display_name="A", canon_foundation=asked, receipt_id=f"{n + 10:032x}")
                self.assertEqual(out["answer"]["result"]["room"]["canon_foundation"], echoed)

    def test_the_digest_covers_every_registry_field(self):
        self.use(op="hide", hidden=True, receipt_id=RID)
        with self.assertRaisesRegex(mcp.ToolError, "different action"):
            self.use(op="hide", hidden=False, receipt_id=RID)
        self.use(op="configure", display_name="A", canon_foundation=None, receipt_id="2" * 32)
        for args in ({"display_name": "B", "canon_foundation": None}, {"display_name": "A", "canon_foundation": "C:/x"}):
            with self.subTest(args=args), self.assertRaisesRegex(mcp.ToolError, "different action"):
                self.use(op="configure", receipt_id="2" * 32, **args)
        self.assertEqual(self.fake.call_count, 2)

    def test_the_redacted_reason_is_on_this_rooms_record_before_anything_is_sent(self):
        seen = []
        self.reply = lambda b: (seen.append(self.summaries()) or (500, {}))
        with self.assertRaises(mcp.ToolError):
            self.use(receipt_id=RID, reason="stuck after a bounce, token=abc123")
        [before_send] = seen
        [rec] = [e["meta"] for e in before_send if e["meta"]["outcome"] == "requested"]
        self.assertEqual((rec["receipt_id"], rec["kind"], rec["room"]), (RID, "restart", "alpha"))
        self.assertIn("stuck after", rec["reason"])
        self.assertNotIn("abc123", json.dumps(self.summaries()))
        self.assertNotIn("abc123", json.dumps(self.fake.call_args.args[0]))

    def summaries(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "steward_call"]

    def test_a_reason_that_cannot_be_logged_sends_nothing(self):
        with mock.patch.object(mcp.db, "record", side_effect=RuntimeError("disk")), self.assertRaisesRegex(mcp.ToolError, "could not be logged"):
            self.use(receipt_id=RID)
        self.fake.assert_not_called()
        self.assertEqual([o["outcome"] for o in self.outcomes()], ["refused"])

    def test_a_replay_answers_the_first_outcome_and_never_calls_again(self):
        self.use(receipt_id=RID)
        again = self.use(receipt_id=RID)
        self.assertEqual((again["replayed"], again["outcome"], json.loads(again["detail"])["op_id"]), (True, "ok", OP))
        self.assertEqual(self.fake.call_count, 1)

    def test_the_same_id_for_a_different_action_is_refused(self):
        self.use(receipt_id=RID)
        for args in ({"op": "start"}, {"reason": "another"}, {"room": "beta"}):
            with self.subTest(args=args), self.assertRaisesRegex(mcp.ToolError, "different action"):
                self.use(receipt_id=RID, **args)
        self.assertEqual(self.fake.call_count, 1)

    def test_an_unverified_or_cut_reply_leaves_the_intent_pending_and_a_retry_does_not_rerun(self):
        replies = (lambda b: (200, {}), lambda b: (202, {"op": "restart", "room": "alpha", "receipt_id": "f" * 32}), lambda b: (502, {}))
        for n, reply in enumerate(replies):
            rid, self.reply = f"{n:032x}", reply
            with self.subTest(n=n):
                with self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*do not rerun"):
                    self.use(receipt_id=rid)
                self.reply = None
                with self.assertRaisesRegex(mcp.ToolError, "no outcome"):
                    self.use(receipt_id=rid)
        self.assertEqual(self.fake.call_count, len(replies))
        self.assertEqual(self.outcomes(), [])

    def test_a_cut_call_names_the_receipt_and_stays_unknown(self):
        self.fake.side_effect = link.StewardLinkError("unreachable", "the switchboard did not answer")
        with self.assertRaisesRegex(mcp.ToolError, f"unreachable.*receipt_id {RID}.*do not rerun"):
            self.use(receipt_id=RID)
        self.assertEqual(self.outcomes(), [])

    def test_a_refusal_is_recorded_and_named(self):
        self.reply = lambda b: (409, {"error": "room alpha is not provably on its port"})
        with self.assertRaisesRegex(mcp.ToolError, "refused \\(409\\): room alpha is not provably"):
            self.use(receipt_id=RID)
        [rec] = self.outcomes()
        self.assertEqual(rec["outcome"], "refused")

    def test_each_op_needs_its_own_result_shape(self):
        bad = {"restart": {"restarting": False, "op_id": OP}, "start": {}}
        for op, result in bad.items():
            with self.subTest(op=op):
                rid = {"restart": "1" * 32, "start": "3" * 32}[op]
                self.reply = lambda b, r=result: (200, {"op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"],
                                                       "boot_id_before": None, "op_id": OP, "result": r})
                with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                    self.use(op=op, receipt_id=rid)

    def test_status_is_a_fresh_read_with_no_intent_and_no_receipt(self):
        for _ in range(2):
            out = self.room.call("oc", "room_lifecycle", {"room": "alpha", "op": "status", "op_id": OP, "before": "b0"})
            self.assertEqual(out["answer"]["completion"], "ok")
        self.assertEqual(self.fake.call_args.args, ({"op": "status", "room": "alpha", "op_id": OP, "before": "b0"}, link.ROOM_PATH, 20))
        self.assertEqual([e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "steward_intent"], [])

    def test_each_op_waits_for_its_own_internal_ceiling_and_no_argument_changes_it(self):
        for n, (op, ceiling) in enumerate((("start", 480), ("restart", 60), ("stop", 480))):
            self.use(op=op, receipt_id=f"{n + 1:032x}")
            self.assertEqual(self.fake.call_args.args[2], ceiling, op)
        with self.assertRaises(mcp.ToolError):
            self.use(timeout=999)
        self.assertEqual(self.fake.call_count, 3)

    def test_a_mutation_that_times_out_stays_pending_and_is_never_rerun(self):
        self.fake.side_effect = link.StewardLinkError("timeout", "the switchboard gave no answer within 60 s; the operation may still be running")
        with self.assertRaisesRegex(mcp.ToolError, f"timeout: .*within 60 s.*receipt_id {RID}.*do not rerun"):
            self.use(receipt_id=RID)
        self.fake.side_effect = None
        with self.assertRaisesRegex(mcp.ToolError, "no outcome"):
            self.use(receipt_id=RID)
        self.assertEqual((self.fake.call_count, self.outcomes()), (1, []))
        self.assertIn("failed: timeout", [s["meta"]["outcome"] for s in self.summaries()])

    def reply_stop(self, result):
        self.reply = lambda b: (200, {"op": b["op"], "room": b["room"], "receipt_id": b["receipt_id"], "reason": b["reason"], "boot_id_before": "b0",
                                      "op_id": None, "result": result})

    def test_a_stop_sends_the_exact_body_with_the_stop_ceiling_takes_no_other_field_and_records_ok(self):
        """P46-23 (orch#375): the Steward's stop is the cockpit's own stop; a 200 that proves it is recorded ok with no op id."""
        out = self.use(op="stop", receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "stop", "room": "alpha", "receipt_id": RID, "reason": "stuck"}, link.ROOM_PATH, 480))
        self.assertEqual((out["receipt_id"], out["answer"]["result"]["stopped"], out["answer"]["result"]["proof"]), (RID, True, "six checks passed"))
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"op_id": None, "before": "b0"}))
        for extra in ({"hidden": True}, {"force": True}, {"op_id": OP}):
            with self.subTest(extra=extra), self.assertRaises(mcp.ToolError):
                self.use(op="stop", receipt_id="1" * 32, **extra)
        self.assertEqual(self.fake.call_count, 1)

    def test_a_stop_reply_that_does_not_carry_the_proof_for_this_room_stays_unknown_and_pending(self):
        """The 0.4 signature: a 2xx without the six-check proof is not a stop. Each bad shape is unknown, and its receipt is never replayed."""
        room = {"id": "alpha"}
        bad = ({}, {"room": room}, {"room": room, "stopped": True}, {"room": room, "stopped": True, "proof": ""},
               {"room": room, "stopped": True, "proof": 5}, {"room": room, "stopped": False, "proof": "a listener answers"},
               {"room": room, "stopped": "yes", "proof": "six checks passed"}, {"room": {"id": "beta"}, "stopped": True, "proof": "six checks passed"})
        for n, result in enumerate(bad):
            rid = f"{n + 40:032x}"
            self.reply_stop(result)
            with self.subTest(result=result), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*read rooms.*never replayed.*do not rerun"):
                self.use(op="stop", receipt_id=rid)
            with self.assertRaisesRegex(mcp.ToolError, "no outcome"):
                self.use(op="stop", receipt_id=rid)
        self.assertEqual((self.fake.call_count, self.outcomes()), (len(bad), []))

    def test_a_refused_stop_is_recorded_refused_with_the_routes_words_and_replays_without_sending(self):
        said = "room alpha was told to stop but is not proved stopped (a listener answers); check the room, Start re-enables it"
        self.reply = lambda b: (409, {"error": said})
        with self.assertRaisesRegex(mcp.ToolError, f"stop of alpha refused \\(409\\): room alpha was told to stop.*receipt_id {RID}"):
            self.use(op="stop", receipt_id=RID)
        self.assertEqual(self.outcomes()[-1]["outcome"], "refused")
        replay = self.use(op="stop", receipt_id=RID)
        self.assertEqual((replay["replayed"], replay["outcome"], self.fake.call_count), (True, "refused", 1))

    def test_a_pending_stop_is_settled_by_reading_rooms_for_the_fresh_proof_never_by_status_or_a_replay(self):
        """revw 1040593/1040604: status carries no stopped proof, so the instruction names the rooms tool's stopped and stopped_why, says they settle
        the room's current state only, and keeps the receipt pending."""
        self.fake.side_effect = link.StewardLinkError("timeout", "the switchboard gave no answer within 480 s; the operation may still be running")
        with self.assertRaisesRegex(mcp.ToolError, f"timeout: .*receipt_id {RID}.*read rooms.*stopped true.*stopped_why.*current state only.*never replayed.*do not rerun") as caught:
            self.use(op="stop", receipt_id=RID)
        self.assertNotIn("read status", str(caught.exception))
        self.fake.side_effect = None
        with self.assertRaisesRegex(mcp.ToolError, "no outcome.*read rooms.*stopped_why.*never replayed"):
            self.use(op="stop", receipt_id=RID)
        self.assertEqual((self.fake.call_count, self.outcomes()), (1, []))
        self.assertEqual(mcp._reconcile("restart"), "read status")      # the other ops keep their instruction

    def test_the_tool_description_and_enum_name_the_stop_op_and_count_the_four_reads(self):
        """P46-23 and MCP F3 (qc_a 1040468): stop is in the enum and described with its proof and its reconcile; four reads take no room."""
        spec = self.room.TOOLS["room_lifecycle"]
        self.assertIn("stop", spec["properties"]["op"]["enum"])
        text = spec["description"]
        for part in ("start, stop or restart a registered room", "A stop (reason, receipt_id)", "stopped true", "six-check proof", "stopped_why",
                     "Four reads take no room and no receipt", "creates ({}) answers the newest 20 creates"):
            self.assertIn(part, text)
        self.assertNotIn("Three reads", text)

    def test_an_op_the_tool_does_not_have_is_refused_in_words_that_list_stop_and_nothing_is_sent(self):
        with self.assertRaisesRegex(mcp.ToolError, "op is start, restart, stop, hide"):
            self.use(op="reboot", receipt_id=RID)
        self.assertEqual((self.fake.call_count, self.outcomes()), (0, []))

    def test_a_status_refusal_keeps_the_routes_own_words_and_a_5xx_is_unknown(self):
        self.reply = lambda b: (404, {"error": "unknown room ghost"})
        with self.assertRaisesRegex(mcp.ToolError, "status of ghost refused \\(404\\): unknown room ghost") as caught:
            self.room.call("oc", "room_lifecycle", {"room": "ghost", "op": "status"})
        self.assertNotIn("echo", str(caught.exception))
        self.reply = lambda b: (503, {"error": "the room registry will not read"})
        with self.assertRaisesRegex(mcp.ToolError, "answered 503, so the result is unknown: the room registry"):
            self.room.call("oc", "room_lifecycle", {"room": "alpha", "op": "status"})

    def test_the_steward_as_a_target_is_refused_in_words_that_say_so(self):
        with self.assertRaisesRegex(mcp.ToolError, "the Steward is never a target"):
            self.use(room="steward")
        self.fake.assert_not_called()

    def test_a_status_without_its_echo_is_unknown(self):
        for body in ({}, {"op": "status", "room": "beta"}, {"op": "status", "room": "alpha", "completion": "great"}):
            self.reply = lambda b, x=body: (200, x)
            with self.subTest(body=body), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.room.call("oc", "room_lifecycle", {"room": "alpha", "op": "status"})


    # P46-13: the Steward's discard op and the create_status read after it (orch 1013505, revw PLAN YES 1013664)

    def test_a_discard_names_a_create_not_a_room_sends_the_exact_body_and_records_it_and_its_replay_names_the_create(self):
        out = self.discard(receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "discard", "receipt_id": RID, "reason": "stuck create", "create_id": CID}, link.ROOM_PATH, 180))
        self.assertEqual((out["room"], out["create_id"], out["discard_outcome"]), ("proj", CID, "discarded"))
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"discarded": CID}))
        replay = self.discard(receipt_id=RID)
        self.assertEqual((replay["replayed"], replay["create_id"], self.fake.call_count), (True, CID, 1))

    def test_a_discard_with_no_room_registered_answers_a_null_room_and_still_records_ok(self):
        self.reply = lambda b: (200, self.discarded(b, result=self.receipt(b["create_id"], room_id=None, kept=[])))
        out = self.discard(receipt_id=RID)
        self.assertEqual((out["room"], out["discard_outcome"], self.outcomes()[-1]["outcome"]), ("registry", "discarded", "ok"))

    def test_a_discard_takes_exactly_create_id_with_no_room_and_checks_it_before_any_call(self):
        for args in ({"room": "alpha"}, {"create_id": "abc"}, {"create_id": CID.upper()}, {"create_id": 5}, {"create_id": None}, {"hidden": True},
                     {"force": True}, {"reason": ""}, {"receipt_id": "short"}, {"op_id": OP}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.discard(**args)
        with self.assertRaises(mcp.ToolError):      # no create_id at all
            self.room.call("oc", "room_lifecycle", {"op": "discard", "reason": "stuck create"})
        self.fake.assert_not_called()
        self.assertEqual(self.outcomes(), [])

    def test_the_digest_covers_the_create_so_one_receipt_never_discards_two_creates(self):
        self.discard(receipt_id=RID)
        with self.assertRaisesRegex(mcp.ToolError, "different action"):
            self.discard(receipt_id=RID, create_id=OP)

    def test_a_final_partial_or_interrupted_discard_is_a_partial_receipt_naming_the_owner_and_next_step_with_no_repeat_promise(self):
        for n, word in enumerate(("discarded_partial", "discarded_interrupted")):
            residual = {"what": "credential: NOT revoked: disk", "owner": "Stew", "next": "revoke both copies: creds.revoke_room('proj', <room home>)"}
            self.reply = lambda b, word=word, residual=residual: (200, self.discarded(b, result=self.receipt(b["create_id"], outcome=word, state=word[10:],
                                                                                                            residuals=[residual])))
            rid = f"{n + 1:032x}"
            out = self.discard(receipt_id=rid)
            self.assertEqual((out["outcome"], out["create_id"], out["discard_outcome"]), ("partial", CID, word))
            self.assertTrue(out["detail"].startswith(f"create {CID} {word}; Stew: revoke both copies"), out["detail"])
            self.assertNotIn("repeat", out["detail"])
            self.assertEqual(self.outcomes()[-1]["outcome"], "partial")
            replay = self.discard(receipt_id=rid)      # the receipt is final: the replay answers it, and nothing is sent again
            self.assertEqual((replay["replayed"], replay["outcome"], replay["detail"]), (True, "partial", out["detail"]))
        self.assertEqual(self.fake.call_count, 2)

    def test_a_discard_reply_that_does_not_echo_the_request_or_is_malformed_stays_unknown_and_names_create_status(self):
        residual = {"what": "w", "owner": "o", "next": "n"}
        cases = ({"create_id": OP}, {"op": "create"}, {"create_id": None}, {"boot_id_before": "b0"}, {"op_id": OP}, {"receipt_id": OP},
                 {"result": self.receipt(OP)}, {"result": self.receipt(CID, outcome="discarding")}, {"result": self.receipt(CID, outcome="great")},
                 {"result": self.receipt(CID, room_id=5)}, {"result": self.receipt(CID, residuals="none")}, {"result": self.receipt(CID, kept=[3])},
                 {"result": self.receipt(CID, residuals=[{"what": "w", "owner": "o"}])}, {"result": self.receipt(CID, residuals=[{**residual, "next": 5}])},
                 {"result": self.receipt(CID, residuals=[residual])},                                     # discarded, yet something is left
                 {"result": self.receipt(CID, outcome="discarded_partial")},                              # partial, yet nothing is left
                 {"result": self.receipt(CID, outcome="discarded_interrupted", residuals=[])}, {"result": []},
                 {"result": self.receipt(CID, undone=None)}, {"result": self.receipt(CID, undone="unregistered")}, {"result": self.receipt(CID, undone={})},      # revw 1014158
                 {"result": self.receipt(CID, undone={"room": 5})},
                 {"result": {k: v for k, v in self.receipt(CID).items() if k != "undone"}})
        for n, over in enumerate(cases):
            self.reply = lambda b, over=over: (200, {k: v for k, v in self.discarded(b, **over).items()})
            with self.subTest(over=over), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*create_status.*do not rerun"):
                self.discard(receipt_id=f"{n + 100:032x}")
        self.reply = lambda b: (200, {k: v for k, v in self.discarded(b).items() if k != "boot_id_before"})
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
            self.discard(receipt_id="3" * 32)
        self.assertEqual(self.outcomes(), [])

    def test_a_pending_discard_is_never_rerun_on_the_same_receipt(self):
        self.reply = lambda b: (200, {})
        with self.assertRaises(mcp.ToolError):
            self.discard(receipt_id=RID)
        self.reply = None
        with self.assertRaisesRegex(mcp.ToolError, "no outcome.*create_status.*do not rerun"):
            self.discard(receipt_id=RID)
        self.assertEqual(self.fake.call_count, 1)

    def test_a_409_refusal_to_repeat_is_recorded_refused_and_a_new_receipt_re_enters_while_the_same_one_does_not(self):
        said = f"the discard may have undone part of this create and stopped: boom. The flag and receipt are kept; repeat Discard to finish (create {CID})"
        self.reply = lambda b: (409, {"error": said, "create_id": CID})
        with self.assertRaisesRegex(mcp.ToolError, f"discard of registry refused \\(409\\): the discard may have undone part.*repeat Discard to finish.*receipt_id {RID}"):
            self.discard(receipt_id=RID)
        self.assertEqual(self.outcomes()[-1]["outcome"], "refused")
        replay = self.discard(receipt_id=RID)      # the same receipt answers the first outcome and sends nothing
        self.assertEqual((replay["replayed"], replay["outcome"], self.fake.call_count), (True, "refused", 1))
        self.reply = None
        out = self.discard(receipt_id=OP)           # a NEW receipt re-enters the core
        self.assertEqual((self.fake.call_count, out["discard_outcome"], out["create_id"]), (2, "discarded", CID))

    def test_every_route_op_has_its_own_ceiling_and_the_tool_takes_the_three_new_ops(self):
        from room import switchboard_steward
        self.assertEqual(set(switchboard_steward.OPS), set(link.LIFECYCLE_TIMEOUT_S))
        self.assertTrue({"discard", "resume", "create_status", "gh_account", "accounts", "creates"} <= set(switchboard_steward.OPS))
        self.assertEqual(mcp.NO_ROOM_OPS, ("create", "discard", "resume"))

    # P46-17: the Steward's resume op (orch#366, revw PLAN YES 1019098)

    def test_a_resume_names_a_create_not_a_room_sends_the_exact_body_with_no_adopt_and_records_it_and_its_replay_names_the_create(self):
        out = self.resume(receipt_id=RID)
        [call] = self.fake.call_args_list
        self.assertEqual(call.args, ({"op": "resume", "receipt_id": RID, "reason": "retry seats", "create_id": CID}, link.ROOM_PATH, 120))
        self.assertEqual((out["room"], out["create_id"], out["create_outcome"]), ("proj", CID, "waiting"))
        [rec] = self.outcomes()
        self.assertEqual((rec["outcome"], json.loads(rec["detail"])), ("ok", {"resumed": CID, "create_outcome": "waiting"}))
        replay = self.resume(receipt_id=RID)
        self.assertEqual((replay["replayed"], replay["create_id"], self.fake.call_count), (True, CID, 1))

    def test_a_resume_with_no_room_on_the_record_answers_the_registry_target(self):
        self.reply = lambda b: (200, self.resumed(b, result=self.view(b["create_id"], room_id=None)))
        self.assertEqual(self.resume(receipt_id=RID)["room"], "registry")

    def test_a_resume_takes_exactly_create_id_refuses_adopt_by_name_and_checks_it_before_any_call(self):
        for args in ({"room": "alpha"}, {"adopt": True}, {"adopt": False}, {"create_id": "abc"}, {"create_id": CID.upper()}, {"create_id": 5}, {"create_id": None},
                     {"hidden": True}, {"reason": ""}, {"receipt_id": "short"}, {"op_id": OP}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.resume(**args)
        with self.assertRaisesRegex(mcp.ToolError, "adopt"):
            self.resume(adopt=True)
        with self.assertRaises(mcp.ToolError):      # no create_id at all
            self.room.call("oc", "room_lifecycle", {"op": "resume", "reason": "retry seats"})
        self.fake.assert_not_called()
        self.assertEqual(self.outcomes(), [])

    def test_the_resume_digest_covers_the_create_and_the_op_so_one_receipt_never_acts_twice_on_different_work(self):
        self.resume(receipt_id=RID)
        with self.assertRaisesRegex(mcp.ToolError, "different action"):
            self.resume(receipt_id=RID, create_id=OP)
        with self.assertRaisesRegex(mcp.ToolError, "different action"):
            self.discard(receipt_id=RID)

    def test_a_resume_whose_flow_still_reads_failed_is_a_partial_receipt_naming_the_failed_step_and_its_replay_acts_no_more(self):
        view = self.view(CID, outcome="failed", steps=[{"step": "check", "state": "done"}, {"step": "seats", "state": "failed", "reason": "seat engi1 did not start"}])
        self.reply = lambda b: (200, self.resumed(b, result=view))
        out = self.resume(receipt_id=RID)
        self.assertEqual((out["outcome"], out["create_id"], out["create_outcome"]), ("partial", CID, "failed"))
        self.assertEqual(out["detail"], f"create {CID} resumed; seats failed: seat engi1 did not start")
        self.assertEqual(self.outcomes()[-1]["outcome"], "partial")
        replay = self.resume(receipt_id=RID)
        self.assertEqual((replay["replayed"], replay["outcome"], replay["detail"], self.fake.call_count), (True, "partial", out["detail"], 1))

    def test_a_failed_resumes_reason_is_masked_before_it_is_kept_and_the_create_id_beside_it_survives(self):
        """Fable F3 (qc_a 1020344): the failing call's own text may carry a credentialed URL or a token; the receipt's detail is a persisted log event."""
        reason = "git push https://octo:s3cretpw@github.com/octo/proj.git failed; Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789ABCD"
        view = self.view(CID, outcome="failed", steps=[{"step": "check", "state": "done"}, {"step": "git", "state": "failed", "reason": reason}])
        self.reply = lambda b: (200, self.resumed(b, result=view))
        out = self.resume(receipt_id=RID)
        self.assertEqual((out["outcome"], out["create_id"]), ("partial", CID))
        self.assertTrue(out["detail"].startswith(f"create {CID} resumed; git failed: git push https://octo:[redacted]@github.com"), out["detail"])
        for secret in ("s3cretpw", "abcdefghijklmnopqrstuvwxyz0123456789ABCD"):
            self.assertNotIn(secret, out["detail"])
            self.assertNotIn(secret, json.dumps(self.outcomes()))
        self.assertLessEqual(len(out["detail"]), 200)

    def test_a_resume_reply_that_does_not_echo_the_request_or_is_not_this_creates_flow_view_stays_unknown_and_names_create_status(self):
        """revw 1019098: a retained Discard receipt is not a Resume's answer, and a bad or foreign view never reads as a value."""
        cases = ({"create_id": OP}, {"op": "create"}, {"create_id": None}, {"boot_id_before": "b0"}, {"op_id": OP}, {"receipt_id": OP},
                 {"result": self.view(OP)}, {"result": self.receipt(CID)}, {"result": self.view(CID, outcome="discarded")}, {"result": self.view(CID, outcome="great")},
                 {"result": self.view(CID, steps="none")}, {"result": self.view(CID, steps=["check"])}, {"result": self.view(CID, room_id=5)},
                 {"result": {k: v for k, v in self.view(CID).items() if k != "steps"}}, {"result": []},
                 {"result": {k: v for k, v in self.view(CID).items() if k != "room_id"}},      # Fable F1: an absent room_id is not a null one
                 {"result": self.view(CID, discarding=True)})      # Fable F2: a Discard began between the route's check and the run; nothing was resumed
        for n, over in enumerate(cases):
            self.reply = lambda b, over=over: (200, self.resumed(b, **over))
            with self.subTest(over=over), self.assertRaisesRegex(mcp.ToolError, "without the expected echo.*create_status.*do not rerun"):
                self.resume(receipt_id=f"{n + 100:032x}")
        self.reply = lambda b: (200, {k: v for k, v in self.resumed(b).items() if k != "boot_id_before"})
        with self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
            self.resume(receipt_id="3" * 32)
        self.assertEqual(self.outcomes(), [])

    def test_a_pending_resume_is_never_rerun_on_the_same_receipt_and_a_409_is_recorded_refused(self):
        self.reply = lambda b: (200, {})
        with self.assertRaises(mcp.ToolError):
            self.resume(receipt_id=RID)
        self.reply = None
        with self.assertRaisesRegex(mcp.ToolError, "no outcome.*create_status.*do not rerun"):
            self.resume(receipt_id=RID)
        self.assertEqual(self.fake.call_count, 1)
        said = f"create {CID} is being discarded; repeat Discard to finish it"
        self.reply = lambda b: (409, {"error": said, "create_id": CID})
        with self.assertRaisesRegex(mcp.ToolError, f"resume of registry refused \\(409\\): create {CID} is being discarded"):
            self.resume(receipt_id=OP)
        self.assertEqual(self.outcomes()[-1]["outcome"], "refused")

    def test_create_status_after_a_discard_answers_the_retained_receipt_and_a_flagged_create_carries_its_receipt(self):
        read = {"op": "create_status", "create_id": CID}
        self.reply = lambda b: (200, {**read, "result": self.receipt(CID)})
        self.assertEqual(self.room.call("oc", "room_lifecycle", read)["result"]["outcome"], "discarded")      # the record is gone: the receipt answers
        pending = self.receipt(CID, outcome="discarding", state="pending", room_id=None, kept=[])
        self.reply = lambda b: (200, {**read, "result": self.view(CID, discard=pending)})                  # a discard stopped part-way: the flow view plus its receipt
        self.assertEqual(self.room.call("oc", "room_lifecycle", read)["result"]["discard"]["outcome"], "discarding")
        self.reply = lambda b: (200, {**read, "result": self.view(CID, outcome="failed", discard=self.receipt(CID, outcome="discarded_partial",
                                                                                                         residuals=[{"what": "w", "owner": "o", "next": "n"}]))})
        self.room.call("oc", "room_lifecycle", read)

    def test_a_create_status_answer_that_mixes_or_misnames_the_shapes_stays_unknown(self):
        read = {"op": "create_status", "create_id": CID}
        residual = {"what": "w", "owner": "o", "next": "n"}
        bad = (self.receipt(OP), self.receipt(CID, outcome="discarded", residuals=[residual]), self.receipt(CID, outcome="discarded_partial"),
               self.receipt(CID, outcome="great"), self.receipt(CID, residuals=[{"what": "w"}]), self.receipt(CID, kept=[1]),
               self.view(CID, outcome="discarded"), self.view(CID, discard="x"), self.view(CID, discard=self.receipt(OP)),
               self.view(CID, discard=self.receipt(CID, outcome="great")), self.view(CID, discard=self.receipt(CID, residuals=[residual])),
               self.receipt(CID, undone=None), self.receipt(CID, undone={"room": 5}), self.view(CID, discard=self.receipt(CID, undone={})))      # a final receipt needs its undone
        for n, result in enumerate(bad):
            self.reply = lambda b, result=result: (200, {**read, "result": result})
            with self.subTest(n=n), self.assertRaisesRegex(mcp.ToolError, "without the expected echo"):
                self.room.call("oc", "room_lifecycle", read)


if __name__ == "__main__":
    unittest.main()
