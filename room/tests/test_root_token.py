"""P49-10: rules.toml spells the source checkout as @ROOT@, so the rows judge the same at any checkout.

rules.py expands the token from config.SOURCE_ROOT, never config.REPO (app\\<sha> after an install). Every case here runs the
real rules.toml at a root that is not C:\\projects\\sample\\tsar, with config.REPO set to an app\\<sha> stand-in and the project
and projects root elsewhere. The other pin modules name their own literal root through room/tests/rootfix.py.

    python -m unittest room.tests.test_root_token
"""
import os
import pathlib
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from room import approve, config, resolve, rules
from room.tests.test_roles import Frozen

PARENT = "C:/rootfix-check"
NEW = f"{PARENT}/TSaR"                       # the checkout under test: not C:\projects\sample\tsar
OLD = "C:/projects/sample/tsar"
APP = "C:/app/abc123"                        # an installed code root: REPO after install, never the root of a rule
RUN = "0123456789abcdef0123456789abcdef"
CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
TEST_RUN, RUN_LOCAL, DENY_FORM = ("escalate", "test run"), ("escalate", "run local"), ("deny", "test run form")
# P49-22: the ENG server stop pins the root as the nested regex text its -match argument carries. These two are LITERALS (the root text
# test_server_stop_rule and test_eng_rule carry), so the rendering under test is never its own oracle.
SAMPLE_RE = r"C:[\\/]projects[\\/]sample[\\/]tsar"
SAMPLE_BASH = r"C:[\\\\/]projects[\\\\/]sample[\\\\/]tsar"            # the same text in the raw Bash call, every backslash doubled


def nested(root):
    """`root` as the nested-regex text a chair's command carries: a bracketed slash class between the names, a dot escaped."""
    return r"[\\/]".join(part.replace(".", r"\.") for part in root.split("/"))


def server_stop(root, pid=1234, wt_base=None):
    """The ENG server-stop PowerShell (test_server_stop_rule's own text) with its worktrees-root text spelled for `wt_base`
    (default `<root>/_scratch/wt`)."""
    from room.tests.test_server_stop_rule import FILTER, STOP
    old, new = SAMPLE_RE + r"[\\/]_scratch[\\/]wt", nested(wt_base or f"{root}/_scratch/wt")
    return STOP % (f"Name = 'python.exe' AND (ProcessId = {pid})", FILTER.replace(old, new), "")


def shapes(root, wt_base=None):
    """(label, tool, roles, command, (disposition, class)): one shape per row that names the root, spelled at `root`. `wt_base` is
    where the worktree forms live (default `<root>/_scratch/wt`; P49-29: a marked room's sibling `<project>-wt`)."""
    wt_base = wt_base or f"{root}/_scratch/wt"
    bs, wbs, wt = root.replace("/", "\\"), wt_base.replace("/", "\\"), f"{wt_base}/w"
    stop = (f"Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | Where-Object {{ $_.CommandLine -like "
            f"'*--user-data-dir={wbs}\\w*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}")
    return [
        ("seam piped", "Bash", (), f"SEAM_WT={wt} python {root}/tools/seam_run.py room.tests.test_a | grep -c OK", TEST_RUN),
        ("seam bare", "Bash", (), f"SEAM_WT={wt} python {root}/tools/seam_run.py room.tests.test_a", TEST_RUN),
        ("seam focused", "Bash", (), f"SEAM_WT={wt} SEAM_RUN_ID={RUN} python {root}/tools/seam_run.py room.tests.test_a", TEST_RUN),
        ("seam env.exe", "PowerShell", (), f"& 'C:/Program Files/Git/usr/bin/env.exe' ROOM_RULES={root}/_scratch/r/rules.toml "
                                          f"SEAM_WT={wt} python {root}/tools/seam_run.py room.tests.test_a", TEST_RUN),
        ("frame tests", "PowerShell", (), f"{root}/frame/.venv/Scripts/python.exe -m unittest frame.tests.test_a", TEST_RUN),
        ("node tests", "Bash", (), f"node {root}/web/tests/a.mjs", TEST_RUN),
        ("node tests, worktree", "Bash", (), f"node {wt}/web/tests/a.mjs", TEST_RUN),
        ("node --check", "Bash", (), f"node --check {root}/web/a.js", ("allow", "node syntax check")),
        ("plugin test", "Bash", (), f"claude plugin test {wt}", TEST_RUN),
        ("shot", "PowerShell", (), f"node {root}/web/tools/shot.mjs http://127.0.0.1:9333/ {bs}\\_scratch\\w\\a.png", TEST_RUN),
        ("shot, worktree", "PowerShell", (), f"node {wt}/web/tools/shot.mjs http://127.0.0.1:9333/ {bs}\\_scratch\\w\\a.png", TEST_RUN),
        ("chrome", "PowerShell", (), f"Start-Process '{CHROME}' -ArgumentList '--headless=new','--remote-debugging-port=9333',"
                                      f"'--user-data-dir={wbs}\\w','about:blank'", RUN_LOCAL),
        ("http.server", "Bash", (), f"python -m http.server 9444 --bind 127.0.0.1 --directory {wt}", RUN_LOCAL),
        ("chrome stop", "PowerShell", (), stop, ("allow", "run local")),
        ("server stop", "PowerShell", ("ENG",), server_stop(root, wt_base=wt_base), ("allow", "run local")),
        ("py_compile", "PowerShell", ("ENG",), f"python -m py_compile {wt}/room/a.py", ("escalate", "eng read probe")),
        ("desk branch -d", "Bash", ("DESK",), f"git -C {root} branch -d x", ("allow", "desk branch delete")),
        ("node tests, piped", "PowerShell", (), f"node {root}/web/tests/a.mjs | Select-String x", DENY_FORM),
        ("node tests, chained", "PowerShell", (), f"node {bs}\\web\\tests\\a.mjs; echo done", DENY_FORM),
    ]


class AtRoot(Frozen):
    ROOT = NEW

    def setUp(self):
        super().setUp()
        root = pathlib.Path(self.ROOT)
        for target, name, value in ((config, "SOURCE_ROOT", root), (config, "PROJECT_DIR", root),
                                    (config, "REPO", pathlib.Path(APP)), (resolve, "PROJECTS_ROOT", PARENT)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(resolve, "_homes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.held = ()
        self.mark_worktrees()
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())
        self.assertIsNotNone(self.policy.current(), self.policy.error)

    def mark_worktrees(self):
        """P49-29 hook: the unmarked layout (no marker in the room home) unless a subclass patches rules.worktrees."""

    def patch_worktrees(self, marked, root=None, error=None):
        """Patch the two worktrees calls _wt_parts makes: `marked` (or raising `error`) and, for a marked room, `root`."""
        for name, kw in (("marked", {"return_value": marked, "side_effect": error}), ("root", {"return_value": root, "side_effect": error})):
            patcher = mock.patch.object(rules.worktrees, name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ev(self, command, tool="Bash", roles=(), cwd=None):
        self.held = roles
        where = cwd or self.ROOT
        return self.policy.evaluate(tool, {"command": command}, where, where, chair="c1")

    def got(self, v):
        return v["disposition"], v["class"]

    def assertTakesNoRowOf(self, want, tool, roles, command):
        """The call is not judged as the row `want` at the root that was not asked for. The web-test chain refusal names no root
        (any absolute path is refused, so an unspellable root cannot open it), so it is the one row that holds everywhere."""
        got = self.got(self.ev(command, tool, roles))
        (self.assertEqual if want == DENY_FORM else self.assertNotEqual)(got, want, command)


class NewRoot(AtRoot):
    def test_every_row_judges_at_the_new_root_as_it_did_at_the_old(self):
        for label, tool, roles, command, want in shapes(NEW):
            with self.subTest(label=label):
                v = self.ev(command, tool, roles)
                self.assertEqual(self.got(v), want, (command, v))
                if want[0] == "escalate":
                    self.assertEqual(v["to"], "@VAL", v)

    @unittest.skipUnless(os.name == "nt", "the roots are Windows drive spellings")
    def test_the_old_literal_root_matches_none_of_them(self):
        for label, tool, roles, command, want in shapes(OLD):
            with self.subTest(label=label):
                self.assertTakesNoRowOf(want, tool, roles, command)

    @unittest.skipUnless(os.name == "nt", "the roots are Windows drive spellings")
    def test_a_root_named_beside_it_never_matches(self):
        """`<root>-room` and a sibling-name root are other folders; a regex that ends at a name would take them."""
        for other in (NEW + "-room", NEW + "x", f"{PARENT}/xTSaR"):
            for label, tool, roles, command, want in shapes(other):
                with self.subTest(other=other, label=label):
                    self.assertTakesNoRowOf(want, tool, roles, command)

    def test_the_root_follows_SOURCE_ROOT_and_not_the_app_folder(self):
        """REPO is app\\<sha> after an install: a focused test run still asks VAL at the checkout, and a chained absolute-path run
        of a web test is still refused there; the app folder's own spelling takes no test-run row."""
        focused = f"SEAM_WT={NEW}/_scratch/wt/w SEAM_RUN_ID={RUN} python {NEW}/tools/seam_run.py room.tests.test_a"
        chained = f"node {NEW}/web/tests/a.mjs | Select-String x"
        self.assertEqual(self.got(self.ev(focused)), TEST_RUN)
        self.assertEqual(self.got(self.ev(chained, "PowerShell")), DENY_FORM)
        self.assertNotEqual(self.got(self.ev(f"SEAM_WT={APP}/_scratch/wt/w SEAM_RUN_ID={RUN} python {APP}/tools/seam_run.py room.tests.test_a")),
                            TEST_RUN)

    def test_the_seam_run_refusal_names_this_checkout(self):
        v = self.ev(f"python {PARENT}/other/tools/seam_run.py room.tests.test_a")
        self.assertEqual(self.got(v), DENY_FORM)
        self.assertIn(f"python {NEW}/tools/seam_run.py <modules>", v["why"])
        self.assertNotIn("C:/projects/sample/tsar", v["why"])

    def test_a_safe_root_raises_no_warning(self):
        self.assertIsNone(self.policy.warning)
        approve.Approvals.rules_pass(SimpleNamespace(rules=self.policy))


class Wrapper(AtRoot):
    """P49-22: the measured Bash spelling of the server stop carries the checkout, so it decodes at this root and no other, and the
    matcher cache is keyed by the root as well as the launcher. The call is test_eng_rule's, re-spelled for a root."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\someone\AppData\Local"})    # the rule reads this profile's own pwsh
        env.start()
        self.addCleanup(env.stop)

    def at(self, root):
        from room.tests.test_eng_rule import WRAPPED_SERVER_STOP
        self.assertIn(SAMPLE_BASH, WRAPPED_SERVER_STOP)
        return WRAPPED_SERVER_STOP.replace(SAMPLE_BASH, nested(root).replace("\\", "\\\\"))

    def test_the_wrapper_decodes_and_is_allowed_at_this_root(self):
        decoded = rules._wrapped_eng_stop(self.at(NEW))
        self.assertEqual(decoded, server_stop(NEW, 55772))
        self.assertEqual(self.got(self.ev(self.at(NEW), "Bash", ("ENG",))), ("allow", "run local"))

    def test_the_wrapper_spelled_for_another_root_decodes_to_nothing_and_asks(self):
        for other in (OLD, NEW + "-room", NEW + "x", f"{PARENT}/xTSaR"):
            with self.subTest(other=other):
                self.assertIsNone(rules._wrapped_eng_stop(self.at(other)))
                self.assertNotEqual(self.got(self.ev(self.at(other), "Bash", ("ENG",))), ("allow", "run local"))

    def test_an_unspellable_root_decodes_nothing(self):
        for root in UnsafeRoot.ROOTS[:4]:
            with self.subTest(root=root), mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(root)):
                self.assertIsNone(rules._wrapped_eng_stop(self.at(NEW)))
                self.assertIsNone(rules._wrapped_eng_stop(self.at(OLD)))

    def test_the_matcher_is_cached_per_root_and_a_changed_root_never_serves_the_old_one(self):
        self.assertIsNotNone(rules._wrapped_eng_stop(self.at(NEW)))              # builds the NEW matcher and caches it
        with mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(OLD)):
            self.assertIsNone(rules._wrapped_eng_stop(self.at(NEW)))             # the NEW matcher must not serve at OLD
            self.assertIsNotNone(rules._wrapped_eng_stop(self.at(OLD)))
        self.assertIsNotNone(rules._wrapped_eng_stop(self.at(NEW)))


class Tokens(AtRoot):
    def test_the_slash_token_takes_either_slash_and_the_backslash_token_only_backslashes(self):
        slash, back = (re.compile(rules._expand_root(f"^{t}$"), re.I) for t in ("@ROOT@", "@ROOT_BS@"))
        for text in ("C:/rootfix-check/TSaR", "C:\\rootfix-check\\TSaR", "c:/ROOTFIX-check\\tsar"):
            self.assertTrue(slash.match(text), text)
        self.assertTrue(back.match("C:\\rootfix-check\\TSaR"))
        for text in ("C:/rootfix-check/TSaR", "C:\\rootfix-check\\TSaR-room", "C:\\rootfix-check", "D:\\rootfix-check\\TSaR"):
            self.assertFalse(back.match(text), text)
        for text in ("C:/rootfix-check/TSaR-room", "C:/rootfix-check/TSaRx", "C:/rootfix-check/TSaR/", "C:/rootfix-check"):
            self.assertFalse(slash.match(text), text)

    def test_the_why_token_is_the_posix_root(self):
        doc = rules.parse('[[rule]]\nclass = "x"\ntool = ["Bash"]\ncommand = "a"\ndisposition = "deny"\nwhy = "go to @ROOT_PATH@/tools"\n')
        self.assertEqual(doc["rules"][0]["why"], f"go to {NEW}/tools")

    def test_a_root_with_dots_and_hyphens_is_matched_literally(self):
        with mock.patch.object(config, "SOURCE_ROOT", pathlib.Path("C:/a.b/c-d_e")):
            self.assertTrue(re.match(rules._expand_root("^@ROOT@$"), "C:/a.b/c-d_e"))
            self.assertFalse(re.match(rules._expand_root("^@ROOT@$"), "C:/aXb/c-d_e"))

    def test_the_nested_token_matches_the_root_text_a_command_carries_and_nothing_else(self):
        """P49-22: @ROOT_RE@ matches the bracketed-class spelling, not the plain path, another root, or a name beside it."""
        text = re.compile(rules._expand_root("^@ROOT_RE@$"), re.I)
        self.assertTrue(text.match(nested(NEW)), nested(NEW))
        for other in (NEW, NEW.replace("/", "\\"), nested(NEW + "-room"), nested(NEW + "x"), nested(OLD), nested(PARENT)):
            self.assertFalse(text.match(other), other)

    def test_a_dot_in_a_name_is_written_escaped_and_matched_literally_by_the_nested_token(self):
        with mock.patch.object(config, "SOURCE_ROOT", pathlib.Path("C:/a.b/c-d_e")):
            text = re.compile(rules._expand_root("^@ROOT_RE@$"))
            self.assertTrue(text.match(nested("C:/a.b/c-d_e")), nested("C:/a.b/c-d_e"))
            self.assertFalse(text.match(nested("C:/aXb/c-d_e")))
            self.assertFalse(text.match(nested("C:/a.b/c-d_e").replace(r"\.", ".")))      # the unescaped dot is another spelling

    def test_the_nested_why_token_is_the_same_text_and_an_unspellable_root_says_so(self):
        doc = '[[rule]]\nclass = "x"\ntool = ["Bash"]\ncommand = "a"\ndisposition = "deny"\nwhy = \'go to @ROOT_RE_TEXT@/x\'\n'
        self.assertEqual(rules.parse(doc)["rules"][0]["why"], f"go to {nested(NEW)}/x")
        with mock.patch.object(config, "SOURCE_ROOT", pathlib.Path("C:/Jane Doe/TSaR")):
            self.assertEqual(rules.parse(doc)["rules"][0]["why"], "go to <an unspellable checkout root>/x")


class UnsafeRoot(AtRoot):
    """A root the rows cannot spell: the tokens match nothing, the load names it, and the relative forms still hold."""
    ROOTS = ("C:/Jane Doe/TSaR", "C:/x[1]/TSaR", "C:/x*/TSaR", "C:/x?/TSaR", "C:/it's/TSaR", "C:/a;b/TSaR", "C:/a/../TSaR",
             "//server/share/TSaR", "TSaR", "/home/x/TSaR", "C:/")

    @unittest.skipUnless(os.name == "nt", "the roots are Windows drive spellings")
    def test_each_one_is_named_and_expands_to_nothing(self):
        for root in self.ROOTS:
            with self.subTest(root=root), mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(root)):
                self.assertIsNone(rules._root_parts()[0])
                self.assertIn("cannot be spelled", rules.root_problem())
                self.assertEqual(rules._expand_root("a@ROOT@b@ROOT_BS@c@ROOT_RE@d"), "a(?!)b(?!)c(?!)d")
                self.assertIsNone(rules._root_re_text())

    def test_the_server_stop_asks_under_an_unspellable_root_even_with_the_sample_text(self):
        """P49-22: the stop's root is mandatory, so no spelling of it is allowed when the checkout cannot be spelled."""
        for root in self.ROOTS[:4]:
            with self.subTest(root=root), mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(root)):
                policy = rules.Rules(config.RULES, roles_of=lambda _: ("ENG",), permissions_of=lambda _: ())
                for spelled in (NEW, OLD):
                    v = policy.evaluate("PowerShell", {"command": server_stop(spelled)}, NEW, NEW, chair="c1")
                    self.assertNotEqual(self.got(v), ("allow", "run local"), v)

    def test_the_load_names_it_and_the_poller_raises_it(self):
        for root in self.ROOTS[:4]:
            with self.subTest(root=root), mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(root)):
                policy = rules.Rules(config.RULES, roles_of=lambda _: (), permissions_of=lambda _: ())
                self.assertIsNotNone(policy.current(), policy.error)          # the rules still serve
                self.assertIn("cannot be spelled", policy.warning)
                self.assertIsNone(policy.error)
                with self.assertRaises(rules.RulesError) as raised:
                    approve.Approvals.rules_pass(SimpleNamespace(rules=policy))
                self.assertIn("cannot be spelled", str(raised.exception))

    def test_a_mandatory_root_never_matches_and_an_optional_one_keeps_its_relative_form(self):
        for root in self.ROOTS[:4]:
            with self.subTest(root=root), mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(root)):
                policy = rules.Rules(config.RULES, roles_of=lambda _: (), permissions_of=lambda _: ())

                def verdict(command, tool="Bash"):
                    return self.got(policy.evaluate(tool, {"command": command}, NEW, NEW, chair="c1"))
                self.assertEqual(verdict(f"SEAM_WT={NEW}/_scratch/wt/w SEAM_RUN_ID={RUN} python {NEW}/tools/seam_run.py room.tests.test_a"),
                                 DENY_FORM)                                                    # the focused row needs the root: refused
                self.assertEqual(verdict("python tools/seam_run.py room.tests.test_a"), TEST_RUN)            # relative: still asks VAL
                self.assertEqual(verdict("node web/tests/a.mjs | Select-String x", "PowerShell"), DENY_FORM)    # relative chain: still denied

    def test_a_quoted_absolute_web_test_chain_under_an_unspellable_root_is_never_the_default_allow(self):
        """revw 1080780: with the root a token cannot spell and the project tree around it, the chained run must not fall through
        to the default allow. The space root is refused by the web-test chain row, which names no root; a wildcard-bearing root
        may be stopped earlier by the resolver, so those only have to ask or refuse."""
        for root in self.ROOTS[:4]:
            with self.subTest(root=root), mock.patch.object(config, "SOURCE_ROOT", pathlib.Path(root)), \
                    mock.patch.object(resolve, "PROJECTS_ROOT", root.rpartition("/")[0]):
                policy = rules.Rules(config.RULES, roles_of=lambda _: (), permissions_of=lambda _: ())
                v = policy.evaluate("PowerShell", {"command": f'node "{root}/web/tests/a.mjs" | Select-String x'}, root, root, chair="c1")
                self.assertNotEqual(self.got(v), ("allow", "default"), v)
                if " " in root:
                    self.assertEqual(self.got(v), DENY_FORM, v)


SIB = f"{PARENT}/TSaR-wt"                    # a marked room's worktrees root: the sibling of the checkout
WT_LABELS = ("seam piped", "seam bare", "seam focused", "seam env.exe", "plugin test", "chrome", "http.server", "chrome stop",
             "server stop", "py_compile", "node tests, worktree", "shot, worktree")     # the rows P49-29 moved to the worktrees root;
                                                                                         # the others name only the checkout


class UnmarkedRender(AtRoot):
    """P49-29 (orch 1098516): at an unmarked root every @WT token renders exactly what the literal it replaced rendered."""

    def test_each_wt_token_renders_what_root_plus_scratch_wt_rendered(self):
        for new, old in (("@WT@", r"@ROOT@[\\/]_scratch[\\/]wt"), ("@WT_BS@", r"@ROOT_BS@\\_scratch\\wt"),
                         ("@WT_RE@", r"@ROOT_RE@\[\\\\/\]_scratch\[\\\\/\]wt")):
            with self.subTest(token=new):
                self.assertEqual(rules._expand_root(new), rules._expand_root(old))
        self.assertEqual(rules._wt_re_text(), rules._root_re_text() + r"[\\/]_scratch[\\/]wt")

    def test_a_proven_root_sets_no_wt_problem(self):
        self.assertIsNone(self.policy.current()["wt_problem"])


class MarkedRoot(AtRoot):
    """P49-29: a room marked sibling judges the worktree forms at <project>-wt, and the old `_scratch/wt` forms no longer match."""

    def mark_worktrees(self):
        self.patch_worktrees(True, SIB)

    def test_every_worktree_row_judges_at_the_sibling_as_it_did_at_scratch_wt(self):
        for label, tool, roles, command, want in shapes(NEW, SIB):
            with self.subTest(label=label):
                v = self.ev(command, tool, roles)
                self.assertEqual(self.got(v), want, (command, v))
                if want[0] == "escalate":
                    self.assertEqual(v["to"], "@VAL", v)

    @unittest.skipUnless(os.name == "nt", "the roots are Windows drive spellings")
    def test_the_old_scratch_wt_forms_take_no_worktree_row_here(self):
        for label, tool, roles, command, want in shapes(NEW):
            if label in WT_LABELS:
                with self.subTest(label=label):
                    self.assertTakesNoRowOf(want, tool, roles, command)

    def test_the_bare_checkout_forms_still_hold(self):
        self.assertEqual(self.got(self.ev(f"SEAM_WT={NEW} python {NEW}/tools/seam_run.py room.tests.test_a")), TEST_RUN)
        v = self.ev(f"python -m http.server 9444 --bind 127.0.0.1 --directory {NEW}")
        self.assertEqual((self.got(v), v["to"]), (RUN_LOCAL, "@VAL"), v)

    def test_the_tokens_render_the_sibling_and_not_scratch_wt(self):
        text = re.compile(rules._expand_root("^@WT@$"), re.I)
        self.assertTrue(text.match(SIB))
        self.assertFalse(text.match(f"{NEW}/_scratch/wt"))
        self.assertEqual(rules._wt_re_text(), nested(SIB))
        self.assertIsNone(self.policy.current()["wt_problem"])

    def test_the_bash_stop_wrapper_decodes_at_the_sibling_and_the_cache_follows_it(self):
        launcher = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\pwsh.exe"
        at_sibling, at_old = (rules._eng_stop_bash(launcher, nested(base)) for base in (SIB, f"{NEW}/_scratch/wt"))
        self.assertIsNot(at_sibling, at_old)
        self.assertIsNone(rules._eng_stop_bash(launcher, None))


class UnprovableRoot(AtRoot):
    """P49-29 (revw 1098542/1098602, orch 1098558): when the worktrees root cannot be proven, a worktree-shaped call NO row judged is
    asked about (naming the root), never default-allowed; a row that still matches keeps its own verdict."""

    def mark_worktrees(self):
        self.patch_worktrees(True, None, error=rules.worktrees.WorktreeRootError("wt_root.json is a link or reparse point"))

    def asked(self, v, command):
        self.assertEqual((v["disposition"], v["to"]), ("escalate", "@OC"), (command, v))
        self.assertIn("worktrees root", v["why"], v)

    def test_the_problem_is_recorded_once_at_load_and_named(self):
        doc = self.policy.current()
        self.assertIn("worktrees root", doc["wt_problem"])
        self.assertEqual(doc["warning"], doc["wt_problem"])

    def test_the_headless_chrome_row_307_asks_instead_of_allowing(self):
        label, tool, roles, command, want = next(s for s in shapes(NEW, SIB) if s[0] == "chrome")
        self.asked(self.ev(command, tool, roles), command)

    @unittest.skipUnless(os.name == "nt", "the roots are Windows drive spellings")
    def test_the_http_server_row_315_asks_for_the_sibling_form_but_keeps_vals_verdict_for_the_bare_root(self):
        label, tool, roles, command, want = next(s for s in shapes(NEW, SIB) if s[0] == "http.server")
        self.asked(self.ev(command, tool, roles), command)
        v = self.ev(f"python -m http.server 9444 --bind 127.0.0.1 --directory {NEW}")
        self.assertEqual((self.got(v), v["to"]), (RUN_LOCAL, "@VAL"), v)

    def test_the_server_stop_and_the_chrome_stop_never_allow(self):
        for label in ("server stop", "chrome stop"):
            lab, tool, roles, command, want = next(s for s in shapes(NEW, SIB) if s[0] == label)
            with self.subTest(label=label):
                v = self.ev(command, tool, roles)
                self.assertEqual(v["disposition"], "escalate", (command, v))
        self.assertIsNone(rules._wt_re_text())
        self.assertIsNone(rules._wrapped_eng_stop(server_stop(NEW, wt_base=SIB)))

    def test_every_moved_worktree_row_ends_in_an_ask_or_deny_never_an_allow(self):
        for label, tool, roles, command, want in shapes(NEW, SIB):
            if label in WT_LABELS:
                with self.subTest(label=label):
                    self.assertNotEqual(self.ev(command, tool, roles)["disposition"], "allow", command)

    def test_a_row_that_denies_keeps_its_verdict(self):
        v = self.ev(f"node {NEW}\\web\\tests\\a.mjs; echo done", "PowerShell")
        self.assertEqual(self.got(v), DENY_FORM, v)

    def test_a_call_that_is_no_worktree_shape_is_still_the_default_allow(self):
        v = self.ev("git status", "Bash")
        self.assertEqual(v["class"], "default")


class UnspellableWorktreesRoot(UnprovableRoot):
    """A marked room whose proven sibling has a name a regex could not carry (a space) is unprovable for the rows too."""

    def mark_worktrees(self):
        self.patch_worktrees(True, "C:/rootfix check/TSaR-wt")

    def test_the_problem_names_the_unspellable_root(self):
        self.assertIn("cannot be spelled", self.policy.current()["wt_problem"])


if __name__ == "__main__":
    unittest.main()
