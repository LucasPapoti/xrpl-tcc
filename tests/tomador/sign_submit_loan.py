import json

from tests.utils.common import (
    logged_operation,
    PENDING_LOAN_FILE, created_id, save_state, sign_counterparty, submit_signed, wallet,
)

SEED = None
COUNTERPARTY_PREFIX = None  # None: do perfil (PISTIS_COUNTERPARTY_PREFIX em L/P; feature em T/D)


@logged_operation("tomador", "sign_submit_loan")
def main():
    transaction = json.loads(PENDING_LOAN_FILE.read_text(encoding="utf-8"))
    signed = sign_counterparty(transaction, wallet("tomador", SEED), COUNTERPARTY_PREFIX)
    result = submit_signed(signed)
    save_state(loan_id=created_id(result, "Loan"))


if __name__ == "__main__":
    main()
