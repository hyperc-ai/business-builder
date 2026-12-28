"""When an own model's provider is in trouble (DESIGN.md section 6): its name, its times, and what ends the wait."""
import json
import sqlite3
import time
import types

import pytest

from test_core_support import App, fake_codex, hyperc, until

from hcb_community import outage

OWN, OTHER = "own/shop-1/big", "own/mill-2/m"
LIMIT = {"provider": "Shop", "kind": "limit", "words": "Your daily limit for Shop is used up.", "resume_at": None}
BUSY = {"provider": "Shop", "kind": "busy", "words": "Shop is busy.", "resume_at": None}


@pytest.fixture
def app(monkeypatch):
    """The app's own functions with the outage seams in place, and one business whose robot ended on a failure."""
    from bizbuilder import db, orchestrator, robot_models
    from hcb_community import models, seams
    db.init()
    for t in ("businesses", "runs", "tasks", "notifications"):
        db.x(f"DELETE FROM {t}")
    w = types.SimpleNamespace(db=db, o=orchestrator, trouble={}, chosen=OWN, resumed=[])
    monkeypatch.setattr(models, "trouble", lambda model: w.trouble.get(model))
    monkeypatch.setattr(robot_models, "resolve", lambda b: {"model": w.chosen, "state": "ok"})
    monkeypatch.setattr(orchestrator, "resume", lambda bid, *a, **k: w.resumed.append(bid))
    for s in seams.SEAMS:
        if s.why and s.where in ("orchestrator.outage_words", "orchestrator.upstream_backoff", "codex_runner.outage_error",
                                 "orchestrator.side_outage_backoff", "orchestrator._upstream_retry_due"):
            owner, attr = s.find()
            monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))

    def business(model=OWN, runtime="hyperc", kind="main", error="", bid="b1"):
        now = time.time()
        if not db.business(bid):
            db.insert("businesses", {"id": bid, "market_id": "m", "name": "Lenses", "folder": "/x", "status": "running",
                                     "stage": "discover", "params": "{}", "meta": "{}", "created_at": now, "updated_at": now})
        rid = f"r{db.q1('SELECT COUNT(*) n FROM runs')['n']}"
        db.insert("runs", {"id": rid, "business_id": bid, "kind": kind, "role": "data" if kind == "subtask" else "", "title": "Look", "status": "failed", "model": model,
                           "runtime": runtime, "error": error, "prompt": "", "created_at": now, "ended_at": now})
        return db.business(bid), db.q1("SELECT * FROM runs WHERE id=?", (rid,))
    w.business = business
    w.meta = lambda bid="b1": db.business(bid)["meta"]
    w.told = lambda: [n["text"] for n in db.q("SELECT * FROM notifications ORDER BY id")]
    # (a look at a wait that is over ends it: the robot goes on)
    w.waits = lambda bid="b1": orchestrator._upstream_retry_due(db.business(bid)) and bool(w.meta()["upstream_retry_at"])
    return w


def test_a_daily_limit_is_waited_out_and_said_once(app):
    midnight = time.time() + 30_000
    app.trouble[OWN] = {**LIMIT, "resume_at": midnight}
    for _ in range(3):
        app.o.upstream_backoff(*app.business())
    assert app.meta()["upstream_retry_at"] == midnight
    b = app.db.business("b1")
    assert b["status"] == "running" and b["status_reason"] == LIMIT["words"]
    assert app.told() == [f"“Lenses”: {LIMIT['words']}"]          # once, and nothing about HyperC
    assert app.waits() and not app.db.q("SELECT * FROM tasks")


def test_a_lasting_trouble_is_no_question_after_hours(app):
    app.trouble[OWN] = {**LIMIT, "kind": "refused", "words": "Shop refuses your key."}
    b, run = app.business()
    app.db.merge_meta("b1", upstream_failures=9, upstream_since=time.time() - 40_000, upstream_last_at=time.time() - 60)
    app.o.upstream_backoff(app.db.business("b1"), run)
    assert app.db.business("b1")["status"] == "running" and not app.db.q("SELECT * FROM tasks")
    assert app.meta()["upstream_retry_at"] > time.time() + 3000
    app.trouble[OWN] = BUSY                                       # the key is good again: a new wait, no question yet
    app.o.upstream_backoff(app.db.business("b1"), run)
    assert app.db.business("b1")["status"] == "running" and app.meta()["upstream_failures"] == 1


def test_a_provider_that_is_busy_for_hours_is_named_in_the_question(app):
    app.trouble[OWN] = BUSY
    b, run = app.business()
    app.o.upstream_backoff(b, run)
    assert 60 < app.meta()["upstream_retry_at"] - time.time() <= 120                  # the app's own first wait
    app.db.merge_meta("b1", upstream_failures=9, upstream_since=time.time() - 40_000, upstream_last_at=time.time() - 60)
    app.o.upstream_backoff(app.db.business("b1"), run)
    q = app.db.q1("SELECT * FROM tasks WHERE list='question'")
    assert q["title"] == app.o.UPSTREAM_GAVE_UP and q["body"].startswith("Shop has not answered")
    assert "HyperC" not in q["body"] + "".join(app.told())
    outage.wake("mill-2")                                         # another provider: still waiting
    assert not app.resumed
    outage.wake("shop-1")
    assert app.resumed == ["b1"] and app.db.q1("SELECT status, answer FROM tasks") == {"status": "answered", "answer": "Retry"}


def test_a_business_without_a_model_goes_on_when_there_is_one(app, monkeypatch):
    from bizbuilder import runtimes
    key = {"is": ""}
    monkeypatch.setattr(runtimes.llm, "endpoint", lambda: ("http://x", key["is"]))
    for bid, runtime, why in (("b1", "hyperc", runtimes._ready_hyperc()[1]), ("b2", "codex", "Codex is not signed in.")):
        app.business(bid=bid)
        app.o.agent_not_ready(bid, runtime, why)
    outage.model_here()                                           # (a DeepSeek key was removed, say: still none)
    assert not app.resumed and len(app.db.q("SELECT id FROM tasks WHERE status='open'")) == 2
    key["is"] = "k"
    outage.model_here()
    assert app.resumed == ["b1"]                                  # the other one waits for something else
    assert app.db.q("SELECT business_id FROM tasks WHERE status='open'") == [{"business_id": "b2"}]
    app.business(bid="b3")
    app.o.agent_not_ready("b3", "hyperc", outage.NO_MODEL)
    app.db.x("UPDATE businesses SET status='paused' WHERE id='b3'")
    outage.model_here()
    assert app.resumed == ["b1"] and app.db.business("b3")["status"] == "paused"                # the member's own pause stays


def test_a_business_waits_while_no_own_model_can_run_robots(app, monkeypatch):
    """Without an account the app would fall back to HyperC's model, which refuses, and call that a technical error."""
    from bizbuilder import robot_models, runtimes
    from hcb_community import seams, seeds
    from hcb_community.models import registry
    fits = [False]
    monkeypatch.setattr(registry, "why_not", lambda mid, role: "" if fits[0] else "It has a short context.")
    monkeypatch.setattr(runtimes.llm, "endpoint", lambda: ("http://x", "k"))
    monkeypatch.setattr(seams, "_without_account", lambda: True)
    monkeypatch.setattr(seeds, "state", lambda: {})
    monkeypatch.setattr(robot_models, "label", str)
    app.db.set_setting("exec_model", OWN)
    now = {"model": "deepseek-flash", "source": "default", "wanted": "", "state": "ok", "why": ""}
    monkeypatch.setattr(robot_models, "resolve", seams._resolve(lambda b: dict(now)))
    app.business()
    got = robot_models.resolve(app.db.business("b1"))
    assert got["state"] == "refused" and seams.UNFIT in got["why"] and got["model"] == OWN
    robot_models.plan_hold("b1", got["model"], got["why"])
    assert app.db.business("b1")["status"] == "needs_user"
    outage.model_here()                                           # (another model was added, which fits no better)
    assert not app.resumed and app.db.q1("SELECT status FROM tasks") == {"status": "open"}
    fits[0] = True
    outage.model_here()
    assert app.resumed == ["b1"] and app.db.q1("SELECT status FROM tasks") == {"status": "answered"}


def test_what_ends_a_wait(app):
    app.trouble[OWN] = LIMIT
    app.o.upstream_backoff(*app.business())
    assert app.waits()
    outage.wake("mill-2")
    assert app.waits()
    outage.wake("shop-1")                                         # the member raised the limit
    assert not app.waits()
    app.o.upstream_backoff(*app.business())
    assert app.waits()
    app.chosen = OTHER                                            # the member chose another model for the business
    assert not app.waits()
    app.chosen = OWN
    app.o.upstream_backoff(*app.business())
    app.trouble.clear()                                           # over, but not looked at sooner than in two minutes
    assert app.waits()
    w = app.meta()["own_wait"]
    app.db.merge_meta("b1", own_wait={**w, "first": time.time() - 1})
    assert not app.waits()


def test_a_later_outage_of_hypercs_is_not_cut_short(app):
    app.trouble[OWN] = LIMIT
    app.o.upstream_backoff(*app.business())
    app.chosen = "deepseek-flash"
    app.o.upstream_backoff(*app.business(model="deepseek-flash", error="503 high demand"))
    assert app.waits() and 60 < app.meta()["upstream_retry_at"] - time.time() <= 300


def test_a_side_robot_waits_as_well(app, monkeypatch):
    monkeypatch.setattr(app.o, "resumable", lambda run: True)
    midnight = time.time() + 30_000
    app.trouble[OWN] = {**LIMIT, "resume_at": midnight}
    b, run = app.business(kind="subtask")
    assert app.o.side_outage_backoff(b, run) is True
    e, = app.meta()["upstream_side"].values()
    assert e["at"] == midnight and app.told() == [f"“Lenses”: {LIMIT['words']}"]
    outage.wake("mill-2")
    assert list(app.meta()["upstream_side"].values())[0]["at"] == midnight
    outage.wake("shop-1")
    assert list(app.meta()["upstream_side"].values())[0]["at"] <= time.time()


def test_who_is_named(app):
    from bizbuilder import codex_runner
    said = app.o.outage_words("hyperc")
    assert said["provider"] == "HyperC's model provider"          # outside a run of an own model: the app's words
    assert outage.trouble({"model": "deepseek-flash", "error": "503"}) is None
    offline = {"model": "deepseek-flash", "error": f"HyperC {outage.OFFLINE} (no route)."}
    assert "Check your internet connection" in outage.trouble(offline)["words"]
    assert outage.trouble({"model": OWN, "runtime": "codex"}) is None        # their own Codex account, as the app says it
    t = outage.trouble({"model": OWN})                            # a restart forgot what it was
    assert t["kind"] == "unreachable" and "HyperC" not in t["words"]
    told = outage._run.set({"model": OWN})
    try:
        app.trouble[OWN] = BUSY
        assert codex_runner.outage_error("hyperc") == "Shop is busy." and app.o.outage_words("hyperc")["provider"] == "Shop"
        assert "Shop" not in codex_runner.outage_error("codex")
    finally:
        outage._run.reset(told)


def test_the_words_of_the_router_are_the_ones_looked_for():
    from hcb_community.models import router
    assert outage.OFFLINE in open(router.__file__, encoding="utf-8").read()


FAILS = """echo '{"type":"thread.started","thread_id":"t1"}'
echo '{"type":"turn.failed","error":{"message":"unexpected status 503 Service Unavailable: upstream_unavailable, url: URL"}}'
exit 1"""


def test_the_whole_way(tmp_path):
    """A robot on an own model whose provider does not answer: no word about HyperC's provider, none of our address."""
    codex = fake_codex(tmp_path / "codex", "exit 1")
    with hyperc() as h, App(tmp_path, hyperc=h, env={"HCB_CODEX_BIN": str(codex)}) as a:
        gateway = json.loads((a.home / "community" / "ports.json").read_text())["gateway"]
        fake_codex(tmp_path / "codex", FAILS.replace("URL", f"http://127.0.0.1:{gateway}/llm/v1/responses"))
        a.http.headers["X-HCB-Client"] = "app"                    # (as the member's page: only they add a model)
        p = a.post("/api/community/models/providers", {"kind": "custom", "label": "Shop", "base_url": "http://127.0.0.1:9/v1",
                                                       "key": "k"})
        assert p.status_code == 200, p.text
        pid = p.json()["id"]
        r = a.post(f"/api/community/models/providers/{pid}/models", {"model": "big", "context_window": 200_000})
        assert r.status_code == 200, r.text
        assert a.post("/api/community/models/roles", {"robot": f"own/{pid}/big"}).status_code == 200
        assert a.post("/api/skip").status_code == 200
        m = a.post("/api/byom", {"name": "Lenses", "description": "Used lenses are offered every week. I choose which lens "
                                 "and how many. The outcome is the resale price 14 days later."}).raise_for_status().json()
        assert a.post("/api/businesses", {"market_id": m["id"], "start": True}).status_code == 200

        def rows(what: str) -> list:
            with sqlite3.connect(a.home / "state.db", timeout=20) as c:
                return [r[0] for r in c.execute(what)]
        assert until(lambda: any("did not answer" in (r or "") for r in rows("SELECT status_reason FROM businesses")), 40), \
            rows("SELECT error FROM runs")
        said = [*rows("SELECT error FROM runs"), *rows("SELECT text FROM notifications"), *rows("SELECT text FROM events"),
                *rows("SELECT status_reason FROM businesses")]
        assert any("Shop did not answer" in (t or "") for t in rows("SELECT error FROM runs"))
        assert any("Shop did not answer" in t for t in rows("SELECT text FROM notifications"))
        assert not [t for t in said if t and ("HyperC's model provider" in t or f":{gateway}" in t)]
