from tests.utils.did import run

TOMADOR_ADDRESS = None  # None = Tomador configured in .env.


def main():
    run("loan_broker", "issue_challenge", {"tomador_address": TOMADOR_ADDRESS or ""})


if __name__ == "__main__":
    main()
