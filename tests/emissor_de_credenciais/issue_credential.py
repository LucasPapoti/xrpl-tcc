from datetime import datetime, timezone

from tests.utils.did import context, run

ROLE = "tomador"  # "depositante" or "tomador".
REQUEST_ID = None  # None selects this role's first pending request.
EXPIRATION = None  # Seconds since 2000-01-01 UTC; None = 180 days from now (required for Tomador).
# Fictitious credit assessment carried in the Tomador's VC (ignored for Depositante).
RISK_CLASS = None  # None derives it from the CredentialType (PISTIS:CREDIT-ELIG:B:v1 -> B).
RECOMMENDED_LIMIT = "500"  # XRP
MAX_TERM_DAYS = 360
ASSESSMENT_DATE = None  # "AAAA-MM-DD"; None = today.


def main():
    ctx = context()
    subject = ctx.address({"tomador": "tomador", "depositante": "depositante"}[ROLE])
    request_id = REQUEST_ID or next(r["id"] for r in ctx.requests.read()
        if r["status"] == "pending" and r["subject"] == subject
        and r["issuer"] == ctx.address("emissor_de_credenciais"))
    expiration = EXPIRATION
    if expiration is None:
        expiration = int(datetime.now(timezone.utc).timestamp()) - 946684800 + 180 * 86400
    run("emissor_de_credenciais", "issue_credential", {"request_id": request_id,
        "expiration": str(expiration), "risk_class": RISK_CLASS or "",
        "recommended_limit": RECOMMENDED_LIMIT, "max_term_days": str(MAX_TERM_DAYS),
        "assessment_date": ASSESSMENT_DATE or ""})


if __name__ == "__main__":
    main()
