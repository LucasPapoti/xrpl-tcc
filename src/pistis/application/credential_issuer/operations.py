"""Credential issuer use cases."""

from src.pistis.application import offchain
from src.pistis.application.common import integer, text_hex
from src.pistis.application.credentials import account_credentials, describe_credential, snapshot


def credential(ctx, values, tx_type):
    role = values.get("subject_role") or "depositor"
    if role not in ("depositor", "borrower"):
        raise ValueError("Papel do titular inválido.")
    issuer = ctx.address("credential_issuer")
    kind = values.get("credential_type") or ctx.credential_type(role, issuer)
    tx = {
        "TransactionType": tx_type, "Subject": values.get("subject_address") or ctx.address(role),
        "CredentialType": text_hex(kind),
    }
    summary = None
    if tx_type == "CredentialCreate" and role == "borrower" and offchain.enabled(values):
        # N05: DID do Emissor, VC cifrada no armazenamento, URI e Expiration = validUntil
        fields, summary = offchain.issuance_fields(ctx, role, tx["Subject"], kind)
        tx.update(fields)
        if values.get("expiration"):  # vale o validUntil da VC; avisar em vez de ignorar
            summary["expiration_informada_ignorada"] = values["expiration"]
    elif tx_type == "CredentialCreate" and values.get("expiration"):
        tx["Expiration"] = integer(values["expiration"])
    result = ctx.send("credential_issuer", tx)
    return {**result, "offchain": summary} if summary else result


def issue_credential(ctx, values):
    request = next((r for r in ctx.requests.read() if r["id"] == values.get("request_id")), None)
    if request is None or request["status"] != "pending" or request["issuer"] != ctx.address("credential_issuer"):
        raise ValueError("Selecione um pedido pendente para este Emissor.")
    result = credential(ctx, {"subject_role": request["subject_role"], "subject_address": request["subject"],
                             "credential_type": request["credential_type"], "expiration": values.get("expiration", ""),
                             "offchain": values.get("offchain"), "sem_uri": values.get("sem_uri")}, "CredentialCreate")
    ctx.requests.change(request["id"], status="issued", hash=result["hash"])
    return result


def list_requests(ctx, values):
    account = ctx.address("credential_issuer")
    return {"requests": [r for r in ctx.requests.read() if r["status"] == "pending" and r["issuer"] == account]}


def revoke_credential(ctx, values):
    return credential(ctx, values, "CredentialDelete")


def consult_credentials(ctx, values):
    role = values.get("subject_role") or "depositor"
    if role not in ("depositor", "borrower"):
        raise ValueError("Selecione Depositante ou Tomador.")
    account = ctx.address("credential_issuer")
    ledger_hash, close_time = snapshot(ctx)
    requested = {(r["subject"], text_hex(r["credential_type"])) for r in ctx.requests.read()
                 if r["issuer"] == account and r["subject_role"] == role}
    items = []
    for obj in account_credentials(ctx, account, ledger_hash):
        if obj["Issuer"] == account and (obj["Subject"] == ctx.address(role) or (obj["Subject"], obj["CredentialType"]) in requested):
            items.append(describe_credential(obj, close_time))
    return {"ledger_hash": ledger_hash, "subject_role": role, "credentials": items}
