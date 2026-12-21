#!/usr/bin/env python3
"""Bellhaven CRM reconciliation CLI.

Typical real run (token from your workspace page, never committed):
    export BELLHAVEN_API_TOKEN=...        # paste it yourself
    python3 run.py inspect                # verify schema + parent account
    python3 run.py propose                # scrape + match -> review queue
    python3 run.py review                 # approve/reject in the browser

No-token demo with synthetic fixtures:
    python3 run.py propose --demo
    python3 run.py review --demo          # dry-run: nothing is written
"""
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bellhaven import config, matching, scraper
from bellhaven.crm import CrmClient, CrmError, normalize_account
from bellhaven.proposals import ProposalStore, load_json, save_json


def _load_fixtures():
    locations = load_json("fixtures/locations.json", [])
    raw = load_json("fixtures/crm_accounts.json", [])
    return locations, [normalize_account(a) for a in raw]


def cmd_scrape(args):
    locations = scraper.scrape_all()
    save_json("locations.json", locations)
    print(f"Scraped {len(locations)} locations -> data/locations.json")
    for loc in locations:
        print(f"  {loc['name']} — {loc['street']}, {loc['city']}, "
              f"{loc['state']} {loc['zip']} [{', '.join(loc['care_offerings'])}]")
    return 0


def cmd_inspect(args):
    """Verify the undocumented schema against your sandbox before proposing."""
    client = CrmClient()
    print("GET /me ->", json.dumps(client.me())[:300])
    accounts = client.list_accounts()
    print(f"Accounts fetched: {len(accounts)}")
    if accounts:
        print("Raw field names on first account:",
              sorted(accounts[0]["raw"].keys()))
        print("Sample raw account:",
              json.dumps(accounts[0]["raw"], default=str)[:1200])
    parent = matching.find_parent(accounts)
    if parent:
        print(f"Bellhaven parent: {parent['name']} (id {parent['id']})")
        children = [a for a in accounts if a["parent_id"] == parent["id"]]
        print(f"Accounts currently under it: {len(children)}")
    else:
        print("WARNING: no Bellhaven parent identified with confidence. "
              "Do not run propose yet; share the diagnostics below.")
    # Diagnostics: who do accounts actually point at as parent?
    parent_names = collections.Counter(
        a.get("parent_name") or "(blank)" for a in accounts)
    print("parent_name values:", dict(parent_names.most_common(10)))
    by_id = {a["id"]: a for a in accounts}
    child_counts = collections.Counter(
        a["parent_id"] for a in accounts if a["parent_id"])
    print("Top parents by child count:")
    for pid, count in child_counts.most_common(10):
        owner = by_id.get(pid)
        print(f"  {count:3d} children -> "
              f"{owner['name'] if owner else '(not in account list)'} "
              f"(id {pid})")
    bellhaven_named = [a for a in accounts
                       if "bellhaven" in a["name"].lower()]
    print(f"Accounts with Bellhaven in name: {len(bellhaven_named)}")
    for a in bellhaven_named[:40]:
        print(f"  {a['name']} | id {a['id']} | parent_id "
              f"{a['parent_id'] or '(none)'} | parent_name "
              f"{a.get('parent_name') or '(blank)'} | status {a['status']}")
    save_json("accounts_snapshot.json", [a["raw"] for a in accounts])
    print("Snapshot saved to data/accounts_snapshot.json (no token in it).")
    return 0


def cmd_propose(args):
    if args.demo:
        locations, accounts = _load_fixtures()
        store = ProposalStore("demo_proposals.json", "demo_decisions.json")
    else:
        locations = scraper.scrape_all()
        save_json("locations.json", locations)
        accounts = CrmClient().list_accounts()
        save_json("accounts_snapshot.json", [a["raw"] for a in accounts])
        store = ProposalStore()

    proposals, report = matching.classify(locations, accounts)
    added = store.merge(proposals)
    counts = collections.Counter(r["classification"] for r in report)
    print(f"Locations: {len(locations)} | CRM accounts: {len(accounts)}")
    for name, count in sorted(counts.items()):
        print(f"  {name}: {count}")
    print(f"Proposals generated: {len(proposals)} ({added} new, "
          f"{len(store.pending())} pending review, "
          f"{len(store.decided())} already decided)")
    save_json("demo_report.json" if args.demo else "report.json", report)
    print("Next: python3 run.py review" + (" --demo" if args.demo else ""))
    return 0


def cmd_review(args):
    if args.demo:
        _, accounts = _load_fixtures()
        store = ProposalStore("demo_proposals.json", "demo_decisions.json")
        dry_run = True
    else:
        accounts = CrmClient().list_accounts()  # also verifies the token
        store = ProposalStore()
        dry_run = args.dry_run
    if not store.proposals:
        print("No proposals yet. Run `python3 run.py propose"
              + (" --demo" if args.demo else "") + "` first.")
        return 1
    from review_app import serve
    serve(store, dry_run=dry_run, port=args.port, accounts=accounts)
    return 0


def cmd_status(args):
    store = ProposalStore("demo_proposals.json", "demo_decisions.json") \
        if args.demo else ProposalStore()
    counts = collections.Counter(p["status"] for p in store.proposals)
    print("Proposals:", dict(counts) or "none yet")
    for p in store.decided():
        print(f"  [{p['status']}] {p['title']} — {p.get('result', '')}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("scrape")
    sub.add_parser("inspect")
    p = sub.add_parser("propose"); p.add_argument("--demo", action="store_true")
    p = sub.add_parser("review")
    p.add_argument("--demo", action="store_true")
    p.add_argument("--dry-run", action="store_true",
                   help="record approvals and show intended API calls, write nothing")
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("status"); p.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    handler = {"scrape": cmd_scrape, "inspect": cmd_inspect,
               "propose": cmd_propose, "review": cmd_review,
               "status": cmd_status}[args.command]
    try:
        return handler(args)
    except CrmError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
