from tests.utils.did import run

PRESENTATION_ID = None  # None verifies the latest received presentation.
VAULT_ID = None  # None uses the state file.


def main():
    run("loan_broker", "verify_presentation", {"presentation_id": PRESENTATION_ID or "",
        "vault_id": VAULT_ID or ""})


if __name__ == "__main__":
    main()
