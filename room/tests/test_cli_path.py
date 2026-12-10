"""orch#411 / P49-35: cli_path.find, the one lookup of the claude CLI for a daemon whose PATH is not the person's, and that roster
uses it. The native installer's folder is claude's alone."""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import cli_path, gh_remote, preview_setup, roster


class Find(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.home = pathlib.Path(self.root.name, "home")
        self.process = pathlib.Path(self.root.name, "process")
        self.process.mkdir()
        self.localapp = pathlib.Path(self.root.name, "localappdata")

    def preview(self, whole):
        """A friends-preview install of the pinned Claude under this machine's LOCALAPPDATA: whole (marker and exe) or only its folder."""
        pin = preview_setup.VENDOR_INSTALL["claude"]
        folder = self.localapp / "TSaR" / "vendors" / "claude" / pin["version"]
        folder.mkdir(parents=True)
        if whole:
            (folder / pin["exe"]).write_bytes(b"")
            (folder / preview_setup.MARKER).write_text(json.dumps({key: pin[key] for key in ("version", "sha256", "size")}), encoding="utf-8")
        return str(folder / pin["exe"])

    def exe(self, folder, name):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + (".exe" if os.name == "nt" else ""))       # which() appends .exe only on Windows
        path.write_bytes(b"")
        path.chmod(0o755)                                                  # and checks the execute bit only on POSIX
        return str(path)

    def find(self, name, registry=()):
        with mock.patch.dict(os.environ, {"PATH": str(self.process), "LOCALAPPDATA": str(self.localapp)}), \
                mock.patch.object(gh_remote, "_registry_path", return_value=list(registry)), mock.patch.object(pathlib.Path, "home", return_value=self.home):
            return cli_path.find(name)

    def same(self, got, want):
        self.assertEqual(os.path.normcase(got), os.path.normcase(want))

    def test_claude_in_the_installers_folder_is_found_when_no_path_has_it(self):
        want = self.exe(self.home / ".local" / "bin", "claude")
        self.same(self.find("claude"), want)

    def test_the_process_path_wins_over_the_installers_folder(self):
        self.exe(self.home / ".local" / "bin", "claude")
        want = self.exe(self.process, "claude")
        self.same(self.find("claude"), want)

    def test_a_claude_added_to_the_registry_path_after_start_is_found(self):
        late = os.path.join(self.root.name, "late")
        want = self.exe(pathlib.Path(late), "claude")
        self.exe(self.home / ".local" / "bin", "claude")
        self.same(self.find("claude", registry=[late]), want)

    def test_no_claude_anywhere_is_none(self):
        self.assertIsNone(self.find("claude"))

    def test_the_installers_folder_is_claudes_alone(self):
        self.exe(self.home / ".local" / "bin", "codex")
        self.assertIsNone(self.find("codex"))

    def test_a_preview_install_is_the_claude_found_even_when_the_path_has_another(self):
        self.exe(self.process, "claude")
        want = self.preview(whole=True)
        self.same(self.find("claude"), want)

    def test_a_preview_folder_that_is_not_whole_is_none_and_never_the_path_claude(self):
        self.exe(self.process, "claude")
        self.exe(self.home / ".local" / "bin", "claude")
        self.preview(whole=False)
        self.assertIsNone(self.find("claude"))

    def test_with_no_preview_folder_the_normal_lookup_stands(self):
        want = self.exe(self.process, "claude")
        self.same(self.find("claude"), want)
        self.assertFalse((self.localapp / "TSaR" / "vendors").exists())


class Callers(unittest.TestCase):
    def test_the_roster_asks_cli_path_and_names_a_missing_claude(self):
        with mock.patch.object(roster.cli_path, "find", return_value=None) as find, self.assertRaises(FileNotFoundError) as caught:
            roster.run_agents_json()
        find.assert_called_once_with("claude")
        self.assertIn("not on PATH", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
