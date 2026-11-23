from tests.utils.common import created_id, load_state, save_state, send, logged_operation

SEED = None
VAULT_ID = None
DEBT_MAXIMUM_DROPS = "10000000000"
COVER_RATE_MINIMUM = 10000  # 10%, in tenths of a basis point.


@logged_operation("loan_broker", "set_loan_broker")
def main():
    result = send({
        "TransactionType": "LoanBrokerSet",
        "VaultID": VAULT_ID or load_state()["vault_id"],
        "DebtMaximum": DEBT_MAXIMUM_DROPS,
        "CoverRateMinimum": COVER_RATE_MINIMUM,
        "CoverRateLiquidation": 25000,
        "ManagementFeeRate": 0,
    }, "loan_broker", SEED)
    save_state(loan_broker_id=created_id(result, "LoanBroker"))


if __name__ == "__main__":
    main()
