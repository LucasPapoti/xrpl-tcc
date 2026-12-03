from tests.utils.did import run

VC_ID = None  # urn:uuid:... from consult_credentials; None selects by ROLE, CREDENTIAL_TYPE and SUBJECT_ADDRESS.
ROLE = "tomador"  # "depositante" or "tomador".
SUBJECT_ADDRESS = None
CREDENTIAL_TYPE = None


def main():
    # Sets the VC's bit in the status list and updates the DID; the Verificador's sync_attestations deletes
    # the Credential on the ledger.
    run("emissor_de_credenciais", "revoke_credential", {"vc_id": VC_ID or "", "subject_role": ROLE,
        "subject_address": SUBJECT_ADDRESS or "", "credential_type": CREDENTIAL_TYPE or ""})


if __name__ == "__main__":
    main()
