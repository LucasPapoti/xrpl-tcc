"""LoanSet parcialmente assinado pelo Loan Broker.

N05: antes de assinar, o Loan Broker verifica a VP do Tomador (``tests/vp.json``) com o
DID do Emissor, o DID do Tomador e a Credential lidos no mesmo ledger validado
(``flow.broker_verify``) e recusa se falhar. É verificação off-chain do Loan Broker
(*underwriting*); a imposição continua sendo do protocolo (``PistisLending``).

Uso:
    python -m tests.loan_broker.prepare_loan --desafio   # grava tests/vp_challenge.json
    python -m tests.tomador.present_credential           # Tomador grava tests/vp.json
    python -m tests.loan_broker.prepare_loan             # verifica a VP e assina
    python -m tests.loan_broker.prepare_loan --sem-vp    # comportamento antigo
"""

import argparse
import json

from tests.utils.common import (
    PENDING_LOAN_FILE, PROFILE, address, load_state, logged_operation, rpc, sign_transaction, wallet,
)

SEED = None
LOAN_BROKER_ID = None
VAULT_ID = None
BORROWER_ADDRESS = None
PRINCIPAL_DROPS = "100000000"
PAYMENT_TOTAL = 1
PAYMENT_INTERVAL = 86400
SEM_VP = False


def write_challenge(vault_id):
    from src.pistis.offchain.flow import new_challenge
    from tests.utils.offchain import VP_CHALLENGE_FILE, write_json
    write_json(VP_CHALLENGE_FILE, {"challenge": new_challenge(), "domain": vault_id})
    print(f"Desafio gravado em {VP_CHALLENGE_FILE} (domain = VaultID {vault_id})")


def loan_terms():
    return {"PrincipalRequested": PRINCIPAL_DROPS, "PaymentInterval": PAYMENT_INTERVAL,
            "PaymentTotal": PAYMENT_TOTAL}


def verify_borrower(vault_id, borrower):
    """Verifica a VP: titular = ``Counterparty``, par da VC no domínio de Tomadores do
    Vault (e igual ao que o ``Loan`` registrará) e cláusulas dentro do limite e do prazo
    da VC. Aceita, apaga o desafio (uso único) e a VP (que traz a VC em claro)."""
    from src.pistis.offchain import account_of
    from src.pistis.offchain.flow import broker_check
    from tests.utils import offchain as off

    VP_CHALLENGE_FILE, VP_FILE = off.VP_CHALLENGE_FILE, off.VP_FILE
    read_json, registry = off.read_json, off.registry
    request, vp = read_json(VP_CHALLENGE_FILE), read_json(VP_FILE)
    if request["domain"] != vault_id:
        raise ValueError("o desafio gravado é de outro Vault")
    if off.challenge_used(request["challenge"]):  # N09: reapresentação depois do uso
        raise ValueError("desafio já consumido por uma VP aceita (reapresentação recusada)")
    if account_of(vp.get("holder", "")) != borrower:
        raise ValueError("a VP não é do Tomador da proposta")
    result = broker_check(vp, registry(), request["challenge"], vault_id, rpc,
                          counterparty=borrower, check_vault_policy=True, terms=loan_terms())
    if not result["aceita"]:
        raise ValueError(f"VP do Tomador rejeitada: {result['motivo']}")
    print(f"VP aceita no ledger {result['ledger_index']}: classe "
          f"{result['credentialSubject'].get('riskClass')}, emissor "
          f"{result['did_emissor']['did']}")
    off.consume_challenge(request["challenge"])  # N09: conjunto de desafios consumidos
    VP_CHALLENGE_FILE.unlink()  # desafio de uso único
    VP_FILE.unlink(missing_ok=True)  # a VP traz a VC em claro (classe, limite, prazo)
    return result


@logged_operation("loan_broker", "prepare_loan")
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--desafio", action="store_true", help="só grava o desafio da VP")
    parser.add_argument("--sem-vp", action="store_true", help="assina sem verificar a VP")
    args = parser.parse_args(argv)
    state = load_state()
    vault_id = VAULT_ID or state["vault_id"]
    borrower = BORROWER_ADDRESS or address("tomador")
    if args.desafio:
        write_challenge(vault_id)
        return
    if not (args.sem_vp or SEM_VP):
        verify_borrower(vault_id, borrower)
    transaction = sign_transaction({
        "TransactionType": "LoanSet",
        "LoanBrokerID": LOAN_BROKER_ID or state["loan_broker_id"],
        "VaultID": vault_id,
        "Counterparty": borrower,
        "PrincipalRequested": PRINCIPAL_DROPS,
        "PaymentTotal": PAYMENT_TOTAL,
        "PaymentInterval": PAYMENT_INTERVAL,
        "GracePeriod": 3600,
        "InterestRate": 0,
        "LoanOriginationFee": "0",
        "LoanServiceFee": "0",
        "ClosePaymentFee": "0",
    }, wallet("loan_broker", SEED))
    PENDING_LOAN_FILE.write_text(json.dumps(transaction, indent=2), encoding="utf-8")
    print(f"LoanSet parcialmente assinado: {PENDING_LOAN_FILE}")
    # revisão N09, ponto 7: prazo para o Tomador contra-assinar e submeter
    print(f"Prazo: o Tomador deve submeter até o ledger {transaction['LastLedgerSequence']} "
          f"(LastLedgerSequence; PISTIS_LOANSET_LLS_MARGIN no perfil {PROFILE.name})")


if __name__ == "__main__":
    main()
