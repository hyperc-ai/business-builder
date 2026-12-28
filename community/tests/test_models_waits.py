"""A provider that is busy, empty, or refuses the key: what is waited for, what the app is told, and when it is over."""
from __future__ import annotations

import datetime as dt
import time

import pytest
from test_models_registry import page, robot  # noqa: F401
from test_models_support import FakeChat, FakeMessages, user, world  # noqa: F401
from test_models_wires import add, request, turn

SLOW = {"error": {"message": "slow down"}}


@pytest.fixture
def waits(monkeypatch):
    from hcb_community.models import engine
    monkeypatch.setattr(engine, "FIRST_WAIT_S", 0.05)
    return engine


@pytest.mark.parametrize("status,headers,least", [(429, {"Retry-After": "1"}, 2.0), (429, {}, 0.15), (503, {}, 0.15),
                                                  (529, {"Retry-After": "soon"}, 0.15)])
def test_a_busy_provider_is_waited_for(world, waits, status, headers, least):  # noqa: F811
    from hcb_community import models
    from hcb_community.models import registry
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", status, SLOW, headers)] if n < 2 else
                    [("text", "done")])
    began = time.monotonic()
    evs = turn(world, mid, [user("Go")])
    assert evs[-1][0] == "response.completed" and least <= time.monotonic() - began < least + 5
    assert len(fake.seen) == 3 and [r["outcome"] for r in world.ledger()] == ["ok"]
    assert registry.find(mid).quirks == set() and models.trouble(mid) is None


def test_a_date_in_retry_after(waits):
    import email.utils

    import httpx
    in_a_minute = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60), usegmt=True)
    assert 55 < waits._asked_to_wait(httpx.Response(429, headers={"Retry-After": in_a_minute})) <= 60
    assert waits._asked_to_wait(httpx.Response(429)) is None


def test_a_wait_that_is_too_long_is_said_at_once(world):  # noqa: F811
    from hcb_community import models
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", 429, SLOW, {"Retry-After": "3600"})])
    began = time.monotonic()
    r = world.post("responses", request(mid, [user("Go")]))
    assert r.status_code == 503 and "limiting" in r.json()["error"]["message"] and time.monotonic() - began < 5
    t = models.trouble(mid)
    assert (t["provider"], t["kind"]) == ("Other (OpenAI compatible)", "busy") and 3500 < t["resume_at"] - time.time() < 3610
    assert len(fake.seen) == 1


def test_a_wait_that_did_not_help_is_not_made_again_at_once(world, waits, monkeypatch):  # noqa: F811
    """Codex asks six times: six waits of five minutes would hold a robot for half an hour."""
    monkeypatch.setattr(waits, "PATIENCE_S", 0.4)
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", 503, SLOW)])
    assert world.post("responses", request(mid, [user("Go")])).status_code == 503
    first = len(fake.seen)
    assert first >= 3
    assert world.post("responses", request(mid, [user("Go")])).status_code == 503
    assert len(fake.seen) == first + 1


EMPTY = [("openai", 429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}, None),
         ("openrouter", 403, {"error": {"message": "Key limit exceeded (daily limit)", "code": 403}}, None),
         ("anthropic", 400, {"error": {"type": "invalid_request_error", "message": "You have reached your specified "
                                       "workspace API usage limits. You will regain access on 2099-02-01 at 00:00 UTC."}},
          "2099-02-01"),
         ("anthropic", 429, {"error": {"type": "rate_limit_error", "message": "You have reached your API usage limits: "
                                       "$500. You will regain access on 2099-03-01 at 00:00 UTC.", "details":
                                       {"error_code": "enforced_spend_limit_reached"}}}, "2099-03-01")]


@pytest.mark.parametrize("kind,status,body,until", EMPTY)
def test_an_empty_account_is_not_waited_for(world, waits, kind, status, body, until):  # noqa: F811
    from bizbuilder import llm
    from hcb_community import models
    from test_models_support import FakeResponses
    cls = {"openai": FakeResponses, "anthropic": FakeMessages}.get(kind, FakeChat)
    fake, mid = add(world, kind, cls, {"openrouter": True} if kind == "openrouter" else {},
                    lambda n, r: [("status", status, body)])
    r = world.post("responses", request(mid, [user("Go")]))
    assert r.status_code == 503 and len(fake.seen) == 1 and not llm.is_budget_error(r.status_code, r.text), r.text
    t = models.trouble(mid)
    assert t["kind"] == "quota" and "Models" in t["words"]
    if until:
        assert dt.datetime.fromtimestamp(t["resume_at"], dt.timezone.utc).date().isoformat() == until and until in t["words"]


def test_what_is_wrong_is_known_until_it_is_over(world, page, monkeypatch):  # noqa: F811
    from hcb_community import models, outage
    woken = []
    monkeypatch.setattr(outage, "wake", woken.append)
    fake, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("status", 401, {"error": {"message": "bad key"}})])
    pid = mid.split("/")[1]
    assert models.trouble(mid) is None and models.trouble("own/gone/x") is None and models.trouble("deepseek-flash") is None
    world.post("responses", request(mid, [user("Go")]))
    t = models.trouble(mid)
    assert t["kind"] == "refused" and "refused the key saved for it (HTTP 401)" in t["words"] and t["resume_at"] is None
    page("PATCH", f"/providers/{pid}", {"label": "Mine"})
    assert models.trouble(mid) and woken == []
    page("PATCH", f"/providers/{pid}", {"key": "own-FAKE-KEY-FOR-TESTS-0002"})
    assert models.trouble(mid) is None and woken == [pid]
    # a test that succeeds ends it too, one that fails does not
    fake.script = lambda n, r: [("break",)]
    page("POST", "/test", {"id": mid})
    assert models.trouble(mid)["kind"] == "unreachable" and woken == [pid]
    n0 = len(fake.seen)
    fake.script = lambda n, r: robot(n - n0, r)
    assert page("POST", "/test", {"id": mid})["ok"]
    assert models.trouble(mid) is None and woken == [pid, pid]


def test_the_limit_is_a_trouble_until_midnight_or_until_it_is_raised(world, page, monkeypatch):  # noqa: F811
    from hcb_community import models, outage
    from hcb_community.models import ledger
    woken = []
    monkeypatch.setattr(outage, "wake", woken.append)
    _, mid = add(world, "anthropic", FakeMessages, {}, prices={"hit": 0.2, "miss": 4, "out": 20})
    page("PATCH", "/providers/anthropic", {"daily_usd_limit": 5})
    assert woken == [] and models.trouble(mid) is None
    ledger.record("anthropic", "claude-test-1", ledger.Usage(input=1), 5.0, "ok")
    r = world.post("responses", request(mid, [user("Go")]))
    t = models.trouble(mid)
    assert r.status_code == 503 and r.json()["error"]["message"] == t["words"] and t["kind"] == "limit"
    assert t["words"].startswith("Your daily limit for Anthropic (Claude) ($5) is used up.")
    assert 0 < t["resume_at"] - time.time() <= 25 * 3600
    page("PATCH", "/providers/anthropic", {"daily_usd_limit": 4})
    assert woken == [] and models.trouble(mid)
    page("PATCH", "/providers/anthropic", {"daily_usd_limit": 50})
    assert woken == ["anthropic"] and models.trouble(mid) is None
    page("PATCH", "/providers/anthropic", {"daily_usd_limit": None})
    assert woken == ["anthropic"] * 2


def test_a_failed_wake_does_not_fail_the_page(world, page, monkeypatch):  # noqa: F811
    from hcb_community import outage
    monkeypatch.setattr(outage, "wake", lambda pid: 1 / 0)
    add(world, "custom", FakeChat, {})
    page("PATCH", "/providers/other-openai-compati", {"key": "own-FAKE-KEY-FOR-TESTS-0002"})
