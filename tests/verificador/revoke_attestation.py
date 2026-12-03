from tests.utils.did import context, run

ATTESTATION_ID = None  # From list_attestations; None selects by ROLE and CREDENTIAL_TYPE.
ROLE = "tomador"  # "depositante" or "tomador".
SUBJECT_ADDRESS = None  # None = account of ROLE in .env.
CREDENTIAL_TYPE = "PISTIS:CREDIT-ELIG:B:v1"


def main():
    if ATTESTATION_ID:
        values = {"attestation_id": ATTESTATION_ID}
    else:
        values = {"subject_address": SUBJECT_ADDRESS or context().address(ROLE), "credential_type": CREDENTIAL_TYPE}
    run("verificador", "revoke_attestation", values)


if __name__ == "__main__":
    main()
