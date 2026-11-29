"""Shared credential policies for the manual flow."""

import json
import os
from pathlib import Path

from tests.utils.common import PROJECT_DIR

from src.pistis.infrastructure.config import networks  # noqa: E402

# Revisão N09, ponto 10: fora do perfil local, ``tests/loan_broker/rules.<rede>.json`` (o
# rules.json aponta para emissores do standalone).
RULES_FILE = Path(os.getenv("LOAN_BROKER_TEST_RULES_PATH")
                  or networks.profile_path("tests/loan_broker/rules.json"))
if not RULES_FILE.is_absolute():
    RULES_FILE = PROJECT_DIR / RULES_FILE
POLICY_NAMES = {"depositante": "depositor", "tomador": "borrower"}


def credential_pairs(role):
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    return list(dict.fromkeys(
        (issuer["address"], credential_type)
        for issuer in rules[POLICY_NAMES[role]]["issuers"]
        for credential_type in issuer["credentialTypes"]
    ))


def default_credential_type(role, issuer_address):
    for issuer, credential_type in credential_pairs(role):
        if issuer == issuer_address:
            return credential_type
    raise ValueError(f"Emissor não configurado em rules.json para {role}.")
