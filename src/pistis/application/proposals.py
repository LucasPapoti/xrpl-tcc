"""Off-ledger proposal exchange; either party can be the first signer."""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from xrpl.core.binarycodec import encode_for_signing
from xrpl.core.keypairs import derive_classic_address, is_valid_message

from src.pistis.application.common import drops, integer, proposal_id
from src.pistis.application.presentations import require_underwriting
from src.pistis.infrastructure.audit import capture_identifiers
from src.pistis.infrastructure.config import settings
from src.xrpl.extensions.codec.pistis import register_pistis_fields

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
    other = "tomador" if role == "loan_broker" else "loan_broker"
    account_field = "tomador_address" if other == "tomador" else "broker_address"
    counterparty = values.get(account_field) or ctx.address(other)
    if counterparty != ctx.address(other):
        raise ValueError("A contraparte deve corresponder à conta configurada no .env.")
    terms = {
        "TransactionType": "LoanSet", "VaultID": ctx.identifier(values, "vault_id"),
        "LoanBrokerID": ctx.identifier(values, "loan_broker_id"), "Counterparty": counterparty,
        "PrincipalRequested": drops(values.get("principal") or "100"),
        "PaymentTotal": integer(values.get("payment_total") or "1", 1),
        "PaymentInterval": integer(values.get("payment_interval") or "86400", 1),
        "GracePeriod": 3600, "InterestRate": int(rate), "LoanOriginationFee": "0",
        "LoanServiceFee": "0", "ClosePaymentFee": "0",
    }
    underwriting = require_underwriting(ctx, counterparty, terms) if role == "loan_broker" else None
    tx = ctx.ledger.sign_transaction(terms, ctx.wallet(role))
    record = {"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
              "status": "open", "transaction": tx}
    if ctx.service:
        # The counterparty keeps its own copy; nothing is stored here if the delivery fails.
        ctx.peers.post(other, "proposals", {key: record[key] for key in ("id", "created_at", "status", "transaction")})
    if underwriting:
        record["underwriting_id"] = underwriting["id"]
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
    other = "loan_broker" if role == "tomador" else "tomador"
    if tx.get("TransactionType") != "LoanSet" or tx.get("Counterparty") != ctx.address(role) or tx.get("Account") != ctx.address(other):
        raise ValueError("Somente a contraparte indicada pode aceitar esta proposta.")
    if role == "loan_broker":
        require_underwriting(ctx, tx["Account"], tx)
    result = ctx.ledger.submit(ctx.ledger.sign_counterparty(tx, ctx.wallet(role), settings.COUNTERPARTY_PREFIX))
    loan_id = next(n["CreatedNode"]["LedgerIndex"] for n in result["meta"]["AffectedNodes"]
                   if n.get("CreatedNode", {}).get("LedgerEntryType") == "Loan")
    ctx.state.update(loan_id=loan_id)
    capture_identifiers({"loan_id": loan_id})
    change_status(ctx, record, status="accepted", loan_id=loan_id, hash=result["hash"])
    response = {"hash": result["hash"], "result": result["meta"]["TransactionResult"], "loan_id": loan_id}
    return notify(ctx, other, record, response, status="accepted", loan_id=loan_id, hash=result["hash"])


def discard_proposal(ctx, role, values):
    record = selected_record(ctx, values)
    if record["transaction"]["Account"] != ctx.address(role):
        raise ValueError("Somente quem preparou a proposta pode descartá-la.")
    change_status(ctx, record, status="discarded")
    other = "tomador" if role == "loan_broker" else "loan_broker"
    return notify(ctx, other, record, {"result": "discarded"}, status="discarded")


def notify(ctx, other, record, response, **change):
    """Tell the other party about an acceptance or discard; the ledger already holds an acceptance."""
    if not ctx.service:
        return response
    try:
        ctx.peers.post(other, "proposals/status", {"id": record["id"], "fingerprint": proposal_id(record["transaction"]),
                                                   **change})
        return {**response, "peer_notified": True}
    except ValueError as exc:
        return {**response, "peer_notified": False, "warning": str(exc)}


# Peer API: each party keeps its own copy of the proposals it sent or received --------------------

def receive_proposal(ctx, sender, payload):
    me = ctx.role
    if sender not in ("loan_broker", "tomador") or me not in ("loan_broker", "tomador") or sender == me:
        raise ValueError("Propostas de LoanSet circulam apenas entre Loan Broker e Tomador.")
    tx = payload.get("transaction")
    record_id = payload.get("id")
    if not isinstance(record_id, str) or not re.fullmatch(r"[a-f0-9]{32}", record_id) or not isinstance(tx, dict):
        raise ValueError("Proposta malformada.")
    if tx.get("TransactionType") != "LoanSet" or tx.get("Account") != ctx.address(sender) or tx.get("Counterparty") != ctx.address(me):
        raise ValueError("A proposta deve ser um LoanSet da contraparte endereçado a esta conta.")
    try:
        register_pistis_fields()
        signed = (derive_classic_address(tx["SigningPubKey"]) == tx["Account"]
                  and is_valid_message(bytes.fromhex(encode_for_signing(tx)), bytes.fromhex(tx["TxnSignature"]), tx["SigningPubKey"]))
    except Exception:
        signed = False
    if not signed:
        raise ValueError("A assinatura da proposta não confere com a conta que a preparou.")
    if any(r["id"] == record_id for r in ctx.proposals.read()):
        raise ValueError("Proposta já recebida.")
    record = {"id": record_id, "created_at": payload.get("created_at"), "status": "open", "transaction": tx,
              "received_from": sender, "received_at": datetime.now(timezone.utc).isoformat()}
    ctx.proposals.append(record)
    return {"result": "received", "id": record_id, "fingerprint": proposal_id(tx)}


def receive_status(ctx, sender, payload):
    record = next((r for r in ctx.proposals.read() if r["id"] == payload.get("id")), None)
    if record is None or record["status"] != "open" or payload.get("fingerprint") != proposal_id(record["transaction"]):
        raise ValueError("Proposta aberta não encontrada com esta impressão digital.")
    tx = record["transaction"]
    if payload.get("status") == "discarded":
        if tx["Account"] != ctx.address(sender):
            raise ValueError("Somente quem preparou a proposta pode descartá-la.")
        ctx.proposals.change(record["id"], status="discarded")
        return {"result": "discarded"}
    if payload.get("status") != "accepted" or tx["Counterparty"] != ctx.address(sender):
        raise ValueError("Somente a contraparte indicada pode aceitar esta proposta.")
    # Trust the ledger, not the message: the LoanSet must be validated and have created this Loan.
    result = ctx.ledger.rpc("tx", transaction=str(payload.get("hash", "")))
    created = [n["CreatedNode"]["LedgerIndex"] for n in result.get("meta", {}).get("AffectedNodes", [])
               if n.get("CreatedNode", {}).get("LedgerEntryType") == "Loan"]
    if (not result.get("validated") or result["meta"].get("TransactionResult") != "tesSUCCESS"
            or result.get("TransactionType", result.get("tx_json", {}).get("TransactionType")) != "LoanSet"
            or payload.get("loan_id") not in created):
        raise ValueError("O ledger não confirma este LoanSet validado com o Loan informado.")
    ctx.proposals.change(record["id"], status="accepted", loan_id=payload["loan_id"], hash=payload["hash"])
    ctx.state.update(loan_id=payload["loan_id"])
    return {"result": "accepted", "loan_id": payload["loan_id"]}
