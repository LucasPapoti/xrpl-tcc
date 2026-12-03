from tests.utils.did import run

VC_ID = None  # urn:uuid:... from list_vcs; None selects the latest VC received from the Issuer.


def main():
    run("depositante", "download_vc", {"vc_id": VC_ID or ""})


if __name__ == "__main__":
    main()
