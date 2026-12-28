"""The app's terminal: bizbuilder/terminal.py, unchanged, on a pseudo console."""
import os
import sys
import time

import pytest

terminal = pytest.importorskip("bizbuilder.terminal")


CTRL_C = "\x03"


@pytest.fixture
def start(tmp_path):
    made = []

    def f(argv, **k):
        env = {**os.environ, "TERM": "xterm-256color", **k.pop("env", {})}
        s = terminal.Session(terminal.Command(argv, env, str(tmp_path), "codex", "test", **k), 90, 25)
        made.append(s)
        return s
    yield f
    for s in made:
        if s.alive:
            s.close("test")


def shown(s):
    return terminal.visible(s.read(0)["data"])


def until(s, text, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if text in shown(s):
            return shown(s)
        time.sleep(0.05)
    raise AssertionError(f"{text!r} did not come: {shown(s)[-600:]!r}")


def ended(s, seconds=20):
    end = time.monotonic() + seconds
    while s.alive and time.monotonic() < end:
        time.sleep(0.05)
    assert not s.alive
    return s.exit_code


def gone(pid, within=5.0):
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


ASK = ("import sys, os, shutil\n"
       "print('tty', sys.stdin.isatty(), sys.stdout.isatty(), shutil.get_terminal_size().columns, flush=True)\n"
       "print('hello ' + input('name? '), flush=True)\n"
       "print('\u00e9 \u540d', 'last line', flush=True)\n"
       "sys.exit(4)")


def test_a_program_asks_and_gets_an_answer(start):
    s = start([sys.executable, "-X", "utf8", "-c", ASK])
    until(s, "name?")
    s.write("J\u00f6rg\r")
    assert ended(s) == 4
    text = shown(s)
    assert "tty True True 90" in text and "hello J\u00f6rg" in text and "\u00e9 \u540d last line" in text, text


def test_what_is_printed_last_is_not_lost(start):
    for i in range(5):
        s = start([sys.executable, "-c", f"print('x' * 3000); print('the end {i}')"])
        assert ended(s) == 0 and f"the end {i}" in shown(s)


def test_a_wrong_program_says_so(start):
    with pytest.raises(OSError):
        start(["no-such-program-x"])


def test_resize_and_ctrl_c(start):
    s = start([sys.executable, "-c", "import shutil, time\nprint('up', flush=True)\ntry:\n  while True:\n"
               "    time.sleep(0.2); print('w', shutil.get_terminal_size().columns, flush=True)\n"
               "except KeyboardInterrupt:\n  print('stopped', flush=True)"])
    until(s, "w 90")
    s.resize(133, 40)
    until(s, "w 133")
    s.write(CTRL_C)
    ended(s)
    assert "stopped" in shown(s)


def test_closing_ends_all_of_it(start, tmp_path):
    s = start(["bash", "-c", "python3 -c 'import os, time; print(os.getpid(), chr(46), flush=True); time.sleep(60)' & sleep 60"])
    text = until(s, " .")
    pid = int([w for w in text.split() if w.isdigit()][0])
    os.kill(pid, 0)
    s.close("closed")
    ended(s)
    assert gone(pid) and gone(s.proc.pid)


def test_bash_in_a_terminal(start):
    s = start(["bash", "--norc", "-i"], env={"PS1": "> "})
    s.write("echo $((6*7)) | cat; ls /proc/self/fd >/dev/null && tty\r")
    until(s, "42")
    until(s, "/dev/")
    s.write("exit 5\r")
    assert ended(s) == 5


def test_keys_stay_hidden(start):
    s = start([sys.executable, "-c", "print('key sk-' + 'a1' * 20)"])
    ended(s)
    assert "a1a1" not in shown(s) and terminal.MASK in shown(s)
