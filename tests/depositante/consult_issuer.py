from tests.utils.did import run

ISSUER_ADDRESS = None


def main():
    run("depositante", "consult_issuer", {"issuer": ISSUER_ADDRESS or ""})


if __name__ == "__main__":
    main()

