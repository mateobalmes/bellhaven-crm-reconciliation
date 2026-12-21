# Bellhaven CRM Reconciliation

Keeps the CRM's picture of which parent company owns each Bellhaven
Senior Living facility accurate by reconciling the public website against
the CRM sandbox, with a human approving every change before it is written.

Pipeline: **scrape → match/classify → review queue → approve → API write.**
Python 3 standard library only - nothing to install, no LLM calls in the
pipeline.

## Run it (real sandbox)

```bash
cd clipboard-assessment
export BELLHAVEN_API_TOKEN=<paste from your workspace page>   # never commit this

python3 run.py inspect    # verify schema, account count, Bellhaven parent
python3 run.py propose    # scrape website + fetch CRM -> build review queue
python3 run.py review     # open http://127.0.0.1:8765, approve/reject
python3 run.py status     # what was applied/rejected
```

Use `python3 run.py review --dry-run` to rehearse approvals against the
real queue while writing nothing and saving no decision, so rehearsal
cannot consume the live queue. Re-running `propose` is safe: decided
items are never re-proposed, and accounts already marked as duplicates or
CHOW-linked are ignored by the matcher.

## Run the no-token demo

```bash
python3 run.py scrape          # live public website -> data/locations.json
python3 run.py propose --demo  # synthetic CRM fixtures -> demo queue
python3 run.py review --demo   # dry-run review UI on http://127.0.0.1:8765
python3 -m unittest discover -s tests -v
```

## How matching works

Every website location is scored against every CRM account. Address
evidence outweighs name evidence, because facilities get rebranded when
bought but the building does not move:

| Signal | Weight |
|---|---|
| Street address exact (suffix/directional normalized) | 0.45 |
| Street near-match / same number + ZIP | 0.38 / 0.25 |
| ZIP match | 0.15 |
| City + state match | 0.10 |
| Exact phone match (digits only) | 0.25 |
| Name similarity (edit ratio + token overlap) | up to 0.30 |

Exact phone matters when the CRM street is unusable: one facility's CRM
street is a PO Box, and name + city + ZIP + exact phone identify it so the
proposal updates the street instead of creating a duplicate account.

Website care labels are translated to the CRM's single-value `care_type`
vocabulary before comparing (Short-Term Rehabilitation & Nursing =
Skilled Nursing, Memory Support = Memory Care). A community offering
Assisted Living + Memory Support with `care_type` Assisted Living is not
flagged, because the schema cannot express both values.

Classifications: confident match (no proposal), match needing a field fix,
wrong parent (re-parent or CHOW, below), missing from CRM (create),
duplicate CRM copies (loser gets `duplicate_of_account` + Inactive),
ambiguous top-two (Needs Review), and Bellhaven-parent accounts no longer
on the website (Inactive + note; retained for billing history).

Scraper notes: the directory is paginated and clamps out-of-range pages,
and the newest community is linked only from the homepage (directory lists
34, homepage claims 35) - the scraper crawls both and dedupes by slug.

## CHOW (change of ownership) SOP

If a facility must move to a different parent:

- **Revenue history AND outstanding AR > 0:** the old account is left
  exactly as-is. A new account is created under Bellhaven, then
  `chow_current_account` on the old account is set to the new account's ID
  (the only field written on the old account).
- **Otherwise:** the existing account is re-parented directly.

## Daily schedule

`.github/workflows/daily.yml` (and `cron.example`) run `propose` daily so
new proposals land in the review queue. Scheduling only *proposes*;
a human still approves every write. The workflow is not live - it needs
the token stored as a repo secret to run against a real CRM.

## Layout

```
run.py                  CLI: scrape / inspect / propose / review / status
review_app.py           local review queue web app (127.0.0.1 only)
bellhaven/scraper.py    website crawler + detail-page parser
bellhaven/crm.py        API client, account normalization, dry-run client
bellhaven/matching.py   scoring, classification, CHOW decision
bellhaven/proposals.py  proposal store (idempotency) + approved execution
bellhaven/config.py     URLs, token-from-env, field-alias table
tests/                  unit tests (matching, CHOW, idempotency, scraper)
data/fixtures/          synthetic demo CRM + locations
data/sample_locations.json  real scrape output (35 locations)
```

## Schema note

The published OpenAPI document has no request/response schemas, so field
names are resolved through the alias table in `bellhaven/config.py`:
reads accept any known alias, writes reuse the key names the CRM itself
returned. The live sandbox uses `billing_street/city/state/zip`,
single-value `care_type`, `parent_name`, and `account_id`.
`python3 run.py inspect` prints the real field names, a sample account,
parent_name values, and top parents by child count. The Bellhaven parent
is identified by that child evidence, not by name alone, so a facility
with Bellhaven in its name cannot be mistaken for the corporate parent.
