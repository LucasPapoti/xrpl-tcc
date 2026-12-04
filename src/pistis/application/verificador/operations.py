"""Verifier use cases: check a holder's VC in a VP and attest it on the ledger (XLS-70 Credential).

The Verifier is the on-ledger issuer listed in the Permissioned Domains. It attests only VCs of the
(Credential Issuer, CredentialType) pairs of its own policy, within the ceilings of the methodology the
Issuer publishes, and points each Credential to a public attestation receipt (attestations.py).
sync_attestations deletes the Credentials whose VC was revoked on the Issuer's status list or expired.
"""

import hashlib
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from src.pistis.application import attestations, dids, methodology, presentations, status_list
from src.pistis.application.common import text_hex
from src.pistis.application.dids import account_from_did, did_id, role_directory
from src.pistis.infrastructure.document_crypto import ProofError, jcs, parse_datetime, utc_now
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.storage.json_store import JsonLinesStore

ROLE = "verificador"
CREDIT_PREFIX = "PISTIS:CREDIT-ELIG:"
DEPOSITOR_VC_TYPE = "PistisDepositorCredential"
RIPPLE_EPOCH = 946684800
MAX_URI_BYTES = 256


def store(ctx, name):
    return JsonLinesStore(role_directory(ctx, ROLE) / name)


def now():
    return datetime.now(timezone.utc)


# Challenges and presentations -------------------------------------------------------------------

def issue_challenge(ctx, values):
    return presentations.issue_challenge(ctx, values, verifier=ROLE)


def list_presentations(ctx, values):
    return presentations.list_presentations(ctx, values, verifier=ROLE)


# Ledger helpers ---------------------------------------------------------------------------------

def ledger_credential(ctx, subject, kind):
    """The Verifier's Credential for (subject, kind), or None when the ledger has none."""
    try:
        return ctx.ledger.rpc("ledger_entry", credential={"subject": subject, "issuer": ctx.address(ROLE),
                              "credential_type": text_hex(kind)}, ledger_index="validated")["node"]
    except LedgerError as exc:
        if str(exc) == "entryNotFound":
            return None
        raise


def delete_credential(ctx, subject, kind):
    return ctx.send(ROLE, {"TransactionType": "CredentialDelete", "Subject": subject,
                           "CredentialType": text_hex(kind)})


def credential_uri(node):
    try:
        return bytes.fromhex(node.get("URI", "")).decode("utf-8")
    except (ValueError, UnicodeError):
        return ""


# Attestation ------------------------------------------------------------------------------------

def methodology_ceilings(ctx, issuer_document, kind):
    """(maximum limit in XRP, maximum term in days) of kind, from the methodology the Issuer's DID points to."""
    try:
        catalog = dids.ipfs(ctx).get_json(dids.methodology_uri(issuer_document))
        entry = next((e for e in methodology.catalog_types(catalog)
                      if isinstance(e, dict) and e.get("credentialType") == kind), None)
        if entry is None:
            raise ValueError(f"o catálogo não define o tipo {kind}")
        rules = dids.ipfs(ctx).get_json(entry["uri"])
        if rules.get("credentialType") != kind:
            raise ValueError("as regras publicadas são de outro tipo")
        ceilings = rules["parametros"]
        if ceilings["limiteRecomendadoMaximo"]["currency"] != "XRP":
            raise ValueError("o teto de limite não está em XRP")
        return Decimal(ceilings["limiteRecomendadoMaximo"]["value"]), int(ceilings["prazoMaximoDias"])
    except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
        raise ProofError("Não foi possível ler os tetos da metodologia do Emissor: " + str(exc)) from exc


def check_vc(ctx, vc, issuer_document):
    """Policy, VC type and methodology ceilings. Returns (credential type, holder role)."""
    subject = vc.get("credentialSubject") if isinstance(vc.get("credentialSubject"), dict) else {}
    kind = subject.get("credentialType")
    if not isinstance(kind, str):
        raise ProofError("A VC não informa credentialSubject.credentialType.")
    text_hex(kind)
    if (account_from_did(vc["issuer"]), kind) not in ctx.verifier_policy():
        raise ProofError("O par (Emissor, CredentialType) da VC não consta da política do Verificador.")
    credit = kind.startswith(CREDIT_PREFIX)
    if (presentations.CREDIT_VC_TYPE in vc.get("type", [])) != credit:
        raise ProofError(f"{presentations.CREDIT_VC_TYPE} exige CredentialType {CREDIT_PREFIX}*, e vice-versa.")
    if not credit:
        if DEPOSITOR_VC_TYPE not in vc.get("type", []):
            raise ProofError(f"Para o tipo {kind}, a VC deve ser {DEPOSITOR_VC_TYPE}.")
        return kind, "depositante"
    subject = presentations.credit_subject(vc)
    max_limit, max_term = methodology_ceilings(ctx, issuer_document, kind)
    if Decimal(subject["recommendedLimit"]["value"]) > max_limit:
        raise ProofError(f"O limite recomendado da VC excede o teto de {max_limit} XRP da metodologia para {kind}.")
    if subject["maxTermDays"] > max_term:
        raise ProofError(f"O prazo máximo da VC excede o teto de {max_term} dias da metodologia para {kind}.")
    return kind, "tomador"


def expiration_of(vc):
    """Credential Expiration (Ripple epoch) = the VC's validUntil; None without validUntil."""
    if not vc.get("validUntil"):
        return None
    moment = parse_datetime(vc["validUntil"])
    if moment <= now():
        raise ProofError("A VC já expirou (validUntil).")
    expiration = int(moment.timestamp()) - RIPPLE_EPOCH
    if expiration > 0xFFFFFFFF:
        raise ProofError("validUntil da VC excede o limite de Expiration do XRPL.")
    return expiration


def attest(ctx, vp):
    holder, account, vc, issuer_document = presentations.verify_vp(ctx, vp, ROLE)
    kind, role = check_vc(ctx, vc, issuer_document)
    expiration = expiration_of(vc)
    existing = ledger_credential(ctx, account, kind)
    if existing is not None:
        uri = credential_uri(existing)
        try:
            if not uri:
                raise ProofError("Credential sem recibo.")
            attestations.verify_receipt(ctx, uri, vc, holder, kind, ctx.address(ROLE))
            return {"result": "already_attested", "subject": account, "credential_type": kind,
                    "vc_id": vc["id"], "receipt_uri": uri}
        except ProofError:
            pass  # another VC (reissue) or a broken receipt: the Credential is replaced below
    receipt = attestations.build_receipt(ctx, vc, holder, kind, vc.get("validUntil"))
    uri = "ipfs://" + dids.ipfs(ctx).add_json(receipt)
    if len(uri.encode()) > MAX_URI_BYTES:
        raise ValueError("A URI do recibo excede 256 bytes.")
    records = store(ctx, "attestations.jsonl")
    previous = [item for item in records.read()
                if item["status"] == "active" and (item["subject"], item["credential_type"]) == (account, kind)]
    replaced = delete_credential(ctx, account, kind) if existing is not None else None
    transaction = {"TransactionType": "CredentialCreate", "Subject": account, "CredentialType": text_hex(kind),
                   "URI": uri.encode().hex().upper()}
    if expiration is not None:
        transaction["Expiration"] = expiration
    try:
        sent = ctx.send(ROLE, transaction)
    except (LedgerError, ValueError) as exc:
        if replaced is None:
            raise
        # The previous Credential is already gone: record it, so the holder knows to present the VC again.
        for item in previous:
            records.change(item["id"], status="missing", reason="replacement_failed", checked_at=utc_now())
        raise LedgerError(f"A Credential anterior foi apagada, mas a nova não foi criada ({exc}). "
                          "Apresente a VC de novo para refazer a atestação.") from exc
    issuer_account = account_from_did(vc["issuer"])
    record = {"id": uuid4().hex, "subject": account, "holder": holder, "subject_role": role,
              "credential_type": kind, "vc_id": vc["id"], "vc_issuer": issuer_account,
              "credential_status": vc["credentialStatus"], "valid_until": vc.get("validUntil"),
              "expiration": expiration, "receipt_uri": uri, "hash": sent["hash"], "attested_at": utc_now(),
              "status": "active"}
    for item in previous:
        records.change(item["id"], status="replaced", replaced_by=record["id"])
    records.append(record)
    result = {"result": "attested", "hash": sent["hash"], "transaction_result": sent["result"], "subject": account,
              "credential_type": kind, "vc_id": vc["id"], "receipt_uri": uri, "attestation": record, "receipt": receipt}
    if replaced:
        result["replaced_credential"] = replaced
    return result


def verify_and_attest(ctx, values):
    """Verify a received VP (the selected one, else the latest pending) and attest its VC on the ledger."""
    received = store(ctx, "presentations.jsonl")
    record = presentations.select_presentation(received, values)
    vp = record["presentation"]
    verification = {"id": uuid4().hex, "presentation_id": record["id"], "verified_at": utc_now(),
                    "vp_hash": hashlib.sha256(jcs(vp)).hexdigest()}
    try:
        result = attest(ctx, vp)
        verification.update(status="valid", holder=vp.get("holder"), subject=result["subject"],
                            credential_type=result["credential_type"], vc_id=result["vc_id"],
                            attestation_result=result["result"])
    except (ProofError, ValueError, LedgerError) as exc:
        verification.update(status="rejected", reason=str(exc),
                            holder=vp.get("holder") if isinstance(vp, dict) else None)
    store(ctx, "verifications.jsonl").append(verification)
    received.change(record["id"], status=verification["status"], verification_id=verification["id"])
    if verification["status"] != "valid":
        raise ValueError("Atestação recusada: " + verification["reason"])
    return {**result, "verification": verification}


def list_attestations(ctx, values):
    return {"attestations": list(reversed(store(ctx, "attestations.jsonl").read()))}


def sync_attestations(ctx, values):
    """Delete the Credentials whose VC expired or was revoked; network or IPFS failures revoke nothing."""
    records = store(ctx, "attestations.jsonl")
    summary = {"checked": 0, "revoked": [], "expired": [], "missing": [], "errors": []}
    for record in records.read():
        if record["status"] != "active":
            continue
        summary["checked"] += 1
        item = {"id": record["id"], "subject": record["subject"], "credential_type": record["credential_type"],
                "vc_id": record["vc_id"]}
        try:
            if ledger_credential(ctx, record["subject"], record["credential_type"]) is None:
                records.change(record["id"], status="missing", checked_at=utc_now())
                summary["missing"].append(item)
                continue
            if record.get("valid_until") and parse_datetime(record["valid_until"]) <= now():
                outcome, reason = "expired", "expired"
            else:
                try:
                    status_list.check_entry(ctx, record["credential_status"], did_id(record["vc_issuer"]))
                    continue
                except status_list.RevokedError:
                    # Only the revocation bit revokes; an unreadable or invalid list is reported, not acted on.
                    pass
                outcome, reason = "revoked", "vc_revoked"
            sent = delete_credential(ctx, record["subject"], record["credential_type"])
            records.change(record["id"], status=outcome, reason=reason, revoked_at=utc_now(), revoke_hash=sent["hash"])
            summary[outcome].append({**item, "hash": sent["hash"]})
        except (ProofError, ValueError, LedgerError, OSError) as exc:
            summary["errors"].append({**item, "error": str(exc)})
    return summary


def revoke_attestation(ctx, values):
    """Delete the Verifier's Credential for an attestation (attestation_id, or subject_address + credential_type)."""
    records = store(ctx, "attestations.jsonl")
    if values.get("attestation_id"):
        record = next((r for r in records.read() if r["id"] == values["attestation_id"]), None)
        if record is None:
            raise ValueError("Atestação não encontrada.")
        subject, kind = record["subject"], record["credential_type"]
    else:
        subject, kind = values.get("subject_address"), values.get("credential_type")
        if not subject or not kind:
            raise ValueError("Informe attestation_id ou subject_address e credential_type.")
        did_id(subject)
    if ledger_credential(ctx, subject, kind) is None:
        raise ValueError("Não há Credential do Verificador no ledger para este titular e tipo.")
    sent = delete_credential(ctx, subject, kind)
    revoked = []
    for item in records.read():
        if item["status"] == "active" and (item["subject"], item["credential_type"]) == (subject, kind):
            records.change(item["id"], status="revoked", reason="manual", revoked_at=utc_now(), revoke_hash=sent["hash"])
            revoked.append(item["id"])
    return {**sent, "subject": subject, "credential_type": kind, "attestations": revoked}


def consult_policy(ctx, values):
    return {"policy_file": str(ctx.policy_file), "policy_uri": ctx.state.read().get("verifier_policy_uri", ""),
            "policy": [{"issuer": issuer, "credential_type": kind} for issuer, kind in ctx.verifier_policy()]}


def publish_policy(ctx, values):
    """Publish the (Credential Issuer, CredentialType) pairs this Verifier attests, for the DID's #politica service."""
    ctx.verifier_policy()
    document = dids.document_json(ctx.policy_file.read_text(encoding="utf-8"))
    dids.public_document(document)
    cid = dids.ipfs(ctx).add_json(document)
    ctx.state.update(verifier_policy_uri="ipfs://" + cid)
    return {"cid": cid, "uri": "ipfs://" + cid}
