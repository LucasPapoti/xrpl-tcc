from tests.utils.did import run

EMISSOR_DE_CREDENCIAIS_ADDRESS = None


def main():
    run("depositante", "consult_issuer", {"issuer": EMISSOR_DE_CREDENCIAIS_ADDRESS or ""})


if __name__ == "__main__":
    main()

