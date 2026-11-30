"""End-to-end: scrape fake site -> proposals -> approve via review app -> re-run is a no-op.
Run: python -m pytest -q tests   (or python tests/test_e2e.py)"""
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PORT = 8765
os.environ.update(BH_BASE_URL=f"http://127.0.0.1:{PORT}", BH_TOKEN="test",
                  BH_STATE_DB=os.path.join(tempfile.mkdtemp(), "state.db"),
                  NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")

import logging  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
from werkzeug.serving import make_server  # noqa: E402

from tests.fake_server import make_app  # noqa: E402

fake = make_app()
srv = make_server("127.0.0.1", PORT, fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
time.sleep(0.3)

import run_pipeline  # noqa: E402
import review_app  # noqa: E402
from bellhaven import state  # noqa: E402


def by_kind():
    db = state.connect()
    out = {}
    for r in state.list_by_status(db, ["pending", "info"]):
        out.setdefault(r["kind"], []).append(r)
    return out


def test_everything():
    stats = run_pipeline.cmd_run()
    k = by_kind()
    titles = {kind: sorted(r["p"]["title"] for r in rows) for kind, rows in k.items()}
    for kind, t in sorted(titles.items()):
        print(f"\n{kind}:\n  " + "\n  ".join(t))

    acct_of = lambda kind: {r["account_id"] for r in k.get(kind, [])}
    assert acct_of("confirmed") == {"A_MAPLE", "A_OWO2", "A_ERIE_B"}  # St vs Street noise ignored; dup survivors
    assert acct_of("update") == {"A_DAYTON", "A_CHES", "A_PORT"}      # rename; inactive->active; same-city rename
    port = next(r for r in k["update"] if r["account_id"] == "A_PORT")
    assert port["confidence"] == "medium" and port["p"]["changes"]["street"] == "100 Creek Ln"
    assert acct_of("chow") == {"A_LIMA"}                              # revenue AND AR > 0
    assert acct_of("reparent") == {"A_MARI", "A_FIND", "A_UNION"}     # AR == 0 / no revenue
    assert acct_of("duplicate") == {"A_OWO1", "A_SAND_B"}             # Owosso loser has no revenue; Sandusky sold
    assert acct_of("chow_link") == {"A_ERIE_H"}                       # old-owner Erie record, billing locked
    assert acct_of("flag_missing") == {"A_COLD"}
    assert {r["slug"] for r in k["create"]} == {"bellhaven-of-batavia", "amberly-manor"}  # CO Amberly is not a match
    owo = k["duplicate"][[r["account_id"] for r in k["duplicate"]].index("A_OWO1")]
    assert owo["p"]["changes"]["duplicate_of_account"] == "A_OWO2"    # survivor = record with revenue

    client = review_app.app.test_client()
    assert client.get("/").status_code == 200

    # approve everything except one (rejected), as a reviewer would
    reject_fp = k["flag_missing"][0]["fingerprint"]
    for kind, rows in k.items():
        for r in rows:
            if kind == "confirmed":
                continue
            action = "reject" if r["fingerprint"] == reject_fp else "approve"
            client.post(f"/decide/{r['fingerprint']}", data={"action": action})

    db = state.connect()
    failed = state.list_by_status(db, ["failed"])
    assert not failed, [(f["title"], f["result"]) for f in failed]

    crm = fake.db
    lima_new = [a for a in crm.values() if a["name"] == "Bellhaven Crossings of Lima" and a["id"] != "A_LIMA"]
    assert len(lima_new) == 1 and lima_new[0]["parent_id"] == "P_BSL"
    assert crm["A_LIMA"]["parent_id"] == "P_HC" and crm["A_LIMA"]["chow_current_account"] == lima_new[0]["id"]
    assert crm["A_LIMA"]["note"] is None                               # old account otherwise untouched
    assert crm["A_MARI"]["parent_id"] == "P_BSL"
    assert crm["A_OWO1"]["status"] == "Inactive" and crm["A_OWO1"]["duplicate_of_account"] == "A_OWO2"
    assert crm["A_DAYTON"]["name"] == "The Arbors at Bellhaven - Dayton"
    assert crm["A_DAYTON"]["care_type"] == "Memory Care"
    assert crm["A_ERIE_H"]["chow_current_account"] == "A_ERIE_B" and crm["A_ERIE_H"]["parent_id"] == "P_HC"
    assert crm["A_COLD"]["status"] == "Active"                         # rejected -> untouched
    assert client.get("/?tab=applied").status_code == 200

    # second run: nothing new, rejected item not re-proposed
    stats2 = run_pipeline.cmd_run()
    assert stats2["new"] == 0, stats2
    assert stats2["still_pending"] == 0, stats2
    # third run for good measure
    assert run_pipeline.cmd_run()["new"] == 0

    # double-approve protection: replaying an applied create is refused by the app
    create_fp = next(r for r in state.list_by_status(db, ["applied"]) if r["kind"] == "create")["fingerprint"]
    n_before = len(crm)
    client.post(f"/decide/{create_fp}", data={"action": "approve"})
    assert len(crm) == n_before
    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    test_everything()
