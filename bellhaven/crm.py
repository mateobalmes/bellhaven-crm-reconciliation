"""CRM sandbox API client (stdlib only) plus account normalization.

Writes only ever happen through apply_proposal() in proposals.py, after a
human approves in the review app. This module just moves bytes.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from . import config


class CrmError(RuntimeError):
    pass


def _field(raw, canonical, default=None):
    for alias in config.FIELD_ALIASES[canonical]:
        if alias in raw and raw[alias] not in (None, ""):
            return raw[alias]
    return default


def _as_list(value):
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).replace(";", ",").split(",") if v.strip()]


def _as_float(value):
    try:
        return float(str(value).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def normalize_account(raw):
    """Map a raw API account to canonical field names; keep raw for writes."""
    return {
        "id": str(_field(raw, "id", "")),
        "name": _field(raw, "name", "") or "",
        "parent_id": str(_field(raw, "parent_id", "") or ""),
        "parent_name": _field(raw, "parent_name", "") or "",
        "status": _field(raw, "status", "") or "",
        "note": _field(raw, "note", "") or "",
        "street": _field(raw, "street", "") or "",
        "city": _field(raw, "city", "") or "",
        "state": _field(raw, "state", "") or "",
        "zip": str(_field(raw, "zip", "") or ""),
        "phone": _field(raw, "phone", "") or "",
        "care_offerings": _as_list(_field(raw, "care_offerings")),
        "lifetime_revenue": _as_float(_field(raw, "lifetime_revenue", 0)),
        "outstanding_ar": _as_float(_field(raw, "outstanding_ar", 0)),
        "duplicate_of_account": str(_field(raw, "duplicate_of_account", "") or ""),
        "chow_current_account": str(_field(raw, "chow_current_account", "") or ""),
        "account_type": _field(raw, "account_type", "") or "",
        "raw": raw,
    }


def write_payload(changes, raw=None):
    """Translate canonical changes to the CRM's own key names.

    If the account we are patching came back with e.g. "zip_code", write
    "zip_code"; otherwise use the canonical first alias.
    """
    payload = {}
    for canonical, value in changes.items():
        aliases = config.FIELD_ALIASES.get(canonical, [canonical])
        key = next((a for a in aliases if raw and a in raw), aliases[0])
        payload[key] = value
    return payload


class CrmClient:
    def __init__(self, token=None, api_base=None):
        self.token = token if token is not None else config.api_token()
        self.api_base = (api_base or config.API_BASE).rstrip("/")
        if not self.token:
            raise CrmError(
                "No API token. Set BELLHAVEN_API_TOKEN in your environment "
                "(copy it from your workspace page). Never commit it."
            )

    def _request(self, method, path, body=None, params=None):
        url = self.api_base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read().decode("utf-8", "replace")
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            raise CrmError(f"{method} {path} -> HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise CrmError(f"{method} {path} failed: {e.reason}") from e

    def me(self):
        return self._request("GET", "/me")

    def list_accounts(self):
        """Fetch all accounts, following pagination defensively.

        The list response shape is undocumented, so accept a bare list or a
        dict wrapping one under items/results/accounts/data.
        """
        accounts, page = [], 1
        while page <= 50:
            resp = self._request("GET", "/accounts",
                                 params={"page": page, "page_size": 100})
            if isinstance(resp, list):
                batch = resp
            else:
                batch = next((resp[k] for k in ("items", "results", "accounts", "data")
                              if isinstance(resp.get(k), list)), [])
            if not batch:
                break
            accounts.extend(normalize_account(a) for a in batch)
            total = resp.get("total") if isinstance(resp, dict) else None
            if total is not None and len(accounts) >= int(total):
                break
            if len(batch) < 100:
                break
            page += 1
        return accounts

    def create_account(self, changes):
        return normalize_account(self._request("POST", "/accounts",
                                               body=write_payload(changes)))

    def update_account(self, account, changes):
        raw = account.get("raw") if isinstance(account, dict) else None
        account_id = account["id"] if isinstance(account, dict) else account
        return normalize_account(self._request(
            "PATCH", f"/accounts/{account_id}",
            body=write_payload(changes, raw)))


class DryRunClient:
    """Records intended writes instead of performing them (demo/dry-run)."""

    def __init__(self):
        self.calls = []
        self._next = 1

    def create_account(self, changes):
        fake = dict(changes)
        fake["id"] = f"dry-run-new-{self._next}"
        self._next += 1
        self.calls.append(("POST /accounts", write_payload(changes)))
        return normalize_account(fake)

    def update_account(self, account, changes):
        account_id = account["id"] if isinstance(account, dict) else account
        raw = account.get("raw") if isinstance(account, dict) else None
        self.calls.append((f"PATCH /accounts/{account_id}",
                           write_payload(changes, raw)))
        merged = dict(raw or {})
        merged.update(write_payload(changes, raw))
        merged.setdefault("id", account_id)
        return normalize_account(merged)
