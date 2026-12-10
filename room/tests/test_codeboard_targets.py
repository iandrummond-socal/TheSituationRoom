"""Targets and working snapshots, against a temporary repository and database."""
import os
import unittest
import unittest.mock

from room import codeboard_model as model
from room.tests.test_codeboard_source import ENGI, LOADER, RepoCase


class Snapshots(RepoCase):
    def edit(self):
        self.put("src/loader.py", LOADER.replace("read_text", "read_bytes"))
        (self.repo / "README.md").unlink()
        self.put("src/new.py", "new = 1\n")
        self.put("notes.txt", "private\n")

    def snapshot(self, **request):
        return self.write("target.resolve", request={"kind": "snapshot", **request})

    def test_working_files_are_captured_without_staging_and_hold_after_the_checkout_moves(self):
        self.edit()
        before = self.git("status", "--porcelain", "--untracked-files=all")
        out = self.snapshot(includeUntracked=["src/new.py"])
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), before)
        base, head = out["pins"]["base"], out["pins"]["head"]
        self.assertEqual((base, out["target"]["snapshot"], out["notes"]),
                         (self.at(self.first), head["snapshot"], ["1 untracked file(s) not included"]))
        self.put("src/loader.py", "something else\n")
        self.commit("advanced")
        self.assertIn("read_bytes", self.read(head)["text"])
        self.assertIn("read_text", self.read(base)["text"])
        self.assertEqual(self.read(head, "README.md")["status"], "deleted")
        self.assertEqual(self.read(head, "src/new.py")["text"], "new = 1\n")
        self.assertEqual(self.read(head, "notes.txt")["status"], "absent")
        files = self.call("compare.raw", {"base": base, "head": head})["files"]
        self.assertEqual({f["path"]: f["status"] for f in files},
                         {"README.md": "deleted", "src/loader.py": "modified", "src/new.py": "untracked"})
        tree = self.call("source.tree", {"rev": head, "path": "src"})["entries"]
        self.assertEqual([e["path"] for e in tree], ["src/loader.py", "src/new.py"])
        found = self.call("source.search", {"rev": head, "query": "read_bytes"})["matches"]
        self.assertEqual([m["path"] for m in found], ["src/loader.py"])

    def test_a_retried_capture_is_the_same_snapshot(self):
        self.edit()
        args = {"requestId": "same", "request": {"kind": "snapshot"}}
        self.assertEqual(self.call("target.resolve", args), self.call("target.resolve", args))

    def captured(self, text=LOADER.replace("read_text", "read_bytes").replace("\n", "\r\n")):
        """-> (the working loader.py as a snapshot holds it, the snapshot's answer)."""
        self.put("src/loader.py", text)
        out = self.snapshot()
        return self.read(out["pins"]["head"])["text"], out

    def attributes(self, line, autocrlf="false"):
        self.put(".gitattributes", f"src/loader.py {line}\n")
        self.git("config", "core.autocrlf", autocrlf)

    def test_the_checkouts_line_endings_are_not_an_edit(self):
        self.git("config", "core.autocrlf", "true")
        _, out = self.captured()
        hunk = self.call("compare.raw", {"base": out["pins"]["base"], "head": out["pins"]["head"]})["files"][0]["hunks"]
        self.assertEqual([line for line in hunk[0]["lines"] if line[0] != " "],
                         ["-    return path.read_text()", "+    return path.read_bytes()"])

    def test_line_endings_change_only_as_git_would_check_them_in(self):
        for line, autocrlf, converted in ((None, "false", False), (None, "input", True), ("-text", "true", False),
                                          ("text", "false", True), ("eol=lf", "false", True),
                                          ("text=auto", "false", True)):
            with self.subTest(attribute=line, autocrlf=autocrlf):
                self.git("config", "core.autocrlf", autocrlf)
                (self.repo / ".gitattributes").unlink(missing_ok=True)
                if line:
                    self.attributes(line, autocrlf)
                held, out = self.captured()
                self.assertEqual("\r\n" not in held, converted, held)
                self.assertNotIn("kept as on disk", " ".join(out["notes"]))

    def test_automatic_conversion_leaves_a_file_committed_with_crlf(self):
        self.put("src/loader.py", LOADER.replace("\n", "\r\n"))
        self.commit("crlf")
        self.attributes("text=auto", "true")
        held, _ = self.captured()
        self.assertIn("\r\n", held)

    def test_a_filtered_file_keeps_its_bytes_and_no_filter_runs(self):
        self.attributes("filter=mark", "true")
        self.commit("filtered")
        self.git("config", "filter.mark.clean", "tee ../filter-ran")
        ran = self.dir / "filter-ran"
        ran.unlink(missing_ok=True)
        held, out = self.captured(LOADER.replace("read_text", "read_bytes_longer").replace("\n", "\r\n"))
        self.assertFalse(ran.exists())
        self.assertIn("\r\n", held)
        self.assertIn("line endings kept as on disk: src/loader.py", out["notes"])
        self.git("hash-object", "--path=src/loader.py", "src/loader.py")        # the control: this filter does run
        self.assertTrue(ran.exists())

    def test_only_a_named_untracked_file_inside_the_checkout_is_taken(self):
        self.put(".env", "TOKEN=hunter2\n")
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "far.txt").write_text("far", encoding="utf-8")
        link = self.repo / "link"
        try:
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        except (ImportError, OSError):
            try:
                link.symlink_to(outside, target_is_directory=True)   # the POSIX form of a junction
            except OSError:
                self.skipTest("this box makes neither junctions nor symlinks")
        self.addCleanup(lambda: link.unlink() if link.is_symlink() else link.rmdir())
        self.assertEqual(self.snapshot(includeUntracked=["README.md"])["error"], "invalid")
        self.assertEqual(self.snapshot(includeUntracked=[".env"])["error"], "forbidden")
        # git follows a junction and lists what is under it; a POSIX symlink is itself the untracked entry
        self.assertEqual(self.snapshot(includeUntracked=["link/far.txt" if os.name == "nt" else "link"])["error"], "forbidden")
        self.assertEqual(self.snapshot(worktree="nowhere")["error"], "not_found")


class Targets(RepoCase):
    def test_commits_resolve_once_to_immutable_ids(self):
        self.put("README.md", "# two\n")
        second = self.commit("second")
        both = self.write("target.resolve", request={"kind": "commits", "base": "HEAD~1", "head": "main"})
        self.assertEqual(both["target"], {"kind": "commits", "base": self.first, "baseRef": "HEAD~1",
                                          "head": second, "headRef": "main"})
        only = self.write("target.resolve", request={"kind": "commits", "head": "main"})
        self.assertEqual(only["pins"], {"head": self.at(second)})
        for name in ("no-such-branch", "--all"):
            self.assertEqual(self.write("target.resolve", request={"kind": "commits", "head": name})["error"],
                             "not_found")

    def test_head_reads_and_writes_nothing(self):
        events = len(self.log.since(0))
        self.assertEqual(self.targets.head(ENGI), self.at(self.first))
        self.assertEqual(len(self.log.since(0)), events)

    def test_the_report_says_what_moving_the_pins_does_to_each_anchor(self):
        blocks = [self.peek(), dict(self.peek(1, 1), id="top"),
                  {"id": "readme", "kind": "code_peek",
                   "ref": {"path": "README.md", "side": "head", "startLine": 1, "endLine": 1}}]
        self.write("board.create", document=self.board(self.at(self.first), blocks))
        self.put("src/loader.py", "import sys\n\n\n" + LOADER.split("\n", 2)[2])
        (self.repo / "README.md").unlink()
        self.commit("second")
        report = self.write("target.resolve", request={"kind": "plan"}, boardId="board-a", version=1)["report"]
        by = {r["owner"]: r for r in report}
        self.assertEqual({o: r["status"] for o, r in by.items()},
                         {"peek": "moved", "top": "changed", "readme": "missing"})
        self.assertEqual((by["peek"]["suggested"]["startLine"], by["peek"]["suggested"]["endLine"]), (4, 5))

    def report(self, head):
        """The status of the one anchor on loader.py lines 3-4 when the plan moves from the first commit to `head`."""
        self.write("board.create", document=self.board(self.at(self.first), [self.peek()]))
        self.put("src/loader.py", head)
        self.commit("second")
        out = self.write("target.resolve", request={"kind": "plan"}, boardId="board-a", version=1)
        return [r["status"] for r in out["report"]]

    def test_lines_still_in_place_are_unchanged_however_often_they_repeat(self):
        self.assertEqual(self.report(LOADER + LOADER), ["unchanged"])

    def test_lines_gone_from_their_place_and_found_twice_have_not_moved(self):
        self.assertEqual(self.report("\n" + LOADER + LOADER), ["changed"])

    def test_an_old_pin_that_is_gone_is_that_anchors_finding(self):
        view, gone = self.source.view, self.at(self.first)

        def lost(ctx, rev):
            if rev == gone:
                raise model.CodeboardError("not_found", "that commit is gone")
            return view(ctx, rev)
        self.write("board.create", document=self.board(gone, [self.peek()]))
        self.put("README.md", "# two\n")
        self.commit("second")
        with unittest.mock.patch.object(self.source, "view", lost):
            out = self.write("target.resolve", request={"kind": "plan"}, boardId="board-a", version=1)
        self.assertEqual([r["status"] for r in out["report"]], ["changed"])


if __name__ == "__main__":
    unittest.main()
