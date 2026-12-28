"""Signing in to HyperC (DESIGN.md section 5): the real app, a console that checks what the real one checks."""
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from test_core_support import App, fake_codex, hyperc, start_business, until

PASTED = "test-" + "A" * 32


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with hyperc() as h, App(tmp_path_factory.mktemp("signin"), hyperc=h) as a:
        assert a.word == "HCB_READY", a.said
        yield h, a


@pytest.fixture
def signed_out(world):
    h, a = world
    h.console_on, h.too_many, h.p34_down, h.revoke_down, h.token_wait, h.who = True, False, False, False, None, (7, "ada")
    a.post("/api/logout")
    a.post("/api/community/signin/cancel")
    h.calls.clear()
    return h, a


def browser(address: str) -> httpx.Response:
    """The member's browser: no header of the app's page, no redirect hidden."""
    return httpx.get(address, trust_env=False, timeout=60)


def sign_in(h, a) -> httpx.Response:
    return browser(h.allow(a.post("/api/community/signin").raise_for_status().json()["url"]))


def test_the_whole_way(signed_out):
    h, a = signed_out
    s = a.state()
    assert s["signin"] == {"offered": True, "state": "idle", "words": ""} and not s["signed_in"]
    url = a.post("/api/community/signin").json()["url"]
    q = parse_qs(urlsplit(url).query)
    assert q["redirect_uri"] == [f"{a.url}/community/signed-in"] and q["device"][0]
    assert a.state()["signin"]["state"] == "waiting"
    page = browser(h.allow(url))
    assert page.status_code == 200 and "You are signed in" in page.text
    assert page.headers["cache-control"] == "no-store" and "default-src 'none'" in page.headers["content-security-policy"]
    s = a.state()
    assert s["signed_in"] and s["account"] == {"username": "ada"} and s["signin"]["state"] == "done"
    mine = h.live_app_keys()
    assert len(mine) == 1
    out = a.post("/api/logout").json()
    assert out["revoked"] is True and h.live_app_keys() == []
    assert not a.state()["signed_in"] and a.state()["account"] is None
    log = (a.home / "logs" / "community.log").read_text()
    assert mine[0] not in log and "code=" not in log and mine[0] not in a.said


def test_an_answer_counts_once_and_only_with_our_state(signed_out):
    h, a = signed_out
    back = h.allow(a.post("/api/community/signin").json()["url"])
    wrong = back.replace("state=", "state=x")
    assert browser(wrong).status_code == 400 and a.state()["signin"]["state"] == "waiting"     # it spends nothing
    assert browser(f"{a.url}/community/signed-in").status_code == 400
    assert browser(back).status_code == 200
    again = browser(back)                                                  # the member reloads the page
    assert again.status_code == 200 and "You are signed in" in again.text
    assert a.state()["signed_in"] and len(h.live_app_keys()) == 1
    assert sum(c["path"].endswith("/token") for c in h.calls) == 1         # HyperC ends a key whose code comes twice
    a.post("/api/logout")
    late = browser(back)
    assert late.status_code == 400 and "already used" in late.text and not a.state()["signed_in"]


def test_an_answer_that_comes_too_late_or_spent(signed_out):
    h, a = signed_out
    for spoil in ({"until": 0.0}, {"used": True}):
        back = h.allow(a.post("/api/community/signin").json()["url"])
        h.codes[parse_qs(urlsplit(back).query)["code"][0]].update(spoil)
        r = browser(back)
        assert r.status_code == 502 and "Press Sign in again" in r.text
        assert a.state()["signin"]["state"] == "failed" and not h.live_app_keys()
    assert sign_in(h, a).status_code == 200 and a.state()["signed_in"]


def test_cancel_on_the_page_and_in_the_app(signed_out):
    h, a = signed_out
    r = browser(h.allow(a.post("/api/community/signin").json()["url"], "deny"))
    assert r.status_code == 200 and "cancelled" in r.text
    assert a.state()["signin"]["state"] == "idle" and "cancelled" in a.state()["signin"]["words"]
    back = h.allow(a.post("/api/community/signin").json()["url"])
    assert a.post("/api/community/signin/cancel").json() == {}
    assert browser(back).status_code == 400
    assert not a.state()["signed_in"] and not h.live_app_keys()


def test_two_tabs_the_newer_one_counts(signed_out):
    h, a = signed_out
    first = h.allow(a.post("/api/community/signin").json()["url"])
    second = h.allow(a.post("/api/community/signin").json()["url"])
    old = browser(first)
    assert old.status_code == 400 and "newer sign-in" in old.text
    assert a.state()["signin"]["state"] == "waiting"
    assert browser(second).status_code == 200 and a.state()["signed_in"]


def test_cancelled_while_hyperc_answers_leaves_no_key_behind(signed_out):
    h, a = signed_out
    h.token_wait = threading.Event()
    back = h.allow(a.post("/api/community/signin").json()["url"])
    got = []
    t = threading.Thread(target=lambda: got.append(browser(back)))
    t.start()
    assert until(lambda: any(c["path"].endswith("/token") for c in h.calls))
    a.post("/api/community/signin/cancel")
    h.token_wait.set()
    t.join(30)
    assert got[0].status_code == 400 and not a.state()["signed_in"]
    assert len(h.app_keys) and not h.live_app_keys()                       # the key was made, and given back


def test_signing_in_again_while_signed_in_never_leaves_a_dead_key(signed_out):
    h, a = signed_out
    assert sign_in(h, a).status_code == 200
    h.token_wait = threading.Event()
    back = h.allow(a.post("/api/community/signin").json()["url"])          # and the member changes their mind too late:
    t = threading.Thread(target=browser, args=(back,))
    t.start()
    assert until(lambda: sum(c["path"].endswith("/token") for c in h.calls) == 2)
    a.post("/api/community/signin/cancel")
    h.token_wait.set()
    t.join(30)
    h.token_wait = None
    assert len(h.live_app_keys()) == 1                                     # HyperC ended the first one by itself
    h.calls.clear()
    assert a.http.get("/api/community/state").json()["signed_in"]
    a.post("/api/logout")
    assert not h.live_app_keys()                                           # the app held the one that was alive


def test_another_account_replaces_the_name_and_the_key(signed_out):
    h, a = signed_out
    sign_in(h, a)
    first = h.live_app_keys()
    h.who = (8, "bob")
    assert sign_in(h, a).status_code == 200
    assert a.state()["account"] == {"username": "bob"}
    assert len(h.live_app_keys()) == 1 and h.live_app_keys() != first
    assert a.post("/api/login", {"p34_key": PASTED}).status_code == 200    # a pasted key replaces it: it is given back
    assert a.state()["account"] == {"username": "ada"} and not h.live_app_keys()
    out = a.post("/api/logout").json()
    assert "pasted" in out["words"] and PASTED not in h.revoked


def test_not_offered_yet(signed_out, tmp_path):
    h, _ = signed_out
    h.console_on = False
    with App(tmp_path, hyperc=h) as b:
        s = b.state()
        assert s["signin"]["offered"] is False and "paste" in s["signin"]["words"]
        r = b.post("/api/community/signin")
        assert r.status_code == 409 and "dashboard" in r.json()["detail"]
        assert b.post("/api/login", {"p34_key": PASTED}).status_code == 200


QUICK = "from hcb_community import host, signin; signin.OFFER_S = dict.fromkeys(signin.OFFER_S, 0.0); host.main()"


def test_a_sign_in_that_was_switched_off_is_noticed_at_the_press(tmp_path):
    from hcb_community import signin
    assert signin.OFFER_S["yes"] <= 60                                     # or the member lands on HyperC's bare 404
    with hyperc() as h, App(tmp_path, hyperc=h, code=QUICK) as a:
        assert a.state()["signin"]["offered"]
        h.console_on = False
        assert a.post("/api/community/signin").status_code == 409 and a.state()["signin"]["state"] == "idle"


def test_revoked_on_the_dashboard_signs_this_computer_out(tmp_path):
    with hyperc() as h, App(tmp_path, hyperc=h, code=QUICK) as a:
        assert sign_in(h, a).status_code == 200
        h.p34_down = True
        assert a.state()["signed_in"] and a.state()["signed_in"]           # no answer is no reason
        h.p34_down = False
        h.revoked.update(h.live_app_keys())
        assert until(lambda: not a.state()["signed_in"], 10)
        s = a.state()
        assert s["signin"]["state"] == "failed" and "Sign in again" in s["signin"]["words"] and s["account"] is None
        assert not a.http.get("/api/bootstrap").json()["capabilities"]["logged_in"]
        assert sign_in(h, a).status_code == 200                            # and the way back
        s = a.state()
        assert s["signed_in"] and s["signin"]["state"] == "done" and len(h.live_app_keys()) == 1


def test_p34_out_of_reach(signed_out):
    h, a = signed_out
    h.p34_down = True
    assert a.post("/api/login", {"p34_key": PASTED}).status_code == 503    # (its own answer, passed on)
    assert not a.state()["signed_in"]
    r = sign_in(h, a)                                                      # HyperC made this key: it is good
    assert r.status_code == 200 and a.state()["signed_in"] and len(h.live_app_keys()) == 1


def test_no_network_at_the_login_is_said_in_words(tmp_path):
    with App(tmp_path) as a:                                               # every address of HyperC's refuses
        r = a.post("/api/login", {"p34_key": PASTED})
        assert r.status_code == 502 and "not saved" in r.json()["detail"]
        assert a.post("/api/login", {"p34_key": "hello"}).status_code == 422
        s = a.state()
        assert not s["signed_in"] and s["signin"]["offered"] is False and "could not be reached" in s["signin"]["words"]
        assert a.post("/api/community/signin").status_code == 502


def test_hyperc_says_no(signed_out):
    h, a = signed_out
    h.too_many = True
    r = sign_in(h, a)
    assert r.status_code == 502 and "most signed-in apps" in r.text
    assert a.state()["signin"]["state"] == "failed" and not a.state()["signed_in"]


def test_sign_out_without_hyperc_says_what_is_left(signed_out):
    h, a = signed_out
    sign_in(h, a)
    h.revoke_down = True
    out = a.post("/api/logout").json()
    assert out["ok"] is True and out["revoked"] is False and "still works" in out["words"]
    assert not a.state()["signed_in"]


def test_another_web_page_cannot_start_or_end_anything(signed_out):
    h, a = signed_out
    for path in ("signin", "signin/cancel", "browser/install"):
        assert httpx.post(f"{a.url}/api/community/{path}", json={}, trust_env=False).status_code == 403
    assert httpx.get(f"{a.url}/api/community/state", headers={"Host": "evil.example"}, trust_env=False).status_code >= 400


def test_a_sign_in_runs_out(tmp_path):
    code = "from hcb_community import host, signin; signin.PENDING_S = 1.0; host.main()"
    with hyperc() as h, App(tmp_path, hyperc=h, code=code) as a:
        back = h.allow(a.post("/api/community/signin").json()["url"])
        time.sleep(1.2)
        assert a.state()["signin"] == {"offered": True, "state": "failed",
                                       "words": "The sign-in was not finished in time. Press Sign in again."}
        assert browser(back).status_code == 400 and not h.app_keys


# ---------------------------------------------------------------------------------------------------------------------
# signing out while robots work
# ---------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def working(tmp_path):
    """Signed in, with a robot at work on a model of HyperC's."""
    codex = fake_codex(tmp_path / "codex", "sleep 300")
    with hyperc() as h, App(tmp_path, hyperc=h, env={"HCB_CODEX_BIN": str(codex)}) as a:
        a.http.headers["X-HCB-Client"] = "app"
        start_business(a)
        assert until(lambda: a.state()["hyperc_runs"] == 1, 40), a.said[-2000:]
        yield h, a


def _rows(a, what: str) -> list:
    with sqlite3.connect(a.home / "state.db", timeout=20) as c:
        return [r[0] for r in c.execute(what)]


def test_signing_out_asks_before_it_stops_a_robot(working):
    h, a = working
    r = a.post("/api/logout")
    assert r.status_code == 409 and a.state()["signed_in"]
    assert r.json() == {"detail": "1 robot works on HyperC's models. Signing out stops it.", "hyperc_runs": 1}
    assert _rows(a, "SELECT status FROM runs") == ["running"]
    assert a.post("/api/logout", {"stop_robots": "yes"}).status_code == 409                  # only a plain yes
    out = a.post("/api/logout", {"stop_robots": True})
    assert out.status_code == 200 and out.json()["ok"] is True
    s = a.state()
    assert s["hyperc_runs"] == 0 and not s["signed_in"]
    assert until(lambda: _rows(a, "SELECT status FROM runs") == ["stopped"], 10)
    assert _rows(a, "SELECT status FROM businesses") == ["needs_user"]                       # as after the member's Stop


def test_a_business_started_without_an_account_goes_on_after_the_sign_in(tmp_path):
    codex = fake_codex(tmp_path / "codex", "sleep 300")
    with hyperc() as h, App(tmp_path, hyperc=h, env={"HCB_CODEX_BIN": str(codex)}) as a:
        a.http.headers["X-HCB-Client"] = "app"
        start_business(a, key=None)
        assert until(lambda: _rows(a, "SELECT status FROM businesses") == ["needs_user"], 40)
        assert a.post("/api/login", {"p34_key": "test-" + "A" * 32}).status_code == 200
        assert until(lambda: a.state()["hyperc_runs"] == 1, 40), a.said[-2000:]
        assert _rows(a, "SELECT id FROM tasks WHERE status='open'") == []


def test_after_a_sign_out_no_business_moves_to_a_model_the_member_pays_elsewhere(working):
    h, a = working
    p = a.post("/api/community/models/providers", {"kind": "custom", "label": "Shop", "base_url": "http://127.0.0.1:9/v1",
                                                   "key": "k"}).raise_for_status().json()
    a.post(f"/api/community/models/providers/{p['id']}/models", {"model": "big", "context_window": 200_000}).raise_for_status()
    assert a.post("/api/logout", {"stop_robots": True}).status_code == 200
    bid, = _rows(a, "SELECT id FROM businesses")
    a.post(f"/api/businesses/{bid}/resume").raise_for_status()
    said = until(lambda: [t for t in _rows(a, "SELECT body FROM tasks WHERE status='open'") if t and "signed out" in t], 20)
    assert said, (_rows(a, "SELECT status_reason FROM businesses"), _rows(a, "SELECT model FROM runs"), a.said[-1500:])
    assert not [m for m in _rows(a, "SELECT model FROM runs") if (m or "").startswith("own/")]
    # the member says so: then it is their choice
    a.post("/api/community/models/roles", {"robot": f"own/{p['id']}/big"}).raise_for_status()
    a.post(f"/api/businesses/{bid}/resume").raise_for_status()
    assert until(lambda: any((m or "").startswith("own/") for m in _rows(a, "SELECT model FROM runs")), 20)


def test_how_this_computer_is_connected(tmp_path):
    with hyperc() as h, App(tmp_path, hyperc=h) as a:
        assert a.state()["connection"]["by"] is None and a.state()["connection"]["device"]
        assert sign_in(h, a).status_code == 200
        first = a.state()["connection"]
        assert first["by"] == "page" and abs(first["at"] - time.time()) < 60
        assert a.post("/api/login", {"p34_key": "test-" + "B" * 32}).status_code == 200
        then = a.state()["connection"]
        assert then["by"] == "key" and then["at"] > first["at"] and not h.live_app_keys()


def test_an_ended_sign_in_is_said_until_the_member_goes_on(tmp_path):
    """The reason outlives a restart of the app, is in the bell once, and goes with the next choice."""
    with hyperc() as h:
        with App(tmp_path, hyperc=h, code=QUICK) as a:
            assert sign_in(h, a).status_code == 200
            h.revoked.update(h.live_app_keys())
            assert until(lambda: not a.state()["signed_in"], 10)
        with App(tmp_path, hyperc=h) as a:
            s = a.state()["signin"]
            assert s["state"] == "failed" and "was ended there" in s["words"] and "The account was @" in s["words"]
            assert sum("was ended there" in n["text"] for n in rows(a, "SELECT text FROM notifications")) == 1
            assert a.post("/api/skip").status_code == 200
            assert a.state()["signin"]["state"] == "idle"


def rows(a, sql):
    with sqlite3.connect(a.home / "state.db") as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(sql)]


def test_a_deepseek_choice_needs_its_key(tmp_path):
    with hyperc() as h, App(tmp_path, hyperc=h) as a:
        assert sign_in(h, a).status_code == 200
        r = a.post("/api/settings", {"llm_provider": "byok"})
        assert r.status_code == 409 and "Models page" in r.json()["detail"]
        assert a.http.get("/api/settings").json()["llm_provider"] == "hub"
        assert a.post("/api/settings", {"daily_fits_per_business": 2}).status_code == 200
        a.http.headers["X-HCB-Client"] = "app"
        assert a.post("/api/settings/byok", {"key": ""}).status_code == 200                   # nothing saved, nothing in use
