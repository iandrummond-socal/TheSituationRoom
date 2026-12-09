"""A stand-in for `codex app-server --stdio`, for test_codex.py. It speaks the 0.154.0 wire shapes cxc
measured (`_scratch/cxc_phase3_probe/wire.jsonl`) and derives its effective config FROM ITS OWN ARGV over a
baseline user config, so launch_argv is tested through the gates, not beside them.

Every server-request reply and every client request is appended to $FAKE_LOG as one JSON line.

    FAKE_EXTRA_MCP=name     the user config has one more enabled MCP server the manifest does not name
    FAKE_ROOM_REFUSED=1     thread/start fails the way a required room server refusing its token does
    FAKE_LIVE_EXTRA=name    mcpServerStatus/list reports a live server the config did not show
    FAKE_RESUME_NO_PATH=1   thread/resume answers a null thread.path; FAKE_READ_NO_PATH=1 / FAKE_READ_FAILS=1: thread/read does too / errors
    FAKE_NAME_FAILS=1       thread/name/set fails
    FAKE_MODEL=id          thread/start and thread/resume run this model whatever was asked (a request not honoured)
    FAKE_NO_MODEL=1         their responses leave out `model`, which the pinned schema requires
    FAKE_FORCE_REVIEWER=value  config/read reports this reviewer despite the launch override (empty means missing)
    FAKE_THREAD_SETTINGS=json overrides the thread response independently of config/read
    FAKE_OMIT_THREAD_SETTING=key omits a required thread response field
    FAKE_TURN_REVIEWER=value models reviewer drift before a turn's explicit override
    FAKE_HANG=method:path:N the first N `method` requests, counted in file `path` across every fake launched with it,
                            get no reply at all (cxc2's initialize at the 12:50Z restart, room:39189)
    FAKE_DELAY=method:secs  that method's reply is sent after secs (a slow answer, P23-235)
    FAKE_HOLD_TURN=1       a turn waits (3 s) after an approval for a turn/steer before it goes on (oc#282)

thread/start and thread/resume answer with the effective `model`, as the pinned v2 schema requires: the requested
one, else the user config's (USER_MODEL).

A turn's text scripts what happens in it: SHELL:<command>, PATCH:<path>, PATCH_UNSEEN, ASK, BREACH,
SYSTEM_ERROR (secret-bearing stderr, then a systemError status), AUTH_401 and AUTH_401_NO_COMPLETE (the vendor's
401 errors, then the systemError, with or without the failed turn/completed between them), and EXIT_IDLE (the process exits on its own after
the turn, rc 3).
DROP_ONCE and DROP_ALWAYS (each with an optional _NOIDLE suffix) are the owner's 10-7 vendor stream drop: ten retried
responseStreamDisconnected errors, then a bare systemError, once per text or on every turn.
"""
import json
import os
import sys
import threading
import time
import tomllib

LOG = os.environ.get("FAKE_LOG")


def user_mcp():
    """The user's inherited servers: the librarian always (the gate needs it), what $CODEX_HOME/config.toml defines, and
    FAKE_EXTRA_MCP. Read from the file like the real app-server, so a launch that disables a name the file lacks is tested
    against the real failure (below), not against a baseline the tests invented (oc#299)."""
    names = ["tsar"]
    try:
        with open(os.path.join(os.environ.get("CODEX_HOME", ""), "config.toml"), "rb") as fh:
            names += [n for n in tomllib.load(fh).get("mcp_servers", {}) if n not in names]
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return names + ([os.environ["FAKE_EXTRA_MCP"]] if os.environ.get("FAKE_EXTRA_MCP") else [])


USER_MCP = user_mcp()


def refuse_a_disable_of_an_absent_server():
    """Measured on codex-cli 0.160.1: `-c mcp_servers.<name>.enabled=false` for a name the user's file lacks builds a
    transport-less table and the app-server exits at once with `invalid transport`, naming another table."""
    argv = sys.argv[1:]
    for flag, arg in zip(argv, argv[1:]):
        key, _, value = arg.partition("=")
        parts = key.split(".")
        if flag == "-c" and parts[0] == "mcp_servers" and len(parts) == 3 and parts[2:] == ["enabled"] \
                and value == "false" and parts[1] not in USER_MCP:
            sys.stderr.write(f"Error: invalid transport\nin `mcp_servers.{parts[1]}`\n")
            sys.exit(1)


refuse_a_disable_of_an_absent_server()
FEATURES = {"apps": True, "plugins": True, "hooks": True, "request_permissions_tool": True,
            "exec_permission_approvals": True, "default_mode_request_user_input": False}
USER_MODEL = "gpt-5.5"              # what a thread runs when nobody names a model: the user config's, not the room's
lock = threading.Lock()
replies, waiting, steered = {}, {}, threading.Event()
counter = [100]
current_reviewer = [None]


def log(rec):
    if LOG:
        with lock, open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")


def send(msg):
    with lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def effective():
    argv, features, mcp = sys.argv[1:], dict(FEATURES), {n: {"enabled": True, "command": "x"} for n in USER_MCP}
    reviewer = "auto_review"             # a project config layer below the chair's -c override
    for i, a in enumerate(argv):
        if a in ("--enable", "--disable") and i + 1 < len(argv):
            features[argv[i + 1]] = a == "--enable"
        if a == "-c" and i + 1 < len(argv):
            key, _, value = argv[i + 1].partition("=")
            parts = key.split(".")
            if key == "approvals_reviewer":
                reviewer = value.strip('"')
            if parts[0] == "mcp_servers" and len(parts) == 3:
                server = mcp.setdefault(parts[1], {})
                server[parts[2]] = (value == "true") if parts[2] == "enabled" else value
    mcp.setdefault("room", {})["enabled"] = True
    for forced in filter(None, os.environ.get("FAKE_FORCE_FEATURE", "").split(",")):
        name, _, value = forced.partition("=")          # a config layer that outranks the launch flags
        features[name] = value == "true"
    if "FAKE_FORCE_REVIEWER" in os.environ:
        reviewer = os.environ["FAKE_FORCE_REVIEWER"] or None
    return features, mcp, reviewer


def server_request(method, params):
    """Ask the client something and wait for its answer, the way app-server blocks a turn on an approval."""
    with lock:
        counter[0] += 1
        rid = counter[0]
        waiting[rid] = threading.Event()
    send({"id": rid, "method": method, "params": params})
    waiting[rid].wait(20)
    reply = replies.get(rid)
    log({"server_request": method, "params": params, "reply": reply})
    if os.environ.get("FAKE_HOLD_TURN"):            # the turn stays open for the steer the room sends after a decline
        steered.wait(3)
    return reply


dropped = set()


def drops(text):
    """Whether this DROP_* turn is dropped: DROP_ONCE the first time its text is seen, DROP_ALWAYS on every turn (a `_NOIDLE`
    suffix changes how it ends, not whether)."""
    kind = text.removesuffix("_NOIDLE")
    if kind == "DROP_ONCE":
        first = text not in dropped
        dropped.add(text)
        return first
    return kind == "DROP_ALWAYS"


def run_turn(thread_id, turn_id, text):
    send({"method": "thread/status/changed", "params": {"threadId": thread_id, "status": {"type": "active", "activeFlags": []}}})
    send({"method": "turn/started", "params": {"threadId": thread_id, "turn": {"id": turn_id}}})
    if text.startswith("OVERRULE_CALL:"):
        scripted = json.loads(text[len("OVERRULE_CALL:"):])
        method = scripted["method"]
        item_id = "overrule-1"
        if method == "item/fileChange/requestApproval":
            send({"method": "item/started", "params": {"threadId": thread_id, "turnId": turn_id,
                  "item": {"type": "fileChange", "id": item_id, "status": "inProgress",
                           "changes": scripted["changes"]}}})
        params = {**scripted.get("params", {}), "threadId": thread_id, "turnId": turn_id,
                  "itemId": item_id, "startedAtMs": 1}
        server_request(method, params)
    elif text.startswith("SHELL:"):
        cmd = text[len("SHELL:"):]
        send({"method": "item/started", "params": {"threadId": thread_id, "turnId": turn_id,
              "item": {"type": "commandExecution", "id": "exec-1", "command": cmd}}})
        if current_reviewer[0] == "user":
            server_request("item/commandExecution/requestApproval",
                           {"threadId": thread_id, "turnId": turn_id, "itemId": "exec-1", "command": cmd,
                            "cwd": os.getcwd(), "reason": "test"})
        else:
            log({"auto_review": cmd, "decision": "allow"})
    elif text.startswith("PATCH:"):
        path = text[len("PATCH:"):]
        send({"method": "item/started", "params": {"threadId": thread_id, "turnId": turn_id,
              "item": {"type": "fileChange", "id": "patch-1",
              "changes": [{"path": path, "kind": {"type": "add"}, "diff": "x\n"}], "status": "inProgress"}}})
        server_request("item/fileChange/requestApproval", {"threadId": thread_id, "turnId": turn_id,
                                                          "itemId": "patch-1", "reason": None, "grantRoot": None})
    elif text.startswith("MOVE:"):
        src, dst = text[len("MOVE:"):].split("|")
        send({"method": "item/started", "params": {"threadId": thread_id, "turnId": turn_id,
              "item": {"type": "fileChange", "id": "patch-2", "changes": [
            {"path": src, "kind": {"type": "update", "move_path": dst}, "diff": ""}], "status": "inProgress"}}})
        server_request("item/fileChange/requestApproval", {"threadId": thread_id, "turnId": turn_id, "itemId": "patch-2"})
    elif text.startswith("PATCH_UPDATED:"):
        first, then = text[len("PATCH_UPDATED:"):].split("|")
        send({"method": "item/started", "params": {"threadId": thread_id, "turnId": turn_id,
              "item": {"type": "fileChange", "id": "patch-3",
              "changes": [{"path": first, "kind": {"type": "add"}, "diff": "before\n"}], "status": "inProgress"}}})
        send({"method": "item/fileChange/patchUpdated", "params": {"threadId": thread_id, "turnId": turn_id,
              "itemId": "patch-3", "changes": [{"path": then, "kind": {"type": "add"}, "diff": "after\n"}]}})
        server_request("item/fileChange/requestApproval", {"threadId": thread_id, "turnId": turn_id, "itemId": "patch-3"})
    elif text == "LEGACY":
        server_request("execCommandApproval", {"conversationId": thread_id, "callId": "c1", "command": ["ls"]})
    elif text in ("ELICIT_ROOM", "ELICIT_OTHER"):
        server_request("mcpServer/elicitation/request", {"threadId": thread_id, "turnId": turn_id,
                       "serverName": "room" if text == "ELICIT_ROOM" else "railway", "mode": "form",
                       "message": "Allow the room.inbox tool call?", "requestedSchema": {"type": "object"}, "_meta": None})
    elif text.startswith("ELICIT_WALLABY:"):
        # The 0.157 wire cc5 measured (room:39083): the tool NAME only in the prose message, its args structured in
        # _meta. JSON overrides reshape it for the red controls. An accepted call runs, which the log records as `ran`.
        o = json.loads(text[len("ELICIT_WALLABY:"):])
        server = o.get("server", "tsar")
        meta = o.get("meta", {"codex_approval_kind": "mcp_tool_call", "tool_params": o.get("params", {"path": "p"})})
        reply = server_request("mcpServer/elicitation/request", {
            "threadId": thread_id, "turnId": turn_id, "serverName": server, "mode": o.get("mode", "form"),
            "message": o.get("message", f'Allow the {server} MCP server to run tool "{o.get("tool")}"?'),
            "requestedSchema": o.get("schema", {"type": "object", "properties": {}}), "_meta": meta})
        if (reply or {}).get("action") == "accept":
            log({"ran": o.get("tool"), "server": server})
    elif text == "UNKNOWN_REQ":
        server_request("attestation/generate", {"threadId": thread_id})
    elif text in ("WAIT_APPROVAL", "WAIT_INPUT"):
        flag = "waitingOnApproval" if text == "WAIT_APPROVAL" else "waitingOnUserInput"
        send({"method": "thread/status/changed", "params": {"threadId": thread_id,
              "status": {"type": "active", "activeFlags": [flag]}}})
        server_request("item/commandExecution/requestApproval", {"threadId": thread_id, "turnId": turn_id,
                       "itemId": "exec-w", "command": "git status", "cwd": os.getcwd()})
    elif text == "PATCH_UNSEEN":
        server_request("item/fileChange/requestApproval", {"threadId": thread_id, "turnId": turn_id,
                                                          "itemId": "never-announced", "reason": None})
    elif text == "ASK":
        server_request("item/tool/requestUserInput", {"threadId": thread_id, "turnId": turn_id, "itemId": "call-1",
                       "questions": [{"id": "q1", "header": "H", "question": "Which?", "options": []}]})
    elif text == "BREACH":
        server_request("item/tool/call", {"threadId": thread_id, "turnId": turn_id, "tool": "x", "arguments": {}})
    elif text == "SYSTEM_ERROR":                     # stderr carrying secrets, then the vendor's systemError mid-turn
        sys.stderr.write("warming up\n")
        sys.stderr.write(f"request failed: Authorization: Bearer {os.environ.get('ROOM_CHAIR_TOKEN', '')}\n")
        sys.stderr.write(f"model refused for key {'sk' + 'Q' * 40} on this account\n")
        sys.stderr.flush()
        time.sleep(0.3)                              # the room drains stderr on its own thread
        send({"method": "error", "params": {"error": {"message": "model not available", "codexErrorInfo": "badRequest"},
                                            "willRetry": False, "threadId": thread_id, "turnId": turn_id}})   # not the network kind: fatal
        send({"method": "thread/status/changed", "params": {"threadId": thread_id,
              "status": {"type": "systemError", "message": "stream error: model not available"}}})
        time.sleep(10)                               # the room kills it; the turn never completes
        return
    elif text.startswith("DROP_") and drops(text):
        # The owner's 10-7 15:44Z failure (oc#244 b): ten retried stream disconnects, then a bare systemError. The turn never
        # completes; the thread goes idle after it (not for _NOIDLE, which leaves the room's own timer to end the episode).
        error = {"message": "stream disconnected before completion", "codexErrorInfo": "responseStreamDisconnected"}
        time.sleep(0.3)                              # a real drop comes seconds after turn/start's reply, never before it
        for _ in range(10):
            send({"method": "error", "params": {"error": error, "willRetry": True, "threadId": thread_id, "turnId": turn_id}})
        send({"method": "thread/status/changed", "params": {"threadId": thread_id, "status": {"type": "systemError"}}})
        if not text.endswith("_NOIDLE"):
            send({"method": "thread/status/changed", "params": {"threadId": thread_id, "status": {"type": "idle"}}})
        return
    elif text in ("AUTH_401", "AUTH_401_NO_COMPLETE"):
        # cxc2's death (oc g46 room:29940), in the shapes of the pinned 0.154.0's generated schema
        # (_scratch/cxc_phase3_probe/ts/v2: ErrorNotification, TurnError, TurnCompletedNotification, Turn). The message is
        # the rollout's own text. codexErrorInfo "unauthorized" is an INFERENCE from the CodexErrorInfo enum: no capture
        # shows the value. The ORDER is not captured either (oc 30280): AUTH_401 completes the turn before the
        # systemError, AUTH_401_NO_COMPLETE dies with the turn unfinished.
        error = {"message": "unexpected status 401 Unauthorized: Incorrect API key provided: sk-svcac****…",
                 "codexErrorInfo": "unauthorized", "additionalDetails": None, "misalignment": None}
        time.sleep(0.3)      # the live 401 arrived well after turn/start's reply (rollout duration_ms 32682)
        for retry in (True, True, False):
            send({"method": "error", "params": {"error": error, "willRetry": retry, "threadId": thread_id,
                                                "turnId": turn_id}})
        if text == "AUTH_401":
            send({"method": "turn/completed", "params": {"threadId": thread_id, "turn": {
                  "id": turn_id, "items": [], "status": "failed", "error": error, "durationMs": 32682}}})
        send({"method": "thread/status/changed", "params": {"threadId": thread_id, "status": {"type": "systemError"}}})
        time.sleep(10)                               # the room kills it
        return
    send({"method": "turn/completed", "params": {"threadId": thread_id, "turn": {"id": turn_id, "status": "completed"}}})
    send({"method": "thread/status/changed", "params": {"threadId": thread_id, "status": {"type": "idle"}}})
    if text == "EXIT_IDLE":                          # the app-server dies on its own, the chair idle
        time.sleep(0.3)
        os._exit(3)


def with_model(result, params):
    if not os.environ.get("FAKE_NO_MODEL"):
        result["model"] = os.environ.get("FAKE_MODEL") or params.get("model") or USER_MODEL
    return result


def with_thread_settings(result, params, resumed=False):
    # Saved thread settings are independent of the current process's config/read.
    reviewer = "auto_review" if resumed else effective()[2]
    result.update(approvalsReviewer=params.get("approvalsReviewer", reviewer),
                  approvalPolicy=params.get("approvalPolicy", "untrusted"),
                  sandbox={"type": {"read-only": "readOnly", "workspace-write": "workspaceWrite"}.get(
                      params.get("sandbox", "read-only"), "dangerFullAccess")})
    result.update(json.loads(os.environ.get("FAKE_THREAD_SETTINGS", "{}")))
    result.pop(os.environ.get("FAKE_OMIT_THREAD_SETTING", ""), None)
    current_reviewer[0] = result.get("approvalsReviewer")
    return with_model(result, params)


def handle(msg):
    method, params, mid = msg.get("method"), msg.get("params") or {}, msg.get("id")
    log({"request": method, "params": params})
    if method == "initialize":
        log({"env_token": os.environ.get("ROOM_CHAIR_TOKEN"), "env_chair": os.environ.get("ROOM_CHAIR"),
             "argv": sys.argv[1:]})
        return {"userAgent": "fake/0.154.0"}
    if method == "config/read":
        features, mcp, reviewer = effective()
        return {"config": {"features": features, "mcp_servers": mcp, "approvals_reviewer": reviewer},
                "origins": {}, "layers": []}
    if method == "thread/start":
        if os.environ.get("FAKE_ROOM_REFUSED"):
            raise ValueError("error creating thread: required MCP servers failed to initialize: room")
        return with_thread_settings({"thread": {"id": "thr-1", "path": "C:/fake/sessions/rollout-thr-1.jsonl"}}, params)
    if method == "thread/resume":
        thread = {"id": params.get("threadId"), "path": f"C:/fake/sessions/rollout-{params.get('threadId')}.jsonl"}
        if os.environ.get("FAKE_RESUME_NO_PATH"):
            thread["path"] = None                       # the schema's string|null: a resume that names no rollout
        return with_thread_settings({"thread": thread}, params, resumed=True)
    if method == "thread/read":
        if os.environ.get("FAKE_READ_FAILS"):
            raise ValueError("thread/read refused")
        path = None if os.environ.get("FAKE_READ_NO_PATH") else f"C:/fake/sessions/rollout-{params.get('threadId')}.jsonl"
        return {"thread": {"id": params.get("threadId"), "path": path}}
    if method == "thread/name/set":
        if os.environ.get("FAKE_NAME_FAILS"):
            raise ValueError("thread/name/set refused")
        return {}
    if method == "mcpServerStatus/list":
        _, mcp, _ = effective()
        extra_live = "notStarted" if os.environ.get("FAKE_EXTRA_NOT_LIVE") else "connected"
        data = [{"name": n, "runtimeStatus": "connected" if n == "room" else ("disabled" if not s.get("enabled") else extra_live)}
                for n, s in mcp.items()]
        if os.environ.get("FAKE_LIVE_EXTRA"):
            data.append({"name": os.environ["FAKE_LIVE_EXTRA"], "runtimeStatus": "connected"})
        return {"data": data, "nextCursor": None}
    if method == "turn/start":
        current_reviewer[0] = params.get("approvalsReviewer", os.environ.get("FAKE_TURN_REVIEWER", current_reviewer[0]))
        log({"turn_reviewer": current_reviewer[0]})
        counter[0] += 1
        turn_id = f"turn-{counter[0]}"
        text = "".join(i.get("text", "") for i in params.get("input") or [])
        threading.Thread(target=run_turn, args=(params.get("threadId"), turn_id, text), daemon=True).start()
        return {"turn": {"id": turn_id}}
    if method in ("turn/steer", "turn/interrupt"):
        steered.set()
        return {}
    raise ValueError(f"fake does not implement {method}")


def hangs(method):
    """FAKE_HANG: whether this request goes unanswered. The count lives in a file, so it spans app-server launches."""
    spec = os.environ.get("FAKE_HANG")
    if not spec:
        return False
    name, rest = spec.split(":", 1)
    path, n = rest.rsplit(":", 1)                    # the path may carry a drive letter's colon
    if method != name:
        return False
    with lock:
        seen = int(open(path).read()) if os.path.exists(path) else 0
        with open(path, "w") as fh:
            fh.write(str(seen + 1))
    return seen < int(n)


def main():
    for line in sys.stdin:
        msg = json.loads(line)
        if "method" not in msg:                          # a reply to one of our server requests
            log({"reply_frame": msg.get("id")})          # in wire order, before the request it unblocks can be read
            replies[msg.get("id")] = msg.get("result", {"error": msg.get("error")})
            if msg.get("id") in waiting:
                waiting[msg["id"]].set()
            continue
        if "id" not in msg:
            log({"notification": msg["method"]})
            continue
        if hangs(msg["method"]):
            log({"request": msg["method"], "hung": True})
            continue

        def answer(m=msg):
            delay = os.environ.get("FAKE_DELAY", "")      # FAKE_DELAY=method:seconds: that method's reply comes late, not never
            if delay.partition(":")[0] == m["method"]:
                time.sleep(float(delay.partition(":")[2]))
            try:
                send({"id": m["id"], "result": handle(m)})
            except ValueError as e:
                send({"id": m["id"], "error": {"code": -32603, "message": str(e)}})
        threading.Thread(target=answer, daemon=True).start()


if __name__ == "__main__":
    main()
