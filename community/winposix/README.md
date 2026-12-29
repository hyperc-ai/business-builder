# winposix: what Windows lacks for this app

The app is written for Linux and macOS. It opens folders as files, replaces files that are open, reads `/proc`, sends
signals to process groups, runs shell commands in bash and opens a terminal. Native Python on Windows has none of this.
This package adds it to the bundled Python, so the app runs there without a change. On other systems it does nothing.

## How it gets there

`hcb_winposix.pth` in `site-packages` holds one line, `import winposix; winposix.install()`. Python runs it at every start: for
the app, for each helper it starts, for `hcb` and for the scripts robots write.

* **Python 3.12 and no other.** `/` as the separator follows from how `pathlib` and `ntpath` of 3.12 are written. With another
  version the layer says so in one sentence and Python exits with code 3.
* **A relocatable Python, not a venv.** `python.exe` of a venv starts a second Python: the process the app knows would be the
  wrong one for signals, memory and stopping.
* `install()` only replaces names. What is behind them is imported at the first use. On the test machine a start of Python took
  4 to 8 ms longer with it.
* `HCB_WINPOSIX=off` leaves Python as it is, to look for a fault.

The runtime builder (`community/runtime/build.py`) copies the package and the `.pth`, and puts a Git for Windows with bash beside
Python (`git/usr/bin/bash.exe`). Elsewhere, name bash with `HCB_BASH`.

## What there is

| File | What it does |
|---|---|
| `files.py`, `win.py` | text is UTF-8 with `\n`; an open file can be replaced or deleted; `dir_fd`, `fsync` of a folder, `O_NOFOLLOW`; 0600 and 0700 mean the member, the system and administrators; `/tmp`, `/dev/null`, `/c/...`; paths over 260 characters; a short wait when a virus scanner holds a file |
| `procs.py`, `shell.py` | process groups as Job Objects, `killpg`, `getpgid`, `wait4` with the memory the largest process of the group used (not what it reserved), `nice`, exit codes as on Linux, `shell=True` in bash, scripts with a `#!` line, prompts longer than a Windows command line |
| `sigs.py` | SIGTERM, SIGINT, SIGUSR1 and the others between Python processes with the layer. For any other program SIGTERM ends it |
| `procfs.py` | the parts of `/proc` the app reads, and `/proc/net/tcp`: which connection is the member's and which another account's |
| `hooks.py`, `ssl` | the root certificates that come with the app are added to those of Windows, which adds one only when its own programs need it |
| `term.py` | the app's terminal on a Windows pseudo console |
| `modules/` | `fcntl` (locks), `pwd`, `grp`, `resource`; `termios` and `pty` for the app's terminal only |
| `bin/pwsh.exe`, `pwsh.py` | Codex runs each command as `pwsh -Command "..."` and takes the first `pwsh` on PATH. This one gives the command to bash. Codex still says "powershell" in every conversation, so its robots are told that it is bash (`hooks.py`) |
| `bin/hcb`, `bin/hcb.exe` | the robots' command line, for bash and for Windows programs. It takes no module from the folder it is started in |
| `bin/jq` | jq with `\n` at the end of its lines: `jq.exe` itself writes `\r\n` |
| `dsh/` | switches DeepSeek Harness from its PowerShell tool to its bash tool |
| `hooks.py` | puts all this into Python's modules when they are imported, and a few names into five of the app's own modules |

**When the app ends, all it started ends.** The app is in a job that Windows closes with it, also when it is killed or crashes.

## What there is not

The app does not use these, and they are missing on purpose instead of half there: `os.fork`, `preexec_fn`, `os.setsid`, Unix sockets,
named pipes (`mkfifo`), `resource.setrlimit` and `kill -STOP`. There is no jail: robots run with the
member's own rights.

Other differences:

* Windows allows no `:` in a file name. Python code that makes such a file gets an error that says so, instead of a file
  with a hidden part. A bash command that makes one gets another character in its place (U+F03A).
* A session started inside a group ends when the outer group is killed. On Linux it would go on.
* All programs share one `/tmp`: bash asks Windows where it is, and Windows has one place. `$TMPDIR` is the run's own.
* One command of a robot may have about 30,000 characters in Codex, which puts it into a Windows command line. A longer one
  fails with "The filename or extension is too long". The robot can write a file with `apply_patch` instead.
* Programs that Git for Windows does not have are missing in bash. `rg` and `jq` are there: the bundle puts them beside Python.
* Windows starts no program whose working folder has more than about 240 characters.
* A new or changed program file is read by Windows Defender at its first start. The first start after an installation can take
  many times longer than the next one.

## Tests

`tests/test_layer.py` runs everywhere. The others need Windows, the bundled Python with the layer installed, and bash:

```
python.exe -X utf8 -m pytest -q community/winposix/tests
```

They start real processes, consoles and jobs. A few measure time: run them on a machine that is not busy.

Wine shows much of the layer, but not all. Try a change on a real Windows.

## The launchers

The three `.exe` files are one small C program under three names (`native/launcher.c`), because Codex and DSH ask for an `.exe`. The same
compiler gives the same bytes on every system:

```
uv run --no-project --with ziglang==0.17.1 python community/winposix/native/build.py          # build
uv run --no-project --with ziglang==0.17.1 python community/winposix/native/build.py --check   # compare with the files here
```

They are not signed. Whoever makes an installer signs them with the rest.

## A new version of Codex, DSH or Python

* **Codex**: run a command through it on Windows and look at its command line. The layer expects
  `pwsh [-NoProfile] -Command "<a line about UTF-8>\n<command>"`.
* **DSH**: `dsh/bash.yml` names four parts of DSH's own profile. If they get other names, robots have no shell.
* **Python**: add the version to `PYTHON` in `__init__.py` only after all tests passed with it on Windows.
