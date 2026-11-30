from tests.utils.common import load_state, send, logged_operation

SEED = None
VAULT_ID = None
TOMADOR_DOMAIN_ID = None  # "0" * 64 removes the reference.


@logged_operation("loan_broker", "set_borrower_domain")
def main():
    state = load_state()
    send({
        "TransactionType": "VaultSet",
        "VaultID": VAULT_ID or state["vault_id"],
        "BorrowerDomainID": TOMADOR_DOMAIN_ID or state["tomador_domain_id"],
    }, "loan_broker", SEED)


if __name__ == "__main__":
    main()
