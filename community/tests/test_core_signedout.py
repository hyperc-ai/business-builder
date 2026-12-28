"""Signed out, no table of a business goes to HyperC (DESIGN.md section 1, rule 5)."""
import http.server
import threading
import time
import types

import pytest


@pytest.fixture
def signed_out(monkeypatch, tmp_path):
    """The app's own functions, one business with tables, and a stand-in for HyperC that writes down what it is asked."""
    import pandas as pd
    from bizbuilder import account, config, db
    asked = []

    class Hub(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append((self.path, len(self.rfile.read(int(self.headers["Content-Length"])))))
            body = b'{"ok": true, "errors": [], "warnings": []}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    db.init()
    db.x("DELETE FROM businesses")
    for name, path in (("P34_API_URL", "/v1"), ("HUB_URL", ""), ("UGS_URL", "/ugs")):
        monkeypatch.setattr(config, name, f"http://127.0.0.1:{server.server_port}{path}")
    monkeypatch.setattr(account, "p34_key", lambda: "")
    (tmp_path / "data").mkdir()
    past = [{"key": f"k{i}", "menu": 1 + i // 10, "T": -40.0 - i // 10, "qty": 1, "unit_cost": 5.0, "unit_price": 9.0,
             "profit": 2.0 - i % 3 * 2, "size": i % 7} for i in range(120)]
    pd.DataFrame(past).to_parquet(tmp_path / "data/menus.parquet")
    pd.DataFrame([{**r, "menu": 0, "T": 0.0, "profit": None} for r in past[:10]]).to_parquet(tmp_path / "data/current_menu.parquet")
    pd.DataFrame([{"key": r["key"], "T": r["T"], "qty": 1, "price": 9.0} for r in past]).to_parquet(tmp_path / "data/sales.parquet")
    now = time.time()
    db.insert("businesses", {"id": "b1", "market_id": "m", "name": "Lenses", "folder": str(tmp_path), "status": "running", "stage": "discover",
                             "params": "{}", "meta": "{}", "created_at": now, "updated_at": now})
    yield types.SimpleNamespace(asked=asked, business=lambda: db.business("b1"))
    server.shutdown()


GUARDED = ("p34._post_tables", "p34._call", "p34_columns._call", "goods_check._call", "hub_store.call", "ugs.gateway_call")


def seam(monkeypatch, *names):
    from hcb_community import seams
    found = [s for s in seams.SEAMS if s.where in (names or GUARDED)]
    assert len(found) == len(names or GUARDED)
    for s in found:
        owner, attr = s.find()
        assert s.problem() is None
        monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))


def test_the_app_alone_would_send_them(signed_out):
    """When this fails, the app no longer does it and the seam can go."""
    from bizbuilder import p34
    try:
        p34.validate(signed_out.business())
    except Exception:  # noqa: BLE001 - what it makes of the answer is not the question
        pass
    assert signed_out.asked and signed_out.asked[0][0] == "/v1/validate"


def test_signed_out_they_stay_here_and_the_robot_gets_the_local_check(signed_out, monkeypatch):
    from bizbuilder import account, agent_api, p34
    seam(monkeypatch)
    for path in ("/validate", "/fit", "/context"):
        with pytest.raises(p34.P34Error, match="Nothing was sent"):
            p34._post_tables(path, signed_out.business())
    monkeypatch.setattr(account, "capabilities", lambda: {"p34": False})
    monkeypatch.setattr(agent_api, "_b", lambda ctx: signed_out.business())
    got = agent_api.p34_validate({}, {})
    assert got["local_check"] is True and signed_out.asked == []


def test_signed_in_they_go(signed_out, monkeypatch):
    from bizbuilder import account, p34
    from hcb_community import engine
    seam(monkeypatch)
    monkeypatch.setattr(account, "p34_key", lambda: "p34_test")
    with engine.at(engine.HYPERC):                    # (chosen: where the model is there, the one on this computer comes first)
        try:
            p34.validate(signed_out.business())
        except Exception:  # noqa: BLE001
            pass
    assert signed_out.asked


def calls():
    from bizbuilder import goods_check, hub_store, p34, p34_columns, ugs
    return {
        "fit": lambda: p34._call("GET", "/result/f1"),
        "columns": lambda: p34_columns._call("POST", "/columns/tests", content=b"{}"),
        "goods": lambda: goods_check._call("POST", "/checks/goods", {"rows": [1]}),
        "store": lambda: hub_store.call("POST", "/v1/packs", json={"bytes": 1}),
        "service": lambda: ugs.gateway_call("svc_abcdefgh", "POST", "/x", json_body={"rows": [1]}),
    }


@pytest.mark.parametrize("name", ["fit", "columns", "goods", "store", "service"])
def test_no_other_way_to_hyperc_is_open_signed_out(signed_out, monkeypatch, name):
    seam(monkeypatch)
    with pytest.raises(Exception) as e:
        calls()[name]()
    assert "Nothing was sent" in str(e.value) + str(getattr(e.value, "detail", "")) and signed_out.asked == []


def test_whether_the_store_is_there_may_be_asked(signed_out, monkeypatch):
    from bizbuilder import hub_store
    seam(monkeypatch)
    with pytest.raises(hub_store.HubDown, match="501"):       # (the stand-in answers POST only: the question got there)
        hub_store.call("GET", "/health", key="")


def test_a_fit_that_was_running_when_the_member_signed_out_is_not_failed(signed_out, monkeypatch):
    from bizbuilder import db, p34
    seam(monkeypatch)
    db.x("DELETE FROM fits")
    now = time.time()
    db.insert("fits", {"id": "f1", "business_id": "b1", "status": "queued", "engine": "p34", "api": "v2", "submitted_at": now, "updated_at": now})
    assert p34.poll("f1")["status"] == "queued" and signed_out.asked == []


@pytest.mark.parametrize("source, on, saw, sent", [("agent", False, False, False), ("agent", True, False, True),
                                                   ("agent", False, True, True), ("member", False, False, True)])
def test_a_waiting_idea_follows_the_switch(signed_out, monkeypatch, source, on, saw, sent):
    from bizbuilder import db, improvements
    tried = []
    monkeypatch.setattr(improvements, "deliver", lambda iid, *, member_saw=False, min_gap=0, tell_sent=True: tried.append(iid))
    from hcb_community import seams
    monkeypatch.setattr(improvements, "deliver", seams._deliver(improvements.deliver))
    monkeypatch.setattr(improvements, "send_at_once", lambda: on)
    db.x("DELETE FROM improvements")
    now = time.time()
    db.insert("improvements", {"id": "i1", "created_at": now, "updated_at": now, "source": source, "title": "t", "problem": "p",
                               "proposal": "p", "status": "queued", "queued_at": now})
    improvements.deliver("i1", member_saw=saw)
    assert bool(tried) is sent
    if not sent:
        row = improvements._row("i1")
        assert (row["status"], row["hold"]) == ("draft", "review")
