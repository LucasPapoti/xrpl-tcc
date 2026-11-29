"""Local configuration, independent of the manual test scripts."""

import os
from pathlib import Path

from src.pistis.infrastructure.config import networks

PROJECT_DIR = Path(__file__).resolve().parents[4]
# N09: .env e depois .env.<PISTIS_NETWORK> (local|privada|testnet|devnet); ver networks.py
PROFILE = networks.load_environment()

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


# Revisão N09, ponto 10: fora do perfil local, estado, propostas, pedidos, logs e regras da
# aplicação ficam em ``src/pistis/application/redes/<rede>/`` (ignorada pelo git); o
# ``rules.json`` do local aponta para emissores do standalone.
APP_DIR = PROJECT_DIR / "src" / "pistis" / "application"
APP_DATA_DIR = APP_DIR if PROFILE.name == "local" else APP_DIR / "redes" / PROFILE.name
STATE_FILE = project_path("STATE_FILE_PATH", APP_DATA_DIR / "state.json")
RULES_FILE = project_path("LOAN_BROKER_RULES_PATH", APP_DATA_DIR / "loan_broker" / "rules.json")
PENDING_LOAN_FILE = STATE_FILE.parent / "pending_loan_set.json"
JSON_RPC_URL = PROFILE.rpc_url
GUI_PORT = int(os.getenv("GUI_PORT") or "8080")
# L/P: PISTIS_COUNTERPARTY_PREFIX do .env.<rede> (ou 53545800). T/D: None salvo se o
# .env.<rede> fixar um valor; com None o Ledger decide pelo ``feature`` do nó ao assinar
# (fixCleanup3_4_0 ativo -> 43505400; networks.counterparty_prefix).
COUNTERPARTY_PREFIX = PROFILE.counterparty_prefix
