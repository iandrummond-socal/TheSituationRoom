"""P20-7 (orch#334): the Desk's git in its own repo root or a registered worktree of it (rules._desk_repo_git), and a commit
from a shell whose cwd is such a worktree (rules._git_push_grant).

A real temp repo with a real `git worktree add`, patched in as the project and the workspace. Verbs that rules.toml escalates
(checkout, stash, branch) are judged through Rules.evaluate; the helper is also called directly for the shape checks.

    python -m unittest room.tests.test_desk_repo_git
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, rules, worktrees
from room.tests.test_gitdiff_wt import git
from room.tests.test_roles import Frozen


class DeskRepoGit(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(os.path.realpath(tmp.name))
        self.proj = self.base / "proj"
        (self.proj / "room").mkdir(parents=True)
        (self.proj / "room" / "ordinary.py").write_text("x\n")
        git(self.proj, "init", "-q")
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-q", "-m", "init")
        self.wt = self.proj / "_scratch" / "wt" / "w1"
        git(self.proj, "worktree", "add", "-q", str(self.wt), "-b", "w1")
        for name in ("PROJECT_DIR", "REPO"):
            patch = mock.patch.object(config, name, self.proj)
            patch.start()
            self.addCleanup(patch.stop)
        self.held = ("DESK",)
        self.root = str(self.proj).replace("\\", "/")
        self.w1 = str(self.wt).replace("\\", "/")
        self.outside = "C:/outside/x" if os.name == "nt" else os.path.realpath("/tmp/outside/x")   # an absolute path off the repo

    def call(self, command, cwd=None, held=None, workspace=None):
        return rules._desk_repo_git("Bash", {"command": command}, self.held if held is None else held,
                                    str(cwd or self.proj), str(workspace or self.proj))

    def test_the_listed_verbs_pass_at_the_root_and_in_a_registered_worktree(self):
        for where in (self.root, self.w1):
            for tail in ("status --short", "log --oneline -5", "diff --stat", "add -- room/ordinary.py",
                         "mv room/ordinary.py room/other.py", "branch -d old", "checkout w1", "switch w1", "merge --no-ff w1",
                         "rebase main", "rebase --continue", "stash list", "fetch origin", "pull origin main",
                         "worktree prune", "worktree list"):
                with self.subTest(f"{where} {tail}"):
                    self.assertTrue(self.call(f"git -C {where} {tail}"), tail)

    def test_stash_writes_pass_in_a_worktree_only_and_a_bare_stash_never(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        for tail in ("stash push -u -m tag", f"stash apply {sha}"):
            self.assertTrue(self.call(f"git -C {self.w1} {tail}"), tail)
            self.assertIsNone(self.call(f"git -C {self.root} {tail}"), tail)
        for tail in ("stash pop", "stash apply", "stash apply stash@{0}", f"stash apply {sha} extra", "stash apply abc123"):
            for where in (self.root, self.w1):
                self.assertIsNone(self.call(f"git -C {where} {tail}"), tail)
        for where in (self.root, self.w1):
            self.assertIsNone(self.call(f"git -C {where} stash"))

    def test_only_a_bare_git_or_git_exe_is_the_first_word(self):
        self.assertTrue(self.call(f"git.exe -C {self.w1} status --short"))
        for first in ('"C:/Program Files/Git/cmd/git.exe"', "C:/Program Files/Git/cmd/git.exe", "C:/evil/git", '"git"'):
            self.assertIsNone(self.call(f"{first} -C {self.w1} status --short"), first)

    def test_the_cwd_form_works_in_a_registered_worktree(self):
        self.assertTrue(self.call("git status --short", cwd=self.wt))
        self.assertTrue(self.call("git rebase main", cwd=self.wt))

    def test_worktree_add_and_remove_name_a_directory_directly_under_wt(self):
        self.assertTrue(self.call(f"git -C {self.root} worktree add {self.root}/_scratch/wt/w2 -b w2 HEAD"))
        self.assertTrue(self.call(f"git -C {self.root} worktree remove {self.w1}"))
        self.assertTrue(self.call(f"git -C {self.root} worktree add _scratch/wt/w2 -b w2 HEAD"))          # a clean relative form resolves under the drawer
        self.assertTrue(self.call(f"git -C {self.root} worktree remove _scratch/wt/w1"))
        self.assertTrue(self.call(f"git -C {self.root} worktree move {self.w1} {self.root}/_scratch/wt/w9"))
        for bad in ("worktree add other -b w3 HEAD", "worktree add _scratch/elsewhere -b w3", "worktree remove other",
                    "worktree remove _scratch/elsewhere", f"worktree move {self.w1} other", f"worktree move {self.w1}",
                    f"worktree remove {self.w1} extra", f"worktree add {self.root}/_scratch/wt/w2 a b", "worktree add",
                    f"worktree add -B w3 {self.root}/_scratch/wt/w2", "worktree list extra"):
            with self.subTest(bad):
                self.assertIsNone(self.call(f"git -C {self.root} {bad}"), bad)
                self.assertIsNone(self.call(f"git {bad}", cwd=self.wt), bad)
        for bad in (f"{self.root}/elsewhere", f"{self.root}/_scratch/wt/w2/deep", f"{self.base}/outside"):
            with self.subTest(bad):
                self.assertIsNone(self.call(f"git -C {self.root} worktree add {bad} -b w3 HEAD"))
                self.assertIsNone(self.call(f"git -C {self.root} worktree remove {bad}"))

    def test_a_non_desk_seat_is_refused(self):
        for held in (("ENG",), ("QCA",), ("VAL",), ()):
            with self.subTest(held):
                self.assertIsNone(self.call(f"git -C {self.w1} status --short", held=held))

    def test_a_path_outside_the_repos_worktrees_is_refused(self):
        other = self.base / "other"
        other.mkdir()
        git(other, "init", "-q")
        (other / "f").write_text("x\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "init")
        foreign = other / "_scratch" / "wt" / "f1"
        git(other, "worktree", "add", "-q", str(foreign), "-b", "f1")
        plain = self.proj / "_scratch" / "wt" / "plain"
        plain.mkdir()
        for label, where in (("another repo", other), ("another repo's worktree", foreign), ("a plain folder", plain),
                             ("a subfolder of the repo", self.proj / "room"), ("the wt root", self.proj / "_scratch" / "wt"),
                             ("dotdot", f"{self.root}/room/.."), ("relative", "room")):
            with self.subTest(label):
                self.assertIsNone(self.call(f"git -C {str(where).replace(chr(92), '/')} status --short"))
        self.assertIsNone(self.call("git status --short", cwd=other))
        self.assertIsNone(self.call(f"git -C {self.w1} status --short", workspace=self.base / "elsewhere"))

    def test_force_exec_config_output_and_url_flags_are_refused(self):
        for tail in ("add -f room/x", "add --force room/x", "rm -f room/x", "rm --cached -- room/ordinary.py", "branch -D old", "branch -M main w1",
                     "branch -C main w2", "checkout --pathspec-from-file=list.txt", "checkout --ignore-other-worktrees w1",
                     "worktree add /projects/sample/tsar/_scratch/wt/w2 -b w2 HEAD", "branch -fd old", "rebase -x calc main",
                     "rebase --exec calc main", "fetch --upload-pack=calc origin", "pull --receive-pack=calc origin",
                     "diff --output=out.txt", "diff --ext-diff", "log --textconv", "merge --no-verify w1", "checkout -- room/ordinary.py",
                     "stash drop", "stash clear", "fetch https://example.com/r.git", "add ../outside", f"add {self.outside}",
                     "worktree add -f ../x", "-c core.fsmonitor=calc status", "status ; calc", "status $x"):
            with self.subTest(tail):
                self.assertIsNone(self.call(f"git -C {self.w1} {tail}"), tail)

    def test_commit_and_push_and_reset_are_not_this_functions(self):
        for tail in ("commit -m x -- room/ordinary.py", "push origin HEAD", "reset --hard", "clean -fd", "config user.name x"):
            with self.subTest(tail):
                self.assertIsNone(self.call(f"git -C {self.w1} {tail}"))


class DistroRepoGit(Frozen):
    """worktrees.DISTRO_REPO: its main checkout and its linked worktrees directly under the project's wt root take the Desk's
    local verbs (never fetch or pull) and a path-scoped commit; no other distro path, and no other caller of _registered_worktree."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(os.path.realpath(tmp.name))
        self.proj, self.dist = self.base / "proj", self.base / "dist"
        for repo in (self.proj, self.dist):
            (repo / "room").mkdir(parents=True)
            (repo / "room" / "ordinary.py").write_text("x\n")
            git(repo, "init", "-q")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "init")
        self.d1 = self.proj / "_scratch" / "wt" / "d1"
        git(self.dist, "worktree", "add", "-q", str(self.d1), "-b", "d1")
        self.root, self.droot = (str(p).replace("\\", "/") for p in (self.proj, self.dist))
        self.w = str(self.d1).replace("\\", "/")
        for obj, name, value in ((config, "PROJECT_DIR", self.proj), (config, "REPO", self.proj), (worktrees, "DISTRO_REPO", self.droot)):
            patch = mock.patch.object(obj, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, command, held=("DESK",)):
        return rules._desk_repo_git("Bash", {"command": command}, held, str(self.proj), str(self.proj))

    def test_local_verbs_pass_in_the_distro_worktree_and_at_its_root_but_fetch_and_pull_do_not(self):
        for where in (self.w, self.droot):
            for tail in ("status --short", "log --oneline -5", "diff --stat", "add -- room/ordinary.py", "checkout d1", "worktree list"):
                with self.subTest(f"{where} {tail}"):
                    self.assertIn("distro repo", self.call(f"git -C {where} {tail}"))
            for tail in ("fetch origin", "pull origin main"):
                with self.subTest(f"{where} {tail}"):
                    self.assertIsNone(self.call(f"git -C {where} {tail}"))
        self.assertTrue(self.call(f"git -C {self.root} fetch origin"))          # the project's own repo is unchanged

    def test_stash_follows_the_project_rule_and_a_non_desk_seat_is_refused(self):
        self.assertTrue(self.call(f"git -C {self.w} stash push -u -m tag"))
        self.assertIsNone(self.call(f"git -C {self.droot} stash push -u -m tag"))
        self.assertTrue(self.call(f"git -C {self.droot} stash list"))
        self.assertIsNone(self.call(f"git -C {self.w} status --short", held=("ENG",)))

    def test_only_a_distro_worktree_directly_under_the_wt_root_with_its_back_pointer_counts(self):
        outside = self.base / "out" / "d2"
        git(self.dist, "worktree", "add", "-q", str(outside), "-b", "d2")
        plant = self.proj / "_scratch" / "wt" / "plant"
        plant.mkdir()
        admin = str(self.dist / ".git" / "worktrees" / "d1").replace("\\", "/")
        (plant / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
        for where in (outside, plant, self.dist / "room"):
            with self.subTest(where):
                self.assertIsNone(self.call(f"git -C {str(where).replace(chr(92), '/')} status --short"))
        self.assertFalse(rules._registered_worktree(str(self.d1)))                      # VAL, checkout and stash rows stay the project's
        self.assertTrue(rules._registered_worktree(str(self.d1), distro=True))

    def test_a_path_scoped_commit_in_the_distro_worktree_is_allowed_and_denied_without_the_distro(self):
        rule = rules.Rules(config.RULES, roles_of=lambda c: ("DESK",), permissions_of=lambda c: ("git_push",))
        command = f"git -C {self.w} commit -m 'fixture' -- room/ordinary.py"
        self.assertEqual(rule.evaluate("Bash", {"command": command}, str(self.proj), str(self.proj), chair="desk")["disposition"], "allow")
        with mock.patch.object(worktrees, "DISTRO_REPO", str(self.base / "none")):
            self.assertEqual(rule.evaluate("Bash", {"command": command}, str(self.proj), str(self.proj), chair="desk")["disposition"], "deny")


class CommitFromWorktreeCwd(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proj = pathlib.Path(os.path.realpath(tmp.name)) / "proj"
        (self.proj / "room").mkdir(parents=True)
        (self.proj / "room" / "ordinary.py").write_text("x\n")
        git(self.proj, "init", "-q")
        git(self.proj, "add", "-A")
        git(self.proj, "commit", "-q", "-m", "init")
        self.wt = self.proj / "_scratch" / "wt" / "w1"
        git(self.proj, "worktree", "add", "-q", str(self.wt), "-b", "w1")
        for name in ("PROJECT_DIR", "REPO"):
            patch = mock.patch.object(config, name, self.proj)
            patch.start()
            self.addCleanup(patch.stop)

    def commit(self, cwd, workspace=None, command="git commit -m 'fixture' -- room/ordinary.py"):
        rule = rules.Rules(config.RULES, roles_of=lambda c: ("DESK",), permissions_of=lambda c: ("git_push",))
        got = rule.evaluate("Bash", {"command": command}, str(cwd), str(workspace or self.proj), chair="desk")
        return got["disposition"]

    def test_a_bare_commit_from_a_registered_worktree_cwd_is_allowed(self):
        self.assertEqual(self.commit(self.wt), "allow")

    def test_the_cwd_form_stays_refused_elsewhere_and_f_is_refused_in_a_worktree(self):
        self.assertEqual(self.commit(self.proj / "room"), "deny")
        self.assertEqual(self.commit(self.wt, workspace=self.proj / "room"), "deny")
        self.assertEqual(self.commit(self.wt, command="git commit -F _scratch/msg.txt -- room/ordinary.py"), "deny")


if __name__ == "__main__":
    unittest.main()
