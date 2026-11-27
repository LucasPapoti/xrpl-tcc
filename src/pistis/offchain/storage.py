"""Cifragem para o titular e armazenamento local endereçado por conteúdo.

O repositório faz as vezes do IPFS: o nome do arquivo é o sha256 do texto
cifrado e o URI da Credential (XLS-70) é pistis-cas://sha256/<hex>.
"""

import hashlib
import json
from pathlib import Path

from nacl.public import SealedBox

URI_PREFIX = "pistis-cas://sha256/"
XLS70_URI_MAX_BYTES = 256


def encrypt_for_holder(document, holder_verify_key):
    """SealedBox para a chave X25519 convertida da chave Ed25519 do titular."""
    plaintext = json.dumps(document, sort_keys=True, ensure_ascii=False).encode()
    return SealedBox(holder_verify_key.to_curve25519_public_key()).encrypt(plaintext)


def decrypt_from_holder(ciphertext, holder_signing_key):
    box = SealedBox(holder_signing_key.to_curve25519_private_key())
    return json.loads(box.decrypt(ciphertext).decode())


def uri_hex(uri):
    """Valor do campo URI de CredentialCreate (hex, no máximo 256 bytes)."""
    raw = uri.encode("ascii")
    if len(raw) > XLS70_URI_MAX_BYTES:
        raise ValueError(f"URI com {len(raw)} bytes excede {XLS70_URI_MAX_BYTES}")
    return raw.hex().upper()


class ContentStore:
    def __init__(self, root):
        self.root = Path(root)

    def put(self, data):
        digest = hashlib.sha256(data).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / f"{digest}.bin").write_bytes(data)
        uri = URI_PREFIX + digest
        uri_hex(uri)  # garante o limite do campo URI
        return uri

    def get(self, uri):
        if not uri.startswith(URI_PREFIX):
            raise ValueError(f"URI fora do esquema {URI_PREFIX}: {uri}")
        digest = uri[len(URI_PREFIX):]
        data = (self.root / f"{digest}.bin").read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("conteúdo não confere com o resumo do URI")
        return data
