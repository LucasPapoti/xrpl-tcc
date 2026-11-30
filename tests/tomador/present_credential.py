from tests.utils.did import run

CREDENTIAL_ID = None  # None selects the first Credential with URI for this account.
CHALLENGE = None  # None takes the Loan Broker's latest open challenge for this Tomador.
DOMAIN = None  # None = the Loan Broker's DID.


def main():
    run("tomador", "present_credential", {"credential_id": CREDENTIAL_ID or "",
        "challenge": CHALLENGE or "", "domain": DOMAIN or ""})


if __name__ == "__main__":
    main()
