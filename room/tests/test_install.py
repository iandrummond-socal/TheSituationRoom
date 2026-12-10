"""oc#302 step 2a: room.install puts one accepted main commit where rooms can run from it, and coderef reads its marker."""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from room import coderef, install, room_tasks
from room.tests import test_codeboard_runtime_cache as runtime_cache
from tools import codeboard_build

ATTRIBUTES = (pathlib.Path(__file__).resolve().parents[2] / ".gitattributes").read_text(encoding="ascii")
SEMANTIC_FILES = {"codeboard/runtime-manifest.json", "codeboard/THIRD_PARTY_NOTICES.md",
                  "codeboard-runtime/semantic/worker.mjs", "codeboard-runtime/semantic/SOURCE_TREE"}

FILES = {"room/a.py": "print('a')\n", "room/run_room.vbs": "launcher 1\n", "room/restart_room.vbs": "helper 1\n", "web/x.js": "x\n",
         "pushbroker/p.py": "p\n", "canon/project/c.md": "c\n", "_scratch/skip.txt": "no\n", "canon/foundation/skip.md": "no\n"}
PAYLOAD_FILES = {"room/a.py", "room/run_room.vbs", "room/restart_room.vbs", "web/x.js", "pushbroker/p.py", "canon/project/c.md"}
ROOT_FILES = {"current.txt", "python.txt", "run_room.vbs", "restart_room.vbs"}  # beside the version dirs, nothing else


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


class Installs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(tmp.name))     # the real spelling: /var is a link on macOS
        self.repo, self.root = self.tmp / "repo", self.tmp / "app"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        self.first = self.commit(FILES)

    def commit(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-m", "c")
        return git(self.repo, "rev-parse", "HEAD")

    def install(self, ref="main"):
        return install.install(ref, repo=self.repo, root=self.root)

    def test_installs_exactly_the_payload_with_its_marker_and_selects_it(self):
        out = self.install()
        self.assertEqual((out["action"], out["sha"], out["current"]), ("installed", self.first, {"ref": self.first, "error": None}))
        version = self.root / self.first
        files = install._files(version)
        self.assertEqual(files, PAYLOAD_FILES | {"INSTALLED_REF"})
        self.assertEqual((version / "INSTALLED_REF").read_text(), self.first + "\n")
        self.assertEqual({p.name for p in self.root.iterdir()}, ROOT_FILES | {self.first})              # no temp left
        self.assertEqual((self.root / "run_room.vbs").read_text(), "launcher 1\n")
        self.assertEqual((self.root / "restart_room.vbs").read_text(), "helper 1\n")

    def test_the_helper_launcher_follows_the_selected_version_and_a_rollback_target_without_one_keeps_the_published_one(self):
        self.install()
        second = self.commit({"room/restart_room.vbs": "helper 2\n"})
        self.install()
        self.assertEqual((self.root / "restart_room.vbs").read_text(), "helper 2\n")
        git(self.repo, "rm", "-q", "room/restart_room.vbs")
        git(self.repo, "commit", "-q", "-m", "drop helper")
        out = self.install()                                                       # a version that predates the helper launcher
        self.assertEqual((out["action"], out["current"]["ref"] != second), ("installed", True))
        self.assertEqual((self.root / "restart_room.vbs").read_text(), "helper 2\n")

    def test_no_helper_launcher_in_the_version_or_published_installs_nothing(self):
        git(self.repo, "rm", "-q", "room/restart_room.vbs")
        git(self.repo, "commit", "-q", "-m", "drop helper")
        with self.assertRaisesRegex(install.InstallError, "no room/restart_room.vbs and none is published"):
            self.install()
        self.assertFalse(self.root.exists())

    def test_the_stewards_canon_ships_once_a_commit_has_it_and_an_older_commit_without_it_still_installs(self):
        """P23-2: canon/steward is room.host's boot assets. self.first predates it, as every sha before dfb02c9 does."""
        self.install()                                                             # no canon/steward: still a whole install
        second = self.commit({"canon/steward/The_Steward.md": "s\n", "canon/steward/Steward_Charter.md": "c\n"})
        self.install()
        self.assertEqual(install._files(self.root / second),
                         PAYLOAD_FILES | {"canon/steward/The_Steward.md", "canon/steward/Steward_Charter.md", "INSTALLED_REF"})
        self.assertEqual(self.install(self.first)["current"]["ref"], self.first)     # the rollback target, already on disk

    def test_steward_anchor_card_ships_when_present_and_older_commit_without_it_installs(self):
        self.install()                                                             # no anchors root in this commit
        second = self.commit({"canon/anchors/steward/Anchor_Card.md": "reviewed card\n"})
        self.install()
        self.assertEqual((self.root / second / "canon/anchors/steward/Anchor_Card.md").read_text(),
                         "reviewed card\n")
        self.assertEqual(self.install(self.first)["current"]["ref"], self.first)

    def test_a_second_install_of_the_same_commit_changes_nothing_but_says_so(self):
        self.install()
        seen = (self.root / self.first / "room" / "a.py").stat().st_mtime_ns
        out = self.install()
        self.assertEqual(out["action"], "selected existing version")
        self.assertEqual((self.root / self.first / "room" / "a.py").stat().st_mtime_ns, seen)

    def test_selecting_an_older_version_moves_the_pointer_and_reports_the_one_on_disk(self):
        self.install()
        second = self.commit({"room/a.py": "print('b')\n"})
        self.assertEqual(self.install()["current"]["ref"], second)
        out = self.install(self.first)
        self.assertEqual((out["action"], out["current"]["ref"]), ("selected existing version", self.first))
        self.assertEqual((self.root / "current.txt").read_text(), self.first + "\n")
        self.assertTrue((self.root / second / "INSTALLED_REF").is_file())                              # never deleted

    def bundle(self, more=None):
        """A commit shipping a built Code Map bundle beside its codeboard/ source, unstamped, under the repo's own attributes
        and this box's autocrlf: the files here are written CRLF, so a converted one would not match its blob."""
        git(self.repo, "config", "core.autocrlf", "true")
        return self.commit({".gitattributes": ATTRIBUTES, "codeboard/src/a.ts": "1\n", "web/codeboard/mount.js": "m\n",
                            "web/codeboard/assets/codeboard.js": "built\n", **(more or {})})

    def stamp(self, *folders):
        """A commit stamping those built folders with the real writer, from the codeboard/ tree they sit beside."""
        with mock.patch.object(codeboard_build, "REPO", self.repo):
            for folder in folders or (install.BUNDLE,):
                codeboard_build.stamp(folder, git(self.repo, "rev-parse", "HEAD:codeboard"))
        return self.commit({})

    def test_a_code_map_bundle_installs_only_when_its_stamp_proves_it_current_and_is_named_when_left_out(self):
        unstamped = self.bundle()
        left_out = [(unstamped, "installed"), (unstamped, "selected existing version")]
        fresh = self.stamp()
        self.assertNotIn("stale_bundle", self.install())
        self.assertEqual((self.root / fresh / "web/codeboard/assets/codeboard.js").read_text(), "built\n")
        stale = self.commit({"codeboard/tests/b.ts": "2\n"})                       # any codeboard change, a test too
        self.stamp()
        rebuilt = self.commit({"web/codeboard/assets/codeboard.js": "other\n"})     # same tree, a file the stamp does not list
        added = self.commit({"web/codeboard/assets/codeboard.js": "built\n", "web/codeboard/assets/stray.js": "s\n"})
        cases = [(*row, "it has no source stamp") for row in left_out]
        cases += [(stale, "installed", "its stamp names codeboard tree"),
                  (rebuilt, "installed", "does not list exactly the files"), (added, "installed", "does not list exactly the files")]
        for sha, action, why in cases:
            with contextlib.redirect_stderr(io.StringIO()) as said:
                out = self.install(sha)
            self.assertEqual((out["action"], out["current"]["ref"]), (action, sha))
            self.assertIn("Codeboard unavailable", out["stale_bundle"])
            self.assertIn(why, out["stale_bundle"])
            self.assertIn(out["stale_bundle"], said.getvalue())
            self.assertEqual({f for f in install._files(self.root / sha) if f.startswith("web/")}, {"web/x.js", "web/codeboard/mount.js"})

    def test_an_installed_version_holding_a_stale_bundle_is_refused_and_left_as_it_is(self):
        self.bundle()
        self.stamp()
        stale = self.commit({"codeboard/tests/b.ts": "2\n"})
        with mock.patch.object(install, "_unproved", return_value={}):             # as an installer without the check left it
            self.install()
        self.install(self.first)
        seen = install._files(self.root / stale)
        with self.assertRaisesRegex(install.InstallError, "holds the unproved web/codeboard/assets; not selected. Codeboard"):
            self.install(stale)
        self.assertEqual(install._files(self.root / stale), seen)
        self.assertEqual((self.root / "current.txt").read_text(), self.first + "\n")

    def shipping_runtime(self):
        """-> (a commit that ships the semantic worker, stamped, with a stand-in runtime manifest; a prepared cache for it)."""
        stand_in = runtime_cache.Runtime()
        stand_in.setUp()
        self.addCleanup(stand_in.doCleanups)
        stand_in.prepare()
        self.bundle({"codeboard/runtime-manifest.json": json.dumps(stand_in.manifest), "codeboard/THIRD_PARTY_NOTICES.md": "n\n",
                     "codeboard-runtime/semantic/worker.mjs": "worker\n",
                     "codeboard-runtime/semantic/tree-sitter-python.wasm": "grammar\n"})
        return self.stamp(install.BUNDLE, install.SEMANTIC), stand_in.cache

    def test_a_commit_shipping_the_semantic_worker_gets_the_runtime_from_the_default_cache_and_reselects_without_it(self):
        sha, cache = self.shipping_runtime()
        local = self.tmp / "local"
        with mock.patch.dict(os.environ, LOCALAPPDATA=str(local)):
            shutil.copytree(cache, install.default_cache())
            out = self.install()
        self.assertEqual((out["action"], out["current"]["ref"], "stale_bundle" in out), ("installed", sha, False), out)
        version = self.root / sha
        files = install._files(version)
        self.assertLessEqual(SEMANTIC_FILES | {"codeboard-runtime/node/node.exe", "codeboard-runtime/staged.json",
                                               "codeboard-runtime/node_modules/pyright/package.json"}, files)
        self.assertNotIn("codeboard/src/a.ts", files)
        self.assertEqual((version / "codeboard-runtime/semantic/worker.mjs").read_bytes(),
                         (self.repo / "codeboard-runtime/semantic/worker.mjs").read_bytes())
        self.install(self.first)                                  # a commit from before the runtime: no manifest, no cache
        self.assertEqual(install._files(self.root / self.first), PAYLOAD_FILES | {"INSTALLED_REF"})
        again = install.install(sha, repo=self.repo, root=self.root, runtime_cache=self.tmp / "gone")
        self.assertEqual((again["action"], again["current"]["ref"]), ("selected existing version", sha))
        self.install(self.first)
        for name, data in (("codeboard-runtime/semantic/tree-sitter-python.wasm", b"Grammar\r\n"),      # one byte changed
                           ("web/codeboard/assets/stray.js", b"s")):
            path = version / name
            held = path.read_bytes() if path.exists() else None
            path.write_bytes(data)
            with self.assertRaisesRegex(install.InstallError, f"{name} is not the commit's file; not selected"):
                self.install(sha)
            self.assertEqual((self.root / "current.txt").read_text(), self.first + "\n")
            path.unlink() if held is None else path.write_bytes(held)
        (version / "codeboard-runtime/node_modules/pyright/package.json").write_bytes(b"{}")
        with self.assertRaisesRegex(install.InstallError, "staged file changed: node_modules/pyright/package.json; not selected"):
            self.install(sha)
        self.assertEqual((self.root / "current.txt").read_text(), self.first + "\n")

    def test_a_missing_download_is_named_and_installs_and_selects_nothing(self):
        self.install()
        sha, cache = self.shipping_runtime()
        (cache / "typescript-6.0.3.tgz").unlink()
        with self.assertRaisesRegex(install.InstallError, "typescript-6.0.3.tgz: missing from the cache; not selected"):
            install.install(sha, repo=self.repo, root=self.root, runtime_cache=cache)
        self.assertEqual({p.name for p in self.root.iterdir()}, ROOT_FILES | {self.first})
        self.assertEqual((self.root / "current.txt").read_text(), self.first + "\n")

    def refused_untouched(self, sha, cache, words):
        """The install of `sha` from `cache` is refused with `words`, and the selected version, its files and the root are as they were."""
        seen = (install._files(self.root / self.first), {p.name for p in self.root.iterdir()},
                (self.root / "current.txt").read_text())
        with self.assertRaisesRegex(install.InstallError, words):
            install.install(sha, repo=self.repo, root=self.root, runtime_cache=cache)
        self.assertEqual((install._files(self.root / self.first), {p.name for p in self.root.iterdir()},
                          (self.root / "current.txt").read_text()), seen)
        self.assertEqual(seen[2], self.first + "\n")

    def test_an_empty_cache_is_the_named_refusal_and_selects_nothing(self):
        self.install()
        sha, _ = self.shipping_runtime()
        node = "node-v24.22.3-win-x64.zip"
        self.refused_untouched(sha, self.tmp / "empty", f"from the cache .*empty: {node}: missing from the cache; not selected")
        (self.tmp / "empty").mkdir()
        self.refused_untouched(sha, self.tmp / "empty", f"{node}: missing from the cache; not selected")
        with mock.patch.dict(os.environ, LOCALAPPDATA=str(self.tmp / "local")):       # no cache argument: the default, empty too
            self.refused_untouched(sha, None, f"{node}: missing from the cache; not selected")

    def test_a_cache_that_was_handed_in_installs_with_no_network(self):
        sha, cache = self.shipping_runtime()
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("the installer opened a network connection")):
            out = install.install(sha, repo=self.repo, root=self.root, runtime_cache=cache)
        self.assertEqual((out["action"], out["current"]["ref"]), ("installed", sha))
        self.assertIn("codeboard-runtime/node/node.exe", install._files(self.root / sha))

    def test_a_cache_with_the_wrong_bytes_is_refused_before_the_selection_changes(self):
        self.install()
        sha, cache = self.shipping_runtime()
        target = cache / "pyright-1.1.414.tgz"
        good = target.read_bytes()
        for wrong in (good[:len(good) // 2],                                          # cut short
                      runtime_cache.tarred({"package/package.json": b"{}"})):          # well formed, not the pinned archive
            target.write_bytes(wrong)
            self.refused_untouched(sha, cache, "pyright-1.1.414.tgz: its sha512 is not the pinned one; not selected")
        target.write_bytes(good)
        out = install.install(sha, repo=self.repo, root=self.root, runtime_cache=cache)        # the same cache, repaired, installs
        self.assertEqual(out["current"]["ref"], sha)

    def test_a_built_file_that_differs_before_the_rename_installs_and_selects_nothing(self):
        self.install()
        sha, cache = self.shipping_runtime()
        real = install.tarfile.TarFile.extractall

        def damaged(tar, dest, **kwargs):
            real(tar, dest, **kwargs)
            (pathlib.Path(dest) / "codeboard-runtime/semantic/worker.mjs").write_bytes(b"other\n")

        with mock.patch.object(install.tarfile.TarFile, "extractall", damaged):
            with self.assertRaisesRegex(install.InstallError, "semantic/worker.mjs is not the commit's file; not selected"):
                install.install(sha, repo=self.repo, root=self.root, runtime_cache=cache)
        self.assertEqual({p.name for p in self.root.iterdir()}, ROOT_FILES | {self.first})
        self.assertEqual((self.root / "current.txt").read_text(), self.first + "\n")

    def test_a_failed_codeboard_tree_lookup_is_refused_by_name_and_installs_nothing(self):
        real = install._git

        def failing(repo, *args):
            if args[-1].endswith(":codeboard"):
                return subprocess.CompletedProcess(args, 128, b"", b"fatal: boom\n")
            return real(repo, *args)

        with mock.patch.object(install, "_git", failing):
            with self.assertRaisesRegex(install.InstallError, "git rev-parse .*:codeboard: exit 128 fatal: boom"):
                self.install()
        self.assertFalse(self.root.exists())

    def test_a_stale_semantic_worker_is_left_out_by_name_and_the_runtime_is_still_staged(self):
        _, cache = self.shipping_runtime()
        sha = self.commit({"codeboard-runtime/semantic/worker.mjs": "changed\n"})
        with contextlib.redirect_stderr(io.StringIO()):
            out = install.install(sha, repo=self.repo, root=self.root, runtime_cache=cache)
        self.assertIn("Code Map semantics unavailable: codeboard-runtime/semantic is not proven current", out["stale_bundle"])
        self.assertNotIn("Codeboard unavailable", out["stale_bundle"])
        files = install._files(self.root / sha)
        self.assertEqual({f for f in files if f.startswith("codeboard-runtime/semantic/")}, set())
        self.assertIn("codeboard-runtime/node/node.exe", files)

    def test_a_commit_not_on_main_is_refused(self):
        git(self.repo, "checkout", "-b", "side")
        side = self.commit({"room/a.py": "side\n"})
        git(self.repo, "checkout", "main")
        with self.assertRaisesRegex(install.InstallError, "not on main"):
            self.install(side)
        self.assertFalse(self.root.exists())

    def test_an_unknown_ref_is_refused(self):
        with self.assertRaisesRegex(install.InstallError, "not a commit"):
            self.install("nope")

    def test_a_partial_version_is_never_overwritten_or_selected(self):
        self.install()
        second = self.commit({"room/a.py": "print('b')\n"})
        (self.root / second / "room").mkdir(parents=True)                       # a version dir with no marker, no files
        with self.assertRaisesRegex(install.InstallError, "not a complete install"):
            self.install()
        self.assertEqual(install.current(self.root)["ref"], self.first)
        self.assertEqual(install._files(self.root / second), set())

    def test_a_failed_extract_leaves_no_version_and_the_old_pointer(self):
        self.install()
        self.commit({"room/a.py": "print('b')\n"})
        with mock.patch.object(install, "_extract", side_effect=install.InstallError("boom")):
            with self.assertRaisesRegex(install.InstallError, "boom"):
                self.install()
        self.assertEqual(install.current(self.root)["ref"], self.first)
        self.assertEqual({p.name for p in self.root.iterdir()}, ROOT_FILES | {self.first})

    def test_the_launcher_follows_the_selected_version_and_is_published_before_the_pointer(self):
        self.install()
        second = self.commit({"room/run_room.vbs": "launcher 2\n"})
        order = []
        real_publish, real_point = install._publish_launcher, install._point
        with mock.patch.object(install, "_publish_launcher", side_effect=lambda *a: (order.append("launcher"), real_publish(*a))), \
                mock.patch.object(install, "_point", side_effect=lambda *a: (order.append("pointer"), real_point(*a))):
            self.install()
        self.assertEqual(order, ["launcher", "pointer"])
        self.assertEqual((self.root / "run_room.vbs").read_text(), "launcher 2\n")
        self.install(self.first)                                                  # re-selecting refreshes it too
        self.assertEqual((self.root / "run_room.vbs").read_text(), "launcher 1\n")
        self.assertEqual(install.current(self.root)["ref"], self.first)
        self.assertTrue((self.root / second).is_dir())

    def test_python_txt_names_the_installing_interpreter_and_is_written_before_any_launcher(self):
        order = []
        real_python, real_publish, real_point = install._publish_python, install._publish_launcher, install._point
        with mock.patch.object(install, "_publish_python", side_effect=lambda *a: (order.append("python"), real_python(*a))), \
                mock.patch.object(install, "_publish_launcher", side_effect=lambda *a: (order.append("launcher"), real_publish(*a))), \
                mock.patch.object(install, "_point", side_effect=lambda *a: (order.append("pointer"), real_point(*a))):
            self.install()
        self.assertEqual(order, ["python", "launcher", "pointer"])
        self.assertEqual((self.root / "python.txt").read_text(encoding="ascii"), install.sys.executable + "\n")
        self.assertEqual(install.read_python(self.root), install.sys.executable)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".")], [], "no temp file left")

    def test_each_install_rewrites_python_txt_from_the_interpreter_that_ran_it(self):
        self.install()
        other = self.tmp / "other_python.exe"
        other.write_text("", encoding="ascii")
        with mock.patch.object(install.sys, "executable", str(other)):
            self.install()
        self.assertEqual((self.root / "python.txt").read_text(encoding="ascii"), str(other) + "\n")

    def test_an_interpreter_the_launchers_cannot_read_installs_and_selects_nothing(self):
        ascii_file = self.tmp / "ok.exe"
        ascii_file.write_text("", encoding="ascii")
        non_ascii = self.tmp / "pé.exe"
        non_ascii.write_text("", encoding="ascii")
        for bad, why in ((str(self.tmp / "missing.exe"), "not an absolute path to a file"), ("python", "not an absolute path to a file"),
                         ("", "not an absolute path to a file"), (str(non_ascii), "non-ASCII")):
            with self.subTest(bad=bad), mock.patch.object(install.sys, "executable", bad):
                with self.assertRaises(install.InstallError) as caught:
                    self.install()
                self.assertIn(why, str(caught.exception))
                self.assertFalse(self.root.exists(), "nothing installed, published or selected")

    def test_read_python_refuses_a_missing_or_invalid_file_by_name_with_no_fallback(self):
        self.root.mkdir()
        with self.assertRaisesRegex(install.InstallError, "python.txt is missing; run room.install first"):
            install.read_python(self.root)
        good = self.tmp / "py.exe"
        good.write_text("", encoding="ascii")
        for text in ("", "py.exe\n", "\\\\server\\share\\py.exe\n", f'"{good}"\n', str(self.tmp / "nope.exe") + "\n"):
            with self.subTest(text=text):
                (self.root / "python.txt").write_text(text, encoding="ascii")
                with self.assertRaisesRegex(install.InstallError, "does not name an absolute path to an existing file"):
                    install.read_python(self.root)
        (self.root / "python.txt").write_text(f"{good}\nsecond line ignored\n", encoding="ascii")
        self.assertEqual(install.read_python(self.root), str(good))

    def test_the_canon_stdio_launcher_is_published_before_the_pointer_and_a_target_without_it_keeps_the_published_one(self):
        self.commit({"room/canon_stdio_launch.py": "stdio 1\n"})
        order = []
        real_publish, real_point = install._publish_launcher, install._point
        with mock.patch.object(install, "_publish_launcher", side_effect=lambda *a: (order.append("launcher"), real_publish(*a))), \
                mock.patch.object(install, "_point", side_effect=lambda *a: (order.append("pointer"), real_point(*a))):
            self.install()
        self.assertEqual(order, ["launcher", "pointer"])
        self.assertEqual((self.root / "canon_stdio.py").read_text(), "stdio 1\n")
        self.commit({"room/canon_stdio_launch.py": "stdio 2\n"})
        self.install()
        self.assertEqual((self.root / "canon_stdio.py").read_text(), "stdio 2\n")
        git(self.repo, "rm", "-q", "room/canon_stdio_launch.py")
        git(self.repo, "commit", "-q", "-m", "drop stdio launcher")
        self.assertEqual(self.install()["action"], "installed")                    # not refused for lacking it
        self.assertEqual((self.root / "canon_stdio.py").read_text(), "stdio 2\n")

    def test_a_payload_without_the_launcher_installs_nothing_and_keeps_the_pointer(self):
        self.install()
        git(self.repo, "rm", "-q", "room/run_room.vbs")
        git(self.repo, "commit", "-q", "-m", "drop launcher")
        with self.assertRaisesRegex(install.InstallError, "no room/run_room.vbs"):
            self.install()
        self.assertEqual(install.current(self.root)["ref"], self.first)
        self.assertEqual({p.name for p in self.root.iterdir()}, ROOT_FILES | {self.first})

    def test_a_launcher_that_cannot_be_published_keeps_the_old_pointer(self):
        self.install()
        self.commit({"room/a.py": "print('b')\n"})
        with mock.patch.object(install, "_publish_launcher", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.install()
        self.assertEqual(install.current(self.root)["ref"], self.first)

    def test_a_running_version_gaining_pycache_still_counts_as_whole(self):
        self.install()
        pyc = self.root / self.first / "room" / "__pycache__"
        pyc.mkdir()
        (pyc / "a.cpython-313.pyc").write_bytes(b"x")
        self.assertEqual(self.install()["action"], "selected existing version")


    def test_an_install_publishes_no_browser_product_and_reports_none(self):
        """D48 slice 2: the Codex chair launches no chrome-devtools server, so nothing is copied beside app\\ and the result has no
        browser field."""
        out = self.install()
        self.assertNotIn("browser", out)
        self.assertEqual(out["current"]["ref"], self.first)
        self.assertFalse((self.tmp / "vendor").exists())

class Activation(unittest.TestCase):
    setUp = Installs.setUp
    commit = Installs.commit

    def test_one_installer_sha_is_handed_to_the_independent_helper_as_accepted(self):
        with mock.patch.object(room_tasks, "activation_preflight") as preflight, \
                mock.patch.object(room_tasks, "launch_restart", return_value={"room_id": "alpha", "op_id": "op1"}) as launch, \
                mock.patch.object(install, "_resolve", wraps=install._resolve) as resolve:
            result = install.activate("alpha", repo=self.repo, root=self.root)
        preflight.assert_called_once_with("alpha")
        resolve.assert_called_once_with(self.repo, "main")
        launch.assert_called_once_with("alpha", expected_sha=self.first)
        self.assertEqual(result, {"sha": self.first, "room_id": "alpha", "op_id": "op1", "state": "accepted"})
        self.assertEqual(install.current(self.root)["ref"], self.first)

    def test_source_or_task_preflight_refusal_installs_and_restarts_nothing(self):
        for reason in ("missing task", "checkout action", "mismatched action", "multiple actions", "is restarting"):
            with self.subTest(reason=reason), \
                    mock.patch.object(room_tasks, "activation_preflight", side_effect=room_tasks.RoomTaskError(reason)), \
                    mock.patch.object(install, "install") as put, mock.patch.object(room_tasks, "launch_restart") as launch:
                with self.assertRaisesRegex(install.InstallError, reason):
                    install.activate("alpha", repo=self.repo, root=self.root)
                put.assert_not_called()
                launch.assert_not_called()
        with mock.patch.object(room_tasks, "activation_preflight") as preflight, \
                mock.patch.object(install, "install") as put:
            with self.assertRaisesRegex(install.InstallError, "source checkout"):
                install.activate("alpha", repo=self.root, root=self.root)
            preflight.assert_not_called()
            put.assert_not_called()

    def test_installer_failure_never_launches_restart(self):
        with mock.patch.object(room_tasks, "activation_preflight"), \
                mock.patch.object(install, "_extract", side_effect=install.InstallError("extract failed")), \
                mock.patch.object(room_tasks, "launch_restart") as launch:
            with self.assertRaisesRegex(install.InstallError, "extract failed"):
                install.activate("alpha", repo=self.repo, root=self.root)
        launch.assert_not_called()
        self.assertIsNone(install.current(self.root)["ref"])

    def test_launch_failure_keeps_selection_and_names_observed_state(self):
        for up, expected in ((True, "up"), (False, "unknown"), (None, "unknown")):
            with self.subTest(up=up), mock.patch.object(room_tasks, "activation_preflight"), \
                    mock.patch.object(room_tasks, "launch_restart", side_effect=room_tasks.RoomTaskError("Scheduler refused")), \
                    mock.patch.object(room_tasks, "status", side_effect=OSError("probe failed") if up is None else None,
                                      return_value={"up": up}), \
                    mock.patch.object(room_tasks, "read_receipt", return_value={"op_id": "old-op"}):
                with self.assertRaises(install.InstallError) as error:
                    install.activate("alpha", repo=self.repo, root=self.root)
                self.assertIn(self.first, str(error.exception))
                self.assertIn(expected, str(error.exception))
                self.assertIn("Scheduler refused", str(error.exception))
                self.assertNotIn("old-op", str(error.exception))
                self.assertEqual(install.current(self.root)["ref"], self.first)

    def test_cli_activation_is_accepted_and_plain_install_does_not_preflight(self):
        with mock.patch.object(install, "activate", return_value={"sha": self.first, "state": "accepted"}) as activate:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(install.main([self.first, "--restart", "alpha"]), 0)
            activate.assert_called_once_with("alpha", self.first, steward=mock.ANY)
            self.assertIsInstance(activate.call_args.kwargs["steward"], install.switchboard_ctl.Controller)    # the CLI moves a running Steward
            self.assertEqual(json.loads(out.getvalue())["state"], "accepted")
        with mock.patch.object(install, "install", return_value={"sha": self.first}) as put, \
                mock.patch.object(room_tasks, "activation_preflight") as preflight, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.main([self.first]), 0)
        put.assert_called_once_with(self.first, steward=mock.ANY, start_host=False, force_host=False)
        preflight.assert_not_called()
        with mock.patch.object(install, "install", return_value={"sha": self.first}) as put, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.main([self.first, "--start-host"]), 0)
        put.assert_called_once_with(self.first, steward=mock.ANY, start_host=True, force_host=False)
        with mock.patch.object(install, "install", return_value={"sha": self.first}) as put, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.main([self.first, "--start-host", "--force-host"]), 0)
        put.assert_called_once_with(self.first, steward=mock.ANY, start_host=True, force_host=True)
        for argv in (["--status", "--start-host"], [self.first, "--restart", "alpha", "--start-host"], ["--status", "--force-host"],
                     [self.first, "--restart", "alpha", "--force-host"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                install.main(argv)                                                  # --start-host and --force-host are a plain install's only
        with mock.patch.object(install, "status", return_value={"current": {}}) as status, \
                mock.patch.object(install.switchboard_ctl, "Controller") as controller, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(install.main(["--status"]), 0)
        status.assert_called_once_with()
        controller.assert_not_called()                                              # --status builds no controller and touches nothing


SWITCHBOARD_FILES = {"room/run_switchboard.vbs": "steward 1\n", "room/switchboard_task.ps1": "ps 1\n"}


class FakeSteward:
    """Stands in for room.switchboard_ctl.Controller: records the order of its calls against the app root's state."""

    def __init__(self, root, refuse=None, fail=None, hand_fail=None, forms=None):
        self.root, self.refuse, self.fail, self.hand_fail, self.calls = root, refuse, fail, hand_fail, []
        self.forms_seen, self.form_rows = 0, forms or {}

    def forms(self):                                    # the rollback gate's read-only look at every registered task action
        self.forms_seen += 1
        if isinstance(self.form_rows, Exception):
            raise self.form_rows
        return self.form_rows

    def published(self):
        return (self.root / "current.txt").exists(), sorted(p.name for p in self.root.glob("run_*.vbs"))

    def preflight(self, version, sha, start_host, force=False):
        self.calls.append(("preflight", *self.published()))
        self.start_host, self.force = start_host, force
        if self.refuse:
            raise install.switchboard_ctl.SwitchboardError(self.refuse)
        return {"mode": "move", "from": "old", "boot": "b0"}

    def handover(self, plan):
        self.calls.append(("handover", *self.published()))
        if self.hand_fail:
            raise install.switchboard_ctl.SwitchboardError(self.hand_fail)

    def move(self, plan, version, sha):
        self.calls.append(("move", (self.root / "current.txt").read_text().strip() == sha))
        if self.fail:
            raise install.switchboard_ctl.SwitchboardError(self.fail)
        return {"action": "moved", "to": sha, "from": plan["from"], "boot_id": "b1"}


class StewardMove(unittest.TestCase):
    """P21-63: install() asks its steward to preflight BEFORE anything is published or selected, and to move AFTER the pointer flips."""
    setUp, commit = Installs.setUp, Installs.commit

    def test_no_steward_is_a_library_install_that_reports_no_switchboard_and_publishes_a_capable_targets_launcher(self):
        sha = self.commit(SWITCHBOARD_FILES)
        out = install.install(sha, repo=self.repo, root=self.root)
        self.assertNotIn("switchboard", out)
        self.assertEqual((self.root / "run_switchboard.vbs").read_text(), "steward 1\n")

    def test_the_steward_restart_helper_launcher_is_published_and_an_older_target_keeps_the_published_one(self):
        """G54: restart_switchboard.vbs is what the TSaRSwitchboardRestart task names."""
        install.install(self.commit({**SWITCHBOARD_FILES, "room/restart_switchboard.vbs": "helper 1\n"}), repo=self.repo, root=self.root)
        self.assertEqual((self.root / "restart_switchboard.vbs").read_text(), "helper 1\n")
        install.install(self.first, repo=self.repo, root=self.root)
        self.assertEqual((self.root / "restart_switchboard.vbs").read_text(), "helper 1\n")

    def test_a_target_without_the_steward_launcher_keeps_the_published_one(self):
        install.install(self.commit(SWITCHBOARD_FILES), repo=self.repo, root=self.root)
        install.install(self.first, repo=self.repo, root=self.root)                        # the older, pre-launcher commit
        self.assertEqual((self.root / "run_switchboard.vbs").read_text(), "steward 1\n")

    def test_preflight_runs_before_publication_and_the_flip_and_the_move_after(self):
        steward = FakeSteward(self.root)
        sha = self.commit(SWITCHBOARD_FILES)
        out = install.install(sha, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(steward.calls, [("preflight", False, []), ("handover", False, []), ("move", True)])   # pointer set at move
        self.assertEqual(out["switchboard"], {"action": "moved", "to": sha, "from": "old", "boot_id": "b1"})
        self.assertFalse(steward.start_host)

    def test_a_handover_failure_installs_the_version_but_publishes_and_selects_nothing(self):
        steward = FakeSteward(self.root, hand_fail="hand-over from old failed: stop: boom; observed stopped; nothing selected.")
        sha = self.commit(SWITCHBOARD_FILES)
        with self.assertRaisesRegex(install.InstallError, f"{sha} is installed but not selected; Steward hand-over from old failed"):
            install.install(sha, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(install.current(self.root), {"ref": None, "error": None})
        self.assertFalse((self.root / "run_switchboard.vbs").exists())
        self.assertEqual([c[0] for c in steward.calls], ["preflight", "handover"])

    def test_start_host_reaches_the_preflight(self):
        steward = FakeSteward(self.root)
        install.install(self.commit(SWITCHBOARD_FILES), repo=self.repo, root=self.root, steward=steward, start_host=True)
        self.assertTrue(steward.start_host)

    def test_force_host_reaches_the_preflight_and_is_off_by_default(self):
        """A running host already on this version is answered "current" and never moved unless the preflight is forced."""
        steward = FakeSteward(self.root)
        sha = self.commit(SWITCHBOARD_FILES)
        install.install(sha, repo=self.repo, root=self.root, steward=steward)
        self.assertFalse(steward.force)
        install.install(sha, repo=self.repo, root=self.root, steward=steward, force_host=True)
        self.assertTrue(steward.force)

    def test_a_preflight_refusal_installs_the_version_but_publishes_and_selects_nothing(self):
        steward = FakeSteward(self.root, refuse="target x predates the stable switchboard launcher; move it by hand")
        sha = self.commit(SWITCHBOARD_FILES)
        with self.assertRaisesRegex(install.InstallError, f"{sha} is installed but not selected; Steward preflight: target x predates"):
            install.install(sha, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(install.current(self.root), {"ref": None, "error": None})
        self.assertFalse((self.root / "run_switchboard.vbs").exists())
        self.assertEqual([c[0] for c in steward.calls], ["preflight"])

    def test_a_move_failure_after_the_flip_keeps_the_selection_and_names_it(self):
        steward = FakeSteward(self.root, fail="Steward move to X failed at start: boom; observed stopped")
        sha = self.commit(SWITCHBOARD_FILES)
        with self.assertRaisesRegex(install.InstallError, f"selected {sha}; Steward move to X failed at start: boom; observed stopped"):
            install.install(sha, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(install.current(self.root)["ref"], sha)                            # never rolled back

    def test_activation_hands_its_steward_to_the_install(self):
        steward = FakeSteward(self.root)
        sha = self.commit(SWITCHBOARD_FILES)
        with mock.patch.object(room_tasks, "activation_preflight"), \
                mock.patch.object(room_tasks, "launch_restart", return_value={"op_id": "op1"}):
            out = install.activate("alpha", sha, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual((out["state"], [c[0] for c in steward.calls]), ("accepted", ["preflight", "handover", "move"]))


EXE_SOURCE = pathlib.Path(install.__file__).with_name("launcher_src") / "TsarLaunch.cs"
SELFTEST_LIES = "public static class P { public static int Main(string[] a) { System.Console.Out.WriteLine(\"not a hash\"); return 0; } }\n"


@unittest.skipUnless(os.name == "nt", "the in-box csc and a .exe launcher are Windows-only")
class ExeLauncher(unittest.TestCase):
    """P49-24: a version with room/launcher_src/TsarLaunch.cs is built with the in-box csc and selftested BEFORE anything live is touched,
    publishes tsar_launch.exe and not the .vbs, and is refused as a rollback target while any registered task action is the exe."""
    setUp, commit = Installs.setUp, Installs.commit

    def exe_commit(self, source=None):
        return self.commit({"room/launcher_src/TsarLaunch.cs": source or EXE_SOURCE.read_text(encoding="utf-8"),
                            **SWITCHBOARD_FILES})

    def untouched(self):
        """Nothing live: no pointer, interpreter, exe, .vbs or temp exe in the root (the extracted version folder may be there)."""
        return sorted(p.name for p in self.root.iterdir() if not install.SHA.fullmatch(p.name)) if self.root.is_dir() else []

    def test_the_exe_is_built_selftested_and_published_and_the_vbs_launchers_are_not(self):
        sha = self.exe_commit()
        out = install.install(sha, repo=self.repo, root=self.root)
        exe = self.root / "tsar_launch.exe"
        ran = subprocess.run([str(exe), "--selftest"], capture_output=True, text=True, check=True)
        self.assertEqual(ran.stdout.strip(), hashlib.sha256(exe.read_bytes()).hexdigest())
        self.assertEqual({p.name for p in self.root.iterdir()}, {"current.txt", "python.txt", "tsar_launch.exe", sha})   # no temp, no .vbs
        self.assertEqual(out["current"]["ref"], sha)
        self.assertNotIn("launcher_asides_left", out)

    def test_a_failed_build_names_itself_and_leaves_nothing_live(self):
        sha = self.exe_commit("this is not C#\n")
        with self.assertRaisesRegex(install.InstallError, "(?s)launcher build failed.*nothing stopped, published or selected"):
            install.install(sha, repo=self.repo, root=self.root, steward=FakeSteward(self.root))
        self.assertEqual(self.untouched(), [])

    def test_a_selftest_that_disagrees_with_the_files_own_hash_is_refused(self):
        sha = self.exe_commit(SELFTEST_LIES)
        with self.assertRaisesRegex(install.InstallError, "launcher selftest failed"):
            install.install(sha, repo=self.repo, root=self.root)
        self.assertEqual(self.untouched(), [])

    def test_a_missing_compiler_is_refused_by_name_before_anything_is_touched(self):
        sha = self.exe_commit()
        with mock.patch.object(install, "CSC", ("nowhere", "csc.exe")):
            with self.assertRaisesRegex(install.InstallError, "(?i)in-box C# compiler is not at .*nothing stopped, published or selected"):
                install.install(sha, repo=self.repo, root=self.root)
        self.assertEqual(self.untouched(), [])

    def test_a_preflight_refusal_after_the_build_leaves_no_temp_exe(self):
        steward = FakeSteward(self.root, refuse="x")
        with self.assertRaisesRegex(install.InstallError, "Steward preflight: x"):
            install.install(self.exe_commit(), repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(self.untouched(), [])

    def test_the_rollback_gate_refuses_a_target_without_the_exe_source_when_any_task_is_in_exe_form(self):
        for label in ("Steward task", "Steward restart helper", "alpha task", "alpha restart helper"):
            with self.subTest(label=label):
                steward = FakeSteward(self.root, forms={"Steward task": "wscript", "alpha task": "wscript", label: "exe"})
                with self.assertRaisesRegex(install.InstallError, f"rolling back below the exe launcher is refused.*{label}.*nothing stopped"):
                    install.install(self.first, repo=self.repo, root=self.root, steward=steward)
                self.assertEqual((steward.calls, self.untouched()), ([], []))               # before preflight, publication and the pointer

    def test_the_gate_passes_a_pre_exe_target_while_every_task_is_wscript_missing_or_other(self):
        steward = FakeSteward(self.root, forms={"Steward task": "wscript", "alpha task": "missing", "beta task": "other"})
        out = install.install(self.first, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(out["current"]["ref"], self.first)
        self.assertEqual((self.root / "run_room.vbs").read_text(), "launcher 1\n")           # the pre-exe launchers publish as before

    def test_a_target_with_the_exe_source_never_reads_the_forms(self):
        steward = FakeSteward(self.root, forms={"Steward task": "exe"})
        install.install(self.exe_commit(), repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(steward.forms_seen, 0)

    def test_an_unreadable_task_read_refuses_by_name_rather_than_passing(self):
        steward = FakeSteward(self.root, forms=install.switchboard_ctl.SwitchboardError("boom"))
        with self.assertRaisesRegex(install.InstallError, "cannot read the registered task actions .boom.; nothing stopped"):
            install.install(self.first, repo=self.repo, root=self.root, steward=steward)
        self.assertEqual(self.untouched(), [])


class Current(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)

    def test_no_pointer_is_no_installed_version_not_an_error(self):
        self.assertEqual(install.current(self.root), {"ref": None, "error": None})

    def test_an_invalid_pointer_is_a_named_state_never_an_invented_sha(self):
        (self.root / "current.txt").write_text("not a sha\n")
        out = install.current(self.root)
        self.assertEqual(out["ref"], None)
        self.assertIn("not one full sha", out["error"])
        sha = "b" * 40
        (self.root / "current.txt").write_text(sha + "\n")
        self.assertIn("not installed", install.current(self.root)["error"])

    def test_an_unreadable_pointer_is_named(self):
        (self.root / "current.txt").mkdir()                                     # a directory where the file should be
        self.assertIn("unreadable", install.current(self.root)["error"])

    def test_no_localappdata_is_named(self):
        with mock.patch.dict("os.environ", clear=True):
            self.assertIn("LOCALAPPDATA", install.current()["error"])


class Marker(unittest.TestCase):
    def setUp(self):
        coderef.launch_ref.cache_clear()
        self.addCleanup(coderef.launch_ref.cache_clear)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.marker = pathlib.Path(tmp.name) / "INSTALLED_REF"
        patch = mock.patch.object(coderef, "MARKER", self.marker)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_marker_wins_over_git(self):
        self.marker.write_text("c" * 40 + "\n")
        with mock.patch.object(coderef, "_git_head", return_value="d" * 40):
            self.assertEqual(coderef.launch_ref(), "c" * 40)

    def test_no_marker_falls_back_to_git(self):
        with mock.patch.object(coderef, "_git_head", return_value="d" * 40):
            self.assertEqual(coderef.launch_ref(), "d" * 40)

    def test_a_malformed_marker_is_named_unknown_and_never_the_git_head(self):
        self.marker.write_text("abc\n")
        with mock.patch.object(coderef, "_git_head", return_value="d" * 40) as head:
            ref = coderef.launch_ref()
        self.assertTrue(ref.startswith("unknown (INSTALLED_REF is not one full sha"))
        head.assert_not_called()

    def test_an_unreadable_marker_is_named_unknown(self):
        self.marker.mkdir()
        with mock.patch.object(coderef, "_git_head", return_value="d" * 40) as head:
            self.assertTrue(coderef.launch_ref().startswith("unknown (INSTALLED_REF unreadable"))
        head.assert_not_called()


if __name__ == "__main__":
    unittest.main()
