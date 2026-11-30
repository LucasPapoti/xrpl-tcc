"""Credential issuer use cases."""

from datetime import datetime, timezone
import re

from src.pistis.application.common import integer, text_hex
from src.pistis.application.credentials import account_credentials, describe_credential, snapshot
from src.pistis.application.dids import (
    CURVE, did_id, ipfs, jwk_point, resolve, role_directory, save_download, verification_key,
)
from src.pistis.infrastructure.document_crypto import encrypt_vc, signed_vc
from src.pistis.infrastructure.storage.json_store import JsonStore


def credential(ctx, values, tx_type):
    role = values.get("subject_role") or "depositante"
    if role not in ("depositante", "tomador"):
        raise ValueError("Papel do titular inválido.")
    issuer = ctx.address("emissor_de_credenciais")
    kind = values.get("credential_type") or ctx.credential_type(role, issuer)
    tx = {
        "TransactionType": tx_type, "Subject": values.get("subject_address") or ctx.address(role),
        "CredentialType": text_hex(kind),
    }
    if tx_type == "CredentialCreate" and values.get("expiration"):
        tx["Expiration"] = integer(values["expiration"])
    if tx_type == "CredentialCreate" and values.get("uri"):
        tx["URI"] = values["uri"].encode().hex().upper()
    return ctx.send("emissor_de_credenciais", tx)


def issue_credential(ctx, values):
    request = next((r for r in ctx.requests.read() if r["id"] == values.get("request_id")), None)
    if request is None or request["status"] != "pending" or request["issuer"] != ctx.address("emissor_de_credenciais"):
        raise ValueError("Selecione um pedido pendente para este Emissor.")
    # Opening the attachment is required; cryptographic VP verification is out of scope.
    request_vp(ctx, request)
    expiration = integer(values["expiration"]) if values.get("expiration") else None
    if expiration is not None and expiration > 0xFFFFFFFF:
        raise ValueError("Expiração excede o limite do XRPL.")
    issuance = request.get("issuance")
    if issuance and issuance["expiration"] != expiration:
        raise ValueError("Este pedido já possui VC preparada com outra expiração.")
    if not issuance:
        issuer_did = resolve(ctx, request["issuer"])["document"]
        key = verification_key(issuer_did, "assertionMethod")
        point = jwk_point(key["publicKeyJwk"])
        if bytes(CURVE.encode_point(point, compressed=True)).hex().upper() != ctx.wallet("emissor_de_credenciais").public_key:
            raise ValueError("A chave do DID do Emissor não corresponde à conta configurada.")
        holder = resolve(ctx, request["subject"])["document"]
        recipient_key = verification_key(holder, "keyAgreement")
        vc = {
            "@context": ["https://www.w3.org/ns/credentials/v2", {"credentialType": "urn:pistis:credentialType"}],
            "id": "urn:pistis:vc:" + request["id"], "type": ["VerifiableCredential"],
            "issuer": issuer_did["id"], "validFrom": datetime.now(timezone.utc).isoformat(),
            "credentialSubject": {"id": holder["id"], "credentialType": request["credential_type"]},
        }
        if expiration is not None:
            vc["validUntil"] = datetime.fromtimestamp(expiration + 946684800, timezone.utc).isoformat()
        identifier = key["id"] if not key["id"].startswith("#") else issuer_did["id"] + key["id"]
        vc = signed_vc(vc, ctx.wallet("emissor_de_credenciais"), identifier)
        key_id = recipient_key["id"]
        recipient = holder["id"] + key_id if key_id.startswith("#") else key_id
        envelope = encrypt_vc(vc, recipient_key["publicKeyJwk"], recipient,
                              ctx.wallet("emissor_de_credenciais"), identifier)
        cid = ipfs(ctx).add_json(envelope)
        issuance = {"cid": cid, "uri": "ipfs://" + cid, "expiration": expiration}
        ctx.requests.change(request["id"], issuance=issuance)
    result = credential(ctx, {"subject_role": request["subject_role"], "subject_address": request["subject"],
                             "credential_type": request["credential_type"], "expiration": values.get("expiration", ""),
                             "uri": issuance["uri"]}, "CredentialCreate")
    ctx.requests.change(request["id"], status="issued", hash=result["hash"])
    return {**result, "vc_uri": issuance["uri"], "vp_verification": "out_of_scope"}


def selected_request(ctx, values):
    request = next((r for r in ctx.requests.read() if r["id"] == values.get("request_id")), None)
    if not request or request["issuer"] != ctx.address("emissor_de_credenciais"):
        raise ValueError("Pedido não encontrado para este Emissor.")
    return request


def request_vp(ctx, request):
    if not re.fullmatch(r"[a-f0-9]{32}", request["id"]):
        raise ValueError("Identificador de pedido inválido.")
    path = role_directory(ctx, "emissor_de_credenciais") / "upload" / (request["id"] + ".vp.json")
    if not path.is_file() or path.is_symlink():
        raise ValueError("VP não encontrada. Crie um novo pedido com o anexo.")
    return JsonStore(path).read()


def consult_request(ctx, values):
    request = selected_request(ctx, values)
    return {"request": request, "vp": request_vp(ctx, request), "vp_verification": "out_of_scope"}


def download_vp(ctx, values):
    request = selected_request(ctx, values)
    name = request["subject"] + "-" + request["id"] + ".vp.json"
    return save_download(ctx, "emissor_de_credenciais", name, request_vp(ctx, request))


def list_requests(ctx, values):
    account = ctx.address("emissor_de_credenciais")
    return {"requests": [r for r in ctx.requests.read() if r["status"] == "pending" and r["issuer"] == account]}


def revoke_credential(ctx, values):
    return credential(ctx, values, "CredentialDelete")


def consult_credentials(ctx, values):
    role = values.get("subject_role") or "depositante"
    if role not in ("depositante", "tomador"):
        raise ValueError("Selecione Depositante ou Tomador.")
    account = ctx.address("emissor_de_credenciais")
    ledger_hash, close_time = snapshot(ctx)
    requested = {(r["subject"], text_hex(r["credential_type"])) for r in ctx.requests.read()
                 if r["issuer"] == account and r["subject_role"] == role}
    items = []
    for obj in account_credentials(ctx, account, ledger_hash):
        if obj["Issuer"] == account and (obj["Subject"] == ctx.address(role) or (obj["Subject"], obj["CredentialType"]) in requested):
            items.append(describe_credential(obj, close_time))
    return {"ledger_hash": ledger_hash, "subject_role": role, "credentials": items}
