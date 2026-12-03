"""Credential issuer use cases: the Issuer assesses and issues only the VC (off-ledger).

The XLS-70 Credential is created by the Verifier after it checks the VC. The VC's revocation status lives
in the Issuer's Bitstring Status List (status_list.py); issued VCs are recorded in data/<issuer>/issued.jsonl.
"""

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from uuid import UUID

from src.pistis.application import credentials, methodology, status_list
from src.pistis.application.common import integer
from src.pistis.application.dids import (
    ipfs, methodology_uri, resolve, role_directory, save_download, verification_key,
)
from src.pistis.infrastructure.document_crypto import encrypt_vc, parse_datetime, sign_document, utc_now
from src.pistis.infrastructure.storage.json_store import JsonLinesStore, JsonStore

VC_CONTEXT = ["https://www.w3.org/ns/credentials/v2", "https://pistis.example/credentials/v1"]
RIPPLE_EPOCH = 946684800
ISSUER = "emissor_de_credenciais"
HOLDERS = ("depositante", "tomador")


def issued(ctx):
    """Local register of the VCs this Issuer issued (private; the public status is the status list)."""
    return JsonLinesStore(role_directory(ctx, ISSUER) / "issued.jsonl")


def mark(ctx, vc_id, **values):
    store = issued(ctx)
    records = store.read()
    for record in records:
        if record["vc_id"] == vc_id:
            record.update(values)
    store.write(records)


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def assessment(values, credential_type, ceilings):
    """Credit assessment informed by the Issuer (fictitious in the PoC; the analysis is out of scope).

    The class comes from the CredentialType; limit and term default to the class ceilings of the
    published methodology and cannot exceed them."""
    match = re.search(r"CREDIT-ELIG:([A-Z]):", credential_type)
    if not match:
        raise ValueError("O tipo de credencial do Tomador deve indicar a classe (PISTIS:CREDIT-ELIG:<classe>:v1).")
    risk_class = match.group(1)
    if (values.get("risk_class") or risk_class).strip() != risk_class:
        raise ValueError(f"A classe de risco é a do tipo de credencial ({risk_class}).")
    max_limit = Decimal(ceilings["limiteRecomendadoMaximo"]["value"])
    max_term = int(ceilings["prazoMaximoDias"])
    try:
        limit = Decimal(str(values.get("recommended_limit") or max_limit))
        if not limit.is_finite() or limit <= 0 or limit != limit.quantize(Decimal("0.000001")):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("Limite recomendado inválido: informe um valor positivo em XRP, até seis casas.") from None
    if limit > max_limit:
        raise ValueError(f"O limite excede o teto da classe {risk_class} ({max_limit} XRP) na metodologia.")
    term = integer(values.get("max_term_days") or str(max_term), 1)
    if term > max_term:
        raise ValueError(f"O prazo excede o máximo da classe {risk_class} ({max_term} dias) na metodologia.")
    assessed = values.get("assessment_date") or date.today().isoformat()
    try:
        date.fromisoformat(assessed)
    except ValueError:
        raise ValueError("Data da avaliação inválida: use AAAA-MM-DD.") from None
    return {"riskClass": risk_class,
            "recommendedLimit": {"value": format(limit.normalize(), "f"), "currency": "XRP"},
            "maxTermDays": term,
            "assessmentDate": assessed}


def build_vc(request, issuer_did, holder_did, expiration, values, rules):
    vc = {"@context": list(VC_CONTEXT), "id": "urn:uuid:" + str(UUID(request["id"])),
          "issuer": issuer_did["id"], "validFrom": iso(datetime.now(timezone.utc).timestamp())}
    if expiration is not None:
        vc["validUntil"] = iso(expiration + RIPPLE_EPOCH)
    subject = {"id": holder_did["id"], "credentialType": request["credential_type"]}
    if request["subject_role"] == "tomador":
        if expiration is None:
            raise ValueError("A VC de crédito exige validUntil: informe a expiração da Credential.")
        vc["type"] = ["VerifiableCredential", "PistisCreditEligibilityCredential"]
        subject.update(assessment(values, request["credential_type"], rules["parametros"]))
        subject["methodology"] = methodology_uri(issuer_did)
        if rules.get("uri"):
            subject["rules"] = rules["uri"]
    else:
        vc["type"] = ["VerifiableCredential", "PistisDepositorCredential"]
    vc["credentialSubject"] = subject
    return vc


def issue_credential(ctx, values):
    request = next((r for r in ctx.requests.read() if r["id"] == values.get("request_id")), None)
    if request is None or request["status"] != "pending" or request["issuer"] != ctx.address(ISSUER):
        raise ValueError("Selecione um pedido pendente para este Emissor.")
    if not ctx.state.read().get("status_list_uri"):
        raise ValueError("Publique a lista de status (publish_status_list) e republique o DID do Emissor antes de emitir.")
    rules = methodology.parameters(ctx, request["credential_type"])
    issuance = request.get("issuance")
    if issuance and "status_index" not in issuance:
        issuance = None   # prepared before the status list: rebuild it with a credentialStatus
    if issuance and not values.get("expiration"):
        expiration = issuance["expiration"]   # retry of a prepared VC keeps its expiration
    else:
        expiration = methodology.expiration(values.get("expiration"), rules["parametros"]["validadeDias"])
    if expiration > 0xFFFFFFFF:
        raise ValueError("Expiração excede o limite do XRPL.")
    if issuance and issuance["expiration"] != expiration:
        raise ValueError("Este pedido já possui VC preparada com outra expiração.")
    if not issuance:
        issuer_did = resolve(ctx, request["issuer"])["document"]
        holder_did = resolve(ctx, request["subject"])["document"]
        recipient = verification_key(holder_did, "keyAgreement")
        assertion = verification_key(issuer_did, "assertionMethod")
        vc = build_vc(request, issuer_did, holder_did, expiration, values, rules)
        index = status_list.allocate(ctx)
        vc["credentialStatus"] = status_list.entry(issuer_did["id"], index)
        vc = sign_document(vc, ctx.wallet(ISSUER), assertion["id"], "assertionMethod")
        envelope = encrypt_vc(vc, recipient["key"], recipient["id"])
        cid = ipfs(ctx).add_json(envelope)
        issuance = {"cid": cid, "uri": "ipfs://" + cid, "expiration": expiration, "vc_id": vc["id"],
                    "status_index": index}
        ctx.requests.change(request["id"], issuance=issuance)
    vc_id, valid_until = issuance["vc_id"], iso(expiration + RIPPLE_EPOCH)
    store = issued(ctx)
    if not any(r["vc_id"] == vc_id for r in store.read()):   # a retry does not register the VC twice
        store.append({"vc_id": vc_id, "request_id": request["id"], "subject": request["subject"],
                      "subject_role": request["subject_role"], "credential_type": request["credential_type"],
                      "uri": issuance["uri"], "status_index": issuance["status_index"],
                      "valid_until": valid_until, "issued_at": utc_now(), "status": "active"})
    delivered = credentials.deliver_vc(ctx, request["subject_role"], {
        "id": vc_id, "uri": issuance["uri"], "issuer": request["issuer"], "subject": request["subject"],
        "subject_role": request["subject_role"], "credential_type": request["credential_type"],
        "valid_until": valid_until, "request_id": request["id"]})
    # Reissuance: only after the new VC is registered and delivered, revoke the holder's previous ones of the
    # same role, whatever their type: a downgrade changes the class (and so the CredentialType).
    revoked = []
    for record in store.read():
        if (record["status"] == "active" and record["vc_id"] != vc_id and record["subject"] == request["subject"]
                and record["subject_role"] == request["subject_role"]):
            status_list.revoke(ctx, record["status_index"])
            mark(ctx, record["vc_id"], status="revoked", revoked_at=utc_now(), reason="reissued")
            revoked.append(record["vc_id"])
    ctx.requests.change(request["id"], status="issued", vc_id=vc_id)
    return {"result": "issued", "vc_id": vc_id, "vc_uri": issuance["uri"], "expiration": expiration,
            "status_index": issuance["status_index"], "delivered": delivered, "revoked_previous": revoked}


def selected_request(ctx, values):
    request = next((r for r in ctx.requests.read() if r["id"] == values.get("request_id")), None)
    if not request or request["issuer"] != ctx.address("emissor_de_credenciais"):
        raise ValueError("Pedido não encontrado para este Emissor.")
    return request


def request_vp(ctx, request):
    """Optional VP attached to the request (not required for issuance)."""
    if not re.fullmatch(r"[a-f0-9]{32}", request["id"]):
        raise ValueError("Identificador de pedido inválido.")
    path = role_directory(ctx, "emissor_de_credenciais") / "upload" / (request["id"] + ".vp.json")
    if not path.is_file() or path.is_symlink():
        return None
    return JsonStore(path).read()


def consult_request(ctx, values):
    request = selected_request(ctx, values)
    return {"request": request, "vp": request_vp(ctx, request)}


def download_vp(ctx, values):
    request = selected_request(ctx, values)
    vp = request_vp(ctx, request)
    if vp is None:
        raise ValueError("Este pedido não tem VP anexada.")
    name = request["subject"] + "-" + request["id"] + ".vp.json"
    return save_download(ctx, "emissor_de_credenciais", name, vp)


def list_requests(ctx, values):
    account = ctx.address("emissor_de_credenciais")
    return {"requests": [r for r in ctx.requests.read() if r["status"] == "pending" and r["issuer"] == account]}


def holder_role(values):
    role = values.get("subject_role") or "depositante"
    if role not in HOLDERS:
        raise ValueError("Selecione Depositante ou Tomador.")
    return role


def revoke_credential(ctx, values):
    """Revoke an issued VC in the status list (bit set, list republished, DIDSet when the DID exists)."""
    records = [r for r in issued(ctx).read() if r["status"] == "active"]
    if values.get("vc_id"):
        record = next((r for r in records if r["vc_id"] == values["vc_id"]), None)
    else:
        role = holder_role(values)
        record = next((r for r in reversed(records) if r["subject_role"] == role
                       and (not values.get("credential_type") or r["credential_type"] == values["credential_type"])
                       and (not values.get("subject_address") or r["subject"] == values["subject_address"])), None)
    if record is None:
        raise ValueError("Nenhuma VC ativa emitida por este Emissor corresponde à seleção.")
    result = status_list.revoke(ctx, record["status_index"])
    mark(ctx, record["vc_id"], status="revoked", revoked_at=utc_now(), reason="revoked")
    return {"result": "revoked", "vc_id": record["vc_id"], "status_index": record["status_index"],
            "status_list_uri": result.get("uri"), "did_updated": result.get("did_updated", False)}


def consult_credentials(ctx, values):
    """VCs issued to a holder role, newest first, with their status (active, revoked or expired)."""
    role = holder_role(values)
    moment = datetime.now(timezone.utc)
    items = []
    for record in reversed(issued(ctx).read()):
        if record["subject_role"] != role:
            continue
        status = record["status"]
        if status == "active" and parse_datetime(record["valid_until"]) < moment:
            status = "expired"
        items.append({**record, "status": status})
    return {"subject_role": role, "status_list_uri": ctx.state.read().get("status_list_uri"), "credentials": items}
