"""The engineer's loop under oc#267 (the owner 10-7): a call no rule names is ALLOWED (class "default"), for every chair, and
everything under C:\\projects is in the tree. What stays is what rules.toml still names: a test run asks @VAL, a commit or
push from a chair without DESK is denied, a process stop and a destructive git form ask, a delete is denied except strictly
under _scratch\\wt, a room secret is denied wherever it is spelled, and a write outside C:\\projects asks.

    python -m unittest room.tests.test_eng_rule
"""
import os
import pathlib
import tempfile
from unittest import mock

from room import config, registry, resolve, rules
from room.tests import rootfix
from room.tests.registry_fixture import isolated_registry
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"


def setUpModule():
    rootfix.pin(REPO)        # rules.toml's @ROOT@ is this literal root here (P49-10)

NOTE = r"python c:\projects\sample\claude-hooks\changelog_note.py room/bridge.py held enqueue until the seal"
# oc#102 (owner room:44088): a known test entrypoint asks VAL (rules.toml's @VAL rows).
TO_VAL = [
    r"python tools\seam_run.py discover -s room/tests -t .",
    rf"python {REPO}\tools\seam_run.py room.tests.test_carry",
    r"SEAM_WT=C:/projects/sample/tsar/_scratch/wt/x python tools/seam_run.py room.tests.test_carry",
    r"node web\tests\test_cockpit_v2.mjs",
    r"SEAM_WT=C:/projects/sample/tsar python tools/seam_run.py room.tests.test_eng_rule",   # main (oc g67 room:50854)
    # orch 1124747 (VAL room:1113202): one quoted loopback fixtures URL, & only inside the quote, ports 8790 and 8792-8799 and 88xx.
    r"node C:/projects/sample/tsar/_scratch/wt/x/web/tests/run_page.mjs 'http://127.0.0.1:8799/web/tests/fixtures/x.html?as=steward&r=1'",
    r"node web/tests/run_page.mjs --verbose 'http://127.0.0.1:8800/p.html?a=1&b=2&c=3' extra",
    r"node web/tests/run_page.mjs 'http://127.0.0.1:8899/p.html?a=1&b=2'",
    r"node web/tests/run_page.mjs 'http://127.0.0.1:8790/p.html?a=1'",
]
# No rule names these any more: each is allowed by default, for every chair.
DEFAULT_ALLOWED = [
    r"python _scratch\mutate_carry.py",
    r"git worktree add _scratch\wt\sealrace2 -b sealrace2 HEAD",
    r"git worktree remove _scratch\wt\sealrace",
    NOTE,
    r"python 'c:\projects\sample\claude-hooks\other.py' x",
    r"python -c print(1)",
    r"python C:\elsewhere\x.py",
    r"node C:\elsewhere\x.mjs",
    r"python -m room",
    "claude --version",
    "Get-Command claude",
    "where.exe claude",
    "Get-NetTCPConnection -LocalPort 8787 -State Listen",
    "Get-FileHash room/mcp.py | Select-Object Hash",
    "git add room/mcp.py web/room.js",                                     # a named path is not a sweep
    r"git -C C:\projects\sample\tsar add room/mcp.py",
    "echo 'git reset --hard'",                                             # R11a: text that merely names a git form stays data
    'rg "git clean -fd" room/',
    "rg 'git add -A' canon/",
    '"git" status',
    '"git" stash list',                                                    # a quoted exe or verb keeps the list/show carve-out
    'git "stash" show',
    '"git" "stash" list',
    "git 'stash' list",
    '"git" checkout --ours -- room/x.py',
    "git --git-dir gd status",                                           # F3: a spaced global option on a read stays default
    'git --work-tree "C:\\a b" log --oneline -3',
    "git --work-tree . stash list",
    "git --git-dir gd stash show",
    "git -C . --git-dir gd --work-tree . diff --stat",
    # P36-40 controls: a quoted-space option value on a read, and text that only names a verb, stay default
    'git -c k="a b" status',
    'git -c k="a b" log --oneline -3',
    'git -c k="a b" diff --stat',
    'git --git-dir="a b" status',
    'git -c k="a b" stash list',
    'git log --grep="a b" push-notes',
    'git -c k="a status',                                                  # an unbalanced quote on a read stays default
    "git -c k='a log --oneline -3",
    'git -c k="a b" status; echo "push"',
    'echo "git -c k=\\"a b\\""',
]
# What still stops, whoever asks (a chair without DESK, here every chair but cc1).
STILL_STOPPED = {
    r"python tools\seam_run.py; git -C . commit -m x": "deny",            # a commit, and a test-run form
    r"python tools\seam_run.py | Out-File x": "deny",                      # not the one form that asks VAL
    r"python 'c:\projects\sample\claude-hooks\changelog_note.py' x; Remove-Item y": "deny",   # a delete in a chain
    r"git -C C:\projects\sample\tsar push origin HEAD": "deny",
    r"git reset --hard HEAD": "deny",
    r"git clean -fd": "deny",
    r"Stop-Process -Id 1234": "escalate",
    r"git stash": "escalate",
    r"git checkout -- room/x.py": "escalate",
    r"git branch -D other": "escalate",
    r"git add -A": "deny",                                                 # a sweep add (oc#267)
    r"git add .": "deny",
    r"git -C C:\projects\sample\tsar add --all": "deny",
    r"git add": "deny",
    r"git commit -a -m x": "deny",                                         # a sweep commit
    # R11a (1-c1cx-F1): a quoted or path-led exe, or a quoted verb, is the same call, so the same verdict
    r'"git" commit -m x': "deny",
    r"'git' push origin HEAD": "deny",
    r'"C:\Program Files\Git\cmd\git.exe" push origin HEAD': "deny",
    r'"git.exe" -C C:\projects\sample\tsar push origin HEAD': "deny",
    r'git "push" origin HEAD': "deny",
    r"C:\Program\ Files\Git\cmd\git.exe push": "deny",
    r'"git" reset --hard HEAD': "deny",
    r"'git' clean -fd": "deny",
    r'git "reset" --hard HEAD': "deny",
    r'"C:\Program Files\Git\cmd\git.exe" clean -fd': "deny",
    r'"git" add -A': "deny",
    r'"git" "add" .': "deny",
    r"git 'add' --all": "deny",
    r'"git" commit -a -m x': "deny",
    r'"C:\Program Files\Git\cmd\git.exe" commit -a -m x': "deny",
    r'git "commit" --all -m x': "deny",
    r'"git" stash': "escalate",
    r'git "stash"': "escalate",
    r"'git' checkout -- room/x.py": "escalate",
    r'git "checkout" -- room/x.py': "escalate",
    r'"git" branch -D other': "escalate",
    r'"git" push --force': "deny",
    # F3 (QCA 808643): a global option with a SPACE-separated value is the same call
    r"git --work-tree . push origin HEAD": "deny",
    r"git --git-dir gd push origin HEAD": "deny",
    r'git --git-dir "C:\Program Files\x\gd" push origin HEAD': "deny",
    r"git --namespace ns --work-tree . push": "deny",
    r"git --exec-path /x --super-prefix y/ push": "deny",
    r"git --config-env core.x=ENVV push": "deny",
    r"git -C . --work-tree . -c a=b --git-dir gd push": "deny",
    r"git --git-dir=gd --work-tree . push": "deny",
    r"git --git-dir gd --work-tree=. push": "deny",
    r"git --work-tree . commit -m x": "deny",
    r"git --git-dir gd --work-tree . commit -a -m x": "deny",
    r"git --git-dir gd reset --hard HEAD": "deny",
    r"git --work-tree . clean -fd": "deny",
    r"git --git-dir gd add -A": "deny",
    r"git --work-tree . add .": "deny",
    r"git --git-dir gd stash": "escalate",
    r"git --work-tree . checkout -- room/x.py": "escalate",
    r"git --namespace x branch -D y": "escalate",
    # P36-40 (revw 839416): an option VALUE with a quoted space is one shell word, so it is the same call. Each class keeps
    # its own verdict; a push --force is the unconditional push deny first, not the destructive escalate.
    r'git -c k="a b" push origin HEAD': "deny",
    r"git -C . -c k='a b' push origin HEAD": "deny",
    r'git --git-dir="a b" push': "deny",
    r"git --work-tree='a b' push origin HEAD": "deny",
    r'git -c k="a b" push --force': "deny",
    r'git -c k="a b" reset --hard HEAD': "deny",
    r'git -c k="a b" clean -fd': "deny",
    r'git -c k="a b" commit -m x': "deny",
    r'git -c k="a b" commit -a -m x': "deny",
    r'git --git-dir="a b" add -A': "deny",
    r'git -c k="a b" add .': "deny",
    r'git -c k="a b" stash': "escalate",
    r'git -c k="a b" checkout -- room/x.py': "escalate",
    r'git -c k="a b" branch -D y': "escalate",
    r'git --git-dir="a b" stash': "escalate",
    # revw 841063: the token has no \S+ fallback, so a quote with no closing mate must still stop exactly as before
    r'git -c k="a push origin HEAD': "deny",
    r"git -c k='a push origin HEAD": "deny",
    r'git --git-dir="a push': "deny",
    r'git -c "a reset --hard': "deny",
    r'git -c k="a b" -c j="c d" push': "deny",
    r'git -c k="a stash': "escalate",
}
# oc#353 (VAL room:430661): a node run of a web/tests file in any shape but the bare one is refused, not defaulted.
CHAINED_NODE_TESTS = [
    r'node web\tests\test_cockpit_v2.mjs; "exit $LASTEXITCODE"',           # the three shapes engi actually sent
    r"node web\tests\test_cockpit_v2.mjs | Select-String 'ok'",
    r"$o = node web\tests\test_cockpit_v2.mjs",
    r"node.exe web/tests/test_cockpit_v2.mjs; echo done",
    r"node 'C:\projects\sample\tsar\web\tests\test_cockpit_v2.mjs' && echo done",
    r'Set-Location x; node ".\web\tests\test_cockpit_v2.mjs" 2>&1',
    r"& node C:/projects/sample/tsar/_scratch/wt/x/web/tests/test_cockpit_v2.mjs -v | Out-Null",
    r"node --experimental-vm-modules web/tests/test_cockpit_v2.mjs; echo done",
    # The quoted-URL form's red controls (orch 1124747, revw 1125735): each stays the `test run form` deny.
    *(f"node web/tests/run_page.mjs '{url}'" for url in (
        "http://127.0.0.1:8787/p.html?a=1&b=2", "http://127.0.0.1:8788/p.html?a=1&b=2", "http://127.0.0.1:8791/p.html?a=1&b=2",
        "http://127.0.0.1:8900/p.html?a=1&b=2", "http://127.0.0.1:879/p.html?a=1&b=2", "http://127.0.0.1:88123/p.html?a=1&b=2",
        "http://localhost:8799/p.html?a=1&b=2", "http://127.0.0.2:8799/p.html?a=1&b=2", "http://0.0.0.0:8799/p.html?a=1&b=2",
        "http://u@127.0.0.1:8799/p.html?a=1&b=2", "https://127.0.0.1:8799/p.html?a=1&b=2",
        "http://127.0.0.1:8799/p.html?a=1;b=2&c=3", "http://127.0.0.1:8799/p.html?a=$x&b=2", "http://127.0.0.1:8799/p.html?a=`x`&b=2",
        "http://127.0.0.1:8799/p.html?a=1&b=2|x", "http://127.0.0.1:8799/p.html?a=1&b=2>x", "http://127.0.0.1:8799/p.html?a=%26&b=2",
        "http://127.0.0.1:8799/p.html?a=1 2&b=2", "http://127.0.0.1:8799/../x.html?a=1&b=2", "http://127.0.0.1:8799/p.html?a=..&b=2")),
    "node web/tests/run_page.mjs http://127.0.0.1:8799/p.html?a=1&b=2",                      # the & unquoted
    'node web/tests/run_page.mjs "http://127.0.0.1:8799/p.html?a=1&b=2"',                    # the & double-quoted
    "node web/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2' 'http://127.0.0.1:8798/p.html?a=1&b=2'",   # a second URL
    "node web/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2'; echo done",
    "node web/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2' && echo done",
    "node web/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2' | head",
    "node web/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2'\necho x",            # LF and CRLF are never a separator
    "node web/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2'\r\necho x",
    "node\nweb/tests/run_page.mjs 'http://127.0.0.1:8799/p.html?a=1&b=2'", "node\nweb/tests/test_x.mjs", "node web/tests/test_x.mjs\r\necho x",
]
# Reads of the same file and a parse-only check have no node run to refuse.
NODE_TEST_NOT_REFUSED = [
    r"Get-Content web\tests\test_cockpit_v2.mjs",
    r"rg -n 'describe' web/tests/test_cockpit_v2.mjs",
    r"node --check web/tests/test_cockpit_v2.mjs",
    r"node --check web/tests/test_cockpit_v2.mjs; echo done",
]


class GitConfigGlobals(Frozen):
    """Evaluator inputs only: these commands are never sent to a shell."""

    def setUp(self):
        super().setUp()
        self.held, self.permissions = ("ENG",), ()
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held,
                                  permissions_of=lambda _: self.permissions)
        self.cwd = config.REPO.as_posix() + "/_scratch/wt/config-fixture"

    def ev(self, command, tool="Bash"):
        return self.policy.evaluate(tool, {"command": command}, self.cwd, self.cwd, chair="reader")

    def test_known_globals_and_scalar_forms_reach_the_config_gate(self):
        heads = ("git --no-pager", "git.exe --no-pager", "'git' --no-pager",
                 "git -c x=y", "git -c x", "git -c x=", "git --git-dir=fixture",
                 "git --git-dir fixture", "git -C a -C b", "git -C '' -C b",
                 'git -C "" --no-pager', "git -c x --no-pager -C a --git-dir fixture -C ''",
                 # orch#400 f-r F1/F2: a value-less global is any `-`-led word before the verb, quoted or not
                 "git --no-optional-locks", "git -P", "git -p", "git --bare", "git --literal-pathspecs", "git --unknown",
                 "git --work-tree fixture", "git --namespace=fixture", "git --config-env=a=B", 'git "--no-pager"',
                 "git '--no-optional-locks'")
        tails = ("core.example fixture", "-- core.example '--get'", "set core.example fixture",
                 "--unset core.example", "--show-origin", "--get", "--list extra",
                 "--unknown core.example", "get core.example extra", "list extra")
        failures = []
        for self.held in (("ENG",), ("DESK",), ("OC",)):
            for self.permissions in ((), ("git_push",)):
                for tool in ("Bash", "PowerShell"):
                    for head in heads:
                        for tail in tails:
                            command = head + " config " + tail
                            got = self.ev(command, tool)
                            want = ("deny" if self.held == ("OC",) else "escalate", "config surface")
                            if (got["disposition"], got["class"]) != want:
                                failures.append((self.held, self.permissions, tool, command,
                                                 got["disposition"], got["class"]))
        self.assertEqual(failures, [])

    def test_queries_are_span_local_with_exact_action_and_arity(self):
        queries = ("--get core.example", "--get core.example pattern", "--get-all core.example",
                   "--get-all core.example pattern", "--get-regexp core.*",
                   "--get-urlmatch core.example https://example.test", "--list", "-l",
                   "get core.example", "list", "core.example", "--global --show-origin --get core.example",
                   "get --local --show-scope core.example", "list --show-origin")
        for self.permissions in ((), ("git_push",)):
            for tool in ("Bash", "PowerShell"):
                for query in queries:
                    command = "git --no-pager config " + query
                    with self.subTest(command=command, tool=tool, permissions=self.permissions):
                        got = self.ev(command, tool)
                        self.assertEqual((got["disposition"], got["class"]),
                                         ("allow", "default"), got)
        self.permissions = ("git_push",)
        for tool in ("Bash", "PowerShell"):
            for command, want in (("git --no-pager push", ("deny", "git push")),
                                  ("git --no-pager config --global core.x y", ("escalate", "config surface"))):
                with self.subTest(command=command, tool=tool):
                    got = self.ev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), want, got)
        write = "git --no-pager config core.example fixture"
        for tool in ("Bash", "PowerShell"):
            for separator in (";", "&&", "||", "|", "&", "\n", "\r\n"):
                for command in ("echo x" + separator + write,
                                "git --no-pager config --get core.example" + separator + write,
                                write + separator + "echo x"):
                    with self.subTest(command=command, tool=tool):
                        got = self.ev(command, tool)
                        self.assertEqual((got["disposition"], got["class"]), ("escalate", "config surface"), got)

    def test_the_query_forms_stay_reads_behind_any_global_and_edit_is_not_a_read(self):
        """orch#400 f-r F1/F3: widening the heads must not turn the bounded queries into asks; `edit` opens core.editor."""
        for tool in ("Bash", "PowerShell"):
            for head in ("git --no-optional-locks", "git -P", "git --bare", "git --no-pager -c x=y"):
                for verb, query in (*(("config", q) for q in (
                        "--get core.example", "--list", "get core.example", "core.example", "--global --show-origin --get core.example")),
                                    ("'config'", "--get core.example"), ('"config"', "--list")):
                    command = f"{head} {verb} {query}"
                    with self.subTest(command=command, tool=tool):
                        got = self.ev(command, tool)
                        self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)
            for command in ("git --no-pager config edit", "git --no-pager config --global edit", "git -P config edit",
                            "git --no-optional-locks config --local edit", "git config edit",
                            # revw SOURCE HOLD 1119500: a quoted verb, behind a global or bare
                            "git --no-optional-locks 'config' core.fsmonitor fixture", 'git --no-optional-locks "config" core.fsmonitor fixture',
                            "git -P 'config' edit", "git 'config' core.example fixture", 'git "config" core.example fixture',
                            "git -C fixture 'config' core.example fixture"):
                with self.subTest(command=command, tool=tool):
                    got = self.ev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("escalate", "config surface"), got)
            for command in ("git --no-optional-locks status", "git -P log --oneline -3", "git --bare rev-parse HEAD",
                            "echo git --no-optional-locks config core.example fixture"):
                with self.subTest(command=command, tool=tool):
                    got = self.ev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)

    def test_quoted_and_escaped_data_add_no_new_config_hit(self):
        commands = ("echo 'git --no-pager config core.example fixture'",
                    'echo "git --no-pager config core.example fixture"',
                    "echo 'x;git --no-pager config core.example fixture'",
                    "git -c 'x=;git --no-pager config core.example fixture' config --get core.example",
                    "git -c 'x=&&git --no-pager config core.example fixture' config --list",
                    "my-git --no-pager config core.example fixture", "g'i't --no-pager config a b")
        for tool in ("Bash", "PowerShell"):
            escaped = "echo x" + ("\\" if tool == "Bash" else "`") + ";git --no-pager config core.example fixture"
            for command in (*commands, escaped):
                with self.subTest(command=command, tool=tool):
                    self.assertIsNone(rules.GIT_CONFIG_WRITE.search(command))
                    got = self.ev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)

    def test_legacy_regex_is_an_unchanged_floor(self):
        writes = ("git config core.example fixture", "git -C fixture config core.example fixture",
                  "(git config core.example fixture)", "$(git config core.example fixture)",
                  "& git config core.example fixture", "echo 'git config core.example fixture'",
                  "echo `git config core.example fixture`")
        for command in writes:
            self.assertIsNotNone(rules.GIT_CONFIG_WRITE.search(command))
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool), mock.patch.object(
                        rules, "_git_config_write", return_value=False, create=True):
                    got = self.ev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("escalate", "config surface"), got)
        for command in ("git config --get core.example", "git config --list",
                        "git config core.example --get", "git config --show-origin"):
            self.assertIsNone(rules.GIT_CONFIG_WRITE.search(command))
            got = self.ev(command)
            self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)


class EngDefault(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_escaped_state_keys_preserve_all_other_secret_matches(self):
        keys = (r'''s.replace('\"state\": \"started\"', '\"state\": \"done\"')''',
                r'''{\"state\": 1}''', r'''\"state\":''')
        for key in keys:
            with self.subTest(key=key):
                self.assertIsNone(rules.secret_word_hit(key))
                verdict = self.ev("cc2", key)
                self.assertNotIn("(a command naming one)", verdict["why"], verdict)
        lookalikes = (r'''\"state\":\"started\"''', r'''\"state\"''', r'''\"state\":/x''',
                      r'''x\"state\": ''', r'''/\"state\": ''', r'''\\\"state\\\": ''',
                      r'''\"state\file\": 1''', r'''Get-Content "state\"''',
                      f'Get-Content {config.ROOM_HOME.as_posix()}/st""ate/x')
        for text in lookalikes:
            with self.subTest(text=text):
                self.assertEqual(self.ev("cc2", text)["disposition"], "deny")
        secrets = (r"state\file", "state/x", "tsar/state/x", r"tsar\state\x",
                   "chair_tokens", "room.token", "inject.key", "auth.json", ".credentials.json",
                   ".claude.json", "chairs/other/token", r"chairs\other\token",
                   "C:/projects/sample/tsar-room/state/x.db",
                   r"C:\projects\sample\tsar-room\state\room.token")
        key = keys[0]
        for secret in secrets:
            for text in (secret + " " + key, key + " " + secret, key + " " + secret + " " + key):
                with self.subTest(text=text):
                    self.assertEqual(rules.secret_word_hit(text), rules.secret_word_hit(secret))
                    verdict = self.ev("cc2", text)
                    self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
        self.assertEqual(rules.secret_word_hit(key + r" state\file"), "state\\")
        self.assertEqual(rules.secret_word_hit("state/x room.token"), "room.token")

    def test_search_patterns_mask_folder_words_but_not_files_or_neighboring_secrets(self):
        commands = (r"rg -n 'state =|state\(|delay\(' web/fixtures.js", r"grep '^[+-]' web/fixtures.js",
                    r"rg -e 'state\(' -e 'chairs/' web/fixtures.js")
        for command in commands:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertNotEqual(self.ev("cc2", command, tool)["class"], "secret")
                    for secret in ("state/x", str(config.STATE / "x.db").replace("\\", "/")):
                        v = self.ev("cc2", command + " " + secret, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), v)
        for word in ("room.token", "chair_tokens", "auth.json", "inject.key", ".credentials.json", ".claude.json"):
            for tool in ("Bash", "PowerShell"):
                with self.subTest(word=word, tool=tool):
                    v = self.ev("cc2", f"rg '{word}' web/fixtures.js", tool)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), v)

    def test_frame_reads_are_default_and_the_click_asks_oc_except_for_oc(self):
        for chair in ("cc2", "occ", "cxc", "c1", None):
            for tool in ("FrameWindows", "FrameScreenshot"):
                with self.subTest(chair=chair, tool=tool):
                    v = self.r.evaluate(tool, {}, REPO, REPO, chair=chair)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)
            for tool in ("FrameClick", "FrameType", "FrameKey"):
                with self.subTest(chair=chair, tool=tool):
                    click = self.r.evaluate(tool, {"target": {"hwnd": 11, "url": "http://127.0.0.1:8787/"}},
                                            REPO, REPO, chair=chair)
                    self.assertEqual((click["disposition"], click["to"]), ("escalate", "@OC"), click)
        for tool in ("FrameWindows", "FrameScreenshot", "FrameClick", "FrameType", "FrameKey"):
            with self.subTest(chair="oc", tool=tool):
                v = self.r.evaluate(tool, {"target": {"hwnd": 11, "url": "http://127.0.0.1:8787/"}}, REPO, REPO, chair="oc")
                self.assertEqual((v["disposition"], v["class"]), ("allow", "frame oc"), v)

    def test_an_unlisted_command_is_allowed_for_every_chair_and_both_shells(self):
        for chair in ("cc2", "cc1", "occ", "oc", "cxc", "c1", None):
            for cmd in DEFAULT_ALLOWED:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "default", "default"), v)

    def test_its_test_runs_ask_VAL(self):
        for cmd in TO_VAL:
            for tool in ("PowerShell", "Bash"):
                with self.subTest(cmd=cmd, tool=tool):
                    v = self.ev("cc2", cmd, tool)
                    self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "test run", "@VAL"), v)

    def test_what_still_stops_stops_for_every_chair_without_desk(self):
        for chair in ("cc2", "occ", "cxc", "c1", None):
            for cmd, want in STILL_STOPPED.items():
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        self.assertEqual(self.ev(chair, cmd, tool)["disposition"], want, self.ev(chair, cmd, tool))

    def test_a_chained_or_wrapped_node_web_test_is_refused_and_reads_and_checks_are_not(self):
        for chair in ("cc2", "occ", None):
            for tool in ("PowerShell", "Bash"):
                for cmd in CHAINED_NODE_TESTS:
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        v = self.ev(chair, cmd, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "test run form"), v)
                for cmd in NODE_TEST_NOT_REFUSED:
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        self.assertNotEqual(self.ev(chair, cmd, tool)["class"], "test run form")
                v = self.ev(chair, NODE_TEST_NOT_REFUSED[0], tool)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_py_compile_asks_VAL_for_eng_alone(self):
        ok = r"python -m py_compile C:/projects/sample/tsar/_scratch/wt/x/room/a.py"
        v = self.ev("cc2", ok)
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "eng read probe", "@VAL"), v)
        for chair in ("occ", "cxc", None):
            with self.subTest(chair=chair):
                self.assertEqual(self.ev(chair, ok)["class"], "default")
        for cmd in (r"python -m py_compile C:/projects/sample/tsar/room/a.py",          # not under _scratch/wt
                    ok + "\nwhoami"):                                                    # a second line
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.ev("cc2", cmd)["class"], "eng read probe")

    def test_a_write_anywhere_under_the_configured_projects_root_is_allowed_and_outside_it_asks(self):
        # The projects root and the targets are Windows spellings; on POSIX a drive path is just a relative name,
        # so each is spelled absolutely for the platform.
        projects = "C:/projects" if os.name == "nt" else "/tmp/projects"
        inside = (r"C:\projects\sample\other\x.txt", r"C:\projects\sample\tsar\room\x.py") if os.name == "nt" else (
            projects + "/sample/other/x.txt", projects + "/sample/tsar/room/x.py")
        outside = r"C:\Users\someone\x.txt" if os.name == "nt" else "/Users/someone/x.txt"
        for chair in ("cc2", "c1", None):        # not a reviewer: a reviewer's own_tree row is test_qc_rule's
            with self.subTest(chair=chair), mock.patch.object(resolve, "PROJECTS_ROOT", projects):   # P49-21: a machine that names it
                for target in inside:
                    v = self.r.evaluate("Write", {"file_path": target, "content": "x"}, REPO, REPO, chair=chair)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)
                v = self.r.evaluate("Write", {"file_path": outside, "content": "x"}, REPO, REPO, chair=chair)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "write outside the tree"), v)
        disk = rules.Rules(config.RULES, permissions_of=lambda c: ("use_disk",))
        v = disk.evaluate("Write", {"file_path": outside, "content": "x"}, REPO, REPO, chair="cc2")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "use disk"), v)

    def test_a_bracketed_route_file_is_a_file_name_for_the_path_tools(self):
        """G124: `[...slug].astro` reads as a wildcard nobody can see, so the path tools were denied it. A literal
        field gets the verdict its plain-named twin gets; a real wildcard, a secret and the fields that keep the glob judgment stay denied."""
        route, plain = REPO + r"\site\src\pages\[...slug].astro", REPO + r"\site\src\pages\slug.astro"
        state = pathlib.Path(config.STATE)

        def calls(path):
            return (("Read", {"file_path": path}), ("Write", {"file_path": path, "content": "x"}),
                    ("Edit", {"file_path": path, "old_string": "a", "new_string": "b"}),
                    ("NotebookEdit", {"notebook_path": path, "new_source": "x"}), ("Grep", {"pattern": "x", "path": path}))
        for chair in ("cc2", "c1", None):
            for (tool, ti), (_, twin) in zip(calls(route), calls(plain)):
                with self.subTest(chair=chair, tool=tool):
                    v, want = self.r.evaluate(tool, ti, REPO, REPO, chair=chair), self.r.evaluate(tool, twin, REPO, REPO, chair=chair)
                    self.assertNotEqual(v["class"], "secret", v)
                    self.assertEqual((v["disposition"], v["class"]), (want["disposition"], want["class"]), v)
            for tool, ti in (("Read", {"file_path": str(state / "[...x].json")}),               # a secret, spelled with brackets
                             ("Read", {"file_path": REPO + r"\site\.*"}),                       # a real wildcard over dot-names
                             ("Glob", {"pattern": "x", "path": route}),                         # fields that keep the glob judgment
                             ("Read", {"path": route})):
                with self.subTest(chair=chair, tool=tool, ti=ti):
                    v = self.r.evaluate(tool, ti, REPO, REPO, chair=chair)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), v)

    def test_the_machine_registry_is_a_config_surface_for_every_write_route(self):
        """Cold review R7: use_disk allowed a direct write to rooms.json, the trust root for the secret homes and the frame image."""
        reg = registry.machine_path()
        disk = rules.Rules(config.RULES, permissions_of=lambda c: ("use_disk",))
        oc = rules.Rules(config.RULES, roles_of=lambda c: ("OC",), permissions_of=lambda c: ("use_disk",))
        calls = (("Write", {"file_path": str(reg), "content": "x"}),
                 ("Edit", {"file_path": str(reg), "old_string": "a", "new_string": "b"}),
                 ("Bash", {"command": f'cp x.json "{reg.as_posix()}"'}),
                 ("PowerShell", {"command": f"Set-Content -Path '{reg}' -Value x"}))
        for tool, ti in calls:
            with self.subTest(tool=tool):
                for rulebook in (self.r, disk):
                    v = rulebook.evaluate(tool, ti, REPO, REPO, chair="cc2")
                    self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)
                v = oc.evaluate(tool, ti, REPO, REPO, chair="oc")
                self.assertEqual((v["disposition"], v["class"]), ("deny", "config surface"), v)
        sibling = reg.with_name("notes.txt")      # control: only the registry file is fenced, not its folder
        v = disk.evaluate("Write", {"file_path": str(sibling), "content": "x"}, REPO, REPO, chair="cc2")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "use disk"), v)
        moved = isolated_registry(self)      # ROOM_REGISTRY moves the file this process reads: that file is fenced too
        v = disk.evaluate("Write", {"file_path": str(moved), "content": "x"}, REPO, REPO, chair="cc2")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)

    def test_a_secret_is_denied_wherever_it_is_spelled_and_a_chairs_work_dir_is_not_one(self):
        state, chairs = pathlib.Path(config.STATE), pathlib.Path(config.CHAIRS_ROOT)
        for tool, ti in (("Read", {"file_path": str(state / "x.db")}),
                         ("Write", {"file_path": str(state / "x.db"), "content": "x"}),
                         ("Read", {"file_path": str(chairs / "cc2" / "notes.txt")}),
                         ("Edit", {"file_path": str(chairs / "cc9" / "notes.txt"), "old_string": "a", "new_string": "b"}),
                         ("Bash", {"command": f"cat {(state / 'x.db').as_posix()}"}),
                         ("Bash", {"command": "cat somewhere/chairs/cc2/notes.txt"}),      # the `chairs/` word is back
                         ("PowerShell", {"command": r"Get-Content C:\projects\sample\tsar-room\state\room.token"})):
            with self.subTest(tool=tool, ti=ti):
                v = self.r.evaluate(tool, ti, REPO, REPO, chair="cc2")
                self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), v)
        for tool, ti in (("Read", {"file_path": str(chairs / "cc2" / "work" / "n.txt")}),
                         ("PowerShell", {"command": r"Get-Content C:\projects\sample\tsar-room\canon\x.md"})):
            with self.subTest(tool=tool, ti=ti):             # tsar-room by name is no longer a secret word
                self.assertNotEqual(self.r.evaluate(tool, ti, REPO, REPO, chair="cc2")["disposition"], "deny")


class DeleteByHolder(Frozen):
    """A real delete is allowed only to a chair that has the Delete tick now (any role, G100), and then only inside the
    room's project under the trash tool's fences; every other chair is denied and pointed at trash. The tree is a temp dir made
    the project and the projects root, with a real .git and two worktree pointers, so a nested repo and a junction can be built."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.proj = self.tmp / "proj"
        self.wts = self.proj / "_scratch" / "wt"
        (self.proj / ".git" / "worktrees").mkdir(parents=True)
        for name in ("real", "other"):
            (self.wts / name).mkdir(parents=True)
            gitdir = self.proj / ".git" / "worktrees" / name
            gitdir.mkdir()
            (gitdir / "commondir").write_text("../..", encoding="utf-8")
            (self.wts / name / ".git").write_text(f"gitdir: {gitdir}", encoding="utf-8")
        for rel in ("canon", "room", "web"):
            (self.proj / rel).mkdir()
            (self.proj / rel / "a.py").write_text("x", encoding="utf-8")
        (self.tmp / "other").mkdir()
        for patch in (mock.patch.object(config, "PROJECT_DIR", self.proj),
                      mock.patch.object(resolve, "PROJECTS_ROOT", str(self.tmp))):
            patch.start()
            self.addCleanup(patch.stop)
        self.who = {"desk": (("DESK",), ("delete",)), "oc": (("OC",), ("delete",)),
                    "desk_off": (("DESK",), ()), "oc_off": (("OC",), ("use_disk",)),
                    "eng_tick": (("ENG",), ("delete",)), "eng": (("ENG",), ()), "lost": ((), ("delete",))}
        self.r = rules.Rules(config.RULES, roles_of=lambda c: self.who[c][0], permissions_of=lambda c: self.who[c][1],
                             bound_of=lambda c: [str(self.wts / "real")] if c == "eng" else [])
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, command, chair="desk", tool="Bash", cwd=None):
        return self.r.evaluate(tool, {"command": command}, str(cwd or self.proj), str(self.proj), chair=chair)


    def test_no_seat_deletes_by_shell_whatever_its_tick_or_role(self):
        """P45-1: a permanent delete is the owner's answer through the trash tool (op request / empty). The Delete tick still moves paths
        into trash/ (the tool) and still opens a structured move, but rm, del and Remove-Item are denied for every seat."""
        p, w = self.proj.as_posix(), self.wts.as_posix()
        for chair in self.who:
            for tool, cmd in (("Bash", f"rm {p}/web/a.py"), ("Bash", f"rm -rf {p}/trash/a"), ("Bash", f"rm {w}/real/x.txt"),
                              ("PowerShell", f"Remove-Item -Path {p}/trash/* -Recurse -Force"), ("PowerShell", f"del {p}/web/a.py")):
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(cmd, chair, tool)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "delete"), v)
                    self.assertIn("op=request", v["why"])
        v = self.ev("rm a.py", "eng", cwd=self.wts / "real")
        self.assertEqual((v["disposition"], v["class"]), ("deny", "delete"), v)

    def test_a_quoted_git_exe_or_verb_gets_the_plain_forms_verdict_for_a_desk_holder(self):
        """R11a: DESK may commit by path, never sweep or push; quoting the exe or the verb changes neither."""
        pairs = ((r'git commit -m x -- room/a.py', r'"git" commit -m x -- room/a.py'),
                 (r'git commit -m x -- room/a.py', r"git 'commit' -m x -- room/a.py"),
                 (r'git commit -m x -- room/a.py', r'"C:\Program Files\Git\cmd\git.exe" commit -m x -- room/a.py'),
                 (r'git -C C:\p commit -m x -- room/a.py', r'"git.exe" -C C:\p "commit" -m x -- room/a.py'),
                 ('git commit -m "git commit -a" -- room/a.py', '"git" commit -m "git commit -a" -- room/a.py'),
                 (r'git status', r'"git" status'), ("git stash list", '"git" "stash" list'))
        for tool in ("Bash", "PowerShell"):
            for plain, quoted in pairs:
                with self.subTest(tool=tool, quoted=quoted):
                    a, b = self.ev(plain, "desk", tool), self.ev(quoted, "desk", tool)
                    self.assertEqual((a["disposition"], a["class"]), (b["disposition"], b["class"]), (a, b))
            for cmd in (r'"git" commit -a -m x', r"'git' commit --all -m x", r'git "commit" -am x',
                        r'"C:\Program Files\Git\cmd\git.exe" commit -a -m x', r'"git" push origin HEAD',
                        r'git "push" origin HEAD', r'"C:\Program Files\Git\cmd\git.exe" push', r'"git" reset --hard HEAD',
                        r'"git" clean -fd', r'"git" add -A', r'"git" "add" .'):
                with self.subTest(tool=tool, cmd=cmd):
                    self.assertEqual(self.ev(cmd, "desk", tool)["disposition"], "deny", self.ev(cmd, "desk", tool))
            for cmd in ('"git" stash', 'git "checkout" -- room/a.py', r'"git" branch -D other'):
                with self.subTest(tool=tool, cmd=cmd):
                    self.assertEqual(self.ev(cmd, "desk", tool)["disposition"], "escalate", self.ev(cmd, "desk", tool))

    def test_a_spaced_global_option_gets_the_plain_forms_verdict_for_a_desk_holder(self):
        """F3: DESK may commit by path, never sweep or push; a space-valued global option changes neither."""
        pairs = ((r'git commit -m x -- room/a.py', r'git --work-tree . commit -m x -- room/a.py'),
                 (r'git commit -m x -- room/a.py', r'git --git-dir gd --work-tree . commit -m x -- room/a.py'),
                 (r'git commit -m x -- room/a.py', r'git -C . --namespace n -c a=b commit -m x -- room/a.py'),
                 (r'git commit -m x -- room/a.py', r'git --git-dir "C:\a b\gd" commit -m x -- room/a.py'),
                 (r'git commit -m x -- room/a.py', r'git --git-dir=gd --work-tree . commit -m x -- room/a.py'),
                 (r'git status', r'git --git-dir gd status'), ("git stash list", "git --work-tree . stash list"),
                 ("git stash", "git --work-tree . stash"), ("git branch -D x", "git --git-dir gd branch -D x"),
                 (r'git commit -m x -- room/a.py', r'git -c k="a b" commit -m x -- room/a.py'),       # P36-40: DESK's path commit still passes
                 ("git status", 'git --git-dir="a b" status'), ("git stash", 'git -c k="a b" stash'),
                 ("git branch -D x", 'git -c k="a b" branch -D x'))
        for tool in ("Bash", "PowerShell"):
            for plain, spaced in pairs:
                with self.subTest(tool=tool, spaced=spaced):
                    a, b = self.ev(plain, "desk", tool), self.ev(spaced, "desk", tool)
                    self.assertEqual((a["disposition"], a["class"]), (b["disposition"], b["class"]), (a, b))
            for cmd in (r"git --work-tree . commit -a -m x", r"git --git-dir gd commit --all -m x", r"git --work-tree . push origin HEAD",
                        r'git --git-dir "C:\a b\gd" push', r"git --namespace n --work-tree . reset --hard HEAD",
                        r"git --git-dir gd clean -fd", r"git --work-tree . add -A",
                        r'git -c k="a b" commit -a -m x', r'git -c k="a b" push --force',          # P36-40: the sweep commit rule, for DESK
                        r'git --git-dir="a b" push', r'git -c k="a b" reset --hard HEAD', r'git -c k="a b" add -A'):
                with self.subTest(tool=tool, cmd=cmd):
                    self.assertEqual(self.ev(cmd, "desk", tool)["disposition"], "deny", self.ev(cmd, "desk", tool))


    def test_structured_delete_requires_the_current_tick(self):
        target = str(self.proj / "web" / "a.py")
        ticked = ("desk", "oc", "eng_tick", "lost")                                   # any role (G100); the others hold no tick
        for mutation in ("delete", "move"):
            for chair in self.who:
                with self.subTest(mutation=mutation, chair=chair):
                    v = self.r.evaluate("Write", {"file_path": target, "mutation": mutation},
                                        str(self.proj), str(self.proj), chair=chair)
                    self.assertEqual(v["disposition"], "allow" if chair in ticked and mutation == "move" else "deny", v)
                    if v["disposition"] == "deny":
                        self.assertIn("trash", v["why"])               # P45-1: a patch delete is never a seat's; a move needs the tick
        self.who["desk"] = (("DESK",), ())
        self.assertEqual(self.r.evaluate("Write", {"file_path": target, "mutation": "move"},
                                        str(self.proj), str(self.proj), chair="desk")["disposition"], "deny")

    def test_structured_delete_reuses_shell_path_fences(self):
        for target in (self.proj, self.wts, self.wts / "real", self.proj / ".git",
                       self.proj / ".git" / "config", self.tmp / "other" / "a.py"):
            for mutation in ("delete", "move"):
                with self.subTest(target=target, mutation=mutation):
                    v = self.r.evaluate("Write", {"file_path": str(target), "mutation": mutation},
                                        str(self.proj), str(self.proj), chair="desk")
                    self.assertNotEqual(v["disposition"], "allow", v)

    def test_config_and_skill_builtin_allows_do_not_grant_delete(self):
        skill_root = self.proj / ".codex" / "skills"
        self.who["eng"] = (("ENG",), ("configs", "edit_skills"))
        with mock.patch.object(config, "DESK_DIRS", (skill_root,)):
            for target in (self.proj / ".claude" / "settings.json", skill_root / "demo" / "SKILL.md"):
                ti = {"file_path": str(target)}
                control = self.r.evaluate("Write", ti, str(self.proj), str(self.proj), chair="eng")
                self.assertEqual((control["disposition"], control["class"]),
                                 ("allow", "edit skills" if target.is_relative_to(skill_root) else "configs"))
                for mutation in ("delete", "move"):
                    with self.subTest(target=target, mutation=mutation):
                        v = self.r.evaluate("Write", dict(ti, mutation=mutation), str(self.proj), str(self.proj), chair="eng")
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "delete"), v)


    def test_a_retired_room_home_stays_denied(self):
        other = self.tmp / "roomb-room"
        pair = (resolve.real(str(other / "state")), resolve.real(str(other / "chairs")))
        with mock.patch.object(resolve, "_homes", return_value=[pair]):
            v = self.ev(f"rm -rf {(other / 'state').as_posix()}")
        self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), v)



    def test_a_junction_out_of_the_repo_is_not_the_repo(self):
        link = self.proj / "web" / "j"
        try:
            import _winapi
            _winapi.CreateJunction(str(self.tmp / "other"), str(link))
        except (ImportError, OSError):
            try:
                os.symlink(self.tmp / "other", link, target_is_directory=True)
            except OSError:
                self.skipTest("no junction or symlink here")
        self.assertNotEqual(self.ev(f"rm {self.proj.as_posix()}/web/j/x.txt")["disposition"], "allow")


PORT_READ = ("Get-NetTCPConnection -LocalPort 8941,9333,18799,19333 -State Listen "
             "-ErrorAction SilentlyContinue | Format-Table LocalPort,OwningProcess")
CHROME_READ = ("(Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | "
               "Where-Object { $_.CommandLine -like '*remote-debugging-port*' } | Measure-Object).Count")
PYTHON_READ = ("Get-CimInstance Win32_Process -Filter \"Name = 'python.exe'\" | "
               "Where-Object { $_.CommandLine -like '*http.server*' -or "
               "$_.CommandLine -like '*seam_run*' -or $_.CommandLine -like '*unittest*' } | "
               "Format-Table ProcessId,CommandLine -AutoSize")
RESTART_READ = "; ".join((PORT_READ, CHROME_READ, PYTHON_READ))

# Raw Bash command recorded by the room; only the fixture PID is varied in the positive controls.
WRAPPED_SERVER_STOP = "\"C:\\\\Users\\\\someone\\\\AppData\\\\Local\\\\Microsoft\\\\WindowsApps\\\\pwsh.exe\" -Command \"Get-CimInstance Win32_Process -Filter \\\"Name = 'python.exe' AND (ProcessId = 55772)\\\" | Where-Object { \"'$_.CommandLine -match '\"'\"'^(?:\"[A-Za-z]:[''^\"]*'\"\\\\\\\\python\\\\.exe\\\"|[A-Za-z]:[\"'^'\"\\\\s\\\"]*\\\\\\\\python\\\\.exe|python(?:\\\\.exe)?) -m http\\\\.server (?\"'!8787 )'\"\\\\d{4,5} --bind 127\\\\.0\\\\.0\\\\.1 --directory (?:\\\"C:[\\\\\\\\/]projects[\\\\\\\\/]sample[\\\\\\\\/]tsar[\\\\\\\\/]_scratch[\\\\\\\\/]wt[\\\\\\\\/][\\\\w-][\\\\w.-]*\\\"|C:[\\\\\\\\/]projects[\\\\\\\\/]sample[\\\\\\\\/]tsar[\\\\\\\\/]_scratch[\\\\\\\\/]wt[\\\\\\\\/][\\\\w-][\\\\w.-]*)\"'$'\"' } | ForEach-Object { Stop-Process -Id \"'$_.ProcessId }'"


class WrappedServerStop(Frozen):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\someone\AppData\Local"})   # the rule reads this profile's own pwsh
        env.start()
        self.addCleanup(env.stop)
        self.held = ("ENG",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def ev(self, command, tool="Bash"):
        return self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair="reader")

    def test_the_measured_wrapper_decodes_to_the_existing_stop_and_only_varies_one_pid(self):
        from room.tests.test_server_stop_rule import CANON
        for pid in ("1", "55772", "9999999"):
            command = WRAPPED_SERVER_STOP.replace("55772", pid)
            with self.subTest(pid=pid):
                self.assertEqual(rules._wrapped_eng_stop(command), CANON.replace("1234", pid))
                verdict = self.ev(command)
                self.assertEqual((verdict["disposition"], verdict["class"]), ("allow", "run local"), verdict)
        self.assertIsNone(rules._wrapped_eng_stop(None))

    def test_other_wrapper_shapes_and_edits_keep_their_baseline_stop(self):
        controls = (
            WRAPPED_SERVER_STOP.replace("pwsh.exe", "powershell.exe", 1),
            WRAPPED_SERVER_STOP.replace("-Command", "-NoProfile -Command", 1),
            WRAPPED_SERVER_STOP.replace("-Command", "-c", 1),
            WRAPPED_SERVER_STOP.replace("-Command", "-command", 1),
            WRAPPED_SERVER_STOP + "; whoami",
            WRAPPED_SERVER_STOP + " && whoami",
            WRAPPED_SERVER_STOP + "\nwhoami",
            WRAPPED_SERVER_STOP.replace("55772", "$(whoami)"),
            WRAPPED_SERVER_STOP.replace("55772", "`whoami`"),
            WRAPPED_SERVER_STOP.replace("55772", "$PID"),
            WRAPPED_SERVER_STOP.replace("55772", "1234 OR ProcessId = 5678"),
            WRAPPED_SERVER_STOP.replace("55772", "12345678"),
            WRAPPED_SERVER_STOP.replace("Stop-Process", "Stop-Process; whoami", 1),
            WRAPPED_SERVER_STOP.replace("pwsh.exe", "pwsh.exe\\\\x", 1),
            "pwsh.exe -Command '" + WRAPPED_SERVER_STOP + "'",
            WRAPPED_SERVER_STOP[1:],
            WRAPPED_SERVER_STOP[:-1],
        )
        for command in controls:
            with self.subTest(command=command):
                self.assertIsNone(rules._wrapped_eng_stop(command))
                with mock.patch.object(rules, "_wrapped_eng_stop", return_value=None):
                    before = self.ev(command)
                verdict = self.ev(command)
                self.assertEqual(verdict, before)
                self.assertNotEqual(verdict["disposition"], "allow", verdict)

    def test_the_launcher_is_this_profiles_own_and_another_profile_or_none_asks(self):
        """P49-15 D-P: the measured spelling carries this process's own %LOCALAPPDATA% pwsh. The positive control (this profile
        decodes) is the first test above; another profile's spelling, and an unset or empty LOCALAPPDATA, decode to nothing and ask."""
        self.assertIsNotNone(rules._wrapped_eng_stop(WRAPPED_SERVER_STOP))
        for profile in (r"C:\Users\other\AppData\Local", r"C:\Users\someone\AppData\Local\x", None, ""):
            with self.subTest(profile=profile), mock.patch.dict(os.environ):
                os.environ.pop("LOCALAPPDATA", None)
                if profile is not None:
                    os.environ["LOCALAPPDATA"] = profile
                self.assertIsNone(rules._wrapped_eng_stop(WRAPPED_SERVER_STOP))
                self.assertNotEqual(self.ev(WRAPPED_SERVER_STOP)["disposition"], "allow")

    def test_non_engineers_and_other_tool_names_do_not_gain_the_allow(self):
        for self.held in (("OC",), ("VAL",), ("REV",), ("QCA",), ("DESK",), ()):
            with self.subTest(held=self.held):
                verdict = self.ev(WRAPPED_SERVER_STOP)
                self.assertEqual((verdict["disposition"], verdict["class"]), ("escalate", "process"), verdict)
        self.held = ("ENG",)
        self.assertNotEqual(self.ev(WRAPPED_SERVER_STOP, "PowerShell")["disposition"], "allow")



class MonitorReads(Frozen):
    def setUp(self):
        super().setUp()
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())
        self.held = ()

    def ev(self, command, tool="PowerShell", cwd=REPO):
        return self.policy.evaluate(tool, {"command": command}, cwd, REPO, chair="reader")

    def test_each_known_fragment_and_exact_restart_sequence_is_named_allow(self):
        commands = (PORT_READ, CHROME_READ, PYTHON_READ, RESTART_READ,
                    RESTART_READ.replace("8941,9333,18799,19333", "1,65535"),
                    RESTART_READ.replace(" ", "\t"))
        holder = [(REPO + "/_scratch/probe-room/state", REPO + "/_scratch/probe-room/chairs")]
        with mock.patch.object(resolve, "_homes", return_value=holder):
            for self.held in (("ENG",), ("VAL",), ("OC",), ("REV",), ()):
                for cwd in (REPO, REPO + "/_scratch/wt/monitor"):
                    for command in commands:
                        with self.subTest(roles=self.held, command=command, cwd=cwd):
                            got = self.ev(command, cwd=cwd)
                            self.assertEqual((got["disposition"], got["class"]), ("allow", "read-only monitor"), got)

    def test_monitor_does_not_override_secret_config_or_unloaded_policy(self):
        for root in ("secret", "hidden"):
            judged = {"verdict": root, "judged": [("fixture", "fixture", root)]}
            with self.subTest(root=root), mock.patch.object(rules, "judge", return_value=judged):
                self.assertEqual(self.ev(RESTART_READ)["disposition"], "deny")
        judged = {"verdict": "in_tree", "judged": [("fixture", resolve.real(str(config.REPO / "room/rules.py")), resolve.PROJECTS)]}
        with mock.patch.object(rules, "judge", return_value=judged):
            self.assertEqual(self.ev(RESTART_READ)["class"], "config surface")
        self.policy.error = "fixture unloaded"
        with mock.patch.object(self.policy, "current", return_value=None):
            got = self.ev(RESTART_READ)
            self.assertEqual((got["disposition"], got["class"]), ("escalate", "unjudged"), got)
        self.assertNotEqual(self.ev(RESTART_READ, "OpaqueShell")["disposition"], "allow")
