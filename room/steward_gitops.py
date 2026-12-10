"""orch#144 S7b(i): a linked room runs one git op on the Steward's order, judged by the Steward's own rules.

    out = steward_gitops.run(project_dir, once, record, emit, receipt_id, body)

Target side only: the route in server.py authenticates the Steward (steward_link.require) and binds `once`/`record` (the receipt rail) and `emit`
(the log) to this room. The op is rendered to an exact argv by steward_judge.render (never a shell, never a request path), judged by
steward_judge.judge on room/steward_rules.toml (the target's rules.toml is not read), and run only on an exact allow. Before it runs, the
body's `expect` is compared with a fresh read of the repo (steward_git.view), and an op that would touch a worktree a chair is bound to is
refused naming the chair: the Steward's authority does not make a live chair's tree safe to change.

One receipt id is one action (the S6b rail). Two `steward_override` log rows share its id: `intent` before anything is judged or run and
`outcome` after. A crash between them leaves the intent alone, which reads as "may have acted, never replayed". Outcomes: ran, refused (nothing
changed, or git refused by name), ambiguous (git may have run and did not answer in time, or a worktree add or remove failed partway).
"""
import json
import os
import re
import subprocess
import threading

from . import config, projectmap, steward, steward_export, steward_git, steward_judge as sj, steward_link, worktrees

ACTION = "steward_git"
EVENT = "steward_override"
RAN, REFUSED, AMBIGUOUS = "ran", "refused", "ambiguous"
OUTCOMES = (RAN, REFUSED, AMBIGUOUS)
RAIL = {RAN: "ok", REFUSED: "refused", AMBIGUOUS: "partial"}         # steward_link.OUTCOMES, which a replay maps back
KEYS, NEEDED = ("op", "args", "expect"), ("op", "args")
EXPECT = {"fetch": (), "worktree_list": (), "status": (), "prune": ("prunable_sha",), "worktree_add": ("base_ref", "base_head", "path_absent"),
          "worktree_remove": ("head", "dirty"), "worktree_stash_remove": ("head",), "ff": ("branch", "head", "source_ref", "source_head", "dirty"),
          "branch_delete": ("branch", "tip")}
READ_OPS = ("fetch", "worktree_list", "status")    # the only ops that run on a view with errors in it; every other op refuses on any
STASH_REMOVE = "worktree_stash_remove"             # stash the dirt, pin the stash, then the plain remove: never --force
REMOVES = ("worktree_remove", STASH_REMOVE)
HALF_OPS = ("worktree_add", *REMOVES)              # a failed one may have acted: add -b makes its branch first, remove deletes files before its entry
UNMERGED = ("DD", "AU", "UD", "UA", "DU", "AA", "UU")
# A bounded screen of file NAMES, not a content check: an untracked file whose name looks like a credential is never stashed, because the
# stash would write its bytes into the repo's object store.
SECRET_NAME = re.compile(r"(?i)(?:^|/)(?:\.env[^/]*|\.netrc|\.npmrc|\.pypirc|id_(?:rsa|dsa|ecdsa|ed25519)[^/]*|auth\.json|[^/]*\.(?:pem|key|p12|pfx|token)"
                         r"|[^/]*(?:secret|credential|password|passwd|token|apikey|api_key)[^/]*)$")
WORKTREE_OPS = ("status", "ff")        # these take args.worktree: a path as the git view names it, resolved here against the repo's own list
OID = re.compile(r"[0-9a-f]{40}")
TAIL, TIMEOUT_S = 400, 120
REDIRECT = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")     # an inherited one would make git ignore `-C <repo>`
MIN_GIT = (2, 31)                        # GIT_CONFIG_COUNT/KEY/VALUE, which turns hooks off without touching the judged command line
_LOCK = threading.Lock()                  # serializes Steward git calls against each other; worktrees.FENCE (taken with it in run) stops a Desk bind landing between the checks in _prepare and git's end. A commit by a chair is still not stopped
_version = []


class GitOpError(Exception):
    """A refusal the route answers: `status` is the HTTP code, `detail` the sentence."""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _keys(body):
    if not isinstance(body, dict):
        raise GitOpError(400, "/api/steward/git takes an object")
    extra, missing = sorted(map(str, set(body) - set(KEYS))), [k for k in NEEDED if k not in body]
    if extra or missing:
        raise GitOpError(400, f"/api/steward/git takes {sorted(KEYS)}" + (f"; it does not handle {extra}" if extra else "")
                         + (f"; missing {missing}" if missing else ""))
    op = body["op"]
    if not isinstance(op, str) or op not in sj.OPS:
        raise GitOpError(400, f"op is one of {sorted(sj.OPS)}")
    args, expect = body["args"], body.get("expect", {})
    if not isinstance(args, dict) or not isinstance(expect, dict):
        raise GitOpError(400, "args and expect are objects")
    if set(expect) != set(EXPECT[op]):
        raise GitOpError(400, f"{op} expects exactly {list(EXPECT[op])}")
    return {"op": op, "args": args, "expect": expect}


def _check(receipt_id):
    if not (isinstance(receipt_id, str) and steward_link.RECEIPT_ID.fullmatch(receipt_id)):
        raise GitOpError(400, "the receipt id is 32 lowercase hex")
    if steward.is_steward_room():
        raise GitOpError(409, "the steward room runs no git op on itself")


def _answer(receipt_id, req, out, repeat=False):
    """The 200 body: the receipt echo, the op as understood, and the outcome. Every field here is already scrubbed and bounded."""
    keep = ("command", "exit", "tail", "rule", "head_before", "head_after", "noop", "unbound", "reason", "backup")
    return {"receipt": {"id": receipt_id}, "op": req["op"], "outcome": out["outcome"], **({"repeat": True} if repeat else {}),
            **({"pin": f"refs/tags/steward-backup/{receipt_id}"} if out.get("pinned") else {}),     # named only once the tag verified; the name is the receipt's, so it is not stored twice
            **{k: out[k] for k in keep if k in out}}


def _recorded(receipt_id, req, recorded):
    """A repeat: the recorded answer, a recorded refusal raised again, or a named unknown. Never a run."""
    try:
        out = json.loads(recorded["detail"])
        if not (isinstance(out, dict) and out.get("outcome") in OUTCOMES):
            raise ValueError(out)
    except (TypeError, KeyError, ValueError):
        return {"receipt": {"id": receipt_id}, "op": req["op"], "outcome": "unknown", "repeat": True,
                "reason": "this receipt's result was recorded but cannot be read; nothing was re-run"}
    if out["outcome"] == REFUSED:
        raise GitOpError(409, f"refused (receipt {receipt_id[:8]}, recorded): {out.get('reason')}")
    return _answer(receipt_id, req, out, repeat=True)


def _oid(value):
    return isinstance(value, str) and OID.fullmatch(value) is not None


def _rev(repo, ref):
    """The full commit oid `ref` names in the repo, or None."""
    try:
        out = projectmap._Git(repo)("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    except projectmap.GitError:
        return None
    return out if _oid(out) else None


def _rel(name):
    return f"_scratch/wt/{name}"


def _find(view, path):
    return next((w for w in view.get("worktrees", []) if w["path"] == path), None)


def _expect_fault(req, view, repo):
    """-> None when the fresh read matches the body's `expect`, else the first difference, named."""
    op, args, e = req["op"], req["args"], req["expect"]
    if op in ("fetch", "worktree_list", "status"):
        return None                          # reads (and a fetch, which moves only remote-tracking refs): nothing to compare
    if op == "prune":
        return None if view.get("prunable_sha") == e["prunable_sha"] else "prunable_sha changed since the Steward read it"
    if op == "worktree_add":
        if e["path_absent"] is not True or e["base_ref"] != args["base_ref"]:
            return "expect.path_absent must be true and expect.base_ref must equal args.base_ref"
        if _rev(repo, args["base_ref"]) != e["base_head"] or not _oid(e["base_head"]):
            return f"{args['base_ref']} is not at expect.base_head"
        if _find(view, _rel(args["name"])) or os.path.exists(f"{repo}/{_rel(args['name'])}"):
            return f"{_rel(args['name'])} already exists"
        return None
    if op == "branch_delete":
        tip = next((b["tip"] for b in view.get("branches", []) if b["name"] == args["branch"]), None)
        if e["branch"] != args["branch"] or tip is None or tip != e["tip"] or not _oid(e["tip"]):
            return f"branch {args['branch']} is not at expect.tip"
        return None
    path = _rel(args["name"]) if op in REMOVES else args["worktree"]
    w = _find(view, path)
    if w is None:
        return f"{path} is not a worktree of this repo"
    if op != STASH_REMOVE and (e["dirty"] is not False or w.get("dirty_count") != 0):
        return f"{path} is not clean (dirty_count {w.get('dirty_count')}); expect.dirty must be false"
    if w["head"] != e["head"] or not _oid(e["head"]):
        return f"{path} is not at expect.head"
    if op == STASH_REMOVE and "locked" in w["flags"]:
        return f"{path} is locked: git would refuse the remove after the stash had moved its changes, so unlock it first"
    if op == "ff":
        if e["branch"] != w["branch"] or e["source_ref"] != args["source_ref"] or _rev(repo, args["source_ref"]) != e["source_head"] or not _oid(e["source_head"]):
            return f"{path} is not on expect.branch, or {args['source_ref']} is not at expect.source_head"
    return None


def _dirt_paths(req):
    """-> the worktree paths whose dirt this op compares (the only trees `git status` runs in), as the git view names them. The read is
    otherwise complete: every worktree, binding and branch, however many the repo has."""
    op, args = req["op"], req["args"]
    if op in REMOVES and isinstance(args.get("name"), str):
        return [_rel(args["name"])]
    if op in WORKTREE_OPS and isinstance(args.get("worktree"), str):
        return [args["worktree"]]
    return []


def _bound_fault(req, view):
    """-> the refusal when the op would touch a worktree a chair is bound to (the main checkout is nobody's builder worktree), else None."""
    op, args = req["op"], req["args"]
    if op in REMOVES:
        w = _find(view, _rel(args["name"]))
    elif op == "ff":
        w = _find(view, args["worktree"])
    elif op == "branch_delete":
        w = next((x for x in view.get("worktrees", []) if x["branch"] == args["branch"] and x.get("bound_chair")), None)
    elif op == "prune":
        w = next((x for x in view.get("worktrees", []) if "prunable" in x["flags"] and x.get("bound_chair")), None)
    else:
        return None
    if w and w.get("bound_chair") and w["path"] != ".":
        return f"{w['path']} is bound to {w['bound_chair']}; ask that room's Desk to release it first"
    return None


def _git_ok():
    """Whether this git can turn hooks off through the environment (>= MIN_GIT). Read once."""
    if not _version:
        try:
            text = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout
            _version.append(tuple(int(p) for p in re.search(r"(\d+)\.(\d+)", text).groups()))
        except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
            _version.append((0, 0))
    return _version[0] >= MIN_GIT


def _env():
    """The child's environment: git hooks off by environment, never by a command-line override. core.hooksPath names a directory that is never
    created (under the room's state, which no chair writes), so git finds no hook to run and this code writes nothing. The variables that
    point git at another repository are dropped, so `-C <repo>` is the repository the judged command names."""
    empty = config.STATE / "steward_nohooks"
    return {**{k: v for k, v in os.environ.items() if k not in REDIRECT}, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": str(empty),
            "GIT_TERMINAL_PROMPT": "0"}


def _execute(argv, repo):
    """-> (exit code, scrubbed output tail). TimeoutExpired is the caller's ambiguous."""
    done = subprocess.run(argv, cwd=repo, env=_env(), capture_output=True, timeout=TIMEOUT_S, stdin=subprocess.DEVNULL, check=False)
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    return done.returncode, steward_export.scrub_text(text[-TAIL:]).strip()


class _Stop(Exception):
    """An early end of run(): the outcome and the fields finish() records."""

    def __init__(self, outcome, **fields):
        super().__init__(outcome)
        self.outcome, self.fields = outcome, fields


def _where(repo, w):
    """The directory a worktree op runs in: the repo for the main checkout, else the view's path joined to it (a path outside the repo stays absolute)."""
    path = w["path"]
    if path == ".":
        return repo
    # A drive-spelled path is absolute even where os.path.isabs says no (POSIX), as the rest of the room reads them.
    return (path if os.path.isabs(path) or re.match(r"[A-Za-z]:[\\/]", path) else os.path.join(repo, path)).replace("\\", "/")


def _refuse_sibling_root():
    """Raises _Stop(REFUSED) for a room whose marker puts worktrees on a sibling root, or whose marker cannot be read. P46-7b is not built:
    _rel and steward_judge._wt name only _scratch/wt, so a Steward worktree add, remove or stash there would judge the wrong folder."""
    try:
        sibling = worktrees.marked(config.ROOM_HOME)
    except worktrees.WorktreeError as e:
        raise _Stop(REFUSED, reason=f"{e}; nothing was run") from None
    if sibling:
        raise _Stop(REFUSED, reason=f"this room's worktrees are on a sibling root ({worktrees.SIBLING_MARKER}); the Steward's worktree add, "
                                    "remove and stash on that root are not built (P46-7b), so nothing was run")


def _prepare(req, repo, project_dir, view):
    """-> (argv, where, rule): everything that must hold before git runs. Raises _Stop(REFUSED) naming the first failure; an exception nobody
    expected here is also a refusal, because nothing has run yet."""
    try:
        if req["op"] in HALF_OPS:
            _refuse_sibling_root()
        view_ = (view or steward_git.view)(project_dir, only=_dirt_paths(req))
        if view_.get("errors") and (req["op"] not in READ_OPS or not view_.get("worktrees")):     # a partial view cannot vouch for bindings or dirt
            raise _Stop(REFUSED, reason=f"the repo could not be read completely: {view_['errors'][0]}")
        args, where = dict(req["args"]), None
        if req["op"] in WORKTREE_OPS:
            w = _find(view_, args.pop("worktree", None))
            if w is None:
                raise _Stop(REFUSED, reason="args.worktree is not a worktree of this repo")
            where = _where(repo, w)
        argv = sj.render(req["op"], args, repo, where)
        verdict = sj.judge(" ".join(argv), sj.STEWARD_ACTOR, repo)
        rule = verdict["class"]
        if verdict["disposition"] != "allow":
            raise _Stop(REFUSED, rule=rule, reason=f"refused by the Steward's rules ({rule}): {verdict['why']}"[:300])
        fault = _expect_fault(req, view_, repo) or _bound_fault(req, view_)
        if fault:
            raise _Stop(REFUSED, rule=rule, reason=fault)
        if not _git_ok():
            raise _Stop(REFUSED, rule=rule, reason=f"git is older than {'.'.join(map(str, MIN_GIT))}: hooks cannot be turned off, so nothing was run")
    except sj.ArgError as e:
        raise _Stop(REFUSED, reason=f"{e}") from None
    except _Stop:
        raise
    except Exception as e:                      # noqa: BLE001 - nothing has run, so this reads as a refusal and not as "may have acted"
        raise _Stop(REFUSED, reason=f"{type(e).__name__} before anything ran; nothing was run") from None
    return argv, where, rule


def _perform(req, repo, argv, where, rule, execute):
    """-> (outcome, fields) once git has been started: ran, refused (git said no, nothing changed), or ambiguous. Raises _Stop for a timeout or a
    git that would not start."""
    op, command = req["op"], steward_export.scrub_text(" ".join(argv))[:300]
    before = _rev(where, "HEAD") if where else None
    try:
        code, tail = (execute or _execute)(argv, repo)
    except subprocess.TimeoutExpired:
        raise _Stop(AMBIGUOUS, rule=rule, command=command, reason=f"git did not answer in {TIMEOUT_S} s; it may have run, never re-run") from None
    except OSError as e:
        raise _Stop(REFUSED, rule=rule, reason=f"git could not start: {type(e).__name__}") from None
    fields = {"rule": rule, "command": command, "exit": code, "tail": tail, "head_before": before, "head_after": _rev(where, "HEAD") if where else None}
    if code != 0 and op in HALF_OPS:
        return AMBIGUOUS, {**fields, "reason": f"git exited {code} and may have left a branch or part of a tree behind; read worktree_list and the branches, never re-run: {tail[-160:]}"}
    if code != 0:
        why = "ff-refused: not a fast-forward; the branch is unchanged" if op == "ff" and "fast-forward" in tail.lower() else f"git exited {code}: {tail[-160:]}"
        return REFUSED, {**fields, "reason": why}
    if op == "worktree_add":
        fields.update(unbound=True, reason="unbound: the Desk binds it to its builder")
    if op == "ff" and "already up to date" in tail.lower():
        fields["noop"] = True
    return RAN, fields


def _entries(text):
    """-> [(XY code, path)] from `status --porcelain=v1 -z`. A rename or copy carries its source path in the next field, which is skipped."""
    parts, out, i = text.split("\0"), [], 0
    while i < len(parts):
        part, i = parts[i], i + 1
        if part:
            out.append((part[:2], part[3:]))
            i += part[0] in "RC"
    return out


def _unstashable(git, entries):
    """-> the first reason a stash would not keep this tree whole (or would copy a credential into the object store), else None."""
    for code, path in entries:
        shown = steward_export.scrub_text(path)[:80]
        if code == "!!":
            return f"{shown} is ignored: a stash does not keep it and the remove would delete it"
        if code in UNMERGED:
            return f"{shown} is unmerged: a stash cannot take it"
        if code == "??" and SECRET_NAME.search(path):
            return f"untracked {shown} is named like a credential: a stash would copy it into the object store"
    if any(line.startswith("160000 ") for line in git("ls-files", "-s", "-z").split("\0")):
        return "the tree holds a submodule, which a stash does not keep"
    return None


def _denied(argv, repo):
    """-> the Steward rules' reason when they do not allow `argv`, else None."""
    verdict = sj.judge(" ".join(argv), sj.STEWARD_ACTOR, repo)
    return None if verdict["disposition"] == "allow" else f"refused by the Steward's rules ({verdict['class']}): {verdict['why']}"[:300]


def _stashes(git):
    """-> [(oid, subject)] of the repo's stash stack, newest first. The stack is shared by every worktree, so our stash is found by its
    receipt subject, never by position. A failed read raises GitError."""
    return [tuple(line.split("\0", 1)) for line in git("stash", "list", "--format=%H%x00%s").split("\n") if "\0" in line]


def _backup(req, repo, receipt_id, emit, meta, execute, rule):
    """-> {"backup": <stash commit oid>, "pinned": True} once a dirty worktree's changes are stashed, pinned under tag steward-backup/<receipt>
    and the tree reads clean; {} when it was clean already. Raises _Stop. Before `stash push` starts every stop is REFUSED, and nothing has
    run. From then on a stop is AMBIGUOUS and carries the oid as soon as it is known, and `pinned` only once the tag verified, unless a nonzero
    stash is proved (by reads that succeeded) to have left the status and the stash stack as they were: the stash may have moved the dirt,
    so a retry is never invited."""
    wt = f"{repo}/{_rel(req['args']['name'])}"
    status = ("status", "--porcelain=v1", "-z", "--ignored", "--untracked-files=all")
    git = projectmap._Git(wt)
    try:
        before = git(*status)
        entries = _entries(before)
        fault = _unstashable(git, entries) if entries else None
        known = _stashes(git)
    except projectmap.GitError as e:
        raise _Stop(REFUSED, rule=rule, reason=f"the worktree could not be read, nothing was run: {steward_export.scrub_text(str(e))[:120]}") from None
    if fault:
        raise _Stop(REFUSED, rule=rule, reason=fault)
    if not entries:
        return {}
    stash, pin_ref = sj.render_stash(wt, receipt_id), f"refs/tags/steward-backup/{receipt_id}"
    why = _denied(stash, repo) or _denied(sj.render_pin(repo, receipt_id, "0" * 40), repo)
    if why:
        raise _Stop(REFUSED, rule=rule, reason=why)
    held = {}

    def stop(reason):
        raise _Stop(AMBIGUOUS, rule=rule, reason=reason, **held)

    try:
        code, tail = (execute or _execute)(stash, repo)
    except subprocess.TimeoutExpired:
        stop(f"git stash did not answer in {TIMEOUT_S} s; it may have run, read git stash list, never re-run")
    except OSError as e:
        raise _Stop(REFUSED, rule=rule, reason=f"git could not start: {type(e).__name__}") from None
    try:
        git = projectmap._Git(wt)
        now = _stashes(git)
        mine = [oid for oid, subject in now if f"steward-backup-{receipt_id}" in subject and (oid, subject) not in known]
        if len(mine) == 1:
            held["backup"] = mine[0]
        if code != 0:
            if git(*status) == before and now == known:
                raise _Stop(REFUSED, rule=rule, reason=f"git stash exited {code} and the tree is unchanged: {tail[-120:]}")
            stop(f"git stash exited {code} and the tree changed; read git stash list, never re-run: {tail[-100:]}")
        if "backup" not in held:
            stop("git stash ran but its stash commit could not be identified; read git stash list, never re-run")
        oid = held["backup"]
        pin = sj.render_pin(repo, receipt_id, oid)
        why = _denied(pin, repo)
        if why:
            stop(f"stash made, not pinned, nothing removed: {why}")
        code, tail = (execute or _execute)(pin, repo)
        if code != 0 or _rev(repo, pin_ref) != oid:
            stop(f"stash made, not pinned, nothing removed: {tail[-100:]}")
        held["pinned"] = True
        if _entries(git(*status)):
            stop("stash made and pinned, but the tree is not clean after it; nothing removed")
    except subprocess.TimeoutExpired:
        stop("a git step after the stash did not answer in time; nothing was removed")
    except (projectmap.GitError, OSError) as e:
        stop(f"a git step after the stash failed ({type(e).__name__}); nothing was removed")
    if not emit("backup_ready", {**meta, "backup": oid, "pin": pin_ref}):
        stop("stash made and pinned, nothing removed: the backup_ready row was not logged")
    return held


def run(project_dir, once, record, emit, receipt_id, body, view=None, execute=None):
    """-> the 200 body. Raises GitOpError: 400 for a bad receipt id or body, 409 for the steward room, a pending or changed receipt, a rule's deny,
    a failed `expect`, a bound worktree, or git's own refusal. `once(receipt_id, action, sha)` -> (state, {outcome, detail}|None); `record(receipt_id,
    outcome, detail)`; `emit(phase, meta)` -> whether the `steward_override` row was written."""
    _check(receipt_id)
    req = _keys(body)
    repo = str(project_dir).replace("\\", "/")
    state, recorded = once(receipt_id, ACTION, steward_link.action_sha(ACTION, repo, req))
    if state == steward_link.SAME_DONE:
        return _recorded(receipt_id, req, recorded)
    if state == steward_link.PENDING:
        raise GitOpError(409, f"pending: receipt {receipt_id[:8]} has an intent and no outcome; nothing is re-run")
    if state == steward_link.CHANGED:
        raise GitOpError(409, f"refused: receipt {receipt_id[:8]} was used for another action")
    meta = {"op": req["op"], "receipt_id": receipt_id}

    def finish(outcome, **fields):
        """Record the outcome on the rail and as the override row's second half; a refusal is raised."""
        out = {"outcome": outcome, **fields}
        try:
            record(receipt_id, RAIL[outcome], steward_link.detail(**{k: out[k] for k in ("outcome", "reason", "rule", "exit", "backup", "pinned") if k in out}))
        except Exception:                      # noqa: BLE001 - the action stands either way; the row below still says what happened
            out["reason"] = (out.get("reason") or "") + " (the receipt outcome was not recorded)"
        logged = emit("outcome", {**meta, **{k: out[k] for k in ("outcome", "rule", "exit", "head_before", "head_after", "backup", "pinned") if k in out}})
        if not logged:
            out["reason"] = (out.get("reason") or "") + " (the override row was not logged)"
        if outcome == REFUSED:
            raise GitOpError(409, out.get("reason") or "refused")
        return _answer(receipt_id, req, out)

    if not emit("intent", meta):
        record(receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason="the override row could not be logged; nothing was run"))
        raise GitOpError(409, "refused: the steward_override intent row could not be logged, so nothing was run")
    with _LOCK, worktrees.FENCE:          # R16: no Desk bind between the bound-worktree read in _prepare and the end of git (stash included)
        backup = {}
        try:
            argv, where, rule = _prepare(req, repo, project_dir, view)
            if req["op"] == STASH_REMOVE:
                backup = _backup(req, repo, receipt_id, emit, meta, execute, rule)
            outcome, fields = _perform(req, repo, argv, where, rule, execute)
        except _Stop as stop:
            return finish(AMBIGUOUS if backup and stop.outcome == REFUSED else stop.outcome, **{**backup, **stop.fields})   # a stash exists: never a plain refusal
        return finish(outcome, **{**fields, **backup})
