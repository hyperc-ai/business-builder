"""A bare `pytest` at the root of the hosted repository means the hosted tests. This edition's own run when they are named
(`pytest community/tests`) or from inside this folder: their conftest.py gives the whole process another home."""
import pathlib

HERE = pathlib.Path(__file__).resolve().parent


def pytest_ignore_collect(collection_path, config):
    run = config.invocation_params
    named = (run.dir / str(a).partition("::")[0] for a in ("", *run.args))
    return None if any(p.resolve().is_relative_to(HERE) for p in named) else True
