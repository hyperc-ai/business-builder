"""Files as the app uses them: "/" in paths, /tmp, descriptors of folders, replacing an open file, private modes."""
import errno
import os
import pathlib
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time

import pytest


def acl(path):
    """(the accounts icacls lists, whether anything is inherited)"""
    out = subprocess.run(["icacls", str(path).replace("/", "\\")], capture_output=True, text=True).stdout
    rows = [ln.replace(str(path).replace("/", "\\"), "").strip() for ln in out.splitlines() if ":(" in ln]
    return sorted(r.split(":(")[0] for r in rows), any("(I)" in r for r in rows)


def test_paths_are_written_with_slashes(tmp_path):
    p = tmp_path / "a" / "b.txt"
    assert "\\" not in str(p) + os.path.join("a", "b") + os.path.abspath("x") + os.getcwd() + os.path.expanduser("~")
    assert os.sep == "/" and os.path.relpath(str(p), str(tmp_path)) == "a/b.txt" and str(p.relative_to(tmp_path)) == "a/b.txt"
    assert p.is_absolute() and os.path.isabs(str(p)) and pathlib.Path(str(p)).parts[-2:] == ("a", "b.txt")
    assert os.path.normpath("a\\b/../c") == "a/c" and os.path.commonpath([str(p), str(tmp_path)]) == str(tmp_path)
    assert not os.path.realpath(tmp_path).startswith("\\\\?\\")


def test_folders_are_listed_with_slashes(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "x.txt").write_text("1")
    assert [e.path for e in os.scandir(tmp_path / "d")] == [f"{tmp_path}/d/x.txt"]
    assert [(r, d, f) for r, d, f in os.walk(tmp_path)] == [(str(tmp_path), ["d"], []), (f"{tmp_path}/d", [], ["x.txt"])]
    assert [str(x) for x in tmp_path.rglob("*.txt")] == [f"{tmp_path}/d/x.txt"]


def test_tmp_is_the_same_folder_for_python_and_bash():
    name = f"hcb-test-{os.getpid()}.txt"
    pathlib.Path(f"/tmp/{name}").write_text("from python\n")
    try:
        r = subprocess.run(f"cat /tmp/{name} && echo from bash > /tmp/{name}", shell=True, capture_output=True, text=True)
        assert r.stdout == "from python\n", r.stderr
        assert open(f"/tmp/{name}").read() == "from bash\n"
        assert os.path.exists(f"/tmp/{name}") and os.path.isdir("/tmp")
    finally:
        os.unlink(f"/tmp/{name}")


def test_descriptors_of_folders(tmp_path):
    d = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.mkdir("sub", 0o700, dir_fd=d)
        fd = os.open("f.txt", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600, dir_fd=d)
        os.write(fd, b"abc")
        os.fsync(fd)
        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else None
        os.close(fd)
        os.fsync(d)
        assert sorted(os.listdir(d)) == ["f.txt", "sub"] and sorted(e.name for e in os.scandir(d)) == ["f.txt", "sub"]
        assert os.stat("f.txt", dir_fd=d, follow_symlinks=False).st_size == 3
        os.rename("f.txt", "sub/g.txt", src_dir_fd=d, dst_dir_fd=d)
        assert (tmp_path / "sub/g.txt").read_bytes() == b"abc"
        os.unlink("sub/g.txt", dir_fd=d)
        os.rmdir("sub", dir_fd=d)
    finally:
        os.close(d)


def test_a_name_does_not_lead_out_of_its_folder(tmp_path):
    """The app takes a path apart at "/" and opens each name in the folder before it. On Linux "\\" and ":" are letters."""
    (tmp_path / "in/sub").mkdir(parents=True)
    (tmp_path / "in/sub/f").write_text("mine")
    (tmp_path / "out.txt").write_text("private")
    out = str(tmp_path / "out.txt")
    d = os.open(tmp_path / "in", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in ("..\\out.txt", "sub\\..\\..\\out.txt", out, out.replace("/", "\\"), out[:2], "sub\\f", "x:y"):
            for do in (lambda n: os.close(os.open(n, os.O_RDONLY, dir_fd=d)), lambda n: os.stat(n, dir_fd=d),
                       lambda n: os.unlink(n, dir_fd=d), lambda n: os.mkdir(n, dir_fd=d), lambda n: shutil.rmtree(n, dir_fd=d),
                       lambda n: os.close(os.open(n, os.O_WRONLY | os.O_CREAT, dir_fd=d)),
                       lambda n: os.rename("sub", n, src_dir_fd=d, dst_dir_fd=d)):
                with pytest.raises(FileNotFoundError):
                    do(name)
        assert os.stat("sub/f", dir_fd=d).st_size == 4 and os.listdir(d) == ["sub"]
    finally:
        os.close(d)
    assert (tmp_path / "out.txt").read_text() == "private"


def test_a_name_with_a_colon_is_refused_in_words(tmp_path):
    """Windows would write into a hidden part of the file x_10, and the data would be gone from every listing."""
    (tmp_path / "f").write_text("1")
    (tmp_path / "d").mkdir()
    bad = tmp_path / "x_10:00.json"
    for do in (lambda: open(bad, "w"), lambda: open(bad, "ab"), lambda: bad.write_text("x"), lambda: os.open(bad, os.O_CREAT | os.O_RDWR),
               lambda: bad.mkdir(), lambda: os.replace(tmp_path / "f", bad), lambda: os.link(tmp_path / "f", bad),
               lambda: shutil.copy(tmp_path / "f", bad), lambda: sqlite3.connect(bad)):
        with pytest.raises(OSError, match="Windows allows no ':' in a file name") as e:
            do()
        assert e.value.errno == errno.EINVAL
    assert not bad.exists() and sorted(os.listdir(tmp_path)) == ["d", "f"]
    with pytest.raises(FileNotFoundError):
        open(bad)
    sqlite3.connect(":memory:").close()
    sqlite3.connect(f"file:{tmp_path}/f?mode=ro", uri=True).close()


def test_open_says_what_linux_says(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"x")
    for path, flags, want in ((f, os.O_RDONLY | os.O_DIRECTORY, errno.ENOTDIR), (tmp_path, os.O_WRONLY, errno.EISDIR),
                              (tmp_path / "no", os.O_RDONLY, errno.ENOENT), (f, os.O_CREAT | os.O_EXCL | os.O_WRONLY, errno.EEXIST),
                              (f / "below", os.O_RDONLY, (errno.ENOENT, errno.ENOTDIR))):
        with pytest.raises(OSError) as e:
            os.close(os.open(path, flags))
        assert e.value.errno == want or e.value.errno in (want if isinstance(want, tuple) else ()), path
    with pytest.raises(IsADirectoryError):
        open(tmp_path).close()


def test_links_are_not_followed_when_asked(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "real/f").write_text("secret")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "way").replace("/", "\\"),
                        str(tmp_path / "real").replace("/", "\\")], capture_output=True)      # a junction needs no rights
    assert r.returncode == 0
    with pytest.raises(OSError) as e:
        os.close(os.open(tmp_path / "way", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
    assert e.value.errno in (errno.ELOOP, errno.ENOTDIR)
    fd = os.open(tmp_path / "way", os.O_RDONLY | os.O_DIRECTORY)
    assert os.listdir(fd) == ["f"]
    os.close(fd)
    shutil.rmtree(tmp_path / "way", ignore_errors=True)
    assert (tmp_path / "real/f").exists(), "what a link points at is never deleted"


def test_an_open_file_is_replaced_and_deleted(tmp_path):
    f, n = tmp_path / "state.json", tmp_path / "state.json.tmp"
    f.write_text("old")
    with open(f) as reader:
        n.write_text("new")
        os.replace(n, f)
        assert f.read_text() == "new" and reader.read() == "old"
    with open(f) as reader:
        os.unlink(f)
        assert not f.exists() and reader.read() == "new"
    with open(tmp_path / "x", "w"):
        shutil.rmtree(tmp_path)
    assert not tmp_path.exists()


def test_readers_never_see_half_a_file(tmp_path):
    f, stop, bad = tmp_path / "s", threading.Event(), []
    f.write_text("0" * 5000)

    def read():
        while not stop.is_set():
            try:
                t = f.read_text()
                if len(t) != 5000 or len(set(t)) != 1:
                    bad.append(t[:20])
            except OSError as e:
                bad.append(e)
    threads = [threading.Thread(target=read) for _ in range(3)]
    [t.start() for t in threads]
    for i in range(300):
        n = tmp_path / f"n{i % 3}"
        n.write_text(str(i % 10) * 5000)
        os.replace(n, f)
    stop.set()
    [t.join() for t in threads]
    assert not bad, bad[:3]


def test_two_programs_append_whole_lines(tmp_path, python):
    log = tmp_path / "log.jsonl"
    code = ("import os,sys\n"
            "for i in range(300):\n"
            "    fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)\n"
            "    os.write(fd, (sys.argv[2] * 200 + '\\n').encode()); os.close(fd)\n")
    import sys
    ps = [subprocess.Popen([sys.executable, "-c", code, str(log), c]) for c in "ab"]
    assert [p.wait() for p in ps] == [0, 0]
    lines = log.read_text().splitlines()
    assert len(lines) == 600 and {len(x) for x in lines} == {200} and all(len(set(x)) == 1 for x in lines)


def test_append_after_reading(tmp_path):
    f = tmp_path / "f"
    f.write_bytes(b"one\n")
    with open(f, "a+") as h:
        h.write("two\n")
        h.seek(0)
        assert h.read() == "one\ntwo\n"
    assert f.read_bytes() == b"one\ntwo\n", "line ends stay as they were written"


def test_private_means_private(tmp_path):
    me = subprocess.run(["C:/Windows/System32/whoami.exe"], capture_output=True, text=True).stdout.strip().lower()
    want = {"nt authority\\system", "builtin\\administrators", me}
    os.mkdir(tmp_path / "private", 0o700)
    fd = os.open(tmp_path / "vault.key", os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    os.close(fd)
    (tmp_path / "later").write_text("x")
    os.chmod(tmp_path / "later", 0o600)
    fd, made = tempfile.mkstemp(dir=tmp_path)
    os.close(fd)
    (tmp_path / "private/inside").write_text("x")
    for name in ("private", "vault.key", "later", made):
        who, inherited = acl(tmp_path / name)
        assert {w.lower() for w in who} == want and not inherited, name
    assert {w.lower() for w in acl(tmp_path / "private/inside")[0]} == want
    os.chmod(tmp_path / "later", 0o400)
    os.unlink(tmp_path / "later")                                       # a read-only file can be deleted, as on Linux


@pytest.mark.parametrize("name", ["with space", "Имя Пользователя", "naïve Ω 名前", "a'b & c^d (1)", "x" * 120 + "/" + "y" * 120])
def test_folders_with_any_name(tmp_path, name):
    d = tmp_path / name
    d.mkdir(parents=True)
    f = d / "файл.txt"
    f.write_text("héllo\n")
    assert f.read_text() == "héllo\n" and [x.name for x in d.iterdir()] == ["файл.txt"]
    os.replace(f, d / "g.txt")
    db = sqlite3.connect(d / "x.db")
    db.execute("pragma journal_mode=wal")
    db.execute("create table t(a)")
    db.commit()
    db.close()
    if len(str(d)) < 240:                                               # Windows starts no program in a longer one
        r = subprocess.run("cat g.txt; pwd", shell=True, cwd=d, capture_output=True, text=True)
        assert r.stdout.startswith("héllo\n"), r
    shutil.rmtree(tmp_path / name.split("/")[0])
    assert not d.exists()


def test_long_paths(tmp_path):
    d = tmp_path
    while len(str(d)) < 420:
        d = d / ("folder-" + "z" * 40)
    d.mkdir(parents=True)
    f = d / "f.txt"
    f.write_text("deep")
    os.replace(f, d / "g.txt")
    assert (d / "g.txt").read_text() == "deep" and os.path.getsize(d / "g.txt") == 4
    shutil.copy2(d / "g.txt", d / "h.txt")
    assert sorted(os.listdir(d)) == ["g.txt", "h.txt"] and len(list(tmp_path.rglob("*.txt"))) == 2


def test_a_short_name_in_a_deep_folder(tmp_path, monkeypatch):
    """Windows counts the folder we are in. (A process cannot go into a folder of more than 258 characters.)"""
    d = tmp_path / ("k" * (200 - len(str(tmp_path))))
    d.mkdir()
    monkeypatch.chdir(d)
    name = "y" * 80 + ".txt"
    with open(name, "w") as f:
        f.write("deep")
    os.mkdir("z" * 80)
    os.replace(name, "z" * 80 + "/" + name)
    assert open("z" * 80 + "/" + name).read() == "deep" and os.path.isfile("z" * 80 + "/" + name) and os.listdir() == ["z" * 80]
    assert open("./" * 130 + "z" * 80 + "/" + name).read() == "deep"
    assert not os.path.exists("") and os.path.abspath("x") == f"{d}/x"


def test_a_deep_path_is_still_inside_its_folder(tmp_path):
    d = tmp_path / ("a" * 90) / ("b" * 90) / ("c" * 90)
    d.mkdir(parents=True)
    f = d / "f.txt"
    f.write_text("x")
    assert f.resolve() == f and f.resolve().is_relative_to(tmp_path.resolve()) and os.path.realpath(f) == os.path.abspath(f) == str(f)
    assert os.path.relpath(f, tmp_path) == "/".join(["a" * 90, "b" * 90, "c" * 90, "f.txt"])


def test_each_drive_has_its_own_answer_about_tmp(monkeypatch):
    from winposix import files

    def stat(path):
        if path[0] != "Q":
            raise FileNotFoundError(path)
    monkeypatch.setitem(files._real, "stat", stat)
    monkeypatch.setattr(files, "_own_tmp", {})
    for _ in range(2):
        assert files.fix("Q:/tmp/x") == "Q:/tmp/x" and files.fix("R:/tmp/x") == files.tmp_dir().replace("\\", "/") + "/x"


def test_temporary_files(tmp_path):
    with tempfile.NamedTemporaryFile(dir=tmp_path) as t:
        t.write(b"x")
        t.flush()
        assert open(t.name, "rb").read() == b"x"
    assert not os.path.exists(t.name)
    with tempfile.TemporaryFile() as t:
        t.write(b"abc")
        t.flush()
        assert os.pread(t.fileno(), 2, 1) == b"bc" and t.tell() == 3


def test_locks_keep_two_programs_apart(tmp_path, python):
    import fcntl
    f = open(tmp_path / "lock", "a+")
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    code = ("import fcntl,sys\nf=open(sys.argv[1],'a+')\n"
            "try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB); print('mine')\nexcept BlockingIOError: print('busy')")
    assert python(code, str(tmp_path / "lock"))[1] == "busy"
    f.close()
    assert python(code, str(tmp_path / "lock"))[1] == "mine"


def test_a_parquet_table_is_replaced_while_it_is_read(tmp_path):
    pa, pq = pytest.importorskip("pyarrow"), pytest.importorskip("pyarrow.parquet")
    f = tmp_path / "t.parquet"
    pq.write_table(pa.table({"a": [1, 2]}), f)
    reader = pq.ParquetFile(f)
    pq.write_table(pa.table({"a": [3]}), tmp_path / "n")
    os.replace(tmp_path / "n", f)
    assert reader.read().column("a").to_pylist() == [1, 2] and pq.read_table(f).column("a").to_pylist() == [3]


def test_modes_and_times(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    assert stat.S_ISREG(f.stat().st_mode) and f.stat().st_uid == os.getuid()
    os.utime(f, (1000, 2000))
    assert f.stat().st_mtime == 2000
    s = os.statvfs(tmp_path)
    assert s.f_bavail * s.f_frsize > 1 << 20
    assert re.fullmatch(r"\d{1,2} \w+", time.strftime("%-d %B"))


def test_the_null_device():
    for name in (os.devnull, "/dev/null", "NUL"):
        with open(name, "w") as f:
            f.write("x")
        assert open(name).read() == ""
        fd = os.open(name, os.O_RDWR)
        os.write(fd, b"x")
        os.close(fd)
    assert subprocess.run("echo x > /dev/null && cat /dev/null", shell=True, capture_output=True).stdout == b""
