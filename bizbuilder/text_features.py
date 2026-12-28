from __future__ import annotations

import hashlib
import os
import pathlib
import re

from . import db, events

KIT_SRC = pathlib.Path(__file__).resolve().parent / "data" / "text_kit" / "hcb_text.py"
KIT_FILE = "text/hcb_text.py"
SKILL = "skills/text-features.md"
DEFAULT_MODEL = "qwen/qwen3-embedding-0.6b"
DEFAULT_DIMENSIONS = 64
BATCH_MAX = 256
CALL_MAX_CHARS = 1_000_000
PROVIDERS = ("openrouter", "deepinfra", "openai")

WORDS = {
    "texts": "texts: a list of 1 to {n} strings, each with content (the kit sends a store's texts in such batches)",
    "chars": "texts: {n:,} characters in one call — at most {max:,}: send fewer texts per call",
    "model": "model: a model id of HyperC's data gateway (`hcb whoami` → datagw; default {model})",
    "dimensions": "dimensions: a whole number from 32 to 4096 (default {dims})",
    "provider": "provider: one of " + ", ".join(PROVIDERS) + " (the provider a store's first vectors came from)",
    "purpose": "purpose: a short label of one line (at most 80 characters)",
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def refresh_kit(b: dict, *, create: bool = False) -> bool:
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return False
        dest = folder / KIT_FILE
        data = KIT_SRC.read_bytes()
        new = _sha(data)
        bb = db.business(b["id"]) or b
        rec = ((bb.get("meta") or {}).get("text_kit_sha")) or ""
        if dest.exists() or dest.is_symlink():
            if dest.is_symlink() or not dest.is_file():
                return False
            cur = _sha(dest.read_bytes())
            if cur == new:
                if rec != new:
                    db.merge_meta(b["id"], text_kit_sha=new)
                return False
            if cur != rec:
                return False
        elif not create:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        db.merge_meta(b["id"], text_kit_sha=new)
        return True
    except Exception as e:
        events.emit("error", f"{KIT_FILE} could not be written: {type(e).__name__}: {e}", business_id=b.get("id"))
        return False


def kit_state(b: dict) -> dict:
    """{kit, current, edited}: whether the folder's copy is the app's current one, or one the robot edited (neither the current nor the copy the app last wrote)."""
    dest = pathlib.Path(b["folder"]) / KIT_FILE
    if not dest.is_file():
        return {"kit": KIT_FILE, "current": False, "edited": False}
    cur, new = _sha(dest.read_bytes()), _sha(KIT_SRC.read_bytes())
    rec = (((db.business(b["id"]) or b).get("meta") or {}).get("text_kit_sha")) or ""
    return {"kit": KIT_FILE, "current": cur == new, "edited": cur != new and cur != rec}



def _cmd_kit(ctx: dict, body: dict) -> dict:
    from .execution import _ctx_b
    b = _ctx_b(ctx)
    written = refresh_kit(b, create=True)
    st = kit_state(b)
    return {"ok": True, **st, "written": written, "skill": SKILL,
            "model": DEFAULT_MODEL, "dimensions": DEFAULT_DIMENSIONS,
            "note": ("the folder's copy is one you edited: the app keeps it as it is" if st["edited"] else
                     f"read {SKILL}, then run it under `hcb ram run`, e.g. `hcb ram run --name text_embed -- python "
                     f"{KIT_FILE} embed --store news --in data/text/news.parquet --text text`")}


def check_body(body: dict) -> dict:
    """The validated request of `text_embed`, or execution.Invalid with every problem in words."""
    from .execution import Invalid
    errs: list[str] = []
    texts = body.get("texts")
    if not isinstance(texts, list) or not 1 <= len(texts) <= BATCH_MAX or \
            not all(isinstance(t, str) and t.strip() for t in texts):
        errs.append(WORDS["texts"].format(n=BATCH_MAX))
        texts = []
    n = sum(len(t) for t in texts)
    if n > CALL_MAX_CHARS:
        errs.append(WORDS["chars"].format(n=n, max=CALL_MAX_CHARS))
    model = body.get("model") or DEFAULT_MODEL
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", model):
        errs.append(WORDS["model"].format(model=DEFAULT_MODEL))
    dims = body.get("dimensions")
    dims = DEFAULT_DIMENSIONS if dims is None else dims
    try:
        if isinstance(dims, bool) or (isinstance(dims, float) and not dims.is_integer()):
            raise ValueError
        dims = int(dims)
        if not 32 <= dims <= 4096:
            raise ValueError
    except (TypeError, ValueError):
        errs.append(WORDS["dimensions"].format(dims=DEFAULT_DIMENSIONS))
    provider = body.get("provider") or None
    if provider is not None and provider not in PROVIDERS:
        errs.append(WORDS["provider"])
    purpose = body.get("purpose") or "text features"
    if not isinstance(purpose, str) or len(purpose) > 80 or "\n" in purpose:
        errs.append(WORDS["purpose"])
    if errs:
        raise Invalid(errs)
    return {"texts": texts, "model": model, "dimensions": dims, "provider": provider, "purpose": purpose}


def _cmd_embed(ctx: dict, body: dict) -> dict:
    from . import embeddings
    from .execution import _ctx_b, _embed_refusal
    b = _ctx_b(ctx)
    req = check_body(body)
    try:
        got = embeddings.embed(b, req["texts"], model=req["model"], dimensions=req["dimensions"],
                               purpose=req["purpose"], run_id=ctx.get("run_id"), cache=False,
                               provider=req["provider"])
    except embeddings.EmbedError as e:
        raise _embed_refusal(e, e.words) from None
    return {"ok": True, "model": got["model"], "provider": got["provider"] or req["provider"],
            "dimensions": got["dimensions"], "vectors": got["vectors"], "embedded": got["embedded"],
            "tokens": got["tokens"], "cost": got["cost"]}


COMMANDS = {"text_kit": _cmd_kit, "text_embed": _cmd_embed}


def register_agent_commands() -> None:
    """`hcb text kit` and the kit's `text_embed` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    from .execution import _wrap
    for name, fn in COMMANDS.items():
        handler(name)(_wrap(fn))
