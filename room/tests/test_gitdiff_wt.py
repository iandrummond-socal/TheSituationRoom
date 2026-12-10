"""oc#290: a working-tree `git diff` in a registered _scratch/wt worktree is an allowed read, and a lifted git read's operands
are judged where git reads them (under -C), so a relative operand that lands on a secret there is denied.

The tree is a real temp repo with a real `git worktree add`, patched in as the project, so the registered-worktree check
reads real `.git` files. The live config the cwd would hit is the temp project's room/rules.py."""

import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, rules
from room.tests.test_roles import Frozen

A, B = "abc1234", "def5678"
NP = "git --no-pager"
SWITCHES = "--no-textconv --no-ext-diff"


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def junction(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        pathlib.Path(link).symlink_to(target, target_is_directory=True)   # the POSIX form of a directory junction


class Tree(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proj = pathlib.Path(os.path.realpath(tmp.name)) / "proj"
        (self.proj / "room").mkdir(parents=True)
        (self.proj / "room" / "rules.py").write_text("main rules\n")
        (self.proj / "room" / "other.py").write_text("x\n")
        git(self.proj, "init", "-q")
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-q", "-m", "init")
        self.wt = self.proj / "_scratch" / "wt" / "w1"
        git(self.proj, "worktree", "add", "-q", str(self.wt), "-b", "w1")
        for name in ("PROJECT_DIR", "REPO"):
            patch = mock.patch.object(config, name, self.proj)
            patch.start()
            self.addCleanup(patch.stop)
        self.rule = rules.Rules(config.RULES, roles_of=lambda c: {"eng": ("ENG",), "oc": ("OC",)}.get(c, ()),
                                permissions_of=lambda c: ())
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, command, chair="eng"):
        """The command as the Bash tool carries it: a backslash there is an escape, so every path is forward-slash."""
        return self.rule.evaluate("Bash", {"command": command.replace("\\", "/")}, str(self.proj), str(self.proj), chair=chair)

    def lifted(self, command, chair="eng"):
        v = self.verdict(command, chair)
        self.assertNotIn(v["class"], ("config surface", "secret"), (command, v))

    def asks(self, command, chair="eng"):
        v = self.verdict(command, chair)
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), (command, v))
        return v

    def denied(self, command, chair="eng"):
        v = self.verdict(command, chair)
        self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), (command, v))


class RegisteredWorktree(Tree):
    def test_a_real_worktree_is_registered(self):
        self.assertTrue(rules._registered_worktree(str(self.wt)))
        self.assertTrue(rules._registered_worktree(str(self.wt).replace("\\", "/")))

    def test_main_a_sibling_a_nested_dir_and_a_junction_are_not(self):
        sibling = self.proj / "_scratch" / "wt" / "plain"
        sibling.mkdir()
        nested = self.wt / "room"
        alias = self.proj / "_scratch" / "wt" / "alias"
        junction(alias, self.wt)
        for label, where in (("main", self.proj), ("the wt root", self.proj / "_scratch" / "wt"), ("sibling", sibling),
                             ("nested", nested), ("junction to the wt", alias), ("a missing dir", self.proj / "_scratch" / "wt" / "no")):
            with self.subTest(label):
                self.assertFalse(rules._registered_worktree(str(where)))

    def test_a_forged_or_mismatched_git_file_is_not(self):
        admin = self.proj / ".git" / "worktrees" / "w1"
        forged = self.proj / "_scratch" / "wt" / "forged"
        forged.mkdir()
        (forged / ".git").write_text(f"gitdir: {admin}\n")                 # names w1's admin dir, which names w1's .git back
        self.assertFalse(rules._registered_worktree(str(forged)))
        other = self.proj / "_scratch" / "wt" / "other"
        other.mkdir()
        (other / ".git").write_text(f"gitdir: {self.proj / 'elsewhere'}\n")   # not under .git/worktrees
        self.assertFalse(rules._registered_worktree(str(other)))
        relative = self.proj / "_scratch" / "wt" / "rel"
        relative.mkdir()
        (relative / ".git").write_text("gitdir: ../../../.git/worktrees/w1\n")  # a relative gitdir is never trusted
        self.assertFalse(rules._registered_worktree(str(relative)))
        isdir = self.proj / "_scratch" / "wt" / "isdir"
        (isdir / ".git").mkdir(parents=True)                                # a real repo, not a registered worktree
        self.assertFalse(rules._registered_worktree(str(isdir)))


class NoRevDiff(Tree):
    def cmd(self, tail="-- room/rules.py", where=None, pre=NP, middle=SWITCHES):
        return f"{pre} -C {where or self.wt} diff {middle} {tail}".replace("  ", " ")

    def test_the_vals_form_with_the_switches_is_lifted_in_a_registered_worktree(self):
        for tail, middle in (("-- room/rules.py", SWITCHES), ("-- room/rules.py room/other.py", SWITCHES),
                             ("-- room/rules.py", SWITCHES + " --stat"), ("-- room/rules.py", SWITCHES + " -U2")):
            for chair in ("eng", "oc"):
                with self.subTest(tail=tail, middle=middle, chair=chair):
                    self.lifted(self.cmd(tail, middle=middle), chair)
        self.lifted(self.cmd(pre="git.exe --no-pager"))
        self.lifted(self.cmd(where=str(self.wt).replace("\\", "/")))

    def test_the_three_diff_forms_may_omit_no_pager_and_dash_u_takes_any_count(self):
        """oc#295: the accepted residual is a pager program on a tty; the grammar is otherwise unchanged."""
        for label, command in (("the wt no-rev diff", self.cmd(pre="git")),
                               ("git.exe", self.cmd(pre="git.exe")),
                               ("-U10", self.cmd(pre="git", middle=SWITCHES + " -U10")),
                               ("-U10 with --no-pager", self.cmd(middle=SWITCHES + " -U10"))):
            with self.subTest(label):
                self.lifted(command)
        for label, command in (("--stat revs", f"git -C {self.wt} diff --stat {A} {B} -- room/rules.py"),
                               ("switches revs", f"git -C {self.wt} diff {SWITCHES} {A} {B} -- room/rules.py")):
            with self.subTest(label):
                self.assertIsNotNone(rules._git_read_operands(command.replace("\\", "/")), command)

    def test_each_pager_free_form_refuses_every_adverse_variant(self):
        """oc#295 (311275, REV 311552): the reds on each of the three forms written without --no-pager, not only the no-rev one.
        The grammar rows are parser refusals on all three; the path rows are the no-rev form's alone (a two-rev read of a main
        config is lifted by design, REV 311647)."""
        forms = {"stat revs": "{pre} -C {where} diff --stat {A} {B} {mid} {tail}",
                 "switches revs": "{pre} -C {where} diff " + SWITCHES + " {A} {B} {mid} {tail}",
                 "no-rev": "{pre} -C {where} diff " + SWITCHES + " {mid} {tail}"}
        plain = self.proj / "_scratch" / "wt" / "plain"
        (plain / "room").mkdir(parents=True)
        alias = self.proj / "_scratch" / "wt" / "alias"
        junction(alias, self.proj)
        good = dict(pre="git", where=self.wt, mid="", tail="-- room/rules.py")
        grammar = (("--paginate", dict(pre="git --paginate")), ("-p", dict(pre="git -p")),
                   ("-c core.pager", dict(pre="git -c core.pager=x")),
                   ("--config-env", dict(pre="git --config-env=core.pager=X")),
                   ("a GIT_PAGER prefix", dict(pre="GIT_PAGER=x git")),
                   ("a chain ;", dict(tail="-- room/rules.py ; echo hi")), ("a chain &&", dict(tail="-- room/rules.py && echo hi")),
                   ("a redirect", dict(tail="-- room/rules.py > out.txt")),
                   ("--ext-diff", dict(mid="--ext-diff")), ("--textconv", dict(mid="--textconv")))
        paths = (("a .. walk", dict(tail="-- ../../../room/rules.py")), ("a sibling dir", dict(where=plain)),
                 ("main", dict(where=self.proj)), ("an alias of main", dict(where=alias)))
        def build(name, **over):
            return forms[name].format(A=A, B=B, **{**good, **over}).replace("  ", " ").replace("\\", "/")
        for name in forms:
            with self.subTest(name, case="the form lifts"):
                self.assertIsNotNone(rules._git_read_operands(build(name)), build(name))
            for label, over in grammar:
                with self.subTest(name, case=label):
                    self.assertIsNone(rules._git_read_operands(build(name, **over)), build(name, **over))
        for name in ("stat revs", "switches revs"):
            with self.subTest(name, case="main is lifted, as before oc#295"):
                self.assertIsNotNone(rules._git_read_operands(build(name, where=self.proj)), build(name, where=self.proj))
            for where in (self.proj, self.wt):
                with self.subTest(name, case="omitting --no-pager keeps the verdict", where=str(where)):
                    kept = self.verdict(build(name, where=where))
                    was = self.verdict(build(name, where=where, pre=NP))
                    self.assertEqual({k: kept[k] for k in ("disposition", "class", "why")},
                                     {k: was[k] for k in ("disposition", "class", "why")}, build(name, where=where))
        with self.subTest("no-rev", case="a .. walk"):       # never lifted; its verdict follows the resolved target
            self.assertIsNone(rules._git_read_operands(build("no-rev", **paths[0][1])), build("no-rev", **paths[0][1]))
        for label, over in grammar + paths[1:]:
            with self.subTest("no-rev", case=label):
                self.asks(build("no-rev", **over))

    def test_the_other_read_verbs_still_require_no_pager(self):
        for command in (f"git hash-object --no-filters -- room/rules.py", f"git ls-files -- room/rules.py",
                        f"git log --oneline --no-show-signature -- room/rules.py",
                        f"git show --no-show-signature --no-textconv --no-ext-diff --format= {A} -- room/rules.py",
                        "git --no-optional-locks -c core.fsmonitor=false status --short"):
            with self.subTest(command):
                self.assertIsNone(rules._git_read_operands(command))
                self.assertIsNotNone(rules._git_read_operands(command.replace("git ", f"{NP} ", 1)), command)

    def test_the_same_operand_in_main_still_asks(self):
        v = self.asks(self.cmd(where=self.proj))
        self.asks(f"{NP} diff {SWITCHES} -- room/rules.py")                 # no -C: the cwd is main
        self.assertIn("an allowed read form", v["why"])
        self.assertIn("-C <_scratch/wt/NAME> diff --no-textconv --no-ext-diff", v["why"])

    def test_orch396_no_pager_after_dash_c_and_the_fenced_rev_diffs_are_lifted(self):
        """The asks behind orch#396 (1086245, 1086257, 1086291): `-C <wt> --no-pager`, a flag before two revs, and one rev."""
        for label, command in (
                ("--no-pager after -C", f"git -C {self.wt} --no-pager diff {SWITCHES} {A} {B} -- room/rules.py"),
                ("two revs and --stat", f"{NP} -C {self.wt} diff {SWITCHES} --stat {A} {B} -- room/rules.py"),
                ("two revs and -U5", f"{NP} -C {self.wt} diff {SWITCHES} -U5 {A} {B} -- room/rules.py room/other.py"),
                ("one rev", f"{NP} -C {self.wt} diff {SWITCHES} {A} -- room/rules.py"),
                ("one rev and --stat", f"{NP} -C {self.wt} diff {SWITCHES} --stat {A} -- room/rules.py"),
                ("one rev, -U3, --no-pager after -C", f"git -C {self.wt} --no-pager diff {SWITCHES} -U3 {A} -- room/rules.py")):
            for chair in ("eng", "oc"):
                with self.subTest(label, chair=chair):
                    self.lifted(command, chair)
                    self.assertIsNotNone(rules._git_read_operands(command.replace("\\", "/")), command)

    def test_orch396_reds_a_range_a_second_flag_main_and_an_unregistered_dir_still_ask(self):
        plain = self.proj / "_scratch" / "wt" / "plain"
        (plain / "room").mkdir(parents=True)
        junction(self.wt / "link", self.proj / "room")
        for label, command in (
                ("a range", f"{NP} -C {self.wt} diff {SWITCHES} {A}..{B} -- room/rules.py"),
                ("a three-dot range", f"{NP} -C {self.wt} diff {SWITCHES} {A}...{B} -- room/rules.py"),
                ("two flags", f"{NP} -C {self.wt} diff {SWITCHES} --stat -U2 {A} {B} -- room/rules.py"),
                ("--stat twice", f"{NP} -C {self.wt} diff {SWITCHES} --stat --stat {A} {B} -- room/rules.py"),
                ("-Ux", f"{NP} -C {self.wt} diff {SWITCHES} -Ux {A} {B} -- room/rules.py"),
                ("--output", f"{NP} -C {self.wt} diff {SWITCHES} --output=x.txt {A} {B} -- room/rules.py"),
                ("--cached", f"{NP} -C {self.wt} diff {SWITCHES} --cached {A} -- room/rules.py"),
                ("three revs", f"{NP} -C {self.wt} diff {SWITCHES} {A} {B} {A} -- room/rules.py"),
                ("a rev with ~{1}", f"{NP} -C {self.wt} diff {SWITCHES} {A}~{{1}} {B} -- room/rules.py"),
                ("one rev in main", f"{NP} -C {self.proj} diff {SWITCHES} {A} -- room/rules.py"),
                ("one rev with no -C", f"{NP} diff {SWITCHES} {A} -- room/rules.py"),
                ("one rev, an unregistered dir", f"{NP} -C {plain} diff {SWITCHES} {A} -- room/rules.py"),
                ("a second --no-pager", f"git -C {self.wt} --no-pager --no-pager diff {SWITCHES} {A} {B} -- room/rules.py"),
                ("a -c after --no-pager", f"git -C {self.wt} --no-pager -c core.pager=x diff {SWITCHES} {A} {B} -- room/rules.py"),
                ("another global after -C", f"git -C {self.wt} --paginate diff {SWITCHES} {A} {B} -- room/rules.py"),
                ("no switches", f"git -C {self.wt} --no-pager diff {A} {B} -- room/rules.py"),
                ("chained", f"git -C {self.wt} --no-pager diff {SWITCHES} {A} {B} -- room/rules.py ; echo hi")):
            with self.subTest(label):
                self.assertIsNone(rules._git_read_operands(command.replace("\\", "/")), command)
                self.asks(command)
        for label, tail in (("a junction out of the tree", "-- link/rules.py"), ("the .git file", "-- .git"),
                            ("a git config path", "-- .git/config"), ("a .. walk", "-- ../../../room/rules.py")):
            with self.subTest("one rev, " + label):
                self.assertIsNone(rules._git_read_operands(f"{NP} -C {self.wt} diff {SWITCHES} {A} {tail}".replace("\\", "/")))

    def test_p23_244_name_status_between_two_revs_is_lifted(self):
        """The asks behind P23-244 (1286895, 1288470, 1289290): a names-only diff whose pathspec names instruction files."""
        tail = "-- canon CLAUDE.md AGENTS.md .canon-manifest.json room/rules.py"
        for where in (self.proj, self.wt):
            for command in (f"{NP} -C {where} diff {SWITCHES} --name-status {A} {B} {tail}",
                            f"git -C {where} --no-pager diff {SWITCHES} --name-status {A} {B} {tail}"):
                for chair in ("eng", "oc"):
                    with self.subTest(command=command, chair=chair):
                        self.lifted(command, chair)
                        self.assertIsNotNone(rules._git_read_operands(command.replace("\\", "/")), command)

    def test_p23_244_reds_name_status_takes_two_revs_the_switches_and_nothing_beside_it(self):
        git_c = f"{NP} -C {self.wt} diff"
        base, tail = f"{git_c} {SWITCHES} --name-status", "-- room/rules.py"
        for label, command in (
                ("one rev", f"{base} {A} {tail}"),
                ("no rev", f"{base} {tail}"),
                ("a range", f"{base} {A}..{B} {tail}"),
                ("with --stat", f"{base} --stat {A} {B} {tail}"),
                ("after --stat", f"{git_c} {SWITCHES} --stat --name-status {A} {B} {tail}"),
                ("with -U2", f"{base} -U2 {A} {B} {tail}"),
                ("-U2 in a rev slot", f"{base} -U2 {A} {tail}"),
                ("twice", f"{base} --name-status {A} {B} {tail}"),
                ("no switches", f"{git_c} --name-status {A} {B} {tail}"),
                ("--textconv for its switch", f"{git_c} --textconv --no-ext-diff --name-status {A} {B} {tail}"),
                ("--ext-diff for its switch", f"{git_c} --no-textconv --ext-diff --name-status {A} {B} {tail}"),
                ("--textconv added", f"{git_c} {SWITCHES} --textconv --name-status {A} {B} {tail}"),
                ("--ext-diff added", f"{base} --ext-diff {A} {B} {tail}"),
                ("--ext-diff in a rev slot", f"{base} --ext-diff {A} {tail}"),
                ("--name-only", f"{git_c} {SWITCHES} --name-only {A} {B} {tail}"),
                ("--output", f"{base} --output=x.txt {A} {B} {tail}"),
                ("chained ;", f"{base} {A} {B} {tail} ; echo hi"),
                ("chained &&", f"{base} {A} {B} {tail} && echo hi"),
                ("redirected", f"{base} {A} {B} {tail} > out.txt"),
                ("piped", f"{base} {A} {B} {tail} | cat")):
            with self.subTest(label):
                self.assertIsNone(rules._git_read_operands(command.replace("\\", "/")), command)
                self.asks(command)

    def test_the_form_as_vals_call_wrote_it_asks_and_names_the_form(self):
        v = self.asks(f"{NP} -C {self.wt} diff -U2 -- room/rules.py")
        self.assertIn("-C <_scratch/wt/NAME> diff --no-textconv --no-ext-diff [--stat|-U<n>] -- <path>", v["why"])

    def test_an_unregistered_directory_asks(self):
        plain = self.proj / "_scratch" / "wt" / "plain"
        plain.mkdir()
        (plain / "room").mkdir()
        nested = self.wt / "room"
        for where in (plain, nested, self.proj / "_scratch" / "wt"):
            with self.subTest(where=str(where)):
                self.asks(self.cmd(where=where))

    def test_a_junction_to_the_worktree_asks(self):
        alias = self.proj / "_scratch" / "wt" / "alias"
        junction(alias, self.wt)
        self.asks(self.cmd(where=alias))

    def test_anything_beyond_the_frozen_grammar_asks(self):
        for label, command in (
                ("-U", self.cmd(middle=SWITCHES + " -U")),
                ("-U1x", self.cmd(middle=SWITCHES + " -U1x")),
                ("--stat=5", self.cmd(middle=SWITCHES + " --stat=5")),
                ("--stat and -U", self.cmd(middle=SWITCHES + " --stat -U2")),
                ("an extra option", self.cmd(middle=SWITCHES + " -w")),
                ("--output", self.cmd(middle=SWITCHES + " --output=x.txt")),
                ("--cached", self.cmd(middle=SWITCHES + " --cached")),
                ("no --no-ext-diff", f"{NP} -C {self.wt} diff --no-textconv -- room/rules.py"),
                ("no --no-textconv", f"{NP} -C {self.wt} diff --no-ext-diff -- room/rules.py"),
                ("a rev without the switches", f"{NP} -C {self.wt} diff {A} -- room/rules.py"),
                ("no --", self.cmd(tail="room/rules.py")),
                ("a flag as a path", self.cmd(tail="-- -x room/rules.py")),
                ("a second -C", f"{NP} -C {self.wt} -C {self.wt} diff {SWITCHES} -- room/rules.py"),
                ("a -c before diff", f"{NP} -c core.pager=x -C {self.wt} diff {SWITCHES} -- room/rules.py"),
                ("--paginate", self.cmd(pre="git --paginate")),
                ("-p", self.cmd(pre="git -p")),
                ("a pager config", self.cmd(pre="git -c core.pager=x")),
                ("--config-env", self.cmd(pre="git --config-env=core.pager=X")),
                ("an env prefix", "GIT_PAGER=x " + self.cmd(pre="git")),
                ("--no-pager twice", self.cmd(pre="git --no-pager --no-pager")),
                ("a word before --no-pager", self.cmd(pre="git --no-optional-locks --no-pager")),
                ("chained", self.cmd() + " ; echo hi"),
                ("piped", self.cmd() + " | cat"),
                ("redirected", self.cmd() + " > out.txt"),
                ("a binary named git elsewhere", self.cmd(pre="C:/evil/git.exe --no-pager"))):
            with self.subTest(label):
                self.asks(command)

    def test_a_word_the_resolver_cannot_place_is_not_lifted_and_names_no_config_path(self):
        """Like the older forms' rows: no config path is named, so there is nothing to ask about, and nothing is lifted."""
        for tail in ("--", "-- room/rules.*", "-- :(top)room/rules.py", "-- $(echo room/rules.py)"):
            with self.subTest(tail=tail):
                self.assertIsNone(rules._git_read_operands(self.cmd(tail).replace("\\", "/")))
                self.assertEqual(self.verdict(self.cmd(tail))["class"], "default")

    def test_an_operand_that_leaves_the_tree_or_names_a_git_entry_asks(self):
        junction(self.wt / "link", self.proj / "room")
        for label, tail in (("a .. walk to main", "-- ../../../room/rules.py"),
                            ("an absolute path in main", f"-- {self.proj / 'room' / 'rules.py'}".replace("\\", "/")),
                            ("a junction out of the tree", "-- link/rules.py"),
                            ("the worktree's .git file", "-- .git"),
                            ("a git config path", "-- .git/config"),
                            ("the worktree's config.worktree", "-- .git/config.worktree"),
                            ("the admin dir's config.worktree",
                             f"-- {self.proj / '.git' / 'worktrees' / 'w1' / 'config.worktree'}".replace("\\", "/"))):
            with self.subTest(label):
                self.assertIsNone(rules._git_read_operands(self.cmd(tail).replace("\\", "/")))      # not lifted
        self.asks(self.cmd(f"-- {self.proj / 'room' / 'rules.py'}"))      # and the cwd-named one still asks

    def test_the_lift_parses_for_a_registered_worktree(self):
        operands, where = rules._git_read_operands(self.cmd("-- room/rules.py room/other.py").replace("\\", "/"))
        self.assertEqual((operands, rules.resolve.real(where)), ({"room/rules.py", "room/other.py"}, rules.resolve.real(self.wt)))


class EffectiveOperands(Tree):
    """A lifted read with -C judges its operands under that dir: secrets and the key store hold there too."""

    def setUp(self):
        super().setUp()
        home = self.proj / "owner"
        self.keys = home / "AppData" / "Local" / "TSaR" / "keys"
        (self.keys / "owner__repo").mkdir(parents=True)
        (self.keys / "owner__repo" / "key").write_text("PRIVATE")
        (self.proj / "plain").mkdir()
        (self.proj / "plain" / "ok.txt").write_text("fine")
        self.base = self.proj / "base"
        self.base.mkdir()
        junction(self.base / "k", self.keys)
        junction(self.base / "p", self.proj / "plain")
        env = mock.patch.dict(os.environ, {"USERPROFILE": str(home), "HOME": str(home),
                                           "LOCALAPPDATA": str(home / "AppData" / "Local")})
        env.start()
        self.addCleanup(env.stop)

    def test_a_relative_operand_that_is_the_key_store_under_dash_c_is_denied(self):
        for tail in (f"diff --stat {A} {B} -- k/owner__repo/key", f"hash-object --no-filters -- k/owner__repo/key",
                     f"ls-files -- k/owner__repo/key", f"diff {SWITCHES} {A} {B} -- k/owner__repo/key",
                     f"diff {SWITCHES} --name-status {A} {B} -- k/owner__repo/key"):
            for chair in ("eng", "oc"):
                with self.subTest(tail=tail, chair=chair):
                    self.denied(f"{NP} -C {self.base} {tail}", chair)

    def test_the_same_relative_operand_to_a_plain_dir_is_not_denied(self):
        for tail in (f"diff --stat {A} {B} -- p/ok.txt", "hash-object --no-filters -- p/ok.txt", "ls-files -- p/ok.txt"):
            with self.subTest(tail=tail):
                self.assertNotEqual(self.verdict(f"{NP} -C {self.base} {tail}")["class"], "secret")

    def test_a_no_rev_diff_that_is_not_lifted_still_has_its_operands_judged_under_dash_c(self):
        """An operand that leaves a registered tree (a junction to the key store, a .. walk) is not lifted, and the secret is
        still found where git would read it."""
        junction(self.wt / "k", self.keys)
        walk = "../../../owner/AppData/Local/TSaR/keys/owner__repo/key"
        for tail in ("-- k/owner__repo/key", f"-- {walk}"):
            for where in (self.wt, self.proj / "_scratch" / "wt" / "plain"):
                (self.proj / "_scratch" / "wt" / "plain").mkdir(exist_ok=True)
                with self.subTest(tail=tail, where=str(where)):
                    self.assertIsNone(rules._git_read_operands(f"{NP} -C {where} diff {SWITCHES} {tail}".replace("\\", "/")))
                    if where == self.wt or tail == f"-- {walk}":
                        self.denied(f"{NP} -C {where} diff {SWITCHES} {tail}")

    def test_a_cwd_form_without_dash_c_is_unchanged(self):
        self.assertNotEqual(self.verdict(f"{NP} ls-files -- plain/ok.txt")["class"], "secret")


if __name__ == "__main__":
    unittest.main()
