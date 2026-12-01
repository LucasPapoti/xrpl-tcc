from tests.utils.did import context, run

ROLE = "tomador"  # "depositante" or "tomador".
REQUEST_ID = None  # None selects this role's first pending request.
EXPIRATION = None  # Seconds since 2000-01-01 UTC; None = validity of the type in the methodology.
# Fictitious credit assessment carried in the Tomador's VC (ignored for Depositante).
RISK_CLASS = None  # Always the class of the CredentialType (PISTIS:CREDIT-ELIG:B:v1 -> B).
RECOMMENDED_LIMIT = None  # XRP; None = ceiling of the class in the methodology.
MAX_TERM_DAYS = None  # None = ceiling of the class in the methodology.
ASSESSMENT_DATE = None  # "AAAA-MM-DD"; None = today.


def main():
    ctx = context()
    subject = ctx.address({"tomador": "tomador", "depositante": "depositante"}[ROLE])
    request_id = REQUEST_ID or next(r["id"] for r in ctx.requests.read()
        if r["status"] == "pending" and r["subject"] == subject
        and r["issuer"] == ctx.address("emissor_de_credenciais"))
    run("emissor_de_credenciais", "issue_credential", {"request_id": request_id,
        "expiration": str(EXPIRATION or ""), "risk_class": RISK_CLASS or "",
        "recommended_limit": RECOMMENDED_LIMIT or "", "max_term_days": str(MAX_TERM_DAYS or ""),
        "assessment_date": ASSESSMENT_DATE or ""})


if __name__ == "__main__":
    main()
