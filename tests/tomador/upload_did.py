from tests.utils.did import read_document, run

DID_FILE = None  # None generates the document from this role's account; or "tests/data/tomador/did-tomador.test.json".


def main():
    run("tomador", "upload_did", {"did_document": read_document(DID_FILE)})


if __name__ == "__main__":
    main()
