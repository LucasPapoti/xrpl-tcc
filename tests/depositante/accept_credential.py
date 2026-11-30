from tests.utils.common import address, send, text_hex, logged_operation
from tests.utils.rules import default_credential_type

SEED = None
EMISSOR_DE_CREDENCIAIS_ADDRESS = None
CREDENTIAL_TYPE = None


@logged_operation("depositante", "accept_credential")
def main():
    issuer = EMISSOR_DE_CREDENCIAIS_ADDRESS or address("emissor_de_credenciais")
    credential_type = CREDENTIAL_TYPE or default_credential_type("depositante", issuer)
    send({
        "TransactionType": "CredentialAccept",
        "Issuer": issuer,
        "CredentialType": text_hex(credential_type),
    }, "depositante", SEED)


if __name__ == "__main__":
    main()
