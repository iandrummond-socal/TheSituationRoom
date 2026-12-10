"""The sibling-prefix gap (cc1 room:19025/19114; occ room:19044/19086; cxc2 room:19112; oc ruling room:19134): the
workspace `C:\\projects\\sample\\tsar` is a text PREFIX of its sibling `C:\\projects\\sample\\tsar-room`, and
_own_paths_removed's plain substring replace turned `.../tsar-room/canon/x` into `__own_tree__-room/canon/x`, erasing
the `tsar-room` SECRET word, so a main-repo chair's shell read there escalated to @OC instead of the ruled deny. The
workspace is spelled LITERALLY here: under a sandbox or a worktree config.REPO is another path and never shows it.

    python -m unittest room.tests.test_ws_prefix
"""
import os
import unittest

from room import config, rules

MAIN = r"C:\projects\sample\tsar"


class SiblingPrefix(unittest.TestCase):
    def setUp(self):
        self.r = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))

    def v(self, command, tool="Bash"):
        out = self.r.evaluate(tool, {"command": command}, MAIN, MAIN, chair="cc5")
        return out["class"], out["disposition"]

    def test_the_sibling_is_readable_since_oc_267_but_its_state_is_still_a_secret(self):
        """`tsar-room` is no longer a SECRET word: C:\\projects is in the tree, so its canon reads as allowed, and only a
        path into state\\ (a word, and the resolved secret root) still denies from the main workspace."""
        for path in ("C:/projects/sample/tsar-room/canon/x1_g2.md", r"C:\projects\sample\tsar-room\canon\x1_g2.md"):
            for tool, verb in (("Bash", "cat"), ("PowerShell", "Get-Content")):
                with self.subTest(path=path, verb=verb):
                    self.assertEqual(self.v(f"{verb} {path}", tool)[1], "allow")
        for path in ("C:/projects/sample/tsar-room/state/x", r"C:\projects\sample\tsar-room\state\x"):
            with self.subTest(path=path):
                self.assertEqual(self.v(f"cat {path}"), ("secret", "deny"))

    def test_an_owned_descendant_that_names_a_secret_still_denies(self):
        for path in ("C:/projects/sample/tsar/sub/room.token", r"C:\projects\sample\tsar\sub\room.token"):
            with self.subTest(path=path):
                self.assertEqual(self.v(f"cat {path}")[1], "deny")

    def test_an_ordinary_own_tree_path_is_as_before(self):
        for command in ("cat C:/projects/sample/tsar/room/mcp.py", r"cat C:\projects\sample\tsar\room\mcp.py",
                        'cat "C:/projects/sample/tsar/room/mcp.py"'):
            with self.subTest(command=command):
                self.assertEqual(self.v(command)[1], "allow")

    def test_the_normalizer_matches_only_at_a_path_boundary(self):
        """The positive control: the workspace spelling IS replaced where it ends at a boundary, and only there."""
        OWN = rules.OWN_TREE
        for command, want in (("cat C:/projects/sample/tsar/x", f"cat {OWN}/x"),
                              (r"cat C:\projects\sample\tsar\x", f"cat {OWN}\\x"),
                              ('cat "C:/projects/sample/tsar"', f'cat "{OWN}"'),
                              ("ls C:/projects/sample/tsar", f"ls {OWN}"),
                              ("cat C:/projects/sample/tsar x", f"cat {OWN} x"),
                              ("cat C:/projects/sample/tsar-room/canon/x", "cat c:/projects/sample/tsar-room/canon/x"),
                              ("cat C:/projects/sample/tsarx/y", "cat c:/projects/sample/tsarx/y")):
            with self.subTest(command=command):
                self.assertEqual(rules._own_paths_removed(command, MAIN), want)
        self.assertEqual(rules._own_paths_removed("cat C:/projects/sample/tsar/x", MAIN + "\\"), f"cat {OWN}/x")


class StaticJail(unittest.TestCase):
    """server._static's containment now asks resolve.inside, the one path-relation owner (oc room:19046): a file in
    web/ is served, and anything that resolves outside it, the sibling-prefix `web-...` included, is refused."""

    def test_in_tree_is_served_and_out_of_tree_is_refused(self):
        import threading
        import urllib.error
        import urllib.request
        from room.server import make_server
        from room.store import Store
        srv = make_server(Store(), "tok", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def status(path):
            try:
                with urllib.request.urlopen(base + path, timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(status("/web/room.js"), 200)
        paths = ["/web/../room/rules.py", "/web/../web-sibling/x.js"]
        if os.name == "nt":     # a backslash is a separator only there; on POSIX it is one file name (404, not a traversal)
            paths.append("/web/..\\room\\rules.py")
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(status(path), 403)


if __name__ == "__main__":
    unittest.main()
