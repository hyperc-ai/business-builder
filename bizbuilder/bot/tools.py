from __future__ import annotations

import inspect
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("bizbuilder.bot.tools")

MAX_RESULT = 6000
MODES = ("chat", "task")


@dataclass
class Ctx:
    """What a tool knows about the turn it runs in."""
    chat_id: str
    task_id: str | None = None
    lang: str = "en"
    user_turn: bool = False
    mode: str = "chat"
    turn_id: str = ""
    chat_kind: str = "main"
    extra: dict = field(default_factory=dict)

    def idem(self, *parts: Any) -> str:
        import hashlib
        raw = "|".join([self.turn_id or f"{self.chat_id}:{self.task_id}", *[str(p) for p in parts]])
        return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()

    def say(self, text: str, **meta: Any) -> dict:
        """An interim bot message in this chat (short: 'On it — checking 3 sites')."""
        from . import store
        return store.add_message(self.chat_id, "bot", str(text)[:600], author="bot", task_id=self.task_id,
                                 meta={"interim": True, **meta})

    def card(self, **card: Any) -> dict:
        from . import store
        card.setdefault("state", "open")
        return store.add_message(self.chat_id, "card", card.get("title", ""), author="bot", card=card,
                                 task_id=self.task_id)


@dataclass
class Tool:
    name: str
    description: str
    properties: dict
    required: tuple
    modes: tuple
    danger: bool
    fn: Callable[..., Any]
    max_result: int = MAX_RESULT
    when: Callable[[Ctx], bool] | None = None


REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, properties: dict | None = None, required: tuple | list = (), *,
         modes: tuple = MODES, danger: bool = False, max_result: int = MAX_RESULT,
         when: Callable[[Ctx], bool] | None = None) -> Callable:
    """Register ``fn(ctx, **args)``."""
    def deco(fn: Callable) -> Callable:
        REGISTRY[name] = Tool(name, description, properties or {}, tuple(required), tuple(modes), danger, fn,
                              max(200, int(max_result)), when)
        return fn
    return deco


def available(t: Tool, ctx: Ctx | None = None, mode: str = "chat") -> bool:
    """Whether `t`'s `when` lets this turn have it."""
    if t.when is None:
        return True
    try:
        return bool(t.when(ctx if ctx is not None else Ctx(chat_id="", mode=mode)))
    except Exception as e:
        log.warning("bot tool %s: its `when` failed (hidden): %s", t.name, type(e).__name__)
        return False


def specs(mode: str = "chat", only: tuple | None = None, ctx: Ctx | None = None) -> list[dict]:
    out = []
    for t in REGISTRY.values():
        if mode not in t.modes:
            continue
        if only and t.name not in only:
            continue
        if not available(t, ctx, mode):
            continue
        out.append({"type": "function", "function": {
            "name": t.name, "description": t.description,
            "parameters": {"type": "object", "properties": t.properties, "required": list(t.required)}}})
    return out


def names(mode: str = "chat", ctx: Ctx | None = None) -> list[str]:
    return [t.name for t in REGISTRY.values() if mode in t.modes and available(t, ctx, mode)]


def _clip(s: str, limit: int = MAX_RESULT) -> str:
    if len(s) > limit:
        return s[:limit] + f"\n… [{len(s) - limit} more characters cut]"
    return s


def _render(v: Any) -> str:
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(v)


def parse_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {"value": v}
    except (TypeError, ValueError):
        return {"_unparsed": str(raw)[:500]}


def call(name: str, args: Any, ctx: Ctx) -> str:
    """Run one tool call for the model."""
    from .store import scrub
    t = REGISTRY.get(name)
    if t is None:
        return f"error: no tool named {name!r}. Tools: {', '.join(names(ctx.mode, ctx))}"
    if ctx.mode not in t.modes:
        return f"error: {name} is not available in a {ctx.mode} turn"
    if not available(t, ctx, ctx.mode):
        return f"error: {name} is not available right now"
    a = parse_args(args)
    if "_unparsed" in a:
        return f"error: the arguments of {name} are not valid JSON"
    missing = [r for r in t.required if a.get(r) in (None, "")]
    if missing:
        return f"error: {name} needs {', '.join(missing)}"
    try:
        sig = inspect.signature(t.fn)
        accepts_any = any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values())
        if not accepts_any:
            a = {k: v for k, v in a.items() if k in sig.parameters}
        if t.danger:
            log.info("bot tool %s in chat %s task %s", name, ctx.chat_id, ctx.task_id)
        out = t.fn(ctx, **a)
    except Exception as e:
        log.warning("bot tool %s failed: %s", name, e, exc_info=True)
        return _clip(scrub(f"error: {name} failed: {type(e).__name__}: {e}"))
    if isinstance(out, dict) and isinstance(out.get("image"), dict):
        return image_result(out, t.max_result)
    return _clip(scrub(_render(out)), t.max_result)


IMAGE_MIMES = ("image/jpeg", "image/png", "image/webp")
_B64_RE = None


def image_result(out: dict, limit: int = MAX_RESULT) -> str:
    global _B64_RE
    import re
    from .store import _scrub_deep, scrub
    if _B64_RE is None:
        _B64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
    img = out.get("image") or {}
    doc: dict[str, Any] = {"text": _clip(scrub(_render(out.get("text") or "")), MAX_RESULT)}
    for k, v in out.items():
        if k not in ("text", "image"):
            doc[k] = _scrub_deep(v)
    data = img.get("data") if isinstance(img, dict) else None
    if isinstance(data, str) and data and len(data) <= limit and _B64_RE.fullmatch(data):
        mime = str(img.get("mime") or "image/jpeg").lower()
        doc["image"] = {"mime": mime if mime in IMAGE_MIMES else "image/jpeg", "data": data,
                        "width": int(img.get("width") or 0), "height": int(img.get("height") or 0)}
    else:
        doc["text"] += " (the screenshot could not be attached)"
    return json.dumps(doc, ensure_ascii=False)


def image_of(result: Any) -> tuple[str, dict | None]:
    """(its words, its picture or None) of a tool result string — the picture only from :func:`image_result`'s shape (a JSON object with text and image{mime, data}); anything else is all words."""
    s = result if isinstance(result, str) else _render(result)
    if not s.startswith("{") or '"image"' not in s:
        return s, None
    try:
        d = json.loads(s)
    except ValueError:
        return s, None
    img = d.get("image") if isinstance(d, dict) else None
    if not isinstance(img, dict) or not isinstance(img.get("data"), str) or img.get("mime") not in IMAGE_MIMES:
        return s, None
    rest = {k: v for k, v in d.items() if k not in ("text", "image")}
    text = str(d.get("text") or "") + (" " + json.dumps(rest, ensure_ascii=False) if rest else "")
    return text, img
