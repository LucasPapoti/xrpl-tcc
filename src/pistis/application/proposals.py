"""Off-ledger proposal exchange; either party can be the first signer."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from src.pistis.application.common import drops, integer, proposal_id
from src.pistis.infrastructure.audit import capture_identifiers
from src.pistis.infrastructure.config import settings

PUBLIC_FIELDS = ("Account", "Counterparty", "VaultID", "LoanBrokerID", "PrincipalRequested",
                 "PaymentTotal", "PaymentInterval", "InterestRate", "GracePeriod",
                 "LoanOriginationFee", "LoanServiceFee", "ClosePaymentFee", "Sequence", "Fee", "LastLedgerSequence")


def open_records(ctx):
    records = [r for r in ctx.proposals.read() if r["status"] == "open"]
    legacy = ctx.pending.read()
    if legacy:
        records.append({"id": proposal_id(legacy), "status": "open", "transaction": legacy, "legacy": True})
    return records


def public_record(record, account):
    tx = record["transaction"]
    return {"id": record["id"], "fingerprint": proposal_id(tx), "created_at": record.get("created_at"),
            "status": record["status"], "direction": "outgoing" if tx["Account"] == account else "incoming",
            "terms": {key: tx[key] for key in PUBLIC_FIELDS if key in tx}}


def list_proposals(ctx, role, values):
    account = ctx.address(role)
    return {"proposals": [public_record(r, account) for r in open_records(ctx)
                          if account in (r["transaction"]["Account"], r["transaction"]["Counterparty"])]}


def create_proposal(ctx, role, values):
    ctx.ensure_no_pending(role)
    try:
        rate = Decimal(str(values.get("interest_rate") or "0")) * 1000
        if not rate.is_finite() or rate < 0 or rate != rate.to_integral_value():
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("Juros inválidos: informe uma porcentagem com até três casas decimais.") from None
    other = "borrower" if role == "loan_broker" else "loan_broker"
    account_field = "borrower_address" if other == "borrower" else "broker_address"
    counterparty = values.get(account_field) or ctx.address(other)
    if counterparty != ctx.address(other):
        raise ValueError("A contraparte deve corresponder à conta configurada no .env.")
    tx = ctx.ledger.sign_transaction({
        "TransactionType": "LoanSet", "VaultID": ctx.identifier(values, "vault_id"),
        "LoanBrokerID": ctx.identifier(values, "loan_broker_id"), "Counterparty": counterparty,
        "PrincipalRequested": drops(values.get("principal") or "100"),
        "PaymentTotal": integer(values.get("payment_total") or "1", 1),
        "PaymentInterval": integer(values.get("payment_interval") or "86400", 1),
        "GracePeriod": 3600, "InterestRate": int(rate), "LoanOriginationFee": "0",
        "LoanServiceFee": "0", "ClosePaymentFee": "0",
    }, ctx.wallet(role))
    record = {"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
              "status": "open", "transaction": tx}
    ctx.proposals.append(record)
    return {"result": "prepared", "proposal": public_record(record, ctx.address(role))}


def selected_record(ctx, values):
    record = next((r for r in open_records(ctx) if r["id"] == values.get("proposal_id")), None)
    if record is None:
        raise ValueError("Selecione uma proposta aberta.")
    if values.get("proposal_fingerprint") != proposal_id(record["transaction"]):
        raise ValueError("A proposta mudou. Consulte novamente e revise os termos.")
    return record


def change_status(ctx, record, **values):
    if record.get("legacy"):
        ctx.proposals.append({**record, **values, "legacy": False})
        ctx.pending.clear()
    else:
        ctx.proposals.change(record["id"], **values)


def accept_proposal(ctx, role, values):
    record = selected_record(ctx, values)
    tx = record["transaction"]
    other = "loan_broker" if role == "borrower" else "borrower"
    if tx.get("TransactionType") != "LoanSet" or tx.get("Counterparty") != ctx.address(role) or tx.get("Account") != ctx.address(other):
        raise ValueError("Somente a contraparte indicada pode aceitar esta proposta.")
    result = ctx.ledger.submit(ctx.ledger.sign_counterparty(tx, ctx.wallet(role), settings.COUNTERPARTY_PREFIX))
    loan_id = next(n["CreatedNode"]["LedgerIndex"] for n in result["meta"]["AffectedNodes"]
                   if n.get("CreatedNode", {}).get("LedgerEntryType") == "Loan")
    ctx.state.update(loan_id=loan_id)
    capture_identifiers({"loan_id": loan_id})
    change_status(ctx, record, status="accepted", loan_id=loan_id, hash=result["hash"])
    return {"hash": result["hash"], "result": result["meta"]["TransactionResult"], "loan_id": loan_id}


def discard_proposal(ctx, role, values):
    record = selected_record(ctx, values)
    if record["transaction"]["Account"] != ctx.address(role):
        raise ValueError("Somente quem preparou a proposta pode descartá-la.")
    change_status(ctx, record, status="discarded")
    return {"result": "discarded"}
