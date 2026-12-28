"""Which P34 is in force, and that neither one ever gets what belongs to the other (DESIGN.md section 11)."""
import json
import pathlib
import sqlite3
import types

import pytest

import test_core_p34_support as sup
from test_core_support import App, fake_codex, hyperc, until

KEY = "test-" + "A" * 32
# the app with the stand-in for the model, and its secrets told to the test
CODE = """
import json, pathlib
from hcb_community import host, shared
from hcb_community.p34_local import service
service.MODEL, service._missing = %r, lambda: None
pathlib.Path("secrets.json").write_text(json.dumps(shared.gateway_secrets()))
host.main()
""" % sup.MODEL


# ---------------------------------------------------------------------------------------------------------------------
# the whole app
# ---------------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("engine")
    path = f"{sup.pathlib.Path(sup.__file__).parents[2]}:{pathlib.Path(sup.__file__).parents[1]}:{pathlib.Path(sup.__file__).parent}"
    with hyperc() as h, App(folder, hyperc=h, code=CODE, env={
            "PYTHONPATH": path, "HCB_PORTFOLIO_REVIEW": "off", "HCB_CODEX_BIN": str(fake_codex(folder / "bin", "sleep 600"))}) as a:
        assert a.word == "HCB_READY", a.said
        a.http.headers["X-HCB-Client"] = "app"
        a.local = json.loads((a.folder / "secrets.json").read_text())["p34"]
        assert a.post("/api/skip").status_code == 200
        with sqlite3.connect(a.home / "state.db", timeout=20) as c:
            c.executemany("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", [("disk_warn_pct", "0.1"), ("disk_warn_gb", "0.1")])
        m = a.post("/api/byom", {"name": "Used lenses", "description": "Used lenses are offered every week. I choose which lens and how many. "
                                 "The outcome is the resale price 14 days later."}).raise_for_status().json()
        b = a.post("/api/businesses", {"market_id": m["id"], "start": False}).raise_for_status().json()
        for t, name in zip(sup.tables(), ("menus", "current_menu", "sales")):
            (pathlib.Path(b["folder"]) / "data").mkdir(exist_ok=True)
            t.to_parquet(pathlib.Path(b["folder"]) / "data" / f"{name}.parquet")
        with sqlite3.connect(a.home / "state.db", timeout=20) as c:       # (RUN is on, and no robot has a model to work with)
            c.execute("UPDATE businesses SET started=1")
        yield h, a, b["id"]


def robot(a, bid, cmd, **body):
    token = (a.home / "agent.token").read_text().strip()
    return a.http.post(f"/api/agent/{cmd}", json=body, headers={"X-HCB-Token": token, "X-HCB-Business": bid}, timeout=120)


def row(a, table, what):
    with sqlite3.connect(a.home / "state.db", timeout=20) as c:
        c.row_factory = sqlite3.Row
        return dict(c.execute(f"SELECT * FROM {table} WHERE id=?", (what,)).fetchone())


def tables_sent(h) -> list[str]:
    return [c["path"] for c in h.calls if c["path"].endswith(("/validate", "/fit", "/context")) or b'"menus": "' in c["body"]]


def crossed(h, a) -> bool:
    """The key of the P34 here reached the stand-in for HyperC."""
    return any(a.local in str(c["headers"]) + c["body"].decode("latin-1") for c in h.calls)


def fit(a, bid) -> str:
    r = a.post(f"/api/businesses/{bid}/action", {"action": "fit_now"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    return r.json()["result"]["session_id"]


def test_signed_out_from_the_tables_to_a_portfolio(world):
    h, a, bid = world
    h.calls.clear()
    s = a.state()["engine"]
    assert (s["choice"], s["in_force"], s["hyperc_available"], s["local"]["state"]) == (None, "local", False, "ready")
    caps = a.http.get("/api/bootstrap").json()["capabilities"]
    assert caps["p34"] is True and caps["local_model"] is False and not any("naive" in n for n in caps["notes"])
    assert a.http.get("/api/usage").json()["allowance"]["state"] == "local"
    said = robot(a, bid, "p34_validate").json()
    assert said["ok"] is True and "local_check" not in said and said["counts"]["t0_rows"] == 10
    fid = fit(a, bid)
    assert fid.startswith("k7-")
    done = until(lambda: (r := row(a, "fits", fid))["status"] in ("done", "failed") and r, 60)
    assert done["status"] == "done" and done["engine"] == "p34", done
    menu = [r for r in json.loads(done["result"])["menu"] if r["qty"]]
    lines = [{"key": r["key"], "qty": r["qty"], "unit_cost": 5.0, "unit_price": 9.0, "expected_profit": r["profit"], "title": r["key"]} for r in menu]
    r = robot(a, bid, "trade_propose", lines=lines, fit=fid, title="Lenses")
    assert r.status_code == 200, r.text
    with sqlite3.connect(a.home / "state.db", timeout=20) as c:
        assert json.loads(c.execute("SELECT params FROM fit_attempts WHERE fit_id=?", (fid,)).fetchone()[0])["model"] == "kintsugi-7"
    card = next(p for p in a.http.get(f"/api/businesses/{bid}/portfolios").json()["portfolios"] if p["id"] == r.json()["id"])
    assert "Kintsugi 7" in card["prediction_notice"]["label"] and "Check each line before you pay" in card["prediction_notice"]["text"]
    said = robot(a, bid, "p34_budget").json()["experiment"]
    assert said.startswith("skipped: Not needed") and "charged" not in said
    assert json.loads(row(a, "trades", r.json()["id"])["fit_confidence"])["status"] == "applied"
    assert tables_sent(h) == [] and not crossed(h, a)
    assert a.post("/api/community/engine", {"choice": "hyperc"}).status_code == 409


def test_signed_in_it_stays_here_until_the_member_chooses_and_each_fit_where_it_was_made(world):
    h, a, bid = world
    assert a.post("/api/login", {"p34_key": KEY}).status_code == 200
    h.calls.clear()
    s = a.state()["engine"]
    assert s["in_force"] == "local" and s["hyperc_available"] is True
    assert robot(a, bid, "p34_validate").json()["ok"] is True and tables_sent(h) == []
    here = fit(a, bid)
    r = a.post("/api/community/engine", {"choice": "hyperc"})
    assert r.status_code == 200 and r.json()["engine"]["in_force"] == "hyperc"
    robot(a, bid, "p34_validate")                             # (the stand-in has no P34: that it was asked is what counts)
    sent = [c for c in h.calls if c["path"] == "/v1/validate"]
    assert sent and all(c["headers"]["authorization"] == f"Bearer {KEY}" for c in sent) and not crossed(h, a)
    assert until(lambda: row(a, "fits", here)["status"] == "done", 60)
    assert not any(here in c["path"] for c in h.calls)        # (nobody asked HyperC about it)
    assert a.post("/api/community/engine", {"choice": "local"}).json()["engine"]["in_force"] == "local"
    h.calls.clear()
    assert robot(a, bid, "p34_validate").json()["ok"] is True and tables_sent(h) == []


def test_only_one_of_the_two_can_be_chosen(world):
    _h, a, _bid = world
    assert a.post("/api/community/engine", {"choice": "both"}).status_code == 422
    assert a.post("/api/community/engine/retry").json()["engine"]["local"]["state"] == "ready"


def test_what_a_robot_reads_about_the_engine(world):
    _h, a, bid = world
    assert a.post("/api/login", {"p34_key": KEY}).status_code == 200

    def manual(choice):
        assert a.post("/api/community/engine", {"choice": choice}).status_code == 200
        return (pathlib.Path(row(a, "businesses", bid)["folder"]) / "AGENTS.md").read_text()
    assert "- P34 API: yes\n" in manual("hyperc")
    text = manual("local")
    assert "- P34 API: yes, on this computer" in text and "local testing — no P34" not in text


# ---------------------------------------------------------------------------------------------------------------------
# the rules, one by one
# ---------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def rules(monkeypatch, tmp_path):
    """The seams of the engine in this process. `key`: the member's HyperC key; `files`: whether the model is here."""
    from bizbuilder import account, config, db
    from hcb_community import gateway, seams_engine, shared
    from hcb_community.p34_local import service
    db.init()
    shared.set_home(tmp_path)
    it = types.SimpleNamespace(key="", files=True)
    monkeypatch.setattr(account, "p34_key", lambda: it.key)
    monkeypatch.setattr(service, "missing", lambda: None if it.files else "gone")
    monkeypatch.setitem(gateway._running, "port", 4242)
    monkeypatch.setattr(config, "P34_API_URL", "http://hyperc.test/v1")
    for s in seams_engine.SEAMS:
        owner, attr = s.find()
        monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))
    yield it
    shared.set_home(None)


def test_which_one_is_in_force(rules, monkeypatch):
    from hcb_community import engine, env, seeds
    assert engine.in_force() == "local"
    rules.key = KEY
    assert engine.in_force() == "local"
    engine.choose("hyperc")
    assert engine.in_force() == "hyperc"
    rules.key = "free-abc"
    assert engine.in_force() == "local"                       # (HyperC takes no fits that count for a free key)
    rules.key = ""
    assert engine.in_force() == "local"
    seeds.remember(engine=None)
    rules.files = False                                       # a source checkout without the model: as it always was
    assert engine.in_force() == ""
    rules.key = KEY
    assert engine.in_force() == "hyperc"
    monkeypatch.setattr(env, "runtime_root", lambda: pathlib.Path("/"))
    assert engine.in_force() == "local"                       # a bundle whose files are gone says so, and sends nothing


def test_the_address_and_the_key_change_together(rules):
    from bizbuilder import p34
    from hcb_community import engine, shared
    here = ("http://127.0.0.1:4242/p34/v2", f"Bearer {shared.gateway_secrets()['p34']}")
    rules.key = KEY

    def both():
        return p34.base_url("v2"), p34._headers()["Authorization"]
    assert both() == here and p34.api_for(False, None, None) == "v2" and p34.v3_capabilities() is None
    engine.choose("hyperc")
    assert both() == ("http://hyperc.test/v2", f"Bearer {KEY}")
    with engine.at("local"):
        assert both() == here


def test_a_switch_in_the_middle_of_a_submission_changes_nothing_for_it(rules, monkeypatch):
    from bizbuilder import p34
    from hcb_community import engine, seams_engine
    rules.key = KEY
    seen = []

    def submit(b, **kw):
        seen.append(p34.base_url("v2"))
        engine.choose("hyperc" if len(seen) == 1 else "local")
        seen.append(p34.base_url("v2"))
        return {}
    submit = seams_engine._submit(submit)
    submit({})
    assert set(seen) == {"http://127.0.0.1:4242/p34/v2"} and p34.base_url("v2") == "http://hyperc.test/v2"
    seen.append(0)
    submit({})
    assert seen[-2:] == ["http://hyperc.test/v2"] * 2 and engine.in_force() == "local"


def test_a_key_never_leaves_for_the_other_address(rules):
    from bizbuilder import outbound, p34
    from hcb_community import shared
    local = {"Authorization": f"Bearer {shared.gateway_secrets()['p34']}"}
    for url, headers in (("http://hyperc.test/v1/x", local), ("http://127.0.0.1:4242/p34/v1/x", {"Authorization": f"Bearer {KEY}"}),
                         ("http://127.0.0.1:4242/p34/v1/x", {})):
        for ask in (lambda: outbound.request("GET", url, headers=headers), lambda: outbound.get(url, headers=headers),
                    lambda: outbound.post(url, headers=headers), lambda: outbound.stream("GET", url, headers=headers),
                    lambda: p34._request_stage({}, {"url": url, "headers": headers}, build=False, timeout=1)):
            with pytest.raises(p34.P34Error, match="Nothing was sent"):
                ask()


def test_a_portfolio_of_a_practice_fit_is_not_called_the_models(rules):
    from bizbuilder import db
    from hcb_community import seams_engine
    view = seams_engine._portfolio(lambda t, **more: {"prediction_notice": None})
    db.x("DELETE FROM fits WHERE id IN ('k7-p', 'k7-r')")
    for fid, eng in (("k7-p", "p34-mock"), ("k7-r", "p34")):
        db.insert("fits", {"id": fid, "business_id": "b7", "engine": eng, "status": "done", "submitted_at": 1.0, "updated_at": 1.0})
    said = [view({"status": "proposed", "fit_id": f})["prediction_notice"] for f in ("k7-p", "k7-r", "f1", None)]
    assert "made up" in said[0]["text"] and "Kintsugi" not in str(said[0]) and "Kintsugi 7" in said[1]["label"] and said[2:] == [None, None]


def test_a_fit_is_asked_where_it_was_made(rules, monkeypatch):
    from bizbuilder import outbound, p34
    from hcb_community import seams_engine
    asked = []

    def request(method, url, **kw):
        asked.append((method, url))
        return types.SimpleNamespace(status_code=200, json=lambda: {}, text="")
    monkeypatch.setattr(outbound, "request", seams_engine._guarded(1)(request))
    rules.key = KEY
    p34._call("GET", "/result/f1")
    p34._call("DELETE", "/session/k7-1")
    p34._call("DELETE", "/context/ctx_1")                     # (kept at HyperC before the switch)
    assert asked == [("GET", "http://hyperc.test/v1/result/f1"), ("DELETE", "http://127.0.0.1:4242/p34/v1/session/k7-1"),
                     ("DELETE", "http://hyperc.test/v1/context/ctx_1")]
    rules.key = ""
    with pytest.raises(p34.P34Error, match="Nothing was sent"):
        p34._call("GET", "/result/f1")


def test_a_plan_and_a_stored_model_of_hypercs_do_not_reach_a_fit_here(rules, monkeypatch):
    from bizbuilder import app, db, fit_burst, fit_window, goods_check, p34, p34_columns, tier
    from hcb_community import engine
    rules.key = KEY
    monkeypatch.setattr(tier, "view", lambda *a, **k: {"fit_window": {"quick": 0}})
    db.set_setting("p34_model", "rc012.3")
    assert fit_burst.window() is None and fit_window._capped() is False and goods_check.available()
    assert "not in use" in p34_columns.available()                    # (not "there is no key": a member with an account has one)
    assert p34.settings()["p34_model"] == "default"
    engine.choose("hyperc")
    assert fit_burst.window() == {"quick": 0} and goods_check.available() == "" and p34.settings()["p34_model"] == "rc012.3"
    db.set_setting("p34_model", "kintsugi-7")
    assert p34.settings()["p34_model"] == "default"
    db.set_setting("p34_model", "default")
    rules.key = ""
    assert app.allowance({}, None, None) == {"state": "local"}


def test_no_review_that_costs_money_waits_before_a_free_fit(rules, monkeypatch):
    from bizbuilder import account, db, menus, senior
    from hcb_community import engine
    monkeypatch.setattr(account, "capabilities", lambda: {"p34": True})
    monkeypatch.setattr(menus, "operating", lambda b: False)
    db.x("DELETE FROM fits")
    rules.key, b = KEY, {"id": "b9"}
    assert senior.first_fit(b) is False
    monkeypatch.setattr(senior, "setting", lambda k, *a: "own:x")
    assert senior.first_fit(b) is True
    monkeypatch.setattr(senior, "setting", lambda k, *a: "")
    engine.choose("hyperc")
    assert senior.first_fit(b) is True


def test_an_attempt_keeps_the_name_of_the_model_that_made_it(rules):
    from bizbuilder import attempts
    from hcb_community import engine
    rules.key = KEY
    engine.choose("hyperc")
    assert attempts._params({}, {"id": "k7-1", "engine": "p34", "model": "default"})["model"] == "kintsugi-7"
    assert attempts._params({}, {"id": "f1", "engine": "p34", "model": "default"})["model"] == "default"
    assert attempts._params({}, None)["model"] is None


@pytest.mark.parametrize("on, auto, joins, sends", [(False, False, False, False), (True, False, False, True), (False, True, False, True),
                                                    (False, False, True, True)])
def test_a_robot_reports_a_fit_of_hypercs_only_when_the_member_allows_it(rules, monkeypatch, tmp_path, on, auto, joins, sends):
    import time
    from bizbuilder import db, orchestrator
    from hcb_community import seams_engine
    asked, now = [], time.time()
    escalate = seams_engine._escalate(lambda b, f, auto=False: asked.append(f["id"]) or {"delivered": True})
    monkeypatch.setattr(orchestrator, "open_case", lambda b: {"id": 1} if joins else None)
    db.set_setting("auto_escalate", on)
    db.x("DELETE FROM businesses WHERE id='b8'")
    db.x("DELETE FROM tasks WHERE business_id='b8'")
    db.insert("businesses", {"id": "b8", "market_id": "m", "name": "Lenses", "folder": str(tmp_path), "status": "running", "stage": "fit",
                             "params": "{}", "meta": "{}", "created_at": now, "updated_at": now})
    f = {"id": "f1", "business_id": "b8", "status": "failed", "error_code": "model_fit_failed", "menu_id": None, "submitted_at": now}
    try:
        got = escalate(db.business("b8"), f, auto=auto)
    finally:
        db.set_setting("auto_escalate", False)
    assert bool(asked) is sends and got["delivered"] is sends
    if not sends:
        q = db.q1("SELECT * FROM tasks WHERE business_id='b8' AND list='question'")
        assert db.business("b8")["status"] == "needs_user" and "off in Settings" in q["title"] and "on this computer" not in q["title"]


def test_a_fit_made_here_is_not_escalated_to_hyperc(rules, monkeypatch, tmp_path):
    import time
    from bizbuilder import db, orchestrator, outbound
    sent = []
    monkeypatch.setattr(outbound, "post", lambda *a, **k: sent.append(a))
    rules.key, now = KEY, time.time()
    db.x("DELETE FROM businesses WHERE id='b7'")
    db.insert("businesses", {"id": "b7", "market_id": "m", "name": "Lenses", "folder": str(tmp_path), "status": "running", "stage": "fit",
                             "params": "{}", "meta": "{}", "created_at": now, "updated_at": now})
    f = {"id": "k7-1", "business_id": "b7", "status": "failed", "error_code": "model_fit_failed", "menu_id": None, "submitted_at": now}
    got = orchestrator.escalate(db.business("b7"), f, auto=True)
    assert not sent and got["delivered"] is False and got["parked"] is True
    assert db.business("b7")["status"] == "needs_user"
    q = db.q1("SELECT * FROM tasks WHERE business_id='b7' AND list='question'")
    assert "on this computer" in q["title"] and "HyperC team" not in q["title"] and "support@" not in (q["body"] or "")
