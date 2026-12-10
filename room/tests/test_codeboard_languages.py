"""Code Map language services (P52-13) against a stand-in language server: a real child in a real Windows job, speaking
LSP over its pipes. What the pinned pyright and typescript-language-server answer is not covered here."""
import ctypes
import hashlib
import json
import os
import pathlib
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

from room import codeboard_language_catalog as catalog_module
from room import codeboard_languages as languages
from room import codeboard_model as model

ROOT = pathlib.Path(__file__).resolve().parents[2]
HEAD, OLD = "a" * 40, "b" * 40

# The opened text steers it: DIE exits, HANG never answers, SLOW answers after 2 s, "BODY x" sends x as a whole message in
# place of an answer, SPAWN starts a grandchild whose pid hover then reports.
FAKE = r'''
import json, os, subprocess, sys, time
from pathlib import Path

def read():
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        if line == b"\r\n":
            break
        length = int(line.split(b":")[1])
    return json.loads(sys.stdin.buffer.read(length))

def raw(data):
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
    sys.stdout.buffer.flush()

def send(**message):
    raw(json.dumps({"jsonrpc": "2.0", **message}).encode())

def span(line, start, end):
    return {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}

root, text, uri, grandchild, said = None, "", "", None, {}
while True:
    message = read()
    method, params = message.get("method"), message.get("params")
    if method == "initialize":
        root = params["rootUri"]
        send(method="window/logMessage", params={"type": 3, "message": "hello"})
        send(id="cfg", method="workspace/configuration", params={"items": [{}, {}]})
        said["configuration"] = read()["result"]
        said["env"] = sorted(key.upper() for key in os.environ)
        send(id=message["id"], result={"capabilities": {}})
    elif method == "textDocument/didOpen":
        uri, text = params["textDocument"]["uri"], params["textDocument"]["text"]
        if "DIE" in text:
            sys.stderr.write("the fake gave up")
            sys.exit(3)
        if "SPAWN" in text:
            grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]).pid
    elif "id" not in message:
        continue
    elif "HANG" in text:
        continue
    elif text.startswith("BODY "):
        raw(text[5:].strip().encode())
    elif "SLOW" in text:
        time.sleep(2)
        send(id=message["id"], result=[])
    elif method == "textDocument/documentSymbol":
        send(id=message["id"], result=[{"name": "outer", "kind": 5, "range": span(0, 0, 9), "selectionRange": span(0, 6, 11),
                                        "children": [{"name": "inner", "kind": 6, "range": span(1, 4, 9),
                                                      "selectionRange": span(1, 8, 13)}]}])
    elif method == "textDocument/definition":
        send(id=message["id"], result=[{"uri": uri, "range": span(0, 6, 11)},
                                       {"uri": root + "/same.py", "range": span(2, 0, 3)},
                                       {"targetUri": root + "/drifted.py", "targetSelectionRange": span(0, 0, 1)},
                                       {"uri": root + "/secret.py", "range": span(0, 0, 1)},
                                       {"uri": Path(sys.executable).as_uri(), "range": span(0, 0, 1)}])
    elif method == "textDocument/references":
        send(id=message["id"], error={"code": -32601, "message": "no references here"})
    elif method == "textDocument/hover":
        send(id=message["id"], result={"contents": {"kind": "plaintext",
                                                    "value": json.dumps({**said, "pid": os.getpid(), "grandchild": grandchild,
                                                                         "position": params["position"]})}})
'''


class FakeCatalog:
    def __init__(self, script, folder):
        self.launch = catalog_module.Launch([sys.executable, str(script)], str(folder), {})
        self.missing, self.asked = set(), []

    def resolve(self, language):
        self.asked.append(language)
        if language in self.missing:
            raise catalog_module.Unavailable("the language runtime is not installed")
        return self.launch


class Harness(unittest.TestCase):
    """A temporary checkout whose pinned revision is what `put` says, and the service reading it."""

    def serve(self, catalog):
        self.checkout = self.base / "checkout"
        self.checkout.mkdir()
        self.pinned, self.now = {}, [0.0]
        self.service = languages.LanguageServices(catalog, self.read, lambda ctx, repo: str(self.checkout),
                                                  lambda ctx: {"repo": "r", "commit": HEAD}, clock=lambda: self.now[0])
        self.addCleanup(self.service.close)

    def folder(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = pathlib.Path(folder.name).resolve()

    def put(self, path, text, on_disk=None):
        self.pinned[path] = text
        (self.checkout / path).write_bytes((text if on_disk is None else on_disk).encode("utf-8"))

    def read(self, ctx, args):
        path = args["path"]
        if path == "secret.py":
            raise model.CodeboardError("forbidden", "a secret path")
        if path not in self.pinned:
            return {"rev": args["rev"], "path": path, "status": "absent"}
        return {"rev": args["rev"], "path": path, "status": "ok", "text": self.pinned[path]}

    def ask(self, query, path="main.py", commit=HEAD, **at):
        args = {"rev": {"repo": "r", "commit": commit}, "path": path, "query": query, **at}
        got = model.dispatch(self.service.handlers(), None, "lsp.query", args)
        if "error" not in got:
            self.assertEqual(model.check("LanguageAnswer", got), [])
        return got



class Services(Harness):
    def setUp(self):
        self.folder()
        (self.base / "fake.py").write_text(FAKE, encoding="utf-8")
        self.catalog = FakeCatalog(self.base / "fake.py", self.base)
        self.serve(self.catalog)
        self.put("main.py", "class outer:\n    def inner(self): pass\n")

    def hover(self, path="main.py"):
        got = self.ask("hover", path, line=3, column=5)
        self.assertEqual((got["status"], got.get("detail")), ("ok", languages.HOVER_NOTE), got)
        return json.loads(got["hover"])

    def states(self, commit=HEAD):
        got = model.dispatch(self.service.handlers(), None, "lsp.status", {"rev": {"repo": "r", "commit": commit}})
        self.assertEqual(model.check("LspStatusResult", got), [])
        return {row["language"]: row for row in got["servers"]}

    def exits(self, pid):
        """Opens the process now; -> a check that it has ended."""
        if os.name != "nt":
            def ended():
                deadline = time.monotonic() + 10              # like the Windows handle wait: reap can lag an exit
                while time.monotonic() < deadline:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        return True
                    except PermissionError:
                        return False
                    time.sleep(0.01)
                return False
            return ended
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x00100000, False, pid)         # SYNCHRONIZE
        self.assertTrue(handle, f"process {pid} is not running")
        self.addCleanup(kernel.CloseHandle, handle)
        return lambda: kernel.WaitForSingleObject(handle, 10_000) == 0

    def test_symbols_are_nested_and_counted_from_one(self):
        got = self.ask("symbols")
        outer = got["symbols"][0]
        self.assertEqual((got["status"], outer["name"], outer["kind"]), ("ok", "outer", "class"))
        self.assertEqual(outer["location"],
                         {"path": "main.py", "startLine": 1, "startColumn": 7, "endLine": 1, "endColumn": 12})
        self.assertEqual(outer["children"][0]["kind"], "method")

    def test_locations_are_kept_only_where_the_checkout_is_the_revision(self):
        self.put("same.py", "one\ntwo\nsix\n", on_disk="one\r\ntwo\r\nsix\r\n")
        self.put("drifted.py", "then\n", on_disk="now\n")
        (self.checkout / "secret.py").write_text("x\n", encoding="utf-8")
        got = self.ask("definition", line=1, column=7)
        self.assertEqual([(row["path"], row["startLine"]) for row in got["locations"]], [("main.py", 1), ("same.py", 3)])
        self.assertIn("1 outside the checkout", got["detail"])
        self.assertIn("2 in files that could not be matched", got["detail"])

    def test_a_checkout_that_differs_is_a_mismatch_and_starts_nothing(self):
        self.put("main.py", "old\n", on_disk="new\n")
        got = self.ask("symbols", commit=OLD)
        self.assertEqual((got["status"], got["symbols"], got["locations"]), ("mismatch", [], []))
        self.assertEqual(self.catalog.asked, [])

    def test_status_labels_a_revision_the_checkout_is_not_at(self):
        self.assertNotIn("mismatch", self.states()["python"])
        self.assertIn(OLD[:12], self.states(OLD)["python"]["mismatch"])

    def test_questions_it_cannot_answer_are_named(self):
        self.assertEqual(self.ask("hover")["error"], "invalid")
        self.assertIn("no language server covers", self.ask("symbols", "notes.md")["detail"])
        self.assertIn("is absent", self.ask("symbols", "gone.py")["detail"])
        self.assertEqual(self.ask("symbols", "secret.py")["error"], "forbidden")
        self.assertEqual(self.ask("references", line=1, column=1)["detail"],
                         "the python server refused: no references here")
        self.assertEqual(self.ask("symbols")["status"], "ok")           # one refusal does not retire it

    def test_a_missing_runtime_is_unavailable_by_name(self):
        self.catalog.missing = {"python"}
        got = self.ask("symbols")
        self.assertEqual((got["status"], got["detail"]), ("unavailable", "the language runtime is not installed"))
        self.assertEqual(self.states()["python"]["state"], "unavailable")
        self.assertEqual(self.states()["typescript"]["state"], "ready")

    def test_the_server_gets_no_path_and_its_questions_are_answered(self):
        said = self.hover()
        self.assertEqual(said["configuration"], [None, None])
        self.assertEqual(said["position"], {"line": 2, "character": 4})
        self.assertNotIn("PATH", said["env"])
        added = [key.upper() for key in languages.ENV_SET]
        self.assertLessEqual(set(added), set(said["env"]))
        self.assertTrue(set(said["env"]) <= {*languages.ENV_ALLOW, *added, "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}, said["env"])

    def test_retiring_ends_everything_the_server_started(self):
        self.put("main.py", "SPAWN\n")
        said = self.hover()
        server, grandchild = self.exits(said["pid"]), self.exits(said["grandchild"])
        self.service.close()
        self.assertTrue(server())
        self.assertTrue(grandchild())
        self.assertIn("shut down", self.ask("symbols")["detail"])

    def test_an_idle_server_is_retired(self):
        gone = self.exits(self.hover()["pid"])
        self.now[0] = languages.IDLE_S + 1
        self.service.sweep()
        self.assertTrue(gone())

    def test_a_full_house_retires_the_least_recently_used(self):
        self.put("main.ts", "const a = 1\n")
        with mock.patch.object(languages, "SERVERS", 1):
            gone = self.exits(self.hover()["pid"])
            self.hover("main.ts")
            self.assertTrue(gone())

    def test_a_server_that_dies_is_named_and_the_next_question_starts_another(self):
        first = self.hover()["pid"]
        self.put("bad.py", "DIE\n")
        got = self.ask("symbols", "bad.py")
        self.assertEqual(got["status"], "unavailable")
        self.assertIn("the fake gave up", got["detail"])
        self.assertNotEqual(self.hover()["pid"], first)

    def test_a_server_that_does_not_answer_is_retired(self):
        gone = self.exits(self.hover()["pid"])
        self.put("slow.py", "HANG\n")
        with mock.patch.object(languages, "REQUEST_S", 1):
            got = self.ask("symbols", "slow.py")
        self.assertIn("did not answer within 1 s", got["detail"])
        self.assertTrue(gone())

    def test_only_a_fresh_servers_first_question_gets_the_longer_wait(self):
        self.put("slow.py", "SLOW\n")
        with mock.patch.object(languages, "REQUEST_S", 1):
            self.assertEqual(self.ask("symbols", "slow.py")["status"], "ok")
            self.assertIn("did not answer within 1 s", self.ask("symbols", "slow.py")["detail"])
        row = self.states()["python"]
        self.assertEqual(row["state"], "failed")
        self.assertIn("did not answer within 1 s", row["detail"])

    def test_a_message_the_reader_cannot_take_retires_the_server(self):
        for body in ("null", "[1]", '"method"', '{"id": 2, "error": "boom"}',
                     '{"id": 9, "method": "workspace/configuration"}'):
            with self.subTest(body=body):
                first = self.hover()["pid"]
                gone = self.exits(first)
                self.put("bad.py", "BODY " + body)
                got = self.ask("symbols", "bad.py")
                self.assertEqual(got["status"], "unavailable", got)
                self.assertTrue(gone())
                self.assertEqual(self.states()["python"]["state"], "failed")
                self.assertNotEqual(self.hover()["pid"], first)
                self.assertEqual(self.states()["python"]["state"], "ready")

    def test_a_server_that_ends_between_questions_is_reported_failed(self):
        pid = self.hover()["pid"]
        gone = self.exits(pid)
        os.kill(pid, signal.SIGTERM)                       # on Windows: ends the process outright
        self.assertTrue(gone())
        self.assertEqual(self.states()["python"]["state"], "failed")

    def test_any_failure_to_start_leaves_no_server_in_service(self):
        with mock.patch.object(languages.Server, "initialize", side_effect=KeyError("boom")):
            self.assertIn("failed to start", self.ask("symbols")["detail"])
        self.assertEqual(self.states()["python"]["state"], "failed")
        self.assertEqual(self.ask("symbols")["status"], "ok")

    def test_an_answer_stands_when_closing_the_file_fails(self):
        real = languages.Server.notify

        def notify(server, method, params):
            if method == "textDocument/didClose":
                raise languages.Failed("stopped unexpectedly")
            real(server, method, params)

        with mock.patch.object(languages.Server, "notify", notify):
            self.assertEqual(self.ask("symbols")["status"], "ok")

    def test_a_failed_start_shows_in_status(self):
        self.catalog.launch = catalog_module.Launch([sys.executable, "-c", "raise SystemExit('no runtime here')"],
                                                    str(self.checkout.parent), {})
        got = self.ask("symbols")
        self.assertEqual(got["status"], "unavailable")
        self.assertIn("no runtime here", got["detail"])
        self.assertEqual(self.states()["python"]["state"], "failed")


STAGED = ROOT / "_scratch" / "runtime-live"
RUNTIME = os.environ.get("CODEBOARD_RUNTIME") or (str(STAGED) if (STAGED / "staged.json").is_file() else "")


@unittest.skipUnless(RUNTIME, "no staged language runtime: CODEBOARD_RUNTIME or _scratch/runtime-live")
class Installed(Harness):
    """The pinned servers themselves, from a runtime staged by codeboard_runtime_cache into `_scratch/runtime-live`
    or the folder `CODEBOARD_RUNTIME` names."""

    def setUp(self):
        self.folder()
        self.serve(catalog_module.Catalog(ROOT / "codeboard" / "runtime-manifest.json", RUNTIME))

    def navigates(self, library, user, line, column, name):
        """From the use of `name` at user:line:column to its declaration on the first line of `library`."""
        found = self.ask("definition", user, line=line, column=column)
        self.assertEqual(found["status"], "ok", found)
        self.assertIn((library, 1), [(row["path"], row["startLine"]) for row in found["locations"]], found)
        used = self.ask("references", user, line=line, column=column)
        self.assertLessEqual({library, user}, {row["path"] for row in used["locations"]}, used)
        hover = self.ask("hover", user, line=line, column=column)
        self.assertIn(name, hover.get("hover", ""), hover)
        symbols = self.ask("symbols", library)
        self.assertIn(name, [row["name"] for row in symbols["symbols"]], symbols)

    def test_python(self):
        self.put("helper.py","def greet(name: str) -> str:\n    return 'hi ' + name\n")
        self.put("main.py", "from helper import greet\n\nmessage = greet('x')\n")
        self.navigates("helper.py", "main.py", 3, 11, "greet")

    def test_typescript(self):
        (self.checkout / "tsconfig.json").write_text('{"compilerOptions": {"strict": true}}', encoding="utf-8")
        self.put("lib.ts", "export function greet(name: string): string {\n  return 'hi ' + name\n}\n")
        self.put("main.ts", "import {greet} from './lib'\n\nexport const message = greet('x')\n")
        self.navigates("lib.ts", "main.ts", 3, 24, "greet")

    def test_javascript(self):
        (self.checkout / "jsconfig.json").write_text("{}", encoding="utf-8")
        self.put("util.js", "export function shout(text) {\n  return text\n}\n")
        self.put("app.js", "import {shout} from './util.js'\n\nshout('a')\n")
        self.navigates("util.js", "app.js", 3, 1, "shout")


class Catalog(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve() / "runtime"
        self.manifest = json.loads((ROOT / "codeboard" / "runtime-manifest.json").read_text(encoding="utf-8"))
        self.manifest["node"]["exeSha256"] = hashlib.sha256(b"node").hexdigest()
        self.file("node/node.exe", "node")
        for package in self.manifest["packages"]:
            self.file(f"node_modules/{package['name']}/package.json", json.dumps({"version": package["version"]}))
        for profile in self.manifest["profiles"].values():
            self.file(profile["entry"], "")
        self.file(self.manifest["profiles"]["typescript"]["tsserver"], "")

    def file(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def resolve(self, language):
        path = self.root.parent / "manifest.json"
        path.write_text(json.dumps(self.manifest), encoding="utf-8")
        return catalog_module.Catalog(path, self.root).resolve(language)

    def refused(self, language, words):
        with self.assertRaisesRegex(catalog_module.Unavailable, words):
            self.resolve(language)

    def test_the_committed_manifest_is_well_formed(self):
        catalog_module.read_manifest(ROOT / "codeboard" / "runtime-manifest.json")

    def test_a_command_line_lies_wholly_under_the_runtime(self):
        for language in catalog_module.LANGUAGES:
            launch = self.resolve(language)
            self.assertEqual(launch.argv[2:], ["--stdio"])
            for part in launch.argv[:2] + [launch.cwd]:
                self.assertTrue(pathlib.Path(part).is_relative_to(self.root), part)
        options = self.resolve("typescript").options
        self.assertTrue(options["disableAutomaticTypingAcquisition"])
        self.assertTrue(pathlib.Path(options["tsserver"]["path"]).is_relative_to(self.root))

    def test_a_different_node_is_refused(self):
        self.file("node/node.exe", "another")
        self.refused("python", "sha256 differs")

    def test_a_different_package_version_is_refused(self):
        self.file("node_modules/pyright/package.json", json.dumps({"version": "0.0.1"}))
        self.refused("python", "installed pyright is '0.0.1'")

    def test_a_missing_runtime_is_named(self):
        (self.root / "node" / "node.exe").unlink()
        self.refused("python", "'node/node.exe' is missing")

    def test_unknown_keys_and_escapes_are_refused_by_name(self):
        self.manifest["profiles"]["python"]["argv"] = ["x"]
        self.refused("python", "unknown key 'argv'")
        del self.manifest["profiles"]["python"]["argv"]
        self.manifest["profiles"]["python"]["entry"] = "../manifest.json"
        self.refused("python", "leaves the runtime folder")


if __name__ == "__main__":
    unittest.main()
