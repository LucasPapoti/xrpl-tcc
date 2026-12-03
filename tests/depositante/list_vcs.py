from tests.utils.did import run


def main():
    # VCs delivered by the Issuer to this holder (tests/data/depositante/vcs.jsonl), newest first.
    run("depositante", "list_vcs", {})


if __name__ == "__main__":
    main()
