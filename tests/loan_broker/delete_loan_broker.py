from tests.utils.common import load_state, send, logged_operation

SEED = None
LOAN_BROKER_ID = None


@logged_operation("loan_broker", "delete_loan_broker")
def main():
    send({
        "TransactionType": "LoanBrokerDelete",
        "LoanBrokerID": LOAN_BROKER_ID or load_state()["loan_broker_id"],
    }, "loan_broker", SEED)


if __name__ == "__main__":
    main()
