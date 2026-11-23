from tests.utils.common import load_state, send, logged_operation

SEED = None
LOAN_ID = None
AMOUNT_DROPS = "100000000"
FLAGS = 0  # Regular payment: the default loan has one installment and no interest.


@logged_operation("tomador", "pay_loan")
def main():
    send({
        "TransactionType": "LoanPay",
        "LoanID": LOAN_ID or load_state()["loan_id"],
        "Amount": AMOUNT_DROPS,
        "Flags": FLAGS,
    }, "tomador", SEED)


if __name__ == "__main__":
    main()
