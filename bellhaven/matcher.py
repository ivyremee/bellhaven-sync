"""Link website locations to CRM accounts and turn every finding into a reviewable proposal.

Proposal kinds
  confirmed    website and CRM agree (no write, shown for completeness)
  update       right parent, stale fields (name / address / care type / status)
  reparent     wrong parent, no billing lock -> PATCH parent_id (+ field fixes)
  chow         wrong parent AND revenue > 0 AND AR > 0 -> create new account under Bellhaven,
               set chow_current_account on the old one, leave the old one otherwise untouched
  create       location has no CRM account
  duplicate    second CRM record for the same facility -> duplicate_of_account + Inactive
  chow_link    old-owner record with billing lock for a facility that already has a current
               account -> only set chow_current_account (the CHOW was done but never linked)
  flag_missing under Bellhaven in CRM but not on the website -> Needs Review + note
"""
import hashlib
import json
from datetime import date

from . import config
from .normalize import (name_core, norm_phone, norm_street, norm_text, norm_zip,
                        similarity, street_number)

MARK = "[bellhaven-sync]"


def money(v):
    try:
        return float(str(v).replace("$", "").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def billing_locked(acct):
    """SOP: revenue history AND outstanding AR > 0 -> the old account must be preserved."""
    return money(acct.get("lifetime_revenue")) > 0 and money(acct.get("outstanding_ar")) > 0


def find_parent(accounts):
    referenced = {a["parent_id"] for a in accounts if a.get("parent_id")}
    cands = [a for a in accounts if norm_text(config.PARENT_NAME) in norm_text(a["name"])
             and not a.get("city")]
    cands.sort(key=lambda a: (a["id"] not in referenced, "parent account" not in a["name"].lower()))
    if not cands:
        raise RuntimeError(f"Parent account '{config.PARENT_NAME}' not found in CRM")
    return cands[0], referenced


def address_match(loc, acct):
    if not loc["zip"] or norm_zip(acct.get("zip")) != norm_zip(loc["zip"]):
        return 0.0
    a, b = norm_street(loc["street"]), norm_street(acct.get("street"))
    if a and a == b:
        return 1.0
    if street_number(loc["street"]) and street_number(loc["street"]) == street_number(acct.get("street")):
        s = similarity(a, b)
        return s if s >= config.STREET_FUZZY_MIN else 0.0
    return 0.0


def summarize(acct, parents_by_id):
    return {k: acct.get(k) for k in ("id", "name", "street", "city", "state", "zip", "care_type",
                                       "phone", "status", "lifetime_revenue", "outstanding_ar",
                                       "chow_current_account", "duplicate_of_account", "note")} | {
        "parent_id": acct.get("parent_id"),
        "parent_name": parents_by_id.get(acct.get("parent_id"), {}).get("name") if acct.get("parent_id") else None,
    }


def fingerprint(p):
    """Stable identity of a proposal: what it would change, not when/why. Notes are excluded
    because they carry dates."""
    core = {
        "kind": p["kind"], "account_id": p.get("account_id"), "slug": p.get("slug"),
        "changes": {k: v for k, v in (p.get("changes") or {}).items() if k != "note"},
        "create": {k: v for k, v in (p.get("create") or {}).items() if k != "note"},
    }
    return hashlib.sha1(json.dumps(core, sort_keys=True).encode()).hexdigest()[:16]


def field_diffs(loc, acct):
    """Website-vs-CRM differences worth fixing. Address compared normalised so formatting
    noise ('St' vs 'Street') does not generate churn."""
    diffs = {}
    if loc["name"] and loc["name"].strip() != (acct.get("name") or "").strip():
        diffs["name"] = loc["name"].strip()
    if loc["street"] and norm_street(loc["street"]) != norm_street(acct.get("street")):
        diffs["street"] = loc["street"]
    if loc["city"] and norm_text(loc["city"]) != norm_text(acct.get("city")):
        diffs["city"] = loc["city"]
    if loc["state"] and loc["state"].upper() != (acct.get("state") or "").upper():
        diffs["state"] = loc["state"].upper()
    if loc["zip"] and norm_zip(loc["zip"]) != norm_zip(acct.get("zip")):
        diffs["zip"] = loc["zip"]
    if loc["care_types"] and acct.get("care_type") not in loc["care_types"]:
        diffs["care_type"] = loc["care_types"][0]
    if acct.get("status") != "Active":
        diffs["status"] = "Active"
    return diffs


def new_account_fields(loc, parent_id, extra_note):
    f = {"name": loc["name"], "parent_id": parent_id, "street": loc["street"], "city": loc["city"],
         "state": loc["state"], "zip": loc["zip"], "status": "Active",
         "note": f"{MARK} {date.today()} {extra_note} Source: {loc['url']}"}
    if loc["care_types"]:
        f["care_type"] = loc["care_types"][0]
    if loc.get("phone"):
        f["phone"] = loc["phone"]
    return f


def append_note(acct, text):
    old = (acct.get("note") or "").strip()
    return (old + "\n" if old else "") + f"{MARK} {date.today()} {text}"


def build_proposals(locations, accounts, contact_counter=None):
    contact_counter = contact_counter or (lambda _id: 0)
    parent, referenced = find_parent(accounts)
    pid = parent["id"]
    parents_by_id = {a["id"]: a for a in accounts}

    # "Live" facility records: not a parent company, not already resolved as dup / CHOW'd.
    live = [a for a in accounts if a["id"] not in referenced and a.get("city")
            and not a.get("duplicate_of_account") and not a.get("chow_current_account")]

    proposals, claimed = [], set()
    S = lambda a: summarize(a, parents_by_id)

    # ---- pass 1: candidates for every location ----
    matches = {}
    for loc in locations:
        hits = [(address_match(loc, a), a) for a in live]
        hits = [(s, a) for s, a in hits if s > 0]
        if hits:
            matches[loc["slug"]] = ("high", [a for _, a in sorted(hits, key=lambda x: -x[0])])
            claimed |= {a["id"] for _, a in hits}
    # Fallback (medium confidence, reviewer must verify): same city/state AND one of
    #   similar distinctive name | same phone | it is an unmatched Bellhaven child (likely renamed
    #   with a stale address). Only the single best candidate is taken - never grouped as dups.
    for loc in locations:
        if loc["slug"] in matches:
            continue
        fb = []
        for a in live:
            if a["id"] in claimed:
                continue
            if norm_text(a.get("city")) == norm_text(loc["city"]) and (a.get("state") or "").upper() == loc["state"].upper():
                s = similarity(name_core(loc["name"]), name_core(a["name"]))
                phone = bool(loc.get("phone")) and norm_phone(loc["phone"]) == norm_phone(a.get("phone"))
                if s >= config.NAME_FUZZY_MIN or phone or a.get("parent_id") == pid:
                    fb.append(((s >= config.NAME_FUZZY_MIN) + phone + (a.get("parent_id") == pid), s, a))
        if fb:
            best = max(fb, key=lambda x: (x[0], x[1]))[2]
            matches[loc["slug"]] = ("medium", [best])
            claimed.add(best["id"])

    # ---- pass 2: classify each location ----
    for loc in locations:
        if loc["slug"] not in matches:
            proposals.append({
                "kind": "create", "slug": loc["slug"], "account_id": None, "confidence": "high",
                "title": f"Create account: {loc['name']} ({loc['city']}, {loc['state']})",
                "create": new_account_fields(loc, pid, "Created from Bellhaven website."),
                "evidence": {"website": loc, "reasons": [
                    "No CRM account shares this street address + zip.",
                    "No account in the same city/state has a similar name or phone."]},
            })
            continue

        conf, cands = matches[loc["slug"]]
        survivor = _pick_survivor(cands, loc, pid, contact_counter)
        reasons = [("Street + zip match the website." if conf == "high"
                    else "No address match; same city/state and similar name/phone (verify!).")]

        # other records for the same facility
        for other in cands:
            if other["id"] == survivor["id"]:
                continue
            ev = {"website": loc, "crm": S(other), "survivor": S(survivor), "reasons": [
                f"Same facility as {survivor['name']} ({survivor['id']}): " + reasons[0]]}
            if billing_locked(other) and other.get("parent_id") != pid:
                ev["reasons"].append("Has revenue history and outstanding AR, so per SOP the old-owner "
                                     "record is preserved and only linked to the current account.")
                proposals.append({
                    "kind": "chow_link", "slug": loc["slug"], "account_id": other["id"], "confidence": conf,
                    "title": f"Link old-owner record {other['name']} -> {survivor['name']} (CHOW)",
                    "changes": {"chow_current_account": survivor["id"]},
                    "expect": {"chow_current_account": other.get("chow_current_account")},
                    "evidence": ev})
            else:
                ev["reasons"].append("Survivor chosen by: not billing-locked to an old owner, revenue "
                                     "history, correct parent, Active, contacts, name similarity.")
                proposals.append({
                    "kind": "duplicate", "slug": loc["slug"], "account_id": other["id"], "confidence": conf,
                    "title": f"Mark duplicate: {other['name']} ({other['id']}) -> keep {survivor['id']}",
                    "changes": {"duplicate_of_account": survivor["id"], "status": "Inactive",
                                "note": append_note(other, f"Duplicate of {survivor['id']} ({survivor['name']}).")},
                    "expect": {"duplicate_of_account": other.get("duplicate_of_account"), "status": other.get("status")},
                    "evidence": ev})

        diffs = field_diffs(loc, survivor)
        ev = {"website": loc, "crm": S(survivor), "reasons": reasons, "diffs": diffs}
        if survivor.get("parent_id") != pid:
            ev["reasons"].append(
                f"CRM parent is '{S(survivor)['parent_name'] or 'none'}', but the facility is listed on "
                f"the Bellhaven website.")
            if billing_locked(survivor):
                ev["reasons"].append(
                    f"SOP: lifetime_revenue={survivor.get('lifetime_revenue')} and outstanding_ar="
                    f"{survivor.get('outstanding_ar')} are both > 0, so the old account is left exactly as "
                    f"is; a new account is created under Bellhaven and linked via chow_current_account.")
                proposals.append({
                    "kind": "chow", "slug": loc["slug"], "account_id": survivor["id"], "confidence": conf,
                    "title": f"CHOW: new Bellhaven account for {loc['name']} (old {survivor['id']} preserved)",
                    "create": new_account_fields(loc, pid, f"Change of ownership; prior account {survivor['id']} "
                                                           f"({survivor['name']}) preserved for billing."),
                    "changes": {"chow_current_account": "<new account id>"},
                    "expect": {"parent_id": survivor.get("parent_id"),
                               "chow_current_account": survivor.get("chow_current_account")},
                    "evidence": ev})
            else:
                ev["reasons"].append(
                    f"SOP: lifetime_revenue={survivor.get('lifetime_revenue')}, outstanding_ar="
                    f"{survivor.get('outstanding_ar')} -> not both > 0, so re-parent the existing account.")
                changes = {"parent_id": pid, **diffs,
                           "note": append_note(survivor, f"Re-parented to {config.PARENT_NAME} from "
                                               f"{S(survivor)['parent_name'] or 'no parent'}; matched to {loc['url']}")}
                proposals.append({
                    "kind": "reparent", "slug": loc["slug"], "account_id": survivor["id"], "confidence": conf,
                    "title": f"Re-parent {survivor['name']} -> {config.PARENT_NAME}"
                             + (f" (+ {', '.join(diffs)})" if diffs else ""),
                    "changes": changes, "expect": {k: survivor.get(k) for k in changes if k != "note"},
                    "evidence": ev})
        elif diffs or conf == "medium":
            changes = dict(diffs)
            if diffs:
                changes["note"] = append_note(survivor, f"Synced {', '.join(diffs)} from {loc['url']}")
            proposals.append({
                "kind": "update", "slug": loc["slug"], "account_id": survivor["id"], "confidence": conf,
                "title": f"Update {survivor['name']}: " + (", ".join(diffs) if diffs else "confirm fuzzy match"),
                "changes": changes, "expect": {k: survivor.get(k) for k in changes if k != "note"},
                "evidence": ev})
        else:
            proposals.append({
                "kind": "confirmed", "slug": loc["slug"], "account_id": survivor["id"], "confidence": "high",
                "title": f"Confirmed: {survivor['name']}", "evidence": ev})

    # ---- pass 3: Bellhaven children in CRM that are not on the website ----
    for a in live:
        if a["parent_id"] != pid or a["id"] in claimed or a.get("status") in ("Inactive", "Needs Review"):
            continue
        same_addr = [b for b in live if b["id"] != a["id"] and b.get("parent_id") != pid
                     and norm_zip(b.get("zip")) == norm_zip(a.get("zip")) and norm_zip(a.get("zip"))
                     and (norm_street(b.get("street")) == norm_street(a.get("street"))
                          or (street_number(a.get("street")) == street_number(b.get("street"))
                              and similarity(norm_street(a.get("street")), norm_street(b.get("street"))) >= config.STREET_FUZZY_MIN))]
        ev = {"crm": S(a), "reasons": ["Account is under Bellhaven in the CRM but is not listed anywhere on the "
                                       "Bellhaven website (directory, homepage, about page)."]}
        if same_addr:
            cur = same_addr[0]
            ev["current_owner_record"] = S(cur)
            ev["reasons"].append(f"Another account at the same address exists under "
                                 f"'{S(cur)['parent_name'] or 'no parent'}': {cur['name']} ({cur['id']}), "
                                 f"so the facility appears to have changed hands.")
            if billing_locked(a):
                ev["reasons"].append("Billing-locked (revenue and AR > 0): preserve, only set chow_current_account.")
                proposals.append({"kind": "chow_link", "account_id": a["id"], "slug": None, "confidence": "high",
                                  "title": f"Sold: link {a['name']} -> {cur['name']} (CHOW)",
                                  "changes": {"chow_current_account": cur["id"]},
                                  "expect": {"chow_current_account": a.get("chow_current_account")}, "evidence": ev})
            else:
                proposals.append({"kind": "duplicate", "account_id": a["id"], "slug": None, "confidence": "high",
                                  "title": f"Sold/stale: mark {a['name']} duplicate of {cur['name']}",
                                  "changes": {"duplicate_of_account": cur["id"], "status": "Inactive",
                                              "note": append_note(a, f"No longer on Bellhaven website; facility is "
                                                                     f"tracked as {cur['id']} ({cur['name']}).")},
                                  "expect": {"status": a.get("status"), "duplicate_of_account": None},
                                  "evidence": ev})
        else:
            near = [b for b in live if b["id"] != a["id"] and norm_text(b.get("city")) == norm_text(a.get("city"))
                    and (b.get("state") or "") == (a.get("state") or "") and b.get("parent_id") != pid]
            if near:
                ev["reasons"].append("Other accounts in the same city (possible new owner, not address-verified): "
                                     + "; ".join(f"{b['name']} ({b['id']})" for b in near))
            proposals.append({"kind": "flag_missing", "account_id": a["id"], "slug": None, "confidence": "high",
                              "title": f"Not on website: {a['name']} ({a.get('city')}, {a.get('state')})",
                              "changes": {"status": "Needs Review",
                                          "note": append_note(a, "Not listed on Bellhaven website; possible sale "
                                                                 "or closure. Parent left unchanged pending research.")},
                              "expect": {"status": a.get("status")}, "evidence": ev})

    for p in proposals:
        p["fingerprint"] = fingerprint(p)
    return proposals, parent


def _pick_survivor(cands, loc, pid, contact_counter):
    if len(cands) == 1:
        return cands[0]

    def rank(a):
        stuck = billing_locked(a) and a.get("parent_id") != pid  # must stay with old owner
        return (not stuck, money(a.get("lifetime_revenue")) > 0, a.get("parent_id") == pid,
                a.get("status") == "Active", contact_counter(a["id"]),
                similarity(norm_text(a["name"]), norm_text(loc["name"])), a["id"])
    return max(cands, key=rank)
