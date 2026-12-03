from tests.utils.did import context, run

ROLE = "tomador"  # Holder that will present the VC: "depositante" or "tomador".
HOLDER_ADDRESS = None  # None = account of ROLE in .env.


def main():
    # request_attestation also asks for a challenge on its own; this script issues one explicitly.
    run("verificador", "issue_challenge", {"holder_address": HOLDER_ADDRESS or context().address(ROLE)})


if __name__ == "__main__":
    main()
