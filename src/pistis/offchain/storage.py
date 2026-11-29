"""Cifragem para o titular e armazenamento local endereçado por conteúdo.

O repositório faz as vezes do IPFS: o nome do arquivo é o sha256 do texto
cifrado e o URI da Credential (XLS-70) é pistis-cas://sha256/<hex>.
O IPFS real fica em ``ipfs.py`` (``IpfsStore``); ``make_store`` escolhe entre os dois.
"""

import hashlib
import json
import os
import re
from pathlib import Path

from nacl.public import SealedBox

URI_PREFIX = "pistis-cas://sha256/"
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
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

    def get(self, uri, max_bytes=None):
        """Bytes do URI; ``max_bytes`` recusa (``ValueError``) objeto maior, antes de ler."""
        if not uri.startswith(URI_PREFIX):
            raise ValueError(f"URI fora do esquema {URI_PREFIX}: {uri}")
        digest = uri[len(URI_PREFIX):]
        if not _SHA256_HEX.match(digest):  # o URI pode vir do ledger (de terceiros)
            raise ValueError(f"resumo do URI não é sha256 em hex minúsculo: {uri}")
        path = self.root / f"{digest}.bin"
        if max_bytes is not None and path.stat().st_size > max_bytes:
            raise ValueError(f"objeto {uri} excede o máximo de {max_bytes} bytes")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("conteúdo não confere com o resumo do URI")
        return data


def make_store(root=None, env=None, default_root=None, base_dir=None):
    """Escolhe o armazenamento pela variável ``PISTIS_STORE`` (lida de ``env`` ou do ambiente).

    - ``cas`` (padrão): ``ContentStore(root)``; ``root`` vem do argumento, de
      ``PISTIS_CAS_ROOT`` ou, por último, de ``default_root`` (padrão de quem chama:
      scripts, aplicação). Sem nenhum dos três, ``ValueError``. Com ``base_dir``, um
      caminho relativo é resolvido a partir dele (a raiz do projeto), e não do
      diretório de execução (revisão N05, ponto 15);
    - ``ipfs``: ``IpfsStore(IPFS_API)``, com ``IPFS_API_TOKEN`` e ``IPFS_TIMEOUT``
      (segundos, padrão 30) opcionais. Com ``env=`` explícito, nada é lido de
      ``os.environ``.

    Contrato de exceções comum às duas lojas: URI mal formado e conteúdo que não
    confere com o URI dão ``ValueError`` (no IPFS, ``IpfsIntegrityError`` também é
    ``ValueError``). Já o objeto ausente difere: ``FileNotFoundError`` no CAS e
    ``IpfsError`` no IPFS (``IpfsUnavailable``/``IpfsTimeout`` para falha do nó).

    Não carrega o ``.env``: quem chama (``settings.py``, ``tests/utils/common.py``) já o faz.
    """
    env = os.environ if env is None else env
    kind = (env.get("PISTIS_STORE") or "cas").strip().lower()
    if kind == "cas":
        root = root or env.get("PISTIS_CAS_ROOT") or default_root
        if not root:
            raise ValueError("PISTIS_STORE=cas exige root (argumento ou PISTIS_CAS_ROOT)")
        root = Path(root)
        if base_dir is not None and not root.is_absolute():
            root = Path(base_dir) / root
        return ContentStore(root)
    if kind == "ipfs":
        from .ipfs import DEFAULT_API, IpfsStore
        timeout = env.get("IPFS_TIMEOUT")
        return IpfsStore(env.get("IPFS_API") or DEFAULT_API,
                         timeout=float(timeout) if timeout else 30,
                         token=env.get("IPFS_API_TOKEN") or "")
    raise ValueError(f"PISTIS_STORE desconhecido: {kind!r} (use cas ou ipfs)")
