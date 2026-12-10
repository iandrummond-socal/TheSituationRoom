"""P21-1 T1 step 3 (contract §4): the switchboard's credential store reads, verifies, issues and revokes, and it fails closed."""
import importlib
import io
import json
import os
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from room import credential_watch, switchboard, switchboard_creds as creds, switchboard_creds_cli as cli
from room.tests.switchboard_flags import FLAGS_OFF

MACHINE = "m" * 40
ALPHA = "a" * 40
BETA = "b" * 40


class StoreRead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.registered = {"alpha", "beta"}
        self.store = creds.Store(self.root, registered=lambda: self.registered)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="ascii")

    def test_nothing_is_issued_from_an_empty_or_missing_folder(self):
        for store in (self.store, creds.Store(self.root / "absent")):
            self.assertEqual((store.issued(), store.room(ALPHA)), (False, None))

    def test_a_leftover_machine_token_file_is_never_read_and_authenticates_nothing(self):
        self.put("machine.token", MACHINE + "\n")
        self.put("room/alpha.token", ALPHA)
        self.assertTrue(self.store.issued())
        self.assertEqual((self.store.room(ALPHA), self.store.room(MACHINE)), ("alpha", None))
        (self.root / "room" / "alpha.token").unlink()
        self.assertEqual((self.store.issued(), self.store.room(MACHINE)), (False, None))      # the leftover file alone issues nothing
        self.assertEqual((self.root / "machine.token").read_text(encoding="ascii"), MACHINE + "\n")      # and is left exactly as found

    def test_each_room_token_names_its_own_room(self):
        self.put("room/alpha.token", ALPHA)
        self.put("room/beta.token", BETA)
        self.assertEqual((self.store.room(ALPHA), self.store.room(BETA), self.store.room("c" * 40)), ("alpha", "beta", None))

    def test_a_short_empty_or_odd_file_is_not_issued(self):
        self.put("room/alpha.token", "")
        self.put("room/Bad-Name.token", ALPHA)                     # not a room id
        self.put("room/beta.token", "b" * 20)
        self.assertEqual((self.store.issued(), self.store.room(ALPHA)), (False, None))
        (self.root / "room" / "alpha.token").write_bytes(b"\xff" * 40)    # not ASCII
        self.assertFalse(self.store.issued())

    def test_a_token_is_read_on_every_check_so_a_later_issue_needs_no_restart(self):
        self.assertIsNone(self.store.room(ALPHA))
        self.put("room/alpha.token", ALPHA)
        self.assertEqual(self.store.room(ALPHA), "alpha")

    def test_two_room_files_with_one_token_refuse_for_both_rooms(self):
        self.put("room/alpha.token", ALPHA)
        self.put("room/beta.token", ALPHA)
        self.assertIsNone(self.store.room(ALPHA))
        self.put("room/beta.token", BETA)
        self.assertEqual(self.store.room(ALPHA), "alpha")

    def test_a_token_file_of_a_room_not_in_the_registry_does_not_authenticate(self):
        self.put("room/gone.token", "g" * 40)
        self.assertIsNone(self.store.room("g" * 40))
        self.registered.add("gone")
        self.assertEqual(self.store.room("g" * 40), "gone")
        self.registered.discard("gone")                           # unregistered while its file still exists
        self.assertIsNone(self.store.room("g" * 40))

    def test_an_unreadable_registry_fails_closed(self):
        def broken():
            raise OSError("registry will not read")
        self.put("room/alpha.token", ALPHA)
        self.assertIsNone(creds.Store(self.root, registered=broken).room(ALPHA))

    def test_the_real_registry_is_read_fresh_on_every_check(self):
        self.put("room/alpha.token", ALPHA)
        real = creds.Store(self.root)
        with patch.object(creds.registry, "load", return_value={"alpha": {}}):
            self.assertEqual(real.room(ALPHA), "alpha")
        with patch.object(creds.registry, "load", return_value={}):
            self.assertIsNone(real.room(ALPHA))
        with patch.object(creds.registry, "load", side_effect=creds.registry.RegistryError("missing")):
            self.assertIsNone(real.room(ALPHA))

    def test_the_default_folder_is_the_fenced_one(self):
        from room import resolve
        self.assertEqual(creds.Store().root, resolve.switchboard_secret_dir())
        self.assertIn(resolve.real(str(resolve.switchboard_secret_dir())), resolve.secret_roots())


class IssueAndRevoke(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "secret"
        self.homes = {"alpha": pathlib.Path(tmp.name) / "homes" / "alpha", "beta": pathlib.Path(tmp.name) / "homes" / "beta"}
        self.registered = {"alpha", "beta"}
        self.store = creds.Store(self.root, registered=lambda: self.registered, homes=lambda room_id: str(self.homes[room_id]))

    def copy(self, room_id):
        return self.homes[room_id].joinpath(*creds.ROOM_COPY)

    def verifier(self, room_id):
        return self.root / creds.ROOM_DIR / (room_id + creds.SUFFIX)

    def token(self, room_id):
        return self.copy(room_id).read_text(encoding="ascii")

    def nothing_for(self, room_id):
        self.assertFalse(self.copy(room_id).exists())
        self.assertFalse(self.verifier(room_id).exists())

    def test_an_issued_room_token_is_in_both_places_returned_nowhere_and_verifies(self):
        self.assertIsNone(self.store.issue_room("alpha"))
        self.assertIsNone(self.store.issue_room("beta"))
        alpha, beta = self.token("alpha"), self.token("beta")
        self.assertEqual(alpha, self.verifier("alpha").read_text(encoding="ascii"))
        self.assertEqual(len({alpha, beta}), 2)
        self.assertTrue(all(len(token) >= creds.MIN_LEN for token in (alpha, beta)))
        self.assertEqual((self.store.room(alpha), self.store.room(beta)), ("alpha", "beta"))

    def test_the_rooms_copy_is_written_before_the_verifier(self):
        order = []
        real = creds.Store._write_new
        with patch.object(creds.Store, "_write_new", side_effect=lambda path, token: (order.append(path), real(path, token))[1]):
            self.store.issue_room("alpha")
        self.assertEqual(order, [self.copy("alpha"), self.verifier("alpha")])

    def test_a_failed_verifier_write_removes_the_rooms_copy_and_leaves_nothing(self):
        real, calls = creds.Store._write_new, []

        def second_fails(path, token):
            calls.append(path)
            if len(calls) == 2:
                raise PermissionError(13, "denied", str(path))
            real(path, token)
        with patch.object(creds.Store, "_write_new", side_effect=second_fails):
            with self.assertRaises(creds.CredentialError) as raised:
                self.store.issue_room("alpha")
        self.assertIn("switchboard's verifier", str(raised.exception))
        self.assertIn("PermissionError", str(raised.exception))
        self.nothing_for("alpha")

    def test_a_cleanup_that_fails_is_named_and_carries_no_path(self):
        real, calls = creds.Store._write_new, []

        def second_fails(path, token):
            calls.append(path)
            if len(calls) == 2:
                raise PermissionError(13, "denied", str(path))
            real(path, token)
        with patch.object(creds.Store, "_write_new", side_effect=second_fails), \
             patch.object(pathlib.Path, "unlink", side_effect=PermissionError(13, "locked", str(self.copy("alpha")))):
            with self.assertRaises(creds.CredentialError) as raised:
                self.store.issue_room("alpha")
        text = str(raised.exception)
        self.assertIn("switchboard's verifier", text)
        self.assertIn("left behind", text)
        self.assertNotIn(str(self.homes["alpha"]), text)
        self.assertNotIn(str(self.root), text)
        self.assertFalse(self.verifier("alpha").exists())

    def test_a_failed_copy_write_never_creates_the_verifier(self):
        with patch.object(pathlib.Path, "mkdir", side_effect=PermissionError(13, "denied", str(self.homes["alpha"]))):
            with self.assertRaises(creds.CredentialError) as raised:
                self.store.issue_room("alpha")
        self.assertIn("room's copy", str(raised.exception))
        self.assertIn("PermissionError", str(raised.exception))
        self.assertNotIn(str(self.root), str(raised.exception))
        self.assertNotIn(str(self.homes["alpha"]), str(raised.exception))
        self.nothing_for("alpha")

    def test_a_partial_write_is_removed_by_the_attempt_that_made_it(self):
        with patch.object(creds.os, "fsync", side_effect=OSError(5, "io", "x")):
            with self.assertRaises(creds.CredentialError):
                self.store.issue_room("alpha")
        self.nothing_for("alpha")

    def test_either_destination_occupied_refuses_and_touches_nothing(self):
        for occupied, other in (("copy", "verifier"), ("verifier", "copy")):
            with self.subTest(occupied=occupied):
                held = getattr(self, occupied)("alpha")
                held.parent.mkdir(parents=True, exist_ok=True)
                held.write_text("keep" * 10, encoding="ascii")
                with self.assertRaisesRegex(creds.CredentialError, "already has"):
                    self.store.issue_room("alpha")
                self.assertEqual(held.read_text(encoding="ascii"), "keep" * 10)
                self.assertFalse(getattr(self, other)("alpha").exists())
                held.unlink()

    def test_issue_never_overwrites_an_existing_file(self):
        self.store.issue_room("alpha")
        stale = self.token("alpha")
        with self.assertRaisesRegex(creds.CredentialError, "already has"):
            self.store.issue_room("alpha")
        self.assertEqual((self.store.room(stale), self.token("alpha")), ("alpha", stale))

    def test_issue_room_refuses_an_unregistered_bad_or_unreadable_registry(self):
        for bad in ("gone", "Bad-Name", "../x", "", None):
            with self.assertRaises(creds.CredentialError):
                self.store.issue_room(bad)
        def broken():
            raise OSError("no registry")
        with self.assertRaisesRegex(creds.CredentialError, "registry will not read"):
            creds.Store(self.root, registered=broken, homes=lambda room_id: str(self.homes[room_id])).issue_room("alpha")
        self.assertFalse((self.root / "room").exists())
        self.assertFalse(self.homes["alpha"].exists())

    def test_an_unresolvable_or_relative_home_is_refused_before_anything_is_written(self):
        def no_row(room_id):
            raise creds.registry.RegistryError("no row")
        for homes in (no_row, lambda room_id: "relative/home", lambda room_id: None):
            with self.subTest(homes=homes):
                with self.assertRaises(creds.CredentialError) as raised:
                    creds.Store(self.root, registered=lambda: {"alpha"}, homes=homes).issue_room("alpha")
                self.assertIn("home", str(raised.exception))
                self.assertFalse(self.verifier("alpha").exists())

    def test_a_colliding_token_is_refused_and_writes_nothing(self):
        self.store.issue_room("alpha")
        taken = self.token("alpha")
        with patch.object(creds.secrets, "token_urlsafe", return_value=taken):
            with self.assertRaisesRegex(creds.CredentialError, "collided"):
                self.store.issue_room("beta")
        self.nothing_for("beta")

    def test_a_filesystem_failure_on_a_credential_file_is_a_named_error_without_the_path(self):
        with patch("builtins.open", side_effect=OSError(28, "no space", str(self.root / "room" / "beta.token"))):
            with self.assertRaises(creds.CredentialError) as raised:
                self.store.issue_room("beta")
        self.assertNotIn(str(self.root), str(raised.exception))
        self.nothing_for("beta")

    def test_errors_never_carry_a_token_or_a_path(self):
        self.store.issue_room("alpha")
        with self.assertRaises(creds.CredentialError) as raised:
            self.store.issue_room("alpha")
        self.assertNotIn(self.token("alpha"), str(raised.exception))
        self.assertNotIn(str(self.root), str(raised.exception))
        self.assertNotIn(str(self.homes["alpha"]), str(raised.exception))

    def test_revoke_removes_both_copies_of_exactly_that_room_and_absent_is_absent(self):
        self.store.issue_room("alpha")
        self.store.issue_room("beta")
        alpha, beta = self.token("alpha"), self.token("beta")
        self.assertEqual(self.store.revoke_room("alpha"), "revoked")
        self.nothing_for("alpha")
        self.assertEqual((self.store.room(alpha), self.store.room(beta)), (None, "beta"))
        self.assertTrue(self.copy("beta").exists())
        self.assertEqual(self.store.revoke_room("alpha"), "absent")
        self.assertEqual(self.store.revoke_room("alpha", str(self.homes["alpha"])), "absent")

    def test_revoke_takes_the_removed_rows_home_when_the_registry_no_longer_has_it(self):
        self.store.issue_room("alpha")
        copy, verifier = self.copy("alpha"), self.verifier("alpha")
        home = self.homes.pop("alpha")                            # the registry row is gone: homes() can no longer answer
        self.assertEqual(self.store.revoke_room("alpha", str(home)), "revoked")
        self.assertFalse(copy.exists() or verifier.exists())

    def test_revoke_without_a_resolvable_home_deletes_the_verifier_and_names_the_copy_it_missed(self):
        self.store.issue_room("alpha")
        copy = self.copy("alpha")
        del self.homes["alpha"]
        with self.assertRaisesRegex(creds.CredentialError, "room's copy was not located"):
            self.store.revoke_room("alpha")
        self.assertFalse(self.verifier("alpha").exists())
        self.assertTrue(copy.exists())

    def test_revoke_refuses_a_path_shaped_id_and_names_failed_deletes_without_the_path(self):
        victim = self.root / "machine.token"
        victim.parent.mkdir(parents=True)
        victim.write_text("m" * 40, encoding="ascii")
        for bad in ("../machine", "..\\machine", "a/b", "A", "", None):
            with self.assertRaises(creds.CredentialError):
                self.store.revoke_room(bad)
        self.assertTrue(victim.exists())
        self.store.issue_room("alpha")
        with patch.object(pathlib.Path, "unlink", side_effect=PermissionError("locked")):
            with self.assertRaises(creds.CredentialError) as raised:
                self.store.revoke_room("alpha")
        text = str(raised.exception)
        self.assertIn("alpha", text)
        self.assertIn("switchboard's verifier", text)           # both deletes were tried, both named
        self.assertIn("room's copy", text)
        self.assertIn("PermissionError", text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn(str(self.homes["alpha"]), text)

    def test_a_registered_room_whose_delete_failed_still_cannot_authenticate_once_unregistered(self):
        self.store.issue_room("alpha")
        token = self.token("alpha")
        self.registered.discard("alpha")
        self.assertIsNone(self.store.room(token))
        self.assertTrue(self.verifier("alpha").exists())          # the stale file survives; membership closes it

    # role 3 (contract §4): the switchboard's delivery token and the room's local verifier

    def verifier3(self, room_id):
        return self.homes[room_id].joinpath(*creds.DELIVER_COPY)

    def sender3(self, room_id):
        return self.root / creds.DELIVER_DIR / (room_id + creds.SUFFIX)

    def test_issue_deliver_writes_the_rooms_verifier_first_returns_nothing_and_is_a_distinct_token(self):
        self.store.issue_room("alpha")
        order = []
        real = creds.Store._write_new
        with patch.object(creds.Store, "_write_new", side_effect=lambda path, token: (order.append(path), real(path, token))[1]):
            self.assertIsNone(self.store.issue_deliver("alpha"))
        self.assertEqual(order, [self.verifier3("alpha"), self.sender3("alpha")])
        sent = self.store.deliver("alpha")
        self.assertEqual(sent, self.verifier3("alpha").read_text(encoding="ascii"))
        self.assertNotEqual(self.token("alpha"), sent)
        self.assertIsNone(self.store.deliver("beta"))

    def test_the_two_roles_never_substitute_for_each_other(self):
        self.store.issue_room("alpha")
        self.store.issue_deliver("alpha")
        outbound, sent = self.token("alpha"), self.store.deliver("alpha")
        self.assertTrue(creds.deliver_ok(sent, self.homes["alpha"]))
        self.assertFalse(creds.deliver_ok(outbound, self.homes["alpha"]))
        self.assertIsNone(self.store.room(sent))
        self.assertFalse(creds.deliver_ok(sent, self.homes["beta"]))                     # bound to its own room's verifier
        self.assertFalse(creds.deliver_ok(None, self.homes["alpha"]))
        self.assertFalse(creds.deliver_ok("", self.homes["alpha"]))

    def test_a_missing_or_short_verifier_fails_closed(self):
        self.assertFalse(creds.deliver_ok("x" * 40, self.homes["alpha"]))
        self.verifier3("alpha").parent.mkdir(parents=True)
        self.verifier3("alpha").write_text("x" * 5, encoding="ascii")
        self.assertFalse(creds.deliver_ok("x" * 5, self.homes["alpha"]))

    def test_a_token_equal_to_any_role_is_refused_at_issue(self):
        self.store.issue_room("alpha")
        self.store.issue_deliver("alpha")
        for taken in (self.token("alpha"), self.store.deliver("alpha")):
            with patch.object(creds.secrets, "token_urlsafe", return_value=taken):
                for issue in (self.store.issue_deliver, self.store.issue_room):
                    with self.assertRaisesRegex(creds.CredentialError, "collided"):
                        issue("beta")
        self.assertFalse(self.verifier3("beta").exists() or self.sender3("beta").exists())

    def test_a_failed_sender_write_removes_the_verifier_and_either_occupied_refuses(self):
        real = creds.Store._write_new
        def refuse(path, token):
            if path == self.sender3("alpha"):
                raise OSError("disk")
            return real(path, token)
        with patch.object(creds.Store, "_write_new", side_effect=refuse):
            with self.assertRaisesRegex(creds.CredentialError, "delivery token could not be written"):
                self.store.issue_deliver("alpha")
        self.assertFalse(self.verifier3("alpha").exists() or self.sender3("alpha").exists())
        for held in (self.verifier3("alpha"), self.sender3("alpha")):
            held.parent.mkdir(parents=True, exist_ok=True)
            held.write_text("keep" * 10, encoding="ascii")
            with self.assertRaisesRegex(creds.CredentialError, "already has"):
                self.store.issue_deliver("alpha")
            self.assertEqual(held.read_text(encoding="ascii"), "keep" * 10)
            held.unlink()

    def test_issue_deliver_refuses_an_unregistered_bad_or_unreadable_registry(self):
        for room_id, text in (("gone", "not registered"), ("../x", "not a room id")):
            with self.assertRaisesRegex(creds.CredentialError, text):
                self.store.issue_deliver(room_id)
        def unreadable():
            raise OSError
        self.store.registered = unreadable
        with self.assertRaisesRegex(creds.CredentialError, "will not read"):
            self.store.issue_deliver("alpha")
        self.assertIsNone(self.store.deliver("alpha"))

    def test_revoke_removes_all_four_files_of_exactly_that_room(self):
        for room_id in ("alpha", "beta"):
            self.store.issue_room(room_id)
            self.store.issue_deliver(room_id)
        self.assertEqual(self.store.revoke_room("alpha"), "revoked")
        self.assertFalse(any(p.exists() for p in (self.copy("alpha"), self.verifier("alpha"), self.verifier3("alpha"), self.sender3("alpha"))))
        self.assertTrue(all(p.exists() for p in (self.copy("beta"), self.verifier("beta"), self.verifier3("beta"), self.sender3("beta"))))
        self.assertEqual(self.store.revoke_room("alpha"), "absent")

    def test_revoke_of_a_delivery_only_room_is_revoked_and_names_each_failed_delete_without_a_path(self):
        self.store.issue_deliver("alpha")
        real = pathlib.Path.unlink
        def fail(path, *args, **kwargs):
            if path in (self.sender3("alpha"), self.verifier3("alpha")):
                raise PermissionError(str(path))
            return real(path, *args, **kwargs)
        with patch.object(pathlib.Path, "unlink", fail):
            with self.assertRaises(creds.CredentialError) as raised:
                self.store.revoke_room("alpha")
        message = str(raised.exception)
        self.assertIn("switchboard's delivery token was not deleted (PermissionError)", message)
        self.assertIn("room's delivery verifier was not deleted (PermissionError)", message)
        self.assertNotIn(str(self.root), message)
        self.assertEqual(self.store.revoke_room("alpha"), "revoked")

    def test_revoke_without_a_home_still_deletes_the_switchboards_delivery_token(self):
        self.store.issue_deliver("alpha")
        del self.homes["alpha"]
        with self.assertRaisesRegex(creds.CredentialError, "room's copy was not located"):
            self.store.revoke_room("alpha")
        self.assertFalse(self.sender3("alpha").exists())


class OperatorCli(unittest.TestCase):
    """`python -m room.switchboard_creds issue-room|issue-deliver <id>`: a terminal gets a receipt and never a token, a captured
    session gets nothing, and issue-machine no longer exists."""

    class Stream(io.StringIO):
        def __init__(self, tty):
            super().__init__()
            self.tty = tty

        def isatty(self):
            return self.tty

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "secret"
        self.home = pathlib.Path(tmp.name) / "homes" / "alpha"
        self.store = creds.Store(self.root, registered=lambda: {"alpha"}, homes=lambda room_id: str(self.home))
        self.fleet = [{"id": "alpha", "up": True, "error": None, "secret_fence": True}]

    def run_cli(self, *argv, tty=True, rows=None):
        out, err = self.Stream(tty), self.Stream(tty)
        code = cli.main(list(argv), stdin=self.Stream(tty), stdout=out, stderr=err, store=self.store,
                          rows=rows or (lambda: self.fleet))
        return code, out.getvalue(), err.getvalue()

    def test_a_terminal_gets_a_room_receipt_without_any_token(self):
        code, out, err = self.run_cli("issue-room", "alpha")
        room_token = self.home.joinpath(*creds.ROOM_COPY).read_text(encoding="ascii")
        self.assertEqual((code, out, err, self.store.room(room_token)), (0, "", "issued room token for alpha\n", "alpha"))
        self.assertNotIn(room_token, out + err)

    def test_issue_deliver_prints_a_receipt_without_any_token_and_a_piped_session_gets_nothing(self):
        code, out, err = self.run_cli("issue-deliver", "alpha")
        token = self.home.joinpath(*creds.DELIVER_COPY).read_text(encoding="ascii")
        self.assertEqual((code, out, err), (0, "", "issued delivery token for alpha\n"))
        self.assertTrue(creds.deliver_ok(token, self.home))
        self.assertNotIn(token, out + err)
        self.assertEqual(self.run_cli("issue-deliver", "alpha")[0], 1)                          # occupied: refused
        self.assertEqual(self.run_cli("issue-deliver")[0], 2)
        self.home.joinpath(*creds.DELIVER_COPY).unlink()
        (self.root / creds.DELIVER_DIR / "alpha.token").unlink()
        self.assertEqual(self.run_cli("issue-deliver", "alpha", tty=False)[0], 2)
        self.assertFalse(self.home.joinpath(*creds.DELIVER_COPY).exists())

    def test_a_piped_or_captured_session_is_refused_and_nothing_is_issued(self):
        code, out, err = self.run_cli("issue-room", "alpha", tty=False)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("own terminal", err)
        self.assertFalse(self.home.exists())
        self.assertFalse(self.root.exists())

    def test_issue_machine_is_gone_and_bad_usage_and_refusals_are_named_and_carry_no_token(self):
        for argv in ((), ("issue",), ("issue-machine",), ("issue-machine", "x"), ("issue-room",), ("issue-room", "a", "b")):
            self.assertEqual(self.run_cli(*argv)[0], 2)
        self.assertFalse(self.root.exists())                                  # the removed command wrote nothing
        code, out, err = self.run_cli("issue-room", "gone")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not a registered room", err)
        self.assertNotIn("issue-machine", self.run_cli("issue")[2])
        self.run_cli("issue-room", "alpha")
        code, out, err = self.run_cli("issue-room", "alpha")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("already has", err)
        self.assertNotIn(self.home.joinpath(*creds.ROOM_COPY).read_text(encoding="ascii"), err)

    # ---- P25-1: the command judges the same fleet rows automatic issuance does, loudly (r8)
    BUILTIN = {"id": "steward", "up": True, "error": None, "secret_fence": True, "builtin": True, "owned": False}
    STOPPED = {"id": "alpha", "up": False, "error": None, "stopped": True, "stopped_why": "task Disabled; no pane"}

    def log(self):
        path = self.root / cli.AUDIT_LOG
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def nothing_written(self):
        self.assertFalse(self.home.joinpath(*creds.ROOM_COPY).exists())
        self.assertEqual(self.log(), "")

    def test_a_running_steward_the_command_cannot_own_is_a_named_blocker_that_needs_the_flag(self):
        self.fleet = [*self.fleet, self.BUILTIN]
        code, out, err = self.run_cli("issue-room", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("blocked: steward: its port does not answer as this host's own running Steward", err)
        self.assertIn("--despite-blockers", err)
        self.nothing_written()
        code, out, err = self.run_cli("issue-room", "alpha", "--despite-blockers")
        self.assertEqual(code, 0, err)
        self.assertIn("OVERRIDE --despite-blockers:", err)
        self.assertIn("(despite 1 blocker(s))", err)
        line = self.log().strip()
        self.assertTrue(line.startswith("OVERRIDE ATTEMPT ") and "issue-room alpha despite: steward: its port" in line, line)
        token = self.home.joinpath(*creds.ROOM_COPY).read_text(encoding="ascii")
        self.assertNotIn(token, err + self.log())

    def test_no_builtin_row_means_a_clean_run_with_no_flag_and_no_log(self):
        self.assertEqual(self.run_cli("issue-room", "alpha")[0], 0)
        self.assertEqual(self.log(), "")

    def test_an_unfenced_room_and_a_proved_stopped_target_are_overridable_only_with_the_flag(self):
        for fleet, why in (([{**self.fleet[0], "secret_fence": False}], "alpha does not report the secret fence"),
                           ([self.STOPPED], "alpha is not up and fenced (stopped: task Disabled; no pane)")):
            self.fleet = fleet
            code, out, err = self.run_cli("issue-room", "alpha")
            self.assertEqual(code, 1)
            self.assertIn(f"blocked: {why}", err)
            self.nothing_written()
            self.assertEqual(self.run_cli("issue-room", "alpha", "--despite-blockers")[0], 0)
            self.assertIn(why, self.log())
            self.home.joinpath(*creds.ROOM_COPY).unlink()
            (self.root / creds.ROOM_DIR / "alpha.token").unlink()
            (self.root / cli.AUDIT_LOG).unlink()

    def test_a_proved_stopped_target_carrying_the_unanswered_timeout_error_is_still_overridable(self):
        self.fleet = [{**self.STOPPED, "error": "port 9 gave no answer within 1 s", "unanswered": True}]
        self.assertEqual(self.run_cli("issue-room", "alpha", "--despite-blockers")[0], 0)

    def test_nothing_in_the_closed_list_is_overridable_and_a_mixed_set_refuses_whole(self):
        up = self.fleet[0]
        cases = {"an errored row": [{**up, "error": "port 9 answered without a readable identity"}],
                 "a down room the proof did not prove": [{**up, "up": False, "stopped_why": "the stopped-room read failed (X)"}],
                 "a failed proof read on a down room with no marker": [{"id": "alpha", "up": False, "error": None}],
                 "no probe row": [],
                 "a collision with the builtin": [up, {**self.BUILTIN, "id": "alpha"}],
                 "an unfenced room beside an errored builtin": [{**up, "secret_fence": False}, {**self.BUILTIN, "error": "no answer"}]}
        for name, fleet in cases.items():
            self.fleet = fleet
            for argv in (("issue-room", "alpha"), ("issue-room", "alpha", "--despite-blockers")):
                with self.subTest(name=name, argv=argv):
                    code, out, err = self.run_cli(*argv)
                    self.assertEqual(code, 1)
                    self.assertIn("cannot be overridden", err)
                    self.nothing_written()

    def test_an_unregistered_id_is_refused_even_with_the_flag(self):
        code, out, err = self.run_cli("issue-room", "gone", "--despite-blockers")
        self.assertEqual(code, 1)
        self.assertIn("cannot be overridden: gone is not a registered room", err)
        self.nothing_written()

    def test_a_failure_to_assess_refuses_before_any_override_and_the_flag_does_not_lift_it(self):
        def boom():
            raise OSError("registry will not read")
        for argv in (("issue-room", "alpha"), ("issue-room", "alpha", "--despite-blockers")):
            code, out, err = self.run_cli(*argv, rows=boom)
            self.assertEqual(code, 1)
            self.assertIn("could not assess the fleet (OSError: registry will not read); nothing issued", err)
            self.nothing_written()
        broken = creds.Store(self.root, registered=lambda: (_ for _ in ()).throw(RuntimeError("bad registry")), homes=self.store.homes)
        out, err = self.Stream(True), self.Stream(True)
        self.assertEqual(cli.main(["issue-room", "alpha", "--despite-blockers"], stdin=self.Stream(True), stdout=out, stderr=err,
                                    store=broken, rows=lambda: self.fleet), 1)
        self.assertIn("could not assess the fleet (RuntimeError: bad registry)", err.getvalue())

    def test_an_override_that_cannot_be_recorded_issues_nothing(self):
        self.fleet = [*self.fleet, self.BUILTIN]
        self.root.joinpath(cli.AUDIT_LOG).mkdir(parents=True)                       # a log that cannot be opened for append
        code, out, err = self.run_cli("issue-room", "alpha", "--despite-blockers")
        self.assertEqual(code, 1)
        self.assertIn("the override could not be recorded", err)
        self.assertFalse(self.home.joinpath(*creds.ROOM_COPY).exists())

    def test_the_attempt_is_fsynced_before_the_token_is_issued(self):
        self.fleet = [*self.fleet, self.BUILTIN]
        order = []
        with patch.object(creds.os, "fsync", side_effect=lambda fd: order.append("fsync")), \
                patch.object(creds.Store, "issue_room", side_effect=lambda room_id: order.append("issue")):
            self.assertEqual(self.run_cli("issue-room", "alpha", "--despite-blockers")[0], 0)
        self.assertEqual(order, ["fsync", "issue"])

    def test_the_flag_with_no_blockers_is_accepted_and_records_none(self):
        self.assertEqual(self.run_cli("issue-room", "alpha", "--despite-blockers")[0], 0)
        self.assertIn("despite: (none)", self.log())

    def test_the_flag_in_any_other_form_is_a_usage_error_and_a_piped_call_never_reaches_the_gate(self):
        for argv in (("--despite-blockers", "issue-room", "alpha"), ("issue-room", "--despite-blockers"),
                     ("issue-room", "alpha", "--despite"), ("issue-room", "alpha", "--despite-blockers", "x"),
                     ("issue-room", "alpha", "--help")):
            self.assertEqual(self.run_cli(*argv)[0], 2, argv)
        called = []
        self.assertEqual(self.run_cli("issue-room", "alpha", "--despite-blockers", tty=False, rows=lambda: called.append(1))[0], 2)
        self.assertEqual(called, [])
        self.nothing_written()

    def test_a_refusal_from_the_store_itself_stands_after_an_override(self):
        self.fleet = [*self.fleet, self.BUILTIN]
        self.assertEqual(self.run_cli("issue-room", "alpha", "--despite-blockers")[0], 0)
        code, out, err = self.run_cli("issue-room", "alpha", "--despite-blockers")
        self.assertEqual(code, 1)
        self.assertIn("already has", err)


@unittest.skipUnless(os.name == "nt", "the machine-route gate identifies a WebView2 frame process (room/peer.py)")
class RoutesWithTheRealStore(unittest.TestCase):
    """The default store and the real frame gate drive the router: a machine route no longer takes a token."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.srv = switchboard.Switchboard(port=0, credentials=creds.Store(self.root), flags=FLAGS_OFF)
        self.srv.router.register("GET", "/api/t/m", lambda request, caller: (200, {}, repr(caller).encode()), auth="machine")
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/t/m"

    def get(self, token=None):
        req = urllib.request.Request(self.url, headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_an_issued_machine_token_no_longer_opens_a_machine_route(self):
        """P21-60/62: a machine route is judged by the frame-owned connection (room/peer.py), not by machine.token. With the real gate
        this test's own client is no frame process, token or none."""
        for issued in (False, True):
            if issued:
                (self.root / "machine.token").write_text(MACHINE, encoding="ascii")
            for token in (None, MACHINE, ALPHA):
                with self.subTest(issued=issued, token=bool(token)):
                    code, body = self.get(token)
                    self.assertEqual((code, json.loads(body)["error"]),
                                     (401, "machine request refused: the calling process is not a WebView2 process"))
                    self.assertNotIn(MACHINE.encode(), body)


class EnsureFleet(unittest.TestCase):
    """P21-60: the Steward issues each registered room's two credential pairs, but only when every room is fenced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "secret"
        self.homes = {name: pathlib.Path(tmp.name) / "homes" / name for name in ("alpha", "beta")}
        self.registered = {"alpha", "beta"}
        self.store = creds.Store(self.root, registered=lambda: self.registered, homes=lambda room_id: str(self.homes[room_id]))

    def rows(self, **changes):
        rows = {name: {"id": name, "up": True, "error": None, "secret_fence": True} for name in sorted(self.registered)}
        for name, change in changes.items():
            rows[name] = {**rows[name], **change}
        return list(rows.values())

    def files(self, room_id):
        home = self.homes[room_id]
        return (home.joinpath(*creds.ROOM_COPY), self.root / creds.ROOM_DIR / (room_id + creds.SUFFIX),
                home.joinpath(*creds.DELIVER_COPY), self.root / creds.DELIVER_DIR / (room_id + creds.SUFFIX))

    def snapshot(self):
        return {str(path): path.read_bytes() for room_id in self.homes for path in self.files(room_id) if path.exists()}

    def test_a_fenced_fleet_issues_four_files_per_room_and_a_second_pass_changes_nothing(self):
        first = self.store.ensure_fleet(self.rows())
        self.assertEqual(first, ["credentials alpha: outbound issued, delivery issued",
                                 "credentials beta: outbound issued, delivery issued"])
        before = self.snapshot()
        self.assertEqual(len(before), 8)
        for room_id in self.homes:
            outbound, verifier, deliver, sender = self.files(room_id)
            self.assertEqual(outbound.read_bytes(), verifier.read_bytes())
            self.assertEqual(deliver.read_bytes(), sender.read_bytes())
            self.assertNotEqual(outbound.read_bytes(), deliver.read_bytes())
        again = self.store.ensure_fleet(self.rows())
        self.assertEqual(again, ["credentials alpha: outbound present, delivery present",
                                 "credentials beta: outbound present, delivery present"])
        self.assertEqual(self.snapshot(), before)

    def test_no_result_line_carries_a_token_or_a_path(self):
        text = " ".join(self.store.ensure_fleet(self.rows()))
        for room_id in self.homes:
            for path in self.files(room_id):
                self.assertNotIn(path.read_text(encoding="ascii"), text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("homes", text)

    def test_one_room_that_is_not_ready_blocks_every_room_by_name_and_issues_nothing(self):
        for change, why in (({"up": False}, "beta is not up"), ({"secret_fence": False}, "beta does not report the secret fence"),
                            ({"error": "port 8791 gave no answer"}, "beta port 8791 gave no answer")):
            lines = self.store.ensure_fleet(self.rows(beta=change))
            self.assertEqual(len(lines), 1)
            self.assertIn("nothing issued", lines[0])
            self.assertIn(why, lines[0])
            self.assertNotIn("start or unregister", lines[0])      # f-r 580056 F4: the named blocker is the receipt, with no generic verb
            self.assertEqual(self.snapshot(), {})

    def test_a_registered_room_with_no_probe_row_blocks_the_fleet(self):
        lines = self.store.ensure_fleet([row for row in self.rows() if row["id"] == "alpha"])
        self.assertIn("beta has no probe row", lines[0])
        self.assertEqual(self.snapshot(), {})

    def test_a_row_for_a_room_that_is_not_registered_is_ignored(self):
        rows = self.rows() + [{"id": "ghost", "up": False, "error": "x", "secret_fence": False}]
        self.assertTrue(all("outbound issued" in line for line in self.store.ensure_fleet(rows)))

    def test_a_blocked_fleet_leaves_credentials_already_issued_valid(self):
        self.store.ensure_fleet(self.rows())
        before = self.snapshot()
        self.store.ensure_fleet(self.rows(beta={"up": False}))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.room(self.files("alpha")[0].read_text(encoding="ascii")), "alpha")

    def test_an_unreadable_registry_raises_and_issues_nothing(self):
        def broken():
            raise OSError("registry will not read")
        store = creds.Store(self.root, registered=broken, homes=lambda room_id: str(self.homes[room_id]))
        with self.assertRaises(OSError):
            store.ensure_fleet(self.rows())
        self.assertEqual(self.snapshot(), {})

    def test_a_pair_that_is_not_one_valid_matching_token_is_named_and_never_touched(self):
        self.store.ensure_fleet(self.rows())
        outbound, verifier = self.files("alpha")[:2]
        for damage in (lambda: verifier.unlink(), lambda: verifier.write_text("short", encoding="ascii"),
                       lambda: verifier.write_text("z" * 40, encoding="ascii"), lambda: verifier.write_bytes(b"\xff" * 40)):
            damage()
            before = self.snapshot()
            lines = self.store.ensure_fleet(self.rows())
            self.assertEqual(lines[0], "credentials alpha: outbound skipped: the two files are not one valid token, left untouched, "
                                       "delivery present")
            self.assertEqual(lines[1], "credentials beta: outbound present, delivery present")
            self.assertEqual(self.snapshot(), before)
            self.store.revoke_room("alpha")
            self.store.ensure_fleet(self.rows())                     # a clean pair again for the next damage
        self.assertEqual(outbound.read_bytes(), verifier.read_bytes())

    def test_a_pair_with_only_the_rooms_copy_is_not_issued_over(self):
        outbound, verifier = self.files("alpha")[:2]
        outbound.parent.mkdir(parents=True)
        outbound.write_text("o" * 40, encoding="ascii")
        lines = self.store.ensure_fleet(self.rows())
        self.assertIn("outbound skipped", lines[0])
        self.assertIn("delivery issued", lines[0])
        self.assertEqual(outbound.read_text(encoding="ascii"), "o" * 40)
        self.assertFalse(verifier.exists())

    def test_a_room_whose_home_will_not_resolve_is_skipped_by_name_and_the_others_still_issue(self):
        def homes(room_id):
            if room_id == "alpha":
                raise OSError("no such room")
            return str(self.homes[room_id])
        store = creds.Store(self.root, registered=lambda: self.registered, homes=homes)
        lines = store.ensure_fleet(self.rows())
        self.assertEqual(lines[0], "credentials alpha: skipped: room alpha: its home will not resolve")
        self.assertEqual(lines[1], "credentials beta: outbound issued, delivery issued")

    def test_a_write_failure_is_named_for_that_pair_and_leaves_no_partial_file(self):
        with patch.object(creds.Store, "_write_new", side_effect=PermissionError("locked")):
            lines = self.store.ensure_fleet(self.rows())
        self.assertIn("outbound skipped: room alpha: the room's copy could not be written (PermissionError)", lines[0])
        self.assertEqual(self.snapshot(), {})

    def test_fleet_blockers_names_who_is_not_ready_and_is_empty_when_all_are(self):
        self.assertEqual(self.store.fleet_blockers(self.rows()), (["alpha", "beta"], []))
        ids, blocked = self.store.fleet_blockers(self.rows(alpha={"secret_fence": False}, beta={"up": False}))
        self.assertEqual((ids, blocked), (["alpha", "beta"], ["alpha does not report the secret fence", "beta is not up"]))

    def test_blockers_issue_nothing_and_write_nothing(self):
        self.store.fleet_blockers(self.rows())
        self.assertEqual(self.snapshot(), {})

    # ---- a room PROVED stopped (P25-1): excluded from the targets, never a blocker; its credentials are not issued
    EVIDENCE = "task Disabled; port 9001 refuses"

    def stopped(self, **change):
        return {"up": False, "stopped": True, "stopped_why": self.EVIDENCE, **change}

    def test_a_proved_stopped_room_is_left_out_of_the_targets_and_blocks_nobody(self):
        self.assertEqual(self.store.fleet_blockers(self.rows(beta=self.stopped())), (["alpha"], []))

    def test_a_down_room_that_is_not_proved_still_blocks_and_carries_its_reason(self):
        reason = "its task is 'Ready', not Disabled"
        self.assertEqual(self.store.fleet_blockers(self.rows(beta={"up": False, "stopped_why": reason})),
                         (["alpha", "beta"], [f"beta is not up ({reason})"]))
        self.assertEqual(self.store.fleet_blockers(self.rows(beta={"up": False}))[1], ["beta is not up"])      # no proof ran: today's text

    def test_the_gate_trusts_the_provers_marker_and_a_row_without_it_that_has_an_error_blocks(self):
        """`stopped` only ever comes from switchboard.prove_stopped, on a down row: this gate does not re-judge it."""
        ids, blocked = self.store.fleet_blockers(self.rows(beta={"stopped": True, "up": True, "secret_fence": False}))
        self.assertEqual((ids, blocked), (["alpha"], []))                 # stopped wins: the prover decided, this gate does not re-judge
        ids, blocked = self.store.fleet_blockers(self.rows(beta={"error": "port 9 gave no answer"}))
        self.assertEqual((ids, blocked), (["alpha", "beta"], ["beta port 9 gave no answer"]))

    def test_ensure_fleet_issues_to_the_others_names_the_excluded_room_and_writes_nothing_for_it(self):
        lines = self.store.ensure_fleet(self.rows(beta=self.stopped()))
        self.assertEqual(lines, ["credentials alpha: outbound issued, delivery issued",
                                 f"credentials beta: not issued, stopped ({self.EVIDENCE})"])
        self.assertFalse(any(path.exists() for path in self.files("beta")))

    def test_every_room_stopped_issues_nothing_and_says_so_per_room(self):
        lines = self.store.ensure_fleet(self.rows(alpha=self.stopped(), beta=self.stopped()))
        self.assertEqual([line.split(":")[1].strip() for line in lines], ["not issued, stopped (task Disabled; port 9001 refuses)"] * 2)
        self.assertEqual(self.snapshot(), {})

    def test_a_stopped_row_never_shadows_a_second_row_of_its_id(self):
        """Two rows for beta: one proved stopped, one up and unfenced. The second blocks, so beta is not excluded and the fleet is blocked."""
        rows = [*self.rows(beta=self.stopped()), {"id": "beta", "up": True, "error": None, "secret_fence": False}]
        self.assertEqual(self.store.fleet_blockers(rows), (["alpha", "beta"], ["beta does not report the secret fence"]))
        self.assertEqual(len(self.store.ensure_fleet(rows)), 1)

    def test_a_stopped_row_beside_the_builtin_steward_of_its_id_still_hits_the_conflict_block(self):
        self.registered.add("steward")
        rows = [*self.rows(), self.stopped(id="steward"), self.builtin()]
        self.assertEqual(self.store.fleet_blockers(rows)[1],
                         ["steward is both a registry row and the builtin Steward; adopting one needs an orch/revw decision"])

    def test_the_builtin_steward_is_never_excluded_even_if_a_row_claims_stopped(self):
        rows = [*self.rows(), self.builtin(stopped=True, up=False)]
        self.assertEqual(self.store.fleet_blockers(rows), (["alpha", "beta", "steward"], ["steward is not up"]))

    # ---- the builtin Steward (P23-2 plan r3 §1.4, orch 577936, revw 577902): switchboard.steward_row's row, never a registry row
    def builtin(self, **change):
        return {"id": "steward", "up": True, "error": None, "secret_fence": True, "builtin": True, "owned": True, **change}

    def test_an_absent_builtin_has_no_row_so_it_blocks_no_one_and_gets_nothing(self):
        self.assertEqual(self.store.fleet_blockers(self.rows()), (["alpha", "beta"], []))
        self.assertEqual(len(self.store.ensure_fleet(self.rows())), 2)

    def test_the_builtin_is_issued_only_while_this_hosts_own_runtime_answers_and_its_token_is_then_recognised(self):
        self.homes["steward"] = self.root.parent / "homes" / "steward"
        lines = self.store.ensure_fleet(self.rows() + [self.builtin()])
        self.assertEqual(lines[2], "credentials steward: outbound issued, delivery issued")
        token = self.files("steward")[0].read_text(encoding="ascii")
        self.assertEqual((self.store.room(token), self.store.deliver("steward") is not None), ("steward", True))

    def test_the_fleet_pass_links_every_room_beside_its_credentials_when_the_builtin_runs(self):
        """P23-120: the steward link is a third per-room pair issued in the same gated pass, never for the Steward itself."""
        from room import steward_link
        self.homes["steward"] = self.root.parent / "homes" / "steward"
        rows = self.rows() + [self.builtin()]
        first = self.store.ensure_fleet(rows)
        self.assertEqual(first[:2], ["credentials alpha: outbound issued, delivery issued, steward link issued",
                                     "credentials beta: outbound issued, delivery issued, steward link issued"])
        self.assertEqual(first[2], "credentials steward: outbound issued, delivery issued")
        links = steward_link.Links(self.store)
        self.assertEqual([links.paired(name) for name in ("alpha", "beta")], [True, True])
        self.assertEqual(self.store.ensure_fleet(rows)[:2], ["credentials alpha: outbound present, delivery present, steward link present",
                                                             "credentials beta: outbound present, delivery present, steward link present"])
        for path in (self.homes["alpha"].joinpath(*steward_link.ROOM_IN), self.homes["alpha"].joinpath(*steward_link.ROOM_OUT)):
            self.assertNotIn(path.read_text(encoding="ascii"), " ".join(first))              # no token in a result line

    def test_a_blocked_fleet_or_an_absent_builtin_writes_no_link(self):
        from room import steward_link
        self.homes["steward"] = self.root.parent / "homes" / "steward"
        self.store.ensure_fleet(self.rows(beta={"up": False}) + [self.builtin()])
        self.assertEqual(self.store.ensure_fleet(self.rows()), ["credentials alpha: outbound issued, delivery issued",
                                                                 "credentials beta: outbound issued, delivery issued"])
        self.assertFalse(steward_link.Links(self.store).paired("alpha"))

    def test_a_registered_legacy_steward_without_the_builtin_row_gets_no_link_for_any_room(self):
        """revw2 632814: `steward` in the registry puts its id in the fleet, but only this host's owned builtin row may receive links."""
        from room import steward_link
        self.registered.add("steward")
        self.homes["steward"] = self.root.parent / "homes" / "steward"
        lines = self.store.ensure_fleet(self.rows())
        named = ", steward link skipped: a registered steward row is not the builtin Steward"
        self.assertEqual(lines[:2], ["credentials alpha: outbound issued, delivery issued" + named,
                                     "credentials beta: outbound issued, delivery issued" + named])
        links = steward_link.Links(self.store)
        self.assertEqual([links.paired(name) for name in ("alpha", "beta")], [False, False])
        self.assertFalse(self.homes["steward"].joinpath("state", steward_link.LINK_DIR).exists())
        unowned = self.store.ensure_fleet(self.rows() + [self.builtin(owned=False)])          # a builtin row that is not ours blocks the pass
        self.assertEqual(len(unowned), 1)
        self.assertIn("nothing issued", unowned[0])

    def test_a_steward_verifier_its_builtin_home_doesnt_hold_authenticates_nothing_and_is_left_alone(self):
        """f-r 580056 F1: a legacy row's verifier that outlived its row (a failed revoke, a hand edit) is no builtin credential.
        room() and deliver() need the builtin's descriptor home to hold the same token; missing or different fails closed."""
        self.homes["steward"] = self.root.parent / "homes" / "steward"
        outbound, verifier, deliver, sender = self.files("steward")
        for path, token in ((verifier, "v" * 40), (sender, "s" * 40)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(token, encoding="ascii")
        for builtin_copies in ({}, {outbound: "x" * 40, deliver: "y" * 40}):          # no builtin copy, then different ones
            for path, token in builtin_copies.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(token, encoding="ascii")
            with self.subTest(builtin_copies=bool(builtin_copies)):
                self.assertEqual((self.store.room("v" * 40), self.store.deliver("steward")), (None, None))
        self.assertEqual((verifier.read_text(encoding="ascii"), sender.read_text(encoding="ascii")), ("v" * 40, "s" * 40))
        self.registered.add("steward")                                  # registry-first: a registered steward keeps its verifier
        self.assertEqual((self.store.room("v" * 40), self.store.deliver("steward")), ("steward", "s" * 40))

    def test_a_squatter_or_an_unready_builtin_blocks_the_whole_fleet_by_name(self):
        for change, why in (({"owned": False}, "steward: its port does not answer as this host's own running Steward"),
                            ({"up": False}, "steward is not up"), ({"secret_fence": False}, "steward does not report the secret fence"),
                            ({"error": "port 8781 gave no answer within 5 s"}, "steward port 8781 gave no answer")):
            with self.subTest(why=why):
                lines = self.store.ensure_fleet(self.rows() + [self.builtin(**change)])
                self.assertEqual(len(lines), 1)
                self.assertIn(why, lines[0])
                self.assertEqual(self.snapshot(), {})
        unflagged = {k: v for k, v in self.builtin(owned=False).items() if k != "builtin"}       # not the builtin's: ignored, as ghost
        self.assertEqual(self.store.fleet_blockers(self.rows() + [unflagged]), (["alpha", "beta"], []))

    def test_a_registered_steward_keeps_todays_gates_only_without_a_builtin_row_and_on_8781_always_blocks(self):
        """f-r 580056 F3: registry._row accepts 8781, so a legacy or imported steward row there is reachable. While 8781 answers,
        switchboard.steward_row always adds the builtin row (the probe can't tell them apart), so it blocks, deliberately."""
        self.registered.add("steward")
        self.homes["steward"] = self.root.parent / "homes" / "legacy_steward"
        legacy = {"id": "steward", "up": True, "error": None, "secret_fence": True}
        self.assertEqual(self.store.fleet_blockers([*self.rows()[:2], legacy])[1], [])     # off 8781, the port refused, no host
        on_8781 = self.store.fleet_blockers([*self.rows()[:2], legacy, self.builtin(owned=False)])[1]     # what the real probe gives
        self.assertEqual(on_8781, ["steward is both a registry row and the builtin Steward; adopting one needs an orch/revw decision"])
        ids, blocked = self.store.fleet_blockers([*self.rows()[:2], legacy, self.builtin()])
        self.assertEqual(blocked, ["steward is both a registry row and the builtin Steward; adopting one needs an orch/revw decision"])
        ids, blocked = self.store.fleet_blockers([*self.rows()[:2], {**legacy, "up": False}, self.builtin(owned=False)])
        self.assertIn("steward is not up", blocked)                     # neither row shadows the other
        self.assertIn("steward is both a registry row and the builtin Steward; adopting one needs an orch/revw decision", blocked)


    def test_the_fleet_pass_holds_the_fleet_lock_while_it_issues(self):
        seen = []
        with patch.object(creds.Store, "_ensure_room", side_effect=lambda room_id: seen.append(creds._FLEET.locked()) or "x"):
            self.store.ensure_fleet(self.rows())
        self.assertEqual(seen, [True, True])
        self.assertFalse(creds._FLEET.locked())

    def test_a_false_proceed_inside_the_pass_returns_none_and_reads_and_writes_nothing(self):
        asked = []

        def rows():
            asked.append("rows")
            return self.rows()
        self.assertIsNone(self.store.ensure_fleet(rows, proceed=lambda: asked.append(creds._FLEET.locked()) or False))
        self.assertEqual((asked, self.snapshot()), ([True], {}))

    def test_a_proceed_that_turns_false_during_the_rows_probe_writes_nothing(self):
        state = {"alive": True}

        def rows():
            state["alive"] = False                    # superseded, or past its window, while the probe ran
            return self.rows()
        self.assertIsNone(self.store.ensure_fleet(rows, proceed=lambda: state["alive"]))
        self.assertEqual(self.snapshot(), {})

    def test_a_state_folder_made_before_first_boot_with_both_copies_in_it_survives_the_boots_state_steps(self):
        """r1's owed pin. The issued copies are the only files in a state folder the room has never booted in; the boot's own two steps
        on that folder (room/runtime.py: STATE.mkdir(parents=True, exist_ok=True), then load_or_make_token) leave them byte for byte."""
        self.store.ensure_fleet(self.rows())
        state = self.homes["alpha"] / "state"
        copies = {path.name: path.read_bytes() for path in state.iterdir()}
        self.assertEqual(sorted(copies), ["switchboard_deliver.token", "switchboard_outbound.token"])
        state.mkdir(parents=True, exist_ok=True)
        token, note = importlib.import_module("room.__main__").load_or_make_token(state / "room.token")
        self.assertTrue(token and (state / "room.token").exists())
        self.assertEqual({name: (state / name).read_bytes() for name in copies}, copies)
        self.assertEqual(sorted(path.name for path in state.iterdir()), sorted([*copies, "room.token", "room.token.r3"]))

    def test_a_final_probe_that_crosses_the_window_or_is_superseded_issues_nothing_and_the_watcher_says_one_line(self):
        for label, crossing, want in (("window", lambda now, alive: now.__setitem__(0, 91.0), "timeout 90 s; the window ended before it issued"),
                                      ("arm", lambda now, alive: alive.__setitem__(0, False),
                                       "superseded by a newer arm; this one issued nothing")):
            now, alive, said = [0.0], [True], []
            probe = lambda: crossing(now, alive) or self.rows()
            credential_watch.run(lambda: ("ready", ""), lambda proceed: credential_watch._lines(self.store, probe, proceed), said.append,
                                 window_s=90, tick_s=1, current=lambda: alive[0], sleep=lambda seconds: None, clock=lambda: now[0])
            self.assertEqual((label, said, self.snapshot()), (label, [want], {}))

    def test_a_true_proceed_reads_callable_rows_once_inside_the_pass_and_issues(self):
        calls = []
        lines = self.store.ensure_fleet(lambda: calls.append(creds._FLEET.locked()) or self.rows(), proceed=lambda: True)
        self.assertEqual(calls, [True])
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(self.snapshot()), 8)


class HomeOf(unittest.TestCase):
    """revw 577902: a registered row's credentials go to its stored home, a legacy steward's too; the descriptor only for an
    unregistered steward."""

    def test_registered_homes_are_never_redirected_and_only_an_unregistered_steward_takes_the_descriptor(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict("os.environ", {"LOCALAPPDATA": tmp.name}):
            with patch.object(creds.registry, "load", return_value={"alpha": {"room_home": "C:/h/alpha"}}):
                self.assertEqual(creds._home_of("alpha"), "C:/h/alpha")
                self.assertEqual(creds._home_of("steward"), creds.registry.default_home("steward"))     # the descriptor's home
                with self.assertRaises(creds.registry.RegistryError):
                    creds._home_of("ghost")
            with patch.object(creds.registry, "load", return_value={"steward": {"room_home": "C:/h/legacy"}}):
                self.assertEqual(creds._home_of("steward"), "C:/h/legacy")
            with patch.object(creds.registry, "load", side_effect=creds.registry.RegistryError("bad")), \
                    self.assertRaises(creds.registry.RegistryError):
                creds._home_of("steward")                               # fails closed, never guesses the descriptor


class StewardBoot(unittest.TestCase):
    """switchboard.issue_credentials: the boot call says its lines, never raises, and arms the finite watcher only when nothing issued."""

    def boot(self, store, probe):
        said, armed = [], []
        lines = switchboard.issue_credentials(store, probe=probe, say=said.append, arm=lambda *args: armed.append(args))
        self.assertEqual(said, lines)
        return lines, armed

    def test_a_pass_that_issued_or_found_everything_present_is_said_and_arms_nothing(self):
        class Fake:
            def ensure_fleet(self, rows):
                return ["credentials a: outbound present, delivery present"] if rows == ["row"] else ["wrong rows"]
        lines, armed = self.boot(Fake(), lambda: ["row"])
        self.assertEqual(lines, ["credentials a: outbound present, delivery present"])
        self.assertEqual(armed, [])

    def test_a_blocked_pass_arms_the_boot_watcher_once_with_the_same_store_and_probe(self):
        class Blocked:
            def ensure_fleet(self, rows):
                return [f"{creds.BLOCKED}, nothing issued: beta is not up"]
        store, probe = Blocked(), lambda: []
        lines, armed = self.boot(store, probe)
        self.assertTrue(lines[0].startswith(creds.BLOCKED))
        self.assertEqual(armed, [(store, probe)])

    def test_an_arm_that_cannot_start_is_one_sanitized_line_and_the_boot_pass_still_returns(self):
        class Blocked:
            def ensure_fleet(self, rows):
                return [f"{creds.BLOCKED}, nothing issued: beta is not up"]

        def arm(*args):
            raise RuntimeError("C:/secret/path")
        said = []
        lines = switchboard.issue_credentials(Blocked(), probe=lambda: [], say=said.append, arm=arm)
        self.assertEqual(lines, said[:1])
        self.assertEqual(said[1:], ["credentials boot: watcher not armed (RuntimeError)"])

    def test_a_dying_probe_or_store_is_one_neutral_line_naming_the_class_only_and_still_arms(self):
        class Dying:
            def ensure_fleet(self, rows):
                raise OSError("a secret path")
        lines, armed = self.boot(Dying(), lambda: [])
        self.assertEqual(lines, [f"{creds.BLOCKED}: issuance failed (OSError)"])
        self.assertEqual(len(armed), 1)

        def probe():
            raise RuntimeError("a secret path")
        lines, armed = self.boot(Dying(), probe)
        self.assertEqual(lines, [f"{creds.BLOCKED}: issuance failed (RuntimeError)"])
        self.assertEqual(len(armed), 1)


if __name__ == "__main__":
    unittest.main()
