from tests.utils.did import context, run

ROLE = "tomador"  # "depositante" or "tomador".
REQUEST_ID = None  # None selects this role's first pending request.
EXPIRATION = None  # Integer seconds since 2000-01-01 UTC, or None.


def main():
    ctx = context()
    subject = ctx.address({"tomador": "tomador", "depositante": "depositante"}[ROLE])
    request_id = REQUEST_ID or next(r["id"] for r in ctx.requests.read()
        if r["status"] == "pending" and r["subject"] == subject
        and r["issuer"] == ctx.address("emissor_de_credenciais"))
    run("emissor_de_credenciais", "issue_credential", {"request_id": request_id,
        "expiration": str(EXPIRATION) if EXPIRATION is not None else ""})


if __name__ == "__main__":
    main()
