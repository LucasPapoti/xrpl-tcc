from src.pistis.application import credentials
from tests.utils.did import context, run

VERIFICADOR_ADDRESS = None  # On-ledger issuer of the Credential; None = Verificador in .env.
CREDENTIAL_TYPE = None  # None accepts the latest pending Credential of the Verificador for this account.


def main():
    ctx = context()
    issuer = VERIFICADOR_ADDRESS or ctx.address("verificador")
    if CREDENTIAL_TYPE:
        values = {"issuer": issuer, "credential_type": CREDENTIAL_TYPE}
    else:
        pending = [c for c in credentials.list_credentials(ctx, "depositante", False)["credentials"]
                   if c["issuer"] == issuer]
        if not pending:
            raise SystemExit("Nenhuma Credential pendente do Verificador para esta conta. Peça a atestação antes.")
        values = {"credential_id": pending[-1]["id"]}
    run("depositante", "accept_credential", values)


if __name__ == "__main__":
    main()
