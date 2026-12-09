"""Canon reads under a symlinked ancestor, and the link that still has to be refused.

    python -m unittest room.tests.test_canon_links

macOS reaches every temporary folder through /var -> /private/var, so a whole-path written-vs-resolved comparison
reads the operating system's own ancestor as a link and refused every canon read under /tmp. room.canon._plain_under
checks from the canon root down instead: the OS's ancestors are not the room's business, a link inside the root is.
"""
import os
import pathlib
import tempfile
import unittest

from room import canon

def foundation(root):
    """A foundation with exactly the docs project_docs reads: the index and the sealed core files."""
    root = pathlib.Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / canon.PROJECT_INDEX).write_text("# index\n", encoding="utf-8")
    for name in canon.PROJECT_CORE:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# body\n", encoding="utf-8")
    return root


class TheAncestor(unittest.TestCase):
    def test_a_foundation_reached_through_a_link_still_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = foundation(pathlib.Path(tmp) / "real")
            link = pathlib.Path(tmp) / "link"
            os.symlink(real, link)
            docs = canon.project_docs(str(link))          # the old whole-path check refused this
        self.assertEqual(sorted(docs), sorted((canon.PROJECT_INDEX, *canon.PROJECT_CORE)))


class TheLink(unittest.TestCase):
    def test_a_link_inside_the_foundation_is_refused_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = foundation(pathlib.Path(tmp) / "real")
            victim = root / canon.PROJECT_CORE[0]
            os.symlink(victim, root / "Linked.md")
            (root / canon.PROJECT_INDEX).unlink()          # the index is read separately; the core walk sees the link
            with self.assertRaisesRegex(canon.CanonError, "link or reparse point"):
                canon.project_docs(str(root))


class TheRootItself(unittest.TestCase):
    def test_a_foundation_that_is_itself_a_link_is_read_through_its_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = foundation(pathlib.Path(tmp) / "real")
            link = pathlib.Path(tmp) / "link"
            os.symlink(real, link)
            self.assertTrue(canon._plain_under(str(link), str(link / canon.PROJECT_CORE[0])))
            self.assertFalse(canon._plain_under(str(link), str(link / ".." / "outside.md")))
