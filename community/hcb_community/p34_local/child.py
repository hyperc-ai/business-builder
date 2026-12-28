"""The process that reads the tables and runs the model: `python -m hcb_community.p34_local.child`, one job, then it ends and its memory is
free again. The job is one line of JSON on stdin, the answer a file. When stdin closes the app is gone, and so is this."""
from __future__ import annotations

import importlib
import json
import math
import os
import pathlib
import sys
import threading
import traceback


def _end_with_the_app() -> None:
    """Our stdin is moved off number 0 first: on Windows a library that is loaded asks about it, and would wait for as long as somebody
    reads there (numpy and torch did)."""
    fd = os.dup(0)
    os.set_inheritable(fd, False)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)

    def wait() -> None:
        try:
            while os.read(fd, 4096):
                pass
        except OSError:
            pass
        os._exit(3)
    threading.Thread(target=wait, daemon=True).start()


def _say(job: dict, said: dict) -> None:
    out = pathlib.Path(job["out"])
    part = out.with_suffix(".tmp")
    part.write_text(json.dumps(_plain(said), ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(part, out)


def _plain(v):
    """JSON of it: numpy's numbers as Python's, and null for a number that is none."""
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    return v if v is None or isinstance(v, (str, int)) else str(v)


def intake(job: dict) -> dict:
    from . import intake as tables
    try:
        doc = json.loads(pathlib.Path(job["body"]).read_bytes())
    except (ValueError, RecursionError):
        doc = None
    try:
        if not isinstance(doc, dict):
            raise tables.Refused(("body", "The request is not a JSON object."))
        got = tables.read(doc)
    except tables.Refused as e:
        return {"refused": e.findings}
    if job.get("folder"):
        tables.write(got, pathlib.Path(job["folder"]))
    return {k: got[k] for k in ("options", "counts", "report", "warnings")}


def _practice(folder: pathlib.Path) -> tuple[list, dict]:
    import pandas as pd
    there = folder / "data" / "eval"
    keys = pd.read_parquet(there / "x_unlabeled_keys.parquet")["key"]
    x = pd.read_parquet(there / "X_unlabeled.parquet", columns=["qty", "lcogs"])
    best = x.assign(key=keys).sort_values("qty").drop_duplicates("key")
    rows = [{"key": k, "qty": float(q) if i % 3 == 0 else 0.0, "profit": round(float(abs(c) * q) / 10, 2) if i % 3 == 0 else 0.0}
            for i, (k, q, c) in enumerate(zip(best["key"], best["qty"], best["lcogs"]))]
    return rows, {}


def fit(job: dict) -> dict:
    folder = pathlib.Path(job["folder"])
    if job.get("mock"):
        rows, bag = _practice(folder)
        return {"rows": rows, "bag": bag}
    module, _, name = job["model"].partition(":")
    try:
        model = importlib.import_module(module)
        run = getattr(model, name)
    except (ImportError, OSError, AttributeError) as e:
        return {"broken": f"{type(e).__name__}: {e}"}
    out = folder / "work"
    out.mkdir(exist_ok=True)
    try:
        rows, bag = run(folder / "data", folder / "data" / "eval", out, correction=job["correction"])
    except getattr(model, "NotEnough", ()) as e:
        return {"error_code": "insufficient_historical_data", "error": str(e)}
    except MemoryError:
        return {"error_code": "historical_data_too_large"}
    except (ImportError, FileNotFoundError, NotImplementedError) as e:      # (its own files, or a library: no fit can work)
        return {"broken": f"{type(e).__name__}: {e}"}
    except Exception:  # noqa: BLE001 - the member gets a sentence, the file beside the fits the rest
        traceback.print_exc()
        return {"error_code": "model_fit_failed", "error": "The model on this computer could not work with this history."}
    return {"rows": rows, "bag": bag}


def main() -> None:
    job = json.loads(sys.stdin.buffer.readline())
    _end_with_the_app()
    try:
        os.nice(10)                                   # the member works on this computer too
    except (OSError, AttributeError):
        pass
    try:
        _say(job, {"intake": intake, "fit": fit}[job["op"]](job))
    except MemoryError:
        _say(job, {"error_code": "historical_data_too_large"})
    sys.stderr.flush()
    os._exit(0)                                       # (the thread above still reads stdin)


if __name__ == "__main__":
    main()
