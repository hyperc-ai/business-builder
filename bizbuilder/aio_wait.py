from __future__ import annotations

import asyncio
import os
import sys
import threading
from asyncio import futures, tasks

ENV = "HCB_ASYNCIO_WAIT_FIX"
PROBE_TIMEOUT_S = 5.0
_MARK = "_hcb_awaited_by_fix"

_lock = threading.Lock()
_state: dict = {"python": sys.version.split()[0], "checked": False, "leaks": None, "installed": False,
                "verified": None, "error": None}


def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("0", "off", "false", "no")


def _discard():
    return getattr(futures, "future_discard_from_awaited_by", None)


def probe(timeout: float = PROBE_TIMEOUT_S) -> bool | None:
    """Whether asyncio.wait, as it is now, leaves the waiting task in the awaited_by of a future that did not complete (True: it leaks)."""
    if _discard() is None:
        return None
    out: list = []

    def run() -> None:
        loop = None
        try:
            loop = asyncio.new_event_loop()

            async def main() -> None:
                never, soon = loop.create_future(), loop.create_future()
                loop.call_soon(soon.set_result, None)

                async def waiter() -> None:
                    await asyncio.wait({never, soon}, return_when=asyncio.FIRST_COMPLETED)

                t = loop.create_task(waiter())
                await t
                held = getattr(never, "_asyncio_awaited_by", None) or ()
                out.append(t in held)
                never.cancel()

            loop.run_until_complete(main())
        except Exception as e:
            out.append(e)
        finally:
            if loop is not None:
                loop.close()

    try:
        th = threading.Thread(target=run, name="asyncio-wait-probe", daemon=True)
        th.start()
        th.join(timeout)
    except Exception:
        return None
    return out[0] if out and isinstance(out[0], bool) else None


def _wrap(orig, discard):
    async def _wait(fs, timeout, return_when, loop):
        try:
            cur = tasks.current_task()
        except RuntimeError:
            cur = None
        try:
            return await orig(fs, timeout, return_when, loop)
        finally:
            if cur is not None:
                for f in fs:
                    try:
                        discard(f, cur)
                    except Exception:
                        pass
    setattr(_wait, _MARK, True)
    _wait.__wrapped__ = orig
    _wait.__doc__ = getattr(orig, "__doc__", None)
    return _wait


def installed() -> bool:
    return bool(getattr(tasks._wait, _MARK, False))


def install(*, quiet: bool = True) -> dict:
    with _lock:
        if _state["checked"]:
            return status()
        _state["checked"] = True
        try:
            if not enabled():
                _state["error"] = f"{ENV}=off"
                return status()
            discard = _discard()
            if installed():
                _state.update(installed=True, leaks=True)
                return status()
            leaks = probe()
            _state["leaks"] = leaks
            if not leaks or discard is None:
                return status()
            tasks._wait = _wrap(tasks._wait, discard)
            _state["installed"] = True
            _state["verified"] = probe() is False
            if not quiet:
                print(f"asyncio.wait guard: Python {_state['python']} keeps a task per wait on a future that does not "
                      f"complete — wrapper installed ({'verified' if _state['verified'] else 'NOT verified'})",
                      file=sys.stderr, flush=True)
        except Exception as e:
            _state["error"] = repr(e)[:200]
            if not quiet:
                print(f"asyncio.wait guard failed: {_state['error']}", file=sys.stderr, flush=True)
    return status()


def status() -> dict:
    """{python, checked, leaks (None: not known / no awaited_by), installed, verified, error} — the ops view's."""
    return {k: _state[k] for k in ("python", "checked", "leaks", "installed", "verified", "error")}
