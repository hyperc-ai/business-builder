"""`python -m bizbuilder serve` — the app (UI, API, orchestrator)."""
from __future__ import annotations

import argparse
import sys


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "hcb":
        from .hcb import main as hcb_main
        hcb_main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "rollback-prep":
        from .outcome_rollback import main as prep_main
        sys.exit(prep_main(sys.argv[2:]))
    p = argparse.ArgumentParser(prog="bizbuilder")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-orchestrator", action="store_true", help="UI/API only (debugging)")
    a = p.parse_args()
    if a.cmd == "serve":
        import fcntl
        import os
        import socket
        from . import heap, ram_cgroup
        heap.objects_on_malloc()
        heap.tune()
        heap.start()
        from . import aio_wait
        aio_wait.install(quiet=False)
        ram_cgroup.initialize()
        if a.port:
            os.environ["HCB_PORT"] = str(a.port)
        from . import config, db
        if a.port:
            config.PORT = a.port
        host = a.host or config.BIND
        lock = open(config.HOME / "app.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit(f"another Business Builder is already running on {config.HOME}")
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, config.PORT))
        except OSError as e:
            sys.exit(f"cannot listen on {host}:{config.PORT}: {e}")
        finally:
            probe.close()
        from . import freeze_guard
        frozen = freeze_guard.start(config.HOME)
        db.init()
        freeze_guard.tell(frozen)
        from . import agent_api, orchestrator
        agent_api.agent_token()
        from . import grouping_check
        grouping_check.clear_sorts()
        if not a.no_orchestrator:
            orchestrator.Loop().start()
        import uvicorn
        from .app import app
        heap.settle()
        uvicorn.run(app, host=host, port=config.PORT, log_config=None, access_log=False,
                    timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
