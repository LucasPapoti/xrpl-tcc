from tests.utils.common import load_state, send, logged_operation

SEED = None
LOAN_ID = None


@logged_operation("tomador", "delete_loan")
def main():
    send({
        "TransactionType": "LoanDelete",
        "LoanID": LOAN_ID or load_state()["loan_id"],
    }, "tomador", SEED)


if __name__ == "__main__":
    main()
