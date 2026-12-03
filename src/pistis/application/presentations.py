"""VP exchange between a holder and a verifier: challenge, presentation, verification and underwriting.

Two verifiers share the same core (verify_vp): the Verifier ("verificador"), which checks the VC of a
Depositante or Tomador before attesting it on the ledger, and the Loan Broker, which checks the Tomador's
VC and its link to the Verifier's Credential before a LoanSet. Each verifier keeps its challenges,
received presentations and verification results locally. The transport between roles is isolated in
request_challenge() and deliver_presentation(): local files in the single-process mode, the peer API
(HTTP between role services) in service mode.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from src.pistis.application import attestations, credentials, dids, status_list
from src.pistis.application.common import text_hex
from src.pistis.application.dids import account_from_did, did_id, relation_keys, role_directory
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.document_crypto import ProofError, jcs, parse_datetime, sign_document, utc_now, verify_document
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.storage.json_store import JsonLinesStore

VP_CONTEXT = ["https://www.w3.org/ns/credentials/v2"]
CREDIT_VC_TYPE = "PistisCreditEligibilityCredential"
LSF_ACCEPTED = 0x00010000
RIPPLE_EPOCH = 946684800
VERIFIERS = {"loan_broker": "Loan Broker", "verificador": "Verificador"}
# Holders each verifier serves: the Loan Broker only the Tomador, the Verifier both holders.
HOLDERS = {"loan_broker": ("tomador",), "verificador": ("depositante", "tomador")}


def now():
    return datetime.now(timezone.utc)


def stamp(moment):
    return moment.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def checked_verifier(verifier):
    if verifier not in VERIFIERS:
        raise ValueError("Verificador de apresentações desconhecido.")
    return verifier


def store(ctx, name, verifier="loan_broker"):
    return JsonLinesStore(role_directory(ctx, checked_verifier(verifier)) / name)


def verifier_domain(ctx, verifier):
    """Expected VP domain: the verifier's DID (derivable even when it has no DID object)."""
    return did_id(ctx.address(checked_verifier(verifier)))


def broker_domain(ctx):
    return verifier_domain(ctx, "loan_broker")


# Verifier: challenge ----------------------------------------------------------------------------

def issue_challenge(ctx, values, verifier="loan_broker"):
    holder = values.get("holder_address") or values.get("tomador_address")
    if not holder:
        if verifier != "loan_broker":
            raise ValueError("Informe holder_address (conta do titular que vai apresentar a credencial).")
        holder = ctx.address("tomador")
    issued = now()
    record = {"id": uuid4().hex, "challenge": secrets.token_urlsafe(32), "domain": verifier_domain(ctx, verifier),
              "holder": did_id(holder), "issued_at": stamp(issued),
              "expires_at": stamp(issued + timedelta(seconds=settings.CHALLENGE_TTL)), "used": False}
    store(ctx, "challenges.jsonl", verifier).append(record)
    return {key: record[key] for key in ("challenge", "domain", "holder", "expires_at")}


# Transport: local files in the single-process mode, the peer API in service mode -----------------

def open_challenge(ctx, holder_did, verifier="loan_broker"):
    moment = now()
    for record in reversed(store(ctx, "challenges.jsonl", verifier).read()):
        if record["holder"] == holder_did and not record["used"] and parse_datetime(record["expires_at"]) > moment:
            return {"challenge": record["challenge"], "domain": record["domain"]}
    return None


def open_or_issue(ctx, holder_did, verifier):
    exchange = open_challenge(ctx, holder_did, verifier)
    if exchange is None:
        issued = issue_challenge(ctx, {"holder_address": account_from_did(holder_did)}, verifier)
        exchange = {"challenge": issued["challenge"], "domain": issued["domain"]}
    return exchange


def request_challenge(ctx, holder_did, verifier="loan_broker"):
    """Open challenge of the verifier for this holder (in service mode, asked over HTTP).

    Locally the Loan Broker must have issued it (its issue_challenge step); the Verifier issues one
    on demand, as its service does.
    """
    if ctx.service:
        return ctx.peers.post(checked_verifier(verifier), "challenges", {"holder": holder_did})
    if verifier == "verificador":
        return open_or_issue(ctx, holder_did, verifier)
    exchange = open_challenge(ctx, holder_did, verifier)
    if exchange is None:
        raise ValueError(f"Não há desafio aberto do {VERIFIERS[checked_verifier(verifier)]} para este titular. "
                         "Peça um novo desafio.")
    return exchange


def deliver_presentation(ctx, presentation, verifier="loan_broker"):
    if ctx.service:
        return ctx.peers.post(checked_verifier(verifier), "presentations",
                              {"presentation": presentation})["presentation_id"]
    return store_presentation(ctx, presentation, verifier)


def store_presentation(ctx, presentation, verifier="loan_broker"):
    record = {"id": uuid4().hex, "received_at": utc_now(), "holder": presentation.get("holder"),
              "status": "received", "presentation": presentation}
    store(ctx, "presentations.jsonl", verifier).append(record)
    return record["id"]


# Verifier side of the peer API ------------------------------------------------------------------

def peer_holder(ctx, sender):
    """DID of the holder role that sent the message, if this verifier serves it."""
    verifier = ctx.role or "loan_broker"
    if sender not in HOLDERS.get(verifier, ()):
        if verifier == "loan_broker":
            raise ValueError("O Loan Broker só recebe desafios e apresentações do Tomador configurado em TOMADOR_ADDRESS.")
        raise ValueError("O Verificador só recebe desafios e apresentações do Depositante e do Tomador.")
    return verifier, did_id(ctx.address(sender))


def peer_challenge(ctx, sender, payload):
    """The holder's service asks for a challenge: the latest open one for it, or a new one."""
    verifier, holder = peer_holder(ctx, sender)
    if payload.get("holder") != holder:
        raise ValueError("O desafio só é emitido para o DID do próprio titular remetente.")
    return open_or_issue(ctx, holder, verifier)


def receive_presentation(ctx, sender, payload):
    verifier, holder = peer_holder(ctx, sender)
    vp = payload.get("presentation")
    if not isinstance(vp, dict):
        raise ValueError("Envie uma VerifiablePresentation do titular.")
    if vp.get("holder") != holder:
        raise ValueError("O holder da VP não corresponde ao titular configurado para o papel remetente.")
    # Verification stays a separate step of the verifier (verify_presentation / verify_and_attest).
    return {"presentation_id": store_presentation(ctx, vp, verifier)}


# Holder: presentation ---------------------------------------------------------------------------

def present_credential(ctx, role, values, verifier="loan_broker"):
    """Sign a VP with the VC received from the Issuer and deliver it to the verifier."""
    if role not in HOLDERS[checked_verifier(verifier)]:
        raise ValueError(f"O {VERIFIERS[verifier]} não recebe apresentações deste papel.")
    holder = did_id(ctx.address(role))
    record, uri, vc = credentials.holder_vc(ctx, role, values)
    exchange = request_challenge(ctx, holder, verifier) if not values.get("challenge") else {
        "challenge": values["challenge"], "domain": values.get("domain") or verifier_domain(ctx, verifier)}
    vp = {"@context": list(VP_CONTEXT), "id": "urn:uuid:" + str(uuid4()),
          "type": ["VerifiablePresentation"], "holder": holder, "verifiableCredential": [vc]}
    vp = sign_document(vp, ctx.wallet(role), holder + dids.SIGNING_KEY, "authentication",
                       challenge=exchange["challenge"], domain=exchange["domain"])
    presentation_id = deliver_presentation(ctx, vp, verifier)
    return {"result": "delivered", "verifier": verifier, "presentation_id": presentation_id, "holder": holder,
            "challenge": exchange["challenge"], "domain": exchange["domain"], "vc_uri": uri,
            "vc_id": vc.get("id"), "vp_hash": hashlib.sha256(jcs(vp)).hexdigest()}


# Verification core, shared by the Verifier and the Loan Broker ----------------------------------

def consume_challenge(ctx, value, holder, verifier="loan_broker"):
    challenges = store(ctx, "challenges.jsonl", verifier)
    record = next((r for r in challenges.read() if r["challenge"] == value), None)
    label = VERIFIERS[verifier]
    if record is None:
        raise ProofError(f"Desafio desconhecido: não foi emitido por este {label}.")
    if record["used"]:
        raise ProofError("Desafio já utilizado: apresente a credencial com um novo desafio.")
    if parse_datetime(record["expires_at"]) <= now():
        raise ProofError(f"Desafio expirado: solicite um novo desafio ao {label}.")
    if record["holder"] != holder:
        raise ProofError("O desafio foi emitido para outro titular.")
    if record["domain"] != verifier_domain(ctx, verifier):
        raise ProofError(f"O desafio não pertence ao domínio deste {label}.")
    return challenges, record


def verify_vp(ctx, vp, verifier):
    """Holder proof (fresh challenge and domain of this verifier), Issuer proof, subject, validity and status.

    Returns (holder DID, holder account, VC, Issuer DID document); raises ProofError.
    """
    if not isinstance(vp, dict) or "VerifiablePresentation" not in vp.get("type", []):
        raise ProofError("O documento recebido não é uma VerifiablePresentation.")
    holder = vp.get("holder")
    holder_account = account_from_did(holder)
    vcs = vp.get("verifiableCredential")
    if not isinstance(vcs, list) or len(vcs) != 1 or not isinstance(vcs[0], dict):
        raise ProofError("A VP deve conter exatamente uma VC.")
    proof = vp.get("proof") if isinstance(vp.get("proof"), dict) else {}
    challenges, challenge = consume_challenge(ctx, proof.get("challenge"), holder, verifier)
    holder_document = dids.resolve(ctx, holder_account)["document"]
    try:
        verify_document(vp, holder, relation_keys(holder_document, "authentication"), "authentication",
                        challenge=challenge["challenge"], domain=challenge["domain"])
    except ProofError as exc:
        raise ProofError("Prova da VP (holder): " + str(exc)) from exc
    challenges.change(challenge["id"], used=True, used_at=utc_now())

    vc = vcs[0]
    issuer = vc.get("issuer")
    issuer_document = dids.resolve(ctx, account_from_did(issuer))["document"]
    try:
        verify_document(vc, issuer, relation_keys(issuer_document, "assertionMethod"), "assertionMethod")
    except ProofError as exc:
        raise ProofError("Prova da VC (Emissor): " + str(exc)) from exc
    subject = vc.get("credentialSubject") if isinstance(vc.get("credentialSubject"), dict) else {}
    if subject.get("id") != holder:
        raise ProofError("credentialSubject.id não corresponde ao holder da VP.")
    moment = now()
    if "validFrom" in vc and parse_datetime(vc["validFrom"]) > moment:
        raise ProofError("A VC ainda não é válida (validFrom).")
    if "validUntil" in vc and parse_datetime(vc["validUntil"]) < moment:
        raise ProofError("A VC está fora do período de validade (validUntil).")
    status_list.check(ctx, vc)
    return holder, holder_account, vc, issuer_document


def credit_subject(vc):
    """Credit fields of a PistisCreditEligibilityCredential; raises ProofError when any is missing."""
    if CREDIT_VC_TYPE not in vc.get("type", []):
        raise ProofError("A VC apresentada não é uma credencial de elegibilidade de crédito.")
    if "validUntil" not in vc or "validFrom" not in vc:
        raise ProofError("A VC de crédito deve ter validFrom e validUntil.")
    subject = vc.get("credentialSubject") if isinstance(vc.get("credentialSubject"), dict) else {}
    limit = subject.get("recommendedLimit") if isinstance(subject.get("recommendedLimit"), dict) else {}
    if (not isinstance(subject.get("credentialType"), str) or limit.get("currency") != "XRP"
            or not isinstance(limit.get("value"), str) or not isinstance(subject.get("maxTermDays"), int)
            or not subject.get("riskClass")):
        raise ProofError("A VC de crédito não traz credentialType, riskClass, recommendedLimit (XRP) e maxTermDays.")
    try:
        value = Decimal(limit["value"])
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or value <= 0:
        raise ProofError("recommendedLimit da VC de crédito não é um valor positivo.")
    return subject


# Loan Broker: verification ----------------------------------------------------------------------

def ledger_credential(ctx, subject, issuer, kind):
    ledger_hash, close_time = credentials.snapshot(ctx)
    try:
        node = ctx.ledger.rpc("ledger_entry", credential={"subject": subject, "issuer": issuer,
                              "credential_type": text_hex(kind)}, ledger_hash=ledger_hash)["node"]
    except Exception as exc:
        raise ProofError("Não há Credential no ledger para este titular, atestador e tipo.") from exc
    if not node.get("Flags", 0) & LSF_ACCEPTED:
        raise ProofError("A Credential do ledger ainda não foi aceita pelo titular.")
    if "Expiration" in node and close_time > node["Expiration"]:
        raise ProofError("A Credential do ledger está expirada.")
    return node, ledger_hash


def vault_attesters(ctx, values, kind):
    """Attesters that the Vault's borrower domain accepts for this CredentialType."""
    vault_id = ctx.identifier(values, "vault_id")
    vault = ctx.ledger.rpc("ledger_entry", index=vault_id, ledger_index="validated")["node"]
    domain_id = vault.get("BorrowerDomainID")
    if vault.get("LedgerEntryType") != "Vault" or not domain_id:
        raise ProofError("O Vault não tem BorrowerDomainID.")
    domain = ctx.ledger.rpc("ledger_entry", index=domain_id, ledger_index="validated")["node"]
    kind_hex = text_hex(kind)
    attesters = []
    for item in domain.get("AcceptedCredentials", []):
        pair = item["Credential"]
        if pair["CredentialType"] == kind_hex and pair["Issuer"] not in attesters:
            attesters.append(pair["Issuer"])
    if not attesters:
        raise ProofError("O tipo da VC não é aceito pelo domínio de Tomadores do Vault.")
    return vault_id, domain_id, attesters


def attested_credential(ctx, holder_account, holder, vc, kind, attesters):
    """The domain attester's Credential whose receipt attests exactly this VC.

    A receipt mismatch is reported in preference to a missing Credential of another attester.
    """
    ledger_error = receipt_error = None
    for attester in attesters:
        try:
            node, ledger_hash = ledger_credential(ctx, holder_account, attester, kind)
        except ProofError as exc:
            ledger_error = ledger_error or exc
            continue
        try:
            uri = bytes.fromhex(node.get("URI", "")).decode("utf-8")
            if not uri:
                raise ProofError("A Credential do ledger não tem URI de recibo de atestação.")
            attestations.verify_receipt(ctx, uri, vc, holder, kind, attester)
            return attester, node, ledger_hash, uri
        except (ProofError, UnicodeError) as exc:
            receipt_error = receipt_error or ProofError(str(exc))
    raise receipt_error or ledger_error


def check_presentation(ctx, vp, values):
    holder, holder_account, vc, _ = verify_vp(ctx, vp, "loan_broker")
    subject = credit_subject(vc)
    kind = subject["credentialType"]
    issuer_account = account_from_did(vc["issuer"])
    vault_id, domain_id, attesters = vault_attesters(ctx, values, kind)
    attester, node, ledger_hash, receipt_uri = attested_credential(ctx, holder_account, holder, vc, kind, attesters)
    return {"account": holder_account, "holder": holder, "issuer": issuer_account, "vc_issuer": issuer_account,
            "attester": attester, "receipt_uri": receipt_uri, "credential_type": kind,
            "credential_status": vc["credentialStatus"],
            "risk_class": subject["riskClass"], "recommended_limit": subject["recommendedLimit"],
            "max_term_days": subject["maxTermDays"], "valid_until": vc["validUntil"],
            "methodology": subject.get("methodology"), "vc_id": vc.get("id"),
            "credential_index": node.get("index"), "ledger_hash": ledger_hash,
            "vault_id": vault_id, "tomador_domain_id": domain_id, "challenge": vp["proof"]["challenge"]}


def select_presentation(presentations, values):
    selected = values.get("presentation_id")
    record = next((r for r in reversed(presentations.read())
                   if (r["id"] == selected if selected else r["status"] == "received")), None)
    if record is None:
        raise ValueError("Nenhuma apresentação recebida pendente de verificação.")
    return record


def verify_presentation(ctx, values):
    presentations = store(ctx, "presentations.jsonl")
    record = select_presentation(presentations, values)
    vp = record["presentation"]
    result = {"id": uuid4().hex, "presentation_id": record["id"], "verified_at": utc_now(),
              "vp_hash": hashlib.sha256(jcs(vp)).hexdigest()}
    try:
        result.update(check_presentation(ctx, vp, values), status="valid")
    except (ProofError, ValueError, LedgerError) as exc:
        result.update(status="rejected", reason=str(exc), holder=vp.get("holder") if isinstance(vp, dict) else None)
    store(ctx, "verifications.jsonl").append(result)
    presentations.change(record["id"], status=result["status"], verification_id=result["id"])
    if result["status"] != "valid":
        raise ValueError("VP recusada: " + result["reason"])
    return {"result": "verified", "underwriting": result}


def list_presentations(ctx, values, verifier="loan_broker"):
    verifications = {v["id"]: v for v in store(ctx, "verifications.jsonl", verifier).read()}
    items = []
    for record in reversed(store(ctx, "presentations.jsonl", verifier).read()):
        items.append({"id": record["id"], "received_at": record["received_at"], "holder": record["holder"],
                      "status": record["status"], "verification": verifications.get(record.get("verification_id"))})
    return {"presentations": items}


# Underwriting gate for LoanSet proposals --------------------------------------------------------

def recheck_attestation(ctx, verification):
    """The verified VC must still be attested on the ledger (same receipt) and not revoked by its Issuer."""
    if not verification.get("attester") or not verification.get("credential_status"):
        raise ValueError("A verificação de VP é anterior ao Verificador. Solicite uma nova apresentação.")
    try:
        node, _ = ledger_credential(ctx, verification["account"], verification["attester"],
                                    verification["credential_type"])
        if bytes.fromhex(node.get("URI", "")).decode("utf-8") != verification["receipt_uri"]:
            raise ProofError("A Credential do ledger não é mais a que atestou a VC verificada.")
        status_list.check_entry(ctx, verification["credential_status"], did_id(verification["vc_issuer"]))
    except (ProofError, UnicodeError) as exc:
        raise ValueError("A VC verificada deste Tomador deixou de valer: " + str(exc)) from exc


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
    recheck_attestation(ctx, latest)
    principal = Decimal(transaction["PrincipalRequested"]) / 1_000_000
    limit = Decimal(latest["recommended_limit"]["value"])
    if principal > limit:
        raise ValueError(f"Principal de {principal} XRP excede o limite recomendado de {limit} XRP da VC verificada.")
    term = int(transaction["PaymentTotal"]) * int(transaction["PaymentInterval"])
    if term > latest["max_term_days"] * 86400:
        raise ValueError(f"Prazo de {term / 86400:g} dias excede o prazo máximo de {latest['max_term_days']} dias da VC verificada.")
    return latest
