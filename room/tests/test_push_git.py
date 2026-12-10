"""Captured bundle and nonforce Git contracts without a network or service."""
import os
import pathlib
import stat
import tempfile
import unittest
import contextlib
import io
import sys
import types
from unittest.mock import MagicMock, Mock, patch

from pushbroker import git, ipc, policy


OID = "a" * 40
# The broker only requires absolute installed paths, and these tests inject their own runner, so the
# executable is a fixture: spell it per platform instead of assuming a Windows install.
GIT = "C:/Git/git.exe" if os.name == "nt" else "/usr/bin/git"
SSH = "C:/Git/ssh.exe" if os.name == "nt" else "/usr/bin/ssh"


class WinError(Exception):
    winerror = 5


class WindowsLaunch:
    """Exercise the real suspended-process/job owner with fake native APIs only."""
    def __init__(self, fault=None, output=""):
        self.fault, self.output, self.calls = fault, output, []
        self.process, self.thread, self.job, self.nul = [MagicMock() for _ in range(4)]
        self.process.__int__.return_value = 101
        self.nul.__int__.return_value = 99
        self.api = types.SimpleNamespace(SetHandleInformation=Mock(), TerminateProcess=Mock())
        self.process_api = types.SimpleNamespace(STARTUPINFO=lambda: types.SimpleNamespace(),
            CreateProcess=Mock(side_effect=self.create), ResumeThread=Mock(), GetExitCodeProcess=Mock(return_value=0))
        self.events = types.SimpleNamespace(WaitForSingleObject=Mock(return_value=0))
        self.jobs = types.SimpleNamespace(CreateJobObject=Mock(return_value=self.job),
            QueryInformationJobObject=Mock(return_value={"BasicLimitInformation": {}}),
            SetInformationJobObject=Mock(), AssignProcessToJobObject=Mock(),
            JobObjectExtendedLimitInformation=9, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x2000)
        if fault == "assign":
            self.jobs.AssignProcessToJobObject.side_effect = WinError("untrusted native diagnostic")
        self.con = types.SimpleNamespace(STARTF_USESTDHANDLES=1, GENERIC_READ=1, FILE_SHARE_READ=1,
            FILE_SHARE_WRITE=2, OPEN_EXISTING=3, HANDLE_FLAG_INHERIT=1, CREATE_SUSPENDED=4, CREATE_NO_WINDOW=8)
        self.files = types.SimpleNamespace(CreateFile=Mock(return_value=self.nul))
        self.modules = {"msvcrt": types.SimpleNamespace(get_osfhandle=lambda fd: fd), "win32api": self.api,
            "win32process": self.process_api, "win32event": self.events, "win32job": self.jobs,
            "pywintypes": types.SimpleNamespace(error=WinError)}

    def create(self, *args):
        if self.fault == "create":
            raise WinError("untrusted native diagnostic")
        if self.fault == "os":
            raise OSError("untrusted OS diagnostic")
        self.stdout.write(self.output.encode())
        return self.process, self.thread, 17, 19

    def __enter__(self):
        self.stack = contextlib.ExitStack()
        spawn = ipc.spawn
        def capture(argv, cwd, env, stdout, stderr):
            self.calls.append(argv)
            self.stdout = stdout
            if self.fault == "import":
                raise ImportError("untrusted import diagnostic")
            return spawn(argv, cwd, env, stdout, stderr)
        self.stack.enter_context(patch.dict(sys.modules, self.modules))
        self.stack.enter_context(patch.object(ipc, "windows", return_value=(self.api, self.con, self.files,
            None, None, types.SimpleNamespace(error=WinError))))
        self.stack.enter_context(patch.object(ipc, "spawn", side_effect=capture))
        self.stack.enter_context(patch.object(git.os, "name", "nt"))
        return self

    def __exit__(self, *args):
        self.stack.close()


class Initialization(unittest.TestCase):
    def test_native_create_and_job_failure_are_safe_refusals_with_existing_cleanup(self):
        for fault in ("create", "assign"):
            with self.subTest(fault=fault), WindowsLaunch(fault) as native:
                with self.assertRaises(policy.Refused) as caught:
                    git.run(["fake-git"], cwd="scratch", env={}, timeout=1)
                self.assertEqual(str(caught.exception), "Git process unavailable")
                self.assertTrue(caught.exception.__suppress_context__)
                self.assertEqual(len(native.calls), 1)
                native.nul.Close.assert_called_once()
                native.process_api.ResumeThread.assert_not_called()
                if fault == "assign":
                    native.api.TerminateProcess.assert_called_once_with(native.process, 1)
                    native.process.Close.assert_called_once()
                    native.thread.Close.assert_called_once()
                    native.job.Close.assert_called_once()
                else:
                    native.api.TerminateProcess.assert_not_called()
                    native.jobs.CreateJobObject.assert_not_called()

    def test_successful_native_child_returns_output_and_closes_existing_job_owner(self):
        with WindowsLaunch(output="observed output\n") as native:
            self.assertEqual(git.run(["fake-git"], cwd="scratch", env={}, timeout=1), "observed output\n")
        self.assertEqual(len(native.calls), 1)
        native.process_api.ResumeThread.assert_called_once_with(native.thread)
        native.jobs.CreateJobObject.assert_called_once_with(None, "")    # pywin32 rejects a None name with TypeError
        native.process.Close.assert_called_once()
        native.thread.Close.assert_called_once()
        native.job.Close.assert_called_once()
        native.nul.Close.assert_called_once()
        native.api.TerminateProcess.assert_not_called()

    def test_os_and_import_failures_keep_existing_fixed_refusal(self):
        for fault in ("os", "import"):
            with self.subTest(fault=fault), WindowsLaunch(fault) as native:
                with self.assertRaisesRegex(policy.Refused, "^Git process unavailable$"):
                    git.run(["fake-git"], cwd="scratch", env={}, timeout=1)
                self.assertEqual(len(native.calls), 1)
                native.process_api.ResumeThread.assert_not_called()

    def test_posix_initialization_positive_keeps_subprocess_and_cleanup(self):
        process = Mock(returncode=0)
        process.poll.return_value = 0
        def popen(*args, **kwargs):
            kwargs["stdout"].write(b"posix output\n")
            return process
        with patch.object(git.os, "name", "posix"), \
             patch.object(git.tempfile, "TemporaryFile", side_effect=io.BytesIO), \
             patch.object(git.subprocess, "Popen", side_effect=popen) as launch, patch.object(ipc, "spawn") as spawn:
            self.assertEqual(git.run(["fake-git"], cwd="scratch", env={}, timeout=1), "posix output\n")
        launch.assert_called_once()
        spawn.assert_not_called()
        process.wait.assert_called_once()
        process.close.assert_called_once()
        process.kill.assert_not_called()


class Environment(unittest.TestCase):
    def test_child_env_carries_programdata_and_filters_git_and_ssh_variables(self):
        # Windows OpenSSH ssh-keygen exits 255 without PROGRAMDATA (oc#285).
        inherited = {"SystemRoot": "C:\\sysroot", "PROGRAMDATA": "C:\\synthetic-programdata",
                     "GIT_SSH_COMMAND": "evil", "SSH_AUTH_SOCK": "agent", "HOME": "C:\\chair-home"}
        with patch.dict(git.os.environ, inherited, clear=True):
            env = git.environment("C:\\broker-home")
        self.assertEqual(env["PROGRAMDATA"], "C:\\synthetic-programdata")
        self.assertEqual(env["SystemRoot"], "C:\\sysroot")
        self.assertEqual(env["HOME"], "C:\\broker-home")
        self.assertNotIn("GIT_SSH_COMMAND", env)
        self.assertNotIn("SSH_AUTH_SOCK", env)


class Bundle(unittest.TestCase):
    def engine(self, root, outcome, non_ff=False):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            if "rev-parse" in argv:
                return "b" * 40 + "\n"
            if "merge-base" in argv and non_ff:
                raise git.CommandFailed(1, "")
            if "push" in argv:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            if "ls-remote" in argv:
                return "c" * 40 + "\trefs/heads/main\n"
            return ""
        engine = git.Engine(root, GIT, SSH, root / "hosts", {"account": root / "key"}, run=runner)
        repo = policy.Destination("room", "owner", "repo", "account", root, (1, 2))
        return engine, repo, calls

    def test_concurrent_remote_rejection_keeps_sanitized_porcelain_and_observations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            output = "!\t" + OID + ":refs/heads/main\t[rejected] (fetch first)\n"
            engine, repo, calls = self.engine(root, git.CommandFailed(1, output))
            result = engine.push(repo, OID, root, lambda: None, lambda: None)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["before_oid"], "b" * 40)
            self.assertEqual(result["after_oid"], "c" * 40)
            self.assertEqual(result["porcelain"], {"flag": "!", "source": OID, "ref": "refs/heads/main", "classification": "rejected"})
            self.assertEqual(sum("push" in c for c in calls), 1)

    def test_missing_receipt_and_transport_failure_stay_unknown_with_no_retry(self):
        for outcome in ("", policy.Refused("transport unavailable"), git.CommandFailed(1, "ambiguous output")):
            with self.subTest(outcome=type(outcome).__name__), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                engine, repo, calls = self.engine(root, outcome)
                result = engine.push(repo, OID, root, lambda: None, lambda: None)
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["before_oid"], "b" * 40)
                self.assertEqual(result["after_oid"], "c" * 40)
                self.assertEqual(sum("push" in c for c in calls), 1)

    def test_predispatch_non_fast_forward_is_named_without_pushing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            engine, repo, calls = self.engine(root, "", non_ff=True)
            dispatched = []
            result = engine.push(repo, OID, root, lambda: None, lambda: dispatched.append(True))
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["reason"], "non-fast-forward before dispatch")
            self.assertEqual(result["before_oid"], "b" * 40)
            self.assertFalse(dispatched)
            self.assertFalse(any("push" in c for c in calls))

    def test_stage_missing_or_corrupt_graph_refuses_before_any_network_command(self):
        for failure in ("cat-file", "fsck"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                folder = root / "attempt"
                folder.mkdir()
                captured = folder / "input.bundle"
                captured.write_bytes(b"# v2 git bundle\n" + OID.encode() + b" refs/heads/broker-export\n\nPACK")
                calls = []
                def runner(argv, **kw):
                    calls.append(argv)
                    if failure in argv:
                        raise git.CommandFailed(128, "untrusted output withheld")
                    return "commit\n" if "cat-file" in argv else ""
                engine = git.Engine(root, GIT, SSH, root / "hosts", {}, run=runner)
                with self.assertRaises(policy.Refused):
                    engine.stage(captured, OID, "attempt", engine.now() + 300)
                self.assertFalse(any("fetch" in c or "push" in c for c in calls))

    def test_header_never_supplies_destination_and_prerequisites_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "input.bundle"
            path.write_bytes(b"# v2 git bundle\n" + OID.encode() + b" refs/heads/broker-export\n\nPACK")
            git.header(path, OID)
            for body in (b"# v2 git bundle\n-" + OID.encode() + b" prerequisite\n\nPACK",
                         b"# v2 git bundle\n" + OID.encode() + b" refs/tags/danger\n\nPACK",
                         b"# v3 git bundle\n\nPACK"):
                path.write_bytes(body)
                with self.assertRaises(policy.Refused):
                    git.header(path, OID)

    def test_expiry_is_rechecked_before_push_and_no_force_option_exists(self):
        runner = []
        def run(argv, **kwargs):
            runner.append(argv)
            if "rev-parse" in argv:
                return "b" * 40 + "\n"
            if "cat-file" in argv:
                return "commit\n"
            if "push" in argv:
                return " \t" + OID + ":refs/heads/main\told..new\n"
            return ""
        with tempfile.TemporaryDirectory() as tmp:
            stage = pathlib.Path(tmp)
            engine = git.Engine(stage, GIT, SSH, stage / "known_hosts", {"account": stage / "key"}, run=run)
            repo = policy.Destination("room", "owner", "repo", "account", stage, (1, 2))
            checked = []
            engine.push(repo, OID, stage, lambda: checked.append(True), lambda: None)
            self.assertEqual(len(checked), 2)
            pushes = [a for a in runner if "push" in a]
            self.assertEqual(len(pushes), 1)
            self.assertIn(OID + ":refs/heads/main", pushes[0])
            self.assertFalse(any("force" in a or a.startswith("+") for a in pushes[0]))     # main with no expectation: no lease either


class Leased(unittest.TestCase):
    """The expected-head push on the engine's own generated commands, with scripted Git answers."""
    HEAD, TARGET = "d" * 40, "e" * 40

    def engine(self, root, *, head, behind=None, push=" \t", ancestor=True, known=True, absent_answer=False):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            if "ls-remote" in argv:
                if absent_answer:
                    return ""
                return (head + "\trefs/heads/osprey\n") if head else ""
            if "rev-parse" in argv:
                if not known:
                    raise git.CommandFailed(1, "")
                return self.HEAD + "\n"
            if "merge-base" in argv and not ancestor:
                raise git.CommandFailed(1, "")
            if "push" in argv:
                if isinstance(push, Exception):
                    raise push
                return push
            return ""
        engine = git.Engine(root, GIT, SSH, root / "hosts", {"account": root / "key"}, run=runner)
        repo = policy.Destination("room", "owner", "repo", "account", root, (1, 2))
        return engine, repo, calls

    def push(self, engine, repo, expect, ref="refs/heads/osprey", dispatched=None):
        return engine.push(repo, OID, pathlib.Path("."), lambda: None, lambda: (dispatched if dispatched is not None else []).append(1),
                           ref=ref, expect=expect)

    def line(self, flag, ref="refs/heads/osprey"):
        return flag + "\t" + OID + ":" + ref + "\told..new\n"

    def test_the_lease_names_the_exact_ref_and_expected_head_and_nothing_forces(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), head=self.HEAD, push=self.line(" "))
            result = self.push(engine, repo, self.HEAD)
        push = [c for c in calls if "push" in c]
        self.assertEqual(len(push), 1)
        self.assertIn(f"--force-with-lease=refs/heads/osprey:{self.HEAD}", push[0])
        self.assertEqual(push[0][-2:], ["git@github.com:owner/repo.git", OID + ":refs/heads/osprey"])
        self.assertFalse([a for a in push[0] if a in ("--force", "-f") or a.startswith("+") or a.startswith("--force=")])
        self.assertEqual((result["status"], result["ref"], result["expect"], result["porcelain"]["classification"]),
                         ("accepted", "refs/heads/osprey", self.HEAD, "accepted"))

    def test_an_absent_expectation_is_an_empty_lease_and_a_new_branch_is_its_own_class(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), head=None, push=self.line("*"))
            result = self.push(engine, repo, policy.ABSENT)
        self.assertIn("--force-with-lease=refs/heads/osprey:", [c for c in calls if "push" in c][0])
        self.assertEqual((result["status"], result["porcelain"]["classification"]), ("accepted", "created"))

    def test_no_lease_without_a_validated_expectation_and_no_unleased_branch_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), head=self.HEAD)
            for ref, expect in (("refs/heads/osprey", None), ("refs/heads/osprey", "bad"), ("refs/heads/osprey", "0" * 40),
                                ("refs/tags/v1", self.HEAD), ("refs/heads/a..b", self.HEAD), ("refs/heads/x.lock", self.HEAD),
                                ("+refs/heads/osprey", self.HEAD), ("refs/heads/a:b", self.HEAD), ("", self.HEAD), (None, self.HEAD)):
                with self.subTest(ref=ref, expect=expect), self.assertRaises(policy.Refused):
                    self.push(engine, repo, expect, ref=ref)
            self.assertEqual(calls, [])                           # refused before any Git ran

    def test_expectation_parsing_keeps_omitted_absent_and_head_distinct(self):
        self.assertEqual(policy.expectation({"head": self.HEAD}), self.HEAD)
        self.assertEqual(policy.expectation({"absent": True}), policy.ABSENT)
        for bad in (None, {}, {"absent": False}, {"absent": 1}, {"head": "x"}, {"head": self.HEAD, "absent": True}, "absent", [self.HEAD]):
            with self.subTest(bad=bad), self.assertRaises(policy.Refused):
                policy.expectation(bad)
        self.assertNotRegex(policy.ABSENT, policy.OID)

    def test_a_remote_that_differs_from_the_expectation_is_rejected_before_dispatch(self):
        for head, expect in ((self.TARGET, self.HEAD), (None, self.HEAD), (self.HEAD, policy.ABSENT)):
            with self.subTest(head=head, expect=expect), tempfile.TemporaryDirectory() as tmp:
                engine, repo, calls = self.engine(pathlib.Path(tmp), head=head)
                sent = []
                result = self.push(engine, repo, expect, dispatched=sent)
                self.assertEqual(result["status"], "rejected")
                self.assertEqual((sent, [c for c in calls if "push" in c]), ([], []))

    def test_a_non_ancestor_or_unknown_expected_head_is_a_definite_non_fast_forward(self):
        for kwargs in ({"ancestor": False}, {"known": False}):
            with self.subTest(kwargs=kwargs), tempfile.TemporaryDirectory() as tmp:
                engine, repo, calls = self.engine(pathlib.Path(tmp), head=self.HEAD, **kwargs)
                sent = []
                result = self.push(engine, repo, self.HEAD, dispatched=sent)
                self.assertEqual((result["status"], result["reason"]), ("rejected", "non-fast-forward before dispatch"))
                self.assertEqual((sent, [c for c in calls if "push" in c]), ([], []))

    def test_an_ancestry_error_is_a_refusal_never_an_ancestor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            engine, repo, calls = self.engine(root, head=self.HEAD)
            base = engine.run
            def broken(argv, **kwargs):
                if "merge-base" in argv:
                    raise git.CommandFailed(128, "")
                return base(argv, **kwargs)
            engine.run = broken
            sent = []
            with self.assertRaises(policy.Refused):
                self.push(engine, repo, self.HEAD, dispatched=sent)
            self.assertEqual(sent, [])

    def test_a_failed_head_read_is_never_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), head=self.HEAD)
            engine.run = Mock(side_effect=git.CommandFailed(128, ""))
            sent = []
            with self.assertRaises(policy.Refused):
                self.push(engine, repo, policy.ABSENT, dispatched=sent)
            self.assertEqual(sent, [])

    def test_receipts_that_do_not_match_the_expectation_are_never_success(self):
        cases = ((self.HEAD, self.line("+"), "unknown"),                    # a forced-update flag
                 (self.HEAD, self.line("*"), "unknown"),                    # created, but a head was expected
                 (self.HEAD, self.line("-"), "unknown"),
                 (self.HEAD, self.line(" ", ref="refs/heads/other"), "unknown"),     # a receipt for another ref
                 (self.HEAD, "", "unknown"),
                 (self.HEAD, self.line("!").replace("old..new", "[rejected] (stale info)"), "rejected"),
                 (self.HEAD, self.line("=") , "up-to-date"),
                 (policy.ABSENT, self.line(" "), "unknown"))                # fast-forward flag for a creation
        for expect, output, status in cases:
            with self.subTest(expect=expect, output=output), tempfile.TemporaryDirectory() as tmp:
                engine, repo, calls = self.engine(pathlib.Path(tmp), head=None if expect == policy.ABSENT else self.HEAD, push=output)
                self.assertEqual(self.push(engine, repo, expect)["status"], status)

    def test_a_nonzero_push_with_a_success_flag_and_a_transport_failure_stay_unknown_with_one_push(self):
        for push in (git.CommandFailed(1, self.line(" ")), policy.Refused("transport unavailable")):
            with self.subTest(push=type(push).__name__), tempfile.TemporaryDirectory() as tmp:
                engine, repo, calls = self.engine(pathlib.Path(tmp), head=self.HEAD, push=push)
                self.assertEqual(self.push(engine, repo, self.HEAD)["status"], "unknown")
                self.assertEqual(len([c for c in calls if "push" in c]), 1)

    def test_the_readback_is_bound_to_the_ref_and_absence_is_not_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), head=self.HEAD)
            result = self.push(engine, repo, policy.ABSENT)             # rejected, and the read-back follows the same ref
        self.assertEqual(result["ref"], "refs/heads/osprey")
        self.assertTrue(all(c[-1] == "refs/heads/osprey" for c in calls if "ls-remote" in c))
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), head=None, absent_answer=True)
            engine.run = Mock(return_value="")
            self.assertIsNone(engine.head(pathlib.Path(tmp), repo.remote, "account", engine.now() + 100, "refs/heads/osprey"))


class MainOnEmptyRemote(unittest.TestCase):
    """P46-25: a push of main with no expectation, when the fetch of the remote's main fails (a fresh empty repo has none)."""
    MAIN_HEAD = "d" * 40

    def engine(self, root, *, listed="", read_fails=False):
        calls = []
        def runner(argv, **kwargs):
            calls.append(argv)
            if "fetch" in argv:
                raise git.CommandFailed(128, "")
            if "ls-remote" in argv:
                if read_fails:
                    raise git.CommandFailed(128, "")
                return listed
            if "push" in argv:
                return "*\t" + OID + ":refs/heads/main\t[new branch]\n"
            return ""
        engine = git.Engine(root, GIT, SSH, root / "hosts", {"account": root / "key"}, run=runner)
        return engine, policy.Destination("room", "owner", "repo", "account", root, (1, 2)), calls

    def push(self, engine, repo, sent):
        return engine.push(repo, OID, pathlib.Path("."), lambda: None, lambda: sent.append(1))

    def test_an_authoritatively_absent_main_is_created_under_the_empty_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp))
            sent = []
            result = self.push(engine, repo, sent)
        (push,) = [c for c in calls if "push" in c]
        self.assertIn("--force-with-lease=refs/heads/main:", push)
        self.assertEqual(push[-1], OID + ":refs/heads/main")
        self.assertEqual((result["status"], result["ref"], result["porcelain"]["classification"], sent), ("accepted", "refs/heads/main", "created", [1]))

    def test_a_main_that_exists_keeps_the_original_refusal_and_nothing_is_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), listed=self.MAIN_HEAD + "\trefs/heads/main\n")
            sent = []
            with self.assertRaises(git.CommandFailed):
                self.push(engine, repo, sent)
        self.assertEqual((sent, [c for c in calls if "push" in c]), ([], []))

    def test_a_head_read_that_fails_is_a_refusal_never_absence(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, repo, calls = self.engine(pathlib.Path(tmp), read_fails=True)
            sent = []
            with self.assertRaises(policy.Refused):
                self.push(engine, repo, sent)
        self.assertEqual((sent, [c for c in calls if "push" in c]), ([], []))


@unittest.skipUnless(os.name == "nt", "Windows read-only unlink and junctions")
class Stages(unittest.TestCase):
    """P23-245: one attempt's own stage is removed and nothing else under staging, or beyond it, is."""
    ONE, TWO = "0" * 31 + "a", "f" * 32

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.outside = pathlib.Path(tmp.name) / "staging", pathlib.Path(tmp.name) / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        (self.outside / "keep").write_bytes(b"keep")
        self.engine = git.Engine(self.root, GIT, SSH, self.root / "hosts", {})

    def stage(self, name):
        pack = self.root / name / "repo.git" / "objects" / "pack"
        pack.mkdir(parents=True)
        (self.root / name / "input.bundle").write_bytes(b"bundle")
        (pack / "p.pack").write_bytes(b"PACK")
        os.chmod(pack / "p.pack", stat.S_IREAD)
        return self.root / name

    def junction(self, link):
        import _winapi
        _winapi.CreateJunction(str(self.outside), str(link))

    def test_a_stage_with_a_read_only_pack_goes_whole_and_every_sibling_stays(self):
        folder, other = self.stage(self.ONE), self.stage(self.TWO)
        siblings = [self.root / n for n in ("reads", "empty-hooks", "empty-template", self.ONE[:-1], self.ONE.upper() + "0")]
        for sibling in siblings:
            sibling.mkdir()
        with self.assertRaises(PermissionError):                     # the control: a plain unlink cannot remove the pack
            os.unlink(folder / "repo.git" / "objects" / "pack" / "p.pack")
        self.assertEqual(sorted(self.engine.stages()), [self.ONE, self.TWO])
        self.engine.prune(self.ONE)
        self.engine.prune(self.ONE)                                  # absent is done
        self.assertFalse(folder.exists())
        self.assertTrue(all(path.is_dir() for path in (other, *siblings)))

    def test_only_a_nonce_name_is_ever_removed(self):
        folder = self.stage(self.ONE)
        (self.root / "reads").mkdir()
        for name in ("", ".", "..", "reads", self.ONE.upper(), self.ONE[:-1], self.ONE + "\\repo.git", "..\\outside"):
            with self.subTest(name=name), self.assertRaisesRegex(policy.Refused, "not an attempt nonce"):
                self.engine.prune(name)
        self.assertTrue(all(path.exists() for path in (folder / "repo.git", self.root / "reads", self.outside / "keep")))

    def test_a_file_or_junction_at_a_nonce_name_is_left_and_its_target_kept(self):
        (self.root / self.ONE).write_bytes(b"file")
        self.junction(self.root / self.TWO)
        for name in (self.ONE, self.TWO):
            with self.subTest(name=name), self.assertRaisesRegex(policy.Refused, "not a plain directory"):
                self.engine.prune(name)
            self.assertTrue(os.path.lexists(self.root / name))
        self.assertEqual((self.outside / "keep").read_bytes(), b"keep")

    def test_a_junction_inside_a_stage_goes_as_a_link_and_its_target_is_kept(self):
        folder = self.stage(self.ONE)
        self.junction(folder / "repo.git" / "link")
        self.assertTrue((folder / "repo.git" / "link" / "keep").exists())      # the control: the junction resolves outside
        self.engine.prune(self.ONE)
        self.assertFalse(folder.exists())
        self.assertEqual((self.outside / "keep").read_bytes(), b"keep")


def real_git():
    import shutil
    return shutil.which("git")


@unittest.skipUnless(real_git(), "needs a real git")
class RealRemote(unittest.TestCase):
    """The engine's own generated push against a local bare remote: the lease must stop what a plain fast-forward push would accept."""
    REF = "refs/heads/osprey"

    def git(self, *args, cwd=None, check=True):
        import subprocess
        env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("GIT_")}
        done = subprocess.run([real_git(), "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd or self.work, env=env,
                              capture_output=True, text=True)
        if check and done.returncode:
            self.fail(f"git {args}: {done.stderr}")
        return done.stdout.strip()

    def commit(self, name, cwd=None):
        self.git("commit", "--allow-empty", "-m", name, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def setUp(self):
        import subprocess
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.remote, self.work, self.stage = self.root / "remote.git", self.root / "work", self.root / "stage.git"
        self.work.mkdir()
        self.git("init", "--bare", "-b", "main", str(self.remote), cwd=self.root)
        self.git("init", "-b", "main", cwd=self.work)
        self.E = self.commit("E")
        self.X = self.commit("X")
        self.C = self.commit("C")                       # E <- X <- C
        self.git("push", str(self.remote), self.E + ":" + self.REF)
        self.git("clone", "--bare", str(self.work), str(self.stage), cwd=self.root)
        self.hook = None
        def run(argv, *, cwd, env, timeout):
            argv = [str(self.remote) if a.startswith("git@github.com:") else a.replace("protocol.file.allow=never", "protocol.file.allow=always")
                    for a in argv]
            if "push" in argv and self.hook:
                hook, self.hook = self.hook, None
                hook()
            done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)
            if done.returncode:
                raise git.CommandFailed(done.returncode, done.stdout)
            return done.stdout
        self.engine = git.Engine(self.root, real_git(), real_git(), self.root / "hosts", {"account": self.root / "key"}, run=run)
        self.repo = policy.Destination("room", "owner", "repo", "account", self.root, (1, 2))

    def remote_head(self):
        return self.git("rev-parse", "--verify", "--quiet", self.REF, cwd=self.remote, check=False) or None

    def push(self, commit, expect):
        sent = []
        result = self.engine.push(self.repo, commit, self.stage, lambda: None, lambda: sent.append(1), ref=self.REF, expect=expect)
        return result, sent

    def test_a_fast_forward_from_the_expected_head_lands_and_reads_back(self):
        result, sent = self.push(self.C, self.E)
        self.assertEqual((result["status"], result["after_oid"], self.remote_head()), ("accepted", self.C, self.C))
        self.assertEqual(sent, [1])

    def test_an_absent_branch_is_created_and_reads_back(self):
        self.git("update-ref", "-d", self.REF, cwd=self.remote)
        result, _ = self.push(self.C, policy.ABSENT)
        self.assertEqual((result["status"], result["porcelain"]["classification"], self.remote_head()), ("accepted", "created", self.C))

    def test_main_on_a_remote_with_no_main_is_created_by_a_push_that_names_no_expectation(self):
        # setUp's remote holds only REF, so main is absent: the fetch fails, ls-remote proves absence, the push creates main.
        sent = []
        result = self.engine.push(self.repo, self.C, self.stage, lambda: None, lambda: sent.append(1))
        main = self.git("rev-parse", "--verify", "--quiet", "refs/heads/main", cwd=self.remote, check=False) or None
        self.assertEqual((result["status"], result["porcelain"]["classification"], result["after_oid"], main, sent),
                         ("accepted", "created", self.C, self.C, [1]))

    def test_a_writer_advancing_the_ref_after_the_read_is_refused_by_the_remote(self):
        # Remote moves E -> X after our read; X is an ancestor of C, so a plain fast-forward push would be accepted.
        self.hook = lambda: self.git("push", str(self.remote), self.X + ":" + self.REF)
        result, sent = self.push(self.C, self.E)
        self.assertEqual((result["status"], self.remote_head(), sent), ("rejected", self.X, [1]))
        self.assertEqual(self.git("push", str(self.remote), self.C + ":" + self.REF, cwd=self.stage), "")      # the control: no lease accepts it
        self.assertEqual(self.remote_head(), self.C)

    def test_a_branch_created_by_someone_else_after_the_read_is_refused_by_the_remote(self):
        self.git("update-ref", "-d", self.REF, cwd=self.remote)
        self.hook = lambda: self.git("push", str(self.remote), self.X + ":" + self.REF)
        result, sent = self.push(self.C, policy.ABSENT)
        self.assertEqual((result["status"], self.remote_head(), sent), ("rejected", self.X, [1]))

    def test_a_remote_head_outside_the_pushed_history_is_a_non_fast_forward_and_nothing_is_sent(self):
        other = self.root / "other"
        other.mkdir()
        self.git("init", "-b", "side", cwd=other)
        self.git("fetch", str(self.remote), self.REF, cwd=other)
        self.git("reset", "--hard", "FETCH_HEAD", cwd=other)
        stranger = self.commit("Z", cwd=other)
        self.git("push", str(self.remote), "HEAD:" + self.REF, "--force", cwd=other)
        result, sent = self.push(self.C, stranger)
        self.assertEqual((result["status"], result["reason"], self.remote_head(), sent),
                         ("rejected", "non-fast-forward before dispatch", stranger, []))

    def test_an_expectation_the_remote_does_not_hold_is_rejected_before_dispatch(self):
        result, sent = self.push(self.C, self.X)
        self.assertEqual((result["status"], self.remote_head(), sent), ("rejected", self.E, []))

    def test_an_unreachable_remote_is_a_refusal_not_absence(self):
        self.remote.rename(self.root / "gone.git")
        with self.assertRaises(policy.Refused):
            self.push(self.C, policy.ABSENT)


if __name__ == "__main__":
    unittest.main()
