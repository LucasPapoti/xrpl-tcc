"""Gera um exemplo real da camada off-chain simulada (sem nó XRPL).

Uso: python -m tests.offchain.demo [pasta_de_saida]
Contas: Emissor, Tomador e Loan Broker do .env.example (valores fictícios).
"""

import json
import sys
from pathlib import Path

from dotenv import dotenv_values

from src.pistis.offchain import (
    ContentStore, Identity, LocalDIDRegistry, create_presentation,
    decrypt_from_holder, encrypt_for_holder, issue_credit_eligibility,
    LSF_ACCEPTED, verify_presentation,
)
from src.pistis.offchain.storage import uri_hex
from src.pistis.offchain.vc import parse_time, xrpl_expiration

PROJECT_DIR = Path(__file__).resolve().parents[2]
CREDENTIAL_TYPE = "PISTIS:CREDIT-ELIG:B:v1"
METHODOLOGY = "https://emissor.example/metodologia/credito-v3"
CLAIMS = {"riskClass": "B",
          "recommendedLimit": {"value": "250000", "currency": "XRP"},
          "maxTermDays": 180, "methodology": METHODOLOGY,
          "assessmentDate": "2026-11-20"}


def write(path, document):
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def main(out):
    out.mkdir(parents=True, exist_ok=True)
    env = dotenv_values(PROJECT_DIR / ".env.example")
    issuer = Identity.from_seed(env["ISSUER_SEED"])
    borrower = Identity.from_seed(env["BORROWER_SEED"])
    broker = Identity.from_seed(env["LOAN_BROKER_SEED"])

    registry = LocalDIDRegistry(out / "did-registry.json")
    registry.publish(issuer.did_document(METHODOLOGY))
    registry.publish(borrower.did_document())
    registry.publish(broker.did_document())

    vc = issue_credit_eligibility(issuer, borrower.did, CREDENTIAL_TYPE, CLAIMS,
                                  "2026-11-25T00:00:00Z", "2027-05-24T00:00:00Z")
    write(out / "vc-emitida.json", vc)
    uri = ContentStore(out / "cas").put(
        encrypt_for_holder(vc, borrower.signing_key.verify_key))
    create = {"TransactionType": "CredentialCreate", "Account": issuer.account,
              "Subject": borrower.account,
              "CredentialType": CREDENTIAL_TYPE.encode().hex().upper(),
              "Expiration": xrpl_expiration(vc), "URI": uri_hex(uri)}
    write(out / "credential-create.json", create)

    holder_vc = decrypt_from_holder(ContentStore(out / "cas").get(uri),
                                    borrower.signing_key)
    vp = create_presentation(holder_vc, borrower, "nonce-demo-0001",
                             broker.did, created="2026-11-26T12:00:00Z")
    write(out / "vp.json", vp)
    # Sem nó: o objeto Credential é simulado a partir do CredentialCreate, já com o
    # CredentialAccept (lsfAccepted). Com nó, use verify_presentation_on_ledger.
    on_chain = {"LedgerEntryType": "Credential", "Issuer": create["Account"],
                "Subject": create["Subject"], "CredentialType": create["CredentialType"],
                "Expiration": create["Expiration"], "Flags": LSF_ACCEPTED, "URI": create["URI"]}
    subject = verify_presentation(vp, registry, "nonce-demo-0001", broker.did,
                                  on_chain, now=parse_time("2026-11-26T12:00:00Z"))
    write(out / "verificacao-loan-broker.json", {"aceita": True, "credentialSubject": subject})

    print(f"URI: {uri}")
    print(f"Tamanho do URI: {len(uri.encode())} bytes (limite XLS-70: 256)")
    print(f"URI (hex): {create['URI']}")
    print(f"VC: {out / 'vc-emitida.json'}")
    print(f"Verificação pelo Loan Broker: aceita, riskClass={subject['riskClass']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_DIR / "tests" / "offchain" / "output")
