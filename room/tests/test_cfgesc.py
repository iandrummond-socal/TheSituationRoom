"""oc#267 (the owner 10-7): a call that reaches a LIVE config surface is ONE plain @OC ask. OC's approval is the authorization and
the asking chair runs the call itself: no grant dict, no nonce, no base or hash check, no DESK-only step, no result audit.
Secrets and credential stores stay unconditional denies. A worktree's copy under <project>/_scratch/wt is plain code.
These OC fixtures have no configs grant, so their vendor-config edits are denied at L1; live room-meta edits are also
denied. The separate configs permission exception for a single vendor-config writer remains covered by test_oc_config_deny.

    python -m unittest room.tests.test_cfgesc
"""
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import config, resolve, roomconfig, rules, telegram_route
from room.approve import Approvals, CFG_JOIN_TTL_S, NO_DECIDER_DENY
from room.mcp import BODY_CAP
from room.tests.test_slice3 import ARC, FakeTime, LadderRig

ALLOW_ALL = '[[rule]]\nclass = "x"\ntool = ["*"]\ndisposition = "allow"\nwhy = "everything"\n'
LIVE_NAMES = ("rules.toml", "rules.py", "room.toml", "config.py", "models.py")


class ConfigVerdicts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))       # /var is a link on macOS
        self.ws = self.tmp / "work"
        self.ws.mkdir()
        self.roles = {"eng": ("ENG",), "desk": ("ENG", "DESK"), "oc": ("OC",), "both": ("OC", "DESK")}
        self.r = rules.Rules(config.RULES, roles_of=lambda c: self.roles.get(c, ()),
                             permissions_of=lambda c: (),
                             bound_of=lambda c: [str(config.PROJECT_DIR / "_scratch" / "wt" / "t1")] if c == "eng" else [])

    def tearDown(self):
        self._tmp.cleanup()

    def ev(self, tool, chair="eng", **ti):
        return self.r.evaluate(tool, ti, str(self.ws), str(self.ws), chair=chair)

    def assertPlainAsk(self, v):
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("escalate", "config surface", "builtin"), v)
        self.assertNotIn("config", v)                                     # no grant dict, no nonce, nothing bound
        self.assertNotIn("nonce", v)
        self.assertIsNone(v["to"])                                        # the ladder's default: @OC
        self.assertIn("you run it yourself", v["why"])

    def assertConfigDenied(self, v):
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("deny", "config surface", "builtin"), v)
        self.assertIn(rules.OC_CONFIG_WHY, v["why"])
        self.assertIsNone(v["to"])

    def test_a_config_write_is_one_plain_escalate(self):
        for tool, ti in (("Write", {"file_path": str(self.ws / "CLAUDE.md"), "content": "new\n"}),
                         ("Write", {"file_path": str(self.ws / "AGENTS.md")}),                    # no content: still just an ask
                         ("Edit", {"file_path": str(self.ws / "CLAUDE.md"), "old_string": "old", "new_string": "new"}),
                         ("Edit", {"file_path": str(self.ws / ".claude" / "settings.json"), "old_string": "a",
                                   "new_string": "b"}),
                         ("MultiEdit", {"file_path": str(self.ws / "CLAUDE.md"), "edits": []}),
                         ("NotebookEdit", {"notebook_path": str(self.ws / ".codex" / "x.ipynb"), "new_source": "x=1"}),
                         ("mcp__files__write", {"file_path": str(self.ws / "CLAUDE.md"), "content": "x"})):
            with self.subTest(tool=tool, ti=ti):
                self.assertPlainAsk(self.ev(tool, **ti))
        self.assertIn(resolve.real(str(self.ws / "CLAUDE.md")).lower(), self.ev("Write", file_path=str(self.ws / "CLAUDE.md"))["why"].lower())

    def test_config_edits_ask_ordinary_chairs_and_deny_oc_fixtures_without_configs(self):
        for chair in ("eng", "desk", "oc", "both", None):
            with self.subTest(chair=chair):
                verdict = self.ev("Edit", chair=chair, file_path=str(self.ws / "AGENTS.md"), old_string="a", new_string="b")
                if chair in ("oc", "both"):
                    self.assertConfigDenied(verdict)
                else:
                    self.assertPlainAsk(verdict)

    def test_live_room_config_edits_ask_ordinary_chairs_and_deny_oc_fixtures(self):
        """Live room-meta paths retain the OC deny; ordinary callers get one plain approval."""
        for name in LIVE_NAMES:
            live = config.REPO / "room" / name
            for chair in ("eng", "desk", "oc", "both", None):
                with self.subTest(file=name, chair=chair):
                    verdict = self.ev("Edit", chair=chair, file_path=str(live), old_string="a", new_string="b")
                    if chair in ("oc", "both"):
                        self.assertConfigDenied(verdict)
                    else:
                        self.assertPlainAsk(verdict)
            with self.subTest(file=name, shell=True):
                self.assertPlainAsk(self.ev("PowerShell", command=f'Set-Content -Path "{live}" -Value x'))
        # a same-named file that is not the live room's is plain code
        self.assertEqual(self.ev("Write", file_path=str(self.ws / "rules.toml"), content="x")["disposition"], "allow")
        self.assertEqual(self.ev("Bash", command="cat room.toml")["disposition"], "allow")

    def test_the_source_trees_rulebook_is_a_live_surface_beside_the_code_roots(self):
        """oc#302 S2c-1: an installed room's code root is not the source tree the next install reads, so both are fenced."""
        source = self.tmp / "src"
        with mock.patch.object(config, "SOURCE_ROOT", source):
            for name in LIVE_NAMES:
                with self.subTest(file=name):
                    self.assertIn(resolve.real(str(source / "room" / name)), rules._meta_paths())
                    self.assertIn(resolve.real(str(config.REPO / "room" / name)), rules._meta_paths())
                    self.assertPlainAsk(self.ev("Edit", file_path=str(source / "room" / name), old_string="a", new_string="b"))

    def test_a_shell_command_reaching_a_config_surface_is_the_same_plain_ask(self):
        for chair in ("eng", "desk"):
            for cmd in ("cat CLAUDE.md", "sed -i s/a/b/ .claude/settings.json", f"type {self.ws}\\AGENTS.md",
                        "Set-Content .codex/config.toml x"):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertPlainAsk(self.ev("Bash", chair=chair, command=cmd))

    def test_a_worktree_copy_is_plain_code_not_a_config_surface(self):
        """oc#267 (REV room:279601): under <project>/_scratch/wt a copy of any config file is code under review."""
        wt = config.PROJECT_DIR / "_scratch" / "wt" / "t1"
        for rel in ("room/rules.toml", "room/rules.py", "room/room.toml", "CLAUDE.md", "AGENTS.md", ".claude/settings.json",
                    ".codex/config.toml", ".mcp.json", "canon_sources.json"):
            with self.subTest(rel=rel):
                v = self.ev("Write", file_path=str(wt / rel), content="x")
                self.assertEqual((v["disposition"], v["rule"]), ("allow", "default"), v)
        self.assertEqual(self.ev("Bash", command=f"cat {(wt / 'CLAUDE.md').as_posix()}")["disposition"], "allow")
        # controls: the same names one directory off the worktree root are not exempt
        for rel in ("_scratch/wtx/CLAUDE.md", "_scratch/other/.claude/settings.json"):
            with self.subTest(control=rel):
                self.assertPlainAsk(self.ev("Write", file_path=str(config.PROJECT_DIR / rel), content="x"))
        self.assertPlainAsk(self.ev("Write", file_path=str(self.ws / "CLAUDE.md"), content="x"))

    def test_a_chair_s_own_scratch_draft_of_an_instruction_file_is_not_a_config_ask(self):
        """orch#90 (orch 556504, revw 556862): CLAUDE.md / AGENTS.md under <project>/_scratch/<calling chair>/ lose only the
        config reason; everything else about the call is judged as ever."""
        own = config.PROJECT_DIR / "_scratch" / "eng"
        for tool, ti in (("Write", {"file_path": str(own / "CLAUDE.md"), "content": "x"}),
                         ("Edit", {"file_path": str(own / "sub" / "AGENTS.md"), "old_string": "a", "new_string": "b"}),
                         ("Bash", {"command": f"sha256sum {(own / 'CLAUDE.md').as_posix()}"})):
            with self.subTest(tool=tool, ti=ti):
                v = self.ev(tool, **ti)
                self.assertEqual((v["disposition"], v["rule"]), ("allow", "default"), v)
        oc_draft = self.ev("Write", chair="oc", file_path=str(config.PROJECT_DIR / "_scratch" / "oc" / "AGENTS.md"), content="x")
        self.assertEqual((oc_draft["disposition"], oc_draft["rule"]), ("allow", "default"), oc_draft)
        self.assertConfigDenied(self.ev("Write", chair="oc", file_path=str(config.PROJECT_DIR / "CLAUDE.md"), content="x"))

    def test_the_draft_lift_admits_nothing_else(self):
        """orch#90 red controls: each still the plain ask."""
        own, home = config.PROJECT_DIR / "_scratch" / "eng", pathlib.Path.home()
        for path in (config.PROJECT_DIR / "CLAUDE.md", config.PROJECT_DIR / "AGENTS.md",          # the live repo root
                     config.PROJECT_DIR / "_scratch" / "other" / "CLAUDE.md",                      # another chair's scratch
                     own / ".claude" / "settings.json", own / ".claude" / "CLAUDE.md", own / ".codex" / "config.toml",
                     own / ".mcp.json", own / ".git" / "hooks" / "AGENTS.md",                     # other config, own folder
                     home / ".claude" / "CLAUDE.md", home / ".codex" / "AGENTS.md"):
            with self.subTest(path=path):
                self.assertPlainAsk(self.ev("Write", file_path=str(path), content="x"))
        self.assertPlainAsk(self.ev("Write", chair=None, file_path=str(own / "CLAUDE.md"), content="x"))
        self.assertPlainAsk(self.ev("Bash", command="echo x > $D/_scratch/eng/CLAUDE.md"))       # through an expansion
        mixed = self.ev("Bash", command=f"sha256sum {(own / 'CLAUDE.md').as_posix()} {(config.PROJECT_DIR / 'CLAUDE.md').as_posix()}")
        self.assertPlainAsk(mixed)
        self.assertIn(resolve.real(str(config.PROJECT_DIR / "CLAUDE.md")).lower(), mixed["why"].lower())
        # a chair whose workspace sits in its own scratch: the instruction files there and above it are live for it
        ws = own / "sub"
        for path in (ws / "CLAUDE.md", own / "AGENTS.md"):
            with self.subTest(workspace_path=path):
                self.assertPlainAsk(self.r.evaluate("Write", {"file_path": str(path), "content": "x"}, str(ws), str(ws), chair="eng"))

    def test_a_linked_draft_folder_or_a_hard_linked_draft_stays_config(self):
        """orch#90: no link on the folder (resolve.same_forms), and a file with a second hard link IS the other file."""
        proj = self.tmp / "proj"
        self.roles["other"] = ("ENG",)
        (proj / "elsewhere").mkdir(parents=True)
        (proj / "_scratch" / "other").mkdir(parents=True)
        live = proj / "elsewhere" / "CLAUDE.md"
        live.write_text("live\n", encoding="utf-8")
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(proj / "_scratch" / "eng"), str(proj / "elsewhere")],
                           check=True, capture_output=True)
        else:
            (proj / "_scratch" / "eng").symlink_to(proj / "elsewhere", target_is_directory=True)   # the POSIX form of a junction
        os.link(live, proj / "_scratch" / "other" / "CLAUDE.md")
        with mock.patch.object(config, "PROJECT_DIR", proj):
            self.assertPlainAsk(self.ev("Write", file_path=str(proj / "_scratch" / "eng" / "CLAUDE.md"), content="x"))
            self.assertPlainAsk(self.ev("Write", chair="other", file_path=str(proj / "_scratch" / "other" / "CLAUDE.md"),
                                        content="x"))
            fresh = self.ev("Write", chair="other", file_path=str(proj / "_scratch" / "other" / "AGENTS.md"), content="x")
            self.assertNotEqual(fresh["class"], "config surface", fresh)            # the positive control in the same tree
        self.assertEqual(live.read_text(encoding="utf-8"), "live\n")

    def test_a_mod_manifest_and_hook_table_are_config_and_code_beside_them_is_not(self):
        """oc room:166690: a mod's manifest and hook table run inside a chair's Claude (was test_mod_manifest's pin)."""
        for rel in ("room/mods/m/.claude-plugin/plugin.json", "room/mods/m/hooks/hooks.json"):
            for chair in ("eng", "desk"):
                with self.subTest(rel=rel, chair=chair):
                    self.assertPlainAsk(self.ev("Write", chair=chair, file_path=str(config.PROJECT_DIR / rel), content="{}\n"))
        for rel in ("room/mods/m/src/tool.ts", "room/mods/m/README.md"):
            with self.subTest(code=rel):
                self.assertEqual(self.ev("Write", chair="desk", file_path=str(config.PROJECT_DIR / rel), content="x")["rule"], "default")

    def test_git_entries_are_config_anywhere(self):
        wt = config.PROJECT_DIR / "_scratch" / "wt" / "t1"
        for path in (wt / ".git", wt / ".git" / "config", wt / ".git" / "hooks" / "pre-push", self.ws / ".git" / "config"):
            with self.subTest(path=str(path)):
                self.assertPlainAsk(self.ev("Write", file_path=str(path), content="x"))

    def test_the_shared_telegram_root_is_a_config_surface_for_writes_and_open_to_reads(self):
        """oc#274 S2 (OC 289572): every room's Telegram spool and ledger sit under <registry dir>\\telegram; a chair's
        mutation of them is the plain ask, a read is free."""
        shared = telegram_route.root()
        for chair in ("eng", "desk", "oc"):
            for p in (shared / "sent.json", shared / "inbox" / "x" / "tsar.json"):
                with self.subTest(chair=chair, path=p.name):
                    v = self.ev("Write", chair=chair, file_path=str(p), content="x")
                    if chair == "oc":
                        self.assertEqual(v["disposition"], "deny", v)         # OC is never routed (oc#267)
                    else:
                        self.assertPlainAsk(v)
        self.assertPlainAsk(self.ev("PowerShell", command=f'Set-Content -Path "{shared / "sent.json"}" -Value x'))
        self.assertEqual(self.ev("Read", file_path=str(shared / "sent.json"))["disposition"], "allow")
        sibling = shared.parent / "telegram_notes.txt"        # a name that merely starts alike is not inside
        # The root sits under the machine dir, outside the workspace: the sibling escalates as any outside write does, and is
        # not the telegram config surface.
        v = self.ev("Write", file_path=str(sibling), content="x")
        self.assertEqual(v["disposition"], "escalate", v)
        self.assertIn(v["class"], ("write outside the tree", "write outside the bound tree"), v)

    def test_a_config_surface_is_still_free_to_READ(self):
        for tool, key in (("Read", "file_path"), ("Grep", "path"), ("Glob", "path")):
            for path in (self.ws / "CLAUDE.md", config.REPO / "room" / "rules.toml"):
                with self.subTest(tool=tool, path=path.name):
                    self.assertEqual(self.ev(tool, **{key: str(path)})["disposition"], "allow")

    def test_a_vendor_config_permission_still_allows_the_direct_edit(self):
        """`configs` and `edit_skills` lift the ask for the vendor files they name, never the live room's own."""
        perms = {"cfg": ("configs",), "skill": ("edit_skills",)}
        r = rules.Rules(config.RULES, roles_of=lambda c: (), permissions_of=lambda c: perms.get(c, ()))
        ev = lambda chair, path: r.evaluate("Write", {"file_path": str(path), "content": "x"}, str(self.ws), str(self.ws),
                                            chair=chair)
        home = pathlib.Path.home()
        self.assertEqual(ev("cfg", home / ".codex" / "config.toml")["class"], "configs")
        self.assertEqual(ev("skill", home / ".claude" / "skills" / "demo" / "SKILL.md")["class"], "edit skills")
        self.assertPlainAsk(ev(None, home / ".codex" / "config.toml"))
        self.assertPlainAsk(ev("cfg", config.REPO / "room" / "rules.toml"))           # the live rulebook stays an ask
        self.assertEqual(ev("cfg", config.STATE / "room.token")["class"], "secret")

    def test_secrets_and_credential_stores_are_denied_to_every_tool_and_every_role(self):
        home = self.tmp / "home"
        stores = [home / ".claude" / ".credentials.json", home / ".codex" / "auth.json", home / ".claude.json",
                  config.STATE / "room.token"]
        for chair in ("eng", "desk", "oc"):
            for p in stores:
                for tool, ti in (("Read", {"file_path": str(p)}), ("Write", {"file_path": str(p), "content": "x"}),
                                 ("Edit", {"file_path": str(p), "old_string": "a", "new_string": "b"})):
                    if chair == "oc" and tool == "Read":
                        continue                    # oc#203: an OC holder's native read is open (the test below)
                    with self.subTest(chair=chair, path=str(p), tool=tool):
                        v = self.ev(tool, chair=chair, **ti)
                        self.assertEqual((v["disposition"], v["class"]), ("deny", "secret"), v)
                        self.assertNotIn("config", v)
            for cmd in ("cat ~/.codex/auth.json", "type %USERPROFILE%\\.claude\\.credentials.json", "cat ~/.claude.json"):
                with self.subTest(chair=chair, cmd=cmd):
                    self.assertEqual(self.ev("Bash", chair=chair, command=cmd)["class"], "secret")

    def test_an_oc_holders_read_grep_and_glob_pass_the_secret_fence_and_nothing_else_does(self):
        """oc#203 (owner room:160705): OC reads secrets, and the fence stays on for every other tool and every other chair."""
        token, tokens = config.STATE / "room.token", config.STATE / "chair_tokens.json"
        for chair in ("oc", "both"):
            for tool, key, path in (("Read", "file_path", token), ("Read", "file_path", tokens),
                                    ("Grep", "path", config.STATE), ("Grep", "path", config.ROOM_HOME),
                                    ("Glob", "path", config.STATE)):
                with self.subTest(chair=chair, tool=tool, path=str(path)):
                    v = self.ev(tool, chair=chair, **{key: str(path)})
                    self.assertEqual(v["disposition"], "allow", v)
        for chair in ("eng", "desk"):
            for tool, key, path in (("Read", "file_path", token), ("Grep", "path", config.STATE),
                                    ("Glob", "path", config.STATE)):
                with self.subTest(chair=chair, tool=tool):
                    self.assertEqual(self.ev(tool, chair=chair, **{key: str(path)})["class"], "secret")
        for tool, key in (("LS", "path"), ("NotebookRead", "notebook_path")):
            with self.subTest(oc_tool=tool):
                self.assertEqual(self.ev(tool, chair="oc", **{key: str(token)})["class"], "secret")
        self.assertEqual(self.ev("Bash", chair="oc", command="cat " + str(token))["class"], "secret")

    def test_no_rules_toml_allow_can_lift_a_secret_or_a_config_ask(self):
        p = self.tmp / "rules.toml"
        p.write_bytes(ALLOW_ALL.encode("utf-8"))
        r = rules.Rules(p, roles_of=lambda c: ("DESK",))
        ev = lambda tool, **ti: r.evaluate(tool, ti, str(self.ws), str(self.ws), chair="desk")
        self.assertEqual(ev("Read", file_path=str(self.tmp / ".codex" / "auth.json"))["disposition"], "deny")
        self.assertPlainAsk(ev("Write", file_path=str(self.ws / "AGENTS.md"), content="x"))
        self.assertPlainAsk(ev("Bash", command="cat AGENTS.md"))


class ConfigLadder(LadderRig):
    """The plain ask through the ladder: one approval allows the call, the asking chair runs it, nothing else is checked."""

    def setUp(self):
        super().setUp()
        self.cfg = self.ws / "CLAUDE.md"
        self.cfg.write_bytes(b"old\n")
        self.roles = {"c1": ("ENG",)}                       # an ordinary chair: no DESK needed to run its approved call

    def approvals(self, ft, path=None):
        wt = str(config.PROJECT_DIR / "_scratch" / "wt" / "t1")
        return Approvals(self.room, rules.Rules(path or config.RULES, roles_of=lambda c: self.roles.get(c, ()),
                                                bound_of=lambda c: [wt]),
                         workspace_of=lambda c: str(self.ws), clock=ft.clock, sleep=ft.sleep, poll_s=1)

    def edit(self, ft, a=None, path=None, tu="cfg1", generation=None, **ti):
        a = a or self.approvals(ft)
        ti = ti or {"old_string": "old", "new_string": "new"}
        payload = {"tool_name": "Edit", "tool_input": {"file_path": str(path or self.cfg), **ti}, "tool_use_id": tu,
                   "cwd": str(self.ws)}
        return a, a.decide("c1", payload, generation=generation)

    def events(self, kind):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == kind]

    def ask_text(self):
        return [e for e in self.log.since(0) if e["kind"] == "ask"][-1]["body"]

    def test_one_oc_approval_allows_and_the_ask_shows_the_exact_call(self):
        _, out = self.edit(FakeTime(on_sleep=lambda: self.answer("approve")))
        self.assertEqual((out["decision"], out["rung"], out["class"]), ("allow", "L2", "config surface"), out)
        text = self.ask_text()
        self.assertIn('"old_string": "old"', text)                     # the exact change, from the one exact() rendering
        self.assertIn('"new_string": "new"', text)
        for gone in ("config grant", "single use", "nonce", "base_sha256", "diff_sha256"):
            self.assertNotIn(gone, text)
        approval = self.events("approval")[-1]["meta"]
        self.assertNotIn("config", approval)                           # no grant on the audit row
        self.assertEqual((approval["class"], approval["rung"], approval["decision"]), ("config surface", "L2", "allow"))

    def test_the_ask_is_stamped_so_the_desk_never_rules_it(self):
        self.edit(FakeTime(on_sleep=lambda: self.answer("approve")))
        ask = [e for e in self.log.since(0) if e["kind"] == "ask"][-1]
        self.assertIs(ask["meta"]["config_grant"], True)
        plain = [e for e in self.log.since(0) if e["kind"] == "ask"]
        self.assertEqual(len(plain), 1)

    def test_a_non_desk_chair_runs_its_own_approved_call(self):
        """oc room:9976 made DESK the executor; since oc#267 the asker is, whoever it is."""
        for roles in (("ENG",), ("ENG", "DESK"), ()):
            with self.subTest(roles=roles):
                self.tearDown(); self.setUp()
                self.roles = {"c1": roles}
                _, out = self.edit(FakeTime(on_sleep=lambda: self.answer("approve")))
                self.assertEqual((out["decision"], out["rung"]), ("allow", "L2"), out)

    def test_a_deny_is_a_deny_and_the_file_is_untouched(self):
        _, out = self.edit(FakeTime(on_sleep=lambda: self.answer("deny")))
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L2"), out)
        self.assertEqual(self.cfg.read_bytes(), b"old\n")

    def test_nothing_is_checked_against_the_file_after_the_approval(self):
        """The old grant refused 'base drift'; the approval is now the whole authorization (oc#267)."""
        def drift_then_approve():
            self.cfg.write_bytes(b"someone else's bytes\n")
            self.answer("approve")
        _, out = self.edit(FakeTime(on_sleep=drift_then_approve))
        self.assertEqual(out["decision"], "allow", out)

    def test_a_shell_command_is_asked_and_allowed_the_same_way(self):
        a = self.approvals(FakeTime(on_sleep=lambda: self.answer("approve")))
        out = a.decide("c1", {"tool_name": "Bash", "tool_input": {"command": "sed -i s/old/new/ CLAUDE.md"},
                              "tool_use_id": "sh1", "cwd": str(self.ws)})
        self.assertEqual((out["decision"], out["rung"], out["class"]), ("allow", "L2", "config surface"), out)
        self.assertIn("sed -i s/old/new/ CLAUDE.md", self.ask_text())

    def test_the_asker_cannot_answer_its_own_config_ask(self):
        _, out = self.edit(FakeTime(on_sleep=lambda: self.answer("approve", author="c1")))
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L4"))

    def test_no_oc_to_ask_is_a_loud_deny(self):
        self.store.set_roster([])
        self.up.up.clear()
        _, out = self.edit(FakeTime())
        self.assertEqual((out["decision"], out["reason"]), ("deny", NO_DECIDER_DENY), out)

    def test_an_ask_too_long_to_show_whole_is_denied_before_it_exists(self):
        """occ Q3: OC approves only what it can read whole. Nothing is cut."""
        _, out = self.edit(FakeTime(), old_string="old", new_string="n" * BODY_CAP)
        self.assertEqual(out["decision"], "deny", out)
        self.assertIn("too long to show", out["reason"])
        self.assertEqual([p for p in (self.root / ARC / "inbox").iterdir()], [])

    def patch_decide(self, a, changes, tu="patch1", generation=None):
        """A Codex patch as the adapter hands it to the ladder (codex._approve): the first check's input is the tool call, the whole
        patch and one check per reached path ride in action_context."""
        checks = []
        for change in changes:
            destination = change["kind"].get("move_path")
            checks.append({"tool_name": "Write", "tool_input": {"file_path": change["path"], "mutation": "move" if destination else change["kind"]["type"]}})
            if destination:
                checks.append({"tool_name": "Write", "tool_input": {"file_path": destination, "mutation": "add"}})
        action = {"method": "item/fileChange/requestApproval", "params": {"grantRoot": None}, "changes": changes, "checks": checks}
        return a.decide("c1", {"tool_name": "Write", "tool_input": checks[0]["tool_input"], "tool_use_id": tu, "cwd": str(self.ws)},
                        generation=generation, action_context=action)

    def test_a_codex_patch_ask_shows_every_change_whole(self):
        """P37-6A R11d: OC approves the whole patch, so its ask names every path, kind and diff (a move never reaches the ask: it is denied at L1), not the first path
        the judge was handed (the escalating change here is the SECOND one)."""
        plain = (self.ws / "notes.txt").as_posix()
        changes = [{"path": plain, "kind": {"type": "add", "move_path": None}, "diff": "-one\n+two\n"},
                   {"path": self.cfg.as_posix(), "kind": {"type": "update", "move_path": None}, "diff": "-old\n+PATCHED\n"}]
        _, out = None, self.patch_decide(self.approvals(FakeTime(on_sleep=lambda: self.answer("approve"))), changes)
        self.assertEqual((out["decision"], out["rung"], out["class"]), ("allow", "L2", "config surface"), out)
        text = self.ask_text()
        for needle in (plain, self.cfg.as_posix(), "-one", "+two", "-old", "+PATCHED", '"type": "add"', '"type": "update"', '"move_path": null'):
            self.assertIn(needle, text)

    def test_a_codex_patch_too_long_to_show_whole_is_denied_before_it_exists(self):
        """P37-6A R11d: no truncation tail. An over-cap patch is denied by name and no ask exists."""
        changes = [{"path": self.cfg.as_posix(), "kind": {"type": "update", "move_path": None}, "diff": "n" * BODY_CAP}]
        out = self.patch_decide(self.approvals(FakeTime()), changes)
        self.assertEqual(out["decision"], "deny", out)
        self.assertIn("too long to show", out["reason"])
        self.assertEqual([p for p in (self.root / ARC / "inbox").iterdir()], [])

    def test_a_worktree_copy_is_never_asked(self):
        wt = config.PROJECT_DIR / "_scratch" / "wt" / "t1"
        ft = FakeTime()
        _, out = self.edit(ft, path=wt / "CLAUDE.md")
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L1"), out)
        self.assertEqual(ft.sleeps, 0)

    # ---- orch#439 / P50-14: a late answer to a config ask is used once by the identical retry ------------------------------
    def asks(self):
        return [e for e in self.log.since(0) if e["kind"] == "ask"]

    def patch(self, diff="-old\n+PATCHED\n", extra=()):
        plain = (self.ws / "notes.txt").as_posix()
        return [{"path": plain, "kind": {"type": "add", "move_path": None}, "diff": "-one\n+two\n"},
                {"path": self.cfg.as_posix(), "kind": {"type": "update", "move_path": None}, "diff": diff}, *extra]

    def test_a_late_approval_is_used_once_by_the_identical_retry(self):
        ft = FakeTime()
        a, first = self.edit(ft, generation=1)
        self.assertEqual((first["decision"], first["rung"]), ("deny", "L4"), first)         # nobody answered inside the hold
        self.answer("approve")
        _, second = self.edit(ft, a=a, tu="cfg2", generation=1)
        self.assertEqual((second["decision"], second["ask"]), ("allow", first["ask"]), second)
        self.assertEqual(len(self.asks()), 1)                                                # it joined, it did not re-ask
        _, third = self.edit(ft, a=a, tu="cfg3", generation=1)
        self.assertEqual((third["decision"], third["rung"]), ("deny", "L4"), third)         # the answer was spent once
        self.assertEqual(len(self.asks()), 2)

    def test_a_successor_generation_redeems_the_late_approval(self):
        ft = FakeTime()
        a, first = self.edit(ft, generation=1)
        self.answer("approve")
        _, second = self.edit(ft, a=a, tu="cfg2", generation=2)
        self.assertEqual((second["decision"], second["ask"]), ("allow", first["ask"]), second)

    def test_an_unknown_generation_neither_creates_nor_redeems_a_join(self):
        ft = FakeTime()
        a, _ = self.edit(ft)                                                                 # no verified caller: nothing is kept
        self.assertEqual(a._val_asks, {})
        self.answer("approve")
        _, again = self.edit(ft, a=a, tu="cfg2")
        self.assertEqual((again["decision"], len(self.asks())), ("deny", 2), again)
        ft2 = FakeTime()
        b, first = self.edit(ft2, generation=1)                                              # a join made by a known caller...
        self.answer("approve")
        _, redeemed = self.edit(ft2, a=b, tu="cfg3")                                         # ...is not redeemed by an unknown one
        self.assertEqual((redeemed["decision"], len(self.asks())), ("deny", 4), redeemed)

    def test_a_changed_call_does_not_join(self):
        ft = FakeTime()
        a, _ = self.edit(ft, generation=1)
        self.answer("approve")
        _, other = self.edit(ft, a=a, tu="cfg2", generation=1, old_string="old", new_string="different")
        self.assertEqual((other["decision"], len(self.asks())), ("deny", 2), other)

    def test_the_key_names_the_chair_the_cwd_and_the_whole_call(self):
        a = self.approvals(FakeTime())
        verdict = {"class": "config surface"}
        payload = {"tool_name": "Edit", "tool_input": {"file_path": str(self.cfg)}, "cwd": str(self.ws)}

        def key(chair="c1", cwd=None, changes=None, tool_input=None):
            return a._join_key(chair, 1, {}, dict(payload, cwd=cwd or str(self.ws)), "Edit",
                               tool_input or payload["tool_input"], verdict, None, changes)
        base = key()
        self.assertEqual(base, key())
        self.assertNotEqual(base, key(chair="c2"))
        self.assertNotEqual(base, key(cwd=str(self.ws.parent)))
        self.assertNotEqual(base, key(tool_input={"file_path": str(self.cfg), "old_string": "a", "new_string": "b"}))
        first_path = {"file_path": self.cfg.as_posix(), "mutation": "update"}
        one = key(changes=self.patch(), tool_input=first_path)
        self.assertNotEqual(one, key(changes=self.patch(diff="-old\n+OTHER\n"), tool_input=first_path))   # same first path, other diff
        self.assertNotEqual(one, key(changes=self.patch(extra=[{"path": (self.ws / "more.txt").as_posix(),
                                                               "kind": {"type": "add", "move_path": None}, "diff": "+x\n"}]),
                                     tool_input=first_path))                                        # a second path
        moved = self.patch()
        moved[1] = dict(moved[1], kind={"type": "update", "move_path": (self.ws / "moved.txt").as_posix()})
        self.assertNotEqual(one, key(changes=moved, tool_input=first_path))                         # a changed move target
        self.assertIsNone(a._join_key("c1", None, {}, payload, "Edit", payload["tool_input"], verdict, None))

    def test_a_deferred_answer_is_not_joined(self):
        ft = FakeTime()
        a, _ = self.edit(ft, generation=1)
        self.answer("deferred")
        _, again = self.edit(ft, a=a, tu="cfg2", generation=1)
        self.assertEqual((again["decision"], len(self.asks())), ("deny", 2), again)

    def test_a_join_older_than_the_ttl_is_dropped(self):
        ft = FakeTime()
        a, _ = self.edit(ft, generation=1)
        self.answer("approve")
        ft.t += CFG_JOIN_TTL_S + 1
        _, late = self.edit(ft, a=a, tu="cfg2", generation=1)
        self.assertEqual((late["decision"], len(self.asks())), ("deny", 2), late)

    def test_a_call_that_policy_now_denies_never_reaches_the_join(self):
        ft = FakeTime()
        a, _ = self.edit(ft, generation=1)
        self.answer("approve")
        deny = {"disposition": "deny", "class": "config surface", "rule": "builtin", "why": "now denied", "to": None}
        with mock.patch.object(a.rules, "evaluate", return_value=deny):
            _, out = self.edit(ft, a=a, tu="cfg2", generation=1)
        self.assertEqual((out["decision"], out["rung"], len(self.asks())), ("deny", "L1", 1), out)
        _, still = self.edit(ft, a=a, tu="cfg3", generation=1)                              # the answer was not spent by the deny
        self.assertEqual((still["decision"], len(self.asks())), ("allow", 1), still)

    def test_an_identical_codex_patch_joins_once_and_a_changed_one_does_not(self):
        ft = FakeTime()
        a = self.approvals(ft)
        first = self.patch_decide(a, self.patch(), generation=1)
        self.assertEqual((first["decision"], first["rung"]), ("deny", "L4"), first)
        self.answer("approve")
        changed = self.patch_decide(a, self.patch(diff="-old\n+OTHER\n"), tu="p2", generation=1)
        self.assertEqual((changed["decision"], len(self.asks())), ("deny", 2), changed)       # same first path, another diff
        self.answer("approve")                                                               # answers the NEWEST ask, the changed patch's
        again = self.patch_decide(a, self.patch(), tu="p3", generation=1)
        self.assertEqual((again["decision"], again["ask"]), ("allow", first["ask"]), again)
        self.assertEqual(len(self.asks()), 2)
        spent = self.patch_decide(a, self.patch(), tu="p4", generation=1)
        self.assertEqual((spent["decision"], len(self.asks())), ("deny", 3), spent)

    def test_a_steward_ask_to_owner_is_joined_only_for_the_owners_late_answer(self):
        ft = FakeTime()
        a = self.approvals(ft)
        with mock.patch.object(Approvals, "_target", return_value="jake"):
            _, first = self.edit(ft, a=a, generation=1)
            self.assertEqual((first["decision"], first["rung"]), ("deny", "L4"), first)
            self.answer("approve", author="oc")                                            # OC's word is not the owner's: no allow
            _, by_oc = self.edit(ft, a=a, tu="cfg2", generation=1)
            self.assertEqual((by_oc["decision"], by_oc["rung"]), ("deny", "L4"), by_oc)    # (the room refuses such an answer; an
            self.assertNotEqual(by_oc["ask"], first["ask"])                                # unrefused one strands the ask: a fresh one)
            self.answer("approve", author="jake")                                          # the owner's late word on the fresh ask
            _, by_owner = self.edit(ft, a=a, tu="cfg3", generation=1)
        self.assertEqual((by_owner["decision"], by_owner["ask"], len(self.asks())), ("allow", by_oc["ask"], 2), by_owner)


class OcOrigin(LadderRig):
    """An OC fixture without configs is denied by the builtin before the ladder sends any ask."""
    ROOM = ('[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n\n'
            '[chairs.c1]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n')

    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(self.ROOM))
        self.addCleanup(roomconfig.freeze, was)
        self.store.set_roster([{"instance": i, "arc": ARC, "status": "idle"} for i in ("oc", "c1")])

    def test_an_oc_config_edit_without_configs_is_denied_at_l1_with_no_ask_sent(self):
        ft = FakeTime()
        policy = rules.Rules(config.RULES, permissions_of=lambda c: ())
        a = Approvals(self.room, policy, workspace_of=lambda c: str(self.ws), clock=ft.clock,
                      sleep=ft.sleep, poll_s=1)
        cfg = self.ws / "CLAUDE.md"
        out = a.decide("oc", {"tool_name": "Edit", "tool_input": {"file_path": str(cfg), "old_string": "a", "new_string": "b"},
                               "tool_use_id": "oc1", "cwd": str(self.ws)})
        verdict = policy.evaluate("Edit", {"file_path": str(cfg), "old_string": "a", "new_string": "b"},
                                  str(self.ws), str(self.ws), chair="oc")
        self.assertEqual((verdict["disposition"], verdict["class"], verdict["rule"]),
                         ("deny", "config surface", "builtin"), verdict)
        self.assertIn(rules.OC_CONFIG_WHY, verdict["why"])
        self.assertEqual((out["decision"], out["rung"], out["reason"]), ("deny", "L1", verdict["why"]), out)
        self.assertEqual(ft.sleeps, 0)
        self.assertEqual(list((self.root / ARC / "inbox").iterdir()), [])
        # control: the same call from an ordinary chair is asked of OC
        def oc_approves():
            ask = [e for e in self.log.since(0) if e["kind"] == "ask" and e["from"] == "c1"][-1]
            self.room.call("oc", "answer", {"ref": ask["id"], "disposition": "approve"})
        ft2 = FakeTime(on_sleep=oc_approves)
        b = Approvals(self.room, rules.Rules(config.RULES), workspace_of=lambda c: str(self.ws), clock=ft2.clock,
                      sleep=ft2.sleep, poll_s=1)
        out = b.decide("c1", {"tool_name": "Edit", "tool_input": {"file_path": str(cfg), "old_string": "a", "new_string": "b"},
                              "tool_use_id": "c11", "cwd": str(self.ws)})
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L2"), out)


if __name__ == "__main__":
    unittest.main()
