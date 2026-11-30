from tests.utils.did import run

ACCOUNT = None  # None queries this role.
DOWNLOAD = True


def main():
    run("loan_broker", "consult_did", {"account": ACCOUNT or "", "download": "1" if DOWNLOAD else ""})


if __name__ == "__main__":
    main()

