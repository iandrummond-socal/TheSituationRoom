"""G79 roots consumer, Phase A (room/roots_census.py): a verdict for every registered room, MATCH only on exact agreement, N of M counted."""
import os
import unittest
from unittest import mock

from room import roots_census as rc

BOOT, REF = "22dbbbf1c80c", "a" * 40
ROOMS = "C:\\rooms" if os.name == "nt" else os.path.realpath("/tmp/rooms")


def entry(room_id):
    return {"id": room_id, "room_home": os.path.join(ROOMS, room_id)}


def roots(name, **over):
    home = os.path.join(ROOMS, name)
    return dict({"room_id": name, "boot_id": BOOT, "code_ref": REF, "home": home, "chairs": os.path.join(home, "chairs"), "state": os.path.join(home, "state")}, **over)


def row(room_id, **over):
    return dict({"id": room_id, "state": "up", "linked": True, "boot_id": BOOT, "code_ref": REF}, **over)


def answer(name, **over):
    return {"receipt": {"id": "1" * 32, "logged": True}, "data": {"roots": roots(name, **over)}}


class Census(unittest.TestCase):
    ENTRIES = {name: entry(name) for name in ("alpha", "beta", "gamma")}

    def run_census(self, rows, answers):
        return rc.census(self.ENTRIES, rows, answers)

    def by_id(self, out):
        return {r["id"]: r for r in out["rooms"]}

    def test_every_room_agreeing_on_all_six_fields_matches_with_the_count(self):
        out = self.run_census([row(n) for n in self.ENTRIES], {n: answer(n) for n in self.ENTRIES})
        self.assertEqual((out["total"], out["match"], out["unknown"]), (3, 3, 0))
        self.assertEqual([r["verdict"] for r in out["rooms"]], ["MATCH"] * 3)

    def test_an_omitted_room_is_counted_unknown_never_dropped(self):
        out = self.run_census([row("alpha"), row("beta")], {"alpha": answer("alpha"), "beta": answer("beta")})     # gamma has no row, no answer
        self.assertEqual((out["total"], out["match"], out["unknown"]), (3, 2, 1))
        self.assertEqual(self.by_id(out)["gamma"], {"id": "gamma", "verdict": "UNKNOWN", "why": "the room has no Steward row"})

    def test_a_room_that_is_not_up_or_not_linked_or_unanswered_is_unknown_with_its_cause(self):
        cases = {"alpha": (row("alpha", state="stopped"), answer("alpha"), "the room is not up"),
                 "beta": (row("beta", linked=False), answer("beta"), "the room is not linked"),
                 "gamma": (row("gamma"), None, "no state answer")}
        out = self.run_census([c[0] for c in cases.values()], {n: c[1] for n, c in cases.items()})
        for name, (_, _, why) in cases.items():
            with self.subTest(room=name):
                self.assertEqual((self.by_id(out)[name]["verdict"], self.by_id(out)[name]["why"]), ("UNKNOWN", why))
        self.assertEqual((out["match"], out["unknown"]), (0, 3))

    def test_each_disagreement_on_one_field_is_unknown_and_names_only_the_field(self):
        for field, wrong in (("room_id", "beta"), ("boot_id", "ffffffffffff"), ("code_ref", "b" * 40), ("home", "D:\\elsewhere"),
                             ("chairs", "D:\\elsewhere\\chairs"), ("state", "D:\\elsewhere\\state")):
            with self.subTest(field=field):
                out = self.run_census([row(n) for n in self.ENTRIES], {**{n: answer(n) for n in self.ENTRIES}, "alpha": answer("alpha", **{field: wrong})})
                got = self.by_id(out)["alpha"]
                self.assertEqual((got["verdict"], got["why"]), ("UNKNOWN", f"roots.{field} does not match"))
                self.assertNotIn(wrong, got["why"])
                self.assertEqual((out["match"], out["unknown"]), (2, 1))

    def test_a_stale_boot_or_other_code_ref_on_the_row_is_unknown(self):
        out = self.run_census([row("alpha", boot_id="ffffffffffff"), row("beta", code_ref="b" * 40), row("gamma", boot_id=None)],
                              {n: answer(n) for n in self.ENTRIES})
        self.assertEqual({r["id"]: r["why"] for r in out["rooms"]},
                         {"alpha": "roots.boot_id does not match", "beta": "roots.code_ref does not match",
                          "gamma": "the expected boot_id is not known"})

    def test_malformed_answers_entries_and_a_raising_judge_are_unknown_and_counted(self):
        entries = dict(self.ENTRIES, delta={"id": "delta"}, eps=None)
        answers = {"alpha": {"data": {"roots": {"unknown": "this daemon reports no roots"}}}, "beta": {"data": "x"}, "gamma": [],
                   "delta": answer("delta"), "eps": answer("eps")}
        out = rc.census(entries, [row(n) for n in entries], answers)
        self.assertEqual((out["total"], out["match"], out["unknown"]), (5, 0, 5))
        self.assertEqual(self.by_id(out)["alpha"]["why"], "the daemon reported no roots")
        self.assertEqual(self.by_id(out)["beta"]["why"], "no state answer")
        self.assertEqual(self.by_id(out)["delta"]["why"], "the registry entry is malformed")
        self.assertEqual(self.by_id(out)["eps"]["why"], "the registry entry is malformed")
        self.assertEqual(rc.census(self.ENTRIES, [row("alpha")], None)["total"], 3)           # no answers at all: still three verdicts

    def test_a_room_whose_judgement_raises_is_named_unknown(self):
        with mock.patch.object(rc, "judge", side_effect=RuntimeError("boom")):
            out = rc.census(self.ENTRIES, [row(n) for n in self.ENTRIES], {})
        self.assertEqual({r["why"] for r in out["rooms"]}, {"the verdict failed (RuntimeError)"})
        self.assertEqual((out["total"], out["match"]), (3, 0))


if __name__ == "__main__":
    unittest.main()
