"""oc#48's ROUTINE, cut to what oc#267 (the owner 10-7) left of it. The hash, git-reader, worktree-git and seam_run classes are
gone (a call no rule names is allowed), and so is the Desk's routine table. ONE class survives: a structured Write/Edit into
the chair's own Claude session scratchpad, which sits outside C:\\projects and so meets the write-outside-the-tree ask. ROUTINE
refines an ESCALATE only: a deny, a builtin (secret, config surface) and a routed escalate stand.

    python -m unittest room.tests.test_routine
"""
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from room import approve, config, resolve, rules

ROLES = {"eng": ("ENG",), "qc": ("QCA",), "rev": ("REV",)}
HEX = "ac29880f4344c5c3"            # the opaque project folder Claude now names a pad's parent with (live, room:1204701)
SLUG = "C--projects-sample-tsar"    # the older slug-named parent
# A deny, a routed escalate, and the one ask ROUTINE may refine (a structured write outside the tree).
MINIMAL = """profile = "present"
hold_s = 120

[[rule]]
class = "denied"
tool = ["Bash", "PowerShell"]
command = '(^|\\s)sha256sum\\s+denied\\.txt'
disposition = "deny"
why = "test deny"

[[rule]]
class = "routed"
tool = ["Bash", "PowerShell"]
command = '(^|\\s)sha256sum\\s+routed\\.txt'
disposition = "escalate"
to = "jake"
why = "test route"

[[rule]]
class = "write outside the tree"
tool = ["Write", "Edit", "MultiEdit", "NotebookEdit"]
in_tree = false
disposition = "escalate"
why = "test ask"
"""


def junction(target, link):
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False


class Routine(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "repo"
        for d in ("room", "tools", "_scratch/wt/x", "_scratch/probes"):
            (self.repo / d).mkdir(parents=True)
        for f in ("room/a.py", "denied.txt", "routed.txt"):
            (self.repo / f).write_text("x\n", encoding="utf-8")
        p = self.tmp / "rules.toml"
        p.write_text(MINIMAL, encoding="utf-8")
        self.r = rules.Rules(p, roles_of=lambda c: ROLES.get(c, ()))
        for patch in (mock.patch.object(config, "REPO", self.repo),
                      mock.patch.object(config, "PROJECT_DIR", self.repo),
                      mock.patch.object(rules, "SCRATCH_BASE", str(self.tmp / "t"), create=True)):  # create: red run
            patch.start()
            self.addCleanup(patch.stop)

    def sh(self, command, chair="eng", tool="Bash", cwd=None):
        return self.r.evaluate(tool, {"command": command}, str(cwd or self.repo), str(self.repo), chair=chair)

    def assertRoutine(self, v):
        self.assertEqual((v["disposition"], v["rule"], v["class"]), ("allow", "ROUTINE", "routine"), v)

    def assertAsks(self, v):
        self.assertEqual(v["disposition"], "escalate", v)
        self.assertNotEqual(v["rule"], "ROUTINE", v)

    # ---- the ladder: ROUTINE refines an escalate, nothing else ------------------------------------------------------
    def test_a_deny_still_wins(self):
        self.assertEqual(self.sh("sha256sum denied.txt")["disposition"], "deny")

    def test_a_routed_escalate_is_not_refined(self):
        v = self.sh("sha256sum routed.txt")
        self.assertEqual((v["disposition"], v["to"]), ("escalate", "jake"), v)

    def test_a_builtin_verdict_is_never_overridden(self):
        (self.repo / "AGENTS.md").write_text("x\n", encoding="utf-8")
        v = self.sh("sha256sum AGENTS.md")                  # a config surface: one plain ask, the builtin's
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("escalate", "config surface", "builtin"), v)
        self.assertNotIn("config", v)
        v = self.r.evaluate("Edit", {"file_path": str(self.repo / "AGENTS.md"), "old_string": "x", "new_string": "y",
                                     "replace_all": False}, str(self.repo), str(self.repo), chair="eng")
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("escalate", "config surface", "builtin"), v)

    def test_a_shell_call_is_default_allowed_and_never_routine(self):
        for cmd in ("sha256sum room/a.py", "git status --short", "git log --oneline -5",
                    f"python {self.repo.as_posix()}/tools/seam_run.py room.tests.test_a"):
            with self.subTest(cmd=cmd):
                v = self.sh(cmd)
                self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    @unittest.skipUnless(os.name == "nt", "the /c/ drive spelling is a Windows Git Bash form")
    def test_a_git_bash_drive_path_is_judged_where_bash_reaches(self):
        """oc#4: in Bash /c/x is C:/x, so a room secret spelled that way is a secret (it was judged merely outside) and a
        workspace file is in the tree; in PowerShell /c/x is rooted on the current drive and stays judged as that."""
        drive = self.repo.drive[0].lower()
        tail = lambda p: f"/{drive}{p.as_posix().split(':', 1)[1]}"        # noqa: E731 — C:/x/y -> /c/x/y
        state = self.tmp / "state"
        state.mkdir()
        roots = resolve.Roots(str(self.repo), state=state)

        def verdict(cmd, msys):
            return resolve.resolve("shell", [], cmd, str(self.repo), str(self.repo), roots=roots, msys=msys)["verdict"]
        self.assertEqual(verdict(f"cat {tail(state)}/room.token", True), "secret")
        self.assertNotEqual(verdict(f"cat {tail(state)}/room.token", False), "secret")
        self.assertEqual(verdict(f"cat {tail(self.repo)}/room/a.py", True), "in_tree")
        self.assertEqual(verdict(f"cat {tail(self.repo)}/room/a.py", False), "outside")
        # the wiring: rules.judge hands the Bash tool, and only it, the Git Bash spelling
        secret = f"cat {tail(state)}/room.token"
        with mock.patch.object(config, "STATE", state):
            self.assertEqual(rules.judge("Bash", {"command": secret}, str(self.repo), str(self.repo))["verdict"], "secret")
            self.assertNotEqual(rules.judge("PowerShell", {"command": secret}, str(self.repo), str(self.repo))["verdict"],
                                "secret")

    def test_a_refused_rules_reload_is_raised_for_the_poller_and_a_good_one_clears_it(self):
        """cc1#3: the rules poll raises while rules.toml's reload is refused (last good rules keep serving), so the error
        reaches /api/state errors, and stops raising once a good file reloads."""
        host, path = SimpleNamespace(rules=self.r), pathlib.Path(self.r.path)
        good, bump = path.read_text(encoding="utf-8"), iter(range(1, 10))

        def write(text):
            path.write_text(text, encoding="utf-8")
            stamp = os.stat(path).st_mtime_ns + next(bump) * 10**9
            os.utime(path, ns=(stamp, stamp))

        approve.Approvals.rules_pass(host)
        write("this is [not toml")
        with self.assertRaises(rules.RulesError):
            approve.Approvals.rules_pass(host)
        self.assertIsNotNone(self.r.current())          # the last good rules keep serving
        write(good)
        approve.Approvals.rules_pass(host)
        self.assertIsNone(self.r.error)

    # ---- own scratch ------------------------------------------------------------------------------------------------
    def scratch(self, session, parent=HEX):
        """The pad as Claude lays it out, spelled here (the parent is the opaque project folder seen live, room:1204701), never
        derived through the code under test. Not created: the tests mkdir it."""
        return self.tmp / "t" / "claude" / parent / session / "scratchpad"

    def test_the_own_pad_is_the_one_existing_match_under_any_single_parent(self):
        self.assertIsNone(rules._own_pad("s1"))                                                     # none yet
        hexed = self.scratch("s1")
        hexed.mkdir(parents=True)
        self.assertEqual(pathlib.Path(rules._own_pad("s1")), hexed)
        slug = self.scratch("s1", SLUG)
        slug.mkdir(parents=True)
        self.assertIsNone(rules._own_pad("s1"))                                                     # two matches: no pad
        self.assertIsNone(rules._own_pad("s2"))                                                     # another session's: none
        for bad in ("..", "a/b", "", None, "x" * 65):
            with self.subTest(session=bad):
                self.assertIsNone(rules._own_pad(bad))

    def test_a_slug_named_pad_is_routine_when_it_is_the_only_one(self):
        root = self.scratch("s-now", SLUG)
        root.mkdir(parents=True)
        ctx = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        self.assertRoutine(self.write(root / "probe.py", ctx))

    def test_no_pad_or_two_pads_ask(self):
        ctx = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        self.assertAsks(self.write(self.scratch("s-now") / "probe.py", ctx))                        # no pad exists
        for parent in (HEX, SLUG):
            self.scratch("s-now", parent).mkdir(parents=True)
        for parent in (HEX, SLUG):
            with self.subTest(parent=parent):
                self.assertAsks(self.write(self.scratch("s-now", parent) / "probe.py", ctx))        # two pads: neither is routine

    def write(self, path, ctx, tool="Write", chair="eng"):
        ti = {"file_path": str(path), "content": "x"} if tool == "Write" else \
             {"file_path": str(path), "old_string": "a", "new_string": "b", "replace_all": False}
        return self.r.evaluate(tool, ti, str(self.repo), str(self.repo), chair=chair, context=ctx)

    def test_a_write_into_the_chairs_own_session_scratch_is_routine_for_eng_and_qc_only(self):
        root = self.scratch("s-now")
        root.mkdir(parents=True)
        ctx = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        self.assertRoutine(self.write(root / "probe.py", ctx))
        self.assertRoutine(self.write(root / "sub" / "n.md", ctx, tool="Edit"))
        self.assertRoutine(self.write(root / "probe.py", ctx, chair="qc"))
        self.assertAsks(self.write(root / "probe.py", ctx, chair="rev"))

    def test_any_other_scratch_write_asks(self):
        now, old = self.scratch("s-now"), self.scratch("s-old")
        now.mkdir(parents=True)
        old.mkdir(parents=True)
        mine = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        for path, ctx in ((old / "x.py", mine),                                                    # another session's
                          (now / "x.py", dict(mine, session_id="s-old")),                          # a stale predecessor
                          (now / "x.py", dict(mine, vendor="codex")),                              # Codex unchanged
                          (now / "x.py", dict(mine, session_id=None)),
                          (now / "x.py", None),
                          (now, mine),                                                            # the root itself
                          (self.tmp / "t" / "elsewhere.py", mine)):
            with self.subTest(path=str(path), ctx=ctx):
                self.assertAsks(self.write(path, ctx))
        v = self.r.evaluate("Bash", {"command": f"cp room/a.py {(now / 'x.py').as_posix()}"}, str(self.repo),
                            str(self.repo), chair="eng", context=mine)
        self.assertNotEqual(v["rule"], "ROUTINE", v)                                              # no shell writes

    def test_a_share_or_device_path_to_a_write_asks(self):
        now = self.scratch("s-now")
        now.mkdir(parents=True)
        mine = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        targets = ["\\\\server\\share\\x.py"]
        if os.name == "nt":     # the \\?\ extended-length device prefix is a Windows path form
            targets += ["\\\\?\\" + str(now / "x.py"), "//?/" + (now / "x.py").as_posix()]
        for target in targets:
            with self.subTest(target=target):
                self.assertAsks(self.write(target, mine))

    def test_a_link_in_or_above_the_scratch_root_asks(self):
        now = self.scratch("s-now")
        now.mkdir(parents=True)
        mine = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        outside = self.tmp / "outside"
        outside.mkdir()
        if not junction(outside, now / "esc"):
            self.skipTest("no junction or symlink here")
        self.assertAsks(self.write(now / "esc" / "a.py", mine))                                    # outside the workspace
        (self.tmp / "real").mkdir()
        s2 = self.scratch("s-two")
        s2.parent.mkdir(parents=True)
        self.assertTrue(junction(self.tmp / "real", s2))                                           # the root is a link
        self.assertAsks(self.write(s2 / "x.py", dict(mine, session_id="s-two", occupant_session="s-two")))

    def test_a_scratch_link_back_into_the_repo_is_allowed_but_not_routine(self):
        now = self.scratch("s-now")
        now.mkdir(parents=True)
        mine = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}
        if not junction(self.repo, now / "inside"):
            self.skipTest("no junction or symlink here")
        v = self.write(now / "inside" / "room" / "a.py", mine)
        self.assertEqual(v["disposition"], "allow", v)
        self.assertNotEqual(v["rule"], "ROUTINE", v)

    def test_verb_of_is_the_one_command_name_normalizer(self):
        for word, verb in (("python", "python"), ("Python.EXE", "python"), ('"C:/x/python.exe"', "python"),
                           (os.path.join(os.sep, "x", "pwsh.exe"), "pwsh"), ("python3", "python3")):
            with self.subTest(word=word):
                self.assertEqual(resolve.verb_of(word), verb)

    # ---- the context is injected by Approvals -----------------------------------------------------------------------
    def test_approvals_injects_the_occupant_session_and_the_payload_session(self):
        seen = {}

        class Spy:
            def evaluate(self, tool, tool_input, cwd, workspace=None, chair=None, context=None):
                seen.update(context)
                return {"class": "read", "disposition": "allow", "why": "", "rule": "x", "to": None}

        a = approve.Approvals(room=None, rules=Spy(),
                              session_of=lambda chair: {"occupant_session": "s-now", "vendor": "claude"})
        a.decide("eng", {"tool_name": "Read", "tool_input": {}, "session_id": "s-sent", "tool_use_id": "t1"})
        self.assertEqual(seen, {"occupant_session": "s-now", "vendor": "claude", "session_id": "s-sent"})


if __name__ == "__main__":
    unittest.main()
