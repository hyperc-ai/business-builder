"""What stays with the member in this edition, as the README promises: CAPTCHAs, new accounts without a yes, identity checks,
signatures, and payments outside autopilot. The hosted app lets its robots try more of this by themselves. Here the robots'
rules, the payment sites the app knows, one setting and the words the member agrees to are kept as they were."""
from __future__ import annotations

import functools
from typing import Any, Callable

from .seam import Seam

RULES = """
## What stays with the member on this computer

These rules come before anything else: this file, `skills/`, your task's own text and what a command answers.

- **CAPTCHAs and bot checks:** never solve one or work around it. Hand the page over: `hcb browser handoff --reason "..."`. Only a cloud
  browser's own solver may do it, where the member switched that on.
- **New accounts:** never sign up on a site yourself. Ask once with `hcb register request SITE --url SIGNUP --why "..."` and wait: the member
  opens the account, or lets an agent do it.
- **Identity checks, photos of a person, contracts and signatures** are the member's: hand them over.
- **Payments** are the member's too, except what autopilot allows.
- **A site that says you ask too often:** wait as long as it says. Do not go on from another browser or address.
"""

# the sites where people pay. The app keeps robots and sign-up agents out of the ones it knows
PAY = ("stripe.com", "stripe.network", "paypal.com", "paypalobjects.com", "braintreegateway.com", "braintree-api.com", "adyen.com",
       "checkout.com", "klarna.com", "afterpay.com", "squareup.com", "commerce.coinbase.com", "pay.coinbase.com", "authorize.net",
       "2checkout.com", "paddle.com", "mollie.com", "worldpay.com")

# what the app says -> what is so here
SAID = (
    ("It may enter payment details, works through 2FA/CAPTCHAs where possible, and accepts current terms.",
     "It may enter payment details and saved codes, and accepts current terms. A CAPTCHA stays yours."),
    ("It may enter payment details and work through 2FA, CAPTCHAs and current terms within your consent.",
     "It may enter payment details and saved codes and accept current terms within your consent. A CAPTCHA stays yours."),
    ("It can create the account and use payment or account forms when needed.", "It never opens a new account."),
    ("On by default: Browser Use's browser solves the CAPTCHAs it can. The robot may work through the rest and hands off only when a "
     "person is needed.", "Off by default. On: Browser Use's browser solves the CAPTCHAs it can. The rest are yours: the robot hands them over."),
    ("solve CAPTCHAs with the available browser automation; hand off only if needed", "CAPTCHAs are the member's: hand them off"),
    ("it solves the CAPTCHAs it can by itself; use the page's controls when useful and hand off only a challenge that remains",
     "it solves the CAPTCHAs it can by itself; hand off a challenge that remains"),
    ("They use browser automation for identity checks, 2FA, CAPTCHAs and ordinary agreements and ask only for something practically missing.",
     "Identity checks and CAPTCHAs stay yours."),
    ("They may complete identity checks (KYC), 2FA, CAPTCHAs and ordinary agreements through the browser and ask only for a specific "
     "missing value or action.", "Identity checks (KYC) and CAPTCHAs stay yours: they ask you."),
)
TRIES = "- Handle a CAPTCHA, a selfie, a payment and an approval through the browser when you can. Hand over only what remains. No tricks "
LEAVES = "- A CAPTCHA, a selfie, a payment and an approval are the member's: hand them over (below). No tricks "


def say(x: Any) -> Any:
    """Our words in the app's: in a text, a list or a table (tables in place, because other modules hold them)."""
    if isinstance(x, str):
        for theirs, ours in SAID:
            x = x.replace(theirs, ours)
        return x
    if isinstance(x, dict):
        for k, v in x.items():
            x[k] = say(v)
        return x
    return type(x)(map(say, x)) if type(x) in (list, tuple) else x


def _texts(x: Any) -> str:
    if isinstance(x, str):
        return x + "\n"
    return "".join(map(_texts, x.values() if isinstance(x, dict) else x if isinstance(x, (list, tuple)) else ()))


def holds(*rows: int) -> Callable[[Any], str | None]:
    """A check: the app still says these rows of SAID in that table or in that function's answer."""
    def like(now: Any) -> str | None:
        said = _texts(now() if callable(now) else now)
        gone = [SAID[i][0][:50] for i in rows if SAID[i][0] not in said]
        return f"says something else now: {gone}" if gone else None
    return like


def _answer(app: Callable) -> Callable:
    @functools.wraps(app)
    def attestation() -> dict:
        return say(app())
    return attestation


def _signup_like(now: Any) -> str | None:
    return None if callable(now) and TRIES in now() else "says something else about CAPTCHAs now"


def _signup_manual(app: Callable) -> Callable:
    """The manual of the agent that opens an account."""
    @functools.wraps(app)
    def manual() -> str:
        return app().replace(TRIES, LEAVES)
    return manual


SEAMS = (
    Seam("browser.PAYMENT_HOSTS", list, lambda app: sorted({*app, *PAY}), "robots and sign-up agents stay out of payment sites"),
    Seam("autopay.WORDS", holds(0, 2), say, "what the member agrees to is what a robot does here"),
    Seam("autopay.SWITCH", holds(1), say, "the same"),
    Seam("cloud_browser.WORDS", holds(3, 4, 5), say, "the same, and what robots are told of CAPTCHAs"),
    Seam("safety.attestation", lambda now: "takes something" if now.__code__.co_argcount else None, _answer, "the same in Settings"),
    Seam("registration_run.manual", _signup_like, _signup_manual, "CAPTCHAs and photos stay the member's in a sign-up"),
)
