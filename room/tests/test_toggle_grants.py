"""Focused verdict pins for the roster's standing grants."""
import os
import pathlib
import tempfile
import unittest

from room import codex, config, roomconfig, rules


class ToggleGrants(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(os.path.realpath(tmp.name))       # /var is a link on macOS
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        self.other = pathlib.Path(os.path.realpath(other.name))
        self.perms = {"holder": (), "other": ()}
        self.r = rules.Rules(config.RULES, roles_of=lambda c: (),
                             permissions_of=lambda c: self.perms.get(c, ()))
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, tool, payload, *, chair="holder", cwd=None):
        return self.r.evaluate(tool, payload, str(cwd or self.ws), str(self.ws), chair=chair)

    def test_shell_push_is_denied_while_named_path_commits_keep_their_grant(self):
        good = "git push --no-follow-tags origin HEAD:refs/heads/main"
        self.assertNotEqual(self.ev("PowerShell", {"command": good})["disposition"], "allow")
        self.perms["holder"] = ("git_push",)
        self.assertEqual(self.ev("PowerShell", {"command": good})["disposition"], "deny")
        self.assertEqual(self.ev("PowerShell", {"command": f"git -C {self.ws.as_posix()} " +
                                                          "push --no-follow-tags origin HEAD:refs/heads/main"})
                         ["disposition"], "deny")
        self.assertEqual(self.ev("PowerShell", {"command": "git commit -m 'one' -- room/x.py"})["disposition"],
                         "allow")
        self.assertEqual(self.ev("PowerShell", {"command": 'git commit -m "one" -- room/x.py'})["disposition"],
                         "allow")
        for cmd in ("git push origin main", "git push --force origin main",
                    "git push --no-follow-tags origin HEAD:refs/heads/main refs/heads/x:refs/heads/y",
                    "git push --no-follow-tags other HEAD:refs/heads/main",
                    "git -c push.followTags=true push --no-follow-tags origin HEAD:refs/heads/main",
                    "git commit --amend -m 'one' -- room/x.py",
                    "git commit --no-verify -m 'one' -- room/x.py",
                    "git commit -m 'one' -- ../other/x.py"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.ev("PowerShell", {"command": cmd})["disposition"], "allow")
        wrong = f"git -C {self.other.as_posix()} push --no-follow-tags origin HEAD:refs/heads/main"
        self.assertEqual(self.ev("PowerShell", {"command": wrong})["disposition"], "deny")
        traversal = f"git -C {self.ws.as_posix()}/other/.. push --no-follow-tags origin HEAD:refs/heads/main"
        self.assertEqual(self.ev("PowerShell", {"command": traversal})["disposition"], "deny")
        self.assertEqual(self.ev("PowerShell", {"command": good}, cwd=self.other)["disposition"], "deny")
        self.perms["holder"] = ()
        self.assertNotEqual(self.ev("PowerShell", {"command": good})["disposition"], "allow")

    def test_git_push_commit_takes_a_message_file_only_under_the_trees_own_scratch(self):
        self.perms["holder"] = ("git_push",)
        (self.ws / "_scratch" / "desk").mkdir(parents=True)
        (self.ws / "_scratch" / "desk" / "msg.txt").write_text("subject\n\nbody\n")
        (self.ws / "msg.txt").write_text("subject\n")
        (self.other / "msg.txt").write_text("subject\n")
        verdict = lambda f: self.ev("PowerShell", {"command": f"git commit -F {f} -- room/x.py"})["disposition"]
        self.assertEqual(verdict("_scratch/desk/msg.txt"), "allow")
        for f in ("msg.txt", "_scratch/desk/../../msg.txt", "_scratch/desk/nope.txt", "'_scratch/desk/msg.txt'"):
            with self.subTest(f=f):
                self.assertEqual(verdict(f), "deny")
        try:
            import _winapi
            _winapi.CreateJunction(str(self.other), str(self.ws / "_scratch" / "link"))
        except (ImportError, OSError) as e:
            self.skipTest(f"no junction on this box: {e}")
        self.assertEqual(verdict("_scratch/link/msg.txt"), "deny")
        self.assertEqual(self.ev("PowerShell", {"command": "git commit -m 'one' -- room/x.py"})["disposition"], "allow")

    def test_skill_and_config_grants_keep_room_and_secret_fences(self):
        home = pathlib.Path.home()
        skill = home / ".claude" / "skills" / "demo" / "SKILL.md"
        vendor = home / ".codex" / "config.toml"
        room_rule = config.REPO / "room" / "rules.toml"
        room_config = config.REPO / "room" / "config.py"
        secret = config.ROOM_HOME / "state" / "room.token"
        payload = lambda path: {"file_path": str(path), "content": "x" * 1000}
        self.perms["holder"] = ("edit_skills",)
        self.assertEqual(self.ev("Write", payload(skill))["disposition"], "allow")
        self.assertNotEqual(self.ev("Write", payload(vendor))["disposition"], "allow")
        self.perms["holder"] = ("configs",)
        self.assertEqual(self.ev("Write", payload(vendor))["disposition"], "allow")
        self.assertNotEqual(self.ev("Write", payload(skill))["disposition"], "allow")
        for path in (room_rule, room_config, secret):
            with self.subTest(path=path):
                self.assertNotEqual(self.ev("Write", payload(path))["disposition"], "allow")

    def test_browser_and_use_disk_require_their_own_grants_and_a_shell_needs_none(self):
        browser = "mcp__chrome-devtools__list_pages"
        self.assertEqual(self.ev(browser, {})["disposition"], "deny")
        self.perms["holder"] = ("browser",)
        self.assertEqual(self.ev(browser, {})["disposition"], "allow")          # oc#273: a held grant allows every call
        # oc#267: full_shell and readonly_shell are gone; a shell command no rule names is allowed with no permission
        self.perms["holder"] = ()
        for cmd in (f"git -C {config.REPO.as_posix()} status", "python -c 'print(1)'", "Get-Date"):
            with self.subTest(cmd=cmd):
                v = self.ev("PowerShell", {"command": cmd})
                self.assertEqual((v["disposition"], v["rule"]), ("allow", "default"), v)
        self.perms["holder"] = ("use_disk",)
        outside = self.other / "file.txt"
        self.assertEqual(self.ev("Write", {"file_path": str(outside), "content": "x"})["class"], "use disk")
        self.perms["holder"] = ()
        self.assertEqual(self.ev("Write", {"file_path": str(outside), "content": "x"})["disposition"], "escalate")

    def test_every_requested_name_is_sealed_and_the_retired_ones_are_gone(self):
        self.assertTrue({"browser", "edit_skills", "git_push", "configs", "use_disk", "delete"}
                        <= set(roomconfig.PERMISSIONS))
        self.assertFalse({"full_shell", "readonly_shell"} & set(roomconfig.PERMISSIONS))
        self.assertEqual(set(roomconfig.RETIRED_PERMISSIONS), {"full_shell", "readonly_shell"})

    def test_a_seat_that_still_names_a_retired_permission_loads_without_it(self):
        """oc#267 (REV room:280247): a stale room.toml must not fail validation at the restart; every other grant stays."""
        cfg = roomconfig.parse('[chairs.eng_x]\nvendor = "claude"\nroles = ["ENG"]\n'
                               'permissions = ["full_shell", "browser", "readonly_shell"]\n')
        self.assertEqual(tuple(cfg.permissions_of("eng_x")), ("browser",))
        with self.assertRaises(roomconfig.RoomConfigError):          # control: an unknown name still refuses by name
            roomconfig.parse('[chairs.eng_x]\nvendor = "claude"\nroles = ["ENG"]\npermissions = ["sudo_all"]\n')

    def test_codex_file_change_uses_the_same_config_and_secret_gate(self):
        self.perms["holder"] = ("configs",)
        calls = []

        def judge(name, tool, payload, cwd, item, *, action_context):
            verdict = self.ev(tool, payload, chair=name, cwd=cwd)
            calls.append((name, tool, payload, cwd, item, action_context,
                          verdict["disposition"], verdict["class"]))
            return {"decision": verdict["disposition"], "rung": "fixture", "why": verdict["why"]}

        chair = codex.CodexChair("holder", self.ws, "http://127.0.0.1:8787/mcp", "fixture-token",
                                 judge, validate=False)
        chair.thread_id, chair.turn_id = "fixture-thread", "fixture-turn"
        params = {"itemId": "edit", "threadId": chair.thread_id, "turnId": chair.turn_id}
        cases = (("config.toml", "accept", "allow", "configs"),
                 ("auth.json", "decline", "deny", "secret"))
        for leaf, decision, disposition, gate in cases:
            with self.subTest(leaf=leaf):
                path = str(pathlib.Path.home() / ".codex" / leaf)
                changes = [{"path": path, "kind": {"type": "update"}, "diff": "-old\n+fixture\n"}]
                chair._changes["edit"] = {"thread": chair.thread_id, "turn": chair.turn_id, "changes": changes}
                count = len(calls)
                self.assertEqual(chair._approve("write", params)[0], decision)
                self.assertEqual(len(calls), count + 1)
                context = {"method": "item/fileChange/requestApproval", "params": params,
                           "changes": changes,
                           "checks": [{"tool_name": "Write", "tool_input": {"file_path": path, "mutation": "update"}}]}
                self.assertEqual(calls[-1], ("holder", "Write", {"file_path": path, "mutation": "update"}, str(self.ws),
                                            "edit", context, disposition, gate))


class PushDenyText(unittest.TestCase):
    """Shell push is denied for every role and permission, with no direct Git fallback."""
    PLAIN = "git push --no-follow-tags origin HEAD:refs/heads/main"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(os.path.realpath(tmp.name))       # /var is a link on macOS
        self.roles, self.perms = (), ()
        self.r = rules.Rules(config.RULES, roles_of=lambda c: self.roles, permissions_of=lambda c: self.perms)

    def ev(self, tool, command):
        return self.r.evaluate(tool, {"command": command}, str(self.ws), str(self.ws), chair="holder")

    def test_every_push_form_is_denied_in_both_shells_with_or_without_authority(self):
        for self.roles in (("DESK",), ("ENG",), ()):
            for self.perms in (("git_push",), ()):
                for tool in ("Bash", "PowerShell"):
                    for command in (self.PLAIN, "git --no-pager push", "git -c x=y push origin main",
                                    f"git -C {self.ws.as_posix()} -C {self.ws.as_posix()} push",
                                    "git push origin main", "git push --force origin main",
                                    "git push origin +main", f"cd {self.ws.as_posix()} && {self.PLAIN}",
                                    f"{self.PLAIN} 2>&1", f"{self.PLAIN} | cat"):
                        with self.subTest(roles=self.roles, perms=self.perms, tool=tool, command=command):
                            v = self.ev(tool, command)
                            self.assertEqual((v["class"], v["disposition"]), ("git push", "deny"), v)
                            self.assertIn("mcp__room__push", v["why"])
                            self.assertNotIn("asking @OC", v["why"])

    def test_holder_desk_diff_passes_to_the_ordinary_rules_and_commits_still_work(self):
        self.roles, self.perms = ("DESK",), ("git_push",)
        for tool in ("Bash", "PowerShell"):
            for command in (f"git --no-pager -C {self.ws.as_posix()} diff --no-textconv --no-ext-diff",
                            f"git -C {self.ws.as_posix()} status"):
                with self.subTest(tool=tool, command=command):
                    v = self.ev(tool, command)
                    self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)
            self.assertEqual(self.ev(tool, "git commit -m 'one' -- room/x.py")["disposition"], "allow")

    def test_codex_shell_approval_uses_the_same_push_deny_and_commit_grant(self):
        self.roles, self.perms = ("DESK",), ("git_push",)

        def judge(name, tool, payload, cwd, item, **kwargs):
            v = self.r.evaluate(tool, payload, cwd, str(self.ws), chair=name)
            return {"decision": v["disposition"], "rung": v["rule"], "reason": v["why"]}

        chair = codex.CodexChair("holder", self.ws, "http://127.0.0.1:8787/mcp", "fixture-token",
                                 judge, validate=False)
        for command, want in ((self.PLAIN, "decline"), ("git --no-pager push", "decline"),
                              ("git commit -m 'one' -- room/x.py", "accept")):
            with self.subTest(command=command):
                answer = chair._approve("shell", {"command": command, "cwd": str(self.ws), "itemId": "fixture"})
                self.assertEqual(answer[0], want)
                if want == "decline":
                    self.assertIn("mcp__room__push", answer[3])


if __name__ == "__main__":
    unittest.main()
