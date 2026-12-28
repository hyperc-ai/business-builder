"""What a call costs, how the ledger lives through bad days, and that the daily limit counts right."""
from __future__ import annotations

import datetime as dt
import sqlite3
import threading
import time

import httpx
import pytest
from test_models_registry import page  # noqa: F401
from test_models_support import FakeChat, FakeMessages, FakeResponses, user, world  # noqa: F401
from test_models_wires import add, request, turn

PRICES = {"hit": 0.2, "miss": 4, "out": 20}


# ---- what a call costs

def target(kind, model, prices):
    from hcb_community.models import presets, registry
    return registry.Target({"id": "p"}, {"model": model, "prices": prices}, presets.KINDS[kind])


BUSY_HOUR = dt.datetime(2026, 12, 22, 2, tzinfo=dt.timezone.utc).timestamp()        # a Tuesday
QUIET = dt.datetime(2026, 12, 22, 12, tzinfo=dt.timezone.utc).timestamp()
FLASH = {"hit": 0.006, "miss": 0.3, "out": 1.2}
ASKED = [("deepseek", "deepseek-flash", FLASH, 1_000_000, 100_000, BUSY_HOUR, 0.42),
         ("deepseek", "deepseek-flash", FLASH, 1_000_000, 100_000, QUIET, 0.21),
         ("deepseek", "deepseek-flash", {**FLASH, "out": 1.0}, 1_000_000, 100_000, QUIET, 0.40),     # the member's own
         ("openai", "gpt-6.2-sol", {"hit": 0.1, "miss": 1, "out": 8}, 200_000, 10_000, QUIET, 0.28),
         ("openai", "gpt-6.2-sol", {"hit": 0.1, "miss": 1, "out": 8}, 300_000, 10_000, QUIET, 0.72),
         ("openai", "gpt-5.1", {"hit": 0.1, "miss": 1, "out": 8}, 300_000, 10_000, QUIET, 0.38),
         ("openai", "gpt-5.4-mini", {"hit": 0.1, "miss": 1, "out": 8}, 300_000, 10_000, QUIET, 0.38),
         ("custom", "gpt-6.2-sol", {"hit": 0.1, "miss": 1, "out": 8}, 300_000, 10_000, QUIET, 0.38),
         ("anthropic", "claude-haiku-5-5", {"hit": 0.01, "miss": 0.1, "out": 0.5}, 100_000, 10_000, QUIET, 0.015),
         ("anthropic", "claude-haiku-5-5", {"hit": 0.01, "miss": 0.1, "out": 0.5}, 200_000, 10_000, QUIET, 0.125)]


@pytest.mark.parametrize("kind,model,prices,asked,made,at,usd", ASKED)
def test_the_price_of_a_long_call_and_of_a_quiet_hour(kind, model, prices, asked, made, at, usd):
    from bizbuilder import llm
    from hcb_community.models import engine, ledger
    if model == "deepseek-flash":
        assert llm.PRICES[model] == FLASH
    assert engine._price(target(kind, model, prices), ledger.Usage(input=asked, output=made), at) == pytest.approx(usd)


def test_claudes_public_prices_are_filled_in():
    from hcb_community.models import presets
    k = presets.KINDS["anthropic"]
    assert presets.price(k, "claude-haiku-4-5-20251001") == {"hit": 0.10, "miss": 1.0, "out": 5.0}
    assert presets.price(k, "claude-sonnet-4-6") == {"hit": 0.30, "miss": 3.0, "out": 15.0}
    assert presets.price(k, "claude-sonnet-9") is None


CHARGED = [({"cost": 0.155}, 0.155), ({"cost": 0}, 0.0),
           ({"cost": 0.01, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.2}}, 0.21),
           ({"cost": 0.01, "is_byok": False, "cost_details": {"upstream_inference_cost": 0.2}}, 0.01),
           ({}, (1000 * 4 + 50 * 20) / 1e6)]


@pytest.mark.parametrize("more,usd", CHARGED)
def test_openrouter_says_what_it_charged(world, more, usd):  # noqa: F811
    u = {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050, **more}
    _, mid = add(world, "openrouter", FakeChat, {"openrouter": True}, lambda n, r: [("text", "x"), ("usage", u)], prices=PRICES)
    turn(world, mid, [user("Go")])
    assert world.ledger()[0]["usd"] == pytest.approx(usd)


def test_a_cache_write_at_openai_costs_a_quarter_more():
    from hcb_community.models import ledger
    from hcb_community.models.wires import responses
    u = responses.usage_of({"input_tokens": 1000, "output_tokens": 0, "input_tokens_details": {
        "cached_tokens": 200, "cache_write_tokens": 400}})
    assert ledger.cost(PRICES, u) == pytest.approx((800 * 4 + 200 * 0.2 + 400 * 1) / 1e6)


@pytest.mark.parametrize("bad", [-5, "many", None, float("inf"), [1]])
def test_a_count_that_is_none(world, bad):  # noqa: F811
    from hcb_community.models.wires import num
    assert num(bad) == 0 and num("12") == 12


# ---- estimates

def picture(mb: float) -> dict:
    return {"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": "Look"},
        {"type": "input_image", "image_url": "data:image/png;base64," + "A" * int(mb * 1e6)}]}


def test_a_picture_is_not_counted_as_text():
    from hcb_community.models.wires import IMAGE_TOKENS, weigh
    data = "A" * 2_000_000
    for v in ([picture(2)], [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}}]}],
              [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}]}]):
        assert IMAGE_TOKENS < weigh(v) < IMAGE_TOKENS + 100
    assert weigh([user("word " * 4000)]) > 4500


@pytest.mark.parametrize("kind,cls", [("custom", FakeChat), ("anthropic", FakeMessages), ("openai", FakeResponses)])
def test_a_robot_stopped_with_pictures_does_not_use_up_the_day(world, page, kind, cls):  # noqa: F811
    fake, mid = add(world, kind, cls, {}, lambda n, r: [("text", "I see"), ("wait", 30)] if n == 0 else [("text", "ok")],
                    prices=PRICES)
    page("PATCH", f"/providers/{mid.split('/')[1]}", {"daily_usd_limit": 1})
    with pytest.raises(httpx.TimeoutException):
        httpx.post(f"{world.url}/responses", json=request(mid, [picture(2), picture(2)]), timeout=3, trust_env=False,
                   headers={"Authorization": f"Bearer {world.bearer()}", "X-HCB-Source": "test"})
    deadline = time.monotonic() + 10
    while not world.ledger() and time.monotonic() < deadline:
        time.sleep(0.1)
    row = world.ledger()[0]
    assert row["outcome"] == "stopped" and row["estimated"] and 0 < row["usd"] < 0.05, row
    assert turn(world, mid, [user("Go")])[-1][0] == "response.completed"


def test_an_estimate_takes_the_cache_into_account(world):  # noqa: F811
    """A long history is read from the cache at a twentieth of the price: a stopped call is priced as the one before."""
    _, mid = add(world, "custom", FakeChat, {}, lambda n, r: [("text", "x")] + ([("break",)] if n else []), prices=PRICES)
    turn(world, mid, [user("Go")])                                   # (600 of 1000 came from the cache)
    turn(world, mid, [user("word " * 4000)])
    row = world.ledger()[1]
    assert row["outcome"] == "failed" and row["input"] > 4500 and row["cached"] == int(row["input"] * 0.6)


def test_claudes_first_count_is_kept_when_the_robot_is_stopped(world):  # noqa: F811
    class Counts(FakeMessages):
        async def stream(self, b, steps):
            yield 'event: message_start\ndata: {"type": "message_start", "message": {"usage": {"input_tokens": 100, ' \
                  '"cache_creation_input_tokens": 300, "cache_read_input_tokens": 600, "output_tokens": 1}}}\n\n'
            yield 'event: content_block_start\ndata: {"type": "content_block_start", "index": 0, "content_block": ' \
                  '{"type": "text", "text": ""}}\n\n'
            yield 'event: content_block_delta\ndata: {"type": "content_block_delta", "index": 0, "delta": {"type": ' \
                  '"text_delta", "text": "' + "word " * 40 + '"}}\n\n'
    _, mid = add(world, "anthropic", Counts, {}, prices=PRICES)
    turn(world, mid, [user("Go")])
    row = world.ledger()[0]
    assert (row["input"], row["cached"], row["cache_write"], row["estimated"]) == (1000, 600, 300, 1)
    assert row["output"] == 1 + 50


# ---- the ledger's bad days

def spent(usd=1.0, business=""):
    from hcb_community.models import ledger
    ledger.record("anthropic", "claude-test-1", ledger.Usage(input=1), usd, "ok", business)


@pytest.mark.parametrize("damage", ["zeros", "text", "deleted"])
def test_a_damaged_or_deleted_ledger_stops_nobody(world, page, damage):  # noqa: F811
    from hcb_community import shared
    from hcb_community.models import ledger
    _, mid = add(world, "anthropic", FakeMessages, {}, prices=PRICES)
    page("PATCH", "/providers/anthropic", {"daily_usd_limit": 5})
    spent()
    f = shared.base() / ledger.FILE
    for tail in ("-wal", "-shm"):
        f.with_name(f.name + tail).unlink(missing_ok=True)
    if damage == "deleted":
        f.unlink()
    else:
        f.write_bytes(b"\0" * 8192 if damage == "zeros" else b"not a database at all" * 100)
    got = page("GET")
    assert got["spend"] == {"today_usd": 0, "week_usd": 0, "by_business": {}} and got["providers"][0]["spend"]["today_usd"] == 0
    turn(world, mid, [user("Go")])
    assert len(world.ledger()) == 1 and page("GET")["spend"]["today_usd"] > 0
    assert f.with_name(f.name + ".damaged").exists() == (damage != "deleted")
    f.with_name(f.name + ".damaged").unlink(missing_ok=True)


def test_a_ledger_that_cannot_be_read_now(world, page, monkeypatch):  # noqa: F811
    """A busy file or a full disk is not a damaged file: it stays, a limit is not passed over, the page still opens."""
    from hcb_community import shared
    from hcb_community.models import ledger
    _, mid = add(world, "anthropic", FakeMessages, {}, prices=PRICES)
    page("PATCH", "/providers/anthropic", {"daily_usd_limit": 5})
    spent()

    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(ledger, "_db", locked)
    r = world.post("responses", request(mid, [user("Go")]))
    assert r.status_code == 503 and "cannot be read right now" in r.json()["error"]["message"]
    assert page("GET")["spend"] == {"today_usd": 0, "week_usd": 0, "by_business": {}}
    monkeypatch.undo()
    assert not (shared.base() / (ledger.FILE + ".damaged")).exists() and len(world.ledger()) == 1


def test_a_ledger_from_before_the_businesses(world):  # noqa: F811
    from hcb_community import shared
    from hcb_community.models import ledger
    con = sqlite3.connect(shared.base() / ledger.FILE)
    con.execute("CREATE TABLE calls (ts REAL NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, input INTEGER NOT NULL, "
                "cached INTEGER NOT NULL, cache_write INTEGER NOT NULL, output INTEGER NOT NULL, reasoning INTEGER NOT NULL, "
                "usd REAL NOT NULL, estimated INTEGER NOT NULL, outcome TEXT NOT NULL)")
    con.execute("INSERT INTO calls VALUES (?, 'anthropic', 'm', 1, 0, 0, 1, 0, 0.5, 0, 'ok')", (time.time(),))
    con.commit()
    con.close()
    spent(1.0, "biz1")
    assert ledger.spend() == {"today_usd": 1.5, "week_usd": 1.5, "by_business": {"biz1": {"today_usd": 1.0, "total_usd": 1.0}}}


def test_the_spend_of_each_business(world, page):  # noqa: F811
    _, mid = add(world, "custom", FakeChat, {}, prices=PRICES)
    for b in ("biz1", "biz1", "biz2", None):
        r = world.post("responses", request(mid, [user("Go")]), headers={"X-HCB-Business": b} if b else {})
        assert r.status_code == 200
    one = (400 * 4 + 600 * 0.2 + 50 * 20) / 1e6
    got = page("GET")["spend"]
    assert got["by_business"] == {"biz1": {"today_usd": pytest.approx(2 * one), "total_usd": pytest.approx(2 * one)},
                                  "biz2": {"today_usd": pytest.approx(one), "total_usd": pytest.approx(one)}}
    assert got["today_usd"] == pytest.approx(4 * one)


def test_a_call_that_ends_while_another_asks_for_room(world, monkeypatch):  # noqa: F811
    from hcb_community.models import ledger
    assert ledger.hold("p", 1.0, 1.2)
    real, others = ledger.today, []

    def ends():
        ledger.record("p", "m", ledger.Usage(input=1), 1.5, "ok")
        ledger.release("p", 1.2)

    def slow():
        sums = real()
        others.append(threading.Thread(target=ends))
        others[0].start()
        time.sleep(0.3)
        return sums
    monkeypatch.setattr(ledger, "today", slow)
    assert not ledger.hold("p", 1.0, 0.1)                            # (what the first held, or what it cost)
    others[0].join()
    monkeypatch.undo()
    assert not ledger.hold("p", 1.0, 0.1)


def test_a_new_provider_does_not_start_with_an_old_ones_spend(world):  # noqa: F811
    from hcb_community.models import ledger, registry
    p = registry.add_provider("anthropic", "", None, "own-FAKE-KEY-FOR-TESTS-0002")
    spent(4.0)
    registry.remove_provider(p["id"])
    again = registry.add_provider("anthropic", "", None, "own-FAKE-KEY-FOR-TESTS-0002")
    assert again["id"] != p["id"] and ledger.today().get(again["id"], 0) == 0
