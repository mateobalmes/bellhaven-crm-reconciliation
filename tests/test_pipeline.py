"""Unit tests: matching, CHOW SOP, duplicates, idempotency, scraper parsing.

Run: python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bellhaven import config, matching, scraper
from bellhaven.crm import DryRunClient, normalize_account
from bellhaven.proposals import ProposalStore, apply_proposal

FIXTURES = os.path.join(config.DATA_DIR, "fixtures")


def load_fixtures():
    with open(os.path.join(FIXTURES, "locations.json")) as fh:
        locations = json.load(fh)
    with open(os.path.join(FIXTURES, "crm_accounts.json")) as fh:
        accounts = [normalize_account(a) for a in json.load(fh)]
    return locations, accounts


class ClassificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.locations, cls.accounts = load_fixtures()
        cls.proposals, cls.report = matching.classify(cls.locations, cls.accounts)
        cls.by_type = {}
        for p in cls.proposals:
            cls.by_type.setdefault(p["type"], []).append(p)
        cls.classification = {r["slug"]: r["classification"]
                              for r in cls.report if r["slug"]}

    def test_clean_match_proposes_nothing(self):
        self.assertEqual(self.classification["bellhaven-of-maplewood"],
                         "confident_match")

    def test_outdated_name_is_update(self):
        self.assertEqual(self.classification["bellhaven-of-wooster"],
                         "match_needs_fix")
        update = self.by_type["update_fields"][0]
        self.assertEqual(update["changes"]["name"], "Bellhaven of Wooster")

    def test_wrong_parent_no_revenue_reparents_directly(self):
        # Saline: revenue 0, AR > 0 -> direct re-parent allowed.
        self.assertEqual(self.classification["bellhaven-of-saline"],
                         "wrong_parent_reparent")

    def test_wrong_parent_no_ar_reparents_directly(self):
        # Amberly: revenue > 0, AR 0 -> direct re-parent allowed.
        self.assertEqual(self.classification["amberly-manor"],
                         "wrong_parent_reparent")

    def test_chow_create_new_when_revenue_and_ar(self):
        # Goshen: revenue and AR both > 0 -> never re-parent the old account.
        self.assertEqual(self.classification["bellhaven-of-goshen"],
                         "wrong_parent_chow")
        chow = self.by_type["chow_create_new"][0]
        self.assertEqual(chow["account_id"], "acct-goshen-old")
        self.assertEqual(chow["changes"]["parent_id"], "acct-bellhaven-parent")

    def test_missing_location_creates_account(self):
        self.assertEqual(self.classification["bellhaven-meadows-of-findlay"],
                         "missing_from_crm")
        create = self.by_type["create_account"][0]
        self.assertEqual(create["changes"]["parent_id"], "acct-bellhaven-parent")
        self.assertEqual(create["changes"]["zip"], "45840")

    def test_duplicate_marked_with_survivor(self):
        dup = self.by_type["mark_duplicate"][0]
        self.assertEqual(dup["account_id"], "acct-chesterton-dup")
        self.assertEqual(dup["changes"]["duplicate_of_account"], "acct-chesterton")
        self.assertEqual(dup["changes"]["status"], "Inactive")

    def test_three_copies_propose_two_duplicate_marks(self):
        # Monroe regression: a third copy must not hide behind the second.
        locations, accounts = load_fixtures()
        third = dict(next(a for a in accounts
                          if a["id"] == "acct-chesterton-dup"))
        third["id"] = "acct-chesterton-third"
        third["name"] = "Cedar Trail of Chesterton"
        proposals, _report = matching.classify(locations, accounts + [third])
        dups = [p for p in proposals if p["type"] == "mark_duplicate"]
        self.assertEqual({p["account_id"] for p in dups},
                         {"acct-chesterton-dup", "acct-chesterton-third"})
        self.assertTrue(all(
            p["changes"]["duplicate_of_account"] == "acct-chesterton"
            for p in dups))

    def test_stale_bellhaven_account_flagged(self):
        stale = self.by_type["stale_parent_account"][0]
        self.assertEqual(stale["account_id"], "acct-closedville")
        self.assertEqual(stale["changes"]["status"], "Inactive")

    def test_already_resolved_duplicate_ignored(self):
        self.assertFalse(any(p["account_id"] == "acct-already-duplicate"
                             for p in self.proposals))


class RealSchemaTest(unittest.TestCase):
    """Regressions from the live sandbox schema (billing_*, care_type)."""

    def test_care_labels_map_to_crm_vocabulary(self):
        self.assertEqual(
            matching.mapped_care_types(
                ["Short-Term Rehabilitation & Nursing", "Memory Support"]),
            ["Skilled Nursing", "Memory Care"])
        self.assertEqual(
            matching.primary_care_type(
                {"care_offerings": ["Assisted Living", "Memory Support"]}),
            "Assisted Living")

    def test_po_box_account_matches_on_name_city_zip_phone(self):
        location = {"slug": "x", "name": "Bellhaven of Ashtabula",
                    "street": "3156 W Prospect Rd", "city": "Ashtabula",
                    "state": "OH", "zip": "44004",
                    "phone": "(260) 440-4975",
                    "care_offerings": ["Short-Term Rehabilitation & Nursing"]}
        account = normalize_account({
            "account_id": "a1", "name": "Bellhaven of Ashtabula",
            "parent_id": "p1", "billing_street": "PO Box 517",
            "billing_city": "Ashtabula", "billing_state": "OH",
            "billing_zip": "44004", "care_type": "Skilled Nursing",
            "phone": "(260) 440-4975", "status": "Active"})
        score, evidence = matching.score_pair(location, account)
        self.assertGreaterEqual(score, matching.MATCH_THRESHOLD)
        self.assertTrue(any("phone matches" in e for e in evidence))
        diffs, _ = matching._field_diffs(location, account)
        self.assertEqual(diffs, {"street": "3156 W Prospect Rd"})


class ChowApplyTest(unittest.TestCase):
    def test_chow_apply_creates_then_links_only(self):
        locations, accounts = load_fixtures()
        proposals, _ = matching.classify(locations, accounts)
        chow = next(p for p in proposals if p["type"] == "chow_create_new")
        client = DryRunClient()
        result = apply_proposal(chow, client,
                                {a["id"]: a for a in accounts})
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0][0], "POST /accounts")
        self.assertEqual(client.calls[1][0], "PATCH /accounts/acct-goshen-old")
        # The ONLY field written on the old account is the CHOW link.
        self.assertEqual(set(client.calls[1][1]), {"chow_current_account"})
        self.assertIn("untouched", result)

    def test_chow_decision_matrix(self):
        base = {"lifetime_revenue": 0, "outstanding_ar": 0}
        self.assertEqual(matching.chow_decision(base), "reparent")
        self.assertEqual(matching.chow_decision(
            {**base, "lifetime_revenue": 1}), "reparent")
        self.assertEqual(matching.chow_decision(
            {**base, "outstanding_ar": 1}), "reparent")
        self.assertEqual(matching.chow_decision(
            {"lifetime_revenue": 1, "outstanding_ar": 1}), "create_new")


class IdempotencyTest(unittest.TestCase):
    def test_decided_proposals_never_reproposed_as_pending(self):
        locations, accounts = load_fixtures()
        proposals, _ = matching.classify(locations, accounts)
        with tempfile.TemporaryDirectory() as tmp:
            old = config.DATA_DIR
            config.DATA_DIR = tmp
            try:
                store = ProposalStore()
                store.merge([dict(p) for p in proposals])
                first = store.pending()[0]
                store.record_decision(first, "rejected", "no")
                # Regenerate from scratch (next day's run).
                fresh, _ = matching.classify(locations, accounts)
                store2 = ProposalStore()
                added = store2.merge(fresh)
                self.assertEqual(added, 0)
                decided = {p["id"]: p["status"] for p in store2.proposals}
                self.assertEqual(decided[first["id"]], "rejected")
                self.assertNotIn(first["id"],
                                 {p["id"] for p in store2.pending()})
            finally:
                config.DATA_DIR = old


class ScraperParseTest(unittest.TestCase):
    DETAIL = """<html><body><h1>Bellhaven Meadows of Findlay</h1>
    <dl class="detail">
      <dt>Address</dt><dd>1800 N Blanchard St<br>Findlay, OH 45840</dd>
      <dt>Care Offerings</dt><dd><span class="badge">Assisted Living</span>
      <span class="badge">Memory Support</span></dd>
      <dt>Administrator</dt><dd>Sam Pruitt</dd>
      <dt>Phone</dt><dd>(231) 533-2969</dd>
    </dl></body></html>"""

    def test_parse_detail(self):
        loc = scraper.parse_detail("bellhaven-meadows-of-findlay", self.DETAIL)
        self.assertEqual(loc["name"], "Bellhaven Meadows of Findlay")
        self.assertEqual(loc["street"], "1800 N Blanchard St")
        self.assertEqual((loc["city"], loc["state"], loc["zip"]),
                         ("Findlay", "OH", "45840"))
        self.assertEqual(loc["care_offerings"],
                         ["Assisted Living", "Memory Support"])

    def test_discovery_includes_homepage_only_community(self):
        pages = {
            "https://x.test/": '<a href="/communities/only-on-home">new</a>',
            "https://x.test/communities?page=1":
                '<a href="/communities/alpha">a</a>',
            "https://x.test/communities?page=2":
                '<a href="/communities/alpha">clamped repeat</a>',
        }
        slugs = scraper.discover_slugs("https://x.test", fetch_fn=pages.__getitem__)
        self.assertEqual(slugs, ["only-on-home", "alpha"])


if __name__ == "__main__":
    unittest.main()
