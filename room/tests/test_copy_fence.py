"""oc#235: a cp/mv/Copy-Item/Move-Item into a DIRECTORY overwrites destination + source leaf, so a copy-family verb (on its
shell-dequoted word) and a judged operand that is a directory holding live meta config judge every meta file there. Synthetic
commands, judged by Rules only; nothing runs and nothing is copied. The fix-off control patches the inference away, so a
verdict that matches it was never the fence's.

    python -m unittest room.tests.test_copy_fence
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, resolve, rules
from room.tests.test_roles import Frozen

ROOT = str(config.REPO)
ROOT_FWD = ROOT.replace("\\", "/")
# Git Bash spells a drive C:/x as /c/x; a POSIX root has no drive, so the absolute form is already its own.
MSYS_ROOM = (("/" + ROOT[0].lower() + ROOT[2:]) if ROOT[1:2] == ":" else ROOT.replace("\\", "/")) + "/room"
PS, SH = "PowerShell", "Bash"
ASKS = [                                                  # a copy into the live meta directory, every spelling
    (PS, "Copy-Item _scratch/config.py room/"),
    (PS, "Copy-Item _scratch/rules.py room"),
    (PS, 'Copy-Item "_scratch/config.py" "room"'),
    (PS, 'Copy-Item "_scratch/my config.py" "room"'),                       # real spaces in an operand
    (PS, "Copy-Item -Path _scratch/config.py -Destination room/"),
    (PS, "Copy-Item _scratch/config.py -Dest room"),
    (PS, "Copy-Item -LiteralPath _scratch/config.py -Destination:room"),
    (PS, "Copy-Item -Force _scratch/models.py room"),
    (PS, "Copy-Item -Recurse _scratch/x room/"),
    (PS, "Copy-Item _scratch/a.py,_scratch/b.py room/"),
    (PS, "Move-Item _scratch/room.toml room"),
    (PS, "cpi _scratch/config.py room"),
    (PS, "mv _scratch/config.py room"),
    (PS, 'c""p _scratch/config.py room'),                                   # split quotes: still cp
    (PS, "Copy-Item notes.md room"),                                        # the named cost: a harmless copy asks too
    (PS, "Write-Host hi; Copy-Item _scratch/x.py room/"),
    (PS, f"Copy-Item _scratch/config.py {ROOT}\\room"),                      # absolute
    (SH, "cp _scratch/config.py room/"),
    (SH, "mv _scratch/rules.py room"),
    (SH, "cp -t room/ _scratch/config.py"),
    (SH, "cp -troom _scratch/config.py"),                                   # glued -t
    (SH, "cp -ftroom _scratch/config.py"),
    (SH, f"cp -t{MSYS_ROOM} _scratch/config.py"),                           # MSYS absolute
    (SH, f"cp -t {MSYS_ROOM} _scratch/config.py"),
    (SH, f"cp _scratch/config.py {MSYS_ROOM}"),
    (SH, f"cp _scratch/config.py {ROOT_FWD}/room"),
    (SH, "echo hi && cp -troom _scratch/config.py"),                        # the verb is not the first word
    (SH, "env cp -troom _scratch/config.py"),
    (SH, "env A=1 cp -troom _scratch/config.py"),                           # option-less wrapper, assignment: still command position
    (SH, "FOO=1 cp -troom _scratch/config.py"),
    (SH, "nohup cp _scratch/config.py room/"),
    (SH, "env -u NAME cp -troom _scratch/config.py"),                       # a wrapper option may take a value: ambiguous, so anywhere
    (SH, "sudo -u USER cp _scratch/config.py room/"),
    (SH, "sudo -E rg copy room/"),                                          # the named cost of that fallback
    (SH, "rg copy room/ && echo x"),                                        # and of a split character
    (PS, "a; Copy-Item x room/"),
    (SH, "( cp x room/ )"),                                                 # a group: a copy that main fenced (REV 316912)
    (SH, "( cp -troom x )"),
    (SH, "xargs -a list cp -t room"),                                       # unknown runners keep main's verb-anywhere fence
    (SH, "timeout 5 cp x room/"),
    (SH, "nice cp x room/"),
    (SH, "git mv x room/"),                                                 # a real move: git is no reader
    (SH, "rg copy room/ | cp x room/"),                                     # a reader leads, but the chain keeps the fence
    (SH, "rg copy room/ && cp -troom x"),
    (SH, "cp --target-directory=room _scratch/config.py"),
    (SH, "cp --target-directory room _scratch/config.py"),
    (SH, "cp -r _scratch/x room/"),
    (SH, "cp -fv _scratch/config.py room/"),
    (SH, "cp -- _scratch/config.py room"),
    (SH, "cp _scratch/a.py _scratch/config.py room/"),
    (SH, 'c""p _scratch/config.py room'),
    (SH, r"c\p _scratch/config.py room"),                                   # escaped: Bash runs cp
    (SH, "echo hi && cp _scratch/x.py room/"),
    (PS, "echo ( Copy-Item _scratch/config.py room/ )"),                    # PowerShell evaluates a parenthesised argument (oc#235 F1)
    (PS, "echo (Copy-Item _scratch/config.py room/)"),                      # the verb glued to the paren, the destination to its close
    (PS, "echo @(Copy-Item _scratch/config.py room/)"),
    (PS, "echo (Copy-Item _scratch/config.py -Destination:room/)"),
    (PS, "sls x -Path ( cp a room/ )"),
    (PS, "echo (Copy-Item -troom _scratch/config.py)"),                     # a glued -t under an evaluated argument
    (SH, 'rg copy "(" room/'),                                              # the named cost: any paren voids the reader release
    (SH, "cp x room/ ; git --no-pager diff --stat -- room/"),               # P23-117: room/ is also a copy operand: keeps the fence
    (SH, "git --no-pager diff --stat -- room/ ; cp x room/"),
    (SH, "cp x _scratch/y && git --no-pager add -- room/"),                 # not a frozen read verb: nothing exempt
    (SH, "cp x _scratch/y && git --no-pager diff --stat -- 'room/'"),       # a quote in the stage: parse doubt, nothing exempt
    (SH, "cp x _scratch/y && git mv _scratch/y room/ && git --no-pager diff -- room/"),
    (SH, "cp x _scratch/y && git --no-pager diff --stat room/"),            # no `--`: not a pathspec by this rule
]
EXEMPT = [                                                # P23-117: the Desk's byte-copy LANDs, a git pathspec is a read
    (SH, "W=C:/p/wt/a; R=C:/p; cp $W/room/approve.py $R/room/approve.py && cp $W/room/tests/t.py $R/room/tests/t.py && "
         "git --no-pager -C $R diff --no-textconv --no-ext-diff --stat -- room/"),
    (SH, "W=C:/p/wt/a; R=C:/p; for f in room/registry.py room/switchboard_rooms.py; do cp $W/$f $R/$f || echo FAIL; done; "
         "git --no-pager -C $R diff --no-textconv --no-ext-diff --stat -- room/"),
    (SH, "cp x _scratch/y; git status --short -- room/"),
    (SH, "git log --grep move -- room/"),                                   # was the named cost of not listing git
    (SH, "cp x _scratch/y && git --no-pager log --oneline -3 -- room/ | tail -2"),
]
UNCHANGED = [                                             # the same shapes aimed anywhere else keep the verdict they had
    (PS, "Copy-Item _scratch/other.py _scratch/"),
    (PS, "Copy-Item _scratch/config.py room/x.py"),                         # a literal file under room: judged as before
    (PS, "echo (Copy-Item _scratch/other.py _scratch/)"),                   # an evaluated copy aimed elsewhere keeps its verdict
    (SH, 'rg "copy(" room/'),                                               # the paren is inside one word: no verb, still data
    (SH, "cp _scratch/other.py _scratch/"),
    (SH, "cp -r _scratch/x _scratch/y"),
    (SH, "cp -tx _scratch/config.py"),                                      # a stray -t value that is no directory
    (SH, "echo cp"),
    (SH, "rg copy room/"),                                                  # a copy verb as DATA of another command (oc#235 F2)
    (SH, "echo move room/"),
    (SH, "grep -r cp room/"),
    (SH, 'bash -c "cp x room/"'),                                           # one quoted word: main's verdict, whatever it is
    (PS, 'pwsh -c "Copy-Item x room/"'),
    (PS, "sls copy room/"),
    (PS, "rg copy room/"),
    (PS, "Select-String -Pattern copy -Path room/rules.py"),
    (SH, "tar -tf room.tgz"),                                               # another verb's -t is not a target
]


class CopyFence(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def verdict(self, chair, tool, command):
        return self.r.evaluate(tool, {"command": command}, ROOT, ROOT, chair=chair)

    def fix_off(self, chair, tool, command):
        with mock.patch.object(rules, "_copy_targets", return_value=[]):
            return self.verdict(chair, tool, command)

    def test_a_copy_into_the_meta_directory_asks_and_the_oc_chair_is_denied(self):
        for tool, cmd in ASKS:
            for chair, want in (("cc2", "escalate"), ("c1", "escalate"), ("oc", "deny")):
                with self.subTest(chair=chair, cmd=cmd):
                    got = self.verdict(chair, tool, cmd)
                    self.assertEqual((got["disposition"], got["class"]), (want, "config surface"), got)

    def test_without_the_fence_the_dir_forms_were_not_judged_as_config(self):
        for tool, cmd in ASKS:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.fix_off("cc2", tool, cmd)["class"], "config surface", cmd)

    def test_a_git_pathspec_beside_a_copy_is_a_read_not_a_destination(self):
        """P23-117: the Desk's byte-copy LANDs asked OC once each because `-- room/` made room/config.py a copy target."""
        for tool, cmd in EXEMPT:
            for chair in ("cc2", "oc"):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertNotEqual(self.verdict(chair, tool, cmd)["class"], "config surface", cmd)
            with self.subTest(cmd=cmd, fix_off=True):
                self.assertNotEqual(self.fix_off("cc2", tool, cmd)["class"], "config surface", cmd)
        literal = "cp x room/config.py && git --no-pager diff --stat -- room/"          # a literal config file is judged on its own
        for chair, want in (("cc2", "escalate"), ("oc", "deny")):
            with self.subTest(chair=chair, cmd=literal):
                got = self.verdict(chair, SH, literal)
                self.assertEqual((got["disposition"], got["class"]), (want, "config surface"), got)

    def test_the_glued_target_directory_is_a_resolver_candidate_for_cp_and_mv_only(self):
        self.assertIn("room", resolve.shell_tokens("cp -troom a.py", True))
        self.assertIn("room", resolve.shell_tokens("mv -ftroom a.py", True))
        self.assertIn("C:/x/room", resolve.shell_tokens("cp -tC:/x/room a.py", True))
        self.assertIn("room", resolve.shell_tokens("env cp -troom a.py", True))
        self.assertIn("room", resolve.shell_tokens("FOO=1 cp -troom a.py", True))
        self.assertIn("room", resolve.shell_tokens("env -u X cp -troom a.py", True))               # a wrapper option: anywhere
        self.assertIn("room", resolve.shell_tokens("( cp -troom a.py )", True))
        self.assertIn("room", resolve.shell_tokens("rg copy x | cp -troom a.py", True))            # a chain after a reader
        self.assertNotIn("room", resolve.shell_tokens("echo cp -troom a.py", True))                # a reader's arguments are data
        self.assertIn("room/", resolve.shell_tokens("echo (Copy-Item a.py room/)", False))         # the group's close is not the operand's
        self.assertIn("room", resolve.shell_tokens("echo (cp -troom a.py)", True))
        self.assertNotIn("f", resolve.shell_tokens("tar -tf room.tgz", True))
        self.assertEqual(resolve.shell_tokens("tar -tzroom a.tgz", True), ["a.tgz"])

    def test_the_literal_file_target_and_other_destinations_keep_their_verdicts(self):
        for tool, cmd in [(PS, "Copy-Item _scratch/x.py room/config.py"), (SH, "cp _scratch/x.py room/rules.py")]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.verdict("cc2", tool, cmd)["class"], "config surface")
        for tool, cmd in UNCHANGED:
            for chair in ("cc2", "oc"):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.verdict(chair, tool, cmd), self.fix_off(chair, tool, cmd))

    def test_a_copy_into_a_vendor_config_directory_root_asks_and_the_oc_chair_is_denied(self):
        """R11b (1-c1cx-F2): the directory's own path misses `*/.claude/*`, so only its children were config."""
        home = pathlib.Path.home().resolve()
        msys = "/" + str(home)[0].lower() + str(home)[2:].replace("\\", "/")
        cases = []
        for d in (".claude", ".codex"):
            fwd = str(home / d).replace("\\", "/")
            cases += [(PS, f"Copy-Item _scratch/x.md {home / d}"), (PS, f"Copy-Item _scratch/x.md {fwd}/"),
                      (SH, f"cp _scratch/x.md {fwd}"), (SH, f"cp -t {fwd} _scratch/x.md"), (SH, f"cp _scratch/x.md {msys}/{d}"),
                      (SH, f"mv _scratch/x.md {fwd}")]
        for tool, cmd in cases:
            for chair, want in (("cc2", "escalate"), ("oc", "deny")):
                with self.subTest(chair=chair, cmd=cmd):
                    got = self.verdict(chair, tool, cmd)
                    self.assertEqual((got["disposition"], got["class"]), (want, "config surface"), got)
            with self.subTest(cmd=cmd, fix_off=True):
                self.assertNotEqual(self.fix_off("cc2", tool, cmd)["class"], "config surface", cmd)

    def test_other_destinations_beside_a_vendor_config_directory_keep_their_verdicts(self):
        home = pathlib.Path.home().resolve()
        fwd = str(home).replace("\\", "/")
        for tool, cmd in [(SH, f"cp _scratch/x.md {fwd}/.claudeX"), (SH, f"cp _scratch/x.md {fwd}/claude"),
                          (SH, "cp _scratch/x.md _scratch/"), (SH, f"rg x {fwd}/.claude"), (SH, f"echo cp {fwd}/.claude")]:
            for chair in ("cc2", "oc"):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.verdict(chair, tool, cmd), self.fix_off(chair, tool, cmd))

    def test_the_checkouts_own_claude_directory_is_a_config_surface(self):
        """Kept strict (owner decision): a .claude in the product checkout is project config a chair must not edit
        silently. Only the builder worktrees root is exempt as code under review."""
        cmd = f"cp x {ROOT_FWD}/.claude"
        for chair, want in (("cc2", "escalate"), ("oc", "deny")):
            with self.subTest(chair=chair):
                got = self.verdict(chair, SH, cmd)
                self.assertEqual((got["disposition"], got["class"]), (want, "config surface"), got)

    def test_a_rulebook_chosen_by_room_rules_is_a_config_surface(self):
        """R11c (1-c1cx-F3): the live rulebook is config.RULES, wherever ROOM_RULES put it."""
        live = pathlib.Path(ROOT) / "_scratch" / "r11c_live_rules.toml"
        call = {"file_path": str(live), "content": "x"}
        before = self.r.evaluate("Write", call, ROOT, ROOT, chair="cc2")
        with mock.patch.object(config, "RULES", live):
            for chair, want in (("cc2", "escalate"), ("oc", "deny")):
                with self.subTest(chair=chair):
                    got = self.r.evaluate("Write", call, ROOT, ROOT, chair=chair)
                    self.assertEqual((got["disposition"], got["class"]), (want, "config surface"), got)
        self.assertNotEqual(before["class"], "config surface", before)

    def test_a_copy_into_a_non_meta_room_directory_keeps_its_verdict(self):         # a temp dir: non-meta, not a registered worktree
        with tempfile.TemporaryDirectory() as tmp:
            other = pathlib.Path(tmp) / "room"
            other.mkdir()
            for tool, cmd in ((PS, f"Copy-Item _scratch/config.py {other}"), (SH, f"cp -t {other} _scratch/config.py")):
                for chair in ("cc2", "oc"):
                    with self.subTest(chair=chair, cmd=cmd):
                        self.assertEqual(self.verdict(chair, tool, cmd), self.fix_off(chair, tool, cmd))


if __name__ == "__main__":
    unittest.main()
