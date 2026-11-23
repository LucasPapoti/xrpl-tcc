from tests.utils.common import load_state, send, logged_operation

SEED = None
LOAN_BROKER_ID = None
AMOUNT_DROPS = "1000000000"


@logged_operation("loan_broker", "withdraw_cover")
def main():
    send({
        "TransactionType": "LoanBrokerCoverWithdraw",
        "LoanBrokerID": LOAN_BROKER_ID or load_state()["loan_broker_id"],
        "Amount": AMOUNT_DROPS,
    }, "loan_broker", SEED)


if __name__ == "__main__":
    main()
