"""Kernel memory containment for disposable workers in the delegated app unit."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import shlex
import sys
import threading

_ROOT: Path | None = None
_LOCK = threading.Lock()
_SUPERVISOR = "hcb-supervisor"
_ROBOTS = "hcb-robots"
_PREFIX = "hcb-op-"
_ROBOTS_PATH: Path | None = None
MIB = 1024 * 1024
APP_RESERVE_MIN = 2048 * MIB
APP_RESERVE_SHARE = 0.35
ROBOTS_MIN = 768 * MIB
_CGROUP_FS = Path("/sys/fs/cgroup")
_WORKER_REL = re.compile(r"^(?:(?!\.\.?/)[A-Za-z0-9@_.-]{1,64}/){0,7}hcb-op-[A-Za-z0-9_-]{1,128}$")


def service_root() -> Path | None:
    """The unit's delegated cgroup, even after we moved into its supervisor (or a robot into the robots leaf)."""
    try:
        rel = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                   if line.startswith("0::"))
    except (OSError, StopIteration):
        return None
    return _service_of(rel)


def _service_of(rel: str) -> Path | None:
    path = _CGROUP_FS / rel.lstrip("/")
    if path.name in (_SUPERVISOR, _ROBOTS):
        path = path.parent
    return path if path.name == "hyperc-business.service" else None


def initialize() -> bool:
    global _ROOT
    with _LOCK:
        if _ROOT is not None:
            return True
        root = service_root()
        if root is None:
            return False
        try:
            if "memory" not in (root / "cgroup.controllers").read_text().split():
                raise OSError("memory controller was not delegated to the app service")
            supervisor = root / _SUPERVISOR
            supervisor.mkdir(exist_ok=True)
            (supervisor / "cgroup.procs").write_text(str(os.getpid()))
            (root / "cgroup.subtree_control").write_text("+memory")
            _ROOT = root
        except OSError as exc:
            logging.getLogger(__name__).error("worker memory containment unavailable: %s", exc)
            return False
        _setup_robots(root)
        return True


def _limit_of(path: Path) -> int | None:
    for name in ("memory.high", "memory.max"):
        try:
            raw = (path / name).read_text().strip()
        except OSError:
            continue
        if raw.isdigit():
            return int(raw)
    return None


def robots_plan(limit: int | None) -> tuple[int, int] | None:
    """(the robots leaf's memory.max, the app's reserve — the supervisor leaf's memory.low) under a service limit of `limit` bytes; None without a limit, or when the robots' cap would be under ROBOTS_MIN."""
    if not limit or limit <= 0:
        return None
    reserve = max(APP_RESERVE_MIN, int(limit * APP_RESERVE_SHARE))
    cap = limit - reserve
    return (cap, reserve) if cap >= ROBOTS_MIN else None


def _setup_robots(root: Path) -> None:
    """The robots leaf (the module's docstring): memory.max = the robots' cap, no swap, memory.oom.group 0; the supervisor's memory.low = the app's reserve."""
    global _ROBOTS_PATH
    log = logging.getLogger(__name__)
    plan = robots_plan(_limit_of(root))
    if plan is None:
        log.info("robots' memory leaf not set up: the service has no limit, or too small a one")
        return
    cap, reserve = plan
    path = root / _ROBOTS
    try:
        path.mkdir(exist_ok=True)
        (path / "memory.max").write_text(str(cap))
        (path / "memory.swap.max").write_text("0")
        (path / "memory.oom.group").write_text("0")
        (root / _SUPERVISOR / "memory.low").write_text(str(reserve))
        _ROBOTS_PATH = path
        log.info("robots' memory leaf: at most %d MiB, the app keeps %d MiB", cap // MIB, reserve // MIB)
    except OSError as exc:
        log.error("robots' memory leaf unavailable: %s", exc)


def robots_path() -> Path | None:
    """The robots leaf, when set up (initialize)."""
    return _ROBOTS_PATH


def robots_wrap(cmd: list[str]) -> list[str]:
    """`cmd` started in the robots leaf (the exec wrapper joins it, then execs `cmd`: the same pid) — `cmd` as it is without the leaf."""
    import shutil
    if _ROBOTS_PATH is None or not cmd or shutil.which(cmd[0]) is None:
        return list(cmd)
    return [sys.executable, str(Path(__file__).resolve()), "--join-robots", "--", *cmd]


def robots_cap() -> int | None:
    """The robots leaf's memory.max (bytes) — None without the leaf."""
    if _ROBOTS_PATH is None:
        return None
    try:
        raw = (_ROBOTS_PATH / "memory.max").read_text().strip()
        return int(raw) if raw.isdigit() else None
    except OSError:
        return None


def robots_oom_kills() -> int | None:
    """How many processes the kernel killed at the robots' cap since the leaf was made (memory.events oom_kill) — None without the leaf."""
    if _ROBOTS_PATH is None:
        return None
    try:
        for line in (_ROBOTS_PATH / "memory.events").read_text().splitlines():
            k, _, v = line.partition(" ")
            if k == "oom_kill":
                return int(v or 0)
    except (OSError, ValueError):
        return None
    return 0


def join_robots() -> None:
    """The exec wrapper's --join-robots: this process joins the robots leaf of its own service (never another)."""
    root = service_root()
    if root is None:
        raise ValueError("not in the app's service")
    path = root / _ROBOTS
    if not path.is_dir():
        raise ValueError("the robots' memory leaf is not set up")
    (path / "cgroup.procs").write_text(str(os.getpid()))


def prepare(op_id: str, budget_bytes: int) -> Path:
    """Create a worker leaf with a hard RAM limit and no swap escape."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", op_id):
        raise ValueError("invalid operation id")
    if isinstance(budget_bytes, bool) or int(budget_bytes) <= 0:
        raise ValueError("worker memory budget must be positive")
    if _ROOT is None:
        raise RuntimeError("worker memory containment is unavailable")
    path = _ROOT / (_PREFIX + op_id)
    path.mkdir()
    try:
        (path / "memory.max").write_text(str(int(budget_bytes)))
        (path / "memory.swap.max").write_text("0")
        (path / "memory.oom.group").write_text("1")
    except OSError:
        path.rmdir()
        raise
    return path


def worker_rel(op_id: str) -> str | None:
    if _ROOT is None or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", op_id or ""):
        return None
    try:
        rel = (_ROOT / (_PREFIX + op_id)).relative_to(_CGROUP_FS).as_posix()
    except ValueError:
        return None
    return rel if _WORKER_REL.match(rel) else None


def _worker(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_absolute() or not re.fullmatch(r"hcb-op-[A-Za-z0-9_-]{1,128}", p.name):
        raise ValueError("not an operation cgroup")
    if _ROOT is not None and p.parent != _ROOT:
        raise ValueError("operation belongs to another service")
    return p


def alive(path: str | Path) -> bool:
    """cgroup.events populated includes all descendants, unlike cgroup.procs."""
    try:
        rows = dict(line.split() for line in (_worker(path) / "cgroup.events").read_text().splitlines())
        return rows.get("populated") == "1"
    except FileNotFoundError:
        return False


def oom_killed(path: str | Path) -> bool:
    """The kernel's OOM killer ended this worker at its own memory.max (memory.events oom_kill / oom_group_kill — hierarchical, so a nested cgroup's kill counts too)."""
    try:
        rows = {}
        for line in (_worker(path) / "memory.events").read_text().splitlines():
            k, _, v = line.partition(" ")
            rows[k] = int(v or 0)
    except (OSError, ValueError):
        return False
    return rows.get("oom_kill", 0) > 0 or rows.get("oom_group_kill", 0) > 0


def kill(path: str | Path) -> None:
    """Atomic kill of this worker tree only; never signal the app's process group."""
    try:
        (_worker(path) / "cgroup.kill").write_text("1")
    except FileNotFoundError:
        pass


def remove(path: str | Path) -> None:
    p = _worker(path)
    if alive(p):
        raise RuntimeError("worker descendants are still running")
    try:
        for child in sorted(p.rglob("*"), key=lambda x: len(x.parts), reverse=True):
            if child.is_dir():
                child.rmdir()
        p.rmdir()
    except FileNotFoundError:
        pass


def wrap(args, shell: bool, path: str | Path) -> list[str]:
    command = (["/bin/sh", "-c", args if isinstance(args, str) else shlex.join(args)]
               if shell else shlex.split(args) if isinstance(args, str) else list(args))
    return [sys.executable, str(Path(__file__).resolve()), "--join", str(_worker(path)), "--", *command]


def join(path: str | Path) -> None:
    """The caller must join before it execs or launches any heavy children."""
    p = _worker(path)
    if _ROOT is None and p.parent != service_root():
        raise ValueError("worker cgroup is outside this service")
    (p / "cgroup.procs").write_text(str(os.getpid()))


def main() -> None:
    if len(sys.argv) >= 4 and sys.argv[1] == "--join-robots" and sys.argv[2] == "--":
        try:
            join_robots()
        except Exception as exc:
            print(f"robot started outside its memory leaf: {exc}", file=sys.stderr)
        os.execvp(sys.argv[3], sys.argv[3:])
    if len(sys.argv) < 5 or sys.argv[1] != "--join" or sys.argv[3] != "--":
        raise SystemExit("usage: ram_cgroup.py --join CGROUP -- COMMAND [ARG...] | --join-robots -- COMMAND [ARG...]")
    try:
        join(sys.argv[2])
        os.execvp(sys.argv[4], sys.argv[4:])
    except Exception as exc:
        print(f"cannot start memory-contained worker: {exc}", file=sys.stderr)
        raise SystemExit(125)


if __name__ == "__main__":
    main()
