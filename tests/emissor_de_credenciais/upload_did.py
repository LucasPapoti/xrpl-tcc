from tests.utils.did import read_document, run

DID_FILE = None  # None generates the document from this role's account; or "tests/data/emissor_de_credenciais/did-emissor-de-credenciais.test.json".


def main():
    run("emissor_de_credenciais", "upload_did", {"did_document": read_document(DID_FILE)})


if __name__ == "__main__":
    main()
