from __future__ import annotations

import json
import sys


def oom_first() -> None:
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def main() -> int:
    oom_first()
    try:
        from . import history
        job = json.loads(sys.stdin.read())
        out = {"ok": True, "buckets": history.summaries(job.get("menus"), job.get("sales"))}
        text = history.dumps(out)
    except Exception as e:
        text = json.dumps({"error": "other", "kind": type(e).__name__, "message": str(e)[:500]})
    sys.stdout.write("\n" + text + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
