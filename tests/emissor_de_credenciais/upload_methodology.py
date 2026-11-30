from tests.utils.did import read_document, run

METHODOLOGY_FILE = "tests/data/emissor_de_credenciais/metodologia-emissor-de-credenciais.test.json"


def main():
    run("emissor_de_credenciais", "upload_methodology", {"methodology_document": read_document(METHODOLOGY_FILE)})


if __name__ == "__main__":
    main()

