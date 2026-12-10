"""Read-only git on the repo root and its worktrees (oc `_907`) had its own rows; under oc#267 (the owner 10-7) every git form is
allowed by default except what rules.toml still names: commit and push from a chair without DESK, reset and clean, the
destructive forms (checkout --, stash, branch -D, a forced push), a sweep add or commit, and a chain carrying a delete.

    python -m unittest room.tests.test_readonly_git_rule
"""
import os

from room import config, rules
from room.tests.test_roles import Frozen

REPO = r"C:\projects\sample\tsar"
ALLOWED = [
    r"git -C C:/projects/sample/tsar log --oneline -8 origin/main",
    r'git -C C:\\projects\\sample\\tsar log -1 --format="%h %ad %s" --date=format:%H:%M origin/main',  # occ _135 (Bash)
    r"git -C 'C:\projects\sample\tsar' status",
    r'git -C "C:/projects/sample/tsar" show HEAD --stat',
    r"git -C C:\projects\sample\tsar rev-parse --short HEAD",
    r"git -C C:\projects\sample\tsar branch --show-current",
    r"git -C C:\projects\sample\tsar ls-files room",
    r"git -C C:/projects/sample/tsar/_scratch/wt/seatname diff 4ac4531 -- room/",
    # no rule names these any more
    r"git -C C:/projects/sample/tsar add room/x.py",
    r"git -C C:/projects/sample/tsar switch other",
    r"git -C C:/projects/sample/tsar rebase main",
    r"git -C C:/projects/sample/tsar merge other",
    r"git -C C:/projects/sample/tsar -c core.pager=calc log",
    r"git -C C:/projects/sample/tsar worktree remove C:/projects/sample/tsar/_scratch/wt/x",
    r"git -C C:/Users/someone log",
    r"git -C C:/projects/sample/tsar checkout --ours -- room/x.py",     # not destructive; `checkout -- f` still asks
    r"git -C C:/projects/sample/tsar checkout --detach HEAD",
]
# A network share or device path in a command can leak the account's hash on connect: it asks (class unjudged).
UNC = [
    r"git -C C:/projects/sample/tsar diff --no-index //host/share/a b",
    rf"git -C {REPO} show \\host\share\x",
    r"git -C C:/projects/sample/tsar log -- \\?\UNC\host\x",
]
STILL_STOPPED = {
    r"git -C C:/projects/sample/tsar commit -m x": "deny",
    r"git -C C:/projects/sample/tsar push origin main": "deny",
    r"git -C C:/projects/sample/tsar reset --hard HEAD": "deny",
    r"git -C C:/projects/sample/tsar clean -fd": "deny",
    r"git -C C:/projects/sample/tsar log; Remove-Item x": "deny",
    r"git -C C:/projects/sample/tsar add -A": "deny",
    r"git -C C:/projects/sample/tsar commit -a -m x": "deny",
    r"git -C C:/projects/sample/tsar checkout -- room/x.py": "escalate",
    r"git -C C:/projects/sample/tsar stash": "escalate",
    r"git -C C:/projects/sample/tsar branch -D other": "escalate",
    r"git -C C:/projects/sample/tsar push --force origin main": "deny",       # not DESK: denied before it can ask
}


class ReadOnlyGit(Frozen):
    def setUp(self):
        super().setUp()
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, command, tool="Bash"):
        return self.r.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_git_is_allowed_by_default_for_every_chair(self):
        for chair in ("cc2", "occ", "cxc", None):
            for cmd in ALLOWED:
                with self.subTest(chair=chair, cmd=cmd):
                    v = self.ev(chair, cmd)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_unc_or_device_path_in_a_command_asks(self):
        for chair in ("cc2", "occ", "cxc", None):
            for cmd in UNC:
                for tool in ("Bash", "PowerShell"):
                    with self.subTest(chair=chair, cmd=cmd, tool=tool):
                        v = self.ev(chair, cmd, tool)
                        # Bash reads `\\?\UNC\host\x` with a backslash escape, `\?UNChostx`, and its `?` is a wildcard: hidden,
                        # a deny (OC 300447, REV 300478; resolver f-r). PowerShell keeps the unjudged ask. The wildcard
                        # reading is Win32 path semantics: a POSIX `?` cannot match a leading dot, so the room asks there
                        # instead, which is still never an allow.
                        win_hidden = os.name == "nt" and tool == "Bash" and cmd.endswith(r"\\?\UNC\host\x")
                        want = ("deny", "secret") if win_hidden else ("escalate", "unjudged")
                        self.assertEqual((v["disposition"], v["class"]), want, v)

    def test_what_writes_history_or_discards_work_is_still_stopped(self):
        for chair in ("cc2", "occ", "cxc", None):
            for cmd, want in STILL_STOPPED.items():
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.ev(chair, cmd)["disposition"], want, self.ev(chair, cmd))
