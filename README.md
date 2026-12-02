# Bellhaven → CRM reconciliation

Scrapes every Bellhaven community from the website, matches each one to a CRM account, turns
every discrepancy into a proposal with evidence, and writes to the CRM only when a reviewer
approves the proposal in a small local review app. It's built to run daily, and re-runs are idempotent.

```
website ──scrape──► locations ─┐
                               ├─► matcher ──► proposals ──► state.db (queue) ──► review app ──approve──► CRM API
CRM API ──list────► accounts ──┘                                    ▲                    │
                                                                    └──── decisions ◄────┘
```

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export BH_TOKEN=<your token>

python run_pipeline.py inspect   # confirm the API field mapping the client detected
python run_pipeline.py scrape    # sanity-check the scrape (expect 35 = 34 in directory + Findlay)
python run_pipeline.py run       # build the proposal queue (read-only against the CRM)
python review_app.py             # http://127.0.0.1:5000 to approve or reject proposals
python -m pytest -q tests        # offline end-to-end test against a fake site + fake CRM
```

## Layout

| File | Role |
|---|---|
| `bellhaven/scraper.py` | Finds community pages (directory pages **plus** homepage/About links) and parses name, address, care offerings, phone |
| `bellhaven/crm.py` | API client: pagination, retries, and auto-detection of JSON field names (the OpenAPI spec publishes no schemas) |
| `bellhaven/normalize.py` | Address and name normalization (`W Main St` = `West Main Street`) |
| `bellhaven/matcher.py` | Matching, classification, SOP logic, and evidence for every proposal |
| `bellhaven/state.py` | SQLite queue that makes re-runs safe |
| `bellhaven/apply.py` | Executes an approved proposal, with staleness and duplicate-create guards |
| `review_app.py`, `templates/` | Flask review UI |
| `.github/workflows/daily-sync.yml`, `schedule/crontab.txt` | Daily schedule (either one) |
| `bellhaven/config.py` | Thresholds, care-type mapping, parent name: the place to make a live change |

## Matching

1. **Address first.** A location matches a CRM account when the zip is equal and the normalized
   street is equal, or the street number is equal and the street text is at least 85% similar.
   Address is the identity of a facility. Names change with every acquisition and rebrand, but the building doesn't move.
   Matches are **high** confidence.
2. **Fallback (medium confidence, reviewer must check).** Only accounts not already claimed are
   considered, and they must be in the same city and state. One of these must also hold: the distinctive
   part of the name is similar (after removing words like "Bellhaven", "of", "Care Center"), the phone
   number is the same, or the account is an unmatched Bellhaven child in that town (likely renamed with
   a stale address). Only the single best candidate is taken. Fuzzy matches never turn into duplicate groups.
3. **No match → create.** For example, "Amberly Manor" on the Bellhaven site is in Hudson, OH, but
   the CRM's Amberly Manor is in Colorado Springs, CO, under Juniper Point. A name-only matcher would
   have hijacked the wrong facility.

Already-resolved records are excluded from matching: accounts with `duplicate_of_account` or
`chow_current_account` set, and parent-company accounts.

## Classifications and what each one writes

| Kind | When | Write on approval |
|---|---|---|
| `confirmed` | Website and CRM agree | none |
| `update` | Correct parent, but stale name, address, care type, or a non-Active status | PATCH the changed fields and append a note |
| `reparent` | Wrong or missing parent, and the SOP allows moving it | PATCH `parent_id` (plus field fixes and a note) |
| `chow` | Wrong parent, `lifetime_revenue > 0` **and** `outstanding_ar > 0` | POST a new account under Bellhaven, then PATCH the old one's `chow_current_account` only |
| `create` | No CRM account for the location | POST a new account under Bellhaven |
| `duplicate` | A second record for the same facility | `duplicate_of_account` = survivor, status `Inactive`, note |
| `chow_link` | An old-owner record with revenue and AR for a facility that already has a current account | PATCH `chow_current_account` only |
| `flag_missing` | Under Bellhaven in the CRM, but not on the website | status `Needs Review` plus a note; parent unchanged |

### Change-of-ownership SOP
`billing_locked = lifetime_revenue > 0 AND outstanding_ar > 0`. If a facility needs a new parent:
- **Locked:** the old account is left exactly as it is (no name fix, no note), apart from
  `chow_current_account`. The new account carries the website data and a note pointing back to the old ID.
- **Not locked** (no revenue, or AR = 0): the existing account is re-parented directly.

The CHOW write happens in two steps. The new account's ID is saved before the old account is linked,
so retrying after a partial failure never creates a second account.

### Duplicates and choosing the survivor
When several live records share a facility's address, the survivor is ranked by: not billing-locked
to an old owner > has revenue history > already under the correct parent > Active > number of contacts
> name similarity. Revenue history ranks above the correct parent because re-parenting the record
that holds the billing history is better than orphaning that history on a duplicate.
A losing record that *is* billing-locked under the old owner isn't really a duplicate. It's the
pre-sale billing record, so it gets a `chow_link` instead of being marked Inactive.

### Accounts no longer on the website
If another live account at the same address sits under a different parent, the facility changed hands.
The Bellhaven record becomes a `duplicate` of that account (or a `chow_link` if billing-locked).
Otherwise it's set to **Needs Review** rather than Inactive, and the parent is left alone. Missing from the
website could mean sold, closed, or just not published, so I don't want the pipeline to make that
call. Needs Review puts it in front of a person, and the note says why.

## Safety and idempotency

- **Nothing writes without approval.** The pipeline itself only reads from the CRM.
- **Fingerprints.** Each proposal is keyed by a hash of (kind, account, website slug, intended
  field values), with notes and dates excluded. When a run regenerates a fingerprint that's already
  approved, rejected, or applied, it's skipped, so rejected items never come back. If a pending
  proposal stops being generated (someone fixed the CRM by hand), it's marked `superseded`.
- **Convergence.** Approved changes make the CRM agree with the website, so the next run classifies
  those facilities as `confirmed` anyway. The test checks that run 2 and run 3 produce zero new proposals.
- **Staleness guard.** Before writing, the app re-reads the account. If the fields it planned to change no
  longer hold the values seen at proposal time, it refuses to write and asks for a re-run.
- **Create guard.** It refuses to POST if a live account already exists at that address.
- **Read-back.** After a PATCH, the app re-reads the account and fails loudly if a field didn't land.
- **Scrape guard.** If any community page fails to parse an address, the run aborts instead of
  proposing creates or flags based on bad data. The run also reports communities found outside the directory.

## Scheduling
`.github/workflows/daily-sync.yml` runs daily at 11:17 UTC with a concurrency lock and commits
`state.db` back to the repo, so decisions carry over between runs. `schedule/crontab.txt` is the
single-server alternative (cron + `flock`). In production, I'd put the queue in a shared database
used by both the job and a hosted review app.

## Known limitations / next steps
- Care type: the CRM holds one value and the website can list several. I only propose a change when
  the CRM value isn't among the website's offerings, and the first offering becomes the primary.
- Phone numbers are used as a matching signal and shown as evidence, but never synced. Some website numbers have area codes that don't fit the facility's location (e.g. Findlay, OH lists a 231 number), so I don't trust them enough to overwrite CRM data.
- The fuzzy fallback is intentionally conservative. Anything medium confidence is marked as such in the UI.
- Contacts are only used to choose a duplicate survivor; they aren't moved between accounts.

## Time spent
- About 2 hours 30 minutes.

## How I used AI
I worked on my own version of the pipeline and also had Claude build one from the assignment
brief. I cross-referenced the two, so the code in this repo is both Claude's and my version, which I
reviewed against mine and against the live data before using it.

What I checked myself:
- Compared Claude's approach with mine (scraping, address-based matching, the CHOW rule).
- Confirmed the API field mapping (account_id, billing_street, lifetime_revenue,
  outstanding_ar, etc.) against a real CRM record.
- Verified the scraper found all 35 communities, including Bellhaven Meadows of Findlay,
  which only appears on the homepage and not in the directory.
- Reviewed every proposal before approving. On the medium-confidence matches, I approved
  Ashtabula (the CRM had a PO Box) and Portsmouth (zip digits swapped), and rejected Union
  Square because the street and phone didn't match and it belonged to Juniper Point.
- Confirmed revenue and AR were both above zero on the CHOW cards before approving them.
- Re-ran the pipeline to confirm it proposed nothing new.

What I changed along the way:
- Ran the review app on port 5050, because macOS AirPlay uses port 5000.
- Kept my API token and the local decision database out of the public repo.