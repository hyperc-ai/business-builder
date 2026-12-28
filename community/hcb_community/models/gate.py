"""How many calls run at once at one provider: first come, first served.

The router runs in the gateway's event loop and "Test this model" in one of its own, in another thread, and both count
against the same number: so the count is guarded by a thread lock and a waiter is woken in its own loop."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import threading

_lock = threading.Lock()
_gates: dict[str, "_Gate"] = {}


class _Gate:
    def __init__(self) -> None:
        self.busy = 0
        self.waiting: collections.deque[tuple[asyncio.AbstractEventLoop, asyncio.Future]] = collections.deque()


def _wake(fut: asyncio.Future) -> None:
    if not fut.done():
        fut.set_result(None)


def _leave(g: _Gate, limit: int) -> None:
    with _lock:
        g.busy -= 1
        while g.waiting and g.busy < limit:
            loop, fut = g.waiting.popleft()
            try:
                loop.call_soon_threadsafe(_wake, fut)
            except RuntimeError:                    # its loop ended: nobody waits there any more
                continue
            g.busy += 1                             # the place is given before the waiter wakes


@contextlib.asynccontextmanager
async def place(name: str, limit: int):
    """One of `limit` places at provider `name`, waited for in turn."""
    loop, mine = asyncio.get_running_loop(), None
    with _lock:
        g = _gates.setdefault(name, _Gate())
        if g.busy < limit and not g.waiting:
            g.busy += 1
        else:
            mine = (loop, loop.create_future())
            g.waiting.append(mine)
    if mine:
        try:
            await mine[1]
        except asyncio.CancelledError:
            with _lock:
                waiting = mine in g.waiting
                if waiting:
                    g.waiting.remove(mine)
            if not waiting:                         # the place was already given to us: pass it on
                _leave(g, limit)
            raise
    try:
        yield
    finally:
        _leave(g, limit)
