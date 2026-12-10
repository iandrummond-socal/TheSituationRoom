"""mcp.py review 7ca8ae0a, one test per finding (F1-F6).

    python -m unittest discover -s room/tests -t .
"""
import unittest

from room import config, mcp
from room.tests.test_mcp import Base


class Review(Base):
    def setUp(self):
        super().setUp()
        saved = config.BRIDGE_ENABLED
        config.BRIDGE_ENABLED = True      # these tests are about the answer, not the relay: the bridge's default is the machine's
        self.addCleanup(setattr, config, "BRIDGE_ENABLED", saved)

    def refused(self, name, args, chair="c1", word=""):
        r = self.call(name, args, chair=chair)
        self.assertTrue(r["isError"], (name, args))
        text = r["content"][0]["text"]
        self.assertTrue(text.startswith("ERROR:"), text)
        self.assertIn(word, text)
        return text

    def test_F1_one_chair_pattern_and_the_cap_holds_for_recipients(self):
        self.refused("say", {"to": "c" * 33, "body": "x"}, word="not an address")
        self.assertFalse(self.call("say", {"to": "c" * 32, "body": "x"})["isError"])

    def test_F2_kind_enum_and_check_are_one_constant(self):
        schema = mcp.Room.TOOLS["say"]["properties"]["kind"]["enum"]
        self.assertEqual(tuple(schema), mcp.SAY_KINDS)
        self.refused("say", {"to": "oc", "body": "x", "kind": "order"}, word="kind")

    def test_F3_a_role_that_reaches_nobody_is_refused_by_name_and_nothing_is_recorded(self):
        # The test config holds no roles, so every role reaches nobody; an unknown one is not a role at all.
        for tool, args, word in (("say", {"to": "@OC", "body": "x"}, "no chair holds OC"),
                                 ("ask", {"to": ["oc", "@DESK"], "items": ["D1: y?"]}, "no chair holds DESK"),
                                 ("say", {"to": "@PM", "body": "x"}, "@PM is not a role")):
            self.refused(tool, args, word=word)
        self.assertEqual(self.log.since(0), [])

    def test_F4_first_answer_closes_and_a_second_is_refused(self):
        ask = self.call("ask", {"to": "oc", "items": ["D1: allow?"]})["structuredContent"]
        self.assertFalse(self.call("answer", {"ref": ask["id"], "disposition": "approve"}, chair="oc")["isError"])
        text = self.refused("answer", {"ref": ask["id"], "disposition": "deny"}, chair="oc", word="already answered by oc at ")
        self.assertRegex(text, r"already answered by oc at \d\d:\d\d \(room:\d+, approve\)")
        self.assertEqual([e["kind"] for e in self.log.since(0)], ["ask", "answer"])   # the deny was never recorded

    def test_F5_wrong_types_are_the_documented_refusal_not_a_transport_error(self):
        self.refused("say", {"to": "oc", "body": "x", "refs": "room:1"}, word="refs")
        self.refused("say", {"to": "oc", "body": "x", "refs": [1]}, word="refs")
        self.refused("ask", {"to": "oc", "items": ["D1: y?"], "refs": {"a": 1}}, word="refs")
        for key, val in (("from", 5), ("kind", ["say"]), ("q", 3)):
            self.refused("log", {key: val}, word=key)
        ask = self.call("ask", {"to": "oc", "items": ["D1: y?"]})["structuredContent"]
        self.refused("answer", {"ref": ask["id"], "disposition": "done", "body": 7}, chair="oc", word="body")

    def test_F6_a_non_ascii_token_is_false_not_an_exception(self):
        self.chairs.mint("c1")
        self.assertFalse(self.chairs.verify("c1", "t\u00f6ken"))
        self.assertFalse(self.chairs.verify("c1", None))
        self.assertFalse(self.chairs.verify(None, "x"))
        self.assertTrue(self.chairs.verify("c1", self.chairs.mint("c1")))


if __name__ == "__main__":
    unittest.main()
