from tests.utils.common import address, send, text_hex, wallet, logged_operation
from tests.utils.rules import default_credential_type

SEED = None
ROLE = "tomador"  # "depositante" or "tomador".
SUBJECT_ADDRESS = None
CREDENTIAL_TYPE = None
EXPIRATION = None  # Integer seconds since 2000-01-01 UTC, or None.


@logged_operation("emissor_de_credenciais", "issue_credential")
def main():
    credential_type = CREDENTIAL_TYPE or default_credential_type(
        ROLE, wallet("emissor_de_credenciais", SEED).address,
    )
    transaction = {
        "TransactionType": "CredentialCreate",
        "Subject": SUBJECT_ADDRESS or address(ROLE),
        "CredentialType": text_hex(credential_type),
    }
    if EXPIRATION is not None:
        transaction["Expiration"] = EXPIRATION
    send(transaction, "emissor_de_credenciais", SEED)


if __name__ == "__main__":
    main()
