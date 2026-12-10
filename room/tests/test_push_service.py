"""Broker dispatch/audit ordering under per-room grants, using an isolated registry, real grants and a fake engine."""
import pathlib
import json
import contextlib
import os
import sqlite3
import tempfile
import unittest
import threading
import time
import types
import sys
from unittest.mock import Mock, patch

from pushbroker import grants, policy, service, store
from pushbroker import ipc, git, telegram
from room.tests.test_push_git import WindowsLaunch
from room.tests.test_push_ipc import ACLWindows
from tools import push_broker_admin as admin


OID = "a" * 40
A, B = "C:\\work\\alpha", "C:\\work\\beta"
# git.Engine insists on absolute installed paths: a drive path is absolute only on Windows.
GIT_EXE = "C:/Git/git.exe" if os.name == "nt" else os.path.realpath("/tmp/git/git.exe")
SSH_EXE = "C:/Git/ssh.exe" if os.name == "nt" else os.path.realpath("/tmp/git/ssh.exe")
PENDING = "^approval pending; resubmit after the tap$"


def registry_file(directory, rooms=None):
    rooms = {"r1": A, "r2": B} if rooms is None else rooms
    path = pathlib.Path(directory) / "rooms.json"
    path.write_text(json.dumps({"version": 1, "rooms": {k: {"id": k, "project_dir": v} for k, v in rooms.items()}}),
                    encoding="utf-8")
    return path


class InstallBoundary(unittest.TestCase):
    def test_code_read_grant_must_echo_on_the_held_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "TSaRPush"
            native = ACLWindows()
            native.security.SetSecurityInfo = Mock()
            with patch.object(ipc, "windows", return_value=native.api):
                with ipc.InstallTree(root) as tree:
                    tree.create(root / "app")
                    with self.assertRaisesRegex(policy.Refused, "not echoed"):
                        tree.grant_code_read((root,), ("S-1-5-80-1", "S-1-5-80-2"))
            for handle in native.handles:
                handle.Close.assert_called_once()

    def test_existing_root_or_untrusted_ancestor_refuses_before_any_install_effect(self):
        for fault in ("existing", "reparse", "owner", "control", "unsupported", "final", "identity", "collision"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp) / "TSaRPush"
                git_path, ssh_path = pathlib.Path(tmp) / "git.exe", pathlib.Path(tmp) / "ssh.exe"
                git_path.touch()
                ssh_path.touch()
                registry = registry_file(tmp)
                native = ACLWindows(fault)
                installer = Mock()
                modules = {"win32api": Mock(), "win32con": native.con, "win32security": native.security,
                    "win32service": Mock(), "win32serviceutil": types.SimpleNamespace(InstallService=installer)}
                with patch.object(admin, "elevated"), patch.object(admin, "WINDOWS", True), \
                     patch.object(service, "ROOT", root), \
                     patch.dict(sys.modules, modules), patch.object(ipc, "windows", return_value=native.api), \
                     patch.object(ipc, "sid", return_value="S-1-5-80-3"), \
                     patch.object(ipc.os.path, "lexists", return_value=fault == "existing"), \
                     patch.object(admin.shutil, "copytree") as copy, patch.object(admin, "write") as write:
                    with self.assertRaises(policy.Refused) as caught:
                        admin.install(root / "app", git_path, ssh_path, "user", registry)
                if fault == "existing":
                    self.assertEqual(str(caught.exception),
                                     "installation root already exists; explicit recovery required")
                else:
                    self.assertTrue(native.calls)
                copy.assert_not_called()
                write.assert_not_called()
                installer.assert_not_called()
                self.assertFalse(any(call[0] == "grant" for call in native.calls))
                if fault != "collision":
                    self.assertFalse(any(call[0] == "create" for call in native.calls))
                self.assertTrue(all(handle.Close.call_count == 1 for handle in native.handles))

    def test_bad_registry_refuses_before_any_install_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "TSaRPush"
            git_path, ssh_path = pathlib.Path(tmp) / "git.exe", pathlib.Path(tmp) / "ssh.exe"
            git_path.touch()
            ssh_path.touch()
            garbage = pathlib.Path(tmp) / "garbage.json"
            garbage.write_text("{not json", encoding="utf-8")
            for label, registry in (("relative", "rooms.json"), ("missing", pathlib.Path(tmp) / "none.json"),
                                    ("garbage", garbage)):
                with self.subTest(registry=label):
                    native = ACLWindows()
                    modules = {"win32api": Mock(), "win32con": native.con, "win32security": native.security,
                        "win32service": Mock(), "win32serviceutil": types.SimpleNamespace(InstallService=Mock())}
                    with patch.object(admin, "elevated"), patch.object(service, "ROOT", root), \
                         patch.dict(sys.modules, modules), patch.object(ipc, "windows", return_value=native.api), \
                         patch.object(ipc, "sid", return_value="S-1-5-80-3"), \
                         patch.object(admin.shutil, "copytree") as copy, patch.object(admin, "write") as write:
                        with self.assertRaisesRegex(policy.Refused, "no setup performed"):
                            admin.install(root / "app", git_path, ssh_path, "user", registry)
                    copy.assert_not_called()
                    write.assert_not_called()
                    self.assertFalse(native.calls)

    def test_fresh_install_creates_protection_before_copy_and_holds_exact_grant_handles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "TSaRPush"
            git_path, ssh_path = pathlib.Path(tmp) / "git.exe", pathlib.Path(tmp) / "ssh.exe"
            git_path.touch()
            ssh_path.touch()
            registry = registry_file(tmp)
            native = ACLWindows()
            effects, configs = [], {}
            svc = types.SimpleNamespace(SERVICE_AUTO_START=2, SC_MANAGER_CONNECT=1, SERVICE_CHANGE_CONFIG=2,
                SERVICE_CONFIG_DELAYED_AUTO_START_INFO=3,
                OpenSCManager=Mock(return_value=Mock()), OpenService=Mock(return_value=Mock()),
                ChangeServiceConfig2=Mock(side_effect=lambda *args: effects.append("delayed")),
                SetServiceObjectSecurity=lambda *args: effects.append("service_acl"))
            installer = Mock(side_effect=lambda *args, **kw: effects.append("install"))
            modules = {"win32api": Mock(), "win32con": native.con, "win32security": native.security,
                "win32service": svc, "win32serviceutil": types.SimpleNamespace(InstallService=installer)}
            def copy(*args, **kwargs):
                self.assertIn(str(root), native.created)
                self.assertIn(str(root / "app"), native.created)
                self.assertTrue(all(handle.Close.call_count == 0 for handle in native.handles))
                effects.append("copy")
            def write(path, body):
                self.assertIn(str(path.parent), native.created)
                self.assertTrue(all(handle.Close.call_count == 0 for handle in native.handles))
                configs[path.parent.name] = body
                effects.append("config")
            with patch.object(admin, "elevated"), patch.object(admin, "WINDOWS", True), \
                 patch.object(service, "ROOT", root), \
                 patch.dict(sys.modules, modules), patch.object(ipc, "windows", return_value=native.api), \
                 patch.object(ipc, "sid", side_effect=lambda account: "S-1-5-80-" +
                     ("1" if account.endswith("Broker") else "2" if account.endswith("Client") else "3")), \
                 patch.object(admin.shutil, "copytree", side_effect=copy), patch.object(admin, "write", side_effect=write):
                admin.install(root / "app", git_path, ssh_path, "user", registry)
            self.assertEqual(effects, ["copy", "install", "delayed", "service_acl", "install", "delayed", "service_acl", "config", "config"])
            self.assertEqual(installer.call_count, 2)
            # Automatic start, delayed, set on a handle that holds SERVICE_CHANGE_CONFIG as well as WRITE_DAC.
            self.assertTrue(all(call.kwargs["startType"] == 2 for call in installer.call_args_list))
            self.assertEqual([call.args[1:] for call in svc.ChangeServiceConfig2.call_args_list], [(3, True)] * 2)
            self.assertTrue(all(call.args[2] & 2 and call.args[2] & native.con.WRITE_DAC for call in svc.OpenService.call_args_list))
            creates = [call[1] for call in native.calls if call[0] == "create"]
            self.assertEqual(creates, [str(root), str(root / "app"), str(root / "broker"), str(root / "client")])
            grant_calls = [call[1] for call in native.calls if call[0] == "grant"]
            self.assertEqual([handle.path for handle in grant_calls], [str(root), str(root / "app")])
            for handle in native.handles:
                handle.Close.assert_called_once()
            self.assertTrue(all(call[3] & 4 == 0 for call in native.calls if call[0] == "open"))
            # Both configs carry the one registry path; no repos or rooms tables; the client holds a credential only.
            self.assertEqual(set(configs), {"broker", "client"})
            self.assertEqual(configs["broker"]["registry"], str(registry))
            self.assertEqual(configs["client"]["registry"], str(registry))
            for body in configs.values():
                self.assertNotIn("repos", body)
                self.assertNotIn("rooms", body)
            self.assertEqual(configs["broker"]["accounts"], {})
            self.assertEqual(configs["broker"]["clients"], {"machine_client": {"credential": configs["client"]["credential"]}})


class Fixture(unittest.TestCase):
    """Real store, registry and grants on isolated clocks; a mock engine and capture."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.clock = [100.0]
        self.utc = [1000.0]
        self.rooms = {"r1": A, "r2": B}
        self.dirs = {A: (1, 11), B: (1, 22), "C:\\work\\gamma": (1, 33)}
        self.accounts = {"acct1": {"owner": "Acme-Org", "fp": "k1"}}
        self.path = registry_file(self.root, self.rooms)
        self.db = store.Store(self.root / "audit.db", now=lambda: self.clock[0], utc=lambda: self.utc[0])
        self.addCleanup(self.db.close)
        self.reg = grants.Registry(self.path, lambda: self.clock[0])
        self.refs = {}
        self.grants = grants.Grants(self.db, self.reg, lambda: self.accounts, lambda path: self.dirs[path], lambda room: self.refs.get(room, ()))
        self.engine = Mock()
        self.engine.now.side_effect = lambda: self.clock[0]
        self.engine.root = self.root
        self.engine.stages.return_value = []
        self.engine.stage.return_value = self.root / "stage"
        self.engine.push.return_value = {"status": "accepted", "before_oid": "b" * 40, "after_oid": OID}
        self.capture = Mock()
        self.broker = service.Broker(self.db, self.grants, self.engine, capture=self.capture)

    def body(self, repo="repo", oid=OID, owner="acme-org", **extra):
        return {"owner": owner, "repo": repo, "commit_oid": oid, **extra}

    def approve(self, room="r1", repo="repo"):
        with self.assertRaisesRegex(policy.Refused, PENDING):
            self.grants.admit(room, "acme-org", repo, OID)
        ask = [a for a in self.grants.unsent() if a["scope"].room_id == room][-1]
        self.grants.prompt_sent(ask["request_id"], 7)
        return self.grants.consume(ask["request_id"], "approve", 7)

    def fire(self, room, body):
        jobs = []
        response = self.broker.submit(room, body, {}, jobs.append)
        return self.broker.execute(jobs[0]) if jobs else response

    def reload(self, rooms=None):
        if rooms is not None:
            self.rooms = rooms
            registry_file(self.root, rooms)
        self.clock[0] += grants.POLL_S
        self.reg.refresh(force=True)


class Branches(Fixture):
    OSPREY = "refs/heads/osprey"

    def test_an_enrolled_branch_with_an_expectation_reaches_the_engine_and_the_attempt_row(self):
        self.refs["r1"] = (self.OSPREY,)
        self.approve()
        for expect, pinned in (({"head": "b" * 40}, "b" * 40), ({"absent": True}, policy.ABSENT)):
            with self.subTest(expect=expect):
                self.engine.push.reset_mock()
                jobs = []
                pending = self.broker.submit("r1", self.body(ref=self.OSPREY, expect=expect), {}, jobs.append)
                self.assertEqual((pending["status"], pending["ref"]), ("pending", self.OSPREY))
                row = self.db.db.execute("SELECT ref, expect FROM attempts WHERE id=?", (pending["attempt_id"],)).fetchone()
                self.assertEqual((row["ref"], row["expect"]), (self.OSPREY, pinned))
                self.broker.execute(jobs[0])
                self.assertEqual((self.engine.push.call_args.kwargs["ref"], self.engine.push.call_args.kwargs["expect"]),
                                 (self.OSPREY, pinned))

    def test_main_stays_the_default_and_takes_an_optional_expectation(self):
        self.approve()
        for extra, expect in (({}, None), ({"ref": policy.MAIN}, None), ({"expect": {"head": "b" * 40}}, "b" * 40)):
            with self.subTest(extra=extra):
                self.engine.push.reset_mock()
                self.fire("r1", self.body(**extra))
                self.assertEqual((self.engine.push.call_args.kwargs["ref"], self.engine.push.call_args.kwargs["expect"]), (policy.MAIN, expect))

    def test_a_branch_that_is_not_enrolled_for_the_room_is_refused_before_any_job(self):
        self.refs["r1"] = (self.OSPREY,)
        self.approve()
        self.refs["r2"] = ("refs/heads/other",)
        for ref in ("refs/heads/other", "refs/heads/backup"):
            with self.subTest(ref=ref):
                jobs = []
                result = self.broker.submit("r1", self.body(ref=ref, expect={"absent": True}), {}, jobs.append)
                self.assertEqual((result["status"], result["reason"], jobs), ("refused", "branch not enrolled for this room", []))
        self.engine.push.assert_not_called()

    def test_malformed_branch_requests_are_refused_by_name(self):
        self.refs["r1"] = (self.OSPREY,)
        self.approve()
        gone = {"absent": True}
        for extra in ({"ref": self.OSPREY}, {"ref": "refs/tags/v1", "expect": gone}, {"ref": "+" + self.OSPREY, "expect": gone},
                      {"ref": self.OSPREY + ":refs/heads/main", "expect": gone}, {"ref": "", "expect": gone}, {"ref": None, "expect": gone},
                      {"ref": self.OSPREY, "expect": {"head": "x"}}, {"ref": self.OSPREY, "expect": "absent"},
                      {"ref": self.OSPREY, "expect": gone, "force": True}, {"delete": True}):
            with self.subTest(extra=extra):
                jobs = []
                result = self.broker.submit("r1", self.body(**extra), {}, jobs.append)
                self.assertEqual((result["status"], jobs), ("refused", []))
        self.engine.push.assert_not_called()

    def test_an_enrollment_change_between_submit_and_execution_stops_the_push(self):
        self.refs["r1"] = (self.OSPREY,)
        self.approve()
        jobs = []
        self.broker.submit("r1", self.body(ref=self.OSPREY, expect={"absent": True}), {}, jobs.append)
        self.refs["r1"] = ()
        result = self.broker.execute(jobs[0])
        self.assertEqual(result["status"], "refused")
        self.engine.push.assert_not_called()


class ReadHead(Fixture):
    def read(self, deadline=None):
        return self.broker.read_head("r1", {"owner": "acme-org", "repo": "repo"}, {}, time.monotonic() + 10 if deadline is None else deadline)

    def test_the_engine_read_stops_short_of_the_reply_deadline(self):
        self.approve()
        self.engine.remote_head.return_value = OID
        deadline = time.monotonic() + 10
        self.assertEqual(self.read(deadline)["status"], "head")
        self.assertEqual(self.engine.remote_head.call_args.args[3], deadline - service.READ_HEADROOM_S)

    def test_a_timed_out_read_answers_failed_timeout_and_is_audited(self):
        self.approve()
        self.engine.remote_head.side_effect = policy.Refused("attempt bounded timeout")
        answer = self.read()
        self.assertEqual((answer["status"], answer["reason"]), ("failed", "timeout"))
        row = self.db.db.execute("SELECT status, reason FROM reads").fetchone()
        self.assertEqual((row["status"], row["reason"]), ("failed", "timeout"))

    def test_an_expired_deadline_is_a_named_refusal_never_failed(self):
        self.approve()
        with self.assertRaisesRegex(policy.Refused, "deadline expired"):
            self.read(time.monotonic() - 1)
        self.engine.remote_head.assert_not_called()
        self.assertEqual(self.db.db.execute("SELECT status FROM reads").fetchone()["status"], "refused")


class EnrolledBranchTable(unittest.TestCase):
    def test_the_table_is_validated_whole_and_main_is_never_enrolled(self):
        self.assertEqual(service.ref_rows(None), {})
        self.assertEqual(service.ref_rows({"r1": ["refs/heads/b", "refs/heads/a"]}), {"r1": ("refs/heads/a", "refs/heads/b")})
        for bad in ([], "x", {"r1": []}, {"r1": "refs/heads/a"}, {"r1": ["refs/heads/a", "refs/heads/a"]}, {"r1": [policy.MAIN]},
                    {"r1": ["refs/tags/v1"]}, {"r1": ["+refs/heads/a"]}, {"bad room": ["refs/heads/a"]},
                    {"r1": [{}]}, {"r1": [[]]}, {"r1": [None]}, {"r1": [5]}, {"r1": ["refs/heads/a", {}]},      # unhashable or non-string elements
                    {"r1": ["refs/heads/%d" % n for n in range(service.MAX_REFS + 1)]}):
            with self.subTest(bad=bad), self.assertRaises(policy.Refused):
                service.ref_rows(bad)

    def test_the_account_loader_serves_the_table_and_a_bad_config_fails_closed_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "config.json"
            accounts = {"acct1": {"owner": "Acme-Org", "key": "C:\\k"}}
            path.write_text(json.dumps({"accounts": accounts, "refs": {"r1": ["refs/heads/osprey"]}}), encoding="utf-8")
            loader = service.Accounts(path)
            self.assertEqual((loader.refs_for("r1"), loader.refs_for("r2"), loader.error), (("refs/heads/osprey",), (), None))
            for body in ({"accounts": accounts, "refs": {"r1": [policy.MAIN]}}, [], "text", 5, None):
                with self.subTest(body=body):
                    path.write_text(json.dumps(body), encoding="utf-8")
                    loader.refresh(force=True)
                    self.assertEqual((loader.rows, loader.refs_for("r1")), ({}, ()))
                    self.assertTrue(loader.error)


    def test_a_good_loader_that_meets_an_unhashable_refs_element_clears_both_tables_and_refuses_the_next_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "config.json"
            accounts = {"acct1": {"owner": "Acme-Org", "key": "C:\\k"}}
            path.write_text(json.dumps({"accounts": accounts, "refs": {"r1": ["refs/heads/osprey"]}}), encoding="utf-8")
            loader = service.Accounts(path)
            self.assertEqual((sorted(loader.view()), loader.refs_for("r1")), (["acct1"], ("refs/heads/osprey",)))
            path.write_text(json.dumps({"accounts": accounts, "refs": {"r1": [{}]}}), encoding="utf-8")
            loader.refresh(force=True)
            self.assertEqual((loader.rows, loader.refs_for("r1")), ({}, ()))      # a call inside the poll interval finds no old authority
            with self.assertRaises(policy.Refused):
                loader.view()


class Dispatch(Fixture):
    def test_no_grant_files_one_ask_and_a_durable_refusal_without_dispatch(self):
        result = self.fire("r1", self.body())
        self.assertEqual(result["status"], "refused")
        self.assertRegex(result["reason"], PENDING)
        self.assertEqual(result["completion_session_state"], "not-admitted")
        self.assertEqual(len(self.grants.unsent()), 1)
        self.assertEqual(len(self.db.outbox()), 2)
        self.capture.assert_not_called()
        self.engine.push.assert_not_called()
        self.fire("r1", self.body(oid="b" * 40))
        self.assertEqual(len(self.grants.unsent()), 1)  # same scope: still the one ask

    def test_live_grant_admits_without_a_tap_and_pins_the_destination(self):
        grant = self.approve()
        jobs = []
        pending = self.broker.submit("r1", self.body(), {}, jobs.append)
        self.assertEqual((pending["status"], pending["destination"], pending["durable"]), ("pending", "acme-org/repo", True))
        self.assertEqual(jobs[0]["grant"]["grant_id"], grant["grant_id"])
        row = self.db.db.execute("SELECT * FROM attempts WHERE id=?", (pending["attempt_id"],)).fetchone()
        self.assertEqual((row["grant_id"], row["owner"], row["account"], row["workspace"]),
                         (grant["grant_id"], "acme-org", "acct1", A))
        self.assertEqual(json.loads(row["directory_id"]), [1, 11])
        self.assertEqual(row["registry_digest"], self.reg.digest)
        # An unrelated registry change moves the digest, which is audit data only: the push still executes.
        self.dirs["C:\\work\\gamma"] = (1, 33)
        self.reload(dict(self.rooms, r3="C:\\work\\gamma"))
        self.assertNotEqual(row["registry_digest"], self.reg.digest)
        result = self.broker.execute(jobs[0])
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["completion_session_state"], "active")
        dest = self.engine.push.call_args.args[0]
        self.assertEqual((dest.room_id, dest.owner, dest.repo, dest.account, dest.workspace, dest.directory_id),
                         ("r1", "acme-org", "repo", "acct1", pathlib.Path(A), (1, 11)))
        self.assertEqual(self.capture.call_args.args[0], pathlib.Path(A) / "_scratch" / "push-bundles" / "repo" / (OID + ".bundle"))

    def test_bound_room_refuses_another_destination_even_with_a_live_grant(self):
        self.approve()
        result = self.fire("r1", self.body(repo="other"))
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["reason"], "room is bound to acme-org/repo")
        self.capture.assert_not_called()

    def test_unknown_room_and_unknown_owner_refuse_by_name(self):
        for room, owner, reason in (("nobody", "acme-org", "room not in registry"),
                                    ("r1", "stranger", "owner has no enrolled credential")):
            with self.subTest(room=room, owner=owner):
                result = self.fire(room, self.body(owner=owner))
                self.assertEqual((result["status"], result["reason"]), ("refused", reason))
        self.capture.assert_not_called()
        self.engine.push.assert_not_called()

    def test_unknown_keys_are_scrubbed_from_durable_refusals_without_dispatch(self):
        grant = self.approve()
        for label, key in (("ordinary", "force"), ("long", "caller_" + "x" * 5000),
                           ("control", "caller\n\r\t\x00text"), ("credential", "credential_text_do_not_echo")):
            with self.subTest(case=label):
                enqueue = Mock()
                before = self.db.db.execute("SELECT count(*) FROM attempts").fetchone()[0]
                result = self.broker.submit("r1", dict(self.body(), **{key: "caller_value_do_not_echo"}), {}, enqueue)
                self.assertEqual(result["status"], "refused")
                self.assertEqual(result["reason"], "request fields missing or unknown")
                self.assertIsNone(result["dispatched_utc"])
                self.assertEqual((result["destination"], result["commit_oid"]), ("acme-org/repo", OID))
                stored = self.db.db.execute("SELECT result FROM attempts WHERE id=?", (result["attempt_id"],)).fetchone()[0]
                self.assertEqual(json.loads(stored), result)
                self.assertEqual(self.db.db.execute("SELECT count(*) FROM attempts").fetchone()[0], before + 1)
                rows = [row for row in self.db.outbox() if row["attempt"] == result["attempt_id"]]
                self.assertEqual({row["sink"] for row in rows}, {"room", "phone"})
                for text in (stored, *(row["body"] for row in rows)):
                    self.assertEqual(json.loads(text), result)
                    self.assertNotIn(key, text)
                    self.assertNotIn("caller_value_do_not_echo", text)
                self.assertEqual(self.grants.admit("r1", "acme-org", "repo", OID)["grant_id"], grant["grant_id"])
                enqueue.assert_not_called()
                self.capture.assert_not_called()
                self.engine.push.assert_not_called()

    def test_expired_request_audited_without_copy_git_or_prompt(self):
        self.approve()
        enqueue = Mock()
        result = self.broker.submit("r1", self.body(), {}, enqueue, deadline=service.time.monotonic() - 1)
        self.assertEqual((result["status"], result["reason"]), ("refused", "push submit deadline expired"))
        enqueue.assert_not_called()
        self.capture.assert_not_called()
        self.engine.push.assert_not_called()

    def test_revocation_after_staging_prevents_push(self):
        self.approve()
        def stage(*args):
            self.grants.revoke()
            return self.root / "stage"
        self.engine.stage.side_effect = stage
        result = self.fire("r1", self.body())
        self.assertEqual(result["status"], "refused")
        self.engine.push.assert_not_called()

    def test_relevant_scope_change_before_dispatch_refuses_by_name(self):
        for label, change, reason in (
                ("workspace", lambda: self.reload(dict(self.rooms, r1="C:\\work\\gamma")), "grant revoked: scope changed"),
                ("directory", lambda: (self.dirs.__setitem__(A, (1, 99)), self.reload()), "grant revoked: scope changed"),
                ("credential", lambda: (self.accounts["acct1"].__setitem__("fp", "k2"), self.reload()),
                 "grant revoked: account removed or credential replaced")):
            with self.subTest(change=label):
                self.dirs = {A: (1, 11), B: (1, 22), "C:\\work\\gamma": (1, 33)}
                self.accounts["acct1"]["fp"] = "k1"
                self.reload({"r1": A, "r2": B})
                self.approve()
                jobs = []
                self.broker.submit("r1", self.body(), {}, jobs.append)
                change()
                result = self.broker.execute(jobs[0])
                self.assertEqual((result["status"], result["reason"]), ("refused", reason))
                self.assertEqual(result["completion_session_state"], "revoked")
                self.capture.assert_not_called()
                self.engine.push.assert_not_called()

    def test_expiry_while_queued_refuses_before_capture(self):
        self.approve()
        @contextlib.contextmanager
        def queued():
            self.clock[0] += grants.GRANT_S
            yield
        self.broker.locks["r1"] = queued()
        result = self.fire("r1", self.body())
        self.assertEqual(result["status"], "refused")
        self.assertIn("expired", result["reason"])
        self.assertEqual(result["completion_session_state"], "expired")
        self.capture.assert_not_called()

    def test_completion_records_actual_expiry_and_revocation_after_dispatch(self):
        for expected in ("expired", "revoked"):
            with self.subTest(expected=expected):
                self.approve()
                change = ((lambda: self.clock.__setitem__(0, self.clock[0] + grants.GRANT_S)) if expected == "expired"
                          else self.grants.revoke)
                def push(dest, commit, stage, check, dispatch, deadline, ref=None, expect=None):
                    check()
                    dispatch()
                    change()
                    return {"status": "accepted", "before_oid": "b" * 40, "after_oid": OID}
                self.engine.push.side_effect = push
                result = self.fire("r1", self.body())
                self.assertEqual(result["status"], "accepted")
                self.assertEqual(result["completion_session_state"], expected)
                self.assertIsNotNone(result["dispatched_utc"])
                self.assertGreaterEqual(result["completed_utc"], result["dispatched_utc"])
                self.grants.reset_room("r1")
                self.reload()

    def test_a_replaced_grant_cannot_execute_the_old_attempt(self):
        old = self.approve()
        jobs = []
        pending = self.broker.submit("r1", self.body(), {}, jobs.append)
        self.assertEqual(pending["status"], "pending")
        self.assertEqual([a["id"] for a in self.db.unfinished()], [pending["attempt_id"]])
        self.grants.revoke()
        new = self.approve()
        self.assertNotEqual(old["grant_id"], new["grant_id"])
        result = self.broker.execute(jobs[0])
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["reason"], "original approval grant changed; fresh submission required")
        self.capture.assert_not_called()
        self.engine.push.assert_not_called()

    def test_reject_files_unknown_rooms_under_unknown(self):
        for room in ([], {}, None, 7, True, "bad/identity", "nobody", "unknown", "r1"):
            with self.subTest(room=room):
                before = self.db.db.execute("SELECT count(*) FROM attempts").fetchone()[0]
                result = self.broker.reject(room, self.body(), "invalid enrolled id")
                # r1 is in the registry only after a refresh has read it.
                self.assertIn(result["room_id"], ("unknown", "r1"))
                self.assertEqual((result["status"], result["reason"]), ("refused", "invalid enrolled id"))
                self.assertIsNone(result["dispatched_utc"])
                self.assertEqual(self.db.db.execute("SELECT count(*) FROM attempts").fetchone()[0], before + 1)
                rows = [row for row in self.db.outbox() if row["attempt"] == result["attempt_id"]]
                self.assertEqual({row["sink"] for row in rows}, {"room", "phone"})
        self.reg.refresh(force=True)
        self.assertEqual(self.broker.reject("r1", {}, "x")["room_id"], "r1")
        self.capture.assert_not_called()
        self.engine.push.assert_not_called()

    def test_recovery_maps_actual_native_spawn_failure_without_push_or_grant_reconstruction(self):
        for fault, observed in (("create", None), ("assign", None), (None, OID)):
            with self.subTest(fault=fault):
                attempt = self.db.begin("r1", self.body(), {})
                self.db.pin(attempt, "g", grants.Scope("r1", "acme-org", "repo", "acct1", A, (1, 11)), "d")
                self.db.dispatched(attempt)
                engine = git.Engine(self.root, GIT_EXE, SSH_EXE, self.root / "hosts",
                                    {"acct1": self.root / "unused"}, now=lambda: self.clock[0])
                broker = service.Broker(self.db, self.grants, engine, capture=self.capture)
                output = OID + "\trefs/heads/main\n" if observed else ""
                with WindowsLaunch(fault, output) as native, \
                     patch.object(engine, "push") as push, patch.object(self.grants, "admit") as admit, \
                     patch.object(self.grants, "consume") as consume, patch.object(self.db, "dispatched") as dispatch:
                    self.assertIsNone(broker.recover())
                rows = [row for row in self.db.outbox() if row["attempt"] == attempt]
                self.assertEqual({row["sink"] for row in rows}, {"room", "phone"})
                result = json.loads(rows[0]["body"])
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["after_oid"], observed)
                self.assertEqual(result["readback"], "observed" if observed else "unavailable")
                self.assertEqual(result["reason"], "broker restarted; read-only reconciliation, no push retry")
                self.assertFalse(self.db.unfinished())
                self.assertEqual(len(native.calls), 1)
                self.assertIn("ls-remote", native.calls[0])
                self.assertIn("git@github.com:acme-org/repo.git", native.calls[0])
                self.assertNotIn("push", native.calls[0])
                for mocked in (push, admit, consume, dispatch, self.capture):
                    mocked.assert_not_called()

    def test_restart_recovery_delivers_outbox_and_retry_deduplicates_room_receipt(self):
        from room import db as room_db, push_client
        from room.store import Store as RoomStore
        attempt = self.db.begin("r1", self.body(), {})
        self.db.pin(attempt, "g", grants.Scope("r1", "acme-org", "repo", "acct1", A, (1, 11)), "d")
        self.db.dispatched(attempt)
        self.engine.head.return_value = OID
        self.broker.recover()
        self.assertEqual(self.engine.head.call_args.args[-1], "refs/heads/main")        # an attempt with no pinned ref reads back main
        self.engine.push.assert_not_called()
        self.assertEqual(len(self.db.outbox()), 2)
        log = room_db.Log(self.root / "room.db")
        self.addCleanup(log.close)
        config = self.root / "client.json"
        config.write_text("{}")
        fail = [True]
        def transport(message):
            if message["op"] == "poll":
                return {"events": [r for r in self.db.outbox() if r["sink"] == "room"], "phone_error": None}
            if fail[0]:
                fail[0] = False
                raise policy.Refused("ack transport lost")
            body = message["body"]
            self.db.ack(body["event_id"], body["receipt"])
            return {"acked": body["event_id"]}
        client = push_client.Client(log, RoomStore(), "arc", "r1", config, transport=transport)
        client.config = Mock(return_value={"room_id": "r1", "credential": "isolated"})
        with self.assertRaisesRegex(policy.Refused, r"^push broker mirror unavailable \(ack: refused\); delivery status unknown$"):
            client.pass_()
        self.assertEqual(len(log.since(0)), 1)
        self.assertEqual(len(self.db.outbox()), 2)
        client.pass_()
        self.assertEqual(len(log.since(0)), 1)
        self.assertEqual([r["sink"] for r in self.db.outbox()], ["phone"])


class StagePrune(Fixture):
    """P23-245: a stage goes once its result is committed, at the push or at the next start. Real stage listing and removal."""

    def setUp(self):
        super().setUp()
        self.real = git.Engine(self.root, GIT_EXE, SSH_EXE, self.root / "hosts", {})
        self.engine.stages.side_effect = self.real.stages
        self.engine.prune.side_effect = self.real.prune
        self.warn = Mock()
        self.broker = service.Broker(self.db, self.grants, self.engine, capture=self.capture, warn=self.warn)

    def unfinished(self):
        attempt = self.db.begin("r1", self.body(), {})
        self.db.pin(attempt, "g", grants.Scope("r1", "acme-org", "repo", "acct1", A, (1, 11)), "d")
        self.db.dispatched(attempt)
        (self.root / attempt / "repo.git").mkdir(parents=True)
        return attempt

    def test_every_recorded_outcome_removes_its_stage_only_after_result_and_outbox(self):
        self.approve()
        seen = []
        def prune(attempt):
            seen.append((self.db.terminal(attempt), any(r["attempt"] == attempt for r in self.db.outbox()),
                         (self.root / attempt).is_dir()))
            self.real.prune(attempt)
        self.engine.prune.side_effect = prune
        for fault, status in ((None, "accepted"), (policy.Refused("bundle refused"), "refused"), (RuntimeError("x"), "failed")):
            with self.subTest(status=status):
                self.capture.side_effect = fault
                result = self.fire("r1", self.body())
                self.assertEqual(result["status"], status)
                self.assertFalse((self.root / result["attempt_id"]).exists())
        self.assertEqual(seen, [(True, True, True)] * 3)
        self.warn.assert_not_called()

    def test_a_result_that_cannot_be_committed_keeps_its_stage(self):
        self.approve()
        jobs = []
        pending = self.broker.submit("r1", self.body(), {}, jobs.append)
        with patch.object(self.db, "finish", side_effect=sqlite3.OperationalError("disk I/O error")), \
             self.assertRaises(sqlite3.OperationalError):
            self.broker.execute(jobs[0])
        self.assertTrue((self.root / pending["attempt_id"]).is_dir())
        self.engine.prune.assert_not_called()

    def test_recovery_reads_back_from_the_stage_before_pruning_only_known_finished_ones(self):
        attempt = self.unfinished()
        finished = self.db.begin("r1", self.body(), {})
        self.db.finish(finished, "refused", "x")
        unknown = "f" * 32
        for name in (finished, unknown, "empty-hooks"):
            (self.root / name).mkdir()
        def head(stage, *args):
            self.assertTrue(stage.is_dir())
            return OID
        self.engine.head.side_effect = head
        self.broker.recover()
        self.engine.head.assert_called_once()
        self.assertEqual([(self.root / n).exists() for n in (attempt, finished, unknown, "empty-hooks")], [False, False, True, True])
        self.warn.assert_not_called()

    def test_a_failed_removal_or_warning_keeps_the_recorded_push_result(self):
        self.approve()
        self.engine.prune.side_effect = OSError("SENTINEL C:\\broker\\acct1.key")
        self.engine.push.side_effect = lambda *args, **kwargs: {"status": "accepted"}      # execute pops from the receipt
        for sink in (None, RuntimeError("no event log")):
            with self.subTest(sink=sink):
                self.warn.reset_mock()
                self.warn.side_effect = sink
                result = self.fire("r1", self.body())
                self.assertEqual(result["status"], "accepted")
                stored = self.db.db.execute("SELECT result FROM attempts WHERE id=?", (result["attempt_id"],)).fetchone()[0]
                self.assertEqual(json.loads(stored), result)
                self.warn.assert_called_once_with(service.STAGE_WARNING)

    def test_neither_a_stuck_stage_a_failed_listing_nor_a_failed_warning_stops_recovery(self):
        self.warn.side_effect = RuntimeError("no event log")
        for fault in ("prune", "stages"):
            with self.subTest(fault=fault):
                self.unfinished()
                self.warn.reset_mock()
                getattr(self.engine, fault).side_effect = OSError("denied")
                self.engine.head.return_value = OID
                self.assertIsNone(self.broker.recover())
                self.assertEqual(self.db.unfinished(), [])
                self.warn.assert_called_once_with(service.STAGE_WARNING)

    def test_the_default_warning_is_a_windows_application_log_line(self):
        sink = Mock()
        with patch.dict(sys.modules, {"servicemanager": sink}):
            service.Broker(self.db, self.grants, self.engine).warn(service.STAGE_WARNING)
        sink.LogWarningMsg.assert_called_once_with(service.STAGE_WARNING)


class Accounts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "config.json"
        self.clock = [0.0]

    def write(self, accounts):
        self.path.write_text(json.dumps({"accounts": accounts}), encoding="utf-8")

    def make(self):
        return service.Accounts(self.path, now=lambda: self.clock[0])

    def test_account_rows_name_the_owner_and_key_shape(self):
        self.assertEqual(service.account_rows({"a1": {"owner": "Acme-Org", "key": "K"}}), {"a1": {"owner": "acme-org", "key": "K"}})
        for raw, text in (({"a1": "C:\\old.key"}, "account entry needs owner and key"),
                          ({"a1": {"owner": "o"}}, "account entry needs owner and key"),
                          ({"a1": {"owner": "o", "key": "K", "x": 1}}, "account entry needs owner and key"),
                          ({"a1": {"owner": "o", "key": "K"}, "a2": {"owner": "O", "key": "L"}}, "one enrolled account per owner"),
                          ([], "broker accounts malformed")):
            with self.subTest(raw=raw), self.assertRaisesRegex(policy.Refused, text):
                service.account_rows(raw)

    def test_view_reloads_when_config_changes_and_reports_the_credential_fingerprint(self):
        key = pathlib.Path(self.tmp.name) / "a1.key"
        key.write_bytes(b"one")
        self.write({"a1": {"owner": "o", "key": str(key)}})
        accounts = self.make()
        first = accounts.view()["a1"]
        self.assertEqual(first["owner"], "o")
        key.write_bytes(b"two!")
        self.clock[0] += grants.POLL_S
        self.assertNotEqual(accounts.view()["a1"]["fp"], first["fp"])
        self.write({"a1": {"owner": "p", "key": str(key)}})
        self.clock[0] += grants.POLL_S
        self.assertEqual(accounts.view()["a1"]["owner"], "p")
        self.assertEqual(accounts.get("a1"), str(key))

    def test_a_bad_file_fails_closed_with_the_named_error(self):
        self.write({"a1": {"owner": "o", "key": "K"}})
        accounts = self.make()
        self.assertIn("a1", accounts.view())
        self.write({"a1": "C:\\old.key"})
        self.clock[0] += grants.POLL_S
        with self.assertRaisesRegex(policy.Refused, "^account entry needs owner and key; re-run admin account$"):
            accounts.view()
        self.assertIsNone(accounts.get("a1"))
        self.assertEqual(accounts.error, "account entry needs owner and key; re-run admin account")
        self.write({"a1": {"owner": "o", "key": "K"}})
        self.clock[0] += grants.POLL_S
        self.assertIn("a1", accounts.view())
        self.assertIsNone(accounts.error)
        self.path.write_text("{broken", encoding="utf-8")
        self.clock[0] += grants.POLL_S
        with self.assertRaises(policy.Refused):
            accounts.view()
        self.path.unlink()
        self.clock[0] += grants.POLL_S
        with self.assertRaisesRegex(policy.Refused, "broker accounts unreadable"):
            accounts.view()

    def test_admission_names_a_bad_account_file_not_owner_unavailable(self):
        directory = pathlib.Path(self.tmp.name)
        self.write({"a1": "C:\\old.key"})
        accounts = self.make()
        db = store.Store(directory / "audit.db", now=lambda: self.clock[0])
        self.addCleanup(db.close)
        rooms = registry_file(directory, {"r1": A})
        g = grants.Grants(db, grants.Registry(rooms, lambda: self.clock[0]), accounts.view, lambda path: (1, 1))
        with self.assertRaisesRegex(policy.Refused, "^account entry needs owner and key; re-run admin account$"):
            g.admit("r1", "o", "repo", OID)


class RuntimeRequests(Fixture):
    """BrokerRuntime.request, the push client's operations, on a runtime built without services."""

    def setUp(self):
        super().setUp()
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({"accounts": {"acct1": {"owner": "acme-org", "key": str(self.root / "k")}}}))
        runtime = service.BrokerRuntime.__new__(service.BrokerRuntime)
        runtime.stop = threading.Event()
        runtime.cfg = {"clients": {"c": {"credential": "isolated"}}}
        runtime.db, runtime.grants, runtime.broker = self.db, self.grants, self.broker
        runtime.accounts = service.Accounts(self.config, now=lambda: self.clock[0])
        runtime.queue, runtime.bot = Mock(), Mock(edit_error=None)
        runtime._bot_lock = threading.RLock()
        runtime.bot_error = runtime.error = None
        self.runtime = runtime

    def message(self, op, room="r1", body=None):
        return {"op": op, "room_id": room, "body": {} if body is None else body, "actor": {},
                "deadline": service.time.monotonic() + 10}

    def finished(self, room):
        return self.db.finish(self.db.begin(room, self.body(), {}), "refused", "x")

    def test_a_failed_prompt_edit_survives_other_success_and_each_reopen_retries_it_once_as_an_edit(self):
        for request, room, message in (("a" * 32, "r1", 7), ("b" * 32, "r2", 8)):
            body = dict(attempt_id=request, room_id=room, status="approved", destination="acme-org/repo",
                        commit_oid=OID, reason="approved for 24 hours", message_id=message)
            with self.db.db:
                self.db.db.execute("INSERT INTO outbox(id,attempt,sink,body) VALUES(?,?,?,?)",
                                   (request + ":prompt", request, "prompt", json.dumps(body)))
        calls = []
        def api(token, method, params):
            if method == "getUpdates":
                self.runtime.stop.set()
                return []
            calls.append((method, params["message_id"]))
            if params["message_id"] == 7:
                raise policy.Refused("fixture outage")
            return True
        def deliver():
            self.runtime.stop.clear()
            self.runtime._background_locked()
        def rows():
            return [tuple(r) for r in self.db.db.execute("SELECT receipt,delivery_error FROM outbox ORDER BY rowid")]
        first = [("editMessageText", 7), ("editMessageText", 8)]
        failed = [(None, "prompt_edit_failed"), ("8", None)]
        self.runtime.bot = telegram.Bot(self.grants, "fixture", 7, api=api)
        deliver()
        deliver()                                       # this open: the refused row is left alone
        self.assertEqual((calls, rows()), (first, failed))
        self.assertIsNone(self.runtime.bot.edit_error)
        self.assertIsNotNone(self.runtime.request(self.message("poll"))["phone_error"])
        self.assertIsNone(self.runtime.request(self.message("poll", room="r2"))["phone_error"])
        again = store.Store(self.root / "audit.db")
        self.addCleanup(again.close)
        self.runtime.db = again
        self.assertEqual(rows(), [(None, None), ("8", None)])          # the open clears only the unreceipted mark
        deliver()
        deliver()
        self.assertEqual((calls, rows()), (first + [("editMessageText", 7)], failed))   # one edit of the same message
        self.assertIsNotNone(self.runtime.request(self.message("poll"))["phone_error"])
        self.assertEqual((self.grants.grants, self.grants.unsent()), ({}, []))

    def test_unlock_and_unknown_operations_are_refused(self):
        for op in ("unlock", "unbind", "register", ""):
            with self.subTest(op=op), self.assertRaisesRegex(policy.Refused, "^unknown push client operation$"):
                self.runtime.request(self.message(op))

    def test_poll_and_ack_keep_the_room_filter(self):
        mine, other = self.finished("r1"), self.finished("r2")
        events = self.runtime.request(self.message("poll"))["events"]
        self.assertEqual({json.loads(e["body"])["attempt_id"] for e in events}, {mine["attempt_id"]})
        with self.assertRaisesRegex(policy.Refused, "mirror event not enrolled for room"):
            self.runtime.request(self.message("ack", body={"event_id": other["attempt_id"] + ":room", "receipt": "room:1"}))
        done = self.runtime.request(self.message("ack", body={"event_id": mine["attempt_id"] + ":room", "receipt": "room:1"}))
        self.assertEqual(done, {"acked": mine["attempt_id"] + ":room"})

    def test_an_ack_naming_an_unhashable_event_is_refused_and_the_service_serves_the_next_one(self):
        event = self.finished("r1")["attempt_id"] + ":room"
        send = self.serve([self.message("ack", body={"event_id": [], "receipt": "room:1"}),
                           self.message("ack", body={"event_id": {}, "receipt": "room:1"}),
                           self.message("poll")])
        replies = [call.args[1] for call in send.call_args_list[1:]]
        self.assertEqual(replies[:2], [{"error": "mirror event not enrolled for room"}] * 2)
        self.assertEqual([row["id"] for row in replies[2]["result"]["events"]], [event])        # still unacked, and still served

    def test_grant_extend_adds_to_the_asking_rooms_grant_and_answers_a_refusal_as_a_result(self):
        self.approve()
        self.approve("r2", "other")
        expiry = lambda room: self.grants.control(room)["grant"]["expires_utc"]
        shown, other = expiry("r1"), expiry("r2")
        body = {"hours": 4, "expires_utc": shown}
        self.assertEqual(self.runtime.request(self.message("grant_extend", body=body)),
                         {"status": "extended", "room_id": "r1", "hours": 4, "expires_utc": shown + 4 * 3600})
        self.assertEqual(self.runtime.request(self.message("grant_extend", body=body)),
                         {"status": "refused", "room_id": "r1", "hours": 4, "reason": grants.ROOM_ADD_REFUSALS["changed"]})
        self.assertEqual((expiry("r1"), expiry("r2")), (shown + 4 * 3600, other))

    def test_grant_extend_takes_exactly_hours_and_a_finite_shown_expiry(self):
        self.approve()
        shown = self.grants.control("r1")["grant"]["expires_utc"]
        for body, text in (({"hours": 4}, "request fields missing or unknown"),
                           ({"hours": 4, "expires_utc": shown, "room_id": "r2"}, "request fields missing or unknown"),
                           *(({"hours": 4, "expires_utc": bad}, "^invalid grant extension$") for bad in (None, True, "1", float("nan"), float("inf")))):
            with self.subTest(body=body), self.assertRaisesRegex(policy.Refused, text):
                self.runtime.request(self.message("grant_extend", body=body))
        for huge in (10 ** 400, -(10 ** 400)):      # finite, so it reaches the compare, where no grant's expiry matches it
            reply = self.runtime.request(self.message("grant_extend", body={"hours": 4, "expires_utc": huge}))
            self.assertEqual((reply["status"], reply["reason"]), ("refused", grants.ROOM_ADD_REFUSALS["changed"]))
        self.assertEqual(self.grants.control("r1")["grant"]["expires_utc"], shown)

    def test_poll_reports_the_phone_side_error_that_applies(self):
        self.assertIsNone(self.runtime.request(self.message("poll"))["phone_error"])
        with self.assertRaises(policy.Refused):
            self.grants.admit("r1", "acme-org", "repo", OID)
        ask = self.grants.unsent()[0]
        self.grants.prompt_failed(ask["request_id"])
        self.assertEqual(self.runtime.request(self.message("poll"))["phone_error"],
                         "approval prompt delivery failed; the next push re-sends it")
        self.assertIsNone(self.runtime.request(self.message("poll", room="r2"))["phone_error"])
        self.runtime.bot.edit_error = "approval message edit failed; the decision stands"      # a failed prompt edit shows to every room
        self.assertEqual(self.runtime.request(self.message("poll", room="r2"))["phone_error"], self.runtime.bot.edit_error)
        self.runtime.bot.edit_error = None
        self.runtime.error = "approval or mirror worker failed; no automatic grant"
        self.runtime.bot_error = "approval bot unavailable; service restart required"
        self.assertEqual(self.runtime.request(self.message("poll"))["phone_error"], self.runtime.bot_error)

    def test_poll_carries_only_this_rooms_control_view_and_a_failed_snapshot_is_its_own_value(self):
        with self.assertRaises(policy.Refused):
            self.grants.admit("r1", "acme-org", "repo", OID)
        mine = self.runtime.request(self.message("poll"))
        self.assertEqual(mine["control"]["room_id"], "r1")
        self.assertEqual(len(mine["control"]["pending"]), 1)
        self.assertEqual(self.runtime.request(self.message("poll", room="r2"))["control"]["pending"], [])
        with patch.object(self.grants, "control", side_effect=RuntimeError("fixture")):
            broken = self.runtime.request(self.message("poll"))
        self.assertEqual(broken["control"], {"unavailable": "broker control snapshot failed"})
        self.assertIn("events", broken)                                           # the event mirror and its error field are untouched
        self.assertIn("phone_error", broken)

    def test_accounts_answers_label_and_owner_only_and_takes_no_body(self):
        answer = self.runtime.request(self.message("accounts"))
        self.assertEqual(answer, {"accounts": [{"label": "acct1", "owner": "acme-org"}]})
        self.assertNotIn(str(self.root / "k"), json.dumps(answer))               # no key path, no fingerprint
        with self.assertRaisesRegex(policy.Refused, "request fields missing or unknown"):
            self.runtime.request(self.message("accounts", body={"owner": "x"}))

    def test_accounts_fails_closed_on_a_bad_file_and_recovers_with_it(self):
        self.config.write_text(json.dumps({"accounts": {"acct1": "C:\\old.key"}}))
        self.clock[0] += grants.POLL_S
        with self.assertRaisesRegex(policy.Refused, "^account entry needs owner and key; re-run admin account$"):
            self.runtime.request(self.message("accounts"))
        self.config.write_text(json.dumps({"accounts": {"acct1": {"owner": "acme-org", "key": str(self.root / "k")}}}))
        self.clock[0] += grants.POLL_S
        self.assertEqual(self.runtime.request(self.message("accounts"))["accounts"][0]["label"], "acct1")

    def test_poll_names_a_bad_account_file(self):
        self.config.write_text(json.dumps({"accounts": {"acct1": "C:\\old.key"}}))
        self.clock[0] += grants.POLL_S
        self.assertEqual(self.runtime.request(self.message("poll"))["phone_error"],
                         "account entry needs owner and key; re-run admin account")

    def test_a_failed_prompt_is_not_retried_by_the_loop_but_resent_on_the_next_push(self):
        with self.assertRaises(policy.Refused):
            self.grants.admit("r1", "acme-org", "repo", OID)
        self.runtime.bot.prompt.side_effect = OSError("telegram down")
        self.runtime._send_prompts()
        self.runtime._send_prompts()
        self.assertEqual(self.runtime.bot.prompt.call_count, 1)
        self.assertEqual(self.grants.unsent(), [])
        result = self.runtime.request(self.message("push", body=self.body()))
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["reason"], "approval prompt delivery failed; retry will re-send")
        self.runtime._send_prompts()
        self.assertEqual(self.runtime.bot.prompt.call_count, 2)

    def test_push_returns_a_durable_acknowledgment_without_waiting_for_the_worker(self):
        self.approve()
        result = self.runtime.request(self.message("push", body=self.body()))
        self.assertEqual((result["status"], result["durable"], result["completed"]), ("pending", True, False))
        self.runtime.queue.put_nowait.assert_called_once()
        self.engine.push.assert_not_called()

    def serve(self, messages, hello=None):
        """Run BrokerRuntime.serve against scripted pipe input; returns the sends."""
        hello = hello or {"client_id": "c", "credential": "isolated", "deadline": service.time.monotonic() + 10}
        received = [hello, *messages]
        def receive(*args, **kwargs):
            value = received.pop(0)
            if not received:
                self.runtime.stop.set()
            return value
        handle = Mock()
        self.runtime.worker = self.runtime.background = self.runtime.sweeper = Mock()
        self.runtime.broker.recover = Mock()
        with patch.object(service.threading, "Thread"), \
             patch.object(ipc, "windows", return_value=(None, None, None, None, None, types.SimpleNamespace(error=OSError))), \
             patch.object(ipc, "pipe_server", return_value=handle), patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "accept", return_value=None), patch.object(ipc, "peer_sid", return_value="sid"), \
             patch.object(ipc, "receive", side_effect=receive), patch.object(ipc, "send") as send:
            self.runtime.serve()
        handle.Close.assert_called_once()
        return send

    def test_a_refused_push_reaches_the_reply_as_a_durable_receipt(self):
        for room in ([], {}, None, 7, True, "bad/identity"):
            with self.subTest(room=room):
                before = self.db.db.execute("SELECT count(*) FROM attempts").fetchone()[0]
                self.runtime.stop.clear()
                send = self.serve([self.message("push", room=room, body=self.body())])
                result = send.call_args_list[-1].args[1]["result"]
                self.assertEqual((result["status"], result["reason"], result["room_id"]),
                                 ("refused", "invalid enrolled id", "unknown"))
                self.assertEqual(self.db.db.execute("SELECT count(*) FROM attempts").fetchone()[0], before + 1)
                self.runtime.queue.put_nowait.assert_not_called()
                self.capture.assert_not_called()

    def test_a_bad_client_credential_is_refused_and_audited_before_any_request(self):
        send = self.serve([], hello={"client_id": "c", "credential": "wrong", "deadline": service.time.monotonic() + 10})
        send.assert_not_called()
        self.assertEqual(self.runtime.error, "protected client disconnected or refused")
        row = self.db.db.execute("SELECT room, result FROM attempts").fetchone()
        self.assertEqual(row["room"], "unknown")
        self.assertIn("protected client authentication refused", row["result"])


class ClientRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = pathlib.Path(self.tmp.name)
        self.rooms_path = directory / "rooms.json.table"
        self.registry = registry_file(directory)
        self.cfg = {"client_id": "machine_client", "credential": "bearer", "registry": str(self.registry),
                    "room_user_sid": "S-1-5-21-1"}
        self.runtime = service.ClientRuntime(self.cfg, threading.Event(), rooms_path=self.rooms_path)

    def message(self, op, room="r1", credential=None, body=None):
        return {"room_id": room, "credential": credential, "op": op, "body": {} if body is None else body,
                "actor": {}, "deadline": service.time.monotonic() + 10}

    def register(self, room="r1"):
        return self.runtime.forward(self.message("register", room))["credential"]

    def test_register_mints_once_and_stores_only_a_digest(self):
        credential = self.register()
        stored = json.loads(self.rooms_path.read_text(encoding="utf-8"))
        self.assertEqual(stored, {"r1": service.hashlib.sha256(credential.encode()).hexdigest()})
        self.assertNotIn(credential, self.rooms_path.read_text(encoding="utf-8"))
        with self.assertRaisesRegex(policy.Refused, "already registered; admin reset-room required"):
            self.register()
        self.assertEqual(json.loads(self.rooms_path.read_text(encoding="utf-8")), stored)
        with self.assertRaisesRegex(policy.Refused, "^room not in registry$"):
            self.register("nobody")
        self.assertEqual(set(json.loads(self.rooms_path.read_text(encoding="utf-8"))), {"r1"})

    def test_the_steward_enrols_without_a_registry_row_and_reads_accounts_but_no_other_id_does(self):
        from room import service as room_service
        self.assertEqual(service.STEWARD, room_service.ID)       # the broker's literal must follow the room's Steward id
        self.assertNotIn(service.STEWARD, json.loads(self.registry.read_text(encoding="utf-8"))["rooms"])
        credential = self.register(service.STEWARD)
        self.assertEqual(set(json.loads(self.rooms_path.read_text(encoding="utf-8"))), {service.STEWARD})
        with self.assertRaisesRegex(policy.Refused, "already registered; admin reset-room required"):
            self.register(service.STEWARD)
        with self.assertRaisesRegex(policy.Refused, "^room not in registry$"):
            self.register("stewardess")
        replies = [{"connected": "machine_client"}, {"result": {"accounts": [{"label": "acct1", "owner": "acme-org"}]}}]
        with patch.object(ipc, "connect", return_value=Mock()), patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send") as send, patch.object(ipc, "receive", side_effect=lambda *a, **k: replies.pop(0)):
            result = self.runtime.forward(self.message("accounts", room=service.STEWARD, credential=credential))
        self.assertEqual(result, {"accounts": [{"label": "acct1", "owner": "acme-org"}]})
        self.assertEqual(send.call_args_list[1].args[1]["room_id"], service.STEWARD)

    def test_the_steward_still_needs_a_readable_registry(self):
        self.registry.write_text("{broken", encoding="utf-8")
        with self.assertRaises(policy.Refused):
            self.register(service.STEWARD)
        self.assertFalse(self.rooms_path.exists())
        self.registry.unlink()
        with self.assertRaisesRegex(policy.Refused, "^no room registry$"):
            self.register(service.STEWARD)

    def test_a_failed_credential_write_is_a_named_refusal_and_the_next_registration_succeeds(self):
        self.register("r1")
        before = self.rooms_path.read_text(encoding="utf-8")
        with patch.object(service.os, "replace", side_effect=OSError("private sentinel")):
            with self.assertRaises(policy.Refused) as caught:
                self.register("r2")
        self.assertEqual(str(caught.exception), "room credential store unwritable")
        self.assertEqual(self.rooms_path.read_text(encoding="utf-8"), before)
        self.register("r2")
        self.assertEqual(set(json.loads(self.rooms_path.read_text(encoding="utf-8"))), {"r1", "r2"})

    def test_the_stored_digest_is_never_accepted_as_a_credential(self):
        credential = self.register()
        digest = json.loads(self.rooms_path.read_text(encoding="utf-8"))["r1"]
        self.runtime.authenticate("r1", credential)
        for wrong in (digest, "", None, 5, credential + "x"):
            with self.subTest(credential=wrong), self.assertRaisesRegex(policy.Refused, "^room authentication refused$"):
                self.runtime.authenticate("r1", wrong)
        with self.assertRaisesRegex(policy.Refused, "^room authentication refused$"):
            self.runtime.authenticate("r2", credential)

    def test_a_non_ascii_credential_is_refused_before_forwarding_and_the_next_request_is_served(self):
        credential = self.register()
        with patch.object(ipc, "connect") as connect, patch.object(ipc, "sid", return_value="sid"):
            for wrong in ("\ud800", "é" * 64):
                with self.subTest(credential=ascii(wrong)), self.assertRaisesRegex(service.PreForward, "^room authentication refused$"):
                    self.runtime.forward(self.message("poll", credential=wrong))
            connect.assert_not_called()
        replies = [{"connected": "machine_client"}, {"result": {"events": []}}]
        with patch.object(ipc, "connect", return_value=Mock()), patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send"), patch.object(ipc, "receive", side_effect=lambda *a, **k: replies.pop(0)):
            self.assertEqual(self.runtime.forward(self.message("poll", credential=credential)), {"events": []})

    def test_a_grant_extension_is_forwarded_for_a_verified_room_only(self):
        credential = self.register()
        body = {"hours": 4, "expires_utc": 1.5}
        replies = [{"connected": "machine_client"}, {"result": {"status": "refused"}}]
        with patch.object(ipc, "connect", return_value=Mock()) as connect, patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send") as send, patch.object(ipc, "receive", side_effect=lambda *a, **k: replies.pop(0)):
            with self.assertRaisesRegex(policy.Refused, "^room authentication refused$"):
                self.runtime.forward(self.message("grant_extend", credential="wrong", body=body))
            connect.assert_not_called()
            self.assertEqual(self.runtime.forward(self.message("grant_extend", credential=credential, body=body)), {"status": "refused"})
        forwarded = send.call_args_list[1].args[1]
        self.assertEqual((forwarded["op"], forwarded["room_id"], forwarded["body"]), ("grant_extend", "r1", body))

    def test_unknown_operations_and_unregistered_rooms_never_reach_the_broker(self):
        credential = self.register()
        with patch.object(ipc, "connect") as connect, patch.object(ipc, "sid", return_value="sid"):
            for message, text in ((self.message("unlock", credential=credential), "unknown push client operation"),
                                  (self.message("poll", room="r2", credential="x"), "room authentication refused"),
                                  (self.message("accounts", credential="wrong"), "room authentication refused"),      # the account list is for an enrolled room only
                                  (self.message("approval_decide", credential="wrong"), "room authentication refused"),
                                  (self.message("push", credential="wrong"), "room authentication refused"),
                                  (dict(self.message("push", credential=credential), epoch="e"), "request fields missing or unknown")):
                with self.subTest(message=message["op"]), self.assertRaisesRegex(policy.Refused, text):
                    self.runtime.forward(message)
            connect.assert_not_called()

    def test_a_verified_room_is_forwarded_with_its_own_identity_and_no_epoch(self):
        credential = self.register()
        broker = Mock()
        replies = [{"connected": "machine_client"}, {"result": {"events": []}}]
        with patch.object(ipc, "connect", return_value=broker) as connect, patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send") as send, patch.object(ipc, "receive", side_effect=lambda *a, **k: replies.pop(0)):
            result = self.runtime.forward(self.message("poll", credential=credential))
        self.assertEqual(result, {"events": []})
        hello, forwarded = (call.args[1] for call in send.call_args_list)
        self.assertEqual(hello["client_id"], "machine_client")
        self.assertEqual(set(forwarded), {"op", "room_id", "body", "actor", "deadline"})
        self.assertEqual((forwarded["op"], forwarded["room_id"]), ("poll", "r1"))
        self.assertNotIn("credential", forwarded)
        self.assertNotIn("epoch", forwarded)
        connect.assert_called_once()

    def test_the_account_list_read_is_forwarded_for_a_verified_room_like_any_other_read(self):
        credential = self.register()
        replies = [{"connected": "machine_client"}, {"result": {"accounts": [{"label": "acct1", "owner": "acme-org"}]}}]
        with patch.object(ipc, "connect", return_value=Mock()), patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send") as send, patch.object(ipc, "receive", side_effect=lambda *a, **k: replies.pop(0)):
            result = self.runtime.forward(self.message("accounts", credential=credential))
        self.assertEqual(result, {"accounts": [{"label": "acct1", "owner": "acme-org"}]})
        self.assertEqual(send.call_args_list[1].args[1]["op"], "accounts")

    def test_a_lost_broker_connection_closes_and_refuses_without_retry(self):
        credential = self.register()
        broker = Mock()
        with patch.object(ipc, "connect", return_value=broker), patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send", side_effect=OSError("pipe broken")):
            with self.assertRaisesRegex(policy.Refused, "^protected broker connection lost; no retry$"):
                self.runtime.forward(self.message("poll", credential=credential))
        broker.Close.assert_called_once()
        self.assertIsNone(self.runtime.broker)

    def test_only_a_refusal_before_the_broker_is_touched_is_pre_forward(self):
        credential = self.register()
        with patch.object(ipc, "connect") as connect, patch.object(ipc, "sid", return_value="sid"):
            for message in (self.message("push", credential="wrong"), self.message("unlock", credential=credential),
                            dict(self.message("push", credential=credential), epoch="e")):
                with self.subTest(op=message["op"]), self.assertRaises(service.PreForward):
                    self.runtime.forward(message)
            connect.assert_not_called()
        with patch.object(ipc, "connect", return_value=Mock()), patch.object(ipc, "sid", return_value="sid"), \
             patch.object(ipc, "send", side_effect=OSError("pipe broken")):
            with self.assertRaises(policy.Refused) as caught:
                self.runtime.forward(self.message("push", credential=credential))
        self.assertNotIsInstance(caught.exception, service.PreForward)      # a send failure may be after admission: stays unmarked
        with self.assertRaisesRegex(policy.Refused, "already registered") as again:
            self.register()
        self.assertNotIsInstance(again.exception, service.PreForward)

    def test_an_unreadable_room_table_refuses_by_name(self):
        self.rooms_path.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(policy.Refused, "^room credential store unreadable$"):
            self.runtime.authenticate("r1", "x")
        with self.assertRaisesRegex(policy.Refused, "^room credential store unreadable$"):
            self.register()


if __name__ == "__main__":
    unittest.main()
