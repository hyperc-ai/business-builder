#!/usr/bin/env python3
"""Stands in for `python -m hcb_community`: the process contract of community/DESIGN.md section 3 and a few pages.

FAKE_DIR holds what it should do and what it did:
  mode        ready (when missing) | slow:<s> | crash | crash-after:<s> | already | die-silent
  stop        clean (when missing) | hang | leave     what it does when its stdin closes; `leave` forgets its children
  children    when it exists: start two processes in sessions of their own, one the child of the other
  *.json      the answers of /api/businesses and /api/community/state
  events.jsonl  one line per start and stop
"""
import http.server
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time

D = pathlib.Path(os.environ["FAKE_DIR"])
CHILDREN = []


def read(name, default):
    try:
        return (D / name).read_text().strip()
    except OSError:
        return default


def event(kind, **more):
    with open(D / "events.jsonl", "a") as f:
        f.write(json.dumps({"event": kind, "pid": os.getpid(), "at": time.time(), **more}) + "\n")


PAGE = """<!doctype html><meta charset=utf-8><title>Fake Business Builder</title>
<style>body{background:#0b1019;color:#eef0f4;font:16px sans-serif;padding:30px}a,button{color:#f3c96e;margin-right:14px}</style>
<h1>Fake Business Builder</h1><input id=typed>
<p><a id=out href="https://example.com/market?x=1" target=_blank rel=noopener>elsewhere</a>
<a id=same href="/second" target=_blank rel=noopener>a second window</a>
<a id=save href="/file" download>a file</a>
<a id=mail href="mailto:a@example.com?subject=Help&attach=/etc/passwd" target=_blank>mail</a></p>
<script>
window.tell = { bridge: typeof window.hcbUi, node: typeof window.require + typeof window.process };
window.blank = (url) => { const t = window.open('about:blank', '_blank'); t.opener = null; setTimeout(() => { t.location = url; }, 100); };
</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        kind, body, extra = "text/html; charset=utf-8", PAGE, {}
        if path in ("/api/businesses", "/api/community/state"):
            kind = "application/json"
            body = read("businesses.json", "[]") if path.endswith("businesses") else read("state.json", '{"signin":{"state":"idle"}}')
        elif path == "/health":
            kind, body = "application/json", '{"ok": true}'
        elif path == "/file":
            kind, body, extra = "text/csv", "a,b\n1,2\n", {"Content-Disposition": 'attachment; filename="trades.csv"'}
        elif path == "/leave":
            self.send_response(302)
            self.send_header("Location", "https://example.org/after")
            self.end_headers()
            return
        elif path != "/":
            body = "<!doctype html><title>page</title><p id=path>" + path + "</p>"
        data = body.encode()
        self.send_response(200)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(data)), "Cache-Control": "no-store", **extra}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def server():
    for port in (int(read("port", "0")), 0):
        try:
            return http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            continue
    raise SystemExit("no port")


def main():
    keep = ("HCB_STOP_ON_STDIN_EOF", "HCB_COMMUNITY_RUNTIME", "HCB_DESKTOP_RUN", "PYTHONUSERBASE", "PYTHONPATH", "PATH",
            "LD_LIBRARY_PATH", "XDG_DATA_DIRS", "APPIMAGE", "APPDIR", "NODE_OPTIONS", "CHROME_DESKTOP")
    event("start", argv=sys.argv, cwd=os.getcwd(), sid=os.getsid(0), env={k: os.environ.get(k) for k in keep})
    mode, _, arg = read("mode", "ready").partition(":")
    print("INFO starting the fake backend", file=sys.stderr, flush=True)
    if mode == "already":
        print('HCB_FAILED {"v":1,"code":"already_running","message":"another Business Builder is already running"}', flush=True)
        raise SystemExit(3)
    if mode == "die-silent":
        raise SystemExit(3)
    if mode == "crash":
        print("Traceback (most recent call last):\n  File \"host.py\", line 1\nValueError: the fake is told to crash", file=sys.stderr, flush=True)
        raise SystemExit(1)
    if (D / "children").exists():
        code = "import subprocess,time;subprocess.Popen(['sleep','987654'],start_new_session=True);time.sleep(987654)"
        CHILDREN.append(subprocess.Popen([sys.executable, "-c", code], start_new_session=True))
    if mode == "slow":
        time.sleep(float(arg))
    srv = server()
    port = srv.server_address[1]
    (D / "port").write_text(str(port))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("an ordinary line on stdout", flush=True)
    print("HCB_READY " + json.dumps({"v": 1, "port": port, "url": f"http://127.0.0.1:{port}/", "pid": os.getpid(), "version": "fake", "home": str(D)}), flush=True)
    if mode == "crash-after":
        time.sleep(float(arg))
        print("ValueError: the fake is told to crash later", file=sys.stderr, flush=True)
        os._exit(1)
    if os.environ.get("HCB_STOP_ON_STDIN_EOF") == "1":
        sys.stdin.buffer.read()
    else:
        signal.pause()
    how = read("stop", "clean")
    event("eof", how=how)
    if how == "hang":
        time.sleep(600)
    if how == "clean":
        for c in CHILDREN:
            subprocess.run(["pkill", "-9", "-P", str(c.pid)])
            c.kill()
    event("stop")


if __name__ == "__main__":
    main()
