from tests.utils.did import run

ROLE = "tomador"  # "depositante" or "tomador".


def main():
    # VCs issued by this Issuer to ROLE, with status (active, revoked or expired) and the status list URI.
    run("emissor_de_credenciais", "consult_credentials", {"subject_role": ROLE})


if __name__ == "__main__":
    main()
