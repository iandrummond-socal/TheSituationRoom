"""A room's status must come from the listener on its registered port."""
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import room_tasks
from room.tests.ps_guard import GUARD, GUARD_END
from room.tests.registry_fixture import HISTORIC_TSAR


SCRIPT = Path(__file__).resolve().parents[1] / "room_tasks.ps1"


def setUpModule():
    # This suite drives room_tasks.ps1 through the Windows Task Scheduler; on macOS the room's
    # tasks are launchd agents, covered by test_launchd.
    if sys.platform != "win32":
        raise unittest.SkipTest("room_tasks.ps1 is the Windows Task Scheduler helper; see test_launchd")
MOCK_RESTART = r'''
$script:phase = 'before'
function RoomState {
    if ($script:phase -eq 'before') {
        $script:probeSource = '/api/state fallback'; $script:probeBootId = 'old'
        return [ordered]@{ id='alpha'; up=@UP@; occupied=@UP@; pid=123; boot_id=@OLDBOOT@ }
    }
    if ($script:phase -eq 'stopped') {
        return [ordered]@{ id='alpha'; up=$false; occupied=$false; pid=$null; boot_id=$null }
    }
    $script:probeSource = '/api/identity'; $script:probeBootId = '@NEW@'
    return [ordered]@{ id='alpha'; up=$true; occupied=$true; pid=456; boot_id='@NEW@' }
}
function Listener {
    if ($script:phase -eq 'before' -and @UP@) { return 123 }
    if ($script:phase -eq 'started') { return 456 }
}
function Task { [pscustomobject]@{ State='Ready'; Settings=[pscustomobject]@{ Enabled=$false } } }
function EnsureTask {}
function MatchingDaemons {
    if ($script:phase -eq 'before' -and @UP@) { [pscustomobject]@{ ProcessId=123 } }
    if ($script:phase -eq 'started') { [pscustomobject]@{ ProcessId=456 } }
}
function Get-CimInstance {
    param($ClassName, $Filter)
    if ($Filter -eq 'ProcessId=123') { [pscustomobject]@{ ProcessId=123; ParentProcessId=999 } }
    if ($Filter -eq 'ProcessId=999') { [pscustomobject]@{ ProcessId=999; Name='cmd.exe' } }
}
function Disable-ScheduledTask { param($TaskName) }
function Enable-ScheduledTask { param($TaskName) }
function Start-ScheduledTask { param($TaskName) $script:phase = 'started' }
function Stop-ScheduledTask { [CmdletBinding()] param($TaskName) }
function Stop-Process {
    [CmdletBinding()] param($Id, [switch]$Force)
    if ($Id -eq 123) { $script:phase = 'stopped' }
}
'''


MIGRATE_MOCK = r'''
$script:store = @{}
function New-ScheduledTaskAction { param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{ Execute = $Execute; Arguments = $Argument; WorkingDirectory = $WorkingDirectory } }
function Get-ScheduledTask { [CmdletBinding()] param($TaskName) if ($script:store.ContainsKey($TaskName)) { $script:store[$TaskName] } }
function Set-ScheduledTask {
    [CmdletBinding()] param($TaskName, $Action)
    [Console]::Error.WriteLine("SET $TaskName $($Action.Arguments)")
    $script:store[$TaskName].Actions = @($Action)
}
function Seed([string]$name, [string]$at, [string]$kind, [string]$state = 'Ready') {
    $keep = $script:RoomHome; $script:RoomHome = $at
    $act = switch ($kind) { 'run' { InstalledTaskAction } 'helper' { ExpectedHelper } 'legacy_run' { LegacyTaskAction } 'legacy_helper' { LegacyHelper } }
    $script:RoomHome = $keep
    $script:store[$name] = [pscustomobject]@{ State = $state; Actions = @($act) }
}
'''


class StateHandler(BaseHTTPRequestHandler):
    room_id = "alpha"

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == "/api/identity" and self.server.identity_status != 200:
            self.send_error(self.server.identity_status)
            return
        if self.path not in ("/api/identity", "/api/state"):
            self.send_error(404)
            return
        data = json.dumps({"room_id": self.room_id, "boot_id": "test", "code_ref": "a" * 40}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


class RoomTaskStatus(unittest.TestCase):
    @contextmanager
    def status_server(self, identity_status=200):
        server = ThreadingHTTPServer(("127.0.0.1", 0), StateHandler)
        server.identity_status = identity_status
        server.paths = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_batch_status_returns_each_registered_id(self):
        with self.status_server() as server:
            rows = [{"id": room_id, "port": server.server_port, "room_home": str(SCRIPT.parent)}
                    for room_id in ("alpha", "beta")]
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
                 "-Action", "status_batch"], input=json.dumps(rows), capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertEqual([row["id"] for row in result], ["alpha", "beta"])
            self.assertEqual([row["up"] for row in result], [True, False])

    def test_listener_identity_controls_up_status(self):
        with self.status_server() as server:
            for room_id, expected in (("alpha", True), ("beta", False)):
                with self.subTest(room_id=room_id):
                    proc = subprocess.run(
                        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
                         "-Action", "status", "-Id", room_id, "-Port", str(server.server_port),
                         "-RoomHome", str(SCRIPT.parent)],
                        capture_output=True, text=True, timeout=60, check=False)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    result = json.loads(proc.stdout)
                    self.assertEqual(result["up"], expected)
                    self.assertTrue(result["occupied"])
                    self.assertEqual(result["id"], room_id)
                    self.assertEqual(result["code_ref"], "a" * 40 if expected else None)
                    if not expected:
                        self.assertIn("expected 'beta'", result["error"])
            self.assertEqual(server.paths, ["/api/identity", "/api/identity"])

    def test_identity_404_falls_back_but_other_failure_stays_red(self):
        for status, expected_up, expected_paths in (
            (404, True, ["/api/identity", "/api/state"]),
            (503, False, ["/api/identity"]),
        ):
            with self.subTest(status=status):
                with self.status_server(status) as server:
                    proc = subprocess.run(
                        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
                         "-Action", "status", "-Id", "alpha", "-Port", str(server.server_port),
                         "-RoomHome", str(SCRIPT.parent)],
                        capture_output=True, text=True, timeout=60, check=False)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    result = json.loads(proc.stdout)
                    self.assertEqual(result["up"], expected_up)
                    self.assertIsNone(result["code_ref"])
                    self.assertEqual(server.paths, expected_paths)
                    if not expected_up:
                        self.assertIn("without a readable room identity", result["error"])

    @mock.patch("room.room_tasks.subprocess.run")
    def test_restart_timeout_retains_partial_stderr(self, run):
        stages = ["restart alpha +1.0s: killed pid 123",
                  "restart alpha +2.0s: port 8765 free",
                  "restart alpha +3.0s: task idle",
                  "restart alpha +4.0s: task TSaRRoom_alpha started",
                  "restart alpha +5.0s: identity answered via /api/identity boot=new pid=456"]
        polls = [f"restart alpha +6.0s: poll {i} room state probe started" for i in range(30)]
        progress = "\n".join(stages[:2] + polls + stages[2:])
        run.side_effect = subprocess.TimeoutExpired(["powershell.exe"], 480,
                                                     stderr=progress.encode())
        with self.assertRaises(room_tasks.RoomTaskError) as error:
            room_tasks._invoke("restart", label="restart alpha")
        message = str(error.exception)
        self.assertIn("timed out after 480s", message)
        self.assertTrue(all(stage in message for stage in stages), message)
        self.assertNotIn("poll 0 room", message)
        self.assertIn("poll 5 room", message)
        self.assertIn("poll 29 room", message)
        self.assertLess(message.index(stages[-1]), message.index("poll 5 room"))
        self.assertEqual(run.call_args.kwargs["timeout"], 480)

    @mock.patch("room.room_tasks.subprocess.run")
    def test_other_actions_keep_90_second_limit(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout='{"id":"alpha"}', stderr="")
        for action in ("status", "status_batch", "ensure", "launch", "stop"):
            with self.subTest(action=action):
                self.assertEqual(room_tasks._invoke(action), {"id": "alpha"})
                self.assertEqual(run.call_args.kwargs["timeout"], 90)

    def test_launch_asks_for_the_launch_action_and_takes_only_a_known_word(self):
        for word in room_tasks.LAUNCH_WORDS:
            with self.subTest(word=word), mock.patch.object(room_tasks, "_run", return_value={"id": "alpha", "launch": word}) as run:
                self.assertEqual(room_tasks.launch("alpha"), {"id": "alpha", "launch": word})
                run.assert_called_once_with("launch", "alpha")
        for bad in ({"id": "alpha"}, {"id": "alpha", "launch": "started"}, {"id": "alpha", "launch": True}):
            with self.subTest(bad=bad), mock.patch.object(room_tasks, "_run", return_value=bad), self.assertRaisesRegex(room_tasks.RoomTaskError, "no known launch word"):
                room_tasks.launch("alpha")

    def test_the_launch_script_action_never_waits_for_the_bind_and_never_starts_a_running_task_twice(self):
        """revw 1005765: Running with no listener is startup in progress. The ps1 itself is proved by one live Create after install."""
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertRegex(script, r"ValidateSet\([^)]*'launch'")
        body = re.search(r"function LaunchSelected \{(.*?)\n\}", script, re.S).group(1)
        for word in ("'already running'", "'in progress'", "'launch requested'", "-ceq 'Running'"):
            self.assertIn(word, body)
        for never in ("StartSelected", "WaitTaskIdle", "startWaitS", "Start-Sleep"):
            self.assertNotIn(never, body)
        self.assertEqual(body.count("Start-ScheduledTask"), 1)
        self.assertLess(body.index("'in progress'"), body.index("Start-ScheduledTask"))       # the Running check comes before the one Start

    @mock.patch("room.room_tasks.subprocess.run")
    def test_start_waits_past_the_bind_and_the_outer_bounds_clear_the_inner_wait(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout='{"id":"alpha"}', stderr="")
        room_tasks._invoke("start")
        self.assertEqual(run.call_args.kwargs["timeout"], 420)
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"\$startWaitS = (\d+)", script), [str(room_tasks.INNER_WAIT_S)])
        self.assertGreaterEqual(room_tasks.START_TIMEOUT_S - room_tasks.INNER_WAIT_S, 90)    # setup, a last poll and readback, plus slack
        self.assertGreaterEqual(room_tasks.RESTART_TIMEOUT_S - room_tasks.START_TIMEOUT_S, 60)    # restart's stop
        self.assertGreaterEqual(room_tasks.FRESH_S, room_tasks.FLUSH_S + room_tasks.RESTART_TIMEOUT_S + room_tasks.STATUS_TIMEOUT_S)

    def test_the_registered_project_dir_is_passed_from_the_registry_and_a_missing_registry_refuses(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rooms.json"
            with mock.patch.object(room_tasks.registry, "PATH", path), mock.patch("room.room_tasks._invoke", return_value={"id": "tsar"}) as invoke:
                with self.assertRaisesRegex(room_tasks.registry.RegistryError, "is missing"):
                    room_tasks._run("status", "tsar")                   # no file: no row is invented, so no task is queried
                invoke.assert_not_called()
                row = dict(HISTORIC_TSAR, project_dir=str(Path(folder)), room_home=str(Path(folder) / "tsar-room"),
                           canon_foundation=None)
                path.write_text(json.dumps({"version": 1, "rooms": {"tsar": row}}), encoding="utf-8")
                room_tasks._run("status", "tsar")
                parameters = invoke.call_args.args[1]
                self.assertEqual(parameters[parameters.index("-ProjectDir") + 1], str(Path(folder)))

    @mock.patch("room.room_tasks.subprocess.run")
    def test_nonzero_restart_failure_keeps_stages_and_recent_polls(self, run):
        stages = ["restart alpha +1.0s: killed pid 123",
                  "restart alpha +2.0s: port 8765 free",
                  "restart alpha +3.0s: task idle",
                  "restart alpha +4.0s: task TSaRRoom_alpha started",
                  "restart alpha +5.0s: identity answered via /api/identity boot=new pid=456"]
        polls = [f"restart alpha +6.0s: poll {i} room state probe finished" for i in range(30)]
        progress = "\n".join(stages[:3] + polls + stages[3:] + ["restart failed"])
        run.return_value = subprocess.CompletedProcess([], 1, stdout="", stderr=progress)
        with self.assertRaises(room_tasks.RoomTaskError) as error:
            room_tasks._invoke("restart", label="restart alpha")
        message = str(error.exception)
        self.assertTrue(all(stage in message for stage in stages), message)
        self.assertIn("restart failed", message)
        self.assertNotIn("poll 0 room", message)
        self.assertIn("poll 5 room", message)
        self.assertIn("poll 29 room", message)
        self.assertLess(message.index("restart failed"), message.index("poll 5 room"))
        self.assertEqual(run.call_args.kwargs["timeout"], 480)

    def mock_restart(self, was_up=True, new_boot="new", room_id="alpha", installed_task=False):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        self.assertEqual(source.count(marker), 1)
        mock = (GUARD + MOCK_RESTART.replace("@UP@", "$true" if was_up else "$false").replace("@NEW@", new_boot)
                .replace("@OLDBOOT@", "'old'" if was_up else "$null").replace("id='alpha'", f"id='{room_id}'"))
        if installed_task:
            mock = mock.replace("function EnsureTask {}", "")
            mock += ("\n$taskArguments = '\"' + (Join-Path $env:LOCALAPPDATA 'TSaR\\app\\run_room.vbs') + '\" \"tsar\" \"' + (Join-Path $RoomHome '_scratch\\room.log') + '\"'"
                     "\nfunction Task { [pscustomobject]@{ State='Ready'; Settings=[pscustomobject]@{ Enabled=$false }; "
                     "Actions=@([pscustomobject]@{ Execute='wscript.exe'; Arguments=$taskArguments; WorkingDirectory=$RoomHome }) } }\n")
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "room_tasks_mock.ps1"
            script.write_text(source.replace(marker, "\n" + mock + marker), encoding="utf-8")
            return subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Action", "restart", "-Id", room_id, "-Port", "8765", "-RoomHome", folder],
                capture_output=True, text=True, timeout=30, check=False)

    def migrate(self, setup, room_id="alpha"):
        """Run `migrate_tasks` for `room_id` against an in-memory Scheduler. `setup` is PowerShell that seeds tasks with Seed. The old
        home is the literal C:\\h\\old; the new one is the script's -RoomHome. -> the completed process; SET lines on stderr are the writes."""
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        self.assertEqual(source.count(marker), 1)
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "room_tasks_migrate.ps1"
            script.write_text(source.replace(marker, "\n" + GUARD + MIGRATE_MOCK + setup + marker), encoding="utf-8")
            return subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Action", "migrate_tasks", "-Id", room_id, "-Port", "8765", "-RoomHome", r"C:\h\new", "-ProjectDir", r"C:\p\proj",
                 "-FromHome", r"C:\h\old"], capture_output=True, text=True, timeout=60, check=False)

    SEED_OLD = "Seed $taskName $FromHome 'run'; Seed $restartTaskName $FromHome 'helper'\n"

    def test_migrate_tasks_repoints_a_rooms_run_task_and_helper_and_only_then(self):
        proc = self.migrate(self.SEED_OLD)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "migrated", "helper": "migrated"})
        sets = [line for line in proc.stderr.splitlines() if line.startswith("SET ")]
        self.assertEqual([line.split()[1] for line in sets], ["TSaRRoom_alpha", "TSaRRoom_alpha_Restart"])
        self.assertIn(r"C:\h\new\room.log", sets[0])
        self.assertIn(r"C:\h\new\restart.json", sets[1])
        self.assertNotIn(r"C:\h\old", " ".join(sets))

    def test_migrate_tasks_leaves_a_task_already_on_the_new_form_alone(self):
        proc = self.migrate("Seed $taskName $RoomHome 'run'; Seed $restartTaskName $RoomHome 'helper'\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "already new", "helper": "already new"})
        self.assertNotIn("SET ", proc.stderr)

    def test_migrate_tasks_run_again_finishes_a_pair_left_half_moved(self):
        """The state a failed helper write leaves (run task on one home's form, helper on the other's): a second call moves the one that
        is behind and leaves the other, so move_home_core's restore (a migrate from the new home) brings both back."""
        proc = self.migrate("Seed $taskName $FromHome 'run'; Seed $restartTaskName $RoomHome 'helper'\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "migrated", "helper": "already new"})
        self.assertEqual([line.split()[1] for line in proc.stderr.splitlines() if line.startswith("SET ")], ["TSaRRoom_alpha"])

    def test_migrate_tasks_writes_nothing_when_either_task_is_not_in_an_exact_form(self):
        tampered = self.SEED_OLD + "$script:store[$restartTaskName].Actions[0].Arguments += ' --extra'\n"
        proc = self.migrate(tampered)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("is not in the exact expected form for either home; not migrated", proc.stderr)
        self.assertIn("TSaRRoom_alpha_Restart", proc.stderr)
        self.assertNotIn("SET ", proc.stderr, "the good run task was not written either")

    def test_migrate_tasks_refuses_a_running_task_and_a_missing_run_task(self):
        proc = self.migrate("Seed $taskName $FromHome 'run' 'Running'; Seed $restartTaskName $FromHome 'helper'\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("has a task Running; not migrated", proc.stderr)
        proc = self.migrate("Seed $restartTaskName $FromHome 'helper'\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("task TSaRRoom_alpha is missing; nothing to migrate", proc.stderr)

    def test_migrate_tasks_reports_an_absent_helper_and_never_makes_one(self):
        proc = self.migrate("Seed $taskName $FromHome 'run'\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "migrated", "helper": "absent"})
        self.assertEqual([line.split()[1] for line in proc.stderr.splitlines() if line.startswith("SET ")], ["TSaRRoom_alpha"])

    def test_tsars_run_task_names_its_project_so_only_its_helper_moves(self):
        proc = self.migrate(self.SEED_OLD, room_id="tsar")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "tsar", "run": "already new", "helper": "migrated"})
        self.assertEqual([line.split()[1] for line in proc.stderr.splitlines() if line.startswith("SET ")], ["TSaRRoomRestart"])

    def test_migrate_tasks_converges_a_legacy_wscript_task_to_the_exe_form_at_the_new_home(self):
        """P49-24: the exact wscript form, at either home, is a migration source; every task ends in the exe form at the new home."""
        for run_at, helper_at in (("$FromHome", "$FromHome"), ("$RoomHome", "$RoomHome"), ("$FromHome", "$RoomHome")):
            with self.subTest(run_at=run_at, helper_at=helper_at):
                proc = self.migrate(f"Seed $taskName {run_at} 'legacy_run'; Seed $restartTaskName {helper_at} 'legacy_helper'\n")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "migrated", "helper": "migrated"})
                sets = [line for line in proc.stderr.splitlines() if line.startswith("SET ")]
                self.assertEqual([line.split()[1] for line in sets], ["TSaRRoom_alpha", "TSaRRoom_alpha_Restart"])
                self.assertIn('run-room "alpha" "C:\\h\\new\\room.log"', sets[0])
                self.assertIn('restart-room "alpha" "C:\\h\\new\\restart.json" "C:\\h\\new\\restart.log"', sets[1])

    def test_action_forms_reads_each_rooms_run_task_and_helper_by_the_form_of_its_one_action(self):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        setup = ("Seed 'TSaRRoom_alpha' 'C:\\h\\alpha' 'run'; Seed 'TSaRRoom_alpha_Restart' 'C:\\h\\alpha' 'legacy_helper'\n"
                 "Seed 'TSaRRoom_beta' 'C:\\h\\beta' 'legacy_run'\n"
                 "Seed 'TSaRRoom_delta' 'C:\\h\\delta' 'run'; $script:store['TSaRRoom_delta'].Actions[0].Execute = 'C:\\Windows\\System32\\cmd.exe'\n"
                 "Seed 'TSaRRoom_eps' 'C:\\h\\eps' 'run'; $script:store['TSaRRoom_eps'].Actions = @($script:store['TSaRRoom_eps'].Actions[0], $script:store['TSaRRoom_eps'].Actions[0])\n")
        rows = [{"id": name, "port": 8791 + index, "room_home": f"C:\\h\\{name}"} for index, name in enumerate(("alpha", "beta", "gamma", "delta", "eps"))]
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "room_tasks_forms.ps1"
            script.write_text(source.replace(marker, "\n" + GUARD + MIGRATE_MOCK + setup + marker), encoding="utf-8")
            proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                                   "-Action", "action_forms"], input=json.dumps(rows), capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {
            "alpha": {"run": "exe", "helper": "wscript"}, "beta": {"run": "wscript", "helper": "missing"},
            "gamma": {"run": "missing", "helper": "missing"}, "delta": {"run": "other", "helper": "missing"},
            "eps": {"run": "other", "helper": "missing"}})
        self.assertNotIn("SET ", proc.stderr)                                                       # read-only

    def test_the_python_action_forms_wrapper_reads_one_batch_and_checks_the_answer_names_every_room(self):
        entries = [{"id": "alpha", "port": 1, "room_home": "h", "project_dir": "p"}]
        good = {"alpha": {"run": "exe", "helper": "wscript"}}
        with mock.patch.object(room_tasks, "_invoke", return_value=good) as invoke:
            self.assertEqual(room_tasks.action_forms(entries), good)
        self.assertEqual(invoke.call_args.args[0], "action_forms")
        self.assertEqual(json.loads(invoke.call_args.kwargs["stdin"]), [{"id": "alpha", "port": 1, "room_home": "h"}])
        self.assertEqual(room_tasks.action_forms([]), {})                                           # no rooms: no PowerShell start
        for bad in ({}, {"beta": good["alpha"]}, {"alpha": {"run": "exe"}}, [], "x"):
            with self.subTest(bad=bad), mock.patch.object(room_tasks, "_invoke", return_value=bad), self.assertRaises(room_tasks.RoomTaskError):
                room_tasks.action_forms(entries)

    def test_the_python_wrapper_checks_the_result_names_the_room_and_a_run_task_in_the_new_form(self):
        with mock.patch.object(room_tasks, "_run", return_value={"id": "alpha", "run": "migrated", "helper": "absent"}) as run:
            self.assertEqual(room_tasks.migrate_tasks("alpha", r"C:\h\old")["run"], "migrated")
        run.assert_called_once_with("migrate_tasks", "alpha", extra=("-FromHome", r"C:\h\old"))
        for bad in ({"id": "other", "run": "migrated"}, {"id": "alpha", "run": "failed"}, {"id": "alpha"}, "x"):
            with self.subTest(bad=bad), mock.patch.object(room_tasks, "_run", return_value=bad), \
                    self.assertRaises(room_tasks.RoomTaskError):
                room_tasks.migrate_tasks("alpha", r"C:\h\old")

    UNREGISTER_MOCK = r'''
$script:stuck = @()
$script:unreadable = @()         # tasks whose read fails the way a down Schedule service does (not "no such task")
$script:unreadableAfterRemoval = @()
$script:removed = @()
function Get-ScheduledTask {
    [CmdletBinding()] param($TaskName)
    $fails = ($script:unreadable -contains $TaskName) -or (($script:unreadableAfterRemoval -contains $TaskName) -and ($script:removed -contains $TaskName))
    if ($fails) {
        $PSCmdlet.WriteError([System.Management.Automation.ErrorRecord]::new([System.Exception]::new('The Schedule service is unavailable'),
            'HRESULT 0x800706BA', [System.Management.Automation.ErrorCategory]::ResourceUnavailable, $TaskName))
    } elseif ($script:store.ContainsKey($TaskName)) { $script:store[$TaskName] }
    else {      # what the real cmdlet writes for a name with no task (probed: category ObjectNotFound)
        $PSCmdlet.WriteError([System.Management.Automation.ErrorRecord]::new([System.Exception]::new("No MSFT_ScheduledTask objects found with property 'TaskName' equal to '$TaskName'"),
            'CmdletizationQuery_NotFound_TaskName,Get-ScheduledTask', [System.Management.Automation.ErrorCategory]::ObjectNotFound, $TaskName))
    }
}
function Unregister-ScheduledTask {
    [CmdletBinding()] param($TaskName, $Confirm)
    [Console]::Error.WriteLine("UNREGISTER $TaskName")
    $script:removed += $TaskName
    if ($script:stuck -notcontains $TaskName) { $script:store.Remove($TaskName) }
}
'''
    SEED_HOME = "Seed $taskName $RoomHome 'run'; Seed $restartTaskName $RoomHome 'helper'\n"

    def remove(self, setup, room_id="alpha"):
        """Run `remove_tasks` for `room_id` against an in-memory Scheduler (the same seeding as migrate; the room's home is -RoomHome).
        -> the completed process; UNREGISTER lines on stderr are the removals."""
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        self.assertEqual(source.count(marker), 1)
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "room_tasks_remove.ps1"
            script.write_text(source.replace(marker, "\n" + GUARD + MIGRATE_MOCK + self.UNREGISTER_MOCK + setup + marker), encoding="utf-8")
            return subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Action", "remove_tasks", "-Id", room_id, "-Port", "8765", "-RoomHome", r"C:\h\new", "-ProjectDir", r"C:\p\proj"],
                capture_output=True, text=True, timeout=60, check=False)

    @staticmethod
    def removed(proc):
        return [line.split()[1] for line in proc.stderr.splitlines() if line.startswith("UNREGISTER ")]

    def test_remove_tasks_removes_the_exact_run_task_and_helper_and_reads_each_back(self):
        proc = self.remove(self.SEED_HOME)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "removed", "helper": "removed"})
        self.assertEqual(self.removed(proc), ["TSaRRoom_alpha", "TSaRRoom_alpha_Restart"])

    def test_remove_tasks_also_removes_the_exact_legacy_wscript_form(self):
        proc = self.remove("Seed $taskName $RoomHome 'legacy_run'; Seed $restartTaskName $RoomHome 'legacy_helper'\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "removed", "helper": "removed"})
        self.assertEqual(self.removed(proc), ["TSaRRoom_alpha", "TSaRRoom_alpha_Restart"])

    def test_remove_tasks_reports_a_missing_task_and_removes_the_other(self):
        proc = self.remove("Seed $taskName $RoomHome 'run'\n")
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "removed", "helper": "absent"})
        proc = self.remove("Seed $restartTaskName $RoomHome 'helper'\n")
        self.assertEqual(json.loads(proc.stdout), {"id": "alpha", "run": "absent", "helper": "removed"})
        self.assertEqual(self.removed(self.remove("")), [])

    def test_remove_tasks_checks_each_task_running_before_removing_either(self):
        """The run task's status proves only the run task; a Running helper (or run task) stops the whole removal first."""
        for setup in ("Seed $taskName $RoomHome 'run'; Seed $restartTaskName $RoomHome 'helper' 'Running'\n",
                      "Seed $taskName $RoomHome 'run' 'Running'; Seed $restartTaskName $RoomHome 'helper'\n"):
            proc = self.remove(setup)
            self.assertEqual(proc.returncode, 1, setup)
            self.assertIn("is Running; nothing removed", proc.stderr)
            self.assertEqual(self.removed(proc), [], "neither task was removed")

    def test_remove_tasks_keeps_and_names_a_task_that_is_not_the_exact_installed_form(self):
        tampered = "Seed $taskName $RoomHome 'run'; Seed $restartTaskName $RoomHome 'helper'\n$script:store[$restartTaskName].Actions[0].Arguments += ' --extra'\n"
        proc = self.remove(tampered)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answer = json.loads(proc.stdout)
        self.assertEqual(answer["run"], "removed")
        self.assertEqual(answer["helper"], "kept: TSaRRoom_alpha_Restart is not the exact installed form")
        self.assertEqual(self.removed(proc), ["TSaRRoom_alpha"], "a task it did not make is never removed")
        other_home = self.remove("Seed $taskName 'C:\\h\\other' 'run'; Seed $restartTaskName $RoomHome 'helper'\n")       # a different home's form
        self.assertEqual(json.loads(other_home.stdout)["run"], "kept: TSaRRoom_alpha is not the exact installed form")

    def test_remove_tasks_names_a_removal_that_does_not_read_back_and_still_does_the_other(self):
        proc = self.remove(self.SEED_HOME + "$script:stuck = @($restartTaskName)\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answer = json.loads(proc.stdout)
        self.assertEqual(answer["run"], "removed")
        self.assertEqual(answer["helper"], "NOT removed: it still reads back after the removal")

    def test_remove_tasks_names_a_failed_scheduler_read_and_never_calls_it_absent(self):
        """f-r F2 (qc_a 1003284): only the Scheduler's no-such-task answer is "absent". A read that fails any other way stops the whole
        removal before either task is touched, and a failed read-back is a named NOT removed, never "removed"."""
        proc = self.remove(self.SEED_HOME + "$script:unreadable = @($taskName)\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("cannot read task TSaRRoom_alpha: The Schedule service is unavailable", proc.stderr)
        self.assertEqual(self.removed(proc), [], "nothing was removed on a failed first read")
        self.assertNotIn("absent", proc.stdout)
        proc = self.remove(self.SEED_HOME + "$script:unreadableAfterRemoval = @($restartTaskName)\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answer = json.loads(proc.stdout)
        self.assertEqual(answer["run"], "removed")
        self.assertEqual(answer["helper"], "NOT removed: cannot read task TSaRRoom_alpha_Restart: The Schedule service is unavailable")

    def test_remove_tasks_never_touches_tsars_tasks(self):
        proc = self.remove(self.SEED_HOME, room_id="tsar")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("the tsar tasks are never removed", proc.stderr)
        self.assertEqual(self.removed(proc), [])

    def test_the_python_remove_wrapper_passes_the_removed_rows_identity_and_checks_the_answer(self):
        row = {"id": "alpha", "port": 8791, "room_home": r"C:\h\alpha", "project_dir": r"C:\p\alpha"}
        good = {"id": "alpha", "run": "removed", "helper": "absent"}
        with mock.patch.object(room_tasks, "_invoke", return_value=good) as invoke:
            self.assertEqual(room_tasks.remove_tasks(row), good)
        action, parameters = invoke.call_args.args
        self.assertEqual(action, "remove_tasks")
        self.assertEqual(dict(zip(parameters[::2], parameters[1::2])),
                         {"-Id": "alpha", "-Port": "8791", "-RoomHome": r"C:\h\alpha", "-ProjectDir": r"C:\p\alpha"})
        for bad in ({"id": "other", "run": "removed", "helper": "removed"}, {"id": "alpha", "run": "removed"}, {"id": "alpha"}, "x"):
            with self.subTest(bad=bad), mock.patch.object(room_tasks, "_invoke", return_value=bad), self.assertRaises(room_tasks.RoomTaskError):
                room_tasks.remove_tasks(row)

    def test_daemon_pattern_matches_each_rooms_own_command_line_and_no_other(self):
        python = r'"C:\Program Files\Python313\python.exe" -u -m '
        lines = {"checkout": python + "room", "installed": python + "room --room tsar", "testrun": python + "room.testrun",
                 "switchboard": python + "room.switchboard", "roomb": python + "room --room roomb",
                 "lookalike": python + "room --room tsarx"}
        body = ("$lines = [ordered]@{" + "; ".join(f"{k}='{v}'" for k, v in lines.items()) + "}\n"
                "$out = foreach ($id in 'tsar', 'roomb') { foreach ($k in $lines.Keys) {\n"
                "    [ordered]@{ id = $id; line = $k; match = [bool]($lines[$k] -match (DaemonPattern $id)) } } }\n"
                "ConvertTo-Json -InputObject @($out) -Compress\nexit 0\n")
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "room_tasks_pattern.ps1"
            script.write_text(source.replace(marker, "\n" + GUARD + body + marker), encoding="utf-8")
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Action", "status", "-Id", "alpha", "-Port", "8765", "-RoomHome", folder],
                capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        matched = {(row["id"], row["line"]) for row in json.loads(proc.stdout) if row["match"]}
        self.assertEqual(matched, {("tsar", "checkout"), ("tsar", "installed"), ("roomb", "roomb")})

    def test_restart_of_a_down_room_passes_on_a_verified_new_boot(self):
        proc = self.mock_restart(was_up=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual((result["boot_id"], result["old_boot_id"]), ("new", None))

    def test_ordinary_tsar_restart_works_with_the_real_ensure_task_on_an_installed_action(self):
        proc = self.mock_restart(room_id="tsar", installed_task=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["id"], "tsar")

    def test_restart_that_returns_on_the_same_boot_fails_by_name(self):
        proc = self.mock_restart(new_boot="old")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("still reports its old boot old", proc.stderr)

    def test_mock_restart_emits_steps_on_stderr_and_one_json_result(self):
        proc = self.mock_restart()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual((result["pid"], result["boot_id"], result["old_boot_id"]), (456, "new", "old"))
        steps = ("probe /api/state fallback", "killed pid 123", "port 8765 free", "task TSaRRoom_alpha started",
                 "poll 0 room state probe started", "poll 0 room state probe finished",
                 "identity answered via /api/identity boot=new", "one room daemon confirmed",
                 "final room status probe finished: up=True boot=new")
        positions = [proc.stderr.find(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(all(position >= 0 for position in positions), proc.stderr)
        self.assertRegex(proc.stderr, r"restart alpha \+\d+\.\ds: probe /api/state fallback")


class ActivationTaskPreflight(unittest.TestCase):
    def preflight(self, kind="installed", helper="absent", room_id="alpha", repo="checkout", project_dir=True):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        mock = r'''
$env:LOCALAPPDATA = Join-Path $RoomHome 'local'
$checkoutDir = Join-Path $RoomHome 'checkout'
$repo = Join-Path $RoomHome '@REPO@'
$script = Join-Path $repo 'room\run_hidden.vbs'
$restartScript = Join-Path $repo 'room\restart_hidden.vbs'
$app = Join-Path $env:LOCALAPPDATA 'TSaR\app'
$launcher = Join-Path $app 'run_room.vbs'
$log = if ($Id -ceq 'tsar') { Join-Path $checkoutDir '_scratch\room.log' } else { Join-Path $RoomHome 'room.log' }
$actionArguments = '"' + $launcher + '" "' + $Id + '" "' + $log + '"'
$actionRow = [pscustomobject]@{ Execute=(Join-Path $env:SystemRoot 'System32\wscript.exe'); Arguments=$actionArguments; WorkingDirectory=$app }
$script:taskFixture = [pscustomobject]@{ Actions=@($actionRow) }
switch ('@KIND@') {
    'missing' { $script:taskFixture = $null }
    'checkout' { $actionRow.Arguments = '"' + $script + '"'; $actionRow.WorkingDirectory = $repo }
    'multiple' { $script:taskFixture.Actions = @($actionRow, $actionRow) }
    'arguments' { $actionRow.Arguments += ' "extra"' }
    'executable' { $actionRow.Execute = 'powershell.exe' }
    'directory' { $actionRow.WorkingDirectory = $repo }
    'tsarlog' { $actionRow.Arguments = '"' + $launcher + '" "' + $Id + '" "' + (Join-Path $RoomHome 'room.log') + '"' }
    'exe' { $actionRow.Execute = Join-Path $app 'tsar_launch.exe'; $actionRow.Arguments = 'run-room "' + $Id + '" "' + $log + '"' }
    'exe_extra' { $actionRow.Execute = Join-Path $app 'tsar_launch.exe'; $actionRow.Arguments = 'run-room "' + $Id + '" "' + $log + '" "extra"' }
    'exe_verb' { $actionRow.Execute = Join-Path $app 'tsar_launch.exe'; $actionRow.Arguments = 'run-switchboard "' + $log + '"' }
}
$stable = '"' + (Join-Path $app 'restart_room.vbs') + '" "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"'
$oldForm = '"' + (Join-Path $checkoutDir 'room\restart_hidden.vbs') + '" "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"'
$helperAction = [pscustomobject]@{ Execute=(Join-Path $env:SystemRoot 'System32\wscript.exe'); Arguments=$stable; WorkingDirectory=$app }
$script:helperFixture = if ('@HELPER@' -eq 'absent') { $null } else { [pscustomobject]@{ State='Ready'; Actions=@($helperAction) } }
switch ('@HELPER@') {
    'running' { $script:helperFixture.State = 'Running' }
    'exe' { $helperAction.Execute = Join-Path $app 'tsar_launch.exe'; $helperAction.Arguments = 'restart-room "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"' }
    'exe_arguments' { $helperAction.Execute = Join-Path $app 'tsar_launch.exe'; $helperAction.Arguments = 'restart-room "' + $Id + '" "x"' }
    'old' { $helperAction.Arguments = $oldForm; $helperAction.WorkingDirectory = $checkoutDir }
    'arguments' { $helperAction.Arguments += ' "extra"' }
    'executable' { $helperAction.Execute = 'powershell.exe' }
    'directory' { $helperAction.WorkingDirectory = $repo }
    'multiple' { $script:helperFixture.Actions = @($helperAction, $helperAction) }
}
function Task { $script:taskFixture }
function Get-ScheduledTask { param($TaskName, $ErrorAction) $script:helperFixture }
function EnsureTask { throw 'unexpected daemon task ensure' }
function EnsureRestartTask { throw 'unexpected helper task ensure' }
function Register-ScheduledTask { throw 'unexpected task creation' }
function Start-ScheduledTask { throw 'unexpected task start' }
function Stop-ScheduledTask { throw 'unexpected task stop' }
function RoomState { throw 'unexpected listener probe' }
'''
        mock = GUARD + mock.replace("@KIND@", kind).replace("@HELPER@", helper).replace("@REPO@", repo)
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "activation_preflight.ps1"
            script.write_text(source.replace(marker, "\n" + mock + marker), encoding="utf-8")
            extra = ["-ProjectDir", str(Path(folder) / "checkout")] if project_dir else []
            return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                   "-File", str(script), "-Action", "activation_preflight", "-Id", room_id,
                                   "-Port", "8765", "-RoomHome", folder, *extra], capture_output=True, text=True, timeout=30)

    def test_installed_daemon_action_accepts_absent_or_idle_compatible_helper_without_mutation(self):
        for room_id in ("alpha", "tsar"):
            for helper in ("absent", "ready"):
                with self.subTest(room_id=room_id, helper=helper):
                    proc = self.preflight(helper=helper, room_id=room_id)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(json.loads(proc.stdout), {"id": room_id, "runtime": "installed"})

    def test_the_exe_form_is_accepted_beside_the_legacy_wscript_form_for_the_task_and_the_helper(self):
        """P49-24: both exact forms pass (the legacy one is migrated by EnsureTask, not here); the exe's own forms are exact too."""
        for room_id in ("alpha", "tsar"):
            for kind, helper in (("exe", "exe"), ("exe", "ready"), ("installed", "exe")):
                with self.subTest(room_id=room_id, kind=kind, helper=helper):
                    proc = self.preflight(kind=kind, helper=helper, room_id=room_id)
                    self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_an_exe_task_or_helper_with_other_arguments_or_the_wrong_verb_is_refused_without_mutation(self):
        for kind in ("exe_extra", "exe_verb"):
            with self.subTest(kind=kind):
                proc = self.preflight(kind=kind)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("task TSaRRoom_alpha", proc.stderr)
                self.assertNotIn("unexpected", proc.stderr)
        proc = self.preflight(helper="exe_arguments")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("restart helper", proc.stderr)

    def test_the_expected_forms_follow_the_registered_project_not_the_script_location(self):
        # the checkout CLI and an app\<sha> copy run the same script from different places; both must expect the same forms
        for repo in ("checkout", "app_copy"):
            with self.subTest(repo=repo):
                proc = self.preflight(helper="ready", room_id="tsar", repo=repo)
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_an_old_checkout_form_helper_is_refused_by_name_not_accepted_beside_the_new_one(self):
        for room_id in ("alpha", "tsar"):
            for repo in ("checkout", "app_copy"):
                with self.subTest(room_id=room_id, repo=repo):
                    proc = self.preflight(helper="old", room_id=room_id, repo=repo)
                    self.assertEqual(proc.returncode, 1)
                    self.assertIn("restart helper", proc.stderr)
                    self.assertIn("explicit migration", proc.stderr)
                    self.assertNotIn("unexpected", proc.stderr)

    def test_tsar_without_a_registered_project_dir_refuses_instead_of_guessing_from_the_script(self):
        proc = self.preflight(room_id="tsar", project_dir=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no registered project_dir", proc.stderr)
        self.assertNotIn("unexpected", proc.stderr)

    def test_missing_checkout_multiple_or_mismatched_room_actions_refuse_without_mutation(self):
        for kind in ("missing", "checkout", "multiple", "arguments", "executable", "directory", "tsarlog"):
            with self.subTest(kind=kind):
                proc = self.preflight(kind=kind, room_id="tsar")
                self.assertEqual(proc.returncode, 1)
                self.assertIn("task TSaRRoom", proc.stderr)
                self.assertNotIn("unexpected", proc.stderr)

    def test_running_or_incompatible_existing_helper_refuses_without_mutation(self):
        for helper in ("running", "arguments", "executable", "directory", "multiple"):
            with self.subTest(helper=helper):
                proc = self.preflight(helper=helper)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("restart helper", proc.stderr)
                self.assertNotIn("unexpected", proc.stderr)


class SchedulerGuard(unittest.TestCase):
    """The guard every mocking PowerShell suite starts with is itself pinned (OC room:413905)."""
    def run_ps(self, text):
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", text],
                              capture_output=True, text=True, timeout=60)

    def test_the_guard_aborts_before_any_test_body_when_the_real_module_is_loaded(self):
        proc = self.run_ps("Import-Module ScheduledTasks\n" + GUARD + "\n'test body ran'")
        self.assertEqual(proc.returncode, 99)
        self.assertNotIn("test body ran", proc.stdout)
        self.assertIn("real ScheduledTasks module is loaded", proc.stderr)

    def test_the_guard_makes_every_unmocked_scheduler_cmdlet_throw_and_never_loads_the_module(self):
        cmdlets = [f"{verb}-ScheduledTask" for verb in ("Register", "Set", "Get", "Unregister", "Start", "Stop", "Enable", "Disable")] + \
                  [f"New-ScheduledTask{noun}" for noun in ("Action", "Principal", "SettingsSet", "Trigger")]
        body = "\n".join(f"try {{ {c} -TaskName x | Out-Null; 'REACHED {c}' }} catch {{ if ($_.Exception.Message -notmatch 'GUARD') {{ 'WRONG {c}' }} }}"
                         for c in cmdlets)
        proc = self.run_ps(GUARD + "\n" + body + "\n" + GUARD_END + "\n'clean'")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "clean")


class EnsureRestartHelper(unittest.TestCase):
    """EnsureRestartTask asks the same ExpectedHelper question the activation preflight does."""
    def ensure(self, helper="absent", launchers=("tsar_launch.exe",), room_id="tsar"):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        mock = r'''
$env:LOCALAPPDATA = Join-Path $RoomHome 'local'
$checkoutDir = Join-Path $RoomHome 'checkout'
$app = Join-Path $env:LOCALAPPDATA 'TSaR\app'
New-Item -ItemType Directory -Path $app -Force | Out-Null
foreach ($name in '@LAUNCHERS@'.Split(',', [StringSplitOptions]::RemoveEmptyEntries)) { 'x' | Set-Content -LiteralPath (Join-Path $app $name) }
$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
function New-ScheduledTaskAction { param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{ Execute=$Execute; Arguments=$Argument; WorkingDirectory=$WorkingDirectory } }
function New-ScheduledTaskPrincipal { param($UserId, $LogonType, $RunLevel) 'principal' }
function New-ScheduledTaskSettingsSet { param($MultipleInstances, $ExecutionTimeLimit) 'settings' }
$tail = '" "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"'
$exeArguments = 'restart-room "' + $Id + '" "' + (Join-Path $RoomHome 'restart.json') + '" "' + (Join-Path $RoomHome 'restart.log') + '"'
$helperRow = [pscustomobject]@{ Execute=$wscript; Arguments=('"' + (Join-Path $app 'restart_room.vbs') + $tail); WorkingDirectory=$app }
if ('@HELPER@' -eq 'old') { $helperRow.Arguments = '"' + (Join-Path $checkoutDir 'room\restart_hidden.vbs') + $tail; $helperRow.WorkingDirectory = $checkoutDir }
if ('@HELPER@' -eq 'ready') { $helperRow.Execute = Join-Path $app 'tsar_launch.exe'; $helperRow.Arguments = $exeArguments }
$script:helperFixture = if ('@HELPER@' -eq 'absent') { $null } else { [pscustomobject]@{ State=$(if ('@HELPER@' -eq 'legacy_running') { 'Running' } else { 'Ready' }); Actions=@($helperRow) } }
function Get-ScheduledTask { param($TaskName, $ErrorAction) $script:helperFixture }
function Register-ScheduledTask { param($TaskName, $Action, $Principal, $Settings)
    ConvertTo-Json -Compress ([ordered]@{ via='register'; name=$TaskName; execute=$Action.Execute; arguments=$Action.Arguments; wd=$Action.WorkingDirectory; priority=$Settings.Priority }) |
        Set-Content -LiteralPath (Join-Path $RoomHome 'registered.json') -Encoding UTF8 }
function Set-ScheduledTask { param($TaskName, $Action)
    ConvertTo-Json -Compress ([ordered]@{ via='set'; name=$TaskName; execute=$Action.Execute; arguments=$Action.Arguments; wd=$Action.WorkingDirectory }) |
        Set-Content -LiteralPath (Join-Path $RoomHome 'registered.json') -Encoding UTF8
    $script:helperFixture = [pscustomobject]@{ State='Ready'; Actions=@($Action) } }
EnsureRestartTask
@END@
exit 0
'''
        mock = GUARD + mock.replace("@LAUNCHERS@", ",".join(launchers)).replace("@HELPER@", helper).replace("@END@", GUARD_END)
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "ensure_helper.ps1"
            script.write_text(source.replace(marker, "\n" + mock + marker), encoding="utf-8")
            proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                                   "-Action", "ensure", "-Id", room_id, "-Port", "8765", "-RoomHome", folder,
                                   "-ProjectDir", str(Path(folder) / "checkout")], capture_output=True, text=True, timeout=30)
            registered = Path(folder) / "registered.json"
            row = json.loads(registered.read_text(encoding="utf-8-sig")) if registered.exists() else None
            receipt = Path(folder) / "task_migration.log"
            if row is not None and receipt.exists():
                row["receipt"] = receipt.read_text(encoding="ascii")
            return proc, row, folder

    def test_a_room_gets_the_exe_helper(self):
        proc, row, folder = self.ensure()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        app = Path(folder) / "local" / "TSaR" / "app"
        # the installed helper action: tsar_launch.exe from the app dir, the verb, room id, then the room's restart.json and restart.log
        self.assertEqual((row["via"], row["execute"]), ("register", str(app / "tsar_launch.exe")))
        self.assertEqual(row["arguments"], f'restart-room "tsar" "{Path(folder) / "restart.json"}" "{Path(folder) / "restart.log"}"')
        self.assertEqual(row["wd"], str(app))

    def test_the_exact_existing_helper_is_reused_and_nothing_is_registered(self):
        proc, row, _ = self.ensure(helper="ready")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsNone(row)

    def test_a_helper_of_the_old_checkout_form_is_refused_by_name_and_never_replaced(self):
        proc, row, _ = self.ensure(helper="old")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("refusing to replace it", proc.stderr)
        self.assertIsNone(row)

    def test_a_legacy_wscript_helper_that_is_not_running_is_migrated_with_a_receipt_and_a_running_one_is_left(self):
        proc, row, folder = self.ensure(helper="legacy")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        app = Path(folder) / "local" / "TSaR" / "app"
        self.assertEqual((row["via"], row["execute"], row["wd"]), ("set", str(app / "tsar_launch.exe"), str(app)))   # Set-ScheduledTask: action only
        self.assertEqual(row["arguments"], f'restart-room "tsar" "{Path(folder) / "restart.json"}" "{Path(folder) / "restart.log"}"')
        self.assertIn(f'TSaRRoomRestart wscript -> tsar_launch.exe; was Execute=', row["receipt"])             # the old action is on record
        self.assertIn(str(app / "restart_room.vbs"), row["receipt"])
        proc, row, _ = self.ensure(helper="legacy_running")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsNone(row)                                                                   # finishes as it is; moves at its next ensure

    def test_a_legacy_helper_is_not_migrated_without_the_installed_exe(self):
        proc, row, _ = self.ensure(helper="legacy", launchers=())
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no installed runtime launcher", proc.stderr)
        self.assertIsNone(row)

    def test_a_missing_installed_launcher_is_refused_by_name_before_anything_is_registered(self):
        for launchers in ((), ("run_room.vbs",), ("restart_room.vbs",)):                  # the pre-exe launchers are no substitute
            with self.subTest(launchers=launchers):
                proc, row, _ = self.ensure(launchers=launchers)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("no installed runtime launcher", proc.stderr)
                self.assertIsNone(row)


class EnsureRoomTask(unittest.TestCase):
    """A new room's task is registered in the installed form only, and only once both installed launchers exist (P21-6)."""
    def ensure(self, task="absent", launchers=("tsar_launch.exe",), room_id="alpha"):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        mock = r'''
$env:LOCALAPPDATA = Join-Path $RoomHome 'local'
$app = Join-Path $env:LOCALAPPDATA 'TSaR\app'
New-Item -ItemType Directory -Path $app -Force | Out-Null
foreach ($name in '@LAUNCHERS@'.Split(',', [StringSplitOptions]::RemoveEmptyEntries)) { 'x' | Set-Content -LiteralPath (Join-Path $app $name) }
$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
$log = if ($Id -ceq 'tsar') { Join-Path $ProjectDir '_scratch\room.log' } else { Join-Path $RoomHome 'room.log' }
$legacy = '"' + (Join-Path $app 'run_room.vbs') + '" "' + $Id + '" "' + $log + '"'
$checkout = '"' + (Join-Path $RoomHome 'checkout\room\run_hidden.vbs') + '" "' + $Id + '" "' + $log + '"'
$row = [pscustomobject]@{ Execute=(Join-Path $app 'tsar_launch.exe'); Arguments=('run-room "' + $Id + '" "' + $log + '"'); WorkingDirectory=$app }
if ('@TASK@' -eq 'legacy' -or '@TASK@' -eq 'legacy_running') { $row.Execute = $wscript; $row.Arguments = $legacy }
if ('@TASK@' -eq 'checkout') { $row.Execute = $wscript; $row.Arguments = $checkout; $row.WorkingDirectory = $RoomHome }
$script:taskFixture = if ('@TASK@' -eq 'absent') { $null } else { [pscustomobject]@{ State=$(if ('@TASK@' -eq 'legacy_running') { 'Running' } else { 'Ready' }); Actions=@($row) } }
function Task { $script:taskFixture }
function Get-ScheduledTask { param($TaskName, $ErrorAction) $script:taskFixture }
function Set-ScheduledTask { param($TaskName, $Action)
    ConvertTo-Json -Compress ([ordered]@{ via='set'; name=$TaskName; execute=$Action.Execute; arguments=$Action.Arguments; wd=$Action.WorkingDirectory }) |
        Set-Content -LiteralPath (Join-Path $RoomHome 'registered.json') -Encoding UTF8
    $script:taskFixture = [pscustomobject]@{ State='Ready'; Actions=@($Action) } }
function New-ScheduledTaskAction { param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{ Execute=$Execute; Arguments=$Argument; WorkingDirectory=$WorkingDirectory } }
function New-ScheduledTaskPrincipal { param($UserId, $LogonType, $RunLevel) 'principal' }
function New-ScheduledTaskTrigger { param([switch]$AtLogOn, [switch]$Once, $User, $At, $RepetitionInterval, $RepetitionDuration) 'trigger' }
function New-ScheduledTaskSettingsSet { param($MultipleInstances, $ExecutionTimeLimit, $RestartInterval, $RestartCount, $Priority) [pscustomobject]@{ Priority=$Priority } }
function Register-ScheduledTask { param($TaskName, $Action, $Principal, $Trigger, $Settings)
    ConvertTo-Json -Compress ([ordered]@{ via='register'; name=$TaskName; execute=$Action.Execute; arguments=$Action.Arguments; wd=$Action.WorkingDirectory; priority=$Settings.Priority }) |
        Set-Content -LiteralPath (Join-Path $RoomHome 'registered.json') -Encoding UTF8 }
EnsureTask
@END@
exit 0
'''
        mock = GUARD + mock.replace("@LAUNCHERS@", ",".join(launchers)).replace("@TASK@", task).replace("@END@", GUARD_END)
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "ensure_task.ps1"
            script.write_text(source.replace(marker, "\n" + mock + marker), encoding="utf-8")
            proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                                   "-Action", "ensure", "-Id", room_id, "-Port", "8765", "-RoomHome", folder,
                                   "-ProjectDir", str(Path(folder) / "checkout")], capture_output=True, text=True, timeout=30)
            registered = Path(folder) / "registered.json"
            row = json.loads(registered.read_text(encoding="utf-8-sig")) if registered.exists() else None
            receipt = Path(folder) / "task_migration.log"
            if row is not None and receipt.exists():
                row["receipt"] = receipt.read_text(encoding="ascii")
            return proc, row, folder

    def test_a_new_room_task_is_registered_in_the_exe_form(self):
        proc, row, folder = self.ensure()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        app = Path(folder) / "local" / "TSaR" / "app"
        self.assertEqual((row["via"], row["name"], row["execute"]), ("register", "TSaRRoom_alpha", str(app / "tsar_launch.exe")))
        self.assertEqual(row["arguments"], f'run-room "alpha" "{Path(folder) / "room.log"}"'); self.assertEqual(row["priority"], 4)  # P23-135: Normal, not the Scheduler's default 7 (BelowNormal)
        self.assertIn("-RestartCount 999 -Priority 4", (Path(__file__).resolve().parents[1] / "switchboard_task.ps1").read_text(encoding="utf-8"))   # the switchboard's task builder, pinned by its literal
        self.assertEqual(row["wd"], str(app))

    def test_a_missing_installed_launcher_is_refused_by_name_before_anything_is_registered(self):
        for launchers in ((), ("run_room.vbs",), ("restart_room.vbs",)):                  # the pre-exe launchers are no substitute
            with self.subTest(launchers=launchers):
                proc, row, _ = self.ensure(launchers=launchers)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("no installed runtime launcher", proc.stderr)
                self.assertIsNone(row)

    def test_the_exact_installed_task_is_reused_and_nothing_is_registered(self):
        proc, row, _ = self.ensure(task="installed")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsNone(row)

    def test_a_legacy_wscript_room_task_is_migrated_to_the_exe_with_a_receipt_in_the_rooms_home(self):
        proc, row, folder = self.ensure(task="legacy")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        app = Path(folder) / "local" / "TSaR" / "app"
        self.assertEqual((row["via"], row["name"], row["execute"], row["wd"]), ("set", "TSaRRoom_alpha", str(app / "tsar_launch.exe"), str(app)))
        self.assertEqual(row["arguments"], f'run-room "alpha" "{Path(folder) / "room.log"}"')
        self.assertIn("TSaRRoom_alpha wscript -> tsar_launch.exe; was Execute=", row["receipt"])
        self.assertIn(f'"{app / "run_room.vbs"}" "alpha"', row["receipt"])                          # the old action, on record

    def test_a_legacy_task_is_not_migrated_without_the_exe_and_tsars_only_when_its_project_dir_is_known(self):
        proc, row, _ = self.ensure(task="legacy", launchers=("run_room.vbs",))
        self.assertEqual((proc.returncode, row), (1, None))
        self.assertIn("no installed runtime launcher", proc.stderr)
        proc, row, folder = self.ensure(task="legacy", room_id="tsar")                            # the harness passes -ProjectDir
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(row["arguments"], f'run-room "tsar" "{Path(folder) / "checkout" / "_scratch" / "room.log"}"')
        proc, row, _ = self.ensure(task="checkout", room_id="tsar")                               # tsar's checkout form is left exactly as it is
        self.assertEqual((proc.returncode, row), (0, None))

    def test_an_existing_checkout_form_task_is_refused_by_name_and_never_replaced(self):
        proc, row, _ = self.ensure(task="checkout")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("task TSaRRoom_alpha exists with a different action", proc.stderr)
        self.assertIsNone(row)


class ProofMany(unittest.TestCase):
    """P25-1: proof_batch's one complete process and listener read. The real-box tests are the positive controls."""
    ENTRY = {"id": "zzproof", "port": 1}

    def entry(self, home):
        return {**self.ENTRY, "room_home": str(home)}

    def test_the_answer_must_name_exactly_the_rooms_asked_for_with_both_sections(self):
        for bad in ([], {"controls": {}, "rooms": {}}, {"controls": {}}, {"rooms": {"zzproof": {}}}, {"controls": {}, "rooms": {"x": {}}}):
            with self.subTest(bad=bad), mock.patch.object(room_tasks, "_invoke", return_value=bad):
                with self.assertRaises(room_tasks.RoomTaskError):
                    room_tasks.proof_many([self.entry("C:/h")])
        good = {"controls": {"pid_seen": True}, "rooms": {"zzproof": {}}}
        with mock.patch.object(room_tasks, "_invoke", return_value=good) as invoke:
            self.assertEqual(room_tasks.proof_many([self.entry("C:/h")]), good)
        self.assertEqual(json.loads(invoke.call_args.kwargs["stdin"]), [{"id": "zzproof", "port": 1, "room_home": "C:/h"}])

    def test_the_real_read_has_both_controls_and_sees_a_process_that_names_the_chairs_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / "zzproof_home"
            chairs = home / "chairs" / "c1" / "g1"
            chairs.mkdir(parents=True)
            sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
            census_child = subprocess.Popen([*sleeper, str(chairs)])
            # P46-21: a shim is python running shim.py as its script with --dir under the chairs folder; the lines that only look like one stay `other`
            script = Path(folder) / "room" / "shim.py"
            script.parent.mkdir()
            script.write_text("import time; time.sleep(60)\n", encoding="utf-8")
            shim_child = subprocess.Popen([sys.executable, str(script), "--headless", "--dir", str(chairs), "--cwd", folder])
            elsewhere_child = subprocess.Popen([sys.executable, str(script), "--dir", folder, "--cwd", str(chairs)])      # the chairs folder, but not as --dir
            lookalike_child = subprocess.Popen([*sleeper, str(chairs), "room\\shim.py"])      # the old shape: shim.py as an argument of -c
            lifecycle_child = subprocess.Popen([*sleeper, "room.room_tasks", "restart", "zzproof"])
            other_child = subprocess.Popen([*sleeper, "room.room_tasks", "restart", "zzproofx"])      # another room's id: must not match
            try:
                time.sleep(1.5)
                got = room_tasks.proof_many([self.entry(home)])
            finally:
                for child in (census_child, shim_child, elsewhere_child, lookalike_child, lifecycle_child, other_child):
                    child.kill()
                    child.wait()
        self.assertIs(got["controls"]["pid_seen"], True)                # the script's own process is in the process read
        self.assertIs(got["controls"]["port_135"], True)                # the listener read can see a port that is certainly open
        self.assertIsInstance(got["controls"]["null_lines"], list)
        mine = got["rooms"]["zzproof"]
        self.assertEqual((mine["task_state"], mine["helper_running"], mine["listener"], mine["daemons"]), ("Missing", False, False, 0))
        self.assertEqual({c["pid"]: (c["name"], c["shape"]) for c in mine["census"]},
                         {census_child.pid: ("python.exe", "other"), shim_child.pid: ("python.exe", "shim"),
                          elsewhere_child.pid: ("python.exe", "other"), lookalike_child.pid: ("python.exe", "other")})
        self.assertIn(lifecycle_child.pid, mine["lifecycle"])
        self.assertNotIn(other_child.pid, mine["lifecycle"])
        self.assertNotIn(census_child.pid, mine["lifecycle"])           # naming the chairs folder is not a lifecycle operation

    def test_a_listener_on_the_rooms_port_is_reported(self):
        with tempfile.TemporaryDirectory() as folder, StateServer() as server:
            got = room_tasks.proof_many([{"id": "zzproof", "port": server.server_port, "room_home": folder}])
        self.assertIs(got["rooms"]["zzproof"]["listener"], True)


NULL_RECHECK = r'''
function Get-CimInstance {
    [CmdletBinding()] param($ClassName, $Filter)
    $t1 = [datetime]'2026-10-24T05:00:00Z'; $t2 = [datetime]'2026-10-24T05:30:00Z'
    function P($id, $name, $line, $when) { [pscustomobject]@{ ProcessId = $id; Name = $name; CommandLine = $line; CreationDate = $when } }
    if (-not $Filter) {
        return @((P $PID 'powershell.exe' 'powershell x' $t1), (P 1001 'claude.exe' $null $t1), (P 1002 'node.exe' $null $t1),
                 (P 1003 'codex.exe' $null $t1), (P 1004 'python.exe' $null $t1), (P 1005 'claude.exe' $null $t1),
                 (P 1006 'wt.exe' $null $t1), (P 1007 'node.exe' $null $null),
                 (P 1008 'claude.exe' ('claude --add-dir @CHAIRS@c1\g1 --settings C:\elsewhere\s.json') $t1))
    }
    switch ($Filter) {
        'ProcessId=1001' { P 1001 'claude.exe' ('claude --settings @CHAIRS@c1\g1\settings.json --mcp-config @CHAIRS@c1\g1\mcp.json') $t1 }
        'ProcessId=1002' { P 1002 'node.exe' 'node unrelated.js' $t1 }
        'ProcessId=1003' { }
        'ProcessId=1004' { P 1004 'python.exe' $null $t2 }
        'ProcessId=1005' { P 1005 'claude.exe' $null $t1 }
        'ProcessId=1006' { throw 'access denied' }
        'ProcessId=1007' { P 1007 'node.exe' 'node late.js' $t1 }
    }
}
function Get-NetTCPConnection { [CmdletBinding()] param($State) [pscustomobject]@{ LocalPort = 135; OwningProcess = 4 } }
function Get-ScheduledTask { [CmdletBinding()] param($TaskName) }
function Task { $null }
ConvertTo-Json -InputObject (ProofBatch @([pscustomobject]@{ id = 'alpha'; port = 8765; room_home = '@HOME@' })) -Depth 6 -Compress
exit 0
'''


class NullRecheck(unittest.TestCase):
    """orch#143: a process whose line is unreadable in the one snapshot is re-read once against its own pid and creation time."""
    def test_each_unreadable_candidate_lands_in_exactly_one_of_gone_resolved_or_kept(self):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        with tempfile.TemporaryDirectory() as folder:
            body = NULL_RECHECK.replace("@HOME@", folder.replace("\\", "/")).replace("@CHAIRS@", folder + "\\chairs\\")
            script = Path(folder) / "room_tasks_recheck.ps1"
            script.write_text(source.replace(marker, "\n" + GUARD + body + marker), encoding="utf-8")
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Action", "status", "-Id", "alpha", "-Port", "8765", "-RoomHome", folder],
                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = json.loads(proc.stdout)
        controls = got["controls"]
        self.assertEqual((controls["null_gone"], controls["null_resolved"], controls["null_kept"]), (2, 2, 3))   # 1003/1004, 1001/1002, 1005-1007
        self.assertEqual([row["pid"] for row in controls["null_lines"]], [1005, 1006, 1007])    # live null, failed re-read, no creation time
        self.assertIsNone(controls["null_lines"][2]["created"])
        self.assertEqual([(c["pid"], c["shape"]) for c in got["rooms"]["alpha"]["census"]], [(1001, "claude"), (1008, "other")])    # the resolved line names the chairs folder; 1002's does not
        # 1001 carries --settings and --mcp-config under it, so it is a Claude pane; 1008 only names the folder (--add-dir), so it is not
        self.assertIs(controls["pid_seen"], True)


CREATED_SNAPSHOT = r'''
function Get-CimInstance {
    [CmdletBinding()] param($ClassName, $Filter)
    @(@{ pid = 7; when = [datetime]'2026-10-24T05:00:00Z' }, @{ pid = 8; when = $null }, @{ pid = @PIDROW@; when = [datetime]'2026-10-24T05:30:00Z' }) |
        ForEach-Object { [pscustomobject]@{ ProcessId = $_.pid; CreationDate = $_.when } }
}
'''


class CreatedSnapshot(unittest.TestCase):
    """room_stop recovers a report pair whose handle is refused from this one table read (pid -> creation FILETIME + a control)."""
    def snapshot(self, own_pid_listed):
        source = SCRIPT.read_text(encoding="utf-8")
        marker = "\ntry {\n    if ($Action -eq 'status_batch') {"
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "room_tasks_snapshot.ps1"
            body = CREATED_SNAPSHOT.replace("@PIDROW@", "$PID" if own_pid_listed else "99")
            script.write_text(source.replace(marker, "\n" + GUARD + body + marker), encoding="utf-8")
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Action", "created_snapshot"], capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_rows_are_pid_to_filetime_with_a_null_for_a_missing_creation_date_and_the_own_pid_control(self):
        got = self.snapshot(own_pid_listed=True)
        self.assertIs(got["control"], True)
        self.assertEqual((got["rows"]["7"], got["rows"]["8"]), (134372916000000000, None))
        self.assertEqual(len(got["rows"]), 3)

    def test_a_table_without_the_own_pid_reports_its_control_unseen(self):
        self.assertIs(self.snapshot(own_pid_listed=False)["control"], False)


class StateServer:
    """A throwaway local listener on a free port."""
    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self.server

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class CliRestart(unittest.TestCase):
    """The CLI restart (restart_room.ps1) runs under the receipt a page restart writes, in this process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patcher = mock.patch.object(room_tasks.registry, "get", lambda room_id: {"id": room_id, "room_home": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.seen = []

    def run_fn(self, helper_running=False, restart=None):
        def run(action, room_id):
            if action == "helper_state":
                return {"id": room_id, "running": helper_running}
            self.seen.append(room_tasks.read_receipt(room_id))
            if restart:
                raise restart
            return {"id": room_id, "up": True, "boot_id": "new", "old_boot_id": "old", "pid": 5}
        return run

    def test_the_restart_runs_under_an_accepted_then_running_receipt_marked_cli_and_ends_ok(self):
        with mock.patch.object(room_tasks, "_run", self.run_fn()):
            result = room_tasks.cli_restart("alpha")
        self.assertEqual(result["boot_id"], "new")
        self.assertEqual((self.seen[0]["state"], self.seen[0]["source"]), ("running", "cli"))        # the receipt is live DURING the restart
        final = room_tasks.read_receipt("alpha")
        self.assertEqual((final["state"], final["boot_id"], final["old_boot_id"], final["source"]), ("ok", "new", "old", "cli"))
        self.assertEqual(final["room_id"], "alpha")

    def test_a_failed_restart_leaves_a_failed_receipt_and_raises(self):
        with mock.patch.object(room_tasks, "_run", self.run_fn(restart=room_tasks.RoomTaskError("port 1 did not become free"))):
            with self.assertRaises(room_tasks.RoomTaskError):
                room_tasks.cli_restart("alpha")
        final = room_tasks.read_receipt("alpha")
        self.assertEqual(final["state"], "failed")
        self.assertIn("did not become free", final["error"])

    def test_a_running_helper_refuses_before_any_receipt_is_written(self):
        with mock.patch.object(room_tasks, "_run", self.run_fn(helper_running=True)):
            with self.assertRaisesRegex(room_tasks.RoomTaskError, "already running"):
                room_tasks.cli_restart("alpha")
        self.assertIsNone(room_tasks.read_receipt("alpha"))
        self.assertEqual(self.seen, [])

    def test_a_fresh_in_flight_receipt_refuses_a_second_restart_and_is_left_untouched(self):
        room_tasks._write_receipt("alpha", {"op_id": "other", "room_id": "alpha", "state": "running", "ts": time.time()})
        with mock.patch.object(room_tasks, "_run", self.run_fn()):
            with self.assertRaisesRegex(room_tasks.RoomTaskError, "is restarting"):
                room_tasks.cli_restart("alpha")
        self.assertEqual(room_tasks.read_receipt("alpha")["op_id"], "other")
        self.assertEqual(self.seen, [])

    def test_rotate_token_removes_only_the_r3_marker_after_the_refusals_and_then_restarts(self):
        state = self.home / "state"
        state.mkdir()
        (state / "room.token.r3").write_text("r3\n")
        (state / "room.token").write_text("keep-me")
        with mock.patch.object(room_tasks, "_run", self.run_fn(helper_running=True)):
            with self.assertRaisesRegex(room_tasks.RoomTaskError, "already running"):
                room_tasks.cli_restart("alpha", rotate_token=True)
        self.assertTrue((state / "room.token.r3").exists())           # a refused restart changes nothing
        with mock.patch.object(room_tasks, "_run", self.run_fn()):
            result = room_tasks.cli_restart("alpha", rotate_token=True)
        self.assertEqual((result["boot_id"], result["marker_cleared"]), ("new", True))
        self.assertFalse((state / "room.token.r3").exists())
        self.assertEqual((state / "room.token").read_text(), "keep-me")      # the token file is left for the boot to replace
        with mock.patch.object(room_tasks, "_run", self.run_fn()):
            self.assertFalse(room_tasks.cli_restart("alpha", rotate_token=True)["marker_cleared"])     # none to clear: still restarts
            self.assertNotIn("marker_cleared", room_tasks.cli_restart("alpha"))                        # a plain restart never touches it

    def test_main_sends_rotate_token_through_cli_restart_with_the_flag(self):
        with mock.patch.object(room_tasks, "cli_restart", return_value={"id": "alpha"}) as cli, mock.patch("builtins.print"):
            self.assertEqual(room_tasks.main(["rotate-token", "alpha"]), 0)
            cli.assert_called_once_with("alpha", rotate_token=True)

    def test_main_sends_a_plain_restart_through_it_and_a_helper_launch_through_run_restart(self):
        with mock.patch.object(room_tasks, "cli_restart", return_value={"id": "alpha"}) as cli, \
                mock.patch.object(room_tasks, "_run") as run, mock.patch("builtins.print"):
            self.assertEqual(room_tasks.main(["restart", "alpha"]), 0)
            cli.assert_called_once_with("alpha")
            run.assert_not_called()
        with mock.patch.object(room_tasks, "run_restart", return_value={"id": "alpha"}) as helper, \
                mock.patch.object(room_tasks, "cli_restart") as cli, mock.patch("builtins.print"):
            status_file = str(self.home / "restart.json")
            self.assertEqual(room_tasks.main(["restart", "alpha", "--status-file", status_file]), 0)
            helper.assert_called_once_with("alpha")
            cli.assert_not_called()
        with mock.patch.object(room_tasks, "_run", return_value={"id": "alpha"}) as run, mock.patch("builtins.print"):
            self.assertEqual(room_tasks.main(["stop", "alpha"]), 0)
            run.assert_called_once_with("stop", "alpha")


# P49-32: the bundled TSaR room is id `tsar`, and a fresh machine has no TSaRRoom task. EnsureTask must register one then, and still never
# touch an existing tsar task. The driver loads the real EnsureTask by AST against mocked Scheduler cmdlets (nothing is registered for real).
TSAR_ENSURE_DRIVER = r"""
param([string]$Script, [string]$Home1)
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)
$wanted = 'EnsureTask', 'ActionMatches', 'InstalledTaskAction', 'LegacyTaskAction'
foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $wanted }, $true)) {
    . ([scriptblock]::Create($f.Extent.Text))
}
$Id = 'tsar'; $taskName = 'TSaRRoom'; $ProjectDir = 'C:\TSaR'; $RoomHome = $Home1
function AppRoot { 'C:\app' }
function RoomLog { 'C:\TSaR\_scratch\room.log' }
function AssertLaunchers {}
function Task { $global:t }
function New-ScheduledTaskAction { param($Execute, $Argument, $WorkingDirectory) [pscustomobject]@{ Execute = $Execute; Arguments = $Argument } }
function New-ScheduledTaskPrincipal { param($UserId, $LogonType, $RunLevel) 1 }
function New-ScheduledTaskTrigger { param([switch]$AtLogOn, [switch]$Once, $User, $At, $RepetitionInterval, $RepetitionDuration) 1 }
function New-ScheduledTaskSettingsSet { param($MultipleInstances, $ExecutionTimeLimit, $RestartInterval, $RestartCount, $Priority) 1 }
function Register-ScheduledTask { param($TaskName, $Action, $Principal, $Trigger, $Settings) $global:reg = [ordered]@{ name = $TaskName; arguments = $Action.Arguments } }
$out = [ordered]@{}
$global:t = $null; $global:reg = $null
$thrown = $null
try { EnsureTask } catch { $thrown = $_.Exception.Message }
$out['no_task'] = [ordered]@{ thrown = $thrown; registered = $global:reg }
$global:reg = $null
$global:t = [pscustomobject]@{ State = 'Ready'; Actions = @([pscustomobject]@{ Execute = 'powershell.exe'; Arguments = '-File checkout.ps1'; WorkingDirectory = 'C:\checkout' }) }
$thrown = $null
try { EnsureTask } catch { $thrown = $_.Exception.Message }
$out['existing_checkout_task'] = [ordered]@{ thrown = $thrown; registered = $global:reg }
$out | ConvertTo-Json -Depth 4
"""


@unittest.skipUnless(Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe").is_file(), "needs Windows PowerShell")
class TsarEnsureRegistersWhenMissing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "tsar_ensure_driver.ps1"
            driver.write_text(TSAR_ENSURE_DRIVER, encoding="utf-8")
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(driver),
                                   "-Script", str(SCRIPT), "-Home1", str(Path(tmp) / "home")], capture_output=True, text=True, timeout=120, check=False)
        if done.returncode:
            raise AssertionError(f"driver failed: {(done.stderr or done.stdout)[-600:]}")
        cls.got = json.loads(done.stdout)

    def test_a_missing_tsar_task_is_registered_in_the_exe_form_like_any_room(self):
        self.assertEqual(self.got["no_task"], {"thrown": None, "registered": {"name": "TSaRRoom", "arguments": 'run-room "tsar" "C:\\TSaR\\_scratch\\room.log"'}})

    def test_an_existing_tsar_task_is_never_replaced(self):
        self.assertEqual(self.got["existing_checkout_task"], {"thrown": None, "registered": None})
