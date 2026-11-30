from tests.utils.did import read_document, run

DID_FILE = None  # None generates the document from this role's account; or "tests/data/loan_broker/did-loan-broker.test.json".


def main():
    run("loan_broker", "upload_did", {"did_document": read_document(DID_FILE)})


if __name__ == "__main__":
    main()
