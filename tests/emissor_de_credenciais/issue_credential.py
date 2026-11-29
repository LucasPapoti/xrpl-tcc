"""CredentialCreate do Emissor de Credenciais.

Com a camada off-chain (N05, padrão para ``ROLE = "tomador"``), antes do
``CredentialCreate``: garante o DID do Emissor no ledger (``DIDSet``, uma vez, com a
metodologia no armazenamento), emite a VC de elegibilidade, cifra-a para o Tomador,
grava-a no armazenamento (``PISTIS_STORE``) e preenche ``URI`` e ``Expiration`` (=
``validUntil`` da VC). ``--sem-uri`` (ou ``SEM_URI = True``) reproduz o comportamento
antigo: só ``Subject``/``CredentialType`` e o ``EXPIRATION`` configurado.

Uso: python -m tests.emissor_de_credenciais.issue_credential [--sem-uri]
"""

import argparse

from tests.utils.common import address, send, text_hex, wallet, logged_operation
from tests.utils.rules import default_credential_type

SEED = None
ROLE = "tomador"  # "depositante" or "tomador".
SUBJECT_ADDRESS = None
SUBJECT_PUBLIC_KEY = None  # chave do titular (ED...); padrão: DID do titular ou .env
CREDENTIAL_TYPE = None
EXPIRATION = None  # Integer seconds since 2000-01-01 UTC, or None (sem URI).
SEM_URI = False
VALIDITY_DAYS = 180
# Avaliação fictícia (PoC); "methodology" passa a ser o URI publicado no DID do Emissor.
CLAIMS = {"riskClass": "B", "recommendedLimit": {"value": "250000", "currency": "XRP"},
          "maxTermDays": 180, "assessmentDate": "2026-11-20"}


def offchain_fields(issuer_wallet, subject, credential_type):
    from src.pistis.offchain import did_for
    from src.pistis.offchain.flow import ensure_issuer_did, identity_for, prepare_issuance
    from tests.offchain.apoio import METHODOLOGY
    from tests.utils.offchain import holder_verify_key, registry

    reg = registry()
    issuer = identity_for(issuer_wallet, reg.network)
    did = ensure_issuer_did(reg, issuer, issuer_wallet, METHODOLOGY)
    print(f"DID do Emissor: {did['did']} ({'publicado' if did['publicado'] else 'já publicado'})"
          + (f"; {did['motivo']}" if did.get("motivo") else ""))
    key = holder_verify_key(reg, subject, ROLE, SUBJECT_PUBLIC_KEY)
    out = prepare_issuance(reg.store, issuer, did_for(subject, reg.network), key,
                           credential_type, {**CLAIMS, "methodology": did["methodology_uri"]},
                           validity_days=VALIDITY_DAYS)
    print(f"VC cifrada para o titular: {out['uri']} ({out['uri_bytes']} bytes)")
    return out["fields"]


@logged_operation("emissor_de_credenciais", "issue_credential")
def main(argv=None):
    args = _args(argv)
    issuer_wallet = wallet("emissor_de_credenciais", SEED)
    credential_type = CREDENTIAL_TYPE or default_credential_type(ROLE, issuer_wallet.address)
    subject = SUBJECT_ADDRESS or address(ROLE)
    transaction = {
        "TransactionType": "CredentialCreate",
        "Subject": subject,
        "CredentialType": text_hex(credential_type),
    }
    if not (args.sem_uri or SEM_URI) and ROLE == "tomador":
        transaction.update(offchain_fields(issuer_wallet, subject, credential_type))
    elif EXPIRATION is not None:
        transaction["Expiration"] = EXPIRATION
    send(transaction, "emissor_de_credenciais", SEED)


def _args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sem-uri", action="store_true",
                        help="comportamento antigo: sem DID, VC, URI nem Expiration da VC")
    return parser.parse_args(argv)


if __name__ == "__main__":
    main()
