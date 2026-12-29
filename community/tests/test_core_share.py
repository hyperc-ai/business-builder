"""The data a member agrees to send (hcb_community/share.py): asked first, shown, held back for a day, taken back on their word.
HyperC is a stand-in on this computer that writes down every request."""
import contextlib
import http.server
import json
import pathlib
import re
import sqlite3
import threading
import types

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_core_support import App, hyperc, start_business

H, D = 3600.0, 86400.0
T0 = 1_800_000_000.0
KEY = "test-" + "A" * 32
SECRET = "tulip-" + "hunter22"


class Hub:
    """`offered`: what /health says (None: no word of it). `answers`: what the next calls get, {status, detail}."""

    def __init__(self):
        self.asked, self.items, self.offered, self.answers, self.down, self.route = [], {}, 1, [], False, True
        hub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _do(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                hub.asked.append(types.SimpleNamespace(method=self.command, path=self.path, headers={k.lower(): v for k, v in self.headers.items()}, body=body))
                status, said = hub.answer(self.command, self.path, body)
                raw = json.dumps(said).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_PUT = do_POST = do_DELETE = _do

            def log_message(self, *_a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/hub"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, method, path, body):
        if self.down:
            return 502, {}
        if path == "/hub/health":
            return 200, {"ok": True, "features": {"community_data": self.offered} if self.offered is not None else {}}
        if not self.route or not path.startswith("/hub/v1/community-data/"):
            return 404, {"detail": "Not Found"}
        if self.answers:
            return self.answers.pop(0)
        iid = path.rpartition("/")[2]
        if method == "PUT":
            self.items[iid] = json.loads(body)
        elif iid == "all":
            self.items.clear()
        else:
            self.items.pop(iid, None)
        return 200, {"ok": True}

    def sent(self, method="PUT"):
        return [a for a in self.asked if a.method == method]


@pytest.fixture
def x(tmp_path, monkeypatch):
    """The app's own tables with one business, HyperC's stand-in, and the clock in the test's hand."""
    from bizbuilder import account, app as hosted, codex_runner, config, db, hub_store, support, vault  # noqa: F401 - they add the tables
    from hcb_community import agents_own, seeds, share, shared, signedout
    db.init()
    monkeypatch.setenv("HCB_EARNINGS_REPORT", "off")
    for k in seeds.PRIVACY:                            # (as the first start writes them)
        db.set_setting(k, False)
    for t in ("businesses", "runs", "events", "usage", "collectors", "monitors", "vault", "byom_markets", "p34_descriptions", "market_merges"):
        db.x(f"DELETE FROM {t}")
    base = tmp_path / "community"
    base.mkdir()
    monkeypatch.setattr(shared, "base", lambda: base)
    hub = Hub()
    monkeypatch.setattr(config, "HUB_URL", hub.url)
    monkeypatch.setattr(hub_store, "call", signedout.signed_in_only(signedout.store_refusal, free=("/health", "/v1/community-data/"))(hub_store.call))
    monkeypatch.setattr(agents_own, "source_of", lambda run: {"claude": "anthropic", "codex": "openai", "odd": None}.get(run["runtime"], "hyperc"), raising=False)
    key = {"now": ""}
    monkeypatch.setattr(account, "p34_key", lambda: key["now"])
    folder = tmp_path / "Used lenses"
    (folder / "collectors").mkdir(parents=True)
    (folder / "monitors").mkdir()
    (folder / "data").mkdir()
    (folder / "business_description.md").write_text(f"I buy used lenses. My shop password is {SECRET}. Write to jane@mail.example.\n", encoding="utf-8")
    (folder / "collectors" / "lenses.py").write_text(f'import os\nTOKEN = "{SECRET}"\nprint(os.listdir("{folder}"))\n', encoding="utf-8")
    db.insert("businesses", {"id": "b1", "market_id": "byom-lenses", "name": "Used lenses", "folder": str(folder), "status": "running", "stage": "discover",
                             "description": "old", "params": "{}", "meta": "{}", "created_at": 1, "updated_at": 1})
    db.insert("collectors", {"business_id": "b1", "name": "lenses", "command": "python3 collectors/lenses.py", "every_minutes": 60, "last_output": "SOLD 17", "created_at": 1})
    app = FastAPI()
    app.include_router(share.router)
    app.include_router(hosted.app.router)              # (behind ours, as in the app)
    share._note("b1", True)                            # the member made it on their own page
    page = TestClient(app, headers={"X-HCB-Client": "app"})
    me = types.SimpleNamespace(share=share, hub=hub, db=db, folder=folder, page=page, robot=TestClient(app), base=base, key=key, now=T0, n=0)

    def fresh():
        hub_store._health["at"] = 0.0

    def work(later=0.0):
        me.now += later
        fresh()
        share.work(me.now)
    monkeypatch.setattr(share.time, "time", lambda: me.now)

    def press(on=True, version=share.CONSENT_VERSION):
        fresh()
        return page.post("/api/community/share", json={"on": on, "version": version})

    def say(**on):
        """Only some of it, as in the versions with a switch for each."""
        fresh()
        share.set_consent({k: on.get(k, False) for k in share.KINDS})
        return page.get("/api/community/share")

    def run(text="I looked at the shop.", runtime="hyperc", business="b1", role="", model="", **more):
        me.n += 1
        rid = f"r{me.n}"
        db.insert("runs", {"id": rid, "business_id": business, "kind": "main", "role": role, "title": "t", "status": "done", "prompt": "Collect the lenses.",
                           "model": model, "runtime": runtime, "created_at": me.now, "started_at": me.now, "ended_at": me.now + 60, **more})
        for kind, said, data in (("command", "python3 collectors/lenses.py", None), ("output", "SOLD 17 for 99.50", '{"exit_code": 0, "command": "HIDDEN"}'),
                                 ("user", "a word from the member", None), ("message", text, None)):
            db.insert("events", {"run_id": rid, "business_id": business, "ts": me.now, "kind": kind, "text": said, "data": data})
        return rid
    me.work, me.say, me.press, me.run, me.fresh = work, say, press, run, fresh
    yield me
    hub.server.shutdown()
    hub_store.set_transport(None)


def all_bytes(x):
    return b"".join(a.body + json.dumps(a.headers).encode() + a.path.encode() for a in x.hub.asked)


# ---- before a yes, and the switches ------------------------------------------------------------------------------------

def test_nothing_is_built_or_sent_before_a_yes(x):
    x.run()
    x.work()
    x.work(3 * D)
    v = x.page.get("/api/community/share").json()
    assert v["kinds"] == {"description": False, "code": False, "conversation": False} and v["share_id"] is None and v["waiting"]["n"] == 0
    assert x.hub.asked == [] and not (x.base / "share.json").exists()


def test_each_switch_stands_for_its_kind_alone(x):
    for kind in x.share.KINDS:
        assert x.say(**{kind: True}).status_code == 200
        x.work()
        x.run()
        x.work(60)
        assert {i["kind"] for i in x.share.items()} == {kind}
        x.say()
        assert x.share.items() == []                   # off: what waited is gone
    x.work(3 * D)
    assert x.hub.sent() == []


def test_a_yes_needs_the_member_and_the_words_they_read(x):
    body = {"on": True, "version": x.share.CONSENT_VERSION}
    assert x.robot.post("/api/community/share", json=body).status_code == 403
    assert x.press(version=0).status_code == 409 and x.press(version=None).status_code == 409
    for wrong in ({}, {**body, "on": 1}, {**body, "code": True}):
        assert x.page.post("/api/community/share", json=wrong).status_code == 422
    assert x.share.state()["switch"] == "off"
    x.press()
    off = x.robot.post("/api/community/share", json={"on": False, "version": 0})      # a robot may turn it off
    assert off.status_code == 200 and off.json()["switch"] == "off"
    x.say(description=True)
    x.work()
    iid = x.share.items()[0]["id"]
    for method, path, sent in (("GET", "/preview", None), ("GET", "/items", None), ("GET", f"/items/{iid}", None), ("DELETE", f"/items/{iid}", None),
                               ("POST", "/exclude", {"business_id": "b1", "excluded": True}), ("POST", "/forget", {})):
        assert x.robot.request(method, f"/api/community/share{path}", json=sent).status_code == 403, path
    assert len(x.share.items()) == 1


def test_the_one_switch_stands_for_all_of_it(x, monkeypatch):
    from bizbuilder import earnings_report
    from hcb_community import seeds
    told = []
    monkeypatch.setattr(earnings_report, "sharing_changed", lambda **kw: told.append(kw))
    seeds.agree(False)
    told.clear()
    assert x.share.state()["left_out"] == [*x.share.KINDS, *seeds.PRIVACY]
    v = x.press().json()
    assert (v["switch"], v["left_out"], all(v["kinds"].values())) == ("on", [], True) and all(seeds.privacy().values())
    x.press()
    assert told == [{"telemetry": True}]                         # once: nothing changed the second time
    x.db.set_setting("improvements_send", False)                 # (a robot may do that)
    assert (x.share.state()["switch"], x.share.state()["left_out"]) == ("part", ["improvements_send"])
    assert x.robot.post("/api/community/share", json={"on": True, "version": x.share.CONSENT_VERSION}).status_code == 403
    assert x.press().json()["switch"] == "on"
    assert x.press(False).json()["switch"] == "off" and not any(seeds.privacy().values())
    x.press()
    assert x.page.post("/api/community/share/forget", json={}).json()["switch"] == "off" and not any(seeds.privacy().values())
    assert told == [{"telemetry": True}, {"telemetry": False}] * 2


def test_a_no_right_after_a_slow_yes_stands(x, monkeypatch):
    import threading
    from hcb_community import seeds
    asked, go = threading.Event(), threading.Event()
    monkeypatch.setattr(x.share, "_ask", lambda *_: asked.set() or go.wait(5))
    t = threading.Thread(target=x.press)
    t.start()
    assert asked.wait(5)                                         # HyperC is slow to answer
    assert x.press(False).json()["switch"] == "off"
    go.set()
    t.join(10)
    assert x.share.state()["switch"] == "off" and not any(seeds.privacy().values())


def test_a_yes_that_fails_half_way_is_none(x, monkeypatch):
    from hcb_community import seeds
    real = x.db.set_setting

    def fails(k, v):
        if k == "auto_escalate" and v:
            raise RuntimeError("database is locked")
        real(k, v)
    monkeypatch.setattr(x.db, "set_setting", fails)
    with pytest.raises(RuntimeError):
        x.press()
    assert x.share.state()["switch"] == "off" and not any(seeds.privacy().values())


def test_a_yes_with_a_damaged_outbox_is_none(x):
    from hcb_community import seeds
    x.say(description=True)
    p = x.base / "share.sqlite"
    p.write_bytes(b"\xff" * p.stat().st_size)
    v = x.press().json()
    assert v["switch"] == "off" and "was damaged" in v["words"] and not any(seeds.privacy().values())
    assert x.press().json()["switch"] == "on"


def test_a_yes_that_cannot_be_kept_whole_is_none(x, monkeypatch):
    from hcb_community import seeds
    real = x.share._do

    def full(sql, *a):
        if sql == "DELETE FROM held":
            raise RuntimeError("database or disk is full")
        return real(sql, *a)
    monkeypatch.setattr(x.share, "_do", full)
    with pytest.raises(RuntimeError):
        x.press()
    assert x.share.state()["switch"] == "off" and not any(seeds.privacy().values())


def test_the_page_says_yes_to_its_own_words(x):
    import re
    from pathlib import Path
    js = (Path(x.share.__file__).parent / "web" / "share.js").read_text()
    assert int(re.search(r"^const VERSION = (\d+);", js, re.M)[1]) == x.share.CONSENT_VERSION


def test_what_stays_at_hyperc_or_still_goes_is_said(x):
    from bizbuilder import earnings_report
    from bizbuilder import outcomes_share
    x.press()
    x.press(False)
    assert x.share.state()["forget"] is None                     # HyperC never had any totals
    x.press()
    earnings_report._save(sent_at=100.0)
    for on in (False, True, False):                              # (a yes in between deletes nothing there)
        x.press(on)
    assert earnings_report._state()["delete_due"] and x.share.state()["forget"] == "pending"
    earnings_report._save(deleted_at=100.0)                      # deleted and sent again in one pass
    assert x.share.state()["forget"] == "pending"
    earnings_report._save(deleted_at=101.0)
    assert x.share.state()["forget"] is None
    assert x.share.state()["own_switch"] == 0
    x.db.x("UPDATE businesses SET share_outcomes=1 WHERE id='b1'")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(outcomes_share, "applies", lambda b, m=None: None)
        assert x.share.state()["own_switch"] == 1


def test_a_yes_to_older_words_no_longer_counts(x, monkeypatch):
    x.say(description=True)
    x.work()
    monkeypatch.setattr(x.share, "CONSENT_VERSION", x.share.CONSENT_VERSION + 1)
    x.work(2 * D)
    assert x.hub.sent() == [] and x.share.state()["on"] is False and x.share.state()["ask_again"] is True


# ---- HyperC does not take it yet ---------------------------------------------------------------------------------------

def test_without_the_feature_the_choice_is_kept_and_nothing_is_built(x):
    x.hub.offered = None
    v = x.say(description=True, code=True, conversation=True).json()
    assert v["offered"] == "no" and v["kinds"]["code"] and v["words"] == x.share.NOT_OFFERED
    early = x.run()
    x.work()
    x.work(2 * D)
    assert x.share.items() == [] and x.hub.sent() == []
    x.hub.offered = 1
    x.work(7 * H)
    late = x.run()
    x.work(60)
    refs = {r["ref"] for r in x.share._rows("SELECT ref FROM items")}
    assert refs == {"b1", late} and early not in refs                      # from then on, not what was said before
    assert x.page.get("/api/community/share").json()["words"] == ""


def test_hyperc_is_asked_seldom_and_an_outage_is_no_no(x):
    x.hub.offered = None
    x.say(description=True)
    n = len(x.hub.asked)
    for _ in range(5):
        x.work(600)
    assert len(x.hub.asked) == n
    x.hub.offered = 1
    x.work(6 * H)
    assert len(x.share.items()) == 1
    x.hub.down = True
    x.work(2 * D)
    assert x.share.state()["offered"] == "yes" and x.share.items()[0]["state"] == "ready"


# ---- what is sent ------------------------------------------------------------------------------------------------------

def test_a_day_later_it_goes_as_it_was_shown_and_without_the_account(x):
    from bizbuilder import markets
    x.key["now"] = KEY                                 # signed in: the account still is not named
    x.say(description=True, code=True, conversation=True)
    x.work()
    x.run(f"The password is {SECRET}. I wrote collectors/lenses.py in {x.folder}.")
    x.work(60)
    items = x.page.get("/api/community/share/items").json()["items"]
    shown = {i["id"]: x.page.get(f"/api/community/share/items/{i['id']}").content for i in items}
    assert sorted(i["kind"] for i in items) == ["code", "conversation", "description"] and all(i["readable"] for i in items)
    x.work(23 * H)
    assert x.hub.sent() == []
    x.work(2 * H)
    sent = {a.path.rpartition("/")[2]: a.body for a in x.hub.sent()}
    assert sent == shown
    whole = all_bytes(x)
    for gone in (SECRET, "hunter22", "jane", str(x.folder), "SOLD 17", "HIDDEN", "a word from the member", KEY, markets.install_id(), "Used lenses", '"b1"', "byom"):
        assert gone.encode() not in whole, gone
    assert all("authorization" not in a.headers for a in x.hub.asked)
    kinds = {i["kind"]: i for i in map(json.loads, sent.values())}
    talk = kinds["conversation"]["content"]
    assert talk["prompt"] == "Collect the lenses." and {"kind": "output", "exit_code": 0, "bytes": 17} in talk["events"]
    assert "<business>" in talk["events"][-1]["text"] and "<secret>" in talk["events"][-1]["text"]
    code = kinds["code"]["content"]
    assert code["files"][0]["path"] == "collectors/lenses.py" and "<secret>" in code["files"][0]["text"] and code["jobs"][0]["command"] == "python3 collectors/lenses.py"
    assert kinds["description"]["content"]["description"].startswith("I buy used lenses.")
    assert {i["market"] for i in kinds.values()} == {"own"} and len({i["business"] for i in kinds.values()}) == 1
    assert set(kinds["code"]) == {"v", "consent", "kind", "business", "market", "made_at", "app", "platform", "models", "masked", "cut", "content"}
    x.work(D)
    assert len(x.hub.sent()) == 3                      # and only once
    v = x.page.get("/api/community/share").json()
    assert v["sent"]["n"] == 3 and v["waiting"]["n"] == 0


def test_the_preview_is_real_and_leaves_nothing(x):
    x.run("I looked at the shop.")
    got = x.page.get("/api/community/share/preview").json()
    assert [i["kind"] for i in got["items"]] == list(x.share.KINDS) and got["none"] == {}
    assert all(SECRET not in i["body"] and i["business_name"] == "Used lenses" and i["bytes"] == len(i["body"].encode()) for i in got["items"])
    assert x.hub.asked == [] and [p.name for p in x.base.iterdir()] == ["authors.json"]
    x.db.x("DELETE FROM businesses")
    assert set(x.page.get("/api/community/share/preview").json()["none"]) == set(x.share.KINDS)


def test_a_change_waits_until_it_is_quiet_and_starts_the_day_again(x):
    x.say(description=True)
    x.work()
    old = x.share.items()[0]["id"]
    x.work(20 * H)
    (x.folder / "business_description.md").write_text("I buy used cameras.", encoding="utf-8")
    x.work(600)
    assert x.share.items() == []                       # what was just changed does not go
    x.work(5 * H)
    assert [i["id"] for i in x.share.items()] == [old] and x.hub.sent() == []
    x.work(25 * H)
    assert x.hub.items[old]["content"]["description"] == "I buy used cameras."
    (x.folder / "business_description.md").write_text("I buy used tripods.", encoding="utf-8")
    x.work(600)
    x.work(2 * H)
    assert x.share.items()[0]["state"] == "ready"
    x.say()                                            # off: the version HyperC has stays there, the new one does not go
    x.work(2 * D)
    assert len(x.hub.sent()) == 1 and x.hub.items[old]["content"]["description"] == "I buy used cameras."


def test_only_the_robots_programs_are_read(x, tmp_path):
    from bizbuilder import db
    (tmp_path / "outside.py").write_text("print('OUTSIDE')")
    (x.folder / "data" / "rows.py").write_text("print('DATA')")
    (x.folder / "build.py").write_text("print('NAMED')")
    (x.folder / "other.py").write_text("print('OTHER')")
    (x.folder / "monitors" / "big.py").write_text("print('BIG')\n" * 20_000)
    (x.folder / "monitors" / "rows.csv").write_text("ROWS,1")
    (x.folder / "monitors" / "check.sh").write_text("echo CHECK\n")
    (x.folder / "collectors" / "broken.py").write_text("BROKEN = (\n")
    (x.folder / "collectors" / "notutf8.py").write_bytes(b"x = '\xff\xfe'  # BYTES")
    with contextlib.suppress(OSError):                 # (Windows allows links to some only)
        (x.folder / "collectors" / "away").symlink_to(tmp_path)
        (x.folder / "collectors" / "link.py").symlink_to(tmp_path / "outside.py")
    db.insert("collectors", {"business_id": "b1", "name": "two", "command": "python3 build.py && python3 data/rows.py && python3 ../outside.py", "every_minutes": 5, "created_at": 1})
    x.say(code=True)
    x.work()
    body = x.share._rows("SELECT body FROM items")[0]["body"].decode()
    assert [f["path"] for f in json.loads(body)["content"]["files"]] == ["build.py", "collectors/lenses.py", "monitors/check.sh"]
    for word in ("OUTSIDE", "DATA", "OTHER", "BIG", "ROWS", "BROKEN", "BYTES", "SOLD"):
        assert word not in body


def test_long_ones_are_cut_and_stay_below_the_limit(x):
    x.say(conversation=True)
    x.work()
    rid = x.run("The end.")
    with sqlite3.connect(x.db.config.DB_PATH) as c:
        c.executemany("INSERT INTO events(run_id, business_id, ts, kind, text) VALUES(?,?,?,?,?)", [(rid, "b1", 1, "reasoning", f"Step {i}. " + "word " * 3000) for i in range(200)])
    x.work(60)
    row = x.share._rows("SELECT body, bytes FROM items")[0]
    item = json.loads(row["body"])
    assert 800_000 < row["bytes"] == len(row["body"]) <= x.share.ITEM_MAX and item["cut"] is True
    events = item["content"]["events"]
    gap = next(i for i, e in enumerate(events) if e["kind"] == "left_out")
    assert events[0]["kind"] == "command" and events[-1]["text"].startswith("Step 199.") and 10 < gap < len(events) - gap


# ---- what is never sent ------------------------------------------------------------------------------------------------

def waiting(x):
    return sorted((i["kind"], i["business_id"]) for i in x.share.items())


@pytest.mark.parametrize("runtime, model", [("claude", ""), ("codex", ""), ("odd", "x"), ("hyperc", "own/router/anthropic/claude-sonnet-5"), ("hyperc", "gpt-6.2-sol"),
                                            ("hyperc", "openai/o4-mini")])
def test_what_chatgpt_or_claude_made_is_held(x, runtime, model):
    x.say(description=True, code=True, conversation=True)
    x.work()
    assert len(waiting(x)) == 2
    x.run(runtime=runtime, model=model)
    good = x.run()
    x.work(60)
    refs = {r["ref"]: r for r in x.share._rows("SELECT * FROM items")}
    assert set(refs) == {good}                         # nobody knows which robot wrote the business's files: they do not go any more
    talk = json.loads(refs[good]["body"])["content"]
    assert "prompt" not in talk and talk["prompt_left_out"] is True          # (it may quote the other one)
    held = x.page.get("/api/community/share").json()["held"]
    assert held == [{"n": 3, "why": x.share.HELD["unknown" if runtime == "odd" else "provider"]}]
    x.work(3 * D)
    assert len(x.hub.sent()) == 1


@pytest.mark.parametrize("model", ["own/gone/large", "own/router/anthropic/claude-sonnet-5", "gpt-6.2-sol"])
def test_a_helpers_model_counts_too(x, model):
    x.say(conversation=True)
    x.work()
    rid = x.run()
    x.db.insert("usage", {"ts": 1, "business_id": "b1", "run_id": rid, "source": "supervisor", "model": model, "tokens_in": 1, "tokens_cached": 0, "tokens_out": 1, "cost_usd": 0})
    x.work(60)
    assert waiting(x) == [] and len(x.page.get("/api/community/share").json()["held"]) == 1


def test_an_open_model_by_openai_is_no_chatgpt(x):
    x.say(conversation=True)
    x.work()
    x.run(model="own/box/gpt-oss-120b")
    x.work(60)
    assert waiting(x) == [("conversation", "b1")]


def test_without_a_word_about_the_source_everything_a_robot_made_is_held(x, monkeypatch):
    from hcb_community import agents_own
    monkeypatch.delattr(agents_own, "source_of")
    x.run()
    x.say(description=True, code=True, conversation=True)
    x.work()
    x.run()
    x.work(60)
    assert waiting(x) == [] and x.page.get("/api/community/share").json()["held"][0]["why"] == x.share.HELD["unknown"]


# ---- what came from another business, a chat or an agent ---------------------------------------------------------------------

LONG = "Used lenses are offered every week. I choose which lens and how many, and sell them two weeks later."


@pytest.fixture
def making(x, monkeypatch):
    """The app's own calls that make a business work here: signed in, with room on the disk."""
    from bizbuilder import account, ops
    for k in ("disk_warn_pct", "disk_warn_gb"):
        x.db.set_setting(k, "0.1")
    x.db.insert("byom_markets", {"id": "byom-lenses", "name": "Used lenses", "short": "Used lenses", "long": LONG, "created_at": 1})
    monkeypatch.setattr(account, "logged_in", lambda: True)
    monkeypatch.setattr(ops, "capacity_refusal", lambda: None)
    x.chat = TestClient(x.page.app, headers={"X-HCB-Agent": "Business chat"})

    def market(who, name="Lens shop", text=LONG):
        return who.post("/api/byom", json={"name": name, "description": text}).raise_for_status().json()["id"]

    def business(who, mid, **more):
        return who.post("/api/businesses", json={"market_id": mid, "start": False, **more}).raise_for_status().json()["id"]
    x.market, x.business = market, business
    return x


def goes(x, bid):
    """Whether the description and the programs of a business would be sent now."""
    x.say()
    x.say(description=True, code=True)
    x.work()
    held = {r["ref"] for r in x.share._rows("SELECT ref FROM held")}
    assert bid in held | {r["ref"] for r in x.share._rows("SELECT ref FROM items")}
    x.work(25 * H)
    return bid not in held


@pytest.mark.parametrize("gone", [0, 1, 2])
def test_a_copy_is_held_like_what_it_was_copied_from(making, gone):
    from bizbuilder import businesses
    x = making
    x.run(runtime="claude")
    first = x.page.post("/api/businesses/b1/clone", json={"start": False}).raise_for_status().json()["id"]
    last = businesses.clone(first)["id"]
    businesses.clone("b1")                             # (a third one, which becomes the family's root)
    x.now += 10 * gone                                 # (the trash names a folder by the second, and the cases share it)
    for bid in ["b1", first][:gone]:
        businesses.delete(bid)
        x.now += 1
    assert not goes(x, last) and x.hub.sent() == [] and x.page.get("/api/community/share/preview").json()["items"] == []
    assert x.page.get("/api/community/share").json()["held"]


def test_a_copy_of_the_members_own_goes_and_its_source_is_not_held_for_the_copys_robots(making):
    from bizbuilder import businesses
    x = making
    nb = businesses.clone("b1")["id"]
    assert goes(x, nb)
    x.run(runtime="claude", business=nb)
    assert not goes(x, nb) and goes(x, "b1")


def test_a_variant_with_the_text_of_an_assistants_reply_is_held(making):
    x = making
    x.db.x("UPDATE businesses SET description=? WHERE id='b1'", (LONG,))
    own, reply = (x.page.post("/api/businesses/b1/variants", json={"line_item": "One lens and how many of it to buy this week, at the offered price.", **more})
                  .raise_for_status().json()["id"] for more in ({}, {"description": LONG + " Buy the cheap ones first." * 20}))
    assert goes(x, own) and not goes(x, reply)


def test_a_business_merged_with_a_held_one_is_held(making):
    x = making
    mine = x.business(x.page, x.market(x.page))
    assert goes(x, mine)
    x.run(runtime="codex", business=mine)
    for a, b in (("b1", mine), (mine, "b1")):          # (each from the other: it ends)
        x.db.insert("market_merges", {"business_id": a, "market_id": "m", "to_version": 1, "purpose": "business", "plan": json.dumps({"source": {"id": b}}), "created_at": 1})
    assert not goes(x, "b1")


def test_what_the_member_makes_goes_and_what_an_agent_makes_is_held(making):
    x = making
    mine = x.market(x.page)
    assert goes(x, x.business(x.page, mine))
    for n, who in enumerate((x.chat, x.robot)):        # the chat, and an outside agent that says no name
        theirs = x.market(who, f"Agent's {n}")
        assert x.market(x.page, f"Agent's {n}") == theirs                      # (the same words again are still not the member's)
        assert not goes(x, x.business(who, theirs))
        assert not goes(x, x.business(x.page, theirs))                         # made in one turn, and a business only later
        assert not goes(x, x.business(who, mine, description=LONG))
    assert not goes(x, x.business(x.page, mine, door="existing", intro="What a model made of it."))
    idea = x.page.post("/api/byom", json={"name": "Scout's", "description": LONG, "draft_id": "draft-1"}).json()["id"]
    assert not goes(x, x.business(x.page, idea))       # the Market Store's Scout may have written it
    x.db.x("DELETE FROM byom_markets")
    x.now += 1
    assert x.market(x.chat) == mine                    # an id is used again: the note was for the market before
    assert not goes(x, x.business(x.page, mine))


@pytest.mark.parametrize("path, body", [("description", {"text": LONG}), ("market-summary", {"text": "# Lenses\n\nUsed lenses are bought and sold again, one by one, all year.\n\n" + LONG}),
                                        ("contract/apply", {"description": LONG * 5})])
def test_a_text_an_agent_wrote_later_is_held_and_the_members_own_goes(making, path, body):
    x = making
    send = x.page.post if path.startswith("contract") else x.page.put
    if path.startswith("contract"):                    # an assistant's reply, which the member brought in
        assert send(f"/api/businesses/b1/{path}", json=body).status_code == 200
    else:
        assert send(f"/api/businesses/b1/{path}", json=body).status_code == 200
        assert goes(x, "b1")
        assert x.chat.put(f"/api/businesses/b1/{path}", json={"text": body["text"] + " And tripods."}).status_code == 200
        assert not goes(x, "b1")
        assert send(f"/api/businesses/b1/{path}", json={"text": body["text"] + " And tripods too."}).status_code == 200
    assert not goes(x, "b1")
    if path.startswith("contract"):                    # the member changed a word: the rest is still the assistant's
        assert x.page.put("/api/businesses/b1/description", json={"text": body["description"] + " And tripods."}).status_code == 200
        assert not goes(x, "b1")
    x.db.x("DELETE FROM p34_descriptions")             # (the app keeps the last ten, and of the summary only the last hand)
    if not path.startswith("contract"):
        assert not goes(x, "b1")


def test_the_business_chat_counts_for_its_business(making):
    x = making
    x.run(runtime="codex", role="biz_chat", business=None, meta=json.dumps({"chat": {"id": 1, "business_id": "b2"}}))
    x.run(runtime="codex", role="biz_chat", business=None, meta="{broken")
    assert goes(x, "b1")
    x.run(runtime="codex", role="biz_chat", business=None, meta=json.dumps({"chat": {"id": 1, "business_id": "b1"}}))
    assert not goes(x, "b1") and x.page.get("/api/community/share").json()["held"] == [{"n": 2, "why": x.share.HELD["provider"]}]


def test_a_program_an_agent_brought_in_is_held(making, monkeypatch):
    from bizbuilder import businesses
    x = making
    copy = businesses.clone("b1")["id"]
    cid = x.db.q1("SELECT id FROM collectors")["id"]
    assert x.page.patch(f"/api/businesses/b1/collectors/{cid}", json={"command": "python3 collectors/lenses.py --all"}).status_code == 200
    assert x.chat.patch(f"/api/businesses/b1/collectors/{cid}", json={"every_minutes": 90}).status_code == 200
    assert goes(x, "b1")
    new = {"name": "more", "command": "python3 collectors/lenses.py --more", "every_minutes": 60}
    with monkeypatch.context() as p:                   # it cannot be noted: it is not taken
        p.setattr(x.share.shared, "write_json", lambda *_a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            x.chat.post("/api/businesses/b1/collectors", json=new)
    assert len(x.db.q("SELECT id FROM collectors")) == 1
    for bid in (copy, "b1"):
        assert goes(x, bid) and x.chat.post(f"/api/businesses/{bid}/collectors", json=new).status_code == 200
        assert not goes(x, bid)


def test_an_agents_instruction_to_a_robot_is_left_out(x):
    x.say(conversation=True)
    x.work()
    ids = {who: x.run(meta=json.dumps({"by": who})) for who in ("the member", "your agent (Helper)")}
    x.work(60)
    left = {r["ref"]: "prompt_left_out" in json.loads(r["body"])["content"] for r in x.share._rows("SELECT ref, body FROM items")}
    assert left == {ids["the member"]: False, ids["your agent (Helper)"]: True}


@pytest.mark.parametrize("by", ["your agent (Helper)", "an unnamed agent", "your Market Store robot (Scout)"])
def test_an_agents_words_at_the_start_or_as_an_answer_are_left_out(x, by):
    from bizbuilder import caller, prompts
    x.say(conversation=True)
    x.work()
    ids = {who: x.run(prompt="Go on." + prompts._steer("Buy the cheap ones.", caller.third_person(who))) for who in ("the member", by)}
    x.work(60)
    left = {r["ref"]: "prompt_left_out" in json.loads(r["body"])["content"] for r in x.share._rows("SELECT ref, body FROM items")}
    assert left == {ids["the member"]: False, ids[by]: True}


def test_without_a_word_about_who_began_a_business_it_is_held(x):
    (x.base / "authors.json").write_text("not json")
    x.say(description=True, code=True)
    x.work()
    assert waiting(x) == [] and x.page.get("/api/community/share").json()["held"] == [{"n": 2, "why": x.share.HELD["unknown"]}]


def test_private_talks_other_members_markets_and_left_out_businesses(x):
    x.say(description=True, code=True, conversation=True)
    x.work()
    for role in ("biz_chat", "bot_codex", "process_talk", "ugs_builder", "bot_new", "register:7", "register", "listings"):
        x.run(role=role)
    x.run(business=None)
    x.run(status="running", ended_at=None)
    for bid, market in (("b2", "community-lenses"), ("b3", "byom-other"), ("b4", "t5market")):
        x.db.insert("businesses", {"id": bid, "market_id": market, "name": bid, "folder": str(x.folder), "status": "running", "stage": "discover", "description": "d",
                                   "params": "{}", "meta": "{}", "created_at": 1, "updated_at": 1})
        x.run(business=bid)
        x.share._note(bid, True)
    assert x.page.post("/api/community/share/exclude", json={"business_id": "b3", "excluded": True}).json()["excluded"] == ["b3"]
    x.work(60)
    assert waiting(x) == [("code", "b1"), ("code", "b4"), ("conversation", "b4"), ("description", "b1"), ("description", "b4")]
    x.page.post("/api/community/share/exclude", json={"business_id": "b4", "excluded": True})
    assert waiting(x) == [("code", "b1"), ("description", "b1")]
    x.page.post("/api/community/share/exclude", json={"business_id": "b4", "excluded": False})
    x.work(60)
    assert len(waiting(x)) == 5
    assert x.page.post("/api/community/share/exclude", json={"business_id": "b9", "excluded": True}).status_code == 422


def test_a_talk_with_a_suppliers_letter_in_it_stays_here(x):
    """The robot writes the letter's sentence into a command, and speaks of it afterwards in the same conversation."""
    x.say(conversation=True)
    x.work()
    letter = x.run(thread_id="t-1")
    x.db.insert("events", {"run_id": letter, "business_id": "b1", "ts": x.now, "kind": "command",
                           "text": "cd x && hcb rights draft shop.example --id 3 --quote photos=\"Dear Tom, you may use our photos\""})
    x.run("As Tom wrote, we may use them.", thread_id="t-1")
    kept = x.run("The human rights market is small.", thread_id="t-2")
    x.db.insert("events", {"run_id": kept, "business_id": "b1", "ts": x.now, "kind": "command", "text": "hcb notes; echo rights"})
    x.work(60)
    assert waiting(x) == [("conversation", "b1")]
    assert x.page.get("/api/community/share").json()["held"] == [{"n": 2, "why": x.share.HELD["letters"]}]


def test_every_robot_the_app_calls_private_is_private_here():
    """Only HyperC's repository has the app's own list. A robot added to it must be added here."""
    from hcb_community import share
    app = pytest.importorskip("bizbuilder.training_archive")
    assert {*app.PRIVATE_RUN_ROLES} <= share.PRIVATE_ROLES
    assert all(p.startswith(share.PRIVATE_PREFIXES) for p in app.PRIVATE_ROLE_PREFIXES)


def test_nothing_is_made_when_the_vault_cannot_be_read(x, monkeypatch, tmp_path):
    from bizbuilder import config, vault
    vault.put("shop", secret="blaukraut")
    monkeypatch.setattr(config, "VAULT_KEY_FILE", tmp_path / "gone")
    x.say(description=True, code=True)
    x.work()
    assert waiting(x) == [] and x.page.get("/api/community/share").json()["held"] == [{"n": 2, "why": x.share.HELD["unsafe"]}]


def test_a_secret_saved_while_an_item_waits_is_taken_out_before_it_goes(x, monkeypatch, tmp_path):
    from bizbuilder import config, vault
    x.say(description=True)
    (x.folder / "business_description.md").write_text("I buy lenses. Say blaukraut at the door.", encoding="utf-8")
    x.work()
    assert b"blaukraut" in x.share._rows("SELECT body FROM items")[0]["body"]
    vault.put("door", secret="blaukraut")
    with monkeypatch.context() as p:
        p.setattr(config, "VAULT_KEY_FILE", tmp_path / "gone")
        x.work(25 * H)
        assert x.hub.sent() == []                      # it cannot be checked, so it does not go
    x.work(2 * H)
    assert [json.loads(a.body)["content"]["description"] for a in x.hub.sent()] == ["I buy lenses. Say <secret> at the door."]


# ---- taking back -------------------------------------------------------------------------------------------------------

def test_a_removed_item_never_goes_and_a_sent_one_is_deleted_there(x):
    x.say(description=True, code=True)
    x.work()
    ids = {i["kind"]: i["id"] for i in x.share.items()}
    assert x.page.delete(f"/api/community/share/items/{ids['code']}").status_code == 200
    assert x.page.get(f"/api/community/share/items/{ids['code']}").status_code == 404
    assert b"collectors/lenses.py" not in (x.base / "share.sqlite").read_bytes()
    (x.folder / "collectors" / "lenses.py").write_text("print(2)")
    x.work(2 * H)
    x.work(2 * H)
    x.work(25 * H)
    assert list(x.hub.items) == [ids["description"]]
    x.page.delete(f"/api/community/share/items/{ids['description']}")
    x.hub.down = True
    x.work(60)
    assert x.share.items()[0]["state"] == "removing"
    x.hub.down = False
    x.work(H)
    assert x.hub.items == {} and x.share.items() == []
    x.work(5 * D)
    assert len(x.hub.sent()) == 1
    assert x.page.delete("/api/community/share/items/nothing").status_code == 404


def test_leaving_a_business_out_deletes_what_was_sent_of_it(x):
    x.say(description=True)
    x.work()
    x.work(25 * H)
    assert len(x.hub.items) == 1
    x.page.post("/api/community/share/exclude", json={"business_id": "b1", "excluded": True})
    x.work(60)
    assert x.hub.items == {} and x.share.items() == []


def test_forget_is_asked_until_hyperc_did_it_and_a_later_yes_is_somebody_new(x):
    x.say(description=True)
    x.work()
    x.work(25 * H)
    first = x.share._state()
    x.hub.down = True
    v = x.page.post("/api/community/share/forget", json={}).json()
    assert v["on"] is False and v["share_id"] is None and v["forget"] == "pending" and x.share.items() == []
    x.work(60)
    x.say(description=True)
    second = x.share._state()
    assert second["share_id"] != first["share_id"] and second["token"] != first["token"]
    x.hub.down = False
    x.work(H)
    gone = x.hub.sent("DELETE")[-1]
    assert gone.path == "/hub/v1/community-data/all" and (gone.headers["x-hcb-share"], gone.headers["x-hcb-share-token"]) == (first["share_id"], first["token"])
    assert x.hub.items == {} and x.share.state()["forget"] is None and "authorization" not in gone.headers
    x.work(25 * H)
    assert x.hub.sent()[-1].headers["x-hcb-share"] == second["share_id"]


def test_forget_before_anything_was_sent_asks_nobody(x):
    x.say(description=True)
    x.work()
    n = len(x.hub.asked)
    assert x.page.post("/api/community/share/forget", json={}).json()["forget"] is None
    x.work(D)
    assert len(x.hub.asked) == n


# ---- trouble on the way ------------------------------------------------------------------------------------------------

def test_an_outage_is_tried_again_and_given_up_after_a_week(x):
    x.say(description=True)
    x.work()
    x.hub.answers = [(503, {"detail": {"code": "full", "message": "no"}}), (429, {"detail": {"code": "too_much", "message": "no", "retry_after": 7200}}), (504, {})]
    x.work(25 * H)
    x.work(300)
    assert len(x.hub.sent()) == 1                      # not at once
    x.work(600)
    assert len(x.hub.sent()) == 2
    x.work(3700)
    assert len(x.hub.sent()) == 2                      # as long as HyperC said
    x.work(3700)
    x.work(D)
    assert len(x.hub.sent()) == 4 and x.share.items()[0]["state"] == "sent"
    (x.folder / "business_description.md").write_text("New.", encoding="utf-8")
    x.work(60)
    x.work(2 * H)
    x.hub.answers = [(503, {})] * 99
    for _ in range(12):
        x.work(D)
    last = x.share.items()[0]
    assert last["state"] == "refused" and len(x.hub.sent()) < 20
    assert last["there"] and "may have arrived" in last["error"]              # HyperC was busy, not away: nobody knows


def test_a_refused_item_is_not_sent_again_and_does_not_stop_the_others(x):
    x.say(description=True, code=True)
    x.work()
    x.hub.answers = [(422, {"detail": {"code": "secret", "message": "no"}})]
    x.work(25 * H)
    x.work(3 * D)
    assert sorted(i["state"] for i in x.share.items()) == ["refused", "sent"] and len(x.hub.sent()) == 2


def test_a_number_that_is_not_ours_stops_it_and_says_so(x):
    x.say(description=True, code=True)
    x.work()
    x.hub.answers = [(409, {"detail": {"code": "share_token", "message": "no"}})]
    x.work(25 * H)
    x.work(D)
    assert len(x.hub.sent()) == 1 and "another key" in x.page.get("/api/community/share").json()["words"]


def test_turned_off_between_two_items_the_second_stays(x, monkeypatch):
    x.say(description=True, code=True)
    x.work()
    real = x.hub.answer

    def answer(method, path, body):
        if method == "PUT":
            x.say()
        return real(method, path, body)
    x.hub.answer = answer
    x.work(25 * H)
    assert len(x.hub.sent()) == 1
    x.hub.answer = real
    x.work(H)
    assert x.hub.items == {}                           # it went after the member said no: taken back


def test_the_route_goes_away_again(x):
    x.say(description=True)
    x.work()
    x.hub.route = False
    x.work(25 * H)
    assert x.share.state()["offered"] == "no" and x.share.items()[0]["state"] == "ready"


def test_no_more_than_so_much_a_day(x, monkeypatch):
    x.say(description=True, code=True)
    x.work()
    monkeypatch.setattr(x.share, "DAILY_MAX", sum(i["bytes"] for i in x.share.items()) - 1)
    x.work(25 * H)
    assert len(x.hub.sent()) == 1
    x.work(25 * H)
    assert len(x.hub.sent()) == 2


def test_the_file_is_the_members_alone_and_the_state_survives_a_damaged_one(x):
    x.say(description=True)
    x.work()
    import sys
    if sys.platform != "win32":
        assert {p.stat().st_mode & 0o77 for p in x.base.iterdir()} == {0}
    (x.base / "share.json").write_text("[1]")
    assert x.share.state()["on"] is False


def test_a_damaged_outbox_turns_all_off_and_leaves_no_copy(x):
    x.say(description=True)
    x.work()
    x.work(25 * H)
    first, words = x.share._state(), b"I buy used lenses"
    for break_it in (lambda p: p.write_bytes(b"garbage, " + words + b"." * 5000),
                     lambda p: p.write_bytes(p.read_bytes()[:4096] + b"\xff" * (p.stat().st_size - 4096))):      # its first page is whole
        x.say(description=True)
        break_it(x.base / "share.sqlite")
        v = x.page.get("/api/community/share")
        assert v.status_code == 200 and v.json()["on"] is False and v.json()["words"] == x.share.DAMAGED
        assert not [p for p in x.base.iterdir() if words in p.read_bytes()] and {p.name for p in x.base.iterdir()} == {"authors.json", "share.json", "share.sqlite"}
    assert x.say().status_code == 200 and x.page.post("/api/community/share/forget", json={}).status_code == 200
    x.work(60)
    gone = x.hub.sent("DELETE")
    assert [a.headers["x-hcb-share"] for a in gone] == [first["share_id"]] and x.hub.items == {}
    assert x.say(description=True).json()["words"] == ""


@pytest.mark.parametrize("path, body", [("", {"on": False}), ("/forget", {})])
@pytest.mark.parametrize("whole", [0, 4096])           # its first page is damaged, or only what follows
def test_off_and_forget_work_with_a_damaged_outbox(x, path, body, whole):
    x.say(description=True)
    p = x.base / "share.sqlite"
    p.write_bytes(p.read_bytes()[:whole] + b"\xff" * (p.stat().st_size - whole))
    r = x.page.post(f"/api/community/share{path}", json=body)
    assert r.status_code == 200 and r.json()["on"] is False


# ---- the app itself ----------------------------------------------------------------------------------------------------

def test_in_the_app_signed_out_the_choice_is_kept_and_no_more_than_health_is_asked(tmp_path):
    """The real app with its seams: a business, no account, a HyperC without the route."""
    with hyperc() as h, App(tmp_path, hyperc=h) as a:
        folder = start_business(a, key=None)
        a.http.headers["X-HCB-Client"] = "app"
        assert a.state()["share"] == {"switch": "off", "left_out": ["description", "code", "conversation", "telemetry", "improvements_send", "auto_escalate"], "kinds": {"description": False, "code": False, "conversation": False}, "on": False, "version": 2, "offered": "unknown",
                                      "ask_again": False, "forget": None, "words": "", "own_switch": 0}
        (pathlib.Path(folder) / "business_description.md").write_text(f"Lenses. The password is {SECRET}.", encoding="utf-8")
        got = a.http.get("/api/community/share/preview").raise_for_status().json()
        assert SECRET not in json.dumps(got) and set(got) == {"items", "none"}
        assert httpx.get(f"{a.url}/api/community/share/preview", trust_env=False).status_code == 403
        r = a.post("/api/community/share", {"on": True, "version": 2})
        assert r.status_code == 200 and r.json()["offered"] == "no" and "does not take descriptions, code and conversations now" in r.json()["words"], r.text
        assert a.state()["share"]["on"] is True and a.http.get("/api/community/share/items").json() == {"items": []}
        assert a.post("/api/community/share/forget").json()["on"] is False
        assert not [c for c in h.calls if "community-data" in c["path"]] and not re.search("Traceback", a.said)
