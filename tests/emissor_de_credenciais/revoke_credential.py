from tests.utils.common import address, send, text_hex, wallet, logged_operation
from tests.utils.rules import default_credential_type

SEED = None
ROLE = "tomador"
SUBJECT_ADDRESS = None
CREDENTIAL_TYPE = None


@logged_operation("emissor_de_credenciais", "revoke_credential")
def main():
    credential_type = CREDENTIAL_TYPE or default_credential_type(
        ROLE, wallet("emissor_de_credenciais", SEED).address,
    )
    send({
        "TransactionType": "CredentialDelete",
        "Subject": SUBJECT_ADDRESS or address(ROLE),
        "CredentialType": text_hex(credential_type),
    }, "emissor_de_credenciais", SEED)


if __name__ == "__main__":
    main()
