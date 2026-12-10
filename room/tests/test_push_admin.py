"""Admin effects on isolated files: install, account, reset-room, revoke, update, bot; native proof belongs to G3."""
import contextlib
import inspect
import io
import json
import os
import pathlib
import plistlib
import re
import sqlite3
import stat
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from pushbroker import ipc, policy, service
from tools import push_broker_admin as admin


SID = "S-1-5-21-123"
CREDENTIAL = "a" * 64


class ResetRoom(unittest.TestCase):
    """reset-room is offline: both services stopped, then the room's live grants, binding and credential digest end."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.machine = pathlib.Path(self.tmp.name)
        (self.machine / "broker").mkdir()
        (self.machine / "client").mkdir()
        self.audit = self.machine / "broker" / "audit.db"
        self.rooms = self.machine / "client" / "rooms.json"
        self.rooms.write_text(json.dumps({"r1": "d1", "r2": "d2"}), encoding="utf-8")
        db = sqlite3.connect(self.audit)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE grants (grant_id TEXT PRIMARY KEY, key TEXT, scope_hash TEXT, approved_utc REAL,
                                 expires_utc REAL, state TEXT, reason TEXT);
            CREATE TABLE bindings (room_id TEXT PRIMARY KEY, owner TEXT, repo TEXT);
            INSERT INTO grants(grant_id, key, state) VALUES ('g1', 'r1:o/x', 'live'), ('g2', 'r2:o/y', 'live'),
                                                           ('g0', 'r1:o/x', 'ended');
            INSERT INTO bindings VALUES ('r1', 'o', 'x'), ('r2', 'o', 'y');
        """)
        db.commit()
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        patch.object(service, "ROOT", self.machine).start()
        patch.object(admin, "elevated").start()
        self.stopped = patch.object(admin, "_stopped").start()
        self.out = io.StringIO()
        context = contextlib.redirect_stdout(self.out)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def state(self):
        with contextlib.closing(sqlite3.connect(self.audit)) as db:
            return (db.execute("SELECT grant_id, state, reason FROM grants ORDER BY grant_id").fetchall(),
                    db.execute("SELECT room_id FROM bindings").fetchall())

    def test_reset_ends_only_this_rooms_live_grants_binding_and_credential_digest(self):
        admin.reset_room("r1")
        self.stopped.assert_called_once()
        grants, bindings = self.state()
        self.assertEqual(grants, [("g0", "ended", None), ("g1", "ended", "room reset"), ("g2", "live", None)])
        self.assertEqual(bindings, [("r2",)])
        self.assertEqual(json.loads(self.rooms.read_text(encoding="utf-8")), {"r2": "d2"})
        self.assertIn("state/push_client.json", self.out.getvalue())

    def test_an_underscore_in_the_room_id_is_not_a_wildcard(self):
        with contextlib.closing(sqlite3.connect(self.audit)) as db, db:
            db.execute("INSERT INTO grants(grant_id, key, state) VALUES ('g3', 'axb:o/z', 'live'), ('g4', 'a_b:o/z', 'live')")
            db.execute("INSERT INTO bindings VALUES ('axb', 'o', 'z'), ('a_b', 'o', 'z')")
        self.rooms.write_text(json.dumps({"axb": "d3", "a_b": "d4"}), encoding="utf-8")
        admin.reset_room("a_b")
        grants, bindings = self.state()
        states = {row[0]: row[1] for row in grants}
        self.assertEqual((states["g3"], states["g4"]), ("live", "ended"))
        self.assertEqual(sorted(bindings), [("axb",), ("r1",), ("r2",)])
        self.assertEqual(json.loads(self.rooms.read_text(encoding="utf-8")), {"axb": "d3"})

    def test_reset_without_a_rooms_table_still_ends_the_grants(self):
        self.rooms.unlink()
        admin.reset_room("r1")
        self.assertEqual(self.state()[1], [("r2",)])
        self.assertEqual(json.loads(self.rooms.read_text(encoding="utf-8")), {})

    def test_services_not_confirmed_stopped_refuses_with_no_effect(self):
        self.stopped.side_effect = policy.Refused("TSaRPushBroker is not stopped; run revoke and confirm both stopped first")
        before = self.state()
        with self.assertRaisesRegex(policy.Refused, "not stopped"):
            admin.reset_room("r1")
        self.assertEqual(self.state(), before)
        self.assertEqual(json.loads(self.rooms.read_text(encoding="utf-8")), {"r1": "d1", "r2": "d2"})
        self.assertEqual(self.out.getvalue(), "")

    def test_an_invalid_room_id_refuses_before_the_service_check(self):
        for room in ("bad/room", "", None, 5):
            with self.subTest(room=room), self.assertRaises(policy.Refused):
                admin.reset_room(room)
        self.stopped.assert_not_called()

    def test_a_partial_reset_is_loud_names_the_recovery_and_reruns_cleanly(self):
        with patch.object(admin, "write", side_effect=OSError("private sentinel")):
            with self.assertRaises(policy.Refused) as caught:
                admin.reset_room("r1")
        text = str(caught.exception)
        self.assertNotIn("sentinel", text)
        self.assertIn("room reset incomplete", text)
        self.assertIn("re-run reset-room r1", text)
        self.assertIn("state/push_client.json", text)
        self.assertEqual(self.out.getvalue(), "")
        self.assertEqual(self.state()[0][1], ("g1", "ended", "room reset"))  # the database half did complete
        admin.reset_room("r1")
        self.assertEqual(json.loads(self.rooms.read_text(encoding="utf-8")), {"r2": "d2"})
        self.assertIn("credential dropped", self.out.getvalue())

    def test_cli_maps_reset_room_and_no_removed_command_remains(self):
        with patch.object(sys, "argv", ["admin", "reset-room", "--room-id", "r1"]), \
             patch.object(admin, "reset_room") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"room_id": "r1"})
        for op in ("prepare", "enroll", "unlock"):
            with self.subTest(op=op):
                self.assertFalse(hasattr(admin, op))
                with patch.object(sys, "argv", ["admin", op]), self.assertRaises(SystemExit) as raised, \
                     contextlib.redirect_stderr(io.StringIO()):
                    admin.main()
                self.assertEqual(raised.exception.code, 2)


class AccountPublication(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.broker = self.root / "broker"
        self.broker.mkdir()
        self.key = self.broker / "acct.key"
        self.pin = self.root / "pin"
        self.pin.write_text("github.com ssh-ed25519 fixture\n", encoding="ascii")
        self.cfg = {"ssh": str(self.root / "ssh.exe"), "accounts": {}}
        self.events = []
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        patch.object(policy, "load", return_value=self.cfg).start()
        patch.object(ipc, "sid", return_value=SID).start()
        self.parent = patch.object(admin, "_account_parent", create=True,
            side_effect=lambda *a: self.context("parent")).start()
        self.protect = patch.object(admin, "_protect_key", create=True,
            side_effect=lambda *a: self.context("protect")).start()
        self.generate = patch("pushbroker.git.run", side_effect=self.keygen).start()
        self.publish = patch.object(admin, "write", side_effect=self.publication).start()
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    @contextlib.contextmanager
    def context(self, name):
        self.events.append(name + " enter")
        try:
            yield
        except OSError:
            raise policy.Refused("account directory unavailable; explicit operator recovery required") from None
        finally:
            self.events.append(name + " exit")

    def keygen(self, argv, **kwargs):
        self.events.append("generate")
        self.key.touch()  # Empty fixture, never a private key.

    def publication(self, path, cfg):
        self.events.append("publish")
        self.assertEqual(cfg["accounts"], {"acct": {"owner": "acme-org", "key": str(self.key)}})
        self.assertEqual(path, self.broker / "config.json")

    def test_key_protection_precedes_publication_with_both_handles_held(self):
        admin.account("acct", "Acme-Org", str(self.pin))
        self.assertEqual(self.events, ["parent enter", "generate", "protect enter", "publish",
                                       "protect exit", "parent exit"])
        self.assertEqual(self.generate.call_args.args[0],
                         [str(self.root / ("ssh-keygen.exe" if os.name == "nt" else "ssh-keygen")),
                          "-t", "ed25519", "-N", "", "-f", str(self.key), "-C", "tsar-broker:acct"])

    def test_existing_account_or_key_refuses_before_generation(self):
        for fault in ("account", "key"):
            with self.subTest(fault=fault):
                self.generate.reset_mock()
                self.publish.reset_mock()
                self.cfg["accounts"].clear()
                self.key.unlink(missing_ok=True)
                if fault == "account":
                    self.cfg["accounts"]["acct"] = {"owner": "acme-org", "key": "old"}
                else:
                    self.key.touch()
                with self.assertRaises(policy.Refused):
                    admin.account("acct", "Acme-Org", str(self.pin))
                self.generate.assert_not_called()
                self.publish.assert_not_called()
                self.cfg["accounts"].clear()

    def test_parent_or_key_protection_failure_never_publishes_or_retries(self):
        for fault in ("parent", "key"):
            with self.subTest(fault=fault):
                self.events.clear()
                self.generate.reset_mock()
                self.publish.reset_mock()
                self.cfg["accounts"].clear()
                self.key.unlink(missing_ok=True)
                (self.broker / "known_hosts").unlink(missing_ok=True)
                self.parent.side_effect = (policy.Refused("account directory unavailable; explicit operator recovery required") if fault == "parent" else
                                          lambda *a: self.context("parent"))
                self.protect.side_effect = policy.Refused("fresh account key protection unavailable; explicit operator recovery required")
                with self.assertRaises(policy.Refused) as caught:
                    admin.account("acct", "Acme-Org", str(self.pin))
                self.assertNotIn("sentinel", str(caught.exception))
                self.assertEqual(self.generate.call_count, int(fault == "key"))
                self.publish.assert_not_called()
                self.assertEqual(self.cfg["accounts"], {})
                self.assertFalse((self.broker / "known_hosts").exists())


    def test_existing_pin_is_reused_without_writes_even_when_config_fails(self):
        target = self.broker / "known_hosts"
        target.write_bytes(self.pin.read_bytes())
        before = target.read_bytes()
        self.cfg["accounts"]["prior"] = {"owner": "other-org", "key": "prior.key"}
        with patch.object(pathlib.Path, "write_bytes", autospec=True, wraps=pathlib.Path.write_bytes) as rewrite, \
             patch.object(admin.os, "replace", wraps=admin.os.replace) as replace, \
             patch.object(admin, "write", side_effect=OSError("fixture publication failure")):
            with self.assertRaises(policy.Refused):
                admin.account("acct", "Acme-Org", str(self.pin))
        rewrite.assert_not_called()
        replace.assert_not_called()
        self.generate.assert_called_once()
        self.assertEqual(target.read_bytes(), before)
        self.assertTrue(self.key.exists())

    def test_different_pin_or_stale_temporary_refuses_before_key_generation(self):
        target = self.broker / "known_hosts"
        temporary = target.with_suffix(".new")
        for fault in ("different", "temporary"):
            with self.subTest(fault=fault):
                target.unlink(missing_ok=True)
                temporary.unlink(missing_ok=True)
                self.key.unlink(missing_ok=True)
                self.cfg["accounts"].clear()
                self.generate.reset_mock()
                self.publish.reset_mock()
                if fault == "different":
                    target.write_bytes(b"github.com ssh-ed25519 prior\n")
                else:
                    temporary.write_bytes(b"stale fixture")
                before = target.read_bytes() if target.exists() else None
                with self.assertRaises(policy.Refused):
                    admin.account("acct", "Acme-Org", str(self.pin))
                self.generate.assert_not_called()
                self.publish.assert_not_called()
                self.assertEqual(target.read_bytes() if target.exists() else None, before)

    def test_first_pin_is_fsynced_and_replaced_before_config_publication(self):
        target = self.broker / "known_hosts"
        temporary = target.with_suffix(".new")
        replace, fsync = admin.os.replace, admin.os.fsync
        def synced(fd):
            self.events.append("fsync")
            fsync(fd)
        def replaced(source, destination):
            self.assertFalse(target.exists())
            self.assertEqual(pathlib.Path(source), temporary)
            self.assertEqual(pathlib.Path(destination), target)
            self.assertEqual(temporary.read_bytes(), self.pin.read_bytes())
            self.assertEqual(self.events[-1], "fsync")
            self.events.append("replace")
            replace(source, destination)
        with patch.object(admin.os, "fsync", side_effect=synced) as sync, \
             patch.object(admin.os, "replace", side_effect=replaced) as swap:
            admin.account("acct", "Acme-Org", str(self.pin))
        sync.assert_called_once()
        swap.assert_called_once()
        self.assertLess(self.events.index("replace"), self.events.index("publish"))
        self.assertEqual(target.read_bytes(), self.pin.read_bytes())
        self.assertFalse(temporary.exists())

    def test_first_pin_replace_failure_never_publishes_config_or_retries(self):
        target = self.broker / "known_hosts"
        with patch.object(admin.os, "replace", side_effect=OSError("fixture failure")) as swap, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(policy.Refused):
                admin.account("acct", "Acme-Org", str(self.pin))
        swap.assert_called_once()
        self.publish.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertTrue(self.key.exists())
        self.assertTrue(target.with_suffix(".new").exists())
        self.assertFalse(target.exists())


class InstallPreflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.machine = self.root / "machine"
        self.runtime = self.machine / "app"
        self.git, self.ssh = self.root / "git.exe", self.root / "ssh.exe"
        self.git.touch()
        self.ssh.touch()
        self.registry = self.root / "rooms.json"
        self.registry.write_text(json.dumps({"version": 1, "rooms": {"r1": {"id": "r1", "project_dir": "C:\\work\\alpha"}}}),
                                 encoding="utf-8")
        self.events = []
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        patch.object(service, "ROOT", self.machine).start()
        patch.object(admin, "elevated").start()
        security = Mock(DACL_SECURITY_INFORMATION=4)
        native_service = Mock(SERVICE_AUTO_START=2, SC_MANAGER_CONNECT=1, SERVICE_CHANGE_CONFIG=2)
        utility = Mock()
        self.register = utility.InstallService
        patch.dict(sys.modules, {"win32api": Mock(), "win32con": Mock(WRITE_DAC=4),
            "win32security": security, "win32service": native_service,
            "win32serviceutil": utility}).start()
        self.tree = Mock()
        manager = Mock()
        manager.__enter__ = Mock(side_effect=self.enter_tree)
        manager.__exit__ = Mock(return_value=False)
        self.construct = patch.object(ipc, "InstallTree", return_value=manager).start()
        self.lookup = patch.object(ipc, "sid", side_effect=self.sid).start()
        self.copy = patch.object(admin.shutil, "copytree").start()
        patch.object(ipc, "protected_directory").start()
        self.publish = patch.object(admin, "write").start()

    def sid(self, name):
        self.events.append(("sid", name))
        return SID if name == "room-user" else "service-sid"

    def enter_tree(self):
        self.events.append(("tree", None))
        return self.tree

    def install(self, git=None, ssh=None, registry=None):
        admin.install(str(self.runtime), str(git or self.git), str(ssh or self.ssh), "room-user",
                      str(registry or self.registry))

    def assert_no_mutations(self):
        self.construct.assert_not_called()
        self.copy.assert_not_called()
        self.register.assert_not_called()
        self.publish.assert_not_called()

    def test_bad_user_is_refused_before_any_install_mutation(self):
        self.lookup.side_effect = OSError("fixture account unavailable")
        with self.assertRaises(policy.Refused) as caught:
            self.install()
        self.assertNotIn("fixture account", str(caught.exception))
        self.assert_no_mutations()

    def test_both_paths_must_be_absolute_existing_files_before_mutation(self):
        for field in ("git", "ssh"):
            for bad in ("relative.exe", self.root / "missing.exe", self.root):
                with self.subTest(field=field, bad=str(bad)):
                    self.construct.reset_mock()
                    self.copy.reset_mock()
                    self.register.reset_mock()
                    self.publish.reset_mock()
                    with self.assertRaises(policy.Refused):
                        self.install(**{field: bad})
                    self.assert_no_mutations()

    def test_valid_user_and_paths_are_checked_once_and_retained(self):
        self.install()
        self.assertEqual(self.events[0], ("sid", "room-user"))
        self.assertEqual(self.events.count(("sid", "room-user")), 1)
        self.assertLess(self.events.index(("sid", "room-user")), self.events.index(("tree", None)))
        configs = {pathlib.Path(c.args[0]).parent.name: c.args[1] for c in self.publish.call_args_list}
        self.assertEqual(configs["client"]["room_user_sid"], SID)
        self.assertEqual(configs["broker"]["git"], str(self.git.resolve()))
        self.assertEqual(configs["broker"]["ssh"], str(self.ssh.resolve()))
        self.assertEqual(configs["broker"]["registry"], str(self.registry))
        self.assertEqual(configs["client"]["registry"], str(self.registry))
        self.assertEqual(configs["broker"]["accounts"], {})
        for body in configs.values():
            self.assertNotIn("repos", body)
            self.assertNotIn("rooms", body)
        self.register.assert_called()

    def test_the_registry_must_be_absolute_and_parse_before_mutation(self):
        garbage = self.root / "garbage.json"
        garbage.write_text("{not json", encoding="utf-8")
        wrong_version = self.root / "v2.json"
        wrong_version.write_text(json.dumps({"version": 2, "rooms": {}}), encoding="utf-8")
        for label, bad in (("relative", "rooms.json"), ("missing", self.root / "none.json"), ("garbage", garbage),
                           ("version", wrong_version), ("directory", self.root)):
            with self.subTest(registry=label):
                with self.assertRaisesRegex(policy.Refused, "no setup performed"):
                    self.install(registry=bad)
                self.assert_no_mutations()


class OperatorCommands(unittest.TestCase):
    def test_bot_rejects_invalid_user_before_prompt_api_load_or_write(self):
        for user in (0, -1, True, False, "123", None, 1.5):
            with self.subTest(user=user), patch.object(admin, "elevated"), \
                 patch.object(admin.getpass, "getpass", return_value="fixture") as prompt, \
                 patch.object(admin.telegram, "api", return_value={"id": 2, "is_bot": True}) as api, \
                 patch.object(policy, "load", return_value={}) as load, patch.object(admin, "write") as write, \
                 contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(policy.Refused):
                    admin.bot(user, 3)
                for effect in (prompt, api, load, write):
                    effect.assert_not_called()

    def test_bot_positive_int_retains_bot_separation_and_publication(self):
        with patch.object(admin, "elevated"), patch.object(admin.getpass, "getpass", return_value="fixture"), \
             patch.object(admin.telegram, "api", return_value={"id": 2, "is_bot": True}), \
             patch.object(policy, "load", return_value={}), patch.object(admin, "write") as write, \
             patch.object(admin.keychain, "available", return_value=False), \
             patch.object(admin, "_protected_targets"), contextlib.redirect_stdout(io.StringIO()):
            admin.bot(123, 3)
        self.assertEqual(write.call_args.args[1]["telegram"]["user_id"], 123)
        self.assertEqual(write.call_args.args[1]["telegram"]["bot_id"], 2)
        self.assertEqual(write.call_args.args[1]["telegram"]["room_bot_id"], 3)

    def test_bot_stores_the_token_in_the_keychain_when_one_exists(self):
        with patch.object(admin, "elevated"), patch.object(admin.getpass, "getpass", return_value="fixture"), \
             patch.object(admin.telegram, "api", return_value={"id": 2, "is_bot": True}), \
             patch.object(policy, "load", return_value={}), patch.object(admin, "write") as write, \
             patch.object(admin, "_protected_targets"), \
             patch.object(admin.keychain, "available", return_value=True), \
             patch.object(admin.keychain, "put") as put, contextlib.redirect_stdout(io.StringIO()):
            admin.bot(123, 3)
        put.assert_called_once_with(admin.keychain.SERVICE, "broker.telegram", "fixture")
        self.assertEqual(write.call_args.args[1]["telegram"]["token"],
                         admin.keychain.reference("broker.telegram"))
        self.assertNotIn("fixture", json.dumps(write.call_args.args[1]))


class UnexpectedFailure(unittest.TestCase):
    SENTINEL = "SENTINEL-secret-text"

    def run_install(self, error):
        def boom(**kwargs):
            raise error
        stderr = io.StringIO()
        with patch.object(admin, "install", side_effect=boom), patch.object(sys, "stderr", stderr), \
             patch.object(sys, "argv", ["tool", "install", "--runtime", "r", "--git", "g", "--ssh", "s",
                                        "--room-user", "u", "--registry", "R"]):
            with self.assertRaises(SystemExit) as raised:
                admin.main()
        self.assertEqual(raised.exception.code, 2)
        return stderr.getvalue()

    def test_generic_failure_names_class_winerror_and_location_never_the_message(self):
        class Native(Exception):
            winerror = 5
        text = self.run_install(Native(self.SENTINEL, {"secret": self.SENTINEL}))
        self.assertIn("protected setup failed (Native, winerror 5, test_push_admin.py:", text)
        self.assertIn(":boom)", text)
        self.assertIn("raw secret-bearing error withheld", text)
        self.assertNotIn(self.SENTINEL, text)

    def test_nonnumeric_winerror_is_omitted(self):
        for code in ("5", 5.0, True, None):
            with self.subTest(code=code):
                class Native(Exception):
                    winerror = code
                text = self.run_install(Native(self.SENTINEL))
                self.assertNotIn("winerror", text)
                self.assertNotIn(self.SENTINEL, text)

    def test_missing_traceback_still_refuses(self):
        self.assertEqual(admin._failure_site(ValueError(self.SENTINEL)), " (ValueError)")

    def test_refused_text_is_unchanged(self):
        self.assertIn("REFUSED: needs elevation", self.run_install(policy.Refused("needs elevation")))


class KeyMetadata(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.key = self.root / "acct.key"
        self.handle = Mock()
        self.info = [0, None, None, None, 1, 0, 0, 1, 0, 2]
        self.owner = "S-1-5-32-544"
        self.aces = [((0, 0), 0x1f01ff, "S-1-5-18"), ((0, 0), 0x1f01ff, self.owner),
                     ((0, 0), 0x120089, SID)]
        self.control = 0x1000
        self.null_acl = False
        self.initial_owner = "S-1-5-21-456"
        self.desired = self.descriptor(self.owner)
        self.security = types.SimpleNamespace(SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION=1,
            DACL_SECURITY_INFORMATION=4, PROTECTED_DACL_SECURITY_INFORMATION=0x80000000,
            GetSecurityInfo=Mock(side_effect=lambda *a: self.descriptor(
                self.initial_owner if not self.security.SetSecurityInfo.called else self.owner)),
            ConvertSidToStringSid=lambda sid: sid,
            ConvertStringSecurityDescriptorToSecurityDescriptor=Mock(return_value=self.desired),
            SetSecurityInfo=Mock())
        self.con = types.SimpleNamespace(READ_CONTROL=0x20000,
            WRITE_DAC=0x40000, WRITE_OWNER=0x80000, FILE_SHARE_READ=1, FILE_SHARE_WRITE=2,
            OPEN_EXISTING=3,
            FILE_FLAG_BACKUP_SEMANTICS=0x2000000, FILE_ATTRIBUTE_DIRECTORY=16,
            FILE_ATTRIBUTE_REPARSE_POINT=1024)
        self.files = types.SimpleNamespace(CreateFile=Mock(return_value=self.handle),
            GetFileInformationByHandle=Mock(side_effect=lambda *a: tuple(self.info)))
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        patch.object(ipc, "windows", return_value=(Mock(), self.con, self.files, Mock(), self.security, Mock())).start()
        patch.object(ipc, "current_sid", return_value=self.initial_owner).start()
        self.final = patch.object(ipc, "_final", side_effect=lambda h: str(self.key)).start()

    def descriptor(self, owner):
        acl = types.SimpleNamespace(GetAceCount=lambda: len(self.aces), GetAce=lambda i: self.aces[i])
        return types.SimpleNamespace(GetSecurityDescriptorOwner=lambda: owner,
            GetSecurityDescriptorDacl=lambda: None if self.null_acl else acl,
            GetSecurityDescriptorControl=lambda: (self.control, 1))

    def test_fresh_key_exact_owner_and_read_acl_are_echoed_on_held_handle(self):
        with admin._protect_key(self.key, SID):
            self.security.SetSecurityInfo.assert_called_once()
            self.handle.Close.assert_not_called()
        self.handle.Close.assert_called_once()
        self.assertEqual(self.files.CreateFile.call_args.args[2], self.con.FILE_SHARE_READ)
        sddl = self.security.ConvertStringSecurityDescriptorToSecurityDescriptor.call_args.args[0]
        self.assertEqual(sddl, "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;" + SID + ")")

    def test_key_type_path_link_and_owner_failures_refuse_without_acl_change(self):
        for fault in ("directory", "reparse", "links", "path", "owner"):
            with self.subTest(fault=fault):
                self.handle.reset_mock()
                self.info[0], self.info[7] = 0, 1
                self.final.side_effect = lambda h: str(self.key)
                self.initial_owner = "S-1-5-21-456"
                if fault in ("directory", "reparse"):
                    self.info[0] = 16 if fault == "directory" else 1024
                elif fault == "links":
                    self.info[7] = 2
                elif fault == "path":
                    self.final.side_effect = lambda h: str(self.root / "other")
                else:
                    self.initial_owner = "unexpected"
                with self.assertRaises(policy.Refused):
                    with admin._protect_key(self.key, SID):
                        self.fail("unsafe key admitted")
                self.security.SetSecurityInfo.assert_not_called()
                self.handle.Close.assert_called_once()

    def test_security_set_or_readback_failure_refuses_and_closes_handle(self):
        for fault in ("set", "owner", "unprotected", "null", "extra", "unsupported", "inherited", "missing-read"):
            with self.subTest(fault=fault):
                self.handle.reset_mock()
                self.security.SetSecurityInfo.reset_mock()
                self.security.SetSecurityInfo.side_effect = None
                self.owner, self.control, self.null_acl = "S-1-5-32-544", 0x1000, False
                self.aces = [((0, 0), 0x1f01ff, "S-1-5-18"), ((0, 0), 0x1f01ff, self.owner),
                             ((0, 0), 0x120089, SID)]
                if fault == "set":
                    self.security.SetSecurityInfo.side_effect = OSError("private sentinel")
                elif fault == "owner":
                    self.owner = "unexpected"
                elif fault == "unprotected":
                    self.control = 0
                elif fault == "null":
                    self.null_acl = True
                elif fault == "extra":
                    self.aces.append(((0, 0), 1, "unexpected"))
                elif fault in ("unsupported", "inherited"):
                    self.aces[2] = ((5, 0) if fault == "unsupported" else (0, 16), 0x120089, SID)
                else:
                    self.aces[2] = ((0, 0), 0x20000, SID)
                with self.assertRaises(policy.Refused) as caught:
                    with admin._protect_key(self.key, SID):
                        self.fail("bad key protection admitted")
                self.assertNotIn("sentinel", str(caught.exception))
                self.handle.Close.assert_called_once()

    def test_parent_is_held_without_rewriting_its_acl(self):
        self.info[0] = 16
        self.final.side_effect = lambda h: str(self.root)
        with patch.object(ipc, "_handle_acl") as check:
            with admin._account_parent(self.root, SID):
                self.handle.Close.assert_not_called()
                check.assert_called()
        self.security.SetSecurityInfo.assert_not_called()
        self.handle.Close.assert_called_once()
        self.assertEqual(self.files.CreateFile.call_args.args[2],
                         self.con.FILE_SHARE_READ | self.con.FILE_SHARE_WRITE)

    def test_body_exception_propagates_unmasked_and_handle_closes(self):
        self.info[0] = 16
        self.final.side_effect = lambda h: str(self.root)
        for scope, enter in (("parent", lambda: admin._account_parent(self.root, SID)),
                             ("key", lambda: admin._protect_key(self.key, SID))):
            with self.subTest(scope=scope):
                self.handle.reset_mock()
                if scope == "key":
                    self.info[0] = 0
                    self.final.side_effect = lambda h: str(self.key)
                failure = KeyError("body sentinel")
                with patch.object(ipc, "_handle_acl"), self.assertRaises(KeyError) as caught:
                    with enter():
                        raise failure
                self.assertIs(caught.exception, failure)
                self.handle.Close.assert_called_once()

    def test_parent_pre_yield_failure_names_class_and_winerror_without_message(self):
        class Native(Exception):
            winerror = 5
        self.info[0] = 16
        self.final.side_effect = lambda h: str(self.root)
        for stage in ("open", "info", "acl"):
            with self.subTest(stage=stage):
                self.handle.reset_mock()
                self.files.CreateFile.side_effect = Native("private sentinel") if stage == "open" else None
                self.files.CreateFile.return_value = self.handle
                self.files.GetFileInformationByHandle.side_effect = (
                    Native("private sentinel") if stage == "info" else (lambda *a: tuple(self.info)))
                with patch.object(ipc, "_handle_acl",
                                  side_effect=Native("private sentinel") if stage == "acl" else None):
                    with self.assertRaises(policy.Refused) as caught:
                        with admin._account_parent(self.root, SID):
                            self.fail("unavailable directory admitted")
                text = str(caught.exception)
                self.assertIn("account directory unavailable", text)
                self.assertIn("Native", text)
                self.assertIn("winerror 5", text)
                self.assertNotIn("sentinel", text)
                self.assertEqual(self.handle.Close.call_count, 0 if stage == "open" else 1)


    @contextlib.contextmanager
    def real_contexts(self, scope, acl_error=None):
        self.parent_handle = Mock()
        self.handle.reset_mock()
        self.security.SetSecurityInfo.reset_mock()
        self.files.CreateFile.side_effect = lambda path, *a: (
            self.parent_handle if pathlib.Path(path) == self.root else self.handle)
        self.files.GetFileInformationByHandle.side_effect = lambda handle: tuple(
            [16 if handle is self.parent_handle else self.info[0], *self.info[1:]])
        self.final.side_effect = lambda handle: str(
            self.root if handle is self.parent_handle else self.key)
        with patch.object(ipc, "_handle_acl", side_effect=acl_error), contextlib.ExitStack() as stack:
            if scope in ("parent", "nested"):
                stack.enter_context(admin._account_parent(self.root, SID))
            if scope in ("key", "nested"):
                stack.enter_context(admin._protect_key(self.key, SID))
            yield

    def assert_contexts_closed(self, scope):
        if scope in ("parent", "nested"):
            self.parent_handle.Close.assert_called_once()
        if scope in ("key", "nested"):
            self.handle.Close.assert_called_once()

    def test_real_contexts_preserve_vetted_body_refusal_and_close(self):
        for scope in ("parent", "key", "nested"):
            with self.subTest(scope=scope):
                refusal = policy.Refused("account host pin differs; rotation needs explicit recovery procedure")
                with self.assertRaises(policy.Refused) as caught:
                    with self.real_contexts(scope):
                        raise refusal
                self.assertIs(caught.exception, refusal)
                self.assertEqual(str(caught.exception), str(refusal))
                self.assert_contexts_closed(scope)

    def test_real_nested_command_failure_cli_prints_only_fixed_message(self):
        from pushbroker.git import CommandFailed
        failure = CommandFailed(1, "stdout sentinel not for display")
        def refused_account(**kwargs):
            with self.real_contexts("nested"):
                raise failure
        with patch.object(sys, "argv", ["admin", "account", "--account-id", "acct", "--owner", "o", "--known-hosts", "fixture"]), \
             patch.object(admin, "account", side_effect=refused_account), \
             contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as caught:
                admin.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn(str(failure), stderr.getvalue())
        self.assertNotIn("sentinel", stderr.getvalue())
        self.assert_contexts_closed("nested")

    def test_real_contexts_raw_body_errors_reach_cli_redaction_and_close(self):
        for scope in ("parent", "key", "nested"):
            for error_type in (OSError, ValueError):
                with self.subTest(scope=scope, error=error_type.__name__):
                    def failing_account(**kwargs):
                        with self.real_contexts(scope):
                            raise error_type("raw sentinel not for display")
                    with patch.object(sys, "argv", ["admin", "account", "--account-id", "acct",
                                                    "--owner", "o", "--known-hosts", "fixture"]), \
                         patch.object(admin, "account", side_effect=failing_account), \
                         contextlib.redirect_stderr(io.StringIO()) as stderr:
                        with self.assertRaises(SystemExit) as caught:
                            admin.main()
                    self.assertEqual(caught.exception.code, 2)
                    self.assertIn("protected setup failed (" + error_type.__name__, stderr.getvalue())
                    self.assertNotIn("sentinel", stderr.getvalue())
                    self.assert_contexts_closed(scope)

    def test_real_parent_initializer_preserves_vetted_acl_refusal_and_closes(self):
        refusal = policy.Refused("installed code writable outside administrators")
        with self.assertRaises(policy.Refused) as caught:
            with self.real_contexts("parent", acl_error=refusal):
                self.fail("unsafe parent admitted")
        self.assertIs(caught.exception, refusal)
        self.assert_contexts_closed("parent")

    def test_real_key_initializer_preserves_vetted_dependency_refusal(self):
        refusal = policy.Refused("pywin32 required for protected Windows push services")
        with patch.object(admin, "_windows_acl", return_value=True), patch.object(ipc, "windows", side_effect=refusal):
            with self.assertRaises(policy.Refused) as caught:
                with admin._protect_key(self.key, SID):
                    self.fail("missing native dependency admitted")
        self.assertIs(caught.exception, refusal)
        self.files.CreateFile.assert_not_called()
        self.handle.Close.assert_not_called()

    def account_fixture(self):
        machine = self.root
        self.root = machine / "broker"
        self.root.mkdir()
        self.key = self.root / "acct.key"
        pin = machine / "input_hosts"
        pin.write_bytes(b"github.com ssh-ed25519 fixture\n")
        return machine, pin

    def test_real_account_preflight_refusals_precede_key_pin_and_config_effects(self):
        machine, pin = self.account_fixture()
        config_temporary = self.root / "config.new"
        pin_path = self.root / "known_hosts"
        pin_temporary = self.root / "known_hosts.new"
        cases = (("config", "account configuration publication interrupted"),
                 ("pin", "account host pin publication interrupted"),
                 ("different", "account host pin differs"))
        for fault, reason in cases:
            with self.subTest(fault=fault):
                for path in (config_temporary, pin_path, pin_temporary, self.key):
                    path.unlink(missing_ok=True)
                target = config_temporary if fault == "config" else pin_temporary if fault == "pin" else pin_path
                target.write_bytes(b"stale fixture")
                cfg = {"ssh": str(machine / "ssh.exe"), "accounts": {}}
                with self.real_contexts("none"), patch.object(service, "ROOT", machine), \
                     patch.object(admin, "elevated"), patch.object(ipc, "sid", return_value=SID), \
                     patch.object(policy, "load", return_value=cfg), \
                     patch("pushbroker.git.run", side_effect=lambda *a, **kw: self.key.touch()) as generate, \
                     patch.object(admin, "write") as publish, contextlib.redirect_stdout(io.StringIO()) as output:
                    with self.assertRaises(policy.Refused) as caught:
                        admin.account("acct", "Acme-Org", str(pin))
                self.assertIn(reason, str(caught.exception))
                generate.assert_not_called()
                publish.assert_not_called()
                self.assertEqual(cfg["accounts"], {})
                self.assertEqual(target.read_bytes(), b"stale fixture")
                self.assertFalse(self.key.exists())
                if fault != "different":
                    self.assertFalse(pin_path.exists())
                self.assertEqual(output.getvalue(), "")
                self.parent_handle.Close.assert_called_once()
                self.handle.Close.assert_not_called()

    def test_real_account_success_publishes_pin_and_config_with_both_handles_held(self):
        machine, pin = self.account_fixture()
        cfg = {"ssh": str(machine / "ssh.exe"), "accounts": {}}
        def publish(path, body):
            self.assertEqual(path, self.root / "config.json")
            self.assertEqual(body["accounts"], {"acct": {"owner": "acme-org", "key": str(self.key)}})
            self.assertEqual((self.root / "known_hosts").read_bytes(), pin.read_bytes())
            self.security.SetSecurityInfo.assert_called_once()
            self.parent_handle.Close.assert_not_called()
            self.handle.Close.assert_not_called()
        with self.real_contexts("none"), patch.object(service, "ROOT", machine), \
             patch.object(admin, "elevated"), patch.object(ipc, "sid", return_value=SID), \
             patch.object(policy, "load", return_value=cfg), \
             patch("pushbroker.git.run", side_effect=lambda *a, **kw: self.key.touch()) as generate, \
             patch.object(admin, "write", side_effect=publish) as publication, \
             contextlib.redirect_stdout(io.StringIO()):
            admin.account("acct", "Acme-Org", str(pin))
        generate.assert_called_once()
        publication.assert_called_once()
        self.assert_contexts_closed("nested")


class RevokeEffects(unittest.TestCase):
    def setUp(self):
        self.utility = types.SimpleNamespace(StopService=Mock(), WaitForServiceStatus=Mock())
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        patch.dict(sys.modules, {"win32serviceutil": self.utility,
            "win32service": types.SimpleNamespace(SERVICE_STOPPED=1),
            "winerror": types.SimpleNamespace(ERROR_SERVICE_NOT_ACTIVE=1062,
                                              ERROR_SERVICE_CANNOT_ACCEPT_CTRL=1061)}).start()
        patch.object(admin, "elevated").start()

    def test_first_stop_failure_still_attempts_and_confirms_both(self):
        self.utility.StopService.side_effect = [OSError("private sentinel"), None]
        with self.assertRaises(policy.Refused) as caught:
            admin.revoke()
        self.assertNotIn("sentinel", str(caught.exception))
        self.assertIn("TSaRPushClient", str(caught.exception))
        self.assertEqual([c.args[0] for c in self.utility.StopService.call_args_list],
                         ["TSaRPushClient", "TSaRPushBroker"])
        self.assertEqual([c.args for c in self.utility.WaitForServiceStatus.call_args_list],
                         [("TSaRPushClient", 1, 15), ("TSaRPushBroker", 1, 15)])

    def test_already_stopped_is_accepted_only_with_positive_confirmation(self):
        error = OSError("already stopped")
        error.winerror = 1062
        self.utility.StopService.side_effect = error
        for confirmation in (None, OSError("private sentinel")):
            with self.subTest(confirmed=confirmation is None):
                self.utility.WaitForServiceStatus.reset_mock()
                self.utility.WaitForServiceStatus.side_effect = confirmation
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    if confirmation is None:
                        admin.revoke()
                        self.assertIn("services stopped", output.getvalue())
                    else:
                        with self.assertRaises(policy.Refused):
                            admin.revoke()
                        self.assertEqual(output.getvalue(), "")
                self.assertEqual(self.utility.WaitForServiceStatus.call_count, 2)

    def test_confirmation_failure_checks_second_service_and_never_prints_success(self):
        self.utility.WaitForServiceStatus.side_effect = [OSError("private sentinel"), None]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(policy.Refused) as caught:
                admin.revoke()
        self.assertNotIn("sentinel", str(caught.exception))
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.utility.StopService.call_count, 2)
        self.assertEqual(self.utility.WaitForServiceStatus.call_count, 2)

    def test_success_requires_both_stop_requests_then_both_confirmations(self):
        calls = []
        self.utility.StopService.side_effect = lambda name: calls.append(("stop", name))
        self.utility.WaitForServiceStatus.side_effect = lambda name, state, wait: calls.append(("confirm", name))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            admin.revoke()
        self.assertEqual(calls, [(op, name) for op in ("stop", "confirm")
                                for name in ("TSaRPushClient", "TSaRPushBroker")])
        self.assertIn("services stopped", output.getvalue())

    def test_elevation_failure_has_no_service_effect(self):
        with patch.object(admin, "elevated", side_effect=policy.Refused("elevation")):
            with self.assertRaises(policy.Refused):
                admin.revoke()
        self.utility.StopService.assert_not_called()
        self.utility.WaitForServiceStatus.assert_not_called()

    def test_cannot_accept_control_requires_both_stopped_confirmations(self):
        error = OSError("fixture pending stop")
        error.winerror = 1061
        with patch.dict(sys.modules, {"winerror": types.SimpleNamespace(
                ERROR_SERVICE_NOT_ACTIVE=1062, ERROR_SERVICE_CANNOT_ACCEPT_CTRL=1061)}):
            for failed_wait in (False, True):
                with self.subTest(failed_wait=failed_wait):
                    self.utility.StopService.reset_mock()
                    self.utility.WaitForServiceStatus.reset_mock()
                    self.utility.StopService.side_effect = [error, None]
                    self.utility.WaitForServiceStatus.side_effect = [
                        OSError("fixture timeout") if failed_wait else None, None]
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        if failed_wait:
                            with self.assertRaises(policy.Refused):
                                admin.revoke()
                            self.assertEqual(output.getvalue(), "")
                        else:
                            admin.revoke()
                            self.assertIn("services stopped", output.getvalue())
                    self.assertEqual(self.utility.StopService.call_count, 2)
                    self.assertEqual(self.utility.WaitForServiceStatus.call_count, 2)


COMMIT = "c" * 40
TOKEN = "123456:" + "A" * 35
SOURCE = {"__init__.py": b"init", "host.py": b"host", "service.py": b"service-new\xff\x00", "ipc.py": b"ipc-new"}


class FakeGit:
    def __init__(self, rows=None, resolved=COMMIT, refused=(), code=1):
        self.calls, self.resolved, self.refused, self.code = [], resolved, set(refused), code
        self.rows = rows if rows is not None else [self.row(name) for name in SOURCE]

    @staticmethod
    def row(name, mode="100644", kind="blob", size=4):
        return f"{mode} {kind} {name.ljust(40, '0')[:40]} {size:>7}\tpushbroker/{name}"

    def run(self, argv, *, cwd, env, timeout):
        args = argv[1:]
        self.calls.append(args)
        if args[0] == "rev-parse":
            ref = args[-1].split("^")[0]
            if ref == COMMIT and self.resolved is None:
                raise admin.brokergit.CommandFailed(1, "")
            return (self.resolved if ref == COMMIT else ref.ljust(40, "f")) + "\n"
        if args[0] == "merge-base":
            if args[2] in self.refused or args[3] in self.refused:
                raise admin.brokergit.CommandFailed(self.code, "")
            return ""
        return "\0".join(self.rows) + "\0"


class UpdateSource(unittest.TestCase):
    def source(self, git):
        blobs = {name.ljust(40, "0")[:40]: data for name, data in SOURCE.items()}
        with patch.object(admin.brokergit, "run", side_effect=git.run), \
             patch.object(admin, "_git_blob", side_effect=lambda exe, repo, env, oid: blobs[oid]):
            return admin._source(COMMIT, pathlib.Path("repo"), "git.exe")

    def test_only_a_full_lowercase_commit_id_reaches_git(self):
        git = FakeGit()
        for bad in ("6ea06ef", "main", "HEAD", "C" * 40, "g" * 40, COMMIT + "0", ""):
            with self.subTest(commit=bad), patch.object(admin.brokergit, "run", side_effect=git.run):
                with self.assertRaisesRegex(policy.Refused, "full 40-hex"):
                    admin._source(bad, pathlib.Path("repo"), "git.exe")
        self.assertEqual(git.calls, [])

    def test_unknown_or_differently_resolved_commit_refuses(self):
        for resolved in (None, "d" * 40):
            with self.subTest(resolved=resolved), self.assertRaisesRegex(policy.Refused, "not found"):
                self.source(FakeGit(resolved=resolved))

    def test_both_fixes_and_main_ancestry_are_proven_by_ancestry_not_by_number(self):
        git = FakeGit()
        self.source(git)
        pairs = [(c[2], c[3]) for c in git.calls if c[0] == "merge-base"]
        self.assertEqual(pairs, [("3e3d564".ljust(40, "f"), COMMIT), ("6ea06ef".ljust(40, "f"), COMMIT),
                                 (COMMIT, "refs/heads/main")])

    def test_a_commit_missing_either_fix_or_not_on_main_refuses_by_name(self):
        for refused, message in (("3e3d564".ljust(40, "f"), "fix 3e3d564"), ("6ea06ef".ljust(40, "f"), "fix 6ea06ef"),
                                 ("refs/heads/main", "not landed on main")):
            with self.subTest(refused=message), self.assertRaisesRegex(policy.Refused, message):
                self.source(FakeGit(refused=[refused]))

    def test_a_git_failure_that_is_not_not_an_ancestor_is_not_read_as_one(self):
        with self.assertRaisesRegex(policy.Refused, "Git command exited nonzero"):
            self.source(FakeGit(refused=["refs/heads/main"], code=128))

    def test_payload_is_the_flat_plain_file_listing_and_bytes_are_untouched(self):
        self.assertEqual(self.source(FakeGit()), SOURCE)

    def test_any_entry_outside_the_flat_plain_shape_or_size_refuses(self):
        row = FakeGit.row
        cases = {"symlink": row("link.py", mode="120000"), "tree": row("sub", mode="040000", kind="tree"),
                 "gitlink": row("mod.py", mode="160000", kind="commit"), "exec": row("run.py", mode="100755"),
                 "odd name": row("a b.py"), "hidden": row(".env"), "extension": row("tool.exe"),
                 "oversize": row("big.py", size=admin.MAX_BLOB + 1), "nonnumeric": row("x.py", size="NaN")}
        for label, extra in cases.items():
            with self.subTest(case=label), self.assertRaisesRegex(policy.Refused, "flat plain-file"):
                self.source(FakeGit(rows=[*FakeGit().rows, extra]))
        many = [row(f"f{i}.py") for i in range(admin.MAX_FILES + 1)]
        with self.assertRaisesRegex(policy.Refused, "flat plain-file"):
            self.source(FakeGit(rows=many))

    def test_a_payload_without_a_required_file_refuses(self):
        for missing in admin.REQUIRED:
            with self.subTest(missing=missing), self.assertRaisesRegex(policy.Refused, "required file"):
                self.source(FakeGit(rows=[r for r in FakeGit().rows if not r.endswith("/" + missing)]))

    def test_blob_read_is_bounded_byte_exact_and_refuses_a_failed_git(self):
        def popen(data, code=0):
            process = Mock()
            process.__enter__ = Mock(return_value=process)
            process.__exit__ = Mock(return_value=False)
            process.stdout.read.return_value = data
            process.wait.return_value = code
            return process
        raw = b"\xff\xfe\x00bytes"
        with patch.object(admin.subprocess, "Popen", return_value=popen(raw)):
            self.assertEqual(admin._git_blob("git.exe", "repo", {}, "o" * 40), raw)
        big = popen(b"x" * (admin.MAX_BLOB + 1))
        with patch.object(admin.subprocess, "Popen", return_value=big):
            with self.assertRaisesRegex(policy.Refused, "size bound"):
                admin._git_blob("git.exe", "repo", {}, "o" * 40)
        big.kill.assert_called_once()
        with patch.object(admin.subprocess, "Popen", return_value=popen(b"x", code=128)):
            with self.assertRaisesRegex(policy.Refused, "unreadable"):
                admin._git_blob("git.exe", "repo", {}, "o" * 40)


class FakeTree:
    def __init__(self, events):
        self.events = events

    def create(self, path):
        pathlib.Path(path).mkdir()
        self.events.append(("create", pathlib.Path(path).name))

    def grant_code_read(self, paths, sids):
        self.events.append(("grant", tuple(pathlib.Path(p).name for p in paths), tuple(sids)))

    def close(self):
        self.events.append(("close",))


class UpdateFlow(unittest.TestCase):
    SIDS = ["sid-broker", "sid-client"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        base = pathlib.Path(self.tmp.name)
        self.root, self.events, self.out = base / "TSaRPush", [], io.StringIO()
        self.git = base / "git.exe"
        self.git.touch()
        for kind in ("broker", "client"):
            (self.root / kind).mkdir(parents=True)
            (self.root / kind / "config.json").write_text("protected " + kind)
        (self.root / "broker" / "known_hosts").write_text("pin")
        prior = {name: data for name, data in SOURCE.items() if name != "ipc.py"}
        self.lay(self.root / "app", {**prior, "service.py": b"service-old"}, extra="__pycache__")
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        patch.object(policy, "load", return_value={"git": str(self.git)}).start()
        self.admin_code = patch.object(ipc, "require_admin_code", side_effect=self.record("admin_code")).start()
        patch.object(admin, "_source", side_effect=self.source).start()
        patch.object(admin, "_service_sids", return_value=self.SIDS).start()
        self.registrations = patch.object(admin, "_registrations", return_value={"svc": ("same",)}).start()
        self.stopped = patch.object(admin, "_stopped", side_effect=self.record("stopped")).start()
        self.check = patch.object(admin, "_check_code").start()
        self.adopt = patch.object(ipc.InstallTree, "adopt", side_effect=self.adopt_tree).start()

    def record(self, label):
        return lambda *args, **options: self.events.append((label, *[pathlib.Path(a).name for a in args if isinstance(a, (str, pathlib.Path))]))

    def source(self, commit, repo, git):
        self.events.append(("source", commit))
        return SOURCE

    def adopt_tree(self, root, sids):
        self.events.append(("adopt", tuple(sids)))
        return FakeTree(self.events)

    @staticmethod
    def lay(app, files, extra=None):
        (app / "pushbroker").mkdir(parents=True)
        for name, data in files.items():
            (app / "pushbroker" / name).write_bytes(data)
        if extra:
            (app / "pushbroker" / extra).mkdir()

    def snapshot(self):
        return sorted(str(p.relative_to(self.root)) + (":" + p.read_text() if p.is_file() and p.suffix == "" else "")
                      for p in self.root.rglob("*"))

    def run_update(self, apply=False):
        with contextlib.redirect_stdout(self.out):
            admin.update(COMMIT, apply)
        return self.out.getvalue()

    def app_bytes(self, folder="app"):
        return {p.name: p.read_bytes() for p in (self.root / folder / "pushbroker").iterdir() if p.is_file()}

    def test_git_and_its_folder_are_vetted_before_git_runs_and_hashes_print_before_any_stop_check(self):
        seen = []
        self.stopped.side_effect = lambda: seen.append(self.out.getvalue())
        self.run_update(apply=True)
        order = [e[0] for e in self.events]
        self.assertEqual([e[1] for e in self.events[:2]], [self.git.name, self.git.parent.name])
        self.assertLess(order.index("admin_code"), order.index("source"))
        calls = self.admin_code.call_args_list      # Git and its folder opt in to skipping inherit-only ACEs; the code tree stays strict
        self.assertEqual([c.kwargs for c in calls[:2]], [{"skip_inherit_only": True}] * 2)
        self.assertTrue(len(calls) > 2 and all(not c.kwargs for c in calls[2:]))
        self.assertTrue(seen and all("service.py" in text and "differs" in text for text in seen))

    def test_report_only_differs_prints_the_table_and_changes_nothing(self):
        before = self.snapshot()
        text = self.run_update()
        self.assertEqual(self.snapshot(), before)
        for expected in ("differs", "missing", "EXTRA", "__pycache__", "Would replace", "--apply"):
            self.assertIn(expected, text)
        self.stopped.assert_not_called()
        self.adopt.assert_not_called()

    def test_matching_installed_tree_writes_nothing_and_validates_paths_and_registrations(self):
        for name, data in SOURCE.items():
            (self.root / "app" / "pushbroker" / name).write_bytes(data)
        (self.root / "app" / "pushbroker" / "__pycache__").rmdir()
        before = self.snapshot()
        text = self.run_update(apply=True)
        self.assertEqual(self.snapshot(), before)
        self.assertIn("matches", text)
        self.assertIn("nothing written", text)
        self.stopped.assert_not_called()
        self.adopt.assert_not_called()
        self.registrations.assert_called_once()
        self.assertEqual(self.check.call_count, 2 + len(SOURCE))
        loaded = [pathlib.Path(c.args[0]) for c in self.admin_code.call_args_list][2:]
        self.assertEqual(loaded, [self.root, self.root / "app", self.root / "app" / "pushbroker",
                                  self.root / "app" / "pushbroker" / "service.py"])

    def test_apply_needs_both_services_stopped_before_anything_exists_or_is_held(self):
        self.stopped.side_effect = policy.Refused("TSaRPushClient is not stopped")
        before = self.snapshot()
        with self.assertRaisesRegex(policy.Refused, "not stopped"):
            self.run_update(apply=True)
        self.assertEqual(self.snapshot(), before)
        self.adopt.assert_not_called()

    def test_a_leftover_app_new_refuses_in_the_report_and_the_apply_before_any_stop_or_effect(self):
        (self.root / "app.new").mkdir()
        before = self.snapshot()
        for apply in (False, True):
            with self.subTest(apply=apply):
                with self.assertRaisesRegex(policy.Refused, "app.new exists; explicit operator recovery"):
                    self.run_update(apply=apply)
        self.assertEqual(self.snapshot(), before)
        self.stopped.assert_not_called()
        self.adopt.assert_not_called()

    def test_the_report_names_the_app_old_rotation_it_would_do_and_writes_nothing(self):
        (self.root / "app.old").mkdir()
        before = self.snapshot()
        text = self.run_update()
        self.assertRegex(text, r"Would rotate app\.old to app\.old\.\d{8}T\d{6}Z")
        self.assertEqual(self.snapshot(), before)
        self.stopped.assert_not_called()

    def test_apply_rotates_a_prior_app_old_to_a_dated_name_keeps_it_and_still_publishes(self):
        (self.root / "app.old").mkdir()
        (self.root / "app.old" / "marker").write_text("the prior update's tree")
        text = self.run_update(apply=True)
        rotated = [p for p in self.root.glob("app.old.*")]
        self.assertEqual(len(rotated), 1)
        self.assertRegex(rotated[0].name, r"^app\.old\.\d{8}T\d{6}Z$")
        self.assertEqual((rotated[0] / "marker").read_text(), "the prior update's tree")
        self.assertEqual(self.app_bytes(), SOURCE)
        self.assertEqual(self.app_bytes("app.old")["service.py"], b"service-old")     # this update's own prior tree
        self.assertIn(f"Rotated the prior update's app.old to {rotated[0].name}", text)

    def test_a_failed_rotation_refuses_with_nothing_else_changed(self):
        (self.root / "app.old").mkdir()
        before = self.snapshot()
        with patch("os.replace", side_effect=OSError(5, "denied")):
            with self.assertRaisesRegex(policy.Refused, r"rotating app\.old failed.*nothing else changed"):
                self.run_update(apply=True)
        self.assertEqual(self.snapshot(), before)
        self.adopt.assert_not_called()

    def test_an_occupied_rotation_name_refuses_before_any_stop(self):
        (self.root / "app.old").mkdir()
        (self.root / "app.old.20261019T000000Z").mkdir()
        fixed = patch.object(admin, "datetime").start()
        fixed.datetime.now.return_value.strftime.return_value = "20261019T000000Z"
        before = self.snapshot()
        with self.assertRaisesRegex(policy.Refused, r"app\.old\.20261019T000000Z exists; explicit operator recovery"):
            self.run_update(apply=True)
        self.assertEqual(self.snapshot(), before)
        self.stopped.assert_not_called()

    def test_apply_publishes_the_source_bytes_keeps_the_prior_tree_and_never_touches_a_store(self):
        stores = {p: p.read_text() for p in (*(self.root / "broker").iterdir(), *(self.root / "client").iterdir())}
        text = self.run_update(apply=True)
        self.assertEqual(self.app_bytes(), SOURCE)
        self.assertFalse((self.root / "app.new").exists())
        self.assertEqual(self.app_bytes("app.old")["service.py"], b"service-old")
        self.assertTrue((self.root / "app.old" / "pushbroker" / "__pycache__").is_dir())
        self.assertEqual({p: p.read_text() for p in stores}, stores)
        self.assertIn("STOPPED", text)
        self.assertIn("not a push", text)
        self.assertEqual(len([c for c in self.events if c[0] == "stopped"]), 2)

    def test_read_access_is_granted_on_app_new_and_pushbroker_before_any_file_exists(self):
        files_at_grant = []
        original = FakeTree.grant_code_read
        def grant(tree, paths, sids):
            files_at_grant.append([p.name for p in (self.root / "app.new" / "pushbroker").iterdir()])
            original(tree, paths, sids)
        with patch.object(FakeTree, "grant_code_read", grant):
            self.run_update(apply=True)
        self.assertEqual(files_at_grant, [[]])
        self.assertIn(("grant", ("app.new", "pushbroker"), tuple(self.SIDS)), self.events)
        self.assertEqual(self.events[[e[0] for e in self.events].index("adopt")][1], tuple(self.SIDS))

    def replace_failing(self, fail_on):
        real, calls = os.replace, []
        def replace(src, dst):
            calls.append((pathlib.Path(src).name, pathlib.Path(dst).name))
            if len(calls) in fail_on:
                raise OSError(5, "SENTINEL-os-text")
            return real(src, dst)
        return replace, calls

    def test_first_rename_failure_changes_nothing_and_second_failure_restores_once(self):
        replace, calls = self.replace_failing({1})
        with patch.object(admin.os, "replace", side_effect=replace), self.assertRaises(policy.Refused) as caught:
            self.run_update(apply=True)
        self.assertIn("app untouched", str(caught.exception))
        self.assertEqual(self.app_bytes()["service.py"], b"service-old")
        self.assertEqual(calls, [("app", "app.old")])
        self.assertTrue((self.root / "app.new").is_dir())

    def test_second_rename_failure_makes_exactly_one_restore_to_the_prior_tree(self):
        replace, calls = self.replace_failing({2})
        with patch.object(admin.os, "replace", side_effect=replace), self.assertRaises(policy.Refused) as caught:
            self.run_update(apply=True)
        self.assertEqual(calls, [("app", "app.old"), ("app.new", "app"), ("app.old", "app")])
        self.assertIn("prior tree is back at app", str(caught.exception))
        self.assertNotIn("SENTINEL", str(caught.exception))
        self.assertEqual(self.app_bytes()["service.py"], b"service-old")
        self.assertEqual(self.app_bytes("app.new"), SOURCE)

    def test_failed_restore_says_app_is_missing_and_never_retries(self):
        replace, calls = self.replace_failing({2, 3})
        with patch.object(admin.os, "replace", side_effect=replace), self.assertRaises(policy.Refused) as caught:
            self.run_update(apply=True)
        self.assertEqual(len(calls), 3)
        self.assertIn("app is MISSING", str(caught.exception))
        self.assertFalse((self.root / "app").exists())
        self.assertEqual(self.app_bytes("app.old")["service.py"], b"service-old")

    def test_pre_swap_validation_failure_leaves_app_untouched_and_app_new_for_recovery(self):
        def check(path, sids, directory):
            if path.parent == self.root:
                raise policy.Refused("service code read grant missing")
        self.check.side_effect = check
        before = self.app_bytes()
        with patch.object(admin.os, "replace") as replace, self.assertRaisesRegex(policy.Refused, "grant missing"):
            self.run_update(apply=True)
        replace.assert_not_called()
        self.assertEqual(self.app_bytes(), before)
        self.assertTrue((self.root / "app.new").is_dir())

    def test_post_swap_validation_failure_keeps_both_trees_and_names_the_state(self):
        def check(path, sids, directory):
            if path == self.root / "app" / "pushbroker" / "ipc.py":
                raise policy.Refused("installed code path is a link, the wrong kind or hard-linked")
        self.check.side_effect = check
        with self.assertRaises(policy.Refused) as caught:
            self.run_update(apply=True)
        self.assertIn("the new tree is app, the prior tree is kept at app.old, services stopped", str(caught.exception))
        self.assertEqual(self.app_bytes(), SOURCE)
        self.assertEqual(self.app_bytes("app.old")["service.py"], b"service-old")

    def test_a_store_change_before_the_swap_refuses_with_no_rename(self):
        def touch(tree, paths, sids):
            (self.root / "broker" / "known_hosts").write_text("changed pin")
        with patch.object(FakeTree, "grant_code_read", touch), patch.object(admin.os, "replace") as replace:
            with self.assertRaisesRegex(policy.Refused, "protected stores"):
                self.run_update(apply=True)
        replace.assert_not_called()

    def test_a_registration_change_after_the_swap_refuses_and_keeps_both_trees(self):
        self.registrations.side_effect = [{"svc": ("before",)}, {"svc": ("after",)}]
        with self.assertRaisesRegex(policy.Refused, "registration or protected store changed"):
            self.run_update(apply=True)
        self.assertEqual(self.app_bytes(), SOURCE)
        self.assertTrue((self.root / "app.old").is_dir())

    def test_unexpected_failure_names_class_and_site_never_the_message(self):
        def boom(tree, paths, sids):
            raise KeyError("SENTINEL-private-text")
        with patch.object(FakeTree, "grant_code_read", boom), self.assertRaises(policy.Refused) as caught:
            self.run_update(apply=True)
        self.assertIn("KeyError", str(caught.exception))
        self.assertNotIn("SENTINEL", str(caught.exception))
        self.assertIn("operator recovery", str(caught.exception))

    UPDATE_CODE = (admin.update, admin._stopped, admin._registrations, admin._validate_app)    # before setUp patches any

    def test_update_never_installs_starts_stops_or_restarts_a_service(self):
        for function in self.UPDATE_CODE:
            self.assertIsNone(re.search(r"\binstall\(|StartService|RestartService|StopService|ControlService",
                                        inspect.getsource(function)), function.__name__)


class ServiceState(unittest.TestCase):
    def check(self, states):
        utility = types.SimpleNamespace(QueryServiceStatus=Mock(side_effect=states))
        with patch.object(admin, "WINDOWS", True), patch.dict(sys.modules, {
                "win32serviceutil": utility, "win32service": types.SimpleNamespace(SERVICE_STOPPED=1)}):
            admin._stopped()
        return utility

    def test_both_stopped_passes_and_each_other_state_or_failure_refuses_by_name(self):
        self.assertEqual(self.check([(0, 1), (0, 1)]).QueryServiceStatus.call_count, 2)
        for states, name in (([(0, 4), (0, 1)], "TSaRPushBroker"), ([(0, 1), (0, 3)], "TSaRPushClient"),
                             ([OSError("SENTINEL"), (0, 1)], "TSaRPushBroker")):
            with self.subTest(name=name), self.assertRaises(policy.Refused) as caught:
                self.check(states)
            self.assertIn(name, str(caught.exception))
            self.assertNotIn("SENTINEL", str(caught.exception))


class BotInputFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.dir = pathlib.Path(self.tmp.name)
        patch.object(admin, "elevated").start()
        patch.object(admin.keychain, "available", return_value=False).start()
        self.prompt = patch.object(admin.getpass, "getpass", return_value=TOKEN).start()
        self.api = patch.object(admin.telegram, "api", return_value={"id": 2, "is_bot": True}).start()
        patch.object(policy, "load", return_value={}).start()
        self.write = patch.object(admin, "write").start()
        self.guard = patch.object(admin, "_protected_targets").start()
        self.out = io.StringIO()

    def file(self, body, name="input.env"):
        path = self.dir / name
        path.write_bytes(body if isinstance(body, bytes) else body.encode())
        return str(path)

    def run_bot(self, **kwargs):
        with contextlib.redirect_stdout(self.out):
            admin.bot(**kwargs)

    def assert_refused_untouched(self, text, **kwargs):
        with self.assertRaises(policy.Refused) as caught:
            self.run_bot(**kwargs)
        self.assertIn(str(caught.exception), {"input file unusable", "pairing file unusable",
            "token file must hold exactly one whole bot token", "give a pairing file or both ids, not both",
            "fixed Telegram user id and room bot id required"}, text)
        self.assertNotIn("AAAA", str(caught.exception))
        self.api.assert_not_called()
        self.write.assert_not_called()
        self.assertEqual(self.out.getvalue(), "")

    def test_token_file_replaces_the_prompt_and_the_token_goes_only_to_getme_and_the_store(self):
        self.run_bot(user_id=123, room_bot_id=3, token_file=self.file(TOKEN + "\n"))
        self.prompt.assert_not_called()
        self.assertEqual(self.api.call_args.args[:2], (TOKEN, "getMe"))
        self.assertEqual(self.write.call_args.args[1]["telegram"]["token"], TOKEN)
        self.assertNotIn(TOKEN, self.out.getvalue())

    def test_the_prompt_is_unchanged_without_the_flag(self):
        self.run_bot(user_id=123, room_bot_id=3)
        self.prompt.assert_called_once()

    def test_the_protected_target_guard_runs_before_the_write_on_both_paths(self):
        order = Mock()
        order.attach_mock(self.guard, "guard")
        order.attach_mock(self.write, "write")
        self.run_bot(user_id=123, room_bot_id=3, token_file=self.file(TOKEN))
        self.assertEqual([c[0] for c in order.mock_calls], ["guard", "write"])
        self.guard.assert_called_once()
        self.assertEqual(self.guard.call_args.args[0][0][1], "NT SERVICE\\TSaRPushBroker")

    def test_the_forms_one_env_file_line_may_take_are_all_accepted(self):
        for label, body in (("bare", TOKEN), ("key", "BOT_TOKEN=" + TOKEN), ("spaced", "  BOT_TOKEN = " + TOKEN + "  "),
                            ("quoted", f'BOT_TOKEN="{TOKEN}"'), ("single", f"BOT_TOKEN='{TOKEN}'"),
                            ("crlf", TOKEN + "\r\n"), ("bom", "\ufeff" + TOKEN),
                            ("comments", "# the approval bot\n\n" + TOKEN + "\n\n   \n")):
            with self.subTest(form=label):
                self.api.reset_mock()
                self.run_bot(user_id=123, room_bot_id=3, token_file=self.file(body))
                self.assertEqual(self.api.call_args.args[0], TOKEN)

    def test_anything_ambiguous_incomplete_or_unsafe_is_one_fixed_refusal_with_no_effect(self):
        other = "7" * 6 + ":" + "B" * 35
        cases = {"empty": "", "blank": "\n\n", "comment only": "# x\n", "two tokens": TOKEN + "\n" + other,
                 "duplicate": TOKEN + "\n" + TOKEN, "token plus key line": TOKEN + "\nOTHER=1",
                 "token plus junk": TOKEN + "\nstray", "short token": "123456:" + "A" * 10,
                 "no colon": "123456" + "A" * 35, "mismatched quotes": f'"{TOKEN}\'', "prefix junk": "x " + TOKEN,
                 "suffix junk": TOKEN + " x"}
        for label, body in cases.items():
            with self.subTest(case=label):
                self.assert_refused_untouched(label, user_id=123, room_bot_id=3, token_file=self.file(body))

    def test_unusable_files_are_refused_the_same_way(self):
        reparse = types.SimpleNamespace(st_mode=0o100644, st_size=10, st_file_attributes=0x400)
        for label, path, patcher in (
                ("relative", "input.env", None), ("missing", str(self.dir / "none"), None),
                ("directory", str(self.dir), None), ("oversize", self.file("A" * 5000, "big.env"), None),
                ("not utf-8", self.file(b"\xff\xfe\x00bad", "bad.env"), None),
                ("reparse point", self.file(TOKEN, "link.env"), patch.object(admin.os, "lstat", return_value=reparse))):
            with self.subTest(case=label), (patcher or contextlib.nullcontext()):
                self.assert_refused_untouched(label, user_id=123, room_bot_id=3, token_file=path)

    def test_pairing_file_supplies_both_ids_and_nothing_about_them_is_printed(self):
        pairing = json.dumps({"user_id": 98765, "token": "424242:secretpart", "extra": "ignored"})
        self.run_bot(token_file=self.file(TOKEN), pairing_file=self.file(pairing, "pairing.json"))
        telegram = self.write.call_args.args[1]["telegram"]
        self.assertEqual((telegram["user_id"], telegram["room_bot_id"]), (98765, 424242))
        for secret in ("98765", "424242", "secretpart", TOKEN):
            self.assertNotIn(secret, self.out.getvalue())

    def test_pairing_file_that_is_malformed_or_mixed_with_explicit_ids_refuses_before_any_effect(self):
        good = {"user_id": 98765, "token": "424242:secretpart"}
        bad = {"zero": {**good, "user_id": 0}, "negative": {**good, "user_id": -4}, "bool": {**good, "user_id": True},
               "string id": {**good, "user_id": "98765"}, "no prefix": {**good, "token": "secretpart"},
               "zero bot": {**good, "token": "0:x"}, "missing user": {"token": good["token"]},
               "token not text": {**good, "token": 424242}}
        for label, value in bad.items():
            with self.subTest(case=label):
                self.assert_refused_untouched(label, token_file=self.file(TOKEN),
                                              pairing_file=self.file(json.dumps(value), "pairing.json"))
        for label, text in (("duplicate key", '{"user_id": 1, "user_id": 2, "token": "5:x"}'), ("not json", "{"),
                            ("array", "[]")):
            with self.subTest(case=label):
                self.assert_refused_untouched(label, token_file=self.file(TOKEN),
                                              pairing_file=self.file(text, "pairing.json"))
        self.assert_refused_untouched("mixed", user_id=1, token_file=self.file(TOKEN),
                                      pairing_file=self.file(json.dumps(good), "pairing.json"))

    def test_cli_maps_update_and_bot_inputs_without_a_token_argument(self):
        with patch.object(sys, "argv", ["admin", "update", "--commit", COMMIT, "--apply"]), \
             patch.object(admin, "update") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"commit": COMMIT, "apply": True})
        with patch.object(sys, "argv", ["admin", "update", "--commit", COMMIT]), patch.object(admin, "update") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"commit": COMMIT, "apply": False})
        with patch.object(sys, "argv", ["admin", "bot", "--token-file", "C:\\t.env", "--pairing-file", "C:\\p.json"]), \
             patch.object(admin, "bot") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"user_id": None, "room_bot_id": None,
                                                    "token_file": "C:\\t.env", "pairing_file": "C:\\p.json"})
        with patch.object(sys, "argv", ["admin", "bot", "--token", TOKEN]), self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                admin.main()


LEGACY_TOKEN = "123456:" + "S" * 35
REGISTRY = {"version": 1, "rooms": {"tsar": {"id": "tsar", "project_dir": "C:\\projects\\sample\\tsar"}}}
REAL = types.SimpleNamespace(service_rows=admin._service_rows, config_shape=admin._config_shape, plain_key=admin._plain_key,
                             inventory=admin.inventory, registrations=admin._registrations)


class MigrateAccount(unittest.TestCase):
    """D29: an existing install's legacy account row (id -> key path) becomes {owner, key}; nothing else in the config moves."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.root = pathlib.Path(self.tmp.name)
        self.broker = self.root / "broker"
        self.broker.mkdir()
        self.key = self.broker / "nimbus.key"
        self.key.write_bytes(b"fixture key bytes")
        (self.broker / "known_hosts").write_text("pin", encoding="ascii")
        self.config = self.broker / "config.json"
        self.cfg = {"machine": "m", "git": "g", "ssh": "s", "registry": "r", "clients": {"machine_client": {"credential": "c" * 64}},
                    "telegram": {"token": LEGACY_TOKEN, "user_id": 7, "bot_id": 8, "room_bot_id": 9},
                    "accounts": {"nimbus": str(self.key)}}
        self.config.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.events = []
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        self.stopped = patch.object(admin, "_stopped", side_effect=lambda: self.events.append("stopped")).start()
        self.guard = patch.object(admin, "_protected_targets", side_effect=lambda *a: self.events.append("guard")).start()
        self.plain = patch.object(admin, "_plain_key", side_effect=lambda *a: self.events.append("plain")).start()
        patch.object(ipc, "sid", return_value=SID).start()
        self.out = io.StringIO()

    def migrate(self, account_id="nimbus", owner="Acme-Spec"):
        with contextlib.redirect_stdout(self.out):
            admin.migrate(account_id, owner)

    def on_disk(self):
        return json.loads(self.config.read_text(encoding="utf-8"))

    def bytes_before(self):
        return {p.name: p.read_bytes() for p in self.broker.iterdir()}

    def test_a_legacy_row_becomes_owner_and_key_and_every_other_byte_stays(self):
        before = self.bytes_before()
        self.migrate()
        expected = {**self.cfg, "accounts": {"nimbus": {"owner": "acme-spec", "key": str(self.key)}}}
        self.assertEqual(self.on_disk(), expected)
        after = self.bytes_before()
        for name in ("nimbus.key", "known_hosts"):
            self.assertEqual(after[name], before[name])
        self.assertEqual(sorted(after), sorted(before), "no temporary or extra file is left")
        service.account_rows(self.on_disk()["accounts"])
        self.assertEqual(self.events, ["stopped", "guard", "plain"])
        self.assertEqual(self.guard.call_args.args[0][0][1], "NT SERVICE\\TSaRPushBroker")
        self.assertEqual(self.plain.call_args.args, (self.key, SID))
        self.assertNotIn(LEGACY_TOKEN, self.out.getvalue())
        self.assertNotIn("c" * 64, self.out.getvalue())

    def test_a_matching_migrated_row_reports_unchanged_and_writes_nothing(self):
        self.migrate()
        before = self.bytes_before()
        self.events.clear()
        self.migrate()
        self.assertEqual(self.bytes_before(), before)
        self.assertIn("already migrated", self.out.getvalue())
        self.assertNotIn("guard", self.events)

    def refused(self, *args, **kwargs):
        before = self.bytes_before()
        with self.assertRaises(policy.Refused) as caught:
            self.migrate(*args, **kwargs)
        self.assertEqual(self.bytes_before(), before, "a refusal changes no byte")
        self.assertNotIn(LEGACY_TOKEN, str(caught.exception))
        return str(caught.exception)

    def test_a_conflict_or_an_unrelated_row_is_refused_with_no_effect(self):
        self.assertIn("no account row", self.refused("other"))
        self.cfg["accounts"] = {"nimbus": {"owner": "someone-else", "key": str(self.key)}}
        self.config.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.assertIn("adopts, rotates and overwrites nothing", self.refused())
        for path in (self.broker / "elsewhere.key", "relative.key", 7):
            with self.subTest(path=str(path)):
                self.cfg["accounts"] = {"nimbus": str(path) if not isinstance(path, int) else path}
                self.config.write_text(json.dumps(self.cfg), encoding="utf-8")
                self.assertIn("adopts, rotates and overwrites nothing", self.refused())
        self.assertNotIn("plain", self.events)

    def test_the_resulting_table_is_validated_whole(self):
        for label, accounts in (("second legacy row", {"nimbus": str(self.key), "old": str(self.broker / "old.key")}),
                                ("second row for the owner", {"nimbus": str(self.key),
                                    "twin": {"owner": "acme-spec", "key": str(self.broker / "twin.key")}})):
            with self.subTest(case=label):
                self.cfg["accounts"] = accounts
                self.config.write_text(json.dumps(self.cfg), encoding="utf-8")
                self.refused()

    def test_running_services_a_bad_name_or_a_bad_key_stop_it_before_any_write(self):
        self.stopped.side_effect = policy.Refused("TSaRPushBroker is not stopped; run revoke and confirm both stopped first")
        self.assertIn("not stopped", self.refused())
        self.stopped.side_effect = None
        for account_id, owner in (("bad id", "o"), ("nimbus", "bad/owner")):
            with self.subTest(account=account_id, owner=owner):
                self.refused(account_id, owner)
        self.plain.side_effect = policy.Refused("account key is not the plain protected broker file; explicit operator recovery required")
        self.assertIn("plain protected", self.refused())

    def test_a_stale_config_publication_or_unprotected_config_refuses_before_the_key_check(self):
        self.guard.side_effect = policy.Refused("protected enrollment target unavailable; explicit operator recovery required")
        self.assertIn("protected enrollment", self.refused())
        self.plain.assert_not_called()

    def test_cli_maps_migrate_and_inventory(self):
        with patch.object(sys, "argv", ["admin", "migrate", "--account-id", "nimbus", "--owner", "o"]), \
             patch.object(admin, "migrate") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"account_id": "nimbus", "owner": "o"})
        with patch.object(sys, "argv", ["admin", "inventory", "--commit", COMMIT]), patch.object(admin, "inventory") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"commit": COMMIT, "room_user": None})


class PlainKey(unittest.TestCase):
    """_plain_key is read only: one held handle, the file's identity and its protected DACL, nothing rewritten."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.key = pathlib.Path(self.tmp.name) / "nimbus.key"
        self.handle = Mock()
        self.info = [0, None, None, None, 1, 0, 0, 1, 0, 2]
        self.aces = [((0, 0), 0x1f01ff, "S-1-5-18"), ((0, 0), 0x1f01ff, "S-1-5-32-544"), ((0, 0), 0x120089, SID)]
        self.control, self.owner, self.null_acl = 0x1000, "S-1-5-32-544", False
        acl = types.SimpleNamespace(GetAceCount=lambda: len(self.aces), GetAce=lambda i: self.aces[i])
        descriptor = types.SimpleNamespace(GetSecurityDescriptorOwner=lambda: self.owner,
            GetSecurityDescriptorDacl=lambda: None if self.null_acl else acl,
            GetSecurityDescriptorControl=lambda: (self.control, 1))
        self.security = types.SimpleNamespace(SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION=1, DACL_SECURITY_INFORMATION=4,
            GetSecurityInfo=Mock(return_value=descriptor), ConvertSidToStringSid=lambda sid: sid, SetSecurityInfo=Mock())
        con = types.SimpleNamespace(READ_CONTROL=0x20000, FILE_SHARE_READ=1, FILE_SHARE_WRITE=2, OPEN_EXISTING=3,
                                    FILE_ATTRIBUTE_DIRECTORY=16, FILE_ATTRIBUTE_REPARSE_POINT=1024)
        self.files = types.SimpleNamespace(CreateFile=Mock(return_value=self.handle),
                                           GetFileInformationByHandle=Mock(side_effect=lambda *a: tuple(self.info)))
        patch.object(ipc, "windows", return_value=(Mock(), con, self.files, Mock(), self.security, Mock())).start()
        self.final = patch.object(ipc, "_final", side_effect=lambda h: str(self.key)).start()

    def test_a_plain_protected_key_passes_on_one_handle_that_closes_with_no_acl_change(self):
        REAL.plain_key(self.key, SID)
        self.handle.Close.assert_called_once()
        self.security.SetSecurityInfo.assert_not_called()

    def test_every_fault_refuses_by_name_and_closes_the_handle(self):
        faults = {"directory": lambda: self.info.__setitem__(0, 16), "reparse": lambda: self.info.__setitem__(0, 1024),
                  "hard link": lambda: self.info.__setitem__(7, 2),
                  "other path": lambda: self.final.configure_mock(side_effect=lambda h: str(self.key) + ".other"),
                  "not admin owned": lambda: setattr(self, "owner", "S-1-5-21-1"),
                  "unprotected": lambda: setattr(self, "control", 0),
                  "no acl": lambda: setattr(self, "null_acl", True),
                  "other principal": lambda: self.aces.append(((0, 0), 0x120089, "S-1-5-21-9")),
                  "broker can write": lambda: self.aces.__setitem__(2, ((0, 0), 0x1f01ff, SID)),
                  "broker cannot read": lambda: self.aces.__setitem__(2, ((0, 0), 0x20000, SID)),
                  "broker denied only": lambda: self.aces.__setitem__(2, ((1, 0), 0x120089, SID))}
        for label, apply in faults.items():
            with self.subTest(fault=label):
                self.setUp()
                apply()
                with self.assertRaises(policy.Refused) as caught:
                    REAL.plain_key(self.key, SID)
                self.assertTrue(str(caught.exception), "a refusal names its cause")   # a vetted _handle_acl message passes through unchanged
                self.handle.Close.assert_called_once()


class Inventory(unittest.TestCase):
    """D29: one elevated read-only command: services, registrations, config shape and the installed commit, no secret."""
    ROWS = [("TSaRPushBroker", 4, 3, "NT SERVICE\\TSaRPushBroker", "C:\\x\\pythonservice.exe", "C:\\app.host.BrokerService"),
            ("TSaRPushClient", 1, 3, "NT SERVICE\\TSaRPushClient", "C:\\x\\pythonservice.exe", "C:\\app.host.ClientService")]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.root = pathlib.Path(self.tmp.name)
        for kind in ("broker", "client"):
            (self.root / kind).mkdir()
        (self.root / "broker" / "nimbus.key").write_bytes(b"key")
        self.registry_file = self.root / "rooms.json"
        self.registry_file.write_text(json.dumps(REGISTRY), encoding="utf-8")
        self.secrets = [LEGACY_TOKEN, "c" * 64, "ROOM-SENTINEL"]
        (self.root / "broker" / "config.json").write_text(json.dumps({
            "registry": str(self.registry_file), "git": "g", "ssh": "s", "clients": {"machine_client": {"credential": "c" * 64}},
            "telegram": {"token": LEGACY_TOKEN, "user_id": 7, "bot_id": 0, "room_bot_id": 9},
            "accounts": {"nimbus": str(self.root / "broker" / "nimbus.key")}}), encoding="utf-8")
        (self.root / "client" / "config.json").write_text(json.dumps({
            "client_id": "machine_client", "credential": "c" * 64, "room_user_sid": "ROOM-SENTINEL", "registry": str(self.registry_file)}),
            encoding="utf-8")
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        self.rows = patch.object(admin, "_service_rows", return_value=(list(self.ROWS), [])).start()
        self.registrations = patch.object(admin, "_registrations", return_value={}).start()
        self.update = patch.object(admin, "update").start()
        self.out = io.StringIO()

    def run_inventory(self):
        with contextlib.redirect_stdout(self.out):
            admin.inventory(COMMIT)
        return self.out.getvalue()

    def test_it_reports_services_registrations_shape_and_asks_update_report_only_for_the_commit(self):
        text = self.run_inventory()
        for expected in ("TSaRPushBroker: RUNNING, start DEMAND, runs as NT SERVICE\\TSaRPushBroker",
                         "TSaRPushClient: STOPPED", "host class C:\\app.host.BrokerService", "Registrations match",
                         "account nimbus: legacy string row (needs migrate)", "points at its broker/<id>.key: True",
                         "key file present: True", "token inline, user_id True, bot_id False, room_bot_id True",
                         f"registry path: {self.registry_file}", "registry state: ok", "client rooms.json present: False"):
            self.assertIn(expected, text)
        self.update.assert_called_once_with(COMMIT)

    def test_a_named_room_user_is_compared_first_and_prints_only_two_sids_and_equality(self):
        """D21: the configured room_user_sid beside an account's SID, ahead of any refusal, never other config text."""
        for sid, equal in (("S-1-5-21-9", False), ("ROOM-SENTINEL", True)):
            with self.subTest(equal=equal):
                self.out = io.StringIO()
                self.rows.return_value = ([], ["TSaRPushClient"])      # a partial install refuses later, after the check
                with patch.object(admin.ipc, "sid", return_value=sid), self.assertRaises(policy.Refused):
                    with contextlib.redirect_stdout(self.out):
                        admin.inventory(COMMIT, room_user="someone")
                first = self.out.getvalue().splitlines()[0]
                self.assertEqual(first, f"Room user check: configured ROOM-SENTINEL; someone is {sid}; equal {equal}")
                for secret in self.secrets[:2]:
                    self.assertNotIn(secret, self.out.getvalue())
        self.out = io.StringIO()
        self.rows.return_value = (list(self.ROWS), [])
        with patch.object(admin.ipc, "sid", side_effect=OSError("SENTINEL")), contextlib.redirect_stdout(self.out):
            admin.inventory(COMMIT, room_user="nobody")
        self.assertIn("Room user check: unavailable (OSError", self.out.getvalue().splitlines()[0])
        self.assertNotIn("SENTINEL", self.out.getvalue())
        self.update.assert_called_once_with(COMMIT)

    def set_registry_in(self, kind, value=None, drop=False):
        path = self.root / kind / "config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg.pop("registry", None) if drop else cfg.update(registry=value)
        path.write_text(json.dumps(cfg), encoding="utf-8")

    def test_the_registry_state_is_a_named_line_and_a_missing_one_is_not_a_refusal(self):
        """REV 462191: a repair must be reachable, so a config with no registry is a state, never an exit that stops the runbook."""
        cases = (("missing in both", lambda: [self.set_registry_in(k, drop=True) for k in ("broker", "client")], "missing"),
                 ("missing in one", lambda: self.set_registry_in("client", drop=True), "missing"),
                 ("two different files", lambda: self.set_registry_in("client", str(self.root / "other.json")), "differs"),
                 ("relative path", lambda: [self.set_registry_in(k, "rooms.json") for k in ("broker", "client")], "invalid"),
                 ("not text", lambda: [self.set_registry_in(k, 5) for k in ("broker", "client")], "invalid"),
                 ("file is not a registry", lambda: self.registry_file.write_text("{}", encoding="utf-8"), "invalid"),
                 ("file is gone", lambda: self.registry_file.unlink(), "invalid"))
        for label, damage, state in cases:
            with self.subTest(case=label):
                self.setUp()
                damage()
                self.out = io.StringIO()
                self.update.reset_mock()
                text = self.run_inventory()
                self.assertIn(f"registry state: {state}", text)
                self.update.assert_called_once_with(COMMIT)

    def test_a_present_client_rooms_file_is_reported_without_its_contents(self):
        (self.root / "client" / "rooms.json").write_text(json.dumps({"r": "d" * 64}), encoding="utf-8")
        text = self.run_inventory()
        self.assertIn("client rooms.json present: True", text)
        self.assertNotIn("d" * 64, text)

    def accounts_are(self, accounts, drop=False):
        path = self.root / "broker" / "config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg.pop("accounts") if drop else cfg.update(accounts=accounts)
        path.write_text(json.dumps(cfg), encoding="utf-8")

    def test_the_account_table_is_positively_classified_and_the_count_line_is_printed(self):
        self.assertIn("accounts recognised: legacy 1, migrated 0", self.run_inventory())
        self.out = io.StringIO()
        key = str(self.root / "broker" / "nimbus.key")
        self.accounts_are({"nimbus": {"owner": "acme-spec", "key": key}, "old": str(self.root / "broker" / "old.key")})
        text = self.run_inventory()
        self.assertIn("accounts recognised: legacy 1, migrated 1", text)
        self.assertIn("nimbus: {owner, key} row, owner acme-spec", text)
        self.out = io.StringIO()
        self.accounts_are({})
        self.assertIn("accounts recognised: legacy 0, migrated 0", self.run_inventory())

    def test_a_table_or_row_it_cannot_classify_refuses_and_never_reads_as_current(self):
        """REV 460393: absence of 'legacy string row' must not stand for 'migrated'. A malformed table stops inventory with a
        fixed message, before the commit check, so no 'nothing to do' can follow it."""
        key = str(self.root / "broker" / "nimbus.key")
        good = {"owner": "acme-spec", "key": key}
        bad = {"list table": [key], "string table": key, "null table": None, "int row": {"nimbus": 7}, "null row": {"nimbus": None},
               "empty string row": {"nimbus": ""}, "list row": {"nimbus": [key]}, "row missing owner": {"nimbus": {"key": key}},
               "row with an extra field": {"nimbus": {**good, "x": 1}}, "owner not text": {"nimbus": {"owner": 5, "key": key}},
               "key not text": {"nimbus": {"owner": "acme-spec", "key": 5}}, "bad id": {"bad id": key},
               "two rows for one owner": {"a": good, "b": {**good, "key": key + "2"}}}
        for label, accounts in bad.items():
            with self.subTest(case=label):
                self.update.reset_mock()
                self.out = io.StringIO()
                self.accounts_are(accounts)
                with self.assertRaises(policy.Refused) as caught:
                    self.run_inventory()
                self.assertNotIn("accounts recognised", self.out.getvalue())
                self.assertNotIn(LEGACY_TOKEN, str(caught.exception))
                self.update.assert_not_called()
        self.accounts_are(None, drop=True)
        with self.assertRaises(policy.Refused):
            self.run_inventory()
        self.update.assert_not_called()

    def test_it_prints_no_credential_token_id_or_key_material(self):
        text = self.run_inventory()
        for secret in (*self.secrets, "machine_client"):
            self.assertNotIn(secret, text)

    def test_a_missing_service_or_mismatched_registration_stops_for_recovery_before_the_commit_check(self):
        self.rows.return_value = ([self.ROWS[0]], ["TSaRPushClient"])
        with self.assertRaisesRegex(policy.Refused, "not registered: TSaRPushClient.*recovery"):
            self.run_inventory()
        self.rows.return_value = (list(self.ROWS), [])
        self.registrations.side_effect = policy.Refused("TSaRPushBroker registration is not the installed one")
        with self.assertRaisesRegex(policy.Refused, "not the installed one"):
            self.run_inventory()
        self.update.assert_not_called()

    def test_it_only_reads(self):
        for function in (REAL.inventory, REAL.service_rows, REAL.config_shape, REAL.plain_key):
            self.assertIsNone(re.search(r"\bwrite\(|StartService|StopService|ControlService|\binstall\(|apply=True|SetSecurityInfo|\.unlink|\.write_",
                                        inspect.getsource(function)), function.__name__)

    def test_service_rows_come_from_the_scm_and_a_service_that_will_not_open_is_missing(self):
        win32service = types.SimpleNamespace(SC_MANAGER_CONNECT=1, SERVICE_QUERY_CONFIG=1, SERVICE_QUERY_STATUS=4,
            OpenSCManager=Mock(return_value="manager"), CloseServiceHandle=Mock(),
            OpenService=Mock(side_effect=lambda m, name, access: "h" if name == "TSaRPushBroker" else (_ for _ in ()).throw(OSError())),
            QueryServiceConfig=Mock(return_value=(16, 3, 1, "C:\\pythonservice.exe", "", 0, [], "NT SERVICE\\TSaRPushBroker", "")),
            QueryServiceStatus=Mock(return_value=(16, 4, 0, 0, 0, 0, 0)))
        win32api = types.SimpleNamespace(RegQueryValue=Mock(return_value="C:\\app.host.BrokerService"))
        with patch.dict(sys.modules, {"win32service": win32service, "win32api": win32api,
                                      "win32con": types.SimpleNamespace(HKEY_LOCAL_MACHINE=2)}):
            rows, missing = REAL.service_rows()
        self.assertEqual(missing, ["TSaRPushClient"])
        self.assertEqual(rows, [("TSaRPushBroker", 4, 3, "NT SERVICE\\TSaRPushBroker", "C:\\pythonservice.exe",
                                 "C:\\app.host.BrokerService")])

    def test_the_registration_check_accepts_the_automatic_start_install_writes_and_refuses_manual(self):
        """The real _registrations() with the win32 calls faked: each service reads back its own start name and host class."""
        classes = {name: str(service.ROOT / "app" / "pushbroker" / "host") + "." + cls for name, cls in admin.SERVICES}

        def read(start, account=None, loaded=None):
            win32service = types.SimpleNamespace(SC_MANAGER_CONNECT=1, SERVICE_QUERY_CONFIG=1, SERVICE_AUTO_START=2, SERVICE_DEMAND_START=3,
                OpenSCManager=Mock(return_value="manager"), CloseServiceHandle=Mock(),
                OpenService=Mock(side_effect=lambda manager, name, access: name),          # the handle is the service name
                QueryServiceConfig=Mock(side_effect=lambda handle: (16, start, 1, "C:\\pythonservice.exe", "", 0, [],
                                                                   account or "NT SERVICE\\" + handle, "")),
                QueryServiceObjectSecurity=Mock(return_value="descriptor"))
            win32security = types.SimpleNamespace(DACL_SECURITY_INFORMATION=4,
                ConvertSecurityDescriptorToStringSecurityDescriptor=Mock(return_value="D:P(A;;GA;;;SY)"))
            win32api = types.SimpleNamespace(RegQueryValue=Mock(side_effect=lambda root, key: loaded or classes[key.split("\\")[-2]]))
            win32con = types.SimpleNamespace(READ_CONTROL=0x20000, HKEY_LOCAL_MACHINE=2)
            with patch.object(admin, "WINDOWS", True), patch.dict(sys.modules, {"win32service": win32service, "win32security": win32security, "win32api": win32api,
                                          "win32con": win32con}):
                return REAL.registrations()

        self.assertEqual(sorted(read(2)), sorted(classes))                     # Automatic, the form install writes
        for kwargs, why in (({"start": 3}, "Manual start"), ({"start": 2, "account": "NT SERVICE\\someone"}, "another account"),
                            ({"start": 2, "loaded": "C:\\other.host.BrokerService"}, "another host class")):
            with self.subTest(why), self.assertRaisesRegex(policy.Refused, "TSaRPushBroker registration is not the installed one"):
                read(**kwargs)


class SetRegistry(unittest.TestCase):
    """D29 recovery: the 10-15 configs lack `registry`, so both services refuse to start. set-registry writes it, offline."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.root = pathlib.Path(self.tmp.name)
        self.registry = self.root / "rooms.json"
        self.registry.write_text(json.dumps(REGISTRY), encoding="utf-8")
        self.paths = {kind: self.root / kind / "config.json" for kind in ("broker", "client")}
        self.cfgs = {"broker": {"git": "g", "ssh": "s", "repos": [], "telegram": {"token": LEGACY_TOKEN, "user_id": 7},
                                "clients": {"machine_client": {"credential": "c" * 64, "rooms": []}}, "accounts": {"a": {"owner": "o", "key": "k"}}},
                     "client": {"client_id": "machine_client", "credential": "c" * 64, "room_user_sid": "S-1-5-21-1", "rooms": {}}}
        for kind, path in self.paths.items():
            path.parent.mkdir()
            path.write_text(json.dumps(self.cfgs[kind]), encoding="utf-8")
        self.events = []
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        self.stopped = patch.object(admin, "_stopped", side_effect=lambda: self.events.append("stopped")).start()
        self.guard = patch.object(admin, "_protected_targets", side_effect=lambda *a: self.events.append("guard")).start()
        self.out = io.StringIO()

    def run_set(self, value=None):
        with contextlib.redirect_stdout(self.out):
            admin.set_registry(str(self.registry) if value is None else value)

    def disk(self, kind):
        return json.loads(self.paths[kind].read_text(encoding="utf-8"))

    def files(self):
        return {kind: path.read_bytes() for kind, path in self.paths.items()}

    def test_it_writes_the_registry_into_both_configs_and_changes_nothing_else(self):
        self.run_set()
        for kind in self.paths:
            self.assertEqual(self.disk(kind), {**self.cfgs[kind], "registry": str(self.registry)})
        self.assertEqual(self.events, ["stopped", "guard"])
        self.assertEqual([c[1] for c in self.guard.call_args.args[0]], ["NT SERVICE\\TSaRPushBroker", "NT SERVICE\\TSaRPushClient"])
        self.assertEqual(sorted(p.name for p in self.root.rglob("*") if p.suffix == ".new"), [], "no temporary left")
        self.assertIn("Registry set in: broker, client", self.out.getvalue())
        self.assertNotIn(LEGACY_TOKEN, self.out.getvalue())

    def test_a_rerun_is_unchanged_and_a_half_done_install_is_finished(self):
        self.run_set()
        before = self.files()
        self.out = io.StringIO()
        self.run_set()
        self.assertEqual(self.files(), before)
        self.assertIn("nothing (both configs already named it)", self.out.getvalue())
        cfg = self.disk("client")
        cfg.pop("registry")
        self.paths["client"].write_text(json.dumps(cfg), encoding="utf-8")
        self.out = io.StringIO()
        self.run_set()
        self.assertEqual(self.files()["broker"], before["broker"])
        self.assertIn("Registry set in: client", self.out.getvalue())

    def test_a_different_registry_in_either_config_refuses_before_any_write(self):
        for kind in self.paths:
            with self.subTest(kind=kind):
                for k, path in self.paths.items():
                    path.write_text(json.dumps(self.cfgs[k]), encoding="utf-8")
                other = self.disk(kind)
                other["registry"] = str(self.root / "other.json")
                self.paths[kind].write_text(json.dumps(other), encoding="utf-8")
                before = self.files()
                with self.assertRaisesRegex(policy.Refused, "different registry"):
                    self.run_set()
                self.assertEqual(self.files(), before, "the other config was not written either")

    def test_a_failure_on_the_second_file_names_the_completed_side_and_the_rerun_finishes(self):
        real = admin.write
        calls = []

        def flaky(path, body):
            calls.append(path.parent.name)
            if len(calls) == 2:
                raise OSError("SENTINEL")
            real(path, body)
        with patch.object(admin, "write", side_effect=flaky):
            with self.assertRaises(policy.Refused) as caught:
                self.run_set()
        message = str(caught.exception)
        self.assertIn("not written to the client config", message)
        self.assertIn("written to: broker", message)
        self.assertIn("services stay stopped", message)
        self.assertNotIn("SENTINEL", message)
        self.assertEqual(self.disk("broker")["registry"], str(self.registry))
        self.assertNotIn("registry", self.disk("client"))
        self.run_set()
        self.assertEqual(self.disk("client")["registry"], str(self.registry))

    def test_the_reread_must_show_both(self):
        with patch.object(admin, "write"):
            with self.assertRaisesRegex(policy.Refused, "re-read does not show it"):
                self.run_set()

    def test_a_bad_argument_a_running_service_or_a_bad_target_stops_before_any_write(self):
        before = self.files()
        for label, value in (("relative", "rooms.json"), ("not canonical", str(self.root / "x" / ".." / "rooms.json")),
                             ("missing file", str(self.root / "none.json")), ("not json", str(self.root / "bad.json"))):
            with self.subTest(case=label), patch.object(admin, "write") as write:
                (self.root / "bad.json").write_text("{", encoding="utf-8")
                with self.assertRaisesRegex(policy.Refused, "canonical absolute path of a valid room registry"):
                    self.run_set(value)
                write.assert_not_called()
        (self.root / "wrong.json").write_text(json.dumps({"version": 2, "rooms": {}}), encoding="utf-8")
        with self.assertRaises(policy.Refused):
            self.run_set(str(self.root / "wrong.json"))
        self.stopped.side_effect = policy.Refused("TSaRPushBroker is not stopped; run revoke and confirm both stopped first")
        with self.assertRaisesRegex(policy.Refused, "not stopped"):
            self.run_set()
        self.stopped.side_effect = None
        self.guard.side_effect = policy.Refused("protected enrollment target unavailable; explicit operator recovery required")
        with patch.object(admin, "write") as write, self.assertRaisesRegex(policy.Refused, "protected enrollment"):
            self.run_set()
        write.assert_not_called()
        self.assertEqual(self.files(), before)

    def test_cli_maps_set_registry(self):
        with patch.object(sys, "argv", ["admin", "set-registry", "--registry", "C:\\r.json"]), patch.object(admin, "set_registry") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"registry": "C:\\r.json"})


def _room_row(room_id, port, **changes):
    return {"id": room_id, "project_dir": "C:\\projects\\" + room_id, "port": port, "room_home": "C:\\homes\\" + room_id, **changes}


class MoveRegistry(unittest.TestCase):
    """P45-15: both configs name the pre-migration rooms.json; move-registry points them at the machine registry, once, offline."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.root = pathlib.Path(self.tmp.name)
        self.old, self.new = self.root / "old.json", self.root / "machine.json"
        self.rows = {"tsar": _room_row("tsar", 8801), "kestrel": _room_row("kestrel", 8802)}
        self.put(self.old, self.rows)
        self.put(self.new, {**self.rows, "dune": _room_row("dune", 8803)})
        self.paths = {kind: self.root / kind / "config.json" for kind in ("broker", "client")}
        self.cfgs = {"broker": {"git": "g", "telegram": {"token": LEGACY_TOKEN, "user_id": 7}, "registry": str(self.old)},
                     "client": {"client_id": "machine_client", "credential": "c" * 64, "rooms": {}, "registry": str(self.old)}}
        for kind, path in self.paths.items():
            path.parent.mkdir()
            path.write_text(json.dumps(self.cfgs[kind]), encoding="utf-8")
        self.events = []
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        self.guard = patch.object(admin, "_protected_targets", side_effect=lambda *a: self.events.append("guard")).start()
        self.revoke = patch.object(admin, "revoke", side_effect=lambda: self.events.append("revoke")).start()
        self.stopped = patch.object(admin, "_stopped", side_effect=lambda: self.events.append("stopped")).start()
        self.states = {"TSaRPushBroker": 4, "TSaRPushClient": 4}
        self.utility = types.SimpleNamespace(StartService=Mock(side_effect=lambda n: self.events.append("start " + n)), WaitForServiceStatus=Mock(),
                                             QueryServiceStatus=Mock(side_effect=lambda n: (16, self.states[n])))
        patch.dict(sys.modules, {"win32serviceutil": self.utility, "win32service": types.SimpleNamespace(SERVICE_RUNNING=4)}).start()
        self.out = io.StringIO()

    def put(self, path, rooms):
        path.write_text(json.dumps({"version": 1, "rooms": rooms}), encoding="utf-8")

    def run_move(self, old=None, new=None):
        with contextlib.redirect_stdout(self.out):
            admin.move_registry(str(self.old) if old is None else old, str(self.new) if new is None else new)

    def disk(self, kind):
        return json.loads(self.paths[kind].read_text(encoding="utf-8"))

    def files(self):
        return {kind: path.read_bytes() for kind, path in self.paths.items()}

    def assertUntouched(self, before):
        self.assertEqual(self.files(), before)
        self.utility.StartService.assert_not_called()

    def test_it_moves_both_configs_after_a_proved_stop_and_starts_both_running(self):
        real = admin.write
        patch.object(admin, "write", side_effect=lambda p, b: (self.events.append("write " + p.parent.name), real(p, b))).start()
        self.run_move()
        for kind in self.paths:
            self.assertEqual(self.disk(kind), {**self.cfgs[kind], "registry": str(self.new)})
        self.assertEqual(self.events, ["guard", "revoke", "stopped", "write broker", "write client", "start TSaRPushBroker", "start TSaRPushClient"])
        self.assertEqual([c.args for c in self.utility.WaitForServiceStatus.call_args_list], [("TSaRPushBroker", 4, 15), ("TSaRPushClient", 4, 15)])
        self.assertEqual(sorted(p.name for p in self.root.rglob("*") if p.suffix == ".new"), [], "no temporary left")
        text = self.out.getvalue()
        for expected in (str(self.old), str(self.new), "kestrel, tsar", "RUNNING"):
            self.assertIn(expected, text)
        self.assertNotIn(LEGACY_TOKEN, text)

    def test_a_config_that_does_not_name_from_refuses_before_any_stop(self):
        for kind in self.paths:
            with self.subTest(kind=kind):
                for k, path in self.paths.items():
                    path.write_text(json.dumps(self.cfgs[k]), encoding="utf-8")
                other = {**self.cfgs[kind], "registry": str(self.root / "other.json")}
                self.paths[kind].write_text(json.dumps(other), encoding="utf-8")
                before = self.files()
                with self.assertRaisesRegex(policy.Refused, f"{kind} config does not name the --from path"):
                    self.run_move()
                self.assertUntouched(before)
        self.revoke.assert_not_called()

    def test_a_dropped_room_or_drifted_port_or_dir_refuses_and_prints_every_difference(self):
        cases = {"dropped": ({"tsar": self.rows["tsar"]}, "kestrel: missing from --to"),
                 "port": ({**self.rows, "tsar": _room_row("tsar", 9001)}, "tsar: port 8801 -> 9001"),
                 "dir": ({**self.rows, "tsar": _room_row("tsar", 8801, project_dir="C:\\moved\\tsar")}, "tsar: project_dir")}
        for label, (rooms, line) in cases.items():
            with self.subTest(case=label):
                self.put(self.new, rooms)
                self.out = io.StringIO()
                before = self.files()
                with self.assertRaisesRegex(policy.Refused, "does not carry every room.*nothing changed"):
                    self.run_move()
                self.assertIn(line, self.out.getvalue())
                self.assertUntouched(before)
        self.revoke.assert_not_called()

    def test_a_room_only_the_new_registry_has_and_a_case_only_path_difference_are_carried(self):
        self.put(self.new, {"tsar": _room_row("tsar", 8801, room_home="c:\\HOMES\\tsar"), "kestrel": self.rows["kestrel"], "dune": _room_row("dune", 8803)})
        self.run_move()
        self.assertEqual(self.disk("broker")["registry"], str(self.new))
        self.assertNotIn("(noted)", self.out.getvalue(), "a case-only difference is not a change")

    def test_a_changed_room_home_moves_and_is_noted_in_the_receipt_while_port_and_dir_still_refuse(self):
        self.put(self.new, {"tsar": _room_row("tsar", 8801, room_home="C:\\elsewhere\\tsar"), "kestrel": _room_row("kestrel", 8802, room_home="C:\\other\\kestrel")})
        self.run_move()
        for kind in self.paths:
            self.assertEqual(self.disk(kind)["registry"], str(self.new))
        text = self.out.getvalue()
        self.assertIn("  tsar: room_home C:\\homes\\tsar -> C:\\elsewhere\\tsar (noted)", text)
        self.assertIn("  kestrel: room_home C:\\homes\\kestrel -> C:\\other\\kestrel (noted)", text)
        self.assertEqual(self.utility.StartService.call_count, 2)
        self.put(self.new, {"tsar": _room_row("tsar", 8801, room_home="C:\\elsewhere\\tsar", project_dir="C:\\moved\\tsar"), "kestrel": self.rows["kestrel"]})
        for kind in self.paths:
            self.paths[kind].write_text(json.dumps(self.cfgs[kind]), encoding="utf-8")
        with self.assertRaisesRegex(policy.Refused, "with its port and project_dir"):
            self.run_move()

    def test_bad_arguments_refuse_before_any_stop(self):
        for label, old, new in (("relative to", None, "machine.json"), ("missing to", None, str(self.root / "none.json")),
                                ("same", None, str(self.old)), ("relative from", "old.json", None),
                                ("from unreadable", str(self.root / "none.json"), None)):
            with self.subTest(case=label), self.assertRaises(policy.Refused):
                self.run_move(old, new)
        self.revoke.assert_not_called()

    def test_a_service_that_is_not_running_or_unreadable_refuses_before_any_stop(self):
        before = self.files()
        for name in self.states:
            with self.subTest(stopped=name):
                self.states[name] = 1
                with self.assertRaisesRegex(policy.Refused, f"{name} is not RUNNING; a deliberate stop is never undone"):
                    self.run_move()
                self.states[name] = 4
        with self.subTest("unreadable"):
            self.utility.QueryServiceStatus.side_effect = OSError("SENTINEL")
            with self.assertRaisesRegex(policy.Refused, "state unavailable") as caught:
                self.run_move()
            self.assertNotIn("SENTINEL", str(caught.exception))
        self.revoke.assert_not_called()
        self.assertUntouched(before)

    def test_a_failed_stop_writes_nothing_and_starts_nothing(self):
        before = self.files()
        for target in (self.revoke, self.stopped):
            with self.subTest(target=target):
                target.side_effect = policy.Refused("stop not proved")
                with self.assertRaisesRegex(policy.Refused, "stop not proved"), patch.object(admin, "write") as write:
                    self.run_move()
                write.assert_not_called()
                self.assertUntouched(before)
                target.side_effect = None

    def test_a_config_that_changed_during_the_stop_refuses_naming_the_stopped_services(self):
        before = self.files()
        self.revoke.side_effect = lambda: self.paths["client"].write_text(json.dumps({**self.cfgs["client"], "registry": str(self.root / "other.json")}), encoding="utf-8")
        with self.assertRaisesRegex(policy.Refused, "client config does not name the --from path; nothing written; services stay stopped"), patch.object(admin, "write") as write:
            self.run_move()
        write.assert_not_called()
        self.assertEqual(self.disk("broker"), self.cfgs["broker"])
        self.assertNotEqual(self.files()["client"], before["client"])
        self.utility.StartService.assert_not_called()

    def test_continuity_is_read_again_after_the_stop_and_before_the_writes(self):
        before = self.files()
        self.revoke.side_effect = lambda: self.put(self.new, {"tsar": self.rows["tsar"]})
        with self.assertRaisesRegex(policy.Refused, "services stay stopped"), patch.object(admin, "write") as write:
            self.run_move()
        write.assert_not_called()
        self.assertUntouched(before)

    def test_a_failure_on_the_second_file_names_the_completed_side_and_starts_nothing(self):
        real, calls = admin.write, []

        def flaky(path, body):
            calls.append(path.parent.name)
            if len(calls) == 2:
                raise OSError("SENTINEL")
            real(path, body)
        with patch.object(admin, "write", side_effect=flaky):
            with self.assertRaises(policy.Refused) as caught:
                self.run_move()
        message = str(caught.exception)
        self.assertIn("not written to the client config", message)
        self.assertIn("written to: broker", message)
        self.assertIn("services stay stopped", message)
        self.assertNotIn("SENTINEL", message)
        self.assertEqual(self.disk("broker")["registry"], str(self.new))
        self.assertEqual(self.disk("client")["registry"], str(self.old))
        self.utility.StartService.assert_not_called()

    def test_a_failed_readback_starts_nothing(self):
        with patch.object(admin, "write"):
            with self.assertRaisesRegex(policy.Refused, "readback.*written to: broker, client; services stay stopped"):
                self.run_move()
        self.utility.StartService.assert_not_called()

    def test_an_exception_out_of_the_readback_gives_the_recovery_receipt_not_a_generic_or_false_one(self):
        def raising_after(real, calls_allowed):
            calls = []

            def wrapper(*args):
                calls.append(1)
                if len(calls) > calls_allowed:
                    raise RuntimeError("SENTINEL")
                return real(*args)
            return wrapper
        # move_registry reads each config twice and checks continuity twice before the writes; the next call is the readback's.
        for label, holder, target, allowed in (("config load", policy, "load", 4), ("continuity", admin, "_carried", 2)):
            with self.subTest(case=label):
                for kind, path in self.paths.items():
                    path.write_text(json.dumps(self.cfgs[kind]), encoding="utf-8")
                self.events.clear()
                with patch.object(holder, target, side_effect=raising_after(getattr(holder, target), allowed)):
                    with self.assertRaises(policy.Refused) as caught:
                        self.run_move()
                message = str(caught.exception)
                self.assertIn("written to: broker, client; services stay stopped", message)
                self.assertNotIn("nothing written", message)
                self.assertNotIn("SENTINEL", message)
                self.assertEqual(self.disk("broker")["registry"], str(self.new))
                self.assertEqual(self.disk("client")["registry"], str(self.new))
                self.assertNotIn("start TSaRPushBroker", self.events)
        self.utility.StartService.assert_not_called()

    def test_a_service_that_does_not_reach_running_is_named(self):
        self.utility.WaitForServiceStatus.side_effect = [OSError("SENTINEL"), None]
        with self.assertRaises(policy.Refused) as caught:
            self.run_move()
        self.assertIn("did not reach RUNNING: TSaRPushBroker; both configs already name --to", str(caught.exception))
        self.assertNotIn("SENTINEL", str(caught.exception))
        self.assertEqual(self.disk("client")["registry"], str(self.new))
        self.assertEqual(self.utility.StartService.call_count, 2, "the other service is still started")

    def test_cli_maps_move_registry(self):
        argv = ["admin", "move-registry", "--from", "C:\\old.json", "--to", "C:\\new.json"]
        with patch.object(sys, "argv", argv), patch.object(admin, "move_registry") as command:
            admin.main()
        self.assertEqual(command.call_args.kwargs, {"from_registry": "C:\\old.json", "to_registry": "C:\\new.json"})


class SetRoomUser(unittest.TestCase):
    """D21: the client pipe admits one account's SID; set-room-user replaces only that field, offline."""
    OLD, NEW = "S-1-5-21-1", "S-1-5-21-2"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.root = pathlib.Path(self.tmp.name)
        self.path = self.root / "client" / "config.json"
        self.path.parent.mkdir()
        self.cfg = {"client_id": "machine_client", "credential": "c" * 64, "room_user_sid": self.OLD, "registry": "C:\\r.json"}
        self.path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.events = []
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        self.sid = patch.object(admin.ipc, "sid", side_effect=lambda account: self.events.append("sid") or self.NEW).start()
        patch.object(admin, "_stopped", side_effect=lambda: self.events.append("stopped")).start()
        self.guard = patch.object(admin, "_protected_targets", side_effect=lambda *a: self.events.append("guard")).start()
        self.out = io.StringIO()

    def run_set(self):
        with contextlib.redirect_stdout(self.out):
            admin.set_room_user("someone")

    def disk(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_it_replaces_only_room_user_sid_after_resolving_the_account_and_the_checks(self):
        self.run_set()
        self.assertEqual(self.disk(), {**self.cfg, "room_user_sid": self.NEW})
        self.assertEqual(self.events, ["sid", "stopped", "guard"])
        self.assertEqual(self.guard.call_args.args[0][0][1], "NT SERVICE\\TSaRPushClient")
        self.assertFalse(self.path.with_suffix(".new").exists())
        self.assertIn("Room user set", self.out.getvalue())
        self.assertNotIn("c" * 64, self.out.getvalue())

    def test_an_equal_sid_is_unchanged_and_writes_nothing(self):
        self.sid.side_effect = lambda account: self.OLD
        before = self.path.read_bytes()
        with patch.object(admin, "write") as write:
            self.run_set()
        write.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIn("Room user unchanged", self.out.getvalue())

    def test_an_unknown_account_a_running_service_or_a_bad_target_stops_before_any_write(self):
        before = self.path.read_bytes()
        with patch.object(admin, "write") as write:
            self.sid.side_effect = OSError("SENTINEL")
            with self.assertRaisesRegex(policy.Refused, "room user account unavailable") as caught:
                self.run_set()
            self.assertNotIn("SENTINEL", str(caught.exception))
            self.sid.side_effect = lambda account: self.NEW
            admin._stopped.side_effect = policy.Refused("TSaRPushBroker is not stopped; run revoke and confirm both stopped first")
            with self.assertRaisesRegex(policy.Refused, "not stopped"):
                self.run_set()
            admin._stopped.side_effect = None
            self.guard.side_effect = policy.Refused("protected enrollment target unavailable; explicit operator recovery required")
            with self.assertRaisesRegex(policy.Refused, "protected enrollment"):
                self.run_set()
            self.guard.side_effect = None
            for body in ({"client_id": "m"}, {"room_user_sid": ""}, {"room_user_sid": 5}):
                self.path.write_text(json.dumps(body), encoding="utf-8")
                with self.assertRaisesRegex(policy.Refused, "no room_user_sid"):
                    self.run_set()
        write.assert_not_called()
        self.path.write_bytes(before)

    def test_a_failed_write_names_the_recovery_without_its_message_and_the_reread_must_show_only_the_change(self):
        with patch.object(admin, "write", side_effect=OSError("SENTINEL")):
            with self.assertRaises(policy.Refused) as caught:
                self.run_set()
        message = str(caught.exception)
        self.assertIn("services stay stopped", message)
        self.assertIn("if client\\config.new remains, explicit operator recovery is required", message)
        self.assertNotIn("SENTINEL", message)
        self.assertEqual(self.disk(), self.cfg)
        with patch.object(admin, "write"):
            with self.assertRaisesRegex(policy.Refused, "re-read does not show only the new room_user_sid"):
                self.run_set()

    def test_cli_maps_both_commands(self):
        for argv, name, kwargs in ((["admin", "set-room-user", "--room-user", "someone"], "set_room_user", {"room_user": "someone"}),
                                   (["admin", "inventory", "--commit", COMMIT, "--room-user", "someone"], "inventory",
                                    {"commit": COMMIT, "room_user": "someone"})):
            with self.subTest(argv=argv[1]), patch.object(sys, "argv", argv), patch.object(admin, name) as command:
                admin.main()
            self.assertEqual(command.call_args.kwargs, kwargs)


class EnrollBranches(unittest.TestCase):
    """G13 2b: `refs` replaces one room's extra branches in the broker config, offline, and touches nothing else."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(admin, "WINDOWS", True).start()
        self.root = pathlib.Path(self.tmp.name)
        registry = self.root / "rooms.json"
        registry.write_text(json.dumps({"version": 1, "rooms": {"r1": {"id": "r1", "project_dir": "C:\\work\\a"}}}), encoding="utf-8")
        self.path = self.root / "broker" / "config.json"
        self.path.parent.mkdir()
        self.cfg = {"registry": str(registry), "telegram": {"token": "t" * 40}, "accounts": {}}
        self.path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.events = []
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        patch.object(admin, "_stopped", side_effect=lambda: self.events.append("stopped")).start()
        self.guard = patch.object(admin, "_protected_targets", side_effect=lambda *a: self.events.append("guard")).start()
        self.out = io.StringIO()

    def run_refs(self, room="r1", ref=("refs/heads/osprey",), clear=False):
        with contextlib.redirect_stdout(self.out):
            admin.refs(room, list(ref), clear)

    def disk(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_it_sets_sorted_branches_and_changes_nothing_else(self):
        self.run_refs(ref=("refs/heads/osprey", "refs/heads/backup"))
        self.assertEqual(self.disk(), {**self.cfg, "refs": {"r1": ["refs/heads/backup", "refs/heads/osprey"]}})
        self.assertEqual(self.events, ["stopped", "guard"])
        self.assertEqual(self.guard.call_args.args[0][0][1], "NT SERVICE\\TSaRPushBroker")
        self.assertFalse(self.path.with_suffix(".new").exists())
        self.assertNotIn("t" * 40, self.out.getvalue())

    def test_a_second_run_replaces_that_rooms_set_and_clear_removes_it(self):
        self.run_refs()
        self.run_refs(ref=("refs/heads/other",))
        self.assertEqual(self.disk()["refs"], {"r1": ["refs/heads/other"]})
        self.run_refs(ref=(), clear=True)
        self.assertEqual(self.disk()["refs"], {})

    def test_bad_input_stops_before_any_write(self):
        before = self.path.read_bytes()
        with patch.object(admin, "write") as write:
            for kwargs in ({"ref": (policy.MAIN,)}, {"ref": ("refs/tags/v1",)}, {"ref": ("+refs/heads/a",)}, {"ref": ("refs/heads/a",) * 2},
                           {"ref": ()}, {"ref": ("refs/heads/a",), "clear": True}, {"room": "nobody"}, {"room": "bad room"}):
                with self.subTest(kwargs=kwargs), self.assertRaises(policy.Refused):
                    self.run_refs(**kwargs)
            admin._stopped.side_effect = policy.Refused("TSaRPushBroker is not stopped; run revoke and confirm both stopped first")
            with self.assertRaisesRegex(policy.Refused, "not stopped"):
                self.run_refs()
            admin._stopped.side_effect = None
            self.guard.side_effect = policy.Refused("protected enrollment target unavailable; explicit operator recovery required")
            with self.assertRaisesRegex(policy.Refused, "protected enrollment"):
                self.run_refs()
            self.guard.side_effect = None
            self.path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(policy.Refused, "broker config malformed"):
                self.run_refs()
        write.assert_not_called()
        self.path.write_bytes(before)

    def test_a_malformed_existing_table_is_refused_by_name_and_never_coerced_even_by_clear(self):
        for table in ([], False, "x", 5, [["r1", ["refs/heads/a"]]], {"r1": []}, {"r1": [{}]}, {"r1": [policy.MAIN]}):
            with self.subTest(table=table):
                self.path.write_text(json.dumps({**self.cfg, "refs": table}), encoding="utf-8")
                before = self.path.read_bytes()
                for kwargs in ({}, {"ref": (), "clear": True}):
                    with patch.object(admin, "write") as write, self.assertRaisesRegex(policy.Refused, "refs table malformed; nothing written"):
                        self.run_refs(**kwargs)
                    write.assert_not_called()
                self.assertEqual(self.path.read_bytes(), before)

    def test_a_missing_or_empty_table_is_the_valid_starting_point(self):
        self.path.write_text(json.dumps({**self.cfg, "refs": {}}), encoding="utf-8")
        self.run_refs()
        self.assertEqual(self.disk()["refs"], {"r1": ["refs/heads/osprey"]})

    def test_a_failed_write_names_the_recovery_and_a_wrong_reread_is_refused(self):
        with patch.object(admin, "write", side_effect=OSError("SENTINEL")):
            with self.assertRaises(policy.Refused) as caught:
                self.run_refs()
        self.assertIn("services stay stopped", str(caught.exception))
        self.assertNotIn("SENTINEL", str(caught.exception))
        self.assertEqual(self.disk(), self.cfg)
        with patch.object(admin, "write"):
            with self.assertRaisesRegex(policy.Refused, "re-read does not show only the new refs"):
                self.run_refs()

    def test_cli_maps_the_command(self):
        for argv, kwargs in ((["admin", "refs", "--room-id", "r1", "--ref", "refs/heads/a", "--ref", "refs/heads/b"],
                              {"room_id": "r1", "ref": ["refs/heads/a", "refs/heads/b"], "clear": False}),
                             (["admin", "refs", "--room-id", "r1", "--clear"], {"room_id": "r1", "ref": [], "clear": True})):
            with self.subTest(argv=argv), patch.object(sys, "argv", argv), patch.object(admin, "refs") as command:
                admin.main()
            self.assertEqual(command.call_args.kwargs, kwargs)


class PosixServiceInstall(unittest.TestCase):
    """The macOS install and lifecycle: two launchd agents, a private runtime tree, launchctl injected."""

    class Done:
        def __init__(self, returncode=0, stdout="", stderr=""):
            self.returncode, self.stdout, self.stderr = returncode, stdout, stderr

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.root = self.dir / "TSaRPush"
        self.runtime = self.root / "app"
        self.app = self.dir / "Application Support" / "TSaR"
        self.git, self.ssh = self.dir / "git", self.dir / "ssh"
        self.git.touch()
        self.ssh.touch()
        self.registry = self.dir / "rooms.json"
        self.registry.write_text(json.dumps({"version": 1, "rooms": {
            "r1": {"id": "r1", "project_dir": str(self.dir)}}}), encoding="utf-8")
        self.loaded = {}
        self.calls = []
        self.addCleanup(patch.stopall)
        patch.object(admin, "elevated").start()
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "RUN", side_effect=self.launchctl).start()
        patch.object(admin.keychain, "available", return_value=True).start()
        self.put = patch.object(admin.keychain, "put").start()
        from room import launchd
        self.launchd = launchd
        patch.object(launchd, "home", return_value=self.app).start()
        patch.object(launchd, "plist_path", side_effect=lambda agent: self.dir / (agent.label + ".plist")).start()
        self.out = io.StringIO()
        output = contextlib.redirect_stdout(self.out)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def launchctl(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[1] == "print":
            label = argv[2].rsplit("/", 1)[-1]
            return self.Done(0 if self.loaded.get(label) else 113, stderr="could not find service")
        label = argv[-1].rsplit("/", 1)[-1]
        if argv[1] == "bootstrap":
            label = pathlib.Path(argv[-1]).stem
            self.loaded[label] = True
        elif argv[1] == "kickstart":
            self.loaded[label] = True
        elif argv[1] == "bootout":
            self.loaded[label] = False
        return self.Done(0)

    def install(self):
        admin.install(str(self.runtime), str(self.git), str(self.ssh), str(os.getuid()), str(self.registry))

    def test_install_writes_a_private_tree_both_configs_and_loads_two_agents(self):
        self.install()
        for label in ("com.tsar.push-broker", "com.tsar.push-client"):
            plist = self.dir / (label + ".plist")
            self.assertTrue(plist.exists())
            data = plistlib.loads(plist.read_bytes())
            self.assertEqual(data["Label"], label)
            self.assertEqual(data["EnvironmentVariables"]["TSAR_PUSH_ROOT"], str(self.root))
            self.assertTrue(self.loaded[label])
        broker = json.loads((self.root / "broker" / "config.json").read_text(encoding="utf-8"))
        client = json.loads((self.root / "client" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(client["room_user_sid"], str(os.getuid()))
        self.assertEqual(broker["registry"], str(self.registry))
        self.assertEqual(broker["clients"]["machine_client"]["credential"], client["credential"])
        self.assertEqual(client["credential"], admin.keychain.reference("client.machine_client"))
        self.assertEqual(self.put.call_args.args[:2], ("com.tsar.pushbroker", "client.machine_client"))
        self.assertNotIn(self.put.call_args.args[2], json.dumps(broker) + json.dumps(client))
        self.assertEqual(stat.S_IMODE((self.root / "client" / "config.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertTrue((self.runtime / "pushbroker" / "service.py").exists())

    def test_start_stop_status_and_uninstall_use_the_agents_labels(self):
        self.install()
        rows = admin.status()
        self.assertEqual(set(rows), {"com.tsar.push-broker", "com.tsar.push-client"})
        self.assertTrue(all(row["loaded"] for row in rows.values()))
        admin.stop()
        self.assertFalse(any(self.loaded.values()))
        admin.start()
        self.assertTrue(all(self.loaded.values()))
        admin.uninstall()
        for label in ("com.tsar.push-broker", "com.tsar.push-client"):
            self.assertFalse((self.dir / (label + ".plist")).exists())

    def test_a_room_user_that_is_not_the_logged_in_user_refuses_before_any_write(self):
        other = 1 if os.getuid() != 1 else 2
        with self.assertRaisesRegex(policy.Refused, "logged-in user"):
            admin.install(str(self.runtime), str(self.git), str(self.ssh), str(other), str(self.registry))
        self.assertFalse(self.root.exists())

    def test_inventory_reports_the_agents_and_asks_update_in_report_mode(self):
        self.install()
        with patch.object(admin, "update") as update:
            admin.inventory("c" * 40)
        update.assert_called_once_with("c" * 40)
        text = self.out.getvalue()
        self.assertIn("com.tsar.push-broker: loaded", text)
        self.assertIn("Registrations match the installed shape.", text)

    def test_stopped_names_a_loaded_agent(self):
        self.loaded["com.tsar.push-client"] = True
        with self.assertRaisesRegex(policy.Refused, "com.tsar.push-client is not stopped"):
            admin._stopped()


class PosixAccount(unittest.TestCase):
    """The macOS account path: file ownership and mode stand in for the Windows DACL handles."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.root = self.dir / "TSaRPush"
        self.broker = self.root / "broker"
        self.broker.mkdir(parents=True)
        os.chmod(self.root, 0o700)
        os.chmod(self.broker, 0o700)
        self.config = self.broker / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        os.chmod(self.config, 0o600)
        self.key = self.broker / "acct.key"
        self.pin = self.dir / "pin"
        self.pin.write_text("github.com ssh-ed25519 fixture\n", encoding="ascii")
        self.ssh = self.dir / "ssh"
        self.cfg = {"ssh": str(self.ssh), "accounts": {}}
        self.published = []
        self.addCleanup(patch.stopall)
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        patch.object(ipc, "sid", return_value=str(os.getuid())).start()
        patch.object(policy, "load", return_value=self.cfg).start()
        patch("pushbroker.git.run", side_effect=self.keygen).start()
        patch.object(admin, "write", side_effect=lambda path, body: self.published.append((path, body))).start()

    def keygen(self, argv, **kwargs):
        descriptor = os.open(self.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)

    def test_it_generates_and_publishes_a_private_key_row(self):
        admin.account("acct", "Acme-Org", str(self.pin))
        self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
        self.assertEqual(self.published, [(self.config, {**self.cfg, "accounts": {
            "acct": {"owner": "acme-org", "key": str(self.key)}}})])

    def test_a_loose_linked_or_hardlinked_key_refuses(self):
        for fault in ("loose", "symlink", "hardlink"):
            with self.subTest(fault=fault):
                for path in (self.key, self.broker / "other.key"):
                    if path.exists() or path.is_symlink():
                        path.unlink()
                if fault == "loose":
                    self.key.touch()
                    os.chmod(self.key, 0o644)
                elif fault == "symlink":
                    (self.broker / "real").touch()
                    os.chmod(self.broker / "real", 0o600)
                    self.key.symlink_to(self.broker / "real")
                else:
                    self.key.touch()
                    os.chmod(self.key, 0o600)
                    os.link(self.key, self.broker / "other.key")
                with self.assertRaisesRegex(policy.Refused, "fresh account key protection unavailable"):
                    with admin._protect_key(self.key, str(os.getuid())):
                        self.fail("unsafe key admitted")

    def test_a_broker_directory_others_can_write_refuses(self):
        os.chmod(self.broker, 0o777)
        with self.assertRaisesRegex(policy.Refused, "account directory unavailable"):
            with admin._account_parent(self.broker, str(os.getuid())):
                self.fail("writable parent admitted")

    def test_plain_key_accepts_only_a_private_single_link(self):
        self.key.touch()
        os.chmod(self.key, 0o600)
        admin._plain_key(self.key, str(os.getuid()))
        os.chmod(self.key, 0o640)
        with self.assertRaisesRegex(policy.Refused, "not the plain protected broker file"):
            admin._plain_key(self.key, str(os.getuid()))
        os.chmod(self.key, 0o600)
        with self.assertRaisesRegex(policy.Refused, "not the plain protected broker file"):
            admin._plain_key(self.broker, str(os.getuid()))


class PosixUpdate(unittest.TestCase):
    """The macOS update: a private app tree swapped by rename, with the launchd plist shape checked."""

    COMMIT = "c" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.root = self.dir / "TSaRPush"
        for kind in ("broker", "client", "app"):
            (self.root / kind).mkdir(parents=True)
            os.chmod(self.root / kind, 0o700)
        os.chmod(self.root, 0o700)
        self.git, self.ssh = self.dir / "git", self.dir / "ssh"
        for executable in (self.git, self.ssh):
            executable.write_text("")
            os.chmod(executable, 0o700)
        self.registry = self.dir / "rooms.json"
        self.registry.write_text(json.dumps({"version": 1, "rooms": {}}), encoding="utf-8")
        for kind in ("broker", "client"):
            path = self.root / kind / "config.json"
            path.write_text(json.dumps({"git": str(self.git), "ssh": str(self.ssh),
                                        "registry": str(self.registry)}), encoding="utf-8")
            os.chmod(path, 0o600)
        self.source = {"__init__.py": b"init", "service.py": b"one"}
        self.write_app(self.root / "app", self.source)
        self.addCleanup(patch.stopall)
        patch.object(service, "ROOT", self.root).start()
        patch.object(admin, "elevated").start()
        patch.object(admin, "_source", return_value=self.source).start()
        self.stopped = patch.object(admin, "_stopped").start()
        self.registrations_patch = patch.object(admin, "_registrations", return_value={
            "com.tsar.push-broker": ("l", ("p",)), "com.tsar.push-client": ("l", ("p",))})
        self.registrations = self.registrations_patch.start()
        self.out = io.StringIO()
        context = contextlib.redirect_stdout(self.out)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def write_app(self, app, files):
        runtime = app / "pushbroker"
        runtime.mkdir(parents=True, exist_ok=True)
        os.chmod(app, 0o700)
        os.chmod(runtime, 0o700)
        for name, data in files.items():
            path = runtime / name
            path.write_bytes(data)
            os.chmod(path, 0o600)

    def test_a_matching_tree_is_validated_and_writes_nothing(self):
        admin.update(self.COMMIT)
        self.assertIn("nothing written", self.out.getvalue())
        self.assertFalse((self.root / "app.new").exists())
        self.assertFalse((self.root / "app.old").exists())

    def test_a_changed_tree_reports_before_writing(self):
        self.source["service.py"] = b"two"
        admin.update(self.COMMIT)
        self.assertIn("Would replace the app tree", self.out.getvalue())
        self.assertEqual((self.root / "app" / "pushbroker" / "service.py").read_bytes(), b"one")
        self.assertFalse((self.root / "app.new").exists())

    def test_apply_publishes_the_new_tree_and_keeps_the_prior_one(self):
        self.source["service.py"] = b"two"
        admin.update(self.COMMIT, apply=True)
        self.stopped.assert_called()
        self.assertEqual((self.root / "app" / "pushbroker" / "service.py").read_bytes(), b"two")
        self.assertEqual((self.root / "app.old" / "pushbroker" / "service.py").read_bytes(), b"one")
        self.assertEqual(stat.S_IMODE((self.root / "app" / "pushbroker" / "service.py").stat().st_mode), 0o600)

    def test_a_group_writable_installed_file_refuses(self):
        os.chmod(self.root / "app" / "pushbroker" / "service.py", 0o666)
        with self.assertRaisesRegex(policy.Refused, "not private"):
            admin.update(self.COMMIT)

    def test_the_posix_registration_refuses_a_missing_plist(self):
        self.registrations_patch.stop()
        launchd = admin._launchd()
        with patch.object(launchd, "plist_path", return_value=self.dir / "none.plist"):
            with self.assertRaisesRegex(policy.Refused, "not installed"):
                admin._registrations()


if __name__ == "__main__":
    unittest.main()
