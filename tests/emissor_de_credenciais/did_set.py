from tests.utils.did import run

URI = None  # None uses the CID saved by upload_did.
DATA = None
DID_DOCUMENT = None


def main():
    run("emissor_de_credenciais", "did_set", {"uri": URI or "", "data": DATA or "", "did_document_text": DID_DOCUMENT or ""})


if __name__ == "__main__":
    main()

