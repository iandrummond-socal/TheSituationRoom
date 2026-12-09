"""The frame's startup record: stdlib only, so it can run before anything the frame imports can fail.

pythonw has no stderr, so an exception or a hang before the window exists left no window, no message and an empty frame.log
(walk-009 F1). This module writes one flushed JSON line per stage to <state>/startup.log (pid, ms since launch, stage), traps a
failed launch with its traceback, and bounds a silent hang: when the launch has reached no end state within BOUND_S, the last
stage and every thread's stack are written and flushed, <state>/startup.json says "stalled", ONE message box names the log, and
only after it is dismissed does the process exit 3. The record is a diagnostic: it is not a cause or a fix for any hang.

End states (finish): "rendered" (the page's ready marker read), "waiting_page" (no daemon answered; the window shows the waiting
page, which is not a rendered cockpit), "second_instance" (the running frame was raised), "up_unwatched" (a check, smoke or
TSAR_FRAME_QUIET=host run, which has no first-render watch), "exit" (main returned or exited) and "failed". The first one
cancels the watchdog, so it can never end a session that has already started."""
import argparse
import ctypes
import faulthandler
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import traceback

BOUND_S = 90
BOUND_ENV = "TSAR_FRAME_STARTUP_BOUND_S"       # a test's short bound
LOG, STATUS = "startup.log", "startup.json"
MB_ICONERROR, MB_SETFOREGROUND, MB_TOPMOST = 0x10, 0x10000, 0x40000
EXIT_FAILED, EXIT_STALLED = 2, 3

_t0 = time.monotonic()
_lock = threading.Lock()
_done = threading.Event()
_log = {"path": None, "fault": None}        # the open fault file handle must live as long as the process
_last = {"stage": "none"}


def state_dir(argv):
    """The frame's state folder for these arguments, as host.main resolves it: --state-dir, else
    %LOCALAPPDATA%\\tsar\\frame (\\<room> for a room other than tsar)."""
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--state-dir")
    ap.add_argument("--room", default="tsar")
    args, _ = ap.parse_known_args(argv)
    if args.state_dir is None:
        root = pathlib.Path(os.environ["LOCALAPPDATA"]) / "tsar" / "frame"
        args.state_dir = str(root if args.room == "tsar" else root / args.room)
    return pathlib.Path(args.state_dir).resolve()


def _path(name):
    return _log["path"].with_name(name) if _log["path"] else None


def record(stage, **fields):
    """Append one flushed line for `stage`. Never raises: a record that cannot be written must not cost the launch."""
    _last["stage"] = stage
    path = _log["path"]
    if path is None:
        return
    line = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ms": int((time.monotonic() - _t0) * 1000), "pid": os.getpid(),
            "stage": stage, **fields}
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass


def _write_status(**fields):
    path = _path(STATUS)
    try:
        path.write_text(json.dumps({"pid": os.getpid(), **fields}, indent=1), encoding="utf-8")
    except (OSError, AttributeError):
        pass


def _show_box(text):
    ctypes.windll.user32.MessageBoxW(None, text, "The Rust Room", MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND)


def _exit(code):
    os._exit(code)


def begin(argv):
    """Open <state>\\startup.log (the temp folder when the state folder cannot be made), write the launch record, turn on
    faulthandler into the same file and start the watchdog. Returns the state folder."""
    state = state_dir(argv)
    try:
        state.mkdir(parents=True, exist_ok=True)
        target = state / LOG
        target.open("a").close()
    except OSError:
        target = pathlib.Path(tempfile.gettempdir()) / "tsar-frame-startup.log"
    _log["path"] = target
    try:
        _log["fault"] = open(target, "a", encoding="utf-8")
        faulthandler.enable(_log["fault"])
    except (OSError, RuntimeError):
        pass
    record("launch", argv=list(argv), exe=sys.executable, python=sys.version.split()[0], cwd=os.getcwd())
    arm(float(os.environ.get(BOUND_ENV) or BOUND_S))
    return state


def arm(bound_s):
    threading.Thread(target=_watch, args=(bound_s,), daemon=True, name="frame-startup-watch").start()


def finish(stage, **fields):
    """The launch reached an end state. Every call records its stage and rewrites startup.json (a waiting page can be followed by
    a render, and the status must say the later one); the first cancels the watchdog."""
    _done.set()
    record(stage, **fields)
    _write_status(status="ended", stage=stage, **fields)


def _watch(bound_s):
    if _done.wait(bound_s):
        return
    with _lock:
        if _done.is_set():
            return
        _done.set()
    last = _last["stage"]
    record("stalled", last_stage=last, bound_s=bound_s)
    try:
        if _log["fault"] is not None:
            faulthandler.dump_traceback(file=_log["fault"], all_threads=True)
            _log["fault"].flush()
    except (OSError, RuntimeError, ValueError):
        pass
    _write_status(status="stalled", last_stage=last, bound_s=bound_s, log=str(_log["path"]))
    _show_box(f"The Rust Room did not finish starting (last stage: {last}).\n\nDetails: {_log['path']}")
    record("exit", code=EXIT_STALLED)
    _exit(EXIT_STALLED)


def launch(argv, load_main):
    """The frame's whole launch, from python -m frame. `load_main()` imports the host and returns its main. An exception, in the
    import or in main, is recorded with its traceback and shown; a SystemExit (argparse's refusal) is recorded and passed on."""
    begin(argv)
    try:
        main = load_main()
        record("imports_ok")
        code = main(argv)
    except SystemExit as exc:
        finish("exit", code=exc.code)
        raise
    except BaseException as exc:  # noqa: BLE001 - the one place every failure of a launch is named, since pythonw shows none
        tb = traceback.format_exc()
        last = _last["stage"]
        finish("failed", error=f"{type(exc).__name__}: {exc}", last_stage=last)
        record("traceback", error=f"{type(exc).__name__}: {exc}", last_stage=last, text=tb)     # also after a late crash, past finish()
        _show_box(f"The Rust Room failed to start ({type(exc).__name__} after stage {last}).\n\nDetails: {_log['path']}")
        return EXIT_FAILED
    finish("exit", code=code)
    return code
