"""VP exchange between Tomador and Loan Broker: challenge, presentation, verification and underwriting.

The Loan Broker keeps its challenges, received presentations and verification results locally.
The transport between roles is isolated in request_challenge() and deliver_presentation(): local files
in the single-process mode, the peer API (HTTP between role services) in service mode.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from src.pistis.application.common import text_hex
from src.pistis.application.credentials import holder_vc, snapshot
from src.pistis.application.dids import (
    account_from_did, did_id, relation_keys, resolve, role_directory,
)
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.document_crypto import (
    ProofError, jcs, parse_datetime, sign_document, utc_now, verify_document,
)
from src.pistis.infrastructure.storage.json_store import JsonLinesStore

VP_CONTEXT = ["https://www.w3.org/ns/credentials/v2"]
CREDIT_VC_TYPE = "PistisCreditEligibilityCredential"
LSF_ACCEPTED = 0x00010000
RIPPLE_EPOCH = 946684800


def now():
    return datetime.now(timezone.utc)


def stamp(moment):
    return moment.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def store(ctx, name):
    return JsonLinesStore(role_directory(ctx, "loan_broker") / name)


def broker_domain(ctx):
    """Expected VP domain: the Loan Broker's DID (derivable even when it has no DID object)."""
    return did_id(ctx.address("loan_broker"))


# Loan Broker: challenge -------------------------------------------------------------------------

def issue_challenge(ctx, values):
    holder = values.get("tomador_address") or ctx.address("tomador")
    issued = now()
    record = {"id": uuid4().hex, "challenge": secrets.token_urlsafe(32), "domain": broker_domain(ctx),
              "holder": did_id(holder), "issued_at": stamp(issued),
              "expires_at": stamp(issued + timedelta(seconds=settings.CHALLENGE_TTL)), "used": False}
    store(ctx, "challenges.jsonl").append(record)
    return {key: record[key] for key in ("challenge", "domain", "holder", "expires_at")}


# Transport: local files in the single-process mode, the peer API in service mode -----------------

def open_challenge(ctx, holder_did):
    moment = now()
    for record in reversed(store(ctx, "challenges.jsonl").read()):
        if record["holder"] == holder_did and not record["used"] and parse_datetime(record["expires_at"]) > moment:
            return {"challenge": record["challenge"], "domain": record["domain"]}
    return None


def request_challenge(ctx, holder_did):
    """Latest open challenge the Loan Broker issued for this holder (in service mode, asked over HTTP)."""
    if ctx.service:
        return ctx.peers.post("loan_broker", "challenges", {"holder": holder_did})
    exchange = open_challenge(ctx, holder_did)
    if exchange is None:
        raise ValueError("Não há desafio aberto do Loan Broker para este Tomador. Peça um novo desafio.")
    return exchange


def deliver_presentation(ctx, presentation):
    if ctx.service:
        return ctx.peers.post("loan_broker", "presentations", {"presentation": presentation})["presentation_id"]
    return store_presentation(ctx, presentation)


def store_presentation(ctx, presentation):
    record = {"id": uuid4().hex, "received_at": utc_now(), "holder": presentation.get("holder"),
              "status": "received", "presentation": presentation}
    store(ctx, "presentations.jsonl").append(record)
    return record["id"]


# Loan Broker side of the peer API ----------------------------------------------------------------

def peer_challenge(ctx, sender, payload):
    """The Tomador's service asks for a challenge: the latest open one for it, or a new one."""
    holder = did_id(ctx.address("tomador"))
    if sender != "tomador" or payload.get("holder") != holder:
        raise ValueError("Desafios são emitidos apenas para o Tomador configurado em TOMADOR_ADDRESS.")
    exchange = open_challenge(ctx, holder)
    if exchange is None:
        issued = issue_challenge(ctx, {"tomador_address": ctx.address("tomador")})
        exchange = {"challenge": issued["challenge"], "domain": issued["domain"]}
    return exchange


def receive_presentation(ctx, sender, payload):
    vp = payload.get("presentation")
    if sender != "tomador" or not isinstance(vp, dict):
        raise ValueError("Envie uma VerifiablePresentation do Tomador.")
    if vp.get("holder") != did_id(ctx.address("tomador")):
        raise ValueError("O holder da VP não corresponde ao Tomador configurado.")
    # Verification stays a separate Loan Broker step (verify_presentation), as in the interface.
    return {"presentation_id": store_presentation(ctx, vp)}


# Tomador: presentation --------------------------------------------------------------------------

def present_credential(ctx, role, values):
    holder = did_id(ctx.address(role))
    credential, uri, vc = holder_vc(ctx, role, values)
    exchange = request_challenge(ctx, holder) if not values.get("challenge") else {
        "challenge": values["challenge"], "domain": values.get("domain") or broker_domain(ctx)}
    vp = {"@context": list(VP_CONTEXT), "id": "urn:uuid:" + str(uuid4()),
          "type": ["VerifiablePresentation"], "holder": holder, "verifiableCredential": [vc]}
    vp = sign_document(vp, ctx.wallet(role), holder + "#key-1", "authentication",
                       challenge=exchange["challenge"], domain=exchange["domain"])
    presentation_id = deliver_presentation(ctx, vp)
    return {"result": "delivered", "presentation_id": presentation_id, "holder": holder,
            "challenge": exchange["challenge"], "domain": exchange["domain"], "credential_uri": uri,
            "credential_id": credential.get("index"), "vc_id": vc.get("id"),
            "vp_hash": hashlib.sha256(jcs(vp)).hexdigest()}


# Loan Broker: verification ----------------------------------------------------------------------

def consume_challenge(ctx, value, holder):
    challenges = store(ctx, "challenges.jsonl")
    record = next((r for r in challenges.read() if r["challenge"] == value), None)
    if record is None:
        raise ProofError("Desafio desconhecido: não foi emitido por este Loan Broker.")
    if record["used"]:
        raise ProofError("Desafio já utilizado: apresente a credencial com um novo desafio.")
    if parse_datetime(record["expires_at"]) <= now():
        raise ProofError("Desafio expirado: solicite um novo desafio ao Loan Broker.")
    if record["holder"] != holder:
        raise ProofError("O desafio foi emitido para outro titular.")
    return challenges, record


def ledger_credential(ctx, subject, issuer, kind):
    ledger_hash, close_time = snapshot(ctx)
    try:
        node = ctx.ledger.rpc("ledger_entry", credential={"subject": subject, "issuer": issuer,
                              "credential_type": text_hex(kind)}, ledger_hash=ledger_hash)["node"]
    except Exception as exc:
        raise ProofError("Não há Credential no ledger para este titular, Emissor e tipo.") from exc
    if not node.get("Flags", 0) & LSF_ACCEPTED:
        raise ProofError("A Credential do ledger ainda não foi aceita pelo titular.")
    if "Expiration" in node and close_time > node["Expiration"]:
        raise ProofError("A Credential do ledger está expirada.")
    return node, ledger_hash


def vault_policy(ctx, values, issuer, kind):
    vault_id = ctx.identifier(values, "vault_id")
    vault = ctx.ledger.rpc("ledger_entry", index=vault_id, ledger_index="validated")["node"]
    domain_id = vault.get("BorrowerDomainID")
    if vault.get("LedgerEntryType") != "Vault" or not domain_id:
        raise ProofError("O Vault não tem BorrowerDomainID.")
    domain = ctx.ledger.rpc("ledger_entry", index=domain_id, ledger_index="validated")["node"]
    pairs = {(item["Credential"]["Issuer"], item["Credential"]["CredentialType"])
             for item in domain.get("AcceptedCredentials", [])}
    if (issuer, text_hex(kind)) not in pairs:
        raise ProofError("O par (Emissor, CredentialType) não é aceito pelo domínio de Tomadores do Vault.")
    return vault_id, domain_id


def check_presentation(ctx, vp, values):
    if not isinstance(vp, dict) or "VerifiablePresentation" not in vp.get("type", []):
        raise ProofError("O documento recebido não é uma VerifiablePresentation.")
    holder = vp.get("holder")
    holder_account = account_from_did(holder)
    credentials = vp.get("verifiableCredential")
    if not isinstance(credentials, list) or len(credentials) != 1 or not isinstance(credentials[0], dict):
        raise ProofError("A VP deve conter exatamente uma VC.")
    proof = vp.get("proof") if isinstance(vp.get("proof"), dict) else {}
    challenges, challenge = consume_challenge(ctx, proof.get("challenge"), holder)
    holder_did = resolve(ctx, holder_account)["document"]
    try:
        verify_document(vp, holder, relation_keys(holder_did, "authentication"), "authentication",
                        challenge=challenge["challenge"], domain=challenge["domain"])
    except ProofError as exc:
        raise ProofError("Prova da VP (holder): " + str(exc)) from exc
    challenges.change(challenge["id"], used=True, used_at=utc_now())

    vc = credentials[0]
    issuer = vc.get("issuer")
    issuer_account = account_from_did(issuer)
    issuer_did = resolve(ctx, issuer_account)["document"]
    try:
        verify_document(vc, issuer, relation_keys(issuer_did, "assertionMethod"), "assertionMethod")
    except ProofError as exc:
        raise ProofError("Prova da VC (Emissor): " + str(exc)) from exc
    subject = vc.get("credentialSubject") if isinstance(vc.get("credentialSubject"), dict) else {}
    if subject.get("id") != holder:
        raise ProofError("credentialSubject.id não corresponde ao holder da VP.")
    if CREDIT_VC_TYPE not in vc.get("type", []):
        raise ProofError("A VC apresentada não é uma credencial de elegibilidade de crédito.")
    if "validUntil" not in vc or "validFrom" not in vc:
        raise ProofError("A VC de crédito deve ter validFrom e validUntil.")
    moment = now()
    if not parse_datetime(vc["validFrom"]) <= moment <= parse_datetime(vc["validUntil"]):
        raise ProofError("A VC está fora do período de validade (validFrom/validUntil).")
    kind = subject.get("credentialType")
    limit = subject.get("recommendedLimit") or {}
    if (not isinstance(kind, str) or limit.get("currency") != "XRP" or not isinstance(limit.get("value"), str)
            or not isinstance(subject.get("maxTermDays"), int) or not subject.get("riskClass")):
        raise ProofError("A VC de crédito não traz credentialType, riskClass, recommendedLimit (XRP) e maxTermDays.")
    Decimal(limit["value"])
    node, ledger_hash = ledger_credential(ctx, holder_account, issuer_account, kind)
    vault_id, domain_id = vault_policy(ctx, values, issuer_account, kind)
    return {"account": holder_account, "holder": holder, "issuer": issuer_account, "credential_type": kind,
            "risk_class": subject["riskClass"], "recommended_limit": limit,
            "max_term_days": subject["maxTermDays"], "valid_until": vc["validUntil"],
            "methodology": subject.get("methodology"), "vc_id": vc.get("id"),
            "credential_index": node.get("index"), "ledger_hash": ledger_hash,
            "vault_id": vault_id, "tomador_domain_id": domain_id, "challenge": challenge["challenge"]}


def verify_presentation(ctx, values):
    presentations = store(ctx, "presentations.jsonl")
    records = presentations.read()
    selected = values.get("presentation_id")
    record = next((r for r in reversed(records) if (r["id"] == selected if selected else r["status"] == "received")), None)
    if record is None:
        raise ValueError("Nenhuma apresentação recebida pendente de verificação.")
    vp = record["presentation"]
    result = {"id": uuid4().hex, "presentation_id": record["id"], "verified_at": utc_now(),
              "vp_hash": hashlib.sha256(jcs(vp)).hexdigest()}
    try:
        result.update(check_presentation(ctx, vp, values), status="valid")
    except (ProofError, ValueError) as exc:
        result.update(status="rejected", reason=str(exc), holder=vp.get("holder") if isinstance(vp, dict) else None)
    store(ctx, "verifications.jsonl").append(result)
    presentations.change(record["id"], status=result["status"], verification_id=result["id"])
    if result["status"] != "valid":
        raise ValueError("VP recusada: " + result["reason"])
    return {"result": "verified", "underwriting": result}


def list_presentations(ctx, values):
    verifications = {v["id"]: v for v in store(ctx, "verifications.jsonl").read()}
    items = []
    for record in reversed(store(ctx, "presentations.jsonl").read()):
        items.append({"id": record["id"], "received_at": record["received_at"], "holder": record["holder"],
                      "status": record["status"], "verification": verifications.get(record.get("verification_id"))})
    return {"presentations": items}


# Underwriting gate for LoanSet proposals --------------------------------------------------------

def require_underwriting(ctx, borrower, transaction):
    """Refuse a LoanSet unless a recent valid VP verification covers its principal and term."""
    moment = now()
    candidates = [v for v in store(ctx, "verifications.jsonl").read()
                  if v["status"] == "valid" and v["account"] == borrower]
    if not candidates:
        raise ValueError("Sem verificação de VP válida para este Tomador. Gere um desafio e verifique a apresentação antes da proposta.")
    latest = candidates[-1]
    if (moment - parse_datetime(latest["verified_at"])).total_seconds() > settings.VERIFICATION_MAX_AGE:
        raise ValueError("A última verificação de VP deste Tomador expirou. Solicite uma nova apresentação.")
    if parse_datetime(latest["valid_until"]) < moment:
        raise ValueError("A VC verificada deste Tomador expirou (validUntil).")
    principal = Decimal(transaction["PrincipalRequested"]) / 1_000_000
    limit = Decimal(latest["recommended_limit"]["value"])
    if principal > limit:
        raise ValueError(f"Principal de {principal} XRP excede o limite recomendado de {limit} XRP da VC verificada.")
    term = int(transaction["PaymentTotal"]) * int(transaction["PaymentInterval"])
    if term > latest["max_term_days"] * 86400:
        raise ValueError(f"Prazo de {term / 86400:g} dias excede o prazo máximo de {latest['max_term_days']} dias da VC verificada.")
    return latest
