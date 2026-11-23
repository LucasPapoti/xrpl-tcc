from tests.utils.common import created_id, load_state, save_state, send, logged_operation

SEED = None
DOMAIN_ID = None
BORROWER_DOMAIN_ID = None
ASSETS_MAXIMUM_DROPS = "100000000000"


@logged_operation("loan_broker", "create_private_vault")
def main():
    state = load_state()
    result = send({
        "TransactionType": "VaultCreate",
        "Asset": {"currency": "XRP"},
        "Flags": 0x00010000,
        "DomainID": DOMAIN_ID or state["depositor_domain_id"],
        "BorrowerDomainID": BORROWER_DOMAIN_ID or state["borrower_domain_id"],
        "AssetsMaximum": ASSETS_MAXIMUM_DROPS,
        "WithdrawalPolicy": 1,
    }, "loan_broker", SEED)
    save_state(vault_id=created_id(result, "Vault"))


if __name__ == "__main__":
    main()
