"""Project DeepSeek Harness headless JSONL into the existing run, console and usage records."""
from __future__ import annotations

import re
from typing import Any

from . import codex_runner, db
from .codex_runner import events, scrub_text

_FILE_TOOLS = ("write", "edit", "apply_patch")
_EXIT_CODE = re.compile(r"(?:^|\n)\[exit code: (-?\d{1,10})\]\s*\Z")


def valid_session(sid: Any) -> bool:
    return isinstance(sid, str) and bool(re.fullmatch(r"session-[A-Za-z0-9][A-Za-z0-9_-]{0,95}", sid))


def new_state(thread: str | None = None) -> dict[str, Any]:
    return {"thread": thread, "errors": [], "turn_failed": None, "final": False,
            "tools": {}, "steps": set(), "last_text": ""}


def _text(value: Any) -> str:
    return scrub_text(value) if isinstance(value, str) else ""


def _error(error: Any) -> str:
    """Keep the HTTP status with the code and message for the supervisor's failure classifiers."""
    if not isinstance(error, dict):
        return _text(error)
    message = _text(error.get("message") or error.get("reason"))
    status = error.get("status")
    if status is None and re.match(r"^[45][0-9]{2}:", message):
        status, message = int(message[:3]), message[4:].lstrip()
    prefix = f"status: {status}" if isinstance(status, int) else ""
    fields = [prefix, _text(error.get("code")), message]
    return " ".join(f for f in fields if f)


def _fail(run_id: str, bid: str | None, st: dict, message: str) -> None:
    message = message[:4000]
    st["turn_failed"] = message
    st["errors"].append(message)
    events.emit("error", message, run_id=run_id, business_id=bid)


def _step(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    usage = ev.get("usage")
    if not isinstance(usage, dict):
        return
    cached = codex_runner._tokens(usage.get("cacheReadTokens"))
    tin = cached + codex_runner._tokens(usage.get("inputTokens")) + codex_runner._tokens(usage.get("cacheWriteTokens"))
    tout = codex_runner._tokens(usage.get("outputTokens"))
    if not (tin or tout):
        return
    step = (ev.get("turn"), ev.get("step"))
    if all(isinstance(n, int) for n in step):
        if step in st["steps"]:
            return
        st["steps"].add(step)
    size = codex_runner._tokens(usage.get("totalTokens")) or tin + tout
    codex_runner._account(run_id, bid, tin, cached, tout, size=(size, 0))
    events.emit("usage", f"step done: {tin:,} in ({cached:,} cached) · {tout:,} out · {codex_runner.spend_text(run_id)}",
                run_id=run_id, business_id=bid,
                data={"input_tokens": tin, "cached_input_tokens": cached, "output_tokens": tout})
    events.state(bid, "usage")


def _call(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    name = _text(ev.get("tool")) or "tool"
    args = ev.get("input") if isinstance(ev.get("input"), dict) else {}
    command = _text(args.get("command")) if name == "bash" else ""
    if isinstance(ev.get("callId"), str):
        st["tools"][ev["callId"]] = (name, command)
    if name == "bash":
        kind, text = "command", command or "(command unavailable)"
    elif name in _FILE_TOOLS:
        path = _text(args.get("file_path"))
        kind, text = "file_change", f"{name}: {path}" if path else name
    elif name == "todo_write" and isinstance(args.get("todos"), list):
        kind = "plan"
        text = "\n".join(("[x] " if t.get("status") == "completed" else "[ ] ") + _text(t.get("content"))
                         for t in args["todos"] if isinstance(t, dict))
    else:
        keys = ("file_path", "pattern", "path", "description", "name", "query", "url")
        detail = next((_text(args[k]) for k in keys if args.get(k)), "")
        kind, text = "tool", f"{name}: {detail[:200]}" if detail else name
    events.emit(kind, text, run_id=run_id, business_id=bid)


def _result(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    call = ev.get("callId")
    name, command = st["tools"].pop(call if isinstance(call, str) else None, ("tool", ""))
    text = _text(ev.get("result")) or _error(ev.get("error"))
    failed = ev.get("status") != "completed" or bool(ev.get("error"))
    if name == "bash":
        match = _EXIT_CODE.search(text)
        if failed:
            code = 1
        elif match:
            code = int(match[1])
        elif ev.get("truncated"):
            code = None
            text += "\n… [output truncated, exit unknown]"
        else:
            code = 0
        text = text[-6000:] or f"(no output, exit {code})"
        data = {"command": command, "exit_code": code}
    else:
        if not failed and name in (*_FILE_TOOLS, "todo_write"):
            return
        if len(text) > 1500:
            text = text[:1500] + f"\n… [{len(text) - 1500} more characters]"
        data = {"tool": name, "exit_code": int(failed)}
    events.emit("output", text or "(no output)", run_id=run_id, business_id=bid, data=data)


def handle(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    kind = ev.get("type")
    if kind in ("session", "final"):
        sid = ev.get("sessionId")
        if not valid_session(sid) or (st["thread"] and sid != st["thread"]):
            _fail(run_id, bid, st, "DeepSeek Harness reported an invalid or mismatched session")
        elif not st["thread"]:
            st["thread"] = sid
            db.update("runs", "id", run_id, {"thread_id": sid})
    if kind == "session":
        events.emit("system", "DeepSeek Harness", run_id=run_id, business_id=bid)
    elif kind == "status" and ev.get("phase") == "step_end":
        _step(run_id, bid, ev, st)
    elif kind == "tool_call":
        _call(run_id, bid, ev, st)
    elif kind == "tool_result":
        _result(run_id, bid, ev, st)
    elif kind == "error":
        _fail(run_id, bid, st, _error(ev.get("error") or ev) or "DeepSeek Harness failed")
    elif kind in ("thinking", "text", "final"):
        text = _text(ev.get("text"))
        if kind == "final":
            st["final"] = True
            reason = ev.get("reason") if isinstance(ev.get("reason"), dict) else {}
            if reason.get("kind") != "completed":
                detail = _error(reason.get("error")) or _text(reason.get("kind")) or "missing completion reason"
                _fail(run_id, bid, st, f"DeepSeek Harness stopped: {detail}")
        if text.strip() and (kind != "final" or text != st["last_text"]):
            if kind != "thinking":
                st["last_text"] = text
            events.emit("reasoning" if kind == "thinking" else "message", text, run_id=run_id, business_id=bid)


def finalize(run_id: str, bid: str | None, st: dict) -> None:
    """The profile loader can fail before JSON starts."""
    if not st["final"] and not st["turn_failed"]:
        st["stderr"] = _text(st.get("stderr")).strip()[-1500:]
        _fail(run_id, bid, st, st["stderr"] or "DeepSeek Harness ended without a final event")
    sid = st["thread"]
    if sid and any(f'session "{sid}" does not exist' in msg for msg in st["errors"]):
        st["thread"] = None
        db.update("runs", "id", run_id, {"thread_id": None})
        events.emit("system", "The previous DeepSeek session is gone. The next run starts a fresh one.",
                    run_id=run_id, business_id=bid)
