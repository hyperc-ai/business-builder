"""DeepSeek Harness for HyperC coding runs."""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import threading
from collections.abc import Iterator

from . import codex_runner, config, registration_records, robot_models, runtimes, tier_wait

PROFILE = pathlib.Path(__file__).resolve().parent / "data" / "dsh-profile.yml"
INSTRUCTIONS = (codex_runner.DEVELOPER_INSTRUCTIONS +
                " Use the AGENTS.md instructions included for this folder. Use hcb web search and hcb web fetch "
                "for web access. Check shell exit codes and verify that hcb accepted your final signal.")


def binary() -> str:
    return os.environ.get("HCB_DSH_BIN") or "/opt/hyperc-business/bin/dsh"


def available() -> bool:
    p = pathlib.Path(binary())
    return p.is_absolute() and p.is_file() and os.access(p, os.X_OK) and PROFILE.is_file()


def prepare(run: dict, model: str, effort: str | None, base: str, key: str, headers: dict) -> runtimes.Launch:
    if not available():
        raise runtimes.NotReady("DeepSeek Harness is unavailable. Restore DSH or choose Codex in Settings → Agents.")
    instructions = INSTRUCTIONS
    registering = registration_records.is_role(run.get("role"))
    if run.get("role") == "ugs_builder" or registering:
        from . import registration_run, ugs_builder
        instructions = instructions.replace("`hcb ask` / ", "")
        home = ugs_builder.dsh_home(run, space=registration_run.space(run) if registering else None)
        base, key, headers = ugs_builder.llm_proxy_url(), "", {}
    else:
        bid = run.get("business_id")
        if not bid or not re.fullmatch(r"[A-Za-z0-9_-]+", bid):
            raise runtimes.NotReady("DSH needs the business's own workspace.")
        home = runtimes._private_dir(config.HOME / "agents" / "dsh" / bid)

    info = robot_models.entry(model) or robot_models.BUILTIN.get(model)
    if not info:
        raise runtimes.ModelNotReady("Refresh the robot model list before using DSH with this model.", model)
    wires = info.get("wires")
    if wires is None:
        wires = ["responses"] if model in ("deepseek-flash-di", "deepseek-flash-di-1214",
                                              "deepseek-flash-or") else ["chat"]
    if "chat" not in wires and "responses" not in wires:
        raise runtimes.ModelNotReady("DSH needs Chat Completions or Responses support for this model.", model)
    chat = "chat" in wires
    window = robot_models.window(model)
    agent = {"provider": "hyperc", "model": model}
    if effort:
        agent["reasoningEffort"] = effort
    spec = {
        "id": model, "name": robot_models.label(model), "contextWindow": window,
        "maxTokens": info.get("max_output_tokens") or min(65536, window),
        "input": [m for m in info.get("modalities", ["text"]) if m in ("text", "image")],
        "reasoningEfforts": {e: e for e in info.get("efforts") or codex_runner.EFFORTS},
        "compat": {"supportsDeveloperRole": False},
    }
    if chat:
        spec["compat"].update(supportsStore=False, supportsUsageInStreaming=True, maxTokensField="max_tokens",
                              thinkingFormat="deepseek" if info.get("thinking_param") else "openai",
                              requiresReasoningContentOnAssistantMessages=True)
    provider = {
        "apiKeyEnv": "HCB_LLM_API_KEY", "api": "openai-completions" if chat else "openai-responses",
        "baseURL": base, "models": [spec],
        "headers": {"User-Agent": config.USER_AGENT, **headers},
        "streamIdleTimeoutMs": tier_wait.IDLE_TIMEOUT_MS if tier_wait.HEADER in headers else 600_000,
    }
    env = {"DSH_HOME": str(home), "HCB_LLM_API_KEY": key, "DSH_HCB_PROVIDER": json.dumps(provider),
           "DSH_HCB_MODEL": json.dumps(agent), "DSH_HCB_INSTRUCTIONS": instructions,
           "DSH_HCB_MANUAL_BYTES": str(codex_runner.PROJECT_DOC_MAX_BYTES),
           "DSH_HCB_COMPACT_RATIO": str(robot_models.compact_limit(model) / window)}
    return runtimes.Launch("hyperc", "dsh", binary(), home, model, f"DSH, {model}", env,
                           drop_prefixes=("DSH_", "DEEPSEEK_", "OPENAI_", "ANTHROPIC_", "CLAUDE_", "CODEX_", "NODE_"))


def launch(run: dict, launch: runtimes.Launch, folder: str) -> None:
    cmd = [launch.binary, "--profile", "headless", "--patch", str(PROFILE), "--json",
           "--permission-mode", "danger-full-access", "--approval-policy", "never"]
    if run.get("thread_id"):
        cmd.extend(["--session-id", run["thread_id"]])
    started = codex_runner.spawn(run, launch, [*cmd, "-"], folder, stdin=subprocess.PIPE)
    if not started:
        return
    proc, errfh, log_path = started
    threading.Thread(target=_feed, args=(proc, run["prompt"] or ""), daemon=True, name=f"feed-{run['id']}").start()
    threading.Thread(target=_pump, args=(run, proc, errfh, log_path), daemon=True, name=f"pump-{run['id']}").start()


def _feed(proc: subprocess.Popen, prompt: str) -> None:
    try:
        with proc.stdin as stream:
            stream.write(prompt.encode("utf-8"))
    except (OSError, ValueError):
        pass


def _stderr(path: pathlib.Path) -> str:
    try:
        with path.open("rb") as log:
            start = max(0, log.seek(0, os.SEEK_END) - 4096)
            log.seek(start)
            tail = log.read()
            if start:
                tail = tail.partition(b"\n")[2]
            return codex_runner.scrub_text(tail.decode("utf-8", "replace").strip())
    except OSError:
        return ""


def _pump(run: dict, proc: subprocess.Popen, errfh, log_path: pathlib.Path) -> None:
    from . import dsh_events
    rid, bid = run["id"], run.get("business_id")
    st = dsh_events.new_state(run.get("thread_id"))

    def failed(exc: Exception) -> None:
        st["turn_failed"] = True
        codex_runner.event_failed(rid, bid, st, RuntimeError(codex_runner.scrub_text(str(exc))))

    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if isinstance(event, dict):
                try:
                    dsh_events.handle(rid, bid, event, st)
                except Exception as e:
                    failed(e)
        proc.wait()
    except Exception as e:
        failed(e)
        codex_runner._terminate(proc)
    finally:
        errfh.close()
        try:
            try:
                st["stderr"] = _stderr(log_path)
                dsh_events.finalize(rid, bid, st)
            except Exception as e:
                failed(e)
            if proc.returncode or st.get("event_errors"):
                st["turn_failed"] = True
                if not st["errors"]:
                    st["errors"].append(st.get("stderr") or f"DSH ended unexpectedly (exit {proc.returncode})")
            codex_runner._finish(rid, bid, proc.returncode, st, log_path)
        finally:
            with codex_runner._lock:
                codex_runner._procs.pop(rid, None)


def expired_files(root: pathlib.Path, cut: float, live: set[str]) -> Iterator[pathlib.Path]:
    """The pinned DSH build keeps a compressed session and a projection cache."""
    from .dsh_events import valid_session
    if root.is_symlink():
        return
    for folder, _, files in os.walk(root, followlinks=False):
        directory = pathlib.Path(folder)
        parts = directory.relative_to(root).parts
        for name in files:
            path = directory / name
            if len(parts) == 4 and parts[1] == "sessions" and name in ("session.v4.jsonl.zstd", "session.lock"):
                session = directory.name
            elif parts[1:] == ("storages", "session_projcache", "sessions") and name.endswith(".json"):
                session = path.stem
            else:
                continue
            try:
                if valid_session(session) and session not in live and not path.is_symlink() and path.stat().st_mtime < cut:
                    yield path
            except OSError:
                pass
