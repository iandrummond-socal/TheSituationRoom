"""Run Local, Localhost and the test-run forms (owner room:78566, 79731, 79751; oc 78811, 79752).
Any chair asks @VAL for a throwaway Chrome, a loopback static server, a seam_run under Git's env.exe (with an optional
_scratch ROOM_RULES, oc#124), a `node --check` and a shot, relative or absolute (oc#122). Any other python run of seam_run
is denied with the @VAL form in its why (oc 82260). Any chair stops its own background task and GETs a loopback page that
isn't the daemon.
Every red control is something the grammar must not let through as one of these.

    python -m unittest room.tests.test_runlocal_rule
"""
import os
import pathlib
import unittest

from room import config, resolve, rules
from room.tests import rootfix
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
WT = rf"{REPO}\_scratch\wt\cdpport"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)

ENV = "& 'C:/Program Files/Git/usr/bin/env.exe' "
SERVER = "python -m http.server {port} --bind {bind} --directory {d}"
EVERY = ("c1", "x1", "cc2", "occ", "cxc")

TO_VAL = [
    ("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar/_scratch/wt/p61browser python tools/seam_run.py room.tests.test_codex"),
    ("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py"),
    ("PowerShell", ENV + "ROOM_RULES=C:/projects/sample/tsar/_scratch/runlocal/rules_preview.toml "     # a preview (oc#124)
                   "SEAM_WT=C:/projects/sample/tsar/_scratch/wt/runlocal python tools/seam_run.py room.tests.test_runlocal_rule"),
    ("PowerShell", rf"node {WT}\web\tools\shot.mjs 'http://127.0.0.1:8841/web/index.html?fixtures=1' {REPO}\_scratch\cdpport_shot.png 6000"),
    ("PowerShell", rf"node {REPO}\web\tools\shot.mjs http://127.0.0.1:8841/ _scratch\x.png"),
    ("Bash", r"node web\tools\shot.mjs http://127.0.0.1:8841/ _scratch\x.png"),                    # relative (oc#122)
    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d="C:/projects/sample/tsar")),
    ("PowerShell", SERVER.format(port=8841, bind="127.0.0.1", d=WT)),
    ("PowerShell", "Start-Process 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe' -ArgumentList '--headless=new', "
                   rf"'--remote-debugging-port=9333', '--user-data-dir={WT}\_cdp', '--window-size=1600,1000', 'about:blank'"),
]
# A node --check of any file under C:\projects is the allow row's (a simple command, every path in the tree)
NODE_CHECK_ALLOWED = [
    ("PowerShell", rf"node --check {WT}\web\tests\cdp_port.mjs"),
    ("Bash", "node --check web/tools/shot.mjs"),
]
EVERYONE_ALLOWED = [
    ("PowerShell", "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | Where-Object { $_.CommandLine -like "
                   rf"'*--user-data-dir={WT}\_cdp*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8799/web/panels/walk.js"),
    ("PowerShell", "curl.exe -q --noproxy \"*\" -sS http://localhost:8799/web/index.html?fixtures=1 "
                   "-o C:/projects/sample/tsar/_scratch/runlocal/page.html"),
]
RED = [
    # T1: one assignment, SEAM_WT only, then python and seam_run
    ("PowerShell", ENV + "-i SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py"),
    ("PowerShell", ENV + "SEAM_WT=C:/x ROOM_HOME=C:/y python tools/seam_run.py"),
    ("PowerShell", ENV + "ROOM_HOME=C:/projects/sample/tsar python tools/seam_run.py"),
    ("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar python _scratch/evil.py"),         # default-allowed now, not a test run
    ("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar/../x python tools/seam_run.py"),
    ("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py; calc"),
    ("PowerShell", "& 'C:/Windows/System32/cmd.exe' SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py"),
    # ROOM_RULES: a file under the repo's _scratch only, and only before SEAM_WT (oc#124)
    ("PowerShell", ENV + "ROOM_RULES=C:/Users/someone/r.toml SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py"),
    ("PowerShell", ENV + "ROOM_RULES=C:/projects/sample/tsar/_scratch/../room/x.toml "
                   "SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py"),
    ("PowerShell", ENV + "ROOM_RULES=C:/projects/sample/tsar/room/x.toml SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py"),
    ("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar ROOM_RULES=C:/projects/sample/tsar/_scratch/x.toml "
                   "python tools/seam_run.py"),
    # T2: a check and nothing else
    ("Bash", "node --check --import ./evil.mjs web/tools/shot.mjs"),
    ("Bash", "node --check web/tools/shot.mjs --require x"),
    ("Bash", "node --check ../../x.mjs"),
    ("Bash", r"node --check C:\Users\someone\x.mjs"),
    ("Bash", "node --check web/tools/shot.mjs; calc"),
    # T3: shot.mjs from the repo or a worktree, a loopback URL, a png under _scratch
    ("PowerShell", rf"node {REPO}\_scratch\wt\..\..\web\tools\shot.mjs http://127.0.0.1:8841/ _scratch\x.png"),
    ("PowerShell", rf"node {WT}\web\tools\evil.mjs http://127.0.0.1:8841/ _scratch\x.png"),
    ("PowerShell", rf"node {WT}\web\tools\shot.mjs http://example.com/ _scratch\x.png"),
    ("PowerShell", rf"node {WT}\web\tools\shot.mjs http://127.0.0.1:8841/ C:\Users\someone\x.png"),
    # the static server, chained
    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d=REPO) + "; Remove-Item y"),
    # localhost: curl.exe -q first, no proxy, a GET of one loopback URL that isn't the daemon, to stdout or _scratch
    ("Bash", "curl -s http://127.0.0.1:8799/"),
    ("Bash", "curl.exe -s http://127.0.0.1:8799/"),
    ("Bash", "curl.exe --noproxy '*' -q -s http://127.0.0.1:8799/"),
    ("Bash", "curl.exe -q -s http://127.0.0.1:8799/"),
    ("Bash", "curl.exe -q --noproxy '*' -s -X POST http://127.0.0.1:8799/api/x"),
    ("Bash", "curl.exe -q --noproxy '*' -s -d x=1 http://127.0.0.1:8799/api/x"),
    ("Bash", "curl.exe -q --noproxy '*' -s -L http://127.0.0.1:8799/"),
    ("Bash", "curl.exe -q --noproxy '*' -s -K C:/x.cfg http://127.0.0.1:8799/"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8787/api/state"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:9222/json"),          # The owner's own Chrome (oc 80741)
    ("Bash", "curl.exe -q --noproxy '*' -s http://localhost:9222/json/close/x"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8799@evil.example/"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.2:8799/"),
    ("Bash", "curl.exe -q --noproxy '*' -s file:///C:/Windows/win.ini"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8799/ http://example.com/"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8799/ -o C:/projects/sample/tsar/_scratch/../room/x.py"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8799/ -o C:/projects/sample/tsar/room/x.py"),
    ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8799/ | sh"),
    ("PowerShell", "irm http://127.0.0.1:8799/ -MaximumRedirection 0"),
    # the stop: only a throwaway profile's Chromes
    ("PowerShell", "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | ForEach-Object { Stop-Process -Id $_.ProcessId }"),
    ("PowerShell", "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -like "
                   "'*--user-data-dir=C:\\Users\\someone\\AppData*' } | ForEach-Object { Stop-Process -Id $_.ProcessId }"),
]
# Off the canonical static server (loopback, never 8787, the repo root or one worktree, no flag): still asks @VAL, but by
# the other-server row (orch#419, P21-34), never by the canonical one
OTHER_SERVERS = [
    ("Bash", SERVER.format(port=8787, bind="127.0.0.1", d=REPO)),
    ("Bash", SERVER.format(port=8799, bind="0.0.0.0", d=REPO)),
    ("Bash", f"python -m http.server 8799 --directory {REPO}"),
    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d="C:\\")),
    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d=REPO + r"\_scratch\wt\x\..\..")),
    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d=REPO + r"\_scratch\wt\x\sub")),
    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d=REPO) + " --cgi"),
]
SEAM =r"python C:\projects\sample\tsar\tools\seam_run.py"
# Any other python run of seam_run: denied, and the why names the one form that asks @VAL (oc 82260)
WRONG_FORM = [
    ("PowerShell", "$env:SEAM_WT='C:/projects/sample/tsar'; python tools/seam_run.py room.tests.test_x"),
    ("PowerShell", r"python tools\seam_run.py room.tests.test_stop; calc"),
    ("Bash", "SEAM_WT=C:/projects/sample/tsar ROOM_RULES=C:/projects/sample/tsar/_scratch/x.toml python tools/seam_run.py"),
    ("Bash", rf"{SEAM} room.tests.test_a > {REPO}\_scratch\probes\x.out 2>&1"),     # ROUTINE's probe form (oc#48), now denied
    ("PowerShell", rf'"C:\Program Files\Python313\python.exe" -u {REPO}\tools\seam_run.py x'),
]
# Reads and hashes of the file are not runs: the catch-all leaves them to the rows below it
SEAM_READS = [
    ("PowerShell", r"Get-Content tools\seam_run.py"),
    ("Bash", "sha256sum tools/seam_run.py"),
    ("Bash", "python _scratch/lf_sha.py tools/seam_run.py"),
]


class CurlDataWords(unittest.TestCase):
    """oc#254: a curl host list or format string is not a path candidate, so `*` and `%{...}` in it are not a hidden wildcard;
    a value that reaches a file (`@file`, `%output{`) and every other verb keep their candidates."""

    def cands(self, command, msys=True):
        return [c for _, c in resolve.shell_words(command, msys)]

    def test_noproxy_and_write_out_values_are_data(self):
        url = "http://127.0.0.1:8799/"
        for cmd in (f"curl.exe -q --noproxy '*' -s {url}",
                    f'curl.exe -q --noproxy "*" -sS {url}',
                    f"curl --noproxy=* -s {url}",
                    f'curl -s -w "\\nHTTP %{{http_code}}\\n" {url}',
                    f"curl -s --write-out '%{{http_code}}' {url}",
                    f"curl -s --write-out=%{{http_code}} {url}"):
            for msys in (True, False):
                with self.subTest(cmd=cmd, msys=msys):
                    self.assertEqual(self.cands(cmd, msys)[-1], url)
                    self.assertEqual([c for c in self.cands(cmd, msys) if c and any(g in c for g in "*{}")], [])

    def test_a_value_that_reaches_a_file_stays_a_candidate(self):
        for value in ("@C:/Users/someone/fmt", "@-", "%output{C:/projects/sample/tsar/room/x.py}", "%output{>>x}%{http_code}"):
            for cmd in (f'curl -s -w "{value}" http://127.0.0.1:8799/', f'curl -s --write-out "{value}" http://127.0.0.1:8799/',
                        f'curl -s --write-out="{value}" http://127.0.0.1:8799/'):
                with self.subTest(cmd=cmd):
                    self.assertIn(value, self.cands(cmd))

    def test_only_one_argument_is_consumed_and_only_for_curl(self):
        self.assertEqual(self.cands("curl --noproxy '*' -o '*' http://127.0.0.1:8799/"), [None, None, None, None, "*", "http://127.0.0.1:8799/"])
        self.assertIn("*", self.cands("ls --noproxy '*'"))                                          # not curl
        self.assertIn("*", self.cands("curl --noproxy -w '*' http://127.0.0.1:8799/"))     # -w is --noproxy's value, not a flag

    def test_a_redirect_is_never_inert_curl_data(self):
        for cmd in ("curl -w >C:/Users/someone/x http://127.0.0.1:8799/", "curl --noproxy >>C:/Users/someone/x http://127.0.0.1:8799/"):
            with self.subTest(cmd=cmd):
                self.assertIn("C:/Users/someone/x", self.cands(cmd))
        self.assertIn("{http_code}", self.cands("echo -w '{http_code}'"))


class AtArguments(Frozen):
    """oc#294 (QCA f-r 310244): an `@file` argument and a value glued to a curl short flag reach a file, so they are judged at
    that file. Verdicts, against synthetic targets inside both fenced product roots (nothing there is ever read)."""
    URL = "http://127.0.0.1:8799/"

    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def verdict(self, chair, command):
        return self.r.evaluate("Bash", {"command": command}, REPO, REPO, chair=chair)

    def targets(self):
        return [str(pathlib.PurePath(root) / "synthetic_target.json").replace("\\", "/")
                for root in (resolve.pairing_dir(), resolve.key_roots()[0])]

    def test_an_at_argument_or_a_glued_curl_value_naming_a_secret_root_is_denied(self):
        for chair in ("cc2", "c1", "cxc"):
            for t in self.targets():
                msys = ("/" + t[0].lower() + t[2:]) if os.name == "nt" else t          # Git Bash's spelling of the drive
                space = " " in t                                                     # a POSIX profile path holds one
                at = f'"@{t}"' if space else f"@{t}"                                  # whole-word quotes survive the space
                forms = [f"curl -w {at} {self.URL}", f"curl -d {at} {self.URL}",
                         f'curl -F {f"\"f=@{t}\"" if space else f"f=@{t}"} {self.URL}',
                         f"curl --noproxy '*' -w {at} {self.URL}", f"curl --data-binary {at} {self.URL}", f"cat {at}"]
                if not space:   # a glued flag value cannot be quoted: these forms exist only where the path has no space
                    forms += [f'curl -w "@{t}" {self.URL}', f"curl -w@{t} {self.URL}", f"curl -o{t} {self.URL}",
                              f"curl -o{msys} {self.URL}"]
                for cmd in forms:
                    with self.subTest(chair=chair, cmd=cmd):
                        self.assertEqual(self.verdict(chair, cmd)["disposition"], "deny", cmd)

    def test_the_oc254_data_forms_and_an_at_file_in_the_workspace_keep_their_verdicts(self):
        for chair in ("cc2", "c1", "cxc"):
            for cmd in (f"curl.exe -q -s -w%{{http_code}} {self.URL}", f"curl -s -w '%{{http_code}}' {self.URL}",
                        f"curl -s -sS --noproxy '*' {self.URL}"):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertNotEqual(self.verdict(chair, cmd)["disposition"], "deny", cmd)
            with self.subTest(chair=chair, cmd="-d @_scratch/body.json"):
                self.assertIn(self.verdict(chair, f"curl -d @_scratch/body.json {self.URL}")["disposition"], ("allow", "escalate"))

    def test_the_glued_write_out_format_stays_allowed(self):
        """QCA 310321: the harmless glued -w format keeps allow, quoted or not, so an escalation cannot slip through as non-deny."""
        for chair in ("cc2", "c1", "cxc"):
            for cmd in (f"curl.exe -q -s -w%{{http_code}} {self.URL}", f'curl -s -w"%{{http_code}}" {self.URL}'):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.verdict(chair, cmd)["disposition"], "allow", cmd)

    def test_a_curl_glued_data_flag_value_is_still_data_and_a_file_writing_one_is_still_judged(self):
        self.assertEqual([t for t in resolve.shell_tokens("curl -s -w%{http_code} http://127.0.0.1:8799/", True) if "{" in t], [])
        for cmd in ("curl -w%output{C:/x/y} http://127.0.0.1:8799/", "curl -w@C:/x/y http://127.0.0.1:8799/"):
            with self.subTest(cmd=cmd):
                self.assertTrue(any("C:/x/y" in t for t in resolve.shell_tokens(cmd, True)), cmd)
        tokens = resolve.shell_tokens("curl -oC:/x/y -F f=@C:/z/w http://127.0.0.1:8799/", False)
        self.assertIn("C:/x/y", tokens)                                                  # the drive colon is not flag syntax
        self.assertIn("C:/z/w", tokens)
        self.assertEqual(resolve.shell_tokens("tar -xzf a.tgz", True), ["a.tgz"])         # another verb's bundled flags stay as they were


class RunLocal(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, tool, command, workspace=REPO):
        return self.r.evaluate(tool, {"command": command}, workspace, workspace, chair=chair)

    def test_every_chair_asks_val_for_a_test_run_or_run_local(self):
        for chair in EVERY:
            for tool, cmd in TO_VAL:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd)
                    self.assertEqual((v["disposition"], v["to"]), ("escalate", "@VAL"), v)

    def test_every_chair_stops_its_own_and_reads_a_loopback_page(self):
        for chair in EVERY:
            for tool, cmd in EVERYONE_ALLOWED:
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.ev(chair, tool, cmd)["disposition"], "allow")
            with self.subTest(chair=chair, tool="TaskStop"):
                v = self.r.evaluate("TaskStop", {"task_id": "bgneduucb"}, REPO, REPO, chair=chair)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)    # its row went with oc#267

    def test_a_node_check_under_projects_is_the_allow_row_for_every_chair(self):
        for chair in EVERY:
            for tool, cmd in NODE_CHECK_ALLOWED:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd, workspace=WT)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "node syntax check"), v)

    def test_every_red_control_never_takes_a_run_row_and_is_never_a_specific_allow(self):
        """oc#267: a call no rule names is allowed, class default. A red control is therefore either refused or the
        default; what it must never be is one of the Run Local or test-run rows' own verdicts."""
        for chair in EVERY:
            for tool, cmd in RED:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd)
                    self.assertTrue(v["disposition"] != "allow" or v["class"] == "default", v)
                    self.assertNotIn(v["class"], ("run local", "test run", "localhost"), v)

    def test_a_server_off_the_canonical_form_asks_val_by_the_other_server_row(self):
        for chair in EVERY:
            for tool, cmd in OTHER_SERVERS:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd)
                    self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "run local", "@VAL"), v)
                    self.assertIn("(orch#419, P21-34)", v["why"], v)

    def test_what_still_refuses_among_the_red_controls(self):
        for chair in EVERY:
            for tool, cmd, want in (
                    ("Bash", SERVER.format(port=8799, bind="127.0.0.1", d=REPO) + "; Remove-Item y", ("deny", "delete")),
                    ("Bash", "curl.exe -q --noproxy '*' -s -X POST http://127.0.0.1:8799/api/x", ("escalate", "network upload")),
                    ("Bash", "curl.exe -q --noproxy '*' -s -d x=1 http://127.0.0.1:8799/api/x", ("escalate", "network upload")),
                    ("PowerShell", "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | ForEach-Object { Stop-Process -Id $_.ProcessId }",
                     ("escalate", "process")),
                    ("PowerShell", ENV + "ROOM_RULES=C:/Users/someone/r.toml SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py",
                     ("deny", "test run form"))):
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd)
                    self.assertEqual((v["disposition"], v["class"]), want, v)

    def test_an_unlisted_command_is_allowed_by_default(self):
        for chair in EVERY:
            for tool, cmd in (("PowerShell", ENV + "SEAM_WT=C:/projects/sample/tsar python _scratch/evil.py"),
                              ("Bash", "node --check web/tools/shot.mjs --require x"),
                              ("Bash", "curl.exe -q --noproxy '*' -s http://127.0.0.1:8787/api/state")):
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_any_other_seam_run_is_denied_with_the_val_form(self):
        for chair in EVERY:
            for tool, cmd in WRONG_FORM:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, tool, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "test run form"), v)
                    self.assertTrue(v["why"].startswith("a test run goes to @VAL: & 'C:/Program Files/Git/usr/bin/env.exe'"), v)

    def test_a_chained_delete_is_still_denied(self):
        self.assertEqual(self.ev("cc2", "PowerShell", r"python tools\seam_run.py x; rm y")["disposition"], "deny")

    def test_the_engineers_bare_seam_run_still_asks_val(self):
        for cmd in (r"python tools\seam_run.py room.tests.test_x", rf"{SEAM} room.tests.test_x"):
            with self.subTest(cmd=cmd):
                v = self.ev("cc2", "Bash", cmd)
                self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)

    def test_reading_or_hashing_seam_run_is_not_a_run(self):
        for tool, cmd in SEAM_READS:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev("cc2", tool, cmd)["disposition"], "allow")
