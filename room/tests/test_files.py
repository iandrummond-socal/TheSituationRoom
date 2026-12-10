"""POST /api/file/open (oc#184, widened by oc#191): a local path the owner clicked in the chat, over a real temp tree.
Every drive path that resolves goes to Windows' launcher (a mock here), scripts and executables included, and a directory
too. Every refusal names its reason and launches nothing: a room secret (`state\\`, a chair's token files, a junction into
either), a credential by name (a key, a .env file, `.ssh`, even behind a link with an innocent name), a share, a device, an
alternate data stream, a relative path, a missing file, an unhandled key, and a request without the room's token or Origin.
"""
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import config, db, files, mcp
from room.server import make_server
from room.store import Store
from room.writes import RoomError


def junction(link, target):
    """A directory link: a junction on Windows, a symlink where the OS has no junctions."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


class FileOpen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(os.path.realpath(tmp.name))
        self.root, self.outside = base / "harness", base / "outside"
        self.state, self.chairs = self.root / "tsar-room" / "state", self.root / "tsar-room" / "chairs"
        for d in (self.state, self.chairs / "c1" / "work", self.outside, self.root / "docs"):
            d.mkdir(parents=True)
        self.write(self.state / "room.token", "secret")
        self.write(self.chairs / "c1" / "token.txt", "secret")
        self.write(self.chairs / "c1" / "work" / "mine.md", "mine")
        self.write(self.outside / "o.txt", "not under any root")
        self.launched, self.cwds = [], []
        for patcher in (mock.patch.object(files, "startfile", self.launch),
                        mock.patch.object(config, "STATE", self.state),
                        mock.patch.object(config, "CHAIRS_ROOT", self.chairs)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def launch(self, target, cwd=None):
        self.launched.append(target)
        self.cwds.append(cwd)

    def write(self, path, text, binary=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if binary else text.encode("utf-8"))
        return str(path)

    def open(self, path):
        return files.open_file({"path": str(path)})

    def refused(self, path, status):
        before = list(self.launched)
        with self.assertRaises(RoomError) as caught:
            self.open(path)
        self.assertEqual(caught.exception.status, status, caught.exception.detail)
        self.assertEqual(self.launched, before, "a refusal must launch nothing")
        return caught.exception.detail

    def test_a_directory_and_any_file_go_to_the_launcher_wherever_they_are(self):
        targets = [self.root / "docs", self.outside / "o.txt", self.chairs / "c1" / "work" / "mine.md"]
        targets += [self.write(self.root / "docs" / name, "x") for name in ("a.MD", "run.ps1", "run.exe", "run.bat", "noext")]
        for target in targets:
            out = self.open(target)
            self.assertEqual((out["action"], out["message"]), ("default_app", "opened in its default app"), str(target))
            self.assertNotIn("text", out)
            self.assertEqual(self.cwds[-1], os.path.dirname(os.path.realpath(target)), f"{target} must launch from its own folder")
        self.assertEqual(len(self.launched), len(targets))

    def test_a_room_secret_is_refused_but_a_chairs_own_work_is_not(self):
        self.assertEqual(self.open(self.chairs / "c1" / "work" / "mine.md")["action"], "default_app")
        self.assertIn("room secret", self.refused(self.chairs / "c1" / "token.txt", 403))
        self.assertIn("room secret", self.refused(self.state / "room.token", 403))
        self.assertIn("room secret", self.refused(self.state, 403))

    def test_a_credential_is_refused_by_name_wherever_it_is(self):
        for name in (".env", ".env.local", ".ENV", "prod.env", "App.ENV", "a.pem", "server.KEY", "id_rsa", "id_ed25519",
                     ".netrc", ".npmrc", ".ssh/config", ".aws/credentials", ".gnupg/pubring.kbx", "deep/x.p12", "k.ppk"):
            for base in (self.root / "docs", self.outside):
                self.assertIn("credential file", self.refused(self.write(base / name, "secret"), 403), f"{base}/{name}")

    def test_a_template_a_public_key_and_a_lookalike_name_still_open(self):
        names = (".env.example", ".env.sample", ".env.template", ".env.dist", "id_rsa.pub", "notes.txt", "monkey.md", "keys.txt",
                 "environment.md", ".envrc.md", "key.txt", "prod.env.example")
        for name in names:
            self.assertEqual(self.open(self.write(self.root / "docs" / name, "x"))["action"], "default_app", name)
        self.assertEqual(len(self.launched), len(names))

    def test_a_link_with_an_innocent_name_to_a_credential_is_refused_and_so_is_one_named_like_it(self):
        key = self.write(self.outside / "real.pem", "secret")
        try:
            os.symlink(key, self.root / "docs" / "notes.txt")
            os.symlink(self.outside / "o.txt", self.root / "docs" / ".env")
        except OSError as e:
            self.skipTest(f"this box cannot make symbolic links: {e}")
        self.assertIn("credential file", self.refused(self.root / "docs" / "notes.txt", 403))
        self.assertIn("credential file", self.refused(self.root / "docs" / ".env", 403))

    def test_a_junction_into_a_credential_directory_or_state_is_judged_at_the_target(self):
        self.write(self.outside / ".ssh" / "config", "secret")
        junction(self.root / "docs" / "ssh", self.outside / ".ssh")
        junction(self.root / "docs" / "st", self.state)
        self.assertIn("credential file", self.refused(self.root / "docs" / "ssh" / "config", 403))
        self.assertIn("room secret", self.refused(self.root / "docs" / "st" / "room.token", 403))
        self.assertIn("room secret", self.refused(self.root / "docs" / "st", 403))

    def test_a_relative_path_a_share_a_device_and_a_stream_are_refused(self):
        self.assertIn("not a drive path", self.refused("docs/a.md", 400))
        self.assertIn("not a drive path", self.refused(r"\\host\share\a.md", 400))
        self.assertIn("not a drive path", self.refused(r"\\?\C:\projects\sample\a.md", 400))
        self.assertIn("not a drive path", self.refused(r"\\.\C:\projects\sample\a.md", 400))
        if os.name == "nt":     # an alternate data stream is a Windows path form
            self.assertIn("alternate data stream", self.refused(self.write(self.root / "docs" / "s.txt", "x") + ":hidden", 400))

    def test_empty_nul_and_control_paths_are_refused(self):
        for bad in ("", "   ", str(self.root) + "\\a\x00.md", str(self.root) + "\\a\n.md"):
            with self.assertRaises(RoomError) as caught:
                files.open_file({"path": bad})
            self.assertEqual(caught.exception.status, 400, repr(bad))
        self.assertEqual(self.launched, [])

    def test_a_missing_path_is_refused_by_name(self):
        self.assertIn("does not exist", self.refused(self.root / "docs" / "nope.py", 404))

    def test_an_unhandled_key_and_a_non_object_are_refused_by_name(self):
        for body, needle in (({"path": str(self.root), "open": True}, "does not handle ['open']"), ("a string", "JSON object"),
                             ({}, "non-empty string"), ({"path": 5}, "non-empty string")):
            with self.assertRaises(RoomError) as caught:
                files.open_file(body)
            self.assertIn(needle, caught.exception.detail)
        self.assertEqual(self.launched, [])

    def test_a_launcher_failure_is_a_502_naming_the_path(self):
        target = self.write(self.root / "docs" / "a.md", "x")
        with mock.patch.object(files, "startfile", side_effect=OSError("no app")):
            with self.assertRaises(RoomError) as caught:
                self.open(target)
        self.assertEqual(caught.exception.status, 502)
        self.assertIn(repr(os.path.realpath(target)), caught.exception.detail)
        self.assertIn("no app", caught.exception.detail)


class FileOpenViaList(FileOpen):
    """oc#277: `via: "list"`, the Lists policy for a path a chair wrote and the owner clicked. A folder and a document open; any
    other file is shown in Explorer, selected, and never run, judged by the RESOLVED target's extension. The same fence
    (secret, credential, share, stream, missing) applies first."""
    def setUp(self):
        super().setUp()
        self.shown = []
        patcher = mock.patch.object(files, "launch", lambda argv, shell: self.shown.append((argv, shell)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def listed(self, path, via="list"):
        return files.open_file({"path": str(path), "via": via})

    def test_a_folder_and_every_document_type_open_in_their_default_app_in_any_case(self):
        docs = self.root / "docs"
        targets = [docs] + [self.write(docs / f"d{n}{ext}", "x") for n, ext in enumerate(sorted(files.DOC_EXT))]
        targets += [self.write(docs / "UPPER.PDF", "x"), self.write(docs / "Mixed.DocX", "x")]
        for target in targets:
            self.assertEqual(self.listed(target)["action"], "default_app", str(target))
        self.assertEqual((len(self.launched), self.shown), (len(targets), []))

    def test_anything_else_is_shown_in_explorer_selected_and_never_run(self):
        names = ("run.ps1", "run.exe", "run.bat", "run.cmd", "x.lnk", "x.url", "page.html", "app.js", "noext", "a.pdf.exe", "x.PS1")
        for name in names:
            target = os.path.realpath(self.write(self.root / "docs" / name, "x"))
            out = self.listed(target)
            self.assertEqual((out["action"], out["path"], out["kind"]), ("reveal", target, "file"), name)
            self.assertEqual(self.shown[-1], (["explorer.exe", f"/select,{target}"], False), name)
            self.assertIn("not opened", out["message"])
        self.assertEqual((self.launched, len(self.shown)), ([], len(names)))

    def test_the_extension_judged_is_the_resolved_targets_not_the_written_one(self):
        script, doc = (self.write(self.outside / "real.ps1", "x"), self.write(self.outside / "real.pdf", "x"))
        try:
            os.symlink(script, self.root / "docs" / "innocent.pdf")
            os.symlink(doc, self.root / "docs" / "scary.ps1")
        except OSError as e:
            self.skipTest(f"this box cannot make symbolic links: {e}")
        self.assertEqual(self.listed(self.root / "docs" / "innocent.pdf")["action"], "reveal")
        self.assertEqual(self.listed(self.root / "docs" / "scary.ps1")["action"], "default_app")
        self.assertEqual((len(self.launched), len(self.shown)), (1, 1))

    def test_a_junction_to_a_folder_opens_as_a_folder(self):
        junction(self.root / "docs" / "j", self.outside)
        self.assertEqual(self.listed(self.root / "docs" / "j")["action"], "default_app")
        self.assertEqual(self.shown, [])

    def test_the_fence_still_applies_first(self):
        self.write(self.outside / "id_rsa", "k")
        for path, status, word in ((self.state / "room.token", 403, "room secret"), (self.outside / "id_rsa", 403, "credential"),
                                   (self.root / "docs" / "nope.pdf", 404, "does not exist"), ("docs/a.pdf", 400, "not a drive path")):
            with self.assertRaises(RoomError) as caught:
                self.listed(path)
            self.assertEqual(caught.exception.status, status, caught.exception.detail)
            self.assertIn(word, caught.exception.detail)
        self.assertEqual((self.launched, self.shown), ([], []))

    def test_an_unknown_or_malformed_via_is_refused_and_launches_nothing(self):
        target = self.write(self.root / "docs" / "run.ps1", "x")
        for via in ("chat", "LIST", "", 5, ["list"], {"a": 1}, False):
            with self.subTest(via=via), self.assertRaises(RoomError) as caught:
                self.listed(target, via)
            self.assertEqual(caught.exception.status, 400)
            self.assertIn("via must be one of ['list']", caught.exception.detail)
        self.assertEqual((self.launched, self.shown), ([], []))

    def test_without_via_a_script_still_launches_as_before(self):
        target = self.write(self.root / "docs" / "run.ps1", "x")
        self.assertEqual(self.open(target)["action"], "default_app")
        self.assertEqual((self.launched, self.shown), ([os.path.realpath(target)], []))

    def test_an_explorer_failure_is_a_502_naming_the_file(self):
        target = self.write(self.root / "docs" / "run.exe", "x")
        with mock.patch.object(files, "launch", side_effect=OSError("no explorer")):
            with self.assertRaises(RoomError) as caught:
                self.listed(target)
        self.assertEqual(caught.exception.status, 502)
        self.assertIn("no explorer", caught.exception.detail)
        self.assertEqual(self.launched, [])

    def test_check_path_is_the_one_fence_and_asks_nothing_about_existence(self):
        later = self.root / "docs" / "later.pdf"
        self.assertEqual(files.check_path(str(later)), os.path.realpath(later))
        for bad in ("\\\\host\\share\\a.pdf", "a.pdf", str(self.state / "room.token"), str(self.outside / "k.pem")):
            with self.assertRaises(RoomError):
                files.check_path(bad)


class FileOpenRoute(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(os.path.realpath(tmp.name))
        (root / "anywhere").mkdir()
        (root / "anywhere" / "a.py").write_bytes(b"print(1)\n")
        (root / "anywhere" / "id_rsa").write_bytes(b"secret")
        self.launched = []
        patcher = mock.patch.object(files, "startfile", lambda target, cwd=None: self.launched.append(target))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = Store()
        self.log = db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.srv = make_server(self.store, "tok", port=0, room=mcp.Room(self.store, self.log, "T_arc"))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.target = str(root / "anywhere" / "a.py")
        self.key = str(root / "anywhere" / "id_rsa")

    def post(self, body, token="tok", origin=True):
        headers = {"Content-Type": "application/json", **({"X-Room-Token": token} if token else {}),
                   **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + "/api/file/open", method="POST", headers=headers, data=json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_route_launches_a_script_outside_any_root_and_echoes_it(self):
        status, out = self.post({"path": self.target})
        self.assertEqual((status, out["action"]), (200, "default_app"))
        self.assertEqual(self.launched, [os.path.realpath(self.target)])

    def test_no_token_and_no_origin_are_refused_and_launch_nothing(self):
        self.assertEqual(self.post({"path": self.target}, token=None)[0], 403)
        self.assertEqual(self.post({"path": self.target}, origin=False)[0], 403)
        self.assertEqual(self.launched, [])

    def test_a_refusal_is_a_4xx_with_its_reason(self):
        status, out = self.post({"path": self.key})
        self.assertEqual(status, 403)
        self.assertIn("credential file", out["detail"])
        self.assertEqual(self.launched, [])


if __name__ == "__main__":
    unittest.main()
