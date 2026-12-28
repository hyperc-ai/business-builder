from __future__ import annotations

import array
import hashlib
import json
import pathlib
import sqlite3
import threading
import time
from typing import Any

from . import config, events

DEFAULT_MODEL = "qwen/qwen3-embedding-8b"
DEFAULT_DIMENSIONS = 1024
INPUT_TYPES = ("search_query", "search_document")
SOURCE = "embed"
UNIT = "credits"
DATAGW_MARGIN = 3.0
BATCH = 128
UPSTREAM_MAX_CHARS = 200_000
UNAVAILABLE_CODES = ("robots_off", "spend_limit", "refused", "FORBIDDEN_NETWORK")
MAX_CHARS = 8000
INLINE_MAX = 64
FILE_MAX_TEXTS = 5000
TIMEOUT_S = 120.0
CACHE_FILE = "exit/embeddings.sqlite"
TTL_S = 30 * 86400.0
CACHE_MAX_MB = 64
QUERY_INSTRUCTION = "Instruct: Given a product title, retrieve listings of the same item\nQuery: {text}"

WORDS = {
    "no_gateway": ("embeddings come from HyperC's data gateway, which this install has none of (the community "
                   "edition) — use keywords"),
    "SOURCE_NOT_CONFIGURED": ("HyperC's data gateway has no embedding provider set up yet — use keywords meanwhile "
                              "(nothing to fix on your side)"),
    "SOURCE_UNAVAILABLE": "the embedding provider is unavailable right now — try again later, or use keywords",
    "VENDOR_CREDIT": ("the embedding provider is out of credit at HyperC — use keywords meanwhile (HyperC is "
                      "told)"),
    "RATE_CEILING": ("the data gateway's hourly embedding fuse for this workspace is reached — wait for it, or embed "
                     "fewer texts (the cache answers texts embedded before): {detail}"),
    "RATE_BUSY": ("the data gateway is busy with other embedding calls — run it again in a few seconds (nothing to fix "
                  "in the command)"),
    "RATE_VENDOR": ("the embedding provider is rate-limiting HyperC right now — try again in a minute, or use keywords "
                    "(nothing to fix in the command): {detail}"),
    "input_type_provider": ("the data gateway's providers here do not take input_type — leave --input-type out (any "
                            "provider then serves it; a query carries the model's instruction in its text: "
                            "\"Instruct: …\\nQuery: …\")"),
    "blank": "texts[{i}] is empty: every text must have content",
    "robots_off": ("Robots are switched off in Settings — embeddings cost money (texts embedded before are still "
                   "answered from the cache; use keywords)"),
    "spend_limit": "{why} — embeddings wait for it (texts embedded before are still free)",
    "BAD_REQUEST": "the data gateway refused the request: {detail}",
    "UPSTREAM_ERROR": "the embedding provider failed — try again later, or use keywords",
    "UPSTREAM_TIMEOUT": "the embedding provider did not answer in time — try again later with fewer texts",
    "transport": "the data gateway could not be reached ({why}) — try again later, or use keywords",
    "other": "the data gateway answered {status}: {detail}",
    "texts": "texts: a list of 1 to {n} non-empty strings (inline); a bigger batch: `hcb embed --in FILE --out FILE`",
    "input_type": "input_type: search_query (a short query) or search_document (what it is matched against)",
    "dimensions": "dimensions: a whole number from 32 to 4096",
    "files": "in / out: files inside the business folder (`hcb embed --in FILE --out FILE`)",
    "too_many": "{path}: {n} texts — at most {max} in one call",
    "empty": "{path}: no text to embed (JSON lines of strings or {{\"id\", \"text\"}}, or one text per line)",
}


class EmbedError(Exception):

    def __init__(self, code: str, words: str, status: int = 503, *, temporary: bool | None = None):
        super().__init__(words)
        self.code, self.words, self.status = code, words, status
        self.temporary = (code == "transport" or status == 429 or status >= 500) if temporary is None else temporary


def refusal() -> str | None:
    """Why embeddings cannot be had here (None: they can)."""
    if not config.DATAGW_URL:
        return WORDS["no_gateway"]
    from . import tier
    return tier.datagw_refusal()



_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _lock(path: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(path, threading.Lock())


def key(model: str, dims: int | None, input_type: str | None, text: str) -> str:
    return hashlib.sha256(json.dumps([model, dims or 0, input_type or "", text]).encode()).hexdigest()


def _conn(b: dict) -> sqlite3.Connection:
    p = pathlib.Path(b["folder"]) / CACHE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=30)
    c.execute("CREATE TABLE IF NOT EXISTS vectors (k TEXT PRIMARY KEY, model TEXT, dims INTEGER, input_type TEXT, "
              "v BLOB, at REAL)")
    try:
        c.execute("ALTER TABLE vectors ADD COLUMN used REAL")
    except sqlite3.OperationalError:
        pass
    return c


def _clean(t: Any) -> str:
    return str(t).encode("utf-8", "replace").decode("utf-8")


def query_text(text: str) -> str:
    """A query as Qwen3-Embedding takes it from any provider: the model's instruction in the text."""
    return QUERY_INSTRUCTION.format(text=text)


def _spend_refusal(b: dict) -> EmbedError | None:
    from . import pacing, safety
    try:
        if not safety.setting("robots_enabled"):
            return EmbedError("robots_off", WORDS["robots_off"], 403, temporary=False)
        why = safety.spend_limit(b["id"], member=True, unit=UNIT)
    except Exception:
        why = "the daily spending caps could not be read"
    if why and not pacing.is_reason(why):
        return EmbedError("spend_limit", WORDS["spend_limit"].format(why=why), 429, temporary=False)
    return None


def _pack(v: list[float]) -> bytes:
    return array.array("f", v).tobytes()


def _unpack(blob: bytes) -> list[float]:
    a = array.array("f")
    a.frombytes(blob)
    return [round(x, 7) for x in a.tolist()]



def _post(payload: dict) -> dict:
    """POST {DATAGW_URL}/v1/embed → the envelope's data; EmbedError in words for every refusal."""
    import httpx

    from . import outbound
    url = config.DATAGW_URL.rstrip("/") + "/v1/embed"
    try:
        r = outbound.post(url, json=payload, timeout=TIMEOUT_S)
    except httpx.HTTPError as e:
        raise EmbedError("transport", WORDS["transport"].format(why=type(e).__name__)) from None
    except (UnicodeError, ValueError) as e:
        raise EmbedError("BAD_REQUEST", WORDS["BAD_REQUEST"].format(detail=type(e).__name__), 422) from None
    try:
        doc = r.json()
    except ValueError:
        doc = {}
    if r.status_code == 200 and isinstance(doc.get("data"), dict):
        return doc["data"]
    err = doc.get("error") if isinstance(doc, dict) else None
    code = str((err or {}).get("code") or "")
    detail = str((err or {}).get("detail") or r.text[:300])
    if code in ("SOURCE_NOT_CONFIGURED", "BAD_REQUEST") and "input_type" in detail:
        raise EmbedError(code, WORDS["input_type_provider"], r.status_code, temporary=False)
    if code == "RATE_CEILING":
        if "DATAGW_EMBED_MAX_USD_PER_HOUR" in detail or "hourly ceiling" in detail:
            raise EmbedError(code, WORDS["RATE_CEILING"].format(detail=detail[:400]), r.status_code)
        if "DATAGW_EMBED_MAX_CONCURRENT" in detail or ("at once" in detail and "rate-limited" not in detail):
            raise EmbedError(code, WORDS["RATE_BUSY"], r.status_code)
        raise EmbedError(code, WORDS["RATE_VENDOR"].format(detail=detail[:400]), r.status_code)
    if code in WORDS and code not in ("other", "transport"):
        raise EmbedError(code, WORDS[code].format(detail=detail[:400]), r.status_code)
    raise EmbedError(code or str(r.status_code), WORDS["other"].format(status=r.status_code, detail=detail[:400]),
                     r.status_code)


def embed(b: dict, texts: list[str], *, model: str | None = None, input_type: str | None = None,
          dimensions: int | None = None, purpose: str = "", run_id: str | None = None, cache: bool = True,
          provider: str | None = None) -> dict:
    """Vectors for `texts`, in their order: {model, provider, dimensions, vectors, cached, embedded, tokens, cost}."""
    why = refusal()
    if why:
        raise EmbedError("refused", why, 403)
    if input_type is not None and input_type not in INPUT_TYPES:
        raise EmbedError("BAD_REQUEST", WORDS["input_type"], 422)
    model = model or DEFAULT_MODEL
    dims = DEFAULT_DIMENSIONS if dimensions is None else int(dimensions)
    texts = [_clean(t)[:MAX_CHARS] for t in texts]
    purpose = _clean(purpose)
    for i, t in enumerate(texts):
        if not t.strip():
            raise EmbedError("BAD_REQUEST", WORDS["blank"].format(i=i), 422)
    keys = [key(model, dims, input_type, t) for t in texts]
    found: dict[str, list[float]] = {}
    path = str(pathlib.Path(b["folder"]) / CACHE_FILE)
    if cache:
        with _lock(path):
            c = _conn(b)
            try:
                uniq = sorted(set(keys))
                for i in range(0, len(uniq), 500):
                    part = uniq[i:i + 500]
                    for k, blob in c.execute(f"SELECT k, v FROM vectors WHERE k IN ({','.join('?' * len(part))}) "
                                             f"AND (at IS NULL OR at>=?)", (*part, time.time() - TTL_S)):
                        found[k] = _unpack(blob)
                if found:
                    hit = list(found)
                    for i in range(0, len(hit), 500):
                        c.execute(f"UPDATE vectors SET used=? WHERE k IN ({','.join('?' * len(hit[i:i + 500]))})",
                                  (time.time(), *hit[i:i + 500]))
                    c.commit()
            finally:
                c.close()
    cached = sum(1 for k in keys if k in found)
    misses = list(dict.fromkeys((k, t) for k, t in zip(keys, texts) if k not in found))
    tokens, cost, served, providers = 0, 0.0, model, []
    for part in _batches(misses):
        stop = _spend_refusal(b)
        if stop:
            raise stop
        data = _post({"input": [t for _, t in part], "model": model, "dimensions": dims,
                      **({"input_type": input_type} if input_type else {}),
                      **({"provider": provider} if provider else {}),
                      "purpose": (purpose or "business builder")[:80]})
        vecs = data.get("vectors") or []
        if len(vecs) != len(part):
            raise EmbedError("UPSTREAM_ERROR", WORDS["UPSTREAM_ERROR"])
        n_tok = int(data.get("tokens") or 0)
        usd = float(data.get("cost_usd_estimate") or 0.0) * DATAGW_MARGIN
        served = str(data.get("model") or model)
        for p in (data.get("providers") or [data.get("provider")]):
            if p and str(p) not in providers:
                providers.append(str(p))
        tokens += n_tok
        cost += usd
        if cache:
            with _lock(path):
                c = _conn(b)
                try:
                    now = time.time()
                    c.executemany("INSERT OR REPLACE INTO vectors (k, model, dims, input_type, v, at, used) VALUES "
                                  "(?,?,?,?,?,?,?)", [(k, served, len(v), input_type or "", _pack(v), now, now)
                                                      for (k, _), v in zip(part, vecs)])
                    c.commit()
                finally:
                    c.close()
        for (k, _), v in zip(part, vecs):
            found[k] = [float(x) for x in v]
        if n_tok or usd:
            try:
                from . import llm
                llm.record_usage(SOURCE, served, n_tok, 0, 0, b["id"], run_id, charge=usd, unit=UNIT)
            except Exception as e:
                events.emit("error", f"embedding usage not recorded: {type(e).__name__}: {e}", business_id=b["id"])
    return {"model": served, "provider": ",".join(providers) or None,
            "dimensions": len(found[keys[0]]) if keys else dims,
            "vectors": [found[k] for k in keys], "cached": cached, "embedded": len(misses), "tokens": tokens,
            "cost": round(cost, 8)}


def _batches(misses: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    out: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    chars = 0
    for kt in misses:
        n = len(kt[1])
        if cur and (len(cur) >= BATCH or chars + n > UPSTREAM_MAX_CHARS):
            out.append(cur)
            cur, chars = [], 0
        cur.append(kt)
        chars += n
    if cur:
        out.append(cur)
    return out


def _read_texts(p: pathlib.Path) -> list[tuple[Any, str]]:
    """(id, text) per line: a JSON string, a JSON object {id?, text}, or a plain text line."""
    out = []
    for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines()):
        s = line.strip()
        if not s:
            continue
        if s[0] in "{\"":
            try:
                v = json.loads(s)
            except ValueError:
                v = s
            if isinstance(v, dict):
                t = v.get("text")
                if isinstance(t, str) and t.strip():
                    out.append((v.get("id", i), t))
                continue
            if isinstance(v, str):
                if v.strip():
                    out.append((i, v))
                continue
        out.append((i, s))
    return out


def command(b: dict, body: dict, *, run_id: str | None = None) -> dict:
    model = body.get("model") or None
    it = body.get("input_type") or None
    dims = body.get("dimensions")
    if dims is not None:
        try:
            dims = int(dims)
            if not 32 <= dims <= 4096:
                raise ValueError
        except (TypeError, ValueError):
            raise EmbedError("BAD_REQUEST", WORDS["dimensions"], 422) from None
    if body.get("in") or body.get("out"):
        root = pathlib.Path(b["folder"]).resolve()
        paths = []
        for k in ("in", "out"):
            v = body.get(k)
            if not isinstance(v, str) or not v.strip():
                raise EmbedError("BAD_REQUEST", WORDS["files"], 422)
            p = pathlib.Path(v)
            p = (p if p.is_absolute() else root / p).resolve()
            if root not in p.parents:
                raise EmbedError("BAD_REQUEST", WORDS["files"], 422)
            paths.append(p)
        src, dst = paths
        if not src.is_file():
            raise EmbedError("BAD_REQUEST", WORDS["files"], 422)
        rows = _read_texts(src)
        if not rows:
            raise EmbedError("BAD_REQUEST", WORDS["empty"].format(path=body["in"]), 422)
        if len(rows) > FILE_MAX_TEXTS:
            raise EmbedError("BAD_REQUEST", WORDS["too_many"].format(path=body["in"], n=len(rows),
                                                                    max=FILE_MAX_TEXTS), 422)
        got = embed(b, [t for _, t in rows], model=model, input_type=it, dimensions=dims,
                    purpose=str(body.get("purpose") or "hcb embed"), run_id=run_id)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for i, ((rid, _), v) in enumerate(zip(rows, got["vectors"])):
                fh.write(json.dumps({"i": i, "id": rid, "vector": v}) + "\n")
        tmp.replace(dst)
        return {"ok": True, "out": body["out"], "n": len(rows), **{k: got[k] for k in (
            "model", "dimensions", "cached", "embedded", "tokens", "cost")}}
    texts = body.get("texts")
    if not isinstance(texts, list) or not texts or len(texts) > INLINE_MAX or \
            not all(isinstance(t, str) and t.strip() for t in texts):
        raise EmbedError("BAD_REQUEST", WORDS["texts"].format(n=INLINE_MAX), 422)
    got = embed(b, texts, model=model, input_type=it, dimensions=dims, purpose=str(body.get("purpose") or "exit"),
                run_id=run_id)
    return {"ok": True, **got}


def prune(now: float | None = None) -> int:
    from . import db
    now = time.time() if now is None else now
    n = 0
    for b in db.businesses(include_archived=True):
        p = pathlib.Path(b.get("folder") or "") / CACHE_FILE
        if not b.get("folder") or not p.is_file():
            continue
        try:
            with _lock(str(p)):
                c = _conn(b)
                try:
                    gone = c.execute("DELETE FROM vectors WHERE at IS NULL OR at<?", (now - TTL_S,)).rowcount
                    c.commit()
                    rows = c.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
                    pc = c.execute("PRAGMA page_count").fetchone()[0]
                    fc = c.execute("PRAGMA freelist_count").fetchone()[0]
                    size = max(0, pc - fc) * c.execute("PRAGMA page_size").fetchone()[0]
                    cap = CACHE_MAX_MB * 1_000_000
                    if rows and size > cap:
                        keep = int(rows * cap / size * 0.9)
                        gone += c.execute("DELETE FROM vectors WHERE k IN (SELECT k FROM vectors ORDER BY "
                                          "COALESCE(used, at) ASC LIMIT ?)", (max(0, rows - keep),)).rowcount
                        c.commit()
                    if gone:
                        c.execute("VACUUM")
                    n += gone
                finally:
                    c.close()
        except (sqlite3.Error, OSError) as e:
            events.emit("error", f"the embeddings cache could not be pruned: {type(e).__name__}: {e}",
                        business_id=b.get("id"))
    return n


def cosine(a: list[float], b_: list[float]) -> float:
    import math
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b_))
    return sum(x * y for x, y in zip(a, b_)) / (na * nb) if na and nb else 0.0
