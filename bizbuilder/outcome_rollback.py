from __future__ import annotations

import json
import pathlib
import re
import time
from typing import Any

from . import db, events, labels, outcome_choice, p34, portfolio, test_trades

BY = "the rollback"
LABELS_FILE = "research/labels.json"
BACKUP_SUFFIX = ".before-rollback"
SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".mjs", ".ts", ".rb", ".r", ".R")
SKIP_DIRS = {"data", "fits", "node_modules", "__pycache__", "venv", ".venv", "snapshots", "backups"}
SCRIPT_MAX_BYTES = 2_000_000
SCAN_MAX_FILES = 20_000
DECL_RE = re.compile(rb"\b(?:exit_evidence|no_rule|always_sells|cross_check)\b")
FAMILY_RE = re.compile(rb"""["']family["']\s*\]?\s*[:=]""")
CONTEXT_LIVE = ("building", "ready")

WORDS = {
    "refresh_why": "the app is rolled back to a version that cannot leave methods blank: a context built with the "
                   "list ({ids}) is never reused by it",
    "refresh_why_risk": ("the app is rolled back to a version without the risk settings: a context built with them "
                         "({words}) is never reused by it"),
    "choice_void": "the app is rolled back to a version without the outcome audit",
    "note_withdrawn": ("The member's yes to a test trade for “{id}” (question #{tid}) is withdrawn: the app is rolled "
                       "back to a version without test trades.{trade} Propose no test trade (`hcb trade propose "
                       "--test`) and nothing in its place; never pay, commit or size one."),
    "note_trade": " Test trade #{trade} was discarded (nothing was bought).",
    "note_scripts": ("The app is rolled back to a version whose labels report has no declarations: `hcb labels "
                     "report` refuses a report that carries `sources`, `assumptions`, `cross_check` or a method's "
                     "`exit_evidence`, `no_rule`, `always_sells` or `family` (422 \"unknown field\" — `family`, the "
                     "signal family of the risk strategy, is unknown to every version without the risk strategy). "
                     "Remove them from what "
                     "these files write before the next report: {files}. research/labels.json is already without "
                     "them (the file as it was: research/labels.json.before-rollback)."),
    "notify": "{name}: the app is being rolled back to a version without the outcome audit — {parts}.",
    "n_trade": "test trade #{trade} you approved was discarded, nothing was bought (mark it placed on its card if you "
               "placed it yourself)",
    "n_offer": "the test trade offer of question #{tid} is withdrawn",
    "n_yes": ("your yes to the test trade of question #{tid} is withdrawn — no test trade is proposed; you may be "
              "asked again once the app is updated"),
    "n_choice": "your question #{tid} about what P34 is sent is withdrawn",
    "n_blank": "the methods you left blank ({ids}) are sent to P34 again until the app is updated",
    "n_context": "P34's kept context is rebuilt at the next fit",
    "n_risk": ("your risk settings ({words}) are not applied until the app is updated — every outcome is sent to P34 "
               "again"),
    "n_risk_change": ("business change #{seq} (the outcomes rebuilt for your risk strategy) is cancelled — it is "
                      "filed again once the app is updated and you change the strategy"),
    "n_risk_owed": "the rebuild your risk strategy still owed is dropped until the app is updated",
    "n_risk_question": "your question #{tid} about the risk strategy is withdrawn",
    "n_risk_assess": "the robot's assessment of its risk strategy is ended — the business waits as it did before",
    "risk_void": "the app is rolled back to a version without the risk strategy",
    "n_inv_option": ("question #{tid} no longer offers “{label}” — a step of the risk strategy the older version "
                     "cannot take; its other answers stand"),
    "n_risk_hold": ("portfolio #{trade}, the first since the app loosened your risk strategy by itself, was "
                    "discarded, nothing was bought (mark it placed on its card if you placed it yourself)"),
    "risk_was": "(this change rebuilt the outcomes for the risk strategy)",
    "labels_was": "(this change rebuilt the outcomes for the competition section)",
    "labels_void": "withdrawn before an update of the app — the competition rule is asked again after it",
    "n_labels_change": "business change #{seq} (the outcomes' rebuild for the competition section) was cancelled",
    "n_competition_question": "question #{tid} about how the business deals with competition was withdrawn",
    "n_ref_off": ("the reference history “{set}” you switched off is sent to P34 again until the app is updated"),
    "refresh_why_ref": ("the app is rolled back to a version that cannot leave a reference set out: {sets} is sent "
                        "again"),
    "n_from": ("your fit data amount “from menu {menu} on” becomes “the newest {n} menus” — the menus it keeps now; it "
               "no longer grows until the app is updated and you set it again"),
}


def _blank(v: Any) -> list[str]:
    return p34.norm_blank(v)


def _risk(v: Any) -> dict:
    if not v:
        return {}
    from . import risk_cut
    return risk_cut.norm(v)


def _risk_words(v: Any) -> str:
    from . import risk_cut
    return risk_cut.words(v) or "set"


def _strip(doc: Any) -> tuple[Any, list[str]]:
    """The labels report without the declarations' fields — (the new doc, the fields removed, as paths)."""
    if not isinstance(doc, dict):
        return doc, []
    gone = [k for k in labels.DECLARATION_FIELDS if k in doc]
    out = {k: v for k, v in doc.items() if k not in labels.DECLARATION_FIELDS}
    ms = out.get("methods")
    if isinstance(ms, list):
        new = []
        for i, m in enumerate(ms):
            if isinstance(m, dict):
                gone += [f"methods[{i}].{k}" for k in labels.DECLARATION_METHOD_FIELDS if k in m]
                m = {k: v for k, v in m.items() if k not in labels.DECLARATION_METHOD_FIELDS}
            new.append(m)
        out["methods"] = new
    return out, gone


def scripts(folder: str | pathlib.Path) -> list[str]:
    """The business's script files (relative paths) that name a declaration field — what may write the report."""
    root = pathlib.Path(folder)
    if not root.is_dir():
        return []
    found: list[str] = []
    seen = 0
    stack = [root]
    while stack and seen < SCAN_MAX_FILES:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.is_symlink():
                continue
            if p.is_dir():
                if p.name not in SKIP_DIRS and not p.name.startswith("."):
                    stack.append(p)
                continue
            if p.suffix not in SCRIPT_SUFFIXES:
                continue
            seen += 1
            try:
                if p.stat().st_size > SCRIPT_MAX_BYTES:
                    continue
                data = p.read_bytes()
                if not DECL_RE.search(data) and not FAMILY_RE.search(data):
                    continue
            except OSError:
                continue
            found.append(str(p.relative_to(root)))
    return sorted(found)


def _add_note(b: dict, text: str) -> int | None:
    from . import watch
    try:
        got = watch.add_note(b, {"text": text[:watch.NOTE_MAX]}, "the app")
        return ((got or {}).get("note") or {}).get("id")
    except Exception:
        return None


def _withdraw_or_tell(b: dict, r: dict, trade: Any = None, *, discarded: bool = False) -> str:
    """An offer's robot's note withdrawn while it waits — else (read already, or a test trade proposed under it: `trade`) a note saying the yes is withdrawn (and that the trade was `discarded`)."""
    from . import watch
    if r.get("note_id"):
        try:
            watch.withdraw(b, int(r["note_id"]), BY)
            if trade is None:
                return "withdrawn"
        except Exception:
            pass
    text = WORDS["note_withdrawn"].format(id=r["assumption"], tid=r.get("task_id") or "?",
                                          trade=WORDS["note_trade"].format(trade=trade) if discarded else "")
    return "told" if _add_note(b, text) else "not told"


def _dismiss(tid: Any, now: float) -> None:
    if tid:
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status IN ('open','answered')",
             (now, int(tid)))


def _business(b: dict, apply: bool, now: float) -> dict:
    """One business's part of the plan (and, with `apply`, done)."""
    bid = b["id"]
    out: dict[str, Any] = {"business": bid, "name": b.get("name") or bid}
    parts: list[str] = []
    ctx = [r for r in db.q("SELECT id, status, blank FROM p34_contexts WHERE business_id=? AND status IN "
                           f"({','.join('?' * len(CONTEXT_LIVE))})", (bid, *CONTEXT_LIVE)) if _blank(r["blank"])]
    if ctx:
        ids = sorted({m for r in ctx for m in _blank(r["blank"])})
        out["contexts"] = [{"id": r["id"], "status": r["status"], "blank": _blank(r["blank"])} for r in ctx]
        if apply:
            db.merge_meta(bid, p34_context_refresh={"at": now, "by": BY,
                                                    "why": WORDS["refresh_why"].format(ids=", ".join(ids))[:300]})
            events.emit("system", f"{BY} asked for a fresh P34 context: "
                        + WORDS["refresh_why"].format(ids=", ".join(ids)), business_id=bid)
        parts.append(WORDS["n_context"])
    blank = _blank(b.get("label_blank"))
    if blank:
        out["blank"] = blank
        parts.insert(0, WORDS["n_blank"].format(ids=", ".join(blank)))
    rctx = [r for r in db.q("SELECT id, status, risk FROM p34_contexts WHERE business_id=? AND status IN "
                            f"({','.join('?' * len(CONTEXT_LIVE))})", (bid, *CONTEXT_LIVE)) if _risk(r["risk"])]
    if rctx:
        said = _risk_words(rctx[0]["risk"])
        out["risk_contexts"] = [{"id": r["id"], "status": r["status"], "risk": _risk(r["risk"])} for r in rctx]
        if apply:
            why = WORDS["refresh_why_risk"].format(words=said)
            if ctx:
                why = WORDS["refresh_why"].format(ids=", ".join(ids)) + "; " + why
            db.merge_meta(bid, p34_context_refresh={"at": now, "by": BY, "why": why[:300]})
            events.emit("system", f"{BY} asked for a fresh P34 context: "
                        + WORDS["refresh_why_risk"].format(words=said), business_id=bid)
        if not ctx:
            parts.append(WORDS["n_context"])
    risk = _risk(b.get("label_risk"))
    if risk:
        out["risk"] = risk
        parts.insert(0, WORDS["n_risk"].format(words=_risk_words(risk)))
    from . import business_change as _bc, risk as _rk
    try:
        rc = [r for r in db.q("SELECT id, seq, status FROM business_changes WHERE business_id=? AND kind='risk' AND "
                              "status IN ('waiting','running') ORDER BY id", (bid,))]
        owed = db.q1("SELECT COUNT(*) n FROM risk_versions WHERE business_id=? AND change_id=-1", (bid,)) or {}
        ended = db.q("SELECT id, seq, status FROM business_changes WHERE business_id=? AND kind='risk' AND status NOT "
                     "IN ('waiting','running') ORDER BY id", (bid,))
    except Exception:
        rc, owed, ended = [], {}, []
    if ended:
        out["risk_changes_ended"] = [{"id": r["id"], "seq": r["seq"], "status": r["status"]} for r in ended]
    if rc or int(owed.get("n") or 0):
        out["risk_changes"] = [{"id": r["id"], "seq": r["seq"], "status": r["status"]} for r in rc]
        if int(owed.get("n") or 0):
            out["risk_owed"] = int(owed["n"])
            parts.append(WORDS["n_risk_owed"])
        parts += [WORDS["n_risk_change"].format(seq=r["seq"]) for r in rc]
        if apply:
            for r in rc:
                db.x("UPDATE business_changes SET status='cancelled', note=?, ended_at=?, ended_by=?, wait=NULL WHERE "
                     "id=? AND status IN ('waiting','running')", (WORDS["risk_void"], now, BY, r["id"]))
                events.emit("supervisor", f"{BY} cancelled business change #{r['seq']} (the risk strategy's rebuild: "
                                          "older code does not know its kind)", business_id=bid)
            db.x("UPDATE risk_versions SET change_id=NULL WHERE business_id=? AND (change_id=-1 OR change_id IN "
                 "(SELECT id FROM business_changes WHERE business_id=? AND kind='risk'))", (bid, bid))
            meta = b.get("meta") or {}
            if str(meta.get("fit_error") or "").startswith("the risk strategy changed"):
                db.merge_meta(bid, fit_error=None, fit_retry_at=None)
    if apply and (rc or ended):
        db.x("UPDATE risk_versions SET change_id=NULL WHERE business_id=? AND change_id IN "
             "(SELECT id FROM business_changes WHERE business_id=? AND kind='risk')", (bid, bid))
        db.x("UPDATE business_changes SET kind='data', note=TRIM(COALESCE(note,'') || ' ' || ?) WHERE business_id=? "
             "AND kind='risk'", (WORDS["risk_was"], bid))
        events.emit("system", f"{BY} keeps {len(rc) + len(ended)} business change(s) of kind `risk` as `data` "
                              "changes (older code does not know the kind)", business_id=bid)
    lc = db.q("SELECT id, seq, status FROM business_changes WHERE business_id=? AND kind='labels' AND status IN "
              "('waiting','running') ORDER BY id", (bid,))
    lended = db.q("SELECT id FROM business_changes WHERE business_id=? AND kind='labels' AND status NOT IN "
                  "('waiting','running')", (bid,))
    if lc:
        out["labels_changes"] = [{"id": r["id"], "seq": r["seq"], "status": r["status"]} for r in lc]
        parts += [WORDS["n_labels_change"].format(seq=r["seq"]) for r in lc]
    if apply and (lc or lended):
        for r in lc:
            db.x("UPDATE business_changes SET status='cancelled', note=?, ended_at=?, ended_by=?, wait=NULL WHERE "
                 "id=? AND status IN ('waiting','running')", (WORDS["labels_void"], now, BY, r["id"]))
        db.x("UPDATE business_changes SET kind='data', note=TRIM(COALESCE(note,'') || ' ' || ?) WHERE business_id=? "
             "AND kind='labels'", (WORDS["labels_was"], bid))
        events.emit("system", f"{BY} keeps {len(lc) + len(lended)} business change(s) of kind `labels` as `data` "
                              "changes (older code does not know the kind)", business_id=bid)
    cq = db.q("SELECT id FROM tasks WHERE business_id=? AND list='question' AND category='competition' AND "
              "status='open' ORDER BY id", (bid,))
    if cq:
        out["competition_questions"] = [int(r["id"]) for r in cq]
        parts += [WORDS["n_competition_question"].format(tid=r["id"]) for r in cq]
        if apply:
            for r in cq:
                _dismiss(r["id"], now)
                db.x("UPDATE tasks SET answer=? WHERE id=? AND COALESCE(answer,'')=''", (WORDS["labels_void"],
                                                                                           r["id"]))
    rq = db.q("SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND "
              "category='risk' AND status='open' ORDER BY id", (bid,))
    if rq:
        out["risk_questions"] = [int(r["id"]) for r in rq]
        parts += [WORDS["n_risk_question"].format(tid=r["id"]) for r in rq]
        if apply:
            for r in rq:
                _dismiss(r["id"], now)
                db.x("UPDATE tasks SET answer=? WHERE id=? AND COALESCE(answer,'')=''", (WORDS["risk_void"], r["id"]))
                db.x("UPDATE risk_proposals SET status='superseded', answer=?, decided_at=? WHERE task_id=? AND "
                     "status IN ('filed','checking','asked')", (WORDS["risk_void"], now, r["id"]))
            brief = {}
            try:
                brief = json.loads(b.get("risk_brief") or "{}")
            except ValueError:
                brief = {}
            if isinstance(brief, dict) and (brief.get("q") or brief.get("hold")):
                db.update_business(bid, risk_brief=json.dumps({**brief, "q": 0, "hold": False}, sort_keys=True))
            held = any(not r["ref"] or r["ref"].startswith("ladder-first:") for r in rq)
            if held and b.get("status") == "needs_user":
                from . import orchestrator
                if not orchestrator.waited_question(bid):
                    db.update_business(bid, status="running", status_reason="")
    try:
        from . import risk_step as _rs
        ra = _rs.rollback_prep(db.business(bid) or b, apply)
    except Exception:
        ra = None
    if ra:
        out["risk_assessments"] = ra
        parts.append(WORDS["n_risk_assess"])
    try:
        from . import investigation as _inv
        asked = [_inv._row(r) for r in db.q("SELECT * FROM investigations WHERE business_id=? AND status='asked' "
                                            "AND task_id IS NOT NULL ORDER BY id", (bid,))]
    except Exception:
        asked, _inv = [], None
    gone_opts: list[dict] = []
    for inv in asked:
        opts = [o for o in inv.get("options") or [] if isinstance(o, dict)]
        bad = [o for o in opts if o.get("direction") in (*_inv.RISK_DIRECTIONS,
                                                          getattr(_inv, "REMOVED_DIRECTION", "reconstruction"))]
        t = db.q1("SELECT id, options FROM tasks WHERE id=? AND status='open'", (inv["task_id"],)) if bad else None
        if not bad or not t:
            continue
        labels_gone = [str(o.get("label") or "") for o in bad]
        gone_opts.append({"investigation": inv["id"], "task": int(t["id"]), "options": labels_gone})
        parts += [WORDS["n_inv_option"].format(tid=t["id"], label=x) for x in labels_gone]
        if apply:
            norm = lambda x: " ".join(str(x or "").split())
            drop = {norm(x) for x in labels_gone}
            left = [o for o in db.jload(t.get("options"), []) or [] if norm(o) not in drop]
            keep = [o for o in opts if o not in bad]
            db.x("UPDATE tasks SET options=?, updated_at=? WHERE id=? AND status='open'",
                 (db.jdump(left), now, t["id"]))
            db.x("UPDATE investigations SET options=? WHERE id=?", (db.jdump(keep), inv["id"]))
            events.emit("supervisor", f"{BY} took {len(bad)} risk-strategy option(s) off the investigation's question "
                                      f"#{t['id']} (older code cannot act on them)", business_id=bid)
    if gone_opts:
        out["investigation_options"] = gone_opts
    trades = db.q("SELECT id, status, meta FROM trades WHERE business_id=? AND status IN "
                  f"({','.join('?' * len(portfolio.READY))}) ORDER BY id", (bid, *portfolio.READY))
    from . import risk_reference as _rr
    try:
        lv_refs = _rk.levers(b).get("refs") or {}
    except Exception:
        lv_refs = {}
    names: list[str] = []
    for r in db.q("SELECT set_id, version, status, merged_at FROM reference_installs WHERE business_id=? "
                  "ORDER BY slot", (bid,)):
        k = f"{r['set_id']}@v{r['version']}"
        if r["merged_at"] is not None or (r["status"] == "ready" and k in lv_refs):
            names.append(k)
    try:
        g_refs = (_rk.grid(b) or {}).get("refs")
        for k in sorted(g_refs if isinstance(g_refs, dict) else {}):
            if _rk.REF_PREFIX.match(str(k)) and str(k)[len("ref:"):-1] not in names:
                names.append(str(k)[len("ref:"):-1])
    except Exception:
        pass
    if names:
        off = set(risk.get("refs_off") or [])
        sets = [{"set": k, "off": f"ref:{k}:" in off} for k in names]
        out["reference_sets"] = sets
        if any(not x["off"] for x in sets):
            out["reference_methods_refused"] = [x["set"] for x in sets if not x["off"]]
        gone = [s["set"] for s in sets if s["off"]]
        used = [s["set"] for s in sets if not s["off"]]
        parts += [WORDS["n_ref_off"].format(set=s) for s in gone]
        if gone and apply:
            if not rctx and not ctx:
                db.merge_meta(bid, p34_context_refresh={"at": now, "by": BY, "why": WORDS["refresh_why_ref"].format(
                    sets=", ".join(gone))[:300]})
            events.emit("supervisor", f"{BY}: OPERATOR — the reference set(s) {', '.join(gone)} are switched off for "
                        "this business and merged in its tables: the older code sends their rows to P34 again",
                        business_id=bid)
        if used and apply:
            events.emit("supervisor", f"{BY}: OPERATOR — the reference set(s) {', '.join(used)} are in this "
                        "business's tables and in use: the older code refuses every labels report that declares a "
                        "`ref:` method (\"methods[i].id\") until the app is updated again", business_id=bid)
    held = [t for t in trades if not test_trades.is_test(t)
            and isinstance((db.jload(t.get("meta"), {}) or {}).get("risk_hold"), dict)]
    if held:
        out["risk_holds"] = [{"id": t["id"], "status": t["status"]} for t in held]
    for t in held:
        parts.append(WORDS["n_risk_hold"].format(trade=t["id"]))
        if not apply:
            continue
        if portfolio.move(t["id"], portfolio.READY, "cancelled",
                          meta_merge={"discarded_at": now, "discarded_by": BY}):
            events.emit("supervisor", f"{BY} discarded portfolio #{t['id']} — the first after an automatic loosening "
                        "of the risk strategy, the member's to pay; nothing was bought (older code would let a robot "
                        "commit and pay it)", business_id=bid)
            try:
                from . import sizing
                sizing.stop_cart_robot(b, int(t["id"]), f"portfolio #{t['id']} was discarded before a rollback")
            except Exception:
                pass
    trades = [t for t in trades if test_trades.is_test(t)]
    if trades:
        out["test_trades"] = [{"id": t["id"], "status": t["status"]} for t in trades]
    discarded: set[int] = set()
    for t in trades:
        parts.append(WORDS["n_trade"].format(trade=t["id"]))
        if not apply:
            continue
        if portfolio.move(t["id"], portfolio.READY, "cancelled",
                          meta_merge={"discarded_at": now, "discarded_by": BY}):
            discarded.add(int(t["id"]))
            events.emit("supervisor", f"{BY} discarded test trade #{t['id']} — nothing was bought (older code "
                        "would let a robot commit and pay it)", business_id=bid)
            try:
                from . import sizing
                sizing.stop_cart_robot(b, int(t["id"]), f"test trade #{t['id']} was discarded before a rollback")
            except Exception:
                pass
    offers = [r for r in test_trades.rows(bid) if r["status"] in test_trades.IN_FLIGHT]
    if offers:
        out["test_offers"] = [{"id": r["id"], "status": r["status"], "assumption": r["assumption"],
                               "task": r.get("task_id"), "trade": r.get("trade_id")} for r in offers]
    named = {int(t["id"]) for t in trades}
    for r in offers:
        if r["status"] == "asked":
            parts.append(WORDS["n_offer"].format(tid=r.get("task_id") or "?"))
        elif not (r["status"] == "proposed" and r.get("trade_id") and int(r["trade_id"]) in named):
            parts.append(WORDS["n_yes"].format(tid=r.get("task_id") or "?"))
        if not apply:
            continue
        told = ""
        if r["status"] in ("approved", "proposed"):
            trade = r.get("trade_id") if r["status"] == "proposed" else None
            told = _withdraw_or_tell(b, r, trade, discarded=bool(trade) and int(trade) in discarded)
        _dismiss(r.get("task_id"), now)
        test_trades._set(r["id"], status="void", how="rollback")
        test_trades._meta(bid, r, "void")
        events.emit("supervisor", f"{BY} withdrew the test trade offer #{r['id']} (“{r['assumption']}”, "
                    f"{r['status']})" + (f"; the robot's note {told}" if told else ""), business_id=bid)
    choices = outcome_choice.rows(bid, "asked")
    if choices:
        tids = sorted({int(r["task_id"]) for r in choices if r.get("task_id")})
        out["outcome_choices"] = [{"id": r["id"], "finding": r["finding_id"], "task": r.get("task_id")}
                                  for r in choices]
        parts += [WORDS["n_choice"].format(tid=t) for t in tids]
        if apply:
            for r in choices:
                outcome_choice._set(r["id"], status="void", result={**(r.get("result") or {}), "by": "rollback"})
            for t in tids:
                _dismiss(t, now)
                db.x("UPDATE tasks SET answer=? WHERE id=? AND COALESCE(answer,'')=''",
                     (outcome_choice.WORDS["task_void_rollback"], int(t)))
                events.emit("supervisor", outcome_choice.WORDS["event_void"].format(tid=t, why=WORDS["choice_void"]),
                            business_id=bid)
    win = p34.window_of(b)
    if "from" in win:
        st = p34.from_state(b.get("folder") or ".", win)
        n = int((st or {}).get("menus") or win.get("kept") or 0)
        if n:
            out["fit_from"] = {"from": win["from"], "menus": n}
            parts.append(WORDS["n_from"].format(menu=win["from"], n=n))
            if apply:
                db.update_business(bid, fit_data=json.dumps({"menus": n}))
                db.merge_meta(bid, fit_data_set={"by": BY, "at": now, "was": win})
                events.emit("system", f"{BY} turned the fit data amount “from menu {win['from']} on” into the newest "
                                      f"{n} menus (older code cannot start at a menu)", business_id=bid)
    folder = pathlib.Path(b.get("folder") or "")
    if b.get("folder") and folder.is_dir():
        f = folder / LABELS_FILE
        try:
            doc = json.loads(f.read_text()) if f.is_file() else None
        except (OSError, ValueError):
            doc = None
        new, gone = _strip(doc)
        if gone:
            out["labels_file"] = {"path": LABELS_FILE, "removed": gone}
            if apply:
                raw = f.read_bytes()
                (f.parent / (f.name + BACKUP_SUFFIX)).write_bytes(raw)
                tmp = f.with_name(f.name + ".tmp")
                tmp.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n")
                tmp.replace(f)
        found = scripts(folder)
        if found:
            out["scripts"] = found
            if apply:
                nid = _add_note(b, WORDS["note_scripts"].format(files=", ".join(found[:40])
                                                                + (" …" if len(found) > 40 else "")))
                out["scripts_note"] = nid
    if apply and parts:
        try:
            db.notify(bid, "warn", WORDS["notify"].format(name=b.get("name") or bid, parts="; ".join(parts)))
        except Exception:
            pass
    if apply and len(out) > 2:
        events.state(bid, "data")
        events.state(bid, "tasks")
    return out


ONLY = ("risk_assessments",)


def prepare_only(what: str, *, apply: bool = False) -> dict:
    """One step alone, for every business."""
    if what not in ONLY:
        raise ValueError(f"--only: one of {list(ONLY)}")
    from . import risk_step as _rs
    out = []
    for b in db.businesses(include_archived=True):
        try:
            ra = _rs.rollback_prep(b, apply)
        except Exception as e:
            ra = {"assessment": f"could not be read: {type(e).__name__}"}
        if ra:
            out.append({"business": b["id"], "name": b.get("name"), "risk_assessments": ra})
    return {"applied": bool(apply), "only": what, "businesses": out}


def prepare(*, apply: bool = False, now: float | None = None) -> dict:
    now = now or time.time()
    out = []
    for b in db.businesses(include_archived=True):
        part = _business(b, apply, now)
        if len(part) > 2:
            out.append(part)
    return {"applied": bool(apply), "businesses": out}


def main(argv: list[str]) -> int:
    """`python -m bizbuilder rollback-prep [--only risk_assessments] [--apply]` — refused while the app runs on this state directory."""
    import argparse
    import fcntl
    from . import config
    ap = argparse.ArgumentParser(prog="bizbuilder rollback-prep",
                                 description="Before a rollback of the outcome audit to older code (see the module).")
    ap.add_argument("--apply", action="store_true", help="do it (without: a dry run that changes nothing)")
    ap.add_argument("--only", choices=ONLY, default=None,
                    help="one step alone: risk_assessments = end the risk assessments at work at a first menu "
                         "(before a rollback to a release that has the risk strategy)")
    a = ap.parse_args(argv)
    config.HOME.mkdir(parents=True, exist_ok=True)
    lock = open(config.HOME / "app.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"the app is running on {config.HOME}: stop it first, then run this, then roll back")
        return 2
    try:
        db.init()
        rep = prepare_only(a.only, apply=a.apply) if a.only else prepare(apply=a.apply)
    finally:
        lock.close()
    print(json.dumps(rep, indent=1, ensure_ascii=False))
    if not a.apply:
        print("dry run: nothing changed — run again with --apply", flush=True)
    return 0
