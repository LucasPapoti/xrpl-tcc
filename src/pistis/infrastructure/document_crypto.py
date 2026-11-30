"""Local PoC proof and ECDH envelope; not a registered W3C cryptosuite."""

import base64
import hashlib
import hmac
import json
import secrets

from ecpy.curves import Curve
from nacl.secret import SecretBox
from xrpl.core.keypairs import sign

CURVE = Curve.get_curve("secp256k1")


def canonical(document):
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def jwk_point(jwk):
    if jwk.get("kty") != "EC" or jwk.get("crv") != "secp256k1" or "d" in jwk:
        raise ValueError("É necessária uma chave pública JWK secp256k1.")
    try:
        decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        x, y = decode(jwk["x"]), decode(jwk["y"])
        if len(x) != 32 or len(y) != 32:
            raise ValueError
        point = CURVE.decode_point(b"\x04" + x + y)
        if not CURVE.is_on_curve(point):
            raise ValueError
        return point
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("Chave pública secp256k1 inválida.") from exc


def signed_vc(document, wallet, verification_method):
    result = dict(document)
    result["proof"] = {
        "type": "PistisXrplSignature2026", "verificationMethod": verification_method,
        "proofPurpose": "assertionMethod", "algorithm": "secp256k1-SHA512Half",
        "signature": sign(canonical(document).hex(), wallet.private_key),
    }
    return result


def encrypt_vc(document, jwk, recipient, wallet, sender):
    point = jwk_point(jwk)
    private_bytes = bytes.fromhex(wallet.private_key)
    if len(private_bytes) == 33 and private_bytes[0] == 0:
        private_bytes = private_bytes[1:]
    private = int.from_bytes(private_bytes, "big")
    if len(private_bytes) != 32 or not 0 < private < CURVE.order:
        raise ValueError("A cifragem exige uma chave privada secp256k1.")
    public = bytes(CURVE.encode_point(private * CURVE.generator, compressed=True)).hex().upper()
    if public != wallet.public_key.upper():
        raise ValueError("O par de chaves do Emissor deve ser secp256k1.")
    shared = (private * point).x.to_bytes(32, "big")
    salt = secrets.token_bytes(32)
    # RFC 5869 HKDF-SHA256, one expansion block (32-byte output).
    prk = hmac.new(salt, shared, hashlib.sha256).digest()
    key = hmac.new(prk, b"Pistis-VC-v2" + b"\x01", hashlib.sha256).digest()
    encrypted = SecretBox(key).encrypt(canonical(document))
    return {
        "type": "PistisEncryptedVC", "version": 2,
        "algorithm": "ECDH-secp256k1+HKDF-SHA256+XSalsa20-Poly1305",
        "recipient": recipient,
        "sender": sender, "senderPublicKey": public,
        "salt": b64(salt), "nonce": b64(encrypted.nonce), "ciphertext": b64(encrypted.ciphertext),
    }
