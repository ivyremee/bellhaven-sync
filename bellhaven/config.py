"""Central settings. Everything tunable lives here so a live change is a one-line edit."""
import os

BASE_URL = os.environ.get("BH_BASE_URL", "https://analyst-assessment-production.up.railway.app")
API_BASE = f"{BASE_URL}/api/v1"
TOKEN = os.environ.get("BH_TOKEN", "")

# CRM browser link (read only) used in the review app for evidence links.
CRM_BROWSER = f"{BASE_URL}/crm/{TOKEN}/accounts" if TOKEN else ""

# Local state (proposal queue + decisions). Re-runs read this to stay idempotent.
STATE_DB = os.environ.get("BH_STATE_DB", os.path.join(os.path.dirname(__file__), "..", "state.db"))

# Name of the parent account we are reconciling against. Found by name at runtime.
PARENT_NAME = "Bellhaven Senior Living"

# Website care offering -> CRM care_type vocabulary.
CARE_MAP = {
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "short-term rehabilitation and nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "independent living": "Independent Living",
}

# Matching thresholds
STREET_FUZZY_MIN = 0.85     # street similarity needed (with same zip) to call it an address match
NAME_FUZZY_MIN = 0.80       # name similarity needed for a same-city fallback match

# Account fields the pipeline will propose to keep in sync with the website.
SYNC_FIELDS = ["name", "street", "city", "state", "zip", "care_type"]
