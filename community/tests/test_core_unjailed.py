"""The Business chat and the deep engine without a closed space: the member's choice, a turn's key and what it opens, the
model that follows the robots', and the clean-up on a Mac. The app is the real one, Codex a stand-in."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap

import httpx
import pytest

from conftest import COMMUNITY, ROOT
from test_core_support import UI, App, hyperc, linux_only, until
from test_web_support import ADA, a_business, own_model, provider

OPEN = {"HCB_UGS_BWRAP": "off"}                        # a computer without a jail
CODEX = r'''
import json, os, subprocess, sys
LAB, a = LAB_PATH, sys.argv[1:]
if a[:1] != ["exec"]:
    print("codex-cli 0.153.4"); sys.exit()
n = len([f for f in os.listdir(LAB) if f.startswith("seen")])
home = os.environ["CODEX_HOME"]
seen = {"args": a, "env": dict(os.environ), "prompt": "" if sys.stdin.isatty() else sys.stdin.read(),
        "config": open(home + "/config.toml").read(), "rules": open("AGENTS.md").read()}
def say(**e): print(json.dumps(e), flush=True)
def step(cmd, i):
    say(type="item.started", item={"id": i, "type": "command_execution", "command": cmd, "status": "in_progress"})
    r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
    say(type="item.completed", item={"id": i, "type": "command_execution", "command": cmd, "exit_code": r.returncode,
                                     "aggregated_output": r.stdout + r.stderr, "status": "completed"})
    return r.stdout
thread = a[a.index("resume") + 1] if "resume" in a else "01999999-aaaa-7bbb-8ccc-%012d" % (n + 1)
os.makedirs(home + "/sessions/2026", exist_ok=True)
open(home + "/sessions/2026/rollout-1-" + thread + ".jsonl", "a").write("{}\n")
say(type="thread.started", thread_id=thread)
seen["out"] = step(open(LAB + "/turn.sh").read(), "s1")
with open(LAB + "/seen%d.tmp" % n, "w") as f: json.dump(seen, f)
os.rename(LAB + "/seen%d.tmp" % n, LAB + "/seen%d" % n)
open(a[a.index("-o") + 1], "w").write("Read it at " + os.environ["APP"])
say(type="item.completed", item={"id": "m1", "type": "agent_message", "text": "Read it at " + os.environ["APP"]})
say(type="turn.completed", usage={"input_tokens": 1, "output_tokens": 1})
'''


class Lab:
    """An app with a stand-in for Codex that runs the shell text `turn` in each turn and notes what it was given."""

    def __init__(self, folder: pathlib.Path, **more):
        self.lab = folder / "lab"
        self.lab.mkdir(parents=True)
        codex = self.lab / "codex"
        codex.write_text(f"#!{sys.executable}\n" + CODEX.replace("LAB_PATH", repr(str(self.lab))))
        codex.chmod(0o755)
        self.turn("true")
        self.app = App(folder, env={**OPEN, "HCB_CODEX_BIN": str(codex), **more.pop("env", {})}, **more)
        self.app.http.headers["X-HCB-Client"] = "app"          # (as the page says it is)

    def turn(self, text: str) -> None:
        (self.lab / "turn.sh").write_text(textwrap.dedent(text))

    def allow(self, on: bool = True) -> httpx.Response:
        return self.app.post("/api/community/unrestricted", {"on": on, "v": 1})

    def boot(self, bid: str) -> dict:
        return self.app.http.get(f"/api/businesses/{bid}/chat").raise_for_status().json()

    def chat(self, bid: str) -> str:
        return self.app.post(f"/api/businesses/{bid}/chats").raise_for_status().json()["chat"]["id"]

    def say(self, chat: str, text: str, wait: bool = True) -> dict:
        """Send a message. What Codex was given for it (`wait`: once the turn has ended)."""
        n = len(list(self.lab.glob("seen?")))
        self.app.post(f"/api/chats/{chat}/messages", {"text": text}).raise_for_status()
        if not wait:
            return {}
        assert until(lambda: (self.lab / f"seen{n}").exists(), 40), self.app.said[-2000:]
        assert until(lambda: not self.runs("status IN ('queued','running')"), 30)
        until(lambda: not self.view(chat)["chat"].get("turn"), 20)
        return json.loads((self.lab / f"seen{n}").read_text())

    def view(self, chat: str) -> dict:
        return self.app.http.get(f"/api/chats/{chat}").json()

    def runs(self, where: str = "1") -> list[dict]:
        with contextlib.closing(sqlite3.connect(self.app.home / "state.db", timeout=20)) as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute(f"SELECT * FROM runs WHERE role='biz_chat' AND {where} ORDER BY created_at")]


@pytest.fixture(scope="module")
def open_lab(tmp_path_factory):
    """Signed in, no jail, the member has said yes, two businesses."""
    with hyperc() as h:
        lab = Lab(tmp_path_factory.mktemp("open"), hyperc=h)
        with lab.app as a:
            assert a.post("/api/login", {"p34_key": ADA}).status_code == 200
            lab.hyperc, lab.one, lab.two = h, a_business(a), a_business(a, "Old maps")
            yield lab


@linux_only
def test_off_until_the_member_says_yes(open_lab):
    a, bid = open_lab.app, open_lab.one["id"]
    u = a.state()["unrestricted"]
    assert (u["offered"], u["on"], u["prominent"], u["at"]) == (True, False, False, None)
    boot = open_lab.boot(bid)
    assert not boot["available"] and "in Settings" in boot["why"]
    post = lambda body, **headers: httpx.post(f"{a.url}/api/community/unrestricted", json=body, trust_env=False,  # noqa: E731
                                              headers={**a.http.headers, **headers}).status_code
    assert post({"on": True, "v": 1}, **{"X-HCB-Agent": "Claude Code"}) == 403            # not for an agent
    assert [post(b) for b in ({"on": True}, {"on": 1, "v": 1}, {"on": True, "v": "1"}, {"on": True, "v": 1, "x": 2})] == [422] * 4
    assert post({"on": True, "v": 0}) == 409                                              # an older text
    assert not a.state()["unrestricted"]["on"]
    r = open_lab.allow()
    assert r.status_code == 200 and r.json()["unrestricted"]["on"] and r.json()["unrestricted"]["at"] > 1e9
    boot = open_lab.boot(bid)
    assert boot["available"], boot["why"]
    assert boot["words"]["footer"].startswith(boot["model_label"] + " · can reach everything on this computer")
    assert not {"business_chat", "bot_deep"} & set(a.state()["hidden"])
    # a new text asks again
    file = a.home / "community" / "state.json"
    kept = file.read_text()
    said = json.loads(kept)
    said["unrestricted"]["v"] = 0
    try:
        file.write_text(json.dumps(said))
        until(lambda: not a.state()["unrestricted"]["on"], 5)
        assert not a.state()["unrestricted"]["on"]
    finally:
        file.write_text(kept)


@linux_only
def test_a_turn_reaches_its_own_business_and_no_more(open_lab):
    a, one, two = open_lab.app, open_lab.one, open_lab.two
    open_lab.allow()
    open_lab.turn("""
        code() { curl -s -o /dev/null -w "%{http_code} " -H "X-HCB-UI: 1" "$@"; }
        json='Content-Type: application/json'
        code $APP/api/businesses/$HCB_BUSINESS_ID/digest
        code $APP/api/chat-agent/tasks
        code -X POST -H "$json" -d '{"text":"fees are 2 percent"}' $APP/api/businesses/$HCB_BUSINESS_ID/notes
        code $APP/api/vault
        code $APP/api/settings
        code $APP/api/community/state
        code -X POST -H "$json" -d '{"on":false,"v":1}' $APP/api/community/unrestricted
        code $APP/api/businesses/OTHER/digest
        code -X POST -H "$json" -d '{}' $APP/api/senior/run
        code ${APP%/*}/wrong/api/businesses/$HCB_BUSINESS_ID/digest
        code -H 'Host: evil.example' $APP/api/businesses/$HCB_BUSINESS_ID/digest
        echo; curl -s ${APP%/*}/wrong/x; echo; echo "address $APP"; which python3
        setsid sleep 300 > /dev/null 2>&1 & echo $! > LAB/left""".replace("OTHER", two["id"]).replace("LAB", str(open_lab.lab)))
    cid = open_lab.chat(one["id"])
    seen = open_lab.say(cid, "How is it going?")
    codes, refused, address, python = seen["out"].strip().splitlines()
    assert codes.split() == ["200"] * 3 + ["403"] * 7 + [codes.split()[-1]] and codes.split()[-1][0] == "4", codes
    assert "turn has ended" in refused
    notes = a.http.get(f"/api/businesses/{one['id']}/notes").text
    assert "fees are 2 percent" in notes and "Business chat" in notes

    left = int((open_lab.lab / "left").read_text())
    assert until(lambda: not _runs(left), 15), "what a turn leaves running ends with it, as in the jail"

    # the environment of a program without a jail
    e = seen["env"]
    assert re.fullmatch(rf"{re.escape(a.url)}/community/chat/[\w-]{{32}}", e["APP"]) and e["HCB_APP"] == e["APP"]
    assert e["HCB_USER_HOME"] == str(a.user) and e["HOME"] != str(a.user)
    assert e["PATH"].endswith(os.environ["PATH"]) and e["HCB_COMMUNITY_RUN"].endswith(f":{a.home}")
    assert "HCB_HOME" not in e and "HCB_HUB_KEY" not in e and ADA not in json.dumps(e)

    # what it is told
    assert "WITHOUT a sandbox" in seen["rules"][:600] and a.url not in seen["rules"] and e["APP"] not in seen["rules"]
    assert "chat_browser" in seen["config"] and "bizbuilder.bizchat_browser" not in seen["config"]

    # the key: over with the turn, and nowhere to be read
    key = e["APP"].rpartition("/")[2]
    r = httpx.get(f"{e['APP']}/api/businesses/{one['id']}/digest", trust_env=False)
    assert r.status_code == 403 and "ended" in r.json()["detail"]
    said = open_lab.view(cid)
    assert "Read it at" in json.dumps(said)
    rid = open_lab.runs()[-1]["id"]
    pages = [json.dumps(said), a.said, "\n".join(a.lines), a.http.get(f"/api/chats/{cid}/turns/{rid}/steps").text,
             a.http.get("/api/events?limit=200").text, json.dumps(a.state()), a.http.get(f"/api/runs/{rid}").text]
    assert not [p[:80] for p in pages if key in p]
    with contextlib.closing(sqlite3.connect(a.home / "state.db", timeout=20)) as c:
        assert key not in "\n".join(c.iterdump())
    kept = [f for f in (*a.home.rglob("*"), *a.work.rglob("*")) if f.is_file() and f.stat().st_size < 5e6
            and "/last/" not in str(f) and not f.name.startswith("state.db")]
    assert not [f for f in kept if key.encode() in f.read_bytes()]


@linux_only
def test_a_redirect_keeps_the_key(open_lab):
    """Without the key the next request would be the member's own page asking."""
    open_lab.allow()
    open_lab.turn('curl -s -o /dev/null -w "%{http_code} %{redirect_url}" $APP/api/businesses/$HCB_BUSINESS_ID/digest/')
    seen = open_lab.say(open_lab.chat(open_lab.one["id"]), "Look")
    code, _, to = seen["out"].partition(" ")
    assert code[0] in "34" and (not to or to.startswith(seen["env"]["APP"] + "/")), seen["out"]


@linux_only
def test_turning_it_off_stops_the_turn(open_lab):
    open_lab.allow()
    open_lab.turn(f"setsid sleep 300 & echo $! > {open_lab.lab}/pid; sleep 300")
    cid = open_lab.chat(open_lab.one["id"])
    open_lab.say(cid, "Work long", wait=False)
    assert until(lambda: (open_lab.lab / "pid").exists() and (open_lab.lab / "pid").read_text().strip(), 30)
    pid = int((open_lab.lab / "pid").read_text())
    assert open_lab.allow(False).status_code == 200
    assert until(lambda: not open_lab.runs("status IN ('queued','running')"), 15)
    assert until(lambda: not pathlib.Path(f"/proc/{pid}").exists(), 15), "a program of the stopped turn still runs"
    assert not open_lab.boot(open_lab.one["id"])["available"]
    open_lab.turn("true")


@linux_only
@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can write everywhere")
def test_turning_it_off_stops_the_turn_also_when_it_cannot_be_saved(open_lab):
    open_lab.allow()
    (open_lab.lab / "pid").unlink(missing_ok=True)
    open_lab.turn(f"setsid sleep 300 & echo $! > {open_lab.lab}/pid; sleep 300")
    open_lab.say(open_lab.chat(open_lab.one["id"]), "Work long", wait=False)
    assert until(lambda: (open_lab.lab / "pid").exists() and (open_lab.lab / "pid").read_text().strip(), 30)
    pid = int((open_lab.lab / "pid").read_text())
    kept = open_lab.app.home / "community"
    kept.chmod(0o500)
    try:
        r = open_lab.allow(False)
        assert r.status_code == 500 and "It is off now" in r.json()["detail"] and "after a restart" in r.json()["detail"]
        assert not open_lab.app.state()["unrestricted"]["on"]
        assert until(lambda: not open_lab.runs("status IN ('queued','running')"), 15)
        assert until(lambda: not pathlib.Path(f"/proc/{pid}").exists(), 15), "a program of the stopped turn still runs"
        a = open_lab.app                              # a yes must be saved (a plain 500 closes its connection: one of its own)
        yes = httpx.post(f"{a.url}/api/community/unrestricted", json={"on": True, "v": 1}, headers=a.http.headers, trust_env=False)
        assert yes.status_code == 500 and not a.state()["unrestricted"]["on"]
    finally:
        kept.chmod(0o700)
        open_lab.turn("true")
    assert open_lab.allow().json()["unrestricted"]["on"]


@linux_only
def test_a_full_disk_keeps_no_turn_alive(monkeypatch):
    """The app's own stop writes first: when that fails, the programs end all the same."""
    from bizbuilder import codex_runner

    from hcb_community import unjailed
    run = "r-full-disk"
    env = {**os.environ, "HCB_RUN": run}
    p = subprocess.Popen(["bash", "-c", "setsid sleep 300 & echo $!; sleep 300"], env=env, stdout=subprocess.PIPE, text=True,
                         start_new_session=True)
    try:
        apart = int(p.stdout.readline())
        monkeypatch.setitem(codex_runner._procs, run, p)

        def stop(*a):
            raise sqlite3.OperationalError("database or disk is full")
        unjailed._end(stop, run, "member", "you turned it off")
        assert p.poll() is not None and until(lambda: not _runs(apart), 5)
    finally:
        p.poll() is None and p.kill()
        p.stdout.close()


@linux_only
def test_the_chat_follows_the_robots_model(open_lab):
    """No silent change to a charged model, a new conversation at the provider, and a turn keeps the model it began with."""
    a, bid = open_lab.app, open_lab.one["id"]
    open_lab.allow()
    ask = """
        curl -s -o /dev/null -w "%{http_code} " -H "Authorization: Bearer $HCB_LLM_API_KEY" -H 'Content-Type: application/json' \\
          -d "{\\"model\\": \\"MODEL\\", \\"input\\": \\"hello\\"}" http://127.0.0.1:PORT/api/agent/llm/v1/responses"""

    def back():                                        # HyperC's model again (the stand-in has no prices for the page to take)
        with contextlib.closing(sqlite3.connect(a.home / "state.db", timeout=20)) as c, c:
            c.execute("UPDATE settings SET value='\"deepseek-flash\"' WHERE key IN ('exec_model', 'flash_model')")
    open_lab.turn("true")
    cid = open_lab.chat(bid)
    first_label = open_lab.boot(bid)["model_label"]
    first = open_lab.say(cid, "One")
    assert 'model = "deepseek-flash"' in first["config"] and "resume" not in first["args"]
    assert "resume" in open_lab.say(cid, "Two")["args"]
    calls = len(open_lab.hyperc.calls)
    with provider() as fake:
        _, mid = own_model(a, fake)
        try:
            boot = open_lab.boot(bid)
            assert boot["available"] and boot["model_label"].startswith("Large") and boot["words"]["footer"].startswith("Large")
            before = len(fake.seen)
            open_lab.turn(ask.replace("MODEL", mid).replace("PORT", a.url.rpartition(":")[2]))
            third = open_lab.say(cid, "Three")
            assert f'model = "{mid}"' in third["config"] and "resume" not in third["args"], third["args"]
            assert third["out"].strip() == "200" and len(fake.seen) == before + 1
            assert not [c for c in open_lab.hyperc.calls[calls:] if "responses" in c["path"] or "chat/completions" in c["path"]]
            # the member chooses another model while a turn works
            (open_lab.lab / "go").unlink(missing_ok=True)
            open_lab.turn(f"touch {open_lab.lab}/there; while [ ! -e {open_lab.lab}/go ]; do sleep .1; done"
                          + ask.replace("MODEL", mid).replace("PORT", a.url.rpartition(":")[2]))
            n = len(list(open_lab.lab.glob("seen?")))
            open_lab.say(cid, "Four", wait=False)
            assert until(lambda: (open_lab.lab / "there").exists(), 30)
            back()
            assert open_lab.boot(bid)["model_label"] == first_label
            before = len(fake.seen)
            (open_lab.lab / "go").touch()
            assert until(lambda: (open_lab.lab / f"seen{n}").exists(), 30)
            assert json.loads((open_lab.lab / f"seen{n}").read_text())["out"].strip() == "200" and len(fake.seen) == before + 1
        finally:
            back()
            open_lab.turn("true")


@linux_only
def test_signed_out_without_a_model_it_says_what_it_needs(tmp_path):
    lab = Lab(tmp_path)
    with lab.app as a:
        assert a.post("/api/skip").status_code == 200
        bid = a_business(a)["id"]
        assert lab.allow().status_code == 200
        boot = lab.boot(bid)
        assert not boot["available"] and "needs a model" in boot["why"] and "Models page" in boot["why"]
        assert a.state()["unrestricted"]["model"]["why"] == boot["why"]


def python(tmp_path, code: str, **env) -> str:
    """`code` in a process of its own with the app's seams in place, without a jail."""
    e = {k: v for k, v in os.environ.items() if not k.startswith("HCB_")}
    e.update(OPEN, HOME=str(tmp_path), PYTHONPATH=f"{ROOT}{os.pathsep}{COMMUNITY}", HCB_HUB_URL="http://127.0.0.1:9/hub",
             P34_API_URL="http://127.0.0.1:9/v1", **env)
    head = f"""
import os, pathlib, sys
from hcb_community import env, seeds
home, work = pathlib.Path({str(tmp_path / 'app')!r}), pathlib.Path({str(tmp_path / 'work')!r})
home.mkdir(exist_ok=True); work.mkdir(exist_ok=True)
env.prepare(home, work, port=5, gateway_port=6, secret="s")
from hcb_community import seams, unjailed, chat_model
seams.apply()
from bizbuilder import db, bizchat, bizchat_harness, codex_runner, robot_models, runtimes
from bizbuilder.bot import codex, prompts, words
db.init()
"""
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", head + textwrap.dedent(code)], env=e, cwd=tmp_path,
                       capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-3000:]
    return r.stdout


@linux_only
def test_the_deep_engine_and_the_second_model(tmp_path):
    out = python(tmp_path, """
        signed = [""]
        seams._hyperc_key = lambda: signed[0]
        print(codex.jail_state()["mode"], codex.jail_mode() if hasattr(codex, "jail_mode") else "")
        print("Settings" in words.t(words.DEEP_WORDS, "codex_no_jail", "en"))
        seeds.remember(unrestricted={"on": True, "v": 1, "at": 1.0})
        print(codex.jail_state()["mode"], codex.codex_model())
        print("WITHOUT a sandbox" in prompts.codex_agents_md(None, []))
        # Claude Code is the robots' agent
        print(chat_model.problem()[0])
        agent = type("A", (), {"name": "Claude Code"})
        runtimes.setting = lambda k, was=runtimes.setting: "claude" if k == "robot_runtime" else was(k)
        runtimes.get = lambda rid, was=runtimes.get: agent if rid == "claude" else was(rid)
        print(chat_model.problem())
        signed[0] = "key"
        print(chat_model.problem()[0], bizchat.available(True))
        chat_model.allow(True)
        print(chat_model.problem())
        # another model: a new conversation at the start of a turn, and the old one while a run is settled
        t = "01999999-aaaa-7bbb-8ccc-000000000001"
        runtimes.thread_record = lambda thread, **kw: {"model": "own/other/x"}
        seen = []
        chat_model.deep_start(lambda which: seen.append(codex.valid_thread(t)))("c")
        print(seen, codex.valid_thread(t) == t)
        # what a deep run left behind ends with it
        import subprocess, threading
        p = subprocess.Popen(["sleep", "300"], env={"PATH": os.environ["PATH"], "HCB_RUN": "run_deep"}, start_new_session=True)
        codex._forget_run("run_deep")
        print(p.wait(15) != 0)
    """).splitlines()
    assert out[0].split()[0] == "refused" and out[1] == "True", out
    assert out[2].split() == ["open", "deepseek-flash"] and out[3] == "True"
    assert out[4] == "none"
    assert "('agent'" in out[5] and "Claude Code" in out[5] and "second model" in out[5]
    assert out[6].startswith("ask (False") and "costs credits" in out[6]
    assert out[7] == "('', '')" and out[8] == "[None] True" and out[9] == "True"


@linux_only
def test_a_working_jail_changes_nothing(tmp_path):
    out = python(tmp_path, """
        from bizbuilder import ugs
        ugs.bwrap_state = lambda *a, **k: {"ok": True, "detail": ""}
        seeds.remember(unrestricted={"on": True, "v": 1, "at": 1.0})
        print(unjailed.offered(), unjailed.on(), unjailed.state()["at"], unjailed.opens(), unjailed.why() == "")
        run = {"id": "r1", "role": codex_runner.CHAT_ROLE}
        print(unjailed.env(run, {"PATH": "/usr/bin"}), unjailed.secrets())
        lines = bizchat_harness.config_lines("deepseek-flash", home)
        print('args = ["-I", "-m", "bizbuilder.bizchat_browser"]' in lines, chat_model.sync(), "sandbox" in bizchat.WORDS_UI["footer"])
    """).splitlines()
    assert out == ["False False None [] True", "{'PATH': '/usr/bin'} []", "True None True"]


def test_the_page_offers_it_where_no_jail_exists(monkeypatch):
    from hcb_community import unjailed
    monkeypatch.setattr(unjailed, "on", lambda: False)
    for system, names in (("win32", ["business_chat", "bot_deep"]), ("darwin", ["business_chat", "bot_deep"]), ("linux", [])):
        monkeypatch.setattr(unjailed.sys, "platform", system)
        assert unjailed.opens() == names


def test_the_door():
    from hcb_community import unjailed
    seen, sent = [], []

    async def app(scope, receive, send):
        seen.append(scope)
        await send({"type": "http.response.start", "status": 307, "headers": [(b"location", where)]})

    async def send(m):
        sent.append(m)

    def ask(path: str, kind: str = "http"):
        seen.clear(), sent.clear()
        scope = {"type": kind, "path": path, "raw_path": path.replace(" ", "%20").encode(), "headers": [(b"host", b"127.0.0.1:5")]}

        async def receive():
            return {"type": "websocket.connect"}
        asyncio.run(unjailed.Door(app)(scope, receive, send))
    key = unjailed.key_for("run_a")
    base = f"/community/chat/{key}"
    for where, back in ((b"/a/", f"{base}/a/".encode()), (b"http://127.0.0.1:5/a", f"http://127.0.0.1:5{base}/a".encode()),
                        (b"https://example.com/", b"https://example.com/"), (b"//example.com/", b"//example.com/")):
        ask(f"{base}/api/a b")
        assert (seen[0]["path"], seen[0]["raw_path"], seen[0][unjailed.RUN]) == ("/api/a b", b"/api/a%20b", "run_a")
        assert sent[0]["headers"] == [(b"location", back)]
    ask("/api/state")
    assert unjailed.RUN not in seen[0]
    ask(f"{base}/api/x", "websocket")
    assert not seen and sent[-1]["type"] == "websocket.close"
    newer = unjailed.key_for("run_a")                                        # a run has one key
    for path in (base + "/api/state", "/community/chat/", "/community/chat//api/state", "/community/chat/wrong"):
        ask(path)
        assert not seen and sent[0]["status"] == 403
    unjailed.forget("run_a")
    assert unjailed.run_of(newer) is None and {key, newer} <= set(unjailed.secrets())


def test_its_browser_keeps_chromiums_sandbox(tmp_path):
    """Over stdin and stdout, as Codex uses it: nothing else is printed there, and Chromium is started with its sandbox."""
    pytest.importorskip("playwright.sync_api")
    code = textwrap.dedent("""
        import sys
        from playwright.sync_api import BrowserType
        def launch(self, **kw):
            print("a line from somewhere")
            print("SANDBOX", kw.get("chromium_sandbox"), "--no-sandbox" in (kw.get("args") or []), file=sys.stderr)
            raise RuntimeError("no browser in this test")
        BrowserType.launch = launch
        from hcb_community.chat_browser import main
        main()""")
    ask = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                                                          "clientInfo": {"name": "t", "version": "1"}}},
           {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "browser_navigate",
                                                                          "arguments": {"url": "http://127.0.0.1:9/"}}}]
    r = subprocess.run([sys.executable, "-c", code], input="".join(json.dumps(a) + "\n" for a in ask), capture_output=True, text=True,
                       timeout=60, cwd=tmp_path, env={**os.environ, "HOME": str(tmp_path), "HCB_CODE": str(tmp_path),
                                                      "PYTHONPATH": f"{ROOT}{os.pathsep}{COMMUNITY}"})
    answers = [json.loads(line) for line in r.stdout.splitlines()]           # every line is an answer
    assert {a.get("id") for a in answers} >= {1, 2}, r.stderr[-2000:]
    assert "SANDBOX True" in r.stderr and "a line from somewhere" in r.stderr


# ---- a Mac's clean-up, with this computer's `ps` in the place of the Mac's

@pytest.fixture
def mac(tmp_path, monkeypatch):
    from hcb_community import isolation
    ps = tmp_path / "ps"
    ps.write_text("#!/bin/bash\n[ \"$1\" = -axwwE ] || exit 1\nexec /bin/ps axwwe -o pid=,ppid=,command=\n")
    ps.chmod(0o755)
    monkeypatch.setattr(isolation, "LINUX", False)
    monkeypatch.setattr(isolation, "MAC", True)
    monkeypatch.setattr(isolation, "PS", str(ps))
    started = []

    def start(*cmd, **env):
        p = subprocess.Popen(cmd, env={"PATH": os.environ["PATH"], **env}, start_new_session=True)
        started.append(p)
        return p
    yield isolation, start
    for p in started:
        with contextlib.suppress(ProcessLookupError):
            p.kill()
        p.wait()


@linux_only
def test_a_mac_ends_what_its_robots_left(mac, tmp_path):
    isolation, start = mac
    home = f"{tmp_path}/Business Builder (1)"
    # (bash without a variable of ours, below one that has it: macOS hides the environment of its own programs)
    child = f"env -i {shutil.which('setsid')} sleep 300 & echo $! > {tmp_path}/child; wait"
    mine = start("bash", "-c", child, HCB_COMMUNITY_RUN=f"4242:{home}")
    other = start("sleep", "300", HCB_COMMUNITY_RUN=f"4242:{home} two")
    longer = start("sleep", "300", HCB_COMMUNITY_RUN=f"42420:{home}")
    run = start("sleep", "300", HCB_RUN="r1")
    run2 = start("sleep", "300", HCB_RUN="r12")
    assert until(lambda: (tmp_path / "child").exists() and (tmp_path / "child").read_text().strip(), 10)
    kid = int((tmp_path / "child").read_text())
    assert isolation.sweep(home, 4242) >= 2
    assert mine.wait(5) is not None and until(lambda: not _runs(kid), 5)
    assert all(p.poll() is None for p in (other, longer, run, run2))
    assert isolation.sweep(home) == 1 and longer.wait(5) is not None and other.poll() is None
    assert isolation.end_run("r1") == 1 and run.wait(5) is not None and run2.poll() is None


@linux_only
def test_a_mac_has_the_guard_as_well(mac, monkeypatch):
    isolation, _ = mac
    seen = []
    monkeypatch.setattr(isolation.subprocess, "Popen", lambda cmd, **kw: seen.append(cmd))
    isolation.start_guard()
    assert "--guard" in seen[0]
    monkeypatch.setattr(isolation, "MAC", False)
    isolation.start_guard()
    assert len(seen) == 1


def _runs(pid: int) -> bool:
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False
