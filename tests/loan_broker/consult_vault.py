import json

from tests.utils.common import load_state, rpc, logged_operation

VAULT_ID = None


@logged_operation("loan_broker", "consult_vault")
def main():
    result = rpc("ledger_entry", index=VAULT_ID or load_state()["vault_id"], ledger_index="validated")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
