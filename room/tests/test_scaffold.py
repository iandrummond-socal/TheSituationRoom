"""orch#11: room/scaffold.py. A new project is built only in an absent or empty folder (or one holding only the unfinished-scaffold
marker), nothing is overwritten or cleaned, canon_sources.json is read strict and every other group is kept, and a failed step is
named with what was done and what is left.

    python -m unittest room.tests.test_scaffold
"""
import json
import os
import pathlib
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from room import canon, scaffold
from room.tests import universal_fixture
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule


def git_ok(args, **kw):
    pathlib.Path(args[2], ".git").mkdir()
    return types.SimpleNamespace(returncode=0, stderr="")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.sources = self.tmp / "canon_sources.json"
        self.other = {"root": "C:/elsewhere", "serve_dirs": ["canon"]}
        self.sources.write_text(json.dumps({"other": self.other}), encoding="utf-8")
        self.root = self.tmp / "My Project"
        self.templates = self.tmp / "templates"

    def run_scaffold(self, run=git_ok, claimed=()):
        return scaffold.scaffold(str(self.root), sources=self.sources, templates=self.templates, run=run, claimed=claimed)

    def groups(self):
        return json.loads(self.sources.read_text(encoding="utf-8"))


class Build(Base):
    def test_an_absent_folder_is_built_registered_and_left_without_the_marker(self):
        out = self.run_scaffold()
        self.assertEqual((out["group"], out["canon_group"], out["git"]), ("My-Project", "added", "ok"))
        for rel in ("CLAUDE.md", "AGENTS.md", "canon/BOOT.md", "canon/foundation/My-Project_Project_Canon.md", "canon/foundation/My-Project_Infrastructure.md",
                    ".gitignore", "canon/changelog/_README.md", "canon/build-specs", "canon/infra", "canon/jc-reports", "canon/tracks", "trash", ".git"):
            self.assertTrue((self.root / rel).exists(), rel)
        self.assertFalse((self.root / scaffold.MARKER).exists())
        groups = self.groups()
        self.assertEqual(groups["other"], self.other)                      # every other group is kept
        self.assertEqual(groups["My-Project"]["root"], str(self.root))

    def test_the_group_carries_only_the_keys_canon_serve_reads(self):
        self.assertEqual(set(scaffold.group_entry("C:/x")),
                         {"root", "serve_dirs", "ignore_dirs", "ignore_files", "watch", "canon_dir", "spec_dir", "handoff_dir", "archive_dirs"})

    def test_an_empty_folder_is_accepted(self):
        self.root.mkdir()
        self.assertEqual(self.run_scaffold()["canon_group"], "added")

    def test_the_template_is_used_when_readable_and_the_stub_stands_in_when_not(self):
        self.templates.mkdir()
        (self.templates / "CLAUDE.md.template").write_text("# {{name}} from the template\n", encoding="utf-8")
        self.run_scaffold()
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "# My-Project from the template\n")
        other = self.tmp / "b"
        scaffold.scaffold(str(other), sources=self.sources, templates=self.tmp / "none", run=git_ok)
        self.assertIn("Claude Code's layer", (other / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_the_stub_imports_the_persons_own_universal_docs_under_their_folder_and_nothing_of_the_owners(self):
        universal_fixture.use(self, ("House_Rules.md", "How_We_Work.md"), "D:\\Her_Stuff\\universal")
        self.run_scaffold()
        stub = (self.root / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertTrue(stub.startswith("@D:/Her_Stuff/universal/House_Rules.md\n@D:/Her_Stuff/universal/How_We_Work.md\n\n# My-Project — "), stub[:200])
        for jake in ("JAKE", "claude-reference", "Governor"):
            self.assertNotIn(jake, stub)

    def test_a_universal_folder_with_a_space_is_imported_with_an_escaped_space_and_the_product_resolves_that_line(self):
        """Claude Code ends an @-path at a space unless it is backslash-escaped (its memory docs). The line scaffold writes must be the escaped
        form AND canon.import_evidence, which decides whether a chair's CLAUDE.md already carries the rules doc, must resolve it to the file."""
        folder = self.tmp / "Her Stuff" / "universal"
        folder.mkdir(parents=True)
        (folder / "House_Rules.md").write_text("her rules\n", encoding="utf-8")
        universal_fixture.use(self, ("House_Rules.md",), str(folder))
        self.run_scaffold()
        stub = (self.root / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertTrue(stub.startswith("@" + folder.as_posix().replace(" ", "\\ ") + "/House_Rules.md\n\n# My-Project — "), stub[:200])
        via = canon.import_evidence(self.root, str(folder / "House_Rules.md"))
        self.assertIsNotNone(via)
        self.assertIn("CLAUDE.md", via["via"])
        other = folder / "Other.md"
        other.write_text("not imported\n", encoding="utf-8")
        self.assertIsNone(canon.import_evidence(self.root, str(other)))                    # the control: a file the line does not name

    def test_with_no_template_folder_given_the_stub_stands_even_when_a_default_would_have_a_template(self):
        self.templates.mkdir()
        (self.templates / "CLAUDE.md.template").write_text("# from a template\n", encoding="utf-8")
        scaffold.scaffold(str(self.root), sources=self.sources, run=git_ok)           # no `templates`: there is no default folder
        self.assertIn("Claude Code's layer", (self.root / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertFalse(hasattr(scaffold, "TEMPLATE_DIR"))

    def test_no_universal_docs_or_no_universal_folder_refuses_before_anything_is_written(self):
        for label, names, root, words in (("no docs", (), universal_fixture.ROOT, "no universal docs are configured"),
                                          ("no folder", universal_fixture.OWNER_DOCS, None, "universal_root")):
            universal_fixture.use(self, names, root)
            with self.subTest(label), self.assertRaises(scaffold.ScaffoldError) as caught:
                self.run_scaffold()
            self.assertIn(words, str(caught.exception))
            self.assertIn("nothing was written", str(caught.exception))
            self.assertFalse(self.root.exists())
            self.assertEqual(self.groups(), {"other": self.other})

    def test_no_machine_or_user_config_is_written(self):
        self.run_scaffold()
        self.assertEqual(sorted(p.name for p in (self.root / ".claude").iterdir()), [])
        self.assertEqual(sorted(p.name for p in (self.root / ".codex" / "rules").iterdir()), [])

    def test_the_boot_text_is_the_original_scaffolders_filled_with_the_name_and_ends_in_the_footer_rule(self):
        self.run_scaffold()
        boot = (self.root / "canon" / "BOOT.md").read_text(encoding="utf-8")
        canon = (self.root / "canon" / "foundation" / "My-Project_Project_Canon.md").read_text(encoding="utf-8")
        self.assertIn("# BOOT — My-Project", boot)
        self.assertIn("foundation/My-Project_Project_Canon.md", boot)
        self.assertTrue(boot.startswith("---\ntype: boot\n") and "process:scaffold/" in boot)
        for body in (boot, canon, (self.root / "canon" / "foundation" / "My-Project_Infrastructure.md").read_text(encoding="utf-8")):
            self.assertIn("Footer rule: one line only", body.rstrip().splitlines()[-1])
        self.assertNotIn("new_project", boot + canon)
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8")[0], "@")          # the stub, no frontmatter outside canon/
        self.assertIn("_scratch/\ntrash/\n", (self.root / ".gitignore").read_text(encoding="utf-8"))
        self.assertEqual((self.root / "trash" / ".gitignore").read_text(encoding="utf-8"), "*\n")

    def test_a_resumed_scaffold_keeps_a_trash_gitignore_it_finds(self):
        (self.root / "trash").mkdir(parents=True)
        (self.root / scaffold.MARKER).write_text("scaffold started\n", encoding="utf-8")        # an unfinished scaffold, not a stranger's folder
        (self.root / "trash" / ".gitignore").write_text("mine\n", encoding="utf-8")
        self.run_scaffold()
        self.assertEqual((self.root / "trash" / ".gitignore").read_text(encoding="utf-8"), "mine\n")

    def test_a_relative_or_non_string_project_dir_is_refused_with_no_file_git_or_sources_change(self):
        before = self.sources.read_text(encoding="utf-8")
        calls = []
        for bad in ("MyNewProject", "sub/dir", ".", 5, None, ["C:/x"]):
            with self.assertRaises(scaffold.ScaffoldError) as e:
                scaffold.scaffold(bad, sources=self.sources, templates=self.templates, run=lambda *a, **k: calls.append(a))
            self.assertEqual(e.exception.step, "check")
        self.assertEqual((calls, self.sources.read_text(encoding="utf-8")), ([], before))
        self.assertFalse(pathlib.Path("MyNewProject").exists() or pathlib.Path("sub").exists())

    def test_a_name_with_nothing_left_after_slugging_is_refused_before_any_write(self):
        with self.assertRaises(scaffold.ScaffoldError) as e:
            scaffold.scaffold(str(self.tmp / "!!!"), sources=self.sources, templates=self.templates, run=git_ok)
        self.assertEqual(e.exception.step, "check")
        self.assertFalse((self.tmp / "!!!").exists())


    def test_a_new_projects_gitignore_covers_its_secrets_folder(self):
        self.run_scaffold()
        lines = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        for line in ("secrets/", ".env", "_scratch/", "trash/"):
            self.assertIn(line, lines)


class Adopt(Base):
    """P46-1: an existing git repo gets what it lacks and nothing it has is overwritten; no git command runs."""

    def repo(self, **files):
        (self.root / ".git").mkdir(parents=True)
        for rel, body in files.items():
            path = self.root / rel.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)

    def no_git(self, args, **kw):
        raise AssertionError(f"adopt ran {args}")

    def test_an_existing_repo_keeps_its_files_and_gets_the_missing_ones_and_git_is_not_run(self):
        self.repo(**{"CLAUDE.md": b"mine\r\n", "canon__BOOT.md": b"my boot\r\n"})
        out = self.run_scaffold(self.no_git)
        self.assertEqual((out["mode"], out["git"], out["canon_group"]), ("adopt", "kept", "added"))
        self.assertEqual((self.root / "CLAUDE.md").read_bytes(), b"mine\r\n")
        self.assertEqual((self.root / "canon" / "BOOT.md").read_bytes(), b"my boot\r\n")
        self.assertEqual(sorted(set(out["kept"]) & {"CLAUDE.md", "canon/BOOT.md"}), ["CLAUDE.md", "canon/BOOT.md"])
        self.assertIn("AGENTS.md", out["added"])
        self.assertTrue((self.root / "canon" / "infra").is_dir())
        self.assertFalse((self.root / scaffold.MARKER).exists())
        self.assertEqual(self.groups()["My-Project"]["root"], str(self.root))

    def test_only_the_missing_gitignore_lines_are_appended_in_the_files_own_line_ending_and_each_is_echoed(self):
        self.repo(**{".gitignore": b"dist/\r\n_scratch/\r\n.env"})              # CRLF, one scaffold line present, no final newline
        out = self.run_scaffold(self.no_git)
        body = (self.root / ".gitignore").read_bytes().decode("utf-8")
        self.assertTrue(body.startswith("dist/\r\n_scratch/\r\n.env\r\n"))
        self.assertNotIn("\n", body.replace("\r\n", ""))                            # every line ending is CRLF
        lines = body.splitlines()
        self.assertEqual(lines.count("_scratch/"), 1)
        self.assertEqual(lines.count(".env"), 1)
        self.assertIn("secrets/", lines)
        self.assertEqual(lines[3:], out["gitignore_added"])
        self.assertIn("secrets/", out["gitignore_added"])
        self.assertNotIn(".env", out["gitignore_added"])
        self.assertIn(".gitignore", out["kept"])

    def test_an_existing_foundation_gets_no_skeleton_beside_its_own_files(self):
        self.repo(**{"canon__foundation__Their_Canon.md": b"theirs\n"})
        out = self.run_scaffold(self.no_git)
        self.assertEqual(sorted(p.name for p in (self.root / "canon" / "foundation").iterdir()), ["Their_Canon.md"])
        self.assertTrue(all(not rel.startswith("canon/foundation/") for rel in out["added"]))
        self.assertTrue((self.root / "canon" / "BOOT.md").exists())

    def test_a_foundation_with_only_a_subfolder_or_a_non_md_file_still_gets_its_skeletons(self):
        """revw 986993: canon._mds takes only top-level .md files, so anything else must not suppress the skeletons."""
        self.repo(**{"canon__foundation__notes.txt": b"x", "canon__foundation__old__Deep.md": b"y"})
        self.assertFalse(scaffold.has_foundation_doc(self.root))
        out = self.run_scaffold(self.no_git)
        self.assertEqual(sorted(p.name for p in (self.root / "canon" / "foundation").glob("*.md")),
                         ["My-Project_Infrastructure.md", "My-Project_Project_Canon.md"])
        self.assertTrue(scaffold.has_foundation_doc(self.root))
        self.assertIn("canon/foundation/My-Project_Project_Canon.md", out["added"])
        self.assertEqual((self.root / "canon" / "foundation" / "notes.txt").read_bytes(), b"x")           # what was there stays

    def test_a_rerun_over_a_finished_adopt_writes_nothing_and_reports_every_file_kept(self):
        self.repo(**{"CLAUDE.md": b"mine\n", ".gitignore": b"dist/\n"})
        self.run_scaffold(self.no_git)
        files = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and ".git" not in p.parts}
        out = self.run_scaffold(self.no_git)
        self.assertEqual((out["mode"], out["added"], out["gitignore_added"], out["canon_group"]), ("adopt", [], [], "present"))
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and ".git" not in p.parts}, files)
        self.assertEqual(len(self.groups()), 2)

    def test_a_rerun_over_a_finished_new_scaffold_is_also_kept(self):
        self.run_scaffold()
        out = self.run_scaffold(self.no_git)
        self.assertEqual((out["added"], out["gitignore_added"], out["canon_group"]), ([], [], "present"))

    def test_a_stopped_adopt_resumes_as_an_adopt_and_a_stopped_new_scaffold_still_runs_git(self):
        self.repo()
        (self.root / scaffold.MARKER).write_text(scaffold.ADOPT_MARKER + "; removed when every step passed\n", encoding="utf-8")
        self.assertEqual(self.run_scaffold(self.no_git)["mode"], "adopt")
        (self.tmp / "second" / ".git").mkdir(parents=True)
        (self.tmp / "second" / scaffold.MARKER).write_text("scaffold started; removed when every step passed\n", encoding="utf-8")
        calls = []
        out = scaffold.scaffold(str(self.tmp / "second"), sources=self.sources, templates=self.templates, run=lambda a, **k: calls.append(a) or git_ok_existing())
        self.assertEqual((out["mode"], out["git"], len(calls)), ("new", "ok", 1))

    def test_a_failure_in_an_adopt_names_the_step_and_leaves_the_marker_for_resume(self):
        self.repo(**{"canon": b"a file where a drawer goes"})
        with self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold(self.no_git)
        self.assertEqual(e.exception.step, "files")
        self.assertIn(scaffold.MARKER, e.exception.files_left)
        self.assertEqual((self.root / "canon").read_bytes(), b"a file where a drawer goes")
        self.assertEqual(self.groups(), {"other": self.other})


def git_ok_existing():
    return types.SimpleNamespace(returncode=0, stderr="")


class Refusals(Base):
    def test_a_nonempty_folder_is_refused_and_left_as_it_was(self):
        self.root.mkdir()
        (self.root / "mine.txt").write_text("keep", encoding="utf-8")
        with self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold()
        self.assertEqual(e.exception.step, "check")
        self.assertEqual([p.name for p in self.root.iterdir()], ["mine.txt"])
        self.assertEqual(self.groups(), {"other": self.other})

    def test_a_taken_group_name_is_refused_before_any_project_write(self):
        another = self.tmp / "another"
        another.mkdir()                                      # a live root: another project serves from this group
        self.sources.write_text(json.dumps({"My-Project": {"root": str(another)}}), encoding="utf-8")
        with self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold()
        self.assertEqual(e.exception.step, "check")
        self.assertFalse(self.root.exists())

    def test_two_groups_on_one_folder_are_refused_before_any_project_write(self):
        """The folder name may match neither, either or one of them: all refuse, and nothing is written."""
        for names in (("x", "y"), ("My-Project", "y")):
            with self.subTest(names=names):
                rows = {name: {"root": str(self.root)} for name in names}
                self.sources.write_text(json.dumps(rows), encoding="utf-8")
                with self.assertRaises(scaffold.ClashError) as e:
                    self.run_scaffold()
                self.assertEqual(e.exception.step, "check")
                self.assertFalse(self.root.exists())
                self.assertEqual(self.groups(), rows)

    def test_a_folder_that_is_already_a_canon_group_keeps_that_group_and_its_name(self):
        """G120: the group is named for the project, the folder for its drawer. The scaffold adopts the one group
        already at this root: no second group, no refusal, and the files it writes carry that name."""
        self.root.mkdir()
        (self.root / ".git").mkdir()
        row = {"root": str(self.root), "serve_dirs": ["."], "aliases": ["mine"]}
        self.sources.write_text(json.dumps({"other": self.other, "x": row}), encoding="utf-8")
        out = self.run_scaffold()
        self.assertEqual((out["group"], out["canon_group"], out["mode"]), ("x", "present", "adopt"))
        self.assertEqual(self.groups(), {"other": self.other, "x": row})              # not rewritten, not duplicated
        self.assertIn("foundation/x_Project_Canon.md", (self.root / "canon" / "BOOT.md").read_text(encoding="utf-8"))
        self.assertIn("# x — ", (self.root / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertFalse((self.root / scaffold.MARKER).exists())

    def test_a_group_whose_root_is_gone_is_replaced_at_a_changed_parent_and_the_mapping_is_echoed(self):
        """P36-35: the unregistered room's group names a root that no longer exists; the same basename at a new parent
        re-creates it. Only that one entry changes."""
        gone = self.tmp / "old" / "My Project"
        self.sources.write_text(json.dumps({"My-Project": {"root": str(gone)}, "other": self.other}), encoding="utf-8")
        out = self.run_scaffold()
        self.assertEqual((out["group"], out["canon_group"], out["replaced_root"], out["new_root"]), ("My-Project", "replaced", str(gone), str(self.root)))
        groups = self.groups()
        self.assertEqual(groups["My-Project"]["root"], str(self.root))
        self.assertEqual(groups["other"], self.other)
        self.assertFalse((self.root / scaffold.MARKER).exists())

    def test_a_gone_root_is_not_replaced_when_a_registered_room_claims_it_or_the_row_has_no_root(self):
        gone = self.tmp / "old" / "My Project"
        self.sources.write_text(json.dumps({"My-Project": {"root": str(gone)}}), encoding="utf-8")
        with self.assertRaises(scaffold.ScaffoldError) as e:
            # a live room's project_dir, case-folded as the registry keys it (only Windows folds case)
            self.run_scaffold(claimed=[str(gone).upper() if os.name == "nt" else str(gone)])
        self.assertEqual(e.exception.step, "check")
        self.assertFalse(self.root.exists())
        self.assertEqual(self.groups()["My-Project"]["root"], str(gone))
        for row in ({"serve_dirs": ["canon"]}, {"root": ""}, "oops"):
            self.sources.write_text(json.dumps({"My-Project": row}), encoding="utf-8")
            with self.assertRaises(scaffold.ScaffoldError, msg=repr(row)):
                self.run_scaffold()
            self.assertFalse(self.root.exists())

    def stat_that_fails(self, failing, error, after=0):
        """os.stat as it is, except a path in `failing` raises `error` once `after` of its calls have passed (the real answer)."""
        real, seen = os.stat, {}

        def stat(path, *args, **kw):
            key = os.path.normcase(str(path))
            if key in failing:
                seen[key] = seen.get(key, 0) + 1
                if seen[key] > after:
                    raise error
            return real(path, *args, **kw)
        return mock.patch("os.stat", stat)

    def test_a_root_that_is_not_proven_gone_is_refused_by_name_and_its_row_kept(self):
        """f-r F1 (qc_a 1003286): not os.path.exists read an offline share, a locked drive or a permission error as "gone", and the
        replace dropped the whole old row. Only FileNotFoundError on a path whose drive or share answers is absence."""
        gone = self.tmp / "old" / "My Project"
        row = {"root": str(gone), "serve_dirs": ["canon"], "extra": 1}
        anchor = os.path.normcase(os.path.splitdrive(str(gone))[0] + ("\\" if os.name == "nt" else "/"))
        cases = {"offline anchor": ({anchor}, OSError(53, "network path was not found"), "does not answer"),
                 "permission error": ({os.path.normcase(str(gone))}, PermissionError(13, "denied"), "cannot be read")}
        for name, (failing, error, reason) in cases.items():
            with self.subTest(name):
                self.sources.write_text(json.dumps({"My-Project": row}), encoding="utf-8")
                with self.stat_that_fails(failing, error), self.assertRaises(scaffold.ClashError) as e:
                    self.run_scaffold()
                self.assertIn("not proven gone", str(e.exception))
                self.assertIn(reason, str(e.exception))
                self.assertFalse(self.root.exists())
                self.assertEqual(self.groups()["My-Project"], row)
        self.sources.write_text(json.dumps({"My-Project": {"root": "old/My Project"}}), encoding="utf-8")
        with self.assertRaisesRegex(scaffold.ClashError, "not an absolute path"):
            self.run_scaffold()

    def test_the_proof_runs_again_under_the_lock_and_a_root_that_stops_answering_there_is_refused(self):
        gone = self.tmp / "old" / "My Project"
        row = {"root": str(gone), "serve_dirs": ["canon"], "extra": 1}
        self.sources.write_text(json.dumps({"My-Project": row}), encoding="utf-8")
        with self.stat_that_fails({os.path.normcase(str(gone))}, PermissionError(13, "denied"), after=1), self.assertRaises(scaffold.ClashError):
            self.run_scaffold()
        self.assertEqual(self.groups()["My-Project"], row)

    def test_a_gone_root_group_is_not_replaced_when_another_group_already_holds_the_new_root(self):
        """The folder is group x's, so x is adopted and the folder-named group, whose root is gone, is neither replaced nor touched."""
        gone = self.tmp / "old" / "My Project"
        rows = {"My-Project": {"root": str(gone)}, "x": {"root": str(self.root)}}
        self.sources.write_text(json.dumps(rows), encoding="utf-8")
        out = self.run_scaffold()
        self.assertEqual((out["group"], out["canon_group"]), ("x", "present"))
        self.assertEqual(self.groups(), rows)

    def test_an_unreadable_or_non_object_sources_file_is_refused_untouched(self):
        for text in ("{not json", "[]"):
            self.sources.write_text(text, encoding="utf-8")
            with self.assertRaises(scaffold.ScaffoldError) as e:
                self.run_scaffold()
            self.assertEqual(e.exception.step, "check")
            self.assertEqual(self.sources.read_text(encoding="utf-8"), text)
            self.assertFalse(self.root.exists())

    def test_a_missing_sources_file_is_refused_not_invented(self):
        self.sources.unlink()
        with self.assertRaises(scaffold.ScaffoldError):
            self.run_scaffold()
        self.assertFalse(self.sources.exists())
        self.assertFalse(self.root.exists())


class Partial(Base):
    def test_a_git_failure_names_the_step_what_was_done_and_the_files_left_and_adds_no_group(self):
        def bad(args, **kw):
            return types.SimpleNamespace(returncode=128, stderr="no git here")
        with self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold(bad)
        err = e.exception
        self.assertEqual((err.step, err.done), ("git", ["check", "files"]))
        self.assertIn(scaffold.MARKER, err.files_left)
        self.assertIn("CLAUDE.md", err.files_left)
        self.assertEqual(self.groups(), {"other": self.other})

    def test_a_missing_git_executable_is_a_named_git_failure(self):
        def gone(args, **kw):
            raise FileNotFoundError("git")
        with self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold(gone)
        self.assertEqual(e.exception.step, "git")

    def test_the_marker_lets_a_stopped_scaffold_resume_once_and_reuses_its_group(self):
        def bad(args, **kw):
            return types.SimpleNamespace(returncode=1, stderr="x")
        with self.assertRaises(scaffold.ScaffoldError):
            self.run_scaffold(bad)
        (self.root / "CLAUDE.md").write_text("edited since", encoding="utf-8")
        out = self.run_scaffold()                     # the marker says it is ours: resumed, nothing existing overwritten
        self.assertEqual(out["canon_group"], "added")
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "edited since")
        self.assertFalse((self.root / scaffold.MARKER).exists())

    def test_a_failure_in_the_drawers_leaves_the_marker_and_resumes_keeping_an_existing_file(self):
        real = pathlib.Path.mkdir

        def flaky(path, *a, **kw):
            if path.name == "infra":
                raise PermissionError("locked")
            return real(path, *a, **kw)
        with mock.patch.object(pathlib.Path, "mkdir", flaky), self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold()
        self.assertEqual((e.exception.step, e.exception.done), ("files", ["check"]))
        self.assertIn(scaffold.MARKER, e.exception.files_left)
        (self.root / "canon" / "keep.md").write_text("kept", encoding="utf-8")
        out = self.run_scaffold()
        self.assertEqual(out["canon_group"], "added")
        self.assertEqual((self.root / "canon" / "keep.md").read_text(encoding="utf-8"), "kept")
        self.assertTrue((self.root / "canon" / "infra").is_dir())
        self.assertFalse((self.root / scaffold.MARKER).exists())

    def test_a_marker_already_gone_at_the_last_step_is_not_a_failure(self):
        def git_and_marker_gone(args, **kw):
            (self.root / scaffold.MARKER).unlink()            # what a second run of the same folder leaves behind
            return git_ok(args, **kw)
        self.assertEqual(self.run_scaffold(git_and_marker_gone)["done"][-1], "done")

    def test_a_resume_that_finds_its_own_group_already_written_does_not_duplicate_it(self):
        self.root.mkdir()
        (self.root / scaffold.MARKER).write_text("x", encoding="utf-8")
        self.sources.write_text(json.dumps({"other": self.other, "My-Project": scaffold.group_entry(self.root)}), encoding="utf-8")
        out = self.run_scaffold()
        self.assertEqual(out["canon_group"], "present")
        self.assertEqual(len(self.groups()), 2)


class FailureReports(Base):
    """P46-2 f-r (qc_a 989289, 989291): a failure names a bounded sample, never the whole repo; check-phase reads and the .gitignore temp
    fail by name; an adopt's BOOT.md names the repo's own foundation docs; a clash names both paths."""

    def repo(self, **files):
        (self.root / ".git").mkdir(parents=True)
        for rel, body in files.items():
            path = self.root / rel.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)

    def no_git(self, args, **kw):
        raise AssertionError(f"adopt ran {args}")

    def test_files_left_is_a_bounded_sample_that_never_enters_git_or_node_modules_and_says_how_many_it_skipped(self):
        self.repo(**{".git__objects__ab": b"x", "node_modules__pkg__index.js": b"x"})
        for n in range(scaffold.LEFT_SHOWN + 10):
            (self.root / f"f{n:03}.txt").write_bytes(b"x")
        left = scaffold._left(self.root)
        self.assertEqual(len(left), scaffold.LEFT_SHOWN + 1)
        self.assertTrue(left[-1].startswith("... 10 more not listed"), left[-1])
        self.assertFalse([p for p in left if p.startswith((".git", "node_modules"))])
        self.assertEqual(scaffold._left(self.tmp / "absent"), [])

    def test_a_walk_that_stops_at_its_scan_bound_reports_a_floor_not_a_count(self):
        self.root.mkdir()
        for n in range(8):
            (self.root / f"f{n}.txt").write_bytes(b"x")
        with mock.patch.object(scaffold, "LEFT_SHOWN", 3), mock.patch.object(scaffold, "LEFT_SCAN", 5):
            left = scaffold._left(self.root)
        self.assertEqual((len(left), left[-1]), (4, "... 2+ more not listed"))

    def test_an_unlistable_folder_never_raises_out_of_the_failure_report(self):
        def walk(root, onerror=None):
            onerror(PermissionError("denied"))
            return iter(())
        with mock.patch.object(scaffold.os, "walk", walk):
            self.assertEqual(scaffold._left(self.root), [])

    def test_a_check_phase_read_that_fails_is_a_named_check_error_not_a_bare_oserror(self):
        self.repo()
        with mock.patch.object(pathlib.Path, "iterdir", side_effect=PermissionError("denied")), self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold(self.no_git)
        self.assertEqual(e.exception.step, "check")
        self.assertIn("cannot be read", e.exception.message)
        (self.root / scaffold.MARKER).mkdir()                                              # a marker that cannot be read as a file
        with self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold(self.no_git)
        self.assertEqual(e.exception.step, "check")
        self.assertEqual(self.groups(), {"other": self.other})

    def test_a_gitignore_that_cannot_be_replaced_leaves_no_temp_file_and_the_failure_is_named(self):
        self.repo(**{".gitignore": b"dist/\n"})
        with mock.patch.object(scaffold.os, "replace", side_effect=PermissionError("locked")), self.assertRaises(scaffold.ScaffoldError) as e:
            self.run_scaffold(self.no_git)
        self.assertEqual(e.exception.step, "files")
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name.startswith(".gitignore")), [".gitignore"])
        self.assertEqual((self.root / ".gitignore").read_bytes(), b"dist/\n")

    def test_an_adopt_over_its_own_foundation_names_those_docs_in_boot_and_does_not_call_the_unwritten_skeletons_kept(self):
        self.repo(**{"canon__foundation__Their_Canon.md": b"theirs\n", "canon__foundation__Their_Infra.md": b"theirs\n"})
        out = self.run_scaffold(self.no_git)
        boot = (self.root / "canon" / "BOOT.md").read_text(encoding="utf-8")
        self.assertIn("`foundation/Their_Canon.md`, `foundation/Their_Infra.md`", boot)
        self.assertNotIn("My-Project_Project_Canon", boot)
        self.assertNotIn("My-Project_Infrastructure", boot)
        self.assertIn("| a | `foundation/Their_Canon.md`", boot)
        self.assertIn("| b | `handoff My-Project`", boot)
        self.assertFalse([p for p in out["kept"] + out["added"] if p.startswith("canon/foundation/")])

    def test_a_new_scaffold_and_a_skeleton_adopt_keep_the_two_skeletons_in_boots_read_order(self):
        self.run_scaffold()
        boot = (self.root / "canon" / "BOOT.md").read_text(encoding="utf-8")
        for part in ("| a | `foundation/My-Project_Project_Canon.md`", "| b | `foundation/My-Project_Infrastructure.md`", "| d | `CLAUDE.md`, `AGENTS.md`"):
            self.assertIn(part, boot)

    def test_a_clash_names_both_paths(self):
        taken = self.tmp / "another_place"
        taken.mkdir()                                                   # a root still on disk is a real clash; a gone one is replaced (P46-6)
        self.sources.write_text(json.dumps({"My-Project": {"root": str(taken)}}), encoding="utf-8")
        with self.assertRaises(scaffold.ClashError) as e:
            self.run_scaffold()
        self.assertIn(str(taken), e.exception.message)
        self.assertIn(str(self.root), e.exception.message)
        self.sources.write_text(json.dumps({"x": {"root": str(self.root)}, "y": {"root": str(self.root)}}), encoding="utf-8")
        with self.assertRaises(scaffold.ClashError) as e:
            self.run_scaffold()
        self.assertIn("'x', 'y'", e.exception.message)
        self.assertIn(str(self.root), e.exception.message)


if __name__ == "__main__":
    unittest.main()
