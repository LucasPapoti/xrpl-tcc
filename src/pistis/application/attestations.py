"""Attestation receipts: the public document the Verifier's Credential (XLS-70) points to.

The receipt binds the on-ledger Credential to the exact VC the Verifier checked (its id and the
SHA-256 of its JCS form, proof included), so an older VC of the same holder, Issuer and type cannot
ride on a newer Credential. It carries no credit data: only who attested what, for whom and until when.
"""

import hashlib
from uuid import uuid4

from src.pistis.application import dids
from src.pistis.infrastructure.document_crypto import ProofError, jcs, sign_document, utc_now, verify_document

RECEIPT_TYPE = "PistisAttestationReceipt"
ATTESTER = "verificador"
VC_CONTEXT = "https://www.w3.org/ns/credentials/v2"
DIGEST_ALGORITHM = "sha-256"


def vc_digest(vc):
    """SHA-256 (hex) of the JCS form of the whole signed VC."""
    return hashlib.sha256(jcs(vc)).hexdigest()


def build_receipt(ctx, vc, holder_did, kind, valid_until):
    attester = dids.did_id(ctx.address(ATTESTER))
    receipt = {"@context": [VC_CONTEXT], "id": "urn:uuid:" + str(uuid4()),
               "type": ["VerifiableCredential", RECEIPT_TYPE], "issuer": attester, "validFrom": utc_now()}
    if valid_until:
        receipt["validUntil"] = valid_until
    receipt["credentialSubject"] = {
        "id": holder_did, "credentialType": kind,
        "verifiedCredential": {"id": vc["id"], "issuer": vc["issuer"], "digest": vc_digest(vc),
                               "digestAlgorithm": DIGEST_ALGORITHM, "credentialStatus": vc["credentialStatus"]},
    }
    return sign_document(receipt, ctx.wallet(ATTESTER), attester + dids.SIGNING_KEY, "assertionMethod")


def verify_receipt(ctx, uri, vc, holder_did, kind, attester_account):
    """Check that the receipt at uri was signed by attester_account and attests exactly this VC.

    IPFS failures surface as ValueError; any mismatch of the receipt itself is a ProofError.
    """
    receipt = dids.ipfs(ctx).get_json(uri)
    attester = dids.did_id(attester_account)
    if not isinstance(receipt.get("type"), list) or RECEIPT_TYPE not in receipt["type"]:
        raise ProofError("A URI da Credential não aponta para um recibo de atestação.")
    if receipt.get("issuer") != attester:
        raise ProofError("O recibo de atestação não foi emitido pelo emissor da Credential.")
    document = dids.resolve(ctx, attester_account)["document"]
    try:
        verify_document(receipt, attester, dids.relation_keys(document, "assertionMethod"), "assertionMethod")
    except ProofError as exc:
        raise ProofError("Prova do recibo de atestação: " + str(exc)) from exc
    subject = receipt.get("credentialSubject") if isinstance(receipt.get("credentialSubject"), dict) else {}
    verified = subject.get("verifiedCredential") if isinstance(subject.get("verifiedCredential"), dict) else {}
    if subject.get("id") != holder_did:
        raise ProofError("O recibo de atestação se refere a outro titular.")
    if subject.get("credentialType") != kind:
        raise ProofError("O recibo de atestação se refere a outro tipo de credencial.")
    if verified.get("id") != vc.get("id"):
        raise ProofError("A VC apresentada não é a que o Verificador atestou na Credential.")
    if verified.get("digestAlgorithm") != DIGEST_ALGORITHM or verified.get("digest") != vc_digest(vc):
        raise ProofError("O conteúdo da VC apresentada difere do que o Verificador atestou (digest).")
    return receipt
