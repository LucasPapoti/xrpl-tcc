from tests.utils.did import run

VC_ID = None  # urn:uuid:... from list_vcs; None presents the latest VC received from the Issuer.


def main():
    # Asks the Verificador for a challenge, signs a VP with the VC and delivers it (verify_and_attest follows).
    run("depositante", "request_attestation", {"vc_id": VC_ID or ""})


if __name__ == "__main__":
    main()
