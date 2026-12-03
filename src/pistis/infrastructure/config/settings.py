"""Local configuration, independent of the manual test scripts."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parents[4]
# A role service (PISTIS_ROLE) takes its configuration only from its own environment, never from the
# shared .env, which holds every role's keys.
if not os.getenv("PISTIS_ROLE"):
    load_dotenv(PROJECT_DIR / ".env")

ROLE_SEEDS = {
    "loan_broker": "LOAN_BROKER_SEED",
    "depositante": "DEPOSITANTE_SEED",
    "tomador": "TOMADOR_SEED",
    "emissor_de_credenciais": "EMISSOR_DE_CREDENCIAIS_SEED",
    "verificador": "VERIFICADOR_SEED",
    "genesis": "GENESIS_SEED",
}
# Public addresses of the roles; in service mode the other roles are known only by these.
ROLE_ADDRESSES = {
    "loan_broker": "LOAN_BROKER_ADDRESS",
    "depositante": "DEPOSITANTE_ADDRESS",
    "tomador": "TOMADOR_ADDRESS",
    "emissor_de_credenciais": "EMISSOR_DE_CREDENCIAIS_ADDRESS",
    "verificador": "VERIFICADOR_ADDRESS",
}
SERVICE_ROLES = tuple(ROLE_ADDRESSES)
# X25519 keys of the credential holders, separate from the account keys (DID keyAgreement).
ROLE_ENCRYPTION_KEYS = {
    "tomador": "TOMADOR_ENCRYPTION_KEY",
    "depositante": "DEPOSITANTE_ENCRYPTION_KEY",
}


def project_path(variable, default):
    path = Path(os.getenv(variable) or default)
    return path if path.is_absolute() else PROJECT_DIR / path


def host_list(variable):
    return [item.strip().lower() for item in (os.getenv(variable) or "").split(",") if item.strip()]


# Service mode: one process per role, holding only that role's key (PISTIS_ROLE unset = all in one process).
ROLE = (os.getenv("PISTIS_ROLE") or "").strip() or None
if ROLE is not None and ROLE not in SERVICE_ROLES:
    raise SystemExit("PISTIS_ROLE deve ser loan_broker, depositante, tomador, emissor_de_credenciais ou verificador.")
DATA_DIR = project_path("PISTIS_DATA_DIR", "data")
STATE_FILE = project_path("STATE_FILE_PATH", "data/state.json")
RULES_FILE = project_path(
    "LOAN_BROKER_RULES_PATH", "data/rules.json",
)
PENDING_LOAN_FILE = STATE_FILE.parent / "pending_loan_set.json"
# Verifier policy: (Credential Issuer, CredentialType) pairs whose VCs the Verifier attests on-chain.
VERIFIER_POLICY_FILE = project_path("VERIFICADOR_POLICY_PATH", "data/verificador/politica.json")
JSON_RPC_URL = os.getenv("PISTIS_JSON_RPC_URL") or os.getenv("JSON_RPC_URL", "http://127.0.0.1:5005")
# GUI_PORT is the former name of PISTIS_API_PORT, kept for existing .env files.
API_PORT = int(os.getenv("PISTIS_API_PORT") or os.getenv("GUI_PORT") or "8080")
COUNTERPARTY_PREFIX = os.getenv("PISTIS_COUNTERPARTY_PREFIX") or "53545800"
IPFS_API = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
DID_NETWORK_ID = os.getenv("PISTIS_DID_NETWORK_ID") or "777"
CHALLENGE_TTL = int(os.getenv("PISTIS_CHALLENGE_TTL") or "300")
VERIFICATION_MAX_AGE = int(os.getenv("PISTIS_VERIFICATION_MAX_AGE") or "3600")

# HTTP API: bind address and Host headers accepted besides 127.0.0.1/localhost on the port.
BIND_HOST = os.getenv("PISTIS_BIND") or ("0.0.0.0" if ROLE else "127.0.0.1")
ALLOWED_HOSTS = host_list("PISTIS_ALLOWED_HOSTS")
# Browser API: origins of the pistis-frontend deployments and the bearer token of this service.
CORS_ORIGINS = [origin.rstrip("/") for origin in host_list("PISTIS_CORS_ORIGINS")]
API_TOKEN = os.getenv("PISTIS_API_TOKEN") or ""
# Peer API between role services: separate port, never published outside the Docker network.
PEER_PORT = int(os.getenv("PISTIS_PEER_PORT") or "8090")
PEER_TOKEN = os.getenv("PISTIS_PEER_TOKEN") or ""
PEER_URLS = {role: (os.getenv(f"PISTIS_PEER_{role.upper()}_URL") or "").rstrip("/") for role in SERVICE_ROLES}
PEER_TIMEOUT = int(os.getenv("PISTIS_PEER_TIMEOUT") or "30")
# IPFS API hosts accepted besides localhost (e.g. the ipfs container inside the Docker network).
IPFS_ALLOWED_HOSTS = ["localhost", "127.0.0.1", *host_list("PISTIS_IPFS_ALLOWED_HOSTS")]
