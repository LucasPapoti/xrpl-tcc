from src.pistis.application.common import proposal_id
from src.pistis.application.proposals import open_records
from tests.utils.did import context, run

PROPOSAL_ID = None  # None selects the latest open proposal addressed to the Tomador.


def main():
    ctx = context()
    account = ctx.address("tomador")
    records = [r for r in open_records(ctx) if r["transaction"].get("Counterparty") == account]
    record = next(r for r in reversed(records) if not PROPOSAL_ID or r["id"] == PROPOSAL_ID)
    run("tomador", "sign_submit_loan", {"proposal_id": record["id"],
        "proposal_fingerprint": proposal_id(record["transaction"])})


if __name__ == "__main__":
    main()
