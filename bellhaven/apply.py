"""Write an APPROVED proposal to the CRM. Called only from the review app's Approve button.

Safety:
  * staleness check - re-reads the account and refuses if the fields we planned to change
    no longer hold the values we saw (someone edited the CRM since the pipeline ran)
  * create guard   - refuses to create if an account already exists at that address
  * CHOW two-step  - the new account id is saved before linking, so a retry never creates twice
  * read-back      - re-reads each record after writing and reports what landed
"""
from . import config
from .normalize import norm_street, norm_zip


def _same(a, b):
    return (a in (None, "") and b in (None, "")) or str(a).strip() == str(b).strip()


def _check_stale(crm, account_id, expect):
    cur = crm.get_account(account_id)
    bad = {k: (v, cur.get(k)) for k, v in (expect or {}).items() if not _same(v, cur.get(k))}
    if bad:
        raise RuntimeError("CRM record changed since this proposal was generated "
                           f"(field: expected, now) {bad}. Re-run the pipeline.")
    return cur


def _existing_at_address(crm, fields, exclude_id=None):
    for a in crm.list_accounts(zip=norm_zip(fields["zip"])):
        if a["id"] == exclude_id or a.get("duplicate_of_account") or a.get("chow_current_account"):
            continue
        if norm_zip(a.get("zip")) == norm_zip(fields["zip"]) and norm_street(a.get("street")) == norm_street(fields["street"]):
            return a
    return None


def link(account_id):
    return f"{config.CRM_BROWSER}/{account_id}" if config.CRM_BROWSER else account_id


def apply_proposal(crm, p, result=None):
    """`result` is mutated in place as steps complete, so the caller keeps partial progress."""
    kind = p["kind"]
    result = {} if result is None else result

    if kind == "create":
        dup = _existing_at_address(crm, p["create"])
        if dup:
            raise RuntimeError(f"An account already exists at this address: {dup['name']} ({dup['id']})")
        new = crm.create_account(p["create"])
        result.update(created_id=new["id"], created=crm.get_account(new["id"]), link=link(new["id"]))
        return result

    if kind == "chow":
        old_id = p["account_id"]
        _check_stale(crm, old_id, p.get("expect"))
        if not result.get("created_id"):
            dup = _existing_at_address(crm, p["create"], exclude_id=old_id)
            if dup:
                raise RuntimeError(f"A current account already exists at this address: {dup['name']} ({dup['id']}). "
                                   "Use a chow_link instead.")
            result["created_id"] = crm.create_account(p["create"])["id"]
        crm.update_account(old_id, {"chow_current_account": result["created_id"]})
        result.update(created=crm.get_account(result["created_id"]), old=crm.get_account(old_id),
                      link=link(result["created_id"]), old_link=link(old_id))
        return result

    # plain PATCH kinds: update, reparent, duplicate, chow_link, flag_missing
    _check_stale(crm, p["account_id"], p.get("expect"))
    changes = p.get("changes") or {}
    if changes:
        crm.update_account(p["account_id"], changes)
    after = crm.get_account(p["account_id"])
    not_landed = {k: v for k, v in changes.items() if not _same(after.get(k), v)}
    if not_landed:
        raise RuntimeError(f"PATCH returned OK but these fields did not change: {not_landed}")
    result.update(after=after, link=link(p["account_id"]))
    return result
