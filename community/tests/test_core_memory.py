"""How much memory a personal computer can still give (hcb_community/memory.py): programs nobody uses make room, the app's own robots do
not, and a computer that is really short stops them."""
from __future__ import annotations

import os
import sys
import types

import pytest

GB = 10 ** 9


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A computer of files: `machine(...)` writes it and gives what the app's watch and its memory broker make of it."""
    from bizbuilder import db, ram, resources

    from hcb_community import memory
    db.init()
    (tmp_path / "pressure").mkdir()
    (tmp_path / "self").mkdir()
    (tmp_path / "self" / "cgroup").write_text("0::/user.slice\n")
    monkeypatch.setattr(resources, "read_meminfo", memory.read_meminfo(resources.read_meminfo))
    monkeypatch.setattr(resources, "memory", memory.memory(resources.memory))
    monkeypatch.setattr(sys, "platform", "linux")

    clock = {"now": 1000.0}
    monkeypatch.setattr(memory.time, "monotonic", lambda: clock["now"])
    for kept, empty in ((memory._most, {"at": None, "bytes": 0}), (memory._short, {"since": None}), (memory._own, {"at": None, "bytes": 0})):
        monkeypatch.setitem(kept, next(iter(empty)), None)

    def program(pid, parent, held, files=0.0):
        (tmp_path / str(pid)).mkdir(exist_ok=True)
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (x) S {parent} {pid} 0\n")
        (tmp_path / str(pid) / "status").write_text(f"VmRSS:\t{int((held + files) * GB) // 1024} kB\nRssAnon:\t{int(held * GB) // 1024} kB\n")

    def look(total=16.8, free=0.5, anon=14.0, swap=8.0, robots=0.5, waits=0.0, shared=0.0, later=3600.0):
        clock["now"] += later
        rows = {"MemTotal": total, "MemAvailable": free, "AnonPages": anon, "SwapTotal": swap, "SwapFree": swap, "Shmem": shared}
        (tmp_path / "meminfo").write_text("".join(f"{k}: {int(v * GB) // 1024} kB\n" for k, v in rows.items()))
        (tmp_path / "pressure" / "memory").write_text(f"some avg10={waits} avg60=0 avg300=0 total=1\nfull avg10=0 avg60=0 avg300=0 total=1\n")
        program(os.getpid(), 1, 0.2)
        program(4_000_001, os.getpid(), robots - 0.2, files=6)      # (its programs and libraries are files, and no use of memory here)
        program(4_000_002, 1, 5)                          # somebody else's
        m = resources.memory(str(tmp_path), str(tmp_path / "none"))
        return types.SimpleNamespace(pct=m["pct"], words=m["files_words"], broker=ram.machine(str(tmp_path), str(tmp_path / "none")),
                                     level=resources.levels({"mem": m, "disks": [], "cpu": {"pct": 0, "load": None, "cores": 1}}, resources.thresholds())["mem"])
    look.path = tmp_path
    return look


def test_a_full_computer_with_idle_programs_does_not_stop_robots(machine):
    m = machine()                                         # the system says 97 %
    assert m.level == "ok" and 55 < m.pct < 60
    assert m.broker["limit"] - m.broker["headroom"] - m.broker["in_use"] > 4 * GB        # and heavy work gets a turn
    assert "can take back about 6.8 GB when robots need it" in m.words and "higher figure" in m.words


def test_a_computer_that_is_short_stops_them(machine):
    m = machine(waits=25.0)                               # programs wait for memory now: robots go on, and nothing heavy starts
    assert m.level == "warn" and m.words == "" and m.broker["limit"] - m.broker["headroom"] - m.broker["in_use"] <= 0
    assert machine(waits=25.0, later=30).level == "warn"
    assert machine(waits=25.0, later=31).level == "critical"       # it lasts
    assert machine(later=10).level == "ok" and machine(waits=25.0, later=10).level == "warn"
    assert machine(swap=0.0).level == "critical"          # nowhere to put what is idle
    assert machine(robots=13.9).level == "critical"       # the robots took it
    (machine.path / "pressure" / "memory").unlink()
    from bizbuilder import resources
    assert resources.memory(str(machine.path), str(machine.path / "none"))["pct"] > 93    # a kernel that does not say so


def test_swap_is_not_counted_twice_and_never_beyond_its_room(machine):
    assert machine(free=0.5, swap=2.0).pct == pytest.approx(100 * (16.8 - 2.5) / 16.8, abs=0.5)
    assert machine(free=0.5, swap=4.0, shared=3.0).pct == pytest.approx(100 * (16.8 - 0.5 - 1.0 - 3.0) / 16.8, abs=0.5)
    m = machine(total=16.0, free=15.0, anon=14.0)
    assert m.pct == 0 and m.broker["in_use"] == 0         # never more than there is


def test_the_half_is_taken_once(machine):
    """Robots take more and more, and the system moves the others out: what is left of them is not halved again."""
    offered = []
    for robots in (0.5, 3, 5, 6, 7, 8, 10):
        others = min(10.0, 13.6 - robots)
        b = machine(free=max(0.2, 13.8 - robots - others), anon=others + robots, robots=robots, swap=16.0, later=60).broker
        offered.append(b["limit"] - b["headroom"] - b["in_use"])
    assert offered[0] > 3 * GB and offered[4] < 0.5 * GB and offered[5] <= 0 and offered[6] <= 0
    assert machine(free=0.5, anon=10.5, robots=0.5, later=60).level == "ok"          # and they come back


def test_robots_that_grow_are_not_taken_for_others(machine):
    """Their memory is added up every few seconds, the computer's is read each time: what they took in between is theirs."""
    from hcb_community import memory
    machine(free=6.0, anon=9.2, robots=0.2, swap=16.0)
    for i in range(1, 8):
        m = machine(free=max(0.5, 6.0 - i), anon=9.2 + i, robots=0.2 + i, swap=16.0, later=2)
        assert m.level != "critical" and memory._most["bytes"] <= 9.05 * GB


def test_a_short_shortage_gives_nothing_out_beside_shared_memory(machine):
    m = machine(waits=30.0, free=0.4, swap=14.0, shared=0.8)
    assert m.level == "warn" and m.pct == pytest.approx(90, abs=0.2)
    assert m.broker["limit"] - m.broker["headroom"] - m.broker["in_use"] <= 10 ** 6


def test_a_program_that_was_closed_is_forgotten(machine):
    machine(free=0.5, anon=12.5)
    m = machine(free=8.5, anon=4.5, later=1)
    assert m.pct == pytest.approx(100 * 8.3 / 16.8, abs=1)                          # it is free now, and nothing more is promised
    assert machine(free=8.5, anon=4.5, later=6 * 3600).pct == pytest.approx(100 * 6.3 / 16.8, abs=1)


def test_what_a_robot_left_running_is_ours(machine, monkeypatch):
    from hcb_community import isolation
    assert machine(anon=14, robots=0.5).pct < 60
    monkeypatch.setattr(isolation, "strays", lambda home, pid=None: {4_000_002})
    assert machine(anon=14, robots=0.5).pct > 70                                    # (its 5 GB)


def test_swap_in_compressed_memory_gives_half(machine):
    (machine.path / "swaps").write_text(f"Filename Type Size Used Priority\n/dev/zram0 partition {8 * GB // 1024} 0 100\n")
    assert machine(anon=10.5, swap=8.0).pct == pytest.approx(100 * (16.8 - 0.5 - 2.5) / 16.8, abs=1)


def test_what_zfs_keeps_is_given_back(machine):
    p = machine.path / "spl" / "kstat" / "zfs"
    p.mkdir(parents=True)
    (p / "arcstats").write_text(f"13 1 0x01\nname type data\nc_min 4 {GB}\nsize 4 {9 * GB}\n")
    assert machine(anon=0.5, swap=0.0).pct == pytest.approx(100 * (16.8 - 8.5) / 16.8, abs=0.5)


def test_a_mac_has_no_figure_and_stops_nothing(machine):
    from bizbuilder import resources
    m = resources.memory(str(machine.path / "nothing"), str(machine.path / "none"))
    assert m["pct"] == 0 and m["limit"] == 0


@pytest.mark.parametrize("said, level", [
    ({}, "ok"),
    ({"short": True}, "warn"),                            # Windows' own signal, for a moment
    ({"pagefile": 0}, "critical"),                        # no page file: nothing can go there
    ({"promise": 0.8 * GB}, "critical"),                  # Windows promises no program more
    ({"others": 1.0 * GB}, "critical"),                   # the robots hold it
])
def test_windows(monkeypatch, tmp_path, machine, said, level):
    from hcb_community import memory
    now = {"total": 16.8 * GB, "free": 0.5 * GB, "others": 11 * GB, "pagefile": 9 * GB, "promise": 10 * GB, "short": False, **said}
    procfs = types.SimpleNamespace(machine=lambda root: {k: v if k == "short" else int(v) for k, v in now.items()})
    monkeypatch.setitem(sys.modules, "winposix", types.SimpleNamespace(procfs=procfs))
    monkeypatch.setattr(memory.sys, "platform", "win32")
    m = machine()
    assert m.level == level and ("page file cannot grow much further" in m.words) is ("promise" in said)


def test_a_system_that_does_not_answer_leaves_the_plain_figure(monkeypatch, machine):
    from hcb_community import memory

    def fails(*_):
        raise OSError("no")
    monkeypatch.setattr(memory, "_linux", fails)
    m = machine()
    assert m.pct > 95 and m.words == ""
