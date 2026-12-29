"""“Prepare the cart”: the words on a portfolio's card promise a browser only where one is used (cart_words.py)."""
import json
import re
import time

import pytest

from bizbuilder import businesses, db, placing, portfolio, sizing
from fastapi import HTTPException
from hcb_community import cart_words, seams

OURS = ("sizing.cart_view", "sizing.next_step", "sizing.after_change", "sizing.op_size_cart", "sizing._browser_cart_text",
        "placing.browser_action", "placing.block", "orchestrator.queue_subtask")
PROMISE = re.compile(r"Prepare the cart in the browser|cart in this business's browser|opens (?:\S+|the market) in this business's")


@pytest.fixture
def adjusted(monkeypatch):
    db.init()
    for name in OURS:
        s = next(s for s in seams.SEAMS if s.where == name)
        assert s.problem() is None
        owner, attr = s.find()
        monkeypatch.setattr(owner, attr, s.make(getattr(owner, attr)))


def ready(market):
    """A portfolio to place: on a market where a person orders on the website, or on one whose robot builds carts."""
    b = businesses.create(market, name=f"Cart words {market}")
    db.update_business(b["id"], started=1, status="running", stage="monitor")
    lines = [{"key": f"{b['id'][-6:]}-{i}", "title": f"Lens {i}", "qty": 1, "unit_cost": 5.0, "unit_value": 9.0,
              "url": f"https://shop.example.com/item/{i}"} for i in range(2)]
    now = time.time()
    return db.business(b["id"]), db.insert("trades", {
        "business_id": b["id"], "status": "proposed", "title": "Two lenses", "lines": json.dumps(lines), "capital": 10.0,
        "expected_profit": 8.0, "created_at": now, "updated_at": now, "meta": "{}"})


def words(tid):
    v = portfolio.view(portfolio._row(tid))
    return v, json.dumps([v["size"], v["place"], v["next_step"]], ensure_ascii=False)


def test_a_card_from_the_button_to_the_robot_at_work(adjusted):
    b, tid = ready("amazon-wholesale")
    v, text = words(tid)
    button = v["place"]["browser"]
    assert button["label"] == "Prepare the cart" and button["body"] == {"how": "browser"} and not PROMISE.search(text)
    assert "in the cart at shop.example.com — through the market's API if it has one, else in this business's browser" in button["confirm"]
    assert button["tip"].startswith("A robot puts exactly these lines in the market's cart — through the market's API if it has one")
    said = portfolio._op_size_cart(b, portfolio._row(tid), {"how": "browser"}, "member")["said"]
    assert said.startswith("A robot is preparing the market's cart — if it works on the market's website, watch it in the Browser tab;")
    run = db.q1("SELECT title, prompt FROM runs WHERE business_id=? AND role=?", (b["id"], f"cart_resize:{tid}"))
    assert run["title"] == f"Prepare the cart of portfolio #{tid}"
    assert "“Prepare the cart” again" in " ".join(run["prompt"].split()) and "--in-browser" in run["prompt"]
    v, text = words(tid)
    assert v["size"]["cart"]["label"] == "A robot is preparing the market's cart" and not PROMISE.search(text)


def test_beside_the_other_button_the_name_stays(adjusted, monkeypatch):
    monkeypatch.setattr(sizing, "builds_carts", lambda b, **kw: True)
    _b, tid = ready("amazon-wholesale")
    monkeypatch.setattr(sizing, "market_execution", lambda b: {"kind": "cart"})
    v, _text = words(tid)
    assert v["place"]["browser"]["label"] == cart_words.OLD and v["place"]["build"]["label"] == sizing.BUILD_LABEL


def test_the_apps_fixed_texts_are_known():
    if cart_words._fixed():
        pytest.skip("the app has the fix: cart_words.py, its seams and this file can go")
    said = {
        sizing.BROWSER_TIP: "A robot puts exactly these lines in the market's cart — through the market's API if it has one",
        sizing.BROWSER_ASKED: "You asked: a robot prepares it as soon as no other robot uses this business's browser — you pay",
        placing.WORDS["kinds"]["website"]: "You place the order on the market's website — or a robot prepares the cart for you",
        placing.WORDS["kinds"]["browser"]: "A robot prepares this market's cart — you pay it in the robot's browser or at its checkout",
    }
    for old, new in said.items():
        assert cart_words.say(old, False).startswith(new)
        assert not PROMISE.search(cart_words.say(old, False))


def test_the_button_has_two_names():
    acts = {"actions": [{"label": cart_words.OLD, "body": {"how": "browser"}, "danger": False}], "n": 3, "none": None}
    assert cart_words.say(acts, True) == acts
    assert cart_words.say(acts, False)["actions"][0] == {"label": "Prepare the cart", "body": {"how": "browser"}, "danger": False}
    assert cart_words.say(f"press “{cart_words.OLD}” again", False) == "press “Prepare the cart” again"


def test_other_words_stay():
    for text in ("Pay it in the robot's browser (“Pay in the robot's browser”).", "A robot is building the market's cart now.",
                 "The cart a robot prepared in this business's browser holds your size: pay it there"):
        assert cart_words.say(text, False) == text


def test_an_app_with_the_fix_is_left_alone(monkeypatch):
    monkeypatch.setattr(sizing, "prepare_label", lambda builds: "", raising=False)
    for make in (cart_words.cart_view, cart_words.op_size_cart, cart_words.task, cart_words.queue_subtask):
        assert make(len) is len


def test_a_refusal_names_the_button_too(monkeypatch):
    if cart_words._fixed():
        pytest.skip("the app has the fix")
    monkeypatch.setattr(sizing, "builds_carts", lambda b: False)

    def refuse(b, t, body, who):
        raise HTTPException(409, f"no cart link — or “{cart_words.OLD}”.")
    with pytest.raises(HTTPException) as e:
        cart_words.op_size_cart(refuse)({}, {}, {}, "member")
    assert e.value.status_code == 409 and e.value.detail == "no cart link — or “Prepare the cart”."


@pytest.mark.parametrize("builds", [True, False])
def test_the_robot_names_the_button_as_the_member_sees_it(monkeypatch, builds):
    if cart_words._fixed():
        pytest.skip("the app has the fix")
    monkeypatch.setattr(sizing, "builds_carts", lambda b: builds)
    task = "prepared in this business's browser: … then press “Prepare the cart in\n   the browser” again"
    out = cart_words.task(lambda b, t, **kw: task)({}, {})
    assert out == (task if builds else "prepared in this business's browser: … then press “Prepare the cart” again")
