"""Revocation status of the Issuer's VCs: W3C Bitstring Status List v1.0, anchored on the Issuer's DID.

The list credential is signed by the Issuer (eddsa-jcs-2022), published on IPFS and referenced by the
#status-list service of the Issuer's DID document (XLS-40). Revoking a VC sets its bit, republishes the
list and updates the DID on the ledger (DIDSet), so any verifier reads the current status from the ledger.
"""

import base64
import gzip
import json
import re

from src.pistis.application import dids
from src.pistis.infrastructure import document_crypto
from src.pistis.infrastructure.ledger import LedgerError

SIZE = 131072  # bits; the specification's minimum list length (16 KiB), which hides individual holders
ISSUER = "emissor_de_credenciais"
VC_CONTEXT = "https://www.w3.org/ns/credentials/v2"
ENTRY_TYPE = "BitstringStatusListEntry"
LIST_TYPE = "BitstringStatusListCredential"
PURPOSE = "revocation"


class RevokedError(document_crypto.ProofError):
    """The VC's bit is set: revoked by the Issuer (distinct from an unreadable or invalid list)."""


def encode(bits):
    """Multibase base64url (prefix u, no padding) of the GZIP-compressed bitstring."""
    compressed = gzip.compress(bytes(bits), mtime=0)
    return "u" + base64.urlsafe_b64encode(compressed).decode().rstrip("=")


def decode(encoded):
    if not isinstance(encoded, str) or not encoded.startswith("u") or len(encoded) < 2:
        raise ValueError("encodedList deve ser multibase base64url (prefixo u).")
    try:
        raw = gzip.decompress(document_crypto.from_b64url(encoded[1:]))
    except (OSError, EOFError, ValueError) as exc:
        raise ValueError("encodedList não é um GZIP base64url válido.") from exc
    if len(raw) < SIZE // 8:
        raise ValueError(f"A lista de status deve ter ao menos {SIZE} bits.")
    return bytearray(raw)


def is_set(bits, index):
    # Index 0 is the leftmost (most significant) bit of the first byte.
    return bool(bits[index // 8] & (0x80 >> (index % 8)))


def index_of(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}", value) or int(value) >= SIZE:
        raise document_crypto.ProofError(f"statusListIndex deve ser um inteiro entre 0 e {SIZE - 1}.")
    return int(value)


def list_id(issuer_did):
    return issuer_did + dids.STATUS_LIST_FRAGMENT


def entry(issuer_did, index):
    """credentialStatus of a VC issued at this index of the Issuer's list."""
    return {"id": f"{list_id(issuer_did)}-{index}", "type": ENTRY_TYPE, "statusPurpose": PURPOSE,
            "statusListIndex": str(index), "statusListCredential": list_id(issuer_did)}


def _state(ctx):
    return ctx.state.read().get("status_list") or {"encoded": encode(bytes(SIZE // 8)), "next_index": 0}


def _bits(ctx):
    return decode(_state(ctx)["encoded"])


def allocate(ctx):
    """Reserve the next free index of the Issuer's list."""
    state = _state(ctx)
    index = state["next_index"]
    if index >= SIZE:
        raise ValueError("A lista de status do Emissor está cheia.")
    ctx.state.update(status_list={**state, "next_index": index + 1})
    return index


def build(ctx):
    """The BitstringStatusListCredential with the current bits, signed by the Issuer."""
    issuer_did = dids.did_id(ctx.address(ISSUER))
    document = {
        "@context": [VC_CONTEXT], "id": list_id(issuer_did), "type": ["VerifiableCredential", LIST_TYPE],
        "issuer": issuer_did, "validFrom": document_crypto.utc_now(),
        "credentialSubject": {"id": list_id(issuer_did) + "#list", "type": "BitstringStatusList",
                              "statusPurpose": PURPOSE, "encodedList": _state(ctx)["encoded"]},
    }
    return document_crypto.sign_document(document, ctx.wallet(ISSUER), issuer_did + dids.SIGNING_KEY,
                                         "assertionMethod")


def _current_did(ctx):
    """The Issuer's DID document on the ledger, or None when it has no DID object yet.

    Only a missing DID object means "no DID": any other failure (node or IPFS unreachable, invalid
    document) is raised, so a revocation never passes for published while the DID keeps the old list.
    """
    try:
        return dids.resolve(ctx, ctx.address(ISSUER))["document"]
    except LedgerError as exc:
        if str(exc) == "entryNotFound":
            return None
        raise


def _with_status_service(document, uri):
    """Copy of the Issuer's DID document with its #status-list service pointing to uri; other entries kept."""
    document = json.loads(json.dumps(document))
    service = dids.status_list_service(document)
    if service is None:
        document.setdefault("service", []).append({"id": document["id"] + dids.STATUS_LIST_FRAGMENT,
                                                   "type": dids.STATUS_LIST_SERVICE, "serviceEndpoint": uri})
    else:
        service["serviceEndpoint"] = uri
    return document


def publish(ctx):
    """Publish the list on IPFS and, when the Issuer already has a DID on the ledger, point it to the new list."""
    current = _current_did(ctx)
    document = build(ctx)
    cid = dids.ipfs(ctx).add_json(document)
    uri = "ipfs://" + cid
    ctx.state.update(status_list={**_state(ctx)}, status_list_uri=uri)
    result = {"uri": uri, "cid": cid, "did_updated": False, "document": document}
    if current is not None:
        # Republish the DID that is on the ledger, changing only the list endpoint (custom entries survive).
        updated = json.dumps(_with_status_service(current, uri))
        published = dids.upload_did(ctx, ISSUER, {"did_document": updated})
        result.update(did_updated=True, did_uri=published["uri"],
                      did_set=dids.did_set(ctx, ISSUER, {"uri": published["uri"]}))
    return result


def revoke(ctx, index):
    """Set the revocation bit of index and republish (again, when it was already set: a retry after a failed
    DIDSet must still point the DID to the list that carries the bit)."""
    index = index_of(str(index))
    if index >= _state(ctx)["next_index"]:
        raise ValueError("Índice de status não alocado a nenhuma VC.")
    bits = _bits(ctx)
    already = is_set(bits, index)
    if not already:
        bits[index // 8] |= 0x80 >> (index % 8)
        ctx.state.update(status_list={**_state(ctx), "encoded": encode(bits)})
    return {"index": index, "already_revoked": already, **publish(ctx)}


def is_revoked_locally(ctx, index):
    return is_set(_bits(ctx), index_of(str(index)))


def check_entry(ctx, entry, issuer_did):
    """Check a credentialStatus against the list referenced by the Issuer's DID on the ledger."""
    if (not isinstance(issuer_did, str) or not isinstance(entry, dict) or entry.get("type") != ENTRY_TYPE or entry.get("statusPurpose") != PURPOSE
            or entry.get("statusListCredential") != list_id(issuer_did)):
        raise document_crypto.ProofError("credentialStatus deve ser BitstringStatusListEntry de revogação "
                                          "na lista do DID do Emissor.")
    index = index_of(entry.get("statusListIndex"))
    resolved = dids.resolve(ctx, dids.account_from_did(issuer_did))
    document = resolved["document"]
    try:
        uri = dids.status_list_uri(document)
    except ValueError as exc:
        raise document_crypto.ProofError(str(exc)) from exc
    status = dids.ipfs(ctx).get_json(uri)
    document_crypto.verify_document(status, issuer_did, dids.relation_keys(document, "assertionMethod"),
                                    "assertionMethod")
    subject = status.get("credentialSubject")
    if (status.get("issuer") != issuer_did or status.get("id") != list_id(issuer_did)
            or not isinstance(status.get("type"), list) or LIST_TYPE not in status["type"]
            or not isinstance(subject, dict) or subject.get("statusPurpose") != PURPOSE):
        raise document_crypto.ProofError("A lista de status publicada pelo Emissor é inválida.")
    try:
        bits = decode(subject.get("encodedList"))
    except ValueError as exc:
        raise document_crypto.ProofError(str(exc)) from exc
    if is_set(bits, index):
        raise RevokedError("A VC foi revogada pelo Emissor.")


def check(ctx, vc):
    if not isinstance(vc, dict) or "credentialStatus" not in vc:
        raise document_crypto.ProofError("A VC não informa credentialStatus.")
    check_entry(ctx, vc["credentialStatus"], vc.get("issuer"))


def publish_status_list(ctx, role, values):
    """Interface operation (dids.OPERATIONS): publish the Issuer's current list."""
    if role != ISSUER:
        raise ValueError("A lista de status é publicada pelo Emissor.")
    return publish(ctx)
