from tests.utils.did import read_document, run

DID_FILE = None  # None generates the document from this role's account (#key-1 also signs the receipts).


def main():
    run("verificador", "upload_did", {"did_document": read_document(DID_FILE)})


if __name__ == "__main__":
    main()
