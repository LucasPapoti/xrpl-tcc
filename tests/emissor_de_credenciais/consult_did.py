from tests.utils.did import run

ACCOUNT = None  # None queries this role.
DOWNLOAD = True


def main():
    run("emissor_de_credenciais", "consult_did", {"account": ACCOUNT or "", "download": "1" if DOWNLOAD else ""})


if __name__ == "__main__":
    main()

