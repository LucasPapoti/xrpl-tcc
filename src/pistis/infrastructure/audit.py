"""One JSONL audit entry per operation, without raw payloads or secrets."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

_CURRENT = ContextVar("pistis_operation_log", default=None)
_WRITE_LOCK = Lock()


def capture_transaction(transaction):
    record = _CURRENT.get()
    if record is None:
        return
    fields = (
        "TransactionType", "Account", "Subject", "Issuer", "Destination", "Counterparty",
        "VaultID", "LoanBrokerID", "LoanID", "DomainID", "BorrowerDomainID", "CredentialType",
        "Amount", "PrincipalRequested", "PaymentTotal", "PaymentInterval", "InterestRate",
    )
    record["transaction"] = {key: transaction[key] for key in fields if key in transaction}


def capture_result(result):
    record = _CURRENT.get()
    if record is None or not isinstance(result, dict):
        return
    tx_json = result.get("tx_json")
    tx_json = tx_json if isinstance(tx_json, dict) else {}
    meta = result.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    tx_hash = result.get("hash") or tx_json.get("hash")
    if tx_hash:
        record["hash"] = tx_hash
    for key in ("ledger_index", "ledger_hash", "validated"):
        if key in result:
            record[key] = result[key]
    for key in ("cid", "uri", "vc_uri", "did"):
        if isinstance(result.get(key), str):
            record[key] = result[key]
    code = (meta.get("TransactionResult") or result.get("engine_result")
            or result.get("error") or result.get("result"))
    if isinstance(code, str):
        record["result"] = code
    record["status"] = "error" if result.get("error") else "success"
    created = [
        {"type": node["CreatedNode"]["LedgerEntryType"], "id": node["CreatedNode"]["LedgerIndex"]}
        for node in meta.get("AffectedNodes", []) if "CreatedNode" in node
    ]
    if created:
        record["created_objects"] = created


def capture_identifiers(values):
    record = _CURRENT.get()
    if record is not None:
        record.setdefault("identifiers", {}).update({
            key: value for key, value in values.items()
            if key in ("depositante_domain_id", "tomador_domain_id", "vault_id", "loan_broker_id", "loan_id")
        })


@contextmanager
def operation_log(path, role, operation, source):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": source, "role": role, "operation": operation,
        "status": "success", "result": "completed",
    }
    # Open before the operation: an unwritable log must not trigger a transaction.
    with path.open("a", encoding="utf-8") as stream:
        token = _CURRENT.set(record)
        try:
            yield
        except Exception as exc:
            record["status"] = "error"
            record["error_type"] = type(exc).__name__
            if record["result"] == "completed":
                record["result"] = "error"
            # Never persist arbitrary exception text, which may contain credentials.
            match = re.match(r"^(tes|tec|tef|tem|tel|ter)[A-Z0-9_]+(?:$|\s)", str(exc))
            if match:
                record["result"] = match.group().strip()
            raise
        finally:
            _CURRENT.reset(token)
            record["completed_at"] = datetime.now(timezone.utc).isoformat()
            with _WRITE_LOCK:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
