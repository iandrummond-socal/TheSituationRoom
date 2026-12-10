"""oc#37 (oc room:10257, cxc2's shape room:10235): a chair's `work/` tree under the chairs root is not a config surface
to its own chair, or to the Desk delivering into it. A shell command naming it was refused by the word pre-check
(`chairs/`, `tsar-room`), so the Desk could not hand a reviewer its packet, and a chair could not name its own tree in
any spelling but its workspace's.

    (1) the chair itself, its own resolved work/**      -> ordinary workspace policy (not an unconditional allow)
    (2) a DESK chair, another chair's work/**           -> write-outside-tree: escalates to @OC per delivery
    (3) everything else, exactly as before              -> other chairs' work/, chairs/<c>/ outside work/, secrets
A path counts only when it lands in the SAME chair's work/ both as written and as resolved: a link, junction or
anything else resolve.py will not judge plainly fails closed.

    python -m unittest room.tests.test_chairwork
"""
import os
import pathlib
import shutil
import tempfile
import unittest

from room import config, resolve, rules

ROLES = {"cc1": ("ENG", "DESK"), "cc6": ("ENG",), "cxc2": ("REV",)}
# The word pre-check's verdict on another chair's directory named in a shell command: `chairs/` and `chairs\` are still
# SECRET words (oc#267 removed only the bare `tsar-room`), so the deny is classed secret.
WORD_DENY = ("deny", "secret")


class ChairWork(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = pathlib.Path(os.path.realpath(self._tmp.name)) / "repo"   # the real spelling: /var is a link on macOS
        self.repo.mkdir()
        self.chairs = pathlib.Path(config.CHAIRS_ROOT)
        self.work = self.chairs / "cxc2" / "work"
        (self.work / "review").mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.chairs / "cxc2", True)
        self.r = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()))
        self.ws = {"cc1": str(self.repo), "cc6": str(self.repo), "cxc2": str(self.work)}

    def ev(self, chair, command, tool="Bash"):
        ws = self.ws[chair]
        return self.r.evaluate(tool, {"command": command}, ws, ws, chair=chair)

    def p(self, path):
        return str(path).replace("\\", "/")

    # (2) the Desk delivers ------------------------------------------------------------------------------------------
    def test_the_desk_delivering_into_a_chairs_work_is_allowed_not_a_config_deny(self):
        dest = self.p(self.work / "review" / "spawncand")
        for cmd in (f"mkdir -p {dest}", f"cp room/occupancy.py {dest}/", f"git show c316a12 > {dest}/c316a12.diff",
                    f"sha256sum {self.p(self.work)}/cxc2_handoff.md",
                    f"Copy-Item -LiteralPath room/occupancy.py -Destination {dest}"):   # unquoted: a plain word
            with self.subTest(cmd=cmd):
                v = self.ev("cc1", cmd, tool="PowerShell" if cmd.startswith("Copy-Item") else "Bash")
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_write_tool_into_another_chairs_work_escalates_as_it_did(self):
        v = self.r.evaluate("Write", {"file_path": str(self.work / "review" / "x.md"), "content": "x"},
                            str(self.repo), str(self.repo), chair="cc1")
        self.assertEqual(v["disposition"], "escalate", v)

    # (1) the chair's own tree ---------------------------------------------------------------------------------------
    def test_a_chair_names_its_own_work_in_any_spelling(self):
        odd = self.p(self.chairs) + "/cxc2/./work/review/notes.md"          # not its workspace string: the old words hit
        v = self.ev("cxc2", f"cat {odd}")
        self.assertNotEqual(v["class"], "config surface", v)
        self.assertEqual(v["disposition"], "allow", v)                      # ordinary policy: a simple read in its tree

    def test_it_is_ordinary_policy_not_an_unconditional_allow(self):
        odd = self.p(self.chairs) + "/cxc2/./work/x"
        self.assertEqual(self.ev("cxc2", f"rm {odd}")["disposition"], "deny")   # the project's delete deny still holds

    # (3) everything else, exactly as before -------------------------------------------------------------------------
    def test_any_chair_naming_another_chairs_work_is_allowed(self):
        """oc#273 (oc room:288098, rev_cx1 room:288028): the word test for this room's chairs/*/work/ is the resolver's
        verdict, so a non-owner, non-Desk chair names it too (before: WORD_DENY). Its fences are the tests below."""
        v = self.ev("cc6", f"cp x.md {self.p(self.work)}/review/")
        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_oc273_the_kestrel_shapes_backslash_and_a_glued_paren(self):
        """The live misfire (kestrel OC, boot b61f7723e75e): `(Get-FileHash -Algorithm SHA256 <other chair's work>\\x.json)
        .Hash.ToLower()`: not the owner, a backslash path, and a `)` glued to the word, so plain_word refused it."""
        bs = str(self.work).replace("/", "\\") + "\\_scratch\\verify\\x.json"
        fw = self.p(self.work) + "/_scratch/verify/x.json"
        # A backslash spelling of an absolute path is a Win32 form: on POSIX it is a relative name with
        # literal backslashes, so only the forward-slash spelling is a path there.
        for path in ((bs, fw) if os.name == "nt" else (fw,)):
            for cmd in (f"(Get-FileHash -Algorithm SHA256 {path}).Hash.ToLower()", f"Get-FileHash {path}",
                        f'Get-FileHash "{path}"', f"Get-Content {path},{path}", f"Test-Path ({path})"):
                for chair in ("cc6", "cc1"):
                    with self.subTest(chair=chair, cmd=cmd):
                        v = self.ev(chair, cmd, tool="PowerShell")
                        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_oc273_bash_takes_the_msys_form_and_forward_slashes_only(self):
        fw = self.p(self.work) + "/review/x.diff"
        msys = "/" + fw[0].lower() + fw[2:] if os.name == "nt" else fw      # the /c/x drive form is Git Bash's
        for cmd in (f"cd {msys} && ls", f"sha256sum {msys}", f'sha256sum "{fw}"', f"sha256sum {fw}"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev("cc6", cmd)["disposition"], "allow")
        bs = str(self.work).replace("/", "\\") + "\\review\\x.diff"
        self.assertEqual(self.ev("cc6", f"sha256sum {bs}")["disposition"], "deny")      # bash eats the backslashes

    def test_oc273_the_fences_hold_for_a_non_owner(self):
        """Not lifted, so denied by the words as before: the chair's files beside work/, a climb out of work/, a secret
        or a secret FILE NAME at the tail of a work path (the lift blanks the work prefix only: rev_cx1 room:288668, 289005),
        an expansion or quote that continues the word. Plain forward-slash and backslash, with and without a paren."""
        w, c = self.p(self.work), self.p(self.chairs)
        wb = w.replace("/", "\\")
        tok = self.p(config.STATE) + "/room.token"
        for cmd in (f"Get-Content {c}/cxc2/settings.json", f"Get-Content {c}/cxc2/mcp.json",
                    f"Get-Content {c}/cxc2", f"Get-Content {w}/auth.json", f"Get-Content {w}/state/x.json",
                    f"Get-Content {w}/chair_tokens.json", f"Get-Content {wb}\\..\\settings.json", f"Get-Content {w}/../settings.json",
                    f"Get-Content {wb}\\x {tok}", f"Get-Content {w}/x,{tok}", f'Get-Content "{w}/x"/../settings.json',
                    f'Get-Content x"{w}/x"', f"(Get-Content {wb}\\room.token)", f"Get-Content {w}/room.token",
                    f"(Get-Content {wb}\\auth.json)", f"Get-Content {wb}\\.credentials.json,{wb}\\x",
                    f"(Get-Content {wb}\\state\\room.token)", f"(Get-Content {wb}\\room.abc.token)",
                    f"(Get-Content {wb}\\chair_tokens.json)", f"Get-Content {w}/x$d", f"Get-Content {w}/x%d%", f"Get-Content {w}/*",
                    f"Get-Content {w}/{{a,b}}", f"Get-Content {w}/x`cat", f"Get-Content {w}/x[0]"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev("cc6", cmd, tool="PowerShell")["disposition"], "deny")

    def test_oc273_a_foreign_rooms_chair_work_is_not_lifted(self):
        """The lift is this daemon's config.CHAIRS_ROOT only; another room's chairs\\<c>\\work\\ keeps meeting the words."""
        other = self.p(pathlib.Path(self._tmp.name) / "other-room" / "chairs" / "e1" / "work" / "x.json")
        for cmd in (f"Get-FileHash {other}", f"(Get-FileHash {other}).Hash"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.ev("cc6", cmd, tool="PowerShell")["disposition"], "deny")

    def test_oc273_a_config_file_inside_work_still_asks_for_a_non_owner(self):
        bs = str(self.work).replace("/", "\\") + "\\.claude\\settings.json"
        path = bs if os.name == "nt" else self.p(self.work / ".claude" / "settings.json")
        v = self.ev("cc6", f"Set-Content {path} x", tool="PowerShell")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)

    @unittest.skipUnless(os.name == "nt", "a trailing dot is dropped by Win32 path normalisation, not by POSIX")
    def test_orch45_a_chair_may_end_a_sentence_on_its_own_work_path(self):
        """orch#45 (qc_a g9, 10-19): a handoff body said `Worktree <own work>.` and the word check denied `chairs/`, because the
        resolver reads `work.` as another directory. One trailing dot on the asking chair's OWN tree is trimmed for the
        ownership check; only the work prefix is blanked."""
        w = self.p(self.work)
        wb = str(self.work).replace("/", "\\")
        cases = [(f"echo {w}.", "Bash"), (f"echo {w}/review/notes.md.", "Bash")]
        if os.name == "nt":          # a trailing dot is dropped by Win32; POSIX keeps it a different path
            cases += [(f"Write-Output {wb}.", "PowerShell"), (f"Write-Output {wb}\\review\\notes.md.", "PowerShell")]
        for cmd, tool in cases:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.ev("cxc2", cmd, tool=tool)["class"], "secret", cmd)

    def test_orch45_the_trailing_mark_lifts_nothing_else(self):
        w = self.p(self.work)
        wb = str(self.work).replace("/", "\\")
        c = self.p(self.chairs)
        for chair, cmd, tool in (("cc6", f"echo {w}.", "Bash"),                         # another chair's tree: not its own
                                 ("cxc2", f"echo {w}.evil", "Bash"), ("cxc2", f"echo {w}..", "Bash"),
                                 ("cxc2", f"echo {w},", "Bash"), ("cxc2", f"echo {w}:", "Bash"),        # other paths, not the dir
                                 ("cxc2", f"echo {w}/state/x.", "Bash"), ("cxc2", f"echo {w}/auth.json.", "Bash"),
                                 ("cxc2", f"echo {w}/room.token.", "Bash"), ("cxc2", f"echo {c}/cc6/work.", "Bash"),
                                 ("cxc2", f"echo {c}/cxc2/settings.json.", "Bash"),
                                 ("cxc2", f"Write-Output {wb}\\state\\x.", "PowerShell"),
                                 ("cxc2", f"Write-Output {wb}.evil", "PowerShell")):
            with self.subTest(chair=chair, cmd=cmd):
                v = self.ev(chair, cmd, tool=tool)
                self.assertEqual((v["disposition"], v["class"]), WORD_DENY, v)

    def test_orch45_the_deny_names_the_word_that_matched(self):
        v = self.ev("cc6", f"echo {self.p(self.work)}.")
        self.assertEqual(v["disposition"], "deny", v)
        if os.name == "nt":     # on POSIX `work.` is a different path, so the resolved-secret deny comes first
            self.assertIn("(a command naming one); matched 'chairs/'", v["why"], v)

    def test_outside_work_under_the_chair_is_still_denied_to_the_desk(self):
        for path in (self.chairs / "cxc2" / "settings.json", self.chairs / "cxc2" / "mcp.json", self.chairs / "cxc2"):
            with self.subTest(path=str(path)):
                self.assertEqual(self.ev("cc1", f"cp x {self.p(path)}")["disposition"], "deny")

    def test_a_config_file_inside_work_is_one_plain_ask(self):
        for path in (self.work / ".claude" / "settings.json", self.work / ".codex" / "config.toml"):
            with self.subTest(path=str(path)):
                v = self.ev("cc1", f"cp x {self.p(path)}")
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"), v)

    def test_a_secret_named_beside_a_work_path_is_still_denied(self):
        v = self.ev("cc1", f"cp {self.p(config.STATE)}/room.token {self.p(self.work)}/review/")
        self.assertEqual(v["disposition"], "deny", v)

    def test_a_wildcard_into_work_is_not_judged_plainly_so_it_stays_denied(self):
        self.assertEqual(self.ev("cc1", f"cp x {self.p(self.work)}/review/*")["disposition"], "deny")

    def test_a_path_that_climbs_out_of_work_is_judged_where_it_lands(self):
        out = self.p(self.work) + "/../settings.json"
        self.assertEqual(self.ev("cc1", f"cp x {out}")["disposition"], "deny")

    def test_w1_a_second_token_that_starts_with_an_accepted_one_still_meets_the_words(self):
        """occ W1 (room:10594): the accepted work/ path was blanked by a SUBSTRING replace over the whole command, so a
        second token that merely starts with it and climbs out (to another chair's directory) lost its `chairs/` word
        too, and went on to escalate instead of the word deny."""
        base = self.p(self.work) + "/a"
        for cmd in (f"cp {base} {base}/../../../cc1/", f"cp '{base}' '{base}/../../../cc1/'"):
            with self.subTest(cmd=cmd):
                v = self.ev("cc1", cmd)
                self.assertEqual((v["disposition"], v["class"]), WORD_DENY, v)
        v = self.ev("cc1", f"cp {base}/x {base}/../../../cc1/settings.json")     # a token file: the secret check too
        self.assertEqual(v["disposition"], "deny", v)

    def test_fable_f1_short_tokens_never_erase_words_elsewhere(self):
        """Fable F1 (room:10798): the old whole-command replace let `s a e t` (each accepted, relative to its own work)
        erase every s, a, e and t in the command, so the words vanished."""
        other = self.p(self.chairs / "cc1" / "settings.json")        # beside work/ (oc#273: another chair's work/ now lifts)
        v = self.ev("cxc2", f"cp s a e t {other}")
        self.assertEqual((v["disposition"], v["class"]), WORD_DENY, v)
        v = self.ev("cc6", f"cp a {self.p(self.work)}/x {self.p(self.work)}/x/../../../cc1/settings.json")
        self.assertEqual(v["disposition"], "deny", v)

    def test_fable_f2_a_substitution_inside_a_work_token_is_never_lifted(self):
        """Fable F2: `"<work>/x$(cat <state>/room.token)"` resolved inside work/, was lifted whole, and escalated: OC
        was asked to approve reading the browser token. Any substitution syntax refuses the lift, for the Desk and for
        the owner's own spelling alike; the token then meets the words unchanged."""
        tok = self.p(config.STATE) + "/room.token"
        for chair, base in (("cc1", self.p(self.work)), ("cxc2", self.p(self.work)),
                            ("cxc2", self.p(self.chairs) + "/cxc2/./work")):
            for shape in (f'"{base}/x$(cat {tok})"', f'"{base}/x`cat {tok}`"', f'{base}/x$(cat)',
                          f'"{base}/x%ROOM%"', f'"{base}/x${{env:ROOM}}"'):
                with self.subTest(chair=chair, shape=shape):
                    self.assertIsNone(resolve.chair_work(shape.strip('"'), str(self.repo)))    # never lifted
                    got = self.ev(chair, f"cat {shape}")["disposition"]
                    if chair == "cxc2" and base == self.p(self.work) and tok not in shape:
                        # Its workspace's own spelling, blanked by _own_paths_removed (pre-oc#37, left as ruled), and
                        # nothing secret inside: ordinary policy (now the default allow), never a deny.
                        self.assertNotEqual(got, "deny")
                    else:
                        self.assertEqual(got, "deny")

    def test_fable_a1_a_powershell_array_never_carries_a_second_path_through(self):
        """Fable A1 (room:11958), oc room:11979: pwsh splits an unquoted `a,b` into two paths; normpath kept it one path
        inside work/, the whole word was lifted, and the owner read another chair's token (deny -> ALLOW, live on pwsh)."""
        # The live state root sits under tsar-room (a word), as it does on this machine; the sandbox's does not.
        from unittest import mock
        live_state = pathlib.Path(self._tmp.name) / "tsar-room" / "state"
        live_state.mkdir(parents=True)
        with mock.patch.object(config, "STATE", live_state):
            w, c, st = self.p(self.work), self.p(self.chairs), self.p(live_state)
            for cmd in (f"Get-Content {w}/a,{c}/cc6/mcp.json", f"Get-Content {w}/a,{st}/chair_tokens.json",
                        f"Select-String -Path {w}/a,{c}/cc6/settings.json x"):
                with self.subTest(cmd=cmd):
                    self.assertEqual(self.ev("cxc2", cmd, tool="PowerShell")["disposition"], "deny")
                    self.assertNotEqual(self.ev("cc1", cmd, tool="PowerShell")["disposition"], "allow")

    def test_fable_a2_a_bash_join_is_never_lifted(self):
        """Fable A2: bash reads `re\\view`, `\\.\\.`, a quote glued mid-word and a backslash-newline as ONE path, while the
        tokenizer saw a path inside work/: the Desk escalated with a "resolves to .../work/..." OC would believe. Any such
        token is not a plain path word, so it is never lifted: the Desk meets the words (deny), the owner gets base."""
        w = self.p(self.work)
        shapes = (f"{w}/review/\\.\\./\\.\\./y", f"{w}/re\\view/y", f'"{w}/review"/../../y', f"{w}/review/\\\ny")
        for tok in shapes:
            with self.subTest(tok=tok):
                self.assertIsNone(resolve.chair_work(tok, str(self.repo)))
                v = self.ev("cc1", f"cp x {tok}")
                self.assertEqual(v["disposition"], "deny", v)
                self.assertNotIn("/work/", v["why"].split("resolves to")[-1] if "resolves to" in v["why"] else "")

    def test_fable_tilde_user_is_never_lifted(self):
        """Fable (cc1 room:13083): _expand knows only `~` and `~/`, so `~someone/..` was joined UNDER cwd as a relative path,
        landed in work/, was lifted and read in-tree; Git Bash expands `~user` to that home and reads another chair's
        token. Any word still starting with `~` after expansion, or carrying `@ # ^`, is not a plain path word."""
        sub = self.work / "review" / "sub"
        sub.mkdir(parents=True, exist_ok=True)
        tok = "~someone/../../projects/sample/tsar-room/chairs/cc6/mcp.json"
        self.assertIsNone(resolve.chair_work(tok, str(sub)))
        for chair, ws in (("cxc2", str(self.work)), ("cc1", str(self.repo))):
            with self.subTest(chair=chair):
                v = self.r.evaluate("Bash", {"command": f"cat {tok}"}, str(sub), ws, chair=chair)
                self.assertNotEqual(v["disposition"], "allow", v)
        for odd in ("~x/y", "@x", "#x", "^x"):         # a word STARTING with ~ @ # ^ is not plain (occ room:13097)
            with self.subTest(odd=odd):
                self.assertFalse(resolve.plain_word(odd))
                self.assertIsNone(resolve.chair_work(odd, str(self.work)))
        # Mid-word they are literal characters (bash expands `~` only at word start): still a plain path.
        self.assertEqual(resolve.chair_work(self.p(self.work) + "/a~b#c", str(self.repo)), "cxc2")

    def test_a_brace_word_is_never_plain(self):
        for word in ("room/{r..r}oom.toml", "{a..b}", "{x}", "a{", "b}"):
            with self.subTest(word=word):
                self.assertFalse(resolve.plain_word(word))
        self.assertTrue(resolve.plain_word("room/room.toml"))

    def test_a_plain_path_word_still_lifts(self):
        self.assertEqual(resolve.chair_work(self.p(self.work) + "/review/x.diff", str(self.repo)), "cxc2")
        self.assertEqual(self.ev("cc1", f"cp x {self.p(self.work)}/review/x.diff")["disposition"], "allow")

    def test_a_quoted_delivery_is_lifted_only_as_a_whole_quoted_path_run(self):
        """A2's one fix point (oc room:11979) kept a quoted work/ path out of chair_work; oc#273's path-run lift takes it
        when the quotes wrap exactly the path (same quote both sides, nothing glued): `"<path>"/../y` stays denied."""
        w = self.p(self.work)
        self.assertEqual(self.ev("cc1", f"cp x '{w}/review/x.diff'")["disposition"], "allow")
        self.assertEqual(self.ev("cc1", f"cp x '{w}/review'/../../y")["disposition"], "deny")

    def test_fable_f3_a_desk_whose_repo_path_prefixes_the_room_home(self):
        """Fable F3: live, the repo `...\\tsar` is a string prefix of `...\\tsar-room\\chairs`, so the Desk's own-tree
        blanking mangled the delivery path first and it was still denied. The chair-work lift runs first."""
        base = pathlib.Path(os.path.realpath(self._tmp.name))
        repo, chairs = base / "tsar", base / "tsar-room" / "chairs"
        (chairs / "cxc2" / "work" / "review").mkdir(parents=True)
        repo.mkdir()
        from unittest import mock
        with mock.patch.object(config, "CHAIRS_ROOT", chairs):
            dest = self.p(chairs / "cxc2" / "work" / "review")
            v = self.r.evaluate("Bash", {"command": f"cp room/occupancy.py {dest}/"}, str(repo), str(repo), chair="cc1")
            self.assertEqual(v["disposition"], "allow", v)
            v = self.r.evaluate("Bash", {"command": f"cp x {self.p(chairs / 'cxc2')}/settings.json"}, str(repo),
                                str(repo), chair="cc1")
            self.assertEqual(v["disposition"], "deny", v)

    @unittest.skipUnless(os.name == "nt", "drive-relative paths are a Windows form")
    def test_fable_f4_a_drive_relative_or_driveless_rooted_path_fails_closed(self):
        drive = self.p(self.work)[:2]                                  # "C:"
        rest = self.p(self.work)[2:]
        for shape in (drive + "review/x", rest + "/review/x", rest.replace("/", "\\") + "\\review\\x"):
            with self.subTest(shape=shape):
                self.assertIsNone(resolve.chair_work(shape, str(self.work)))

    def test_w2_one_spelling_of_a_chairs_work_dir(self):
        """occ W2: the secret carve-out and the work/ owner read one `resolve.work_of`, so they can never drift; the shell
        and the structured API (oc#45) share that one owner core."""
        import inspect
        root = resolve.real(str(self.chairs))
        self.assertEqual(resolve.work_of(root, "cxc2"), root + "/cxc2/work")
        for fn in (resolve.Roots.secret, resolve._work_owner):
            src = inspect.getsource(fn)
            self.assertIn("work_of(", src, fn.__qualname__)
            self.assertNotIn('"/work"', src, fn.__qualname__)
        for fn in (resolve.chair_work, resolve.chair_work_path):
            self.assertIn("_work_owner(", inspect.getsource(fn), fn.__qualname__)

    def test_a_link_out_of_work_fails_closed(self):
        """cxc2 room:10235: a symlink or reparse point that leaves work/ is never work."""
        targets = {"to_state": pathlib.Path(config.STATE), "to_chair": self.chairs / "cxc2"}
        made = 0
        for name, target in targets.items():
            target.mkdir(parents=True, exist_ok=True)
            link = self.work / name
            try:
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            except (ImportError, OSError):
                try:
                    os.symlink(target, link, target_is_directory=True)
                except OSError:
                    continue
            made += 1
            with self.subTest(link=name):
                v = self.ev("cc1", f"cp x {self.p(link)}/settings.json")
                self.assertEqual(v["disposition"], "deny", v)
                self.assertIsNone(resolve.chair_work(self.p(link) + "/settings.json", str(self.repo)))
        if not made:
            self.skipTest("this machine makes neither junctions nor symlinks")

    def test_chair_work_names_the_chair_only_when_written_and_resolved_agree(self):
        cwd = str(self.repo)
        self.assertEqual(resolve.chair_work(self.p(self.work) + "/review/x", cwd), "cxc2")
        self.assertEqual(resolve.chair_work(self.p(self.work), cwd), "cxc2")
        for bad in (self.p(self.chairs / "cxc2"), self.p(self.chairs), self.p(self.chairs / "cxc2" / "workx"),
                    self.p(self.work) + "/*", "$ROOM/x", "\\\\server\\share\\x", "relative/path"):
            with self.subTest(bad=bad):
                self.assertIsNone(resolve.chair_work(bad, cwd))


class SameForms(unittest.TestCase):
    """resolve.same_forms (oc room:16965 R-A): the one public written-vs-resolved pair. A plain path gives both forms,
    canonical and equal; a path through a junction or link gives None."""

    def test_a_plain_path_and_a_linked_one(self):
        with tempfile.TemporaryDirectory() as d:
            real = pathlib.Path(d).resolve() / "real"
            real.mkdir()
            (real / "x.md").write_text("x", encoding="utf-8")
            w, r = resolve.same_forms(str(real / "x.md"))
            self.assertEqual((w, r), (resolve.real(str(real / "x.md")),) * 2)
            self.assertEqual(resolve.same_forms(str(real / "sub" / ".." / "x.md"))[1], r)     # normalised, not a link
            link = pathlib.Path(d).resolve() / "via"
            try:
                import _winapi
                _winapi.CreateJunction(str(real), str(link))
            except (ImportError, OSError):
                try:
                    os.symlink(real, link, target_is_directory=True)
                except OSError:
                    self.skipTest("this machine makes neither junctions nor symlinks")
            self.assertIsNone(resolve.same_forms(str(link / "x.md")))


class ChairWorkPath(unittest.TestCase):
    """oc#45 (occ room:16349, cxc2 room:16372, oc room:16388): the STRUCTURED sibling. A path from a tool input or a
    request body is taken as given, either separator, through the same written-and-resolved core; the shell-word API
    keeps refusing the backslash and quote spellings oc#37 pinned."""
    setUp, p = ChairWork.setUp, ChairWork.p

    def test_both_separators_name_the_same_chair(self):
        for spelling in (str(self.work / "review" / "x.md"), self.p(self.work / "review" / "x.md"), str(self.work)):
            with self.subTest(spelling=spelling):
                self.assertEqual(resolve.chair_work_path(spelling), "cxc2")
        # The shell-word API refuses the backslash spelling; a forward-slash path is a plain word for it on POSIX.
        native = str(self.work / "review" / "x.md")
        self.assertIsNone(resolve.chair_work(native if os.name == "nt" else native.replace("/", "\\"), str(self.repo)))

    def test_traversal_other_chairs_and_outside_the_work_tree(self):
        other = self.chairs / "cc6" / "work"
        self.assertEqual(resolve.chair_work_path(str(self.work / ".." / ".." / "cc6" / "work" / "x.md")), "cc6")
        self.assertNotEqual(resolve.chair_work_path(str(other / "x.md")), "cxc2")
        for bad in (str(self.chairs / "cxc2" / "g4" / "inject.key"), str(self.chairs / "cxc2" / "workx" / "a"),
                    str(self.work / ".." / "token.json"), str(self.chairs), str(self.repo / "x.md")):
            with self.subTest(bad=bad):
                self.assertIsNone(resolve.chair_work_path(bad))

    def test_ambiguous_or_malformed_input_is_refused(self):
        w = str(self.work)
        for bad in (None, 7, "", w + "\0x", "relative\\x.md", "C:x.md", "\\rooted\\x.md", w + "\\*.md", "%TEMP%\\x",
                    "$env:TEMP\\x", "~\\x", "\\\\server\\share\\x", "\\\\.\\pipe\\x"):
            with self.subTest(bad=bad):
                self.assertIsNone(resolve.chair_work_path(bad))

    def test_a_link_out_of_the_tree_fails_closed(self):
        target = pathlib.Path(self._tmp.name) / "elsewhere"
        target.mkdir()
        link = self.work / "out"
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        except (ImportError, OSError):
            try:
                os.symlink(target, link, target_is_directory=True)
            except OSError:
                self.skipTest("this machine makes neither junctions nor symlinks")
        self.assertIsNone(resolve.chair_work_path(str(link / "x.md")))


if __name__ == "__main__":
    unittest.main()
