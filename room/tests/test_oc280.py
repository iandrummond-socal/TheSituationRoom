"""oc#280 (kestrel misfires): two false alarms, and the reds that must not move.

    B1  a double-quoted `python -c` body holding `\\"` was split by shlex(posix=False) into fragments, and the one that began
        `\\s<]...|/api/` read as a network share. Fragments that TOUCH are now one shell word.
    B2  a work/ path with a wildcard after `work` tripped the `chairs/` secret word, because the lifts need a wildcard-free
        path. The work-tree PREFIX of such a path is now lifted; the tail keeps its words. A `$` tail is NOT lifted.

    python -m unittest room.tests.test_oc280
"""
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from room import codex, config, resolve, rules

ROLES = {"eng": ("ENG",)}
BENIGN = r'''python -I -c "import re;print(re.findall(r'(?i)algolia[^\"\\s<]{0,80}|appId[^,]{0,60}|/api/[a-z/_-]{3,40}',h))"'''
UNC_ESCALATES = (
    r"type \\host\share\x.txt",
    r'type "\\host\share\x.txt"',
    r"type '\\host\share\x.txt'",
    r"robocopy --out=\\host\share\x a",
    r"Get-Content -Path:\\host\share\x",
    r"echo hi >\\host\share\x.txt",
    r"echo hi 2>>\\host\share\x.txt",
    r'type "\\.\pipe\x"',
    r'type "\\host"\share\x',
    r'python -I -c "pass" \\host\share\x',
)


class ShellWords(unittest.TestCase):
    def raws(self, cmd):
        return [w for w, _ in resolve.shell_words(cmd)]

    def cands(self, cmd):
        return [c for _, c in resolve.shell_words(cmd)]

    def test_separators_split_words(self):
        self.assertEqual(self.raws("type a b"), ["type", "a", "b"])
        self.assertEqual(self.raws("type\ta\t\tb"), ["type", "a", "b"])
        self.assertEqual(self.raws("type a\nb\r\nc"), ["type", "a", "b", "c"])
        self.assertEqual(self.raws("git -C C:/x/wt status"), ["git", "-C", "C:/x/wt", "status"])
        self.assertEqual(self.cands('type "a b" "c d"'), [None, "a b", "c d"])

    def test_touching_fragments_are_one_word(self):
        self.assertEqual(self.raws('type "a"b'), ["type", '"a"b'])
        self.assertEqual(self.cands('type "a"b'), [None, "ab"])
        self.assertEqual(self.cands('type "a""b"'), [None, 'a"b'])                 # PowerShell: `""` inside is a quote
        self.assertEqual([c for _, c in resolve.shell_words('type "a""b"', msys=True)], [None, "ab"])    # Bash: two words glued
        self.assertEqual(self.cands("""type 'a'"b"c"""), [None, "abc"])
        self.assertEqual(self.cands(r'type "\\host"\share\x'), [None, r"\\host\share\x"])

    def test_flags_and_redirects_are_as_before(self):
        self.assertEqual(self.cands('x --out="abc"'), [None, "abc"])
        self.assertEqual(self.cands("echo hi >out.txt"), [None, "hi", "out.txt"])
        self.assertEqual(self.cands("echo hi 2>>out.txt"), [None, "hi", "out.txt"])
        self.assertEqual(self.raws('x --out="a b"'), ["x", '--out="a', 'b"'])      # a mid-word quote: as today

    def test_a_command_that_will_not_tokenise_raises(self):
        for cmd in ('type "a', "type 'a"):
            with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                resolve.shell_words(cmd)

    def test_search_source_spans_and_retained_operands(self):
        cases = (
            (r"rg -n 'state =|state\(|delay\(' web/fixtures.js", ["'state =|state\\(|delay\\('"], ["web/fixtures.js"]),
            (r"rg -e 'state\(' -e 'chairs/' file", ["'state\\('", "'chairs/'"], ["file"]),
            (r"rg -ne'state\(' --regexp='chairs/' file", ["'state\\('", "'chairs/'"], ["file"]),
            (r"rg --regexp='state =|state\(' file", ["'state =|state\\('"], ["file"]),
            (r"rg -- 'state\(' file", ["'state\\('"], ["file"]),
            (r"rg -e 'state\(' -- -e state/file", ["'state\\('"], ["-e", "state/file"]),
            ("rg -e -- file", ["--"], ["file"]),
            (r"rg -f'safe patterns' -e 'state\(' file", ["'state\\('"], ["safe patterns", "file"]),
            (r"grep -nf'safe patterns' file", [], ["safe patterns", "file"]),
            (r"rg -A 2 -m10 'state\(' file", ["'state\\('"], ["file"]),
        )
        for command, expected_spans, expected_files in cases:
            for msys in (False, True):
                with self.subTest(command=command, msys=msys):
                    spans, indexes, files = resolve.search_slots(command, msys)
                    self.assertEqual([command[a:b] for a, b in spans], expected_spans)
                    self.assertEqual(list(files.values()), expected_files)
                    words = resolve.shell_words(command, msys)
                    self.assertTrue(all(words[index][1] is None for index in indexes))
                    expected_tokens = ["2", *expected_files] if "-A 2" in command else expected_files
                    self.assertEqual(resolve.shell_tokens(command, msys), expected_tokens)
                    masked = resolve.search_folder_view(command, msys)
                    self.assertEqual(len(masked), len(command))
                    for a, b in spans:
                        self.assertEqual(masked[a:b], " " * (b - a))

    def test_search_scope_distinguishes_pattern_files_from_targets(self):
        cases = (
            ("rg -f patterns.txt", False, ["patterns.txt"]),
            ("rg --file=patterns.txt", False, ["patterns.txt"]),
            ("rg -nfpatterns.txt", False, ["patterns.txt"]),
            ("grep -rfpatterns.txt", False, ["patterns.txt"]),
            ("rg -f patterns.txt safe.txt", True, ["patterns.txt", "safe.txt"]),
            ("rg --file=patterns.txt safe.txt", True, ["patterns.txt", "safe.txt"]),
            ("rg -nfpatterns.txt safe.txt", True, ["patterns.txt", "safe.txt"]),
            ("rg needle", False, []),
            ("rg -e needle", False, []),
            ("rg needle safe.txt", True, ["safe.txt"]),
            ("rg -f patterns.txt | head -n 3", False, ["patterns.txt"]),
            ("rg -f patterns.txt safe.txt | tail -2", True, ["patterns.txt", "safe.txt"]),
        )
        for command, targets, files in cases:
            for msys in (False, True):
                with self.subTest(command=command, msys=msys):
                    before = resolve.search_slots(command, msys)
                    self.assertEqual(resolve.search_scope(command, msys), (True, targets))
                    self.assertEqual(resolve.search_slots(command, msys), before)
                    self.assertEqual(list(before[2].values()), files)
                    self.assertTrue(all(path in resolve.shell_tokens(command, msys) for path in files))

    def test_search_scope_powershell_targets_and_unsupported_input(self):
        for command in ("Select-String -Pattern needle -Path safe.txt",
                        "Select-String -Pattern:needle -LiteralPath:safe.txt",
                        "Select-String needle safe.txt"):
            with self.subTest(command=command):
                self.assertEqual(resolve.search_scope(command), (True, True))
                self.assertEqual(resolve.search_scope(command, True), (False, False))
        self.assertEqual(resolve.search_scope("Select-String -Pattern needle"), (True, False))
        for command in ("", "git status", "rg -f", "rg --unknown patterns.txt",
                        "rg -f patterns.txt | sort", "rg needle safe.txt; echo done"):
            for msys in (False, True):
                with self.subTest(command=command, msys=msys):
                    self.assertEqual(resolve.search_scope(command, msys), (False, False))
                    self.assertEqual(resolve.search_slots(command, msys), ([], set(), {}))

    def test_search_powershell_parameters_and_exact_invocation(self):
        for command in (r"Select-String -Pattern:'state\(' -LiteralPath:'safe file'",
                        r"SELECT-STRING -Pattern 'state\(' -Path 'safe file'",
                        r"Select-String -Encoding:utf8 -Context:2 -SimpleMatch 'state\(' 'safe file'"):
            with self.subTest(command=command):
                spans, indexes, files = resolve.search_slots(command)
                self.assertEqual(len(spans), 1)
                self.assertEqual(len(indexes), 1)
                self.assertEqual(list(files.values()), ["safe file"])
                self.assertIn("safe file", resolve.shell_tokens(command))
                self.assertEqual(resolve.search_slots(command, True), ([], set(), {}))
        self.assertTrue(resolve.search_slots("RG 'state/' file")[0])
        self.assertEqual(resolve.search_slots("RG 'state/' file", True), ([], set(), {}))

    def test_invalid_search_syntax_lifts_no_partial_pattern(self):
        commands = (
            r"rg -e 'state\(' -e", r"rg -e 'state\(' --regexp= other", r"rg -A nope 'state\(' file",
            r"rg --pre tool 'state\(' file", r"grep --unknown 'state\(' file", r"rg 'state\(' file -e other",
            r"rg unquoted[state] file", r"rg state\( file", r'rg st""ate/ file',
            r"rg 'state\(' file ; cat state/file", r"rg 'state\(' > state/out",
            r'rg "$(cat state/file)" file', r"rg 'state\(' #state/file", r"rg 'state\(' file #comment",
            r"C:/bin/rg.exe 'state\(' file", r"env rg 'state\(' file", r"sls -Pattern 'state\(' file",
            r"Select-String -Pattern 'state\(' -Pattern other", r"Select-String -Pattern @patterns file",
            r"Select-String -Pattern 'state\(',other file", r"Select-String -Pattern 'state\(' -Path",
            r"Select-String -Pattern: other file", r"git diff | grep '^[+-]'", r"rg '-e' 'state\(' file",
            "rg -e 'state/' \\\nfile", r"rg -e 'state/' `file", r"rg -e 'state/' $file",
        )
        for command in commands:
            for msys in (False, True):
                with self.subTest(command=command, msys=msys):
                    self.assertEqual(resolve.search_slots(command, msys), ([], set(), {}))
                    self.assertEqual(resolve.search_folder_view(command, msys), command)
        for msys in (False, True):
            self.assertTrue(resolve.search_slots("rg 'state/$()#`|[x]' file", msys)[0])

    def test_search_regex_at_secret_ancestor_keeps_real_operands_and_cwd(self):
        cwd = str(config.ROOM_HOME)
        rule = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        for pattern in (r"state\(", "^[+-]"):
            for tool in ("Bash", "PowerShell"):
                command = f"rg '{pattern}' code.txt"
                with self.subTest(pattern=pattern, tool=tool):
                    result = resolve.resolve("shell", [], command, cwd, cwd, msys=tool == "Bash")
                    self.assertNotIn(result["verdict"], ("secret", "hidden"), result)
                    self.assertEqual(result["judged"][0][0], "(cwd)")
                    self.assertNotEqual(rule.evaluate(tool, {"command": command}, cwd, cwd)["class"], "secret")
                    for secret in ("state/x.db", str(config.STATE / "x.db").replace("\\", "/")):
                        bad = command + " " + secret
                        verdict = rule.evaluate(tool, {"command": bad}, cwd, cwd)
                        self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
                    verdict = rule.evaluate(tool, {"command": command}, cwd=str(config.STATE), workspace=cwd)
                    self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)


class ShellWhitespace(unittest.TestCase):
    SEPARATORS = ("\u00a0", "\v", "\f", "\u2003")

    def test_search_and_fallback_refuse_exotic_whitespace_in_both_modes(self):
        for separator in self.SEPARATORS:
            commands = (
                "rg alpha a" + separator + "bravo.txt",
                "rg alpha a" + separator + "bravo.txt | head -2",
                "cat a" + separator + "bravo.txt",
                "cp a" + separator + "bravo.txt output.txt",
                "rg --unknown alpha a" + separator + "bravo.txt",
            )
            for command in commands:
                for msys in (False, True):
                    with self.subTest(separator=ord(separator), command=command, msys=msys):
                        self.assertEqual(resolve.search_slots(command, msys), ([], set(), {}))
                        self.assertEqual(resolve.search_folder_view(command, msys), command)
                        with self.assertRaisesRegex(resolve.Unsupported, "nonstandard shell whitespace"):
                            resolve.shell_words(command, msys)
                        with self.assertRaises(resolve.Unsupported):
                            resolve.copies(command, msys)

    def test_quoted_regex_and_literal_name_refusal_is_deliberate(self):
        for separator in self.SEPARATORS:
            for command in ("rg 'alpha" + separator + "bravo' safe.txt",
                            "cat 'alpha" + separator + "bravo.txt'"):
                for msys in (False, True):
                    with self.subTest(command=command, msys=msys):
                        self.assertEqual(resolve.search_slots(command, msys), ([], set(), {}))
                        with self.assertRaises(resolve.Unsupported):
                            resolve.shell_tokens(command, msys)

    def test_unsupported_whitespace_routes_through_hidden_to_builtin_deny(self):
        with tempfile.TemporaryDirectory() as cwd:
            roots = resolve.Roots(cwd, state=cwd + "/protected", chairs=cwd + "/seats", projects=cwd, homes=[])
            rule = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
            with mock.patch.object(resolve, "Roots", return_value=roots):
                for separator in self.SEPARATORS:
                    for command in ("rg alpha a" + separator + "bravo.txt | head -2",
                                    "cat a" + separator + "bravo.txt"):
                        for tool in ("PowerShell", "Bash"):
                            with self.subTest(command=command, tool=tool):
                                result = resolve.resolve("shell", [], command, cwd, cwd, msys=tool == "Bash")
                                self.assertEqual(result["verdict"], "hidden", result)
                                self.assertIn("nonstandard shell whitespace", result["judged"][-1][2])
                                verdict = rule.evaluate(tool, {"command": command}, cwd, cwd)
                                self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
                                self.assertIn("nonstandard shell whitespace", verdict["why"])

    def test_ascii_whitespace_and_ordinary_unicode_letters_remain_supported(self):
        for separator in (" ", "\t"):
            for msys in (False, True):
                command = "rg alpha" + separator + "bravo.txt | head -2"
                self.assertEqual(list(resolve.search_slots(command, msys)[2].values()), ["bravo.txt"])
                self.assertIn("bravo.txt", resolve.shell_tokens(command, msys))
        for separator in (" ", "\t", "\r", "\n"):
            self.assertEqual(resolve.shell_tokens("cat alpha" + separator + "bravo.txt"), ["alpha", "bravo.txt"])
        for msys in (False, True):
            self.assertEqual(resolve.shell_tokens("rg '\u03b1' '\u03b2.txt'", msys), ["\u03b2.txt"])


class PowerShellPunctuation(unittest.TestCase):
    QUOTES = "\u2018\u2019\u201a\u201b\u201c\u201d\u201e"
    DASHES = "\u2013\u2014\u2015"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = tmp.name + "/work"
        self.protected = tmp.name + "/protected"
        self.roots = resolve.Roots(self.cwd, state=self.protected,
                                   chairs=tmp.name + "/seats", projects=tmp.name, homes=[])
        patch = mock.patch.object(resolve, "Roots", return_value=self.roots)
        patch.start()
        self.addCleanup(patch.stop)
        self.rule = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))

    def resolved(self, command, **kwargs):
        return resolve.resolve("shell", [], command, self.cwd, self.cwd, **kwargs)

    def denied(self, command):
        result = self.resolved(command)
        self.assertEqual(result["verdict"], "hidden", result)
        verdict = self.rule.evaluate("PowerShell", {"command": command}, self.cwd, self.cwd)
        self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
        return verdict

    def test_curly_quote_families_deny_at_shell_entry(self):
        for quote in self.QUOTES:
            for command in (
                "cat " + quote + self.cwd + "/ordinary.txt" + quote,
                "cat " + quote + r"\\host\share\x" + quote,
                "cat 'inert" + quote + "data' ordinary.txt",
                "cat " + chr(96) + quote + " ordinary.txt",
                "Select-String -Pattern alpha -LiteralPath:" + quote + "ordinary.txt" + quote,
                "Copy-Item " + quote + "ordinary.txt" + quote + " output.txt",
            ):
                with self.subTest(quote=ord(quote), command=command):
                    self.denied(command)

    def test_parameter_dashes_deny_at_unquoted_word_starts(self):
        for dash in self.DASHES:
            for boundary in (" ", "\t", "\r", "\n", ";", "&", "|", "(", ")", "{", "}", "<", ">", ","):
                command = "cat ordinary.txt" + boundary + dash + "LiteralPath:ordinary.txt"
                with self.subTest(dash=ord(dash), boundary=boundary):
                    self.denied(command)

    def test_quoted_and_escaped_dash_data_keeps_existing_result(self):
        for dash in self.DASHES:
            for command in (
                "cat '" + dash + "data' ordinary.txt",
                'cat "' + dash + 'data" ordinary.txt',
                "cat mid" + dash + "name ordinary.txt",
                "cat " + chr(96) + dash + "data ordinary.txt",
                "cat x" + chr(96) + " " + dash + "data ordinary.txt",
                "cat x" + chr(96) + ";" + dash + "data ordinary.txt",
                'git log -m "body' + dash + 'data"',
                'git commit -m "body' + dash + 'data"',
                'cat "x""' + dash + 'data" ordinary.txt',
            ):
                with self.subTest(command=command):
                    result = self.resolved(command)
                    self.assertEqual(result, self.resolved(command, powershell_check=False))
                    self.assertEqual(result["verdict"], "in_tree", result)

    def test_bash_cross_view_and_windows_paths_are_unchanged(self):
        command = "cat 'literal\u2019' '\u2014data' ordinary.txt"
        tokenizer = resolve.shell_tokens
        with mock.patch.object(resolve, "shell_tokens", wraps=tokenizer) as tokens:
            result = self.resolved(command, msys=True)
        self.assertEqual(tokens.call_args_list, [mock.call(command, True), mock.call(command, False)])
        self.assertEqual([token for token, _, _ in result["judged"]],
                         ["(cwd)", "literal\u2019", "\u2014data", "ordinary.txt"])
        self.assertEqual(result["verdict"], "in_tree", result)
        command = r"cat \\host\share\x"
        result = self.resolved(command, msys=True)
        self.assertEqual(result, self.resolved(command, msys=True, powershell_check=False))
        self.assertTrue(any(root == resolve.NOT_A_PATH for _, _, root in result["judged"]), result)
        self.assertEqual(result["verdict"], "unparsed", result)

    def test_actionable_unicode_refusal_is_in_rules_cause(self):
        for quote in self.QUOTES:
            command = "cat 'inert" + quote + "data' ordinary.txt"
            with self.subTest(command=command):
                verdict = self.denied(command)
                self.assertIn("Unicode PowerShell quote; resubmit with ASCII quotes", verdict["why"])
                self.assertIn(command, verdict["why"])
        for dash in self.DASHES:
            command = "Get-Content " + dash + "LiteralPath:ordinary.txt"
            with self.subTest(command=command):
                verdict = self.denied(command)
                self.assertIn("Unicode PowerShell parameter dash; resubmit with ASCII '-'", verdict["why"])
                self.assertIn(command, verdict["why"])

    def test_audit_retains_relative_protected_operand_with_inert_unicode(self):
        native_real = resolve.real
        target = self.protected + "/x"

        def through_alias(path):
            text = str(path).replace("\\", "/")
            return native_real(target if text.endswith("/linked/x") else path)

        with mock.patch.object(resolve, "real", side_effect=through_alias):
            for tool in ("PowerShell", codex.OPAQUE, "Bash"):
                self.assertEqual(codex._audit_secret_word("cat linked/x", tool, self.cwd, self.cwd),
                                 "protected path")
                for char in self.QUOTES + self.DASHES:
                    command = "cat linked/x 'inert" + char + "data'"
                    with self.subTest(tool=tool, char=ord(char)):
                        result = self.resolved(command, msys=tool == "Bash", powershell_check=False)
                        self.assertTrue(any(token == "linked/x" and root == resolve.SECRET
                                            for token, _, root in result["judged"]), result)
                        self.assertEqual(codex._audit_secret_word(command, tool, self.cwd, self.cwd),
                                         "protected path")
                        if tool == "PowerShell" and char in self.QUOTES:
                            self.assertEqual(self.resolved(command)["verdict"], "hidden")


class SearchPipelines(unittest.TestCase):
    def test_patterns_files_and_original_offsets_across_stages(self):
        searches = (
            r"rg 'state\(' web/fixtures.js",
            r"grep '^[+-]' room/__init__.py",
            r"rg -e 'state\(|chairs/' safe.txt",
            r"rg --regexp='state\(' -f'safe patterns' safe.txt",
            r"rg 'state/|chairs/' safe.txt",
            r"grep -f'safe patterns' safe.txt",
        )
        for msys in (False, True):
            for search in searches:
                spans, patterns, files = resolve.search_slots(search, msys)
                prefix = resolve.shell_words(search, msys)
                for tail, expected in (
                    (" | head -3", [("|", None), ("head", "head"), ("-3", None)]),
                    ("|head -n 3|tail --lines=2", [("|", None), ("head", "head"), ("-n", None), ("3", "3"),
                                                    ("|", None), ("tail", "tail"), ("--lines=2", "2")]),
                    (" | tail -0", [("|", None), ("tail", "tail"), ("-0", None)]),
                ):
                    command = search + tail
                    with self.subTest(command=command, msys=msys):
                        self.assertEqual(resolve.search_slots(command, msys), (spans, patterns, files))
                        words = resolve.shell_words(command, msys)
                        self.assertEqual(words[:len(prefix)], prefix)
                        self.assertEqual(words[len(prefix):], expected)
                        self.assertEqual(resolve.search_folder_view(command, msys),
                                         resolve.search_folder_view(search, msys) + tail)

    def test_powershell_search_is_not_lifted_in_bash(self):
        search = r"Select-String -Pattern:'state\(' -LiteralPath:'safe file'"
        command = search + " | head -3"
        self.assertEqual(resolve.search_slots(command), resolve.search_slots(search))
        self.assertEqual(resolve.search_slots(command, True), ([], set(), {}))
        self.assertEqual(resolve.search_folder_view(command, True), command)

    def test_invalid_suffixes_reject_the_whole_chain(self):
        suffixes = (
            "| head state/x", "| head -n 2 state/x", "| head -f'state/x'", "| tail -f", "| tail +2",
            "| head -c2", "| sort -o state/x", "| wc -l", "| grep -v 'chairs/'", "| Head -2",
            "| 'head' -2", "| C:/bin/head.exe -2", "|| head -2", "|& head -2", "| head -2 >state/x",
            "| head -2;cat state/x", "| head $(cat state/x)", "| head -2 #comment", "|", "| | head -2",
            "| head", "| head -n -2", "| head -n '2'", "| head -n ٢", "| head --lines=+2",
            "| head -2\n", "| head -2\r", "| head -2\0", "| head -2 `", "| head -2 'unfinished",
            "| head -2 | tail -f", "| head -2 || tail -3", "| head -2 &", "| head -2 (cat state/x)",
        )
        for msys in (False, True):
            for suffix in suffixes:
                command = r"rg 'state\(' safe.txt " + suffix
                with self.subTest(command=command, msys=msys):
                    self.assertEqual(resolve.search_slots(command, msys), ([], set(), {}))
                    self.assertEqual(resolve.search_folder_view(command, msys), command)
            for command in (r"rg --unknown 'state\(' f | head -2", r"git diff | grep '^[+-]'",
                            r"rg 'state\(' f `| head -2"):
                self.assertEqual(resolve.search_slots(command, msys), ([], set(), {}))
        self.assertEqual(resolve.search_slots(r"rg 'state\(' f \| head -2", True), ([], set(), {}))
        self.assertEqual(resolve.search_slots("RG 'state/' f | head -2", True), ([], set(), {}))

    def test_scan_retains_one_search_parse(self):
        command = r"rg -e 'state\(' -f'safe patterns' safe.txt|head -n 3|tail --lines=2"
        parser = resolve._search_words
        with mock.patch.object(resolve, "_search_words", wraps=parser) as parsed:
            self.assertEqual(resolve.shell_tokens(command), ["safe patterns", "safe.txt", "head", "3", "tail", "2"])
        parsed.assert_called_once_with(command, False)

    def test_real_file_and_cwd_reach_survives_the_pattern_mask(self):
        cwd = str(config.ROOM_HOME)
        rule = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",))
        for tool in ("Bash", "PowerShell"):
            for file in ("state/x", str(config.STATE / "x").replace("\\", "/"),
                         str(pathlib.Path(resolve.key_roots()[0]) / "x").replace("\\", "/")):
                spell = f"'{file}'" if " " in file else file      # a path with a space is one token only when quoted
                for operand in (spell, "-f" + spell + " safe.txt"):
                    command = r"rg -e 'state\(' " + operand + " | head -2"
                    with self.subTest(command=command, tool=tool):
                        self.assertIn(file, resolve.shell_tokens(command, tool == "Bash"))
                        verdict = rule.evaluate(tool, {"command": command}, cwd, cwd)
                        self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
            command = r"rg 'state\(' safe.txt | head -2"
            verdict = rule.evaluate(tool, {"command": command}, cwd=str(config.STATE), workspace=cwd)
            self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)
            for pattern in ("room.token", "chair_tokens"):
                verdict = rule.evaluate(tool, {"command": f"rg '{pattern}' safe.txt | head -2"}, cwd, cwd)
                self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "secret"), verdict)

    def test_junction_file_targets_are_still_judged(self):
        cwd = str(config.ROOM_HOME)
        native_real = resolve.real
        targets = (str(config.STATE / "x"), str(pathlib.Path(resolve.key_roots()[0]) / "x"))
        for target in targets:
            def through_junction(path):
                return native_real(target if str(path).replace("\\", "/").endswith("/linked/x") else path)
            with mock.patch.object(resolve, "real", side_effect=through_junction):
                for msys in (False, True):
                    for operand in ("linked/x", "-f'linked/x' safe.txt"):
                        command = r"rg -e 'state\(' " + operand + "|head -2"
                        result = resolve.resolve("shell", [], command, cwd, cwd, msys=msys)
                        self.assertEqual(result["verdict"], "secret", result)


class Classifier(unittest.TestCase):
    def setUp(self):
        self.chairs = pathlib.Path(config.CHAIRS_ROOT)
        self.work = self.chairs / "cxc2" / "work"
        (self.work / "_scratch").mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.chairs / "cxc2", True)
        self.r = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()))
        # the sandbox's chairs root is not under C:/projects: make it "projects", as the live room's is
        patch = mock.patch.object(resolve, "PROJECTS_ROOT", str(self.chairs.parent))
        patch.start()
        self.addCleanup(patch.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = tmp.name                  # not the work tree: the owner's own workspace is blanked by another lift
        self.w = str(self.work).replace("\\", "/") + "/_scratch/"

    def ev(self, cmd, tool="Bash"):
        return self.r.evaluate(tool, {"command": cmd}, self.ws, self.ws, chair="eng")

    # B1 ---------------------------------------------------------------------------------------------------------------
    def test_the_escaped_quote_regex_is_not_a_share(self):
        v = self.ev(BENIGN)
        self.assertNotIn("network share", v["why"], v)

    def test_every_unc_and_device_twin_still_escalates(self):
        for cmd in UNC_ESCALATES:
            with self.subTest(cmd=cmd):
                v = self.ev(cmd, "PowerShell")
                self.assertEqual(v["disposition"], "escalate", v)
                self.assertIn("network share", v["why"], v)

    # B2 ---------------------------------------------------------------------------------------------------------------
    def test_a_wildcard_after_work_is_no_secret_word(self):
        for cmd, tool in ((f"sha256sum {self.w}f_0[4-8].json", "Bash"),
                          (f"Get-FileHash -Algorithm SHA256 {self.w}f_0[4-8].json | Format-Table Hash", "PowerShell"),
                          (f"Get-ChildItem {self.w}*.json", "PowerShell")):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev(cmd, tool)["disposition"], "allow", self.ev(cmd, tool))

    def test_unresolved_workspace_tails_ask_and_parsed_globs_stay_allowed(self):
        """An own-workspace spelling does not locate a variable-built path; literal globs remain parsed."""
        for cmd, tool in (('16..20 | ForEach-Object { $p = "' + self.w + 'f_$($_).json"; (Get-FileHash $p).Hash }', "PowerShell"),
                          (f"sha256sum {self.w}f_0[4-8].json", "Bash")):
            with self.subTest(cmd=cmd):
                v = self.r.evaluate(tool, {"command": cmd}, str(self.work), str(self.work), chair="eng")
                result = resolve.resolve("shell", [], cmd, str(self.work), str(self.work), msys=tool == "Bash")
                if tool == "PowerShell":
                    self.assertEqual(result["verdict"], "unparsed", result)
                    self.assertEqual((v["disposition"], v["to"]), ("escalate", "@OC"), v)
                else:
                    self.assertEqual(result["verdict"], "in_tree", result)
                    self.assertEqual(v["disposition"], "allow", v)
        v = self.r.evaluate("Bash", {"command": f"cat {self.w}x*/../../other/*"}, str(self.work), str(self.work), chair="eng")
        self.assertEqual(v["disposition"], "deny", v)

    def test_a_wildcard_before_work_a_dotdot_tail_and_dollar_tails_stay_refused(self):
        h = str(config.ROOM_HOME).replace("\\", "/")
        for cmd, tool in ((f"Get-FileHash {h}/chairs/[a-z]*/work/x", "PowerShell"),
                          (f"Get-FileHash {h}/chairs/cx[a-z]*/work/x", "PowerShell"),
                          (f"cat {self.w}../../other/*.json", "Bash"),
                          (f"cat {self.w}x*/../../other/*", "Bash"),
                          ('16..20 | ForEach-Object { $p = "' + self.w + 'f_$($_).json"; (Get-FileHash $p).Hash }', "PowerShell"),
                          ('16..20 | ForEach-Object { $p = "' + self.w + 'f_$_.json"; (Get-FileHash $p).Hash }', "PowerShell"),
                          (f"Get-FileHash {h}/state/[a-z]*.json", "PowerShell"),
                          (f"cat {h}/state/room.token", "Bash"),
                          (f"cat {h}/chairs/eng_cc9/.claude/.credentials.json", "Bash")):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev(cmd, tool)["disposition"], "deny", self.ev(cmd, tool))


class ResolveFr(unittest.TestCase):
    """The resolver f-r (QCA 298515, fable room_resolve.py_14c4e84e32fb): F1 quoting, F2 `..` tails, F3 Bash `-ne`,
    F4 `~user`, F6 a leading redirect. F5 is in test_config_reads. F7 is deferred (home: rules.paths_of)."""

    def setUp(self):
        self.h = str(config.ROOM_HOME).replace("\\", "/")
        # the sandbox's room home is not under C:/projects: make it "projects", as the live room's is
        patch = mock.patch.object(resolve, "PROJECTS_ROOT", str(pathlib.Path(config.CHAIRS_ROOT).parent))
        patch.start()
        self.addCleanup(patch.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = tmp.name
        self.work = f"{self.h}/chairs/cxc2/work/_scratch/"

    def verdict(self, cmd, msys=True):
        return resolve.resolve("shell", [], cmd, self.ws, self.ws, roots=resolve.Roots(self.ws), msys=msys)["verdict"]

    # F1 ---------------------------------------------------------------------------------------------------------------
    def test_dequote_pwsh(self):
        for word, want in ((r'"C:\Users\x"', r"C:\Users\x"), ('st""ate', "state"), ('"a""b"', 'a"b'), ("'a''b'", "a'b"),
                           ('"it\'s"', "it's"), ("`st`ate", "state"), (r"C:\x\state", r"C:\x\state")):
            with self.subTest(word=word):
                self.assertEqual(resolve._dequote(word), want)

    def test_dequote_bash(self):
        for word, want in ((r"st\ate", "state"), (r'"st\"ate"', 'st"ate'), (r'"C:\x"', r"C:\x"), ("'st'ate", "state"),
                           ('"it\'s"', "it's"), (r"'a\b'", r"a\b"), ('st""ate', "state")):
            with self.subTest(word=word):
                self.assertEqual(resolve._dequote(word, msys=True), want)
        with self.assertRaises(resolve.Unsupported):
            resolve._dequote("$'st\\x61te'", msys=True)

    def test_a_quote_inside_a_word_no_longer_hides_a_secret(self):
        for cmd, msys in ((f'cat {self.h}/st""ate/room.db', True), (f'cat {self.h}/st""ate/room.db', False),
                          (f'cat {self.h}/"chairs"/cc/x', True), (f'cat --from-file="{self.h}/"state/x', True),
                          (f"cat {self.h}/st\\ate/room.db", True), (f"cat {self.h}/'st'ate/room.db", True)):
            with self.subTest(cmd=cmd, msys=msys):
                self.assertEqual(self.verdict(cmd, msys), "secret")

    def test_ordinary_quoted_paths_are_still_judged_where_they_are(self):
        for cmd, msys in ((f'cat "{self.ws}/a b.txt"', True), (f'cat "{self.ws}\\a.txt"', False)):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.verdict(cmd, msys), "in_tree")        # the tmp ws is the workspace

    def test_bash_dollar_quoting_is_refused_by_name(self):
        res = resolve.resolve("shell", [], "cat $'st\\x61te'", self.ws, self.ws, roots=resolve.Roots(self.ws), msys=True)
        self.assertEqual(res["verdict"], "hidden", res)

    # F2 ---------------------------------------------------------------------------------------------------------------
    def test_a_dotdot_tail_after_a_wildcard_is_hidden(self):
        for tail in ("x*/../../other/*", "*/../../../../state/room.db", ".*/x", ".?/x", "[.]*/x", "{.,x}*/y", "..*/x", "x*/.."):
            with self.subTest(tail=tail):
                self.assertEqual(self.verdict(f"cat {self.work}{tail}"), "hidden")

    def test_an_ordinary_wildcard_tail_is_unchanged(self):
        for tail in ("*.py", "sub/*.py", "f_0[4-8].json", "{a,b}.txt"):
            with self.subTest(tail=tail):
                self.assertEqual(self.verdict(f"cat {self.work}{tail}"), "in_tree")

    # F3 ---------------------------------------------------------------------------------------------------------------
    def test_bash_dash_ne_is_a_flag_not_a_comparison(self):
        cmd = f"{{ cat -ne {self.h}/chairs/cc/room.cc.token ; }}"
        self.assertEqual(self.verdict(cmd, msys=True), "secret")
        self.assertNotEqual(self.verdict(cmd, msys=False), "secret")         # pwsh: the operand of -ne is data, as before

    # F4 ---------------------------------------------------------------------------------------------------------------
    def test_tilde_user_is_not_judged_under_cwd_in_git_bash(self):
        self.assertEqual(self.verdict("cat ~owner/.ssh/id_rsa", msys=True), "hidden")
        self.assertNotEqual(self.verdict("cat ~owner/.ssh/id_rsa", msys=False), "hidden")      # pwsh: a literal name
        self.assertNotEqual(self.verdict("cat ~/x", msys=True), "hidden")

    # F6 ---------------------------------------------------------------------------------------------------------------
    def test_a_redirect_in_the_verb_position_is_judged(self):
        self.assertEqual(self.verdict(f"<{self.h}/state/x cat"), "secret")
        self.assertEqual([c for _, c in resolve.shell_words("cat a")][:1], [None])           # an ordinary verb: no candidate


if __name__ == "__main__":
    unittest.main()
