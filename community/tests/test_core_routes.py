"""The page's calls that are not about signing in (DESIGN.md section 4)."""
import json
import os
import shutil
import types

import httpx

from test_core_support import App, fake_codex, hyperc, linux_only, start_business

OPENER = """#!/bin/sh
printf '%s\\n' "$1" >> "$HOME/opened"
env | grep -c '^HCB_\\|^P34_' >> "$HOME/opened"
exit $(cat "$HOME/answer")
"""


@linux_only
def test_a_businesss_folder_is_opened_for_the_member_only(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "xdg-open").write_text(OPENER)
    (tmp_path / "bin" / "xdg-open").chmod(0o755)
    codex = fake_codex(tmp_path / "codex", "sleep 300")
    env = {"HCB_CODEX_BIN": str(codex), "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"}
    with hyperc() as h, App(tmp_path, hyperc=h, env=env) as a:
        folder = start_business(a)
        bid = next(b["id"] for b in a.http.get("/api/businesses").json())
        (a.user / "answer").write_text("0")
        body = {"business_id": bid}
        assert a.post("/api/community/open-folder", body).status_code == 403                 # an agent, not the page
        assert httpx.post(f"{a.url}/api/community/open-folder", json=body, trust_env=False).status_code == 403
        assert not (a.user / "opened").exists()
        a.http.headers["X-HCB-Client"] = "app"
        r = a.post("/api/community/open-folder", body)
        assert (r.status_code, r.json()) == (200, {})
        assert (a.user / "opened").read_text().split() == [str(folder), "0"]                 # and nothing of ours with it
        for wrong in ({}, {"business_id": "../.."}, {"business_id": 7}):
            assert a.post("/api/community/open-folder", wrong).status_code == 404
        (a.user / "answer").write_text("3")
        r = a.post("/api/community/open-folder", body)
        assert r.status_code == 502 and str(folder) in r.json()["detail"]                    # they can find it themselves
        a.post(f"/api/businesses/{bid}/pause")
        shutil.move(folder, tmp_path / "gone")
        assert a.post("/api/community/open-folder", body).status_code == 404


def test_what_cannot_work_here_is_not_shown(monkeypatch):
    from hcb_community import agents_own, routes

    def on(platform):
        for m in (routes, agents_own):
            monkeypatch.setattr(m, "sys", types.SimpleNamespace(platform=platform))
    on("win32")
    assert "claude" in routes.hidden()                            # Claude Code's installer does not support Windows
    on("darwin")
    assert "claude" not in routes.hidden() and len(json.dumps(routes.hidden())) > 2
