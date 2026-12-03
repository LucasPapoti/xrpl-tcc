from tests.utils.did import run


def main():
    # CredentialDelete for each active attestation whose VC was revoked on the Issuer's list or expired.
    run("verificador", "sync_attestations", {})


if __name__ == "__main__":
    main()
