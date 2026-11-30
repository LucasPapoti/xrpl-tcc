from tests.utils.did import run

LOAN_BROKER_ID = None  # None uses the state file.
VAULT_ID = None
TOMADOR_ADDRESS = None
PRINCIPAL_XRP = "100"
PAYMENT_TOTAL = 1
PAYMENT_INTERVAL = 86400  # seconds
INTEREST_RATE = "0"  # percent


def main():
    # Refused unless a recent valid VP verification of the Tomador covers principal and term.
    run("loan_broker", "prepare_loan", {"loan_broker_id": LOAN_BROKER_ID or "", "vault_id": VAULT_ID or "",
        "tomador_address": TOMADOR_ADDRESS or "", "principal": PRINCIPAL_XRP,
        "payment_total": str(PAYMENT_TOTAL), "payment_interval": str(PAYMENT_INTERVAL),
        "interest_rate": INTEREST_RATE})


if __name__ == "__main__":
    main()
