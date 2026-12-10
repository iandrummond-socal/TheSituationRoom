"""ENG's standalone CIM reads had three exact classes; under oc#267 (the owner 10-7) every Get-CimInstance, Get-Counter and
Get-Process read is allowed by default for every chair. A Stop-Process riding in the same command still asks.
"""

import os
from unittest import mock

from room import config, resolve, rules
from room.tests.test_roles import Frozen

# A drive path is not absolute on POSIX: the same tree, spelled per platform.
REPO = r"C:\projects\sample\tsar" if os.name == "nt" else os.path.realpath("/tmp/projects/sample/tsar")
HOME = r"C:\Users\someone" if os.name == "nt" else os.path.realpath("/tmp/users/someone")
WS = os.path.join(REPO, "_scratch", "wt", "ws")      # a chair's own tree; the repo root holds another room's state
# ...which the registry says only while a nested room is registered, so the tests that need it register one themselves.
_nested = (os.path.join(REPO, "_scratch", "probe-room", "state"), os.path.join(REPO, "_scratch", "probe-room", "chairs"))
NESTED = [tuple(p.lower() for p in _nested) if os.name == "nt" else _nested]   # as resolve.real spells them
READS = [
    "Get-CimInstance Win32_OperatingSystem",
    "Get-CimInstance -ClassName Win32_OperatingSystem -Property FreePhysicalMemory,TotalVisibleMemorySize",
    'Get-CimInstance Win32_Process -Filter "Name = \'claude.exe\'" -Property ProcessId,ParentProcessId,Name,CommandLine',
    "Get-CimInstance Win32_ComputerSystem -Property TotalPhysicalMemory",
    "Get-CimInstance -Query 'SELECT * FROM Win32_Process'",
    'Get-CimInstance Win32_Process -Filter "ProcessId=45692 OR ProcessId=63000" | Select-Object ProcessId,Name | Format-Table',
]
STOPS = [
    "Get-CimInstance Win32_OperatingSystem | ForEach-Object { Stop-Process 1 }",
    'Get-CimInstance Win32_Process -Filter "ProcessId=1" | Stop-Process',
    "Get-CimInstance Win32_OperatingSystem; Stop-Process -Id 4",
]


class CimReads(Frozen):
    def setUp(self):
        super().setUp()
        self.rule = rules.Rules(config.RULES)
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, command, chair="cc2", tool="PowerShell"):
        return self.rule.evaluate(tool, {"command": command}, WS, WS, chair=chair)

    def test_every_read_is_default_allowed_for_every_chair_and_both_shells(self):
        for command in READS:
            for chair in ("cc2", "oc", "occ", "cxc", "x1", None):
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(command=command, chair=chair, tool=tool):
                        v = self.verdict(command, chair, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_the_scriptblock_of_a_where_object_read_is_not_a_path(self):
        cim = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
               "Where-Object { $_.CommandLine -like '*p14msg*' } | Measure-Object")
        for cwd in (WS, os.path.join(WS, "sub"), REPO):
            with self.subTest(cwd=cwd):
                v = self.rule.evaluate("PowerShell", {"command": cim}, cwd, WS, chair="cc2")
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    @mock.patch.object(resolve, "_homes", lambda: NESTED)
    def test_a_stray_brace_and_a_glob_content_read_stay_hidden(self):
        home, repo, ws = HOME, REPO.replace("\\", "/"), WS.replace("\\", "/")
        for command, cwd in (("Get-Content {a,b}", home),
                             (f"Get-Content {home}/*.txt", WS),
                             (f"Get-Content {repo}/*.md", WS),
                             (f"Select-String -Path {repo}/* x", WS)):
            with self.subTest(command=command):
                v = self.rule.evaluate("PowerShell", {"command": command}, cwd, WS, chair="cc2")
                self.assertNotEqual(v["disposition"], "allow", v)

    @mock.patch.object(resolve, "_homes", lambda: NESTED)
    def test_recursive_grep_stays_denied_and_a_names_only_listing_is_allowed(self):
        repo, home = REPO.replace("\\", "/"), HOME.replace("\\", "/")
        for command in (f"Select-String -Path {repo} -Recurse x",
                        f"grep -r x {repo}", f"grep -rn x {repo}", f"grep -r x {home}/.claude/projects"):
            with self.subTest(command=command):
                v = self.rule.evaluate("Bash", {"command": command}, WS, WS, chair="cc2")
                self.assertNotEqual(v["disposition"], "allow", v)
        v = self.rule.evaluate("Bash", {"command": "ls *.py"}, WS, WS, chair="cc2")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_stop_in_the_same_command_still_asks(self):
        for command in STOPS:
            for chair in ("cc2", "occ", None):
                with self.subTest(command=command, chair=chair):
                    v = self.verdict(command, chair)
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "process"), v)
