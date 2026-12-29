"""The words around “Prepare the cart in the browser”, said as it is: the robot takes the market's API where it has one, and
the market's website in the browser only otherwise. The app's button, tips and messages promise a browser in every case.

Only words change, never what a robot does. Next to “Ask the robot to build the cart” the button keeps its name, so that the
two can be told apart. Once the app has the fix itself (`sizing.prepare_label`), nothing here changes anything any more."""
from __future__ import annotations

import functools
import re
from typing import Any, Callable

OLD, NEW = "Prepare the cart in the browser", "Prepare the cart"
_NAMED = re.compile("“" + OLD.replace(" ", r"\s+") + "”")               # (a task has line breaks)
_HERE = "in this business's browser"
_API = "through the market's API if it has one"
_BUSY = "as soon as no other robot uses this business's browser"

# what the app says -> what is said here; the order does not matter
_SAID = [(re.compile(old), new) for old, new in (
    # the button's tip and its question
    (rf"A robot opens the market {_HERE}, logs in with your Vault login for its site, puts exactly these lines in the cart "
     r"and stops before paying — watch it in the Browser tab\.",
     f"A robot puts exactly these lines in the market's cart — {_API}, else on its website {_HERE} (Browser tab) with your "
     "Vault login — and stops before paying."),
    (rf"(cart of portfolio #\d+) {_HERE} with ([^?]+)\? It logs in with your Vault login for the market's site \(none is needed "
     r"where the market builds carts through its API\), puts",
     rf"\1 with \2? It works {_API}, else on the market's website {_HERE} with your Vault login for it, puts"),
    (rf"A robot opens (\S+) {_HERE}, logs in with your Vault entry (“[^”]*”) and puts (exactly .+?) in the cart\. ",
     rf"A robot puts \3 in the cart at \1 — {_API}, else {_HERE} with your Vault entry \2. "),
    (rf"A robot opens (\S+) {_HERE} and puts (exactly .+?) in the cart\. ",
     rf"A robot puts \2 in the cart at \1 — {_API}, else {_HERE}. "),
    (r"or the robot stops and says so\.", "or the robot stops and says so if it needs one."),
    (rf"A robot opens the market's website {_HERE}, logs in with your Vault login for it and puts (exactly .+?) in the cart\. ",
     rf"A robot puts \1 in the market's cart — {_API}, else on its website {_HERE} with your Vault login for it. "),
    # a cart that is changed
    (rf"A robot changes the cart {_HERE} — logged in with your Vault login for the market's site — to hold exactly the size in "
     r"use, and stops",
     f"A robot changes the cart to hold exactly the size in use — {_API}, else {_HERE} with your Vault login for the market's "
     "site — and stops"),
    (rf"(cart of portfolio #\d+) {_HERE} to the size in use (\(.*?\))\? It changes only this portfolio's lines and stops",
     rf"\1 to the size in use \2? It works {_API}, else {_HERE}, changes only this portfolio's lines and stops"),
    # while a robot waits or works
    (rf"(a robot prepares (?:it|the market's cart)) {_HERE} as soon as no other robot uses that browser"
     r"(?: — watch it in the Browser tab then)?", rf"\1 {_BUSY}"),
    (r"A robot prepares the cart in the browser once", "A robot prepares the cart once"),
    (rf"(A robot prepares the market's cart at this size) {_HERE}", r"\1"),
    (rf"(A robot is preparing the market's cart) {_HERE}$", r"\1"),
    (r"^Watch it in the Browser tab\.",
     f"It works {_API}, else on the market's website — watch that in the Browser tab."),
    (rf"(A robot is preparing the market's cart) {_HERE}( now)? — watch it",
     r"\1\2 — if it works on the market's website, watch it"),
    (rf"(A robot is preparing the market's cart) {_HERE} \(watch it", r"\1 (if it works on the market's website, watch it"),
    # how to place it
    (r"or a robot fills the cart in the browser$", "or a robot prepares the cart for you"),
    (r"A robot fills this market's cart in the business's browser — you pay it there",
     "A robot prepares this market's cart — you pay it in the robot's browser or at its checkout"),
    (r"Once it is ready, pay it in the robot's browser \(“Pay in the robot's browser”\)( before [^.]+)?\.",
     r"Once it is ready, pay it\1 — in the robot's browser (“Pay in the robot's browser”) or at its checkout link."),
)]


def say(x: Any, builds: bool) -> Any:
    """The app's words in a text, or in everything a list or a table holds. `builds`: the market's robot builds carts, and the
    card has a button for that as well."""
    if isinstance(x, dict):
        return {k: say(v, builds) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return type(x)(say(v, builds) for v in x)
    if not isinstance(x, str):
        return x
    for old, new in _SAID:
        x = old.sub(new, x)
    return x if builds else x.replace(OLD, NEW)


def _fixed() -> bool:
    from bizbuilder import sizing
    return hasattr(sizing, "prepare_label")


def _builds(b: dict) -> bool:
    from bizbuilder import sizing
    return sizing.builds_carts(b)


def _words(builds: Callable[..., bool]) -> Callable:
    """A function of the app whose answer is words: `builds` tells from its arguments and its answer what the market does."""
    def make(app: Callable) -> Callable:
        if _fixed():
            return app

        @functools.wraps(app)
        def said(*a: Any, **kw: Any) -> Any:
            out = app(*a, **kw)
            return say(out, builds(out, *a)) if out else out
        return said
    return make


cart_view = _words(lambda out, t, b, cs: bool(out.get("builds")))
browser_action = _words(lambda out, t, b, cx, site, cs: bool(cx["builds"]))
block = _words(lambda out, t, b, cx, *more: bool(cx["builds"]))
next_step = _words(lambda out, t, b, cs, *more: bool(cs["builds"]) if cs and "builds" in cs else _builds(b))
after_change = _words(lambda out, b, t: _builds(b))


def op_size_cart(app: Callable) -> Callable:
    if _fixed():
        return app

    @functools.wraps(app)
    def said(b: dict, t: dict, body: dict, who: str) -> dict:
        from fastapi import HTTPException
        try:
            return say(app(b, t, body, who), _builds(b))
        except HTTPException as e:
            e.detail = say(e.detail, _builds(b))
            raise
    return said


def task(app: Callable) -> Callable:
    """The robot's own task stays as it is. Only the button it tells the member to press has the name the member sees."""
    if _fixed():
        return app

    @functools.wraps(app)
    def text(b: dict, t: dict, **kw: Any) -> str:
        out = app(b, t, **kw)
        return out if _builds(b) else _NAMED.sub(f"“{NEW}”", out)
    return text


def queue_subtask(app: Callable) -> Callable:
    """The run's title in the list of runs."""
    if _fixed():
        return app

    @functools.wraps(app)
    def queue(b: dict, role: str, title: str, *a: Any, **kw: Any) -> Any:
        if role.startswith("cart_resize:"):
            title = re.sub(r"^(Prepare the cart of portfolio #\d+) in the browser$", r"\1", title)
        return app(b, role, title, *a, **kw)
    return queue
