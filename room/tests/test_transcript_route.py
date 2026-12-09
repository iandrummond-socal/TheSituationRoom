"""The transcript route's two vendor facts: a session id is matched without regard to case, and an OpenCode seat has
no transcript file to be missing.

    python -m unittest room.tests.test_transcript_route

The handler's own methods are borrowed unbound and the few collaborators are stubs, so nothing listens and no room boots.
"""
import types
import unittest

from room import server


class Fake:
    """The two handler methods under test, with the roster they read."""
    _resolve_chair = server.Handler._resolve_chair
    _transcript = server.Handler._transcript

    def __init__(self, rows):
        self.server = types.SimpleNamespace(store=types.SimpleNamespace(roster=rows), adapters={}, room=None)
        self.sent = None

    def _int(self, q, key, default, lo=0, hi=None):
        return default

    def _send(self, code, payload):
        self.sent = (code, payload)
        return payload


ROWS = [
    {"chair": "orch", "instance": "orch", "vendor": "opencode", "session_id": "ses_da4198076ffe66ByjyZCa5hIGo",
     "origin": "room", "arc": "HARNESS_tsar"},
    {"chair": "vali", "instance": "vali", "vendor": "claude", "session_id": "00866937-a1e7-45a8-b2d5-04e34ca5a392",
     "origin": "room", "arc": "HARNESS_tsar"},
]


class TheLookup(unittest.TestCase):
    def fake(self):
        return Fake(ROWS)

    def test_a_lower_cased_session_id_still_finds_its_chair(self):
        """The cockpit sent the id in lower case and an OpenCode id is base62: this was a live 404."""
        row = self.fake()._resolve_chair("ses_da4198076ffe66byjyzca5higo")
        self.assertEqual(row["chair"], "orch")

    def test_a_prefix_is_matched_without_case_too(self):
        self.assertEqual(self.fake()._resolve_chair("SES_DA4198")["chair"], "orch")

    def test_the_instance_still_resolves_and_an_unknown_key_still_refuses(self):
        self.assertEqual(self.fake()._resolve_chair("vali")["chair"], "vali")
        with self.assertRaises(server.RoomError) as caught:
            self.fake()._resolve_chair("ses_nope")
        self.assertEqual(caught.exception.status, 404)


class TheOpenCodeTranscript(unittest.TestCase):
    def test_it_answers_200_with_a_reason_instead_of_a_missing_file(self):
        fake = Fake(ROWS)
        out = fake._transcript("orch", {})
        code, payload = fake.sent
        self.assertEqual(code, 200)
        self.assertEqual(payload["lines"], [])
        self.assertIn("streams its conversation", payload["note"])
        self.assertEqual(out["session_id"], "ses_da4198076ffe66ByjyZCa5hIGo")

    def test_a_claude_chair_still_goes_to_its_transcript_path(self):
        """The branch is only for vendors with no file: a Claude row must reach the tailer, not the note."""
        fake = Fake(ROWS)
        with self.assertRaises(server.RoomError) as caught:
            fake._transcript("vali", {})
        self.assertIn("transcript not found", str(caught.exception))
