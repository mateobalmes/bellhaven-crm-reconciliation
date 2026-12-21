"""Proposal persistence (idempotency) and approved-change execution.

Idempotency has two layers:
1. Proposal IDs are deterministic fingerprints, and decisions are stored
   separately. Regenerating proposals never resurrects an approved,
   rejected, or applied item as pending.
2. The matcher ignores accounts already marked duplicate_of_account or
   chow_current_account, so a second run after applying changes proposes
   nothing for facilities that are already corrected.
"""
import datetime
import json
import os

from . import config


def _path(name):
    return os.path.join(config.DATA_DIR, name)


def load_json(name, default):
    try:
        with open(_path(name)) as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(name, value):
    os.makedirs(config.DATA_DIR, exist_ok=True)
    tmp = _path(name) + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(value, fh, indent=2)
    os.replace(tmp, _path(name))  # atomic: a crash never corrupts state


class ProposalStore:
    def __init__(self, proposals_file="proposals.json",
                 decisions_file="decisions.json"):
        self.proposals_file = proposals_file
        self.decisions_file = decisions_file
        self.proposals = load_json(proposals_file, [])
        self.decisions = load_json(decisions_file, {})

    def merge(self, fresh):
        """Add new proposals; keep prior decisions. Returns count added."""
        known = {p["id"] for p in self.proposals}
        added = 0
        for proposal in fresh:
            decision = self.decisions.get(proposal["id"])
            if decision:  # already decided in an earlier run: never re-propose
                proposal["status"] = decision["status"]
                proposal["result"] = decision.get("result", "")
            if proposal["id"] not in known:
                self.proposals.append(proposal)
                added += 1
        self.save()
        return added

    def pending(self):
        return [p for p in self.proposals if p["status"] == "pending"]

    def decided(self):
        return [p for p in self.proposals if p["status"] != "pending"]

    def get(self, proposal_id):
        return next((p for p in self.proposals if p["id"] == proposal_id), None)

    def record_decision(self, proposal, status, result=""):
        proposal["status"] = status
        proposal["result"] = result
        proposal["decided_at"] = datetime.datetime.now(
            datetime.timezone.utc).isoformat()
        self.decisions[proposal["id"]] = {
            "status": status, "result": result,
            "decided_at": proposal["decided_at"], "title": proposal["title"],
        }
        self.save()

    def save(self):
        save_json(self.proposals_file, self.proposals)
        save_json(self.decisions_file, self.decisions)


def apply_proposal(proposal, client, accounts_by_id=None):
    """Execute one APPROVED proposal. Returns a human-readable result.

    Nothing in this codebase calls this without a reviewer clicking
    Approve in the review app.
    """
    kind, changes = proposal["type"], dict(proposal["changes"])
    accounts_by_id = accounts_by_id or {}
    account = accounts_by_id.get(proposal["account_id"],
                                 {"id": proposal["account_id"], "raw": {}})

    if kind == "create_account":
        created = client.create_account(changes)
        return f"Created account {created['id']} ({created['name']})"

    if kind == "chow_create_new":
        # SOP order matters: create the new account first, then point the
        # old account at it. The old account's parent/billing fields are
        # not touched; chow_current_account is the only field written.
        created = client.create_account(changes)
        client.update_account(account, {"chow_current_account": created["id"]})
        return (f"Created account {created['id']} under Bellhaven; set "
                f"chow_current_account on old account "
                f"{proposal['account_id']} (parent/revenue/AR untouched)")

    # update_fields, reparent, mark_duplicate, stale_parent_account,
    # needs_review: all are a single PATCH.
    updated = client.update_account(account, changes)
    return f"Updated account {updated['id']} ({updated['name']}): " \
           + ", ".join(sorted(changes))
