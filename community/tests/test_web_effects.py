"""The app's effects draw when something happens, and not for as long as a robot works (web/effects.js)."""
from __future__ import annotations

import pytest

from test_core_support import App
from test_web_support import Tab, a_business, chromium, console, ready

# {how many of ten looks, 200 ms apart, found the canvas being drawn}, and what the effects know of the page
DRAWN = """async () => {
  const d = window.hcbFx.director; let n = 0;
  for (let i = 0; i < 10; i++) { await new Promise(r => setTimeout(r, 200)); n += !!(d.gfx && d.gfx.running); }
  return { n, robots: Object.values(d.world.sb).filter(b => b.work).length, ok: !!(d.gfx && d.gfx.ok), errors: d.errors.length };
}"""
AT_REST = "() => { const d = window.hcbFx && window.hcbFx.director; return !!d && !!d.gfx && d.gfx.ok && !d.gfx.running; }"
THINKS = """() => { const d = window.hcbFx.director, bid = Object.keys(d.world.sb)[0]; let drawn = 0;
  const own = d.gfx.burst; d.gfx.burst = function (...a) { drawn++; return own.apply(this, a); };
  d._cue({ cue: "think", kind: "reasoning", run: "r", bid }, performance.now()); const thinks = drawn;
  d._cue({ cue: "robot.done", run: "r", bid }, performance.now()); delete d.gfx.burst;
  return { thinks, done: drawn - thinks, seen: d.thinkSeen.has(bid), vis: d.vis() }; }"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    with chromium() as browser, console() as h, App(tmp_path_factory.mktemp("effects"), hyperc=h) as a:
        ready(a)
        ids = [a_business(a, n)["id"] for n in ("One", "Two")]

        def works(said):
            for b in said if isinstance(said, list) else said.get("businesses") or []:
                b.update(working=True, status="running", started=1, stage="collect")
                b.setdefault("flags", {}).setdefault("badge", {}).update(mode="stage")
        tab = Tab(browser, a)
        for path in ("/api/bootstrap", "/api/businesses"):
            tab.answers_with(path, works)
        tab.open(f"#/b/{ids[0]}")
        yield tab
        tab.close()


def test_a_robot_at_work_does_not_keep_the_window_drawing(page):
    p = page.page
    p.wait_for_function("() => window.hcbFx.director && Object.values(window.hcbFx.director.world.sb).some(b => b.work)")
    p.evaluate("() => window.hcbFx.director.vis()")                       # (the canvas is made when it is first needed)
    p.wait_for_function(AT_REST)
    got = p.evaluate(DRAWN)
    assert got == {"n": 0, "robots": 2, "ok": True, "errors": 0}


def test_what_happens_is_still_drawn(page):
    p = page.page
    p.wait_for_function(AT_REST)
    assert p.evaluate(THINKS) == {"thinks": 0, "done": 1, "seen": True, "vis": True}
    p.evaluate("() => window.hcbFx.demo()")
    assert p.evaluate("() => window.hcbFx.director.gfx.running")
    p.wait_for_function(AT_REST)


def test_max_keeps_all_of_them(page):
    p = page.page
    p.evaluate("() => { window.hcbFx.settings.intensity = 'max'; }")
    p.wait_for_function("() => window.hcbFx.director.gfx.running && window.hcbFx.director.auras.size === 2")
    assert p.evaluate(DRAWN)["n"] == 10
    p.evaluate("() => { window.hcbFx.settings.intensity = 'normal'; }")
    p.wait_for_function(AT_REST)
    assert p.evaluate("() => window.hcbFx.director.auras.size") == 0
    page.clean()
