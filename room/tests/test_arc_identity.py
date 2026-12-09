"""POST /api/arc/identity and /api/state.arcs[] (oc _879). A temp identity file; no live state is touched."""
import json
import pathlib
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request

from room import arcid, config, hidden_arcs, registry
from room.server import make_server
from room.store import Store

ARC = "HARNESS_tsar"


class ArcIdentity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        saved = arcid.PATH
        arcid.PATH = pathlib.Path(self._tmp.name) / "arc_identity.json"
        self.addCleanup(setattr, arcid, "PATH", saved)
        self.store = Store()
        self.store.set_arcs([{"arc": ARC}])
        self.srv = make_server(self.store, "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body):
        req = urllib.request.Request(self.url + "/api/arc/identity", method="POST", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def arcs(self):
        with urllib.request.urlopen(urllib.request.Request(self.url + "/api/state", headers={"X-Room-Token": "tok"}), timeout=10) as r:
            return json.loads(r.read())["arcs"]

    def test_both_are_set_shown_in_state_and_kept_on_disk(self):
        self.assertEqual(self.post({"arc": ARC, "project_name": " The Rust Room ", "theme_color": "#1a2b3c"}),
                         (200, {"arc": ARC, "configured": True, "project_name": "The Rust Room", "theme_color": "#1A2B3C",
                                "repo_root": None, "canon_foundation": None}))
        self.assertEqual(self.arcs(), [{"arc": ARC, "writable": True, "configured": True,
                                        "repo_root": str(config.PROJECT_DIR),
                                        "canon_foundation": str(config.CANON_SOURCES["tsar"]["foundation"]),
                                        "project_name": "The Rust Room", "theme_color": "#1A2B3C"}])
        self.assertEqual(arcid.load()[ARC], {"project_name": "The Rust Room", "theme_color": "#1A2B3C"})
        # a field left out stays as it was
        self.assertEqual(self.post({"arc": ARC, "theme_color": "#000000"})[1]["project_name"], "The Rust Room")

    def test_an_empty_string_clears_a_field_to_the_default(self):
        self.post({"arc": ARC, "project_name": "TSaR", "theme_color": "#112233"})
        self.assertEqual(self.post({"arc": ARC, "project_name": "", "theme_color": ""}),
                         (200, {"arc": ARC, "configured": True, "project_name": None, "theme_color": None,
                                "repo_root": None, "canon_foundation": None}))
        self.assertEqual(self.arcs()[0]["theme_color"], None)
        self.assertNotIn(ARC, arcid.load())

    def test_a_bad_color_or_extra_key_is_400_and_an_unknown_arc_404(self):
        for body, code, word in (({"arc": ARC, "theme_color": "red"}, 400, "#RRGGBB"),
                                 ({"arc": ARC, "theme_color": "#12345"}, 400, "#RRGGBB"),
                                 ({"arc": ARC, "color": "#123456"}, 400, "color"),
                                 ({"arc": "NOPE", "theme_color": "#123456"}, 404, "NOPE")):
            status, out = self.post(body)
            self.assertEqual(status, code, body)
            self.assertIn(word, out["detail"])
        self.assertEqual(arcid.load(), {}, "nothing was written by a refused request")

    def test_a_hidden_arc_s_identity_is_editable_and_an_unknown_arc_is_still_404(self):
        """cxqc#11: the route looked only at visible arcs, so the owner's edit of a hidden Project answered 404."""
        self.store.set_arcs([{"arc": ARC}, {"arc": "HID"}])
        hidden = pathlib.Path(self._tmp.name) / "hidden_arcs.json"
        patch = unittest.mock.patch.object(hidden_arcs, "PATH", hidden)
        patch.start()
        self.addCleanup(patch.stop)
        hidden_arcs.set_hidden("HID", True)
        state = self.store.state()
        self.assertIn("HID", {a["arc"] for a in state["hidden_arcs"]}, "the fixture must really hide it")
        status, out = self.post({"arc": "HID", "project_name": "Hidden"})
        self.assertEqual((status, out["project_name"]), (200, "Hidden"))
        self.assertEqual(self.post({"arc": "NOPE", "project_name": "x"})[0], 404)

    def test_project_creation_and_immediate_arc_list(self):
        repo = pathlib.Path(self._tmp.name) / "repo"
        canon = pathlib.Path(self._tmp.name) / "foundation"
        repo.mkdir()
        canon.mkdir()
        record = arcid.create("PROJECT_B", "Project B", "#abcdef", str(repo), str(canon))
        self.assertEqual(record, {"project_name": "Project B", "theme_color": "#ABCDEF",
                                  "repo_root": str(repo), "canon_foundation": str(canon)})
        self.assertEqual(arcid.project("PROJECT_B"), record)
        self.assertIn("PROJECT_B", {a["arc"] for a in self.arcs()}, "no relay scan is needed")
        self.assertEqual(arcid.project("MISSING"), None)
        room = arcid.project(config.ROOM_ARC)
        self.assertEqual(room["repo_root"], str(config.PROJECT_DIR))
        self.assertEqual(room["canon_foundation"], registry.get(config.PROJECT)["canon_foundation"])

    def test_project_refusals_and_keep_updates(self):
        repo = pathlib.Path(self._tmp.name) / "repo"
        repo.mkdir()
        for arc, word in (("bad arc", "arc"), (config.ROOM_ARC, "already exists")):
            with self.subTest(arc=arc), self.assertRaises(arcid.ProjectError) as cm:
                arcid.create(arc, "Project B")
            self.assertIn(word, str(cm.exception))
        with self.assertRaisesRegex(arcid.ProjectError, "repo_root"):
            arcid.create("PROJECT_B", "Project B", repo_root="relative")
        arcid.create("PROJECT_B", "Project B")
        with self.assertRaisesRegex(arcid.ProjectError, "already"):
            arcid.create("PROJECT_B", "Again")
        changed = arcid.set_identity("PROJECT_B", repo_root=str(repo))
        self.assertEqual((changed["project_name"], changed["repo_root"]), ("Project B", str(repo)))
        with self.assertRaisesRegex(arcid.IdentityError, "canon_foundation"):
            arcid.set_identity("PROJECT_B", canon_foundation=str(repo / "missing"))
        self.assertEqual(arcid.project("PROJECT_B")["canon_foundation"], None)


if __name__ == "__main__":
    unittest.main()
