"""/proc and the modules Windows does not have."""
import os
import re
import subprocess
import sys
import time

import pytest


def test_the_machine():
    m = dict(re.findall(r"(\w+):\s+(\d+) kB", open("/proc/meminfo").read()))
    assert int(m["MemTotal"]) > int(m["MemAvailable"]) > 1000 and "SwapTotal" in m
    a = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    time.sleep(0.3)
    b = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    assert sum(b) > sum(a) and all(y >= x for x, y in zip(a, b))
    assert len(open("/proc/loadavg").read().split()) == 5 and float(open("/proc/uptime").read().split()[0]) > 1


def test_a_process_of_ours(tmp_path):
    code = "import os,sys,time; x=b'x'*60_000_000; print('up', flush=True); time.sleep(60)"
    p = subprocess.Popen([sys.executable, "-c", code, "ein wort", "--user-data-dir=C:\\a\\b"], stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "HCB_MARK": "ß 1"}, start_new_session=True)
    try:
        p.stdout.readline()
        d = f"/proc/{p.pid}"
        assert str(p.pid) in os.listdir("/proc") and os.path.exists(d) and os.path.isdir(d)
        cmd = open(f"{d}/cmdline", "rb").read().split(b"\0")
        assert cmd[-3:-1] == [b"ein wort", b"--user-data-dir=C:/a/b"] and b"\\" not in cmd[0]
        assert "HCB_MARK=ß 1".encode() in open(f"{d}/environ", "rb").read().split(b"\0")
        st = open(f"{d}/status").read()
        assert int(re.search(r"Uid:\s+(\d+)", st)[1]) == os.geteuid() and os.stat(d).st_uid == os.getuid()
        assert 55_000 < int(re.search(r"VmRSS:\s+(\d+)", st)[1]) < 400_000
        f = open(f"{d}/stat").read().rsplit(")", 1)[1].split()
        assert int(f[1]) == os.getpid() and int(f[2]) == p.pid == int(f[3]) and int(f[21]) * 4 > 55_000
        assert open(f"{d}/comm").read() == "python\n"
    finally:
        os.killpg(p.pid, 9)
        p.wait()
    for x in ("stat", "cmdline", "environ"):
        with pytest.raises((FileNotFoundError, ProcessLookupError)):
            open(f"/proc/{p.pid}/{x}")


def test_the_start_of_a_process_does_not_move_with_the_clock(monkeypatch, python):
    """The app ends a process only when its number and its start are still those of the list it showed."""
    from winposix import procfs, win
    start = lambda: open(f"/proc/{os.getpid()}/stat").read().rsplit(")", 1)[1].split()[19]  # noqa: E731
    was, clock, fn = start(), time.time, win.fn
    assert python(f"print(open('/proc/{os.getpid()}/stat').read().rsplit(')', 1)[1].split()[19])") == (0, was)
    monkeypatch.setattr(time, "time", lambda: clock() + 0.4)
    assert start() == was
    monkeypatch.setattr(time, "time", clock)                 # the tick count of Windows moves in steps of 15.6 ms
    monkeypatch.setattr(win, "fn", lambda n, *a, **k: (lambda: int(clock() * 1000 // 15.625 * 15.625)) if n == "GetTickCount64"
                        else fn(n, *a, **k))
    assert {start() for _ in range(40) if not time.sleep(0.004)} == {start()}
    up = float(open("/proc/uptime").read().split()[0])
    assert 0 <= up - int(was) / 100 < 3600 and procfs._booted() < clock()


def test_who_holds_a_connection(monkeypatch):
    import socket

    from winposix import procfs, win
    s = socket.create_server(("127.0.0.1", 0))
    c = socket.create_connection(s.getsockname())
    a, client = s.accept()
    here, there = (f"0100007F:{p:04X}" for p in (client[1], s.getsockname()[1]))
    rows = lambda: [ln.split() for ln in open("/proc/net/tcp").read().splitlines()[1:]]  # noqa: E731
    mine = [r for r in rows() if r[1] == here]
    assert [(r[2], r[3], r[7], r[9]) for r in mine] == [(there, "01", str(os.getuid()), str(os.getpid()))]
    assert [r[3] for r in rows() if r[1] == there and r[2] == "00000000:0000"] == ["0A"] and os.path.exists("/proc/net/tcp")
    uid = lambda: [r[7] for r in rows() if r[1] == here][0]  # noqa: E731
    peers = pytest.importorskip("hcb_community.peers")
    assert not peers.foreign(client, s.getsockname())
    monkeypatch.setattr(win, "owner", lambda pid: "S-1-5-21-1-2-3-1009")                 # another account
    assert uid() == "1" and peers.foreign(client, s.getsockname())
    monkeypatch.setattr(win, "owner", lambda pid: "S-1-5-18")                            # the system itself
    assert uid() == "0"
    real = procfs.rows()
    for session, want in ((2, "1"), (7, "0"), (0, "1")):                                 # Windows does not say whose it is
        monkeypatch.setattr(win, "owner", lambda pid: None)
        monkeypatch.setattr(procfs, "rows", lambda fresh=False: {**real, 4242: {"session": session}, os.getpid(): {"session": 7}})
        assert procfs._trusted(4242) == (want == "0")
    for x in (a, c, s):
        x.close()


def test_a_shell_command_is_shown_as_it_was_given():
    p = subprocess.Popen("sleep 60 # mark-me", shell=True, start_new_session=True)
    try:
        time.sleep(0.3)
        assert b"sleep 60 # mark-me" in open(f"/proc/{p.pid}/cmdline", "rb").read()
    finally:
        os.killpg(p.pid, 9)
        p.wait()


def test_what_is_not_there_is_not_there():
    for p in ("/proc/self/cgroup", "/proc/mounts", "/proc/net/tcp6", "/sys/fs/cgroup/memory.max", "/proc/99999999/stat"):
        assert not os.path.exists(p)
        with pytest.raises(FileNotFoundError):
            open(p)
    with pytest.raises(PermissionError):
        open("/proc/self/stat", "w")


def test_reading_every_process_is_quick():
    t, n = time.monotonic(), 0
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                open(f"/proc/{name}/stat").read()
                n += 1
            except OSError:
                pass
    assert n > 20 and time.monotonic() - t < 2


def test_modules():
    import grp
    import pwd
    import resource
    me = pwd.getpwuid(os.getuid())
    assert me.pw_dir == os.path.expanduser("~") and grp.getgrgid(me.pw_gid)
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss > 1000
    for name in ("termios", "pty", "tty"):
        with pytest.raises(ImportError):
            __import__(name)
    assert not hasattr(os, "fork") and not hasattr(os, "setsid")


def test_what_the_machine_can_still_give():
    from winposix import procfs
    m = procfs.machine(os.getpid())
    assert m["total"] > m["free"] > 0 and m["others"] > 0 and m["pagefile"] >= 0 and m["promise"] > 0 and m["short"] in (True, False)
    p = subprocess.Popen([sys.executable, "-c", "x=bytearray(b'x')*200_000_000; print('up', flush=True); input()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        p.stdout.readline()
        time.sleep(0.1)
        ours = procfs.machine(os.getpid())["others"]         # (what we started is ours)
        everybody = procfs.machine(-1)["others"]
        assert everybody - ours > 190_000_000
    finally:
        p.communicate("\n", timeout=20)


@pytest.mark.parametrize("entry, now, more", [
    ("?:\\pagefile.sys", 2, 28),                           # Windows chooses: an eighth of the disk at most, half of what is free
    ("C:\\pagefile.sys", 2, 28),
    ("c:\\pagefile.sys 0 0", 2, 28),
    ("C:\\pagefile.sys 1024 4096", 2, 2),                  # the member chose
    ("C:\\pagefile.sys 4096 4096", 4, 0),
])
def test_how_much_a_page_file_can_grow(entry, now, more):
    from winposix import procfs
    G = 1 << 30
    assert procfs.growth([entry], 16 * G, {"C:": now * G}, lambda d: (240 * G, 100 * G)) == more * G
    assert procfs.growth([entry], 16 * G, {"C:": now * G}, lambda d: (240 * G, 1 * G)) <= G // 2


def test_no_page_file_does_not_grow():
    from winposix import procfs
    assert procfs.growth([], 16 << 30, {}, lambda d: (1, 1)) == 0
