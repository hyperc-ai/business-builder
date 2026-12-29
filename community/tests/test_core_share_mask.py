"""What is taken out of a text before the member's data may leave this computer (hcb_community/share_mask.py). Every secret here
is made up. Those that look like a real provider's key are put together from pieces, so that no search for keys stops at this file."""
import ast
import base64
import html
import json
import shlex
import time

import pytest
from hcb_community import share_mask
from hcb_community.share_mask import CannotMask, Masker

P = "hunter" + "22"                                    # a short password
Q = "correct-Horse7battery"                            # a longer one
R = "Zk3vQ9x" + "TbL2mWp8RsYd4Hc"                      # what a service hands out: 22 letters and digits
HEXED = "9f86d081884c7d65" + "9a2feaa0c55ad015"
B64 = base64.b64encode(bytes(range(7, 55))).decode()
PEM = "-----BEGIN {} KEY-----\n" + "\n".join([B64] * 5) + "\n-----END {} KEY-----"


@pytest.fixture
def m():
    return Masker()


def finds(app=None):
    from bizbuilder import secretscan
    return lambda t: secretscan.find(t, values=[])


# (what stands in the text, what must not be left of it)
IN_TEXT = [
    (f"password: {P}", P), (f"Password = {P}", P), (f"the password is {P} for now", P), (f"PASSWORD={P}", P), (f"password {P}", P),
    (f"password:{P}", P), (f"Passwort: {P}", P), (f"Das Passwort ist {P}.", P), ("pwd=ab,c;d9", "ab,c"), (f"password:\n  {P}", P),
    ("password: horse", "horse"), ("PIN: 4821", "4821"), ("passphrase: correct horse battery staple", "battery"),
    ("seed phrase: apple river stone cloud", "river"), ("recovery code: 1a2b-3c4d", "3c4d"), ("My password (work): x", None),
    (f"MY_SITE_TOKEN='{R[:16]}'", R[:16]), (f"MY_SITE_TOKEN={R[:16]}", R[:16]), ("DB_PASS=letmein", "letmein"), ("export SHOP_SECRET=abcdefgh", "abcdefgh"),
    ("SHOP_TOKEN=abcdefgh", "abcdefgh"), (f"$env:SHOP_TOKEN = '{P}'", P), (f"set SHOP_PASSWORD={P}", P), (f"shopPassword={P}", P),
    (f"apiKey: {R}", R), (f"my api key: {R}", R), (f"api-key {R}", R), (f"client_secret={R}", R), (f"auth_token = {R}", R),
    ("login: jane.doe", "jane.doe"), ("username: jane", "jane"), ("user=jane_d password=x7", "jane_d"),
    (f'{{"password": "{P}"}}', P), (f'{{"password":"{P}","n":1}}', P), (json.dumps({"a": json.dumps({"password": P})}), P),
    (json.dumps(json.dumps(json.dumps({"api_key": R[:12]}))), R[:12]), (f"{{'token': '{R[:12]}'}}", R[:12]), (f"{{token: `{R[:12]}`}}", R[:12]),
    (f'"password" : null, "secret" : "{P}"', P), (f"<password>{P}</password>", P), (f'<ns:apiKey a="b">{R[:12]}</ns:apiKey>', R[:12]),
    (f'<input type="password" name="password" value="{P}">', P), (f"machine x.example login jane password {Q}", Q), ("machine x.example login jane password abc", "jane"),
    (f"curl -u jane:{P} https://x.example/a", P), (f"curl --user 'jane:{P}' x", P), (f"curl -b 'sid={P}' x", P), (f"curl -H 'X-Api-Key: {P}' x", P),
    (f"curl -H \"X-Shop-Access-Token: {P}\" x", P), (f"mysql -ujane -p{P} shop", P), (f"sshpass -p '{P}' ssh x", P), (f"tool --token {R[:12]} go", R[:12]),
    (f"tool --password {P}", P), (f"tool --password={P}", P), (f"tool --api-key \"{R[:12]}\"", R[:12]), (f"redis-cli -a {P} ping", P),
    (f"Authorization: Bearer {R}", R), (f"authorization: bearer {R[:10]}", R[:10]), ("Authorization: Basic amFuZTpodW50ZXIyMg==", "amFuZTpodW50ZXIyMg"),
    (f"'Authorization': 'Token {R}'", R), (f"Authorization: {P}", P), ("Authorization: ApiKey abcdefghijkl", "abcdefghijkl"), (f"Bearer {R}", R),
    (f"Cookie: a=1; sid={P}; theme=dark", P), (f"Cookie: theme=dark; other={P}", P), (f"Set-Cookie: x={P}; Path=/; HttpOnly", P),
    (f"{{\"Cookie\": \"first=one1; second={P}\"}}", P), (f"-H 'cookie: first=one1; second={P}'", P),
    (f"https://jane:{P}@x.example/a", P), (f"https://jane:{P}@x.example/a", "jane"), (f"https://{R[:12]}@x.example/a", R[:12]),
    (f"postgres://jane:{P}@10.0.0.4:5432/shop", P), ("postgres://jane:pa/ss9word@db/shop", "ss9word"), ("redis://:pa#ss9@db:6379", "ss9"),
    (f"mongodb+srv://jane:{P}@c.example/?retry=1", P), ("https://x.com/f?sig=abcd1234efgh5678abcd", "abcd1234efgh5678abcd"),
    ("https://x.example/s?q=jane+doe&page=2", "jane"), (f"see x.example/cb?token={P}&a=1", P), ("https://x.example/a#access=abcd", "abcd"),
    ("https://x.example/a?x=1&amp;code=ab12cd", "ab12cd"), (f"https://hooks.chat.example/services/T0/B0/{R}", R), (f"https://chat.example/api/webhooks/12/{P}", P),
    (f"https://x.example/reset/{R}/go", R), (f"https:\\/\\/x.example\\/a?token={P}", P), ("https://x.example/redirect?to=https%3A%2F%2Fjane%3Apw%40y.example", "jane"),
    ("sk-" + "proj-" + R, R), ("sk" + "_live_" + R, R), ("AKIA" + "ABCDEFGHIJKLMNOP", "ABCDEFGHIJKLMNOP"), ("ghp" + "_" + R * 2, R), ("xoxb" + "-12-" + R, R),
    ("AIza" + R + R[:13], R), ("123456789:" + "AAE" + R + R[:10], R), ("SG." + R + "." + R, R), ("test-" + R + R[:10], R), ("glpat" + "-" + R, R),
    ("eyJhbGciOi" + "JIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0." + R, R), ("the key " + R + " works", R), (HEXED, HEXED), (B64, B64),
    ("aws " + "wJalrXUtnFEMI/K7MDENG/bPx" + "RfiCYEXAMPLEKEY", "K7MDENG"), ("3f2504e0-4f89-41d3-9a0c-0305e82c3301", "4f89"),
    (PEM.format("RSA PRIVATE", "RSA PRIVATE"), B64), (PEM.format("OPENSSH PRIVATE", "OPENSSH PRIVATE"), B64), (PEM.format("PRIVATE", "PRIVATE")[:200], B64[:40]),
    (json.dumps({"k": PEM.format("EC PRIVATE", "EC PRIVATE")}), B64), (f"    {PEM.format('PRIVATE', 'PRIVATE')}".replace("\n", "\n    "), B64),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlQOYBF" + R + "\n-----END PGP PRIVATE KEY BLOCK-----", R),
    ("PuTTY-User-Key-File-2: ssh-rsa\nPrivate-Lines: 1\nAAAB\nPrivate-MAC: 11", "AAAB"),
    ("write to jane.doe+a@mail.example.com", "jane"), ("jane%40mail.example.com", "jane"), ("scp a jane@shop-server:/srv", "jane"), ("<jane@mail.example>", "jane"),
    ("call +1 415 555 0100", "555"), ("call +49 (0)151 2345678", "2345678"), ("0049 151 2345678", "2345678"), ("(415) 555-0100", "0100"), ("415-555-0100", "0100"),
    ("phone: 0151 2345678", "2345678"), ("tel:01512345678", "2345678"), ('{"mobile_number": "0151/2345678"}', "2345678"), ("WhatsApp 0151 2345678", "2345678"),
    ("4111 1111 1111 1111", "1111"), ("card 5500005555555559 ok", "5555"), ("DE89 3704 0044 0532 0130 00", "3704"), ("GB29NWBK60161331926819", "NWBK"), ("123-45-6789", "6789"),
    ("from 8.8.4.4 to", "8.8.4.4"), ("2a00:1450:4001:81b::200e", "4001"), ("aa:bb:cc:dd:ee:ff", "cc:dd"),
    ("/home/someone/x.py", "someone"), ("/Users/someone/x.py", "someone"), ("C:\\Users\\Jane Doe\\x.py", "Jane"), ("C:\\\\Users\\\\Jane Doe\\\\x.py", "Doe"), ("c:/users/jane/x.py", "jane"),
    ("/c/Users/jane/x", "jane"), ("/mnt/c/Users/jane/x", "jane"), ("file:///C:/Users/someone/x", "someone"), ("file:///home/someone/x", "someone"), ("\\\\JANES-PC\\share\\x", "JANES"),
    ("%2Fhome%2Fjane%2Fx", "jane"), ("/media/jane/USB", "jane"), ("/run/user/1000/x", "1000"), ("-home-jane-shop/x.jsonl", "jane"), ("cd /home/someone", "someone"),
    # the name of it further away, or in another place
    (f"I will use the password for the shop, which is {P}, now", P), (f"log in with jane / {P}", P), (f"credentials are jane and {P}", P), (f"set password to {P}", P),
    (f"password%3D{P}", P), (f"password&#58; {P}", P), (f"password：{P}", P), (f"password → {P}", P), (f"| password | {P} |", P), (f"**Password:** {P}", P),
    (f"`password`: `{P}`", P), (f"Password - {P}", P), (f"Password (shop): {P}", P), (f"new password will be {P}", P), (f"the password of '{P}'", P),
    (f'"name": "Authorization", "value": "{P}"', P), (f'{{"key":"password","value":"{P}"}}', P), (f"- name: SHOP_PASSWORD\n  value: {P}", P), (f"fill('#password', '{P}')", P),
    (f'page.fill("input[name=password]", "{P}")', P), (f"send_keys('{P}')", P), (f'echo "{P}" | sudo -S ls', P), (f"api_key=os.getenv('K') or '{P}'", P),
    ("Your login code 482913", "482913"), ("the code is 482913", "482913"), ("OTP 482913", "482913"), (f"Server=h;User Id=jane;Password={P};", P),
    (f'"auth": {{"user": "jane", "pass": "{P}"}}', P), (f"document.cookie = 'sid={P}'", P), ("http://user:p@ss:w0rd@h/x", "w0rd"),
    ("jane [at] mail.example.com", "jane"), ("jane(at)mail(dot)example", "jane"), ("ls ~jane/x", "jane"), ("file://JANES-PC/share", "JANES"), ('"C:\\Users\\Jane Doe"', "Doe"),
    ("C:\\Users\\jane", "jane"), (json.dumps(json.dumps("C:\\Users\\Jane Doe\\x")), "Jane"), ("D:\\Documents and Settings\\jane\\x", "jane"),
]


@pytest.mark.parametrize("text, gone", [x for x in IN_TEXT if x[1]], ids=range(len([x for x in IN_TEXT if x[1]])))
def test_a_secret_in_a_text_is_taken_out(text, gone):
    for before, after in (("", ""), ("Then I ran: ", "\nand it worked.\n"), ("(", ")")):
        whole = before + text + after
        got = Masker().text(whole)                     # by our own rules alone, without the app's check
        assert gone not in got, got
        assert Masker().text(got) == got               # and it stays as it is when it is masked again


STAYS = [
    "The menu has 240 rows. Prices are 19.99 to 1,250.00, profit 3.5 %.", "token: ERC-721", "max_tokens=4096", "page 2 of 14", "2026-12-01T10:20:30Z",
    "I read collectors/build_tables.py and wrote data/menus.parquet.", "127.0.0.1:8080 and 192.168.1.4", "version 2026.1228.1", "https://x.example/category/lenses",
    "used-lenses-canon-50mm-f1-8-with-case-and-hood", "session_length: 30", "user_count = 12", "The password is required.", "sort_key: price", "key: lens-50",
    "The robot needs a credential: the member's button opens the page.", "A secret is never sent.", "hcb ask --kind login|api_key", "the exit code is 1", "session | logs",
    "Collected 1200 lots at 14:05:33; 17 failed.", "test-batch-2024", "sku 1234567 at 12.50", "std::vector", "price_per_unit * quantity",
]


@pytest.mark.parametrize("text", STAYS)
def test_an_ordinary_text_stays_as_it_is(text):
    assert Masker(find=finds()).text(text) == text


CODE = f'''"""Reads the shop."""
import os
import requests

API_KEY = "{R[:12]}"
DB_PASSWORD: str = "letmein"
TOKEN = ("abcdef"
         "ghijkl")
user, password = "jane", "open sesame"
PIN = 482199
KEY = os.environ["SHOP_API_KEY"]
BASE = os.environ.get("SHOP_TOKEN", "fallbackvalue")
os.environ["OTHER_SECRET"] = "sunflower"
# old password: {P}
HEADERS = {{"X-Access": "1", "Authorization": f"Bearer {{KEY}}", "Cookie": "sid=moonlight; t=1"}}
COOKIES = {{"sid": "moonlight"}}
session = requests.Session()
session.auth = ("jane", "bluebird")
max_tokens = 4096


def get(url, token="marigold", page=1):
    r = session.get(url, headers=HEADERS, params={{"page": page, "api_key": API_KEY, "secret": "daffodil"}}, timeout=30)
    client.login("jane", "buttercup")
    if token == "periwinkle":
        connect(host="db", user="jane", passwd="snowdrop" + "tulip")
    password = getpass.getpass()
    return r.json()["items"]
'''


def test_in_python_the_secrets_go_and_the_program_stays(m):
    got = m.file(CODE, "python")
    for gone in (R[:12], "letmein", "abcdef", "ghijkl", "open sesame", "482199", "fallbackvalue", "sunflower", P, "moonlight", "bluebird", "marigold", "daffodil",
                 "buttercup", "periwinkle", "snowdrop", "tulip", "jane"):
        assert gone not in got, (gone, got)
    ast.parse(got)
    for kept in ('os.environ["SHOP_API_KEY"]', "session = requests.Session()", "max_tokens = 4096", "getpass.getpass()", 'r.json()["items"]', '"page": page',
                 '"""Reads the shop."""', "timeout=30", "headers=HEADERS"):
        assert kept in got, (kept, got)


def test_data_written_into_a_program_is_left_out(m):
    rows = ",\n    ".join(f'("Lens {i}", {i}.5, "seller{i}")' for i in range(60))
    src = f'ROWS = [\n    {rows},\n]\nDOC = """{"a,b,c" + chr(10)}{chr(10).join(f"x{i},{i},2" for i in range(80))}"""\nTYPES = ["a", "b"]\n\ndef f():\n    return ROWS\n'
    got = m.file(src, "python")
    assert "Lens" not in got and "x41,41" not in got and "values left out" in got and "characters left out" in got
    assert 'TYPES = ["a", "b"]' in got and "return ROWS" in got
    ast.parse(got)


@pytest.mark.parametrize("name, source", [
    ("python", "def broken(:\n"), ("python", "x = 1\x00"), ("javascript", "x" * 2001), ("shell", "cat > a.csv <<E\n" + "a,b,1\n" * 50 + "E\n"),
    ("sql", "INSERT INTO t VALUES\n" + "(1, 'Jane', 2),\n" * 50), ("javascript", "const a = [\n" + "  {name: 'Jane'},\n" * 50 + "];\n"), ("python", "x = " + "1 + " * 900 + "1")])
def test_a_program_that_cannot_be_read_well_is_left_out(m, name, source):
    assert m.file(source, name) is None


def test_other_programs(m):
    js = m.file(f"const apiKey = '{R[:12]}';\nconst token = process.env.SHOP_TOKEN;\nfetch(url, {{headers: {{Authorization: `Bearer ${{token}}`}}}});\n", "javascript")
    assert R[:12] not in js and "process.env.SHOP_TOKEN" in js and "fetch(url" in js
    sh = m.file(f"#!/bin/sh\nexport SHOP_PASSWORD={P}\ncurl -u jane:{P} \"$URL\"\npython3 collectors/a.py\n", "shell")
    assert P not in sh and "jane" not in sh and "python3 collectors/a.py" in sh and '"$URL"' in sh
    sql = m.file(f"CREATE USER shop IDENTIFIED BY '{P}';\nSELECT price FROM lots WHERE id > 5;\n", "sql")
    assert P not in sql and "SELECT price FROM lots WHERE id > 5;" in sql


OWN = "Blau kraut/42%"


@pytest.mark.parametrize("way", [OWN, "Blau%20kraut%2F42%25", "Blau+kraut%2F42%25", base64.b64encode(OWN.encode()).decode(), OWN.encode().hex(), f"xx{OWN}xx"])
def test_a_secret_of_the_vault_goes_in_every_way_it_is_written(way):
    got = Masker([OWN]).text(f"I typed {way} there")
    assert way not in got and got.startswith("I typed ")


TYPED = ["Tr0ub$dor&3/x", "it's Sunny! 77", 'a"b`c$d!e', "gr\u00fcn's $1"]


@pytest.mark.parametrize("own", TYPED)
def test_a_secret_of_the_vault_goes_as_a_command_or_a_page_writes_it(own):
    def before(chars):
        return "".join(("\\" if c in chars else "") + c for c in own)
    page = html.escape(own)
    ways = {shlex.quote(own), "'" + own.replace("'", "'\\''") + "'", "'" + own.replace("'", "''") + "'", before("\\\"$`"), before("\\\"$`!"),
            "".join(c if c.isalnum() or c in "@%+=:,./-_" else "\\" + c for c in own), html.escape(own, quote=False), page,
            page.replace("&#x27;", "&#39;"), page.replace("&#x27;", "&apos;"), page.replace("&#x27;", "&#39;").replace("&quot;", "&#34;"),
            before("\\'"), own.replace('"', '""'), before(" '\"$`&!"), "".join(("^" if c in '&"^' else "") + c for c in own), html.escape(json.dumps(own)[1:-1])}
    ways |= {json.dumps(w)[1:-1] for w in ways}
    ways.add(json.dumps(own).replace("&", "\\u0026")[1:-1])                             # (as Go writes JSON)
    for way in ways:
        got = Masker([own]).text(f"python3 open.py {way} --go")
        assert got.replace("'", "") == "python3 open.py <secret> --go", (way, got)


def test_the_members_own_secrets_names_and_folders():
    key = "line one of it\nsecond line of it\nthird line of it"
    m = Masker(["tulip", 'say "hi" \\ now', key, "4711", "zebra9"], {"/srv/work": "<businesses>", "/srv/work/lenses": "<business>", "D:\\Data\\App": "<app>"},
               ["jdoe77", "Jane Doe", "ada", "user"])
    assert m.text("tulip, tulips and 14711 and 4711") == "<secret>, tulips and 14711 and <secret>"       # an ordinary word only as a word
    assert "zebra9" not in m.text("AzebraZ zebra9x")
    assert "hi" not in m.text(json.dumps({"a": 'say "hi" \\ now'}))
    assert "second line" not in m.text("it printed:\n    second line of it\nend")
    assert m.text("cat /srv/work/lenses/a.py /srv/work/b /srv/workshop/c") == "cat <business>/a.py <businesses>/b /srv/workshop/c"
    assert m.text("D:\\Data\\App\\x d:/data/app/x D:\\\\Data\\\\App\\\\x /d/Data/App/x file:///D:/Data/App/x D%3A%5CData%5CApp%5Cx").lower().count("data") == 0
    assert m.text("JDoe77 and jane doe, Ada and user") == "<name> and <name>, Ada and user"
    assert m.counts["secret"] >= 5 and m.counts["path"] >= 8


def test_the_first_part_of_a_secret_at_the_place_where_the_app_cut_the_text():
    m = Masker([Q])
    assert Q[:12] not in m.text("it says " + Q[:12] + "\n… [400 more characters]")
    assert Q[:9] not in m.text("it says " + Q[:9])


def test_the_name_of_a_field_says_what_its_text_is():
    got = Masker().obj({"password": "horse", "note": "fine", "n": 3, "rows": [{"apiKey": R[:12], "text": f"token={P}"}], "ok": True, "x": None})
    assert got == {"password": "<secret>", "note": "fine", "n": 3, "rows": [{"apiKey": "<secret>", "text": "token=<secret>"}], "ok": True, "x": None}


def test_the_apps_own_check_is_asked_and_its_failure_is_ours():
    word = "krambambuli"
    assert Masker(find=lambda t: [{"kind": "x", "start": t.index(word), "end": t.index(word) + len(word)}] if word in t else []).text(f"a {word} b") == "a <secret> b"

    def broken(_t):
        raise ValueError("no")
    with pytest.raises(ValueError):
        Masker(find=broken).text("a text")
    with pytest.raises(CannotMask):                    # one that never ends
        Masker(find=lambda t: [{"kind": "x", "start": 0, "end": 0}]).text("a text")


def test_long_and_hostile_texts_take_no_time(m):
    for s in ("password" * 9000, "a" * 90_000, "token='" * 9000, "https://" + "a:b/" * 20_000, "{[(" * 20_000, '\\"' * 40_000, "1 " * 50_000, "-" * 90_000, "/home/" * 15_000,
              "auth=(" * 9000, "%2F" * 30_000, "a.b@c." * 15_000, "0:" * 40_000, "-----BEGIN KEY-----" * 4000, "Ab1" * 30_000, "A1 " * 30_000):
        t = time.monotonic()
        m.text(s[:90_000])
        assert time.monotonic() - t < 8, s[:12]


# ---- with the app's own data ------------------------------------------------------------------------------------------

@pytest.fixture
def app(monkeypatch):
    from bizbuilder import config, db, vault
    db.init()
    db.x("DELETE FROM vault")
    vault.put("shop", kind="login", username="jane.shopper", secret=OWN, notes="Backup: lavender-moon\nold")
    yield vault
    db.x("DELETE FROM vault")
    vault._known.update(at=0.0, values=[])
    assert config.VAULT_KEY_FILE.exists()


def test_the_vault_is_read(app):
    m = share_mask.from_app()
    got = m.text(f"Signed in as jane.shopper with {OWN}, backup: lavender-moon")
    assert "jane.shopper" not in got and "kraut" not in got and "lavender" not in got
    from hcb_community import shared
    assert shared.gateway_secrets()["path"] not in m.text("x " + shared.gateway_secrets()["path"])


def test_the_company_details_and_a_registrations_password_are_taken_out(app, monkeypatch):
    from bizbuilder import db, identity, registration_records as records, vault
    pid = db.new_id("ip")
    db.x("INSERT INTO identity_profiles(id, label, created_at, updated_at) VALUES(?,?,1,1)", (pid, "Acme"))
    try:
        identity.save_facts(pid, {"first_name": "Marlene", "last_name": "Quastenflosser", "legal_name": "Tulpenhain Trading LLC", "country": "US",
                                  "address_line1": "77 Quince Terrace", "city": "Tarrytown", "region": "NY", "postal_code": "10591", "ein": "12-3456789",
                                  "date_of_birth": "1981-04-23", "ssn": "536-22-8147"})
        reg = records.create({"business_id": "b1", "site": "shop.example", "url": "https://shop.example/join", "state": "ready", "address": "me@acme.example",
                              "secret": vault.sealer(records.SEALED_INFO).encrypt(b"Grew-Violet-88-Lamp")})
        said = ("Marlene Quastenflosser of Tulpenhain Trading LLC, 77 Quince Terrace, Tarrytown 10591, born 1981-04-23 or 04/23/1981, "
                "SSN 536-22-8147 or 536228147, EIN 12-3456789, password Grew-Violet-88-Lamp, sells in the United States")
        got = share_mask.from_app().text(said)
        for gone in ("Marlene", "Quastenflosser", "Tulpenhain", "Quince", "Tarrytown", "10591", "1981", "8147", "3456789", "Violet"):
            assert gone not in got, (gone, got)
        assert "sells in the United States" in got
        with monkeypatch.context() as p:                  # one of them cannot be read: nothing is shared
            p.setattr(identity, "_open", lambda _b: identity._UNREADABLE)
            with pytest.raises(CannotMask):
                share_mask.from_app()
        db.x("UPDATE registrations SET secret=? WHERE id=?", (b"broken", reg["id"]))
        with pytest.raises(CannotMask):
            share_mask.from_app()
    finally:
        for t in ("identity_facts", "identity_profiles", "registrations"):
            db.x(f"DELETE FROM {t}")
        vault._known.update(at=0.0, values=[])


def test_the_new_kinds_of_the_vault_are_taken_out_too(app):
    app.put("mail", kind="mailbox", username="post@acme.example", secret="abcd efgh ijkl mnop", notes="",
            spec={"source": "imap", "host": "imap.acme.example", "port": 993, "authserv_id": "imap.acme.example"})
    app.put("phone", kind="phone", username="+1 212 555 0142", secret="", notes="", spec={"manual": True})
    got = share_mask.from_app().text("The mailbox post@acme.example with abcd efgh ijkl mnop, abcdefghijklmnop; the phone +1 212 555 0142 or +12125550142")
    for gone in ("post@", "abcd", "mnop", "0142"):
        assert gone not in got, (gone, got)


def test_nothing_is_masked_when_a_secret_cannot_be_read(app, monkeypatch, tmp_path):
    from bizbuilder import cloud_browser, config, db, support
    from cryptography.fernet import Fernet
    share_mask.from_app()
    with monkeypatch.context() as p:
        p.setattr(config, "VAULT_KEY_FILE", tmp_path / "gone")
        with pytest.raises(CannotMask):
            share_mask.from_app()
        assert not (tmp_path / "gone").exists()        # and no new key is made for it
    for owner, name in ((support, "_secret_values"), (cloud_browser, "secret_values"), (db, "q")):
        with monkeypatch.context() as p:
            p.setattr(owner, name, lambda *a, **k: 1 / 0)
            with pytest.raises(CannotMask):
                share_mask.from_app()
    db.x("UPDATE vault SET secret=?", (Fernet(Fernet.generate_key()).encrypt(b"x"),))      # written with another key
    with pytest.raises(CannotMask):
        share_mask.from_app()


def test_a_secret_found_by_reading_the_program_is_counted_too():
    m = share_mask.Masker([], {}, [], lambda *_a, **_k: [])
    out = m.file('TOKEN = "tulip-' + 'hunter22"\n', "python")
    assert "hunter22" not in out and m.counts["secret"] == 1
