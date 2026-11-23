import json

from tests.utils.common import load_state, rpc, logged_operation

LOAN_ID = None


@logged_operation("tomador", "consult_loan")
def main():
    result = rpc("ledger_entry", index=LOAN_ID or load_state()["loan_id"], ledger_index="validated")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
