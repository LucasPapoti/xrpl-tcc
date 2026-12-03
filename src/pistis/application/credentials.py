"""Credential requests, the holder's received VCs and ledger-backed credential/Vault queries.

The Issuer delivers each VC (encrypted, on IPFS) to the holder's local register data/<role>/vcs.jsonl;
the on-ledger Credential is created by the Verifier after it checks the VC.
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from xrpl.core.addresscodec import is_valid_classic_address

from src.pistis.application.common import text_hex
from src.pistis.application.dids import did_id, document_json, ipfs, role_directory, save_download
from src.pistis.infrastructure.document_crypto import decrypt_vc, utc_now
from src.pistis.infrastructure.ipfs import cid_from_uri
from src.pistis.infrastructure.storage.json_store import JsonLinesStore, JsonStore

HOLDERS = ("depositante", "tomador")
VC_FIELDS = ("id", "uri", "issuer", "subject", "subject_role", "credential_type", "valid_until", "request_id")


def check_verifier_accepts(ctx, issuer, kind):
    """Refuse a type the Verifier would not attest for this Issuer, when its policy is readable here."""
    if ctx.service or not ctx.policy_file.is_file():
        return
    if (issuer, kind) not in ctx.verifier_policy():
        raise ValueError("O Verificador não aceita este par (Emissor, CredentialType) em sua política.")


def request_credential(ctx, role, values):
    issuer = values.get("issuer") or ctx.address("emissor_de_credenciais")
    if not is_valid_classic_address(issuer):
        raise ValueError("Endereço do Emissor inválido.")
    # rules.json lists the Verifier (the on-ledger issuer), so the default type is the role's first accepted type.
    kind = values.get("credential_type") or ctx.pairs(role)[0][1]
    text_hex(kind)
    check_verifier_accepts(ctx, issuer, kind)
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
    elif values.get("credential_type"):
        issuer = values.get("issuer") or ctx.address("verificador")
        kind = text_hex(values["credential_type"])
    else:
        # No type given: the single Credential this account still has to accept from the issuer.
        issuer = values.get("issuer") or ctx.address("verificador")
        pending = [c for c in list_credentials(ctx, role, False)["credentials"] if c["issuer"] == issuer]
        if len(pending) != 1:
            raise ValueError("Nenhuma Credential pendente do Verificador para aceitar." if not pending else
                             "Há mais de uma Credential pendente do Verificador: informe credential_id ou credential_type.")
        kind = pending[0]["credential_type_hex"]
    return ctx.send(role, {"TransactionType": "CredentialAccept", "Issuer": issuer, "CredentialType": kind})


# Holder: VCs received from the Issuer --------------------------------------------------------------

def vcs(ctx, role):
    return JsonLinesStore(role_directory(ctx, role) / "vcs.jsonl")


def received_vcs(ctx, role):
    return vcs(ctx, role).read()


def vc_uuid(vc_id):
    try:
        if not isinstance(vc_id, str) or not vc_id.startswith("urn:uuid:"):
            raise ValueError
        return UUID(vc_id.removeprefix("urn:uuid:"))
    except ValueError:
        raise ValueError("O id da VC deve ser urn:uuid:<uuid>.") from None


def store_vc(ctx, role, record):
    """Record a VC delivered to this holder; delivering the same VC again changes nothing."""
    if role not in HOLDERS:
        raise ValueError("Somente Depositante e Tomador recebem VCs.")
    if not isinstance(record, dict):
        raise ValueError("Registro de VC inválido.")
    vc_uuid(record.get("id"))
    if not isinstance(record.get("uri"), str) or not record["uri"].startswith("ipfs://"):
        raise ValueError("A URI da VC deve ser ipfs://<CID>.")
    cid_from_uri(record["uri"])
    if record.get("subject_role") != role or record.get("subject") != ctx.address(role):
        raise ValueError("A VC entregue pertence a outro titular.")
    if not isinstance(record.get("issuer"), str) or not is_valid_classic_address(record["issuer"]):
        raise ValueError("Endereço do Emissor da VC inválido.")
    if not isinstance(record.get("credential_type"), str):
        raise ValueError("Informe o CredentialType da VC.")
    text_hex(record["credential_type"])
    store = vcs(ctx, role)
    existing = next((r for r in store.read() if r["id"] == record["id"]), None)
    if existing is not None:
        return existing
    stored = {**{name: record.get(name) for name in VC_FIELDS}, "received_at": utc_now()}
    store.append(stored)
    return stored


def deliver_vc(ctx, role, record):
    """Issuer side: hand the VC record to the holder (peer API in service mode, local register otherwise)."""
    if ctx.service:
        return ctx.peers.post(role, "issued-credentials", record)
    return store_vc(ctx, role, record)


def receive_vc(ctx, sender, payload):
    """Holder side of the peer API: the Issuer's service delivers an issued VC."""
    if sender != "emissor_de_credenciais" or ctx.role not in HOLDERS:
        raise ValueError("Somente o Emissor de Credenciais entrega VCs a Depositante ou Tomador.")
    if not isinstance(payload, dict) or payload.get("issuer") != ctx.address("emissor_de_credenciais"):
        raise ValueError("A VC não foi emitida pelo Emissor configurado em EMISSOR_DE_CREDENCIAIS_ADDRESS.")
    stored = store_vc(ctx, ctx.role, payload)
    return {"result": "stored", "id": stored["id"]}


def list_vcs(ctx, role):
    return {"vcs": list(reversed(received_vcs(ctx, role)))}


def selected_vc(ctx, role, values):
    records = received_vcs(ctx, role)
    if not records:
        raise ValueError("Nenhuma VC recebida do Emissor para este titular. Peça a credencial e aguarde a emissão.")
    if values.get("vc_id"):
        record = next((r for r in records if r["id"] == values["vc_id"]), None)
    elif values.get("credential_type"):
        record = next((r for r in reversed(records) if r["credential_type"] == values["credential_type"]), None)
    else:
        record = records[-1]
    if record is None:
        raise ValueError("Nenhuma VC recebida corresponde à seleção.")
    return record


def credential_envelope(ctx, role, values):
    """Encrypted VC of one of this holder's received VCs (its IPFS URI comes from the local register)."""
    record = selected_vc(ctx, role, values)
    envelope = ipfs(ctx).get_json(record["uri"])
    recipient = envelope.get("recipient")
    if (envelope.get("type") != "PistisEncryptedVC" or not isinstance(recipient, str)
            or not recipient.startswith(did_id(ctx.address(role)) + "#")):
        raise ValueError("O envelope cifrado não corresponde a este titular.")
    return record, record["uri"], envelope


def holder_vc(ctx, role, values):
    record, uri, envelope = credential_envelope(ctx, role, values)
    vc = decrypt_vc(envelope, ctx.encryption_key(role))
    if vc.get("credentialSubject", {}).get("id") != did_id(ctx.address(role)):
        raise ValueError("A VC decifrada não pertence a este titular.")
    if vc.get("id") != record["id"]:
        raise ValueError("A VC decifrada não corresponde ao registro recebido do Emissor.")
    return record, uri, vc


def download_vc(ctx, role, values):
    record, _, envelope = credential_envelope(ctx, role, values)
    return save_download(ctx, role, vc_uuid(record["id"]).hex + ".vc.encrypted.json", envelope)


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
