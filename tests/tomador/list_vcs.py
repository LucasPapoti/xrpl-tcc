from tests.utils.did import run


def main():
    # VCs delivered by the Issuer to this holder (tests/data/tomador/vcs.jsonl), newest first.
    run("tomador", "list_vcs", {})


if __name__ == "__main__":
    main()
