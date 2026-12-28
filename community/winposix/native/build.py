"""Build ../bin/pwsh.exe, ../bin/hcb.exe and ../dsh/bash.exe from launcher.c, on any system, with the Zig compiler from
PyPI, which has Windows' headers in it:

    uv run --no-project --with ziglang==0.17.1 python community/winposix/native/build.py [--check]

The same compiler gives the same bytes. `--check` builds to a scratch folder and compares with the files that are there."""
import hashlib
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ZIG = "0.17.1"


def build(out: pathlib.Path) -> None:
    import ziglang
    zig = pathlib.Path(ziglang.__file__).parent
    have = subprocess.run([sys.executable, "-m", "ziglang", "version"], capture_output=True, text=True, check=True).stdout
    if have.strip() != ZIG:
        sys.exit(f"build.py: Zig {ZIG} is needed, this one is {have.strip()}: another version makes other bytes")
    with tempfile.TemporaryDirectory() as cache:
        env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=cache, ZIG_LOCAL_CACHE_DIR=cache, SOURCE_DATE_EPOCH="0")
        subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu", "-Os", "-s", "-Wall",
                        "-Wextra", "-Werror", "-fno-ident", "-ffreestanding", "-fno-stack-protector",
                        "-mno-stack-arg-probe", "-nostdlib", "-isystem", str(zig / "lib/libc/include/any-windows-any"),
                        "-Wl,-e,start", "-Wl,--subsystem,console", "launcher.c", "-lkernel32", "-o", str(out)],
                       cwd=HERE, env=env, check=True)


if __name__ == "__main__":
    targets = [HERE.parent / n for n in ("bin/pwsh.exe", "bin/hcb.exe", "dsh/bash.exe")]
    with tempfile.TemporaryDirectory() as d:
        fresh = pathlib.Path(d) / "launcher.exe"
        build(fresh)
        data = fresh.read_bytes()
    if "--check" in sys.argv:
        old = [str(t) for t in targets if not t.is_file() or t.read_bytes() != data]
        print(f"not what launcher.c gives: {', '.join(old)}. Run build.py" if old else "the programs are what launcher.c gives")
        sys.exit(1 if old else 0)
    for t in targets:
        t.write_bytes(data)
    print(len(data), "bytes, sha256", hashlib.sha256(data).hexdigest())
