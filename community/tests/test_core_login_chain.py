"""A sign-in of more than one step on the member's own computer: saved on Passwords & Keys, followed by the app for a robot
(`hcb login run`) in this edition's own browser. The app, the jail (where there is one), the robot's process and the browser are the
real ones. The websites, the mailbox and the model are stand-ins; the websites are the ones of the hosted app's own tests."""
import contextlib
import json
import pathlib
import sys
import textwrap
import time
from urllib.parse import parse_qs

import pytest

from conftest import ROOT
from test_core_support import App, fake_codex, hyperc, linux_only, start_business, until

sys.path.append(str(ROOT / "tests"))
FakeImap = pytest.importorskip("fakes.fake_imap").FakeImap
_site = pytest.importorskip("fakes.fake_oauth_site")
CLIENT_ID, Site = _site.CLIENT_ID, _site.Site

pytestmark = linux_only

USER, SHOP_PW, IDP_PW = "alice@users.example", "Shop-Pa55word-31", "Idp-Pa55word-42"
BOX, BOX_PW = "codes@example.com", "abcd efgh ijkl mnop"
SEED = "JBSWY3DPEHPK3PXP"

# The app of this edition, started as always. What the stand-ins need is put in place after its seams: which page is Google's, the
# websites' names (the app's fresh browser opens public pages only), the mail server's public address and the connection to it.
STARTED = textwrap.dedent('''
    import imaplib
    from hcb_community import host, seams
    real = seams.apply
    def apply():
        real()
        from bizbuilder import browser, browser_engines, mailbox, vault, websearch
        vault.SSO_HOSTS["google"] = {{"idp.localhost": r"^/signin"}}
        browser_engines.GATE_HOSTS = (*browser_engines.GATE_HOSTS, "idp.localhost")
        browser.CONSENT_URLS = (*browser.CONSENT_URLS, r"^idp\\.localhost/consent")
        browser.LAUNCH_ARGS = [*browser.LAUNCH_ARGS, "--host-resolver-rules=MAP *.localhost 127.0.0.1"]
        refusal = browser.net_refusal
        browser.net_refusal = lambda url: "" if browser.host_of(url).endswith(".localhost") else refusal(url)
        websearch._addresses = lambda host: ["93.184.216.34"]
        mailbox._open = lambda host, ip, port, security, timeout: imaplib.IMAP4("127.0.0.1", {imap}, timeout=timeout)
    seams.apply = apply
    host.main()
''')
# a robot that runs the command lines the test writes into its folder, one after the other
ROBOT = '''
n=1; mkdir -p steps
while [ ! -e steps/end ]; do
  if [ -e steps/$n.sh ]; then bash steps/$n.sh > steps/$n.txt 2>&1; echo $? > steps/$n.tmp; mv steps/$n.tmp steps/$n.code; n=$((n+1))
  else sleep 0.05; fi
done
rm -rf steps
'''


class Desk:
    """A business in the started app: the member's page and the robot's command line."""

    def __init__(self, app: App, folder: pathlib.Path):
        self.app, self.folder, self.n = app, folder, 0
        app.http.headers.update({"X-HCB-Client": "app", "X-HCB-Active": "1", "X-HCB-Idle": "0"})      # (the member is at the page)
        self.bid = next(b["id"] for b in app.http.get("/api/businesses").json() if b["folder"] == str(folder))

    def save(self, name: str, kind: str, **values) -> None:
        r = self.app.post("/api/vault", {"name": name, "kind": kind, "scope": [self.bid], **values})
        assert r.status_code == 200, r.text

    def steps(self, name: str, url: str, *steps: dict) -> None:
        self.save(name, "signin", url=url, spec={"steps": list(steps)})

    def robot(self, line: str, seconds: float = 60) -> tuple[int, str]:
        steps = self.folder / "steps"
        assert until(steps.is_dir, 60), self.app.said[-2000:]
        self.n += 1
        new = steps / "new"
        new.write_text(line)
        new.rename(steps / f"{self.n}.sh")
        code = steps / f"{self.n}.code"
        assert until(code.exists, seconds), (line, self.app.said[-2000:])
        return int(code.read_text()), (steps / f"{self.n}.txt").read_text()

    def hcb(self, line: str) -> dict:
        code, said = self.robot(f"hcb {line} 2>/dev/null")
        assert code == 0, (line, said, self.robot(f"hcb {line}"))
        return json.loads(said)

    def end(self) -> None:
        self.n = 0
        (self.folder / "steps" / "end").touch()

    def member(self, path: str, body: dict | None = None):
        r = self.app.http.request("GET" if body is None else "POST", f"/api/businesses/{self.bid}/{path}", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def types(self, at: list[float], text: str = "") -> None:
        """The member clicks there in the live view (parts of the page's width and height), and types."""
        self.member("browser/input", {"type": "mouse", "fx": at[0], "fy": at[1]})
        if text:
            self.member("browser/input", {"type": "keys", "text": text})


@contextlib.contextmanager
def _desk(folder: pathlib.Path):
    from hcb_community import browser_setup
    if browser_setup.installed() is None:
        pytest.skip("no browser for the robots: python -m playwright install --only-shell chromium")
    site = Site().start()
    imap = site.imap = FakeImap(user=BOX, password=BOX_PW).start()
    site.shop_users[USER], site.idp_users[USER] = SHOP_PW, IDP_PW
    codex = fake_codex(folder / "codex", ROBOT)
    try:
        with hyperc() as h, App(folder, hyperc=h, code=STARTED.format(imap=imap.port), env={"HCB_CODEX_BIN": str(codex)}) as a:
            d = Desk(a, start_business(a))
            d.site = site
            d.save("shop login", "login", username=USER, secret=SHOP_PW, url=site.shop("/login"))
            d.save("google", "login", username=USER, secret=IDP_PW, url="https://idp.localhost/")
            d.save("shop codes", "totp", secret=SEED, url=site.shop("/"))
            d.save("mail", "mailbox", username=BOX, secret=BOX_PW, spec={"source": "imap", "host": "imap.example.test", "port": 993,
                   "security": "tls", "folder": "INBOX", "authserv_id": site.authserv})
            yield d
    finally:
        imap.stop()
        site.stop()


@pytest.fixture(scope="module")
def desk(tmp_path_factory):
    with _desk(tmp_path_factory.mktemp("chain")) as d:
        yield d


def test_the_app_follows_the_steps(desk):
    site = desk.site
    # “Continue with Google”, then the code that the shop mails
    site.sso_2fa = True
    site.idp_consented.add(CLIENT_ID)
    desk.steps("with google", site.shop("/sso"), {"type": "sso", "provider": "google", "entry": "google"},
               {"type": "email_code", "entry": "mail", "to": USER})
    words = desk.app.http.get("/api/vault").json()
    said = json.dumps(words)
    assert "Google does not let this business's browser sign in" not in json.dumps(words["entries"])      # (nobody tried yet)
    assert "on our server" not in said and "(it runs on a server)" not in said
    shown = desk.hcb("login show 'with google'")
    assert "gate" not in json.dumps(shown["steps"] if "steps" in shown else shown)
    got = desk.hcb("login run 'with google'")
    assert (got["status"], [s["type"] for s in got["steps"]]) == ("ok", ["sso", "email_code"]), got
    assert site.signed_in(USER) and site.idp_logins == [(USER, True)]
    assert "Signed in as" in desk.hcb("browser text")["text"]
    # …and where Google does refuse this browser, its own page says so
    site.idp_reject = True
    desk.hcb(f"browser open {site.shop('/logout')}")
    got = json.loads(desk.robot("hcb login run 'with google' 2>/dev/null")[1])
    assert got["status"] != "ok" and "Google refuses this browser" in json.dumps(got), got
    site.idp_reject = False
    # the password, then an authenticator's digits
    desk.hcb(f"browser open {site.shop('/logout')}")
    site.sso_2fa, site.shop_2fa = False, True
    site.mail_code = lambda to: [site._pending.update({c: to}) for c in _codes()]
    desk.steps("with a code", site.shop("/login"), {"type": "credentials", "entry": "shop login"}, {"type": "totp", "entry": "shop codes"})
    got = desk.hcb("login run 'with a code'")
    assert (got["status"], [s["type"] for s in got["steps"]]) == ("ok", ["credentials", "totp"]), got
    # nothing of it reached the robot or the console
    for f in (desk.folder / "steps").glob("*.txt"):
        assert not [v for v in (SHOP_PW, IDP_PW, BOX_PW, SEED, *(c["code"] for c in site.codes)) if v in f.read_text()], f.read_text()


def _codes() -> list[str]:
    """What the authenticator shows about now."""
    from bizbuilder import totp
    now = time.time()
    return [totp.current(SEED, at=now + 30 * n)["secret"] for n in (-1, 0, 1, 2)]


def test_a_step_the_member_does(desk):
    """“Approve on your phone”: the page is handed to the member, and the business goes on when they give it back."""
    site = desk.site
    site.shop_2fa = False
    desk.hcb(f"browser open {site.shop('/logout')}")
    desk.steps("with my phone", site.shop("/login"), {"type": "credentials", "entry": "shop login"},
               {"type": "member_step", "why": "approve on your phone"})
    got = desk.hcb("login run 'with my phone'")
    assert got["status"] == "member" and "approve on your phone" in json.dumps(got), got
    desk.hcb("blocked --reason need_user --explain 'Approve the sign-in on your phone'")
    desk.end()
    assert until(lambda: not (desk.folder / "steps").exists(), 20)
    desk.member("browser/control", {"who": "human"})
    desk.member("browser/control", {"who": "robot"})
    assert until(lambda: (desk.folder / "steps").exists(), 60), desk.app.said[-2000:]       # (a new run, by itself)
    assert "Signed in as" in desk.hcb("browser text")["text"]


def test_the_members_own_sign_in_becomes_steps(desk):
    """The member signs in once in the live view. The app offers what they did as steps, never what they typed, and tests the steps
    in a fresh browser on this computer."""
    site = desk.site
    desk.hcb(f"browser open {site.shop('/logout')}")
    desk.hcb(f"browser open {site.shop('/login')}")
    at = json.loads(desk.hcb("""browser eval 'JSON.stringify(["#email", "#password", "#submit"].map(s => {
        const r = document.querySelector(s).getBoundingClientRect(); return [(r.x + r.width / 2) / innerWidth, (r.y + r.height / 2) / innerHeight]; }))'""")["value"])
    line = "browser handoff --reason 'sign in to the shop' --vault 'shop login'"
    assert "hcb login run" in desk.robot(f"hcb {line}")[1]           # (once it is told that saved steps do this)
    desk.hcb(line)
    desk.member("browser/control", {"who": "human"})
    n = len(site.logins)
    for where, text in zip(at, (USER, SHOP_PW, "")):
        desk.types(where, text)
    assert until(lambda: site.logins[n:] == [(USER, True)], 15)
    desk.member("browser/control", {"who": "robot"})
    task = until(lambda: next((t for t in desk.member("tasks") if "kind=signin" in str(t["links"])), None), 20)
    assert task and SHOP_PW not in json.dumps(task), desk.app.said[-2000:]
    link = parse_qs(json.dumps(task["links"]).partition("?")[2].partition('"')[0].rstrip("\\"))
    draft = desk.app.http.get(f"/api/signin-drafts/{link['draft'][0]}").raise_for_status().json()
    draft = draft.get("draft", draft)
    assert [(s["type"], s["entry"]) for s in draft["steps"]] == [("credentials", "shop login")], draft
    desk.steps("as I did it", draft["url"], *({k: s[k] for k in ("type", "entry", "fields") if k in s} for s in draft["steps"]))
    test = desk.app.post("/api/vault/as I did it/verify", {"business": desk.bid}).raise_for_status().json()["run"]
    look = lambda: desk.app.http.get(f"/api/signin-runs/{test}").json()                                       # noqa: E731
    done = until(lambda: (r := look()) and r["status"] not in ("running", "queued") and r, 60)
    assert done and done["status"] == "ok" and "fresh browser" in done["words"], done or look()
