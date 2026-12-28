"""The app's own way of sending tables, to the P34 on this computer: its upload program, and every answer that one can get."""
import json
import pathlib
import time

import pytest

import test_core_p34_support as sup
from test_core_support import until


@pytest.fixture
def app(monkeypatch, tmp_path):
    """The app's functions with the seams of the engine, a business, no account, and an address of HyperC's where nobody is."""
    from bizbuilder import account, config, db
    from hcb_community import seams_engine
    home = tmp_path / "home"
    home.mkdir()
    db.init()
    for t in ("businesses", "fits", "menus"):
        db.x(f"DELETE FROM {t}")
    monkeypatch.setattr(account, "p34_key", lambda: "")
    monkeypatch.setattr(config, "P34_API_URL", "http://127.0.0.1:9/v1")
    for s in seams_engine.SEAMS:
        owner, attr = s.find()
        assert s.problem() is None
        monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))
    for here in sup.running(monkeypatch, home):
        here.business = tmp_path / "business"
        yield here


def business(app, n=120, extra=0):
    from bizbuilder import db
    data = app.business / "data"
    data.mkdir(parents=True)
    for t, name in zip(sup.tables(n, extra), ("menus", "current_menu", "sales")):
        t.to_parquet(data / f"{name}.parquet")
    now = time.time()
    db.insert("businesses", {"id": "b1", "market_id": "m", "name": "Lenses", "folder": str(app.business), "status": "running", "stage": "fit",
                             "started": 1, "params": "{}", "meta": "{}", "created_at": now, "updated_at": now})
    return db.business("b1")


def test_every_answer_to_a_large_upload_is_understood(app, monkeypatch):
    """The app's upload program with some 40 MB. None of these may be "perhaps it was taken": that holds the business."""
    from bizbuilder import p34
    from hcb_community.p34_local import api, service
    b = business(app, 100_000, 38)
    monkeypatch.setattr(service, "TAKE_S", 200)

    def send(**more):
        sent = {}
        try:
            return p34._post_tables("/fit", b, sent=sent, **{"api": "v2", "submission_context": {}, **more})
        finally:
            assert sent["bytes"] > 30e6
    seen = {}
    allowed = api._allowed
    for status, setting, undo, more in (
            (401, lambda: setattr(api, "_allowed", lambda scope: False), lambda: setattr(api, "_allowed", allowed), {}),
            (404, lambda: None, lambda: None, {"api": "v1"}),
            (422, lambda: None, lambda: None, {"model": "somebody-elses"}),
            (503, lambda: service._s.update(failed="no"), service.retry, {})):
        setting()
        try:
            with pytest.raises(p34.P34Error) as e:
                send(**more)
        finally:
            undo()
        seen[status] = e.value.status
        assert p34.pending_submission(b) is None
    assert seen == {s: s for s in (401, 404, 422, 503)}
    ack = send()
    assert app.ended(ack["session_id"], 60)["status"] == "final"


def test_from_the_check_to_the_portfolio(app, monkeypatch):
    from bizbuilder import db, p34, portfolio_confidence, risk
    b = business(app)
    said = p34.validate(b)
    assert said["ok"] is True and said["counts"]["t0_rows"] == 10 and said["report"].get("label_signs") is None
    b = db.business("b1")
    cc = risk.active_confidence(b)["cc"]
    f = p34.submit_fit(b, model="rc012.3")                    # (a model of HyperC's that the member chose once)
    fid = f.get("session_id") or f["id"]
    row = db.q1("SELECT * FROM fits WHERE id=?", (fid,))
    assert (row["engine"], row["api"], row["status"]) == ("p34", "v2", "queued")
    done = until(lambda: (r := p34.poll(fid))["status"] in ("done", "failed") and r, 40)
    assert done["status"] == "done", done
    doc = json.loads(done["result"])
    assert doc["confidence_adjustment"]["effective"] == cc and doc["billing"]["tokens_charged"] == 0
    lines = [{"key": r["key"], "qty": r["qty"]} for r in doc["menu"] if r["qty"]]
    got = portfolio_confidence.receipt("b1", fid, lines)
    assert got["status"] == "applied", got
    assert pathlib.Path(app.business, "fits", fid, "result.json").exists()


def test_tables_it_cannot_use_come_back_as_words(app):
    from bizbuilder import p34
    b = business(app)
    t = sup.tables()[0]
    t.assign(profit=1.0).to_parquet(app.business / "data" / "menus.parquet")
    try:
        said = p34.validate(b)
    except p34.HistoryRefused:                                # (the app's own check came first)
        return
    assert said["ok"] is False and said["errors"][0]["code"] == "labels.one_sided"
