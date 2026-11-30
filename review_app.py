"""Local review app. Nothing is written to the CRM until a reviewer clicks Approve.

  python review_app.py        -> http://127.0.0.1:5000
"""
import json

from flask import Flask, redirect, render_template, request, url_for

from bellhaven import config, state
from bellhaven.apply import apply_proposal
from bellhaven.crm import CRMClient

app = Flask(__name__)
TABS = ["pending", "applied", "rejected", "failed", "info", "superseded"]
TAB_LABEL = {"info": "confirmed (no change)"}
_crm = None


def crm():
    global _crm
    if _crm is None:
        _crm = CRMClient()
        _crm.list_accounts()  # learns the API field mapping
    return _crm


def compare_rows(p):
    ev = p["evidence"]
    web, c = ev.get("website") or {}, ev.get("crm") or {}
    rows = []
    for label, wk, ck in [("Name", "name", "name"), ("Street", "street", "street"), ("City", "city", "city"),
                          ("State", "state", "state"), ("Zip", "zip", "zip"),
                          ("Care", "care_offerings", "care_type"), ("Phone", "phone", "phone")]:
        wv = web.get(wk)
        wv = ", ".join(wv) if isinstance(wv, list) else wv
        rows.append((label, wv or "", c.get(ck) or ""))
    for label, ck in [("Parent", "parent_name"), ("Status", "status"), ("Lifetime revenue", "lifetime_revenue"),
                      ("Outstanding AR", "outstanding_ar"), ("CHOW current acct", "chow_current_account"),
                      ("Duplicate of", "duplicate_of_account")]:
        rows.append((label, "Bellhaven Senior Living" if label == "Parent" and web else "", c.get(ck) or ""))
    return rows


@app.template_filter("fromjson")
def fromjson(v):
    return json.loads(v) if v else {}


@app.template_filter("pretty")
def pretty(v):
    return json.dumps(v, indent=2, default=str)


@app.route("/")
def index():
    tab = request.args.get("tab", "pending")
    db = state.connect()
    counts = {t: db.execute("SELECT COUNT(*) FROM proposals WHERE status=?", (t,)).fetchone()[0] for t in TABS}
    statuses = [tab] + (["approved"] if tab == "applied" else [])
    items = state.list_by_status(db, statuses)
    last_run = db.execute("SELECT started, meta FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    return render_template("index.html", tab=tab, tabs=TABS, labels=TAB_LABEL, counts=counts, items=items,
                           compare_rows=compare_rows, crm_browser=config.CRM_BROWSER,
                           last_run=dict(last_run) if last_run else None)


@app.post("/decide/<fp>")
def decide(fp):
    db = state.connect()
    item = state.get(db, fp)
    action, note = request.form["action"], request.form.get("note") or None
    if item is None or item["status"] not in ("pending", "failed"):
        return redirect(url_for("index"))
    if action == "reject":
        state.set_status(db, fp, "rejected", note)
    else:
        state.set_status(db, fp, "approved", note)
        progress = json.loads(item["result"]) if item.get("result") else {}
        progress.pop("error", None)
        try:
            apply_proposal(crm(), item["p"], progress)
            state.set_status(db, fp, "applied", note, progress)
        except Exception as e:  # progress keeps e.g. created_id, so a retry never double-creates
            state.set_status(db, fp, "failed", note, progress | {"error": str(e)})
    return redirect(url_for("index", tab=request.form.get("tab", "pending")) + f"#{fp}")


if __name__ == "__main__":
    app.run(debug=True, port=5000)
