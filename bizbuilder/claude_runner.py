from __future__ import annotations

import json
import subprocess
import threading
import time
from typing import Any

from . import codex_runner, db, events, runtimes
from .codex_runner import scrub_text

SYSTEM_APPEND = (codex_runner.DEVELOPER_INSTRUCTIONS + " Your operating manual is AGENTS.md in this folder; read it "
                 "and memory/MEMORY.md first.")
FILE_TOOLS = {"Edit": "edit", "Write": "write", "MultiEdit": "edit", "NotebookEdit": "edit"}
QUIET_RESULTS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "TodoWrite"}


def command(run: dict, launch: runtimes.Launch) -> list[str]:
    cmd = [launch.binary, "-p", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
           "--model", launch.model]
    if run.get("thread_id"):
        cmd += ["--resume", run["thread_id"]]
    return cmd + list(launch.args) + ["--append-system-prompt", SYSTEM_APPEND]


def launch(run: dict, launch: runtimes.Launch, folder: str) -> None:
    run_id = run["id"]
    started = codex_runner.spawn(run, launch, command(run, launch), folder, stdin=subprocess.PIPE)
    if not started:
        return
    proc, errfh, log_path = started
    threading.Thread(target=_feed, args=(proc, run["prompt"] or ""), daemon=True, name=f"feed-{run_id}").start()
    threading.Thread(target=_pump, args=(run_id, proc, errfh, log_path), daemon=True, name=f"pump-{run_id}").start()


def _feed(proc: subprocess.Popen, prompt: str) -> None:
    try:
        assert proc.stdin is not None
        proc.stdin.write(prompt.encode("utf-8"))
        proc.stdin.close()
    except (OSError, ValueError):
        pass


def new_state(thread: str | None = None) -> dict[str, Any]:
    return {"thread": thread, "errors": [], "turn_failed": None, "tools": {}, "acct": {}, "live": [0, 0, 0],
            "last_text": "", "acct_w": {}, "live_w": [0, 0]}


CACHE_WRITES: dict[str, tuple[int, int]] = {}


def _pump(run_id: str, proc: subprocess.Popen, errfh, log_path) -> None:
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or {}
    bid = run.get("business_id")
    st = new_state(run.get("thread_id"))
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                try:
                    ev = json.loads(line)
                except ValueError:
                    events.emit("output", scrub_text(line[:2000]), run_id=run_id, business_id=bid)
                    continue
                if isinstance(ev, dict):
                    handle(run_id, bid, ev, st)
            except Exception as e:
                codex_runner.event_failed(run_id, bid, st, e)
        proc.wait()
    except Exception as e:
        codex_runner.event_failed(run_id, bid, st, e)
        codex_runner._terminate(proc)
    finally:
        time.sleep(0.2)
        errfh.close()
        try:
            try:
                _forget_lost_session(run_id, bid, st, log_path)
            except Exception as e:
                codex_runner.event_failed(run_id, bid, st, e)
            codex_runner._finish(run_id, bid, proc.returncode, st, log_path)
        finally:
            with codex_runner._lock:
                codex_runner._procs.pop(run_id, None)


def _forget_lost_session(run_id: str, bid: str | None, st: dict, log_path) -> None:
    """`--resume` of a conversation Claude Code no longer has: drop the thread so the next run starts a fresh one instead of failing the same way until the retries run out."""
    try:
        text = "\n".join(st["errors"]) + log_path.read_text(errors="replace")[-4000:]
    except OSError:
        text = "\n".join(st["errors"])
    if "No conversation found" in text:
        db.update("runs", "id", run_id, {"thread_id": None})
        events.emit("system", "the previous Claude Code conversation is gone — the next run starts a fresh one",
                    run_id=run_id, business_id=bid)


def handle(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    t = ev.get("type")
    sub = "(sub-agent) " if ev.get("parent_tool_use_id") else ""
    if t == "system":
        s = ev.get("subtype")
        if s == "init":
            sid, model = ev.get("session_id"), ev.get("model")
            if sid and sid != st["thread"]:
                st["thread"] = sid
                db.update("runs", "id", run_id, {"thread_id": sid})
            if model:
                db.update("runs", "id", run_id, {"model": model})
            ver = ev.get("claude_code_version")
            events.emit("system", f"Claude Code{' ' + ver if ver else ''} · model {model or '?'} · session "
                                  f"{str(sid or '')[:8]}", run_id=run_id, business_id=bid)
        elif s == "compact_boundary":
            events.emit("system", "Claude Code compacted the conversation", run_id=run_id, business_id=bid)
        return
    if t == "assistant":
        msg = ev.get("message") or {}
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            bt = block.get("type")
            if bt == "text" and (block.get("text") or "").strip():
                st["last_text"] = block["text"]
                events.emit("message", sub + scrub_text(block["text"]), run_id=run_id, business_id=bid)
            elif bt == "thinking" and (block.get("thinking") or "").strip():
                events.emit("reasoning", sub + scrub_text(block["thinking"]), run_id=run_id, business_id=bid)
            elif bt == "tool_use":
                _tool_use(run_id, bid, block, st, sub)
        if ev.get("error"):
            txt = " ".join(b.get("text", "") for b in msg.get("content") or [] if isinstance(b, dict))
            st["errors"].append(f"{ev['error']}: {txt}".strip())
        _usage(run_id, bid, msg, st)
        return
    if t == "user":
        for block in (ev.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                _tool_result(run_id, bid, block, st)
        return
    if t == "result":
        _result(run_id, bid, ev, st)


def _brief(inp: dict) -> str:
    for k in ("file_path", "path", "pattern", "url", "query", "description", "skill", "command", "prompt"):
        if inp.get(k):
            return str(inp[k])[:200]
    return json.dumps(inp, default=str)[:200]


def _tool_use(run_id: str, bid: str | None, block: dict, st: dict, sub: str = "") -> None:
    name = block.get("name") or "tool"
    inp = block.get("input") or {}
    st["tools"][block.get("id")] = {"name": name, "command": scrub_text(inp.get("command") or "") if name == "Bash" else None}
    if name == "Bash":
        events.emit("command", scrub_text(inp.get("command") or ""), run_id=run_id, business_id=bid)
    elif name in FILE_TOOLS:
        path = inp.get("file_path") or inp.get("notebook_path") or ""
        events.emit("file_change", f"{FILE_TOOLS[name]}: {path}", run_id=run_id, business_id=bid)
    elif name == "TodoWrite":
        todos = inp.get("todos") or []
        txt = "\n".join(("[x] " if t.get("status") == "completed" else "[ ] ") + (t.get("content") or "")
                        for t in todos if isinstance(t, dict))
        events.emit("plan", txt, run_id=run_id, business_id=bid)
    else:
        events.emit("tool", scrub_text(f"{sub}{name}: {_brief(inp)}"), run_id=run_id, business_id=bid)


def _result_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(c.get("text", "") if c.get("type") == "text" else f"[{c.get('type', 'content')}]"
                         for c in content if isinstance(c, dict))
    return str(content or "")


def _tool_result(run_id: str, bid: str | None, block: dict, st: dict) -> None:
    info = st["tools"].pop(block.get("tool_use_id"), {})
    name = info.get("name") or ""
    err = bool(block.get("is_error"))
    text = scrub_text(_result_text(block.get("content")))
    if name == "Bash":
        events.emit("output", text[-6000:] if text else f"(no output, exit {1 if err else 0})", run_id=run_id,
                    business_id=bid, data={"exit_code": 1 if err else 0, "command": info.get("command") or ""})
    elif err or name not in QUIET_RESULTS:
        out = text if len(text) <= 1500 else text[:1500] + f"\n… [{len(text) - 1500} more characters]"
        events.emit("output", out or "(no output)", run_id=run_id, business_id=bid,
                    data={"exit_code": 1 if err else 0, "tool": name})


def _tokens(u: dict) -> tuple[int, int, int]:
    """(all input incl. cache reads and writes, cache reads, output) — Codex's meaning of the columns."""
    cached = int(u.get("cache_read_input_tokens") or 0)
    tin = int(u.get("input_tokens") or 0) + cached + int(u.get("cache_creation_input_tokens") or 0)
    return tin, cached, int(u.get("output_tokens") or 0)


def _writes(u: dict) -> tuple[int, int]:
    """(5-minute, 1-hour) cache writes of a usage block — together its cache_creation_input_tokens."""
    total = int(u.get("cache_creation_input_tokens") or 0)
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    w1h = min(int(cc.get("ephemeral_1h_input_tokens") or 0), total)
    return total - w1h, w1h


def _account(run_id: str, bid: str | None, d: tuple, dw: tuple) -> None:
    CACHE_WRITES[run_id] = dw
    try:
        codex_runner._account(run_id, bid, *d)
    finally:
        CACHE_WRITES.pop(run_id, None)


def _usage(run_id: str, bid: str | None, msg: dict, st: dict) -> None:
    u, mid = msg.get("usage"), msg.get("id")
    if not u or not mid:
        return
    now, now_w = _tokens(u), _writes(u)
    prev, prev_w = st["acct"].get(mid, (0, 0, 0)), st["acct_w"].get(mid, (0, 0))
    d = tuple(max(a - b, 0) for a, b in zip(now, prev))
    dw = tuple(max(a - b, 0) for a, b in zip(now_w, prev_w))
    st["acct"][mid] = tuple(max(a, b) for a, b in zip(now, prev))
    st["acct_w"][mid] = tuple(max(a, b) for a, b in zip(now_w, prev_w))
    if any(d):
        _account(run_id, bid, d, dw)
        st["live"] = [a + b for a, b in zip(st["live"], d)]
        st["live_w"] = [a + b for a, b in zip(st["live_w"], dw)]
        events.state(bid, "usage")


def _result(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    total = _tokens(ev.get("usage") or {})
    missing = tuple(max(a - b, 0) for a, b in zip(total, st["live"]))
    if any(missing):
        missing_w = tuple(max(a - b, 0) for a, b in zip(_writes(ev.get("usage") or {}), st["live_w"]))
        _account(run_id, bid, missing, missing_w)
        st["live"] = [a + b for a, b in zip(st["live"], missing)]
        st["live_w"] = [a + b for a, b in zip(st["live_w"], missing_w)]
    tin, cached, tout = st["live"]
    turns = ev.get("num_turns")
    events.emit("usage", f"turn done: {tin:,} in ({cached:,} cached) · {tout:,} out"
                + (f" · {turns} turns" if turns else "") + f" · {codex_runner.spend_text(run_id)}",
                run_id=run_id, business_id=bid, data=ev.get("usage"))
    events.state(bid, "usage")
    sub = str(ev.get("subtype") or "")
    if ev.get("is_error") or sub.startswith("error"):
        msg = (ev.get("result") if isinstance(ev.get("result"), str) else "") or "; ".join(
            str(e) for e in ev.get("errors") or []) or sub or "Claude Code reported an error"
        st["errors"].append(msg)
        st["turn_failed"] = msg
        events.emit("error", f"turn failed: {msg}", run_id=run_id, business_id=bid)
    elif isinstance(ev.get("result"), str) and ev["result"].strip() and ev["result"].strip() != st["last_text"].strip():
        events.emit("message", scrub_text(ev["result"]), run_id=run_id, business_id=bid)
