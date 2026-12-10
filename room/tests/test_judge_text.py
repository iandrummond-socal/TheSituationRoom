"""Command text regressions: fixtures are judged, never executed."""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, resolve, rules


def guarded_replacement(body, path="C:/projects/sample/tsar/_scratch/wt/p37-5-reentry/web/tests/test_broadcast_reentry.mjs"):
    """An inert authoring call; tests judge its text and never execute it."""
    return (f"$path = '{path}'\n"
            "$text = [System.IO.File]::ReadAllText($path)\n"
            "$addition = @'\n" + body + "\n'@\n"
            "$needle = 'if (logs.length)'\n"
            "if ($text.IndexOf($needle) -ne $text.LastIndexOf($needle) -or -not $text.Contains($needle)) { throw 'pin insertion mismatch' }\n"
            '$text = $text.Replace($needle, $addition + "`n" + $needle)\n'
            "[System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))")


REENTRY_BODY = r"""const refreshed = await ev(`(async () => {
  const {room, api} = await import('/web/room.js');
  const box = ${box}, area = box.querySelector('[data-body]'), button = box.querySelector('[data-send]');
  const originalState = room.state, oldGet = api.get, oldPost = api.post, requests = [];
  const firstArc = box.querySelector('[data-arc]').value;
  let currentState = originalState, release;
  const held = new Promise((resolve) => { release = resolve; });
  api.get = (path) => path === '/api/state' ? Promise.resolve(currentState) : oldGet(path);
  api.post = async (path, payload) => {
    if (path !== '/api/broadcast') return oldPost(path, payload);
    requests.push({...payload});
    if (requests.length === 1) await held;
    return oldPost(path, payload);
  };
  const state = (arcs) => { currentState = {...originalState, arcs}; room.emit('state', currentState); };
  const key = () => area.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', ctrlKey: true, bubbles: true}));
  try {
    area.value = 'reentry held across state'; key();
    state(originalState.arcs); key();
    const during = {count: requests.length, disabled: button.disabled, payload: {...requests[0]}, text: area.value};
    state([]); release();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    const unavailableAfter = button.disabled, clearedAfter = area.value === '';
    state(originalState.arcs);
    const availableAgain = !button.disabled;
    area.value = 'reentry deliberate after state'; button.click();
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return {firstArc, during, unavailableAfter, clearedAfter, availableAgain, requests,
      readyAfter: !button.disabled && area.value === ''};
  } finally {
    release(); api.get = oldGet; api.post = oldPost; room.emit('state', originalState);
  }
})()`);
check('a state refresh keeps the held send disabled and the second key makes no request', refreshed.during.disabled && refreshed.during.count === 1, refreshed);
check('the held request preserves its body and arc', refreshed.during.payload.body === 'reentry held across state' && refreshed.during.payload.arc === refreshed.firstArc && refreshed.during.text === 'reentry held across state', refreshed);
check('completion keeps Send disabled when the current state has no writable arcs', refreshed.unavailableAfter && refreshed.clearedAfter, refreshed);
check('writable arcs restore the next deliberate send exactly once', refreshed.availableAgain && refreshed.requests.length === 2 && refreshed.requests[1].body === 'reentry deliberate after state' && refreshed.requests[1].arc === refreshed.firstArc && refreshed.readyAfter, refreshed);"""


class SweepText(unittest.TestCase):
    def setUp(self):
        self.policy = rules.Rules(config.RULES, roles_of=lambda chair: ("DESK",) if chair == "desk" else ())
        self.sweep = next(r for r in self.policy.current()["rules"] if r["class"] == "sweep commit")

    def matches(self, command, tool="PowerShell"):
        return rules._matches(self.sweep, tool, {"command": command}, ["f.txt"], True)

    def test_message_values_and_pathspecs_release_regex_hits(self):
        commands = (
            'git commit -m "fix -Started capture" -- f.txt',
            'git commit --message "fix -Started capture" -- f.txt',
            "git commit -m 'fix -Started capture' -- f.txt",
            'git commit -m "fix -a {literal}, text" -- f.txt',
            'git commit -mplain -m "fix -a text" -- f.txt',
            'git commit --message=plain -m "fix -a text" -- f.txt',
            'git commit -m "fix -Started capture" -m "more -a text" -- f.txt',
            'git commit -F "file -a text" -- f.txt',
            'git commit -C "ref -a text" -- f.txt',
            'git commit -c "ref -a text" -- f.txt',
            'git commit -t "file -a text" -- f.txt',
            'git commit -m "one -a text; two" -- f.txt',
            'git -C . commit -m "fix -Started capture" -- f.txt',
            'git commit -ma -- -a',
            'git commit -m one -- -a',
            'git commit -m one -- --all',
        )
        for tool in ("PowerShell", "Bash"):
            for command in commands:
                with self.subTest(tool=tool, command=command):
                    self.assertIsNotNone(self.sweep["_rx"].search(command), "positive regex control")
                    self.assertFalse(self.matches(command, tool))

    def test_real_sweep_flags_survive_messages_and_command_boundaries(self):
        commands = (
            'git commit -a -m one', 'git commit -am one', 'git commit --all -m one',
            'git commit -m "fix -Started capture" -a',
            'git commit -m "fix -Started capture" --all',
            'git commit -m "fix -Started capture" "-a"',
            'git commit -aF message.txt', 'git commit -aC HEAD',
            'git commit -m "fix -Started capture"; git commit -am one',
            'git commit -m one -- -a; git commit --all -m two',
        )
        for tool in ("PowerShell", "Bash"):
            for command in commands:
                with self.subTest(tool=tool, command=command):
                    self.assertTrue(self.matches(command, tool))

    def test_parse_failures_and_unrecognized_heads_keep_regex_denial(self):
        for command in ('git commit -a -m "unfinished',
                        'echo "text git commit -a text"',
                        'git commit --unknown "fix -a text"'):
            with self.subTest(command=command):
                self.assertTrue(self.matches(command))

    def test_short_value_option_ends_cluster_interpretation(self):
        for option in "mFCct":
            with self.subTest(option=option):
                self.assertTrue(self.matches(f'git commit -a{option} one'))
                # The tail after the value-taking flag is data, including the letter a.
                self.assertFalse(self.matches(f'git commit -{option}a -- -a'))

    def test_predicate_cannot_add_a_regex_deny(self):
        self.assertFalse(self.matches('git commit -ma -- f.txt'))
        self.assertFalse(self.matches('git commit -m one -- f.txt'))
        for command in ('git commit -m x,-a', 'git commit -m {x,-a}'):
            with self.subTest(command=command):
                self.assertIsNone(self.sweep["_rx"].search(command))
                self.assertFalse(self.matches(command))

    def test_only_literal_values_leave_the_original_regex_judgment(self):
        cases = (
            ("PowerShell", 'git commit -m "fix -a y",-a'),
            ("Bash", 'git commit -m {"fix -a y",-a}'),
            ("PowerShell", 'git commit -m "fix -Started capture" -m x,-a'),
            ("Bash", 'git commit -m "fix -Started capture" -m {x,-a}'),
            ("PowerShell", 'git commit --message="fix -a y",-a'),
            ("Bash", 'git commit -m{"fix -a y",-a}'),
            ("PowerShell", 'git commit -m "fix -a $value" -- f.txt'),
            ("PowerShell", 'git commit -m "fix -a `value" -- f.txt'),
            ("Bash", 'git commit -m "fix -a text" -m f* -- f.txt'),
        )
        for tool, command in cases:
            with self.subTest(tool=tool, command=command):
                self.assertIsNotNone(self.sweep["_rx"].search(command), "positive regex control")
                self.assertTrue(self.matches(command, tool))

    def test_unsupported_attached_quoted_whitespace_keeps_the_deny(self):
        # The tokenizer does not establish a single literal argv value for these shapes.
        for tool in ("Bash", "PowerShell"):
            for value in ('"fix -a text"', '"fix -am text"', '"fix -Started capture"'):
                for option in ('-m', '--message='):
                    command = f'git commit {option}{value} -- f.txt'
                    with self.subTest(tool=tool, command=command):
                        self.assertIsNotNone(self.sweep["_rx"].search(command))
                        self.assertTrue(self.matches(command, tool))

    def test_key_is_validated_and_does_not_depend_on_class_name(self):
        text = '[[rule]]\nclass="arbitrary"\ndisposition="deny"\nwhy="why"\ncommand="commit.* -a"\n'
        rule = rules.parse(text + 'sweep_commit=true\n')["rules"][0]
        self.assertFalse(rules._matches(rule, "PowerShell", {"command": 'git commit -m "text -a text"'}, [], True))
        for setting, word in (('sweep_commmit=true', 'sweep_commmit'), ('sweep_commit="yes"', 'sweep_commit')):
            with self.subTest(setting=setting), self.assertRaisesRegex(rules.RulesError, word):
                rules.parse(text + setting + '\n')

    def test_role_and_builtin_fences_still_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            for tool in ("PowerShell", "Bash"):
                command = 'git commit -m "fix -Started capture" -- f.txt'
                v = self.policy.evaluate(tool, {"command": command}, tmp, tmp, chair="engineer")
                self.assertEqual((v["class"], v["disposition"]), ("git commit", "deny"), v)
                command = 'git commit -m "fix -Started capture" -- state/x'
                v = self.policy.evaluate(tool, {"command": command}, tmp, tmp, chair="desk")
                self.assertEqual((v["class"], v["disposition"]), ("secret", "deny"), v)


class BracketText(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = pathlib.Path(tmp.name)
        self.roots = resolve.Roots(str(self.cwd / "work"), state=self.cwd / "state",
                                   chairs=self.cwd / "chairs", projects=tmp.name, homes=[])

    def judge(self, token):
        return resolve.resolve("read", [token], None, str(self.cwd), str(self.cwd / "work"), roots=self.roots)

    def test_unmatched_brackets_are_literal_paths(self):
        for token in ('[lucid.line,', 'lucid.other]', '{lucid.line,', 'lucid.other}'):
            with self.subTest(token=token):
                result = self.judge(token)
                self.assertFalse(result["verdict"] in ("hidden", "secret"), result)
                self.assertEqual(result["judged"][0][1], resolve.real(str(self.cwd / token)))

    def test_reconstructed_here_string_does_not_invent_a_glob(self):
        # Reconstructed from the reported list fragment, not the lost original command.
        command = "$code = @'\nrows = [lucid.line, lucid.other]\n'@\npython -c $code"
        result = resolve.resolve("shell", [], command, str(self.cwd), str(self.cwd / "work"), roots=self.roots)
        entries = [entry for entry in result["judged"] if "lucid" in entry[0]]
        self.assertTrue(entries, result)
        self.assertFalse(any(entry[2].startswith("hidden") for entry in entries), result)

    def test_real_globs_and_literal_secret_paths_remain_fenced(self):
        for token in ('state/*', 'state/[x', 'state/{x', '[.]*/../x', '{.,x}/../x', 'file*.py'):
            with self.subTest(token=token):
                self.assertIn(self.judge(token)["verdict"], ("hidden", "secret"))
        policy = rules.Rules(config.RULES)
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            for token in ('state/*', 'state/[x', 'state/{x'):
                v = policy.evaluate("PowerShell", {"command": f'Get-Content {token}'}, str(self.cwd), str(self.cwd / "work"))
                self.assertEqual(v["disposition"], "deny", v)


class LiteralFields(unittest.TestCase):
    """G124: a path field its tool opens as written reads `[` `]` `{` `}` as name characters; `*` and `?`, every other field and
    every shell word keep the glob judgment."""
    ROUTES = ("site/[...slug].astro", "[slug].astro", "{a}.txt", "pages/[[...slug]].astro", "[.]x")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = pathlib.Path(tmp.name)
        self.roots = resolve.Roots(str(self.cwd / "work"), state=self.cwd / "state",
                                   chairs=self.cwd / "chairs", projects=tmp.name, homes=[])

    def judge(self, token):
        return resolve.resolve("read", [token], None, str(self.cwd), str(self.cwd / "work"), roots=self.roots)

    def literal(self, token):
        return resolve.resolve("read", [token], None, str(self.cwd), str(self.cwd / "work"), roots=self.roots, literal=(token,))

    def test_a_literal_field_judges_a_bracket_name_as_that_file(self):
        for token in self.ROUTES:
            with self.subTest(token=token):
                result = self.literal(token)
                self.assertEqual(result["verdict"], "in_tree", result)
                self.assertEqual(result["judged"][0][1], resolve.real(str(self.cwd / token)))

    def test_the_same_dotted_names_stay_hidden_without_the_literal_mark(self):
        for token in ("site/[...slug].astro", "pages/[[...slug]].astro", "[.]x"):
            with self.subTest(token=token):
                self.assertEqual(self.judge(token)["verdict"], "hidden")       # positive control: today's glob judgment
                self.assertEqual(resolve.resolve("read", [token], None, str(self.cwd), str(self.cwd / "work"),
                                                 roots=self.roots, literal=("other",))["verdict"], "hidden")

    def test_a_literal_field_keeps_wildcards_and_secrets_fenced(self):
        for token in ("state/*", "file*.py", "a?.py", "[...x]/*.astro"):
            with self.subTest(token=token):
                self.assertIn(self.literal(token)["verdict"], ("hidden", "secret"))
        for token in ("state/[x]", "state/{a}", "state/[...x].json"):
            with self.subTest(token=token):
                self.assertEqual(self.literal(token)["verdict"], "secret")

    def test_a_shell_word_is_never_literal(self):
        token = "[...slug].astro"
        result = resolve.resolve("shell", [], f"Get-Content {token}", str(self.cwd), str(self.cwd / "work"),
                                 roots=self.roots, literal=(token,))
        self.assertEqual(result["verdict"], "hidden", result)

    def test_only_the_named_fields_of_the_named_tools_are_literal(self):
        route = str(self.cwd / "site" / "[...slug].astro")
        named = (("Read", {"file_path": route}), ("Edit", {"file_path": route}), ("Write", {"file_path": route}),
                 ("NotebookRead", {"notebook_path": route}), ("NotebookEdit", {"notebook_path": route}),
                 ("Grep", {"pattern": "x", "path": route}))
        others = (("Glob", {"pattern": "x", "path": route}), ("LS", {"path": route}), ("Read", {"path": route}),
                  ("Grep", {"pattern": "x", "file_path": route}), ("MultiEdit", {"file_path": route}))
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            for tool, tool_input in named:
                with self.subTest(tool=tool):
                    self.assertEqual(rules.judge(tool, tool_input, str(self.cwd), str(self.cwd / "work"))["verdict"], "in_tree")
            for tool, tool_input in others:
                with self.subTest(tool=tool, keys=sorted(tool_input)):
                    self.assertEqual(rules.judge(tool, tool_input, str(self.cwd), str(self.cwd / "work"))["verdict"], "hidden")
            star = str(self.cwd / "state" / "*")
            self.assertIn(rules.judge("Read", {"file_path": star}, str(self.cwd), str(self.cwd / "work"))["verdict"],
                          ("hidden", "secret"))


class GuardedReplacement(unittest.TestCase):
    def test_minimal_literal_body_and_renamed_variables(self):
        command = guarded_replacement("before\n{...requests[0]}, rows[0].id")
        for old, new in (("$path", "$p"), ("$text", "$t"), ("$addition", "$a"), ("$needle", "$n")):
            command = command.replace(old, new)
        self.assertIsNotNone(resolve._replacement_words(command))
        self.assertNotIn("{...requests[0]},", resolve.shell_tokens(command))

    def test_original_call_preserves_every_triple_except_body_wildcard_candidates(self):
        for command in (guarded_replacement(REENTRY_BODY), guarded_replacement(REENTRY_BODY).replace("\n", "\r\n")):
            with self.subTest(crlf="\r" in command):
                before, after = resolve._scan_words(command), resolve._scan(command)
                self.assertEqual(len(after), len(before) + 1)
                changed = [(old, new) for old, new in zip(before, after) if old != new]
                self.assertTrue(changed)
                self.assertIn("{...requests[0]},", [old[1] for old, _ in changed])
                for (raw, cand, more), new in changed:
                    self.assertIsNotNone(resolve.GLOB_CHARS.search(cand))
                    self.assertNotIn("/", cand)
                    self.assertNotIn("\\", cand)
                    self.assertEqual(new, (raw, None, []))
                path = "C:/projects/sample/tsar/_scratch/wt/p37-5-reentry/web/tests/test_broadcast_reentry.mjs"
                self.assertEqual(after[-1], (path, path, []))

    def test_body_paths_globs_and_lone_separators_keep_their_original_triples(self):
        body = "{...requests[0]},\nstate/key state/* [.]*/../x / \\\n'quoted/path' C:/fixture/keys/owner/key"
        command = guarded_replacement(body)
        before, after = resolve._scan_words(command), resolve._scan(command)
        paths = [triple for triple in before if triple[1] and any(c in triple[1] for c in "/\\")]
        self.assertTrue(paths)
        for triple in paths:
            self.assertIn(triple, after)

    def test_nonmatching_shapes_keep_the_exact_baseline_word_table(self):
        original = guarded_replacement("{...requests[0]},")
        guard = next(line for line in original.splitlines() if line.startswith("if ("))
        commands = (
            "Get-Content @'\n[.]*\n'@",
            "$addition = @'\n[.]*\n'@\nGet-Content $addition",
            original.replace(guard + "\n", ""),
            original.replace("-ne", "-eq"),
            original.replace("ReadAllText($path)", "ReadAllText($addition)"),
            original.replace("WriteAllText($path,", "WriteAllText($addition,"),
            original.replace("$addition", "$text"),
            original.replace("$addition", "$Text"),
            original.replace("$addition", "$false"),
            original.replace("@'\n", '@"\n').replace("\n'@", '\n"@'),
            original.replace("\n'@", "\n '@"),
            original.replace("{...requests[0]},", "'@\nGet-Content state/key\n@'\n{...requests[0]},"),
            original + "\nGet-Content state/key",
            original.replace("\n", "\r\n", 1),
            "echo before\n" + original,
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(resolve._replacement_words(command))
                try:
                    baseline = resolve._scan_words(command)
                except ValueError:
                    with self.assertRaises(ValueError):
                        resolve._scan(command)
                else:
                    self.assertEqual(resolve._scan(command), baseline)
        self.assertEqual(resolve._scan(original, True), resolve._scan_words(original, True))

    def test_unplaceable_or_incomplete_word_table_cannot_receive_relief(self):
        command = guarded_replacement("{...requests[0]},")
        for table in ([("not in the source", "{...requests[0]},", [])], [("$path", "$path", [])]):
            with self.subTest(table=table), mock.patch.object(resolve, "_scan_words", return_value=table):
                self.assertEqual(resolve._scan(command), table)


class UnparsedFallthrough(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = str(pathlib.Path(tmp.name) / "work")
        self.roots = resolve.Roots(self.cwd, state=pathlib.Path(tmp.name) / "state",
                                   chairs=pathlib.Path(tmp.name) / "chairs", projects=tmp.name, homes=[])
        self.held = ()
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def evaluate(self, command, tool="PowerShell"):
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            return self.policy.evaluate(tool, {"command": command}, self.cwd, self.cwd, chair="fixture")

    def test_unparsed_here_string_path_operands_escalate_for_every_role(self):
        parent_glob = str(pathlib.Path(self.cwd).parent).replace("\\", "/") + "/st*/ro*.t*"
        commands = ("Get-Content @'\n[.]*\n'@", "$a = @'\n[.]*\n'@\nGet-Content $a",
                    "Get-Content @'\n" + parent_glob + "\n'@")
        for self.held in ((), ("ENG",), ("OC",), ("DESK",), ("REV",), ("VAL",), ("QCA",)):
            for command in commands:
                with self.subTest(held=self.held, command=command):
                    result = resolve.resolve("shell", [], command, self.cwd, self.cwd, roots=self.roots)
                    self.assertEqual(result["verdict"], "unparsed", result)
                    verdict = self.evaluate(command)
                    self.assertEqual((verdict["class"], verdict["disposition"], verdict["to"]),
                                     ("unjudged", "escalate", "@OC"), verdict)

    def test_unparsed_gate_is_not_refined_by_routine(self):
        for tool, command in (("PowerShell", "Get-Content $unknown/x"), ("Bash", 'cat "unbalanced')):
            with self.subTest(tool=tool), mock.patch.object(rules, "routine", return_value="fixture") as routine:
                verdict = self.evaluate(command, tool)
                self.assertEqual((verdict["disposition"], verdict["to"]), ("escalate", "@OC"), verdict)
                routine.assert_not_called()

    def test_guarded_replacement_keeps_relief_but_unresolved_authoring_asks(self):
        command = guarded_replacement(REENTRY_BODY, self.cwd.replace("\\", "/") + "/pin.js")
        self.assertIsNotNone(resolve._replacement_words(command))
        self.assertNotIn("{...requests[0]},", resolve.shell_tokens(command))
        result = resolve.resolve("shell", [], command, self.cwd, self.cwd, roots=self.roots)
        self.assertEqual(result["verdict"], "unparsed", result)
        verdict = self.evaluate(command)
        self.assertEqual((verdict["disposition"], verdict["to"]), ("escalate", "@OC"), verdict)

    def test_parsed_commands_and_secret_denials_keep_their_outcomes(self):
        for tool, command in (("PowerShell", "Get-Content notes.md"), ("PowerShell", "Get-FileHash file*.txt"),
                              ("Bash", "ls\nls")):
            with self.subTest(tool=tool, command=command):
                result = resolve.resolve("shell", [], command, self.cwd, self.cwd, roots=self.roots, msys=tool == "Bash")
                self.assertEqual(result["verdict"], "in_tree", result)
                self.assertEqual(self.evaluate(command, tool)["disposition"], "allow")
        for command in ("Get-Content ../state/key", "Get-Content @'\nstate/key\n'@"):
            with self.subTest(command=command):
                self.assertEqual(self.evaluate(command)["disposition"], "deny")


DESK_PORTS = ('for p in 8787 8791 8792 8793 8794; do echo "$p: $(curl -s -m 3 http://127.0.0.1:$p/api/identity | head -c 300)"; done; '
              "netstat -ano | grep LISTENING | grep -E ':87[89][0-9] '")


class LiteralLoops(unittest.TestCase):
    """P37-29: a loop over a literal list binds its variable for judgment only; the rest keeps today's ask."""
    setUp = UnparsedFallthrough.setUp
    evaluate = UnparsedFallthrough.evaluate

    def resolved(self, command, tool="Bash"):
        return resolve.resolve("shell", [], command, self.cwd, self.cwd, roots=self.roots, msys=tool == "Bash")["verdict"]

    def test_desk_port_poll_binds_each_literal_and_keeps_the_tail(self):
        pieces = resolve._loop_pieces(DESK_PORTS, True)
        self.assertEqual(len(pieces), 5 + 1)
        self.assertIn("http://127.0.0.1:8793/api/identity", pieces[3])
        self.assertTrue(pieces[-1].startswith("netstat -ano"), pieces[-1])
        self.assertEqual(self.resolved(DESK_PORTS), "in_tree")
        self.assertEqual(self.evaluate(DESK_PORTS, "Bash")["disposition"], "allow")

    def test_powershell_loop_over_literals(self):
        command = "foreach ($p in 'a.txt','b.txt') { (Get-FileHash \"$p\").Hash }"
        self.assertEqual(len(resolve._loop_pieces(command, False)), 2)
        self.assertEqual(self.resolved(command, "PowerShell"), "in_tree")
        self.assertEqual(self.evaluate(command)["disposition"], "allow")

    def test_a_secret_literal_anywhere_denies_the_whole_call(self):
        for tool, command in (("Bash", "for f in notes.md ../state/key; do cat $f; done"),
                              ("Bash", "for p in 1 2; do echo $p; cat ../state/key; done"),
                              ("PowerShell", "foreach ($f in 'x.md','..\\state\\key') { Get-Content $f }" if os.name == "nt"
                               else "foreach ($f in 'x.md','../state/key') { Get-Content $f }")):
            with self.subTest(command=command):
                self.assertEqual(self.resolved(command, tool), "secret")
                self.assertEqual(self.evaluate(command, tool)["disposition"], "deny")

    def test_every_other_shape_keeps_its_ask(self):
        for tool, command in (
                ("Bash", "for f in *.py; do cat $f; done"), ("Bash", "for f in $(ls); do cat $f; done"),
                ("Bash", "for f in a b; do for g in c d; do cat $f$g; done; done"),
                ("Bash", "for p in a b; do p=x; cat $p; done"), ("Bash", "for p in a b; do cat ${p:-x}; done"),
                ("Bash", "for p in a b; do cat $wt/$p; done"), ("Bash", 'for p in a b; do echo "$p; done'),
                ("Bash", "for p in a b; do cat `echo $p`; done"), ("Bash", "for p in a b; do cat <<EOF\n$p\nEOF\ndone"),
                ("Bash", "for p in a b; do echo $p; done; echo $q"),
                ("Bash", "for p in " + " ".join(f"f{i}" for i in range(40)) + "; do cat $p; done"),
                ("PowerShell", "foreach ($p in 'a','b') { Get-Content $p.Name }"),
                ("PowerShell", "foreach ($p in 'a','b') { $p = 'x'; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { Get-Content $wt\\$p }"),
                ("PowerShell", "foreach ($p in Get-ChildItem) { Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { foreach ($q in 'c') { Get-Content $p$q } }"),
                # revw HOLD 894971: output fed on to another command, and every other way a body can set the bound name
                ("Bash", "for p in a b; do echo $p; done | sh"), ("Bash", "for p in a b; do echo $p; done|sh"),
                ("Bash", "for p in a b; do echo $p; done\n| sh"),
                ("PowerShell", "foreach ($p in 'a','b') { Write-Output $p } | iex"),
                ("Bash", "for p in a b; do read p; cat $p; done"), ("Bash", "for p in a b; do declare p=x; cat $p; done"),
                ("Bash", "for p in a b; do export p=x; cat $p; done"), ("Bash", "for p in a b; do let p=1; cat $p; done"),
                ("PowerShell", "foreach ($p in 'a','b') { Set-Variable p 'x'; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { Set-Item variable:p x; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { New-Variable p x -Force; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { sv p x; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { Invoke-Expression 'x'; Get-Content $p }"),
                # revw/qc_a f-r on resolve.py: a reassignment the bind would otherwise hide (`${p}=`, `p[0]=`), value built by concatenation
                ("PowerShell", "foreach ($p in 'a','b') { ${p}='x'; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { ${p} += 'x'; Get-Content $p }"),
                ("PowerShell", "foreach ($p in 'a','b') { ${p}=('..\\sta'+'te\\ke'+'y'); Get-Content $p }"),
                ("Bash", "for p in a b; do p[0]=x; cat $p; done"),
                ("Bash", "for p in a b; do p[0]+=x; cat $p; done"),
                ("Bash", "for p in a b; do p[0]=../sta\"\"te/key; cat $p; done")):
            with self.subTest(tool=tool, command=command):
                self.assertEqual(self.resolved(command, tool), "unparsed")
                verdict = self.evaluate(command, tool)
                self.assertEqual((verdict["disposition"], verdict["to"]), ("escalate", "@OC"), verdict)

    def test_single_quoted_variable_is_never_substituted(self):
        self.assertEqual(resolve._loop_pieces("for p in a b; do echo '$p'; done", True), ["echo '$p'", "echo '$p'"])
        self.assertEqual(self.resolved("for p in a b; do echo '$p'; done"), "unparsed")

    def test_a_writing_body_is_judged_as_if_written_out(self):
        # Whatever the room says to the straight-line text, it says to the loop: nothing the loop adds can lift a verdict.
        for body in ("Copy-Item $p ..\\state\\out", "Remove-Item $p", "Copy-Item $p C:\\Windows\\Temp\\out"):
            with self.subTest(body=body):
                loop = "foreach ($p in 'a.txt','b.txt') { " + body + " }"
                flat = "\n".join(body.replace("$p", name) for name in ("a.txt", "b.txt"))
                self.assertEqual(self.evaluate(loop)["disposition"], self.evaluate(flat)["disposition"])
        # and a copy into a room secret is denied through the loop as it is written out
        self.assertEqual(self.evaluate("foreach ($p in 'a.txt','b.txt') { Copy-Item $p ..\\state\\out }")["disposition"], "deny")


class PipelineItemCall(unittest.TestCase):
    """P37-42: `$_.Hash.ToLower()` in a scriptblock is the pipeline item, not a path; no other call on it is."""
    setUp = UnparsedFallthrough.setUp
    evaluate = UnparsedFallthrough.evaluate

    def resolved(self, command):
        return resolve.resolve("shell", [], command, self.cwd, self.cwd, roots=self.roots)["verdict"]

    def test_hash_to_lower_in_a_foreach_is_judged_with_no_ask(self):
        here = self.cwd.replace("\\", "/")
        for command in ("Get-FileHash a.py | ForEach-Object { $_.Hash.ToLower() }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.ToUpper() }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash }",
                        # room:991406's shape: an explicit algorithm and a comma list of literal paths
                        f"Get-FileHash -Algorithm SHA256 -LiteralPath {here}/a.py,{here}/b.py | ForEach-Object {{ $_.Hash.ToLower() }}"):
            for self.held in ((), ("ENG",)):
                with self.subTest(command=command, held=self.held):
                    self.assertEqual(self.resolved(command), "in_tree")
                    self.assertEqual(self.evaluate(command)["disposition"], "allow")

    def test_substring_of_two_literal_numbers_is_judged_with_no_ask(self):
        """orch#400: the sha-prefix shape every checker writes; the item stays data only with two literal digits."""
        for command in ("Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,16) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,8) + ' ' + (Split-Path $_.Path -Leaf) }"):
            for self.held in ((), ("ENG",)):
                with self.subTest(command=command, held=self.held):
                    self.assertEqual(self.resolved(command), "in_tree")
                    self.assertEqual(self.evaluate(command)["disposition"], "allow")

    def test_any_other_substring_still_asks(self):
        for command in ("Get-FileHash a.py | ForEach-Object { $_.Hash.Substring($n,1) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,$n) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(-1,2) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,12345) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,16).Trim() }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,16).ToLower() }"):
            with self.subTest(command=command):
                self.assertNotEqual(self.resolved(command), "in_tree")
                self.assertNotEqual(self.evaluate(command)["disposition"], "allow")

    def test_a_statement_after_a_substring_item_is_judged_as_written(self):
        command = "Get-FileHash a.py | ForEach-Object { $_.Hash.Substring(0,16) ; Remove-Item x }"
        self.assertEqual(self.evaluate(command)["disposition"], "deny")

    def test_any_other_call_on_the_item_still_asks(self):
        for command in ("Get-FileHash a.py | ForEach-Object { $_.Delete() }",
                        "Get-FileHash a.py | ForEach-Object { $_.Foo(1) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.ToLower(x) }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.Trim() }",
                        "Get-FileHash a.py | ForEach-Object { $_.Hash.ToLower().Trim() }"):
            with self.subTest(command=command):
                self.assertEqual(self.resolved(command), "unparsed")
                verdict = self.evaluate(command)
                self.assertEqual((verdict["disposition"], verdict["to"]), ("escalate", "@OC"), verdict)

    def test_a_second_statement_is_judged_as_written(self):
        command = "Get-FileHash a.py | ForEach-Object { $_.Hash.ToLower() ; Remove-Item x }"
        self.assertEqual(self.evaluate(command)["disposition"], "deny")

    def test_an_interpolated_string_as_the_whole_block_body_is_judged_with_no_ask(self):
        """orch#392 residual (engi2's room:1128840): `{ "$($_.Hash) $($_.Path)" }` is a formatting expression over the item."""
        for command in ('Get-FileHash a.py | ForEach-Object { "$($_.Hash) $($_.Path)" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash)" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash.Substring(0,16)) - $($_.Path)" }'):
            for self.held in ((), ("ENG",)):
                with self.subTest(command=command, held=self.held):
                    self.assertEqual(self.resolved(command), "in_tree")
                    self.assertEqual(self.evaluate(command)["disposition"], "allow")

    def test_an_interpolated_string_used_as_an_operand_still_asks(self):
        """The string is data only as the whole body: as an argument, a command, an assignment or one of two statements it is judged."""
        here = self.cwd.replace("\\", "/")
        for command in ('Get-FileHash a.py | ForEach-Object { Get-Content "$($_.Path)" }',
                        'Get-FileHash a.py | ForEach-Object { & "$($_.Path)" }',
                        'Get-FileHash a.py | ForEach-Object { $x = "$($_.Hash)" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash)" "$($_.Path)" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash)" ; Remove-Item x }',
                        f'Get-FileHash a.py | ForEach-Object {{ Get-Content "$($_.Path)" }} ; Get-Content {here}/../state/room.token'):
            for self.held in ((), ("ENG",)):
                with self.subTest(command=command, held=self.held):
                    self.assertNotEqual(self.resolved(command), "in_tree")
                    self.assertNotEqual(self.evaluate(command)["disposition"], "allow")

    def test_an_interpolated_string_with_other_text_or_calls_still_asks(self):
        for command in ('Get-FileHash a.py | ForEach-Object { "$($_.Hash) C:/x/room.token" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash) ../x" }',
                        'Get-FileHash a.py | ForEach-Object { "$($x.Hash)" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Delete())" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash.Trim())" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash);$($_.Path)" }',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash)|$($_.Path)" }',
                        'Get-FileHash a.py | ForEach-Object { "$_" }',
                        "Get-FileHash a.py | ForEach-Object { '$($_.Hash)' }",
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash)'):                   # unbalanced: no closing quote or brace
            with self.subTest(command=command):
                self.assertNotEqual(self.resolved(command), "in_tree")
                self.assertNotEqual(self.evaluate(command)["disposition"], "allow")

    def test_an_interpolated_string_outside_a_block_still_asks(self):
        for command in ('echo "$($_.Hash)"', 'Get-FileHash a.py | ForEach-Object "$($_.Hash)"',
                        'Get-FileHash a.py | ForEach-Object { "$($_.Hash)" '):
            with self.subTest(command=command):
                self.assertNotEqual(self.resolved(command), "in_tree")
                self.assertNotEqual(self.evaluate(command)["disposition"], "allow")


if __name__ == "__main__":
    unittest.main()
