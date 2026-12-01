"""Credential issuer use cases."""

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from uuid import UUID

from src.pistis.application import methodology
from src.pistis.application.common import integer, text_hex
from src.pistis.application.credentials import account_credentials, describe_credential, snapshot
from src.pistis.application.dids import (
    ipfs, methodology_uri, resolve, role_directory, save_download, verification_key,
)
from src.pistis.infrastructure.document_crypto import encrypt_vc, sign_document
from src.pistis.infrastructure.storage.json_store import JsonStore

VC_CONTEXT = ["https://www.w3.org/ns/credentials/v2", "https://pistis.example/credentials/v1"]
RIPPLE_EPOCH = 946684800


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
    if request is None or request["status"] != "pending" or request["issuer"] != ctx.address("emissor_de_credenciais"):
        raise ValueError("Selecione um pedido pendente para este Emissor.")
    rules = methodology.parameters(ctx, request["credential_type"])
    issuance = request.get("issuance")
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
        vc = sign_document(vc, ctx.wallet("emissor_de_credenciais"), assertion["id"], "assertionMethod")
        envelope = encrypt_vc(vc, recipient["key"], recipient["id"])
        cid = ipfs(ctx).add_json(envelope)
        issuance = {"cid": cid, "uri": "ipfs://" + cid, "expiration": expiration, "vc_id": vc["id"]}
        ctx.requests.change(request["id"], issuance=issuance)
    result = credential(ctx, {"subject_role": request["subject_role"], "subject_address": request["subject"],
                             "credential_type": request["credential_type"], "expiration": str(expiration),
                             "uri": issuance["uri"]}, "CredentialCreate")
    ctx.requests.change(request["id"], status="issued", hash=result["hash"])
    return {**result, "vc_uri": issuance["uri"], "vc_id": issuance.get("vc_id"), "expiration": expiration}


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
