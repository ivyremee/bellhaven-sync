"""Daily pipeline entry point.

  python run_pipeline.py run       scrape -> match -> queue proposals (never writes to the CRM)
  python run_pipeline.py scrape    just print what the scraper found
  python run_pipeline.py inspect   show the API field mapping the client detected
"""
import csv
import json
import os
import sys
from datetime import datetime

from bellhaven import config, state
from bellhaven.crm import CRMClient
from bellhaven.matcher import build_proposals
from bellhaven.scraper import scrape

REPORT_DIR = os.path.join(os.path.dirname(__file__), "reports")


def cmd_scrape():
    locs, meta = scrape()
    for l in locs:
        print(f"{l['name']:<50} {l['street']:<28} {l['city']}, {l['state']} {l['zip']}  {l['care_offerings']}  {l['found_on']}")
    print(json.dumps(meta, indent=2))
    return locs, meta


def cmd_inspect():
    crm = CRMClient()
    accts = crm.list_accounts()
    print("Detected field map (canonical -> API key):")
    print(json.dumps(crm.fieldmap, indent=2))
    print(f"\n{len(accts)} accounts. Sample raw record:")
    print(json.dumps(accts[0]["_raw"], indent=2))


def cmd_run():
    locs, meta = scrape()
    print(f"Scraped {meta['scraped']} locations (directory advertises {meta['advertised_in_directory']}).")
    if meta["not_in_directory"]:
        print(f"  Found outside the directory: {meta['not_in_directory']}")
    if meta["parse_failures"]:
        sys.exit(f"Could not parse address for {meta['parse_failures']} - aborting so nothing bogus is proposed.")

    crm = CRMClient()
    accounts = crm.list_accounts()
    print(f"Loaded {len(accounts)} CRM accounts.")
    proposals, parent = build_proposals(locs, accounts, contact_counter=crm.count_contacts)

    db = state.connect()
    stats = state.upsert_run(db, proposals, meta | {"accounts": len(accounts), "parent_id": parent["id"]})

    os.makedirs(REPORT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    with open(os.path.join(REPORT_DIR, f"run-{stamp}.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kind", "confidence", "title", "account_id", "slug", "fingerprint"])
        for p in sorted(proposals, key=lambda p: (p["kind"], p["title"])):
            w.writerow([p["kind"], p["confidence"], p["title"], p.get("account_id"), p.get("slug"), p["fingerprint"]])

    counts = {}
    for p in proposals:
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    print("Classification:", json.dumps(counts))
    print("Queue:", json.dumps(stats))
    return stats


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    {"run": cmd_run, "scrape": cmd_scrape, "inspect": cmd_inspect}[cmd]()
