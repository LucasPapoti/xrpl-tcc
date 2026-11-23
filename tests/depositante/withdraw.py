from tests.utils.common import load_state, send, logged_operation

SEED = None
VAULT_ID = None
AMOUNT_DROPS = "1000000000"


@logged_operation("depositante", "withdraw")
def main():
    send({
        "TransactionType": "VaultWithdraw",
        "VaultID": VAULT_ID or load_state()["vault_id"],
        "Amount": AMOUNT_DROPS,
    }, "depositante", SEED)


if __name__ == "__main__":
    main()
