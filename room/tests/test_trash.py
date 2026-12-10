"""Trash moves a named path from the room's project into main's trash/: every chair, no grant, the fences are the gate."""
import json
import os
import pathlib
import shutil
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from room import config, resolve, rules, scaffold, trash
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule


class TrashMove(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(os.path.realpath(temp.name))     # the real spelling: /var is a link on macOS
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.wt = self.repo / "_scratch" / "wt" / "mine"
        self.other = self.repo / "_scratch" / "wt" / "theirs"
        for tree, name in ((self.wt, "mine"), (self.other, "theirs")):
            gitdir = self.repo / ".git" / "worktrees" / name
            gitdir.mkdir(parents=True)
            (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
            tree.mkdir(parents=True)
            (tree / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        for patcher in (patch.object(resolve, "_homes", return_value=[]),
                        patch.object(config, "STATE", self.root / "state"),
                        patch.object(config, "CHAIRS_ROOT", self.root / "chairs")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def move(self, path, bound=None):
        return trash.move(str(path), bound=[self.wt] if bound is None else bound, project=self.repo)

    def write(self, path, text="keep"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def refused(self, path, pattern=None, **kw):
        with self.assertRaisesRegex(trash.TrashError, pattern or ".") as caught:
            self.move(path, **kw)
        self.assertTrue(pathlib.Path(path).exists(), caught.exception)

    def test_moves_one_file_into_the_repos_trash_and_makes_it_ignore_everything(self):
        source = self.write(self.repo / "notes.txt")
        out = self.move(source)
        self.assertFalse(source.exists())
        moved = pathlib.Path(out["destination"])
        self.assertEqual(moved.read_text(encoding="utf-8"), "keep")
        self.assertEqual(moved.parent, (self.repo / "trash").resolve())
        self.assertEqual((self.repo / "trash" / ".gitignore").read_text(encoding="utf-8"), "*\n")
        self.assertEqual(out["source"], resolve.real(str(source)))

    def test_the_caller_brings_no_workspace_role_or_grant(self):
        import inspect
        self.assertEqual(list(inspect.signature(trash.move).parameters), ["source", "bound", "project", "lifted"])
        self.move(self.write(self.repo / "a.txt"), bound=[])         # a chair with no binding, a read-only seat, a runtime work/ folder

    def test_a_bound_worktree_source_lands_in_the_main_trash_and_the_bytes_outlive_the_worktree(self):
        source = self.write(self.wt / "src" / "tracked.py", "bytes")
        out = self.move(source)
        self.assertFalse(source.exists())
        self.assertEqual(pathlib.Path(out["destination"]).parent, (self.repo / "trash").resolve())
        shutil.rmtree(self.wt)
        self.assertEqual(pathlib.Path(out["destination"]).read_text(encoding="utf-8"), "bytes")

    def test_another_chairs_an_unbound_and_a_stale_worktree_are_refused_through_mains_prefix(self):
        self.refused(self.write(self.other / "x.txt"), "not bound to this chair")
        self.refused(self.write(self.wt / "y.txt"), "not bound to this chair", bound=[])
        self.refused(self.write(self.wt / "z.txt"), "not bound to this chair", bound=[self.other])
        self.refused(self.other, "not bound to this chair")
        self.refused(self.repo / "_scratch" / "wt", "not bound to this chair")
        self.move(self.write(self.wt / "ok.txt"))

    def test_a_worktree_root_is_not_a_source(self):
        self.refused(self.wt, "root is not a delete source")

    def test_a_worktree_root_holding_a_git_is_refused_even_to_a_holder_but_a_stale_empty_dir_is_not(self):
        """G100: only a directory that holds a .git is a worktree root; a stale directory under _scratch/wt is an ordinary source to a
        Delete holder (lifted) and still refused to everyone else."""
        for root in (self.wt, self.other):
            with self.subTest(root=root.name), self.assertRaisesRegex(trash.TrashError, "not a delete source"):
                trash.move(str(root), bound=[], project=self.repo, lifted=True)
            self.assertTrue(root.exists())
        stale = self.repo / "_scratch" / "wt" / "stale"
        stale.mkdir()
        with self.assertRaisesRegex(trash.TrashError, "not bound to this chair"):
            trash.move(str(stale), bound=[self.wt], project=self.repo)                           # not a holder
        self.assertTrue(stale.exists())
        out = trash.move(str(stale), bound=[], project=self.repo, lifted=True)                   # a holder
        self.assertFalse(stale.exists())
        self.assertEqual(pathlib.Path(out["destination"]).parent, (self.repo / "trash").resolve())

    def test_another_room_s_repo_and_anything_outside_the_project_are_refused(self):
        foreign = self.root / "other_room"
        (foreign / ".git").mkdir(parents=True)
        self.refused(self.write(foreign / "x.txt"), "inside this room's project")
        self.refused(self.write(self.root / "loose" / "x.txt"), "inside this room's project")

    def test_a_file_inside_a_nested_repo_is_refused_not_trashed_into_the_nested_trash(self):
        nested = self.repo / "vendor" / "lib"
        (nested / ".git").mkdir(parents=True)
        for source in (self.write(nested / "notes.txt"), self.write(nested / "src" / "a.py")):
            with self.subTest(source=source.name):
                self.refused(source, "nested repository")
        self.assertFalse((nested / "trash").exists())

    def test_a_file_in_a_nested_repo_whose_git_is_a_pointer_file_is_refused_the_same_way(self):
        nested = self.repo / "vendor" / "linked"
        (nested / "real" / ".git").mkdir(parents=True)
        (nested / "gd").mkdir()
        (nested / "gd" / "commondir").write_text("../real/.git\n", encoding="utf-8")
        (nested / ".git").write_text(f"gitdir: {nested / 'gd'}\n", encoding="utf-8")
        self.refused(self.write(nested / "notes.txt"), "nested repository")
        self.assertFalse((nested / "real" / "trash").exists())

    def test_main_fences_refuse_without_moving(self):
        for rel in (".git/config", "canon/a.md", "room/rules.toml", "room/models.py", "trash/old.txt"):
            with self.subTest(rel=rel):
                self.refused(self.write(self.repo / rel))
        for rel in ("canon", "room", ".git"):
            (self.repo / rel).mkdir(exist_ok=True)
            with self.subTest(directory=rel):
                self.refused(self.repo / rel)
        self.refused(self.repo)

    def test_a_delete_holder_lifts_main_canon_and_room_and_nothing_else(self):
        for rel in ("canon/a.md", "room/models.py"):
            with self.subTest(rel=rel):
                out = trash.move(str(self.write(self.repo / rel)), bound=[], project=self.repo, lifted=True)
                self.assertEqual(pathlib.Path(out["destination"]).parent, (self.repo / "trash").resolve())
        kept = self.write(self.repo / "room" / "sub" / "a.py")
        trash.move(str(kept.parent), bound=[], project=self.repo, lifted=True)           # a whole directory of ordinary source
        for source in (self.repo, self.repo / ".git", self.write(self.repo / "trash" / "old.txt"),
                       self.write(self.repo / "CLAUDE.md"), self.write(self.repo / "room" / "n" / ".git" / "c").parent.parent):
            with self.subTest(source=source.name):
                with self.assertRaises(trash.TrashError):
                    trash.move(str(source), bound=[], project=self.repo, lifted=True)
                self.assertTrue(pathlib.Path(source).exists())
        self.refused(self.write(self.repo / "canon" / "b.md"))                           # without the lift main's canon/ is still fenced

    def test_the_delete_flag_drops_the_trash_fence_alone(self):
        path = resolve.real(str(self.write(self.repo / "trash" / "old.txt")))
        kind, main = trash.repo_of(path)
        self.assertEqual(trash.fenced(path, kind, main, lifted=True), "trash/ is already the trash")
        self.assertIsNone(trash.fenced(path, kind, main, lifted=True, delete=True))
        for fenced_path in (self.repo, self.repo / ".git" / "config"):               # the root and .git stay fenced for a delete
            self.assertTrue(trash.fenced(resolve.real(str(fenced_path)), kind, main, lifted=True, delete=True))

    def test_a_delete_holder_trashes_the_content_of_any_worktree_and_a_non_holder_cannot(self):
        theirs = self.write(self.other / "src" / "x.py")
        self.refused(theirs, "not bound to this chair")                                     # the non-holder, bound elsewhere or nowhere
        self.refused(theirs, "not bound to this chair", bound=[])
        trash.move(str(theirs), bound=[], project=self.repo, lifted=True)                   # a holder needs no binding of its own
        self.assertFalse(theirs.exists())
        trash.move(str(self.write(self.wt / "src" / "y.py")), bound=[self.other], project=self.repo, lifted=True)

    def test_no_chair_trashes_a_worktree_root_or_a_protected_descendant_in_any_worktree(self):
        nested = self.write(self.other / "deep" / "inner" / ".git" / "config").parent.parent
        for source in (self.other, self.wt, self.repo / "_scratch" / "wt", self.other / ".git", nested):
            with self.subTest(source=str(source), holder=True):
                with self.assertRaises(trash.TrashError):
                    trash.move(str(source), bound=[], project=self.repo, lifted=True)
                self.assertTrue(pathlib.Path(source).exists())
        for source in (self.other, self.other / ".git", nested):
            with self.subTest(source=str(source), holder=False):
                self.refused(source)

    def test_a_worktree_fences_only_git_and_directories_containing_it(self):
        self.refused(self.wt / ".git", "\\.git")
        self.refused(self.write(self.wt / "deep" / "inner" / ".git" / "config").parent.parent, "containing .git")
        self.move(self.write(self.wt / "room" / "x.py"))      # main's room/ fence is main's alone
        self.move(self.write(self.wt / "canon" / "x.md"))

    def test_a_directory_containing_git_is_refused_whatever_its_case(self):
        for number, name in enumerate((".git", ".GIT")):
            with self.subTest(name=name):
                source = self.repo / f"nested_{number}"
                (source / "project" / name).mkdir(parents=True)
                self.refused(source, "containing .git")

    def test_a_live_config_surface_and_a_parent_holding_one_are_refused(self):
        self.refused(self.write(self.repo / "CLAUDE.md"), "config surface")
        self.refused(self.write(self.repo / ".mcp.json", "{}"), "config surface")
        parent = self.repo / "tools"
        self.write(parent / "ok.txt")
        self.write(parent / "deep" / ".claude" / "settings.json", "{}")
        self.refused(parent, "holding a live config surface")
        self.move(self.write(self.repo / "tools2" / "ok.txt"))
        self.move(parent / "ok.txt")                          # a sibling file of the protected one is fine

    def test_a_worktree_with_a_broken_git_pointer_is_refused(self):
        (self.wt / ".git").write_text("gitdir: " + str(self.root / "nowhere") + "\n", encoding="utf-8")
        self.refused(self.write(self.wt / "x.txt"), "pointer")

    def test_the_room_secrets_and_what_holds_them_are_refused(self):
        inside = self.repo / "keep"
        with patch.object(config, "STATE", inside / "state"), patch.object(config, "CHAIRS_ROOT", inside / "chairs"):
            self.refused(self.write(inside / "state" / "room.token"), "secret")
            self.refused(inside, "secret")                  # a directory holding the state folder
            self.move(self.write(self.repo / "plain.txt"))

    def test_a_registered_rooms_retired_home_is_refused(self):
        home = self.repo / "retired"
        pair = (resolve.real(str(home / "state")), resolve.real(str(home / "chairs")))
        with patch.object(resolve, "_homes", return_value=[pair]):
            self.refused(self.write(home / "state" / "room.db"), "secret")
            self.refused(home, "secret")

    def test_trash_that_is_a_junction_is_refused(self):
        target = self.root / "real_target"
        target.mkdir()
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(self.repo / "trash"))
        except (ImportError, OSError):
            self.skipTest("no junction here")
        source = self.write(self.repo / "a.txt")
        self.refused(source, "link or junction")
        self.assertEqual(list(target.iterdir()), [])

    def test_a_trash_path_that_is_a_file_is_refused(self):
        self.write(self.repo / "trash", "not a directory")
        self.refused(self.write(self.repo / "a.txt"), "not a directory")

    def test_a_link_in_the_source_path_is_refused(self):
        real = self.write(self.root / "outside" / "x.txt").parent
        try:
            import _winapi
            _winapi.CreateJunction(str(real), str(self.repo / "j"))
        except (ImportError, OSError):
            self.skipTest("no junction here")
        self.refused(self.repo / "j" / "x.txt", "link or junction")

    def test_relative_traversal_and_missing_sources_are_refused(self):
        for source in ("notes.txt", str(self.repo / ".." / "x"), str(self.repo / "missing.txt"), 5, None):
            with self.subTest(source=source), self.assertRaises(trash.TrashError):
                trash.move(source, project=self.repo)

    def test_a_move_stamps_the_top_level_entry_now_but_not_the_files_inside_it(self):
        old = time.time() - 400 * 86400
        lone = self.write(self.repo / "old.txt")
        tree = self.write(self.repo / "tree" / "child.txt")
        for path in (lone, tree, tree.parent):
            os.utime(path, (old, old))
        for source in (lone, tree.parent):
            moved = pathlib.Path(self.move(source)["destination"])
            self.assertLess(time.time() - moved.stat().st_mtime, 120, moved)
        self.assertEqual(int((pathlib.Path(moved) / "child.txt").stat().st_mtime), int(old))

    def test_a_failed_retention_stamp_moves_nothing(self):
        source = self.write(self.repo / "a.txt")
        with patch.object(trash.os, "utime", side_effect=OSError("denied")):
            self.refused(source, "retention stamp failed; nothing moved")
        self.assertEqual(list((self.repo / "trash").iterdir()), [self.repo / "trash" / ".gitignore"])

    def test_a_failed_rename_leaves_the_source_in_place_with_a_fresh_mtime_and_says_so(self):
        source = self.write(self.repo / "a.txt")
        old = time.time() - 400 * 86400
        os.utime(source, (old, old))
        with patch.object(trash.os, "rename", side_effect=OSError("busy")):
            self.refused(source, "nothing moved, though the source's mtime was refreshed")
        self.assertLess(time.time() - source.stat().st_mtime, 120)


NOW = 1_800_000_000.0
DAY = 86400


class TrashPrune(unittest.TestCase):
    """prune: regular files past the cutoff whose top-level entry is also past it; dry run by default; nothing else ever."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(os.path.realpath(temp.name))     # the real spelling: /var is a link on macOS
        self.repo = self.root / "repo"
        self.trash = self.repo / "trash"
        self.trash.mkdir(parents=True)
        patcher = patch.object(resolve, "_homes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, rel, days, text="x" * 10):
        path = self.trash / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.age(path, days)
        return path

    def age(self, path, days):
        os.utime(path, (NOW - days * DAY,) * 2)

    def prune(self, **kw):
        return trash.prune(project=self.repo, now=NOW, **kw)

    def tree(self):
        """An old file, a fresh file, an old directory (old child, old nested child, fresh child), a fresh directory with an old child."""
        self.put(".gitignore", 90, "*\n")
        self.put("old.txt", 40)
        self.put("new.txt", 5)
        self.put("olddir/a.txt", 60)
        self.put("olddir/sub/b.txt", 61)
        self.put("olddir/fresh.txt", 2)
        self.put("newdir/ancient.txt", 300)
        for d in (self.trash / "olddir" / "sub", self.trash / "olddir", self.trash / "newdir"):
            self.age(d, 45 if d.name != "newdir" else 1)

    def test_a_dry_run_counts_the_eligible_files_and_changes_nothing(self):
        self.tree()
        before = sorted(p.relative_to(self.trash).as_posix() for p in self.trash.rglob("*"))
        out = self.prune()
        self.assertEqual((out["dry_run"], out["candidates"], out["deleted"]), (True, {"files": 3, "bytes": 30}, {"files": 0, "bytes": 0}))
        self.assertEqual(out["kept_in_window"], 2)             # new.txt and newdir: a young top-level entry shields its old child
        self.assertEqual(sorted(p.relative_to(self.trash).as_posix() for p in self.trash.rglob("*")), before)

    def test_execute_unlinks_only_the_eligible_files_and_leaves_every_directory_and_the_gitignore(self):
        self.tree()
        out = self.prune(execute=True)
        self.assertEqual((out["deleted"], out["skipped"], out["errors"]), ({"files": 3, "bytes": 30}, [], []))
        left = sorted(p.relative_to(self.trash).as_posix() for p in self.trash.rglob("*"))
        self.assertEqual(left, [".gitignore", "new.txt", "newdir", "newdir/ancient.txt", "olddir", "olddir/fresh.txt", "olddir/sub"])

    def test_the_thirty_day_boundary_keeps_a_file_exactly_at_the_cutoff(self):
        self.put("edge.txt", 30)
        self.put("past.txt", 30 + 1 / DAY)
        self.assertEqual(self.prune(execute=True)["deleted"]["files"], 1)
        self.assertEqual(sorted(p.name for p in self.trash.iterdir()), ["edge.txt"])

    def test_a_junction_is_never_entered_and_what_it_points_at_survives(self):
        outside = self.root / "outside"
        outside.mkdir()
        victim = outside / "v.txt"
        victim.write_text("keep", encoding="utf-8")
        self.age(victim, 400)
        self.put("olddir/a.txt", 60)
        try:
            import _winapi
            _winapi.CreateJunction(str(outside), str(self.trash / "olddir" / "j"))
        except (ImportError, OSError):
            self.skipTest("no junction here")
        self.age(self.trash / "olddir", 60)
        out = self.prune(execute=True)
        self.assertEqual((victim.read_text(encoding="utf-8"), out["deleted"]["files"]), ("keep", 1))
        self.assertEqual(len(out["skipped"]), 1)
        self.assertIn("link, junction", out["skipped"][0])

    def test_trash_that_is_a_file_is_refused_and_a_missing_one_is_empty(self):
        self.assertEqual(self.prune()["candidates"]["files"], 0)
        shutil.rmtree(self.trash)
        self.assertEqual(self.prune()["candidates"], {"files": 0, "bytes": 0})
        self.trash.write_text("file", encoding="utf-8")
        with self.assertRaisesRegex(trash.TrashError, "not a directory"):
            self.prune()

    def test_a_failed_unlink_is_reported_and_the_rest_still_go(self):
        self.put("a.txt", 50)
        self.put("b.txt", 50)
        real = os.unlink

        def unlink(path):
            if str(path).endswith("a.txt"):
                raise OSError("busy")
            real(path)
        with patch.object(trash.os, "unlink", side_effect=unlink):
            out = self.prune(execute=True)
        self.assertEqual((out["deleted"]["files"], len(out["errors"])), (1, 1))
        self.assertIn("a.txt", out["errors"][0])
        self.assertEqual(sorted(p.name for p in self.trash.iterdir()), ["a.txt"])

    def test_an_unreadable_subtree_is_reported_and_the_readable_files_still_go(self):
        self.put("olddir/ok.txt", 60)
        self.put("olddir/locked/hidden.txt", 60)
        for d in (self.trash / "olddir" / "locked", self.trash / "olddir"):
            self.age(d, 60)
        real = os.scandir

        def scandir(path="."):
            if str(path).endswith("locked"):
                raise PermissionError(13, "denied", str(path))
            return real(path)
        with patch.object(trash.os, "scandir", side_effect=scandir):
            out = self.prune(execute=True)
        self.assertEqual(out["deleted"]["files"], 1)
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("locked", out["errors"][0])
        self.assertTrue((self.trash / "olddir" / "locked" / "hidden.txt").exists())

    def test_an_unstatable_child_is_reported_and_its_later_siblings_still_go(self):
        for name in ("a.txt", "b.txt", "c.txt"):
            self.put(f"olddir/{name}", 60)
        self.put("olddir/bdir/x.txt", 60)
        self.age(self.trash / "olddir", 60)
        real = os.lstat

        def lstat(path, *a, **k):
            if str(path).endswith(("b.txt", "bdir")):
                raise PermissionError(13, "denied", str(path))
            return real(path, *a, **k)
        with patch.object(trash.os, "lstat", side_effect=lstat):
            out = self.prune(execute=True)
        self.assertEqual(out["deleted"]["files"], 2)
        self.assertEqual(len(out["errors"]), 2)
        self.assertTrue((self.trash / "olddir" / "b.txt").exists())
        self.assertTrue((self.trash / "olddir" / "bdir" / "x.txt").exists())

    def test_a_file_touched_after_the_scan_is_skipped_not_deleted(self):
        self.put("a.txt", 50)
        real = trash.os.lstat

        def touched(path, *a, **k):
            if str(path).endswith("a.txt"):                    # the re-check just before the unlink (the scan used DirEntry.stat)
                self.age(self.trash / "a.txt", 0)
            return real(path, *a, **k)
        with patch.object(trash.os, "lstat", side_effect=touched):
            out = self.prune(execute=True)
        self.assertEqual((out["deleted"]["files"], len(out["skipped"])), (0, 1))
        self.assertTrue((self.trash / "a.txt").exists())


CID = "a" * 32


class MoveCreated(unittest.TestCase):
    """P46-18: a folder a Create made moves into the named project's trash/ under a record, and only then may it be listed with its .git."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(os.path.realpath(temp.name))     # the real spelling: /var is a link on macOS
        self.project = self.root / "steward" / "workspace"
        self.project.mkdir(parents=True)
        self.folder = self.root / "made"
        (self.folder / "canon").mkdir(parents=True)
        (self.folder / "canon" / "BOOT.md").write_text(f"---\ncreate: {CID}\n---\nboot\n", encoding="utf-8")
        (self.folder / "README.md").write_text("hello", encoding="utf-8")
        (self.folder / ".git" / "objects").mkdir(parents=True)
        (self.folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (self.folder / ".git" / "objects" / "pack").write_text("x", encoding="utf-8")
        for patcher in (patch.object(resolve, "_homes", return_value=[]), patch.object(config, "STATE", self.root / "state"),
                        patch.object(config, "CHAIRS_ROOT", self.root / "chairs"),
                        patch.object(trash, "_config_surface_test", return_value=lambda path: False)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def move(self, source=None, create_id=CID, project=None):
        return trash.move_created(str(source or self.folder), create_id, project or self.project)

    def refused(self, pattern, source=None, **kw):
        with self.assertRaisesRegex(trash.TrashError, pattern):
            self.move(source, **kw)
        self.assertTrue(pathlib.Path(source or self.folder).exists())
        self.assertEqual(list((self.project / "trash").glob("*")) if (self.project / "trash").exists() else [], [])

    def test_a_proved_folder_moves_with_its_git_under_a_record_written_first(self):
        out = self.move()
        moved = self.project / "trash" / out["entry"]
        self.assertFalse(self.folder.exists())
        self.assertTrue((moved / ".git" / "HEAD").is_file() and (moved / "README.md").is_file())
        self.assertEqual(pathlib.Path(out["destination"]), moved.resolve())
        note = json.loads((self.project / "trash" / ".created" / f"{out['entry']}.json").read_text(encoding="utf-8"))
        self.assertEqual((note["entry"], note["create_id"], note["source"]), (out["entry"], CID, resolve.real(str(self.folder))))
        self.assertEqual(trash.created_proof(self.project / "trash", out["entry"]), CID)

    def test_a_failed_rename_leaves_the_folder_and_no_record(self):
        with patch.object(trash.os, "rename", side_effect=OSError("cross-volume")), self.assertRaisesRegex(trash.TrashError, "nothing moved"):
            self.move()
        self.assertTrue((self.folder / ".git").is_dir())
        self.assertEqual(list((self.project / "trash" / ".created").glob("*")), [])

    def test_a_folder_the_broker_cannot_prove_is_refused_and_nothing_moves(self):
        (self.folder / "canon" / "BOOT.md").write_text("---\ncreate: someone-else\n---\n", encoding="utf-8")
        self.refused("does not carry this create's stamp")
        (self.folder / "canon" / "BOOT.md").unlink()
        self.refused("does not carry this create's stamp")

    def test_the_folder_must_be_its_own_git_repo(self):
        shutil.rmtree(self.folder / ".git")
        self.refused("not its own git repo")
        (self.folder / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")          # a worktree pointer is no root
        self.refused("not its own git repo")

    def test_a_nested_git_a_link_a_config_surface_or_too_many_entries_refuse(self):
        (self.folder / "sub" / ".git").mkdir(parents=True)
        self.refused("nested .git")
        shutil.rmtree(self.folder / "sub")
        with patch.object(trash, "_config_surface_test", return_value=lambda path: path.lower().endswith("readme.md")):
            self.refused("live config surface")
        with patch.object(trash, "CREATED_LIMIT", 2):
            self.refused("too large")
        try:
            os.symlink(str(self.root), str(self.folder / "link"), target_is_directory=True)
        except OSError:
            return                                    # no symlink right on this box: the three refusals above still ran
        self.refused("link, junction or special file")

    def test_an_unbound_config_surface_test_fails_closed(self):
        with patch.object(trash, "_config_surface_test", side_effect=RuntimeError("no rules")):
            self.refused("cannot bind")

    def test_the_project_itself_and_a_folder_around_it_or_inside_it_are_refused(self):
        self.refused("overlaps the project", project=self.root)                    # the folder sits inside the project
        self.refused("overlaps the project", source=self.root / "steward", project=self.project)      # the folder holds the project (not self.root: it holds the patched state)
        self.refused("project is missing", project=self.root / "absent")
        self.refused("not a folder", source=self.folder / "README.md")

    def test_the_record_proves_only_its_own_entry_and_only_while_the_stamp_holds(self):
        out = self.move()
        trash_dir, entry = self.project / "trash", out["entry"]
        self.assertIsNone(trash.created_proof(trash_dir, "absent.1234"))
        (trash_dir / "twin.5678").mkdir()
        (trash_dir / "twin.5678" / ".git").mkdir()
        shutil.copy(trash_dir / ".created" / f"{entry}.json", trash_dir / ".created" / "twin.5678.json")          # a record that names another entry
        self.assertIsNone(trash.created_proof(trash_dir, "twin.5678"))
        (trash_dir / entry / "canon" / "BOOT.md").write_text("---\ncreate: other\n---\n", encoding="utf-8")
        self.assertIsNone(trash.created_proof(trash_dir, entry))

    def test_the_general_move_still_refuses_a_folder_holding_a_git(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        shutil.copytree(self.folder, repo / "made")
        with self.assertRaisesRegex(trash.TrashError, "nested repository|not a delete source"):
            trash.move(str(repo / "made"), bound=[], project=repo)
        self.assertTrue((repo / "made").exists())

    def test_a_malformed_create_id_is_refused_before_anything_is_read_or_written(self):
        for bad in (None, "", 5, "a" * 31, "A" * 32, b"a" * 32):
            with self.subTest(bad=bad):
                self.refused("32-hex create id", create_id=bad)
                self.assertFalse((self.project / "trash").exists())


class MoveCreatedRealScaffold(unittest.TestCase):
    """P46-18 repair: the REAL config-surface test on a folder the REAL scaffold wrote. The first pins patched the test to always-false, which
    hid that it refuses the scaffold's own CLAUDE.md, AGENTS.md and .codex/rules."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(os.path.realpath(temp.name))     # the real spelling: /var is a link on macOS
        self.project = self.root / "steward" / "workspace"
        self.project.mkdir(parents=True)
        self.folder = self.root / "made"
        sources = self.root / "canon_sources.json"
        sources.write_text("{}", encoding="utf-8")

        def git_init(args, **kw):
            (pathlib.Path(args[-1]) / ".git" / "hooks").mkdir(parents=True)
            (pathlib.Path(args[-1]) / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            (pathlib.Path(args[-1]) / ".git" / "hooks" / "x").write_text("#!/bin/sh\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stderr="")
        scaffold.scaffold(str(self.folder), sources=sources, templates=self.root / "none", run=git_init, create_id=CID)
        for patcher in (patch.object(resolve, "_homes", return_value=[]), patch.object(config, "STATE", self.root / "state"),
                        patch.object(config, "CHAIRS_ROOT", self.root / "chairs")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def refused(self, pattern, create_id=CID):
        with self.assertRaisesRegex(trash.TrashError, pattern):
            trash.move_created(str(self.folder), create_id, self.project)
        self.assertTrue(self.folder.exists())
        self.assertFalse((self.project / "trash").exists())

    def test_the_scaffolds_own_folder_with_its_git_config_and_hooks_moves_under_the_real_test(self):
        self.assertTrue(rules.config_surface_test()(resolve.real(str(self.folder / "CLAUDE.md"))))        # the test does name what the scaffold writes
        out = trash.move_created(str(self.folder), CID, self.project)
        moved = self.project / "trash" / out["entry"]
        self.assertFalse(self.folder.exists())
        self.assertTrue((moved / ".git" / "config").is_file() and (moved / ".git" / "hooks" / "x").is_file() and (moved / "CLAUDE.md").is_file())
        self.assertEqual(trash.created_proof(self.project / "trash", out["entry"]), CID)

    def test_anything_beyond_the_scaffold_that_is_a_config_surface_or_a_nested_git_refuses_and_moves_nothing(self):
        for rel, kind in ((".mcp.json", "f"), ("canon_sources.json", "f"), (".claude/settings.json", "f"), (".codex/rules/x.rules", "f"),
                          ("sub/AGENTS.md", "f"), ("sub/.git", "d")):
            with self.subTest(rel=rel):
                planted = self.folder / rel
                planted.parent.mkdir(parents=True, exist_ok=True)
                planted.mkdir() if kind == "d" else planted.write_text("x", encoding="utf-8")
                self.refused("live config surface|nested .git")
                shutil.rmtree(planted) if kind == "d" else planted.unlink()

    def test_the_root_itself_keeps_the_real_test(self):
        with patch.object(trash, "_config_surface_test", return_value=lambda path: path == resolve.real(str(self.folder))):
            self.refused("live config surface")

    def test_an_lstat_that_fails_refuses_and_moves_nothing(self):
        real = os.lstat

        def flaky(path, *a, **kw):
            if str(path).endswith(os.path.join("canon", "foundation")):
                raise PermissionError("denied")
            return real(path, *a, **kw)
        with patch.object(trash.os, "lstat", side_effect=flaky):
            self.refused("cannot inspect")


if __name__ == "__main__":
    unittest.main()
