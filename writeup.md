# Writeup

**Time spent:** About 1.5 hours focused (2 hours 20 minutes elapsed, including setup and recording retakes)
**Demo video:** https://www.loom.com/share/6f024e6acd3845519cad9214f7e275ce

## Approach

The pipeline is scrape, match, review, apply, in dependency-free Python.
The scraper crawls the paginated directory and the homepage (Findlay is
linked only from a homepage notice; the directory lists 34 of the claimed
35), then parses each detail page for name, address, care offerings,
administrator, and phone.

Matching scores every website location against every CRM account, with
address evidence weighted above name evidence: facilities get rebranded
when bought and sold, but the building does not move. Street suffixes and
directionals are normalized, exact phone is strong corroboration, and
website care labels are translated to the CRM's `care_type` vocabulary
before comparing. Each location is classified as a confident match, a
field fix, wrong-parent, missing, duplicated, or ambiguous; accounts
under the Bellhaven parent that no longer appear on the website are
flagged stale. Every proposal shows its evidence, and nothing writes to
the CRM without an approval click.

CHOW handling follows the SOP exactly: revenue history plus outstanding
AR means the old account stays untouched, a new account is created under
Bellhaven, and `chow_current_account` links old to new. Otherwise the
account is re-parented directly. Duplicates use `duplicate_of_account`
plus Inactive. Re-runs are idempotent: deterministic proposal IDs,
persisted decisions, and already-resolved accounts ignored, so the daily
run only surfaces genuinely new changes.

## AI use

I directed an AI assistant to build the system, then checked its work
before approving anything. Inspecting the live sandbox caught the real
schema (`billing_*` fields, single-value `care_type`, `parent_name`) and
a parent-detection error. Auditing the first queue caught care-label
false positives and a PO Box facility that matched on name, city, ZIP,
and exact phone instead of being recreated. The corrected run produced
33 proposals: 15 field fixes, 4 missing, 4 direct re-parents, 2 CHOW
cases (Marietta and Tiffin), 5 duplicates, and 3 stale accounts, with 10
confident matches needing no change. Seventeen unit tests cover CHOW,
duplicates, idempotency, scraper traps, care mapping, and the PO Box
match. I rehearsed approvals in dry-run, inspecting the exact API calls,
before applying anything. After approving the queue, a re-run surfaced a
third Monroe copy hidden behind the second duplicate; I approved that
mark too and fixed the matcher to propose every extra copy at once.
Final state: 32 applied, 2 cosmetic renames rejected, 0 pending on
re-run. No LLM calls run inside the pipeline.

## What I would build next

Bulk-approve for high-confidence proposals, contact reconciliation using
website administrators, an audit log export for RevOps, and alerting when
the daily run finds a wrong-parent facility with outstanding AR, where a
careless merge would corrupt billing history.
