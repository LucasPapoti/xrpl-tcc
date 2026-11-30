import json

from tests.utils.common import address, rpc, logged_operation

EMISSOR_DE_CREDENCIAIS_ADDRESS = None


@logged_operation("emissor_de_credenciais", "consult_credentials")
def main():
    result = rpc("account_objects", account=EMISSOR_DE_CREDENCIAIS_ADDRESS or address("emissor_de_credenciais"),
                 type="credential", ledger_index="validated")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
