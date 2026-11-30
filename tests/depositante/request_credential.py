from tests.utils.did import read_document, run

VP_FILE = "tests/depositante/vp-depositante.test.json"
ISSUER_ADDRESS = None
CREDENTIAL_TYPE = None


def main():
    run("depositante", "request_credential", {"issuer": ISSUER_ADDRESS or "",
        "credential_type": CREDENTIAL_TYPE or "", "vp_document": read_document(VP_FILE)})


if __name__ == "__main__":
    main()

