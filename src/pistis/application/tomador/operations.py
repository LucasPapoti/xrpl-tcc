"""Borrower use cases."""

from src.pistis.application.common import drops
from src.pistis.application import credentials, presentations, proposals


def accept_credential(ctx, values):
    return credentials.accept_credential(ctx, "tomador", values)


def request_credential(ctx, values):
    return credentials.request_credential(ctx, "tomador", values)


def pending_credentials(ctx, values):
    return credentials.list_credentials(ctx, "tomador", False)


def active_credentials(ctx, values):
    return credentials.list_credentials(ctx, "tomador", True)


def present_credential(ctx, values):
    return presentations.present_credential(ctx, "tomador", values)


def request_attestation(ctx, values):
    """Present the received VC to the Verifier, which then issues the on-ledger Credential."""
    return presentations.present_credential(ctx, "tomador", values, verifier="verificador")


def list_vcs(ctx, values):
    return credentials.list_vcs(ctx, "tomador")


def consult_vault(ctx, values):
    return credentials.consult_vault(ctx, values)


def prepare_loan(ctx, values):
    return proposals.create_proposal(ctx, "tomador", values)


def list_proposals(ctx, values):
    return proposals.list_proposals(ctx, "tomador", values)


def sign_submit_loan(ctx, values):
    return proposals.accept_proposal(ctx, "tomador", values)


def discard_proposal(ctx, values):
    return proposals.discard_proposal(ctx, "tomador", values)


def consult_loan(ctx, values):
    result = ctx.consult(values, "loan_id")
    node = dict(result["node"])
    if node.get("LedgerEntryType") == "Loan":
        # The ledger omits default-valued fields; make the zero balances explicit.
        node.setdefault("PaymentRemaining", 0)
        node.setdefault("PrincipalOutstanding", "0")
        node.setdefault("TotalValueOutstanding", "0")
    return {**result, "node": node}


def pay_loan(ctx, values):
    return ctx.send("tomador", {
        "TransactionType": "LoanPay", "LoanID": ctx.identifier(values, "loan_id"),
        "Amount": drops(values.get("amount") or "100"), "Flags": 0,
    })


def delete_loan(ctx, values):
    loan_id = ctx.identifier(values, "loan_id")
    result = ctx.send("tomador", {"TransactionType": "LoanDelete", "LoanID": loan_id})
    if ctx.state.read().get("loan_id") == loan_id:
        ctx.state.remove("loan_id")
    return result
