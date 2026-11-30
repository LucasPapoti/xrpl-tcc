from tests.utils.did import read_document, run

DID_FILE = "tests/data/depositante/did-depositante.test.json"


def main():
    run("depositante", "upload_did", {"did_document": read_document(DID_FILE)})


if __name__ == "__main__":
    main()

