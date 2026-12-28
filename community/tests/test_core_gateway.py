"""The second listener: its secret address, the data gateway bridge (DESIGN.md section 9), and who may connect at all."""
import http.client
import json
import os
import pathlib
import socket

import httpx
import pytest

from test_core_support import App, hyperc, linux_only

from hcb_community import peers

KEY = "test-" + "A" * 32
# the gateway's secrets are in the app's memory only: a test asks the process for them
TELL = """
import json, pathlib
from hcb_community import host, shared
pathlib.Path("secrets.json").write_text(json.dumps(shared.gateway_secrets()))
"""


def secrets_of(a: App) -> dict:
    return json.loads((a.folder / "secrets.json").read_text())


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    with hyperc() as h, App(tmp_path_factory.mktemp("gateway"), hyperc=h, code=TELL + "host.main()") as a:
        assert a.word == "HCB_READY", a.said
        a.secrets = secrets_of(a)
        a.gateway = json.loads((a.home / "community" / "ports.json").read_text())["gateway"]
        yield h, a


@pytest.fixture
def signed_in(world):
    h, a = world
    h.datagw_on, h.datagw = True, {"offered": True, "state": "on", "words": "on", "code": None, "paths": []}
    assert a.post("/api/login", {"p34_key": KEY}).status_code == 200
    a.state()
    h.calls.clear()
    return h, a


def raw(a: App, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    """A request sent exactly as written: no client tidies up its path."""
    c = http.client.HTTPConnection("127.0.0.1", a.gateway, timeout=30)
    c.putrequest(method, path, skip_host=bool(headers and "Host" in headers), skip_accept_encoding=True)
    for k, v in {**({"Content-Length": str(len(body))} if body is not None else {}), **(headers or {})}.items():
        c.putheader(k, v)
    c.endheaders(body)
    r = c.getresponse()
    return r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read()


def bridge(a: App, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    return raw(a, method, f"/{a.secrets['path']}/datagw{path}", body, headers)


def asked(h) -> list[str]:
    return [f"{c['method']} {c['path']}" for c in h.calls if "/datagw/v1/" in c["path"]]


def test_who_gets_an_answer(signed_in):
    h, a = signed_in
    ok = "/llm/v1/models"
    assert raw(a, "GET", ok, headers={"Authorization": f"Bearer {a.secrets['token']}"})[0] == 200
    assert raw(a, "GET", ok)[0] == 401
    for path in ("/", "/llm", "/x/llm/v1/models", "/datagw/v1/unlock", f"/{a.secrets['path'][:-1]}/datagw/v1/unlock",
                 f"/{a.secrets['path']}/", f"/{a.secrets['path']}/health", f"/{a.secrets['path']}/llm/v1/models"):
        status, _, body = raw(a, "GET", path, headers={"Authorization": f"Bearer {a.secrets['token']}"})
        assert (status, body) == (404, b""), path
    assert raw(a, "GET", ok, headers={"Host": f"evil.example:{a.gateway}",
                                      "Authorization": f"Bearer {a.secrets['token']}"})[0] == 404
    kept = "".join(p.read_text(errors="replace") for p in (a.home / "community").rglob("*") if p.is_file())
    for secret in a.secrets.values():
        assert secret not in kept + a.said                                 # in no file and in no log


def test_an_error_names_no_address_of_ours(monkeypatch):
    from hcb_community import gateway, shared
    monkeypatch.setitem(gateway._running, "port", 5123)
    secret = shared.gateway_secrets()["path"]
    codex = "unexpected status 503: The provider is busy., url: http://127.0.0.1:5123/llm/v1/responses"
    assert gateway.unnamed(codex) == "unexpected status 503: The provider is busy."
    httpx_says = f"Client error '404 Not Found' for url 'http://127.0.0.1:5123/{secret}/datagw/v1/x' see"
    assert gateway.unnamed(httpx_says) == "Client error '404 Not Found' see"
    assert secret not in gateway.unnamed(f"GET http://127.0.0.1:5123/{secret}/datagw/v1/x failed")
    for other in ("see http://127.0.0.1:8080/page, url: http://127.0.0.1:51234/x", "no address"):
        assert gateway.unnamed(other) == other                             # the member's own addresses stay


def test_the_bridge_adds_the_key_and_passes_the_answer(signed_in):
    h, a = signed_in
    status, headers, body = bridge(a, "GET", "/v1/unlock?url=https%3A%2F%2Fexample.com%2F%3Fa%3D1",
                                   headers={"Authorization": "Bearer somebody-elses", "Cookie": "c=1"})
    assert status == 200 and json.loads(body)["data"]["query"] == "url=https%3A%2F%2Fexample.com%2F%3Fa%3D1"
    sent = [c for c in h.calls if c["path"].endswith("/v1/unlock")][0]
    assert sent["headers"]["authorization"] == f"Bearer {KEY}" and "cookie" not in sent["headers"]
    assert headers["x-p34-cost"] == "0.01" and "set-cookie" not in headers and "x-internal" not in headers
    assert bridge(a, "GET", "/v1/websearch?q=pallets&limit=5")[0] == 200    # (websearch._datagw_search)
    status, _, body = bridge(a, "POST", "/v1/embed", b'{"texts": ["a"]}')
    assert status == 200 and json.loads(body)["data"]["body"] == '{"texts": ["a"]}'
    assert bridge(a, "GET", "/v1/requests/req_nothing")[0] == 404           # the gateway's own "no such request"


@pytest.mark.parametrize("method, path", [
    ("GET", "/v1/audit"), ("GET", "/v1/spend"), ("GET", "/v1/requests"), ("GET", "/v1/requests/"),
    ("GET", "/v1/dataset/../audit"), ("GET", "/v1/dataset/..%2faudit"), ("GET", "/v1/dataset/%2e%2e/audit"),
    ("GET", "/v1/dataset/a%2fb"), ("GET", "/v1/dataset//list"), ("GET", "/v1/dataset/."), ("GET", "/../../v1/account"),
    ("GET", "/v1/unlock/../../../account"), ("GET", "/v1/unlock;x"), ("GET", "//v1/unlock"), ("GET", "/V1/unlock"),
    ("POST", "/v1/unlock"), ("POST", "/v1/dataset/list"), ("DELETE", "/v1/requests/req_1"), ("PUT", "/v1/embed"),
    ("HEAD", "/v1/unlock"), ("GET", "/v1/embed"), ("POST", "/v1/embed/"), ("GET", "/v1/requests/req_1/../../audit"),
    ("GET", "/v1/requests/other"), ("GET", "/v1/websearch/x"), ("POST", "/v1/websearch")])
def test_nothing_else_gets_the_key(signed_in, method, path):
    h, a = signed_in
    assert bridge(a, method, path, b"" if method in ("POST", "PUT") else None)[0] in (400, 404)
    assert not asked(h)


def test_a_request_that_is_too_large_is_refused_here(signed_in):
    h, a = signed_in
    status, _, body = bridge(a, "POST", "/v1/embed", b"x" * (4 * 1024 * 1024 + 1))
    assert status == 413 and "4 MB" in json.loads(body)["error"]["detail"] and not asked(h)


def fresh(a: App):
    """Another look at the hub now: signing in again asks for it."""
    a.post("/api/login", {"p34_key": KEY})
    return a.state()["datagw"], a.http.get("/api/bootstrap").json()["capabilities"]


def test_the_states(signed_in):
    h, a = signed_in
    until_on = fresh(a)
    assert until_on[0]["state"] == "on" and until_on[1]["datagw"] is True
    h.datagw = {"offered": False, "state": "plan", "words": "Your HyperC wallet is empty.", "code": "X", "paths": []}
    said, caps = fresh(a)
    assert said == {"state": "plan", "words": "Your HyperC wallet is empty."} and caps["datagw"] is False
    h.datagw_on = False
    said, caps = fresh(a)
    assert said["state"] == "not_offered" and caps["datagw"] is False and caps["datagw_note"] == said["words"]
    status, _, body = bridge(a, "GET", "/v1/unlock?url=x")
    assert status == 503 and json.loads(body)["error"] == {"code": "SOURCE_UNAVAILABLE", "detail": said["words"]}
    a.post("/api/logout")
    assert a.state()["datagw"]["state"] == "signed_out"
    status, _, body = bridge(a, "GET", "/v1/unlock?url=x")
    assert status == 401 and json.loads(body)["error"]["code"] == "INVALID_KEY"
    assert not asked(h)


# ---------------------------------------------------------------------------------------------------------------------
# other people on the same computer
# ---------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def pair():
    """A connection on 127.0.0.1: (the client's end, the server's end)."""
    with socket.create_server(("127.0.0.1", 0)) as s, socket.create_connection(s.getsockname()) as c:
        conn, _ = s.accept()
        with conn:
            yield c, conn


@linux_only
def test_whose_connection_it_is(pair, tmp_path, monkeypatch):
    c, _ = pair
    client, server = c.getsockname(), c.getpeername()
    assert peers.foreign(client, server) is False
    # the same table with another owner: what the kernel shows for a second user of this computer
    mine = f"{client[1]:04X}"
    rows = pathlib.Path("/proc/net/tcp").read_text().splitlines()
    changed = [r.replace(f" {os.getuid()} ", " 4242 ") if r.split()[1].endswith(":" + mine) else r for r in rows]
    (tmp_path / "tcp").write_text("\n".join(changed))
    monkeypatch.setattr(peers, "NET", str(tmp_path))
    assert peers.foreign(client, server) is True
    # the same through a socket that speaks IPv6 to an IPv4 address
    (tmp_path / "tcp").write_text(rows[0])
    head = "  sl  local_address                         remote_address                        st uid\n"
    six = f"0000000000000000FFFF00000100007F:{mine} 0000000000000000FFFF00000100007F:{server[1]:04X}"
    (tmp_path / "tcp6").write_text(f"{head}   0: {six} 01 0:0 0:0 0 4242 0 99 1\n")
    assert peers.foreign(client, server) is True
    # a table that cannot be read, or does not make sense, locks nobody out
    (tmp_path / "tcp6").unlink()
    (tmp_path / "tcp").write_text("nonsense\n1 2 3\n")
    assert peers.foreign(client, server) is False
    monkeypatch.setattr(peers, "NET", str(tmp_path / "nowhere"))
    assert peers.foreign(client, server) is False


@linux_only
def test_another_user_is_refused_by_the_app_and_the_gateway(tmp_path):
    """The kernel's table is a copy in which every connection to the app belongs to somebody else."""
    code = TELL + """
import threading, time
from hcb_community import peers
real, looks = peers.foreign, []
def foreign(client, server):
    looks.append(client)
    print("looked", len(looks), flush=True)
    return pathlib.Path("other").exists() or real(client, server)
peers.foreign = foreign
host.main()"""
    with App(tmp_path, code=code) as a:
        assert a.word == "HCB_READY"
        before = a.said.count("looked")
        for _ in range(5):
            assert a.http.get("/health").status_code == 200
        assert a.said.count("looked") == before + 1                        # once per connection
        (tmp_path / "other").touch()
        r = httpx.get(f"{a.url}/health", trust_env=False)
        assert r.status_code == 403 and "another user" in r.json()["detail"]
        assert a.http.get("/health").status_code == 200                    # the member's open connection stays theirs
        port = json.loads((a.home / "community" / "ports.json").read_text())["gateway"]
        r = httpx.get(f"http://127.0.0.1:{port}/llm/v1/models", trust_env=False,
                      headers={"Authorization": f"Bearer {secrets_of(a)['token']}"})
        assert r.status_code == 403
        (tmp_path / "other").unlink()
