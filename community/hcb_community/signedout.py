"""Without an account nothing about a business goes to HyperC (DESIGN.md section 4)."""
from __future__ import annotations

import functools
from typing import Callable

NOTHING_SENT = "Not signed in to HyperC. Nothing was sent."


def signed_in_only(refusal: Callable[[], Exception], free: tuple = ()) -> Callable:
    """The app's functions that ask HyperC something also ask it without an account, with whatever they carry: tables, a
    robot's own request, or the names of what an earlier account had there. Here nothing goes before the member signed in.
    `refusal`: the error the function's callers know for a missing account. `free`: paths that carry nothing, and, with a slash at
    the end, what the member agreed to send (share.py)."""
    def make(app: Callable) -> Callable:
        @functools.wraps(app)
        def ask(*args, **more):
            from bizbuilder import account
            path = args[1] if len(args) > 1 else ""
            if not account.p34_key() and not any(path == f or f.endswith("/") and path.startswith(f) for f in free):
                raise refusal()
            return app(*args, **more)
        return ask
    return make


def p34_refusal() -> Exception:
    from bizbuilder import p34
    return p34.P34Error(401, NOTHING_SENT)


def store_refusal() -> Exception:
    from bizbuilder import hub_store
    return hub_store.HubError(401, "no_account", NOTHING_SENT)


def service_refusal() -> Exception:
    from bizbuilder import ugs
    return ugs.Refused(409, "no_key", NOTHING_SENT)


def goods_refusal() -> Exception:
    return RuntimeError(NOTHING_SENT)


def columns_refusal() -> Exception:
    from bizbuilder import p34_columns
    return p34_columns.Later(NOTHING_SENT)
