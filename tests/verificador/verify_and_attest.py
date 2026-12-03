from tests.utils.did import run

PRESENTATION_ID = None  # None verifies the latest received presentation.


def main():
    # Checks VP, VC, status list, policy and methodology ceilings; then CredentialCreate with URI = receipt.
    run("verificador", "verify_and_attest", {"presentation_id": PRESENTATION_ID or ""})


if __name__ == "__main__":
    main()
