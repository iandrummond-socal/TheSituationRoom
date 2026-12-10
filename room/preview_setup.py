"""room.preview_setup: the friends preview's shared provider functions, in the installed payload so the Switchboard's onboarding and the Setup runner
(distro/preview/bootstrap.py, which only the checkout runs) call the same code.

    probe(provider, runner=run_command, local=None) -> one of PROBE_STATES, from the recorded CLI's own status command; nothing else ever comes back
    start_login(provider, popen=..., local=None)    -> None; opens the vendor's official sign-in and returns, every call a fresh attempt
    install_step(provider, ctx=None)                -> "installed" | "present": the provider's CLI at its one pinned version (VENDOR_INSTALL)
    vendor_exe(provider, local=None)                -> the recorded absolute exe path, or None: the only CLI this module ever runs
    read_seed(local=None)                           -> {state, create_id, preference, first, auto_start} | None, from the seeded bundled-room file

Refusal (a named conflict, nothing changed), Failed (ran, did not finish, safe to repeat) and Waiting (the person has not finished their part) carry a
`hint`. Stdlib only, no room.config import: it runs on a machine whose room is not yet seeded. No output of a vendor tool is returned or logged.

install_step runs no command, URL or path but the table's: it downloads the pinned URL over https, checks size then sha256 (and, for Claude, a valid
Authenticode signature by the pinned publisher), places the files in a staging folder beside the target, proves `<exe> --version` names the pin, writes the
marker last and renames the folder into place, so vendors\\<provider>\\<version>\\ exists complete or not at all. It never edits the user's settings,
PATH or an older version, and never calls a `latest` endpoint. The recorded exe is the only one probe and start_login run (no PATH fallback). A process
started from the Claude exe gets DISABLE_UPDATES and DISABLE_AUTOUPDATER in its own environment only; the claim is that the app does not update it, not
that the vendor cannot.
"""
import hashlib
import http.client
import json
import ntpath
import os
import pathlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zlib

from . import os_tls

PROBE_STATES = ("missing_cli", "signed_out", "signed_in", "failed")     # the closed answer of probe(); the app adds its own connecting, pin and ready
PIN_REQUIRED = ("codex",)      # the providers whose build is pinned in the machine config before any host or room boots; readiness needs the pin too
# vendor -> (the CLI's signed-in status argv, the argv that opens its official sign-in); the first word is the vendor's name, replaced by the recorded exe.
# Claude's shapes are from its CLI reference (`claude auth status`: JSON, exit 0 when logged in and 1 when not; read from the docs, never run on this
# box). Codex's are read from the pinned CLI's own source (rust-v0.174.0, codex-rs/cli/src/login.rs and main.rs; read, never run by a chair):
# `codex login status` exits 0 for every logged-in mode and 1 for both "Not logged in" and an error, with its words on stderr; `codex login` with no
# subcommand is the browser flow. The exact words are unmeasured on the candidate, so anything else reads failed, never signed_in.
VENDOR_CLI = {"claude": (("claude", "auth", "status"), ("claude", "auth", "login")), "codex": (("codex", "login", "status"), ("codex", "login"))}
AUTH_METHODS = ("claude.ai", "oauth_token", "api_key", "api_key_helper", "third_party")      # `claude auth status` authMethod values besides "none"
CODEX_SIGNED_IN = ("Logged in using ", "API key configured")      # the first words of `codex login status`'s lines when it exits 0
CODEX_SIGNED_OUT = "Not logged in"                                # the whole line it prints, with exit 1, when nobody is signed in

# What install_step downloads: read from the vendors' own release files (Claude: manifest.json of 2.1.332, platforms.win32-x64; Codex: the rust-v0.174.0
# release, codex-package_SHA256SUMS and GitHub's asset digest agree). A new candidate changes this table and nothing else decides a version.
VENDOR_INSTALL = {
    "claude": {"version": "2.1.332", "kind": "exe", "exe": "claude.exe", "size": 403083424, "publisher": "Anthropic, PBC",
               "url": "https://downloads.claude.ai/claude-code-releases/2.1.332/win32-x64/claude.exe",
               "sha256": "e6652f9170a07df45f1db3e0520f1df0f7b385181ff74f70f49398a67b5fd320"},
    "codex": {"version": "0.174.0", "kind": "package", "exe": "bin/codex.exe", "size": 197655995,
              "url": "https://github.com/openai/codex/releases/download/rust-v0.174.0/codex-package-x86_64-pc-windows-msvc.tar.gz",
              "sha256": "046e192bf216ee99937a2fbfec376446a1aa3fc4983099e5f7b2f037c76b7bee",
              "layout": ("bin/codex.exe", "bin/codex-code-mode-host.exe", "codex-path/rg.exe", "codex-resources/codex-command-runner.exe",
                         "codex-resources/codex-windows-sandbox-setup.exe")},         # what Codex's own install.ps1 requires of the package
}
VENDOR_ENV = {"claude": {"DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1"}}       # for processes started from that vendor's recorded exe
SIGNED_PATH_VAR = "TSAR_SIGNED_PATH"      # the environment variable _signature hands the file's path to PowerShell in
MARKER = "installed.json"                # written last inside the staging folder: its presence means the folder is a complete, proven install
UNPACK_MAX = 2 * 1024 ** 3                # the most a package may unpack to, so a bad archive cannot fill the disk
CHUNK = 1 << 20
FETCH_TIMEOUT_S = 120
RUN_TIMEOUT_S = 60
PROBE_TIMEOUT_S = 15                      # a status poll must not wait on a hung CLI; a timeout is the probe's "failed"


class Notice(Exception):
    """What a step answers to its caller instead of success. `hint` is what the person or the Desk does next."""

    def __init__(self, message, hint=""):
        super().__init__(message)
        self.hint = hint


class Refusal(Notice):
    """A named conflict or missing input: nothing was changed."""


class Failed(Notice):
    """A step that ran and did not finish: safe to run again."""


class Waiting(Notice):
    """The person has not finished something only they can do."""


def _tsar_dir(local=None):
    return pathlib.Path(local) if local else pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "TSaR"


def pinned_vars(program):
    """-> the variables to add to a process whose program is a recorded vendor exe that has some (VENDOR_ENV), else None."""
    parts = tuple(part.lower() for part in pathlib.Path(str(program)).parts)
    for provider, extra in VENDOR_ENV.items():
        pin = VENDOR_INSTALL[provider]
        if parts[-4:] == ("vendors", provider, pin["version"], *pathlib.PurePosixPath(pin["exe"]).parts):
            return dict(extra)
    return None


def _pinned_env(program):
    """-> the whole environment for such a process (this one's plus those variables), else None (inherit)."""
    extra = pinned_vars(program)
    return None if extra is None else {**os.environ, **extra}


def run_command(argv, timeout=None, cwd=None, env=None):
    done = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL,
                          env=env or _pinned_env(argv[0]))
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def _folder(provider, local=None):
    """The folder a pinned install of `provider` lives in (vendors\\<provider>\\<version>), whether or not it is there."""
    return _tsar_dir(local) / "vendors" / provider / VENDOR_INSTALL[provider]["version"]


def vendor_exe(provider, local=None):
    """-> the recorded absolute path of `provider`'s CLI, or None. Recorded means its marker names the table's pin and the exe is there; a folder
    without that (a different version, no marker) is not this install, whatever else is on the machine's PATH."""
    pin = VENDOR_INSTALL.get(provider)
    if pin is None:
        return None
    folder = _folder(provider, local)
    try:
        held = json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    exe = folder / pin["exe"]
    return exe if held == {key: pin[key] for key in ("version", "sha256", "size")} and exe.is_file() else None


def vendor_selected(provider, local=None):
    """Whether this machine has a preview install of `provider` (its pinned version's folder is there, whole or not). Then that install is the only CLI
    the room uses for it, and vendor_exe says whether it is whole; with no such folder nothing here applies and the normal lookup stands."""
    return provider in VENDOR_INSTALL and _folder(provider, local).exists()


def _read_claude(code, text):
    """`claude auth status`: exit 1 is signed_out; signed_in only on exit 0 AND a JSON object whose authMethod is one of AUTH_METHODS."""
    if code == 1:
        return "signed_out"
    try:
        body = json.loads(text)
    except ValueError:
        return "failed"
    method = body.get("authMethod") if code == 0 and isinstance(body, dict) else None
    return "signed_in" if method in AUTH_METHODS else "signed_out" if method == "none" else "failed"


def _read_codex(code, text):
    """`codex login status`: signed_in only on exit 0 AND a line that opens as a logged-in mode does; signed_out only on exit 1 AND the line "Not logged in"
    (exit 1 is also what an error exits with, and that is failed). The output may carry other lines (warnings, config notes): only these are read."""
    lines = [line.strip() for line in text.splitlines()]
    if code == 0 and any(line.startswith(CODEX_SIGNED_IN) for line in lines):
        return "signed_in"
    return "signed_out" if code == 1 and CODEX_SIGNED_OUT in lines else "failed"


_READERS = {"claude": _read_claude, "codex": _read_codex}


def probe(provider, runner=run_command, local=None):
    """-> one of PROBE_STATES, and never the CLI's own text. The provider's reader judges the exit code and words (_read_claude, _read_codex); no recorded
    CLI is missing_cli; a CLI that will not run or answers anything else is failed, never signed_in. Raises Refusal for a provider with no status command."""
    if provider not in VENDOR_CLI:
        raise Refusal(f"{provider}: it has no signed-in status command", "show the Desk")
    exe = vendor_exe(provider, local)
    if exe is None:
        return "missing_cli"
    try:
        code, text = runner([str(exe), *VENDOR_CLI[provider][0][1:]], timeout=PROBE_TIMEOUT_S)
    except FileNotFoundError:
        return "missing_cli"
    except (OSError, subprocess.SubprocessError):
        return "failed"
    return _READERS[provider](code, text)


def start_login(provider, popen=subprocess.Popen, local=None):
    """Open the vendor's own sign-in and return at once: the person completes it in their browser, and the caller reads the result with probe().
    Every call is a fresh attempt. Raises Refusal for a provider with no sign-in command, Failed when there is no recorded CLI or it will not start."""
    if provider not in VENDOR_CLI:
        raise Refusal(f"{provider}: it has no sign-in command", "show the Desk")
    exe = vendor_exe(provider, local)
    if exe is None:
        raise Failed(f"{provider}'s sign-in would not start (no installed command line)", "install its command line first")
    try:
        popen([str(exe), *VENDOR_CLI[provider][1][1:]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              env=_pinned_env(exe))
    except OSError as exc:
        raise Failed(f"{provider}'s sign-in would not start ({type(exc).__name__})", "install its command line first") from None


def _fetch(pin, dest, progress, open_url=os_tls.urlopen):
    """Stream the pinned URL into `dest`, never past the pinned size. Only the transport failing is a Failed here; what arrived is judged by _verify."""
    request = urllib.request.Request(pin["url"], headers={"User-Agent": "tsar-preview-setup"})
    try:
        with open_url(request, timeout=FETCH_TIMEOUT_S) as response, open(dest, "wb") as out:
            got = 0
            while chunk := response.read(CHUNK):
                got += len(chunk)
                if got > pin["size"]:
                    raise Failed("the download is larger than the pinned size", "run setup again; if it repeats, show the Desk")
                out.write(chunk)
                if progress:
                    progress(got, pin["size"])
    except (OSError, http.client.HTTPException) as exc:
        raise Failed(f"the download did not finish ({type(exc).__name__})", "check the connection, then run setup again") from None


def _verify(path, pin):
    """Refuse unless `path` is exactly the pinned size and sha256."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as exc:
        raise Failed(f"the download could not be read ({type(exc).__name__})", "run setup again") from None
    if size != pin["size"] or digest != pin["sha256"]:
        raise Failed("the download is not the pinned file", "nothing was installed; run setup again, and if it repeats show the Desk")


def _signature(path):
    """-> (status, subject) of a file's Authenticode signature, from Windows' own Get-AuthenticodeSignature. The path travels in the environment variable
    SIGNED_PATH_VAR and is never on the command line or in the script text: `powershell -Command` rejoins its arguments with spaces, so a path with a space
    or an apostrophe would split or end a quote. The child's PSModulePath is always the system Windows PowerShell module folder: powershell.exe is 5.1, which
    cannot load the Security module that holds the cmdlet from the PowerShell 7 module list a pwsh window (or an empty value) hands down. Only the child's
    environment changes. When the check itself did not run (a non-zero exit or no output) the status is "" and the subject is the first line of what
    PowerShell said, so the caller can name that."""
    script = (f"$s = Get-AuthenticodeSignature -LiteralPath $env:{SIGNED_PATH_VAR}; $s.Status.ToString(); "
              "if ($s.SignerCertificate) { $s.SignerCertificate.Subject }")
    modules = ntpath.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0", "Modules")
    env = {**os.environ, SIGNED_PATH_VAR: str(path), "PSMODULEPATH": modules}       # os.environ's keys are upper-cased on Windows
    code, text = run_command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=RUN_TIMEOUT_S, env=env)
    lines = text.splitlines()
    if code or not lines:
        return "", lines[0].strip() if lines else ""
    return lines[0].strip(), lines[1].strip() if len(lines) > 1 else ""


def _unpack(archive, dest):
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            if sum(member.size for member in members) > UNPACK_MAX:
                raise Failed("the package unpacks larger than allowed", "run setup again; if it repeats, show the Desk")
            tar.extractall(dest, members=members, filter="data")
    except (tarfile.TarError, EOFError, zlib.error, OSError) as exc:
        raise Failed(f"the package would not unpack ({type(exc).__name__})", "run setup again; if it repeats, show the Desk") from None


def install_step(provider, ctx=None, *, fetch=None, signature=None):
    """-> "installed" or "present". `ctx` (optional) may carry `local` (the TSaR folder), `runner` (for the version proof) and `progress(done, total)`;
    `fetch(pin, dest, progress)` and `signature(path) -> (status, subject)` are the two doors a test replaces. Raises Refusal for an unknown provider or
    a table entry that is not fully pinned, or a folder that is there without being this install (never replaced); Failed for a download or proof that
    did not finish or did not verify. Either way a version already installed is untouched."""
    pin = VENDOR_INSTALL.get(provider)
    if pin is None:
        raise Refusal(f"{provider}: no command line is pinned for it", "show the Desk")
    if not (pin["url"].startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", pin["sha256"]) and isinstance(pin["size"], int) and pin["size"] > 0):
        raise Refusal(f"{provider}: its pin is incomplete", "show the Desk")
    local, runner, progress = getattr(ctx, "local", None), getattr(ctx, "runner", None) or run_command, getattr(ctx, "progress", None)
    if vendor_exe(provider, local):
        return "present"
    target = _folder(provider, local)
    root = target.parent
    if target.exists():
        raise Refusal(f"{target} is there but is not a complete install of {provider} {pin['version']}", "setup does not replace it; show the Desk")
    try:
        root.mkdir(parents=True, exist_ok=True)
        for left in root.glob(".tmp-*"):                  # a killed attempt's staging folder (this step is the only writer here, one run at a time)
            shutil.rmtree(left, ignore_errors=True)
        stage = pathlib.Path(tempfile.mkdtemp(prefix=f".tmp-{pin['version']}-", dir=root))
    except OSError as exc:
        raise Failed(f"{provider}'s folder could not be made ({type(exc).__name__})", "run setup again") from None
    try:
        download = stage / "download.part"
        (fetch or _fetch)(pin, download, progress)
        _verify(download, pin)
        if pin["kind"] == "exe":
            status, subject = (signature or _signature)(download)
            if not status:
                raise Failed(f"the signature check could not run ({subject[:200] or 'no output'})", "nothing was installed; run setup again, and if it repeats show the Desk")
            if status != "Valid" or pin["publisher"] not in subject:
                raise Failed("the download is not signed by its publisher", "nothing was installed; run setup again, and if it repeats show the Desk")
            os.replace(download, stage / pin["exe"])
        else:
            _unpack(download, stage)
            download.unlink()
            if not all((stage / name).is_file() for name in pin["layout"]):
                raise Failed("the package is missing files it should hold", "nothing was installed; run setup again, and if it repeats show the Desk")
        try:
            code, text = runner([str(stage / pin["exe"]), "--version"], timeout=RUN_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Failed(f"{provider}'s command line would not start ({type(exc).__name__})", "run setup again") from None
        if code or not re.search(rf"(?<![\d.]){re.escape(pin['version'])}(?![\d.])", text):
            raise Failed(f"{provider}'s command line is not the pinned version", "nothing was installed; run setup again, and if it repeats show the Desk")
        (stage / MARKER).write_text(json.dumps({key: pin[key] for key in ("version", "sha256", "size")}), encoding="utf-8")
        os.rename(stage, target)
    except BaseException as exc:
        shutil.rmtree(stage, ignore_errors=True)
        if isinstance(exc, OSError):
            raise Failed(f"{provider}'s install could not be finished ({type(exc).__name__})", "run setup again") from None
        raise
    return "installed"


def read_seed(local=None):
    """-> {"state", "create_id", "preference", "first", "auto_start"} read from the seeded bundled-room file, or None when it is absent. The room's own
    file is read as it is; one that will not read is a Refusal (never repaired here). A normal-path file has no preview keys: those read None."""
    try:
        doc = json.loads((_tsar_dir(local) / "machine" / "bundled_room.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Refusal(f"bundled_room.json will not read ({type(exc).__name__})", "do not delete it; show the Desk") from None
    return {key: doc.get(key) for key in ("state", "create_id", "preference", "first", "auto_start")}
