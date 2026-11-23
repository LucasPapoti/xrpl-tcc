import json

from tests.utils.common import PENDING_LOAN_FILE, address, load_state, sign_transaction, wallet, logged_operation

SEED = None
LOAN_BROKER_ID = None
VAULT_ID = None
BORROWER_ADDRESS = None
PRINCIPAL_DROPS = "100000000"
PAYMENT_TOTAL = 1
PAYMENT_INTERVAL = 86400


@logged_operation("loan_broker", "prepare_loan")
def main():
    state = load_state()
    transaction = sign_transaction({
        "TransactionType": "LoanSet",
        "LoanBrokerID": LOAN_BROKER_ID or state["loan_broker_id"],
        "VaultID": VAULT_ID or state["vault_id"],
        "Counterparty": BORROWER_ADDRESS or address("tomador"),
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


if __name__ == "__main__":
    main()
