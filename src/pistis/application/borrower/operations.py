"""Borrower use cases."""

from src.pistis.application.common import drops
from src.pistis.application import credentials, offchain, proposals


def accept_credential(ctx, values):
    result = credentials.accept_credential(ctx, "borrower", values)
    if offchain.enabled(values):  # N05: o Tomador publica o DID ao aceitar
        try:
            did = offchain.publish_holder_did(ctx, "borrower")
        except Exception as exc:  # noqa: BLE001 -- o aceite já foi validado; não o perder
            did = {"erro": f"{type(exc).__name__}: {exc}"}
        result = {**result, "did": did}
    return result


def request_credential(ctx, values):
    return credentials.request_credential(ctx, "borrower", values)


def pending_credentials(ctx, values):
    return credentials.list_credentials(ctx, "borrower", False)


def active_credentials(ctx, values):
    return credentials.list_credentials(ctx, "borrower", True)


def consult_vault(ctx, values):
    return credentials.consult_vault(ctx, values)


def prepare_loan(ctx, values):
    return proposals.create_proposal(ctx, "borrower", values)


def list_proposals(ctx, values):
    return proposals.list_proposals(ctx, "borrower", values)


def sign_submit_loan(ctx, values):
    return proposals.accept_proposal(ctx, "borrower", values)


def discard_proposal(ctx, values):
    return proposals.discard_proposal(ctx, "borrower", values)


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
    return ctx.send("borrower", {
        "TransactionType": "LoanPay", "LoanID": ctx.identifier(values, "loan_id"),
        "Amount": drops(values.get("amount") or "100"), "Flags": 0,
    })


def delete_loan(ctx, values):
    loan_id = ctx.identifier(values, "loan_id")
    result = ctx.send("borrower", {"TransactionType": "LoanDelete", "LoanID": loan_id})
    if ctx.state.read().get("loan_id") == loan_id:
        ctx.state.remove("loan_id")
    return result
