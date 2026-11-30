from tests.utils.did import read_document, run

VP_FILE = "tests/data/depositante/vp-depositante.test.json"
EMISSOR_DE_CREDENCIAIS_ADDRESS = None
CREDENTIAL_TYPE = None


def main():
    run("depositante", "request_credential", {"issuer": EMISSOR_DE_CREDENCIAIS_ADDRESS or "",
        "credential_type": CREDENTIAL_TYPE or "", "vp_document": read_document(VP_FILE)})


if __name__ == "__main__":
    main()

