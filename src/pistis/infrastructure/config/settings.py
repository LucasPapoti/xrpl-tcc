"""Local configuration, independent of the manual test scripts."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parents[4]
load_dotenv(PROJECT_DIR / ".env")

ROLE_SEEDS = {
    "loan_broker": "LOAN_BROKER_SEED",
    "depositor": "DEPOSITOR_SEED",
    "borrower": "BORROWER_SEED",
    "credential_issuer": "ISSUER_SEED",
    "genesis": "GENESIS_SEED",
}


def project_path(variable, default):
    path = Path(os.getenv(variable) or default)
    return path if path.is_absolute() else PROJECT_DIR / path


STATE_FILE = project_path("STATE_FILE_PATH", "src/pistis/application/state.json")
RULES_FILE = project_path(
    "LOAN_BROKER_RULES_PATH", "src/pistis/application/loan_broker/rules.json",
)
PENDING_LOAN_FILE = STATE_FILE.parent / "pending_loan_set.json"
JSON_RPC_URL = os.getenv("PISTIS_JSON_RPC_URL") or os.getenv("JSON_RPC_URL", "http://127.0.0.1:5005")
GUI_PORT = int(os.getenv("GUI_PORT") or "8080")
COUNTERPARTY_PREFIX = os.getenv("PISTIS_COUNTERPARTY_PREFIX") or "53545800"
IPFS_API = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
DID_NETWORK_ID = os.getenv("PISTIS_DID_NETWORK_ID") or "0"
