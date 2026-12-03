from tests.utils.did import run

VC_ID = None  # urn:uuid:... from list_vcs; None presents the latest VC received from the Issuer.
CHALLENGE = None  # None takes the Loan Broker's latest open challenge for this Tomador.
DOMAIN = None  # None = the Loan Broker's DID.


def main():
    run("tomador", "present_credential", {"vc_id": VC_ID or "", "challenge": CHALLENGE or "",
        "domain": DOMAIN or ""})


if __name__ == "__main__":
    main()
