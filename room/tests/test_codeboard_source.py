"""Pinned source, against a temporary repository and database. Never the room's own repository state."""

import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
import urllib.request

from room import codeboard_model as model
from room import codeboard_remote, codeboard_source, codeboard_store, codeboard_targets, config, db, files, registry, resolve
from room.server import make_server
from room.store import Store

ENGI = model.Ctx("HARNESS_demo", {"kind": "chair", "id": "engi1"})
LOADER = "import os\n\ndef load(path):\n    return path.read_text()\n"


class RepoCase(unittest.TestCase):
    """A repository 'demo' with one commit (self.first), and the services over it, answering through the contract."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)       # git's objects are read-only on Windows
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        scratch = unittest.mock.patch.object(config, "SCRATCH", self.dir / "_scratch")     # compare's copies go here
        scratch.start()
        self.addCleanup(scratch.stop)
        self.repo = self.dir / "demo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false"),
                           ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.put("src/loader.py", LOADER)
        self.put("README.md", "# demo\n")
        self.first = self.commit("first")
        self.log = db.Log(self.dir / "state" / "room.db")
        self.addCleanup(self.log.close)
        self.boards = codeboard_store.Boards(self.log, Store(), lambda ctx, sources: self.source.quote(ctx, sources))
        self.source = codeboard_source.Source(self.boards, lambda ctx: ("demo", self.repo))
        self.remote = codeboard_remote.Remote()
        self.targets = codeboard_targets.Targets(self.boards, self.source, self.remote)
        self.requests = 0

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True,
                              text=True).stdout.strip()

    def put(self, path, text):
        full = self.repo / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def at(self, commit):
        return {"repo": "demo", "commit": commit}

    def call(self, call, args):
        handlers = {**self.boards.handlers(), **self.source.handlers(), **self.targets.handlers()}
        out = model.dispatch(handlers, ENGI, call, args)
        shape = "ErrorBody" if "error" in out else model.CALLS[call]["result"]
        self.assertEqual(model.check(shape, out), [], out)
        return out

    def write(self, call, **args):
        self.requests += 1
        return self.call(call, {"requestId": f"req-{self.requests}", **args})

    def read(self, rev, path="src/loader.py", **args):
        return self.call("source.read", {"rev": rev, "path": path, **args})

    def peek(self, start=3, end=4, **ref):
        return {"id": "peek", "kind": "code_peek",
                "ref": {"path": "src/loader.py", "side": "head", "startLine": start, "endLine": end, **ref}}

    def board(self, head, blocks):
        return {"schema": 1, "id": "board-a", "project": {"arc": ENGI.arc, "repo": "demo"}, "title": "Read",
                "target": {"kind": "plan"}, "pins": {"head": head}, "blocks": blocks, "lenses": []}


class Reads(RepoCase):
    def test_a_pinned_range_is_the_same_after_the_checkout_advances(self):
        self.put("src/loader.py", "changed = True\n" + LOADER)
        second = self.commit("second")
        self.put("src/loader.py", "uncommitted\n")
        old = self.read(self.at(self.first), startLine=3, endLine=4)
        self.assertEqual((old["text"], old["totalLines"], old["language"]),
                         ("def load(path):\n    return path.read_text()\n", 4, "python"))
        self.assertEqual(self.read(self.at(second), startLine=4, endLine=4)["text"], "def load(path):\n")
        whole = self.read(self.at(self.first))
        self.assertEqual((whole["startLine"], whole["endLine"], whole["text"]), (1, 4, LOADER))

    def test_every_state_a_file_can_be_in_is_named(self):
        self.put("blob.bin", b"\0\1\2")
        self.put("big.txt", "x" * 200)
        rev = self.at(self.commit("states"))
        self.assertEqual(self.read(rev, "blob.bin")["status"], "binary")
        self.assertEqual(self.read(rev, "nowhere.py")["status"], "absent")
        self.assertEqual(self.read(rev, "src")["detail"], "a directory")
        with unittest.mock.patch.object(codeboard_source, "FILE_CAP", 100):
            for args in ({}, {"startLine": 1, "endLine": 1}):
                big = self.read(rev, "big.txt", **args)
                self.assertEqual((big["status"], "text" in big), ("too_large", False))
        self.assertEqual(self.read(rev, startLine=99)["error"], "invalid")
        self.assertEqual(self.read(self.at("a" * 40))["error"], "not_found")
        self.assertEqual(self.read({"repo": "other", "commit": self.first})["error"], "not_found")

    def test_a_batched_read_answers_as_single_reads_do_and_runs_git_per_chunk_when_asked(self):
        self.put("blob.bin", b"\0\1\2")
        self.put(".env", "TOKEN=hunter2\n")
        rev = self.at(self.commit("states"))
        paths = ["src/loader.py", ".env", "blob.bin", "nowhere.py", "src"]
        ran, real = [], codeboard_source.git

        def counted(root, *args, **kwargs):
            ran.append(args[0])
            return real(root, *args, **kwargs)

        with unittest.mock.patch.object(codeboard_source, "READ_CHUNK", 2), \
                unittest.mock.patch.object(codeboard_source, "git", counted):
            answers = self.source.read_many(ENGI, rev, paths)
            self.assertEqual(ran, [])
            first = next(answers)
            self.assertEqual(ran, ["rev-parse", "cat-file", "cat-file"])              # the first chunk and no more
            got = [first, *answers]
        self.assertEqual(ran.count("rev-parse"), 1)
        self.assertEqual(len(ran), 7)     # the revision once; 2, 3 (one missing) and (no blob) 1 calls for the 3 chunks
        self.assertEqual([path for path, _ in got], paths)
        self.assertEqual(got[1][1].code, "forbidden")                                 # refused alone, beside a read one
        for path, answer in got:
            if path != ".env":
                self.assertEqual(answer, self.read(rev, path), path)
        ran.clear()
        with unittest.mock.patch.object(codeboard_source, "READ_CHUNK", 1), \
                unittest.mock.patch.object(codeboard_source, "git", counted):
            gone = list(self.source.read_many(ENGI, self.at("a" * 40), ["README.md", "src/loader.py"]))
            self.assertEqual(list(self.source.read_many(ENGI, rev, [])), [])
        self.assertEqual(ran, ["rev-parse"])             # a revision that is not there is asked once; no paths, no git
        self.assertEqual([(path, answer.code) for path, answer in gone],
                         [("README.md", "not_found"), ("src/loader.py", "not_found")])

    def test_a_credential_file_is_refused_at_every_door(self):
        self.put(".env", "TOKEN=hunter2\n")
        second = self.commit("oops")
        self.assertEqual(self.read(self.at(second), ".env")["error"], "forbidden")
        self.assertEqual(self.call("source.search", {"rev": self.at(second), "query": "hunter2"})["matches"], [])
        compared = self.call("compare.raw", {"base": self.at(self.first), "head": self.at(second)})
        self.assertEqual((compared["files"], compared["truncated"]), ([], True))
        self.assertEqual(self.read(self.at(second), "../demo/.env")["error"], "invalid")

    def test_tree_and_search_answer_at_the_revision(self):
        self.put("src/later.py", "def load(): pass\n")
        self.commit("later")
        tree = self.call("source.tree", {"rev": self.at(self.first)})["entries"]
        self.assertEqual([(e["path"], e["type"]) for e in tree], [("src", "dir"), ("README.md", "file")])
        under = self.call("source.tree", {"rev": self.at(self.first), "path": "src"})["entries"]
        self.assertEqual(under, [{"path": "src/loader.py", "type": "file", "size": len(LOADER)}])
        found = self.call("source.search", {"rev": self.at(self.first), "query": "def load"})
        self.assertEqual(found["matches"], [{"path": "src/loader.py", "line": 3, "text": "def load(path):"}])
        regex = self.call("source.search", {"rev": self.at(self.first), "query": r"^import\s+os$", "regex": True})
        self.assertEqual([m["line"] for m in regex["matches"]], [1])


class PathForms(RepoCase):
    """What the contract's path rule lets through and nothing here may hand to git or the disk."""

    def refused(self, form, *paths):
        rev = self.at(self.first)
        for path in paths:
            ref = {"path": path, "side": "head", "startLine": 1, "endLine": 1}
            doors = (("source.read", {"rev": rev, "path": path}),
                     ("source.tree", {"rev": rev, "path": path}),
                     ("source.search", {"rev": rev, "query": "x", "path": path}),
                     ("compare.raw", {"base": rev, "head": rev, "paths": [path]}),
                     ("board.create", {"requestId": "form", "document": self.board(
                         rev, [{"id": "peek", "kind": "code_peek", "ref": ref}])}),
                     ("target.resolve", {"requestId": "take", "request": {"kind": "snapshot",
                                                                          "includeUntracked": [path]}}))
            for call, args in doors:
                with self.subTest(path=path, call=call):
                    out = self.call(call, args)
                    self.assertEqual(out["error"], "invalid", out)
                    self.assertIn(form, out["detail"])

    def test_an_option_like_path_is_refused_by_name(self):
        self.refused("an option-like path", "-x", "--output=x")

    def test_a_glob_path_is_refused_by_name(self):
        self.refused("a glob pattern", "src/*.py", "src/loade?.py")

    def test_a_bracket_path_means_its_own_file_and_no_sibling(self):
        """Read as a pattern, "app/[id]" would also match "app/i". Git is given every path literally."""
        self.put("app/[id]/page.tsx", "const own = 1;\n")
        self.put("app/i/page.tsx", "const sibling = 1;\n")
        rev = self.at(self.commit("routes"))
        self.assertEqual(self.read(rev, "app/[id]/page.tsx")["text"], "const own = 1;\n")
        tree = self.call("source.tree", {"rev": rev, "path": "app/[id]"})["entries"]
        self.assertEqual([e["path"] for e in tree], ["app/[id]/page.tsx"])
        found = self.call("source.search", {"rev": rev, "query": "const", "path": "app/[id]"})["matches"]
        self.assertEqual([m["path"] for m in found], ["app/[id]/page.tsx"])
        compared = self.call("compare.raw", {"base": self.at(self.first), "head": rev, "paths": ["app/[id]"]})
        self.assertEqual(([f["path"] for f in compared["files"]], compared["truncated"]), (["app/[id]/page.tsx"], False))

    def test_a_control_character_path_is_refused_by_name(self):
        self.refused("a path holding a control character", "src/a\nb", "src/a\tb", "src/a\x7fb")

    def test_a_path_into_git_is_refused_by_name(self):
        self.refused("a path into .git", ".git/config", "src/.GIT/x", ".git./config", "GIT~1/config")

    def test_a_pins_repo_name_never_chooses_the_root(self):
        for name in ("other", str(self.dir), "../demo"):
            rev = {"repo": name, "commit": self.first}
            for call, args in (("source.read", {"rev": rev, "path": "README.md"}), ("source.tree", {"rev": rev}),
                               ("source.search", {"rev": rev, "query": "x"}),
                               ("compare.raw", {"base": self.at(self.first), "head": rev})):
                with self.subTest(repo=name, call=call):
                    self.assertEqual(self.call(call, args)["error"], "not_found")
        document = self.board({"repo": "other", "commit": self.first}, [self.peek()])
        self.assertEqual(self.write("board.create", document=document)["error"], "not_found")


class FenceRoots(RepoCase):
    """One load() judges all its paths against one reading of the fence roots, and the next load reads them again. The
    other room here is made up: its folders sit in the temporary repository and only the patched registry names it."""

    SECRET = "other/state/notes.txt"                                     # no credential name: only the registry fences it

    def setUp(self):
        super().setUp()
        self.put(self.SECRET, "synthetic\n")
        self.commit_id = self.commit("another room")
        self.view = self.source.view(ENGI, self.at(self.commit_id))
        self.homes = []
        for patched in (unittest.mock.patch.object(resolve, "_homes", lambda: list(self.homes)),
                        unittest.mock.patch.object(resolve, "Roots", wraps=resolve.Roots),
                        unittest.mock.patch.object(codeboard_source, "git", wraps=codeboard_source.git)):
            patched.start()
            self.addCleanup(patched.stop)

    def register(self):
        self.homes.append(tuple(resolve.real(str(self.repo / "other" / leaf)) for leaf in ("state", "chairs")))

    def refused(self, call, *args):
        with self.assertRaises(model.CodeboardError) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, "forbidden")
        self.assertIn("it is a room secret", str(caught.exception))

    def test_one_load_reads_the_roots_once_and_the_next_load_reads_them_again(self):
        paths = ["README.md", "src/loader.py", self.SECRET]
        self.assertEqual([loaded.status for loaded in self.source.load(self.view, paths).values()], ["ok"] * 3)
        self.assertEqual(resolve.Roots.call_count, 1)
        self.register()                                                  # between two loads
        refused = {}
        self.source.load(self.view, paths, refused)
        self.assertEqual((resolve.Roots.call_count, list(refused)), (2, [self.SECRET]))

    def test_another_rooms_state_beside_a_safe_path_is_refused_before_git_or_stored_content(self):
        self.register()
        blob = unittest.mock.Mock()
        snapshot = self.view._replace(files={self.SECRET: {"sha256": "0" * 64, "size": 1}}, blob=blob)
        codeboard_source.git.reset_mock()
        self.refused(self.source.load, snapshot, ["README.md", self.SECRET])
        codeboard_source.git.assert_not_called()
        blob.assert_not_called()
        refused = {}
        self.assertEqual(list(self.source.load(self.view, ["README.md", self.SECRET], refused)), ["README.md"])
        asked = b"".join(call.kwargs.get("stdin", b"") for call in codeboard_source.git.call_args_list)
        self.assertIn(b"README.md", asked)
        self.assertNotIn(b"other/state", asked)

    def test_a_link_into_another_rooms_state_is_refused(self):
        link = self.repo / "alias"
        try:
            import _winapi
            _winapi.CreateJunction(str(self.repo / "other" / "state"), str(link))
        except (ImportError, OSError):
            try:
                link.symlink_to(self.repo / "other" / "state", target_is_directory=True)   # the POSIX form of a junction
            except OSError:
                self.skipTest("this box makes neither junctions nor symlinks")
        self.register()
        codeboard_source.git.reset_mock()
        self.refused(self.source.load, self.view, ["README.md", "alias/notes.txt"])
        codeboard_source.git.assert_not_called()

    def test_a_caller_that_passes_no_roots_reads_them_for_every_path(self):
        root = str(self.repo)
        for _ in range(2):
            codeboard_source.fence(root, "README.md")
            files.check_path(str(self.repo / "README.md"))
        self.assertEqual(resolve.Roots.call_count, 4)
        self.register()
        self.refused(codeboard_source.fence, root, self.SECRET)

    def test_what_the_fence_cost_is_added_to_the_sum_a_caller_hands_down(self):
        now = [0]

        def costing(seconds, real):
            def call(*args):
                now[0] += seconds
                return real(*args)
            return call

        spent = {"fence_nested_s": 0}
        with (unittest.mock.patch.object(codeboard_source, "time", types.SimpleNamespace(monotonic=lambda: now[0])),
              unittest.mock.patch.object(resolve, "Roots", costing(4, resolve.Roots)),
              unittest.mock.patch.object(files, "check_path", costing(1, files.check_path))):
            list(self.source.read_many(ENGI, self.at(self.commit_id), ["README.md", "src/loader.py"], spent=spent))
            self.assertEqual(spent["fence_nested_s"], 6)                 # one reading of the roots, two paths judged
            self.source.tree(ENGI, {"rev": self.at(self.commit_id), "path": "src"}, spent=spent)
            self.assertEqual(spent["fence_nested_s"], 11)                # a listed directory reads the roots for itself

    def test_a_registry_that_cannot_be_read_stops_the_load_before_git(self):
        codeboard_source.git.reset_mock()
        with unittest.mock.patch.object(resolve, "_homes", side_effect=registry.RegistryError("unreadable")):
            with self.assertRaises(registry.RegistryError):
                self.source.load(self.view, ["README.md"])
        codeboard_source.git.assert_not_called()


class Compare(RepoCase):
    def test_added_deleted_renamed_modified_and_binary_files(self):
        self.put("src/loader.py", LOADER.replace("read_text", "read_bytes"))
        self.git("mv", "README.md", "GUIDE.md")
        self.put("new.txt", "one\ntwo\n")
        self.put("blob.bin", b"\0\1")
        second = self.commit("second")
        out = self.call("compare.raw", {"base": self.at(self.first), "head": self.at(second)})
        files = {f["path"]: f for f in out["files"]}
        self.assertEqual({p: f["status"] for p, f in files.items()},
                         {"src/loader.py": "modified", "GUIDE.md": "renamed", "new.txt": "added", "blob.bin": "added"})
        self.assertEqual((files["GUIDE.md"]["oldPath"], files["GUIDE.md"]["hunks"]), ("README.md", []))
        self.assertTrue(files["blob.bin"]["binary"])
        added = files["new.txt"]["hunks"][0]
        self.assertEqual((added["oldStart"], added["oldLines"], added["newStart"], added["newLines"], added["lines"]),
                         (0, 0, 1, 2, ["+one", "+two"]))
        changed = files["src/loader.py"]["hunks"][0]
        self.assertEqual((changed["oldStart"], changed["lines"][-2:]),
                         (1, ["-    return path.read_text()", "+    return path.read_bytes()"]))
        back = self.call("compare.raw", {"base": self.at(second), "head": self.at(self.first),
                                         "paths": ["new.txt"]})["files"]
        self.assertEqual([(f["path"], f["status"]) for f in back], [("new.txt", "deleted")])


class Hunks(RepoCase):
    def test_each_pair_gets_its_own_hunks_in_order(self):
        pairs = [(f"f{n}.txt", b"head\nsame\n", f"head\nfile {n}\n".encode()) for n in range(12)]     # git lists 10 before 2
        found = codeboard_source.hunks(pairs)
        self.assertEqual([mine[0]["lines"][-1] for mine in found], [f"+file {n}" for n in range(12)])
        ident = hashlib.sha256("\0".join(("f0.txt", "(1, 2, 1, 2)", " head", "-same", "+file 0")).encode()).hexdigest()
        self.assertEqual(found[0][0]["id"], ident[:16])

    def test_counts_line_ends_and_header_like_content_are_read_as_written(self):
        kept = b"diff --git a/a/9 b/b/9\n@@ -9 +9 @@\n\\ no\n"
        found = codeboard_source.hunks([("head", b"-- a\n" + kept, b"++ b\n" + kept), ("one", b"x\n", b"y\n"),
                                        ("open", b"a\nb", b"a\nc"), ("crlf", b"one\r\ntwo\r\n", b"one\ntwo\n"),
                                        ("new", b"", b"n\n"), ("gone", b"n\n", b""), ("empty", b"", b""),
                                        ("same", b"s\n", b"s\n")])
        read = [[((h["oldStart"], h["oldLines"], h["newStart"], h["newLines"]), h["lines"]) for h in mine]
                for mine in found]
        self.assertEqual(read, [
            [((1, 4, 1, 4), ["--- a", "+++ b", " diff --git a/a/9 b/b/9", " @@ -9 +9 @@", " \\ no"])],
            [((1, 1, 1, 1), ["-x", "+y"])],
            [((1, 2, 1, 2), [" a", "-b", "+c"])],
            [((1, 2, 1, 2), ["-one", "-two", "+one", "+two"])],
            [((0, 0, 1, 1), ["+n"])],
            [((1, 1, 0, 0), ["-n"])],
            [], []])

    def test_sides_that_differ_with_no_hunk_are_refused(self):
        with unittest.mock.patch.object(codeboard_source, "_patch", lambda pairs: b""):
            with self.assertRaises(model.CodeboardError) as refused:
                codeboard_source.hunks([("a.py", b"1\n", b"2\n")])
        self.assertEqual(refused.exception.code, "unavailable")
        self.assertIn("'a.py'", refused.exception.detail)

    def test_once_the_budget_is_spent_git_is_not_run_again(self):
        for n in range(6):
            self.put(f"f{n}.txt", "old\n")
        base = self.commit("old")
        for n in range(6):
            self.put(f"f{n}.txt", "new 1\nnew 2\nnew 3\n")
        head = self.commit("new")                                # 4 hunk lines a file
        ran, real = [], codeboard_source.hunks
        with unittest.mock.patch.object(codeboard_source, "DIFF_CHUNK", 2), \
                unittest.mock.patch.object(codeboard_source, "DIFF_LINES", 6), \
                unittest.mock.patch.object(codeboard_source, "hunks", lambda pairs: ran.append(len(pairs)) or real(pairs)):
            out = self.call("compare.raw", {"base": self.at(base), "head": self.at(head)})
        self.assertEqual(ran, [2])
        self.assertEqual([(f["tooLarge"], len(f["hunks"])) for f in out["files"]], [(False, 1)] + [(True, 0)] * 5)
        self.assertTrue(out["truncated"])
        self.assertEqual(os.listdir(config.SCRATCH / "codeboard-diff" / config.PROJECT), [])      # the copies are gone

    def test_nothing_configured_runs_on_or_rewrites_the_copies(self):
        """The copies sit inside a repository, under a user whose own files would run a program on them and rewrite
        their line ends. The control shows plain git doing it; the last two show each null setting is what stops it."""
        home, marker = self.dir / "home", self.dir / "ran"
        run = f"echo ran >> '{marker.as_posix()}'"
        (home / ".config" / "git").mkdir(parents=True)
        (home / ".config" / "git" / "attributes").write_bytes(b"* filter=mark text eol=lf\n")
        for path, key, value in ((home / ".gitconfig", "filter.mark.clean", f"{run}; cat"),
                                 (home / ".gitconfig", "diff.external", f"{run} #"),
                                 (home / ".gitconfig", "core.autocrlf", "true"),
                                 (self.repo / ".git" / "config", "diff.external", f"{run} #")):
            self.git("config", "-f", str(path), key, value)
        hostile = {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
                   "GIT_EXTERNAL_DIFF": f"{run} #"}
        pair = [("a.py", b"one\r\n", b"one\n")]
        scratch = unittest.mock.patch.object(config, "SCRATCH", self.repo / "_scratch")
        with scratch, unittest.mock.patch.dict(os.environ, hostile):
            plain = self.dir / "plain"
            for side, data in zip("ab", pair[0][1:]):
                (plain / side).mkdir(parents=True)
                (plain / side / "0").write_bytes(data)
            subprocess.run(["git", "diff", "--no-index", "--no-ext-diff", "--no-textconv", "a", "b"], cwd=plain,
                           capture_output=True)
            self.assertTrue(marker.exists(), "the control: plain git runs the configured filter")
            marker.unlink()
            self.assertEqual(codeboard_source.hunks(pair)[0][0]["lines"], ["-one", "+one"])
            self.assertFalse(marker.exists())
            real = codeboard_source._diff_env
            without_global = lambda ceiling: {k: v for k, v in real(ceiling).items() if k != "GIT_CONFIG_GLOBAL"}
            for name, value in (("_diff_env", without_global), ("DIFF_SETTINGS", ())):
                with self.subTest(without=name), unittest.mock.patch.object(codeboard_source, name, value):
                    with self.assertRaises(model.CodeboardError) as refused:
                        codeboard_source.hunks(pair)                # the line-end change is rewritten away
                    self.assertIn("no hunk", refused.exception.detail)


def lock_file(packages, bumped=()):
    """The shape of an npm lock file: long, with most lines repeated many times over."""
    out = ['{', '  "packages": {']
    for n in range(packages):
        version = f"1.{n % 7}.{1 if n in bumped else 0}"
        digest = hashlib.sha512(f"{n}-{version}".encode()).hexdigest()[:86]
        out += [f'    "node_modules/pkg-{n:05}": {{', f'      "version": "{version}",',
                f'      "resolved": "https://registry.npmjs.org/pkg-{n:05}/-/pkg-{n:05}-{version}.tgz",',
                f'      "integrity": "sha512-{digest}",', '      "license": "MIT",', '      "dependencies": {',
                '        "tslib": "^2.0.0"', '      },', '      "engines": {', '        "node": ">=12"', '      }', '    },']
    return "\n".join(out + ['  }', '}', ''])


class LockFiles(RepoCase):
    """P52-41, over the real listener: a lock file pair under the budget (about 1 MiB) and one over it (about 1.9 MiB)."""

    def test_both_sizes_compare_quickly_and_hold_no_other_call(self):
        sizes = {"lock-1m.json": 2400, "lock-1900k.json": 4500}
        for path, packages in sizes.items():
            self.put(path, lock_file(packages))
        for n in range(20):
            self.write("board.create", document=dict(self.board(self.at(self.first), []), id=f"board-{n}"))
        base = self.commit("locks")
        for path, packages in sizes.items():
            self.put(path, lock_file(packages, range(0, packages, 2)))
        head = self.commit("bumped")
        project = unittest.mock.patch("room.server.arcid.project", lambda arc: {"repo_root": str(self.repo)})
        project.start()
        self.addCleanup(project.stop)
        server = make_server(Store(), "tok", port=0)
        server.codeboard = {**self.boards.handlers(), **self.source.handlers()}
        server.origin = url = f"http://127.0.0.1:{server.server_address[1]}"
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def post(call, args):
            request = urllib.request.Request(
                url + "/api/codeboard", data=json.dumps({"call": call, "arc": ENGI.arc, "args": args}).encode(),
                headers={"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": url}, method="POST")
            start = time.perf_counter()
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read()), time.perf_counter() - start

        for path in sizes:
            with self.subTest(path=path):
                got = {}

                def compare():
                    try:
                        got["out"] = post("compare.raw", {"base": self.at(base), "head": self.at(head), "paths": [path]})
                    except OSError as e:
                        got["failed"] = repr(e)

                worker = threading.Thread(target=compare, daemon=True)
                worker.start()
                listed = []
                while worker.is_alive() or not listed:
                    listed.append(post("board.list", {})[1])
                    time.sleep(0.02)
                worker.join()
                self.assertNotIn("failed", got)
                out, took = got["out"]
                entry = out["files"][0]
                lines = sum(len(h["lines"]) for h in entry["hunks"])
                print(f"\n{path}: {(self.repo / path).stat().st_size} bytes, compare {took:.2f}s, tooLarge "
                      f"{entry['tooLarge']}, hunk lines {lines}, board.list beside it x{len(listed)} "
                      f"max {max(listed):.3f}s median {sorted(listed)[len(listed) // 2]:.3f}s", flush=True)
                over = path == "lock-1900k.json"
                self.assertEqual((entry["tooLarge"], out["truncated"], lines > 0), (over, over, not over))
                self.assertLess(took, 5)
                self.assertLess(max(listed), 2)


class WorkingFiles(RepoCase):
    def snapshot(self):
        return self.write("target.resolve", request={"kind": "snapshot"})["pins"]

    def test_a_file_a_snapshot_could_not_capture_is_not_shown_as_deleted(self):
        (self.repo / "README.md").unlink()
        self.put("README.md/inner.txt", "now a directory\n")
        pins = self.snapshot()
        compared = self.call("compare.raw", {"base": pins["base"], "head": pins["head"]})
        self.assertEqual((compared["files"], compared["truncated"]), ([], True))

    def test_a_snapshots_lines_match_as_committed_lines_do_with_a_cr_kept(self):
        self.put("src/loader.py", LOADER.replace("read_text", "read_bytes"))
        self.put("README.md", "# demo\r\nmore\r\n")
        head = self.snapshot()["head"]
        found = self.call("source.search", {"rev": head, "query": r"(read_bytes\(\)|demo)\s$", "regex": True})
        self.assertEqual([(m["path"], m["text"]) for m in found["matches"]], [("README.md", "# demo")])


class Quotes(RepoCase):
    def test_a_receipt_quotes_what_the_pin_says_and_refuses_a_wrong_claim(self):
        made = self.write("board.create", document=self.board(self.at(self.first), [self.peek()]))
        self.assertEqual([(q["first"], q["last"]) for q in made["quotes"]],
                         [("def load(path):", "    return path.read_text()")])
        for block, word in ((self.peek(quote={"first": "def save():", "last": ""}), "is not what"),
                            (self.peek(3, 40), "has 4 lines")):
            out = self.write("board.mutate", boardId="board-a", expectedVersion=1,
                             ops=[{"op": "replace", "id": "peek", "block": block}])
            self.assertEqual(out["error"], "invalid")
            self.assertIn(word, out["detail"])

    def test_a_boards_references_are_read_by_revision_and_path_not_one_git_run_each(self):
        self.put("src/other.py", "a\nb\n")
        second = self.commit("another")

        def cite(ident, path, line, commit):
            return {"id": ident, "kind": "code_peek",
                    "ref": {"path": path, "side": "head", "startLine": line, "endLine": line, "pin": self.at(commit)}}
        blocks = [cite("a", "src/loader.py", 1, second), cite("b", "src/loader.py", 1, self.first),
                  cite("c", "src/other.py", 2, second), cite("d", "src/loader.py", 3, second)]
        with unittest.mock.patch.object(codeboard_source, "git", wraps=codeboard_source.git) as ran:
            made = self.write("board.create", document=self.board(self.at(second), blocks))
        self.assertEqual([(q["owner"], q["first"]) for q in made["quotes"]],
                         [("a", "import os"), ("b", "import os"), ("c", "b"), ("d", "def load(path):")])
        self.assertEqual(sum(call.args[1] == "cat-file" for call in ran.call_args_list), 4)      # two per revision
        wrong = [cite("a", "src/loader.py", 4, second), cite("b", "src/loader.py", 40, self.first),
                 cite("c", "src/other.py", 9, second)]
        out = self.write("board.mutate", boardId="board-a", expectedVersion=1,
                         ops=[{"op": "remove", "id": ident} for ident in "abcd"]
                             + [{"op": "insert", "block": block} for block in wrong])
        self.assertIn("block 'b'", out["detail"])                      # the first in order, not the first revision read

    def test_a_retarget_that_strands_a_reference_lands_unquoted(self):
        self.write("board.create", document=self.board(self.at(self.first), [self.peek()]))
        (self.repo / "src" / "loader.py").rename(self.repo / "src" / "gone.txt")
        second = self.commit("moved away")
        out = self.write("board.mutate", boardId="board-a", expectedVersion=1,
                         ops=[{"op": "retarget", "target": {"kind": "plan"}, "pins": {"head": self.at(second)}}])
        self.assertEqual((out["version"], out["quotes"]), (2, []))


if __name__ == "__main__":
    unittest.main()
