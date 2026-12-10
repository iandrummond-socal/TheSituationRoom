"""oc#285 S2: the deploy-key store. Every program (ssh-keygen, icacls, gh, git) is a stand-in that records its argv and env;
no real key is made and nothing touches GitHub. The store lives under a temp profile, the same derivation rules.py fences."""

import json
import os
import pathlib
import socket
import subprocess
import tempfile
import unittest
import urllib.error
from unittest import mock

from room import config, keystore, local_http, server
from room.writes import RoomError

PUB = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFAKEKEY tsar:test"
HOST_KEYS = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGITHUB\necdsa-sha2-nistp256 AAAAE2VjZHNhGITHUB\n"


def program(argv0):
    """The engine names its fixed programs by Windows absolute path; on POSIX basename keeps the backslashes."""
    return os.path.basename(str(argv0).replace("\\", "/")).lower()


class Fakes:
    """A stand-in for subprocess.run: ssh-keygen writes a key pair, the rest answer from `answers`."""

    def __init__(self):
        self.calls, self.answers = [], {}

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        exe = program(argv[0])
        if exe == "ssh-keygen.exe" and "-l" not in argv:
            if self.answers.get("keygen_fails"):
                return subprocess.CompletedProcess(argv, 1, "", "keygen exploded")
            path = argv[argv.index("-f") + 1]
            pathlib.Path(path).write_text("PRIVATE-BYTES")
            pathlib.Path(path + ".pub").write_text(PUB + "\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if exe == "ssh-keygen.exe":
            return subprocess.CompletedProcess(argv, 0, "256 SHA256:FAKEPRINT tsar:test (ED25519)\n", "")
        if exe == "icacls.exe":
            return subprocess.CompletedProcess(argv, 0, "", "")
        if exe == "gh.exe":
            if "meta" in argv:
                return self.answers.get("meta", subprocess.CompletedProcess(argv, 0, HOST_KEYS, ""))
            return self.answers.get("gh", subprocess.CompletedProcess(argv, 0, '{"id": 4242}', ""))
        if exe == "git.exe":
            return self.answers.get("git", subprocess.CompletedProcess(argv, 0, "abc\tHEAD\n", ""))
        raise AssertionError(f"unexpected program {argv}")

    def programs(self):
        return [program(c[0][0]) for c in self.calls]


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(os.path.realpath(tmp.name)) / "owner"
        local = home / "AppData" / "Local"
        local.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"USERPROFILE": str(home), "HOME": str(home), "LOCALAPPDATA": str(local)})
        env.start()
        self.addCleanup(env.stop)
        self.fakes = Fakes()
        for name, value in (("run", self.fakes), ("fence_loaded", lambda: None), ("unfenced_peers", lambda: [])):
            patch = mock.patch.object(keystore, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.root = pathlib.Path(keystore.root())

    def refused(self, status, fn, *args):
        with self.assertRaises(RoomError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.status, status, caught.exception.detail)
        return caught.exception.detail


class Add(Store):
    def test_a_key_is_made_with_the_fixed_programs_and_never_exposes_private_bytes(self):
        view = keystore.add("acme-spec", "site-blog")
        kid = "acme-spec__site-blog"
        self.assertEqual((view["keyid"], view["status"], view["fingerprint"], view["pub"]), (kid, "unregistered", "SHA256:FAKEPRINT", PUB))
        self.assertEqual(view["deploy_keys_url"], "https://github.com/acme-spec/site-blog/settings/keys")
        self.assertNotIn("PRIVATE", json.dumps(view))
        self.assertEqual(sorted(p.name for p in (self.root / kid).iterdir()), ["key", "key.pub", "meta.json"])
        self.assertNotIn("PRIVATE", (self.root / kid / "meta.json").read_text())
        self.assertEqual(self.fakes.programs(), ["icacls.exe", "ssh-keygen.exe", "ssh-keygen.exe"])     # trimmed BEFORE the key exists
        gen = self.fakes.calls[1][0]
        self.assertEqual((gen[0], gen[gen.index("-t") + 1], gen[gen.index("-N") + 1], gen[gen.index("-C") + 1]),
                         (keystore.SSH_KEYGEN, "ed25519", "", f"tsar:{kid}"))
        for _, kw in self.fakes.calls:
            self.assertIs(kw["shell"], False)

    def test_no_ssh_config_or_alias_is_written(self):
        keystore.add("o", "r1")
        keystore.add("o", "r2")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".lock", "o__r1", "o__r2"])

    def test_an_existing_key_is_never_overwritten(self):
        keystore.add("o", "r")
        before = (self.root / "o__r" / "key").read_text()
        self.assertIn("already exists", self.refused(409, keystore.add, "o", "r"))
        self.assertEqual((self.root / "o__r" / "key").read_text(), before)
        self.assertEqual(self.fakes.programs().count("ssh-keygen.exe"), 2)          # the second add ran nothing

    def test_names_are_validated_before_any_program_or_file(self):
        for owner, repo in (("", "r"), ("-o", "r"), ("o_o", "r"), ("o" * 40, "r"), ("o", ""), ("o", ".."), ("o", "."), ("o", "a b"),
                            ("o", "a/b"), ("o", "a\\b"), ("o", "r" * 101), ("o/x", "r"), (None, "r"), ("o", 3),
                            ("o\n", "r"), ("o", "r\n"), ("o", "r\r\n")):
            with self.subTest(owner=owner, repo=repo):
                self.refused(400, keystore.add, owner, repo)
        self.assertEqual(self.fakes.calls, [])
        self.assertFalse(self.root.exists())

    def test_a_failed_keygen_leaves_no_directory_behind(self):
        self.fakes.answers["keygen_fails"] = True
        self.assertIn("keygen exploded", self.refused(502, keystore.add, "o", "r"))
        self.assertEqual([p.name for p in self.root.iterdir() if p.name != ".lock"], [])

    def test_a_missing_program_is_a_named_error(self):
        def gone(argv, **kw):
            raise FileNotFoundError(argv[0])
        with mock.patch.object(keystore, "run", gone):
            self.assertIn("could not run", self.refused(502, keystore.add, "o", "r"))
        self.assertEqual([p.name for p in self.root.iterdir() if p.name != ".lock"], [])


class Guard(Store):
    def test_an_unfenced_process_mints_nothing(self):
        with mock.patch.object(keystore, "fence_loaded", lambda: "eng is not refused the key store: fence not loaded; restart the daemon"):
            self.assertIn("restart the daemon", self.refused(409, keystore.add, "o", "r"))
        self.assertEqual(self.fakes.calls, [])
        self.assertFalse((self.root / "o__r").exists())

    def test_an_unfenced_peer_room_mints_nothing(self):
        with mock.patch.object(keystore, "unfenced_peers", lambda: ["kestrel"]):
            self.assertIn("kestrel", self.refused(409, keystore.add, "o", "r"))
        self.assertEqual(self.fakes.calls, [])


class RealFence(unittest.TestCase):
    """No stand-ins: the real probe against this tree's rules.py, in all three roles."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(os.path.realpath(tmp.name)) / "owner"
        env = mock.patch.dict(os.environ, {"USERPROFILE": str(home), "HOME": str(home), "LOCALAPPDATA": str(home / "AppData" / "Local")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, keystore, "_fence_proved", False)

    def test_this_trees_rules_refuse_the_store(self):
        self.assertIsNone(keystore.fence_loaded())
        self.assertTrue(keystore.fence_ok())

    def test_a_process_whose_rules_let_a_role_read_it_says_which(self):
        verdict = {"disposition": "allow", "class": "in_tree"}
        with mock.patch.object(keystore.rules.Rules, "evaluate", lambda *a, **k: verdict):
            why = keystore.fence_loaded()
            self.assertIn("fence not loaded; restart the daemon", why)
            self.assertFalse(keystore.fence_ok())

    def test_the_switchboard_credential_folder_is_refused_to_every_role_and_reported_on_identity(self):
        self.addCleanup(setattr, keystore, "_secret_fence_proved", False)
        self.assertIsNone(keystore.secret_fence_loaded())
        self.assertTrue(keystore.secret_fence_ok())

    def test_a_process_whose_rules_let_a_role_read_the_credential_folder_says_which_and_reports_false(self):
        self.addCleanup(setattr, keystore, "_secret_fence_proved", False)
        verdict = {"disposition": "allow", "class": "in_tree"}
        with mock.patch.object(keystore.rules.Rules, "evaluate", lambda *a, **k: verdict):
            self.assertIn("switchboard credential folder", keystore.secret_fence_loaded())
            self.assertFalse(keystore.secret_fence_ok())

    def test_unloadable_rules_are_a_named_refusal(self):
        with mock.patch.object(keystore.rules.Rules, "current", lambda self: None):
            self.assertIn("rules did not load", keystore.fence_loaded())


class Peers(unittest.TestCase):
    def peers(self, answers):
        rooms = {"tsar": {"port": 8787}, "kestrel": {"port": 8788}, "cobalt": {"port": 8789}}

        def fetch(req, timeout=0):
            port = int(req.full_url.split(":")[2].split("/")[0])
            body = answers[port]
            if isinstance(body, Exception):
                raise body
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = body
            return response
        with mock.patch.object(keystore.registry, "load", lambda: rooms), mock.patch.object(local_http, "open_local", fetch), \
                mock.patch.object(config, "PROJECT", "tsar"):
            return keystore.unfenced_peers()

    KESTREL, COBALT = b'{"room_id": "kestrel", "key_fence": true}', b'{"room_id": "cobalt", "key_fence": true}'

    def test_a_peer_must_report_the_fence_true(self):
        self.assertEqual(self.peers({8788: self.KESTREL, 8789: b'{"room_id": "cobalt"}'}), ["cobalt"])           # a pre-fence daemon
        self.assertEqual(self.peers({8788: b'{"room_id": "kestrel", "key_fence": false}', 8789: self.COBALT}), ["kestrel"])
        self.assertEqual(self.peers({8788: self.KESTREL, 8789: self.COBALT}), [])

    def test_a_peer_answering_as_another_room_blocks(self):
        self.assertEqual(self.peers({8788: self.COBALT, 8789: self.COBALT}), ["kestrel"])          # whatever listens on kestrel's port
        self.assertEqual(self.peers({8788: self.KESTREL, 8789: b'{"key_fence": true}'}), ["cobalt"])
        for body in (b"[true]", b"null", b"true", b'"ok"', b"0"):          # a JSON body that is not an object is never "down"
            with self.subTest(body=body):
                self.assertEqual(self.peers({8788: self.KESTREL, 8789: body}), ["cobalt"])

    def test_a_listening_room_that_will_not_answer_properly_blocks(self):
        self.assertEqual(self.peers({8788: self.KESTREL, 8789: b"not json"}), ["cobalt"])
        self.assertEqual(self.peers({8788: socket.timeout("timed out"), 8789: urllib.error.URLError(socket.timeout("t"))}),
                         ["kestrel", "cobalt"])
        self.assertEqual(self.peers({8788: OSError("reset"), 8789: self.COBALT}), ["kestrel"])
        missing = urllib.error.HTTPError("http://x/api/identity", 404, "Not Found", {}, None)      # an endpoint an old daemon lacks
        self.assertEqual(self.peers({8788: missing, 8789: self.COBALT}), ["kestrel"])

    def test_only_a_refused_connection_counts_as_down(self):
        refused = ConnectionRefusedError(10061, "refused")
        self.assertEqual(self.peers({8788: refused, 8789: urllib.error.URLError(refused)}), [])
        self.assertEqual(self.peers({8788: refused, 8789: b"not json"}), ["cobalt"])

    def test_the_probe_goes_through_the_one_local_transport(self):
        seen = []
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = self.KESTREL

        def fetch(req, timeout=0):
            seen.append((req.full_url, timeout))
            return response
        rooms = {"kestrel": {"port": 8788}}
        with mock.patch.object(keystore.registry, "load", lambda: rooms), mock.patch.object(local_http, "open_local", fetch), \
                mock.patch.object(config, "PROJECT", "tsar"):
            self.assertEqual(keystore.unfenced_peers(), [])
        self.assertEqual(seen, [("http://127.0.0.1:8788/api/identity", local_http.PEER_TIMEOUT_S)])


class Register(Store):
    def setUp(self):
        super().setUp()
        keystore.add("o", "r")
        self.fakes.calls.clear()

    def test_register_posts_the_public_line_with_write_access_and_goes_pending(self):
        view = keystore.register("o__r")
        argv = self.fakes.calls[0][0]
        self.assertEqual(argv[:6], [keystore.GH, "api", "--hostname", "github.com", "-X", "POST"])
        self.assertIn("repos/o/r/keys", argv)
        self.assertIn(f"key={PUB}", argv)
        self.assertIn("read_only=false", argv)
        self.assertEqual((view["status"], view["github_key_id"], view["error"]), ("pending", 4242, None))
        self.assertEqual(json.loads((self.root / "o__r" / "meta.json").read_text())["status"], "pending")

    def test_an_inherited_gh_host_reaches_no_gh_call(self):
        """An enterprise GH_HOST must not redirect the key post or the host pin: gh names github.com and gets no GH_HOST."""
        with mock.patch.dict(os.environ, {"GH_HOST": "ghe.evil.example", "GH_TOKEN": "tok"}):
            keystore.register("o__r")
            keystore.verify("o__r")
        gh_calls = [c for c in self.fakes.calls if program(c[0][0]) == "gh.exe"]
        self.assertEqual(len(gh_calls), 2)                                     # the key post and the host pin
        for argv, kw in gh_calls:
            self.assertEqual(argv[1:4], ["api", "--hostname", "github.com"])
            self.assertNotIn("GH_HOST", kw["env"])
            self.assertEqual(kw["env"]["GH_TOKEN"], "tok")                      # the login itself still reaches gh

    def test_a_refusal_from_github_is_recorded_and_the_key_stays_unregistered(self):
        self.fakes.answers["gh"] = subprocess.CompletedProcess([], 1, "", "HTTP 404: Not Found (admin needed)")
        self.assertIn("admin needed", self.refused(502, keystore.register, "o__r"))
        meta = json.loads((self.root / "o__r" / "meta.json").read_text())
        self.assertEqual(meta["status"], "unregistered")
        self.assertIn("admin needed", meta["error"])

    def test_a_second_register_posts_nothing(self):
        keystore.register("o__r")
        self.fakes.calls.clear()
        self.assertIn("pending", self.refused(409, keystore.register, "o__r"))
        self.assertEqual(self.fakes.calls, [])

    def test_an_unknown_or_malformed_keyid_is_refused(self):
        self.refused(404, keystore.register, "o__nope")
        for bad in ("o_r", "../x", "o__..", "", None, "o__r/../../x"):
            with self.subTest(keyid=bad):
                self.refused(400, keystore.register, bad)


class Verify(Store):
    def setUp(self):
        super().setUp()
        keystore.add("o", "r")
        self.fakes.calls.clear()

    def test_verify_reads_the_canonical_url_through_one_fixed_ssh_child(self):
        view = keystore.verify("o__r")
        self.assertEqual(self.fakes.programs(), ["gh.exe", "git.exe"])                       # pin the hosts, then ls-remote
        argv, kw = self.fakes.calls[1]
        self.assertEqual(argv, [keystore.GIT, "ls-remote", "git@github.com:o/r.git", "HEAD"])
        env = kw["env"]
        self.assertEqual((env["GIT_CONFIG_GLOBAL"], env["GIT_CONFIG_NOSYSTEM"], env["GIT_SSH_VARIANT"], env["GIT_TERMINAL_PROMPT"]),
                         ("NUL", "1", "ssh", "0"))
        cmd, fwd = env["GIT_SSH_COMMAND"], lambda p: str(p).replace("\\", "/")
        self.assertTrue(cmd.startswith('"C:/Windows/System32/OpenSSH/ssh.exe" '), cmd)
        for part in (f'-i "{fwd(self.root / "o__r" / "key")}"', "-F NUL", "-o IdentitiesOnly=yes", "-o IdentityAgent=none",
                     "-o BatchMode=yes", "-o ConnectTimeout=15", "-o StrictHostKeyChecking=yes",
                     f'-o "UserKnownHostsFile={fwd(self.root / "known_hosts")}"'):
            self.assertIn(part, cmd)
        self.assertFalse((self.root / "ssh_config").exists())
        self.assertEqual((view["status"], view["error"]), ("verified", None))
        self.assertTrue(view["read_ok_at"])
        self.assertIsNone(view["push_ok_at"])                                                 # read auth only
        self.assertEqual((self.root / "known_hosts").read_text().splitlines()[0], "github.com " + HOST_KEYS.splitlines()[0])

    def test_hosts_are_pinned_once_and_never_replaced(self):
        keystore.verify("o__r")
        self.fakes.calls.clear()
        (self.root / "known_hosts").write_text("github.com ssh-ed25519 PINNED\n")
        keystore.verify("o__r")
        self.assertEqual(self.fakes.programs(), ["git.exe"])
        self.assertEqual((self.root / "known_hosts").read_text(), "github.com ssh-ed25519 PINNED\n")

    def test_a_host_list_that_is_not_host_keys_is_refused_and_nothing_is_pinned(self):
        self.fakes.answers["meta"] = subprocess.CompletedProcess([], 0, "ssh-ed25519 AAA\nrm -rf /\n", "")
        self.assertIn("could not be pinned", self.refused(502, keystore.verify, "o__r"))
        self.assertFalse((self.root / "known_hosts").exists())
        self.assertNotIn("git.exe", self.fakes.programs())

    def test_a_failed_read_records_the_error_and_keeps_the_status(self):
        self.fakes.answers["git"] = subprocess.CompletedProcess([], 128, "", "git@github.com: Permission denied (publickey).")
        view = keystore.verify("o__r")
        self.assertEqual((view["status"], view["read_ok_at"]), ("unregistered", None))
        self.assertIn("Permission denied", view["error"])

    def test_a_good_verify_clears_an_old_error(self):
        self.fakes.answers["git"] = subprocess.CompletedProcess([], 128, "", "denied")
        keystore.verify("o__r")
        self.fakes.answers["git"] = subprocess.CompletedProcess([], 0, "", "")
        self.assertEqual(keystore.verify("o__r")["error"], None)


class Api(Store):
    def test_post_refuses_unknown_and_missing_keys_by_name_and_echoes_the_view(self):
        self.assertIn("unknown ['extra']", self.refused(400, keystore.post, {"op": "add", "owner": "o", "repo": "r", "extra": 1}))
        self.assertIn("missing ['repo']", self.refused(400, keystore.post, {"op": "add", "owner": "o"}))
        self.refused(400, keystore.post, {"op": "delete", "keyid": "o__r"})
        self.refused(400, keystore.post, ["add"])
        self.assertEqual(self.fakes.calls, [])
        echo = keystore.post({"op": "add", "owner": "o", "repo": "r"})
        self.assertEqual((echo["keyid"], echo["status"]), ("o__r", "unregistered"))
        self.assertEqual(keystore.post({"op": "register", "keyid": "o__r"})["status"], "pending")

    def test_the_list_shows_every_key_and_names_a_corrupt_one_instead_of_hiding_it(self):
        keystore.add("o", "a")
        keystore.add("o", "b")
        (self.root / "o__b" / "meta.json").write_text("{not json")
        (self.root / "not a key").mkdir()
        listed = {k["keyid"]: k for k in keystore.list_keys()}
        self.assertEqual(sorted(listed), ["o__a", "o__b"])
        self.assertEqual(listed["o__a"]["status"], "unregistered")
        self.assertIn("will not read", listed["o__b"]["error"])

    def test_the_list_of_an_empty_store_is_empty(self):
        self.assertEqual(keystore.list_keys(), [])

    def test_the_route_exists_and_is_strict_origin(self):
        self.assertTrue(server.Handler.POST_ROUTES["/api/keys"][1])


if __name__ == "__main__":
    unittest.main()
