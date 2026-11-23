from tests.utils.common import load_state, send, logged_operation

SEED = None
VAULT_ID = None


@logged_operation("loan_broker", "delete_vault")
def main():
    send({
        "TransactionType": "VaultDelete",
        "VaultID": VAULT_ID or load_state()["vault_id"],
    }, "loan_broker", SEED)


if __name__ == "__main__":
    main()
