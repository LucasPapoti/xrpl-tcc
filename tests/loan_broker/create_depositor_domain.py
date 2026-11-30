from tests.utils.common import created_id, save_state, send, text_hex, logged_operation
from tests.utils.rules import credential_pairs

SEED = None
ACCEPTED_CREDENTIALS = None  # [("r...", "PISTIS:DEPOSITOR:v1"), ...]


@logged_operation("loan_broker", "create_depositor_domain")
def main():
    pairs = ACCEPTED_CREDENTIALS if ACCEPTED_CREDENTIALS is not None else credential_pairs("depositante")
    result = send({
        "TransactionType": "PermissionedDomainSet",
        "AcceptedCredentials": [{"Credential": {
            "Issuer": issuer, "CredentialType": text_hex(credential_type),
        }} for issuer, credential_type in pairs],
    }, "loan_broker", SEED)
    save_state(depositante_domain_id=created_id(result, "PermissionedDomain"))


if __name__ == "__main__":
    main()
