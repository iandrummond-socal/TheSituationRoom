"""oc#285 S1: the product's deploy-key store (%LOCALAPPDATA%\\TSaR\\keys) is refused to every seat in every role, an OC
holder's native Read, Grep and Glob included. A path in it, a wildcard in or above it, a junction into it, a `..` walk and a
content walker at or above it all deny. The store is derived from the process's profile, not from a call's text."""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, files, resolve, rules
from room.tests.registry_fixture import HISTORIC_TSAR
from room.tests.test_roles import Frozen
from room.tests.test_judge_text import guarded_replacement

WS = r"C:\projects\sample\tsar\_scratch\wt\ws"
ROLES = {"eng": ("ENG",), "oc": ("OC",), "desk": ("ENG", "DESK"), "qca": ("QCA",), "val": ("VAL",), "rev": ("REV",)}


def fwd(path):
    return str(path).replace("\\", "/")


def junction(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        pathlib.Path(link).symlink_to(target, target_is_directory=True)   # the POSIX form of a directory junction


class KeyRoot(Frozen):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(os.path.realpath(tmp.name)) / "owner"
        self.local = self.home / "AppData" / "Local"
        self.keys = self.local / "TSaR" / "keys"
        (self.keys / "owner__repo").mkdir(parents=True)
        (self.keys / "owner__repo" / "key").write_text("PRIVATE")
        (self.local / "Other").mkdir()
        (self.local / "Other" / "f.txt").write_text("fine")
        env = mock.patch.dict(os.environ, {"USERPROFILE": str(self.home), "HOME": str(self.home),
                                           "LOCALAPPDATA": str(self.local)})
        env.start()
        self.addCleanup(env.stop)
        self.rule = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: ())
        self.assertIsNotNone(self.rule.current(), self.rule.error)

    def verdict(self, chair, tool, **tool_input):
        return self.rule.evaluate(tool, tool_input, WS, WS, chair=chair)

    def denied(self, chair, tool, **tool_input):
        v = self.verdict(chair, tool, **tool_input)
        self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), (chair, tool, tool_input, v))

    def not_key_denied(self, chair, tool, **tool_input):
        v = self.verdict(chair, tool, **tool_input)
        self.assertNotEqual(v["class"], "secret", (chair, tool, tool_input, v))

    def test_every_role_is_refused_every_direct_form(self):
        key = str(self.keys / "owner__repo" / "key")
        for chair in ROLES:
            with self.subTest(chair=chair):
                self.denied(chair, "Read", file_path=key)
                self.denied(chair, "Grep", pattern="x", path=str(self.keys))
                self.denied(chair, "Bash", command=f'cat "{key}"')
                self.denied(chair, "Bash", command=f"cat {key.replace(chr(92), '/')}")
                self.denied(chair, "PowerShell", command=f"Get-Content '{key}'")
                self.denied(chair, "Bash", command=f"ssh -i {key} git@github.com")
                self.denied(chair, "Bash", command=f"cp {key} C:/projects/x")

    def test_an_oc_holders_open_read_tools_do_not_open_it(self):
        self.denied("oc", "Glob", pattern="*", path=str(self.keys))      # Read and Grep are in the every-role test above

    def test_a_wildcard_in_or_above_the_store_is_refused(self):
        for chair in ("eng", "oc", "desk"):
            with self.subTest(chair=chair):
                self.denied(chair, "Bash", command=f"cat {self.keys}/*/key".replace("\\", "/"))
                self.denied(chair, "Bash", command=f"cat {self.local}/T*/keys/owner__repo/key".replace("\\", "/"))
                self.denied(chair, "Bash", command=f"cat {self.home}/*/*/*/*/*/key".replace("\\", "/"))
        self.denied("oc", "Glob", pattern=f"{self.local}/T*/keys/*".replace("\\", "/"))
        for chair in ("eng", "oc"):         # a relative pattern is joined to Glob's own `path`, not the cwd
            self.denied(chair, "Glob", path=str(self.local / "TSaR"), pattern="keys/*")
            self.denied(chair, "Glob", path=str(self.local), pattern="T*/keys/**")
            self.denied(chair, "Glob", path=str(self.keys), pattern="**/key")

    def test_a_content_walker_at_or_above_the_store_is_refused(self):
        for chair in ("eng", "oc"):
            for above in (self.keys.parent, self.local, self.home):
                with self.subTest(chair=chair, above=str(above)):
                    self.denied(chair, "Grep", pattern="PRIVATE", path=str(above))

    def test_a_recursive_shell_command_at_or_above_the_store_is_denied_not_asked(self):
        """REV 304511: a shell `rg` or `grep -r` reaches the store by recursion without naming it. It is a deny no OC
        can approve, while the same command on a neighbour, or a plain `ls` of an ancestor, keeps its old verdict."""
        for chair in ("eng", "oc", "desk"):
            for above in (self.keys.parent, self.local, self.home, self.keys):
                with self.subTest(chair=chair, above=str(above)):
                    self.denied(chair, "Bash", command=f"rg PRIVATE {fwd(above)}")
                    self.denied(chair, "Bash", command=f"grep -r x {fwd(above)}")
                    self.denied(chair, "Bash", command=f"find {fwd(above)} -name key")
                    self.denied(chair, "PowerShell", command=f"Get-ChildItem -Recurse '{above}'")
            with self.subTest(chair=chair, near="neighbour and plain ls"):
                self.not_key_denied(chair, "Bash", command=f"grep -r f {fwd(self.local / 'Other')}")
                self.not_key_denied(chair, "Bash", command=f"ls {fwd(self.local)}")

    def test_a_dotdot_walk_and_a_junction_resolve_to_the_store(self):
        walk = f"{self.local}/Other/../TSaR/keys/owner__repo/key".replace("\\", "/")
        link = self.home / "innocent"
        junction(link, self.keys)
        for chair in ("eng", "oc", "desk"):
            with self.subTest(chair=chair):
                self.denied(chair, "Read", file_path=walk)
                self.denied(chair, "Bash", command=f"cat {walk}")
                self.denied(chair, "Read", file_path=str(link / "owner__repo" / "key"))
                self.denied(chair, "Bash", command=f"cat {str(link).replace(chr(92), '/')}/owner__repo/key")

    def test_glued_search_files_reach_resolved_secret_and_key_junctions(self):
        state = pathlib.Path(config.STATE)
        key_link, state_link = self.home / "patterns", self.home / "ordinary"
        junction(key_link, self.keys)
        junction(state_link, state)
        for target in (self.keys / "owner__repo" / "key", key_link / "owner__repo" / "key",
                       state / "x.txt", state_link / "x.txt"):
            value = fwd(target)
            commands = (f"rg -f'{value}' -e 'state/' safe.txt", f"grep -nf'{value}' safe.txt",
                        f"rg --file='{value}' -e 'state/' safe.txt")
            for command in commands:
                for tool in ("Bash", "PowerShell"):
                    with self.subTest(command=command, tool=tool):
                        tokens = resolve.shell_tokens(command, tool == "Bash")
                        self.assertIn(value, tokens)
                        self.denied("eng", tool, command=command)
            for flag in ("Path", "LiteralPath"):
                command = f"Select-String -Pattern:'state/' -{flag}:'{value}'"
                with self.subTest(command=command):
                    self.assertIn(value, resolve.shell_tokens(command))
                    self.denied("eng", "PowerShell", command=command)
        safe = fwd(self.local / "Other" / "f.txt")
        self.not_key_denied("eng", "Bash", command=f"rg -f'{safe}' -e 'state/' safe.txt")

    def test_a_lone_separator_in_a_data_heredoc_body_is_code_not_the_drive_root(self):
        """P23-77: `sep = "/"` in a python script fed by a quoted heredoc resolved to c:/, an ancestor of the store, and a
        stray `rg` in the same text armed the walker, so ordinary code was denied. Only the lone separator is let go."""
        for chair in ("eng", "oc", "desk"):
            for opener in ("python -", "python3 -", "node -", "cat > out.txt"):
                for sep in ('"/"', "'/'", '"\\\\"'):
                    with self.subTest(chair=chair, opener=opener, sep=sep):
                        self.not_key_denied(chair, "Bash", command=f"{opener} <<'EOF'\nsep = {sep}  # rg\nprint(sep)\nEOF")

    def test_python_text_with_braces_in_a_quoted_heredoc_body_is_code_not_a_wildcard(self):
        """orch#261: an f-string's `{type(e).__name__}:` read as a dotted wildcard and a harmless script was denied."""
        body = "{type(e).__name__}: {e}\nprint(rows[0].id)"        # a body line that opens with a brace, as a template file or a display would
        for chair in ("eng", "oc", "desk"):
            for opener in ("python -", "python3 -", "node -", "cat > out.txt"):
                with self.subTest(chair=chair, opener=opener):
                    self.not_key_denied(chair, "Bash", command=f"{opener} <<'EOF'\n{body}\nEOF")

    def test_p36_19_repro_a_quoted_fstring_denies_only_in_a_chain_not_alone(self):
        """P36-19 (boot 983e3e430c89): `cd <wt> && python - <<'EOF'` patching a file with `{meta.get('class')}`, then more
        commands after EOF, was denied as a hidden wildcard. The same f-string in the bare data heredoc is let go; the chain
        is what breaks _scan's whole-command HEREDOC match (a `cd ... &&` head, a command after the closing line)."""
        body = "text = f\"{meta.get('class')} {meta.get('rung')} {body}\""
        bare = f"python - <<'EOF'\n{body}\nEOF"
        for chair in ("eng", "oc", "desk"):
            with self.subTest(chair=chair, shape="bare"):
                self.not_key_denied(chair, "Bash", command=bare)
            with self.subTest(chair=chair, shape="cd-and-heredoc"):
                self.denied(chair, "Bash", command=f"cd room && {bare}")
            with self.subTest(chair=chair, shape="heredoc-then-command"):
                self.denied(chair, "Bash", command=f"{bare}\ngrep -n x y.txt")

    def test_a_wildcard_word_is_still_judged_wherever_a_shell_or_a_path_is_in_play(self):
        word = "{type(e).__name__}: {e}"
        keys = fwd(self.keys / "owner__repo")
        for chair in ("eng", "oc", "desk"):
            with self.subTest(chair=chair):
                self.denied(chair, "Bash", command=f"python - <<EOF\n{word}\nEOF")                              # unquoted delimiter
                self.denied(chair, "Bash", command=f"bash <<'EOF'\n{word}\nEOF")                                # a shell consumer
                self.denied(chair, "Bash", command=f"python - <<'EOF'\n{word}\nEOF\nrg foo /")                  # a command after it
                self.denied(chair, "Bash", command=f"python - <<'EOF'\n{word}\nopen('{keys}/*')\nEOF")         # a wildcard over the store
                self.denied(chair, "Bash", command=f"python - <<'EOF'\n{word}\nopen('{keys}/{{a,b}}')\nEOF")   # a brace list over the store
                self.denied(chair, "Bash", command=f"rg foo {keys}/*")                                          # a direct argument

    @unittest.skipUnless(os.name == "nt", "C:\\ and C:/ are Windows drive roots")
    def test_the_same_separator_is_still_judged_wherever_the_shell_runs_it(self):
        body = 'sep = "/"  # rg'
        for chair in ("eng", "oc", "desk"):
            with self.subTest(chair=chair):
                self.denied(chair, "PowerShell", command="Get-ChildItem C:\\ -Recurse")
                self.denied(chair, "Bash", command="rg foo C:/")
                self.denied(chair, "Bash", command="rg foo /")
                self.denied(chair, "Bash", command='rg foo "/"')
                self.denied(chair, "Bash", command="bash <<'EOF'\nrg foo /\nEOF")                  # a shell consumer
                self.denied(chair, "Bash", command=f"python - <<EOF\n{body}\nEOF")                  # unquoted delimiter
                self.denied(chair, "Bash", command=f"python - <<'EOF'\n{body}\nEOF | bash")         # piped on
                self.denied(chair, "Bash", command=f"python - <<'EOF'\n{body}\nEOF\nrg foo /")      # a command after it
                self.denied(chair, "Bash", command=f"python - <<'EOF'\n{body}\nEOF\nrg foo /\nEOF")  # a second delimiter line
                self.denied(chair, "Bash", command=f"python - <<'EOF'\r\n{body}\r\nEOF")            # CR: ambiguous, judged as before

    def test_a_key_path_in_a_data_heredoc_body_still_denies(self):
        key = fwd(self.keys / "owner__repo" / "key")
        for chair in ("eng", "oc", "desk"):
            for line in (f'p = "{key}"', f'open("{key}").read()', f'x = "/"  # rg\np = "{key}"', f'p = "{fwd(self.keys.parent)}/.."'):
                with self.subTest(chair=chair, line=line):
                    self.denied(chair, "Bash", command=f"python - <<'EOF'\n{line}  # rg\nEOF")

    def test_guarded_replacement_retains_body_and_target_key_paths(self):
        key = fwd(self.keys / "owner__repo" / "key")
        target = "C:/projects/sample/tsar/_scratch/wt/ws/pin.js"
        for chair in ("eng", "oc", "desk"):
            for path in (key, fwd(self.keys) + "/*", fwd(self.keys.parent) + "/*"):
                with self.subTest(chair=chair, path=path):
                    body = "const literal = 'safe';\n{...requests[0]},\n" + path
                    self.denied(chair, "PowerShell", command=guarded_replacement(body, target))
                    self.denied(chair, "PowerShell", command=guarded_replacement("{...requests[0]},", path))

    @unittest.skipUnless(os.name == "nt", "asserts the C:/ drive root in the resolver's judged paths")
    def test_guarded_replacement_keeps_hidden_body_paths_denied(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = pathlib.Path(tmp.name)
        roots = resolve.Roots(str(cwd / "work"), state=cwd / "state", chairs=cwd / "chairs",
                              projects=tmp.name, homes=[])
        commands = [guarded_replacement("before\n{...requests[0]},\n" + path, fwd(cwd / "pin.js"))
                    for path in ("state/key", "state/*", "[.]*/../x")]
        for command in commands:
            with self.subTest(command=command), mock.patch.object(resolve, "Roots", return_value=roots):
                result = resolve.resolve("shell", [], command, str(cwd), str(cwd / "work"), roots=roots)
                self.assertIn(result["verdict"], ("hidden", "secret"), result)
                verdict = self.rule.evaluate("PowerShell", {"command": command}, str(cwd), str(cwd / "work"), chair="eng")
                self.assertEqual(verdict["disposition"], "deny", verdict)

        commands = ["Get-Content @'\n[.]*\n'@", "$a = @'\n[.]*\n'@\nGet-Content $a"]
        # The tokenizer still cannot locate these operands; the fallthrough gate must ask OC.
        for command in commands:
            with self.subTest(command=command), mock.patch.object(resolve, "Roots", return_value=roots):
                with mock.patch.object(resolve, "_scan", side_effect=resolve._scan_words):
                    baseline = resolve.resolve("shell", [], command, str(cwd), str(cwd / "work"), roots=roots)
                    policy_before = self.rule.evaluate("PowerShell", {"command": command}, str(cwd), str(cwd / "work"), chair="eng")
                self.assertEqual(resolve.resolve("shell", [], command, str(cwd), str(cwd / "work"), roots=roots), baseline)
                policy_after = self.rule.evaluate("PowerShell", {"command": command}, str(cwd), str(cwd / "work"), chair="eng")
                self.assertEqual(policy_after, policy_before)
                self.assertEqual((policy_after["disposition"], policy_after["to"]), ("escalate", "@OC"), policy_after)

        command = guarded_replacement("before\n/", fwd(cwd / "pin.js"))
        before, after = resolve._scan_words(command), resolve._scan(command)
        slash = next(triple for triple in before if triple[1] == "/")
        self.assertIn(slash, after)
        with mock.patch.object(resolve, "Roots", return_value=roots):
            with mock.patch.object(resolve, "_scan", side_effect=resolve._scan_words):
                baseline = resolve.resolve("shell", [], command, str(cwd), str(cwd / "work"), roots=roots)
                policy_before = self.rule.evaluate("PowerShell", {"command": command}, str(cwd), str(cwd / "work"), chair="eng")
            result = resolve.resolve("shell", [], command, str(cwd), str(cwd / "work"), roots=roots)
            self.assertEqual(result["verdict"], baseline["verdict"])
            self.assertIn(("/", resolve.real("C:/"), roots.root_of(resolve.real("C:/"))), result["judged"])
            verdict = self.rule.evaluate("PowerShell", {"command": command}, str(cwd), str(cwd / "work"), chair="eng")
            self.assertEqual(verdict, policy_before)
            self.assertNotEqual(verdict["disposition"], "allow", verdict)

    @unittest.skipUnless(os.name == "nt", "%LOCALAPPDATA% is a Windows profile variable")
    def test_the_store_is_found_from_the_profile_even_when_localappdata_points_elsewhere(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.home / "elsewhere")}):
            self.denied("eng", "Read", file_path=str(self.keys / "owner__repo" / "key"))

    def test_a_neighbour_of_the_store_is_not_swept_in(self):
        for chair in ("eng", "oc"):
            self.not_key_denied(chair, "Read", file_path=str(self.local / "Other" / "f.txt"))
        self.not_key_denied("eng", "Read", file_path=str(self.local / "TSaR" / "keysfile.txt"))

    def make_ssh(self):
        """P29-4: a fixture ~/.ssh under the patched profile, with names only; nothing real is read."""
        ssh = self.home / ".ssh"
        ssh.mkdir()
        for name in ("config", "id_ed25519", "id_rsa", "known_hosts"):
            (ssh / name).write_text("PRIVATE")
        return ssh

    def test_the_profile_ssh_folder_is_refused_to_every_role_in_every_form(self):
        """P29-4 (orch#416): config and the private keys under the profile's ~/.ssh deny for every role, in the plain, `$( )`,
        Read, Grep, Glob and wildcard forms. Only calls the room judges: Codex native reads (orch#209) are not claimed."""
        ssh = self.make_ssh()
        for chair in ROLES:
            for name in ("config", "id_ed25519", "id_rsa"):
                path, sub = fwd(ssh / name), 'Get-FileHash a.py | ForEach-Object { "$(Get-Content ' + fwd(ssh / name) + ')" }'
                with self.subTest(chair=chair, name=name):
                    self.denied(chair, "Read", file_path=str(ssh / name))
                    self.denied(chair, "Bash", command=f"cat {path}")
                    self.denied(chair, "PowerShell", command=f"Get-Content {path}")
                    self.denied(chair, "PowerShell", command=sub)
            with self.subTest(chair=chair, form="folder"):
                self.denied(chair, "Grep", pattern="x", path=str(ssh))
                self.denied(chair, "Glob", path=str(ssh), pattern="id_*")
                self.denied(chair, "Bash", command=f"cat {fwd(ssh)}/id_*")
                self.denied(chair, "Bash", command="cat ~/.ssh/id_rsa")
                self.denied(chair, "PowerShell", command="Get-Content ~\\.ssh\\config")

    def test_a_neighbour_of_ssh_and_a_git_push_are_not_swept_in(self):
        """`.sshx` and `.ssh_notes` only start with the name. The Desk's `git push` keeps its existing verdict (a deny the room
        gives for any shell push, not a proven permitted one), and a bare git command names no .ssh path."""
        for folder in (".sshx", ".ssh_notes"):
            (self.home / folder).mkdir()
            for chair in ("eng", "oc", "desk"):
                self.not_key_denied(chair, "Read", file_path=str(self.home / folder / "f.txt"))
        for chair in ("eng", "desk"):
            self.not_key_denied(chair, "Bash", command="git -C C:/projects/sample/tsar push origin HEAD:refs/heads/main")
            self.not_key_denied(chair, "Bash", command="git -C C:/projects/sample/tsar status --short")

    @unittest.skipUnless(os.name == "nt", "Windows backslash and drive spellings of the localized secret folders")
    def test_the_telegram_pairing_dir_is_refused_like_the_store_and_is_not_a_deploy_key_root(self):
        """oc#289 12a-0: %LOCALAPPDATA%\\TSaR\\telegram_secret holds the machine's bot token, beside the deploy keys. Every role
        is denied every form that reaches it. key_roots (what the key store reads) stays deploy keys only; secret_roots adds
        the pairing folder. A sibling whose name only starts with it is not swept in."""
        pairing = self.local / "TSaR" / "telegram_secret"
        pairing.mkdir(parents=True)
        (pairing / "pairing.json").write_text("PRIVATE")
        (self.local / "TSaR" / "telegram_secret_notes.txt").write_text("fine")
        self.assertEqual(resolve.key_roots(), (resolve.real(str(self.keys)),),
                         "the key store reads key_roots: the pairing folder must never be in it")
        self.assertEqual(resolve.secret_roots(), (resolve.real(str(self.keys)), resolve.real(str(pairing)),
                                                  resolve.real(str(self.local / "TSaR" / "switchboard_secret")),
                                                  resolve.real(str(self.home / ".ssh"))))
        tsar = self.local / "TSaR"
        for chair in ROLES:
            with self.subTest(chair=chair):
                self.denied(chair, "Read", file_path=str(pairing / "pairing.json"))
                self.denied(chair, "Grep", pattern="x", path=str(pairing))
                self.denied(chair, "Bash", command=f"cat {fwd(pairing)}/pairing.json")
                self.denied(chair, "PowerShell", command=f"Get-Content '{pairing}\\pairing.json'")
                self.denied(chair, "Bash", command=f"cat {fwd(tsar)}/telegram_s*/pairing.json")
                self.denied(chair, "Glob", path=str(tsar), pattern="telegram_secret/*")
                self.denied(chair, "Grep", pattern="x", path=str(tsar))
                self.denied(chair, "Bash", command=f"rg PRIVATE {fwd(tsar)}")
                self.denied(chair, "Read", file_path=f"{tsar}\\Other\\..\\telegram_secret\\pairing.json")
                self.not_key_denied(chair, "Read", file_path=str(tsar / "telegram_secret_notes.txt"))
        link = self.home / "innocent_pairing"
        junction(link, pairing)
        for chair in ("eng", "oc", "desk"):
            self.denied(chair, "Read", file_path=str(link / "pairing.json"))
        roots = resolve.Roots(None)
        self.assertTrue(roots.secret(resolve.real(str(pairing / "pairing.json"))))
        self.assertTrue(roots.holds_secret(resolve.real(str(tsar))))
        with self.assertRaises(files.RoomError) as cm:
            files.check_path(str(pairing / "pairing.json"))
        self.assertEqual(cm.exception.status, 403)

    @unittest.skipUnless(os.name == "nt", "Windows backslash and drive spellings of the localized secret folders")
    def test_the_switchboard_credential_dir_is_refused_to_every_role_like_the_pairing_dir(self):
        """P21-1 contract §4: %LOCALAPPDATA%\\TSaR\\switchboard_secret holds the machine-admin and room tokens. Every role is
        denied every form that reaches it, and a sibling whose name only starts with it is not swept in."""
        folder = self.local / "TSaR" / "switchboard_secret"
        (folder / "room").mkdir(parents=True)
        (folder / "machine.token").write_text("PRIVATE")
        (self.local / "TSaR" / "switchboard_secret_notes.txt").write_text("fine")
        self.assertEqual(resolve.switchboard_secret_dir(), pathlib.Path(resolve.real(str(folder))))
        self.assertNotIn(resolve.real(str(folder)), resolve.key_roots())
        tsar = self.local / "TSaR"
        for chair in ROLES:
            with self.subTest(chair=chair):
                self.denied(chair, "Read", file_path=str(folder / "machine.token"))
                self.denied(chair, "Read", file_path=str(folder / "room" / "alpha.token"))
                self.denied(chair, "Grep", pattern="x", path=str(folder))
                self.denied(chair, "Bash", command=f"cat {fwd(folder)}/machine.token")
                self.denied(chair, "PowerShell", command=f"Get-Content '{folder}\\machine.token'")
                self.denied(chair, "Glob", path=str(tsar), pattern="switchboard_secret/*")
                self.denied(chair, "Read", file_path=f"{tsar}\\Other\\..\\switchboard_secret\\machine.token")
                self.not_key_denied(chair, "Read", file_path=str(tsar / "switchboard_secret_notes.txt"))
        roots = resolve.Roots(None)
        self.assertTrue(roots.secret(resolve.real(str(folder / "machine.token"))))
        with self.assertRaises(files.RoomError) as cm:
            files.check_path(str(folder / "machine.token"))
        self.assertEqual(cm.exception.status, 403)

    def test_the_gh_login_dir_is_inside_the_fence_and_refused_to_every_role_an_oc_native_read_included(self):
        """The product's own gh login (switchboard_secret\\gh) holds a GitHub credential. OC's open Read, Grep and Glob skip _secret_hit,
        so this pins the key-root path that still stops them, next to the shell and ENG forms."""
        folder = self.local / "TSaR" / "switchboard_secret" / "gh"
        folder.mkdir(parents=True)
        (folder / "hosts.yml").write_text("PRIVATE")
        self.assertEqual(resolve.gh_config_dir(), pathlib.Path(resolve.real(str(folder))))
        self.assertTrue(any(resolve.inside(resolve.real(str(folder)), root) for root in resolve.secret_roots()))
        self.assertTrue(resolve.key_reach(resolve.real(str(folder / "hosts.yml"))))
        self.assertTrue(resolve.Roots(None).secret(resolve.real(str(folder / "hosts.yml"))))
        sibling = self.local / "TSaR" / "switchboard_secret_gh_notes.txt"
        sibling.write_text("fine")
        for chair in ROLES:
            with self.subTest(chair=chair):
                self.denied(chair, "Read", file_path=str(folder / "hosts.yml"))
                self.denied(chair, "Read", file_path=str(folder))
                self.denied(chair, "Grep", pattern="x", path=str(folder))
                self.denied(chair, "Glob", path=str(folder), pattern="*")
                self.denied(chair, "Bash", command=f"cat {fwd(folder)}/hosts.yml")
                self.denied(chair, "PowerShell", command=f"Get-Content '{folder}\\hosts.yml'")
                self.not_key_denied(chair, "Read", file_path=str(sibling))

    @unittest.skipUnless(os.name == "nt", "%LOCALAPPDATA% is a Windows profile variable")
    def test_the_pairing_dir_is_found_from_the_profile_even_when_localappdata_points_elsewhere(self):
        pairing = self.local / "TSaR" / "telegram_secret"
        pairing.mkdir(parents=True)
        (pairing / "pairing.json").write_text("PRIVATE")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.home / "elsewhere")}):
            self.denied("eng", "Read", file_path=str(pairing / "pairing.json"))
            self.assertIn(resolve.real(str(self.home / "elsewhere" / "TSaR" / "telegram_secret")), resolve.secret_roots())

    def test_the_pairing_dir_adds_no_new_ancestor_above_the_local_appdata_tsar_folder(self):
        """OC 306203: the pairing folder sits beside the keys, so a recursive scan of C:\\projects\\sample is not newly
        denied by it (the registry's folder is not a secret root)."""
        (self.local / "TSaR" / "telegram_secret").mkdir(parents=True)
        registry_dir = self.home / "registry"
        registry_dir.mkdir()
        (registry_dir / "f.txt").write_text("fine")
        (registry_dir / "rooms.json").write_text(json.dumps({"version": 1, "rooms": {"tsar": HISTORIC_TSAR}}), encoding="utf-8")
        with mock.patch.object(resolve.registry, "PATH", registry_dir / "rooms.json"):
            for chair in ("eng", "oc"):
                self.not_key_denied(chair, "Bash", command=f"grep -r f {fwd(registry_dir)}")
                self.not_key_denied(chair, "Grep", pattern="f", path=str(registry_dir))

    def test_the_deny_reason_does_not_call_the_pairing_dir_a_key_store(self):
        pairing = self.local / "TSaR" / "telegram_secret"
        pairing.mkdir(parents=True)
        v = self.verdict("eng", "Read", file_path=str(pairing / "pairing.json"))
        self.assertEqual(v["disposition"], "deny")
        self.assertNotIn("key store", v["why"].lower())

    def test_the_resolver_and_the_cockpit_file_fence_know_it(self):
        roots = resolve.Roots(None)
        key = resolve.real(str(self.keys / "owner__repo" / "key"))
        self.assertTrue(roots.secret(key))
        self.assertTrue(roots.secret(resolve.real(str(self.keys))))
        self.assertFalse(roots.secret(resolve.real(str(self.keys.parent))))
        self.assertTrue(roots.holds_secret(resolve.real(str(self.keys.parent))))
        self.assertTrue(roots.holds_secret(resolve.real(str(self.home))))
        self.assertFalse(roots.holds_secret(resolve.real(str(self.local / "Other"))))
        with self.assertRaises(files.RoomError) as cm:
            files.check_path(str(self.keys / "owner__repo" / "key"))
        self.assertEqual(cm.exception.status, 403)


if __name__ == "__main__":
    unittest.main()
