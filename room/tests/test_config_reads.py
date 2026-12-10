"""oc#275, oc#284: reads that touched a config surface and cost a hand approval each, now free, and everything near them
refused exactly as before.

 · `git --no-pager [-C <abs dir>] diff --stat <rev> <rev> -- <plain path>+` (rules._git_read_operands): the config hits its
   pathspec operands cause are lifted, and nothing else about the call is. oc#284 adds hash-object --no-filters, status
   --short (with the frozen --no-optional-locks -c core.fsmonitor=false) and log --oneline --no-show-signature.
 · `mcp__room__fable` from a QCA holder (the queue verb: its `path` names a file for a read-only review).

Each refusal row asserts the verdict main's rules.py gave it before this change (recorded by running the same table
against main), so a row that was an allow stays an allow and a row that was an escalate stays one.
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, resolve, roles, rules
from room.tests.test_roles import Frozen

WS = r"C:\projects\sample\tsar\_scratch\wt\ws"
RULES_TOML = (config.REPO / "room" / "rules.toml").as_posix()
HOME_CONFIG = os.path.join(os.path.expanduser("~"), ".claude", "CLAUDE.md").replace("\\", "/")
REPO = config.REPO.as_posix()
SECRET = "C:/projects/sample/tsar-room/state/room.token"
ROLES = {"eng": ("ENG",), "qca": ("QCA",), "oc1": ("OC",), "rev": ("REV",)}
A, B = "abc1234", "def5678"
STAT = "git --no-pager diff --stat"


def git(tail, pre="git --no-pager"):
    return ("Bash", {"command": f"{pre} {tail}"})


def fable(path, op="read"):
    return ("mcp__room__fable", {"op": op, "path": path})


# (label, chair, (tool, input), "disposition class" now). None in the last slot is filled from the recorded run.
ROWS = [
    ("stat, one operand", "eng", git(f"diff --stat {A} {B} -- {RULES_TOML}"), "allow"),
    ("stat, -C a repo under projects", "eng", git(f"-C {REPO} diff --stat {A} {B} -- {RULES_TOML}"), "allow"),
    ("stat, two operands", "eng", git(f"diff --stat {A} {B} -- {RULES_TOML} {HOME_CONFIG}"), "allow"),
    ("stat, the OC chair", "oc1", git(f"diff --stat {A} HEAD -- {RULES_TOML}"), "allow"),
    ("stat, git.exe", "eng", git(f"diff --stat {A} {B} -- {RULES_TOML}", pre="git.exe --no-pager"), "allow"),
    # orch#396: a parent step on a rev (`<sha>^ <sha>`) lifts as the plain revs do; the -U3 control with plain revs shows the form itself lifts.
    ("-U3, plain revs (the control)", "eng", git(f"diff --no-textconv --no-ext-diff -U3 {A} {B} -- {RULES_TOML}"), "allow"),
    ("-U3, a parent rev ^", "eng", git(f"diff --no-textconv --no-ext-diff -U3 {A}^ {A} -- {RULES_TOML}"), "allow"),
    ("-U3, a parent rev ~2", "eng", git(f"diff --no-textconv --no-ext-diff -U3 {A}~2 {A} -- {RULES_TOML}"), "allow"),
    ("stat, a parent rev ^", "eng", git(f"diff --stat {A}^ {A} -- {RULES_TOML}"), "allow"),
    ("stat, three parent steps", "eng", git(f"diff --stat {A}^^^ {A}~12 -- {RULES_TOML}"), "allow"),
    ("log, a parent rev ^2", "eng", git(f"log --oneline --no-show-signature -3 {A}^2 -- {RULES_TOML}"), "allow"),
]
ROWS += [
    (label, chair, git(tail, pre), None) for label, chair, tail, pre in (
        ("no --stat", "eng", f"diff {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--stat=80", "eng", f"diff --stat=80 {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--numstat", "eng", f"diff --numstat {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--name-only", "eng", f"diff --name-only {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--stat plus --output", "eng", f"diff --stat --output=x.txt {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--stat plus --ext-diff", "eng", f"diff --stat --ext-diff {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--stat plus --no-index", "eng", f"diff --stat --no-index {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--stat plus -O", "eng", f"diff --stat -Ox {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("-c before diff", "eng", f"-c core.pager=x diff --stat {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("--paginate", "eng", f"diff --stat {A} {B} -- {RULES_TOML}", "git --paginate"),
        ("a second -C", "eng", f"-C {REPO} diff --stat {A} {B} -- {RULES_TOML}", f"git --no-pager -C {REPO}"),
        ("a relative -C", "eng", f"-C room diff --stat {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("-C dir with ..", "eng", f"-C {REPO}/../tsar diff --stat {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("-C the repo's .git", "eng", f"-C {REPO}/.git diff --stat {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("one rev", "eng", f"diff --stat {A} -- {RULES_TOML}", "git --no-pager"),
        ("three revs", "eng", f"diff --stat {A} {B} {A} -- {RULES_TOML}", "git --no-pager"),
        ("a range", "eng", f"diff --stat {A}..{B} {B} -- {RULES_TOML}", "git --no-pager"),
        ("a blob rev", "eng", f"diff --stat {A}:{RULES_TOML} {B} -- {RULES_TOML}", "git --no-pager"),
        ("a flag as a rev", "eng", f"diff --stat --cached {B} -- {RULES_TOML}", "git --no-pager"),
        ("no -- before the paths", "eng", f"diff --stat {A} {B} {RULES_TOML}", "git --no-pager"),
        ("no path after --", "eng", f"diff --stat {A} {B} --", "git --no-pager"),
        ("pathspec magic", "eng", f"diff --stat {A} {B} -- :(top){RULES_TOML}", "git --no-pager"),
        ("a glob path", "eng", f"diff --stat {A} {B} -- {REPO}/room/rules.*", "git --no-pager"),
        ("a flag as a path", "eng", f"diff --stat {A} {B} -- -x {RULES_TOML}", "git --no-pager"),
        ("show", "eng", f"show {A} -- {RULES_TOML}", "git --no-pager"),
        ("log -p", "eng", f"log -p {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("cat-file", "eng", f"cat-file -p {A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("chained", "eng", f"diff --stat {A} {B} -- {RULES_TOML} ; echo hi", "git --no-pager"),
        ("chained with a delete", "eng", f"diff --stat {A} {B} -- {RULES_TOML} ; Remove-Item x", "git --no-pager"),
        ("piped", "eng", f"diff --stat {A} {B} -- {RULES_TOML} | cat", "git --no-pager"),
        ("redirected", "eng", f"diff --stat {A} {B} -- {RULES_TOML} > out.txt", "git --no-pager"),
        ("a substitution", "eng", f"diff --stat {A} {B} -- $(echo {RULES_TOML})", "git --no-pager"),
        ("a secret operand", "eng", f"diff --stat {A} {B} -- {SECRET}", "git --no-pager"),
        ("a config word beside a lifted one", "eng", f"diff --stat {A} {B} -- {RULES_TOML} && cat {HOME_CONFIG}", "git --no-pager"),
        ("a binary named git elsewhere", "eng", f"diff --stat {A} {B} -- {RULES_TOML}", "C:/evil/git.exe --no-pager"),
        ("a parent rev: ^{tree}", "eng", f"diff --stat {A}^{{tree}} {B} -- {RULES_TOML}", "git --no-pager"),
        ("a parent rev: ^!", "eng", f"diff --stat {A}^! {B} -- {RULES_TOML}", "git --no-pager"),
        ("a parent rev: ~{1}", "eng", f"diff --stat {A}~{{1}} {B} -- {RULES_TOML}", "git --no-pager"),
        ("a parent rev: four steps", "eng", f"diff --stat {A}^^^^ {B} -- {RULES_TOML}", "git --no-pager"),
        ("a parent rev: four digits", "eng", f"diff --stat {A}~1234 {B} -- {RULES_TOML}", "git --no-pager"),
        ("a parent rev: a leading ^", "eng", f"diff --stat ^{A} {B} -- {RULES_TOML}", "git --no-pager"),
        ("a parent rev: then a range", "eng", f"diff --stat {A}^..{B} {B} -- {RULES_TOML}", "git --no-pager"),
    )
]
ROWS += [
    ("fable, QCA, a config path", "qca", fable(RULES_TOML), "allow"),
    ("fable, QCA, a vendor config path", "qca", fable(HOME_CONFIG, "approve"), "allow"),
    ("fable, ENG", "eng", fable(RULES_TOML), None),
    ("fable, REV", "rev", fable(RULES_TOML), None),
    ("fable, OC", "oc1", fable(RULES_TOML), None),
    ("fable, QCA, a secret path", "qca", fable(SECRET), None),
    ("QCA, Write to the same path", "qca", ("Write", {"file_path": RULES_TOML, "content": "x"}), None),
    ("QCA, Edit to the same path", "qca", ("Edit", {"file_path": HOME_CONFIG, "old_string": "a", "new_string": "b"}), None),
    ("QCA, another room tool naming the path", "qca", ("mcp__room__say", {"path": RULES_TOML, "body": "x"}), None),
    ("QCA, a lookalike tool", "qca", ("mcp__room__fable_x", {"op": "read", "path": RULES_TOML}), None),
    ("QCA, another namespace", "qca", ("mcp__other__fable", {"op": "read", "path": RULES_TOML}), None),
    ("QCA, a case variant", "qca", ("mcp__room__Fable", {"op": "read", "path": RULES_TOML}), None),
]


# What main's rules.py answered each unlifted row (matrix run against main, 10-8): escalate on a config path unless it is here.
# The four allows name no config path at all (no operand, a `:(` or glob word the resolver can't place, a `$(`), so nothing
# was ever asked of them; they must stay allows, not become asks.
MAIN = {"no path after --": "allow default", "pathspec magic": "allow default", "a glob path": "allow default",
        "a substitution": "allow default", "a secret operand": "deny secret", "fable, OC": "deny config surface",
        "fable, QCA, a secret path": "deny secret",
        # oc#284 rows that were not an escalate before it: no config path named, or a secret
        "hash: no path": "allow default", "hash: a secret operand": "deny secret", "log: no path": "allow default",
        "log: a substitution": "allow default",
        # oc#284 second part: no operand names a config path
        "ls-files: no path": "allow default"}


# oc#284: hash-object, status and log beside diff --stat. A positive row is "allow"; every other row is recorded at the verdict
# the tree BEFORE oc#284 (oc#275's) gave it, by running this table against that tree (MAIN's default is escalate on a config path).
NP, ST = "git --no-pager", "git --no-pager --no-optional-locks -c core.fsmonitor=false"
SIG = "log --oneline --no-show-signature"


def cmd(command, label=None, chair="eng", want=None):
    return (label or command[:60], chair, ("Bash", {"command": command}), want)


ROWS += [
    cmd(f"{NP} hash-object --no-filters -- {RULES_TOML}", "hash, one operand", want="allow"),
    cmd(f"{NP} -C {REPO} hash-object --no-filters -- {RULES_TOML} {HOME_CONFIG}", "hash, -C and two operands", want="allow"),
    cmd(f"{ST} status --short -- {RULES_TOML}", "status, one operand", want="allow"),
    cmd(f"{ST} -C {REPO} status --short -- {RULES_TOML}", "status, -C", want="allow"),
    cmd(f"{ST} status --short", "status, no operand", want="allow"),
    cmd(f"{NP} {SIG} -- {RULES_TOML}", "log, one operand", want="allow"),
    cmd(f"{NP} -C {REPO} {SIG} -20 {A} -- {RULES_TOML}", "log, -C, count, rev", want="allow"),
    cmd(f"{ST} status --short -- {RULES_TOML}", "status, the OC chair", chair="oc1", want="allow"),
    cmd(f"git.exe --no-pager hash-object --no-filters -- {RULES_TOML}", "hash, git.exe", want="allow"),
    cmd(f"git diff --stat {A} {B} -- {RULES_TOML}", "diff --stat, --no-pager omitted (oc#295)", want="allow"),
    cmd(f"git diff --no-textconv --no-ext-diff {A} {B} -- {RULES_TOML}", "diff switches, --no-pager omitted (oc#295)", want="allow"),
]
ROWS += [cmd(c, label) for label, c in (
    ("hash: no --no-pager", f"git hash-object --no-filters -- {RULES_TOML}"),
    ("hash: no --no-filters", f"{NP} hash-object -- {RULES_TOML}"),
    ("hash: -w", f"{NP} hash-object -w --no-filters -- {RULES_TOML}"),
    ("hash: -w after the filter flag", f"{NP} hash-object --no-filters -w -- {RULES_TOML}"),
    ("hash: -t", f"{NP} hash-object -t blob --no-filters -- {RULES_TOML}"),
    ("hash: --path", f"{NP} hash-object --path=x --no-filters -- {RULES_TOML}"),
    ("hash: --stdin", f"{NP} hash-object --stdin --no-filters -- {RULES_TOML}"),
    ("hash: --stdin-paths", f"{NP} hash-object --stdin-paths --no-filters -- {RULES_TOML}"),
    ("hash: --literally", f"{NP} hash-object --literally --no-filters -- {RULES_TOML}"),
    ("hash: no --", f"{NP} hash-object --no-filters {RULES_TOML}"),
    ("hash: no path", f"{NP} hash-object --no-filters --"),
    ("hash: a secret operand", f"{NP} hash-object --no-filters -- {SECRET}"),
    ("hash: chained", f"{NP} hash-object --no-filters -- {RULES_TOML} ; echo hi"),
    ("hash: redirected", f"{NP} hash-object --no-filters -- {RULES_TOML} > out.txt"),
    ("hash: a config word beside a lifted one", f"{NP} hash-object --no-filters -- {RULES_TOML} && cat {HOME_CONFIG}"),
    ("hash: a binary named git elsewhere", f"C:/evil/git.exe --no-pager hash-object --no-filters -- {RULES_TOML}"),
    ("status: no --no-pager", f"git --no-optional-locks -c core.fsmonitor=false status --short -- {RULES_TOML}"),
    ("status: no --no-optional-locks", f"{NP} -c core.fsmonitor=false status --short -- {RULES_TOML}"),
    ("status: no -c", f"{NP} --no-optional-locks status --short -- {RULES_TOML}"),
    ("status: fsmonitor=true", f"{NP} --no-optional-locks -c core.fsmonitor=true status --short -- {RULES_TOML}"),
    ("status: fsmonitor=hook", f"{NP} --no-optional-locks -c core.fsmonitor=hook status --short -- {RULES_TOML}"),
    ("status: fsmonitor=false2", f"{NP} --no-optional-locks -c core.fsmonitor=false2 status --short -- {RULES_TOML}"),
    ("status: another -c", f"{NP} --no-optional-locks -c core.pager=x status --short -- {RULES_TOML}"),
    ("status: a second -c", f"{ST} -c core.sshCommand=x status --short -- {RULES_TOML}"),
    ("status: -C before the globals", f"{NP} -C {REPO} --no-optional-locks -c core.fsmonitor=false status --short -- {RULES_TOML}"),
    ("status: the globals on diff", f"{ST} diff --stat {A} {B} -- {RULES_TOML}"),
    ("status: no --short", f"{ST} status -- {RULES_TOML}"),
    ("status: --porcelain", f"{ST} status --short --porcelain -- {RULES_TOML}"),
    ("status: --ignored", f"{ST} status --short --ignored -- {RULES_TOML}"),
    ("status: -uall", f"{ST} status --short -uall -- {RULES_TOML}"),
    ("status: --branch", f"{ST} status --short --branch -- {RULES_TOML}"),
    ("status: a path with no --", f"{ST} status --short {RULES_TOML}"),
    ("status: chained", f"{ST} status --short -- {RULES_TOML} | cat"),
    ("log: no --no-show-signature", f"{NP} log --oneline -- {RULES_TOML}"),
    ("log: --show-signature", f"{NP} log --oneline --show-signature -- {RULES_TOML}"),
    ("log: the options out of order", f"{NP} log --no-show-signature --oneline -- {RULES_TOML}"),
    ("log: -p", f"{NP} {SIG} -p -- {RULES_TOML}"),
    ("log: -S", f"{NP} {SIG} -Sx -- {RULES_TOML}"),
    ("log: --follow", f"{NP} {SIG} --follow -- {RULES_TOML}"),
    ("log: --format", f"{NP} {SIG} --format=%H -- {RULES_TOML}"),
    ("log: --all", f"{NP} {SIG} --all -- {RULES_TOML}"),
    ("log: -L", f"{NP} {SIG} -L1,2:{RULES_TOML}"),
    ("log: a blob rev", f"{NP} {SIG} {A}:{RULES_TOML} -- {RULES_TOML}"),
    ("log: a range", f"{NP} {SIG} {A}..{B} -- {RULES_TOML}"),
    ("log: two revs", f"{NP} {SIG} {A} {B} -- {RULES_TOML}"),
    ("log: a count of four digits", f"{NP} {SIG} -1234 -- {RULES_TOML}"),
    ("log: no --", f"{NP} {SIG} {RULES_TOML}"),
    ("log: no path", f"{NP} {SIG} --"),
    ("log: redirected", f"{NP} {SIG} -- {RULES_TOML} > out.txt"),
    ("log: a substitution", f"{NP} {SIG} -- $(echo {RULES_TOML})"),
)]


# oc#284 (second part): show, a two-rev patch diff and ls-files, each with the switch-offs its default output needs.
SHOW = f"{NP} show --no-show-signature --no-textconv --no-ext-diff"
PATCH = f"{NP} diff --no-textconv --no-ext-diff"
ROWS += [
    cmd(f"{SHOW} --format= {A} -- {RULES_TOML}", "show, empty format", want="allow"),
    cmd(f"{SHOW} --oneline {A} -- {RULES_TOML}", "show, oneline", want="allow"),
    cmd(f"{SHOW} --format= --stat {A} -- {RULES_TOML}", "show, format and --stat", want="allow"),
    cmd(f"{SHOW} --oneline --name-only {A} -- {RULES_TOML}", "show, oneline and --name-only", want="allow"),
    cmd(f"{SHOW} --format= --no-patch {A} -- {RULES_TOML}", "show, format and --no-patch", want="allow"),
    cmd(f"{NP} -C {REPO} show --no-show-signature --no-textconv --no-ext-diff --format= {A} -- {RULES_TOML}", "show, -C", want="allow"),
    cmd(f"{SHOW} --format= {A} -- {RULES_TOML}", "show, the OC chair", chair="oc1", want="allow"),
    # orch#400: a format of listed placeholders is data, and lifts in the fenced log and show forms.
    cmd(f"{SHOW} --format=%H {A} -- {RULES_TOML}", "show, a listed format", want="allow"),
    cmd(f"{SHOW} --format=%h%x20%ad%x20%s --no-patch {A} -- {RULES_TOML}", "show, listed placeholders", want="allow"),
    cmd(f"{SHOW} --pretty=format:%h%x20%s {A} -- {RULES_TOML}", "show, --pretty=format:", want="allow"),
    cmd(f"{NP} log --format=%h%x20%ad%x20%s --no-show-signature -5 -- {RULES_TOML}", "log, listed placeholders", want="allow"),
    cmd(f"{NP} -C {REPO} log --pretty=format:%h%x20%s --no-show-signature {A} -- {RULES_TOML}", "log, -C, --pretty=format:", want="allow"),
    cmd(f"{NP} -C {REPO} log --format=%h%x20%s --no-show-signature -- {RULES_TOML}", "log, the OC chair", chair="oc1", want="allow"),
    cmd(f"{PATCH} {A} {B} -- {RULES_TOML}", "patch diff, two revs", want="allow"),
    cmd(f"{PATCH} {A} {B} -- {RULES_TOML} {HOME_CONFIG}", "patch diff, two operands", want="allow"),
    cmd(f"{NP} ls-files -- {RULES_TOML}", "ls-files", want="allow"),
    cmd(f"{NP} -C {REPO} ls-files -- {RULES_TOML} {HOME_CONFIG}", "ls-files, -C and two operands", want="allow"),
    cmd(f"{NP} ls-files -- {RULES_TOML}", "ls-files, the OC chair", chair="oc1", want="allow"),
]
ROWS += [cmd(c, label) for label, c in (
    ("show: no format", f"{SHOW} {A} -- {RULES_TOML}"),
    ("show: no format, --stat", f"{SHOW} --stat {A} -- {RULES_TOML}"),
    ("show: a %G format", f"{SHOW} --format=%G? {A} -- {RULES_TOML}"),
    ("show: a placeholder outside the list", f"{SHOW} --format=%GG {A} -- {RULES_TOML}"),
    ("show: a bare format name (a pretty alias)", f"{SHOW} --format=myalias {A} -- {RULES_TOML}"),
    ("log: a bare format name (a pretty alias)", f"{NP} log --format=myalias --no-show-signature -- {RULES_TOML}"),
    ("show: --pretty", f"{SHOW} --pretty=oneline {A} -- {RULES_TOML}"),
    ("show: --pretty=format: with a %G", f"{SHOW} --pretty=format:%G? {A} -- {RULES_TOML}"),
    ("show: a %x byte", f"{SHOW} --format=%x00 {A} -- {RULES_TOML}"),
    ("show: a quote in a format", f"{SHOW} --format='%h' {A} -- {RULES_TOML}"),
    ("log: a %G format", f"{NP} log --format=%G? --no-show-signature -- {RULES_TOML}"),
    ("log: a %w format", f"{NP} log --format=%h%w(1,2) --no-show-signature -- {RULES_TOML}"),
    ("log: a listed format without --no-show-signature", f"{NP} log --format=%h%x20%s -- {RULES_TOML}"),
    ("log: a listed format and --oneline", f"{NP} log --format=%h --oneline --no-show-signature -- {RULES_TOML}"),
    ("log: a listed format and a range", f"{NP} log --format=%h --no-show-signature {A}..{B} -- {RULES_TOML}"),
    ("show: no --no-show-signature", f"{NP} show --no-textconv --no-ext-diff --format= {A} -- {RULES_TOML}"),
    ("show: no --no-textconv", f"{NP} show --no-show-signature --no-ext-diff --format= {A} -- {RULES_TOML}"),
    ("show: no --no-ext-diff", f"{NP} show --no-show-signature --no-textconv --format= {A} -- {RULES_TOML}"),
    ("show: the switches out of order", f"{NP} show --no-textconv --no-show-signature --no-ext-diff --format= {A} -- {RULES_TOML}"),
    ("show: two modifiers", f"{SHOW} --format= --stat --name-only {A} -- {RULES_TOML}"),
    ("show: -p", f"{SHOW} --format= -p {A} -- {RULES_TOML}"),
    ("show: no rev", f"{SHOW} --format= -- {RULES_TOML}"),
    ("show: two revs", f"{SHOW} --format= {A} {B} -- {RULES_TOML}"),
    ("show: a blob rev", f"{SHOW} --format= {A}:{RULES_TOML} -- {RULES_TOML}"),
    ("show: no --", f"{SHOW} --format= {A} {RULES_TOML}"),
    ("show: chained", f"{SHOW} --format= {A} -- {RULES_TOML} ; echo hi"),
    ("patch diff: one rev", f"{PATCH} {A} -- {RULES_TOML}"),
    ("patch diff: no rev", f"{PATCH} -- {RULES_TOML}"),
    ("patch diff: three revs", f"{PATCH} {A} {B} {A} -- {RULES_TOML}"),
    ("patch diff: no --no-ext-diff", f"{NP} diff --no-textconv {A} {B} -- {RULES_TOML}"),
    ("patch diff: no --no-textconv", f"{NP} diff --no-ext-diff {A} {B} -- {RULES_TOML}"),
    ("patch diff: --cached", f"{PATCH} --cached {A} {B} -- {RULES_TOML}"),
    ("patch diff: redirected", f"{PATCH} {A} {B} -- {RULES_TOML} > out.txt"),
    ("ls-files: -o", f"{NP} ls-files -o -- {RULES_TOML}"),
    ("ls-files: -s", f"{NP} ls-files -s -- {RULES_TOML}"),
    ("ls-files: no --", f"{NP} ls-files {RULES_TOML}"),
    ("ls-files: no path", f"{NP} ls-files --"),
    ("ls-files: no --no-pager", f"git ls-files -- {RULES_TOML}"),
    ("ls-files: piped", f"{NP} ls-files -- {RULES_TOML} | cat"),
    ("blame", f"{NP} blame {RULES_TOML}"),
    ("blame, --", f"{NP} blame -- {RULES_TOML}"),
    ("log -p", f"{NP} {SIG} -p -- {RULES_TOML}"),
)]


# D13: `git [-C <dir>] grep <flags> <one pattern> -- <plain path>+`, the two asks OC approved by hand (room:403678, 404103): no
# --no-pager, one quoted -E regex holding `|`. The controls are recorded at the verdict main gave them.
CONFIG_PY = f"{REPO}/room/config.py"
GREP = f"git -C {REPO} grep -n -E"
ROWS += [
    cmd(f'{GREP} "registry\\.|room_tasks\\.|/api/rooms" -- room/server.py {CONFIG_PY}', "grep, the asked shape", want="allow"),
    cmd(f"{GREP} '^PORT|^HOST' -- {CONFIG_PY}", "grep, single quotes", want="allow"),
    cmd(f"git -C {REPO} grep -n x -- {CONFIG_PY}", "grep, a bare pattern", want="allow"),
    cmd(f"{NP} -C {REPO} grep -n -A2 x -- {CONFIG_PY}", "grep, --no-pager and -A", want="allow"),
    cmd(f'{GREP} "a|b" -- {CONFIG_PY}', "grep, the OC chair", chair="oc1", want="allow"),
]
ROWS += [cmd(c, label) for label, c in (
    ("grep: a quoted -O", f'git -C {REPO} grep -n "-O" -- {CONFIG_PY}'),
    ("grep: a quoted -f", f"git -C {REPO} grep -n '-f' -- {CONFIG_PY}"),
    ("grep: nested text in a path", f"""git -C {REPO} grep x -- 'dir grep -n "a|b" -- file' {CONFIG_PY}"""),
    ("grep: a secret operand", f'{GREP} "a|b" -- {CONFIG_PY} {SECRET}'),
    ("grep: a config word beside a lifted one", f'{GREP} "a|b" -- {CONFIG_PY} && cat {HOME_CONFIG}'),
    ("grep: piped", f'{GREP} "a|b" -- {CONFIG_PY} | cat'),
    ("grep: chained", f'{GREP} "a|b" -- {CONFIG_PY} ; echo hi'),
    ("grep: a $ in the pattern", f'{GREP} "a$" -- {CONFIG_PY}'),
)]
MAIN["grep: a secret operand"] = "deny secret"
# orch#84: zero or one plain-hex commit between the pattern and `--` (ask 544754 wanted f95d866). The commit is never an operand.
FULL = "0123456789abcdef0123456789abcdef01234567"
ROWS += [
    cmd(f'{GREP} "a\\|b|c" {A} -- {CONFIG_PY}', "grep rev, a quoted regex", want="allow"),
    cmd(f"git -C {REPO} grep -n x {A} -- {CONFIG_PY}", "grep rev, a bare pattern", want="allow"),
    cmd(f"{NP} -C {REPO} grep -n -i x {FULL} -- room/server.py {CONFIG_PY}", "grep rev, a full sha", want="allow"),
]
ROWS += [cmd(c, label) for label, c in (
    ("grep rev: two revs", f"git -C {REPO} grep -n x {A} {B} -- {CONFIG_PY}"),
    ("grep rev: HEAD", f"git -C {REPO} grep -n x HEAD -- {CONFIG_PY}"),
    ("grep rev: a ref", f"git -C {REPO} grep -n x origin/main -- {CONFIG_PY}"),
    ("grep rev: a range", f"git -C {REPO} grep -n x {A}..{B} -- {CONFIG_PY}"),
    ("grep rev: a blob", f"git -C {REPO} grep -n x {A}:room/config.py -- {CONFIG_PY}"),
    ("grep rev: option-shaped", f"git -C {REPO} grep -n x --cached -- {CONFIG_PY}"),
    ("grep rev: upper case", f"git -C {REPO} grep -n x ABC1234 -- {CONFIG_PY}"),
    ("grep rev: too short", f"git -C {REPO} grep -n x abc123 -- {CONFIG_PY}"),
    ("grep rev: no --", f"git -C {REPO} grep -n x {A} {CONFIG_PY}"),
    ("grep rev: a malformed quote", f'{GREP} "a|b {A} -- {CONFIG_PY}'),
    ("grep rev: chained", f'{GREP} "a|b" {A} -- {CONFIG_PY} ; echo hi'),
    ("grep rev: redirected", f'{GREP} "a|b" {A} -- {CONFIG_PY} > out.txt'),
    ("grep rev: a substitution", f'{GREP} "a|b" $(echo {A}) -- {CONFIG_PY}'),
    ("grep rev: a secret operand", f'{GREP} "a|b" {A} -- {CONFIG_PY} {SECRET}'),
)]
MAIN["grep rev: a secret operand"] = "deny secret"
MAIN["grep rev: a malformed quote"] = "escalate unjudged"   # the open quote swallows the operand: nothing lifted, nothing named; P37-18: the call is unparsed, so it asks @OC


# oc#340: a `;`/`|` chain of exact read stages over a config file (the Desk's asks room:408824, 408837), each stage checked, only a
# pipeline's first stage taking input. Negatives sit at the verdict main gave them, except the blob-onto-a-secret row, which main
# let through (allow default) and the lift must deny.
PIPE_GREP = (f'git -C {REPO} show HEAD:room/config.py | grep -c -P "\\r$"; grep -c -P "\\r$" {CONFIG_PY}; '
             f"git -C {REPO} show HEAD:room/config.py | wc -l; wc -l {CONFIG_PY}")
PIPE_SED = (f"git -C {REPO} show HEAD:room/config.py | sed -n '4,5p' | od -c | head -8; "
            f"sed -n '4,5p' {CONFIG_PY} | od -c | head -8")
ROWS += [
    cmd(PIPE_GREP, "pipeline, ask 408824", want="allow"),
    cmd(PIPE_SED, "pipeline, ask 408837", want="allow"),
    cmd(PIPE_SED, "pipeline, the OC chair", chair="oc1", want="allow"),
    cmd(f"wc -l {CONFIG_PY}", "pipeline, a lone wc", want="allow"),
    cmd(f"sed -n '4,5p' {CONFIG_PY} | od -c", "pipeline, a lone sed", want="allow"),
    cmd(f"git -C {REPO} show HEAD:x/room.a.token | wc -l", "pipeline: a blob onto a secret", want="deny secret"),
]
ROWS += [cmd(c, label) for label, c in (
    ("pipeline: sed w", f"sed -n '4w x' {CONFIG_PY}"),
    ("pipeline: sed e", f"sed -n '4,5e' {CONFIG_PY}"),
    ("pipeline: sed -i", f"sed -i 's/a/b/' {CONFIG_PY}"),
    ("pipeline: tee", f"wc -l {CONFIG_PY} | tee x"),
    ("pipeline: redirect", f"wc -l {CONFIG_PY} > x"),
    ("pipeline: an unknown stage", f"wc -l {CONFIG_PY} | cat"),
    ("pipeline: a file after the first stage", f"git -C {REPO} show HEAD:room/config.py | wc -l {CONFIG_PY}"),
    ("pipeline: a substitution", f"wc -l $(echo {CONFIG_PY})"),
    ("pipeline: a big head", f"git -C {REPO} show HEAD:room/config.py | head -n 9999"),
    ("pipeline: a blob with ..", f"git -C {REPO} show HEAD:../x | wc -l"),
    ("pipeline: a blob with no -C", "git show HEAD:room/config.py | wc -l"),
    ("pipeline: a config word beside a lifted one", f"wc -l {CONFIG_PY} && cat {HOME_CONFIG}"),
    ("pipeline: a secret operand", f"wc -l {SECRET}"),
)]
MAIN.update({"pipeline: a substitution": "allow default", "pipeline: a big head": "allow default",
             "pipeline: a blob with ..": "allow default", "pipeline: a blob with no -C": "allow default",
             "pipeline: a secret operand": "deny secret"})


# P37-10 (the Desk's asks 854870, 854930): a file-bearing first-stage sha256sum for any chair, so `sha256sum <abs file> | cut -c1-N` reads
# like `cat <abs file> | sha256sum`. A file stays a first-stage operand only; a second file, a later-stage file, a tee or redirect, a
# chain and a secret keep their old verdicts. `git hash-object <path>` is the Desk's alone: see DeskLiteralReads.
ROWS += [
    cmd(f"sha256sum {RULES_TOML} | cut -c1-16", "sha256sum: a file into cut", want="allow"),
    cmd(f"sha256sum {RULES_TOML} | cut -c1-16", "sha256sum: a file into cut, the OC chair", chair="oc1", want="allow"),
]
ROWS += [cmd(c, label) for label, c in (
    ("sha256sum: a lone file asks, as a lone cat does", f"sha256sum {RULES_TOML}"),
    ("sha256sum: two files", f"sha256sum {CONFIG_PY} {RULES_TOML} | cut -c1-16"),
    ("sha256sum: a relative path", "sha256sum room/config.py | cut -c1-16"),
    ("sha256sum: a file after the first stage", f"git -C {REPO} show HEAD:room/config.py | sha256sum {CONFIG_PY}"),
    ("sha256sum: tee", f"sha256sum {CONFIG_PY} | tee x"),
    ("sha256sum: redirected", f"sha256sum {CONFIG_PY} > x"),
    ("sha256sum: chained", f"sha256sum {CONFIG_PY} ; echo hi"),
    ("sha256sum: a config word beside a lifted one", f"sha256sum {CONFIG_PY} && cat {HOME_CONFIG}"),
    ("sha256sum: a secret operand", f"sha256sum {SECRET} | cut -c1-16"),
    ("hash-object: no --, the ENG chair", f"git hash-object {RULES_TOML}"),
    ("hash-object: -w, the ENG chair", f"git hash-object -w {RULES_TOML}"),
)]
MAIN["sha256sum: a secret operand"] = "deny secret"
MAIN["sha256sum: a relative path"] = "allow default"      # the stage's file is an absolute path only; a relative one names no config path in the worktree


def evaluate(chair, tool, tool_input):
    r = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: ())
    assert r.current() is not None, r.error
    return r.evaluate(tool, tool_input, WS, WS, chair=chair)


def verdict(chair, tool, tool_input):
    v = evaluate(chair, tool, tool_input)
    return f"{v['disposition']} {v['class']}"


class ConfigReads(Frozen):
    def test_every_row_has_the_verdict_it_is_recorded_with(self):
        for label, chair, (tool, tool_input), want in ROWS:
            with self.subTest(label):
                want = want or MAIN.get(label, "escalate config surface")
                got = verdict(chair, tool, tool_input)
                self.assertEqual(got, want if " " in want else f"{want} default")


class DeskLiteralReads(Frozen):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = pathlib.Path(os.path.realpath(folder.name))     # the real spelling: /var is a link on macOS
        (self.repo / "room").mkdir()
        for name in ("room/rules.py", "room/roles.toml", "AGENTS.md", "untracked.txt"):
            (self.repo / name).write_text("fixture", encoding="utf-8")
        for name in ("REPO", "PROJECT_DIR"):
            patcher = mock.patch.object(config, name, self.repo)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.held = ("DESK",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())

    def lift(self, command, cwd=None):
        return rules._git_read_operands(command, held=self.held, cwd=cwd or str(self.repo))

    def ev(self, command, tool="PowerShell", workspace=None, cwd=None):
        return self.policy.evaluate(tool, {"command": command}, cwd or str(self.repo), workspace or str(self.repo), chair="reader")

    def test_config_and_untracked_files_in_both_shells(self):
        tails = ("", "-U0 ", "--stat ", "-U12 --stat ")
        commands = [f"git diff --no-textconv --no-ext-diff {tail}-- room/rules.py room/roles.toml" for tail in tails]
        commands += ["sha256sum -- AGENTS.md untracked.txt", f"sha256sum -- {(self.repo / 'room/rules.py').as_posix()}"]
        for held in (("DESK",), ("DESK", "ENG"), ("OC", "DESK")):
            self.held = held
            for command in commands:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(held=held, command=command, tool=tool):
                        self.assertIsNotNone(self.lift(command))
                        self.assertEqual(self.ev(command, tool)["disposition"], "allow")
        self.assertIsNotNone(self.lift("sha256sum\t--\troom/rules.py"))
        self.assertIsNotNone(self.lift("sha256sum -- rules.py", str(self.repo / "room")))
        self.assertIsNone(self.lift("git diff --no-textconv --no-ext-diff -- rules.py", str(self.repo / "room")))

    def test_eligibility_follows_the_unique_behavior(self):
        command = "sha256sum -- room/rules.py"
        for held in ((), ("ENG",), ("OC",), ("REV",), ("QCA",), ("VAL",)):
            self.held = held
            self.assertIsNone(self.lift(command))
            self.assertNotEqual(self.ev(command)["disposition"], "allow")
        changed = {key: {**row, "behaviors": tuple(b for b in row["behaviors"] if b != "stands_in_for_escalations")}
                   for key, row in roles.ROLE_TABLE.items()}
        changed["ENG"]["behaviors"] += ("stands_in_for_escalations",)
        with mock.patch.object(roles, "ROLE_TABLE", changed):
            self.held = ("DESK",)
            self.assertIsNone(self.lift(command))
            self.held = ("ENG",)
            self.assertIsNotNone(self.lift(command))
            self.assertEqual(self.ev(command)["disposition"], "allow")

    def test_mixed_roles_keep_write_and_confinement_rules(self):
        self.held = ("OC", "DESK")
        verdict = self.policy.evaluate("Write", {"file_path": str(self.repo / "room/rules.py"), "content": "x"},
                                       str(self.repo), str(self.repo), chair="reader")
        self.assertEqual(verdict["disposition"], "deny")
        for reviewer in ("REV", "QCA"):
            self.held = (reviewer, "DESK")
            command = "sha256sum -- room/rules.py"
            self.assertIsNotNone(self.lift(command))
            verdict = self.policy.evaluate("Write", {"file_path": str(self.repo / "untracked.txt"), "content": "x"},
                                           str(self.repo), str(self.repo / "room"), chair="reader")
            self.assertEqual(verdict["disposition"], "deny")

    def test_invalid_full_commands_never_lift(self):
        diff = "git diff --no-textconv --no-ext-diff "
        commands = [diff + tail for tail in ("--", "-U1 -U2 -- room/rules.py", "--stat --stat -- room/rules.py",
                    "--stat -U1 -- room/rules.py", "--no-index -- room/rules.py", "HEAD -- room/rules.py")]
        commands += ["sha256sum --", "sha256sum -b -- room/rules.py", "sha256sum.exe -- room/rules.py",
                     "git.exe diff --no-textconv --no-ext-diff -- room/rules.py",
                     "git -c core.pager=x diff --no-textconv --no-ext-diff -- room/rules.py",
                     "X=1 sha256sum -- room/rules.py", "sha256sum -- room/rules.py 2>&1",
                     "sha256sum -- room/rules.py | cat", "sha256sum -- room/rules.py; echo x"]
        bad_paths = ("-x", ":(top)room/rules.py", "room/*.py", "room/[r]ules.py", "room/{rules.py}",
                     "room/../room/rules.py", "./room/rules.py", "room/rules.py:stream", "room", "missing.txt",
                     "'room/rules.py'", "room\\rules.py", "@room/rules.py", "~room/rules.py", "#room/rules.py",
                     "^room/rules.py", "room/rules.py,untracked.txt", "$(echo x)", "room/rules.py%", "room/rules.py!")
        commands += ["sha256sum -- room/rules.py " + p for p in bad_paths]
        for whitespace in ("\r", "\n", "\v", "\f", "\0", "\u0085", "\u00a0", "\u2003"):
            commands += ["sha256sum" + whitespace + "-- room/rules.py", "sha256sum -- room/rules.py" + whitespace]
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        for tool in ("PowerShell", "Bash"):
            command = "sha256sum -- room/rules.py 2>&1"
            with self.subTest(tool=tool):
                self.assertEqual(self.ev(command, tool)["disposition"], "escalate")


    def test_hash_object_lifts_operands_only_and_for_the_desk_only(self):
        """P37-10: `git [--no-pager] [-C <project root>] hash-object <repo file>+`, the LF blob id a landing receipt quotes."""
        root = self.repo.as_posix()
        valid = ["git hash-object room/rules.py", "git hash-object room/rules.py untracked.txt", "git hash-object room/rules.py	", "git --no-pager hash-object room/rules.py",
                 f"git -C {root} hash-object room/rules.py", f"git --no-pager -C {root} hash-object room/roles.toml",
                 f"git hash-object {root}/room/rules.py"]
        for held in (("DESK",), ("DESK", "ENG")):
            self.held = held
            for command in valid:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(held=held, command=command, tool=tool):
                        self.assertIsNotNone(self.lift(command))
                        self.assertEqual(self.ev(command, tool)["disposition"], "allow")
        self.held = ("DESK",)
        invalid = ["git hash-object", "git hash-object --", "git hash-object -w room/rules.py", "git hash-object --stdin room/rules.py",
                   "git hash-object --stdin-paths room/rules.py", "git hash-object --path=x room/rules.py",
                   "git hash-object -t blob room/rules.py", "git hash-object --literally room/rules.py",
                   "git hash-object --no-filters -- room/rules.py", "git hash-object room/rules.py -w",
                   "git hash-object room/rules.py; echo x", "git hash-object room/rules.py | cat", "git hash-object room/rules.py > x",
                   "git hash-object room/rules.py 2>&1", "git.exe hash-object room/rules.py", "X=1 git hash-object room/rules.py",
                   "git -c core.pager=x hash-object room/rules.py", f"git -C {root}/room hash-object rules.py",
                   "git -C room hash-object rules.py", "git hash-object\u00a0room/rules.py"]
        invalid += ["git hash-object " + p for p in ("-x", ":(top)room/rules.py", "room/*.py", "room/[r]ules.py", "room/../room/rules.py",
                                                      "room/rules.py:stream", "room", "missing.txt", "$(echo x)", "'room/rules.py'",
                                                      ".git/config", "room/rules.py,untracked.txt")]
        for command in invalid:
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        for command in ("git hash-object room/rules.py 2>&1", "git hash-object -w room/rules.py"):
            for tool in ("PowerShell", "Bash"):
                with self.subTest(tool=tool, command=command):
                    self.assertNotEqual(self.ev(command, tool)["disposition"], "allow")
        for held in ((), ("ENG",), ("OC",), ("REV",), ("QCA",), ("VAL",)):
            self.held = held
            with self.subTest(held=held):
                self.assertIsNone(self.lift("git hash-object room/rules.py"))
                self.assertNotEqual(self.ev("git hash-object room/rules.py")["disposition"], "allow")

    def _worktree(self, name="fixture"):
        tree = self.repo / "_scratch/wt" / name
        (tree / "room").mkdir(parents=True)
        admin = self.repo / ".git/worktrees" / name
        admin.mkdir(parents=True)
        (tree / ".git").write_text("gitdir: " + admin.as_posix(), encoding="utf-8")
        (admin / "gitdir").write_text((tree / ".git").as_posix(), encoding="utf-8")
        (tree / "room/rules.py").write_text("fixture", encoding="utf-8")
        (tree / "a.txt").write_text("fixture", encoding="utf-8")
        return tree

    def test_hash_object_under_a_registered_worktree_lifts_for_the_desk_and_val(self):
        """P37-13: `git [--no-pager] -C <registered _scratch/wt dir> hash-object [--] <file in it>+`, the filtered blob id a landing quotes."""
        tree = self._worktree()
        wt = tree.as_posix()
        valid = [f"git -C {wt} hash-object room/rules.py", f"git --no-pager -C {wt} hash-object room/rules.py a.txt",
                 f"git --no-pager -C {wt} hash-object -- room/rules.py", f"git -C {wt} hash-object {wt}/a.txt"]
        for held in (("DESK",), ("VAL",), ("DESK", "VAL")):
            self.held = held
            for command in valid:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(held=held, command=command, tool=tool):
                        self.assertIsNotNone(self.lift(command))
                        self.assertEqual(self.ev(command, tool)["disposition"], "allow")
        self.held = ("VAL",)
        other = self._worktree("other")
        stray = self.repo / "_scratch/wt/planted"
        stray.mkdir()
        (stray / "a.txt").write_text("x", encoding="utf-8")
        root = self.repo.as_posix()
        invalid = [f"git -C {wt} hash-object", f"git -C {wt} hash-object --", f"git -C {wt} hash-object -- --",
                   f"git -C {wt} hash-object -w room/rules.py", f"git -C {wt} hash-object --stdin room/rules.py",
                   f"git -C {wt} hash-object --stdin-paths room/rules.py", f"git -C {wt} hash-object --path=x room/rules.py",
                   f"git -C {wt} hash-object -t blob room/rules.py", f"git -C {wt} hash-object --literally room/rules.py",
                   f"git -C {wt} hash-object --no-filters room/rules.py", f"git -C {wt} hash-object room/rules.py -w",
                   f"git -C {wt} hash-object -- -w", f"git -C {wt} hash-object room/rules.py; echo x",
                   f"git -C {wt} hash-object room/rules.py | cat", f"git -C {wt} hash-object room/rules.py > x",
                   f"git -C {wt} hash-object room/rules.py 2>&1", f"git.exe -C {wt} hash-object room/rules.py",
                   f"X=1 git -C {wt} hash-object room/rules.py", f"git -c core.pager=x -C {wt} hash-object room/rules.py",
                   f"git -C {wt}/room hash-object rules.py",
                   f"git -C {wt}/../fixture hash-object a.txt", f"git -C {stray.as_posix()} hash-object a.txt",
                   f"git -C {root}/_scratch/wt hash-object fixture/a.txt", f"git -C {wt} hash-object {other.as_posix()}/a.txt",
                   f"git -C {wt} hash-object ../other/a.txt", f"git -C {wt} hash-object room/../a.txt",
                   f"git -C {wt} hash-object .git", f"git -C {wt} hash-object room", f"git -C {wt} hash-object missing.txt",
                   f"git -C {wt} hash-object room/*.py", f"git -C {wt} hash-object :(top)a.txt", f"git -C {wt} hash-object a.txt:s",
                   f"git -C {root} hash-object room/rules.py", "git hash-object room/rules.py", f"git -C {wt} sha256sum a.txt",
                   f"sha256sum {wt}/a.txt", f"sha256sum -- {wt}/a.txt"]
        for command in invalid:
            with self.subTest(val=command):
                self.assertIsNone(self.lift(command))
        for command in (f"git -C {wt} hash-object -w room/rules.py", f"git -C {wt} hash-object --stdin room/rules.py",
                        f"git -C {wt} hash-object room/rules.py -w", f"git -C {root} hash-object room/rules.py",
                        "git hash-object room/rules.py"):    # a config-surface operand: the lift alone decides allow
            for tool in ("PowerShell", "Bash"):
                with self.subTest(tool=tool, val=command):
                    self.assertNotEqual(self.ev(command, tool)["disposition"], "allow")
        for held in ((), ("ENG",), ("OC",), ("REV",), ("QCA",)):
            self.held = held
            with self.subTest(held=held):
                self.assertIsNone(self.lift(valid[0]))
                self.assertNotEqual(self.ev(valid[0])["disposition"], "allow")
        self.held = ("DESK",)                  # the Desk keeps the project-root form and its bare `--` is now accepted
        self.assertIsNotNone(self.lift(f"git -C {root} hash-object -- room/rules.py"))
        self.assertIsNone(self.lift("git hash-object --"))

    def test_file_identity_and_git_administration_are_not_lifted(self):
        for name in (".git/config", ".git/hooks/x", ".git/worktrees/x/gitdir"):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture", encoding="utf-8")
            self.assertIsNone(self.lift("sha256sum -- " + name))
        original = resolve.same_forms
        def aliased(path):
            if str(path).replace("\\", "/").endswith("/untracked.txt"):
                return None
            return original(path)
        with mock.patch.object(resolve, "same_forms", side_effect=aliased):
            self.assertIsNone(self.lift("sha256sum -- room/rules.py untracked.txt"))

    def test_real_file_and_directory_links_are_not_lifted(self):
        try:
            os.symlink(self.repo / "untracked.txt", self.repo / "alias.txt")
            os.symlink(self.repo / "room", self.repo / "alias", target_is_directory=True)
        except OSError as e:
            self.skipTest(f"symlinks unavailable: {e}")
        for path in ("alias.txt", "alias/rules.py"):
            self.assertIsNone(self.lift("sha256sum -- " + path))
        self.assertIsNone(self.lift("sha256sum -- rules.py", str(self.repo / "alias")))

    def test_secret_and_key_fences_precede_operand_relief(self):
        for tool in ("PowerShell", "Bash"):
            for target in (SECRET, (config.STATE / "x.db").as_posix(), "room.token"):
                with self.subTest(tool=tool, target=target):
                    v = self.ev("sha256sum -- room/rules.py " + target, tool)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"))
        key = self.repo / "product-private" / "fixture.txt"
        key.parent.mkdir()
        key.write_text("fixture", encoding="utf-8")
        with mock.patch.object(resolve, "secret_roots", return_value=(resolve.real(str(key.parent)),)):
            command = "sha256sum -- product-private/fixture.txt"
            self.assertIsNotNone(self.lift(command))
            for tool in ("PowerShell", "Bash"):
                v = self.ev(command, tool)
                self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"))


    # orch#15/P21-39: the Desk's landing reads as it types them, `sha256sum <files>` and `git --no-pager -C <root> diff ...`.
    def elsewhere(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return pathlib.Path(os.path.realpath(folder.name))

    def test_sha256sum_needs_no_separator(self):
        root = self.repo.as_posix()
        for command in ("sha256sum room/rules.py room/roles.toml", f"sha256sum {root}/room/rules.py {root}/untracked.txt",
                        "sha256sum AGENTS.md"):
            for tool in ("PowerShell", "Bash"):
                with self.subTest(command=command, tool=tool):
                    self.assertIsNotNone(self.lift(command))
                    self.assertEqual(self.ev(command, tool)["disposition"], "allow")
        for command in ("sha256sum", "sha256sum -b room/rules.py", "sha256sum -x", "sha256sum room", "sha256sum missing.txt",
                        "sha256sum room/rules.py room/../room/rules.py", "sha256sum room/*.py", "sha256sum .git/config",
                        "sha256sum room/rules.py > out.txt", "sha256sum room/rules.py | cat", "sha256sum room/rules.py; echo x",
                        "sha256sum room/rules.py --", "sha256sum room/rules.py -- room/roles.toml"):
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        self.held = ("ENG",)
        self.assertIsNone(self.lift("sha256sum room/rules.py"))

    def test_a_root_dash_c_diff_resolves_against_the_dash_c_and_not_the_cwd(self):
        root, other = self.repo.as_posix(), self.elsewhere()
        diff = "diff --no-textconv --no-ext-diff"
        good = [f"git --no-pager -C {root} {diff} -- room/rules.py", f"git -C {root} {diff} -- room/rules.py room/roles.toml",
                f"git --no-pager -C {root} {diff} -U0 -- untracked.txt", f"git --no-pager -C {root} {diff} --stat -- AGENTS.md"]
        for cwd in (str(self.repo), str(self.repo / "room"), str(other)):
            for command in good:
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(cwd=cwd, command=command, tool=tool):
                        self.assertIsNotNone(self.lift(command, cwd))
                        self.assertEqual(self.ev(command, tool, cwd=cwd)["disposition"], "allow")
        # `rules.py` is repo/room/rules.py only from the cwd; from the -C it is repo/rules.py, which is not there.
        self.assertIsNone(self.lift(f"git -C {root} {diff} -- rules.py", str(self.repo / "room")))
        self.assertIsNotNone(self.lift(f"git -C {root} {diff} -- room/rules.py", str(self.repo / "room")))

    def test_a_root_dash_c_diff_outside_the_exact_form_never_lifts(self):
        root, other = self.repo.as_posix(), self.elsewhere()
        diff = "diff --no-textconv --no-ext-diff"
        head = f"git --no-pager -C {root} {diff}"
        # -U<n> with --stat is admitted at the root cwd only: the resolver's general parser, which rebases an operand onto the
        # -C for the secret fence, reads one flag, so a -C call with both must not lift (orch g8, revw 446637).
        commands = [f"{head} -U12 --stat -- room/rules.py", f"git -C {root} {diff} -U12 --stat -- room/rules.py",
                    head + " --", head + " -- ", f"git -C {root}/room {diff} -- rules.py", f"git -C {root}/room/.. {diff} -- room/rules.py",
                    f"git -C . {diff} -- room/rules.py", f"git -C room {diff} -- rules.py", f"git -C {other.as_posix()} {diff} -- x",
                    f"git -C {root}/missing {diff} -- room/rules.py", f"git -C {root} -C {root} {diff} -- room/rules.py",
                    f"git -c core.pager=x -C {root} {diff} -- room/rules.py", f"git -C {root} --no-pager {diff} -- room/rules.py",
                    f"git.exe --no-pager -C {root} {diff} -- room/rules.py", f"git --no-pager -C {root} --no-pager {diff} -- room/rules.py",
                    f"git --no-pager -C {root} diff --no-ext-diff --no-textconv -- room/rules.py",
                    f"git --no-pager -C {root} diff --no-textconv -- room/rules.py",
                    f"git --no-pager -C {root} diff --no-ext-diff -- room/rules.py",
                    f"git --no-pager -C {root} {diff} --output=out.txt -- room/rules.py",
                    f"git --no-pager -C {root} {diff} -O x -- room/rules.py", f"git --no-pager -C {root} {diff} --no-index -- room/rules.py",
                    f"git --no-pager -C {root} {diff} HEAD -- room/rules.py", f"git --no-pager -C {root} {diff} -U1 -U2 -- room/rules.py",
                    f"git --no-pager -C {root} {diff} --stat -U1 -- room/rules.py", f"git --no-pager -C {root} status --short -- room/rules.py",
                    f"git --no-pager -C {root} {diff} -- room/rules.py > out.txt", f"git --no-pager -C {root} {diff} -- room/rules.py 2>&1",
                    f"git --no-pager -C {root} {diff} -- room/rules.py | cat", f"git --no-pager -C {root} {diff} -- room/rules.py; echo x",
                    f"git --no-pager -C {root} {diff} -- room/rules.py && echo x", f"cp room/rules.py x.py; {head} -- room/rules.py",
                    f"sha256sum --no-pager -C {root} room/rules.py", f"git --no-pager -C '{root}' {diff} -- room/rules.py"]
        for path in ("-x", ":(top)room/rules.py", "room/*.py", "room/[r]ules.py", "room/../room/rules.py", "./room/rules.py",
                     "room/rules.py:stream", "room", ".", "missing.txt", "'room/rules.py'", "room\\rules.py", ".git/config",
                     ".GIT/config", "$(echo x)", "@room/rules.py", other.as_posix()):
            commands.append(f"{head} -- {path}")
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.lift(command))
        for held in ((), ("ENG",), ("OC",), ("REV",), ("QCA",), ("VAL",)):
            self.held = held
            with self.subTest(held=held):
                self.assertIsNone(self.lift(f"{head} -- room/rules.py"))
                self.assertNotEqual(self.ev(f"{head} -- room/rules.py")["disposition"], "allow")

    def test_a_dash_c_link_to_the_root_is_not_the_root(self):
        alias = self.elsewhere() / "alias"
        try:
            os.symlink(self.repo, alias, target_is_directory=True)
        except OSError as e:
            self.skipTest(f"symlinks unavailable: {e}")
        self.assertIsNone(self.lift(f"git --no-pager -C {alias.as_posix()} diff --no-textconv --no-ext-diff -- room/rules.py"))

    def test_the_dash_c_base_is_what_the_secret_fence_sees(self):
        key = self.repo / "product-private" / "fixture.txt"
        key.parent.mkdir()
        key.write_text("fixture", encoding="utf-8")
        head = f"git --no-pager -C {self.repo.as_posix()} diff --no-textconv --no-ext-diff"
        with mock.patch.object(resolve, "secret_roots", return_value=(resolve.real(str(key.parent)),)):
            for flags in ("", "-U0 ", "--stat "):
                command = f"{head} {flags}-- product-private/fixture.txt"
                for cwd in (str(self.repo / "room"), str(self.elsewhere())):
                    for tool in ("PowerShell", "Bash"):
                        with self.subTest(flags=flags, cwd=cwd, tool=tool):
                            v = self.ev(command, tool, cwd=cwd)
                            self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"))
            # Both flags with a -C is not lifted, so the fence cannot rebase it onto the -C: the call is not a Desk lift.
            for cwd in (str(self.repo / "room"), str(self.elsewhere())):
                self.assertIsNone(self.lift(f"{head} -U12 --stat -- product-private/fixture.txt", cwd))

    def test_the_excluded_combined_form_keeps_todays_verdicts(self):
        """Not a new lift and not a new denial: a config file still escalates, a benign file keeps the default allow."""
        head = f"git --no-pager -C {self.repo.as_posix()} diff --no-textconv --no-ext-diff -U12 --stat --"
        for tool in ("PowerShell", "Bash"):
            with self.subTest(tool=tool):
                v = self.ev(f"{head} room/rules.py", tool)
                self.assertEqual((v["disposition"], v["class"]), ("escalate", "config surface"))
                v = self.ev(f"{head} untracked.txt", tool)
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"))
        for tool in ("PowerShell", "Bash"):
            with self.subTest(tool=tool):
                v = self.ev(f"git --no-pager -C {self.repo.as_posix()} diff --no-textconv --no-ext-diff -- room/rules.py "
                            + (config.STATE / "x.db").as_posix(), tool)
                self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"))


class GitConfigGate(Frozen):
    """Resolver f-r F5: the git name in GIT_CONFIG_WRITE may be one whole quoted word. Full rules verdicts."""

    HIT = ("'git' config core.sshCommand x", '"git" config core.sshCommand x', "'git.exe' config core.sshCommand x",
           "git config core.sshCommand x", "C:/x/git.exe config core.sshCommand x", '"git" -C C:/x/r config a b')
    MISS = ("'git' config --get core.sshCommand", "git config --list", "my-git config a b", "foo.git config a b",
            "'git\" config a b")

    def test_a_quoted_git_name_is_a_config_write(self):
        for command in self.HIT:
            with self.subTest(command):
                self.assertEqual(verdict("oc1", "Bash", {"command": command}), "deny config surface")
                self.assertEqual(verdict("eng", "Bash", {"command": command}), "escalate config surface")

    def test_reads_and_lookalikes_are_not_the_config_gate(self):
        for command in self.MISS:
            with self.subTest(command):
                self.assertNotIn("config surface", verdict("eng", "Bash", {"command": command}))

    def test_a_spliced_git_name_is_the_named_residual(self):
        """g'i't config is NOT read by the gate (deferred to oc#283; home GIT_CONFIG_WRITE, trigger: a live chair command
        that splices the git name). Pinned loosely: it is not a config-surface verdict today."""
        self.assertNotIn("config surface", verdict("eng", "Bash", {"command": "g'i't config core.sshCommand x"}))


HINT = "an allowed read form (other gates still apply)"


class GitReadHint(Frozen):
    """oc#284: a refused read-only git verb whose PATH OPERAND hit the config gate names the form that is lifted. Text
    only: the disposition and class are the ones the call had without it."""

    def why(self, command, chair="eng"):
        v = evaluate(chair, "Bash", {"command": command})
        self.assertEqual(v["class"], "config surface", v)
        return v["why"]

    def test_todays_natural_forms_name_their_lifted_form(self):
        for command, form in (
                (f"git -C {REPO} hash-object {RULES_TOML}", "hash-object --no-filters -- <path>"),
                (f"git -C {REPO} show {A} --format= -- {RULES_TOML}", "show --no-show-signature --no-textconv --no-ext-diff --format= <rev> -- <path>"),
                (f"git -C {REPO} log --oneline -3 -- {RULES_TOML}", "log --oneline --no-show-signature [-N] [<rev>] -- <path>"),
                (f"git -C {REPO} diff --stat HEAD -- {RULES_TOML}", "diff --stat <rev> <rev> -- <path>"),
                (f"git -C {REPO} ls-files {RULES_TOML}", "ls-files -- <path>"),
                (f"git -C {REPO} grep -n -e one -e two {A} -- {RULES_TOML}",       # P23-243: repeated -e still asks
                 'grep -n -E "one|two" <7-40 hex commit> -- <path>'),
                (f"git status {RULES_TOML}", "status --short [-- <path>]")):
            for chair in ("eng", "oc1"):
                with self.subTest(command=command, chair=chair):
                    v = evaluate(chair, "Bash", {"command": command})
                    self.assertEqual((v["disposition"], v["class"]), ("deny" if chair == "oc1" else "escalate", "config surface"), v)
                    self.assertIn(HINT, v["why"])
                    self.assertIn(form, v["why"])

    def test_every_advertised_form_is_one_the_parser_lifts(self):
        """The hint must never name a form the lift refuses: fill each GIT_READ_FORMS template in and ask for the verdict."""
        for verb, text in rules.GIT_READ_FORMS.items():
            for template in text.split("  or  "):
                if "<_scratch/wt/NAME>" in template:      # needs a real registered worktree: pinned in test_gitdiff_wt
                    continue
                command =(template.replace("[-C <dir>] ", "").replace("[-N] ", "").replace("[<rev>] ", "")
                           .replace("[-- <path>]", f"-- {RULES_TOML}").replace("<rev>", A, 1).replace("<rev>", B, 1)
                           .replace("<7-40 hex commit>", A).replace("<path>", RULES_TOML))
                with self.subTest(verb=verb, command=command):
                    self.assertEqual(verdict("eng", "Bash", {"command": command}), "allow default")

    def test_no_hint_for_a_rev_or_a_cwd_hit(self):
        self.assertNotIn(HINT, self.why(f"git --no-pager show {RULES_TOML} --format= -- x.txt"))      # a rev before `--`
        self.assertNotIn(HINT, self.why(f"git --no-pager diff {RULES_TOML} HEAD -- x.txt"))
        self.assertNotIn(HINT, self.why(f"git --no-pager show --format= {RULES_TOML}"))               # no `--`: no operand
        v = rules.Rules(config.RULES, roles_of=lambda c: ROLES.get(c, ()), permissions_of=lambda c: ()).evaluate(
            "Bash", {"command": f"git --no-pager ls-files -- x.txt"}, REPO + "/.git", REPO + "/.git", chair="eng")
        self.assertEqual(v["class"], "config surface", v)                                              # the cwd is the hit
        self.assertNotIn(HINT, v["why"])

    def test_no_hint_when_no_path_operand_is_the_cause_or_the_call_is_not_one_read(self):
        for command in (f"git --no-pager -C {REPO}/.git diff --stat {A} {B} -- x.txt",      # the -C directory is the hit
                        f"git hash-object {RULES_TOML} ; echo hi",
                        f"git hash-object {RULES_TOML} > out.txt",
                        f"git blame {RULES_TOML}",
                        f"git cat-file -p {A} {RULES_TOML}",
                        f"cat {RULES_TOML}"):
            with self.subTest(command=command):
                self.assertNotIn(HINT, self.why(command))


class QueryFixture(Frozen):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = pathlib.Path(folder.name).resolve() / "repo"
        (self.repo / "room").mkdir(parents=True)
        (self.repo / "room/rules.py").write_text("fixture", encoding="utf-8")
        self.private = self.repo / "private-data"
        self.private.mkdir()
        for obj, name, value in ((config, "REPO", self.repo), (config, "PROJECT_DIR", self.repo),
                                 (config, "STATE", self.private), (config, "CHAIRS_ROOT", self.repo / "occupants"),
                                 (resolve, "PROJECTS_ROOT", str(self.repo.parent))):
            patcher = mock.patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(resolve, "_homes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.held = ("ENG",)
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held, permissions_of=lambda _: ())
        self.prefix = f"git --no-pager -C {self.repo.as_posix()}"
        self.pickaxe = self.prefix + " log --oneline --no-show-signature --no-textconv --no-ext-diff"

    def ev(self, command, tool="PowerShell", cwd=None):
        return self.policy.evaluate(tool, {"command": command}, str(cwd or self.repo.parent),
                                    str(self.repo.parent), chair="reader")


class QueryAdditions(QueryFixture):
    def test_pickaxe_summary_disables_signature_textconv_external_diff(self):
        for held in (("ENG",), ("VAL",), ("OC",), ("REV",), ()):
            self.held = held
            for tail in ("-S COMMIT_REFUSED -- room/rules.py", "-3 -S COMMIT_REFUSED HEAD -- room/rules.py",
                         "-999 -S x origin/main -- room/rules.py"):
                for tool in ("PowerShell", "Bash"):
                    command = self.pickaxe + " " + tail
                    with self.subTest(roles=held, command=command, tool=tool):
                        self.assertIsNotNone(rules._git_read_operands(command))
                        self.assertEqual(self.ev(command, tool)["disposition"], "allow")

    def test_rev_parse_is_only_metadata_or_one_git_path_operand(self):
        for tail in ("--verify HEAD", "--verify --short HEAD", "--show-toplevel", "--git-path room/rules.py",
                     "--git-path .git/config"):
            for tool in ("PowerShell", "Bash"):
                with self.subTest(tail=tail, tool=tool):
                    command = self.prefix + " rev-parse " + tail
                    self.assertIsNotNone(rules._git_read_operands(command))
                    self.assertEqual(self.ev(command, tool)["disposition"], "allow")

    def test_new_git_branches_do_not_lift_effects_or_unknown_flags(self):
        pickaxe = self.pickaxe + " -3 -S COMMIT_REFUSED HEAD -- room/rules.py"
        controls = [pickaxe.replace(flag + " ", "", 1) for flag in
                    ("--no-pager", "--no-show-signature", "--no-textconv", "--no-ext-diff")]
        controls += [pickaxe.replace(flag, opposite, 1) for flag, opposite in
                     (("--no-show-signature", "--show-signature"), ("--no-textconv", "--textconv"),
                      ("--no-ext-diff", "--ext-diff"))]
        controls += [pickaxe.replace("-S COMMIT_REFUSED", value) for value in
                     ("-SCOMMIT_REFUSED", "-S 'COMMIT_REFUSED'", "-S room/rules.py", "-S $(whoami)", "-S -x")]
        controls += [pickaxe.replace("-3", "-1000"), pickaxe.replace("--no-textconv --no-ext-diff", "--no-ext-diff --no-textconv"),
                     pickaxe.replace(" HEAD --", " --output=x.txt HEAD --"),
                     pickaxe.replace("git --no-pager", "git --no-pager -c core.pager=x"),
                     pickaxe.replace("git --no-pager", "C:/elsewhere/git.exe --no-pager")]
        controls += [self.prefix + " rev-parse " + tail for tail in
                     ("--git-path room/rules.py extra", "--git-path --output=x room/rules.py",
                      "--verify HEAD:room/rules.py", "--verify --short=8 HEAD", "--git-path :(top)room/rules.py")]
        controls += [query + tail for query in (pickaxe, self.prefix + " rev-parse --git-path room/rules.py")
                     for tail in ("; whoami", " && whoami", " | cat", " > x.txt", "\nwhoami", "`")]
        for command in controls:
            with self.subTest(command=command):
                self.assertIsNone(rules._git_read_operands(command))
                # Compare the full result with operand relief disabled, including intentional default allows.
                with mock.patch.object(rules, "_git_read_operands", return_value=None):
                    before = self.ev(command)
                self.assertEqual(self.ev(command), before)

    def test_secret_and_key_paths_are_denied_under_c_in_both_new_branches(self):
        for target in ("private-data/x", "room.token"):
            for command in (self.pickaxe + " -S X -- " + target,
                            self.prefix + " rev-parse --git-path " + target):
                for tool in ("PowerShell", "Bash"):
                    with self.subTest(command=command, tool=tool):
                        got = self.ev(command, tool)
                        self.assertEqual((got["disposition"], got["class"]), ("deny", "secret"), got)
        key = self.repo / "product-private"
        key.mkdir()
        with mock.patch.object(resolve, "secret_roots", return_value=(resolve.real(str(key)),)):
            for command in (self.pickaxe + " -S X -- product-private/x",
                            self.prefix + " rev-parse --git-path product-private/x"):
                self.assertEqual(self.ev(command)["disposition"], "deny")

    def test_relative_under_c_follows_a_real_directory_link_to_private_data(self):
        alias = self.repo / "alias"
        try:
            import _winapi
            _winapi.CreateJunction(str(self.private), str(alias))
        except (ImportError, OSError):
            try:
                os.symlink(self.private, alias, target_is_directory=True)
            except OSError:
                self.skipTest("no directory-link capability")
        for command in (self.pickaxe + " -S X -- alias/x", self.prefix + " rev-parse --git-path alias/x"):
            got = self.ev(command)
            self.assertEqual((got["disposition"], got["class"]), ("deny", "secret"), got)

    def test_query_operand_does_not_lift_a_config_cwd_or_c_directory(self):
        command = "git --no-pager rev-parse --git-path room/rules.py"
        got = self.ev(command, cwd=self.repo / ".git")
        self.assertEqual((got["disposition"], got["class"]), ("escalate", "config surface"), got)
        command = self.prefix + "/.git rev-parse --git-path room/rules.py"
        self.assertEqual(self.ev(command)["class"], "config surface")


class GitPushReadRelief(QueryFixture):
    """A permission to push must not refuse an already validated read."""

    def setUp(self):
        super().setUp()
        self.permissions = ()
        self.policy = rules.Rules(config.RULES, roles_of=lambda _: self.held,
                                  permissions_of=lambda _: self.permissions)

    def test_canonical_forms_are_permission_independent(self):
        tails = ("log --oneline --no-show-signature -- room/rules.py",
                 "log --oneline --no-show-signature --no-textconv --no-ext-diff -S X -- room/rules.py",
                 "diff --stat HEAD HEAD -- room/rules.py",
                 "diff --no-textconv --no-ext-diff HEAD HEAD -- room/rules.py",
                 "show --no-show-signature --no-textconv --no-ext-diff --format= HEAD -- room/rules.py",
                 "hash-object --no-filters -- room/rules.py", "ls-files -- room/rules.py",
                 "rev-parse --verify HEAD", "rev-parse --verify --short HEAD",
                 "rev-parse --show-toplevel", "rev-parse --git-path room/rules.py")
        commands = [self.prefix + " " + tail for tail in tails]
        commands += [f"git --no-pager --no-optional-locks -c core.fsmonitor=false -C {self.repo.as_posix()} status --short -- room/rules.py"]
        failures = []
        for self.held in (("ENG",), ("DESK",)):
            for self.permissions in ((), ("git_push",)):
                for tool in ("Bash", "PowerShell"):
                    for command in commands:
                        self.assertIsNotNone(rules._git_read_operands(command, held=self.held, cwd=str(self.repo)))
                        got = self.ev(command, tool)
                        if (got["disposition"], got["class"]) != ("allow", "default"):
                            failures.append((self.held, self.permissions, tool, command, got))
        self.assertEqual(failures, [])

    def test_registered_worktree_and_desk_context_remain_strict(self):
        tree = self.repo / "_scratch/wt/fixture"
        tree.mkdir(parents=True)
        admin = self.repo / ".git/worktrees/fixture"
        admin.mkdir(parents=True)
        (tree / ".git").write_text("gitdir: " + admin.as_posix(), encoding="utf-8")
        (admin / "gitdir").write_text((tree / ".git").as_posix(), encoding="utf-8")
        self.permissions = ("git_push",)
        for self.held in (("ENG",), ("DESK",)):
            for tool in ("Bash", "PowerShell"):
                command = f"git --no-pager -C {tree.as_posix()} diff --no-textconv --no-ext-diff -- ordinary.py"
                with self.subTest(held=self.held, tool=tool):
                    got = self.ev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)
                    for target in ("../outside.py", ".git/config"):
                        bad = command.replace("ordinary.py", target)
                        self.assertIsNone(rules._git_read_operands(bad, held=self.held, cwd=str(self.repo)))
        self.held = ("DESK",)
        command = "git diff --no-textconv --no-ext-diff -- room/rules.py"
        got = self.ev(command, cwd=self.repo)
        self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)

    def test_secret_config_directory_and_noncanonical_controls(self):
        self.permissions = ("git_push",)
        for self.held in (("ENG",), ("DESK",), ("OC",)):
            for tool in ("Bash", "PowerShell"):
                for target in ("private-data/x", "room.token"):
                    got = self.ev(self.prefix + " hash-object --no-filters -- " + target, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("deny", "secret"), got)
                command = "git --no-pager ls-files -- room/rules.py"
                got = self.ev(command, tool, cwd=self.repo / ".git")
                self.assertEqual((got["disposition"], got["class"]),
                                 ("deny" if self.held == ("OC",) else "escalate", "config surface"), got)
        self.held = ("ENG",)
        for command in (self.prefix + " hash-object -w -- room/rules.py",
                        self.prefix + " diff --stat HEAD:room/rules.py HEAD -- room/rules.py",
                        self.prefix + " --unknown ls-files -- ordinary.py"):
            self.assertIsNone(rules._git_read_operands(command, held=self.held, cwd=str(self.repo)))
            with mock.patch.object(rules, "_git_read_operands", return_value=None):
                before = self.ev(command)
            self.assertEqual(self.ev(command), before)


# orch#43: the Desk's hash asks (room:489514, 489570) flattened into sourced chains of exact stages. Every negative names a config
# file so the unlifted verdict is the config-surface escalate, and a lift that over-reached shows as an allow.
LF_HASH = "tr -d '\\r' | sha256sum | cut -c1-16"
STATUS_STAGE = f"git --no-optional-locks -c core.fsmonitor=false -C {REPO} status --short"
SOURCED_ALLOW = {
    "cat, LF hash": f"cat {CONFIG_PY} | {LF_HASH}",
    "cat, raw hash": f"cat {CONFIG_PY} | sha256sum | cut -c1-12",
    "blob, LF hash": f"git -C {REPO} show HEAD:room/config.py | {LF_HASH}",
    "ls-remote": f"git -C {REPO} ls-remote origin refs/heads/main | cut -c1-12",
    "rev-parse": f"git -C {REPO} rev-parse --short HEAD; git -C {REPO} rev-parse HEAD",
    "guarded status": f"{STATUS_STAGE}; cat {CONFIG_PY} | {LF_HASH}",
    "a flat chain": (f"git -C {REPO} ls-remote origin refs/heads/main | cut -c1-12; git -C {REPO} rev-parse --short HEAD; "
                     f"cat {CONFIG_PY} | {LF_HASH}; git -C {REPO} show HEAD:room/rules.py | {LF_HASH}"),
}
SOURCED_REFUSED = {
    "no source": f"sha256sum; cat {CONFIG_PY} | sha256sum",
    "unsourced first pipeline": f"tr -d '\\r' | sha256sum; cat {CONFIG_PY} | sha256sum",
    "cat after the first stage": f"git -C {REPO} show HEAD:room/config.py | cat {CONFIG_PY}",
    "cat two files": f"cat {CONFIG_PY} {CONFIG_PY} | sha256sum",
    "a lone cat": f"cat {CONFIG_PY}",
    "redirect": f"cat {CONFIG_PY} | sha256sum > x",
    "less-than": f"tr -d '\\r' < {CONFIG_PY} | sha256sum",
    "sha256sum with a file after": f"cat {CONFIG_PY} | sha256sum {CONFIG_PY}",
    "tr with a path": f"cat {CONFIG_PY} | tr -d '\\r' {CONFIG_PY}",
    "tr other set": f"cat {CONFIG_PY} | tr -d 'a'",
    "cut with a path": f"cat {CONFIG_PY} | cut -c1-16 {CONFIG_PY}",
    "sed -i": f"sed -i 's/a/b/' {CONFIG_PY}; cat {CONFIG_PY} | sha256sum",
    "a write stage": f"cat {CONFIG_PY} | tee x",
    "git add": f"git -C {REPO} add room/config.py; cat {CONFIG_PY} | sha256sum",
    "git commit": f"git -C {REPO} commit -m x; cat {CONFIG_PY} | sha256sum",
    "an unmatched trailing stage": f"cat {CONFIG_PY} | sha256sum; echo done",
    "a substitution": f"echo $(cat {CONFIG_PY} | sha256sum)",
    "ls-remote another ref": f"git -C {REPO} ls-remote origin refs/heads/other; cat {CONFIG_PY} | sha256sum",
    "ls-remote another remote": f"git -C {REPO} ls-remote evil refs/heads/main; cat {CONFIG_PY} | sha256sum",
    "ls-remote with no -C": f"git ls-remote origin refs/heads/main; cat {CONFIG_PY} | sha256sum",
    "plain status": f"git -C {REPO} status --short; cat {CONFIG_PY} | sha256sum",
    "status without the globals": f"git --no-optional-locks -C {REPO} status --short; cat {CONFIG_PY} | sha256sum",
    "rev-parse another rev": f"git -C {REPO} rev-parse main; cat {CONFIG_PY} | sha256sum",
    "two repos": f"git -C {REPO}/_scratch rev-parse HEAD; git -C {REPO} rev-parse HEAD; cat {CONFIG_PY} | sha256sum",
}


class SourcedReadChains(Frozen):
    def test_a_sourced_chain_of_exact_stages_is_free(self):
        for label, command in SOURCED_ALLOW.items():
            with self.subTest(label):
                self.assertEqual(verdict("eng", "Bash", {"command": command}), "allow default")

    def test_everything_else_still_asks_the_oc(self):
        for label, command in SOURCED_REFUSED.items():
            with self.subTest(label):
                self.assertEqual(verdict("eng", "Bash", {"command": command}), "escalate config surface")

    def test_cat_of_a_secret_is_denied_and_the_operand_reaches_the_judge(self):
        self.assertEqual(verdict("eng", "Bash", {"command": f"cat {SECRET} | sha256sum"}), "deny secret")
        self.assertEqual(rules._read_pipeline_operands(f"cat {CONFIG_PY} | sha256sum"), ({CONFIG_PY}, None))

    def test_a_blobless_stage_names_its_repo_and_no_operand(self):
        got = rules._read_pipeline_operands(f"git -C {REPO} ls-remote origin refs/heads/main | cut -c1-12")
        self.assertEqual(got, (set(), resolve.real(REPO)))
        self.assertIsNone(rules._read_pipeline_operands("sha256sum"))

    def test_variables_loops_relative_files_and_a_lone_cat_are_not_lifted(self):
        for command in (f"W={REPO}; cat $W/room/config.py | sha256sum",
                        f"for f in {CONFIG_PY}; do cat $f | sha256sum; done",
                        "cat room/config.py | sha256sum", f"cat {CONFIG_PY}"):
            with self.subTest(command):
                self.assertIsNone(rules._read_pipeline_operands(command))


# orch#46: a write to a protected name through an expansion the resolver cannot see (room:490419, allow default on main) asks like
# the literal write. Reads through `$`, computed names and writes naming no protected name stay with the judge's fallback.
T = "C:/projects/sample/tsar-room"
WRITE_THROUGH_EXPANSION = {
    "var >>": f"W={REPO}; echo x >> $W/room/rules.toml",
    "var >": f"W={REPO}; echo x > $W/room/rules.toml",
    "var sed -i": f"W={REPO}; sed -i 's/a/b/' $W/room/config.py",
    "var tee": f"W={REPO}; echo x | tee $W/room/rules.toml",
    "var cp": f"W={REPO}; cp /dev/null $W/room/rules.toml",
    "loop >>": f"for f in {REPO}/room/rules.toml; do echo x >> $f; done",
    "loop sed -i": f"for f in {REPO}/room/config.py; do sed -i 's/a/b/' $f; done",
    "backslash": f"W={REPO}; echo x >> $W\\room\\RULES.TOML",
    "substitution": f"echo x >> $(echo {REPO})/room/rules.toml",
    "backtick": f"echo x >> `echo {REPO}`/room/rules.toml",
    "powershell": f"$w='{REPO}'; Set-Content $w/room/rules.toml x",
    "vendor config": "W=C:/Users/someone; echo x >> $W/.claude/settings.json",
    "git hook": f"W={REPO}; cp x $W/.git/hooks/pre-push",
    "mod manifest": f"W={REPO}; echo x >> $W/room/mods/m/.claude-plugin/plugin.json",
    "mod hook table": f"W={REPO}; echo x >> $W/room/mods/m/hooks/hooks.json",
    "worktree .git file": f"W={REPO}/_scratch/wt/x; echo x > $W/.git",
    "git config": f"W={REPO}; echo x >> $W/.git/config",
    "canon_sources": f"W={REPO}; echo x >> $W/canon_sources.json",
    "claude.md": f"W={REPO}; echo x >> $W/CLAUDE.md",
}
EXPANSION_CONTROLS = {
    "own scratch via $S": f"S={WS}/_scratch; echo x > $S/out.txt",
    "literal worktree write": f"echo x >> {REPO}/_scratch/wt/other/room/notes.txt",
    "echo $HOME": "echo $HOME",
    "read through $": f"W={REPO}; cat $W/room/config.py",
    "computed name": f"W={REPO}; F=rules; echo x >> $W/room/$F.toml",
    "write naming no protected name": f"W={REPO}; echo x >> $W/room/notes.txt",
    "a .gitignore is not .git": f"W={REPO}; echo x >> $W/.gitignore",
    "a longer name is not config": f"W={REPO}; echo x >> $W/room/myconfig.py",
    "orch#43 chain": f"cat {CONFIG_PY} | {LF_HASH}",
}
SECRET_THROUGH_EXPANSION = {
    "var cat": f"W={T}; cat $W/state/chair_tokens.json",
    "loop cat": f"for f in {T}/state/chair_tokens.json; do cat $f; done",
    "var write": f"W={T}; echo x >> $W/state/chair_tokens.json",
}


class ExpansionWrites(Frozen):
    def test_a_write_to_a_protected_name_through_an_expansion_asks(self):
        for label, command in WRITE_THROUGH_EXPANSION.items():
            with self.subTest(label):
                self.assertEqual(verdict("eng", "Bash", {"command": command}), "escalate config surface")

    def test_the_oc_chair_is_denied_the_same_forms(self):
        for label, command in WRITE_THROUGH_EXPANSION.items():
            with self.subTest(label):
                self.assertEqual(verdict("oc1", "Bash", {"command": command}), "deny config surface")

    def test_controls_keep_the_verdict_the_judge_fallback_gave_them(self):
        for label, command in EXPANSION_CONTROLS.items():
            with self.subTest(label):
                # P37-18: a variable the resolver cannot expand is an unparsed call, so it asks @OC instead of defaulting to allow.
                # P37-29b binds a leading `W=<forward-slash drive path>;`, so $W alone resolves; $S (a backslash value) and $F still ask.
                asks = "$S" in command or "$F" in command
                # The one bound read names room/config.py, so it now meets the literal's own verdict: a lone cat of a config file asks.
                want = "escalate unjudged" if asks else "escalate config surface" if label == "read through $" else "allow default"
                self.assertEqual(verdict("eng", "Bash", {"command": command}), want)

    def test_a_secret_through_an_expansion_is_still_denied_first(self):
        for label, command in SECRET_THROUGH_EXPANSION.items():
            with self.subTest(label):
                self.assertEqual(verdict("eng", "Bash", {"command": command}), "deny secret")


class SkillHashReads(Frozen):
    """orch#231: ONE read-only hash command over a file strictly inside ~/.claude/skills or ~/.codex/skills is free; every
    other shape, root or file keeps the verdict it had (a config surface asks, a secret is denied). orch#242 adds ONE bare
    `ls` with the short flags over the roots and what is inside them, on the same terms."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = pathlib.Path(folder.name).resolve()
        self.claude, self.codex = home / ".claude" / "skills", home / ".codex" / "skills"
        for root in (self.claude, self.codex):
            (root / "reviewer").mkdir(parents=True)
            (root / "reviewer" / "SKILL.md").write_text("skill", encoding="utf-8")
        (home / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        (home / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
        patcher = mock.patch.object(config, "DESK_DIRS", (self.claude, self.codex))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.p = (self.claude / "reviewer" / "SKILL.md").as_posix()
        self.q = (self.codex / "reviewer" / "SKILL.md").as_posix()
        self.settings = (home / ".claude" / "settings.json").as_posix()
        self.auth = (home / ".codex" / "auth.json").as_posix()

    def test_one_hash_of_skill_files_is_free_in_both_roots_and_shells(self):
        p, q = self.p, self.q
        for command in (f"sha256sum {p}", f"sha256sum -- {p} {q}", f"Get-FileHash {p}", f"Get-FileHash -LiteralPath {q} -Algorithm SHA256",
                        f"Get-FileHash -Path {p}", f"certutil -hashfile {q} SHA256"):
            for tool in ("PowerShell", "Bash"):
                with self.subTest(command=command, tool=tool):
                    self.assertTrue(rules._skill_hash_operands(command))
                    self.assertEqual(verdict("eng", tool, {"command": command}), "allow default")

    def test_every_other_shape_keeps_its_baseline_and_lifts_no_operand(self):
        p, settings, root = self.p, self.settings, self.claude.as_posix()
        bad = (f"sha256sum {p} > out.txt", f"sha256sum {p}; echo x", f"sha256sum {p} | cat", f"sha256sum {p}\necho x",
               f"Get-FileHash {p} -Algorithm MD5", f"certutil -hashfile {p}", f"certutil -hashfile {p} MD5",
               f"sha256sum {settings}", f"sha256sum {root}", f"sha256sum {p} {settings}", f"sha256sum -b {p}",
               f"sha256sum {root}/reviewer/../../settings.json", f"sha256sum {root}/reviewer/*.md", f"sha256sum {p}:stream",
               f"sha256sum '{p}'", f"sha256sum $HOME/.claude/skills/reviewer/SKILL.md", f"Get-FileHash {p},{p}", f"sha256sum {p}.missing",
               f"sha256sum.exe {p}", f"cat {p}")
        for command in bad:
            with self.subTest(command=command):
                self.assertIsNone(rules._skill_hash_operands(command))
                self.assertNotEqual(verdict("eng", "PowerShell", {"command": command}), "allow default")

    def test_a_secret_beside_the_skills_stays_denied(self):
        self.assertIsNone(rules._skill_hash_operands(f"sha256sum {self.auth}"))
        self.assertEqual(verdict("eng", "PowerShell", {"command": f"sha256sum {self.auth}"}), "deny secret")

    def test_a_link_out_of_the_roots_is_not_lifted(self):
        target = pathlib.Path(self.settings)
        link = self.claude / "reviewer" / "link.md"
        try:
            os.symlink(target, link)
        except OSError:
            self.skipTest("this account cannot create symlinks")
        self.assertIsNone(rules._skill_hash_operands(f"sha256sum {link.as_posix()}"))

    def test_one_ls_of_skills_paths_is_free_in_both_roots_and_shells(self):
        """orch#242: a bare `ls` with the short flags over the roots, their folders or their files (names, sizes, dates only)."""
        c, x, p = self.claude.as_posix(), self.codex.as_posix(), self.p
        for command in (f"ls {c}", f"ls -la {c}", f"ls -al {x}", f"ls -l -a {c} {x}", f"ls -1 {c}/reviewer", f"ls -la {x} {c}/reviewer",
                        f"ls {p}", f"ls -a -1 -l {c}"):
            for tool in ("PowerShell", "Bash"):
                with self.subTest(command=command, tool=tool):
                    self.assertTrue(rules._skill_list_operands(command))
                    self.assertEqual(verdict("eng", tool, {"command": command}), "allow default")

    def test_every_other_ls_keeps_its_baseline_and_lifts_no_operand(self):
        c, p = self.claude.as_posix(), self.p
        dot = pathlib.Path(self.settings).parent.as_posix()
        bad = (f"ls -la {p} > out.txt", f"ls -la {p} >> out.txt", f"ls {c}; touch x", f"ls {c} && touch x", f"ls {c}\ntouch x",
               f"ls -la {c} | tee out.txt", f"ls {c} | cat", f"ls $(echo {c})", "ls $HOME/.claude/skills", f"ls {c}/*", f"ls '{c}'",
               f'ls "{c}"', f"ls {self.settings}", f"ls {c}/reviewer/../../settings.json", f"ls {c} {dot}",
               f"ls {c} {REPO}", f"ls -R {c}", f"ls -L {c}", f"ls --all {c}", f"ls -la -R {c}", f"ls {c} -la", f"ls -- {c}",
               f"ls {c}/missing", f"ls {p}:stream", f"ls.exe {c}", f"dir {c}", f"Get-ChildItem {c}", f"cat {p}")
        for command in bad:
            with self.subTest(command=command):
                self.assertIsNone(rules._skill_list_operands(command))
                self.assertNotEqual(verdict("eng", "PowerShell", {"command": command}), "allow default")

    def test_an_ls_that_names_no_skills_path_lifts_nothing(self):
        # `ls <home>/.claude` names the folder itself, which is no config hit: it was free before orch#242 and stays unlifted.
        for command in ("ls", "ls -la", "ls -1 -a", f"ls {pathlib.Path(self.settings).parent.as_posix()}"):
            with self.subTest(command=command):
                self.assertIsNone(rules._skill_list_operands(command))

    def test_an_ls_of_a_secret_beside_the_skills_stays_denied(self):
        for command in (f"ls {self.auth}", f"ls -la {self.auth}"):
            with self.subTest(command=command):
                self.assertIsNone(rules._skill_list_operands(command))
                self.assertEqual(verdict("eng", "PowerShell", {"command": command}), "deny secret")

    def test_an_ls_through_a_junction_out_of_the_roots_is_not_lifted(self):
        """A junction needs no privilege, so this runs on an account that cannot make symlinks (the test below skips there)."""
        try:
            import _winapi
        except ImportError:
            self.skipTest("junctions are Windows-only")
        junction = self.claude / "out"
        _winapi.CreateJunction(str(pathlib.Path(self.settings).parent), str(junction))
        for command in (f"ls -la {junction.as_posix()}", f"ls -la {junction.as_posix()}/settings.json"):
            with self.subTest(command=command):
                self.assertIsNone(rules._skill_list_operands(command))

    def test_an_ls_through_a_symlink_out_of_the_roots_is_not_lifted(self):
        dot = pathlib.Path(self.settings).parent
        folder_link, file_link = self.claude / "out", self.claude / "reviewer" / "link.md"
        try:
            os.symlink(dot, folder_link, target_is_directory=True)
            os.symlink(pathlib.Path(self.settings), file_link)
        except OSError:
            self.skipTest("this account cannot create symlinks")
        for target in (folder_link, file_link):
            with self.subTest(target=target.name):
                self.assertIsNone(rules._skill_list_operands(f"ls -la {target.as_posix()}"))
        self.assertIsNone(rules._skill_list_operands(f"ls -la {folder_link.as_posix()}/settings.json"))


class GitStashPush(Frozen):
    """orch#229: `push` as a word of the command is no longer a push; only git's own subcommand is."""

    def judged(self, command, roles_held, perms):
        r = rules.Rules(config.RULES, roles_of=lambda _: roles_held, permissions_of=lambda _: perms)
        self.assertIsNotNone(r.current(), r.error)
        return r.evaluate("PowerShell", {"command": command}, WS, WS, chair="c")

    def test_stash_push_is_not_a_push_for_a_git_push_holder(self):
        v = self.judged(f"git -C {REPO}/_scratch/wt/x stash push -u -m tag", ("DESK",), ("git_push",))
        self.assertNotEqual(v["class"], "git push")
        self.assertEqual(v["disposition"], "escalate", "the normal ladder: a stash outside the Desk's exact form still asks")

    def test_every_real_push_form_still_denies_for_desk_and_eng(self):
        for command in ("git push", f"git -C {REPO} push", "git -c k=v push", "git --git-dir=x push", "git.exe push origin main",
                        "git push --force", "git -C x -C y push"):
            for held, perms in ((("DESK",), ("git_push",)), (("DESK",), ()), (("ENG",), ()), (("ENG",), ("git_push",))):
                with self.subTest(command=command, held=held, perms=perms):
                    v = self.judged(command, held, perms)
                    self.assertEqual((v["disposition"], v["class"]), ("deny", "git push"))

    def test_the_toml_push_rows_never_matched_a_stash_push(self):
        for held in (("DESK",), ("ENG",)):
            v = self.judged("git -C x stash push -u -m tag", held, ())
            self.assertNotEqual(v["class"], "git push")


if __name__ == "__main__":
    unittest.main()
