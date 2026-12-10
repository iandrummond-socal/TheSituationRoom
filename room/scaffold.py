"""orch#11: the room's own new-project scaffold, so the switchboard's Create can start a project from nothing (checklist rows 1-3).

    scaffold(project_dir, sources=None, templates=None, claimed=()) -> {"group", "canon_group": "added"|"present"|"replaced", "git": "ok"|"kept",
        "done": [steps], "mode": "new"|"adopt", "added": [files written], "kept": [files already there], "gitignore_added": [lines appended]}
        (replaced adds "replaced_root" and "new_root")

A group whose NAME is taken by a root that is gone from disk is replaced (P46-6: the unregistered room's group), but only when no
registered room's project_dir (`claimed`) is that old root. Gone means proven: an absolute path whose drive or share answers and
whose own stat is FileNotFoundError (_gone). A root that cannot be proven absent (relative, offline anchor, any other OSError) is
refused by name, row kept. A taken name whose root exists is refused as before. A folder that is already one canon group keeps that group
(group_for): its name is the group and the files' name, and nothing is registered twice; two groups on one folder are refused.

The folder must be absent or empty, or an existing git repo (P46-1, "adopt"). A folder that holds the MARKER is a scaffold that stopped part
way and is resumed (orch 554675): files already there are kept, only the missing ones are written. Anything else is refused untouched:
nothing here overwrites a file or cleans a user's tree. An adopt writes only what is missing, appends only the .gitignore lines it lacks
(the secrets folder among them), skips the foundation skeletons when canon/foundation already holds a file, and leaves `git init` alone.
A rerun over a finished scaffold or adopt adds no file and answers added [] with every file kept; it does rewrite the marker and re-make
the drawers, then remove the marker again. The steps run in this order, and a failure raises ScaffoldError naming the step, what was done
and a sample of what is on disk (see _left):

    check       the folder state, and the canon group name and root against canon_sources.json (read strict), before any write
    files       the marker, the drawers, then the boot files (CLAUDE.md from the optional template, else a stub)
    git         `git init`
    canon_group the group appended to the product's canon_sources.json (the file room/canon_serve.py reads)
    done        the marker removed

Nothing is copied from a machine or user config, and the legacy librarian's config is never touched. canon_sources.json is written by a strict
read-modify-write under a cross-process lock on a sibling .lock file: an unreadable or non-object file is refused, never read as {},
and every other group is kept. Another process editing that file by hand is outside the lock.
"""
import contextlib
import json
from . import filelock
import os
import pathlib
import subprocess

from . import canon, canon_serve, config, jsonstore
from . import scaffold_text as text

MARKER = ".scaffold-incomplete"
ADOPT_MARKER = "adopting an existing repo"        # the marker's first words when the folder was already a git repo (P46-1)
DRAWERS = ("canon", "canon/foundation", "canon/project", "canon/infra", "canon/build-specs", "canon/jc-reports", "canon/handoffs",
           "canon/changelog", "canon/tracks", "canon/_archive", "_scratch", "trash", ".claude", ".codex/rules")       # the original scaffolder's 14
GITIGNORE_EXTRA = ("node_modules/", ".env", ".env.*", "*.log", "secrets/")       # beside text.GITIGNORE_BLOCK; the project's secrets folder is covered from the first commit (P46-1)
GITIGNORE_WANTED = tuple(line for line in text.GITIGNORE_BLOCK.splitlines() if line and not line.startswith("#")) + GITIGNORE_EXTRA


class ScaffoldError(Exception):
    """A step failed. `step` names it, `done` the steps that passed, `files_left` a sample of what is on disk now (paths under the project;
    see _left). It lists existing paths, not what the scaffold made."""

    def __init__(self, step, message, done=(), files_left=()):
        super().__init__(f"{step}: {message}")
        self.step, self.message, self.done, self.files_left = step, message, list(done), list(files_left)


class ClashError(ScaffoldError):
    """The canon group name or this folder is already registered to something else (not an unreadable sources file)."""


def group_entry(root):
    """Only the keys room/canon_serve.py reads."""
    return {"root": str(root), "serve_dirs": ["canon"], "ignore_dirs": [], "ignore_files": [], "watch": True, "canon_dir": "canon",
            "spec_dir": "canon/build-specs", "handoff_dir": "canon/handoffs", "archive_dirs": ["canon/_archive"]}


def _imports():
    """The stub CLAUDE.md's @-import lines: each of the person's own universal docs (the machine config's universal_docs), under their
    universal folder (a space in it escaped with a backslash, the form Claude Code's memory docs give), in boot order. Refuses by name, before anything is written, when either is not configured."""
    try:
        docs = canon.universal_docs()
    except canon.CanonError as exc:
        raise ScaffoldError("check", f"{exc}; nothing was written") from None
    if not config.UNIVERSAL_ROOT:
        raise ScaffoldError("check", "no universal folder is configured: config.json needs universal_root; nothing was written")
    folder = pathlib.PureWindowsPath(config.UNIVERSAL_ROOT).as_posix().replace(" ", "\\ ")     # Claude Code ends an @-path at a space unless it is escaped
    return "".join(f"@{folder}/{doc}\n" for doc in docs)


def _files(name, imports, create_id="", own=()):
    """[(path, text)] in the original scaffolder's order. CLAUDE.md is the optional template (see scaffold()), this is its stub, which
    opens with `imports`. `own` is the adopted repo's own foundation docs, which BOOT.md's read order then names in place of the two skeletons."""
    claude = (f"{imports}\n"
              f"# {name} — Claude Code's layer\n\nThe drawers follow The_Repo_Standard.md §1–§2. `_scratch/` for working files, `trash/` for "
              f"what an agent would delete, `canon/` for canon.\n\n{text.footer()}\n")
    agents = (f"# AGENTS.md — {name}\n\nCodex's layer: write scope, invariants, review posture. Same boundary as Claude Code. Do not author canon; "
              f"drafts go to `_scratch/`; junk goes to `trash/`. Fill in.\n\n{text.footer()}\n")
    return [("CLAUDE.md", claude), ("AGENTS.md", agents), ("canon/BOOT.md", text.skel_boot(name, create_id, own)),
            (f"canon/foundation/{name}_Project_Canon.md", text.skel_project_canon(name)),
            (f"canon/foundation/{name}_Infrastructure.md", text.skel_infrastructure(name)),
            (".gitignore", text.GITIGNORE_BLOCK + "\n" + "".join(f"{line}\n" for line in GITIGNORE_EXTRA)),
            ("canon/changelog/_README.md", f"# changelog\n\nOne file per session: `CHANGELOG_YYYY-MM-DD_<slug>.md`, date-first.\n"),
            ("trash/.gitignore", "*\n")]       # what trash.move writes on first use, so a fresh room's trash/ already ignores itself


def _read_sources(path):
    """The strict read: absent is an error (the product's file is imported once, never invented here), as is anything but an object."""
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ScaffoldError("check", f"{path} does not exist, so a new canon group has nowhere to go") from None
    except (OSError, ValueError) as exc:
        raise ScaffoldError("check", f"{path} is unreadable ({type(exc).__name__}); not touched") from None
    if not isinstance(data, dict):
        raise ScaffoldError("check", f"{path} is not a JSON object; not touched")
    return data


def _key(path):
    return os.path.normcase(os.path.realpath(str(path)))


def _gone(registered):
    """True only when `registered` is an absolute path whose drive or share answers and the path itself is FileNotFoundError. A relative
    path, an anchor that does not answer (an offline share, an unplugged or locked drive) and any other OSError on the path are not proof
    of absence: -> a reason string, which the caller refuses by name. False when the path exists."""
    if not os.path.isabs(registered):
        return "it is not an absolute path"
    anchor = os.path.splitdrive(registered)[0] + ("\\" if os.name == "nt" else "/")      # POSIX has no drive: the root is the anchor
    try:
        os.stat(anchor)
    except OSError as exc:
        return f"its drive or share {anchor} does not answer ({type(exc).__name__})"
    try:
        os.stat(registered)
    except FileNotFoundError:
        return True
    except OSError as exc:
        return f"it cannot be read ({type(exc).__name__})"
    return False


def group_for(data, root, slug):
    """The canon group name for `root`: the one group already registered at this root (adopted whole, so Create never registers a second
    group nor refuses one), else `slug`, the folder-name rule. Two or more groups on one root raise ClashError: guests.boot_tag cannot
    choose between them either."""
    held = [name for name, row in data.items() if isinstance(row, dict) and row.get("root") is not None and _key(row["root"]) == _key(root)]
    if len(held) > 1:
        raise ClashError("check", f"this folder {root} is already canon groups {sorted(held)}; nothing was written")
    return held[0] if held else slug


def _clash(data, group, root, claimed=frozenset()):
    """-> "present" when this exact group already points at this root (a resumed run), None when free, ("replace", old root) when the group
    name is held by a root that _gone proves absent and no room in `claimed` (normalized project_dir keys) owns it, else raises ClashError
    naming both paths. A root _gone cannot prove absent is refused with its reason, never replaced."""
    replace = None
    for name, row in data.items():
        registered = row.get("root") if isinstance(row, dict) else None
        same_root = registered is not None and _key(registered) == _key(root)
        if name == group and same_root:
            return "present"
        if same_root:
            raise ClashError("check", f"this folder {root} is already canon group {name!r}, not {group!r}")
        if name == group:
            if isinstance(registered, str) and registered and _key(registered) not in claimed:
                gone = _gone(registered)
                if gone is True:
                    replace = registered
                    continue
                if gone:
                    raise ClashError("check", f"canon group {group!r} is registered to {registered}, which is not proven gone: {gone}; "
                                              f"this folder is {root}")
            raise ClashError("check", f"canon group {group!r} is already registered to {registered or 'another root'}, and this folder is {root}")
    return None if replace is None else ("replace", replace)


@contextlib.contextmanager
def _locked(path):
    path = pathlib.Path(path)
    with open(str(path) + ".lock", "a+b") as lock:
        lock.seek(0)
        filelock.lock(lock.fileno())
        try:
            yield
        finally:
            lock.seek(0)
            filelock.unlock(lock.fileno())


LEFT_SHOWN = 50                       # paths _left lists
LEFT_SCAN = 2000                      # entries _left looks at before it stops walking
LEFT_SKIP = (".git", "node_modules")  # never entered: an adopted repo's own internals are not "left behind"


def _left(root):
    """A SAMPLE of what is on disk under `root` now, for a failure message: at most LEFT_SHOWN paths (the first the walk meets, sorted), .git and
    node_modules not entered, and a last line saying how many more were seen ("+" when the walk stopped at LEFT_SCAN, so the count is a floor).
    An unlistable folder is skipped, never raised: this runs inside the handlers, and the step's own error must be the one the caller gets."""
    shown, seen = [], 0
    for folder, dirs, files in os.walk(root, onerror=lambda _exc: None):
        dirs[:] = [d for d in dirs if d not in LEFT_SKIP]
        for entry in dirs + files:
            seen += 1
            if len(shown) < LEFT_SHOWN:
                shown.append(os.path.relpath(os.path.join(folder, entry), root).replace("\\", "/"))
            if seen >= LEFT_SCAN:
                break
        if seen >= LEFT_SCAN:
            break
    shown.sort()
    if seen > len(shown):
        shown.append(f"... {seen - len(shown)}{'+' if seen >= LEFT_SCAN else ''} more not listed")
    return shown


def foundation_docs(root):
    """The top-level .md files in canon/foundation, sorted: the rule canon._mds applies at boot. A subfolder or a non-md file is not a
    foundation doc, so it neither keeps the skeletons from being written nor counts as a served foundation. [] when there are none."""
    try:
        return canon._mds(pathlib.Path(root) / "canon" / "foundation", "foundation")
    except canon.CanonError:
        return []


def has_foundation_doc(root):
    return bool(foundation_docs(root))


def gitignore_missing(raw):
    """The scaffold's ignore lines that the .gitignore text `raw` lacks, in order."""
    have = {line.strip() for line in raw.splitlines()}
    return [line for line in GITIGNORE_WANTED if line not in have]


def _gitignore_add(path):
    """P46-1: append the scaffold's ignore lines that an existing .gitignore lacks, in its own line ending; -> the lines added.
    Nothing else in the file is touched, and a file that already holds them all is not rewritten."""
    raw = path.read_bytes().decode("utf-8", errors="surrogateescape")
    missing = gitignore_missing(raw)
    if missing:
        eol = "\r\n" if "\r\n" in raw else "\n"
        tmp = path.with_name(path.name + ".scaffold-tmp")
        try:
            tmp.write_bytes((raw + ("" if not raw or raw.endswith("\n") else eol) + eol.join(missing) + eol).encode("utf-8", errors="surrogateescape"))
            os.replace(tmp, path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)            # a read-only or locked .gitignore must not leave a temp in the user's repo
            raise
    return missing


def _template(templates, name):
    """CLAUDE.md.template, filled; None when it is absent or unreadable (optional data: the stub stands in)."""
    path = pathlib.Path(templates) / "CLAUDE.md.template"
    try:
        return text.render_template(path, name) if path.is_file() else None
    except (OSError, ValueError):
        return None


def scaffold(project_dir, sources=None, templates=None, run=subprocess.run, create_id="", claimed=()):
    """`create_id` stamps the BOOT.md this run writes (`create: <id>` in its frontmatter), the Create Room flow's provenance mark.
    `claimed` is every registered room's project_dir: the caller's duty, because a gone root is replaced only when none of them is it."""
    if not isinstance(project_dir, str) or not os.path.isabs(project_dir):       # before any path is built or any file touched
        raise ScaffoldError("check", "project_dir must be an absolute path string; nothing was written")
    root = pathlib.Path(project_dir)
    sources = pathlib.Path(sources or canon_serve.CONFIG)
    try:
        name = text.slug(root.name)             # the original's rule: the group key and the foundation files' stem
    except ValueError as exc:
        raise ScaffoldError("check", str(exc)) from None
    group = name
    imports = _imports()
    if root.exists() and not root.is_dir():
        raise ScaffoldError("check", f"{root} is not a folder")
    try:
        contents = [p.name for p in root.iterdir()] if root.exists() else []
        if contents and MARKER not in contents and ".git" not in contents:
            raise ScaffoldError("check", f"{root} is not empty and is neither a git repo nor an unfinished scaffold; nothing was written")
        if MARKER in contents:                      # a resumed adopt says so in its marker, so it resumes as an adopt
            adopt = (root / MARKER).read_text(encoding="utf-8", errors="replace").startswith(ADOPT_MARKER)
        else:
            adopt = bool(contents)                  # a non-empty folder that got past the check above holds a .git
    except OSError as exc:
        raise ScaffoldError("check", f"{root} cannot be read ({type(exc).__name__}: {exc}); nothing was written") from None
    claimed = {_key(p) for p in claimed}
    data = _read_sources(sources)
    name = group = group_for(data, root, name)         # a root that is already a canon group keeps that group and its name
    clash = _clash(data, group, root, claimed)
    done = ["check"]
    added, kept, ignore_added = [], [], []
    try:
        own = foundation_docs(root) if adopt else []
        held = bool(own)                            # an existing foundation keeps its own files: no skeleton is written beside them
        root.mkdir(parents=True, exist_ok=True)       # the marker comes first so a failure in the drawers can be resumed; if the root or marker itself fails, nothing marks the folder
        (root / MARKER).write_text((ADOPT_MARKER + "; removed when every step passed\n") if adopt else "scaffold started; removed when every step passed\n", encoding="utf-8")
        for drawer in DRAWERS:
            (root / drawer).mkdir(parents=True, exist_ok=True)
        files = dict(_files(name, imports, create_id, own))
        files["CLAUDE.md"] = (_template(templates, name) if templates else None) or files["CLAUDE.md"]
        for rel, body in files.items():
            if (root / rel).exists():                                                         # an existing file is kept, never overwritten
                kept.append(rel)
                continue
            if held and rel.startswith("canon/foundation/"):                                  # the repo's own foundation stands: neither written nor "kept"
                continue
            (root / rel).write_text(body, encoding="utf-8", newline="")
            added.append(rel)
        if ".gitignore" in kept:
            ignore_added = _gitignore_add(root / ".gitignore")
    except OSError as exc:
        raise ScaffoldError("files", f"{type(exc).__name__}: {exc}", done, _left(root)) from None
    done.append("files")
    if adopt:                                       # the repo is already there; its history and config are not touched
        git = "kept"
    else:
        git = "ok"
        try:
            result = run(["git", "init", str(root)], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ScaffoldError("git", f"{type(exc).__name__}: {exc}", done, _left(root)) from None
        if result.returncode:
            raise ScaffoldError("git", f"git init exited {result.returncode}: {(result.stderr or '').strip()[:200]}", done, _left(root))
    done.append("git")
    try:
        with _locked(sources):
            data = _read_sources(sources)           # again, inside the lock: what is written is what was read under it
            clash = _clash(data, group, root, claimed)
            if clash is None or isinstance(clash, tuple):
                data[group] = group_entry(root)           # a replace swaps this one entry; every other group is kept
                jsonstore.write_atomic(sources, data)
    except ScaffoldError as exc:
        raise type(exc)("canon_group", exc.message, done, _left(root)) from None
    except OSError as exc:
        raise ScaffoldError("canon_group", f"{type(exc).__name__}: {exc}", done, _left(root)) from None
    done.append("canon_group")
    try:
        (root / MARKER).unlink(missing_ok=True)
    except OSError as exc:
        raise ScaffoldError("done", f"the marker could not be removed ({type(exc).__name__})", done, _left(root)) from None
    result = {"group": group, "canon_group": "replaced" if isinstance(clash, tuple) else clash or "added", "git": git, "done": done + ["done"],
              "mode": "adopt" if adopt else "new", "added": added, "kept": kept, "gitignore_added": ignore_added}
    if isinstance(clash, tuple):
        result.update(replaced_root=clash[1], new_root=str(root))
    return result
