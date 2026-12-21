"""Matching + classification engine.

For every website location we score every CRM account (35 x ~120 is tiny,
so no blocking/indexing cleverness is needed) and classify the outcome.
Address evidence outweighs name evidence: facilities get rebranded when
bought, but the building does not move. Every proposal carries the
evidence strings a reviewer needs to approve or reject it confidently.
"""
import difflib
import hashlib
import json
import re

from . import config

MATCH_THRESHOLD = 0.62      # best score needed to call it the same facility
STRONG_THRESHOLD = 0.80     # second account this strong => duplicate, not ambiguity
AMBIGUITY_MARGIN = 0.07     # top two closer than this => human must decide

_SUFFIXES = {"st": "street", "street": "street", "ave": "avenue", "avenue": "avenue",
             "rd": "road", "road": "road", "ln": "lane", "lane": "lane",
             "dr": "drive", "drive": "drive", "blvd": "boulevard",
             "ct": "court", "court": "court", "hwy": "highway",
             "n": "north", "s": "south", "e": "east", "w": "west",
             "ne": "northeast", "nw": "northwest", "se": "southeast", "sw": "southwest"}
_NAME_STOP = {"the", "of", "at", "and", "senior", "living", "care", "center",
              "centre", "healthcare", "rehabilitation", "nursing", "community"}


def norm_text(value):
    return re.sub(r"[^a-z0-9 ]", " ", (value or "").lower()).split()


def norm_street(value):
    return " ".join(_SUFFIXES.get(t, t) for t in norm_text(value))


def street_number(value):
    m = re.match(r"\s*(\d+)", value or "")
    return m.group(1) if m else ""


def name_tokens(value):
    return {t for t in norm_text(value) if t not in _NAME_STOP}


def _name_similarity(a, b):
    ratio = difflib.SequenceMatcher(None, " ".join(norm_text(a)),
                                    " ".join(norm_text(b))).ratio()
    ta, tb = name_tokens(a), name_tokens(b)
    jaccard = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    return max(ratio, jaccard)


def score_pair(location, account):
    """Return (score 0..1, evidence list) for one location/account pair."""
    evidence, score = [], 0.0

    same_zip = location["zip"] and location["zip"][:5] == (account["zip"] or "")[:5]
    same_city = location["city"].lower() == (account["city"] or "").lower()
    same_state = location["state"].upper() == (account["state"] or "").upper()
    loc_street, acct_street = norm_street(location["street"]), norm_street(account["street"])
    same_number = street_number(location["street"]) and \
        street_number(location["street"]) == street_number(account["street"])
    street_sim = difflib.SequenceMatcher(None, loc_street, acct_street).ratio() \
        if loc_street and acct_street else 0.0

    if loc_street and loc_street == acct_street:
        score += 0.45
        evidence.append(f"street address matches exactly ({location['street']})")
    elif same_number and street_sim >= 0.75:
        score += 0.38
        evidence.append(f"street address nearly matches "
                        f"({location['street']} vs {account['street']})")
    elif same_number and same_zip:
        score += 0.25
        evidence.append(f"same street number and ZIP "
                        f"({location['street']} vs {account['street']})")

    if same_zip:
        score += 0.15
        evidence.append(f"ZIP matches ({location['zip']})")
    if same_city and same_state:
        score += 0.10
        evidence.append(f"city/state match ({location['city']}, {location['state']})")
    elif same_state:
        score += 0.03

    # Exact phone is strong corroboration when the CRM street is a PO Box
    # or otherwise unusable (e.g. Ashtabula: same name/city/ZIP/phone,
    # CRM street is "PO Box 517"). Digits only, so formatting cannot hide it.
    loc_phone = re.sub(r"\D", "", location.get("phone") or "")
    acct_phone = re.sub(r"\D", "", account.get("phone") or "")
    if loc_phone and loc_phone == acct_phone:
        score += 0.25
        evidence.append(f"phone matches exactly ({location['phone']})")

    name_sim = _name_similarity(location["name"], account["name"])
    score += 0.30 * name_sim
    if name_sim >= 0.95:
        evidence.append(f"name matches ({account['name']})")
    elif name_sim >= 0.6:
        evidence.append(f"name is similar ({account['name']} vs {location['name']})")
    elif name_sim < 0.35 and score >= MATCH_THRESHOLD:
        evidence.append(f"name differs completely ({account['name']} vs "
                        f"{location['name']}) - likely a rebrand; address carries the match")

    return min(score, 1.0), evidence


def find_parent(accounts):
    """Locate the Bellhaven parent account (override via env if needed).

    The corporate parent is identified by evidence, not name alone: many
    facility accounts point at it via parent_id / parent_name. A facility
    that merely has "Bellhaven" in its name and no parent of its own must
    never win over the account that actually has children.
    """
    if config.PARENT_ID_OVERRIDE:
        for a in accounts:
            if a["id"] == config.PARENT_ID_OVERRIDE:
                return a
    by_id = {a["id"]: a for a in accounts}
    child_counts = {}
    for a in accounts:
        if a["parent_id"]:
            child_counts[a["parent_id"]] = child_counts.get(a["parent_id"], 0) + 1

    # Strongest signal: children whose parent_name says Bellhaven.
    bellhaven_child_parents = {}
    for a in accounts:
        if a["parent_id"] and "bellhaven" in (a.get("parent_name") or "").lower():
            bellhaven_child_parents[a["parent_id"]] = \
                bellhaven_child_parents.get(a["parent_id"], 0) + 1
    if bellhaven_child_parents:
        best_id = max(bellhaven_child_parents, key=bellhaven_child_parents.get)
        if best_id in by_id:
            return by_id[best_id]

    candidates = [a for a in accounts
                  if "bellhaven" in a["name"].lower()
                  and not a["duplicate_of_account"]]
    if not candidates:
        return None
    # Prefer: exact corporate name, then most children, then parent-less.
    candidates.sort(key=lambda a: (
        a["name"].strip().lower() != config.PARENT_NAME.lower(),
        -child_counts.get(a["id"], 0),
        bool(a["parent_id"]),
    ))
    best = candidates[0]
    # A name match with zero children while another Bellhaven-named account
    # has children is a facility, not the parent; child count already
    # handles that. But if nobody has children and no exact name exists,
    # refuse to guess: inspect must surface this instead of proposing
    # against a facility.
    if (best["name"].strip().lower() != config.PARENT_NAME.lower()
            and child_counts.get(best["id"], 0) == 0):
        return None
    return best


def chow_decision(account):
    """CHOW SOP: returns 'create_new' or 'reparent'.

    Revenue history AND outstanding AR > 0 means the old account keeps its
    parent and billing history untouched; a new account is created under
    the correct parent and linked via chow_current_account.
    """
    if account["lifetime_revenue"] > 0 and account["outstanding_ar"] > 0:
        return "create_new"
    return "reparent"


def _proposal_id(kind, slug, account_id, changes):
    fingerprint = json.dumps([kind, slug, account_id, changes], sort_keys=True,
                             default=str)
    return hashlib.sha1(fingerprint.encode()).hexdigest()[:16]


def _make(kind, title, location, account, confidence, evidence, changes,
          extra=None):
    proposal = {
        "id": _proposal_id(kind, location["slug"] if location else "",
                           account["id"] if account else "", changes),
        "type": kind,
        "title": title,
        "location": location,
        "account_id": account["id"] if account else "",
        "account_name": account["name"] if account else "",
        "account_snapshot": {k: account[k] for k in
                             ("name", "parent_id", "status", "street", "city",
                              "state", "zip", "lifetime_revenue",
                              "outstanding_ar")} if account else {},
        "confidence": round(confidence, 3),
        "evidence": evidence,
        "changes": changes,
        "status": "pending",
    }
    if extra:
        proposal.update(extra)
    return proposal


# Website care labels vs the CRM's single-value care_type vocabulary.
# Verified against the live sandbox: care_type is one of Skilled Nursing /
# Assisted Living / Memory Care / Independent Living, while the website
# lists one or more offerings per community. Mapping first prevents a
# queue full of false "fixes" (Short-Term Rehabilitation & Nursing IS
# Skilled Nursing; Memory Support IS Memory Care) and prevents writing a
# list into a single-value field.
CARE_TYPE_MAP = {
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "rehabilitation & nursing": "Skilled Nursing",
    "rehab & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "independent living": "Independent Living",
}


def mapped_care_types(offerings):
    """Website offerings translated to CRM care_type values, order kept."""
    mapped = []
    for offering in offerings or []:
        value = CARE_TYPE_MAP.get(str(offering).strip().lower(),
                                  str(offering).strip())
        if value and value not in mapped:
            mapped.append(value)
    return mapped


def primary_care_type(location):
    """Single care_type to write on a newly created account."""
    mapped = mapped_care_types(location.get("care_offerings"))
    return mapped[0] if mapped else ""


def _field_diffs(location, account):
    """Stale-field corrections for an already-correctly-parented match."""
    diffs, notes = {}, []
    if " ".join(norm_text(location["name"])) != " ".join(norm_text(account["name"])):
        diffs["name"] = location["name"]
        notes.append(f"name is outdated: CRM '{account['name']}' -> website "
                     f"'{location['name']}'")
    for field in ("street", "city", "state", "zip", "phone"):
        web, crm = location.get(field, ""), account.get(field, "")
        same = norm_street(web) == norm_street(crm) if field == "street" \
            else str(web).strip().lower() == str(crm).strip().lower()
        if web and not same:
            diffs[field] = web
            notes.append(f"{field}: CRM '{crm or '(blank)'}' -> website '{web}'")
    # care_type is single-value in the CRM. Only propose a change when the
    # CRM value is not one of the website's mapped offerings; a community
    # offering Assisted Living + Memory Support whose CRM care_type is
    # Assisted Living is correct as far as the schema can express.
    mapped = mapped_care_types(location.get("care_offerings"))
    current_care = account["care_offerings"][0] if account["care_offerings"] else ""
    if mapped and current_care not in mapped:
        diffs["care_offerings"] = mapped[0]
        notes.append(f"care_type: CRM '{current_care or '(blank)'}' is not "
                     f"among website offerings {location['care_offerings']} "
                     f"(mapped: {mapped}) -> '{mapped[0]}'")
    if account["status"] and account["status"].lower() != "active":
        diffs["status"] = "Active"
        notes.append(f"status is '{account['status']}' but facility is listed "
                     f"on the website -> Active")
    return diffs, notes


def _survivor_key(account, parent_id):
    """Rank duplicate copies: correct parent, Active, revenue, completeness."""
    completeness = sum(bool(account[f]) for f in
                       ("street", "city", "zip", "phone", "care_offerings"))
    return (account["parent_id"] == parent_id,
            account["status"].lower() == "active",
            account["lifetime_revenue"] > 0,
            completeness)


def classify(locations, accounts, parent=None):
    """Return (proposals, report_rows). Pure function: no I/O, unit-tested."""
    parent = parent or find_parent(accounts)
    if parent is None:
        raise ValueError("Could not find the Bellhaven parent account. "
                         "Run `run.py inspect` and set BELLHAVEN_PARENT_ID.")
    parent_id = parent["id"]

    # Accounts already resolved by a previous run must not be re-proposed.
    live = [a for a in accounts if a["id"] != parent_id
            and not a["duplicate_of_account"] and not a["chow_current_account"]]
    matched_account_ids, proposals, report = set(), [], []

    for location in locations:
        scored = sorted(((score_pair(location, a), a) for a in live),
                        key=lambda pair: pair[0][0], reverse=True)
        (best_score, best_evidence), best = scored[0] if scored else ((0, []), None)
        second_score = scored[1][0][0] if len(scored) > 1 else 0.0
        second = scored[1][1] if len(scored) > 1 else None

        if best is None or best_score < MATCH_THRESHOLD:
            changes = {k: location[k] for k in
                       ("name", "street", "city", "state", "zip", "phone")}
            changes["care_offerings"] = primary_care_type(location)
            changes.update({"parent_id": parent_id, "status": "Active",
                            "note": "Created from Bellhaven website listing; "
                                    "no matching CRM account found."})
            proposals.append(_make(
                "create_account",
                f"Create CRM account for {location['name']} (not in CRM)",
                location, None, 1.0 - best_score,
                [f"best CRM candidate scored {best_score:.2f} "
                 f"(< {MATCH_THRESHOLD} threshold)"] + best_evidence, changes))
            report.append({"slug": location["slug"], "classification": "missing_from_crm",
                           "account_id": "", "score": round(best_score, 3)})
            continue

        matched_account_ids.add(best["id"])

        # Every additional strong account for the same building is a
        # duplicate copy. There can be more than two copies (Monroe had
        # three), so propose a duplicate mark for each extra account,
        # not just the runner-up.
        strong = [(score, account) for (score, _ev), account in scored
                  if score >= STRONG_THRESHOLD]
        if len(strong) > 1:
            survivor = max((account for _score, account in strong),
                           key=lambda a: _survivor_key(a, parent_id))
            for score, loser in strong:
                if loser["id"] == survivor["id"]:
                    continue
                matched_account_ids.add(loser["id"])
                proposals.append(_make(
                    "mark_duplicate",
                    f"Mark '{loser['name']}' as duplicate of "
                    f"'{survivor['name']}'",
                    location, loser, score,
                    [f"{len(strong)} CRM accounts match {location['name']} "
                     f"(this copy scored {score:.2f})",
                     f"survivor chosen for correct parent / Active status / "
                     f"revenue history / completeness"],
                    {"duplicate_of_account": survivor["id"],
                     "status": "Inactive",
                     "note": f"Duplicate of account {survivor['id']} "
                             f"({survivor['name']}); same facility as website "
                             f"listing {location['name']}."}))
            best = survivor  # continue classifying the surviving copy below

        elif second is not None and best_score - second_score < AMBIGUITY_MARGIN \
                and second_score >= MATCH_THRESHOLD:
            matched_account_ids.add(second["id"])
            proposals.append(_make(
                "needs_review",
                f"Ambiguous match for {location['name']}: "
                f"'{best['name']}' vs '{second['name']}'",
                location, best, best_score,
                best_evidence + [f"runner-up '{second['name']}' scored "
                                 f"{second_score:.2f}, within "
                                 f"{AMBIGUITY_MARGIN} of the best match"],
                {"status": "Needs Review",
                 "note": f"Ambiguous website match for {location['name']}; "
                         f"also resembles account {second['id']} "
                         f"({second['name']}). Human review required."}))
            report.append({"slug": location["slug"], "classification": "ambiguous",
                           "account_id": best["id"], "score": round(best_score, 3)})
            continue

        if best["parent_id"] != parent_id:
            decision = chow_decision(best)
            evidence = best_evidence + [
                f"parent is '{best['parent_id'] or '(none)'}', not Bellhaven "
                f"({parent_id})",
                f"lifetime_revenue=${best['lifetime_revenue']:,.2f}, "
                f"outstanding_ar=${best['outstanding_ar']:,.2f}"]
            if decision == "create_new":
                changes = {k: location[k] for k in
                           ("name", "street", "city", "state", "zip", "phone")}
                changes["care_offerings"] = primary_care_type(location)
                changes.update({"parent_id": parent_id, "status": "Active",
                                "note": f"CHOW: current account for facility "
                                        f"formerly tracked as {best['name']} "
                                        f"(account {best['id']}) under its "
                                        f"previous parent."})
                proposals.append(_make(
                    "chow_create_new",
                    f"CHOW: create new Bellhaven account for {location['name']}; "
                    f"leave '{best['name']}' untouched and link it",
                    location, best, best_score,
                    evidence + ["CHOW SOP: revenue history AND outstanding AR "
                                "> 0, so the old account must not be "
                                "re-parented; create new + set "
                                "chow_current_account on the old account"],
                    changes))
                classification = "wrong_parent_chow"
            else:
                diffs, notes = _field_diffs(location, best)
                changes = {"parent_id": parent_id, **diffs}
                proposals.append(_make(
                    "reparent",
                    f"Move '{best['name']}' under Bellhaven parent",
                    location, best, best_score,
                    evidence + ["CHOW SOP: no revenue history or no "
                                "outstanding AR, so direct re-parenting is "
                                "allowed"] + notes, changes))
                classification = "wrong_parent_reparent"
            report.append({"slug": location["slug"], "classification": classification,
                           "account_id": best["id"], "score": round(best_score, 3)})
            continue

        diffs, notes = _field_diffs(location, best)
        if diffs:
            proposals.append(_make(
                "update_fields",
                f"Fix stale fields on '{best['name']}'",
                location, best, best_score, best_evidence + notes, diffs))
            classification = "match_needs_fix"
        else:
            classification = "confident_match"
        report.append({"slug": location["slug"], "classification": classification,
                       "account_id": best["id"], "score": round(best_score, 3)})

    # CRM accounts under Bellhaven that the website no longer lists.
    for account in live:
        if account["parent_id"] == parent_id \
                and account["id"] not in matched_account_ids \
                and account["status"].lower() != "inactive":
            proposals.append(_make(
                "stale_parent_account",
                f"'{account['name']}' is under Bellhaven but not on the website",
                None, account, 0.9,
                ["account sits under the Bellhaven parent but matches no "
                 "current website listing; likely sold, closed, or "
                 "de-branded",
                 f"lifetime_revenue=${account['lifetime_revenue']:,.2f}, "
                 f"outstanding_ar=${account['outstanding_ar']:,.2f} "
                 f"(kept for billing history; no delete exists)"],
                {"status": "Inactive",
                 "note": "No longer listed on the Bellhaven website; marked "
                         "Inactive pending confirmation of sale/closure. "
                         "Account retained for revenue/AR history."}))
            report.append({"slug": "", "classification": "stale_in_crm",
                           "account_id": account["id"], "score": 0})

    return proposals, report
