"""Data Integrity eddsa-jcs-2022 proofs (W3C, Ed25519) and sealed-box VC envelopes (X25519).

Proofs follow "Data Integrity EdDSA Cryptosuites v1.0", section eddsa-jcs-2022:
hashData = SHA-256(JCS(proofConfig)) || SHA-256(JCS(document without proof)),
signed with Ed25519 and encoded as multibase base58btc in proofValue.
"""

import base64
import hashlib
import json
from datetime import datetime, timezone

import base58
from nacl.exceptions import BadSignatureError, CryptoError
from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.signing import SigningKey, VerifyKey

PROOF_TYPE = "DataIntegrityProof"
CRYPTOSUITE = "eddsa-jcs-2022"
ENVELOPE_TYPE = "PistisEncryptedVC"
ENVELOPE_VERSION = 3
ENVELOPE_ALGORITHM = "X25519-XSalsa20-Poly1305-SealedBox"
ED25519_PUB = b"\xed\x01"  # multicodec ed25519-pub, varint-encoded
X25519_PUB = b"\xec\x01"  # multicodec x25519-pub, varint-encoded
MAX_SAFE_INTEGER = 2 ** 53 - 1


class ProofError(ValueError):
    pass


def jcs(value):
    """RFC 8785 for documents without floating-point numbers (rejected to keep the encoding exact)."""
    def check(item):
        if isinstance(item, float):
            raise ValueError("Documentos assinados não podem conter números de ponto flutuante.")
        if isinstance(item, int) and not isinstance(item, bool) and abs(item) > MAX_SAFE_INTEGER:
            raise ValueError("Inteiro fora do intervalo exato do JCS.")
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError("Chaves JSON devem ser textos.")
                check(child)
        elif isinstance(item, list):
            for child in item:
                check(child)
    check(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def multibase(value):
    return "z" + base58.b58encode(value).decode()


def from_multibase(value):
    if not isinstance(value, str) or not value.startswith("z") or len(value) < 2:
        raise ValueError("Valor multibase base58btc inválido.")
    try:
        return base58.b58decode(value[1:])
    except ValueError as exc:
        raise ValueError("Valor multibase base58btc inválido.") from exc


def multikey(public_key, codec=ED25519_PUB):
    if len(public_key) != 32:
        raise ValueError("Chave pública deve ter 32 bytes.")
    return multibase(codec + public_key)


def from_multikey(value, codec=ED25519_PUB):
    raw = from_multibase(value)
    if raw[:2] != codec or len(raw) != 34:
        raise ValueError("Multikey com tipo de chave inesperado.")
    return raw[2:]


def xrpl_public_key(public_key_hex):
    """32-byte Ed25519 key from an XRPL public key ("ED" + 64 hex digits)."""
    if not isinstance(public_key_hex, str) or len(public_key_hex) != 66 or not public_key_hex.upper().startswith("ED"):
        raise ValueError("A conta deve usar Ed25519 (chave pública com prefixo ED).")
    return bytes.fromhex(public_key_hex[2:])


def signing_key(wallet):
    private = wallet.private_key
    if len(private) != 66 or not private.upper().startswith("ED"):
        raise ValueError("A conta deve usar Ed25519 para assinar documentos.")
    key = SigningKey(bytes.fromhex(private[2:]))
    if bytes(key.verify_key) != xrpl_public_key(wallet.public_key):
        raise ValueError("Par de chaves Ed25519 inconsistente.")
    return key


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_datetime(value):
    if not isinstance(value, str):
        raise ValueError("Data inválida.")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Data inválida.") from exc
    if result.tzinfo is None:
        raise ValueError("Datas devem indicar o fuso (UTC).")
    return result


def hash_data(document, proof_config):
    return hashlib.sha256(jcs(proof_config)).digest() + hashlib.sha256(jcs(document)).digest()


def sign_document(document, wallet, verification_method, proof_purpose, challenge=None, domain=None, created=None):
    """Return a copy of document with an eddsa-jcs-2022 DataIntegrityProof."""
    unsecured = {key: value for key, value in document.items() if key != "proof"}
    proof = {"type": PROOF_TYPE, "cryptosuite": CRYPTOSUITE, "created": created or utc_now(),
             "verificationMethod": verification_method, "proofPurpose": proof_purpose}
    if challenge is not None:
        proof["challenge"] = challenge
    if domain is not None:
        proof["domain"] = domain
    if "@context" in unsecured:
        proof["@context"] = unsecured["@context"]
    signature = signing_key(wallet).sign(hash_data(unsecured, proof)).signature
    return {**unsecured, "proof": {**proof, "proofValue": multibase(signature)}}


def verify_document(document, controller, keys, purpose, challenge=None, domain=None):
    """Verify an eddsa-jcs-2022 proof; keys maps absolute verification method ids to raw Ed25519 keys.

    Returns the proof options (without proofValue). Raises ProofError on any mismatch.
    """
    if not isinstance(document, dict) or not isinstance(document.get("proof"), dict):
        raise ProofError("Documento sem prova (proof) única.")
    proof = dict(document["proof"])
    if proof.get("type") != PROOF_TYPE or proof.get("cryptosuite") != CRYPTOSUITE:
        raise ProofError("A prova deve ser DataIntegrityProof com cryptosuite eddsa-jcs-2022.")
    if proof.get("proofPurpose") != purpose:
        raise ProofError(f"Finalidade da prova inválida: esperado {purpose}.")
    method = proof.get("verificationMethod")
    if not isinstance(method, str) or not method.startswith(controller + "#"):
        raise ProofError("O verificationMethod não pertence ao controlador esperado.")
    if method not in keys:
        raise ProofError(f"O verificationMethod não está autorizado para {purpose} no DID.")
    if "created" in proof:
        parse_datetime(proof["created"])
    if challenge is not None and proof.get("challenge") != challenge:
        raise ProofError("O challenge da prova não corresponde ao esperado.")
    if domain is not None and proof.get("domain") != domain:
        raise ProofError("O domain da prova não corresponde ao esperado.")
    try:
        signature = from_multibase(proof.pop("proofValue", None))
    except ValueError as exc:
        raise ProofError("proofValue ausente ou mal codificado.") from exc
    unsecured = {key: value for key, value in document.items() if key != "proof"}
    if "@context" in proof:
        context = unsecured.get("@context")
        expected = proof["@context"] if isinstance(proof["@context"], list) else [proof["@context"]]
        actual = context if isinstance(context, list) else [context]
        if actual[:len(expected)] != expected:
            raise ProofError("O @context da prova não corresponde ao do documento.")
        unsecured["@context"] = proof["@context"]
    try:
        VerifyKey(keys[method]).verify(hash_data(unsecured, proof), signature)
    except (BadSignatureError, ValueError) as exc:
        raise ProofError("Assinatura eddsa-jcs-2022 inválida.") from exc
    return proof


def b64url(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def from_b64url(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encryption_private_key(hex_value):
    try:
        raw = bytes.fromhex(hex_value or "")
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise ValueError("A chave de cifragem X25519 deve ter 32 bytes em hexadecimal.")
    return PrivateKey(raw)


def encrypt_vc(document, recipient_public_key, recipient):
    """Seal the VC to the holder's X25519 keyAgreement key; only the holder can open it."""
    ciphertext = SealedBox(PublicKey(recipient_public_key)).encrypt(jcs(document))
    return {"type": ENVELOPE_TYPE, "version": ENVELOPE_VERSION, "algorithm": ENVELOPE_ALGORITHM,
            "recipient": recipient, "ciphertext": b64url(ciphertext)}


def decrypt_vc(envelope, private_key, recipient=None):
    if (not isinstance(envelope, dict) or envelope.get("type") != ENVELOPE_TYPE
            or envelope.get("version") != ENVELOPE_VERSION or envelope.get("algorithm") != ENVELOPE_ALGORITHM):
        raise ValueError("Envelope de VC em formato desconhecido.")
    if recipient is not None and envelope.get("recipient") != recipient:
        raise ValueError("O envelope foi cifrado para outro destinatário.")
    try:
        plaintext = SealedBox(private_key).decrypt(from_b64url(envelope["ciphertext"]))
        document = json.loads(plaintext)
    except (CryptoError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("Não foi possível decifrar a VC com a chave deste titular.") from exc
    if not isinstance(document, dict):
        raise ValueError("A VC decifrada deve ser um objeto JSON.")
    return document
