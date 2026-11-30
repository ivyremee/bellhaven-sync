"""Thin CRM API client.

The OpenAPI spec doesn't publish response/request schemas, so the client learns the real
JSON key names from the first page of accounts (e.g. whether the street is `billing_street`
or `street`) and maps them to canonical names used everywhere else in the code.
Run `python run_pipeline.py inspect` to see the mapping it detected.
"""
import time
import requests

from . import config

# canonical name -> candidate API keys, in order of preference
FIELD_CANDIDATES = {
    "id": ["id", "account_id", "Id"],
    "name": ["name", "account_name", "Name"],
    "parent_id": ["parent_id", "parentId", "parent_account_id"],
    "street": ["billing_street", "street", "address", "street_address", "billing_address.street"],
    "city": ["billing_city", "city", "billing_address.city"],
    "state": ["billing_state", "state", "billing_address.state"],
    "zip": ["billing_zip", "billing_postal_code", "zip", "postal_code", "zip_code", "billing_address.zip"],
    "care_type": ["care_type", "facility_type", "type", "care"],
    "phone": ["phone", "phone_number"],
    "status": ["status"],
    "note": ["note", "notes"],
    "lifetime_revenue": ["lifetime_revenue"],
    "outstanding_ar": ["outstanding_ar"],
    "chow_current_account": ["chow_current_account", "chow_current_account_id"],
    "duplicate_of_account": ["duplicate_of_account", "duplicate_of_account_id", "duplicate_of"],
    "updated_at": ["updated_at", "last_updated", "modified_at"],
}

LIST_KEYS = ["items", "data", "results", "accounts", "records", "contacts"]


def _flatten(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _unwrap(body):
    """Return the record or list inside common envelopes like {"data": ...}."""
    if isinstance(body, dict):
        for k in LIST_KEYS + ["account", "contact"]:
            if k in body and isinstance(body[k], (list, dict)):
                return body[k]
    return body


class CRMClient:
    def __init__(self, token=None, api_base=None, session=None):
        self.token = token or config.TOKEN
        if not self.token:
            raise SystemExit("Set BH_TOKEN (your CRM API token) in the environment.")
        self.api_base = api_base or config.API_BASE
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {self.token}", "Accept": "application/json"})
        self.fieldmap = None  # canonical -> api key

    # ---------- HTTP ----------
    def _req(self, method, path, **kw):
        url = f"{self.api_base}{path}"
        for attempt in range(4):
            r = self.s.request(method, url, timeout=30, **kw)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
            return r.json() if r.content else {}

    # ---------- field mapping ----------
    def _detect_fields(self, raw_records):
        keys = set()
        for rec in raw_records:
            keys |= set(_flatten(rec).keys())
        fm = {}
        for canon, cands in FIELD_CANDIDATES.items():
            for c in cands:
                if c in keys:
                    fm[canon] = c
                    break
        missing = [c for c in ("id", "name", "parent_id", "status") if c not in fm]
        if missing:
            raise RuntimeError(f"Could not find fields {missing} in API records. Keys seen: {sorted(keys)}")
        self.fieldmap = fm

    def to_canonical(self, raw):
        flat = _flatten(raw)
        rec = {canon: flat.get(api) for canon, api in self.fieldmap.items()}
        rec["_raw"] = raw
        return rec

    def to_api(self, changes):
        """Canonical {field: value} -> API body, re-nesting dotted keys if needed."""
        body = {}
        for canon, val in changes.items():
            api = self.fieldmap.get(canon) or FIELD_CANDIDATES[canon][0]
            if "." in api:
                outer, inner = api.split(".", 1)
                body.setdefault(outer, {})[inner] = val
            else:
                body[api] = val
        return body

    # ---------- accounts ----------
    def list_accounts(self, **filters):
        page, size, out = 1, 100, []
        while True:
            body = self._req("GET", "/accounts", params={**filters, "page": page, "page_size": size})
            items = _unwrap(body)
            if not isinstance(items, list):
                raise RuntimeError(f"Unexpected list response shape: {str(body)[:300]}")
            out.extend(items)
            total = body.get("total") if isinstance(body, dict) else None
            if not items or len(items) < size or (total is not None and len(out) >= total):
                break
            page += 1
        if self.fieldmap is None and out:
            self._detect_fields(out)
        return [self.to_canonical(r) for r in out]

    def get_account(self, account_id):
        raw = _unwrap(self._req("GET", f"/accounts/{account_id}"))
        if self.fieldmap is None:
            self._detect_fields([raw])
        return self.to_canonical(raw)

    def update_account(self, account_id, changes):
        raw = _unwrap(self._req("PATCH", f"/accounts/{account_id}", json=self.to_api(changes)))
        return self.to_canonical(raw) if isinstance(raw, dict) and raw else None

    def create_account(self, fields):
        raw = _unwrap(self._req("POST", "/accounts", json=self.to_api(fields)))
        rec = self.to_canonical(raw)
        if not rec.get("id"):
            raise RuntimeError(f"Create returned no id: {raw}")
        return rec

    def count_contacts(self, account_id):
        try:
            body = self._req("GET", "/contacts", params={"account_id": account_id, "page_size": 100})
            items = _unwrap(body)
            return len(items) if isinstance(items, list) else 0
        except RuntimeError:
            return 0
