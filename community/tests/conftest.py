"""Every test runs on folders of its own, never on the member's: set before the first import of `bizbuilder`."""
import atexit
import os
import pathlib
import shutil
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
COMMUNITY, ROOT = HERE.parent, HERE.parents[1]
for p in (ROOT, COMMUNITY, HERE):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="hcb-community-tests-"))
atexit.register(shutil.rmtree, SCRATCH, ignore_errors=True)
_real_home = pathlib.Path.home()
for name in [k for k in os.environ if k.startswith(("HCB_", "P34_", "ANTHROPIC_", "OPENAI_", "CODEX_", "DEEPSEEK_"))]:
    if name not in ("HCB_CODEX_BIN",):
        del os.environ[name]
for name in ("user", "home", "work"):
    (SCRATCH / name).mkdir()
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_real_home / ".cache" / "ms-playwright"))
os.environ.update(HOME=str(SCRATCH / "user"), HCB_HOME=str(SCRATCH / "home"), HCB_WORKDIR=str(SCRATCH / "work"),
                  HCB_WORKSPACE=str(SCRATCH / "no-workspace"), HCB_EDITION="community",
                  # nothing of HyperC's is reached by accident
                  P34_API_URL="http://127.0.0.1:9/v1", HCB_HUB_URL="http://127.0.0.1:9/hub",
                  HCB_CONNECT_URL="http://127.0.0.1:9/app/connect", HCB_DEEPSEEK_URL="http://127.0.0.1:9",
                  HCB_T5MARKET_URL="http://127.0.0.1:9", PYTHONDONTWRITEBYTECODE="1")
