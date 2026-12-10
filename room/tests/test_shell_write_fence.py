"""P37-30 (orch#316): a shell command with a write verb and an operand outside the workspace and C:\\projects asks @OC, as the Write rows
do; a Use Disk holder passes. In-tree writes and read-only outside commands are unchanged, and secret or config targets keep their deny.

    python -m unittest room.tests.test_shell_write_fence
"""
import os
import pathlib
import shutil
import tempfile

from room import config, rules
from room.tests.test_roles import Frozen

WINDOWS = os.name == "nt"
# A drive path is not absolute on POSIX, so the tree, the outside target and the operands are spelled per platform.
# Git Bash's /c/x is a drive spelling on Windows; on POSIX the outside path is already absolute.
REPO = r"C:\projects\sample\tsar" if WINDOWS else os.path.realpath("/tmp/projects/sample/tsar")
OUT = r"C:\Windows\Temp\probe.txt" if WINDOWS else os.path.realpath("/tmp/windows/temp/probe.txt")
OUT_MSYS = "/c/Windows/Temp/probe.txt" if WINDOWS else OUT
OUT_DIR = (r"C:\Windows\Temp\probe_dir" if WINDOWS else os.path.join(os.path.dirname(OUT), "probe_dir"))
WIN_DIR = r"C:\Windows" if WINDOWS else os.path.realpath("/tmp/windows")
WIN_DIR_MSYS = "/c/Windows" if WINDOWS else WIN_DIR
SECRET = REPO + (r"-room\state\seats.json" if WINDOWS else "-room/state/seats.json")
SRC = REPO + (r"\_scratch\engi2\src.txt" if WINDOWS else "/_scratch/engi2/src.txt")
DST = REPO + (r"\_scratch\engi2\dst.txt" if WINDOWS else "/_scratch/engi2/dst.txt")
A = REPO + (r"\_scratch\engi2\a.txt" if WINDOWS else "/_scratch/engi2/a.txt")
B = REPO + (r"\_scratch\engi2\b.txt" if WINDOWS else "/_scratch/engi2/b.txt")

# (tool, command) pairs that write with an operand outside the tree: each must ask.
OUTSIDE_WRITES = (
    ("PowerShell", rf"Copy-Item -LiteralPath '{SRC}' -Destination '{OUT}'"),
    ("PowerShell", rf"Move-Item '{SRC}' '{OUT}'"),
    ("PowerShell", rf"Set-Content -Path '{OUT}' -Value x"),
    ("PowerShell", rf"Add-Content '{OUT}' x"),
    ("PowerShell", rf"'x' | Out-File '{OUT}'"),
    ("PowerShell", rf"New-Item -ItemType File -Path '{OUT}'"),
    ("PowerShell", rf"Get-Date > {OUT}"),
    ("PowerShell", rf"Get-Date >> {OUT}"),
    ("Bash", f"cp {SRC} {OUT_MSYS}"),
    ("Bash", f"mv x {OUT_MSYS}"),
    ("Bash", f"echo x > {OUT_MSYS}"),
    ("Bash", f"echo x >> {OUT_MSYS}"),
    ("Bash", f"echo x | tee {OUT_MSYS}"),
    ("Bash", f"touch {OUT_MSYS}"),
    ("Bash", f"mkdir {OUT_DIR}"),
)

# The same verbs with every operand in the tree, and outside operands with no write verb: both stay allowed.
INSIDE_WRITES = (
    ("PowerShell", rf"Copy-Item '{SRC}' '{DST}'"),
    ("PowerShell", rf"Set-Content -Path {A} -Value x"),
    ("PowerShell", rf"Get-Date > {A}"),
    ("Bash", f"cp {A} {B}"),
    ("Bash", f"echo x > {A}"),
)
OUTSIDE_READS = (
    ("PowerShell", rf"Get-Content {WIN_DIR}/win.ini"),
    ("PowerShell", rf"Get-ChildItem {WIN_DIR}"),
    ("Bash", f"ls {WIN_DIR_MSYS}"),
    ("Bash", f"cat {WIN_DIR_MSYS}/win.ini"),
)


class ShellWriteFence(Frozen):
    def setUp(self):
        super().setUp()
        self.held, self.perms = ("ENG",), ()
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: self.perms)

    def ev(self, tool, command):
        return self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair="eng")

    def test_a_shell_write_outside_the_tree_asks_oc_for_every_role_without_use_disk(self):
        for self.held in (("ENG",), ("DESK",), ("OC",), ("REV",), ("QCA",), ("VAL",)):
            for tool, command in OUTSIDE_WRITES:
                with self.subTest(held=self.held, command=command):
                    got = self.ev(tool, command)
                    self.assertEqual((got["disposition"], got["class"]), ("escalate", "shell write outside the tree"), got)

    def test_use_disk_lets_the_same_writes_through(self):
        self.perms = ("use_disk",)
        for tool, command in OUTSIDE_WRITES:
            with self.subTest(command=command):
                got = self.ev(tool, command)
                self.assertEqual((got["disposition"], got["class"]), ("allow", "shell write outside the tree"), got)

    def test_in_tree_writes_and_outside_reads_are_not_asked_by_this_rule(self):
        for tool, command in INSIDE_WRITES + OUTSIDE_READS:
            with self.subTest(command=command):
                self.assertNotEqual(self.ev(tool, command)["class"], "shell write outside the tree", command)

    def test_secret_and_config_targets_keep_their_deny(self):
        got = self.ev("PowerShell", rf"Set-Content -Path {SECRET} -Value x")
        self.assertEqual(got["disposition"], "deny", got)
        got = self.ev("Bash", f"echo x > {SECRET}")
        self.assertEqual(got["disposition"], "deny", got)

    def test_the_structured_write_rows_are_unchanged(self):
        got = self.policy.evaluate("Write", {"file_path": OUT, "content": "x"}, REPO, REPO, chair="eng")
        self.assertEqual((got["disposition"], got["class"]), ("escalate", "write outside the tree"), got)

    def test_a_holder_of_what_an_earlier_shell_allow_row_needs_still_asks(self):
        """First match wins: derive the roles and permissions every earlier shell allow row requires from rules.toml and run the
        outside writes as a holder of each, so an earlier row that also matched a write would show here (revw 895867)."""
        with open(config.RULES, encoding="utf-8") as f:
            table = rules.parse(f.read())["rules"]
        mine = next(i for i, r in enumerate(table) if r["class"] == "shell write outside the tree")
        needs = [(r.get("holds"), r.get("permission")) for r in table[:mine] if r["disposition"] == "allow"
                 and any(t in ("Bash", "PowerShell") for t in r["tool"]) and (r.get("holds") or r.get("permission"))]
        self.assertTrue(needs, "the derivation found no earlier holder-gated shell allow row; the pin would be empty")
        for holds, permission in needs:
            self.held, self.perms = (holds,) if holds else ("ENG",), (permission,) if permission else ()
            for tool, command in OUTSIDE_WRITES:
                with self.subTest(holds=holds, permission=permission, command=command):
                    got = self.ev(tool, command)
                    self.assertEqual((got["disposition"], got["class"]), ("escalate", "shell write outside the tree"), got)


ASKS = ("escalate", "shell write outside the tree")
# A command naming a `chairs/` path meets the word pre-check first (test_chairwork WORD_DENY), so a lookalike or a link out of
# work is denied there, before any rule row; that is the verdict the room gives and it is stricter than the ask.
SECRET_WORD = ("deny", "secret")


class ChairWorkDelivery(Frozen):
    """P37-30b: a write into a chair's work/ tree under THIS room's chairs root is not an outside write (the Desk delivers there,
    test_chairwork), but only when the written token and its resolved target name the same work tree."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.chairs = pathlib.Path(config.CHAIRS_ROOT)
        self.work = self.chairs / "cxc2" / "work"
        (self.work / "review").mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.chairs / "cxc2", True)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: ("ENG", "DESK"), permissions_of=lambda _: ())

    def ev(self, command, tool="Bash"):
        got = self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair="cc1")
        return got["disposition"], got["class"]

    @staticmethod
    def p(path):
        return str(path).replace("\\", "/")

    def link(self, link, target):
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        except (ImportError, OSError):
            try:
                os.symlink(target, link, target_is_directory=True)
            except OSError:
                self.skipTest("this machine makes neither junctions nor symlinks")

    def test_a_desk_write_into_a_chairs_work_is_not_asked(self):
        dest = self.p(self.work / "review")
        for tool, command in (("Bash", f"mkdir -p {dest}/n"), ("Bash", f"cp x {dest}/"), ("Bash", f"echo x > {dest}/f.md"),
                              ("PowerShell", f"Copy-Item -LiteralPath x -Destination {dest}")):
            with self.subTest(command=command):
                self.assertEqual(self.ev(command, tool), ("allow", "default"))

    def test_a_bash_desk_write_in_the_msys_spelling_is_not_asked(self):
        """/c/... is Git Bash's C:/... (resolve._judge): the same work tree, so the same answer (REV 898073)."""
        win = self.p(self.work / "review")
        dest = ("/" + win[0].lower() + win[2:]) if WINDOWS else win   # C:/x/y -> /c/x/y only in Git Bash
        for command in (f"mkdir -p {dest}/n", f"cp x {dest}/", f"echo x > {dest}/f.md"):
            with self.subTest(command=command):
                self.assertEqual(self.ev(command), ("allow", "default"))

    def test_a_second_outside_operand_still_asks(self):
        self.assertEqual(self.ev(f"cp {self.p(self.work)}/review/a {OUT_MSYS}"), ASKS)

    def test_a_lookalike_chairs_path_elsewhere_still_asks(self):
        fake = self.tmp / "chairs" / "cxc2" / "work"
        fake.mkdir(parents=True)
        self.assertEqual(self.ev(f"cp x {self.p(fake)}/f.md"), SECRET_WORD)

    def test_a_link_out_of_work_still_asks(self):
        self.link(self.work / "out", self.tmp)
        self.assertEqual(self.ev(f"cp x {self.p(self.work)}/out/f.md"), SECRET_WORD)

    def test_a_link_from_outside_into_work_still_asks(self):
        self.link(self.tmp / "into", self.work / "review")
        self.assertEqual(self.ev(f"cp x {self.p(self.tmp)}/into/f.md"), ASKS)


if __name__ == "__main__":
    import unittest
    unittest.main()
