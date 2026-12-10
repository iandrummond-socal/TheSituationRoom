"""P45-23: an OC's whole-screen capture into its own session scratchpad is ONE fixed PowerShell script, matched whole. Nothing
else changes: another role, another session, a changed or extended script, a path off the pad all keep their ordinary
judgment (the resolver cannot locate the script's `$b=` words, so the call asks @OC, and an OC chair's own @OC is a deny).

    python -m unittest room.tests.test_screen_capture_rule
"""
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from room import config, rules

ROLES = {"oc": ("OC",), "stew": ("STEW",), "eng": ("ENG",), "qc": ("QCA",), "rev": ("REV",), "desk": ("DESK",), "val": ("VAL",)}
EMPTY = 'profile = "present"\nhold_s = 120\n'
# The template, spelled here on its own (never imported from rules.py): the pin is the text itself.
HEAD = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
        "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
        "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
        "$g=[System.Drawing.Graphics]::FromImage($bmp); "
        "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); "
        "$bmp.Save('")
TAIL = "')"
HEX = "ac29880f4344c5c3"            # the opaque project folder Claude names the pad's parent with, as seen live (room:1204701)
SLUG = "C--projects-sample-tsar"    # the older, slug-named parent


def junction(target, link):
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False


def shot(path):
    return HEAD + str(path) + TAIL


class ScreenCapture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "repo"
        (self.repo / "_scratch").mkdir(parents=True)
        p = self.tmp / "rules.toml"
        p.write_text(EMPTY, encoding="utf-8")
        self.r = rules.Rules(p, roles_of=lambda c: ROLES.get(c, ()))
        for patch in (mock.patch.object(config, "REPO", self.repo), mock.patch.object(config, "PROJECT_DIR", self.repo),
                      mock.patch.object(rules, "SCRATCH_BASE", str(self.tmp / "t"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.claude = self.tmp / "t" / "claude"
        self.pad = self.make_pad(HEX, "s-now")
        self.ctx = {"session_id": "s-now", "occupant_session": "s-now", "vendor": "claude"}

    def make_pad(self, parent, session):
        """A scratchpad spelled here on its own, as Claude lays it out: <temp>/claude/<parent>/<session>/scratchpad. Never built
        through the code under test (the first freeze did, so it could not see Claude's opaque parent)."""
        pad = self.claude / parent / session / "scratchpad"
        pad.mkdir(parents=True)
        return pad

    def judge(self, command, chair="oc", ctx=True, tool="PowerShell"):
        return self.r.evaluate(tool, {"command": command}, str(self.repo), str(self.repo), chair=chair,
                               context=self.ctx if ctx is True else ctx)

    def assertCapture(self, v):
        self.assertEqual((v["disposition"], v["class"], v["rule"]), ("allow", "screen capture", "OC screen capture"), v)

    def assertRefused(self, v):
        """The ordinary judgment: an escalate (to @OC, a deny for an OC chair at approve) or a deny, never this allow."""
        self.assertNotEqual(v["rule"], "OC screen capture", v)
        self.assertIn(v["disposition"], ("escalate", "deny"), v)

    # ---- the one allowed shape ---------------------------------------------------------------------------------------
    def test_the_oc_captures_into_its_own_pad_with_either_slash(self):
        for spelled in (str(self.pad / "desk.png"), (self.pad / "desk.png").as_posix(), str(self.pad / "a_b-1.png")):
            with self.subTest(path=spelled):
                self.assertCapture(self.judge(shot(spelled)))

    def test_every_other_role_is_refused(self):
        for chair in ("eng", "qc", "rev", "desk", "val", "stew", "nobody"):
            with self.subTest(chair=chair):
                self.assertRefused(self.judge(shot(self.pad / "desk.png"), chair=chair))

    def test_a_chair_without_the_sessions_proof_is_refused(self):
        for ctx in (None, {}, dict(self.ctx, session_id="s-old"), dict(self.ctx, occupant_session="s-old"), dict(self.ctx, vendor="codex"),
                    dict(self.ctx, session_id=None), dict(self.ctx, occupant_session=None)):
            with self.subTest(ctx=ctx):
                self.assertRefused(self.judge(shot(self.pad / "desk.png"), ctx=ctx))

    def test_the_tool_must_be_powershell(self):
        self.assertRefused(self.judge(shot(self.pad / "desk.png"), tool="Bash"))

    # ---- the path ----------------------------------------------------------------------------------------------------
    def test_a_path_off_the_pad_is_refused(self):
        other = self.make_pad(HEX, "s-other")
        (self.pad / "sub").mkdir()
        for spelled in (other / "desk.png", self.pad.parent / "desk.png", self.repo / "_scratch" / "desk.png", self.tmp / "desk.png",
                        self.pad / "sub" / "desk.png", str(self.pad) + "\\..\\desk.png", self.pad.as_posix() + "/../desk.png",
                        "desk.png", "C:desk.png", "/desk.png"):
            with self.subTest(path=str(spelled)):
                self.assertRefused(self.judge(shot(spelled)))

    def test_a_share_or_device_form_is_refused(self):
        name = (self.pad / "desk.png").as_posix()
        for spelled in ("\\\\server\\share\\desk.png", "\\\\?\\" + str(self.pad / "desk.png"), "//?/" + name, "\\\\.\\" + str(self.pad / "desk.png")):
            with self.subTest(path=spelled):
                self.assertRefused(self.judge(shot(spelled)))

    def test_only_a_short_png_name_is_refused_otherwise(self):
        for name in (".png", "desk", "desk.PNG.exe", "desk.ps1", "desk.png.", "a b.png", "x" * 65 + ".png", "d$k.png", "d`k.png"):
            with self.subTest(name=name):
                self.assertRefused(self.judge(shot(self.pad / name)))
        self.assertCapture(self.judge(shot(self.pad / ("x" * 64 + ".png"))))

    def test_a_link_in_the_pad_is_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        link = self.pad / "link"
        if not junction(outside, link):
            self.skipTest("this box cannot make a junction or symlink")
        self.assertRefused(self.judge(shot(link / "desk.png")))

    # ---- finding the pad: the ONE existing <temp>/claude/<one segment>/<session>/scratchpad -----------------------------------
    def test_a_slug_named_pad_is_found_when_it_is_the_only_one(self):
        shutil.rmtree(self.claude / HEX)
        slug = self.make_pad(SLUG, "s-now")
        self.assertCapture(self.judge(shot(slug / "desk.png")))

    def test_no_pad_at_all_is_refused(self):
        shutil.rmtree(self.claude / HEX)
        for spelled in (self.pad / "desk.png", self.claude / SLUG / "s-now" / "scratchpad" / "desk.png"):
            with self.subTest(path=str(spelled)):
                self.assertRefused(self.judge(shot(spelled)))

    def test_two_pads_for_one_session_are_refused(self):
        slug = self.make_pad(SLUG, "s-now")
        for spelled in (self.pad / "desk.png", slug / "desk.png"):
            with self.subTest(path=str(spelled)):
                self.assertRefused(self.judge(shot(spelled)))

    def test_only_another_sessions_pad_is_refused(self):
        shutil.rmtree(self.pad.parent)
        other = self.make_pad(HEX, "s-other")
        self.assertRefused(self.judge(shot(other / "desk.png")))
        self.assertRefused(self.judge(shot(self.pad / "desk.png")))

    def test_a_session_that_is_not_a_plain_id_finds_no_pad(self):
        for session in ("..", "a/b", "a\\b", "", "x" * 65, "s now"):
            with self.subTest(session=session):
                ctx = dict(self.ctx, session_id=session, occupant_session=session)
                self.assertRefused(self.judge(shot(self.pad / "desk.png"), ctx=ctx))

    def test_a_link_for_the_parent_the_session_or_the_pad_is_refused(self):
        shutil.rmtree(self.claude / HEX)
        real = self.tmp / "real"
        (real / "s-now" / "scratchpad").mkdir(parents=True)
        # one candidate at a time, each the ONLY match, each with a link at a different depth of the pad's path
        cases = (("parent", self.claude / "p1", real, None, self.claude / "p1"),
                 ("session", self.claude / "p2" / "s-now", real / "s-now", self.claude / "p2", self.claude / "p2"),
                 ("pad", self.claude / "p3" / "s-now" / "scratchpad", real / "s-now" / "scratchpad", self.claude / "p3" / "s-now",
                  self.claude / "p3"))
        for label, link, target, parent, top in cases:
            with self.subTest(link=label):
                if parent is not None:
                    parent.mkdir(parents=True)
                if not junction(target, link):
                    self.skipTest("this box cannot make a junction or symlink")
                try:
                    self.assertRefused(self.judge(shot(top / "s-now" / "scratchpad" / "desk.png")))
                finally:
                    os.rmdir(link) if os.name == "nt" else os.unlink(link)   # a junction goes by rmdir; a POSIX symlink by unlink

    # ---- the text ----------------------------------------------------------------------------------------------------
    def test_a_changed_or_extended_script_is_refused(self):
        good = shot(self.pad / "desk.png")
        other = (self.pad / "two.png").as_posix()
        for command in (good + "; Remove-Item C:/x", "Remove-Item C:/x; " + good, good + " | iex", good + "\n", " " + good, good + " ",
                        good.replace("CopyFromScreen", "CopyFromScreen2"), good.replace("VirtualScreen", "PrimaryScreen"),
                        good.replace("$bmp.Save(", "$bmp.Save(\"").replace("')", "\")"),
                        HEAD + (self.pad / "desk.png").as_posix() + "'); $bmp.Save('" + other + TAIL,
                        HEAD + (self.pad / "desk.png").as_posix() + "'); calc; ('" + TAIL,
                        HEAD + "$(calc)" + TAIL, HEAD + str(self.pad / "desk.png") + "\n" + TAIL, "& {" + good + "}"):
            with self.subTest(command=command[:90]):
                self.assertRefused(self.judge(command))

    def test_a_script_piece_or_empty_text_is_not_a_capture(self):
        """Ordinary judgment already allows these (no rule objects); the capture allow must simply never be the one that does."""
        for command in ("Add-Type -AssemblyName System.Windows.Forms", HEAD, HEAD + TAIL, ""):
            with self.subTest(command=command[:60]):
                self.assertNotEqual(self.judge(command)["rule"], "OC screen capture")

    def test_a_builtin_verdict_is_kept(self):
        held = {"class": "config surface", "disposition": "escalate", "why": "w", "rule": "builtin", "to": None}
        with mock.patch.object(rules, "builtin", return_value=held):
            self.assertEqual(self.judge(shot(self.pad / "desk.png")), held)

    def test_the_resolver_alone_still_cannot_place_the_script(self):
        """The baseline the allow lifts: without it the same call asks @OC (red control for the probe's own claim)."""
        with mock.patch.object(rules, "_screen_capture", return_value=False):
            v = self.judge(shot(self.pad / "desk.png"))
        self.assertEqual((v["disposition"], v["class"], v["to"]), ("escalate", "unjudged", "@OC"), v)


if __name__ == "__main__":
    unittest.main()
