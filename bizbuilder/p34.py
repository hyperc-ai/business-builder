from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import io
import json
import math
import os
import pathlib
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from . import account, config, db, events, fit_confidence, schemas, workflow_schema

if TYPE_CHECKING:
    import pandas as pd

CONTRACT_MENU_COLS = {"key", "menu", "T", "qty", "unit_cost", "unit_price", "T_lead", "historically_available",
                      "historically_chosen", "profit", "profit_source"}
CONTRACT_SALES_COLS = {"key", "T", "qty", "menu", "T_signal_delay", "price", "unit_holding_cost", "unit_fee"}
LABEL_COLS = ("label_source", "label_method")
SALE_COLS = ("sale_source", "sale_method")
LABEL_CLASSES = ("observed", "calculated", "speculated", "ours")
UNSTATED, NO_OUTCOME = "unstated", "none"
NOT_FEATURES = CONTRACT_MENU_COLS | set(LABEL_COLS)
PROFIT_SOURCE = "profit_source"
PROFIT_SOURCES = ("observed", "calculated", "estimated", "observed")
OWN_SOURCE = "own"
NOT_SENT = (*LABEL_COLS, PROFIT_SOURCE)
POLICIES = ("all", "observed")
TABLES = ("menus", "current_menu", "sales", "catalog")
LIVE = ("grounding", "queued", "processing")
P34_SIDE_CODES = ("grounding_service_failed", "model_fit_failed")
NOT_FOUND_GRACE_S = 1800

db.ensure_column("fits", "changed_at", "REAL")
db.ensure_column("fits", "ended", "TEXT")
db.ensure_column("fits", "step_ends", "TEXT")
db.ensure_column("businesses", "label_policy", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("businesses", "label_blank", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("businesses", "label_risk", "TEXT NOT NULL DEFAULT ''")

FREE_MAX_MENU_ROWS = 100_000
LARGE_REQUEST_ROWS = 2_000_000
P34_MAX_MENU_ROWS = 5_000_000
AUTO_CAP_ROWS = 4_900_000
AUTO_CAP = {"rows": AUTO_CAP_ROWS, "cap": True}


class P34Error(RuntimeError):
    def __init__(self, status: int, detail: Any, body: Any = None):
        super().__init__(f"P34 {status}: {str(detail)[:500]}")
        self.status = status
        self.detail = detail
        self.body = body


class TooLate(Exception):
    pass


class BuildDeferred(RuntimeError):

    def __init__(self, *args, cause: str = "memory"):
        super().__init__(*args)
        self.cause = cause


DEFERRED_WORDS = {"memory": "waits for memory",
                  "same_request": "waits for the same request, being built for another caller",
                  "folder_changed": "is built again: its prepared request changed on disk",
                  "tables_changed": "is built again: its tables kept changing while it was built",
                  "same_submission": "waits for another process preparing this business's P34 submission",
                  "risk_changed": "is built again: the Risk setting changed before it was sent"}


def deferred_words(e: BaseException) -> str:
    """DEFERRED_WORDS of an exception's cause — a wait for memory for anything else (ram.HostRefused)."""
    return DEFERRED_WORDS.get(getattr(e, "cause", "memory"), DEFERRED_WORDS["memory"])


DEFERRED_RETRY_S = 30


class BuildFailed(RuntimeError):

    def __init__(self, message: str, stage: str = "build"):
        super().__init__(message)
        self.stage = stage


class HistoryRefused(ValueError):
    """Nothing was sent: a price conflict or diagnosed issue held this history before upload (label_balance)."""

    def __init__(self, errors: list[dict], balance: dict | None = None):
        self.errors = list(errors or [])
        self.balance = balance
        super().__init__("; ".join(f"{e.get('code')}: {e.get('detail')}" for e in self.errors)
                         or "the app refused the history's outcomes")


class SubmissionUnknown(RuntimeError):
    """A POST may have been accepted."""

    def __init__(self, message: str, submission: dict | None = None):
        super().__init__(message)
        self.submission = submission or {}


SUBMISSIONS, CONTEXTS = ".p34-submissions", ".p34-contexts"


def pending_submission(b: dict) -> dict | None:
    """A surviving send or unrecorded ACK: no new paid POST may pass this fence."""
    root = pathlib.Path(b["folder"]) / SUBMISSIONS
    if not root.exists():
        return None
    for path in sorted(root.glob("*/state.json")):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            return {"state": "unknown", "path": str(path)}
        if not isinstance(state, dict):
            return {"state": "unknown", "path": str(path)}
        if state.get("state") not in ("prepared", "sending", "unknown", "acknowledged"):
            continue
        sid = state.get("session_id")
        if sid and db.q1("SELECT id FROM fits WHERE id=?", (sid,)):
            continue
        return {**state, "path": str(path)}
    return None


def ensure_submission_known(b: dict) -> dict | None:
    """Recover a durable ACK locally, give up a send whose menu ended (lapse_submissions), then refuse any still-ambiguous submission."""
    recovered = recover_submissions(b)
    lapse_submissions(b)
    pending = pending_submission(b)
    if pending:
        raise SubmissionUnknown(
            "P34 may already have accepted the previous submission; reconcile its recorded response before retrying",
            pending)
    return recovered


@contextlib.contextmanager
def _submission_lock(b: dict, root_name: str = SUBMISSIONS):
    """Serialize normal ACK persistence with restart recovery across app processes (`root_name`: the fits' journal, or the contexts' — CONTEXTS, its own lock)."""
    import fcntl
    root = pathlib.Path(b["folder"]) / root_name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


OLD_503 = "P34 HTTP 503: acceptance could not be confirmed"
UNAVAILABLE_WHY = "P34 answered it HTTP 503 (unavailable) — it took nothing"


def answered_unavailable(response: Any) -> bool:
    return isinstance(response, dict) and response.get("error") == "unknown" and (
        response.get("status") == 503 or response.get("message") == OLD_503)


def release_unavailable(b: dict, path: pathlib.Path, *, locked: bool = False) -> bool:
    from .p34_upload import durable_json
    root_name = path.parent.parent.name
    with contextlib.nullcontext() if locked else _submission_lock(b, root_name):
        try:
            state = json.loads(path.read_text())
            response = json.loads((path.parent / "response.json").read_text())
        except (OSError, ValueError):
            return False
        if (not isinstance(state, dict) or state.get("state") != "unknown" or not answered_unavailable(response)
                or state.get("business_id") not in (None, b.get("id"))):
            return False
        state.update(state="rejected", why=UNAVAILABLE_WHY, updated_at=time.time())
        durable_json(path, state)
    what = "context build ahead" if root_name == CONTEXTS else "fit"
    try:
        held = time.strftime(" since %Y-%m-%d %H:%M UTC", time.gmtime(float(state["created_at"])))
    except (KeyError, TypeError, ValueError, OverflowError):
        held = ""
    events.emit("supervisor", f"the P34 {what} submission held{held} as possibly accepted is released: "
                f"{UNAVAILABLE_WHY}; nothing waits for its reconciliation any more, the {what} goes again as after "
                f"any P34 outage (journal {path.parent.name})", business_id=b.get("id"))
    return True


def recover_submissions(b: dict) -> dict | None:
    root = pathlib.Path(b["folder"]) / ".p34-submissions"
    if not root.exists():
        return None
    from .p34_upload import durable_json
    recovered = None
    with _submission_lock(b):
        for path in sorted(root.glob("*/state.json")):
            try:
                state = json.loads(path.read_text())
                response = json.loads((path.parent / "response.json").read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(state, dict) or not isinstance(response, dict):
                continue
            if state.get("state") == "unknown" and answered_unavailable(response):
                release_unavailable(b, path, locked=True)
                continue
            res, context = response.get("data"), state.get("context")
            if (not response.get("ok") or not isinstance(res, dict) or not res.get("session_id")
                    or state.get("business_id") != b.get("id")):
                continue
            if not db.q1("SELECT id FROM fits WHERE id=?", (res["session_id"],)):
                if not isinstance(context, dict):
                    continue
                _record_fit(b, res, api=state.get("api") or API_V1,
                            sent=response.get("sent") or state.get("sent") or {},
                            context=context)
                recovered = res
            if state.get("state") != "acknowledged" or state.get("session_id") != res["session_id"]:
                state.update(state="acknowledged", session_id=res["session_id"], updated_at=time.time())
                durable_json(path, state)
    return recovered


_UPLOADING: set[str] = set()
_uploading_lock = threading.Lock()


def uploading(token: Any) -> bool:
    """The journal `token`'s uploader runs in this process now."""
    with _uploading_lock:
        return str(token) in _UPLOADING


def keyed_build(state: Any, token: str) -> bool:
    ctx = state.get("context") if isinstance(state, dict) else None
    v3 = ctx.get("v3") if isinstance(ctx, dict) else None
    body = v3.get("body") if isinstance(v3, dict) else None
    return (isinstance(body, dict) and v3.get("role") == "build" and v3.get("token") == token
            and body.get("idempotency_key") == token and (state.get("api") or API_V3) == API_V3)


def recover_by_key(b: dict, path: pathlib.Path, *, sid: str, block: dict) -> dict | None:
    from .p34_upload import durable_json
    with _submission_lock(b):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        if (not isinstance(state, dict) or state.get("state") not in ("sending", "unknown", LAPSED)
                or uploading(path.parent.name)
                or not keyed_build(state, path.parent.name) or not isinstance(state.get("context"), dict)):
            return None
        cid = block.get("id") or block.get("context_id")
        res = {"session_id": sid, "status": "queued", "api_version": API_V3, "context_id": cid,
               "context": {**block, "id": cid, "created": True, "role": "build"},
               "recovered": "idempotency_key"}
        if not db.q1("SELECT id FROM fits WHERE id=?", (sid,)):
            _record_fit(b, res, api=API_V3, sent=state.get("sent") or {}, context=state["context"], recovered=True)
        durable_json(path.parent / "response.json", {"ok": True, "data": res, "sent": state.get("sent"),
                                                     "recovered": "idempotency_key"})
        state.update(state="acknowledged", session_id=sid, recovered="idempotency_key", updated_at=time.time())
        durable_json(path, state)
    try:
        since = time.strftime("%H:%M UTC", time.gmtime(float(state.get("created_at"))))
    except (TypeError, ValueError, OverflowError):
        since = "?"
    events.emit("supervisor", f"P34 fit {sid}: its upload ({since}) was cut off before P34's answer reached the app — "
                f"P34 took it (found by its key, context {cid}); it is followed as any fit, nothing is sent again "
                f"(journal {path.parent.name})", business_id=b["id"])
    return res


LAPSED = "lapsed"
LAPSE_EVERY_S = 24 * 3600
LAPSED_WORDS = ("“{name}”: P34 may have billed the fit of menu #{seq}{at}. Its upload started, P34's answer never reached "
                "the app, and that menu has ended. That fit is never sent again; the app goes on with the next menu, "
                "whose fit is a new one.{keyed}")
LAPSED_KEYED = " If P34 did take it, the app finds it by its key and lists it with the business's fits."
_STATUS_ONLY = re.compile(r"P34 HTTP \d{3}: acceptance could not be confirmed")


def lapse_menu(b: dict, path: pathlib.Path, state: dict) -> dict | None:
    context = state.get("context")
    menu_id = context.get("menu_id") if isinstance(context, dict) else None
    if not menu_id or not b.get("id"):
        return None
    try:
        response = json.loads((path.parent / "response.json").read_text())
    except (OSError, ValueError):
        response = None
    if (isinstance(response, dict) and "status" not in response
            and _STATUS_ONLY.fullmatch(str(response.get("message") or ""))):
        return None
    return db.q1("SELECT id, seq, status FROM menus WHERE id=? AND business_id=?", (menu_id, b["id"]))


def lapse_submissions(b: dict, now: float | None = None) -> int:
    """A send whose outcome is unknown holds the business only while its menu could still use the fit."""
    if pending_submission(b) is None:
        return 0
    from . import menus, p34_context
    from .p34_upload import durable_json
    now = now or time.time()
    n = 0
    with _submission_lock(b):
        sends = []
        for path in sorted((pathlib.Path(b["folder"]) / SUBMISSIONS).glob("*/state.json")):
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(state, dict):
                sends.append((path, state))
        last = max((float(state.get("lapsed_at") or 0) for _path, state in sends), default=0.0)
        for path, state in sends:
            token = path.parent.name
            if (state.get("state") not in ("prepared", "sending", "unknown") or state.get("business_id") != b.get("id")
                    or uploading(token) or now - last < LAPSE_EVERY_S
                    or now - float(state.get("updated_at") or state.get("created_at") or now)
                    < p34_context.UNKNOWN_GRACE_S):
                continue
            m = lapse_menu(b, path, state)
            if not m or m["status"] not in menus.CLOSED:
                continue
            try:
                at = time.strftime(", sent %Y-%m-%d %H:%M UTC", time.gmtime(float(state["created_at"])))
            except (KeyError, TypeError, ValueError, OverflowError):
                at = ""
            words = LAPSED_WORDS.format(name=b.get("name") or b["id"], seq=m["seq"], at=at,
                                        keyed=LAPSED_KEYED if keyed_build(state, token) else "")
            db.notify(b["id"], "warn", words)
            state.update(state=LAPSED, lapsed_at=now, updated_at=now)
            durable_json(path, state)
            events.emit("supervisor", f"{words} (journal {token})", business_id=b["id"])
            last, n = now, n + 1
    return n


ABANDONED = "abandoned"


def abandon_submissions(b: dict, *, by: str) -> int:
    from .p34_upload import durable_json
    root = pathlib.Path(b["folder"]) / SUBMISSIONS
    if not root.exists():
        return 0
    n = 0
    with _submission_lock(b):
        for path in sorted(root.glob("*/state.json")):
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                state = {"state": "unknown", "token": path.parent.name}
            if (not isinstance(state, dict) or state.get("state") not in ("prepared", "sending", "unknown")
                    or uploading(path.parent.name)):
                continue
            state.update(state=ABANDONED, abandoned_by=by, updated_at=time.time())
            durable_json(path, state)
            n += 1
    return n


def pending_context(b: dict) -> dict | None:
    root = pathlib.Path(b["folder"]) / CONTEXTS
    if not root.exists():
        return None
    for path in sorted(root.glob("*/state.json")):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            return {"state": "unknown", "path": str(path)}
        if not isinstance(state, dict):
            return {"state": "unknown", "path": str(path)}
        if state.get("state") not in ("prepared", "sending", "unknown", "acknowledged"):
            continue
        cid = state.get("context_id")
        if cid and db.q1("SELECT id FROM p34_contexts WHERE id=?", (cid,)):
            continue
        return {**state, "path": str(path)}
    return None


def _submission_journal(b: dict, metadata: dict, *, token: str | None = None,
                        root_name: str = SUBMISSIONS) -> pathlib.Path:
    """Atomically fence POST admission even when two different app processes race."""
    import fcntl
    from .p34_upload import durable_json
    root = pathlib.Path(b["folder"]) / root_name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BuildDeferred("another process is preparing this business's P34 submission",
                                cause="same_submission") from None
        pending = pending_context(b) if root_name == CONTEXTS else pending_submission(b)
        if pending:
            raise SubmissionUnknown("P34 submission awaits reconciliation", pending)
        token = token or uuid.uuid4().hex
        journal = root / token
        journal.mkdir(mode=0o700)
        durable_json(journal / "state.json", {"token": token, "state": "prepared", "created_at": time.time(),
                                             "business_id": b.get("id"), **metadata})
        return journal


class FreeKeyLimit(P34Error):

    CODE = "free_key_limit"

    def __init__(self, status: int, detail: Any):
        p34 = (detail.get("message") or detail.get("detail") or detail) if isinstance(detail, dict) else detail
        message = (f"not available on a free key: {str(p34)[:400]} — the free key covers /validate, mock fits and "
                   f"real fits on the supported playground markets (named in the business description); "
                   f"register at {config.REGISTER_URL} for full P34")
        super().__init__(status, {"code": self.CODE, "message": message, "p34": detail})
        self.message = message


def free_key_refusal(e: P34Error) -> FreeKeyLimit | None:
    if isinstance(e, FreeKeyLimit):
        return e
    if e.status in (403, 429) and account.is_free_key():
        return FreeKeyLimit(e.status, e.detail)
    return None


def table_path(folder: str | pathlib.Path, name: str) -> pathlib.Path | None:
    d = pathlib.Path(folder) / "data"
    for ext in (".parquet", ".csv", ".jsonl", ".json"):
        p = d / f"{name}{ext}"
        if p.exists():
            return p
    return None


def read_table(path: pathlib.Path) -> pd.DataFrame:
    import pandas as pd
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    if path.suffix == ".csv":
        return pd.read_csv(path, low_memory=False)
    if path.suffix == ".jsonl":
        return pd.read_json(path, lines=True)
    return pd.read_json(path)


def load(folder: str | pathlib.Path, name: str) -> pd.DataFrame | None:
    """The WHOLE table."""
    p = table_path(folder, name)
    if not p:
        return None
    try:
        return read_table(p)
    except Exception:
        return None


def table_columns(path: pathlib.Path) -> list[tuple[str, bool]]:
    """(name, numeric) for each column of a table, from its schema (parquet) or a sample of its rows (csv) — without reading the whole table."""
    if path.suffix == ".parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq
        return [(f.name, bool(pa.types.is_integer(f.type) or pa.types.is_floating(f.type)
                              or pa.types.is_decimal(f.type) or pa.types.is_boolean(f.type)))
                for f in pq.read_schema(path)]
    import pandas as pd
    if path.suffix == ".csv":
        head = pd.read_csv(path, nrows=2000, low_memory=False)
        return [(str(c), pd.api.types.is_numeric_dtype(head[c])) for c in head.columns]
    df = read_table(path)
    return [(str(c), pd.api.types.is_numeric_dtype(df[c])) for c in df.columns]


def read_columns(path: pathlib.Path, wanted) -> pd.DataFrame | None:
    """Only the `wanted` columns of a table (those it has; at least one column, so the row count stays right)."""
    import pandas as pd
    try:
        names = [n for n, _ in table_columns(path)]
        cols = [c for c in wanted if c in names] or names[:1]
        if path.suffix == ".parquet":
            return pd.read_parquet(path, columns=cols)
        if path.suffix == ".csv":
            return pd.read_csv(path, usecols=cols, low_memory=False)
        return read_table(path)[cols]
    except Exception:
        return None


EAGER_BYTES_MAX = 512 << 20


class TableTooBig(ValueError):
    """A table the app process must not hold whole (eager_refusal's words)."""


def eager_refusal(path: pathlib.Path | None, columns=None) -> str | None:
    if path is None:
        return None
    try:
        if path.suffix == ".parquet":
            import pyarrow.parquet as pq
            pf = pq.ParquetFile(path)
            md = pf.metadata
            fields = [f for f in pf.schema_arrow if columns is None or f.name in set(columns)]
            width = 0
            for f in fields:
                try:
                    width += max(1, f.type.bit_width // 8)
                except ValueError:
                    width += 24
            names, plain = {f.name for f in fields}, 0
            for i in range(md.num_row_groups):
                rg = md.row_group(i)
                for j in range(rg.num_columns):
                    c = rg.column(j)
                    if c.path_in_schema.split(".")[0] in names:
                        plain += c.total_uncompressed_size
            need, what = max(md.num_rows * width, plain), f"{md.num_rows:,} rows"
        else:
            need = path.stat().st_size
            what = f"a {need:,}-byte file"
    except Exception:
        return None
    if need <= EAGER_BYTES_MAX:
        return None
    from .data_quota import fmt
    return (f"data/{path.name} is too big to read whole in the app: {what}, about {fmt(need)} in memory "
            f"(at most {fmt(EAGER_BYTES_MAX)})")


def iter_frames(path: pathlib.Path, rows: int = 65536, columns=None):
    """A table in chunks of about `rows` rows, so scanning a big one keeps memory bounded — only `columns` (those it has) when given."""
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(path, pre_buffer=False)
        cols = None if columns is None else [c for c in columns if c in pf.schema_arrow.names]
        for batch in pf.iter_batches(batch_size=rows, columns=cols):
            yield batch.to_pandas()
        return
    if path.suffix == ".csv":
        import pandas as pd
        want = None if columns is None else set(columns)
        use = None if want is None else (lambda c: c in want)
        if rows is None:
            yield pd.read_csv(path, low_memory=False, usecols=use)
            return
        yield from pd.read_csv(path, chunksize=rows, low_memory=False, usecols=use)
        return
    df = read_table(path)
    yield df if columns is None else df[[c for c in columns if c in df.columns]]


def table_page(path: pathlib.Path, lo: int, hi: int, *, key: str = "", q: str = "") -> tuple[list[str], pd.DataFrame, int]:
    """(columns, rows lo..hi, total) of a table, filtered by `key` (exact) and `q` (text, case-insensitive, in its text columns)."""
    if path.suffix != ".parquet":
        return _page_chunks(path, lo, hi, key=key, q=q)
    import numpy as np
    import pandas as pd
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(path, pre_buffer=False)
    schema = pf.schema_arrow
    names = list(schema.names)
    texts = [f.name for f in schema if _is_text(f.type)]
    total, picks = 0, []
    for g in range(pf.num_row_groups):
        n = pf.metadata.row_group(g).num_rows
        idx = None
        if (key and "key" in names) or (q and texts):
            mask = np.ones(n, dtype=bool)
            if key and "key" in texts:
                mask &= _text_mask(pf, g, "key", n, lambda a: pc.equal(a, key))
            elif key and "key" in names:
                mask &= (pf.read_row_group(g, columns=["key"]).column(0).to_pandas().astype(str) == key).to_numpy()
            if q and texts:
                hit = np.zeros(n, dtype=bool)
                for c in texts:
                    hit |= _text_mask(pf, g, c, n, lambda a: pc.match_substring(a, q, ignore_case=True))
                mask &= hit
            idx = np.flatnonzero(mask)
        count = n if idx is None else len(idx)
        if count and total < hi and total + count > lo:
            a, z = max(0, lo - total), min(count, hi - total)
            picks.append((g, np.arange(a, z) if idx is None else idx[a:z]))
        total += count
    frames = [pa.table({f.name: _take_rows(pf, g, f, rows) for f in schema}).to_pandas() for g, rows in picks]
    page = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=names)
    return names, page, total


def _is_text(t) -> bool:
    import pyarrow as pa
    return pa.types.is_string(t) or pa.types.is_large_string(t) or pa.types.is_string_view(t)


def _column_batches(pf, g: int, c: str, rows: int = 65_536):
    """(offset, array) of column `c` of row group `g`, `rows` rows at a time: one batch decoded at a time."""
    off = 0
    for batch in pf.iter_batches(batch_size=rows, row_groups=[g], columns=[c], use_threads=False):
        yield off, batch.column(0)
        off += batch.num_rows


def _text_mask(pf, g: int, c: str, n: int, match):
    """`match` (an Arrow kernel) over text column `c` of row group `g`, batch by batch: n booleans, a null False."""
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    out = np.zeros(n, dtype=bool)
    for off, a in _column_batches(pf, g, c):
        if pa.types.is_string_view(a.type):
            a = a.cast(pa.string())
        out[off:off + len(a)] = pc.fill_null(match(a), False).to_numpy(zero_copy_only=False)
    return out


def _take_rows(pf, g: int, f, rows):
    """`rows` (ascending positions in row group `g`) of column `f` (a schema field), batch by batch — read no further than the last of them (the first page reads one batch per column)."""
    import numpy as np
    import pyarrow as pa
    if pa.types.is_dictionary(f.type):
        return pf.read_row_group(g, columns=[f.name]).column(0).take(pa.array(rows))
    parts = []
    for off, a in _column_batches(pf, g, f.name):
        i, j = np.searchsorted(rows, (off, off + len(a)))
        if j > i:
            parts.append(a.take(pa.array(rows[i:j] - off)))
        if j >= len(rows):
            break
    return pa.chunked_array(parts) if parts else pa.chunked_array([], type=f.type)


def _page_chunks(path: pathlib.Path, lo: int, hi: int, *, key: str = "", q: str = "") -> tuple[list[str], pd.DataFrame, int]:
    import pandas as pd
    columns, parts, total = None, [], 0
    for chunk in iter_frames(path):
        if columns is None:
            columns = [str(c) for c in chunk.columns]
        if key and "key" in chunk.columns:
            chunk = chunk[chunk["key"].astype(str) == key]
        if q:
            mask = None
            for c in chunk.columns:
                if chunk[c].dtype == object or pd.api.types.is_string_dtype(chunk[c]):
                    hit = chunk[c].astype(str).str.contains(q, case=False, na=False, regex=False)
                    mask = hit if mask is None else (mask | hit)
            if mask is not None:
                chunk = chunk[mask]
        n = len(chunk)
        if n and total < hi and total + n > lo:
            parts.append(chunk.iloc[max(0, lo - total): hi - total])
        total += n
    if columns is None:
        columns = [n for n, _ in table_columns(path)]
    return columns, (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns)), total


def file_sig(path: pathlib.Path | None) -> tuple | None:
    """What changes when a table file is rewritten: path, mtime, size."""
    if not path:
        return None
    try:
        st = path.stat()
        return str(path), st.st_mtime_ns, st.st_size
    except OSError:
        return None


WINDOW_MIN_MENUS = 10
FROM_MAX = 80
RECENT_MENUS = (10, 20, 50, 100, 200, 500, 1000)
RECENT_ROWS = (10_000, 20_000, 50_000, 100_000, 200_000, 500_000, 1_000_000, 2_000_000)
SHARE_PRESETS = (10, 25, 50, 75)
QTY_PAIRS_MAX = 200_000


def _share(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 100


def _anchor(v: Any) -> str | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        s = _menu_text(v)
    elif isinstance(v, str):
        s = v.strip()
    else:
        return None
    return s if s and len(s) <= FROM_MAX else None


def norm_window(w: Any) -> dict:
    if isinstance(w, str):
        try:
            w = json.loads(w) if w.strip() else {}
        except ValueError:
            return {}
    if not isinstance(w, dict):
        return {}
    a, kept = _anchor(w.get("from")), w.get("kept")
    if a is not None and isinstance(kept, int) and not isinstance(kept, bool) and kept > 0:
        return {"from": a, "kept": kept}
    for k in ("menus", "rows"):
        v = w.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            if k == "menus" and _share(w.get("share")):
                return {"menus": v, "share": w["share"]}
            if k == "menus" and _anchor(w.get("from")) is not None:
                return {"menus": v, "from": _anchor(w["from"])}
            if k == "rows" and w.get("cap") is True and _is_cap(v):
                return {**cap_spec(w.get("horizon")), "rows": v}
            return {k: v}
    if _share(w.get("share")):
        return {"share": w["share"]}
    if a is not None:
        return {"from": a}
    return {}


def stored_window(window: Any) -> dict:
    w = norm_window(window)
    if "from" in w and "menus" not in w and w.get("kept"):
        return {"menus": w["kept"], "from": w["from"], "kept": w["kept"]}
    return w


def window_setting(window: Any) -> dict:
    w = norm_window(window)
    if "share" in w:
        return {"share": w["share"]}
    if "from" in w:
        return {"from": w["from"]}
    return w


def _menu_order(menus: pd.DataFrame) -> tuple[pd.Series, pd.DataFrame] | None:
    """(the T=0 rows' mask, the historical menus newest first: columns menu, T (its latest), rows) — or None when the table has no T or menu column (nothing can be ranked: a window then changes nothing)."""
    if not {"T", "menu"} <= set(menus.columns):
        return None
    task = (menus["T"] == 0) & (menus["menu"] == 0)
    hist = menus.loc[~task, ["menu", "T"]]
    g = hist.groupby("menu", sort=False, dropna=True)["T"].agg(["max", "size"]).reset_index()
    g.columns = ["menu", "T", "rows"]
    return task, _rank_menus(g)


def _rank_menus(g: pd.DataFrame) -> pd.DataFrame:
    try:
        order = g.sort_values(["T", "menu"], ascending=[False, False], na_position="last", kind="mergesort")
    except TypeError:
        order = g.assign(_id=g["menu"].astype(str)).sort_values(["T", "_id"], ascending=[False, False],
                                                                na_position="last", kind="mergesort").drop(columns="_id")
    return order.reset_index(drop=True)


def _pos_int(v: Any) -> int | None:
    """A positive whole number as an int (a write-off horizon) — None for anything else: a bool, 0, a text."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return v if isinstance(v, int) and v > 0 else None


def cap_rows(current: Any = None) -> int:
    step, cur = P34_MAX_MENU_ROWS - AUTO_CAP_ROWS, _pos_int(current) or 0
    if step <= 0 or cur <= step:
        return AUTO_CAP_ROWS
    return max(step, P34_MAX_MENU_ROWS - -(-cur // step) * step)


def _is_cap(rows: int) -> bool:
    """Whether `rows` is one of the caps cap_rows gives (AUTO_CAP_ROWS, or lower by whole steps)."""
    step = P34_MAX_MENU_ROWS - AUTO_CAP_ROWS
    return rows == AUTO_CAP_ROWS or 0 < step <= rows < AUTO_CAP_ROWS and (P34_MAX_MENU_ROWS - rows) % step == 0


def needs_cap(rows: Any, current: Any = None) -> bool:
    rows = int(rows or 0)
    if rows > AUTO_CAP_ROWS or rows <= P34_MAX_MENU_ROWS // 2:
        return rows > AUTO_CAP_ROWS
    cur = _pos_int(current() if callable(current) else current) or 0
    return rows > cap_rows(cur) and rows + cur > P34_MAX_MENU_ROWS


def current_rows(folder: str | pathlib.Path) -> int | None:
    try:
        path, key = table_path(folder, "current_menu"), str(pathlib.Path(folder))
        name = "current_menu" if path else "menus"
        sig = file_sig(path or table_path(folder, "menus"))
        with _measure_lock:
            hit, scanned = _measured.get(key), _scanned.get(key)
        if hit and sig is not None and hit[0][TABLES.index(name)] == sig:
            return int((hit[1].get("current") or {}).get("rows") or 0)
        if path and path.suffix == ".parquet":
            import pyarrow.parquet as pq
            return int(pq.read_metadata(path).num_rows)
        if path:
            return int(_table_scan(path, ("key",))["rows"]) if path.suffix == ".csv" else None
        if scanned and sig is not None and scanned[0] == sig:
            return int((scanned[1].task or {}).get("rows") or 0)
    except Exception:
        pass
    return None


def cap_spec(horizon: Any = None, current: Any = None) -> dict:
    h, cap = _pos_int(horizon), {**AUTO_CAP, "rows": cap_rows(current)}
    return {**cap, "horizon": h} if h else cap


def cap_horizon(window: Any) -> int | None:
    """The write-off horizon an app's cap ranks the menus by (cap_spec) — None for any other window, and for a cap without one."""
    w = window if isinstance(window, dict) else {}
    return _pos_int(w.get("horizon")) if w.get("cap") is True else None


def unsettled(T: Any, horizon: Any):
    return _late(T, horizon, exact=True)


def _late(T: Any, horizon: Any, exact: bool):
    import numpy as np
    import pandas as pd
    t = pd.to_numeric(pd.Series(T, copy=False), errors="coerce").to_numpy(dtype="float64")
    h = _pos_int(horizon)
    if not h:
        return np.zeros(len(t), dtype=bool)
    with np.errstate(invalid="ignore"):
        return (~np.isnan(t) & (t != 0) if exact else np.isfinite(t)) & (t + h > 0)


def settled_order(T: Any, horizon: Any):
    import numpy as np
    late = _late(T, horizon, exact=False)
    if not late.any() or late.all():
        return None
    return np.concatenate([np.flatnonzero(~late), np.flatnonzero(late)[::-1]])


def _ranked_for(order: pd.DataFrame, win: dict) -> pd.DataFrame:
    """`order` (_rank_menus's: menu, T, rows — newest first) as the window `win` takes it: re-ranked by settled_order for the app's cap with a write-off horizon, else the same frame."""
    h = cap_horizon(win)
    perm = settled_order(order["T"], h) if h and len(order) else None
    return order if perm is None else order.iloc[perm].reset_index(drop=True)


def _kept_span(order: pd.DataFrame, k: int, ranked: bool) -> dict:
    if not ranked or k <= 0:
        return _span(order, k)
    kept = _rank_menus(order.iloc[:k])
    return _span(kept, len(kept))


def settled_left_out(order: pd.DataFrame, k: int, horizon: Any) -> dict | None:
    import numpy as np
    import pandas as pd
    n = len(order)
    if k >= n:
        return None
    late = unsettled(order["T"], horizon)
    kept = np.zeros(n, dtype=bool)
    kept[:max(0, k)] = True
    gone = ~late & ~kept
    if not gone.any():
        return None
    t = pd.to_numeric(order["T"], errors="coerce").to_numpy(dtype="float64")
    have = set(t[~late & kept & np.isfinite(t)].tolist())
    lost = set(t[gone & np.isfinite(t)].tolist()) - have
    return {"menus": int(gone.sum()), "dates": len(lost)}


def held_out(n: int) -> int:
    n = int(n or 0)
    return 0 if n < 5 else min(max(int(round(0.4 * n)), 2), n - 3)


class DateTally:

    def __init__(self, horizon: Any = None):
        self.horizon = _pos_int(horizon)
        self.settled: set = set()
        self.labelled: set = set()
        self.settled_menus: set = set()
        self.late_menus: set = set()
        self.first_late: float | None = None

    def add(self, frame: pd.DataFrame | None) -> None:
        import numpy as np
        if frame is None or not len(frame) or not {"T", "menu"} <= set(frame.columns):
            return
        menu = frame["menu"]
        t = pd_numeric(frame["T"])
        ok = np.isfinite(t) & ~((t == 0) & (menu == 0).to_numpy(dtype=bool, na_value=False))
        late = unsettled(t, self.horizon)
        keep = ok & ~late
        self.settled.update(np.unique(t[keep]).tolist())
        if "profit" in frame.columns:
            self.labelled.update(np.unique(t[keep & frame["profit"].notna().to_numpy()]).tolist())
        has_id = menu.notna().to_numpy()
        ids = menu.to_numpy()
        self.settled_menus.update(_distinct(ids[keep & has_id]))
        self.late_menus.update(_distinct(ids[late & has_id]))
        lt = t[ok & late]
        if len(lt):
            low = float(lt.min())
            self.first_late = low if self.first_late is None else min(self.first_late, low)

    def counts(self) -> dict:
        dates = sorted(self.settled, reverse=True)
        held = held_out(len(dates))
        out = {"settled": len(dates), "labelled": len(self.labelled), "held_out": held,
               "newest_labelled": sum(1 for d in dates[:held] if d in self.labelled),
               "settled_menus": len(self.settled_menus), "unsettled_menus": len(self.late_menus)}
        if self.horizon:
            out["horizon"] = self.horizon
        if dates:
            out["newest"], out["oldest"] = _nz(dates[0]), _nz(dates[-1])
        if self.late_menus and self.first_late is not None:
            out["unsettled_first_T"] = _nz(self.first_late)
        return out


def pd_numeric(s: Any):
    import pandas as pd
    return pd.to_numeric(s, errors="coerce").to_numpy(dtype="float64")


def _distinct(values) -> list:
    """The distinct values of a numpy array of menu ids, as plain Python values (a set's members)."""
    import pandas as pd
    return [_nz(v) for v in pd.unique(values)] if len(values) else []


def date_counts(menus: pd.DataFrame | None, horizon: Any = None) -> dict | None:
    """DateTally's counts of a request's whole Menus table (None: no table, or one without T and menu)."""
    if menus is None or not {"T", "menu"} <= set(menus.columns):
        return None
    tally = DateTally(horizon)
    tally.add(menus)
    return tally.counts()


def _id_number(s: Any) -> float | None:
    try:
        f = float(s)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _from_take(win: dict, ids) -> int | None:
    want = win.get("from")
    if want is None or ids is None:
        return None
    ids = list(ids)
    try:
        return ids.index(want) + 1
    except ValueError:
        pass
    w = _id_number(want)
    nums = [_id_number(i) for i in ids]
    if w is None or not nums or any(x is None for x in nums) or any(a <= b for a, b in zip(nums, nums[1:])):
        return None
    if not nums[-1] < w < nums[0]:
        return None
    return sum(1 for x in nums if x > w)


def from_missing(window: Any, ids) -> bool:
    win = norm_window(window)
    return "from" in win and "menus" not in win and ids is not None and len(ids) > 0 \
        and _from_take(win, ids) is None


def _window_take(window: Any, sizes, ids=None) -> tuple[int, int]:
    win, n = norm_window(window), len(sizes)
    if "menus" in win:
        k = min(n, win["menus"])
        return k, k
    if "from" in win:
        raw = _from_take(win, ids)
        if raw is None:
            raw = min(n, win["kept"]) if win.get("kept") else n
        return min(n, max(raw, WINDOW_MIN_MENUS)), raw
    if "rows" in win or "share" in win:
        import numpy as np
        cs = np.cumsum(np.asarray(sizes, dtype="int64"))
        limit = win["rows"] if "rows" in win else (int(cs[-1]) * win["share"] // 100 if n else 0)
        raw = int(np.searchsorted(cs, limit, side="right"))
        return min(n, max(raw, WINDOW_MIN_MENUS)), raw
    return n, n


def window_menus(window: Any, sizes, ids=None) -> int:
    return _window_take(window, sizes, ids)[0]


def _order_ids(order: pd.DataFrame) -> list[str]:
    return [_menu_text(x) for x in order["menu"].tolist()]


def _menu_text(v: Any) -> str:
    v = _nz(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _span(order: pd.DataFrame, k: int) -> dict:
    if k <= 0 or not len(order):
        return {}
    first, last = order.iloc[0], order.iloc[min(k, len(order)) - 1]
    return {"history_first": _menu_text(first["menu"]), "history_first_T": _nz(first["T"]),
            "history_last": _menu_text(last["menu"]), "history_last_T": _nz(last["T"])}


def _without_menus(menus: pd.DataFrame, drop_menus: Any) -> pd.DataFrame:
    """`menus` without the historical rows of the menus `drop_menus` names (ids as the frame holds them) — the same frame when it holds none of them; T=0 rows (menu 0) and rows without a menu id stay."""
    if not drop_menus or "menu" not in menus.columns:
        return menus
    gone = menus["menu"].isin(list(drop_menus))
    if "T" in menus.columns:
        gone &= ~((menus["T"] == 0) & (menus["menu"] == 0))
    return menus[~gone] if gone.any() else menus


def window_history(menus: pd.DataFrame | None, window: Any, stats: dict | None = None,
                   drop_menus: Any = None, horizon: Any = None) -> pd.DataFrame | None:
    if drop_menus and menus is not None and len(menus):
        return _without_menus(window_history(menus, window, stats, horizon=horizon), drop_menus)
    win = norm_window(window)
    if menus is None or not len(menus):
        return menus
    if not win:
        if isinstance(stats, dict):
            o = _menu_order(menus)
            if o is not None:
                stats.update(_span(o[1], len(o[1])))
        return menus
    o = _menu_order(menus)
    if o is None:
        return menus
    task, ranked = o
    order = _ranked_for(ranked, win)
    ids = _order_ids(order) if "from" in win and "menus" not in win else None
    k = window_menus(win, order["rows"].to_numpy(), ids)
    if isinstance(stats, dict):
        stats.update(menus_total=int(len(order)), rows_total=int((~task).sum()),
                     **_kept_span(order, k, order is not ranked))
        if ids is not None and from_missing(win, ids):
            stats["from_missing"] = True
        left = settled_left_out(order, k, cap_horizon(win) or horizon)
        if left:
            stats["settled_left_out"] = left
    if k >= len(order):
        return menus
    keep = task | menus["menu"].isna() | menus["menu"].isin(order["menu"].iloc[:k])
    return menus[keep]


def request_counts(menus: pd.DataFrame | None, sales: pd.DataFrame | None) -> dict:
    out = {"history_menus": 0, "history_rows": 0, "labeled_rows": 0, "current_rows": 0,
           "sales_rows": int(len(sales)) if sales is not None else 0}
    if menus is not None and len(menus):
        if {"T", "menu"} <= set(menus.columns):
            task = (menus["T"] == 0) & (menus["menu"] == 0)
            hist = ~task
            out.update(history_rows=int(hist.sum()), current_rows=int(task.sum()),
                       history_menus=int(menus["menu"][hist].nunique()))
            if "profit" in menus.columns:
                out["labeled_rows"] = int((menus["profit"].notna() & hist).sum())
        else:
            out["history_rows"] = int(len(menus))
    return out


def norm_policy(v: Any) -> str:
    return "observed" if isinstance(v, str) and v.strip().lower() == "observed" else "all"


def policy_of(b: dict | None) -> str:
    """The business's outcome policy (businesses.label_policy, set on the Data tab — label_policy.py), normalised."""
    return norm_policy((b or {}).get("label_policy"))


def norm_blank(v: Any) -> list[str]:
    from .labels import METHOD_ID, METHODS_MAX
    if isinstance(v, str):
        if not v.strip():
            return []
        try:
            v = json.loads(v)
        except ValueError:
            return []
    if not isinstance(v, (list, tuple, set, frozenset)):
        return []
    out = sorted({x.strip() for x in v if isinstance(x, str) and METHOD_ID.match(x.strip())})
    return out[:METHODS_MAX]


def blank_of(b: dict | None) -> list[str]:
    return norm_blank((b or {}).get("label_blank"))


def risk_of(b: dict | None) -> dict:
    raw = (b or {}).get("label_risk")
    if not raw:
        return {}
    from . import risk_cut
    return risk_cut.norm(raw)


def _risk_arg(b: dict | None, risk: Any) -> dict:
    """A caller's `risk` argument resolved: None — the business's (risk_of); else that setting, normalised."""
    if risk is None:
        return risk_of(b)
    from . import risk_cut
    return risk_cut.norm(risk)


def _risk_cut(risk: Any, folder: Any = None) -> Any:
    if risk is None:
        return None
    if hasattr(risk, "blank") and hasattr(risk, "gone"):
        return risk
    from . import risk_cut
    setting = risk_cut.norm(risk)
    return risk_cut.Cut(setting, folder) if setting else None


def _blank_ids(blank: Any) -> list[str]:
    if isinstance(blank, str):
        return norm_blank(blank)
    if not isinstance(blank, (list, tuple, set, frozenset)):
        return []
    return sorted({str(x).strip() for x in blank if isinstance(x, str) and str(x).strip()})


def _method_hits(col: Any, ids: list[str]):
    """Each value of a method column (label_method / sale_method) as its index in `ids` (−1: not one of them) — one factorize: a 2M-row text column is read once, never copied as text."""
    import numpy as np
    import pandas as pd
    codes, uniques = pd.factorize(col if isinstance(col, pd.Series) else pd.Series(col), use_na_sentinel=True)
    lut = np.full(len(uniques) + 1, -1, dtype="int16")
    at = {m: i for i, m in enumerate(ids)}
    for i, u in enumerate(uniques):
        lut[i] = at.get(str(u).strip(), -1)
    return lut[codes]


def label_codes(col: Any):
    """Each value of a provenance column (label_source / sale_source) as its class's index in LABEL_CLASSES, or 4 (unstated) for a blank, a missing value or a word outside the four — case and spaces ignored."""
    import numpy as np
    import pandas as pd
    codes, uniques = pd.factorize(col if isinstance(col, pd.Series) else pd.Series(col), use_na_sentinel=True)
    lut = np.full(len(uniques) + 1, len(LABEL_CLASSES), dtype="int8")
    for i, u in enumerate(uniques):
        w = str(u).strip().lower()
        if w in LABEL_CLASSES:
            lut[i] = LABEL_CLASSES.index(w)
    return lut[codes]


def label_request(menus: pd.DataFrame | None, sales: pd.DataFrame | None, policy: Any = None,
                  stats: dict | None = None, blank: Any = (), risk: Any = None, *, reasons: list | None = None,
                  balance=None, source: int = 0) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    import numpy as np
    why = None
    policy = norm_policy(policy)
    ids = _blank_ids(blank)
    cut = _risk_cut(risk)
    if cut is not None and not (getattr(cut, "active", False) or getattr(cut, "counting", False)):
        cut = None
    n_cls = len(LABEL_CLASSES)
    labels = {c: 0 for c in (*LABEL_CLASSES, UNSTATED, NO_OUTCOME)}
    sales_labels = {c: 0 for c in (*LABEL_CLASSES, UNSTATED)}
    blanked: dict[str, Any] = {"speculated": 0, "unstated": 0, "sales": 0}
    if ids:
        blanked.update(methods={m: 0 for m in ids}, method_sales={m: 0 for m in ids})
    if cut is not None and cut.active:
        blanked["risk"] = 0
    if menus is not None:
        if cut is not None and cut.refs and len(menus):
            gone = cut.gone(menus)
            if gone.any():
                menus = menus[~gone]
        cols = set(menus.columns)
        n = len(menus)
        hist = (~((menus["T"] == 0) & (menus["menu"] == 0))).to_numpy() if {"T", "menu"} <= cols \
            else np.ones(n, dtype=bool)
        lab = (menus["profit"].notna().to_numpy() & hist) if "profit" in cols else np.zeros(n, dtype=bool)
        codes = label_codes(menus["label_source"]) if "label_source" in cols and n else \
            np.full(n, n_cls, dtype="int8")
        if isinstance(reasons, list):
            why = np.zeros(n, dtype=np.int8)
        if policy == "observed" and lab.any():
            spec, unst = lab & (codes == LABEL_CLASSES.index("speculated")), lab & (codes == n_cls)
            drop = spec | unst
            if drop.any():
                blanked.update(speculated=int(spec.sum()), unstated=int(unst.sum()))
                menus["profit"] = menus["profit"].where(~drop)
                lab = lab & ~drop
                if why is not None:
                    why[drop] = 1
        if ids and lab.any() and "label_method" in cols:
            hit = _method_hits(menus["label_method"], ids)
            drop = lab & (hit >= 0)
            if drop.any():
                per = np.bincount(hit[drop], minlength=len(ids))
                blanked["methods"] = {m: int(per[i]) for i, m in enumerate(ids)}
                menus["profit"] = menus["profit"].where(~drop)
                lab = lab & ~drop
                if why is not None:
                    why[drop] = 2
        if cut is not None and (cut.judges or cut.counting) and lab.any():
            drop = cut.blank(menus, lab, codes)
            if drop.any():
                blanked["risk"] = int(drop.sum())
                menus["profit"] = menus["profit"].where(~drop)
                lab = lab & ~drop
                if why is not None:
                    why[np.asarray(drop, dtype=bool)] = 3
        for i, c in enumerate(LABEL_CLASSES):
            labels[c] = int((lab & (codes == i)).sum())
        labels[UNSTATED] = int((lab & (codes == n_cls)).sum())
        labels[NO_OUTCOME] = int((hist & ~lab).sum())
        if balance is not None and not balance.broken:
            try:
                balance.add(menus)
            except Exception as e:
                balance.broken = f"{type(e).__name__}: {e}"
        for c in NOT_SENT:
            if c in cols:
                del menus[c]
        if source:
            said = lab & ~(menus["T"] == 0).to_numpy(dtype=bool, na_value=False) if "T" in cols else lab
            words = (*PROFIT_SOURCES[:-1], OWN_SOURCE) if source == 2 else PROFIT_SOURCES
            menus[PROFIT_SOURCE] = np.array([*words, None], dtype=object)[np.where(said, codes, n_cls)]
    if sales is not None:
        if cut is not None and cut.refs and len(sales):
            gone = cut.sales_gone(sales)
            if gone.any():
                sales = sales[~gone]
        n = len(sales)
        codes = label_codes(sales["sale_source"]) if "sale_source" in sales.columns and n else \
            np.full(n, n_cls, dtype="int8")
        if policy == "observed" and n:
            spec = codes == LABEL_CLASSES.index("speculated")
            if spec.any():
                blanked["sales"] = int(spec.sum())
                sales, codes = sales[~spec], codes[~spec]
        if ids and len(sales) and "sale_method" in sales.columns:
            hit = _method_hits(sales["sale_method"], ids)
            drop = (hit >= 0) & (codes == LABEL_CLASSES.index("speculated"))
            if drop.any():
                per = np.bincount(hit[drop], minlength=len(ids))
                blanked["method_sales"] = {m: int(per[i]) for i, m in enumerate(ids)}
                sales, codes = sales[~drop], codes[~drop]
        if cut is not None and cut.judges and len(sales):
            drop = cut.sales_drop(sales, codes)
            if drop.any():
                sales, codes = sales[~drop], codes[~drop]
        for i, c in enumerate(LABEL_CLASSES):
            sales_labels[c] = int((codes == i).sum())
        sales_labels[UNSTATED] = int((codes == n_cls).sum())
        for c in SALE_COLS:
            if c in sales.columns:
                del sales[c]
    if isinstance(stats, dict):
        stats.update(labels=labels, sales_labels=sales_labels, policy=policy, blanked=blanked)
        if cut is not None and cut.active:
            stats["risk"] = cut.sent()
    if isinstance(reasons, list):
        reasons.append(why if why is not None else np.zeros(0 if menus is None else len(menus), dtype=np.int8))
    return menus, sales


def _history_index(folder: str | pathlib.Path):
    p = table_path(folder, "menus")
    if not p:
        return None
    key, sig = str(pathlib.Path(folder)), file_sig(p)
    with _measure_lock:
        hit, scanned, ranked = _measured.get(key), _scanned.get(key), _ranked.get(key)
    if hit and hit[2] is not None and hit[0][0] == sig:
        return hit[2]["sizes"], hit[2].get("ids")
    if scanned and scanned[0] == sig and scanned[1].index is not None:
        return scanned[1].index["sizes"], scanned[1].index["ids"]
    if ranked and ranked[0] == sig:
        return ranked[1]
    if p.suffix not in (".parquet", ".csv"):
        return None
    try:
        order = _menu_scan(p)
    except Exception:
        return None
    if order is None:
        return None
    out = order["rows"].to_numpy(dtype="int64"), _order_ids(order)
    if sig is not None:
        with _measure_lock:
            if len(_ranked) > 500:
                _ranked.clear()
            _ranked[key] = (sig, out)
    return out


def _history_sizes(folder: str | pathlib.Path):
    """Each historical menu's rows, newest first (`_history_index`'s) — None: no table, or nothing to rank."""
    hit = _history_index(folder)
    return hit[0] if hit else None


def resolve_window(folder: str | pathlib.Path, window: Any, horizon: Any = None) -> dict:
    win = norm_window(window)
    try:
        hit = _history_index(folder)
    except Exception:
        return win
    if hit is None or not len(hit[0]):
        return win
    sizes, ids = hit
    if "share" in win and "menus" not in win:
        win = {"menus": window_menus(win, sizes), "share": win["share"]}
    elif "from" in win and "menus" not in win and ids is not None:
        win = _from_resolved(win, sizes, ids)
    return _capped(win, sizes, ids, horizon, lambda: current_rows(folder))


def _from_resolved(win: dict, sizes, ids) -> dict:
    if from_missing(win, ids):
        return {"menus": window_menus(win, sizes, ids)} if win.get("kept") else {}
    return {"menus": window_menus(win, sizes, ids), "from": win["from"]}


def context_window(folder: str | pathlib.Path, window: Any) -> dict:
    win = norm_window(window)
    if "from" in win and "menus" not in win:
        try:
            hit = _history_index(folder)
        except Exception:
            hit = None
        if hit is not None and len(hit[0]) and hit[1] is not None and from_missing(win, hit[1]):
            return _from_resolved(win, hit[0], hit[1])
    return window_setting(win)


def anchor_resolved(folder: str | pathlib.Path, window: Any) -> dict:
    win = norm_window(window)
    if "from" not in win or "menus" in win:
        return win
    try:
        hit = _history_index(folder)
    except Exception:
        return win
    if hit is None or not len(hit[0]) or hit[1] is None:
        return win
    return _from_resolved(win, hit[0], hit[1])


def from_state(folder: str | pathlib.Path, window: Any) -> dict | None:
    win = norm_window(window)
    if "from" not in win:
        return None
    try:
        hit = _history_index(folder)
    except Exception:
        return None
    if hit is None or not len(hit[0]) or hit[1] is None:
        return None
    sizes, ids = hit
    probe = {k: v for k, v in win.items() if k != "menus"}
    k, raw = _window_take(probe, sizes, ids)
    return {"menus": int(k), "raw": int(raw), "total": int(len(sizes)), "missing": from_missing(probe, ids)}


def _capped(win: dict, sizes, ids=None, horizon: Any = None, current: Any = None) -> dict:
    if win.get("cap") or not needs_cap(sizes[:window_menus(win, sizes, ids)].sum(), current):
        return win
    return cap_spec(None if win else horizon, current() if callable(current) else current)


def capped(folder: str | pathlib.Path, window: Any, horizon: Any = None) -> dict:
    win = norm_window(window)
    try:
        hit = _history_index(folder)
    except Exception:
        return win
    return win if hit is None or not len(hit[0]) else \
        _capped(win, hit[0], hit[1], horizon, lambda: current_rows(folder))


def _nz(v: Any) -> Any:
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if hasattr(v, "item"):
        try:
            return _nz(v.item())
        except (ValueError, AttributeError):
            pass
    return v


MEASURE_COLS = {"menus": ("T", "menu", "key", "qty", "profit"), "current_menu": ("key", "qty", "profit"),
                "sales": ("key", "T")}
_measured: dict[str, tuple[tuple, dict, dict | None]] = {}
_measure_lock = threading.Lock()
_measure_gate = threading.Lock()
GATE_WAIT_S = 30.0


def _fresh(folder: str | pathlib.Path, key: str) -> tuple[tuple, tuple | None]:
    """(the table files' signatures now, the measurement in memory when it was made from exactly these files)."""
    sig = (*(file_sig(table_path(folder, n)) for n in TABLES), _grouping_manifest_sig(folder))
    with _measure_lock:
        hit = _measured.get(key)
    return sig, (hit if hit and hit[0] == sig else None)


def measure(folder: str | pathlib.Path, *, force: bool = False, window: Any = None, bid: str | None = None,
            grouping_wait: bool = False, horizon: Any = None) -> dict:
    """Statistics the dashboard shows next to the robot's own report — recomputed only when one of the table files changed (or `force`); otherwise the last result, stamped now."""
    key = str(pathlib.Path(folder))
    hit = None if force else _fresh(folder, key)[1]
    if hit is None:
        gated = _measure_gate.acquire(timeout=GATE_WAIT_S)
        try:
            sig, hit = _fresh(folder, key)
            if force or hit is None:
                out = _measure(folder)
                idx = out.pop("_index", None)
                with _measure_lock:
                    if len(_measured) > 500:
                        _measured.clear()
                    _measured[key] = (sig, out, idx)
                out, hit = dict(out), None
        finally:
            if gated:
                _measure_gate.release()
    if hit is not None:
        out, idx = {**hit[1], "measured_at": time.time()}, hit[2]
    win = norm_window(window)
    blk = _unsettled_block(folder, bid, horizon) if (bid or horizon is not None) and out.get("history") else None
    if blk is not None and not blk.get("horizon"):
        blk = None
    hz = (blk or {}).get("horizon") if idx is not None else None
    if hz:
        try:
            out["history"] = {**out["history"], **_unsettled_split(idx, slice(None), hz)}
            if out.get("recent"):
                out["recent"] = _recent_split(idx, out["recent"], hz)
        except Exception as e:
            hz, blk = None, None
            events.emit("error", f"splitting the measured history into settled and unsettled menus failed: "
                                 f"{type(e).__name__}: {e}"[:600], business_id=bid)
    if blk is not None:
        out["unsettled"] = blk
    if win and idx is not None and out.get("history"):
        out["window"] = {"spec": win, "history": _window_counts_marked(idx, win, hz),
                         "menus_total": int(len(idx["sizes"])), "rows_total": int(out["history"].get("rows") or 0)}
    cur = (out.get("current") or {}).get("rows")
    cw = _capped(win, idx["sizes"], idx.get("ids"), current=cur) \
        if idx is not None and out.get("history") and len(idx["sizes"]) else {}
    if cw.get("cap") and not win:
        cw = cap_spec(_horizon_for(horizon, bid, win), cur)
    if cw.get("cap"):
        out["capped"] = {"history": _window_counts_marked(idx, cw, hz), "menus_total": int(len(idx["sizes"])),
                         **({"horizon": cw["horizon"]} if cw.get("horizon") else {})}
    trend = history_trend(bid, out["history"].get("menus")) if bid and out.get("history") else None
    if trend:
        out["history_trend"] = trend
    grouping = _grouping(bid, folder, out, wait=grouping_wait) if bid else None
    if grouping:
        out["grouping"] = grouping
    reference = _reference(bid, folder) if bid else None
    if reference:
        out["reference_groups"] = reference
    competition = _competition(bid, folder) if bid else None
    if competition:
        out["competition"] = competition
    goods = _goods(bid, folder) if bid else None
    if goods:
        out["goods"] = goods
    if out.get("window") or out.get("capped") or trend or grouping or competition or goods or hz or reference:
        out["readiness"] = readiness(out)
    return out


def _window_counts_marked(idx: dict, window: Any, horizon: Any) -> dict:
    if horizon:
        try:
            return _window_counts(idx, window, horizon)
        except Exception as e:
            events.emit("error", f"splitting a window's counts into settled and unsettled menus failed: "
                                 f"{type(e).__name__}: {e}"[:600])
    return _window_counts(idx, window)


def _unsettled_block(folder: str | pathlib.Path, bid: str | None, horizon: Any = None) -> dict | None:
    try:
        from . import unsettled as us
        b = db.business(bid) if bid else None
        anchor = us.anchor_of(folder)
        blk = us.info(b, anchor)
        h = _pos_int(horizon) if horizon is not None else blk.get("horizon")
        if h != blk.get("horizon"):
            blk = {**blk, "horizon": h, "anchor": anchor if h else None, "t_hours": us.t_hours(b) if h else None,
                   "learned": us.learned(b) if h else False}
        return blk
    except Exception:
        return None


def _recent_split(idx: dict, recent: dict, horizon: Any) -> dict:
    out: dict = {}
    try:
        qctx = _qty_ctx(idx, _pos_int(horizon)) if _pos_int(horizon) else None
    except Exception:
        qctx = None
    for kind, per in (recent or {}).items():
        out[kind] = {}
        for key, counts in (per or {}).items():
            try:
                n = float(key)
                spec = {kind: int(n) if kind in ("menus", "rows") else (int(n) if n.is_integer() else n)}
                out[kind][key] = {**counts, **_unsettled_split(idx, _window_sel(idx, spec)[2], horizon,
                                                               qty=qctx is not None, qctx=qctx)}
            except Exception:
                out[kind][key] = counts
    return out


def _grouping_manifest_sig(folder: str | pathlib.Path) -> tuple | None:
    """The signature of data/line_items.manifest.json (the grouping kit's record of a build) — None without one."""
    try:
        return file_sig(pathlib.Path(folder) / "data" / "line_items.manifest.json")
    except Exception:
        return None


def _grouping(bid: str, folder: str | pathlib.Path, m: dict, wait: bool = False) -> dict | None:
    try:
        from . import grouping_check
        return grouping_check.check(bid, folder, frames=m, **({"wait": True} if wait else {}))
    except Exception:
        return None


def _reference(bid: str, folder: str | pathlib.Path) -> dict | None:
    try:
        from . import grouping_check
        return grouping_check.reference_check(bid, folder)
    except Exception:
        return None


def _reference_refusals(b: dict, have: list[dict] | None = None) -> list[dict]:
    try:
        from . import grouping_check
        r = grouping_check.reference_refusal(b, b.get("folder"))
    except Exception:
        return []
    if not r or any((h or {}).get("code") == r["code"] for h in have or []):
        return []
    return [r]


def _competition(bid: str, folder: str | pathlib.Path) -> dict | None:
    """competition_check.check for the business — None when it has nothing to say (no reconstructed outcomes) or cannot run."""
    try:
        from . import competition_check
        return competition_check.check(bid, folder)
    except Exception:
        return None


def _goods(bid: str, folder: str | pathlib.Path) -> list[dict]:
    """The goods check's readiness rows for the business — [] before its first answer."""
    try:
        from . import goods_check
        return goods_check.readiness_rows({"id": bid, "folder": str(folder)})
    except Exception:
        return []


def _grouping_fp(b: dict) -> str:
    try:
        from . import grouping_check
        return grouping_check.built_fingerprint(b)
    except Exception:
        return ""


def _grouping_extra(folder: str | pathlib.Path) -> dict:
    """The key columns the grouping check counts beside MEASURE_COLS — only for a folder that holds the kit's record of a build ({} otherwise: every other business's read is the one it was)."""
    try:
        from . import grouping_check
        return dict(grouping_check.EXTRA_COLS) if grouping_check.has_manifest(folder) else {}
    except Exception:
        return {}


GROUPING_SHAPE_COLS = ("T", "menu", "key", "qty")
_grouping_shapes: dict[str, tuple[tuple, dict]] = {}


def _grouping_measure(out: dict, folder: str | pathlib.Path, mp: pathlib.Path | None, wanted: bool) -> None:
    out["grouping_shape"] = {}
    try:
        from . import grouping_check, line_items
        key, sig = str(pathlib.Path(folder)), file_sig(mp)
        with _measure_lock:
            hit = _grouping_shapes.get(key)
        shape = dict(hit[1]) if sig is not None and hit and hit[0] == sig else None
        if wanted:
            facts, measured_shape = grouping_check.read_grouping(folder, line_items.read_manifest(folder))
            if facts:
                out["grouping_tables"] = facts
            if shape is None:
                shape = measured_shape
        if shape is None and mp is not None and not eager_refusal(mp, GROUPING_SHAPE_COLS):
            shape = _history_shape(mp)
        if sig is not None and shape is not None:
            with _measure_lock:
                if len(_grouping_shapes) > 500:
                    _grouping_shapes.clear()
                _grouping_shapes[key] = (sig, dict(shape))
        out["grouping_shape"] = shape or {}
    except Exception:
        pass


def _history_shape(path: pathlib.Path) -> dict:
    from . import grouping_check
    if not {"menu", "key"} <= {n for n, _ in table_columns(path)}:
        return {}

    def historical():
        for f in _batches(path, GROUPING_SHAPE_COLS):
            if "T" in f.columns:
                task = ((f["T"] == 0) & (f["menu"] == 0)).to_numpy()
                if task.any():
                    f = f[~task]
            yield f

    count = grouping_check.ShapeCount()
    for f in historical():
        if not count.add(f):
            break
    res = count.result()
    if res is not None:
        return res
    import pandas as pd
    del count
    parts: list = []
    for f in historical():
        f = f[f["menu"].notna() & f["key"].notna()]
        if len(f):
            parts.append(pd.DataFrame({c: _coded(f[c]) for c in ("menu", "key", "qty") if c in f.columns}))
        del f
    return grouping_check.shape({"hist": pd.concat(parts, ignore_index=True)}) if parts else {}


def _coded(col):
    import pandas as pd
    codes, u = pd.factorize(col, use_na_sentinel=False)
    return _hashes(u)[codes]


def _columns(path: pathlib.Path | None) -> list[tuple[str, bool]]:
    try:
        return table_columns(path) if path else []
    except Exception:
        return []


SCAN_ROWS = 262_144
CSV_WHOLE_BYTES = 64 << 20
DISTINCT_EXACT = 8_000_000
HASH_TEXTS = 16_384
_scanned: dict[str, tuple[tuple, "_Scanned"]] = {}
_ranked: dict[str, tuple[tuple, tuple]] = {}


def history_ranked(folder: str | pathlib.Path) -> bool:
    try:
        p = table_path(folder, "menus")
        if not p or p.suffix not in (".parquet", ".csv"):
            return True
        key, sig = str(pathlib.Path(folder)), file_sig(p)
        if sig is None:
            return False
        with _measure_lock:
            hit, scanned, ranked = _measured.get(key), _scanned.get(key), _ranked.get(key)
        return bool((hit and hit[2] is not None and hit[0][0] == sig) or (ranked and ranked[0] == sig) or
                    (scanned and scanned[0] == sig and scanned[1].index is not None))
    except Exception:
        return False


class _Unreadable(Exception):
    """A table that cannot be read (half-written): counted as absent, as load() reads it."""


def _batches(path: pathlib.Path, columns):
    """iter_frames(path, SCAN_ROWS, columns), raising _Unreadable where a batch cannot be read — a fault of the counting itself is never taken for an unreadable table."""
    rows = SCAN_ROWS
    try:
        if path.suffix == ".csv" and path.stat().st_size <= CSV_WHOLE_BYTES:
            rows = None
    except OSError:
        pass
    it = iter_frames(path, rows, columns=columns)
    while True:
        try:
            f = next(it)
        except StopIteration:
            return
        except Exception as e:
            raise _Unreadable(f"{type(e).__name__}: {e}") from e
        yield f


def _hashes(values):
    import numpy as np
    import pandas as pd
    values = getattr(values, "array", values)
    if len(values) > HASH_TEXTS and isinstance(getattr(values, "dtype", None), pd.StringDtype):
        return np.concatenate([_hashes(values[i:i + HASH_TEXTS]) for i in range(0, len(values), HASH_TEXTS)])
    a = np.asarray(values)
    if a.dtype.kind in "biu":
        return pd.util.hash_array(a.astype("int64"), categorize=False)
    if a.dtype.kind == "f":
        a = a.astype("float64") + 0.0
        whole = np.zeros(len(a), dtype=bool)
        finite = np.isfinite(a)
        whole[finite] = (np.mod(a[finite], 1) == 0) & (np.abs(a[finite]) < 2.0 ** 63)
        out = np.empty(len(a), dtype="uint64")
        out[whole] = pd.util.hash_array(a[whole].astype("int64"), categorize=False)
        out[~whole] = pd.util.hash_array(a[~whole], categorize=False)
        return out
    try:
        return pd.util.hash_array(a if a.dtype == object else np.asarray(values, dtype=object))
    except TypeError:
        return pd.util.hash_array(_hashable(values))


def _hashable(values):
    import numpy as np
    import pandas as pd
    return np.array([v if pd.api.types.is_scalar(v) else str(v) for v in values], dtype=object)


class _Distinct:

    def __init__(self):
        self.parts: list = []
        self.n = self.held = self.shift = 0

    def add(self, s) -> None:
        u = s.dropna().unique()
        if not len(u):
            return
        h = _hashes(u)
        if self.shift:
            h = h[h < self._cut()]
        self.parts.append(h)
        self.n += len(h)
        if self.n > max(2 * self.held, 1 << 20):
            self._fold()

    def _cut(self):
        import numpy as np
        return np.uint64(1 << (64 - self.shift))

    def _fold(self) -> None:
        import numpy as np
        u = np.unique(np.concatenate(self.parts)) if self.parts else np.empty(0, dtype="uint64")
        while len(u) > DISTINCT_EXACT:
            self.shift += 1
            u = u[u < self._cut()]
        self.parts, self.n, self.held = [u], len(u), len(u)

    def count(self) -> int:
        self._fold()
        return int(self.n) << self.shift


class _Groups:
    """Per-group counts (and a latest T) added a batch at a time: each batch's groupby kept, then folded into one frame — the groups in the order they first appeared — as they pile up."""

    def __init__(self, aggs: dict):
        self.aggs, self.parts, self.rows, self.held = aggs, [], 0, 0

    def add(self, g) -> None:
        if len(g):
            self.parts.append(g)
            self.rows += len(g)
            if self.rows > max(2 * self.held, 1 << 16):
                self.frame()

    def frame(self):
        """The groups so far, one row each (None: none yet)."""
        import pandas as pd
        if not self.parts:
            return None
        if len(self.parts) > 1:
            cat = pd.concat(self.parts)
            levels = 0 if cat.index.nlevels == 1 else list(range(cat.index.nlevels))
            self.parts = [cat.groupby(level=levels, sort=False).agg(self.aggs)]
        self.rows = self.held = len(self.parts[0])
        return self.parts[0]


def _extreme(a, b, pick):
    """The smaller (pick=min) or larger (max) of a scan's value so far and a batch's — a missing one (None, NaN) aside."""
    b = _nz(b)
    if b is None:
        return a
    return b if a is None else pick(a, b)


class _HistoryScan:

    def __init__(self, cols):
        self.cols = set(cols)
        self.rows = self.labeled = self.bad = 0
        self.keys, self.qtys = _Distinct(), _Distinct()
        self.T_min = self.T_max = None
        self.per_qty, self.loose_qty = _Groups({"n": "sum"}), _Groups({"n": "sum"})
        self.menus = _Groups({"T": "max", "rows": "sum", "lab": "sum", "bad": "sum"})
        self.pairs: _Groups | None = _Groups({"n": "sum"})
        self.loose_rows = self.loose_labeled = self.loose_bad = 0
        self.loose_T: _Groups | None = _Groups({"rows": "sum", "lab": "sum"})
        self.loose_tq: _Groups | None = _Groups({"n": "sum"})
        self.loose_unsplit = False

    def add(self, f: pd.DataFrame) -> None:
        import numpy as np
        n = len(f)
        if not n:
            return
        c = self.cols
        self.rows += n
        lab = f["profit"].notna().to_numpy() if "profit" in c else np.zeros(n, dtype=bool)
        bad = _not_positive_mask(f)
        self.labeled += int(lab.sum())
        self.bad += int(bad.sum())
        if "key" in c:
            self.keys.add(f["key"])
        if "T" in c:
            self.T_min = _extreme(self.T_min, f["T"].min(), min)
            self.T_max = _extreme(self.T_max, f["T"].max(), max)
        if "qty" in c:
            self.qtys.add(f["qty"])
            if lab.any():
                self.per_qty.add(f.loc[lab, "qty"].value_counts().to_frame("n"))
        if "menu" not in c:
            return
        loose = f["menu"].isna().to_numpy()
        if loose.any():
            ll = loose & lab
            self.loose_rows += int(loose.sum())
            self.loose_bad += int((loose & bad).sum())
            self.loose_labeled += int(ll.sum())
            if "qty" in c and ll.any():
                self.loose_qty.add(f.loc[ll, "qty"].value_counts().to_frame("n"))
            if "T" in c and not self.loose_unsplit:
                self.loose_T.add(f.loc[loose, ["T"]].assign(rows=1, lab=lab[loose].astype("int64"))
                                 .groupby("T", sort=False, dropna=True).agg(rows=("rows", "sum"), lab=("lab", "sum")))
                if "qty" in c and ll.any():
                    self.loose_tq.add(f.loc[ll, ["T", "qty"]].groupby(["T", "qty"], sort=False).size().to_frame("n"))
                if max(self.loose_T.held, self.loose_tq.held) > QTY_PAIRS_MAX:
                    self.loose_T = self.loose_tq = None
                    self.loose_unsplit = True
        x = f[["menu", "T"]] if "T" in c else f[["menu"]].assign(T=np.nan)
        self.menus.add(x.assign(lab=lab, bad=bad).groupby("menu", sort=False, dropna=True)
                       .agg(T=("T", "max"), rows=("lab", "size"), lab=("lab", "sum"), bad=("bad", "sum")))
        if self.pairs is not None and "qty" in c:
            pl = lab & ~loose
            if pl.any():
                self.pairs.add(f.loc[pl, ["menu", "qty"]].groupby(["menu", "qty"], sort=False).size().to_frame("n"))
                if self.pairs.held > QTY_PAIRS_MAX:
                    self.pairs = None

    def history(self, cols: set) -> dict:
        menus, per = self.menus.frame(), self.per_qty.frame()
        labeled = self.labeled if "profit" in cols else 0
        return {
            "rows": int(self.rows),
            "menus": (0 if menus is None else int(len(menus))) if "menu" in cols else None,
            "keys": self.keys.count() if "key" in cols else None,
            "labeled_rows": int(labeled),
            "max_labeled_rows_one_qty": (int(per["n"].max()) if "profit" in cols and "qty" in cols and labeled
                                         and per is not None and len(per) else 0),
            "T_min": self.T_min if "T" in cols else None,
            "T_max": self.T_max if "T" in cols else None,
            "qty_options": self.qtys.count() if "qty" in cols else None,
            "qty_not_positive": int(self.bad) if "qty" in cols else None,
            "missing_columns": sorted({"key", "menu", "T", "qty", "unit_cost", "unit_price"} - cols),
        }

    def labeled_menus(self) -> int:
        """The menus with at least one outcome (a history without T: no index counts them)."""
        g = self.menus.frame()
        return 0 if g is None else int((g["lab"] > 0).sum())

    def index(self) -> dict:
        import numpy as np
        import pandas as pd
        g = self.menus.frame()
        order = (_rank_menus(g.reset_index()) if g is not None
                 else pd.DataFrame({"menu": [], "T": [], "rows": [], "lab": [], "bad": []}))
        rank = pd.Series(np.arange(len(order)), index=order["menu"].to_numpy())
        has_qty = "qty" in self.cols
        pairs = None
        if has_qty and self.labeled and self.pairs is not None:
            p = self.pairs.frame()
            if p is None:
                pairs = pd.Series([], dtype="int64", index=pd.MultiIndex.from_arrays([[], []], names=["_r", "qty"]))
            elif len(p) <= QTY_PAIRS_MAX:
                pairs = pd.Series(p["n"].to_numpy(dtype="int64"), index=pd.MultiIndex.from_arrays(
                    [p.index.get_level_values(0).map(rank), p.index.get_level_values(1)], names=["_r", "qty"]))
        loose_qty = None
        if has_qty and self.loose_labeled:
            q = self.loose_qty.frame()
            loose_qty = q["n"].sort_index() if q is not None else pd.Series([], dtype="int64")
        lt = self.loose_T.frame() if self.loose_T is not None else None
        tq = self.loose_tq.frame() if self.loose_tq is not None else None
        if max(0 if lt is None else len(lt), 0 if tq is None else len(tq)) > QTY_PAIRS_MAX:
            lt = tq = None
            self.loose_unsplit = True
        return {"sizes": order["rows"].to_numpy(dtype="int64"), "ids": _order_ids(order) if len(order) else [],
                "loose_T": lt, "loose_tq": tq["n"] if tq is not None else None,
                **({"loose_unsplit": True} if self.loose_unsplit and self.loose_rows else {}),
                "T": pd_numeric(order["T"]) if len(order) else np.zeros(0),
                "labeled": order["lab"].to_numpy(dtype="int64"), "bad_qty": order["bad"].to_numpy(dtype="int64"),
                "loose_bad_qty": int(self.loose_bad), "loose_rows": int(self.loose_rows),
                "loose_labeled": int(self.loose_labeled), "loose_qty": loose_qty, "pairs": pairs}


class _TableScan:
    """A smaller table's counts (the current menu, data/menus' own T=0 rows, the sales tape), a batch at a time."""

    def __init__(self, cols):
        self.cols = frozenset(cols)
        self.rows = self.labeled = self.bad = self.future = 0
        self.keys = _Distinct()
        self.T_min = self.T_max = None

    def add(self, f: pd.DataFrame) -> None:
        if not len(f):
            return
        self.rows += len(f)
        if "key" in self.cols:
            self.keys.add(f["key"])
        if "profit" in self.cols:
            self.labeled += int(f["profit"].notna().sum())
        if "qty" in self.cols:
            self.bad += int(_not_positive_mask(f).sum())
        if "T" in self.cols:
            t = f["T"]
            self.T_min = _extreme(self.T_min, t.min(), min)
            self.T_max = _extreme(self.T_max, t.max(), max)
            self.future += int((t > 0).sum())

    def summary(self) -> dict:
        return {"cols": self.cols, "rows": int(self.rows), "keys": self.keys.count() if "key" in self.cols else None,
                "labeled": int(self.labeled), "bad": int(self.bad) if "qty" in self.cols else None,
                "T_min": self.T_min, "T_max": self.T_max, "future": int(self.future)}


class _Scanned:
    """What one scan of data/menus counted (kept per file: _scanned) — read only once made."""
    __slots__ = ("names", "task", "feats", "history", "index", "labeled_menus")

    def __init__(self, names: set, task: dict | None):
        self.names, self.task = names, task
        self.feats: list[str] = []
        self.history: dict | None = None
        self.index: dict | None = None
        self.labeled_menus: int | None = None


def _scan_history(path: pathlib.Path) -> _Scanned | None:
    """data/menus counted a batch at a time — its T=0 rows (menu 0) apart, the current menu's when no file holds one."""
    mcols = _columns(path)
    names = {n for n, _ in mcols}
    want = [c for c in MEASURE_COLS["menus"] if c in names] or [n for n, _ in mcols][:1]
    if not want:
        return None
    split = {"T", "menu"} <= set(want)
    h, task = _HistoryScan(want), _TableScan(want)
    try:
        for f in _batches(path, want):
            if split:
                is_task = ((f["T"] == 0) & (f["menu"] == 0)).to_numpy()
                if is_task.any():
                    task.add(f[is_task])
                    f = f[~is_task]
            h.add(f)
    except _Unreadable:
        return None
    out = _Scanned(names, task.summary() if task.rows else None)
    if h.rows:
        out.feats = [n for n, numeric in mcols if n not in NOT_FEATURES and numeric]
        out.history = h.history(names)
        if split:
            out.index = h.index()
        elif "menu" in want:
            out.labeled_menus = h.labeled_menus()
    return out


def _history_scan(folder: str | pathlib.Path, path: pathlib.Path) -> _Scanned | None:
    """_scan_history of data/menus — or the one kept for this very file (_scanned): a new current menu, sales tape or catalog never reads the history again."""
    key, sig = str(pathlib.Path(folder)), file_sig(path)
    with _measure_lock:
        hit = _scanned.get(key)
    if sig is not None and hit and hit[0] == sig:
        return hit[1]
    res = _scan_history(path)
    if res is not None and sig is not None:
        with _measure_lock:
            if len(_scanned) > 500:
                _scanned.clear()
            _scanned[key] = (sig, res)
            if res.index is not None:
                _ranked.pop(key, None)
    return res


def _table_scan(path: pathlib.Path, wanted) -> dict | None:
    """The counts of the current menu or the sales tape (_TableScan.summary) from the `wanted` columns it has (at least one: the rows still count) — None when it cannot be read."""
    names = [n for n, _ in _columns(path)]
    cols = [c for c in wanted if c in names] or names[:1]
    if not cols:
        return None
    t = _TableScan(cols)
    try:
        for f in _batches(path, cols):
            t.add(f)
    except _Unreadable:
        return None
    return t.summary()


def _menu_scan(path: pathlib.Path) -> pd.DataFrame | None:
    """_menu_order's ranking of the historical menus (menu, T — its latest —, rows; newest first) from the table's T and menu columns a batch at a time: memory by the menus, never the rows."""
    if not {"T", "menu"} <= {n for n, _ in _columns(path)}:
        return None
    menus = _Groups({"T": "max", "rows": "sum"})
    for f in _batches(path, ("T", "menu")):
        task = ((f["T"] == 0) & (f["menu"] == 0)).to_numpy()
        if task.any():
            f = f[~task]
        menus.add(f.groupby("menu", sort=False, dropna=True)["T"].agg(T="max", rows="size"))
    g = menus.frame()
    if g is None:
        import pandas as pd
        return pd.DataFrame({"menu": [], "T": [], "rows": []})
    return _rank_menus(g.reset_index())


def _measure(folder: str | pathlib.Path) -> dict:
    out: dict[str, Any] = {"measured_at": time.time(), "files": {}}
    for name in TABLES:
        p = table_path(folder, name)
        if p:
            st = p.stat()
            out["files"][name] = {"path": str(p.relative_to(pathlib.Path(folder))), "bytes": st.st_size,
                                  "modified": st.st_mtime}
    mp, cp, sp = (table_path(folder, n) for n in ("menus", "current_menu", "sales"))
    extra = _grouping_extra(folder)
    hs = _history_scan(folder, mp) if mp else None
    cur = _table_scan(cp, MEASURE_COLS["current_menu"]) if cp else None
    cur_names = {n for n, _ in _columns(cp)}
    if cur is None and hs is not None and hs.task is not None:
        cur, cur_names = hs.task, hs.names
    sales = _table_scan(sp, MEASURE_COLS["sales"]) if sp else None
    feats = hs.feats if hs is not None and hs.history else []
    if hs is not None and hs.history:
        out["history"] = dict(hs.history)
    if cur is not None and cur["rows"]:
        out["current"] = {
            "rows": cur["rows"],
            "keys": cur["keys"],
            "features_missing": sorted(set(feats) - cur_names),
            "profit_on_task_rows": cur["labeled"],
            "qty_not_positive": cur["bad"],
        }
    if sales is not None and sales["rows"]:
        st = "T" in sales["cols"]
        out["sales"] = {
            "rows": sales["rows"],
            "keys": sales["keys"],
            "T_min": sales["T_min"] if st else None,
            "T_max": sales["T_max"] if st else None,
            "future_rows": sales["future"] if st else 0,
        }
    out["features"] = {"count": len(feats), "names": feats[:200]}
    idx = hs.index if hs is not None and hs.history else None
    if idx is not None:
        out["_index"] = idx
        out["history"]["labeled_menus"] = int((idx["labeled"] > 0).sum())
        menus_n, rows_n = len(idx["sizes"]), int(idx["sizes"].sum())
        out["recent"] = {"menus": {str(n): _window_counts(idx, {"menus": n}) for n in RECENT_MENUS if n < menus_n},
                         "rows": {str(k): _window_counts(idx, {"rows": k}) for k in RECENT_ROWS if k < rows_n},
                         "share": {str(p): _window_counts(idx, {"share": p}) for p in SHARE_PRESETS}}
        out["history"]["loose_rows"] = int(idx["loose_rows"])
    elif out.get("history") and hs.labeled_menus is not None:
        out["history"]["labeled_menus"] = hs.labeled_menus
    _grouping_measure(out, folder, mp, bool(extra))
    out["readiness"] = readiness(out)
    return out


def _horizon_for(horizon: Any, bid: str | None, win: dict) -> int | None:
    if horizon is not None or win or not bid:
        return _pos_int(horizon)
    try:
        from .writeoff_horizon import weeks_of
        return weeks_of(db.business(bid))
    except Exception:
        return None


def _not_positive_mask(frame: pd.DataFrame):
    """The rows whose qty is missing, zero, negative or not a finite number (all False without a qty column)."""
    import numpy as np
    import pandas as pd
    if "qty" not in frame.columns:
        return np.zeros(len(frame), dtype=bool)
    q = pd.to_numeric(frame["qty"], errors="coerce").to_numpy(dtype="float64")
    return ~np.isfinite(q) | (q <= 0)


def _window_sel(idx: dict, window: Any) -> tuple:
    import numpy as np
    sizes = idx["sizes"]
    h = cap_horizon(norm_window(window))
    perm = settled_order(idx["T"], h) if h and idx.get("T") is not None and len(sizes) else None
    if perm is None:
        k, raw = _window_take(window, sizes, idx.get("ids"))
        return k, raw, slice(0, k), None
    k, raw = _window_take(window, sizes[perm], None)
    sel = np.zeros(len(sizes), dtype=bool)
    sel[perm[:k]] = True
    return k, raw, sel, perm


UNSETTLED_KEYS = ("menus_unsettled", "labeled_menus_unsettled", "rows_unsettled", "labeled_rows_unsettled")
SPLIT_KEYS = (*UNSETTLED_KEYS, "unsettled_first_T", "max_labeled_rows_one_qty_settled", "loose_unsplit")


def _qty_ctx(idx: dict, h: int) -> dict | None:
    import numpy as np
    import pandas as pd
    p = idx.get("pairs")
    if p is None or idx.get("loose_unsplit"):
        return None
    pq = p.index.get_level_values(1)
    lq, ln = None, None
    tq = idx.get("loose_tq")
    if tq is not None and len(tq):
        ok = ~unsettled(tq.index.get_level_values(0).to_numpy(), h)
        lq, ln = tq.index.get_level_values(1)[ok], tq.to_numpy()[ok]
    elif idx.get("loose_qty") is not None and len(idx["loose_qty"]):
        lq, ln = idx["loose_qty"].index, idx["loose_qty"].to_numpy()
    codes, uniq = pd.factorize(pq.append(lq) if lq is not None else pq)
    k = len(uniq)
    loose = np.zeros(k)
    if lq is not None and len(lq):
        lc = codes[len(pq):]
        good = lc >= 0
        loose = np.bincount(lc[good], weights=np.asarray(ln, dtype="float64")[good], minlength=k)
    return {"ranks": p.index.get_level_values(0).to_numpy().astype("int64"), "codes": codes[:len(pq)],
            "n": p.to_numpy().astype("float64"), "k": k, "loose": loose}


def _unsettled_split(idx: dict, sel: Any, horizon: Any, qty: bool = True, qctx: Any = None) -> dict:
    import numpy as np
    h = _pos_int(horizon)
    T = idx.get("T")
    if not h or T is None:
        return {}
    n = len(idx["sizes"])
    keep = np.zeros(n, dtype=bool)
    keep[sel] = True
    late = unsettled(T, h) if n else np.zeros(0, dtype=bool)
    lu = late & keep
    lab = idx["labeled"] > 0
    t = np.asarray(T, dtype="float64")
    lrows = llab = 0
    lt = idx.get("loose_T")
    first = float(t[lu].min()) if lu.any() else None
    if lt is not None and len(lt):
        ll = unsettled(lt.index.to_numpy(), h)
        lrows, llab = int(lt["rows"].to_numpy()[ll].sum()), int(lt["lab"].to_numpy()[ll].sum())
        if ll.any():
            lo = float(np.min(pd_numeric(lt.index.to_series())[ll]))
            first = lo if first is None else min(first, lo)
    out = {"menus_unsettled": int(lu.sum()), "labeled_menus_unsettled": int((lu & lab).sum()),
           "rows_unsettled": int(idx["sizes"][lu].sum()) + lrows,
           "labeled_rows_unsettled": int(idx["labeled"][lu].sum()) + llab,
           "unsettled_first_T": _nz(first)}
    if idx.get("loose_unsplit"):
        out["loose_unsplit"] = int(idx.get("loose_rows") or 0)
    ctx = (qctx if qctx is not None else _qty_ctx(idx, h)) if qty else None
    if ctx is not None:
        mask = (keep & ~late)[ctx["ranks"]] & (ctx["codes"] >= 0)
        per = np.bincount(ctx["codes"][mask], weights=ctx["n"][mask], minlength=ctx["k"]) + ctx["loose"]
        out["max_labeled_rows_one_qty_settled"] = int(per.max()) if len(per) else 0
    return out


def _window_counts(idx: dict, window: Any, horizon: Any = None) -> dict:
    sizes = idx["sizes"]
    k, raw, sel, perm = _window_sel(idx, window)
    out = {"menus": int(k), "rows": int(sizes[sel].sum()) + idx["loose_rows"],
           "labeled_rows": int(idx["labeled"][sel].sum()) + idx["loose_labeled"],
           "labeled_menus": int((idx["labeled"][sel] > 0).sum())}
    if "bad_qty" in idx:
        out["qty_not_positive"] = int(idx["bad_qty"][sel].sum()) + idx["loose_bad_qty"]
    if raw < k:
        out["floored"] = True
    if from_missing(window, idx.get("ids")):
        out["from_missing"] = True
    if idx["pairs"] is not None:
        p = idx["pairs"]
        ranks = p.index.get_level_values(0).to_numpy()
        kept = ranks < k if perm is None else sel[ranks.astype("int64")]
        per = p[kept].groupby(level=1).sum()
        if idx["loose_qty"] is not None:
            per = per.add(idx["loose_qty"], fill_value=0)
        out["max_labeled_rows_one_qty"] = int(per.max()) if len(per) else 0
    if horizon is not None:
        out.update(_unsettled_split(idx, sel, horizon))
    return out


def window_preview(folder: str | pathlib.Path, window: Any) -> dict | None:
    with _measure_lock:
        hit = _measured.get(str(pathlib.Path(folder)))
    if not hit or hit[2] is None or not (hit[1] or {}).get("history"):
        return None
    if hit[0][0] != file_sig(table_path(folder, "menus")):
        return {"changed": True}
    return {"counts": _window_counts(hit[2], window), "measured": hit[1]}


def _menus(n: Any) -> str:
    return f"{n} menu" if n == 1 else f"{n} menus"


QTY_RULE = ("P34's grounding needs a positive qty on every Menus row, the order quantity of that option: drop the rows "
            "of options that buy nothing (qty 0) and fix the missing or negative ones in the table build")
ROWS_REMEDY = ("; the member can choose less data under “Data used for the fit” on the Data tab (their setting: the "
               "newest menus are sent, the full history stays on disk)")
CAP_REMEDY = ("even the app's cap (the newest whole menus up to {cap:,} history rows, at least 10 menus) sends that much: "
              "the newest menus or the current menu are too big for one P34 fit — tell the member (`hcb ask`)")
DEEP_MENUS = 20
DEEP_MENUS_MIN = 13
FIXED_WINDOW_MOVES = 3
TREND_FITS = 60
FIXED_CAP_SHARE = 0.8
DEEP_CHECK = f"At least {DEEP_MENUS} menus with outcomes"
FIXED_CHECK = "History keeps its older menus"
HISTORY_WORDS = {
    "deep_ok": "{n} menus with an outcome{learned}{sent}",
    "deep_low": ("{n} of {menus} menus{sent} have an outcome{learned} — P34 answers from 10 menus, but its deeper "
                 "analysis needs about {deep} menus with outcomes: {why}. {keep}"),
    "deep_why_few": "below {min} it cannot run at all, and only P34's simpler model answers",
    "deep_why_some": "with fewer it may refuse the history, and then only P34's simpler model answers",
    "deep_keep": ("The count grows as menus mature: keep every matured menu in data/menus (never a fixed number of "
                  "them), and never add outcomes for the count's sake"),
    "deep_keep_capped": ("The count grows as menus mature, but free-key fits take at most {cap:,} rows (history + "
                         "current): keep as many whole matured menus in data/menus as fit under that cap — drop whole "
                         "older menus only when it forces it — and never add outcomes for the count's sake"),
    "deep_amount": ("; the whole history has {whole} menus with an outcome — the member can send more under “Data used "
                    "for the fit”"),
    "deep_cap_sent": " sent (the newest {k} of {total} menus — the app's cap: P34's limit)",
    "deep_cap_whole": ("; the whole history has {whole} menus with an outcome, but one P34 fit takes at most {cap:,} "
                       "history rows: the app sends only the newest whole menus up to that"),
    "deep_cap_sent_settled": " sent ({k} of {total} menus, the settled ones first — the app's cap: P34's limit)",
    "deep_cap_whole_settled": ("; the whole history has {whole} menus with an outcome, but one P34 fit takes at most "
                               "{cap:,} history rows: the app sends the settled whole menus first, newest first, up "
                               "to that"),
    "deep_unknown": "counted with the next measurement of the tables",
    "fixed": ("data/menus has held exactly {menus} menus through the last {moves} rebuilds sent to P34 (since "
              "{since}): each new menu pushed the oldest out — a fixed window. P34 learns from every menu it is sent, "
              "and its deeper analysis needs about {deep} menus with outcomes. Keep every matured menu (archive what a "
              "source stops serving) and drop whole older menus only when a P34 limit forces it "
              "(skills/p34-contract.md, “Size limits”); sending P34 less is the member's choice: “Data used for the "
              "fit” on the Data tab"),
    "dossier_menus": ("- {menus} historical menus{learned}, {labeled} (P34 answers from 10 menus; its deeper analysis "
                      "needs about {deep} with outcomes, {min} at the very least)"),
    "dossier_labeled": "{n} with an outcome",
    "dossier_unknown": "menus with an outcome not counted yet",
    "dossier_row": "- {state}: {check} — {detail}",
    "dossier_none": "- No data check warns or fails.",
    "more_unsettled": "; {u:,} more {verb} unsettled{until} (the app's count, by each menu's latest T)",
    "present_unsettled": ("; {rows:,} of them in {u:,} unsettled menu{s}{until} (the app's count, by each menu's "
                          "latest T)"),
    "settled_menus": "{n:,} settled menu{s}",
    "deep_ok_settled": "{n:,} settled menu{s} with an outcome{sent}",
    "deep_low_settled": ("{n:,} of {menus:,} settled menus{sent} have an outcome; {u:,} more with an outcome {verb} "
                         "unsettled{until} (the app's count, by each menu's latest T) — P34 answers from 10 menus, but "
                         "its deeper analysis needs about {deep} settled menus with outcomes: {why}. {keep}"),
    "deep_low_settled_only": ("{n:,} of {menus:,} settled menus{sent} have an outcome (the app's count, by each menu's "
                              "latest T) — P34 answers from 10 menus, but its deeper analysis needs about {deep} "
                              "settled menus with outcomes: {why}. {keep}"),
    "deep_amount_settled": ("; the whole history has {whole} settled menus with an outcome — the member can send more "
                            "under “Data used for the fit”"),
    "labelled_settled": "{n:,} rows with a realized profit in settled menus{apart}",
    "qty_settled": ("best quantity has {n:,} in settled menus ({all:,} with the unsettled menus, not counted; the "
                    "app's count, by each menu's latest T)"),
    "qty_settled_same": "best quantity has {n:,} in settled menus (the app's count, by each menu's latest T)",
    "qty_settled_atleast": ("best quantity has at least {n:,} in settled menus ({all:,} with the unsettled menus, not "
                            "counted — at this size the settled rows per quantity are not counted exactly; the app's "
                            "count, by each menu's latest T)"),
    "loose_unsplit": ("; {n:,} rows without a menu id are not split into settled and unsettled (too many distinct T to "
                      "count apart)"),
    "learned_note": (" ({u:,} of them unsettled, counted as open outcomes; {the_oldest} stays unsettled {until}; the "
                     "app's count, by each menu's latest T)"),
    "split_line": ("P34 is sent {menus:,} historical menus{sent}: {split}. It learns from settled rows only; by the "
                   "same count, the history sent has {labeled} settled menus with an outcome{apart}. Keep building the "
                   "unsettled menus as they are: each enters a fit once it is written off"),
    "split_measure": "{s:,} settled, {u:,} unsettled{until} (the app's count, by each menu's latest T)",
    "split_line_learned": ("P34 is sent {menus:,} historical menus{sent}, {u:,} of them unsettled (the app's count, by "
                           "each menu's latest T): P34 learns unsettled menus as open outcomes; {the_oldest} stays "
                           "unsettled {until}"),
    "split_sent": " (what the fit data amount or the app's cap sends)",
    "dossier_menus_split": "- {menus} historical menus: {split}; {labeled}",
    "dossier_p34_settled": (" (P34 answers from 10 menus; its deeper analysis needs about {deep} settled menus with "
                            "outcomes, {min} at the very least)"),
    "dossier_labeled_split": "by the same count, {n:,} settled menus with an outcome{apart}",
    "validate_left_out": ("P34 left out {menus:,} historical menu{s} ({rows:,} rows) whose write-off is still "
                          "ahead{horizon}: none of their outcomes is final yet, and each enters a later fit once it is "
                          "written off"),
    "validate_left_out_past": ("P34 left out {menus:,} historical menu{s} ({rows:,} rows) whose write-off was still "
                               "ahead when this history was written{horizon}: each enters a later fit once it is "
                               "written off and the tables are rebuilt"),
    "validate_horizon": " (a horizon of {h} periods)",
}


def input_refusals(m: dict) -> list[dict]:
    out = []
    for c in readiness(m, key_type="paid"):
        if c["state"] != "fail":
            continue
        if c["check"] == "Positive quantities":
            out.append({"code": "menus.qty_not_positive", "detail": c["detail"]})
        elif c["check"].startswith("Request ≤ "):
            out.append({"code": "menus.row_budget", "detail": c["detail"]})
        elif m.get("grouping") and c["check"] == GROUPING_CHECK:
            out.append({"code": str((m["grouping"] or {}).get("code") or "menus.grouping_mismatch"),
                        "detail": c["detail"]})
        elif m.get("reference_groups") and c["check"] == REFERENCE_CHECK:
            out.append({"code": str((m["reference_groups"] or {}).get("code") or "menus.reference_unreviewed"),
                        "detail": c["detail"]})
        elif m.get("competition") and c["check"] == COMPETITION_CHECK:
            out.append({"code": str((m["competition"] or {}).get("code") or "labels.competition_rule"),
                        "detail": c["detail"]})
    return out


GROUPING_CHECK = "Same grouping on menus and sales"
REFERENCE_CHECK = "Price-and-label groups reviewed"
COMPETITION_CHECK = "Same competition rule on the reconstructed sales"


def _reference_rows(m: dict) -> list[dict]:
    try:
        from . import grouping_check
        return grouping_check.reference_rows(m)
    except Exception:
        return []


def _competition_rows(m: dict) -> list[dict]:
    try:
        from . import competition_check
        return competition_check.readiness_rows(m)
    except Exception:
        return []


def _grouping_rows(m: dict) -> list[dict]:
    try:
        from . import grouping_check
        return grouping_check.readiness_rows(m)
    except Exception:
        return []


def _learned(m: dict | None) -> bool:
    blk = (m or {}).get("unsettled")
    return bool(isinstance(blk, dict) and blk.get("learned"))


def _unsettled_n(d: dict | None, key: str) -> int:
    """The unsettled part of count `key` in counts `d` (its `<key>_unsettled`, _unsettled_split) — 0 without one."""
    try:
        return max(0, int((d or {}).get(f"{key}_unsettled") or 0))
    except (TypeError, ValueError):
        return 0


def _left_out(d: dict | None, key: str, m: dict | None) -> int:
    return 0 if _learned(m) else _unsettled_n(d, key)


def left_until(d: dict | None, m: dict | None, one: bool = False) -> tuple[str, bool]:
    from . import unsettled as us
    blk = (m or {}).get("unsettled")
    blk = blk if isinstance(blk, dict) else {}
    try:
        t, h, hours = (d or {}).get("unsettled_first_T"), blk.get("horizon"), blk.get("t_hours")
        w, past = us.until_of(t, h, us.settles_at(t, h, blk.get("anchor"), hours), hours) \
            if us.is_unsettled(t, h) else ("", False)
    except Exception:
        w, past = "", False
    return (w, past) if w else (us.WORDS["until_one" if one else "until_none"], False)


def _left_until(d: dict | None, m: dict | None, one: bool = False) -> str:
    """left_until's words alone."""
    return left_until(d, m, one)[0]


def _oldest(u: int, d: dict | None, m: dict | None) -> str:
    from . import unsettled as us
    return us.out_until(_left_until(d, m), u)


def _more_unsettled(u: int, d: dict | None, m: dict | None) -> str:
    return HISTORY_WORDS["more_unsettled"].format(u=int(u), verb="is" if int(u) == 1 else "are",
                                                  until=_oldest(u, d, m))


def _learned_note(d: dict | None, key: str, m: dict | None) -> str:
    u = _unsettled_n(d, key)
    return HISTORY_WORDS["learned_note"].format(u=u, until=_left_until(d, m, True), the_oldest=_the_oldest(u)) \
        if u and _learned(m) else ""


def _the_oldest(u: int) -> str:
    return "it" if u == 1 else "the oldest"


def _join_note(text: str, note: str) -> str:
    if note.startswith(" (") and text.endswith(")"):
        return f"{text[:-1]}; {note[2:]}"
    return text + note


def sent_counts(m: dict | None) -> dict:
    m = m or {}
    return ((m.get("capped") or {}).get("history") or (m.get("window") or {}).get("history")
            or m.get("history") or {})


def _split(settled: int, u: int, d: dict | None, m: dict | None) -> str:
    return HISTORY_WORDS["split_measure"].format(s=int(settled), u=int(u), until=_oldest(u, d, m))


def split_line(m: dict | None, counts: dict | None = None) -> str:
    try:
        m = m or {}
        d = sent_counts(m) if counts is None else counts
        u = _unsettled_n(d, "menus")
        if not u:
            return ""
        total = int(d.get("menus") or 0)
        sent = HISTORY_WORDS["split_sent"] if d is not m.get("history") and \
            total < int((m.get("history") or {}).get("menus") or 0) else ""
        if _learned(m):
            return HISTORY_WORDS["split_line_learned"].format(menus=total, sent=sent, u=u, the_oldest=_the_oldest(u),
                                                              until=_left_until(d, m, True))
        from . import unsettled as us
        lu = _unsettled_n(d, "labeled_menus")
        return HISTORY_WORDS["split_line"].format(
            menus=total, sent=sent, split=_split(total - u, u, d, m),
            labeled=f"{int(d.get('labeled_menus') or 0) - lu:,}", apart=us.apart(lu))
    except Exception:
        return ""


def _over(whole: dict, part: dict) -> dict:
    if not any(k in part for k in UNSETTLED_KEYS):
        whole = {k: v for k, v in whole.items() if k not in SPLIT_KEYS}
    return {**whole, **part}


def readiness(m: dict, key_type: str | None = None) -> list[dict]:
    h, c, s = m.get("history") or {}, m.get("current") or {}, m.get("sales") or {}
    whole = h
    checks = []
    w = m.get("window") or {}
    sent = ""
    amount = ""
    if w.get("history") and h:
        h = _over(h, w["history"])
        if (h.get("menus") or 0) < (w.get("menus_total") or 0):
            sent = f" sent (the newest {h.get('menus') or 0} of {w['menus_total']} menus — your fit data amount)"
        from .fit_window import short
        amount = (f"; the fit data amount ({short(w.get('spec'))}) still sends that much — choose less data under "
                  "“Data used for the fit” (the member's setting; never a reason to trim the history)")

    def add(name: str, ok: bool | None, detail: str, level: str = "fail") -> None:
        checks.append({"check": name, "state": "pass" if ok else (level if ok is not None else "todo"),
                       "detail": detail})

    total = (h.get("rows") or 0) + (c.get("rows") or 0)
    if key_type is None:
        key = account.p34_key()
        key_type = "free" if account.is_free_key(key) else ("paid" if key else "none")
    mu, raw_mu = _left_out(h, "menus", m), _unsettled_n(h, "menus")
    present = f"{h.get('rows', 0)} rows in {_menus(h.get('menus') or 0)}{sent}"
    if raw_mu and not _learned(m):
        present += HISTORY_WORDS["present_unsettled"].format(
            rows=_unsettled_n(h, "rows"), u=raw_mu, s="" if raw_mu == 1 else "s", until=_oldest(raw_mu, h, m))
    elif raw_mu:
        present = _join_note(present, _learned_note(h, "menus", m))
    if h.get("loose_unsplit"):
        present += HISTORY_WORDS["loose_unsplit"].format(n=int(h["loose_unsplit"]))
    add("Historical menus present", bool(h.get("rows")), present)
    settled_menus = int(h.get("menus") or 0) - mu
    add("At least 10 historical menus", settled_menus >= 10,
        HISTORY_WORDS["settled_menus"].format(n=settled_menus, s="" if settled_menus == 1 else "s")
        + _more_unsettled(mu, h, m) if mu else _menus(h.get("menus") or 0) + _learned_note(h, "menus", m), "warn")
    capped = key_type in ("free", "none") and \
        (whole.get("rows") or 0) + (c.get("rows") or 0) >= FIXED_CAP_SHARE * FREE_MAX_MENU_ROWS
    cw = m.get("capped") or {}
    dh, dsent = h, sent
    if cw.get("history") and whole:
        dh = _over(whole, cw["history"])
        k, total_menus = int(dh.get("menus") or 0), int(cw.get("menus_total") or 0)
        dsent = HISTORY_WORDS["deep_cap_sent_settled" if cw.get("horizon") else "deep_cap_sent"].format(
            k=k, total=total_menus) if k < total_menus else ""
    lm = dh.get("labeled_menus")
    lu = _left_out(dh, "labeled_menus", m)
    if key_type == "none":
        pass
    elif lm is None and dh.get("rows") and "menu" not in (dh.get("missing_columns") or []):
        add(DEEP_CHECK, None, HISTORY_WORDS["deep_unknown"], "warn")
    elif int(lm or 0) - lu >= DEEP_MENUS:
        n = int(lm) - lu
        add(DEEP_CHECK, True, HISTORY_WORDS["deep_ok_settled"].format(n=n, s="" if n == 1 else "s", sent=dsent)
            + _more_unsettled(lu, dh, m) if lu else
            HISTORY_WORDS["deep_ok"].format(n=int(lm), sent=dsent, learned=_learned_note(dh, "labeled_menus", m)))
    else:
        n = int(lm or 0) - lu
        why = HISTORY_WORDS["deep_why_few" if n < DEEP_MENUS_MIN else "deep_why_some"].format(min=DEEP_MENUS_MIN)
        keep = (HISTORY_WORDS["deep_keep_capped"].format(cap=FREE_MAX_MENU_ROWS) if capped else
                HISTORY_WORDS["deep_keep"])
        more = int(whole.get("labeled_menus") or 0) - _left_out(whole, "labeled_menus", m)
        tail = ""
        if more > n and cw.get("history"):
            tail = HISTORY_WORDS["deep_cap_whole_settled" if cw.get("horizon") else "deep_cap_whole"].format(
                whole=more, cap=cap_rows(c.get("rows")))
        elif more > n and sent:
            tail = HISTORY_WORDS["deep_amount_settled" if lu else "deep_amount"].format(whole=more)
        if lu:
            low = HISTORY_WORDS["deep_low_settled"].format(
                n=n, menus=int(dh.get("menus") or 0) - _left_out(dh, "menus", m), sent=dsent, u=lu,
                verb="is" if lu == 1 else "are", until=_oldest(lu, dh, m), deep=DEEP_MENUS, why=why, keep=keep)
        elif _left_out(dh, "menus", m):
            low = HISTORY_WORDS["deep_low_settled_only"].format(
                n=n, menus=int(dh.get("menus") or 0) - _left_out(dh, "menus", m), sent=dsent, deep=DEEP_MENUS, why=why,
                keep=keep)
        else:
            low = HISTORY_WORDS["deep_low"].format(n=n, menus=int(dh.get("menus") or 0), sent=dsent, deep=DEEP_MENUS,
                                                   why=why, keep=keep, learned=_learned_note(dh, "labeled_menus", m))
        add(DEEP_CHECK, False, low + tail, "warn")
    tr = m.get("history_trend") or {}
    if tr.get("fixed") and not capped:
        add(FIXED_CHECK, False, HISTORY_WORDS["fixed"].format(
            menus=tr.get("menus"), moves=tr.get("moves"), deep=DEEP_MENUS,
            since=time.strftime("%Y-%m-%d", time.gmtime(float(tr.get("since") or 0)))), "warn")
    add("Required columns", h.get("rows") and not h.get("missing_columns"),
        "missing: " + ", ".join(h.get("missing_columns") or []) if h.get("missing_columns") else "key, menu, T, qty, unit_cost, unit_price")
    lru = _left_out(h, "labeled_rows", m)
    if lru:
        from . import unsettled as us
        settled_lab = int(h.get("labeled_rows") or 0) - lru
        add("Labelled outcomes", settled_lab > 0,
            HISTORY_WORDS["labelled_settled"].format(n=settled_lab, apart=us.apart(lru)[:-1] + "; the app's count, "
                                                     "by each menu's latest T)"), "warn")
    else:
        add("Labelled outcomes", (h.get("labeled_rows") or 0) > 0,
            f"{h.get('labeled_rows', 0)} rows with a realized profit", "warn")
    best, best_settled = h.get("max_labeled_rows_one_qty") or 0, h.get("max_labeled_rows_one_qty_settled")
    if lru and best_settled is not None:
        add("≥100 labelled rows sharing one quantity", int(best_settled) >= 100,
            HISTORY_WORDS["qty_settled" if int(best_settled) < int(best) else "qty_settled_same"].format(
                n=int(best_settled), all=int(best)), "warn")
    elif lru:
        lr = lru if (w.get("history") or {}).get("max_labeled_rows_one_qty") is not None or not w.get("history") \
            else _left_out(whole, "labeled_rows", m)
        lo = max(0, int(best) - int(lr))
        add("≥100 labelled rows sharing one quantity", lo >= 100,
            HISTORY_WORDS["qty_settled_atleast"].format(n=lo, all=int(best)), "warn")
    else:
        add("≥100 labelled rows sharing one quantity", best >= 100,
            f"best quantity has {h.get('max_labeled_rows_one_qty', 0)}", "warn")
    add("Current menu (T=0) present", bool(c.get("rows")), f"{c.get('rows', 0)} rows, {c.get('keys') or 0} keys")
    add("No profit on T=0 rows", c.get("rows") and not c.get("profit_on_task_rows"),
        f"{c.get('profit_on_task_rows', 0)} T=0 rows carry profit")
    add("Features on current rows", c.get("rows") and not c.get("features_missing"),
        "missing on T=0: " + ", ".join((c.get("features_missing") or [])[:8]) if c.get("features_missing") else "aligned")
    if m.get("grouping"):
        checks.extend(_grouping_rows(m))
    if m.get("reference_groups"):
        checks.extend(_reference_rows(m))
    if m.get("competition"):
        checks.extend(_competition_rows(m))
    checks.extend(m.get("goods") or [])
    if h.get("qty_not_positive") is not None or c.get("qty_not_positive") is not None:
        hb, cb = h.get("qty_not_positive") or 0, c.get("qty_not_positive") or 0
        add("Positive quantities", not (hb or cb),
            f"{hb + cb:,} rows sent have a missing, zero or negative qty ({hb:,} history, {cb:,} current) — {QTY_RULE}"
            if hb or cb else "every row sent has a positive qty")
    if key_type in ("free", "none"):
        who = "free-key and playground fits" if key_type == "free" else "the local scorer"
        add(f"Request ≤ {FREE_MAX_MENU_ROWS:,} menu rows", total <= FREE_MAX_MENU_ROWS if total else None,
            f"{total:,} rows (history + current) — over the {FREE_MAX_MENU_ROWS:,}-row cap for {who}"
            + (amount or "; trim history") if total > FREE_MAX_MENU_ROWS else f"{total:,} rows",
            "fail" if key_type == "free" else "warn")
    elif total > P34_MAX_MENU_ROWS and (w.get("spec") or {}).get("cap"):
        add(f"Request ≤ {P34_MAX_MENU_ROWS:,} menu rows", False,
            f"{total:,} rows (history + current) — over the {P34_MAX_MENU_ROWS:,} rows P34's grounding takes in one "
            "fit: " + CAP_REMEDY.format(cap=w["spec"]["rows"]))
    elif total > P34_MAX_MENU_ROWS:
        add(f"Request ≤ {P34_MAX_MENU_ROWS:,} menu rows", False,
            f"{total:,} rows (history + current) — over the {P34_MAX_MENU_ROWS:,} rows P34's grounding takes in one "
            f"fit: the app sends only the newest whole menus up to {cap_rows(c.get('rows')):,} rows by itself"
            + ROWS_REMEDY.replace("can choose less data", "can choose even less"), "warn")
    else:
        add("Request size", total <= LARGE_REQUEST_ROWS if total else None,
            f"{total:,} rows — large requests take long to upload and ground"
            + (amount or ROWS_REMEDY) if total > LARGE_REQUEST_ROWS else f"{total:,} rows",
            "warn")
    add("Sales tape present", bool(s.get("rows")), f"{s.get('rows', 0)} rows", "warn")
    add("No future sales", not s.get("future_rows"), f"{s.get('future_rows', 0)} rows with T>0")
    return checks


_trends: dict[str, tuple[tuple, dict | None]] = {}


def history_trend(bid: str | None, menus_now: Any = None) -> dict | None:
    if not bid:
        return None
    try:
        probe = db.q1("SELECT MAX(submitted_at) at, COUNT(*) n FROM fits WHERE business_id=?", (bid,)) or {}
        ahead = db.q1("SELECT MAX(created_at) at, COUNT(*) n FROM p34_contexts WHERE business_id=? AND origin='plan'",
                      (bid,)) or {}
        key = (probe.get("at"), probe.get("n"), ahead.get("at"), ahead.get("n"), menus_now)
        with _measure_lock:
            hit = _trends.get(bid)
        if hit is not None and hit[0] == key:
            return hit[1]
        rows = db.q("SELECT submitted_at, CASE WHEN json_valid(request) THEN "
                    "json_extract(request, '$.sent.menus_total') END menus_total, CASE WHEN json_valid(request) THEN "
                    "json_extract(request, '$.sent.history_first') END history_first FROM fits WHERE business_id=? "
                    "ORDER BY submitted_at DESC LIMIT ?",
                    (bid, TREND_FITS))
        if ahead.get("n"):
            rows = sorted(list(rows) + list(db.q(
                "SELECT created_at submitted_at, CASE WHEN json_valid(meta) THEN json_extract(meta, '$.menus_total') "
                "END menus_total, CASE WHEN json_valid(meta) THEN json_extract(meta, '$.history_first') END "
                "history_first FROM p34_contexts WHERE business_id=? AND origin='plan' ORDER BY created_at DESC "
                "LIMIT ?", (bid, TREND_FITS))), key=lambda r: float(r.get("submitted_at") or 0),
                reverse=True)[:TREND_FITS]
        kept = []
        for r in rows:
            mt, hf = r.get("menus_total"), r.get("history_first")
            if isinstance(mt, bool) or not isinstance(mt, (int, float)) or mt <= 0 or hf is None or str(hf) == "":
                continue
            kept.append((int(mt), str(hf), r.get("submitted_at")))
        out = None
        if len(kept) >= 2:
            menus = kept[0][0]
            run = []
            for k in kept:
                if k[0] != menus:
                    break
                run.append(k)
            moves = sum(1 for a, b in zip(run, run[1:]) if a[1] != b[1])
            now_n = None if menus_now is None else int(menus_now)
            out = {"menus": menus, "moves": moves, "since": run[-1][2],
                   "fixed": moves >= FIXED_WINDOW_MOVES and (now_n is None or now_n == menus)}
        with _measure_lock:
            if len(_trends) > 500:
                _trends.clear()
            _trends[bid] = (key, out)
        return out
    except Exception:
        return None


def dossier_lines(m: dict | None) -> str:
    m = m or {}
    if not m.get("readiness") and not m.get("history"):
        return ""
    h = m.get("history") or {}
    lm = h.get("labeled_menus")
    mu, lu = _left_out(h, "menus", m), _left_out(h, "labeled_menus", m)
    if mu:
        from . import unsettled as us
        menus_n = int(h.get("menus") or 0)
        lines = [_join_note(HISTORY_WORDS["dossier_menus_split"].format(
            menus=menus_n, split=_split(menus_n - mu, mu, h, m),
            labeled=HISTORY_WORDS["dossier_labeled_split"].format(
                n=int(lm) - lu, apart=us.apart(lu)) if lm is not None else HISTORY_WORDS["dossier_unknown"]),
            HISTORY_WORDS["dossier_p34_settled"].format(deep=DEEP_MENUS, min=DEEP_MENUS_MIN))]
    else:
        lines = [HISTORY_WORDS["dossier_menus"].format(
            menus=int(h.get("menus") or 0), deep=DEEP_MENUS, min=DEEP_MENUS_MIN, learned=_learned_note(h, "menus", m),
            labeled=HISTORY_WORDS["dossier_labeled"].format(n=int(lm)) if lm is not None else
            HISTORY_WORDS["dossier_unknown"])]
    rows = [c for c in m.get("readiness") or [] if isinstance(c, dict) and c.get("state") in ("warn", "fail")]
    lines += [HISTORY_WORDS["dossier_row"].format(state=c["state"], check=c.get("check"), detail=c.get("detail"))
              for c in rows] or [HISTORY_WORDS["dossier_none"]]
    return "\n".join(lines)



def _headers() -> dict:
    key = account.p34_key()
    h = {"User-Agent": config.USER_AGENT}
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


API_V1, API_V2 = "v1", "v2"
API_V3, API_AUTO = "v3", "auto"
PROGRESSIVE = (API_V2, API_V3)
API_MODES = (API_V1, API_V2, API_V3, API_AUTO)
V2_ABSENT_S = 3600
V3_ABSENT_S = 3600
V3_AVAILABLE_S = 600
V2_LIVE = ("grounding", "queued", "processing", "partial")
OBSERVE_MAX_S = 12 * 3600
_api = threading.local()


def progressive(f: dict | None) -> bool:
    """Fit `f` was taken on a progressive API (v2, or v3 — v2's documents plus a context block): its portfolio comes in updates and the business's calculation budget takes it (calc_budget.py)."""
    return bool(f) and f.get("api") in PROGRESSIVE


class using:

    def __init__(self, api: str | None):
        self.api = api if api in PROGRESSIVE else API_V1

    def __enter__(self):
        self.prev = getattr(_api, "v", API_V1)
        _api.v = self.api
        return self

    def __exit__(self, *exc):
        _api.v = self.prev
        return False


def base_url(api: str | None = None) -> str:
    """The base URL of `api` (None: the one `using` set for this thread)."""
    api = api or getattr(_api, "v", API_V1)
    if api == API_V3:
        return config.v3_url(config.P34_API_URL)
    return config.v2_url(config.P34_API_URL) if api == API_V2 else config.P34_API_URL


V2_MODEL = "default"
_v2_models: dict = {"at": 0.0, "models": [V2_MODEL]}
HIDDEN_SETTING = "p34_hidden_models"


def hidden_models() -> list[str]:
    raw = db.get_setting(HIDDEN_SETTING, [])
    names = raw if isinstance(raw, list) else [raw] if isinstance(raw, str) else []
    return list(dict.fromkeys(n.strip() for n in names if isinstance(n, str) and n.strip()))


def v2_models() -> list[str]:
    if time.time() - _v2_models["at"] >= 600:
        _v2_models.update(at=time.time(), models=models(API_V2) or [V2_MODEL])
    return list(dict.fromkeys([*_v2_models["models"], *hidden_models()]))


_v3_cache: dict = {}


def v3_absent(e: "P34Error") -> bool:
    if e.status not in (404, 405):
        return False
    if e.body is not None:
        return e.body == {"detail": "Not Found"}
    return e.detail == "Not Found"


def mark_v3_absent(why: str = "", business_id: str | None = None, *, say: bool = True) -> None:
    db.set_setting("p34_v3_absent_until", time.time() + V3_ABSENT_S)
    _v3_cache.clear()
    if say:
        events.emit("system", "P34's v3 API (the context cache) is not available to this key — fits go to v2 for an "
                    "hour" + (f" ({why})" if why else ""), business_id=business_id)


def _v3_key() -> tuple[str, str]:
    key = account.p34_key() or ""
    return config.v3_url(config.P34_API_URL), hashlib.sha256(key.encode()).hexdigest()[:16]


def v3_capabilities(*, refresh: bool = False) -> dict | None:
    if float(db.get_setting("p34_v3_absent_until", 0) or 0) > time.time():
        return None
    ck = _v3_key()
    hit = _v3_cache.get(ck)
    if hit and not refresh and time.time() - hit["at"] < V3_AVAILABLE_S:
        return hit["doc"] if hit["ok"] else None
    doc, ok = None, False
    from . import outbound
    try:
        r = outbound.get(f"{ck[0]}/", headers=_headers(), timeout=20)
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code == 200 and isinstance(data, dict):
            doc, ok = data, True
        elif r.status_code in (404, 405) and data == {"detail": "Not Found"}:
            mark_v3_absent(f"GET /v3/ answered HTTP {r.status_code}", say=False)
            return None
    except httpx.HTTPError:
        pass
    if len(_v3_cache) > 50:
        _v3_cache.clear()
    _v3_cache[ck] = {"at": time.time(), "ok": ok, "doc": doc}
    return doc


_v1_cache: dict = {}


def v1_capabilities() -> dict:
    base = base_url(API_V1)
    hit = _v1_cache.get(base)
    if hit and time.time() - hit["at"] < V3_AVAILABLE_S:
        return hit["doc"]
    doc: dict = hit["doc"] if hit else {}
    from . import outbound
    try:
        r = outbound.get(f"{base}/", headers=_headers(), timeout=20)
        if r.status_code < 500:
            data = r.json() if r.status_code == 200 else None
            doc = data if isinstance(data, dict) else {}
    except httpx.HTTPError:
        pass
    except ValueError:
        doc = {}
    _v1_cache[base] = {"at": time.time(), "doc": doc}
    return doc


def profit_source_on() -> bool:
    if not _source_wanted() or not _lists_source(v1_capabilities()):
        return False
    v3 = v3_capabilities()
    return v3 is None or _lists_source(v3)


def own_source_on() -> bool:
    v3 = v3_capabilities()
    return _lists_own(v1_capabilities()) and (v3 is None or _lists_own(v3))


def _lists_own(doc: dict) -> bool:
    words = doc.get("profit_source_values")
    return isinstance(words, list) and OWN_SOURCE in words


def _source_wanted() -> bool:
    return not config.P34_API_V2_URL and \
        os.environ.get("HCB_PROFIT_SOURCE", "on").strip().lower() not in ("off", "0", "false", "no")


def _lists_source(doc: dict) -> bool:
    listed = doc.get("menus_optional_columns")
    return isinstance(listed, list) and PROFIT_SOURCE in listed


def source_refused(refusal: Any) -> None:
    if PROFIT_SOURCE in str(refusal):
        _v1_cache.clear()
        _v3_cache.clear()


def profit_source_known() -> bool:
    def fresh(hit: dict | None) -> bool:
        return bool(hit) and time.time() - hit["at"] < V3_AVAILABLE_S
    if not _source_wanted():
        return True
    hit = _v1_cache.get(base_url(API_V1))
    if not fresh(hit) or not _lists_source(hit["doc"]):
        return fresh(hit)
    return float(db.get_setting("p34_v3_absent_until", 0) or 0) > time.time() or fresh(_v3_cache.get(_v3_key()))


def v3_available() -> bool:
    return v3_capabilities() is not None


def api_for(mock: bool = False, model: str | None = None, b: dict | None = None) -> str:
    mode = settings(b)["p34_api_mode"]
    if mode not in (API_V2, API_V3, API_AUTO):
        return API_V1
    if not mock and account.is_free_key():
        return API_V1
    if (mode in (API_V3, API_AUTO) and not mock and v3_available()
            and (not model or model == V2_MODEL or model in v2_models())):
        return API_V3
    if float(db.get_setting("p34_v2_absent_until", 0) or 0) > time.time():
        return API_V1
    if model and model != V2_MODEL and model not in v2_models():
        return API_V1
    return API_V2


V1_SERVES = "P34 serves this fit on v1 only"


def v1_only(e: "P34Error") -> str | None:
    text = json.dumps(e.detail, default=str) if not isinstance(e.detail, str) else e.detail
    if e.status in (404, 405):
        return "P34's v2 API is not available"
    if e.status in (403, 422) and "/v1/fit" in text:
        return V1_SERVES
    if e.status == 422 and "unknown model" in text:
        return "v2 does not offer this model"
    if e.status == 503 and "not available on this server" in text:
        return "v2's progressive model is not available right now"
    return None


_RISK_GUARD: contextvars.ContextVar = contextvars.ContextVar("p34_risk_guard", default=None)


def _call(method: str, path: str, body: dict | None = None, timeout: float = 300) -> dict:
    from . import outbound
    guard = _RISK_GUARD.get()
    if method == "POST" and path in ("/fit", "/validate", "/context") and not guard:
        raise ValueError("Missing Risk guard for P34 request")
    with contextlib.ExitStack() as stack:
        def trace(event, info):
            if event.endswith(".send_request_headers.started"):
                stack.enter_context(fit_confidence.sending(guard, body))
                guard["sent_at"] = time.time()
            elif event.endswith(".send_request_headers.complete"):
                stack.close()

        r = outbound.request(method, f"{base_url()}{path}", json=body, headers=_headers(), timeout=timeout,
                             **({"extensions": {"trace": trace}} if guard else {}))
    try:
        data = r.json()
    except ValueError:
        data = {"detail": r.text[:2000]}
    if r.status_code >= 400:
        raise P34Error(r.status_code, data.get("detail", data) if isinstance(data, dict) else data, body=data)
    return data


def _encode(df: pd.DataFrame) -> str:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return base64.b64encode(buf.getvalue()).decode()


def left_out(policy: Any = None, blank: Any = None) -> dict | None:
    policy, ids = norm_policy(policy), norm_blank(blank)
    if policy == "all" and not ids:
        return None
    return {"policy": policy, "blank": ids}


def description_text(folder: str | pathlib.Path, window: Any = None, base: str | None = None,
                     omitted: Any = None) -> str:
    if base is None:
        p = pathlib.Path(folder) / "business_description.md"
        text = p.read_text() if p.exists() else ""
    else:
        text = base
    try:
        from . import contract
        text += contract.line_item_for_p34(folder, description=text)
    except Exception:
        pass
    if norm_window(window):
        from .fit_window import p34_note
        text += p34_note(window, omitted)
    return text


def accepted_description(b: dict) -> str:
    from . import descriptions
    return descriptions.accepted_text(b)


def _base(b: dict) -> tuple[str | None, str | None]:
    """descriptions.request_text for a business with an id ((None, None) otherwise: the file is read)."""
    if not b.get("id"):
        return None, None
    from . import descriptions
    return descriptions.request_text(b)


def horizon_of(b: dict | None) -> int | None:
    try:
        from .writeoff_horizon import weeks_of
        return weeks_of(b) if b else None
    except Exception:
        return None


def job_horizon(job: dict | None) -> int | None:
    try:
        from .writeoff_horizon import PARAMETER
        return _pos_int(((job or {}).get("market_type") or {}).get("parameters", {}).get(PARAMETER))
    except Exception:
        return None


def window_of(b: dict | None) -> dict:
    """The business's fit data amount (businesses.fit_data, set on the Data tab — fit_window.py), normalised."""
    return norm_window((b or {}).get("fit_data"))


def menu_quote_source(stats: dict, stamp, columns) -> None:
    """Bind the menu-only submission to its own offers, including only amounts sent in this schema."""
    if stamp and {"key", "qty"} <= set(columns):
        money = [c for c in ("unit_cost", "unit_price", "unit_fee") if c in columns]
        stats.update(quote_source=stamp, quote_columns=money)


def task_rows(folder: str | pathlib.Path, columns: list | None = None, stats: dict | None = None
              ) -> pd.DataFrame | None:
    path = table_path(folder, "current_menu")
    sig = file_sig(path)
    cur = load(folder, "current_menu")
    if cur is None:
        sig = None
        cur = load(folder, "menus")
    if cur is None:
        return None
    if {"T", "menu"} <= set(cur.columns):
        cur = cur[(cur["T"] == 0) & (cur["menu"] == 0)]
    cur = cur.drop(columns=[c for c in NOT_SENT if c in cur.columns])
    source_columns = set(cur.columns)
    names = [str(c[0]) for c in (columns or []) if isinstance(c, (list, tuple)) and c and str(c[0]) not in NOT_SENT]
    if names:
        cur = cur.reindex(columns=names)
    if isinstance(stats, dict):
        stats.update(request_counts(cur, None), part="menu", menus_total=0, rows_total=0)
        if sig and file_sig(table_path(folder, "current_menu")) == sig:
            menu_quote_source(stats, [path.name, sig[1], sig[2]], source_columns.intersection(cur.columns))
    return cur


def request_market_type(b: dict, *, reuse: bool = False) -> dict:
    from . import outcome_bounds
    from .writeoff_horizon import market_type, weeks_of
    mt = {} if reuse else market_type(weeks_of(b))
    bounds = outcome_bounds.parameters(b)
    if bounds:
        mt = {"parameters": {**(mt.get("parameters") or {}), **bounds}}
    return mt


def build_body(b: dict, *, model: str | None = None, mock: bool = False,
               confidence_correction: float | None = None, window: Any = None, stats: dict | None = None,
               policy: Any = None, base: str | None = None, max_updates: int | None = None,
               part: str = "full", columns: list | None = None, blank: Any = None, risk: Any = None,
               context: Any = None) -> dict:
    """The /validate and /fit JSON, in-process (the tests' sender — _post_tables while child_mode is off; the app streams the same bytes from the same folder in its uploader child)."""
    _part(part)
    if part == "menu":
        cur = task_rows(b["folder"], columns, stats)
        if cur is None or not len(cur):
            raise ValueError("the current menu has no T=0 rows (menu 0) to send")
        body: dict[str, Any] = {"menus": _encode(cur)}
        if model:
            body["model"] = model
        if confidence_correction is not None:
            body["confidence_correction"] = float(confidence_correction)
        if max_updates:
            body["max_updates"] = int(max_updates)
        mt = request_market_type(b, reuse=True)
        if mt:
            body["market_type"] = mt
        if isinstance(stats, dict):
            stats.update(menus_bytes=len(body["menus"]), sales_bytes=0)
        return body
    from . import column_notes, p34_request, p34_upload
    window = window_of(b) if window is None else window
    if base is None:
        base = _base(b)[0]
    policy = policy_of(b) if policy is None else norm_policy(policy)
    blank = blank_of(b) if blank is None else norm_blank(blank)
    risk = _risk_arg(b, risk)
    kept_at = p34_request.prepare(b, window=window, policy=policy, blank=blank, risk=risk, base=base)
    try:
        doc = p34_request.call_doc(kept_at, model=model, mock=mock, confidence_correction=confidence_correction,
                                   max_updates=max_updates, context=context,
                                   notes=column_notes.for_kept(b, kept_at))
        if p34_upload.refusal(doc, kept_at, root=p34_request.root()) is not None:
            raise ValueError(p34_upload.CHANGED)
        body = json.loads(b"".join(p34_upload.body(doc)))
    except (ValueError, OSError) as e:
        if isinstance(e, ValueError) and str(e) != p34_upload.CHANGED:
            raise
        raise _folder_changed(kept_at) from None
    if isinstance(stats, dict):
        stats.update(doc["stats"])
    return body


def child_mode() -> bool:
    return os.environ.get("HCB_P34_CHILD", "on").strip().lower() not in ("off", "0", "false", "no")


def _remember_request(b: dict, path: str, window: Any, out: dict, sent: dict | None, record: bool = True) -> None:
    try:
        s = dict(out["sent"])
        if sent is not None:
            sent.update(s)
        if b.get("id") and record:
            db.merge_meta(b["id"], last_request={**s, "path": path, "at": time.time(), "window": window,
                                                 "answer": out.get("error") or "ok", "status": out.get("status"),
                                                 "kind": out.get("kind")})
    except Exception:
        pass


def _disk_scratch(b: dict) -> str:
    from . import p34_request, ram
    root = pathlib.Path(ram.scratch_dir(b.get("id")) or
                        str(pathlib.Path(b["folder"]) / ".p34-scratch")).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if p34_request.memory_fs(root):
        raise ValueError("P34 request scratch is on tmpfs; configure HCB_HOME on disk before building a fit")
    return tempfile.mkdtemp(prefix="p34-request-", dir=root)


BUILD_TABLES = ("menus", "current_menu", "sales")
BUILD_EXPECT_MIN_MB, BUILD_EXPECT_MAX_MB, BUILD_NEED_MIN_MB = 512, 2048, 384


SCORES_BUILD_NAME = "request+scores"
KEPT_BUILD_NAME = "request-kept"
KEPT_BASE, KEPT_PER_MENU = 64 * 1024 * 1024, 4096
KEPT_PER_DEAL, KEPT_PER_ROW = 160, 12
SCORES_PER_BYTE = {".parquet": 5.0, ".csv": 2.5}


def scores_extra(b: dict, job: dict | None) -> int:
    try:
        raw = (job or {}).get("label_risk")
        if not raw:
            return 0
        from . import recon, risk_cut
        if not risk_cut.needs_score(raw):
            return 0
        path = recon.scores_path(b.get("folder") or "")
        return int(path.stat().st_size * SCORES_PER_BYTE.get(path.suffix, 5.0)) if path else 0
    except Exception:
        return 0


def build_name(extra: int = 0, keep: bool = False) -> str:
    if keep:
        return KEPT_BUILD_NAME + ("+scores" if extra else "")
    return SCORES_BUILD_NAME if extra else "request"


def build_need(b: dict, extra: int = 0, keep: bool = False) -> dict:
    from . import ram
    if ram.estimate(ram.op_key(b.get("id"), "p34_build", build_name(extra, keep)))["need"]:
        return {}
    data = pathlib.Path(str(b.get("folder") or "")) / "data"
    size = 0
    for name in BUILD_TABLES:
        for path in (data / f"{name}.parquet", data / f"{name}.csv"):
            try:
                size += path.stat().st_size
            except OSError:
                pass
    expect = min(max(256 * ram.MIB + 2 * size, BUILD_EXPECT_MIN_MB * ram.MIB), BUILD_EXPECT_MAX_MB * ram.MIB)
    floor = extra + (kept_extra(b, floor=True) if keep else 0)
    extra += kept_extra(b) if keep else 0
    return {"expect": int(expect + extra), "min_need": int(min(expect, BUILD_NEED_MIN_MB * ram.MIB) + floor)}


def kept_extra(b: dict, floor: bool = False) -> int:
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}

    def sent(d: Any, key: str) -> int:
        d = d if isinstance(d, dict) else {}
        v = d.get(key)
        return int(v) if d.get("part") != "menu" and isinstance(v, (int, float)) and not isinstance(v, bool) \
            and v > 0 else 0
    lv = meta.get("last_validate")
    lvs = lv.get("sent") if isinstance(lv, dict) else None
    menus = sent(meta.get("last_request"), "history_menus") or sent(lvs, "history_menus")
    if floor:
        return KEPT_BASE + KEPT_PER_MENU * menus
    rows = sent(meta.get("last_request"), "history_rows") or sent(lvs, "history_rows")
    deals, dup = _known_deals(b.get("folder"))
    if dup > 0.01 * rows:
        deals = 0
    deals = min(deals, rows) if deals and rows else (deals or rows)
    return KEPT_BASE + KEPT_PER_MENU * menus + KEPT_PER_DEAL * deals + KEPT_PER_ROW * rows


def _known_deals(folder: Any) -> tuple[int, int]:
    def num(v: Any) -> int:
        return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
    try:
        with _measure_lock:
            hit = _grouping_shapes.get(str(pathlib.Path(str(folder)))) if folder else None
        shape = hit[1] if hit and isinstance(hit[1], dict) else {}
        return num(shape.get("deals")), num(shape.get("duplicates"))
    except Exception:
        return 0, 0


def batch_mb(b: dict, op: Any, asked: bool) -> int:
    from . import ram
    lease = op.cap or op.need
    if asked and (getattr(op, "operation_scope", False) or not op.cap):
        lease = max(lease - kept_extra(b), min(lease, BATCH_FLOOR_MB * ram.MB))
    return max(1, int(lease / ram.MB))


BATCH_FLOOR_MB = 256
MENU_EXPECT_MIN_MB, MENU_EXPECT_MAX_MB, MENU_NEED_MIN_MB = 192, 1024, 128


def menu_need(b: dict) -> dict:
    from . import ram
    if ram.estimate(ram.op_key(b.get("id"), "p34_build", "menu"))["need"]:
        return {}
    data = pathlib.Path(str(b.get("folder") or "")) / "data"
    size = 0
    for name in ("current_menu", "menus"):
        for path in (data / f"{name}.parquet", data / f"{name}.csv"):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            break
        if size:
            break
    expect = min(max(128 * ram.MIB + 2 * size, MENU_EXPECT_MIN_MB * ram.MIB), MENU_EXPECT_MAX_MB * ram.MIB)
    return {"expect": int(expect), "min_need": int(min(expect, MENU_NEED_MIN_MB * ram.MIB))}


def _request_stage(b: dict, job: dict, *, build: bool, timeout: float, hold=None, on_lease=None) -> dict:
    from . import ram
    kind = "p34_build" if build else "p34"
    module = "bizbuilder.p34_build" if build else "bizbuilder.p34_upload"
    menu = build and job.get("part") == "menu"
    extra = scores_extra(b, job) if build and not menu else 0
    keep = bool(build and not menu and job.get("keep"))
    limits = (menu_need(b) if menu else build_need(b, extra, keep)) if build \
        else {"expect": 64 * ram.MIB, "cap": 128 * ram.MIB}
    try:
        op = ram.wait_for(business_id=b.get("id"), kind=kind,
                          name=("menu" if menu else build_name(extra, keep)) if build else "upload",
                          command=f"P34 {'build' if build else 'upload'} {job['path']}",
                          deadline=job.get("send_by"), **limits)
    except ram.PastDeadline:
        raise TooLate("its menu expired while the request waited for memory") from None
    except (ram.HostRefused, ram.Stopped) as e:
        raise BuildDeferred(str(e)) from None
    if job.get("send_by") and time.time() >= job["send_by"]:
        ram.finish(op, None, outcome="stopped", reason="its menu expired before the request started")
        raise TooLate("its menu expired before the request started")
    why = hold() if hold else ""
    if why:
        ram.finish(op, None, outcome="stopped", reason=why)
        raise ValueError(why)
    if on_lease is not None:
        try:
            named = on_lease(job)
        except BaseException:
            ram.finish(op, None, outcome="stopped", reason="the request could not be named")
            raise
        if named is None:
            ram.finish(op, None, outcome="stopped", reason="the same request was built meanwhile")
            return {"ok": True, "reused": True}
        job = named
    if keep:
        job = {**job, "batch_mb": batch_mb(b, op, bool(limits))}
    res: dict = {}
    early = None
    try:
        res = ram.run_process(op, [sys.executable, "-m", module], input_text=json.dumps(job), timeout=timeout,
                              cwd=str(pathlib.Path(__file__).resolve().parent.parent), stderr_apart=True, keep=None)
    finally:
        early = _last_json(res) if build and res and not res.get("timed_out") else None
        early = early if isinstance(early, dict) and early.get("error") in ("deferred", "value") else None
        end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                         outcome="timeout" if res.get("timed_out") else "stopped" if early else None if res
                         else "failed",
                         reason=f"the build answered before it built: {str(early.get('message') or '')[:200]}"
                         if early else "" if res else "the request stage could not start")
    out = early
    if out is None and job.get("journal"):
        try:
            out = json.loads((pathlib.Path(job["journal"]) / "response.json").read_text())
        except (OSError, ValueError):
            pass
    if out is None:
        out = _last_json(res)
    if isinstance(out, dict):
        return out
    if not build and job.get("path") == "/context":
        pending = pending_context(b)
        if pending:
            raise SubmissionUnknown("P34 may already have accepted the context build", pending)
    elif not build:
        ensure_submission_known(b)
    why = (end.get("reason") or "request stage stopped") if end.get("outcome") in ram.STOPPED else (
        "request stage timed out" if res.get("timed_out") else f"request stage exited {res.get('code')}")
    if build or end.get("outcome") in ram.STOPPED:
        raise BuildDeferred(why)
    raise (httpx.TimeoutException if res.get("timed_out") else httpx.TransportError)(why)


def _last_json(res: dict | None) -> Any:
    """A child's answer: the last non-empty line of its stdout as JSON — None when there is none or it is not JSON."""
    lines = [ln for ln in ((res or {}).get("out") or "").splitlines() if ln.strip()]
    try:
        return json.loads(lines[-1]) if lines else None
    except ValueError:
        return None


_SEND_HOLD: contextvars.ContextVar = contextvars.ContextVar("p34_send_hold", default=None)


def _send_hold(path: str) -> None:
    chk = _SEND_HOLD.get()
    if chk is None or path != "/fit":
        return
    why = chk()
    if why:
        raise ValueError(why)


def _folder_changed(kept_at: Any) -> BuildDeferred:
    from . import p34_request, p34_upload
    p34_request.discard(kept_at)
    return BuildDeferred(f"{p34_upload.CHANGED} — nothing was sent; the request is built again",
                         cause="folder_changed")


def _remember_late(b: dict, path: str, window: Any, e: TooLate, sent: dict | None, record: bool) -> None:
    if isinstance(getattr(e, "sent", None), dict):
        _remember_request(b, path, window, {"error": "late", "sent": e.sent}, sent, record)


PARTS = ("full", "menu")


def _part(part: Any) -> None:
    if part not in PARTS:
        raise TypeError(f"a P34 request is part 'full' or 'menu', not {part!r}")


def _call_dir(b: dict) -> str:
    from . import p34_request
    try:
        return str(p34_request.calls_dir(p34_request._bid(b)))
    except (OSError, ValueError):
        return _disk_scratch(b)


def _kept_call(kept_at: pathlib.Path, scratch: str, *, model: str | None, mock: bool, drop_model: bool,
               confidence_correction: float | None, max_updates: int | None, context: Any,
               send_by: float | None, notes: dict | None = None) -> dict:
    from . import p34_request, p34_upload
    try:
        path = p34_request.call_manifest(kept_at, model=model, mock=mock, drop_model=drop_model,
                                         confidence_correction=confidence_correction, max_updates=max_updates,
                                         context=context, notes=notes, out_dir=scratch)
    except ValueError as e:
        if str(e) != p34_upload.CHANGED:
            raise
        raise _folder_changed(kept_at) from None
    doc = json.loads(path.read_text())
    if send_by and time.time() >= send_by:
        return {"error": "late", "message": "its menu expired while the request was built", "sent": doc["stats"]}
    return {"ok": True, "manifest": str(path), "sent": doc["stats"], "columns": doc.get("columns")}


def _post_tables(path: str, b: dict, *, model: str | None = None, mock: bool = False, drop_model: bool = False,
                 timeout: float = 300, confidence_correction: float | None = None, window: dict | None = None,
                 send_by: float | None = None, sent: dict | None = None, policy: str | None = None,
                 base: str | None = None, api: str | None = None, max_updates: int | None = None,
                 submission_context: dict | None = None, part: str = "full", v3ctx: dict | None = None,
                 token: str | None = None, columns: list | None = None, info: dict | None = None,
                 blank: Any = None, step_cap: int | None = None, risk: Any = None, record: bool = True,
                 full_check: bool = False) -> dict:
    _part(part)
    from . import risk as risk_record
    active = risk_record.active_confidence(b)
    if confidence_correction is not None and confidence_correction != active["cc"]:
        raise BuildDeferred("Risk changed. Replan the fit with the active model confidence.", cause="risk_changed")
    confidence_correction = active["cc"]
    guard = {"business_id": b.get("id"), "db": str(config.DB_PATH), "default": risk_record.cc_own(),
             "expected": active}
    if submission_context is not None:
        submission_context["risk_confidence"] = active
    max_updates = max_updates if api in PROGRESSIVE and part != "menu" else None
    if step_cap and api in PROGRESSIVE:
        max_updates = min(int(step_cap), int(max_updates or step_cap))
    window = capped(b["folder"], window_of(b) if window is None else norm_window(window), horizon_of(b))
    policy = policy_of(b) if policy is None else norm_policy(policy)
    blank = blank_of(b) if blank is None else norm_blank(blank)
    risk = _risk_arg(b, risk) if part == "full" else {}
    if base is None:
        base = _base(b)[0]
    gate = part == "full" and path in BALANCE_PATHS and bool(b.get("id"))
    hkey = None
    if gate:
        from . import label_balance
        hkey = label_balance.key_for(b, window, policy, blank, risk)
        if hkey and (record or full_check):
            label_balance.precheck(b, hkey)
    if not child_mode():
        if send_by and time.time() >= send_by:
            raise TooLate("its menu expired before the request was built")
        stats: dict = {}
        try:
            body = build_body(b, model=None if drop_model else model, mock=mock,
                              confidence_correction=confidence_correction, window=window, stats=stats, policy=policy,
                              base=base, max_updates=max_updates, blank=blank, **({"risk": risk} if risk else {}),
                              **({"part": part, "columns": columns} if part != "full" else {}),
                              **({"context": v3ctx} if v3ctx is not None and part == "full" else {}))
        except TooLate as e:
            _remember_late(b, path, window, e, sent, record)
            raise
        if gate:
            try:
                label_balance.after_build(b, stats, hkey, source=path.strip("/"), record=record, full=full_check)
            except HistoryRefused:
                if "history_rows" in stats:
                    _remember_request(b, path, window, {"sent": stats, "error": "history"}, sent, record)
                raise
        if v3ctx is not None:
            body["context"] = v3ctx
        if send_by and time.time() >= send_by:
            if "history_rows" in stats:
                _remember_request(b, path, window, {"sent": stats, "error": "late"}, sent, record)
            raise TooLate("its menu expired while the request was built")
        _send_hold(path)
        fit_confidence.check(body, active)
        with using(api):
            token_guard = _RISK_GUARD.set(guard)
            try:
                if b.get("id") and risk_record.active_confidence(db.business(b["id"]) or b) != active:
                    raise BuildDeferred("Risk changed before upload. Rebuild this fit.", cause="risk_changed")
                started = time.time()
                res = _call("POST", path, body, timeout=timeout)
                if submission_context is not None:
                    submission_context["risk_confidence"] = {**active, "sent_at": guard.get("sent_at", started)}
            except fit_confidence.Changed as exc:
                raise BuildDeferred(str(exc), cause="risk_changed") from exc
            except httpx.TransportError as e:
                e.wait_s = timeout
                raise
            finally:
                _RISK_GUARD.reset(token_guard)
        if "history_rows" in stats:
            _remember_request(b, path, window, {"sent": stats}, sent, record)
        return res
    if path == "/fit":
        recovered = ensure_submission_known(b)
        if recovered:
            return recovered
    url = base_url(api or API_V1)
    kept_at = None
    if part == "full":
        from . import column_notes, p34_request
        try:
            kept_at = p34_request.prepare(b, window=window, policy=policy, blank=blank, risk=risk, base=base,
                                          send_by=send_by, path=path)
        except TooLate as e:
            _remember_late(b, path, window, e, sent, record)
            raise
    else:
        job = {"folder": str(b["folder"]), "path": path, "model": model, "mock": mock, "drop_model": drop_model,
               "confidence_correction": confidence_correction, "window": window, "label_policy": policy,
               "description": base, "send_by": send_by, "timeout": timeout, "url": url,
               "max_updates": max_updates, "part": part, "columns": columns}
        if blank:
            job["label_blank"] = blank
        mt = request_market_type(b, reuse=True)
        if mt:
            job["market_type"] = mt
        if v3ctx is not None:
            job["context"] = v3ctx
    scratch = _call_dir(b) if kept_at is not None else _disk_scratch(b)
    wait = timeout
    try:
        if kept_at is not None:
            built = _kept_call(kept_at, scratch, model=model, mock=mock, drop_model=drop_model,
                               confidence_correction=confidence_correction, max_updates=max_updates, context=v3ctx,
                               send_by=send_by, notes=column_notes.for_kept(b, kept_at))
        else:
            built = _request_stage(b, {**job, "scratch": scratch}, build=True, timeout=900)
        if isinstance(info, dict) and built.get("columns"):
            info["columns"] = built["columns"]
        stage = "build"
        if not built.get("ok"):
            out = built
        else:
            if gate:
                try:
                    label_balance.after_build(b, built.get("sent"), hkey, source=path.strip("/"), record=record,
                                              full=full_check)
                except HistoryRefused:
                    if isinstance(built.get("sent"), dict):
                        _remember_request(b, path, window, {"sent": built["sent"], "error": "history"}, sent, record)
                    raise
            _send_hold(path)
            stage = "upload"
            upload = {"manifest": built["manifest"], "path": path, "url": url, "risk_guard": guard,
                      "send_by": send_by, "timeout": wait, "headers": _headers()}
            if kept_at is not None:
                upload["root"] = str(p34_request.root())
            if path in ("/fit", "/context"):
                from .p34_upload import durable_json
                journal = _submission_journal(b, {"api": api or API_V1, "window": window,
                                                  "model": model, "sent": built.get("sent"),
                                                  "context": submission_context},
                                              token=token, root_name=CONTEXTS if path == "/context" else SUBMISSIONS)
                upload["journal"] = str(journal)
            live = pathlib.Path(upload["journal"]).name if upload.get("journal") else None
            if live:
                with _uploading_lock:
                    _UPLOADING.add(live)
            try:
                out = _request_stage(b, upload, build=False, timeout=wait + 30,
                                     hold=_SEND_HOLD.get() if path == "/fit" else None)
            except httpx.TransportError as e:
                e.wait_s = wait
                raise
            except (TooLate, BuildDeferred, ValueError):
                if upload.get("journal"):
                    state_path = pathlib.Path(upload["journal"]) / "state.json"
                    state = json.loads(state_path.read_text())
                    if state.get("state") == "prepared":
                        state.update(state="not_sent", updated_at=time.time())
                        durable_json(state_path, state)
                raise
            finally:
                if live:
                    with _uploading_lock:
                        _UPLOADING.discard(live)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if kept_at is not None and stage == "upload" and out.get("error") == "value":
        from . import p34_upload
        if out.get("message") == p34_upload.CHANGED:
            raise _folder_changed(kept_at)
    risk_held = stage == "upload" and out.get("error") == "deferred"
    if isinstance(out.get("sent"), dict) and not risk_held:
        _remember_request(b, path, window, out, sent, record)
    if out.get("ok"):
        if out.get("risk_sent_at") and submission_context is not None:
            submission_context["risk_confidence"] = {**active, "sent_at": out["risk_sent_at"]}
        return out.get("data") or {}
    kind = out.get("error")
    if kind == "unknown":
        raise SubmissionUnknown(out.get("message") or "P34 acceptance is unknown", pending_submission(b))
    if kind == "p34":
        raise P34Error(int(out.get("status") or 500), out.get("detail"), body=out.get("body"))
    if kind == "deferred":
        raise BuildDeferred(out.get("message") or "the request build must be retried",
                            cause="risk_changed" if stage == "upload" else "tables_changed")
    if kind == "value":
        raise ValueError(out.get("message") or "the tables cannot make a request")
    if kind == "late":
        raise TooLate(out.get("message") or "its menu expired before the request was sent")
    if kind == "transport":
        exc = getattr(httpx, str(out.get("kind")), None)
        if out.get("kind") == "TimeoutError":
            exc = httpx.TimeoutException
        if not (isinstance(exc, type) and issubclass(exc, httpx.TransportError)):
            exc = httpx.TransportError
        err = exc(out.get("message") or "P34 did not answer")
        err.wait_s = wait
        raise err
    if stage == "upload":
        raise BuildFailed(f"{out.get('kind') or 'error'} while uploading the request: {out.get('message')}",
                          stage="upload")
    raise BuildFailed(f"{out.get('kind') or 'error'} while building the request: {out.get('message')}")


REQUEST_TABLES = ("menus", "current_menu", "sales")
BALANCE_PATHS = ("/validate", "/fit", "/context")


def request_sig(folder: str | pathlib.Path, window: Any = None, policy: Any = None, base: str | None = None,
                blank: Any = None, risk: Any = None, grouping: str | None = None,
                horizon: int | None = None, bounds: dict | None = None) -> dict:
    tables = {}
    for name in REQUEST_TABLES:
        p = table_path(folder, name)
        s = file_sig(p)
        tables[name] = [p.name, s[1], s[2]] if p and s else None
    text = description_text(folder, window, base, left_out(policy, blank))
    out = {"tables": tables, "description": hashlib.sha256(text.encode()).hexdigest()[:24],
           "window": norm_window(window)}
    if norm_policy(policy) != "all":
        out["policy"] = norm_policy(policy)
    if norm_blank(blank):
        out["blank"] = norm_blank(blank)
    if risk:
        from . import risk_cut
        setting = risk_cut.norm(risk)
        if setting:
            out["risk"] = dict(setting)
            if risk_cut.needs_score(setting):
                from . import recon
                out["risk"]["scores"] = recon.scores_sig(folder)
    if grouping:
        out["grouping"] = str(grouping)
    if horizon:
        out["horizon"] = int(horizon)
    if bounds:
        out["bounds"] = {k: bounds[k] for k in sorted(bounds)}
    from . import label_balance, recon
    ev = (recon.evidence_sig(folder) if label_balance.enabled() and label_balance.evidence_mode() != "off"
          else None)
    if ev:
        out["evidence"] = ev
    if profit_source_on():
        out[PROFIT_SOURCE] = 2 if own_source_on() else 1
    return out


VALIDATE_REUSE_S = 3600


def _rebuilt_on_schedule(b: dict, lv: dict, cur: dict) -> bool:
    was = lv["sig"]
    if {k: v for k, v in cur.items() if k != "tables"} != {k: v for k, v in was.items() if k != "tables"}:
        return False
    for name, sig in cur["tables"].items():
        if sig == (was.get("tables") or {}).get(name):
            continue
        at = sig[1] / 1e9 if sig else 0
        op = db.q1("SELECT command FROM ram_ops WHERE business_id=? AND kind IN ('collector','monitor') AND run_id IS NULL "
                   "AND outcome='ok' AND started_at>=? AND started_at<=? AND ended_at>=? LIMIT 1",
                   (b["id"], float(lv.get("at") or 0), at, at))
        if not op:
            return False
        for word in op["command"].split():
            script = pathlib.Path(b["folder"], word.strip("'\""))
            if script.suffix == ".py" and script.is_file() and script.stat().st_mtime > float(lv.get("at") or 0):
                return False
    return True


def validated_for(b: dict, window: Any, now: float | None = None, rebuilt: bool = False) -> dict | None:
    lv = (b.get("meta") or {}).get("last_validate") or {}
    if not lv.get("ok") or lv.get("local") or not isinstance(lv.get("sig"), dict):
        return None
    if (now or time.time()) - float(lv.get("at") or 0) > VALIDATE_REUSE_S:
        return None
    try:
        gfp = _grouping_fp(b)
        from . import outcome_bounds
        from .writeoff_horizon import weeks_of
        h = weeks_of(b)
        bounds = outcome_bounds.parameters(b)
        cur = json.loads(json.dumps(request_sig(b["folder"], window, policy_of(b), _base(b)[0], blank_of(b),
                                                risk_of(b), **({"grouping": gfp} if gfp else {}),
                                                **({"horizon": h} if h else {}),
                                                **({"bounds": bounds} if bounds else {}))))
    except Exception:
        return None
    if cur != lv["sig"] and not (rebuilt and _rebuilt_on_schedule(b, lv, cur)):
        return None
    from . import label_balance
    if not label_balance.validated(db.business(b["id"]) or b, lv):
        return None
    if _local_refusals(b["folder"], window, **({"bid": b["id"]} if gfp else {})) or _reference_refusals(b):
        return None
    return lv


FIT_TIMEOUT_S = 600


def _local_refusals(folder: str | pathlib.Path, window: Any, bid: str | None = None) -> list[dict]:
    try:
        return input_refusals(measure(folder, window=window, **({"bid": bid, "grouping_wait": True} if bid else {})))
    except Exception:
        return []


def validate_left_out_words(lv: dict | None, past: bool = False) -> str:
    try:
        u = (lv or {}).get("unsettled")
        if not isinstance(u, dict) or not u.get("menus"):
            return ""
        n, hz = int(u["menus"]), _pos_int((lv or {}).get("horizon"))
        return HISTORY_WORDS["validate_left_out_past" if past else "validate_left_out"].format(
            menus=n, s="" if n == 1 else "s", rows=int(u.get("rows") or 0),
            horizon=HISTORY_WORDS["validate_horizon"].format(h=hz) if hz else "")
    except Exception:
        return ""


def _validate_split(b: dict, window: Any) -> str:
    try:
        return split_line(measure(b["folder"], window=window, bid=b["id"]))
    except Exception:
        return ""


def _confirm(b: dict, sent: dict | None, report: Any, origin: str, began: float | None = None) -> None:
    try:
        rid = ((sent or {}).get("request") or {}).get("id")
        if not rid:
            return
        from . import p34_confirm
        p34_confirm.confirm(b, rid, report, origin, began=began)
    except Exception:
        pass


def _history_refusal(b: dict, e: HistoryRefused, *, window: Any, policy: str, blank: Any, risk: Any, record: bool,
                     sig: Any, sent: dict) -> dict:
    checked = ("the app's check of the outcomes the request would send (label_balance) — nothing was sent to P34")
    res = {"ok": False, "errors": e.errors, "warnings": [], "history_check": True, "checked": checked}
    if not record:
        return {**res, "sig": sig, "sent": sent}
    res["local_check"] = True
    from .senior import kept_validate_warnings
    kept = kept_validate_warnings(((db.business(b["id"]) or b).get("meta") or {}).get("last_validate"))
    db.merge_meta(b["id"], last_validate={"at": time.time(), "ok": False, "errors": e.errors[:20], "warnings": kept,
                                          "local": True, "history": True, "window": window, "policy": policy,
                                          **({"blank": blank} if blank else {}), **({"risk": risk} if risk else {})})
    events.state(b["id"], "data")
    try:
        from . import menus
        menus.on_validate(b, False)
    except Exception as ex:
        events.emit("error", f"recording the validate on the menu failed: {ex}", business_id=b["id"])
    return res


def validate(b: dict, *, window: Any = None, send_by: float | None = None, record: bool = True,
             held_check: bool = False) -> dict:
    """POST /validate."""
    window = resolve_window(b["folder"], window_of(b) if window is None else norm_window(window), horizon_of(b))
    policy = policy_of(b)
    blank = blank_of(b)
    risk = risk_of(b)
    base = _base(b)[0]
    gfp = _grouping_fp(b)
    from . import outcome_bounds
    from .writeoff_horizon import left_out, note as left_note, weeks_of
    horizon = weeks_of(b)
    bounds = outcome_bounds.parameters(b)
    try:
        sig = request_sig(b["folder"], window, policy, base, blank, risk, **({"grouping": gfp} if gfp else {}),
                          **({"horizon": horizon} if horizon else {}), **({"bounds": bounds} if bounds else {}))
    except Exception:
        sig = None
    refusals = _local_refusals(b["folder"], window, **({"bid": b["id"]} if gfp else {}))
    refusals = refusals + _reference_refusals(b, refusals)
    if refusals and not record:
        return {"ok": False, "errors": refusals, "warnings": [], "local_check": True,
                "checked": "the app's check of P34's grounding limits on what the fit would send — nothing was built "
                           "or sent to P34", "sig": sig, "sent": {}}
    if refusals:
        res = {"ok": False, "errors": refusals, "warnings": [], "local_check": True,
               "checked": "the app's check of P34's grounding limits on what the fit would send — nothing was built "
                          "or sent to P34"}
        from .senior import kept_validate_warnings
        kept = kept_validate_warnings(((db.business(b["id"]) or b).get("meta") or {}).get("last_validate"))
        db.merge_meta(b["id"], last_validate={"at": time.time(), "ok": False, "errors": refusals, "warnings": kept,
                                              "local": True, "window": window, "policy": policy,
                                              **({"blank": blank} if blank else {}),
                                              **({"risk": risk} if risk else {})})
        events.state(b["id"], "data")
        try:
            from . import menus
            menus.on_validate(b, False)
        except Exception as e:
            events.emit("error", f"recording the validate on the menu failed: {e}", business_id=b["id"])
        return res
    sent: dict = {}
    sent_at = time.time()
    try:
        res = _post_tables("/validate", b, drop_model=True, timeout=FIT_TIMEOUT_S, window=window,
                           send_by=send_by, sent=sent, policy=policy, base=base, blank=blank,
                           **({"risk": risk} if risk else {}), **({} if record else {"record": False}),
                           **({"full_check": True} if held_check and not record else {}))
    except HistoryRefused as e:
        return _history_refusal(b, e, window=window, policy=policy, blank=blank, risk=risk, record=record, sig=sig,
                                sent=sent)
    except P34Error as e:
        source_refused(e.detail)
        raise free_key_refusal(e) or e
    source_refused(res.get("errors") if isinstance(res, dict) else None)
    _confirm(b, sent, res.get("report") if isinstance(res, dict) else None, "validate", began=sent_at)
    if not record:
        return {**(res if isinstance(res, dict) else {}), "sig": sig, "sent": sent}
    from . import label_balance
    hbal = label_balance.compact(sent.get("balance"))
    unsettled = left_out(res.get("report") if isinstance(res, dict) else None)
    db.merge_meta(b["id"], last_validate={"at": time.time(), "ok": res.get("ok"),
                                          "errors": res.get("errors", [])[:20], "warnings": res.get("warnings", [])[:20],
                                          "counts": res.get("counts"), "window": window, "sig": sig,
                                          "sent": sent or None, "policy": policy,
                                          **({"blank": blank} if blank else {}),
                                          **({"risk": risk} if risk else {}),
                                          **({"horizon": horizon} if horizon else {}),
                                          **({"bounds": bounds} if bounds else {}),
                                          **({"unsettled": unsettled} if unsettled else {}),
                                          **({"history_balance": hbal} if hbal else {})})
    if unsettled and isinstance(res, dict):
        res = {**res, "unsettled_menus": left_note(unsettled, horizon)}
    split = _validate_split(b, window) if horizon and isinstance(res, dict) else ""
    if split:
        res = {**res, "settled_history": split}
    if window and isinstance(res, dict):
        from .fit_window import short
        res = {**res, "fit_data": f"P34 was sent only the {short(window)} of data/menus (the member's fit data "
                                  "amount, applied by the app) — keep building the full history; an error that the "
                                  "request is too big is the member's to fix (less data on the Data tab: `hcb ask`), "
                                  "never trim for it"}
    if (policy != "all" or blank or risk) and isinstance(res, dict):
        from .label_policy import validate_note
        try:
            from . import profile
            blk = profile.block(b["id"], b)
            late = {"at": sent_at, "until": profile.until_first(b["id"], blk)} if blk.get("horizon") else {}
        except Exception:
            blk, late = None, {}
        try:
            note = validate_note(sent, blk, **late)
        except Exception:
            note = validate_note(sent)
        if note:
            res = {**res, "label_policy": note}
    note = label_balance.validate_note(db.business(b["id"]) or b)
    if note and isinstance(res, dict):
        res = {**res, "history_check": note}
    events.state(b["id"], "data")
    try:
        from . import menus
        menus.on_validate(b, bool(res.get("ok")))
    except Exception as e:
        events.emit("error", f"recording the validate on the menu failed: {e}", business_id=b["id"])
    return res


def models(api_mode: str = API_V1) -> list:
    if api_mode in (API_V3, API_AUTO):
        api_mode = API_V2
    from . import outbound
    try:
        r = outbound.get(f"{base_url(api_mode)}/models", headers=_headers(), timeout=20)
        if r.status_code in (404, 405):
            r = outbound.get(f"{base_url(api_mode)}/", headers=_headers(), timeout=20)
        data = r.json() if r.status_code == 200 else {}
        names = data.get("models", []) if isinstance(data, dict) else []
        names = [n for n in names if isinstance(n, str) and n] if isinstance(names, list) else []
    except (httpx.HTTPError, ValueError):
        return []
    if names and api_mode == API_V2:
        names += hidden_models()
    names = list(dict.fromkeys(names))
    if names and api_mode == API_V2:
        _v2_models.update(at=time.time(), models=list(names))
    return names


V3_OPT = "p34_v3"


def _mode_of(mode: Any, opt: Any) -> str | None:
    """One stored choice (a mode, the v3 opt-in beside it) as the mode it means; None when nothing is stored."""
    if opt in (API_V3, API_AUTO) and mode in (None, "", API_V2, API_V3, API_AUTO):
        return opt
    return mode or None


def own_mode(b: dict | None) -> str | None:
    """The business's own API mode (its meta: the mode and the v3 opt-in beside it), None when it follows the global setting."""
    meta = (b or {}).get("meta") or {}
    return _mode_of(meta.get("p34_api_mode"), meta.get(V3_OPT))


def store_mode(mode: str | None) -> dict:
    if mode in (API_V3, API_AUTO):
        return {"p34_api_mode": API_V2, V3_OPT: mode}
    return {"p34_api_mode": mode, V3_OPT: None}


def settings(b: dict | None = None) -> dict:
    overrides = (b or {}).get("meta") or {}
    mode = own_mode(b)
    if mode is None:
        stored = db.get_setting("p34_api_mode", None)
        if stored is None:
            stored = db.get_setting("p34_api", API_V2)
        mode = _mode_of(stored, db.get_setting(V3_OPT, None)) or API_AUTO
    return {"p34_model": overrides.get("p34_model") or db.get_setting("p34_model", "default"),
            "p34_api_mode": mode}


def shown_mode(mode: str) -> str:
    if mode in (API_V3, API_AUTO) and not v3_available():
        return API_V2
    return mode


def registry(mode: str | None) -> str:
    """The model registry an API mode reads: v3 and auto run v2's progressive models (models()), so a model chosen for one of them stands for the others — only v1 has its own."""
    return API_V1 if mode == API_V1 else API_V2


def check_model(model: Any, api_mode: str, current: str | None = None) -> None:
    if (not isinstance(model, str) or not model
            or (model not in ("default", current) and model not in models(api_mode))):
        raise ValueError("p34_model must be selected from the available P34 models")


def fit_settings(f: dict | None) -> tuple[str | None, float | None]:
    if not f:
        return None, None
    for raw in (f.get("params"), f.get("request")):
        p = db.jload(raw, {}) if isinstance(raw, str) else raw
        if isinstance(p, dict) and (p.get("model") or p.get("confidence_correction") is not None):
            cc = p.get("confidence_correction")
            try:
                cc = float(cc) if cc is not None else None
            except (TypeError, ValueError):
                cc = None
            return (p.get("model") or f.get("model") or None), cc
    return (f.get("model") or None), None


def _id_text(v: Any) -> str | None:
    if v is None or isinstance(v, (bool, dict, list)):
        return None
    s = str(v).strip()
    return s[:200] or None


def fit_window_used(f: dict | None) -> dict:
    for raw in ((f or {}).get("params"), (f or {}).get("request")):
        p = db.jload(raw, {}) if isinstance(raw, str) else raw
        if isinstance(p, dict) and p.get("window"):
            w = norm_window(p["window"])
            if "from" in w:
                n = w.get("menus") or w.get("kept")
                return {"from": w["from"], **({"kept": n} if n else {})}
            return {"share": w["share"]} if "share" in w else w
    return {}


def label_policy_used(f: dict | None) -> str:
    for raw in ((f or {}).get("params"), (f or {}).get("request")):
        p = db.jload(raw, {}) if isinstance(raw, str) else raw
        if isinstance(p, dict) and p.get("label_policy"):
            return norm_policy(p["label_policy"])
    return "all"


def label_blank_used(f: dict | None) -> list[str]:
    for raw in ((f or {}).get("params"), (f or {}).get("request")):
        p = db.jload(raw, {}) if isinstance(raw, str) else raw
        if isinstance(p, dict) and p.get("label_blank"):
            return norm_blank(p["label_blank"])
    return []


def label_risk_used(f: dict | None) -> dict:
    for raw in ((f or {}).get("params"), (f or {}).get("request")):
        p = db.jload(raw, {}) if isinstance(raw, str) else raw
        if isinstance(p, dict) and p.get("risk"):
            from . import risk_cut
            return risk_cut.norm(p["risk"])
    return {}


class ReuseRefused(P34Error):

    def __init__(self, e: P34Error, *, absent: bool = False):
        super().__init__(e.status, e.detail, body=e.body)
        self.absent = absent
        self.code = context_code(e)


class FullRefused(Exception):

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class ContextWait(BuildDeferred):

    def __init__(self, message: str, retry_after: float = DEFERRED_RETRY_S):
        super().__init__(message)
        self.retry_after = float(retry_after)


class TooLateToSend(TooLate):
    pass


def context_code(e: P34Error) -> str | None:
    """A v3 object error's `detail.code` (context_*), else None."""
    d = e.detail
    code = d.get("code") if isinstance(d, dict) else None
    return code if isinstance(code, str) and code.startswith("context_") else None


def _post_fit(b: dict, *, api: str, v3: dict | None = None, full_refused: str = "", **kw) -> tuple[dict, str]:
    role = (v3 or {}).get("role")
    try:
        if api == API_V3:
            if role == "reuse":
                kw3 = {k: v for k, v in kw.items() if k != "max_updates"}
                try:
                    return _post_tables("/fit", b, api=api, part="menu", v3ctx=v3["body"], token=v3.get("token"),
                                        columns=v3.get("columns"), **kw3), api
                except P34Error as e:
                    if not (kw3.get("step_cap") and e.status == 422 and "max_updates" in str(e.detail)):
                        raise
                kw3.pop("step_cap", None)
                hold = (kw3.get("submission_context") or {}).get("step_hold")
                if isinstance(hold, dict):
                    hold["sent"] = False
                events.emit("system", "P34 refused the deeper step's hold on a reuse (max_updates): sent without it",
                            business_id=b.get("id"))
                return _post_tables("/fit", b, api=api, part="menu", v3ctx=v3["body"], token=uuid.uuid4().hex,
                                    columns=v3.get("columns"), **kw3), api
            return _post_tables("/fit", b, api=api, v3ctx=(v3 or {}).get("body"), token=(v3 or {}).get("token"),
                                **kw), api
        return _post_tables("/fit", b, api=api, **kw), api
    except P34Error as e:
        if api == API_V3:
            if v3_absent(e):
                mark_v3_absent(f"POST /v3/fit answered HTTP {e.status}", b.get("id"))
                if role == "reuse":
                    raise ReuseRefused(e, absent=True) from None
                nxt = api_for(bool(kw.get("mock")), kw.get("model"), b)
                events.emit("system", f"the P34 fit goes to {nxt}: P34's v3 API is not available (HTTP {e.status})",
                            business_id=b.get("id"))
                return _post_fit(b, api=nxt, **kw)
            if role == "reuse" and (context_code(e) or e.status in (409, 422)):
                raise ReuseRefused(e) from None
            why = v1_only(e) if e.status not in (404, 405) else None
        else:
            why = v1_only(e) if api == API_V2 else None
        if not why:
            raise
        if full_refused and role == "reuse":
            raise FullRefused(full_refused) from None
        status = e.status
    if status in (404, 405) and api == API_V2:
        db.set_setting("p34_v2_absent_until", time.time() + V2_ABSENT_S)
    events.emit("system", f"the P34 fit goes to v1: {why} ({api} answered HTTP {status})", business_id=b.get("id"))
    kw.pop("max_updates", None)
    ctx = kw.get("submission_context")
    if isinstance(ctx, dict):
        ctx["v1_why"] = why
    asked = kw.get("model")
    own = v1_model(asked) if why == V1_SERVES else asked
    if own != asked:
        kw["model"] = own
        if isinstance(ctx, dict):
            ctx.update(model=own, model_asked=asked)
        events.emit("system", f"this fit runs P34's v1 model \"{own}\": v1 does not run the progressive model "
                    f"\"{asked}\"", business_id=b.get("id"))
    return _post_tables("/fit", b, api=API_V1, **kw), API_V1


def v1_model(model: str | None) -> str | None:
    if not model or model == V2_MODEL or model not in v2_models():
        return model
    return model if model in models(API_V1) else V2_MODEL


def _status_of(res: dict, v2: bool, default: str) -> str:
    st = str(res.get("status") or default)
    if v2 and st == "partial":
        return "processing"
    if v2 and st == "final":
        return "done"
    return st


def submit_fit(b: dict, **kw: Any) -> dict:
    from . import risk
    cc, conflict = risk.agent_confidence(b, kw.get("confidence_correction"))
    if conflict:
        raise ValueError(conflict)
    kw["confidence_correction"] = cc
    if not b.get("id") or kw.get("mock") or kw.get("created_by", "supervisor") == "member":
        return _submit_fit_body(b, **kw)
    from . import cost_structure
    robot = kw.get("created_by") == "robot"

    def chk() -> str:
        cur = db.business(b["id"]) or b
        held = cost_structure.fit_hold(cur)
        if held:
            return cost_structure.refusal_words(cur, held) if robot else held
        ref = _reference_refusals(cur)
        if ref:
            return f"{ref[0]['code']}: {ref[0]['detail']}"
        if cur.get("risk_brief"):
            from . import risk, risk_step
            held = risk.fit_hold(cur)
            return risk_step.refusal_words(cur, held) if held and robot else held
        return ""

    token = _SEND_HOLD.set(chk)
    try:
        return _submit_fit_body(b, **kw)
    finally:
        _SEND_HOLD.reset(token)


def _submit_fit_body(b: dict, *, model: str | None = None, mock: bool = False, run_id: str | None = None,
               attempt: int = 1, confidence_correction: float | None = None,
               created_by: str = "supervisor", window: Any = None, send_by: float | None = None,
               policy: str | None = None, max_updates: int | None = None, decision: dict | None = None,
               still_in_time=None, may_wait: bool = False, blank: Any = None, full_refused: str = "",
               risk: Any = None) -> dict:
    recovered = ensure_submission_known(b)
    if recovered:
        return recovered
    if b.get("id") and not mock:
        from . import instrument
        held = instrument.fit_hold(b)
        if held:
            raise ValueError(held)
    model = model or settings(b)["p34_model"]
    if risk is not None:
        from . import risk_cut
        b = {**b, "label_risk": risk_cut.dumps(_risk_arg(b, risk))}
    prep: dict = {}
    stepped = bool(b.get("id")) and not mock
    if stepped:
        from . import deep_step
        prep = deep_step.prepare(b, model, mock, hold=False)
    max_updates = int(max_updates) if max_updates and not mock else None
    cc = float(confidence_correction) if confidence_correction is not None else None
    window = resolve_window(b["folder"], window_of(b) if window is None else norm_window(window), horizon_of(b))
    policy = policy_of(b) if policy is None else norm_policy(policy)
    blank = blank_of(b) if blank is None else norm_blank(blank)
    risk = risk_of(b)
    token = None
    if b.get("id"):
        from . import descriptions
        token = descriptions.request_token(b)
    base, reason = _base(b)
    menu_id = None
    if b.get("id"):
        from . import menus
        menu_id = (menus.current(b["id"]) or {}).get("id")
    context = {"model": model, "mock": mock, "run_id": run_id, "attempt": attempt,
               "confidence_correction": cc, "created_by": created_by, "window": window,
               "policy": policy, "max_updates": max_updates, "base": base, "reason": reason,
               "token": token, "submitted_at": time.time(), "menu_id": menu_id}
    if not mock and menu_id:
        try:
            from . import business_repair, fit_outcomes
            if business_repair.enabled():
                context["skip_basis"] = fit_outcomes.inputs(b, model=model, cc=cc, window=window, policy=policy,
                                                            blank=blank, risk=risk, base=base, cap=max_updates)
        except Exception:
            pass
    if blank:
        context["blank"] = blank
    if risk:
        context["risk"] = risk
    if prep.get("history"):
        context["history"] = prep["history"]
    try:
        from . import predictions
        context["prediction_basis"] = predictions.capture(b)
    except Exception:
        pass
    sent: dict = {}
    api = api_for(mock, model, b)
    dec = None
    if api == API_V3 and b.get("id"):
        from . import p34_context
        dec = decision if decision is not None else p34_context.decide(b, model=model, record=True, cc=cc,
                                                                       hold=False)
        if dec.get("action") == "wait" and not may_wait:
            dec = p34_context.full_instead(b, dec, "the robot's fit does not wait for the context being built")
    res: dict | None = None
    try:
        for _turn in range(3):
            sent.clear()
            if full_refused and not (api == API_V3 and dec is not None and dec.get("role") == "reuse"):
                raise FullRefused(full_refused)
            v3 = None
            if api == API_V3 and dec is not None:
                from . import p34_context
                if dec.get("action") == "wait":
                    raise ContextWait(dec.get("why") or "the business's P34 context is still being built",
                                      dec.get("retry_after") or DEFERRED_RETRY_S)
                v3 = p34_context.request_for(b, dec, cc)
                if v3.get("role") == "reuse" and b.get("id"):
                    from . import label_balance
                    errs = label_balance.context_refusals(b, p34_context.get(v3.get("context_id")))
                    if errs:
                        raise HistoryRefused(errs)
                context["v3"] = p34_context.journal_record(v3)
            else:
                context.pop("v3", None)
            if stepped:
                was = context.pop("step_hold", None)
                hold = deep_step.hold_for(b, model, prep.get("history"), context_id=(v3 or {}).get("context_id")
                                          if (v3 or {}).get("role") == "reuse" else None)
                if hold:
                    context["step_hold"] = {**hold, **({"sent": False} if (was or {}).get("sent") is False else {})}
            hold = context.get("step_hold")
            info: dict = {}
            try:
                res, api = _post_fit(b, api=api, v3=v3, model=model, mock=mock, timeout=FIT_TIMEOUT_S,
                                     confidence_correction=cc, window=window, send_by=send_by, sent=sent,
                                     policy=policy, base=base, max_updates=max_updates, submission_context=context,
                                     info=info, blank=blank, full_refused=full_refused,
                                     **({"risk": risk} if risk else {}),
                                     **({"step_cap": hold["cap"]} if hold and hold.get("sent") is not False else {}))
            except ReuseRefused as r:
                from . import p34_context
                if may_wait and p34_context.not_ready_wait(r):
                    p34_context.on_reuse_refused(b, dec, r)
                    raise ContextWait(f"P34's context is still being built ({r.code})",
                                      p34_context.retry_after(r)) from None
                p34_context.on_reuse_refused(b, dec, r, full_refused=bool(full_refused))
                late = still_in_time() if still_in_time else None
                if late:
                    raise TooLateToSend(late) from None
                if r.absent:
                    api, dec = api_for(mock, model, b), None
                else:
                    dec = p34_context.full_instead(b, dec, p34_context.refusal_words(r))
                continue
            if v3 is not None and info.get("columns"):
                context["v3"]["columns"] = info["columns"]
            break
        if res is None:
            raise P34Error(500, "P34 refused every request this fit could send")
    except P34Error as e:
        if e.status == 422 and b.get("id"):
            from . import descriptions
            descriptions.on_repeated_intake(b, e.detail)
        source_refused(e.detail)
        raise free_key_refusal(e) or e
    with _submission_lock(b):
        return _record_fit(b, res, api=api, sent=sent, context=context)


def _risk_params(risk: Any, sent: Any = None) -> dict:
    if not risk:
        return {}
    from . import risk_cut
    out: dict[str, Any] = {"risk": risk}
    code = risk_cut.closed(sent)
    if code:
        out["risk_scores"] = code
    return out


def _record_fit(b: dict, res: dict, *, api: str, sent: dict, context: dict, recovered: bool = False) -> dict:
    """Persist a normal or recovered ACK while the business submission lock is held."""
    model = context.get("model") or "default"
    mock = bool(context.get("mock"))
    run_id, attempt = context.get("run_id"), int(context.get("attempt") or 1)
    cc, created_by = context.get("confidence_correction"), context.get("created_by") or "supervisor"
    window, policy = context.get("window") or {}, context.get("policy") or "all"
    blank = norm_blank(context.get("blank"))
    risk: dict = {}
    if context.get("risk"):
        from . import risk_cut
        risk = risk_cut.norm(context["risk"])
    max_updates = context.get("max_updates")
    base, reason, token = context.get("base"), context.get("reason"), context.get("token")
    sid = res.get("session_id")
    if not sid:
        raise P34Error(500, f"no session_id in /fit response: {json.dumps(res)[:400]}")
    if db.q1("SELECT id FROM fits WHERE id=?", (sid,)):
        return res
    req_summary = {"model": model, "mock": mock, "confidence_correction": cc, "parse_report": res.get("parse_report"),
                   "grounding_mode": res.get("grounding_mode"), "billing": res.get("billing"),
                   "task_id": _id_text(res.get("task_id")), "request_id": _id_text(res.get("request_id")),
                   "model_version": _id_text(res.get("model")), "window": window, "sent": sent or None}
    if context.get("skip_basis") and not recovered:
        req_summary["skip_basis"] = context["skip_basis"]
    if context.get("risk_confidence"):
        req_summary["risk_confidence"] = context["risk_confidence"]
    if context.get("model_asked"):
        req_summary["model_asked"] = context["model_asked"]
    fit_api = API_V3 if api == API_V3 else API_V2 if res.get("api_version") == API_V2 else ""
    v2 = fit_api in PROGRESSIVE
    req_summary["api"] = fit_api or API_V1
    v3 = context.get("v3") if fit_api == API_V3 and isinstance(context.get("v3"), dict) else None
    reuse = (v3 or {}).get("role") == "reuse"
    if isinstance(context.get("history"), dict):
        req_summary["history"] = context["history"]
    hold = context.get("step_hold") if isinstance(context.get("step_hold"), dict) else None
    if hold:
        req_summary["step_hold"] = hold
    if hold and v2 and hold.get("sent") is not False:
        req_summary["max_updates"] = min(int(hold["cap"]), int(max_updates)) if max_updates and not reuse \
            else int(hold["cap"])
    elif max_updates and v2 and not reuse:
        req_summary["max_updates"] = max_updates
    sent_for = None
    if recovered:
        sent_for = context.get("menu_id") or (db.q1(
            "SELECT id FROM menus WHERE business_id=? AND created_at<=? ORDER BY seq DESC LIMIT 1",
            (b["id"], float(context.get("submitted_at") or time.time()))) or {}).get("id")
    ctx_id = None
    if v3 is not None:
        from . import p34_context
        req_summary["context"] = p34_context.request_record(v3, res)
        ctx_id = req_summary["context"].get("id")
    if isinstance(res.get("fit_window"), dict):
        req_summary["fit_window"] = res["fit_window"]
        from . import tier
        tier.absorb_fit_window(res["fit_window"])
    budget = None
    if b.get("id"):
        try:
            from . import calc_budget
            budget = calc_budget.for_fit(b, progressive=v2, mock=mock, fit_id=sid,
                                         role=(req_summary.get("context") or {}).get("role"),
                                         held=bool(hold and hold.get("sent") is not False))
        except Exception as e:
            events.emit("error", f"the calculation budget of the fit could not be recorded: {e}", business_id=b["id"])
    if policy != "all":
        req_summary["label_policy"] = policy
    if blank:
        req_summary["label_blank"] = blank
    if risk:
        req_summary["risk"] = risk
    if b.get("id") and base is not None:
        from . import descriptions
        text_hash = hashlib.sha256(description_text(b["folder"], window, base, left_out(policy, blank))
                                   .encode()).hexdigest()[:24]
        req_summary.update(descriptions.on_fit_submitted(b, base=base, reason=reason, res=res, text_hash=text_hash,
                                                         mock=mock, run_id=run_id, token=token))
    now = time.time()
    submitted_at = float(context.get("submitted_at") or now)
    try:
        from . import predictions
        basis = predictions.for_submission(b, context, req_summary)
        if basis:
            req_summary["prediction_basis"] = basis
    except Exception:
        pass
    db.insert("fits", {"id": sid, "business_id": b["id"], "engine": "p34-mock" if mock else "p34", "model": model,
                       "status": _status_of(res, v2, "queued"), "phase": res.get("phase"),
                       "submitted_at": submitted_at, "updated_at": now, "changed_at": now, "request": db.jdump(req_summary),
                       "attempt": attempt, "run_id": run_id, "api": fit_api,
                       "budget": db.jdump(budget) if budget else None,
                       **({"context_id": ctx_id} if ctx_id else {})})
    _confirm(b, sent, res.get("parse_report"), "fit",
             began=context.get("submitted_at"))
    if v3 is not None:
        try:
            p34_context.on_fit_recorded(b, sid, res, v3, req_summary["context"], submitted_at, sent,
                                        **({"recovered_for": sent_for or ""} if recovered else {}))
        except Exception as e:
            events.emit("error", f"recording the fit's P34 context failed: {type(e).__name__}: {e}",
                        business_id=b["id"])
    elif context.get("v1_why") and not mock:
        from . import p34_context
        p34_context.on_v1(b, sent_for or context.get("menu_id"), context["v1_why"])
    from . import attempts
    attempts.on_fit_submitted(b, sid, params={"engine": "p34-mock" if mock else "p34", "model": model,
                                              "confidence_correction": cc, "mock": mock, "window": window,
                                              "label_policy": policy, **({"label_blank": blank} if blank else {}),
                                              **_risk_params(risk, sent)},
                              created_by=created_by, run_id=run_id,
                              **({"menu_id": sent_for, "recovered": True} if recovered else {}))
    fdir = pathlib.Path(b["folder"]) / "fits" / sid
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "request.json").write_text(json.dumps({k: v for k, v in res.items()}, indent=1, default=str))
    from .fit_window import sent_words, short
    events.emit("system", f"P34 fit submitted: {sid} ({'mock' if mock else model}"
                + (f", {short(window)}" if window else "") + (f", {sent_words(sent)['short']}" if sent else "")
                + (f", {fit_api} — its portfolio comes in updates" if v2 else ", v1" if api == API_V1 else "")
                + (f" — {req_summary['context'].get('words')}" if v3 is not None and
                   req_summary.get("context", {}).get("words") else "")
                + f") — status {res.get('status')}",
                business_id=b["id"], run_id=run_id)
    events.state(b["id"], "fits")
    try:
        predictions.sync(db.business(b["id"]) or b)
    except Exception:
        pass
    return res


_VOLATILE = re.compile(r"(^|_)(at|ts|time|heartbeat|updated|elapsed|age|now|seen|seconds|s)$|(^|_)elapsed", re.I)


def _stable(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _stable(x) for k, x in v.items() if not _VOLATILE.search(str(k))}
    if isinstance(v, list):
        return [_stable(x) for x in v]
    return v


def _signature(status: Any, phase: Any, progress: Any) -> str:
    return json.dumps([status, phase, _stable(progress or {})], sort_keys=True, default=str)


def changed_at(f: dict) -> float | None:
    """When the fit's status/phase/progress last changed (rows from before the column, and local-model fits, which are final when written: their last update)."""
    return f.get("changed_at") or f.get("updated_at") or f.get("submitted_at")


def poll(fit_id: str) -> dict | None:
    f = db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    if not f or f["status"] in ("done", "failed") or f["engine"] == "local":
        return f
    now = time.time()
    v2 = f.get("api") in PROGRESSIVE
    try:
        with using(f.get("api")):
            res = _call("GET", f"/result/{fit_id}", timeout=60)
    except P34Error as e:
        free = free_key_refusal(e)
        if free is not None:
            db.update("fits", "id", fit_id, {"status": "failed", "error_code": FreeKeyLimit.CODE,
                                             "feedback": free.message, "updated_at": now, "changed_at": now})
            events.state(f["business_id"], "fits", fit=fit_id)
            return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
        if e.status == 404:
            prog = db.jload(f.get("progress"), {}) or {}
            since = float(prog.get("not_found_since") or now)
            if now - since < NOT_FOUND_GRACE_S:
                db.update("fits", "id", fit_id, {"updated_at": now,
                                                 "progress": db.jdump({**prog, "not_found_since": since})})
                return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
        if e.status in (404, 403):
            db.update("fits", "id", fit_id, {"status": "failed", "error_code": f"http_{e.status}",
                                             "feedback": str(e.detail), "updated_at": now, "changed_at": now})
        elif e.status == 429:
            db.update("fits", "id", fit_id, {"updated_at": now, "feedback": str(e.detail)})
            raise
        return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    status = _status_of(res, v2, f["status"])
    progress = {k: res.get(k) for k in ("progress", "phase", "detail", "runner", "agent_status", "feedback_log")
                if res.get(k) is not None}
    if v2:
        progress["v2"] = v2_summary(res)
    fields: dict[str, Any] = {"status": status, "phase": res.get("phase") or (res.get("runner") or {}).get("state"),
                              "updated_at": now, "progress": db.jdump(progress)}
    if v2 and res.get("updates"):
        fields["updates"] = db.jdump(curve(res, f))
    if _signature(status, fields["phase"], progress) != _signature(f["status"], f["phase"], db.jload(f["progress"])):
        fields["changed_at"] = now
    elif not f.get("changed_at"):
        fields["changed_at"] = f.get("updated_at") or f["submitted_at"]
    if status == "done":
        fields["result"] = db.jdump(res)
    if status == "failed":
        fields["feedback"] = res.get("feedback") or res.get("error") or json.dumps(res)[:4000]
        fields["error_code"] = res.get("error_code")
        fields["result"] = db.jdump(res)
    from . import codex_runner
    sets = ", ".join(f"{k}=?" for k in fields)
    if not codex_runner.claim(f"UPDATE fits SET {sets} WHERE id=? AND status IN ('grounding','queued','processing')",
                              (*fields.values(), fit_id)):
        return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    if status != f["status"]:
        db.journal_record("fit", fit_id, f["status"], status, business_id=f["business_id"],
                          why=fields.get("error_code") or "",
                          refs={"engine": f.get("engine"), "model": f.get("model"), "attempt": f.get("attempt"),
                                "phase": fields.get("phase")})
    try:
        from . import descriptions
        descriptions.stamp_fit(f, res)
    except Exception as e:
        events.emit("error", f"recording the fit's grounding mode failed: {e}", business_id=f["business_id"])
    if f.get("api") == API_V3 and isinstance(res.get("context"), dict):
        try:
            from . import p34_context
            p34_context.on_poll(f, res)
        except Exception as e:
            events.emit("error", f"recording the fit's P34 context failed: {e}", business_id=f["business_id"])
    from . import p34_columns
    p34_columns.keep(f["business_id"], fit_id, res)
    if status in ("done", "failed"):
        _write(f, "result.json", res)
    elif v2 and res.get("status") == "partial" and int(res.get("update") or 0) > _update_of(f):
        _write(f, "partial.json", res)
    if status != f["status"] or status in ("grounding", "processing"):
        events.state(f["business_id"], "fits", fit=fit_id)
    return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))


def settled_bill(fit_id: str, api: str | None) -> dict | None:
    try:
        with using(api):
            bill = _call("GET", f"/result/{fit_id}", timeout=60).get("billing")
    except (P34Error, httpx.HTTPError):
        return None
    return bill if isinstance(bill, dict) and bill.get("settled") is True else None


def _write(f: dict, name: str, doc: dict) -> None:
    """fits/<id>/<name> in the fit's business folder (never raises: the fits row is the record)."""
    try:
        b = db.business(f["business_id"])
        if b:
            fdir = pathlib.Path(b["folder"]) / "fits" / f["id"]
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / name).write_text(json.dumps(doc, indent=1, default=str))
    except OSError:
        pass


def _read(f: dict, name: str) -> dict | None:
    try:
        b = db.business(f["business_id"])
        doc = json.loads((pathlib.Path(b["folder"]) / "fits" / f["id"] / name).read_text()) if b else None
    except (OSError, ValueError, TypeError):
        return None
    return doc if isinstance(doc, dict) else None



V2_SUMMARY = ("status", "update", "more_expected", "n_selected", "predicted_profit_sum", "updated_at", "final_reason",
              "finalized_at", "error_code", "fit_window",
              "updates_ready", "trades_ready")


def v2_summary(res: dict) -> dict:
    out = {k: res.get(k) for k in V2_SUMMARY if res.get(k) is not None}
    out["update"] = int(res.get("update") or 0)
    return out


def v2_state(f: dict | None) -> dict:
    """fits.progress.v2 of a fit ({} for a v1 fit, or before its first poll)."""
    prog = (f or {}).get("progress")
    prog = db.jload(prog, {}) if isinstance(prog, str) else (prog or {})
    v = prog.get("v2") if isinstance(prog, dict) else None
    return v if isinstance(v, dict) else {}


def _update_of(f: dict | None) -> int:
    return int(v2_state(f).get("update") or 0)


def served(f: dict | None) -> int:
    v = v2_state(f)
    return int(v.get("n_selected") or 0) if int(v.get("update") or 0) > 0 else 0


def ready(f: dict | None) -> tuple[int, bool]:
    v = v2_state(f)
    if int(v.get("update") or 0) > 0:
        return 0, False
    return int(v.get("updates_ready") or 0), bool(v.get("trades_ready"))


def issued_at_end(f: dict | None) -> bool:
    v = v2_state(f)
    return "updates_ready" in v and not int(v.get("update") or 0)


STOP_ANSWER_WAIT_S = 900


def _stop_taken(f: dict | None) -> float:
    st = (f or {}).get("stopped")
    st = db.jload(st, None) if isinstance(st, str) else st
    if not isinstance(st, dict) or st.get("taken"):
        return 0.0
    try:
        return float(st.get("at") or 0)
    except (TypeError, ValueError):
        return 0.0


def stop_pending(f: dict | None, now: float | None = None) -> bool:
    if not f or f.get("status") not in LIVE or not issued_at_end(f):
        return False
    at = _stop_taken(f)
    return bool(at) and (now or time.time()) - at < STOP_ANSWER_WAIT_S


def _ts(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        import datetime as _dt
        return _dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def curve(res: dict, f: dict) -> list[dict]:
    sub = float(f.get("submitted_at") or 0)
    out, n, total = [], 0, 0.0
    for u in res.get("updates") or []:
        if not isinstance(u, dict):
            continue
        at = _ts(u.get("at"))
        nt, npf = int(u.get("new_trades") or 0), float(u.get("new_predicted_profit") or 0.0)
        n, total = n + nt, total + npf
        out.append({"update": int(u.get("update") or len(out) + 1),
                    "at_s": round(at - sub, 1) if at and sub else None, "new_trades": nt,
                    "new_profit": round(npf, 4), "n_selected": n, "profit": round(total, 4)})
    return out


def stop(fit_id: str, *, by: str, why: str) -> dict | None:
    f = db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    if not f or f["status"] not in LIVE:
        return f
    now = time.time()
    at_end = issued_at_end(f)
    taken = _stop_taken(f) if at_end else 0.0
    if not taken:
        with using(f.get("api")):
            _call("DELETE", stop_path(f), timeout=60)
        db.update("fits", "id", fit_id, {"stopped": db.jdump({
            "by": by, "why": why[:400], "at": now, "update": _update_of(f) or ready(f)[0], "served": served(f),
            **({"issued_at_end": True} if at_end else {})})})
    if f.get("api") in PROGRESSIVE:
        try:
            nf = poll(fit_id)
        except (P34Error, httpx.HTTPError) as e:
            nf = None
            events.emit("error", f"reading fit {fit_id}'s answer after it was stopped: {e}",
                        business_id=f["business_id"])
        if nf and nf["status"] in ("done", "failed"):
            if nf["status"] == "failed" and nf.get("error_code") == "fit_canceled":
                db.update("fits", "id", fit_id, {"canceled_by": by})
            return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
        if at_end and now - (taken or now) < STOP_ANSWER_WAIT_S:
            return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
        doc = _read(nf or f, "partial.json")
        if doc and doc.get("menu") and _update_of(nf or f) >= 1:
            db.update("fits", "id", fit_id, {"status": "done", "result": db.jdump({**doc, "status": "final",
                                                                                   "final_reason": "stopped"}),
                                             "updated_at": now, "changed_at": now})
            _write(f, "result.json", doc)
            events.state(f["business_id"], "fits", fit=fit_id)
            return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    db.update("fits", "id", fit_id, {"status": "failed", "error_code": "fit_canceled", "canceled_by": by,
                                     "updated_at": now, "changed_at": now})
    events.state(f["business_id"], "fits", fit=fit_id)
    return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))


def context_role(f: dict | None) -> str | None:
    req = (f or {}).get("request")
    req = db.jload(req, {}) if isinstance(req, str) else (req or {})
    ctx = req.get("context") if isinstance(req, dict) else None
    role = ctx.get("role") if isinstance(ctx, dict) else None
    return role if isinstance(role, str) else None


def stop_path(f: dict) -> str:
    if f.get("api") == API_V3 and context_role(f) == "build":
        return f"/session/{f['id']}?finish_context=true"
    return f"/session/{f['id']}"


def take(fit_id: str, *, why: str) -> dict | None:
    f = db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    if not f or f["status"] not in LIVE or f.get("api") not in PROGRESSIVE:
        return None
    doc = _read(f, "partial.json")
    if not doc or int(doc.get("update") or 0) < _update_of(f):
        try:
            with using(f.get("api")):
                doc = _call("GET", f"/result/{fit_id}", timeout=60)
        except (P34Error, httpx.HTTPError):
            return None
    if doc.get("status") not in ("partial", "final") or not doc.get("menu"):
        return None
    now = time.time()
    final = doc.get("status") == "final"
    fields = {"status": "done", "result": db.jdump(doc), "updated_at": now, "changed_at": now,
              "stopped": db.jdump({"by": "budget", "why": why[:400], "at": now, "update": int(doc.get("update") or 0),
                                   "served": int(doc.get("n_selected") or 0), "taken": True}),
              "updates": db.jdump(curve(doc, f))}
    if not final:
        fields.update(observing=1, observe_until=now + OBSERVE_MAX_S)
    db.update("fits", "id", fit_id, fields)
    _write(f, "result.json", doc)
    events.state(f["business_id"], "fits", fit=fit_id)
    return db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))


def observe(fit_id: str, now: float | None = None) -> dict | None:
    f = db.q1("SELECT * FROM fits WHERE id=?", (fit_id,))
    if not f or not f.get("observing"):
        return None
    now = now or time.time()
    if f.get("observe_until") and now > float(f["observe_until"]):
        try:
            with using(f.get("api") if f.get("api") in PROGRESSIVE else API_V2):
                _call("DELETE", stop_path(f), timeout=60)
        except (P34Error, httpx.HTTPError):
            pass
        db.update("fits", "id", fit_id, {"observing": 0})
        events.state(f["business_id"], "fits", fit=fit_id)
        return {"status": "final", "final_reason": "observe_cap"}
    try:
        with using(f.get("api") if f.get("api") in PROGRESSIVE else API_V2):
            res = _call("GET", f"/result/{fit_id}", timeout=60)
    except (P34Error, httpx.HTTPError):
        return None
    fields: dict[str, Any] = {}
    if res.get("updates"):
        fields["updates"] = db.jdump(curve(res, f))
    prog = db.jload(f.get("progress"), {}) if isinstance(f.get("progress"), str) else (f.get("progress") or {})
    if isinstance(prog, dict) and v2_summary(res) != prog.get("v2"):
        fields["progress"] = db.jdump({**prog, "v2": v2_summary(res)})
    if res.get("status") in ("final", "failed"):
        fields["observing"] = 0
        _write(f, "final.json", res)
    if fields:
        db.update("fits", "id", fit_id, fields)
        events.state(f["business_id"], "fits", fit=fit_id)
    from . import p34_columns
    p34_columns.keep(f["business_id"], fit_id, res)
    return res


SELECTION_DROPS = ("lanes",)


def selection(fit: dict, *, limit: int | None = 500) -> dict:
    """Portfolio summary from a done result."""
    res = db.jload(fit.get("result"), {}) or {}
    rows = res.get("menu") or []
    sel = [{k: v for k, v in r.items() if k not in SELECTION_DROPS} for r in rows if (r.get("qty") or 0) > 0]
    return {"n_rows": len(rows), "n_selected": len(sel),
            "predicted_profit_sum": res.get("predicted_profit_sum",
                                            sum((r.get("profit") or 0) for r in sel)),
            "selected": sel[:limit], "summary": res.get("summary"), "engine": fit.get("engine"),
            "model": fit.get("model")}


UNFINISHED_REASONS = ("incomplete",)
WHY_LINE_MAX = 400


def _end(fit: dict) -> dict:
    row = db.q1("SELECT CASE WHEN json_valid(result) THEN json_extract(result, '$.final_reason') END fr, "
                "CASE WHEN json_valid(result) THEN json_extract(result, '$.status') END st, "
                "CASE WHEN json_valid(result) THEN json_extract(result, '$.detail') END dt, "
                "CASE WHEN json_valid(result) THEN json_extract(result, '$.context.models') END cm, "
                "CASE WHEN json_valid(result) THEN json_extract(result, '$.steps') END sp, "
                "CASE WHEN json_valid(progress) THEN json_extract(progress, '$.v2.final_reason') END pfr, "
                "CASE WHEN json_valid(request) AND COALESCE(json_extract(request, '$.step_hold.sent'), 1) THEN "
                "json_extract(request, '$.step_hold.cap') END hc, "
                "CASE WHEN json_valid(request) THEN json_extract(request, '$.step_hold.code') END hcode "
                "FROM fits WHERE id=?", (fit.get("id"),)) if fit.get("id") else None
    if row:
        models = db.jload(row["cm"], {}) if isinstance(row["cm"], str) else (row["cm"] or {})
        steps = db.jload(row["sp"], []) if isinstance(row["sp"], str) else (row["sp"] or [])
        return {"final_reason": row["fr"] or row["pfr"], "status": row["st"], "detail": row["dt"],
                "models": models if isinstance(models, dict) else {}, "steps": _steps(steps),
                "hold_cap": _int(row["hc"]), "hold_code": row["hcode"]}
    res = db.jload(fit.get("result"), {}) or {}
    ctx = res.get("context") if isinstance(res.get("context"), dict) else {}
    models = ctx.get("models") if isinstance(ctx.get("models"), dict) else {}
    prog = db.jload(fit.get("progress"), {}) or {}
    req = db.jload(fit.get("request"), {}) if isinstance(fit.get("request"), str) else (fit.get("request") or {})
    hold = (req.get("step_hold") if isinstance(req, dict) else None) or {}
    return {"final_reason": res.get("final_reason") or ((prog.get("v2") or {}).get("final_reason")),
            "status": res.get("status"), "detail": res.get("detail"), "models": models,
            "steps": _steps(res.get("steps")),
            "hold_cap": _int(hold.get("cap")) if isinstance(hold, dict) and hold.get("sent") is not False else None,
            "hold_code": hold.get("code") if isinstance(hold, dict) else None}


def _int(v: Any) -> int | None:
    try:
        return int(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def ended(fit: dict | None) -> str | None:
    if not fit:
        return None
    if "ended" in fit:
        return fit.get("ended")
    r = db.q1("SELECT ended FROM fits WHERE id=?", (fit.get("id"),)) if fit.get("id") else None
    return r["ended"] if r else None


def mark_ended(fit: dict, n_selected: int) -> str | None:
    if fit.get("status") != "done" or n_selected or not fit.get("id"):
        return None
    kind = _ended_from_result(fit)
    db.update("fits", "id", fit["id"], {"ended": kind})
    return kind


STEP_ENDS = ("answered", "refused", "failed", "unavailable", "held", "cut")
STEP_STOP_CODES = ("budget_exhausted", "fit_window")
STEP_STARTED = ("queued", "processing", "canceled")


def step_end(s: dict, cap: int | None = None) -> str:
    state, code = str(s.get("state") or ""), str(s.get("error_code") or "")
    if state in (STEP_ANSWERED, "built"):
        return "answered"
    if _step_refused(s):
        return "refused"
    if code in STEP_SEE_CONTEXT and state in ("failed", "skipped"):
        return "unavailable"
    if state == "skipped" and not code and not s.get("refused") and cap and (_int(s.get("step")) or 0) > int(cap):
        return "held"
    if state == "skipped" and (s.get("refused") or code in STEP_STOP_CODES):
        return "cut"
    if state == "failed" or (state == "skipped" and code):
        return "failed"
    return "cut"


def mark_steps(fit: dict) -> dict | None:
    if not fit.get("id"):
        return None
    try:
        from . import deep_step
        e = _end(fit)
        steps = e.get("steps")
        if not steps:
            return None
        cap = e.get("hold_cap")
        stop = deep_step.menu_time_stop(fit)
        out = []
        for i, s in enumerate(steps):
            x: dict[str, Any] = {"step": _int(s.get("step")) or i + 1, "end": step_end(s, cap)}
            if s.get("model"):
                x["model"] = str(s["model"])
            if s.get("error_code"):
                x["code"] = str(s["error_code"])
            if stop and x["end"] == "cut" and str(s.get("state") or "") in STEP_STARTED:
                x["stop"] = stop
            out.append(x)
        doc = {"fp": (deep_step.fit_history(fit) or {}).get("fp"), "steps": out}
        db.update("fits", "id", fit["id"], {"step_ends": db.jdump(doc)})
        return doc
    except Exception as e:
        events.emit("error", f"recording how the steps of fit {fit.get('id')} ended failed: {type(e).__name__}: {e}",
                    business_id=fit.get("business_id"))
        return None


def step_doc(raw: Any) -> dict | None:
    """fits.step_ends as a dict (a row's JSON text, or the dict itself), else None."""
    doc = db.jload(raw, None) if isinstance(raw, str) else raw
    return doc if isinstance(doc, dict) and isinstance(doc.get("steps"), list) else None


def step_parts(raw: Any) -> str:
    from .deep_step import end_words
    doc = step_doc(raw)
    if not doc:
        return ""
    out = []
    for x in doc["steps"]:
        if not isinstance(x, dict):
            continue
        out.append(f"step {x.get('step')}" + (f" {x['model']}" if x.get("model") else "") + " "
                   + end_words(x) + (f" ({x['code']})" if x.get("code") else ""))
    return "; ".join(out)


def answered(fit: dict) -> int:
    if fit.get("id"):
        r = db.q1("SELECT CASE WHEN json_valid(result) AND json_type(result, '$.updates')='array' THEN "
                  "json_array_length(result, '$.updates') END n FROM fits WHERE id=?", (fit["id"],))
        if r is not None:
            return int(r["n"] or 0)
    ups = (db.jload(fit.get("result"), {}) or {}).get("updates")
    return len(ups) if isinstance(ups, list) else 0


def ended_by(fit: dict) -> str:
    return ended(fit) or _ended_from_result(fit)


def _ended_from_result(fit: dict) -> str:
    e = _end(fit)
    reason = e.get("final_reason")
    if reason in UNFINISHED_REASONS:
        if steps_on_data(e.get("steps")):
            return "complete"
        if steps_failed(e.get("steps")):
            return "unfinished"
        if answered_on_data(fit, e.get("models")) or _context_refusal(fit):
            return "complete"
        if waited_out(fit, e.get("models")):
            since = waited_since(fit)
            if since is None or time.time() - since <= WAITED_MAX_S:
                return WAITED
        return "unfinished"
    if reason == "complete":
        return "complete"
    if reason == "max_updates" and e.get("hold_cap"):
        mine = [s for s in e.get("steps") or [] if (_int(s.get("step")) or 0) <= int(e["hold_cap"])]
        if mine and all(step_end(s) == "answered" for s in mine):
            return "complete"
        if steps_failed(mine):
            return "unfinished"
    if reason:
        return "cut"
    return "cut" if e.get("status") == "partial" else "complete"


MODEL_DATA_FAILURES = {"insufficient_historical_data": "it found too little to learn from in the history — too few "
                                                       "menus with outcomes, or outcomes whose best order size is "
                                                       "always the smallest or the largest option",
                       "model_orders_nothing": "it would order nothing on this history",
                       "historical_data_too_large": "the history is too large for it",
                       "quantity_not_identified": "a larger order never earned more than the smallest in it — check "
                                                  "how the outcomes count units sold; more history will not help"}
KEEP_ONLY_ERRORS = ("hub_full", "hub_busy", "hub_unavailable", "publish_failed", "prep_failed",
                    "context_cache_disabled", "not_cacheable", "menu_dependent_fit")
FITTED_ON_MENU = ("not_cacheable", "menu_dependent_fit")


TOO_LARGE = "historical_data_too_large"
TOO_LARGE_REMEDY = ("P34 asks for less: fewer, newest menus under “Data used for the fit” on the Data tab (the whole "
                    "history stays on disk), or fewer columns — either builds a fresh context; more data only makes it "
                    "larger")
QUANTITY_NOT_IDENTIFIED = "quantity_not_identified"
NO_GROWTH_FAILURES = (TOO_LARGE, QUANTITY_NOT_IDENTIFIED)
MODEL_FAILURE_WORDS = {"model_fit_failed": "P34's fit of it failed",
                       "grounding_input_needs_review": "P34's check of the history found a problem in its input",
                       "grounding_service_failed": "P34's grounding service failed"}


def _models(models: Any) -> dict:
    return {str(k): v for k, v in models.items() if isinstance(v, dict)} if isinstance(models, dict) else {}


def model_failure_words(cls: Any) -> str:
    if not cls:
        return ""
    words = MODEL_DATA_FAILURES.get(str(cls)) or MODEL_FAILURE_WORDS.get(str(cls))
    return f"{words} ({cls})" if words else str(cls)


def _data_codes(failures: Any) -> list[str]:
    return [str(c) for c in failures.values() if str(c) in MODEL_DATA_FAILURES] if isinstance(failures, dict) else []


def only_too_large(failures: Any) -> bool:
    data = _data_codes(failures)
    return bool(data) and all(c == TOO_LARGE for c in data)


def no_growth_help(failures: Any) -> bool:
    data = _data_codes(failures)
    return bool(data) and all(c in NO_GROWTH_FAILURES for c in data)


def refused_on_data(models: Any) -> bool:
    ms = _models(models)
    data = False
    for m in ms.values():
        state, err = str(m.get("state") or ""), str(m.get("error") or "")
        if state == "ready":
            if not m.get("instant"):
                return False
        elif state == "failed" and m.get("failure") in MODEL_DATA_FAILURES:
            data = True
        elif state in ("failed", "skipped") and err in KEEP_ONLY_ERRORS:
            continue
        else:
            return False
    return data


def unanswered_on_data(models: Any) -> bool:
    data = False
    for m in _models(models).values():
        state, err = str(m.get("state") or ""), str(m.get("error") or "")
        if state == "ready":
            continue
        if state == "failed" and m.get("failure") in MODEL_DATA_FAILURES:
            data = True
        elif not (state in ("failed", "skipped") and err in KEEP_ONLY_ERRORS):
            return False
    return data


def ready_models(models: Any) -> list[str]:
    """The models of a v3 context that are ready (they score menus, or give their instant verdict), by name."""
    return sorted(name for name, m in _models(models).items() if str(m.get("state") or "") == "ready")


def expected_answers(models: Any) -> int:
    return sum(1 for m in _models(models).values()
               if not (str(m.get("state") or "") == "failed" and m.get("failure") in MODEL_DATA_FAILURES))


def answered_on_data(fit: dict, models: Any) -> bool:
    return unanswered_on_data(models) and answered(fit) >= expected_answers(models)


STEP_ANSWERED = "done"
STEP_STATE_WORDS = {"failed": "failed", "skipped": "was skipped", "canceled": "was cancelled",
                    "built": "was built without scoring the menu", "pending": "never ran", "queued": "never ran",
                    "processing": "did not finish"}


def _steps(steps: Any) -> list[dict]:
    xs = db.jload(steps, []) if isinstance(steps, str) else steps
    return [x for x in xs if isinstance(x, dict)] if isinstance(xs, list) else []


def _step_name(s: dict) -> str:
    return str(s.get("model") or f"step {s.get('step') or '?'}")


def _step_refused(s: dict) -> bool:
    return str(s.get("state") or "") in ("failed", "skipped") and str(s.get("error_code") or "") in MODEL_DATA_FAILURES


def steps_on_data(steps: Any) -> bool:
    xs = _steps(steps)
    if not xs:
        return False
    refused = False
    for s in xs:
        if str(s.get("state") or "") == STEP_ANSWERED:
            continue
        if not _step_refused(s):
            return False
        refused = True
    return refused


STEP_SEE_CONTEXT = ("context_model_unavailable",)


def steps_failed(steps: Any) -> bool:
    for s in _steps(steps):
        state, code = str(s.get("state") or ""), str(s.get("error_code") or "")
        if state == "failed" and code not in MODEL_DATA_FAILURES and code not in STEP_SEE_CONTEXT:
            return True
        if state == "skipped" and code and code not in MODEL_DATA_FAILURES and code not in STEP_SEE_CONTEXT:
            return True
    return False


def step_refusal_words(steps: Any) -> str:
    by: dict[str, list[str]] = {}
    for s in _steps(steps):
        if _step_refused(s):
            by.setdefault(MODEL_DATA_FAILURES[str(s["error_code"])], []).append(_step_name(s))
    return "; ".join(f"{', '.join(names)}: {words}" for words, names in by.items())


TOO_SMALL = "insufficient_historical_data"


def history_too_small(fit: dict) -> str:
    try:
        names = [_step_name(s) for s in _steps(_end(fit).get("steps"))
                 if _step_refused(s) and str(s.get("error_code")) == TOO_SMALL]
    except Exception:
        return ""
    return f"{', '.join(names)}: {MODEL_DATA_FAILURES[TOO_SMALL]}" if names else ""


def answered_steps(steps: Any) -> list[str]:
    return [_step_name(s) for s in _steps(steps) if str(s.get("state") or "") == STEP_ANSWERED]


WAITED = "waited"
WAITED_REASON = "context_wait_timeout"
BUILDING_STATES = ("pending", "building")
WAITED_MAX_S = 6 * 3600


def stage_fallbacks(fit: dict) -> list[dict]:
    raw = None
    if fit.get("id"):
        r = db.q1("SELECT CASE WHEN json_valid(result) THEN json_extract(result, '$.context.stage_fallbacks') END a, "
                  "CASE WHEN json_valid(request) THEN json_extract(request, '$.context.stage_fallbacks') END b "
                  "FROM fits WHERE id=?", (fit["id"],))
        raw = (r["a"] or r["b"]) if r else None
    if raw is None:
        res = db.jload(fit.get("result"), {}) if isinstance(fit.get("result"), str) else (fit.get("result") or {})
        ctx = res.get("context") if isinstance(res, dict) and isinstance(res.get("context"), dict) else {}
        raw = ctx.get("stage_fallbacks")
    xs = db.jload(raw, []) if isinstance(raw, str) else raw
    return [x for x in xs if isinstance(x, dict)] if isinstance(xs, list) else []


def waited_steps(fit: dict) -> int:
    skips = [x for x in stage_fallbacks(fit) if x.get("action") == "skip"]
    if not skips or any(str(x.get("reason") or "") != WAITED_REASON for x in skips):
        return 0
    return len({str(x.get("stage")) for x in skips})


def waited_out(fit: dict, models: Any) -> bool:
    n = waited_steps(fit)
    ms = _models(models)
    if not n or not ms:
        return False
    data = 0
    for m in ms.values():
        state, err = str(m.get("state") or ""), str(m.get("error") or "")
        if state in ("ready", "stale") or state in BUILDING_STATES:
            continue
        if state == "failed" and m.get("failure") in MODEL_DATA_FAILURES:
            data += 1
        elif not (state in ("failed", "skipped") and err in KEEP_ONLY_ERRORS):
            return False
    waiting = min(n, len(building_models(ms))) if data else n
    return bool(waiting) and answered(fit) >= len(ms) - data - waiting


def waited_since(fit: dict) -> float | None:
    cid = fit.get("context_id")
    if not cid and fit.get("id"):
        cid = (db.q1("SELECT context_id FROM fits WHERE id=?", (fit["id"],)) or {}).get("context_id")
    if not cid:
        return None
    me = fit.get("id") or ""
    bid = fit.get("business_id") or (db.q1("SELECT business_id FROM fits WHERE id=?", (me,)) or {}).get("business_id")
    built = db.q1("SELECT CASE WHEN json_valid(p34) THEN json_extract(p34, '$.built_at') END t FROM p34_contexts "
                  "WHERE id=?", (cid,))
    r = db.q1("SELECT MIN(submitted_at) t FROM fits WHERE business_id=? AND context_id=? AND ended=? AND id!=? AND "
              "submitted_at>MAX(?, COALESCE((SELECT MAX(submitted_at) FROM fits WHERE business_id=? AND context_id=? "
              "AND status='done' AND handled_at IS NOT NULL AND COALESCE(ended, '') NOT IN ('unfinished', 'cut', ?) "
              "AND id!=?), 0))", (bid, cid, WAITED, me, float((built or {}).get("t") or 0), bid, cid, WAITED, me))
    return float(r["t"]) if r and r["t"] else None


def building_models(models: Any) -> list[str]:
    return sorted(name for name, m in _models(models).items() if str(m.get("state") or "") in BUILDING_STATES)


def waited_words(fit: dict) -> str:
    models = _end(fit).get("models")
    n = max(1, waited_steps(fit))
    names = building_models(models)
    scored = [x for x in scoring_models(models) if x not in names]
    whose = "its model was" if n == 1 else "their models were"
    return (f"P34 skipped {n} step{'s' if n > 1 else ''} of its analysis: {whose} still being built"
            + (f" (still building at P34: {', '.join(names)})" if names else "")
            + (f"; {', '.join(scored)} scored it and selected nothing" if scored else ""))


def scoring_models(models: Any) -> list[str]:
    """The models of a v3 context that scored the menu (ready without an instant verdict), by name."""
    return sorted(name for name, m in _models(models).items()
                  if str(m.get("state") or "") == "ready" and not m.get("instant"))


def has_verdict(models: Any, steps: Any = None) -> bool:
    return any((str(m.get("state") or "") == "ready" and m.get("instant"))
               or (str(m.get("state") or "") == "failed" and m.get("failure") in MODEL_DATA_FAILURES)
               for m in _models(models).values()) or any(_step_refused(s) for s in _steps(steps))


DECLINES = ("gate_below_threshold", "abstained")
DECLINE_WORDS = {"gate_below_threshold": "no candidate cleared its confidence gate", "abstained": "it abstained"}


def declined_steps(steps: Any) -> dict | None:
    try:
        done = [s for s in _steps(steps) if str(s.get("state") or "") == STEP_ANSWERED]
        if not done or any(str(s.get("no_trade_reason") or "") not in DECLINES for s in done):
            return None
        return {"models": list(dict.fromkeys(_step_name(s) for s in done)),
                "reasons": sorted({str(s["no_trade_reason"]) for s in done}),
                "small": any(s.get("calibration_path") == "small" for s in done),
                "irregular": any(s.get("selector") == "regime" for s in done)}
    except Exception:
        return None


def declined(fit: dict | None, selected: int | None = None) -> dict | None:
    try:
        if not fit or fit.get("status") not in (None, "done"):
            return None
        if selected is None:
            src = fit if "result" in fit or not fit.get("id") else (
                db.q1("SELECT result FROM fits WHERE id=?", (fit["id"],)) or {})
            selected = selection(src)["n_selected"]
        if selected or ended_by(fit) != "complete":
            return None
        return declined_steps(_end(fit).get("steps"))
    except Exception:
        return None


def declined_words(d: dict, *, again: bool = True) -> str:
    small, irregular = bool(d.get("small")), bool(d.get("irregular"))
    on = (" on a small, irregular history (its small-history calibration and its regime selector)"
          if small and irregular else " on a small history (calibrated on its small-history path)" if small
          else " on an irregular history (scored by its regime selector)" if irregular else "")
    how = "; ".join(DECLINE_WORDS.get(r, r) for r in d.get("reasons") or []) or DECLINE_WORDS["gate_below_threshold"]
    return (f"{', '.join(d.get('models') or ['its model'])} declined to trade{on} — {how}: a deliberate hold, nothing "
            "is wrong with the data and nothing is changed" + ("; the next menu tries again" if again else ""))


def declined_short(d: dict) -> str:
    what = ", ".join(x for x, on in (("small", d.get("small")), ("irregular", d.get("irregular"))) if on)
    return "declined to trade" + (f" ({what} history)" if what else "")


def refusal_words(models: Any) -> str:
    by: dict[str, list[str]] = {}
    out = []
    for name, m in sorted(_models(models).items()):
        if str(m.get("state") or "") == "failed" and m.get("failure") in MODEL_DATA_FAILURES:
            by.setdefault(MODEL_DATA_FAILURES[m["failure"]], []).append(name)
    out += [f"{', '.join(names)}: {words}" for words, names in by.items()]
    inst = [f"{name} {str((m.get('instant') or {}).get('kind') or 'refused')}"
            for name, m in sorted(_models(models).items())
            if str(m.get("state") or "") == "ready" and isinstance(m.get("instant"), dict)]
    return "; ".join(out + inst)


def _context_refusal(fit: dict) -> str:
    cid = fit.get("context_id")
    if not cid:
        return ""
    r = db.q1("SELECT CASE WHEN json_valid(p34) THEN COALESCE(json_extract(p34, '$.unanswered_on_data'), "
              "json_extract(p34, '$.refused_on_data')) END ok, "
              "CASE WHEN json_valid(p34) THEN COALESCE(json_extract(p34, '$.answers_expected'), "
              "json_extract(p34, '$.models.ready')) END n, "
              "CASE WHEN json_valid(p34) THEN json_extract(p34, '$.refusal') END w FROM p34_contexts WHERE id=?",
              (cid,))
    if not r or not r["ok"]:
        return ""
    try:
        ready = int(r["n"] or 0)
    except (TypeError, ValueError):
        ready = 0
    return str(r["w"] or "each refused it") if answered(fit) >= ready else ""


def refused_words(fit: dict) -> str:
    e = _end(fit)
    if e.get("final_reason") not in UNFINISHED_REASONS:
        return ""
    if steps_on_data(e.get("steps")):
        return step_refusal_words(e.get("steps"))
    if steps_failed(e.get("steps")):
        return ""
    if answered_on_data(fit, e.get("models")):
        return refusal_words(e.get("models"))
    return _context_refusal(fit)


HELD_UNSCORED = ("no model scored it: {verdicts}; its deeper step {model} was not run (held: it refused this history "
                 "before)")
HELD_UNSCORED_SLOW = ("no model scored it: {verdicts}; its deeper step {model} was not run (held: it did not finish "
                      "within a menu's time before)")


def verdict_words(fit: dict) -> str:
    e = _end(fit)
    if e.get("final_reason") == "max_updates" and e.get("hold_cap"):
        from .deep_step import TOO_SLOW, WORDS
        too_slow = e.get("hold_code") == TOO_SLOW
        cap = int(e["hold_cap"])
        held = [s for s in e.get("steps") or [] if (_int(s.get("step")) or 0) > cap]
        if held and all(step_end(s) == "answered" for s in e.get("steps") or [] if (_int(s.get("step")) or 0) <= cap):
            done = answered_steps(e.get("steps"))
            ms = _models(e.get("models"))
            instant = {name: m["instant"] for name, m in ms.items() if m.get("instant")}
            scored = [x for x in done if x not in instant]
            if done and not scored:
                return (HELD_UNSCORED_SLOW if too_slow else HELD_UNSCORED).format(
                    model=_step_name(held[0]), verdicts="; ".join(
                        f"{x} {str((instant[x] if isinstance(instant[x], dict) else {}).get('kind') or 'refused')}"
                        for x in done))
            return WORDS["slow_verdict_held" if too_slow else "verdict_held"].format(
                scored=", ".join(scored) or "P34", model=_step_name(held[0]))
    refused = refused_words(fit)
    if not refused:
        return ""
    scored = scoring_models(e.get("models"))
    if steps_on_data(e.get("steps")):
        done = answered_steps(e.get("steps"))
        instant = {name for name, m in _models(e.get("models")).items() if m.get("instant")}
        scored = [x for x in done if x not in instant]
    if scored:
        return f"{', '.join(scored)} scored it and selected nothing; the others refused the history ({refused})"
    return f"its models refused the history ({refused})"


MODEL_STATE_WORDS = {"failed": "failed", "building": "was still being built", "pending": "was still being built",
                     "skipped": "was skipped", "stale": "was out of date"}


def why_lines(fit: dict, most: int = 6, states: bool = True) -> list[str]:
    e = _end(fit)
    out = []
    if e.get("final_reason") or e.get("detail"):
        out.append(f"ended: {e.get('final_reason') or 'unknown'}" + (f" — {e['detail']}" if e.get("detail") else ""))
    out += _step_lines(e, states)
    stepped = {str(x["model"]) for x in _steps(e.get("steps")) if x.get("model")
               and (str(x.get("state") or "") == STEP_ANSWERED
                    or str(((e.get("models") or {}).get(str(x["model"])) or {}).get("error") or "") in KEEP_ONLY_ERRORS)}
    for name, m in sorted((e.get("models") or {}).items()):
        if not isinstance(m, dict):
            continue
        inst, state = m.get("instant"), m.get("state")
        kind = " ".join(str(inst.get("kind") or "").split()) if isinstance(inst, dict) else ""
        if kind:
            detail = re.sub(rf"^{re.escape(kind)}:\s*", "", " ".join(str(inst.get("detail") or "").split()),
                            flags=re.IGNORECASE)
            out.append(f"{name} {kind}" + (f": {detail}" if detail else ""))
        elif states and isinstance(state, str) and state in MODEL_STATE_WORDS and name not in stepped:
            err = " ".join(str(m.get("error") or "").split())
            data = MODEL_DATA_FAILURES.get(str(m.get("failure") or "")) if state == "failed" else None
            out.append(f"{name} {MODEL_STATE_WORDS[state]}" + (f" ({err})" if err and err != state else "")
                       + (f" — it refused the history: {data} ({m['failure']})" if data else ""))
    return [x if len(x) <= WHY_LINE_MAX else x[:WHY_LINE_MAX - 1] + "…" for x in out[:most]]


def _step_lines(e: dict, states: bool = True) -> list[str]:
    out = []
    for x in _steps(e.get("steps")):
        state = str(x.get("state") or "")
        if state == STEP_ANSWERED or state not in STEP_STATE_WORDS:
            continue
        code = " ".join(str(x.get("error_code") or x.get("refused") or "").split())
        data = MODEL_DATA_FAILURES.get(code) if _step_refused(x) else None
        if not data and not states:
            continue
        out.append(f"{_step_name(x)} {STEP_STATE_WORDS[state]} in this fit"
                   + (f" — it refused the history: {data} ({code})" if data else (f" ({code})" if code else "")))
    return out


def cancel(fit_id: str) -> dict:
    """DELETE the fit's session on its API (v2: the analysis stops — the caller records the fit cancelled)."""
    f = db.q1("SELECT api FROM fits WHERE id=?", (fit_id,)) or {}
    with using(f.get("api")):
        return _call("DELETE", f"/session/{fit_id}", timeout=60)
