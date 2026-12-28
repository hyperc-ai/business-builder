"""The P34 on this computer over HTTP: what it takes, answers, stops and keeps (DESIGN.md section 11)."""
import http.client
import json
import time

import pytest

import test_core_p34_support as sup
from test_core_support import alive, until


@pytest.fixture
def here(monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_ENGINE_LOG", str(tmp_path / "model.log"))
    yield from sup.running(monkeypatch, tmp_path)


def runs(here) -> list[dict]:
    p = here.folder / "model.log"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_a_fit_from_the_request_to_the_answer(here):
    ack = here.fit(confidence_correction=-0.05).raise_for_status().json()
    sid = ack["session_id"]
    assert sid.startswith("k7-") and (ack["api_version"], ack["status"], ack["model"]) == ("v2", "queued", "kintsugi-7")
    assert (ack["labeled_rows"], ack["unlabeled_rows"], ack["task_menu_rows"]) == (120, 0, 10)
    d = here.ended(sid)
    assert (d["status"], d["update"], d["final_reason"], d["n_selected"]) == ("final", 1, "complete", 5)
    assert {r["key"] for r in d["menu"]} == {f"k{i}" for i in range(10)}
    assert all(r["added_in_update"] == (1 if r["qty"] else None) and "qty-30" in r for r in d["menu"])
    assert d["confidence_adjustment"]["effective_in_updates"] == [{"update": 1, "correction": -0.05}] and runs(here)[0]["correction"] == -0.05
    assert d["billing"] == {"tokens_charged": 0, "tokens_charged_units": 0, "pricing_mode": "local"}
    assert not any(k.startswith("confidence_thresh") for k in d) and "label_signs" not in d["parse_report"]
    notes = " ".join(d["summary"]["notes"])
    assert "can be wrong" in notes and "simulated markets" in notes and "10 rows were left out" in notes
    assert d["summary"]["usual_spend_per_date"] is None and d["summary"]["fit"] == {"rows": 100, "rows_kept": 90}      # (some choices are guesses)
    assert until(lambda: here.left() == [f"{sid}/answer.json", f"{sid}/state.json"], 5), here.left()      # (the tables are gone)


def test_whole_number_keys_come_back_as_such_and_no_guess_is_called_the_usual_spend(here):
    past, now, sales = sup.tables()
    for t in (past, now, sales):
        t["key"] = t["key"].str[1:].astype(int)
    d = here.ended(here.fit(past.drop(columns="historically_chosen"), now, sales).json()["session_id"])
    assert sorted(r["key"] for r in d["menu"]) == list(range(10)) and d["summary"]["usual_spend_per_date"] is None


def test_the_usual_spend_is_said_when_every_choice_is_known(here):
    past, now, sales = sup.tables()
    d = here.ended(here.fit(past.assign(historically_chosen=1), now, sales).json()["session_id"])
    assert d["parse_report"]["choices_added"] == 0 and d["summary"]["usual_spend_per_date"] == 5.0


def test_nothing_worth_buying_is_an_answer(here, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE", "hold")
    d = here.ended(here.fit().json()["session_id"])
    assert (d["status"], d["n_selected"], d["steps"][0]["no_trade_reason"]) == ("final", 0, "gate_below_threshold")


@pytest.mark.parametrize("mode, code, words", [
    ("few", "insufficient_historical_data", "Only 3 past offers"), ("memory", "historical_data_too_large", "free memory"),
    ("crash", "model_fit_failed", "stopped before"), ("bug", "model_fit_failed", "could not work with this history")])
def test_a_fit_that_fails_says_why(here, monkeypatch, mode, code, words):
    monkeypatch.setenv("FAKE_ENGINE", mode)
    sid = here.fit().json()["session_id"]
    d = here.ended(sid)
    assert (d["status"], d["error_code"], d["final_reason"]) == ("failed", code, "failed") and words in d["error"]
    assert "/" not in d["error"] and until(lambda: not [f for f in here.left() if "/data/" in f], 5)
    monkeypatch.setenv("FAKE_ENGINE", "")
    assert here.ended(here.fit().json()["session_id"])["status"] == "final"              # and the next one runs


def test_a_model_that_does_not_start_takes_nothing_until_the_member_tries_again(here, monkeypatch):
    from hcb_community.p34_local import service
    monkeypatch.setenv("FAKE_ENGINE", "broken")
    assert here.ended(here.fit().json()["session_id"])["error_code"] == "model_fit_failed"
    r = here.fit()
    assert r.status_code == 503 and "Try again" in r.json()["detail"] and service.state()["state"] == "failed"
    assert here.http.get("/v1/health").json()["ok"] is False
    monkeypatch.setenv("FAKE_ENGINE", "")
    service.retry()
    assert here.ended(here.fit().json()["session_id"])["status"] == "final"


def test_stopping_one_that_waits_one_that_runs_and_one_that_has_ended(here, monkeypatch):
    from hcb_community.p34_local import sessions
    done = here.fit().json()["session_id"]
    here.ended(done)
    monkeypatch.setenv("FAKE_ENGINE", "slow")
    first, second = here.fit().json()["session_id"], here.fit().json()["session_id"]
    run = until(lambda: len(runs(here)) == 2 and runs(here)[1])
    assert here.result(first)["status"] == "processing" and here.result(second)["status"] == "queued"        # one at a time

    def stop(sid):
        return here.http.delete(f"/v2/session/{sid}").raise_for_status().json()["canceled"]["calculation"]
    assert stop(second) is True and here.result(second)["error_code"] == "fit_canceled"
    assert stop(first) is True and here.result(first)["final_reason"] == "stopped"
    assert until(lambda: not alive(run["pid"]), 10), "its process goes on"
    assert until(lambda: not any((sessions.folder(first) / t).exists() for t in ("data", "work")), 10), "its tables stay behind"
    assert stop(done) is False and here.result(done)["status"] == "final" and stop("k7-" + "0" * 32) is False
    monkeypatch.setenv("FAKE_ENGINE", "")
    assert here.ended(here.fit().json()["session_id"])["status"] == "final"


def test_a_fit_that_was_not_finished_runs_at_the_next_start(here, monkeypatch):
    from hcb_community.p34_local import service, sessions
    monkeypatch.setenv("FAKE_ENGINE", "slow")
    first, second = here.fit().json()["session_id"], here.fit().json()["session_id"]
    run = until(lambda: runs(here) and runs(here)[0])
    t = time.monotonic()
    service.stop()
    assert time.monotonic() - t < 5 and until(lambda: not alive(run["pid"]), 5)
    assert here.fit().status_code == 503                      # nothing is taken by an app that closes
    half = sessions.root() / ("k7-" + "1" * 32)               # what an app that was killed leaves behind
    half.mkdir()
    (sessions.root() / "a.part").write_bytes(b"x")
    monkeypatch.setenv("FAKE_ENGINE", "")
    service.start()
    assert here.ended(first)["status"] == here.ended(second)["status"] == "final"
    assert not half.exists() and not (sessions.root() / "a.part").exists()


def test_a_fit_whose_end_cannot_be_written_is_not_lost(here, monkeypatch):
    """A full disk: it stays in the queue, and ends once there is room again."""
    from hcb_community.p34_local import service, sessions
    end, full = sessions.end, []

    def no_room(*a, **k):
        if not full:
            full.append(1)
            raise OSError(28, "No space left on device")
        return end(*a, **k)
    monkeypatch.setattr(sessions, "end", no_room)
    sid = here.fit().json()["session_id"]
    assert until(lambda: full, 30) and here.result(sid)["status"] == "processing"

    def ended():
        service.retry()                                       # (or half a minute later by itself)
        return here.result(sid)["status"] == "final"
    assert until(ended, 20)
    assert here.ended(here.fit().json()["session_id"])["status"] == "final" and until(lambda: service._s["queue"] == [], 5)


@pytest.mark.parametrize("what", ["a file in place of the folder", "a folder that cannot be read"])
def test_a_damaged_folder_does_not_keep_the_app_from_starting(monkeypatch, tmp_path, what):
    from hcb_community import shared
    from hcb_community.p34_local import service, sessions
    monkeypatch.setattr(service, "_missing", lambda: None)
    shared.set_home(tmp_path)
    service._s.update(missing=None, failed=None, queue=[], stopping=False)
    try:
        if what.startswith("a file"):
            (shared.base() / "p34").write_text("x")
        else:
            def every():
                raise PermissionError(13, "Permission denied")
            monkeypatch.setattr(sessions, "every", every)
        service.start()
        assert service.state()["state"] == "failed" and "Try again" in service.state()["words"]
        service.retry()                                       # nothing is better yet
        assert service.state()["state"] == "failed"
    finally:
        service.stop()
        service._s.update(missing=None, failed=None, queue=[], stopping=False)
        shared.set_home(None)


def test_try_again_finds_the_fits_that_waited(here, monkeypatch):
    from hcb_community.p34_local import service, sessions
    monkeypatch.setenv("FAKE_ENGINE", "slow")
    sid = here.fit().json()["session_id"]
    service.stop()
    monkeypatch.setenv("FAKE_ENGINE", "")
    with monkeypatch.context() as m:
        m.setattr(sessions, "every", lambda: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
        service.start()
    assert service.state()["state"] == "failed" and here.result(sid)["status"] != "final"
    service.retry()
    assert here.ended(sid)["status"] == "final"


def test_one_bad_entry_costs_no_other_fit(here, monkeypatch):
    from hcb_community.p34_local import service, sessions
    monkeypatch.setenv("FAKE_ENGINE", "slow")
    sid = here.fit().json()["session_id"]
    service.stop()
    bad = sessions.root() / ("k7-" + "2" * 32)
    bad.mkdir()
    (bad / "state.json").write_text('{"id": "x"}')            # no status
    held = sessions.root() / "held.part"
    held.write_bytes(b"x")
    unlink = sup.pathlib.Path.unlink

    def refused(p, **k):
        if p.name == "held.part":
            raise PermissionError(13, "in use")
        unlink(p, **k)
    monkeypatch.setattr(sup.pathlib.Path, "unlink", refused)
    monkeypatch.setenv("FAKE_ENGINE", "")
    service.start()
    assert here.ended(sid)["status"] == "final" and held.exists() and not bad.exists()


def test_the_model_does_not_find_the_apps_pipe_as_its_stdin(tmp_path):
    """On Windows loading numpy or torch waits for whoever reads there. test_win_processes.py has the same with the real libraries."""
    import subprocess
    import sys
    (tmp_path / "data").mkdir()
    (tmp_path / "reads.py").write_text("import os\ndef run(*a, **k):\n    return [], {'read': os.read(0, 9).decode()}\n")
    env = {**__import__("os").environ, "PYTHONPATH": f"{sup.pathlib.Path(sup.__file__).parents[1]}:{tmp_path}"}
    p = subprocess.Popen([sys.executable, "-m", "hcb_community.p34_local.child"], stdin=subprocess.PIPE, env=env)
    try:
        p.stdin.write(json.dumps({"op": "fit", "folder": str(tmp_path), "model": "reads:run", "correction": 0, "out": str(tmp_path / "o.json")}).encode() + b"\n")
        p.stdin.flush()                                       # and it stays open
        assert p.wait(20) == 0
        assert json.loads((tmp_path / "o.json").read_text()) == {"rows": [], "bag": {"read": ""}}
    finally:
        p.kill()
        p.wait()


def test_the_model_ends_with_the_app(monkeypatch, tmp_path):
    """Its stdin closes when the app's process is gone, however that ended."""
    import subprocess
    import sys
    monkeypatch.setenv("FAKE_ENGINE", "slow")
    (tmp_path / "data").mkdir()
    env = {**__import__("os").environ, "PYTHONPATH": f"{sup.pathlib.Path(sup.__file__).parents[1]}:{sup.pathlib.Path(sup.__file__).parent}"}
    p = subprocess.Popen([sys.executable, "-m", "hcb_community.p34_local.child"], stdin=subprocess.PIPE, env=env)
    p.stdin.write(json.dumps({"op": "fit", "folder": str(tmp_path), "model": sup.MODEL, "correction": 0, "out": str(tmp_path / "o.json")}).encode() + b"\n")
    p.stdin.flush()
    time.sleep(1)
    assert p.poll() is None
    p.stdin.close()
    assert p.wait(5) == 3


def test_the_models_files_are_looked_at(monkeypatch, tmp_path):
    import hashlib
    import importlib.util
    from hcb_community import env
    from hcb_community.p34_local import service
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: name == "torch")
    assert service._missing(tmp_path)
    (tmp_path / "a.safetensors").write_bytes(b"numbers")
    (tmp_path / "config.json").write_text(json.dumps({"sha256": {"a.safetensors": hashlib.sha256(b"numbers").hexdigest()}}))
    assert service._missing(tmp_path) is None
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert service._missing(tmp_path)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: name)
    (tmp_path / "a.safetensors").write_bytes(b"numbas")
    assert service._missing(tmp_path)
    monkeypatch.setitem(service._s, "missing", "gone")
    monkeypatch.setattr(env, "runtime_root", lambda: None)
    assert service.check() is None                            # a source checkout may be without the model
    monkeypatch.setattr(env, "runtime_root", lambda: tmp_path)
    assert service.check() == "gone"


def test_what_else_is_asked(here):
    h = here.http
    assert h.get("/v2/models").json() == h.get("/v1/").json() == {"api_version": "v2", "models": ["default", "kintsugi-7"]}
    for method, path in (("GET", "/v1/v3/"), ("POST", "/v1/fit"), ("POST", "/v1/tabular/forecast"), ("GET", "/v1/account/balance"),
                         ("POST", "/v1/columns/tests"), ("GET", "/v3/"), ("POST", "/v1/checks/goods")):
        r = h.request(method, path, content=b"x" * 100_000 if method == "POST" else None)
        assert (r.status_code, r.content) == (404, b'{"detail":"Not Found"}'), path
    for bad in ("k7-" + "0" * 32, "../../state", "f1"):
        r = h.get(f"/v2/result/{bad}")
        assert r.status_code == 404
    assert h.get("/v2/result/f1").json() == {"detail": "no such session"}


@pytest.mark.parametrize("path, key, status", [("/v2/fit", "wrong", 401), ("/v1/nothing", None, 404), ("/v2/fit", None, 422)])
def test_a_request_is_read_to_its_end_before_the_answer(here, path, key, status):
    """An earlier answer makes the app hold the business."""
    c = http.client.HTTPConnection("127.0.0.1", int(here.url.split(":")[2].split("/")[0]), timeout=30)
    c.putrequest("POST", "/p34" + path)
    c.putheader("Authorization", f"Bearer {key or here.key}")
    c.putheader("Content-Length", str(3_000_000))
    c.endheaders()
    c.send(b" " * 1_000_000)
    c.sock.settimeout(1)
    with pytest.raises(TimeoutError):
        c.sock.recv(1)
    c.sock.settimeout(30)
    c.send(b" " * 2_000_000)
    r = c.getresponse()
    assert r.status == status, r.read()
    assert until(lambda: here.left() == [], 5)


def test_a_caller_that_hangs_up_leaves_no_fit(here, monkeypatch):
    from hcb_community.p34_local import service
    read = service.read
    monkeypatch.setattr(service, "read", lambda *a: (read(*a), time.sleep(1.5))[0])
    body = json.dumps(sup.request(*sup.tables())).encode()
    c = http.client.HTTPConnection("127.0.0.1", int(here.url.split(":")[2].split("/")[0]), timeout=30)
    c.request("POST", "/p34/v2/fit", body, {"Authorization": f"Bearer {here.key}"})
    time.sleep(0.5)
    c.close()
    assert until(lambda: here.left() == [], 10) and not runs(here)


def test_no_room_on_the_disk_is_a_wait_and_no_fault_of_the_tables(here, monkeypatch):
    from collections import namedtuple
    from hcb_community.p34_local import api
    monkeypatch.setattr(api, "shutil", type("s", (), {"disk_usage": staticmethod(lambda p: namedtuple("d", "free")(1000))}))
    assert here.fit().status_code == 503 and here.left() == []


def test_a_practice_fit_does_not_ask_the_model(here):
    d = here.ended(here.fit(mock=True).json()["session_id"])
    assert d["mock"] is True and d["n_selected"] and not runs(here)
