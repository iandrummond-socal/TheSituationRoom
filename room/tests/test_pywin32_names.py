"""Every pywin32 attribute the push broker code names exists in the installed pywin32.

Mock-based tests accept any name a fake invents (win32service.WRITE_DAC passed its fixtures and
failed the real install). This checks names only, with no native call. It resolves
`import m`, `import m as a`, and the `ipc.windows()` tuple (indexed or unpacked), nothing more.
"""
import ast
import importlib
import os
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCES = [*sorted((ROOT / "pushbroker").glob("*.py")), ROOT / "tools" / "push_broker_admin.py",
          ROOT / "tools" / "runner" / "runner.py"]
WINDOWS = ("win32api", "win32con", "win32file", "win32pipe", "win32security", "pywintypes")
PYWIN32 = set(WINDOWS) | {"win32service", "win32serviceutil", "servicemanager",
                          "win32event", "win32process", "win32job"}


def _windows_call(node):
    return (isinstance(node, ast.Call) and not node.args
            and getattr(node.func, "attr", getattr(node.func, "id", None)) == "windows")


def _tuple_index(node):
    """The WINDOWS entry named by `windows()[N]`, else None."""
    if (isinstance(node, ast.Subscript) and _windows_call(node.value)
            and isinstance(node.slice, ast.Constant)):
        return WINDOWS[node.slice.value]
    return None


def _unpacked(target):
    """name -> module for `a, b, ... = windows()`, including one starred name."""
    names = {}
    elts = target.elts
    star = next((i for i, e in enumerate(elts) if isinstance(e, ast.Starred)), None)
    for i, element in enumerate(elts):
        if star is not None and i == star:
            continue
        position = i if star is None or i < star else len(WINDOWS) - (len(elts) - i)
        if isinstance(element, ast.Name):
            names[element.id] = WINDOWS[position]
    return names


def used_names(source):
    """(module, attribute) for every pywin32 module attribute the source accesses."""
    tree = ast.parse(source)
    found = set()
    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for scope in scopes:
        alias = {}
        for node in ast.walk(scope):
            if isinstance(node, ast.Import):
                for item in node.names:
                    if item.name in PYWIN32:
                        alias[item.asname or item.name] = item.name
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Tuple) and _windows_call(node.value):
                        alias.update(_unpacked(target))
                    elif isinstance(target, ast.Name) and _tuple_index(node.value):
                        alias[target.id] = _tuple_index(node.value)
        for node in ast.walk(scope):
            if isinstance(node, ast.Attribute):
                if isinstance(node.value, ast.Name) and node.value.id in alias:
                    found.add((alias[node.value.id], node.attr))
                elif _tuple_index(node.value):
                    found.add((_tuple_index(node.value), node.attr))
    return found


def missing(source):
    absent = []
    for module, attribute in sorted(used_names(source)):
        if not hasattr(importlib.import_module(module), attribute):
            absent.append(f"{module}.{attribute}")
    return absent


@unittest.skipUnless(os.name == "nt", "pywin32 and the native service names exist only on Windows")
class Pywin32Names(unittest.TestCase):
    def test_control_wrong_module_is_caught(self):
        self.assertEqual(missing("import win32service\nx = win32service.WRITE_DAC\n"),
                         ["win32service.WRITE_DAC"])
        self.assertEqual(missing("_, con, *_ = windows()\nx = con.NO_SUCH_NAME\n"),
                         ["win32con.NO_SUCH_NAME"])
        self.assertEqual(missing("x = windows()[4].NoSuchCall\n"), ["win32security.NoSuchCall"])

    def test_control_real_names_pass_and_are_found(self):
        source = "import win32con\n_, con, files, *_ = windows()\nx = (win32con.WRITE_DAC, files.ReadFile)\n"
        self.assertEqual(used_names(source), {("win32con", "WRITE_DAC"), ("win32file", "ReadFile")})
        self.assertEqual(missing(source), [])

    def test_sources_are_nonempty_and_scanned(self):
        scanned = {path.name: used_names(path.read_text(encoding="utf-8")) for path in SOURCES}
        self.assertIn(("win32con", "WRITE_DAC"), scanned["push_broker_admin.py"])
        self.assertIn(("win32security", "GetSecurityInfo"), scanned["ipc.py"])

    def test_every_name_exists_in_installed_pywin32(self):
        for path in SOURCES:
            with self.subTest(path=path.name):
                self.assertEqual(missing(path.read_text(encoding="utf-8")), [])


if __name__ == "__main__":
    unittest.main()
