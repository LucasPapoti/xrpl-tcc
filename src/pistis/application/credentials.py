"""Credential requests and ledger-backed credential/Vault queries."""

from datetime import datetime, timezone
from uuid import uuid4

from xrpl.core.addresscodec import is_valid_classic_address

from src.pistis.application.common import text_hex
from src.pistis.application.dids import did_id, document_json, ipfs, role_directory, save_download
from src.pistis.infrastructure.document_crypto import decrypt_vc
from src.pistis.infrastructure.storage.json_store import JsonStore


def request_credential(ctx, role, values):
    issuer = values.get("issuer") or ctx.address("emissor_de_credenciais")
    if not is_valid_classic_address(issuer):
        raise ValueError("Endereço do Emissor inválido.")
    kind = values.get("credential_type") or ctx.credential_type(role, issuer)
    text_hex(kind)
    subject = ctx.address(role)
    # The VP to the Issuer is optional: evidence for the off-ledger assessment, never sent onward.
    vp = document_json(values["vp_document"]) if values.get("vp_document") else None
    if ctx.service:
        # The request inbox lives only in the Issuer's service.
        if issuer != ctx.address("emissor_de_credenciais"):
            raise ValueError("Este serviço só envia pedidos ao Emissor configurado em EMISSOR_DE_CREDENCIAIS_ADDRESS.")
        record = ctx.peers.post("emissor_de_credenciais", "credential-requests", {
            "subject_role": role, "subject": subject, "issuer": issuer, "credential_type": kind, "vp": vp})
        return {"result": "requested", "request": record}
    return {"result": "requested", "request": register_request(ctx, role, subject, issuer, kind, vp)}


def register_request(ctx, role, subject, issuer, kind, vp):
    if vp is not None and (vp.get("holder") != did_id(subject) or "VerifiablePresentation" not in vp.get("type", [])):
        raise ValueError("A VP anexada deve ser uma VerifiablePresentation deste titular.")
    if any(r["status"] == "pending" and (r["subject"], r["issuer"], r["credential_type"]) == (subject, issuer, kind)
           for r in ctx.requests.read()):
        raise ValueError("Já existe um pedido pendente para esta credencial.")
    record = {"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
              "subject_role": role, "subject": subject, "issuer": issuer,
              "credential_type": kind, "status": "pending", "vp_attached": vp is not None}
    if vp is not None:
        # Private local inbox, never uploaded to IPFS or copied to operation logs.
        JsonStore(role_directory(ctx, "emissor_de_credenciais") / "upload" / (record["id"] + ".vp.json")).write(vp)
    ctx.requests.append(record)
    return record


def receive_request(ctx, sender, payload):
    """Issuer side of the peer API: a holder service delivers a credential request."""
    role = payload.get("subject_role")
    if role not in ("depositante", "tomador") or sender != role:
        raise ValueError("Somente o serviço do próprio titular pode pedir sua credencial.")
    subject, issuer, kind = payload.get("subject"), payload.get("issuer"), payload.get("credential_type")
    if subject != ctx.address(role):
        raise ValueError("O titular do pedido não corresponde à conta pública configurada para o papel.")
    if issuer != ctx.address("emissor_de_credenciais"):
        raise ValueError("O pedido é destinado a outro Emissor.")
    if not isinstance(kind, str):
        raise ValueError("Informe o CredentialType.")
    text_hex(kind)
    vp = payload.get("vp")
    if vp is not None and not isinstance(vp, dict):
        raise ValueError("A VP anexada deve ser um objeto JSON.")
    return register_request(ctx, role, subject, issuer, kind, vp)


def snapshot(ctx):
    result = ctx.ledger.rpc("ledger", ledger_index="validated", transactions=False, expand=False)
    ledger = result["ledger"]
    return result.get("ledger_hash") or ledger["ledger_hash"], int(ledger["close_time"])


def account_credentials(ctx, account, ledger_hash):
    objects, marker = [], None
    while True:
        params = {"account": account, "type": "credential", "ledger_hash": ledger_hash, "limit": 400}
        if marker is not None:
            params["marker"] = marker
        result = ctx.ledger.rpc("account_objects", **params)
        objects.extend(result["account_objects"])
        marker = result.get("marker")
        if marker is None:
            return objects


def describe_credential(obj, close_time):
    kind = obj["CredentialType"]
    try:
        kind = bytes.fromhex(kind).decode("utf-8")
    except (ValueError, UnicodeError):
        pass
    try:
        uri = bytes.fromhex(obj.get("URI", "")).decode("utf-8")
    except (ValueError, UnicodeError):
        uri = ""
    return {"id": obj.get("index", ""), "subject": obj["Subject"], "issuer": obj["Issuer"], "uri": uri,
            "credential_type": kind, "credential_type_hex": obj["CredentialType"],
            "accepted": bool(obj.get("Flags", 0) & 0x10000),
            "expired": close_time > obj.get("Expiration", 0xFFFFFFFF),
            "expiration": obj.get("Expiration")}


def list_credentials(ctx, role, accepted):
    account = ctx.address(role)
    ledger_hash, close_time = snapshot(ctx)
    credentials = [describe_credential(obj, close_time) for obj in account_credentials(ctx, account, ledger_hash)
                   if obj["Subject"] == account]
    return {"ledger_hash": ledger_hash, "credentials": [c for c in credentials
            if c["accepted"] == accepted and not c["expired"]]}


def accept_credential(ctx, role, values):
    selected = values.get("credential_id")
    if selected:
        credentials = list_credentials(ctx, role, False)["credentials"]
        credential = next((c for c in credentials if c["id"] == selected), None)
        if credential is None:
            raise ValueError("A credencial selecionada não está mais pendente para esta conta.")
        issuer, kind = credential["issuer"], credential["credential_type_hex"]
    else:
        issuer = values.get("issuer") or ctx.address("emissor_de_credenciais")
        kind = text_hex(values.get("credential_type") or ctx.credential_type(role, issuer))
    return ctx.send(role, {"TransactionType": "CredentialAccept", "Issuer": issuer, "CredentialType": kind})


def credential_envelope(ctx, role, values):
    """Encrypted VC referenced by the URI of one of this holder's Credentials."""
    account = ctx.address(role)
    ledger_hash, _ = snapshot(ctx)
    candidates = [obj for obj in account_credentials(ctx, account, ledger_hash)
                  if obj["Subject"] == account and obj.get("URI")]
    selected = values.get("credential_id")
    obj = next((obj for obj in candidates if not selected or obj.get("index") == selected), None)
    if obj is None:
        raise ValueError("Credential com URI não encontrada para este titular.")
    uri = bytes.fromhex(obj["URI"]).decode("utf-8")
    envelope = ipfs(ctx).get_json(uri)
    if envelope.get("type") != "PistisEncryptedVC" or not envelope.get("recipient", "").startswith(did_id(account) + "#"):
        raise ValueError("O envelope cifrado não corresponde a este titular.")
    return obj, uri, envelope


def holder_vc(ctx, role, values):
    obj, uri, envelope = credential_envelope(ctx, role, values)
    vc = decrypt_vc(envelope, ctx.encryption_key(role))
    if vc.get("credentialSubject", {}).get("id") != did_id(ctx.address(role)):
        raise ValueError("A VC decifrada não pertence a este titular.")
    return obj, uri, vc


def download_vc(ctx, role, values):
    obj, _, envelope = credential_envelope(ctx, role, values)
    return save_download(ctx, role, obj["index"] + ".vc.encrypted.json", envelope)


def consult_vault(ctx, values):
    vault_id = ctx.identifier(values, "vault_id")
    ledger_hash, _ = snapshot(ctx)
    def entry(**params):
        return ctx.ledger.rpc("ledger_entry", **params, ledger_hash=ledger_hash)["node"]
    vault = entry(index=vault_id)
    if vault.get("LedgerEntryType") != "Vault":
        raise ValueError("O identificador não corresponde a um Vault.")
    issuance = entry(mpt_issuance=vault["ShareMPTID"])
    domains = {"depositante": issuance.get("DomainID"), "tomador": vault.get("BorrowerDomainID")}
    policies = {}
    for role, domain_id in domains.items():
        if not domain_id:
            policies[role] = {"domain_id": None, "credentials": []}
            continue
        domain = entry(index=domain_id)
        pairs = []
        for item in domain["AcceptedCredentials"]:
            pair = item["Credential"]
            try:
                kind = bytes.fromhex(pair["CredentialType"]).decode("utf-8")
            except (ValueError, UnicodeError):
                kind = pair["CredentialType"]
            pairs.append({"issuer": pair["Issuer"], "credential_type": kind})
        policies[role] = {"domain_id": domain_id, "credentials": pairs}
    return {"vault_id": vault_id, "ledger_hash": ledger_hash, "policies": policies, "vault": vault}
