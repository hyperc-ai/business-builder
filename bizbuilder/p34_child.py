"""The exact count of a request (the Risk tab's candidate settings), and the shared tier-aware OOM policy."""
from __future__ import annotations

import json
import sys


MEMORY_JSON = "/var/lib/p34-host/memory.json"
OOM_SELF = "/proc/self/oom_score_adj"
OOM_FIRST = 1000


def oom_score() -> int:
    try:
        with open(MEMORY_JSON) as f:
            doc = json.load(f)
        arb = doc.get("arbiter") or {}
        adj = (doc.get("oom") or {}).get("burst_adj")
    except (OSError, ValueError, AttributeError):
        return OOM_FIRST
    if not (isinstance(arb, dict) and arb.get("mode") == "enforce" and arb.get("enforced") is True):
        return OOM_FIRST
    return adj if isinstance(adj, int) and not isinstance(adj, bool) and 0 <= adj <= 1000 else OOM_FIRST


def oom_first() -> None:
    try:
        with open(OOM_SELF, "w") as f:
            f.write(str(oom_score()))
    except OSError:
        pass


def count(job: dict) -> dict:
    from . import p34_build
    try:
        return p34_build.count(job)
    except Exception as e:
        table = isinstance(e, ValueError) or p34_build._table_type_error(e)
        return {"error": "deferred" if isinstance(e, p34_build.SnapshotChanged) else "value" if table else "other",
                "kind": type(e).__name__, "message": str(e)[:500]}


def main() -> int:
    oom_first()
    try:
        job = json.loads(sys.stdin.read())
        if not (isinstance(job, dict) and job.get("op") == "count"):
            raise ValueError("this child only counts (op \"count\"): a request is built by p34_build and sent by "
                             "p34_upload")
        out = count(job)
    except Exception as e:
        out = {"error": "other", "kind": type(e).__name__, "message": str(e)[:500]}
    sys.stdout.write("\n" + json.dumps(out, default=str) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
