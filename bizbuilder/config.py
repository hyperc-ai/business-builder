"""Paths, endpoints and edition detection."""
from __future__ import annotations

import os
import pathlib
import re
import sys

VERSION = "0.1.0"
GPT_SOL_MODEL = "gpt-6.2-sol"
_RETIRED_GPT = re.compile(r"(?:^|/)gpt-6\.1(?=$|[-._:/\[])", re.IGNORECASE)


def retired_gpt_model(model: str) -> bool:
    return bool(_RETIRED_GPT.search(model))

_SRC = pathlib.Path(__file__).resolve().parents[1]
BUILD_STAMPS = (_SRC / "DEPLOYED_INFO", _SRC / "DEPLOYED_SHA", pathlib.Path("/opt/hyperc-business/src/DEPLOYED_INFO"),
                pathlib.Path("/opt/hyperc-business/src/DEPLOYED_SHA"))
LATE_STAMP = pathlib.Path("/opt/hyperc-business/DEPLOYED_SHA")
_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")


def _read_build(stamps: tuple = ()) -> str:
    for p in stamps or BUILD_STAMPS:
        try:
            text = p.read_text(errors="replace")[:4000]
        except OSError:
            continue
        line = next((ln.split("=", 1)[1] for ln in text.splitlines() if ln.strip().startswith("sha=")), text)
        m = _SHA.search(line.strip().lower())
        if m:
            return m.group(0)[:12]
    return "dev"


_BUILD = _read_build()


def app_version() -> str:
    global _BUILD
    env = (os.environ.get("HCB_BUILD_ID") or "").strip()
    if env:
        return env[:40]
    if _BUILD == "dev":
        _BUILD = _read_build((LATE_STAMP,))
    return _BUILD

_HOME = pathlib.Path.home()
_WORKSPACE = pathlib.Path(os.environ.get("HCB_WORKSPACE", "/workspace"))
ON_VM = (_WORKSPACE / ".p34_api_key").exists() or os.environ.get("HCB_EDITION") == "cloud"


def _default_home() -> pathlib.Path:
    if ON_VM:
        return _WORKSPACE / ".business-builder"
    return _HOME / ".hyperc-business"


def _default_workdir() -> pathlib.Path:
    if ON_VM:
        return _WORKSPACE / "markets"
    return _HOME / "hyperc-business" / "markets"


def _refuse_real_home_in_tests() -> None:
    """Under pytest, never the real home: importing this module makes its folders, and tests write businesses into its state.db."""
    if ON_VM or "pytest" not in sys.modules:
        return
    unset = {name: path for name, path in (("HCB_HOME", _default_home()), ("HCB_WORKDIR", _default_workdir()))
             if not os.environ.get(name)}
    if unset:
        raise RuntimeError(
            f"pytest is running without {' and '.join(unset)}: Business Builder would use the real "
            f"{' and '.join(map(str, unset.values()))}.\n"
            "Run `python -m pytest tests/<file>` from the checkout (tests/conftest.py gives each run its own throwaway "
            "folders; a probe test goes in tests/ too), or set HCB_HOME and HCB_WORKDIR to scratch folders first.")


_refuse_real_home_in_tests()
HOME = pathlib.Path(os.environ.get("HCB_HOME", str(_default_home())))
WORKDIR = pathlib.Path(os.environ.get("HCB_WORKDIR", str(_default_workdir())))
DB_PATH = HOME / "state.db"
CODEX_HOME = HOME / "codex"
LOG_DIR = HOME / "logs"
SHOTS_DIR = HOME / "screenshots"
TRASH_DIR = HOME / "trash"
AGENT_TOKEN_FILE = HOME / "agent.token"
VAULT_KEY_FILE = HOME / "vault.key"
INSTALL_ID_FILE = HOME / "install.id"

EDITION = os.environ.get("HCB_EDITION") or ("cloud" if ON_VM else "community")

P34_KEY_FILE = pathlib.Path(os.environ.get("HCB_P34_KEY_FILE", str(_WORKSPACE / ".p34_api_key")))
WORKSPACE_SKILLS = _WORKSPACE / "skills"
CERTIFIED_KEY_FILE = _WORKSPACE / ".p34_certified_identifier_key"
P34_API_URL = os.environ.get("P34_API_URL", "https://api.hyperc.com/v1").rstrip("/")
P34_API_V2_URL = os.environ.get("P34_API_V2_URL", "").rstrip("/")


def v2_url(v1: str | None = None) -> str:
    if P34_API_V2_URL:
        return P34_API_V2_URL
    v1 = (v1 if v1 is not None else P34_API_URL).rstrip("/")
    return v1[:-3] + "/v2" if v1.endswith("/v1") else v1 + "/v2"


P34_API_V3_URL = os.environ.get("P34_API_V3_URL", "").rstrip("/")


def v3_url(v1: str | None = None) -> str:
    if P34_API_V3_URL:
        return P34_API_V3_URL
    return (v1 if v1 is not None else P34_API_URL).rstrip("/") + "/v3"
HUB_URL = os.environ.get("HCB_HUB_URL", "https://api.hyperc.com/hub").rstrip("/")
HUB_PUBLIC_URL = (os.environ.get("HCB_HUB_PUBLIC_URL") or (HUB_URL if HUB_URL.startswith("https://") else "")
                  ).rstrip("/")
DATAGW_URL = os.environ.get("P34_WS_DATAGW_URL", "http://10.11.0.5:8130" if ON_VM else "").rstrip("/")
DEEPSEEK_URL = os.environ.get("HCB_DEEPSEEK_URL", "https://api.deepseek.com").rstrip("/")
T5MARKET_URL = os.environ.get("HCB_T5MARKET_URL", "https://t5market.com").rstrip("/")
REGISTER_URL = "https://api.hyperc.com/app/register"
CONSOLE_URL = os.environ.get("HCB_CONSOLE_URL", REGISTER_URL.rsplit("/", 1)[0]).rstrip("/")


def hub_signin(url: str | None) -> str | None:
    from urllib.parse import quote, urlsplit
    if not url or not CONSOLE_URL or not HUB_PUBLIC_URL:
        return url
    try:
        u, hub, con = urlsplit(url), urlsplit(HUB_PUBLIC_URL), urlsplit(CONSOLE_URL)
    except ValueError:
        return url
    origin = {(p.scheme.lower(), p.netloc.lower()) for p in (u, hub, con)}
    if len(origin) != 1 or hub.path.rstrip("/") != "/hub" or not u.path.startswith("/hub/") or u.fragment:
        return url
    return f"{CONSOLE_URL}/enter/hub?next=" + quote(u.path + (f"?{u.query}" if u.query else ""), safe="/")


PUBLIC_BASE_URL = os.environ.get("HCB_PUBLIC_BASE_URL", "https://api.hyperc.com").rstrip("/")

BIND = os.environ.get("HCB_BIND", "127.0.0.1")
PORT = int(os.environ.get("HCB_PORT", "8800"))
GATEWAY_STATE = pathlib.Path(os.environ.get("HCB_GATEWAY_STATE", "/var/lib/hyperc-gateway/state.json"))

USER_AGENT = f"hyperc-business-builder/{VERSION}"

UGS_ROOT = pathlib.Path(os.environ.get("HCB_UGS_ROOT") or (str(_WORKSPACE / "ugs") if ON_VM else str(WORKDIR / "ugs")))
UGS_URL = (os.environ.get("P34_WS_UGS_URL") or os.environ.get("HCB_UGS_URL")
           or ("http://10.11.0.4:8139" if ON_VM else f"{PUBLIC_BASE_URL}/ugs")).rstrip("/")
UGS_GATEWAY_PEERS = tuple(p.strip() for p in os.environ.get("HCB_UGS_GATEWAY_PEERS", "10.11.0.4").split(",")
                          if p.strip())

CODEX_BIN = os.environ.get("HCB_CODEX_BIN", "codex")

DEFAULT_SETTINGS = {
    "llm_provider": "hub",
    "exec_model": "deepseek-flash",
    "flash_model": "deepseek-flash",
    "exec_effort": "high",
    "routine_model": "",
    "routine_model_runs": "refresh",
    "max_concurrent_runs": 2,
    "stall_minutes": 15,
    "run_token_soft_limit": 20_000_000,
    "compact_tokens": 300_000,
    "memory_every_runs": 8,
    "status_refresh_hours": 24,
    "refresh_robot_days": 7,
    "no_data_hold_after": 3,
    "daily_agent_budget_usd": 0,
    "budget_poll_minutes": 10,
    "p34_model": "default",
    "p34_api": "auto",
    "fit_poll_seconds": 20,
    "p34_side_attempts_before_escalation": 3,
    "telemetry": True,
    "improvements_send": True,
    "improvements_daily": 5,
    "hub_commands": True,
    "search_provider": "auto",
    "search_model": "deepseek-flash",
    "holds_scope": "market",
    "regulated_markets_authorized": False,
    "browser_backend": "auto",
    "cloud_browser_proxy": "auto",
    "cloud_browser_country": "us",
    "cloud_browser_captchas": False,
    "cloud_browser_session_minutes": 60,
    "browser_link": True,
    "browser_link_first": True,
    "browser_link_offline": "paid",
    "browser_link_offer": True,
    "applicability_timing_recheck": True,
}

for _d in (HOME, WORKDIR, CODEX_HOME, LOG_DIR, SHOTS_DIR, TRASH_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def read_secret_file(path: pathlib.Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""
