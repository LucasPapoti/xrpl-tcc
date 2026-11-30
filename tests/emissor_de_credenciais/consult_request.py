from tests.utils.did import context, run

REQUEST_ID = None  # None selects the first pending request for this issuer.


def main():
    ctx = context()
    request_id = REQUEST_ID or next(r["id"] for r in ctx.requests.read()
        if r["status"] == "pending" and r["issuer"] == ctx.address("emissor_de_credenciais"))
    run("emissor_de_credenciais", "consult_request", {"request_id": request_id})


if __name__ == "__main__":
    main()

