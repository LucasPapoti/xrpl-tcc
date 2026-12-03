from tests.utils.did import run


def main():
    # Pairs (Credential Issuer, CredentialType) of VERIFICADOR_TEST_POLICY_PATH.
    run("verificador", "consult_policy", {})


if __name__ == "__main__":
    main()
