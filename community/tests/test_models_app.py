"""The app's own callers on the member's models: the in-app robots' three calls (bizbuilder/llm.py), and the real Codex
CLI started the way the app starts it, over several turns with shell commands and a patch, on every wire."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

import pytest
from test_models_support import FakeChat, FakeMessages, FakeResponses, world  # noqa: F401
from test_models_wires import IDS, KINDS, add

CODEX = os.environ.get("HCB_CODEX_BIN") or shutil.which("codex")
PICK = [{"type": "function", "function": {"name": "decide", "description": "d", "parameters": {
    "type": "object", "properties": {"choice": {"type": "string", "enum": ["yes", "no"]}}, "required": ["choice"]}}}]


@pytest.mark.parametrize("kind,cls,modes", KINDS, ids=IDS)
def test_the_in_app_robots(world, kind, cls, modes):  # noqa: F811
    from bizbuilder import db, llm, robot_models
    fake, mid = add(world, kind, cls, modes, lambda n, r: [("call", "decide", {"choice": "yes"})] if n == 0 else
                    [("text", "All is well.")])
    db.x("DELETE FROM usage")
    robot_models.catalog(force=True)
    assert robot_models.small_model() == mid                    # signed out, the only model there is
    assert llm.pick_action("You decide.", "Well?", PICK, source="supervisor") == ("decide", {"choice": "yes"})
    d = llm.chat([{"role": "user", "content": "hi"}], source="supervisor")
    assert d["choices"][0]["message"]["content"] == "All is well."
    d = llm.responses({"input": "hello", "max_output_tokens": 100}, source="portfolio_review")
    assert "All is well." in json.dumps(d["output"])
    assert not fake.refused, fake.refused
    rows = db.q("SELECT * FROM usage ORDER BY rowid")
    assert len(rows) == 3 and sum(r["cost_usd"] for r in rows) == 0         # HyperC's credits: none
    assert {r["model"] for r in rows} == {mid}
    caps = [s["body"].get("max_output_tokens") or s["body"].get("max_tokens") for s in fake.seen]
    assert caps[0] >= 9_000 and caps[2] == 100                  # room to think, only where the app counts on none


def test_the_apps_tool_loop(world):  # noqa: F811
    """bizbuilder/maintenance.py's loop: a forced call each time, and the history sent back without the thinking."""
    from bizbuilder import llm, robot_models
    for kind, cls, modes in KINDS:
        fake, mid = add(world, kind, cls, {k: v for k, v in modes.items() if k != "thinking"},
                        lambda n, r: [("think", "x"), ("call", "decide", {"choice": "no"})])
        robot_models.catalog(force=True)
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        for _ in range(3):
            m = llm.chat(messages, tools=PICK, tool_choice="required", model=mid)["choices"][0]["message"]
            call = m["tool_calls"][0]
            messages += [{"role": "assistant", "content": m.get("content"), "tool_calls": [call]},
                         {"role": "tool", "tool_call_id": call["id"], "content": "seen"}]
        assert not fake.refused, (kind, fake.refused)


def test_a_provider_in_trouble_does_not_pause_the_businesses(world):  # noqa: F811
    from bizbuilder import db, llm, robot_models
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", 402, {"error": {"message":
                                                                 "Insufficient Balance"}})])
    robot_models.catalog(force=True)
    db.x("DELETE FROM usage")
    for call in (lambda: llm.chat([{"role": "user", "content": "x"}], tries=1),
                 lambda: llm.pick_action("s", "u", PICK, source="supervisor", tries=1)):
        with pytest.raises(llm.LLMError) as e:
            call()
        assert not isinstance(e.value, llm.BudgetExhausted) and "cannot pay" in str(e.value)
        assert llm.is_upstream_outage(503, str(e.value))
    assert db.q("SELECT * FROM usage") == []


def run_codex(mid, work, *more, prompt="Create hello.txt", timeout=100):
    from bizbuilder import db, robot_models, runtimes
    robot_models.catalog(force=True)
    db.set_setting("exec_model", mid)
    launch = runtimes.get("hyperc").prepare({"id": None, "business_id": None, "meta": {}})
    work.mkdir(exist_ok=True)
    env = {**os.environ, **launch.env, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    p = subprocess.run([launch.binary, "exec", *launch.args, *more, "--json", "--skip-git-repo-check",
                        "--dangerously-bypass-approvals-and-sandbox", "-C", str(work), prompt], env=env,
                       capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p, [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]


@pytest.mark.skipif(not CODEX, reason="needs the Codex CLI")
@pytest.mark.parametrize("patches", [True, False], ids=["apply_patch", "shell_only"])
@pytest.mark.parametrize("kind,cls,modes", KINDS, ids=IDS)
def test_codex_works_through_the_router(world, tmp_path, kind, cls, modes, patches):  # noqa: F811
    patch = "*** Begin Patch\n*** Add File: hello.txt\n+hello “world”\n*** End Patch\n"

    def script(n, results):
        if len(results) == 0:
            return [("think", "I look first."), ("text", "Looking around."),
                    ("call", "exec_command", {"cmd": "echo one"}), ("call", "exec_command", {"cmd": "echo two"})]
        if len(results) == 2:
            assert "one" in results[0] and "two" in results[1]
            step = ("call", "apply_patch", patch if cls is FakeResponses else {"input": patch}) if patches else \
                ("call", "exec_command", {"cmd": "printf 'hello “world”\\n' > hello.txt"})
            return [("think", "Now I write."), step]
        if len(results) == 3:
            return [("think", "I check."), ("call", "exec_command", {"cmd": "cat hello.txt"})]
        assert "hello “world”" in results[3]
        return [("text", "The file is there.")]
    fake, mid = add(world, kind, cls, modes, script, apply_patch=patches)
    p, evs = run_codex(mid, tmp_path / "w")
    assert not fake.refused, fake.refused
    assert p.returncode == 0, p.stdout + p.stderr
    assert (tmp_path / "w" / "hello.txt").read_text() == "hello “world”\n"
    assert len(fake.seen) == 4
    done = [e["item"] for e in evs if e["type"] == "item.completed"]
    assert [i["type"] for i in done if i["type"] not in ("reasoning", "error")] == \
        ["agent_message", "command_execution", "command_execution", "file_change" if patches else "command_execution",
         "command_execution", "agent_message"]
    assert done[-1]["text"] == "The file is there."
    end = next(e for e in evs if e["type"] == "turn.completed")
    assert end["usage"]["input_tokens"] == 4000 and end["usage"]["cached_input_tokens"] == 2400
    tools = [t.get("name") or t["function"]["name"] for t in fake.seen[0]["body"]["tools"]]
    assert ("apply_patch" in tools) is patches
    end = time.monotonic() + 5                      # Codex is gone at the last event; the call is counted right after it
    while len(world.ledger()) < 4 and time.monotonic() < end:
        time.sleep(0.05)
    assert [r["outcome"] for r in world.ledger()] == ["ok"] * 4


@pytest.mark.skipif(not CODEX, reason="needs the Codex CLI")
def test_what_codex_makes_of_an_error(world, tmp_path):  # noqa: F811
    """A refused request ends the run at once with the words; a provider in trouble is tried again and then is an
    outage, which the app waits out."""
    from bizbuilder import llm
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", 400, {"error": {"message": "bad thing"}})])
    p, _ = run_codex(mid, tmp_path / "a")
    assert p.returncode != 0 and "bad thing" in p.stdout and len(fake.seen) == 1
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", 401, {})])
    p, evs = run_codex(mid, tmp_path / "b", "-c", "model_providers.hcb.request_max_retries=1", "-c",
                       "model_providers.hcb.stream_max_retries=1")
    said = json.dumps([e for e in evs if e["type"] in ("error", "turn.failed")])
    assert p.returncode != 0 and len(fake.seen) > 1
    assert llm.is_upstream_outage(0, said) and not llm.is_budget_error(0, said), said


@pytest.mark.skipif(not CODEX, reason="needs the Codex CLI")
def test_codex_waits_for_a_slow_model(world, tmp_path, monkeypatch):  # noqa: F811
    """Codex gives a stream up when no event came for a while, and a comment is no event to it: the router sends one."""
    from hcb_community.models import router
    monkeypatch.setattr(router, "TICK_S", 0.05)
    monkeypatch.setattr(router, "EVENT_TICKS", 20)
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("wait", 7), ("text", "late")])
    p, evs = run_codex(mid, tmp_path / "w", "-c", "model_providers.hcb.stream_idle_timeout_ms=3000", "-c",
                       "model_providers.hcb.stream_max_retries=0")
    assert p.returncode == 0 and len(fake.seen) == 1, p.stdout
    assert [e["item"]["text"] for e in evs if e["type"] == "item.completed"][-1] == "late"


@pytest.mark.skipif(not CODEX, reason="needs the Codex CLI")
@pytest.mark.parametrize("kind,cls", [("anthropic", FakeMessages), ("custom", FakeChat), ("openai", FakeResponses)])
def test_codex_shortens_its_history(world, tmp_path, kind, cls):  # noqa: F811
    """Codex asks for a summary with the old thinking still in the history but other tools. Claude refuses thinking
    from another conversation once; the call is mended and the robot goes on."""
    fake, mid = add(world, kind, cls, {}, lambda n, r: [("text", "Finished all.")] if n >= 6 else
                    [("think", f"t{n}"), ("text", f"note {n}"), ("call", "exec_command", {"cmd": f"echo step{n}"})])
    p, evs = run_codex(mid, tmp_path / "w", "-c", "model_auto_compact_token_limit=900")
    assert p.returncode == 0 and evs[-1]["type"] == "turn.completed", p.stdout + p.stderr
    assert "CONTEXT CHECKPOINT" in json.dumps([s["body"] for s in fake.seen])           # it did ask for a summary
    assert len(fake.refused) == (1 if cls is FakeMessages else 0), fake.refused


def test_the_real_app_with_an_own_model(tmp_path):
    """The program the desktop starts, asked by its page: a provider, its model, the test, the roles."""
    core = pytest.importorskip("test_core_support")
    from test_models_registry import robot
    from test_models_support import OWN_KEY, serve
    calls = "/api/community/models"
    fake = FakeMessages(robot)
    with serve(fake.app) as port, core.App(tmp_path) as a:
        assert a.word == "HCB_READY", a.said
        a.http.headers["X-HCB-Client"] = "app"                  # as core.js marks the page's own calls
        own = {a.first["port"], json.loads((a.home / "community" / "ports.json").read_text())["gateway"]}
        for p in own:
            r = a.post(f"{calls}/providers", {"kind": "custom", "label": "x", "base_url": f"http://127.0.0.1:{p}/v1"})
            assert r.status_code == 422, r.text
        r = a.post(f"{calls}/providers", {"kind": "anthropic", "base_url": f"http://127.0.0.1:{port}", "key": OWN_KEY})
        assert r.status_code == 200, r.text
        mid = a.post(f"{calls}/providers/anthropic/models", {"model": "claude-test-1"}).json()["models"][0]["id"]
        got = a.post(f"{calls}/test", {"id": mid}).json()
        assert got["ok"] and not fake.refused, got
        assert a.post(f"{calls}/roles", {"robot": mid, "small": mid}).json()["roles"] == {"robot": mid, "small": mid,
                                                                                        "embed": None}
        assert a.state()["own_models"] == 1
        for f in (a.home / "community" / "models.json", a.home / "logs" / "community.log"):
            assert OWN_KEY not in f.read_text()
        a.stop()
