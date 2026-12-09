"""A tsar row for tests that seed a temporary registry. The product no longer carries one (registry.py invents no row): a
registry exists only because room.registry_import copied it, so a test that needs a registry writes its own, from this."""
import json
import pathlib
import tempfile
from unittest import mock

from room import registry

CODE_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
HISTORIC_TSAR = {"id": "tsar", "display_name": "The Rust Room", "project_dir": str(CODE_ROOT),
                 "arc": "HARNESS_tsar", "port": 8787,
                 "room_home": str(CODE_ROOT.parent / f"{CODE_ROOT.name}-room"),
                 "canon_foundation": str(CODE_ROOT / "canon" / "foundation"), "hidden": False}


def isolated_registry(test):
    """Point registry.PATH at a temporary registry holding only the tsar row, for the test's life, so the test never reads the
    machine's real one. A test that patches PATH again for its own registry overrides this and is restored to it."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    path = pathlib.Path(tmp.name) / "rooms.json"
    path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
    patch = mock.patch.object(registry, "PATH", path)
    patch.start()
    test.addCleanup(patch.stop)
    return path
