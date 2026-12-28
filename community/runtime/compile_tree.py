"""Write the byte code of a tree of Python files. Run by the Python that will read it, with the root as argument.

    python -I -S -B compile_tree.py ROOT < list of files, one per line: `u path` or `c path`

`u`: the byte code is used without looking at the source, so a bundle in a read-only folder starts fast whatever date its
files carry. `c`: it is used only while the source is still the same; for files the app copies into a business, where a
robot may edit them. The recorded file name is the path below the root: Python puts the true one in on import."""
import importlib.util
import importlib._bootstrap_external as external
import os
import sys
import warnings

warnings.simplefilter("ignore")              # other people's invalid escapes: the source is what it is


def main(root):
    failed = []
    for line in sys.stdin.read().splitlines():
        mode, path = line[0], line[2:]
        full = os.path.join(root, *path.split("/"))
        with open(full, "rb") as f:
            source = f.read()
        try:
            code = compile(source, path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as e:
            failed.append(f"{path}: {e}")
            continue
        data = external._code_to_hash_pyc(code, importlib.util.source_hash(source), mode == "c")
        to = importlib.util.cache_from_source(full)
        os.makedirs(os.path.dirname(to), exist_ok=True)
        with open(to, "wb") as f:
            f.write(data)
    for line in failed:
        print(line)


if __name__ == "__main__":
    main(sys.argv[1])
