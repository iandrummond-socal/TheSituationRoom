"""P49-14: the payload canon the install ships carries no owner-specific text, and the Steward card is pinned to the files it summarizes.

    python -m unittest room.tests.test_payload_canon_neutral

Reads the six shipped payload files (five canon files and the room SOP card) in this checkout and nothing else; no process, no network. The patterns are spelled with one
character in a class (`[J]ake`) so this file does not match its own list when the release scrub greps the tree.
"""
import hashlib
import pathlib
import re
import unittest

from room import service

ROOT = pathlib.Path(__file__).resolve().parents[2]
FILES = ("canon/steward/Steward_Charter.md", "canon/steward/The_Steward.md", "canon/anchors/steward/Anchor_Card.md",
         "canon/project/New_Room_Checklist.md", "canon/project/Delete_Broker_SOP.md", "room/sop.md")
CARD = "canon/anchors/steward/Anchor_Card.md"
PINNED = {"Steward_Charter.md": "canon/steward/Steward_Charter.md", "The_Steward.md": "canon/steward/The_Steward.md"}

# What an owner's own history looks like inside shipped canon: his name, room and arc ids, ledger ids, his machine, his room and seat names.
OWNER = {
    "a name": r"[J]ake|[j]akeb|[B]otticello",
    "a room id": r"room:\d",
    "an oc note id": r"oc#\d",
    "a ledger id": r"P\d{2,3}-\d",
    "a machine path": r"[A-Z]:[\\/]+(Users|projects)[\\/]|claude-[M]CP|[T]SaR-room",
    "an owner room or seat name": r"[j]erbs|[P]yris|[R]ingwood|desk_cx|[q]c_a|\bengi\d",
}


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class Neutral(unittest.TestCase):
    def test_the_instrument_finds_each_kind_of_owner_text_where_it_is_planted(self):
        planted = {"a name": "ask Jake first", "a room id": "see room:12", "an oc note id": "oc#9", "a ledger id": "per P49-14",
                   "a machine path": r"C:\Users\sample", "an owner room or seat name": "the qc_a seat"}
        self.assertEqual(set(planted), set(OWNER))
        for kind, text in planted.items():
            with self.subTest(kind=kind):
                self.assertRegex(text, OWNER[kind])

    def test_the_six_payload_files_name_no_owner_text(self):
        for name in FILES:
            text = read(name)
            for kind, pattern in OWNER.items():
                with self.subTest(file=name, kind=kind):
                    self.assertEqual([line for line in text.splitlines() if re.search(pattern, line)], [])

    def test_the_hosts_required_charter_and_spec_ship_and_are_not_empty(self):
        for name in service.REQUIRED:
            with self.subTest(file=name):
                self.assertGreater(len((ROOT / "canon" / "steward" / name).read_bytes()), 1000)

    def test_the_card_is_pinned_to_the_final_bytes_of_the_files_it_summarizes(self):
        front = read(CARD).split("---", 2)[1]
        pins = dict(re.findall(r"^  (\S+\.md): (\S+)\s*$", front, re.M))
        self.assertEqual(set(pins), set(PINNED))
        for name, rel in PINNED.items():
            with self.subTest(source=name):
                self.assertRegex(pins[name], r"^[0-9a-f]{64}$")
                # The card was pinned from a CRLF checkout; git hands this one LF, so hash the file in the pinned form.
                data = (ROOT / rel).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                self.assertEqual(pins[name], hashlib.sha256(data).hexdigest())

    def test_a_card_that_carries_no_review_pass_says_it_is_unreviewed(self):
        review = re.search(r"^review: (.*)$", read(CARD), re.M).group(1)
        self.assertTrue(review.startswith("PASS ") or review.startswith("unreviewed"), review)


class Preserved(unittest.TestCase):
    """Content REV and the owner of the canon asked to keep, pinned so a later edit cannot drop it silently."""

    def test_codex_is_called_the_primary_only_inside_the_full_mode_label(self):
        for name in FILES[:3]:
            text = re.sub(r"\s+", " ", read(name))
            for found in re.finditer(r"Codex is the primary", text):
                with self.subTest(file=name, at=found.start()):
                    self.assertIn("full mode", text[max(0, found.start() - 400):found.end() + 80].lower())

    def test_the_flagged_deny_exception_is_in_the_charter_the_spec_and_the_card(self):
        for name in FILES[:3]:
            with self.subTest(file=name):
                self.assertIn("completed deny", re.sub(r"\s+", " ", read(name)))


if __name__ == "__main__":
    unittest.main()
