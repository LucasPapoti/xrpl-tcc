from tests.utils.did import run

CREDENTIAL_ID = None  # None selects the first Credential with URI for this account.


def main():
    run("depositante", "download_vc", {"credential_id": CREDENTIAL_ID or ""})


if __name__ == "__main__":
    main()

