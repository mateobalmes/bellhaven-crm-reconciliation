"""Central configuration.

Everything environment-specific lives here so the rest of the code stays
readable in a walkthrough. The API token is read from the environment only;
it is never hardcoded, logged, or written to disk.
"""
import os

BASE_URL = os.environ.get(
    "BELLHAVEN_BASE_URL", "https://analyst-assessment-production.up.railway.app"
).rstrip("/")
API_BASE = os.environ.get("BELLHAVEN_API_BASE", BASE_URL + "/api/v1").rstrip("/")

PARENT_NAME = "Bellhaven Senior Living"
# Optional override if the parent account cannot be found by name.
PARENT_ID_OVERRIDE = os.environ.get("BELLHAVEN_PARENT_ID", "")

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def api_token():
    """Return the personal API token from the environment, or '' if unset."""
    return os.environ.get("BELLHAVEN_API_TOKEN", "").strip()


# The published OpenAPI document does not include request/response schemas,
# so field names are resolved through aliases. Reads accept any alias; writes
# reuse whichever key the CRM itself returned for that account, falling back
# to the first (canonical) name for creates. If `run.py inspect` shows
# different names, adjust this one table.
FIELD_ALIASES = {
    "id": ["id", "account_id"],
    "name": ["name", "account_name"],
    "parent_id": ["parent_id", "parent_account_id"],
    "parent_name": ["parent_name"],
    "status": ["status", "account_status"],
    "note": ["note", "notes"],
    "street": ["billing_street", "street", "street_address", "address",
               "address_line1"],
    "city": ["billing_city", "city"],
    "state": ["billing_state", "state"],
    "zip": ["billing_zip", "zip", "zip_code", "postal_code"],
    "phone": ["phone", "phone_number"],
    "care_offerings": ["care_type", "care_offerings", "services",
                       "care_types", "offerings"],
    "lifetime_revenue": ["lifetime_revenue"],
    "outstanding_ar": ["outstanding_ar"],
    "duplicate_of_account": ["duplicate_of_account", "duplicate_of"],
    "chow_current_account": ["chow_current_account"],
    "account_type": ["account_type", "type", "record_type"],
}
