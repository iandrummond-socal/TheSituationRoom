"""spawn.py with the process launch STUBBED. Nothing here starts wt, a shim or a Claude.

    python -m unittest discover -s room/tests -t .
"""
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from unittest import mock

from room import adapter, config, roomconfig, spawn
from room.spawn import SpawnError, spawn_chair

WALLABY = {"type": "stdio", "command": "python.exe", "args": ["librarian.py"], "env": {}}
SPEC = {"chair": "c1", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"},
        "hook_env": {"ROOM_URL": "http://127.0.0.1:8787", "ROOM_CHAIR": "c1", "ROOM_CHAIR_TOKEN": "tok"},
        "model": "claude-opus-5-5[1m]"}
# The WT pane's own shape, asked for as the owner's diagnostic asks for it (oc#16 b2): headless is the default now.
WT = dict(SPEC, terminal=True)


class FakeShim:
    """Stands in for wt + the shim: records argv, then reports in the way the real shim does."""

    def __init__(self, chairs, report=True, exit_code=None, nonce=None, pipe=False):
        self.chairs, self.report, self.exit_code, self.nonce, self.pipe = chairs, report, exit_code, nonce, pipe
        self.argv = None

    def __call__(self, argv):
        self.argv = argv
        if not self.report:
            return
        chair = argv[argv.index("--chair") + 1]
        nonce = self.nonce or argv[argv.index("--nonce") + 1]
        (pathlib.Path(argv[argv.index("--dir") + 1]) / "shim.json").write_text(json.dumps(
            {"chair": chair, "nonce": nonce, "shim_pid": 111, "shim_created": 1111, "child_pid": 222,
             "child_created": 2222, "exit_code": self.exit_code,
             **({"pipe": argv[argv.index("--pipe") + 1]} if self.pipe else {})}), encoding="utf-8")


class LateShim(FakeShim):
    """Reports in `after` seconds late, from a thread: the slow launch that tonight outlived its deadline (oc _560)."""

    def __init__(self, chairs, after, pipe=False):
        super().__init__(chairs, pipe=pipe)
        self.after = after

    def __call__(self, argv):
        self.argv = argv
        threading.Timer(self.after, FakeShim.__call__, args=(self, argv)).start()


class Spawn(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.chairs = pathlib.Path(self._tmp.name)
        self.hooks = (self.chairs / "hook_pretooluse.py", self.chairs / "hook_posttooluse.py")
        for h in self.hooks:
            h.write_text("", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def go(self, spec=SPEC, **kw):
        kw.setdefault("launch", FakeShim(self.chairs))
        kw.setdefault("hooks", self.hooks)
        return spawn_chair(dict(spec), claude=r"C:\bin\claude.exe", python=r"C:\py\python.exe",
                           wallaby=WALLABY, chairs=self.chairs, report_timeout=kw.pop("report_timeout", 2), **kw), kw["launch"]

    # ---- a shim that reports in after the deadline is reaped, not left running (oc _560) ----
    def test_a_late_shim_is_stopped_not_orphaned(self):
        stopped = []
        with self.assertRaises(SpawnError) as c:
            self.go(dict(SPEC, generation=2), launch=LateShim(self.chairs, 0.6), report_timeout=0.3, reap_grace=5,
                    reap_stop=stopped.append)
        self.assertIn("never reported in", c.exception.detail)
        for t in [t for t in threading.enumerate() if t.name == "reap-c1.g2"]:
            t.join(6)
        self.assertEqual(len(stopped), 1)
        self.assertEqual((stopped[0]["key"], stopped[0]["shim"]["pid"], stopped[0]["child"]["pid"]), ("c1.g2", 111, 222))

    def test_spawn_chair_launches_an_oc_spec_without_chrome_and_any_other_with_it(self):
        for spec, flag, other in ((dict(SPEC, chrome=False), "--no-chrome", "--chrome"), (SPEC, "--chrome", "--no-chrome")):
            with self.subTest(flag=flag):
                echo, launch = self.go(dict(spec, generation=7))
                self.assertEqual((launch.argv.count(flag), launch.argv.count(other)), (1, 0))
                self.assertEqual(echo["argv"], launch.argv)

    def test_a_late_shims_handle_carries_the_pipe_it_reported(self):
        stopped, launch = [], LateShim(self.chairs, 0.6, pipe=True)
        with self.assertRaises(SpawnError):
            self.go(dict(SPEC, generation=6), launch=launch, report_timeout=0.3, reap_grace=5, reap_stop=stopped.append)
        for t in [t for t in threading.enumerate() if t.name == "reap-c1.g6"]:
            t.join(6)
        self.assertEqual([h["pipe"] for h in stopped], [launch.argv[launch.argv.index("--pipe") + 1]])

    def test_a_restored_seating_handle_keeps_its_pipe_whole(self):
        pipe = r"\\.\pipe\room-tsar-chair-c1.g8"
        runtime = {"key": "c1.g8", "generation": 8, "dir": "x", "pipe": pipe}
        self.assertEqual(spawn.handle_of({"chair": "c1", "runtime": runtime}), runtime)
        self.assertNotIn("pipe", spawn.handle_of({"chair": "c1"}))       # a row from before generations: the legacy name

    def test_a_shim_that_never_reports_leaves_nothing_to_stop(self):
        stopped = []
        with self.assertRaises(SpawnError):
            self.go(dict(SPEC, generation=3), launch=FakeShim(self.chairs, report=False), report_timeout=0.2, reap_grace=0.4,
                    reap_stop=stopped.append)
        for t in [t for t in threading.enumerate() if t.name == "reap-c1.g3"]:
            t.join(3)
        self.assertEqual(stopped, [])

    # ---- the shim's pipe is room-qualified: two rooms seating one chair and generation must not share a name ----
    def test_the_shim_is_told_a_pipe_named_for_this_room_in_both_host_paths(self):
        for terminal in (False, True):
            with self.subTest(terminal=terminal):
                echo, launch = self.go(dict(SPEC, generation=2, **({"terminal": True} if terminal else {})))
                want = r"\\.\pipe\room-" + config.PROJECT + "-chair-c1.g2"
                self.assertEqual(launch.argv.count("--pipe"), 1)
                self.assertEqual(launch.argv[launch.argv.index("--pipe") + 1], want)

    def test_the_handle_carries_the_pipe_the_shim_reported_and_none_when_it_reported_none(self):
        echo, launch = self.go(dict(SPEC, generation=4), launch=FakeShim(self.chairs, pipe=True))
        self.assertEqual(echo["runtime"]["pipe"], launch.argv[launch.argv.index("--pipe") + 1])
        old, _ = self.go(dict(SPEC, generation=5))                  # a shim that predates the field reports no pipe
        self.assertNotIn("pipe", old["runtime"])

    def test_build_argv_gives_a_shim_no_pipe_without_a_room_and_refuses_a_bad_room_id(self):
        files = {"settings": "s", "mcp_config": "m"}
        argv = spawn.build_argv("c1", "C:/d", "C:/w", files, "sid", None, "claude", "python", "n", "c1.g1", model="m")
        self.assertNotIn("--pipe", argv)
        for bad in ("", "Tsar", "a-b"):
            with self.subTest(room=bad), self.assertRaises(Exception):
                spawn.build_argv("c1", "C:/d", "C:/w", files, "sid", None, "claude", "python", "n", "c1.g1", model="m", room=bad)

    # ---- oc#16 b2 (P5-7, oc room:26960): Terminal off by default ----
    def test_a_chair_is_headless_by_default(self):
        self.assertIs(spawn.HEADLESS, True)
        echo, _ = self.go()
        self.assertEqual((echo["headless"], echo["wt_window"]), (True, None))
        self.assertIn("--headless", echo["argv"])
        self.assertNotIn("wt.exe", echo["argv"][0])

    def test_terminal_true_gives_this_spawn_a_wt_pane(self):
        echo, _ = self.go(dict(SPEC, terminal=True))
        self.assertEqual((echo["headless"], echo["argv"][0]), (False, "wt.exe"))
        self.assertNotIn("--headless", echo["argv"])

    def test_the_terminal_flag_is_not_persisted(self):
        """The owner's diagnostic is one spawn's: the next spec without it is headless again, and nothing is written."""
        self.go(dict(SPEC, terminal=True))
        echo, _ = self.go()
        self.assertIs(echo["headless"], True)
        self.assertNotIn("terminal", echo)
        home = self.chairs / SPEC["chair"]
        written = " ".join(p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("*.json"))
        self.assertNotIn('"terminal"', written)

    def test_a_malformed_terminal_flag_is_refused_by_name(self):
        for bad in ("yes", 1, 0.5):
            with self.subTest(bad=bad), self.assertRaises(SpawnError) as c:
                spawn.validate(dict(SPEC, terminal=bad))
            self.assertIn("terminal", c.exception.detail)

    # ---- refusals, each by name ----
    def test_unknown_key_refused_by_name(self):
        with self.assertRaises(SpawnError) as c:
            self.go(dict(SPEC, profile="away"))
        self.assertIn("'profile'", c.exception.detail)

    def test_bad_fields_refused(self):
        for bad, word in ((dict(SPEC, chair="c 1"), "chair"),
                          (dict(SPEC, room_mcp={"url": "http://evil.example/mcp"}), "room_mcp"),
                          (dict(SPEC, room_mcp=dict(SPEC["room_mcp"], token="x")), "room_mcp"),
                          (dict(SPEC, room_mcp=dict(SPEC["room_mcp"], headers={"Authorization": "Bearer x"})), "headers"),   # S3b: gone, by name
                          (dict(SPEC, hook_env={"A": 1}), "hook_env"),
                          (dict(SPEC, resume="not-a-uuid"), "resume"),
                          (dict(SPEC, workspace="relative\\dir"), "workspace")):
            with self.subTest(word=word), self.assertRaises(SpawnError) as c:
                self.go(bad)
            self.assertIn(word, c.exception.detail)

    def test_missing_hook_refused_by_name_before_anything_launches(self):
        fake = FakeShim(self.chairs)
        with self.assertRaises(SpawnError) as c:
            self.go(launch=fake, hooks=(self.hooks[0], self.chairs / "hook_posttooluse_MISSING.py"))
        self.assertIn("hook missing", c.exception.detail)
        self.assertIn("hook_posttooluse_MISSING.py", c.exception.detail)
        self.assertIsNone(fake.argv, "launched despite a missing hook")
        self.assertFalse((self.chairs / "c1").exists(), "wrote chair files despite a missing hook")

    def test_url_that_only_looks_loopback_is_refused(self):
        # occ F4: the prefix check admitted userinfo, which ships the chair's token off the box
        for url in ("http://127.0.0.1:1234@evil.example/mcp", "http://127.0.0.1.evil.example:80/", "https://127.0.0.1:8787/mcp",
                    "http://127.0.0.1/mcp", "http://localhost:8787/mcp"):
            with self.subTest(url=url), self.assertRaises(SpawnError) as c:
                self.go(dict(SPEC, room_mcp={"url": url}))
            self.assertIn("room_mcp.url", c.exception.detail)

    def test_trailing_newline_is_not_a_chair_or_a_session(self):
        # occ F3: re.match with $ admitted "c1\n"
        for bad in (dict(SPEC, chair="c1\n"), dict(SPEC, resume=str(uuid.uuid4()) + "\n")):
            with self.assertRaises(SpawnError):
                self.go(bad)

    def test_stub_naming_the_real_root_explicitly_is_refused(self):
        # cc1's review F1: the guard judged the keyword, so chairs=CHAIRS walked straight past it
        with self.assertRaises(SpawnError) as c:
            spawn_chair(dict(SPEC), launch=FakeShim(self.chairs), claude="c", python="p", wallaby=WALLABY,
                        hooks=self.hooks, chairs=str(spawn.CHAIRS))
        self.assertIn("chairs=", c.exception.detail)

    def test_stub_with_a_workspace_outside_its_root_is_refused(self):
        # cc1's review F3: the stub path must not create directories outside the test root
        outside = pathlib.Path(tempfile.gettempdir()) / "cc2-never-created-ws"
        with self.assertRaises(SpawnError) as c:
            self.go(dict(SPEC, workspace=str(outside)))
        self.assertIn("workspace", c.exception.detail)
        self.assertFalse(outside.exists())

    def test_settings_name_exactly_the_hooks_that_were_checked(self):
        # cc1's review F2: the guard and the settings could name different files
        echo, _ = self.go()
        s = json.loads(pathlib.Path(echo["files"]["settings"]).read_text(encoding="utf-8"))
        named = [s["hooks"][e][0]["hooks"][0]["command"] for e in ("PreToolUse", "PostToolUse")]
        for cmd, hook in zip(named, self.hooks):
            self.assertIn(str(hook), cmd)

    def test_stub_on_the_real_root_is_refused(self):
        # occ F5: a stubbed launch on the default root would rotate a LIVE chair's inject.key
        with self.assertRaises(SpawnError) as c:
            spawn_chair(dict(SPEC), launch=FakeShim(self.chairs), claude="c", python="p", wallaby=WALLABY, hooks=self.hooks)
        self.assertIn("chairs=", c.exception.detail)

    def test_shim_gets_the_chair_dir(self):
        # occ shim F1: the override reaches the shim on argv
        echo, fake = self.go()
        self.assertEqual(fake.argv[fake.argv.index("--dir") + 1], str(self.chairs / "c1"))

    def test_semicolon_in_argv_refused(self):
        ws = str(self.chairs / "c1" / "a;b")
        with self.assertRaises(SpawnError) as c:
            self.go(dict(WT, workspace=ws))                    # wt splits on ';': the WT pane's check
        self.assertIn("';'", c.exception.detail)

    # ---- the argv ----
    def test_argv_is_separate_elements(self):
        echo, fake = self.go(WT)
        argv = fake.argv
        self.assertEqual(argv[:4], ["wt.exe", "-w", "room", "new-tab"])
        self.assertEqual(argv, echo["argv"])
        vendor = argv[argv.index("--", argv.index("--nonce")) + 1:]
        self.assertEqual(vendor[0], r"C:\bin\claude.exe")
        # every flag and its value are their own elements; nothing is a joined command line
        for flag, value in (("-n", f"c1.{config.PROJECT}"), ("--model", "claude-opus-5-5[1m]"), ("--permission-mode", "dontAsk"), ("--disallowedTools", "AskUserQuestion"), ("--allowedTools", "mcp__room__*"),
                            ("--settings", echo["files"]["settings"]), ("--mcp-config", echo["files"]["mcp_config"])):
            self.assertEqual(vendor[vendor.index(flag) + 1], value, flag)
        self.assertIn("--strict-mcp-config", vendor)
        # oc#17: Chrome is named on, never off, and no allowedTools entry covers the browser or the librarian
        self.assertIn("--chrome", vendor)
        self.assertNotIn("--no-chrome", vendor)
        self.assertEqual([vendor[i + 1] for i, a in enumerate(vendor) if a == "--allowedTools"], ["mcp__room__*"])
        # The owner's setup loads (oc room:4918): nothing on the launch narrows the setting sources or turns off the owner's skills
        self.assertNotIn("--setting-sources", vendor)
        self.assertNotIn("--disable-slash-commands", vendor)
        # A joined element is whitespace next to a dash: "--settings C:\p", "claude.exe -n c1", "a --b".
        # Paths may hold spaces, so only whitespace ADJACENT to a dash counts as a join.
        joined = [a for a in argv if re.search(r"(^-\S*\s)|(\s-)", a)]
        self.assertEqual(joined, [], "a joined command line slipped in")

    def test_the_join_guard_catches_every_join_shape(self):
        # the guard above must fail on each shape occ named, or it proves nothing
        pat = re.compile(r"(^-\S*\s)|(\s-)")
        for bad in (r"--settings C:\p\s.json", "claude.exe -n c1", "x --strict-mcp-config"):
            self.assertTrue(pat.search(bad), bad)
        for ok in (r"C:\Program Files\Python313\python.exe", "room c1", "mcp__room__*"):
            self.assertFalse(pat.search(ok), ok)

    def test_fresh_spawn_assigns_session_id(self):
        echo, fake = self.go()
        self.assertEqual(echo["action"], "spawn")
        uuid.UUID(echo["session_id"])
        self.assertEqual(fake.argv[fake.argv.index("--session-id") + 1], echo["session_id"])
        self.assertNotIn("--resume", fake.argv)

    def test_resume_passes_resume(self):
        sid = str(uuid.uuid4())
        echo, fake = self.go(dict(SPEC, resume=sid))
        self.assertEqual((echo["action"], echo["session_id"]), ("resume", sid))
        self.assertEqual(fake.argv[fake.argv.index("--resume") + 1], sid)
        self.assertNotIn("--session-id", fake.argv)

    # ---- the files ----
    def test_chair_files(self):
        echo, _ = self.go()
        s = json.loads(pathlib.Path(echo["files"]["settings"]).read_text(encoding="utf-8"))
        for event, script in (("PreToolUse", "hook_pretooluse.py"), ("PostToolUse", "hook_posttooluse.py")):
            h = s["hooks"][event][0]
            self.assertEqual(h["matcher"], "*")
            self.assertEqual(h["hooks"][0]["timeout"], 300)
            self.assertIn(script, h["hooks"][0]["command"])
            self.assertNotIn("async", h["hooks"][0])
        self.assertEqual(s["env"], {**SPEC["hook_env"], "ROOM_CHAIR_DIR": str(self.chairs / "c1")})
        self.assertIn("statusline", s["statusLine"]["command"])
        self.assertNotIn("autoMemoryEnabled", s)              # The owner's own setting decides it (room:4918)
        self.assertIs(s["remoteControlAtStartup"], False)
        self.assertIn(echo["files"]["status"], s["statusLine"]["command"])
        m = json.loads(pathlib.Path(echo["files"]["mcp_config"]).read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(set(m), {"room", "tsar"})
        # S3b: the stdio shim, no URL and no token in the file; the settings env above is what reaches it
        self.assertEqual(m["room"], {"type": "stdio", "command": r"C:\py\python.exe", "args": [str(spawn.ROOM / "chair_mcp.py")]})
        self.assertNotIn("tok", json.dumps(m["room"]))
        self.assertEqual(m["tsar"], WALLABY)
        self.assertEqual(len((self.chairs / "c1" / "inject.key").read_text(encoding="ascii")), 64)
        self.assertTrue((self.chairs / "c1" / "work").is_dir(), "the default workspace is _scratch\\chairs\\<id>\\work")

    def test_the_canon_entry_is_read_by_the_tsar_key_only(self):
        """orch#96: the old key alone is no canon entry; a chair would boot blind, so the spawn refuses by name."""
        with tempfile.TemporaryDirectory() as home:
            (pathlib.Path(home) / ".claude.json").write_text(json.dumps(
                {"mcpServers": {"wallaby-canon": WALLABY}}), encoding="utf-8")
            with mock.patch.object(pathlib.Path, "home", return_value=pathlib.Path(home)):
                with self.assertRaisesRegex(SpawnError, "no user-level 'tsar' MCP server"):
                    spawn.find_wallaby()
                (pathlib.Path(home) / ".claude.json").write_text(json.dumps(
                    {"mcpServers": {"wallaby-canon": {}, "tsar": WALLABY}}), encoding="utf-8")
                self.assertEqual(spawn.find_wallaby(), WALLABY)

    # ---- generations (W1): two occupants of one chair share nothing below the chair but its workspace ----
    def test_two_generations_of_one_chair_get_their_own_everything(self):
        e1, f1 = self.go(dict(WT, generation=1))
        key1 = (self.chairs / "c1" / "g1" / "inject.key").read_text(encoding="ascii")
        e2, f2 = self.go(dict(WT, generation=2))
        r1, r2 = e1["runtime"], e2["runtime"]
        self.assertEqual((r1["key"], r2["key"]), ("c1.g1", "c1.g2"))
        self.assertEqual((r1["dir"], r2["dir"]), (str(self.chairs / "c1" / "g1"), str(self.chairs / "c1" / "g2")))
        # the handle carries a pipe only when its shim reported one (this FakeShim reports none)
        self.assertEqual(set(r1), {"key", "generation", "dir", "shim", "child"})
        # the successor's spawn never rotates the predecessor's key or overwrites its report
        self.assertEqual((self.chairs / "c1" / "g1" / "inject.key").read_text(encoding="ascii"), key1)
        self.assertNotEqual(key1, (self.chairs / "c1" / "g2" / "inject.key").read_text(encoding="ascii"))
        self.assertTrue((self.chairs / "c1" / "g1" / "shim.json").exists())
        for argv, g in ((f1.argv, "g1"), (f2.argv, "g2")):
            vendor = argv[argv.index("--", argv.index("--nonce")) + 1:]
            self.assertEqual(argv[argv.index("--title") + 1], f"room c1 {g}")
            self.assertEqual(argv[argv.index("--key") + 1], f"c1.{g}")
            self.assertEqual(argv[argv.index("--chair") + 1], "c1")                # the chair stays the chair
            self.assertEqual(vendor[vendor.index("-n") + 1], f"c1.{g}.{config.PROJECT}")
        self.assertEqual(e1["workspace"], e2["workspace"])                             # one shared tree
        self.assertEqual(e1["workspace"], str(self.chairs / "c1" / "work"))
        s2 = json.loads(pathlib.Path(e2["files"]["settings"]).read_text(encoding="utf-8"))
        self.assertEqual(s2["env"]["ROOM_CHAIR_DIR"], r2["dir"])
        self.assertEqual(s2["env"]["ROOM_CHAIR"], "c1")
        self.assertEqual((r2["shim"], r2["child"]), ({"pid": 111, "created": 1111}, {"pid": 222, "created": 2222}))

    def test_without_a_generation_the_launch_is_todays(self):
        echo, fake = self.go(WT)
        self.assertNotIn("--key", fake.argv)
        self.assertEqual(fake.argv[fake.argv.index("--title") + 1], "room c1")
        self.assertEqual(fake.argv[fake.argv.index("--dir") + 1], str(self.chairs / "c1"))
        self.assertEqual((echo["runtime"]["key"], echo["runtime"]["dir"]), ("c1", str(self.chairs / "c1")))

    def test_a_remote_name_names_the_session_and_nothing_else(self):
        """oc room:144958: the seat label names the session for the owner's Remote Control list, fresh or resumed. The key
        still names the tab, the pipe and the files; with no remote_name the key names the session, as before. Either
        way the daemon's room id (oc#359) is the last dotted part."""
        vendor = lambda argv: argv[argv.index("--", argv.index("--nonce")) + 1:]
        for extra in ({}, {"resume": str(uuid.uuid4())}):
            with self.subTest(resume=bool(extra)):
                echo, fake = self.go(dict(WT, generation=3, remote_name="ENG_cc1.g3", **extra))
                self.assertEqual(vendor(fake.argv)[vendor(fake.argv).index("-n") + 1], f"ENG_cc1.g3.{config.PROJECT}")
                self.assertEqual((fake.argv[fake.argv.index("--key") + 1], fake.argv[fake.argv.index("--title") + 1],
                                  echo["runtime"]["key"]), ("c1.g3", "room c1 g3", "c1.g3"))
        _, fake = self.go(dict(WT, generation=3))
        self.assertEqual(vendor(fake.argv)[vendor(fake.argv).index("-n") + 1], f"c1.g3.{config.PROJECT}")

    def test_the_session_name_carries_the_room_id_and_two_rooms_never_read_alike(self):
        """oc#359: one suffix site, vendor_argv, shared by pane, headless and stream; refused, never truncated."""
        files = {"settings": "s", "mcp_config": "m"}
        name = lambda room, remote=None, **kw: (lambda v: v[v.index("-n") + 1])(
            spawn.vendor_argv("claude", "sid", None, files, "c1.g3", "m", remote, room=room, **kw))
        self.assertEqual(name("tsar", "ENG_cc1.g3"), "ENG_cc1.g3.tsar")
        self.assertEqual(name("tsar"), "c1.g3.tsar")                      # no label: the key, still suffixed
        self.assertNotEqual(name("tsar"), name("site"))
        self.assertEqual(name(None, "ENG_cc1.g3"), "ENG_cc1.g3")           # no room: today's name
        self.assertEqual(name("r" * 64, "x" * 64), "x" * 64 + "." + "r" * 64)      # the ceiling itself is allowed
        for bad in ("", "Tsar", "a-b", "a.b", "r" * 65):
            with self.subTest(room=bad), self.assertRaises(SpawnError):
                name(bad, "ENG_cc1.g3")
        with self.assertRaises(SpawnError):                                # a name that cannot be a session name
            name("tsar", "x" * 65 + " y")
        with self.assertRaises(SpawnError) as c:
            name("r" * 64, "x" * 66)                                       # over the 129 ceiling: refused, not cut
        self.assertIn("129", c.exception.detail)

    def test_a_bad_remote_name_is_refused_by_name(self):
        for bad in ("", "ENG cc1", "a;b", "x" * 65, 7, ["ENG_cc1"]):
            with self.subTest(bad=bad), self.assertRaises(SpawnError) as c:
                self.go(dict(SPEC, remote_name=bad))
            self.assertIn("remote_name", c.exception.detail)

    def test_a_bad_generation_is_refused_by_name(self):
        for bad in (0, -1, "2", True, 1.5):
            with self.subTest(bad=bad), self.assertRaises(SpawnError) as c:
                self.go(dict(SPEC, generation=bad))
            self.assertIn("generation", c.exception.detail)

    def test_handle_of(self):
        rt = {"key": "c1.g3", "dir": "x"}
        self.assertIs(spawn.handle_of({"chair": "c1", "runtime": rt}), rt)
        legacy = spawn.handle_of({"chair": "c1", "session_id": "s"}, chairs=self.chairs)
        self.assertEqual(legacy, {"key": "c1", "dir": str(self.chairs / "c1"), "generation": None})

    def test_the_occupant_formats_have_one_owner(self):
        self.assertEqual((spawn.key("c1", 7), spawn.key("c1", None), spawn.prev("c1")), ("c1.g7", "c1", "c1.prev"))
        self.assertEqual((spawn.parse("c1.g7"), spawn.parse("c1"), spawn.parse("c1.gx")), (("c1", 7), ("c1", None), ("c1.gx", None)))
        for chair, g in (("c1", 1), ("x-2", 12), ("c_9", None)):
            self.assertEqual(spawn.parse(spawn.key(chair, g)), (chair, g))

    def test_a_restored_layout_names_the_wt_window(self):
        echo, fake = self.go(dict(WT, window="room-2"))
        self.assertEqual(fake.argv[:4], ["wt.exe", "-w", "room-2", "new-tab"])
        self.assertEqual(echo["wt_window"], "room-2")
        _, plain = self.go(WT)
        self.assertEqual(plain.argv[2], "room")                                      # no window: the room's own
        for bad in ("room 2", "a;b", "", 7):
            with self.subTest(bad=bad), self.assertRaises(SpawnError) as c:
                self.go(dict(SPEC, window=bad))
            self.assertIn("window", c.exception.detail)

    def test_a_chair_never_registers_remote_control(self):
        echo, _ = self.go(dict(SPEC, generation=1))
        s = json.loads(pathlib.Path(echo["files"]["settings"]).read_text(encoding="utf-8"))
        self.assertIs(s["disableRemoteControl"], True)
        self.assertIs(s["remoteControlAtStartup"], False)

    # ---- the echo is what happened, or it is an error ----
    def test_echo_carries_the_shims_report(self):
        echo, _ = self.go(WT)
        self.assertEqual((echo["pid"], echo["child_pid"], echo["wt_window"]), (111, 222, "room"))

    def test_never_reported_is_an_error_not_an_echo(self):
        with self.assertRaises(SpawnError) as c:
            self.go(launch=FakeShim(self.chairs, report=False), report_timeout=0.5)
        self.assertIn("never reported", c.exception.detail)
        self.assertIsNone(c.exception.echo["pid"])

    def test_a_stale_report_does_not_count(self):
        with self.assertRaises(SpawnError):
            self.go(launch=FakeShim(self.chairs, nonce="from-an-earlier-spawn"), report_timeout=0.5)

    def test_vendor_exiting_at_once_is_an_error(self):
        with self.assertRaises(SpawnError) as c:
            self.go(launch=FakeShim(self.chairs, exit_code=1))
        self.assertIn("code 1", c.exception.detail)

    def test_launch_failure_is_named(self):
        def boom(argv):
            raise FileNotFoundError("wt.exe")
        with self.assertRaises(SpawnError) as c:
            self.go(launch=boom)
        self.assertIn("wt.exe", c.exception.detail)


class ErrorShim(FakeShim):
    """A headless shim that failed before its vendor ran: its report is its only word (piece 1's error path)."""

    def __call__(self, argv):
        self.argv = argv
        (pathlib.Path(argv[argv.index("--dir") + 1]) / "shim.json").write_text(json.dumps(
            {"chair": "c1", "nonce": argv[argv.index("--nonce") + 1], "headless": True,
             "error": "ShimError: CreatePseudoConsole returned HRESULT 0x80070057", "exit_code": 1}), encoding="utf-8")


class Headless(unittest.TestCase):
    """Piece 2 (oc _712): the shim launched directly, detached, no Windows Terminal. The launch is still stubbed here;
    HeadlessLaunch below runs it for real with a Python vendor."""
    setUp, tearDown, go = Spawn.setUp, Spawn.tearDown, Spawn.go          # Spawn's fixtures, not its tests

    def test_the_default_is_headless_now_that_the_screen_view_ships(self):
        """oc _712 held the switch OFF until the page drew the feed. The Screen view ships, so oc#16 b2 turns it ON
        (P5-7, oc room:26960); the WT pane is the owner's one-spawn diagnostic."""
        self.assertTrue(spawn.HEADLESS)
        echo, fake = self.go()
        self.assertEqual((fake.argv[0], echo["headless"]), (r"C:\py\python.exe", True))

    def test_the_headless_argv_is_the_shim_itself_with_no_terminal(self):
        echo, fake = self.go(headless=True)
        argv = fake.argv
        self.assertNotIn("wt.exe", argv)
        self.assertEqual(argv[:6], [r"C:\py\python.exe", str(spawn.SHIM), "--headless", "--size", spawn.HEADLESS_SIZE,
                                    "--chair"])
        vendor = argv[argv.index("--", argv.index("--nonce")) + 1:]
        self.assertEqual(vendor[0], r"C:\bin\claude.exe")
        self.assertEqual((echo["headless"], echo["wt_window"], echo["pid"]), (True, None, 111))
        self.assertEqual(echo["runtime"]["shim"], {"pid": 111, "created": 1111})

    def test_a_layouts_window_is_accepted_and_named_as_ignored(self):
        echo, fake = self.go(dict(SPEC, window="room-2"), headless=True)
        self.assertEqual((echo["wt_window"], echo["window_ignored"]), (None, "room-2"))
        self.assertNotIn("room-2", fake.argv)

    def test_a_shim_that_failed_says_why_at_once(self):
        with self.assertRaises(SpawnError) as c:
            self.go(launch=ErrorShim(self.chairs), headless=True)
        self.assertIn("failed before its vendor ran", c.exception.detail)
        self.assertIn("0x80070057", c.exception.detail)

    def test_no_report_names_the_err_file_not_a_terminal_window(self):
        stopped = []
        with self.assertRaises(SpawnError) as c:
            self.go(launch=FakeShim(self.chairs, report=False), headless=True, report_timeout=0.3, reap_grace=0.3,
                    reap_stop=stopped.append)
        self.assertIn("shim.err", c.exception.detail)
        self.assertNotIn("Terminal window", c.exception.detail)

    def test_the_launch_is_detached_with_no_window_and_no_pipes(self):
        seen = {}

        class Proc:
            pass

        def fake_popen(argv, **kw):
            seen.update(kw, argv=argv)
            return Proc()
        err = self.chairs / "shim.err"
        from unittest import mock
        with mock.patch.object(spawn.subprocess, "Popen", fake_popen):
            spawn._launch_headless(["python", "shim.py"], err)
        flags = seen.get("creationflags")
        if sys.platform == "win32":
            for f in (spawn.DETACHED_PROCESS, spawn.CREATE_NEW_PROCESS_GROUP, spawn.CREATE_NO_WINDOW):
                self.assertTrue(flags & f, hex(f))
        else:
            self.assertTrue(seen["start_new_session"], "POSIX detaches the shim with a new session, not creation flags")
        self.assertEqual(seen["stdin"], subprocess.DEVNULL)
        self.assertTrue(err.exists(), "stdout and stderr go to the generation's shim.err")


class HeadlessLaunch(unittest.TestCase):
    """The REAL direct launch (`_launch_headless`) of the REAL shim, argv from `build_argv(headless=True)`, with a Python
    stand-in for the vendor. Zero tokens, no window. Every process it starts is stopped by identity in cleanup."""

    CHILD = ("import sys\n"
             "win = sys.platform == 'win32'\n"
             "o = open('CONOUT$','w',encoding='utf-8') if win else sys.stdout\n"      # a console on Windows, the pty on POSIX
             "c = open('CONIN$','r',encoding='utf-8') if win else sys.stdin\n"
             "o.write('PIECE2-HELLO\\n'); o.flush()\n"
             "f=open(sys.argv[1],'a',encoding='utf-8')\n"
             "for line in c:\n"
             "    f.write(line); f.flush(); o.write('ECHO:'+line.strip()+'\\n'); o.flush()\n")

    def setUp(self):
        import secrets
        from room import shim
        self.shim = shim
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.chair = "t" + secrets.token_hex(4)
        self.cdir = self.root / self.chair / "g1"
        self.cdir.mkdir(parents=True)
        (self.cdir / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")
        (self.root / "child.py").write_text(self.CHILD, encoding="utf-8")
        self.runtime = None
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        rt = self.runtime
        if rt:
            for which in ("shim", "child"):
                ident = (rt[which]["pid"], rt[which]["created"])
                if self.shim.alive(*ident):
                    self.shim.end_by_identity(*ident)      # by (pid, created) on both platforms: never a reused pid
        import time
        end = time.monotonic() + 10
        while True:
            try:
                self._tmp.cleanup()
                return
            except PermissionError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.2)

    def test_a_detached_headless_chair_reports_answers_draws_and_stops(self):
        import base64
        import secrets
        import time
        from room import feed
        nonce, rkey = secrets.token_hex(4), f"{self.chair}.g1"
        files = {"settings": self.cdir / "settings.json", "mcp_config": self.cdir / "mcp.json"}
        argv = spawn.build_argv(self.chair, self.cdir, self.cdir, files, str(uuid.uuid4()), None, "claude-not-run",
                                sys.executable, nonce, rkey, None, headless=True, model="claude-opus-5-5[1m]")
        # The vendor part of the argv is swapped for the stand-in: everything before it is exactly what piece 2 runs.
        cut = argv.index("--", argv.index("--nonce"))
        argv = argv[:cut + 1] + [sys.executable, str(self.root / "child.py"), str(self.cdir / "got.txt")]
        proc = spawn._launch_headless(argv, self.cdir / "shim.err")
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        report = spawn.wait_report(self.cdir / "shim.json", nonce, 15)
        self.assertIsNotNone(report, (self.cdir / "shim.err").read_text(errors="replace") if (self.cdir / "shim.err").exists() else "")
        self.assertIsNone(report.get("error"), report)
        self.assertTrue(report["headless"])
        self.runtime = spawn._runtime(report, rkey, 1, self.cdir)

        self.shim.inject(self.runtime, "PIECE2-ROUND-TRIP")
        end, screen = time.monotonic() + 10, b""
        while time.monotonic() < end and b"ECHO:PIECE2-ROUND-TRIP" not in screen:
            screen = base64.b64decode(feed.read(self.cdir)["data"])
            time.sleep(0.1)
        self.assertIn(b"PIECE2-HELLO", screen)
        self.assertIn(b"ECHO:PIECE2-ROUND-TRIP", screen)

        out = self.shim.stop(self.runtime)
        v = out["verified"]
        self.assertEqual((v["shim_gone"], v["child_gone"], v["pipe_closed"], v["stopped_by"]), (True, True, True, "room"))
        self.assertEqual(proc.wait(10), 0, "a room stop exits the detached shim with 0")


class Statusline(unittest.TestCase):
    def test_copies_the_payload(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "status.json"
            payload = {"context_window": {"used_percentage": 41.6}, "rate_limits": {"seven_day": {"used_percentage": 76}}}
            r = subprocess.run([sys.executable, str(spawn.ROOM / "spawn.py"), "statusline", str(out)],
                               input=json.dumps(payload), capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stderr)
            got = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(got["rate_limits"], payload["rate_limits"])
            self.assertIn("ctx 42%", r.stdout)


class DeskDirs(unittest.TestCase):
    """oc g57 room:38858, on cxc2's PASS with conditions (38811): the DESK chair, and only it, gets Claude's
    `permissions.additionalDirectories` with exactly the two skill trees, so it can make the exact grants the room
    approves there. No home dir, no parent, no wildcard; dontAsk and the room's hook are unchanged."""

    TWO = [str(pathlib.Path.home() / ".claude" / "skills"), str(pathlib.Path.home() / ".codex" / "skills")]
    CONFIG_ROOTS = [str(pathlib.Path.home() / ".claude"), str(pathlib.Path.home() / ".codex")]

    def settings(self, **kw):
        with tempfile.TemporaryDirectory() as d:
            files = spawn.chair_files("a", pathlib.Path(d), {"url": "http://127.0.0.1:8787/mcp"}, {}, {"command": "w"},
                                      "python", **kw)
            return json.loads(files["settings"].read_text(encoding="utf-8"))

    def test_desk_gets_exactly_the_two_skill_dirs_and_no_other_chair_any(self):
        self.assertEqual([str(d) for d in config.DESK_DIRS], self.TWO)
        self.assertEqual(self.settings(desk=True)["permissions"], {"additionalDirectories": self.TWO})
        self.assertNotIn("permissions", self.settings(desk=False))
        self.assertNotIn("permissions", self.settings())

    def spec(self, desk_of=None):
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {}, desk_of=desk_of)
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=None, generation=1, window=None, terminal=False))()
        a.spawn(req)
        return seen[0]

    def test_the_adapter_carries_it_only_for_desk(self):
        cfg = roomconfig.parse('[chairs.a]\nvendor = "claude"\nroles = ["ENG", "DESK"]\n'
                               '[chairs.b]\nvendor = "claude"\nroles = ["ENG"]\n')
        self.assertIs(self.spec(lambda chair: "DESK" in cfg.roles_of("a"))["desk"], True)
        self.assertNotIn("desk", self.spec(lambda chair: "DESK" in cfg.roles_of("b")))
        self.assertNotIn("desk", self.spec())

    def test_the_daemon_asks_the_live_registry_for_desk(self):
        src = (pathlib.Path(spawn.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        self.assertTrue('desk_of=lambda chair: role_table.has_behavior(roomconfig.current().roles_of(chair), "commits")' in src,
                        "runtime's claude_kw must pass desk_of from the live registry")

    def test_spawn_refuses_a_non_bool(self):
        with self.assertRaises(SpawnError) as cm:
            spawn.validate(dict(SPEC, desk="yes"))
        self.assertIn("desk", cm.exception.detail)

    def test_edit_skills_and_use_disk_launch_scopes(self):
        self.assertNotIn("permissions", self.settings())
        self.assertEqual(self.settings(edit_skills=True)["permissions"], {"additionalDirectories": self.TWO})
        self.assertEqual(self.settings(configs=True)["permissions"], {"additionalDirectories": self.CONFIG_ROOTS})
        self.assertEqual(self.settings(use_disk=True)["permissions"], {"additionalDirectories": [spawn.DISK_ROOT]})
        self.assertEqual(self.settings(edit_skills=True, use_disk=True)["permissions"],
                         {"additionalDirectories": [spawn.DISK_ROOT]})
        self.assertEqual(self.settings(configs=True, edit_skills=True)["permissions"],
                         {"additionalDirectories": self.TWO + self.CONFIG_ROOTS})

    def test_adapter_carries_live_roster_bits_to_next_launch(self):
        seen = []
        a = adapter.ClaudeAdapter("a", launch=lambda spec: seen.append(spec) or {},
                                  permissions_of=lambda chair: ("edit_skills", "configs", "use_disk"))
        req = type("Req", (), dict(mode=next(iter(a.SPAWN_MODES)), chair="a", origin="http://127.0.0.1:8787",
                                   token="t", resume=None, generation=1, window=None, terminal=False))()
        a.spawn(req)
        self.assertEqual((seen[0]["edit_skills"], seen[0]["configs"], seen[0]["use_disk"]),
                         (True, True, True))


class FolderTrust(unittest.TestCase):
    """P19-27: a seat's workspace is trusted before its pane opens, never blocks the launch, and no stubbed launch reaches ~/.claude.json."""
    setUp, tearDown, go = Spawn.setUp, Spawn.tearDown, Spawn.go

    def test_a_stubbed_launch_without_a_trust_writer_never_reaches_the_real_config(self):
        with mock.patch("room.seat_trust.seat_trust", side_effect=AssertionError("the real trust writer was reached")):
            echo, _ = self.go(dict(SPEC, generation=3))
        self.assertNotIn("trust", echo)

    def test_the_writer_runs_before_the_launch_with_the_workspace_and_the_chairs_root(self):
        calls = []
        launch = FakeShim(self.chairs)
        real = launch.__call__
        launch = mock.Mock(side_effect=lambda argv: calls.append("launch") or real(argv))
        echo, _ = self.go(dict(SPEC, generation=4, workspace=str(self.chairs / "ws")), launch=launch,
                          trust=lambda workspace, chairs: calls.append(("trust", str(workspace), chairs)) or "set")
        self.assertEqual(calls, [("trust", str(self.chairs / "ws"), self.chairs), "launch"])
        self.assertEqual(echo["trust"], "set")

    def test_a_refusal_leaves_the_launch_alone_and_says_refused(self):
        echo, launch = self.go(dict(SPEC, generation=5), trust=lambda workspace, chairs: "refused")
        self.assertEqual((echo["trust"], echo["pid"]), ("refused", 111))
        self.assertIsNotNone(launch.argv)


if __name__ == "__main__":
    unittest.main()
