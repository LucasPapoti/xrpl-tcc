"""DID mockado: did:xrpl:<rede>:<conta>, resolvido de um registro JSON local.

Não é XLS-40: nenhum DIDSet é submetido; o documento existe só no arquivo.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import base58
from nacl.signing import SigningKey, VerifyKey
from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

DEFAULT_NETWORK = "standalone"
ED25519_MULTICODEC = b"\xed\x01"
X25519_MULTICODEC = b"\xec\x01"


def did_for(account, network=DEFAULT_NETWORK):
    return f"did:xrpl:{network}:{account}"


def account_of(did):
    parts = did.split(":")
    if len(parts) != 4 or parts[:2] != ["did", "xrpl"]:
        raise ValueError(f"DID fora do formato did:xrpl:<rede>:<conta>: {did}")
    return parts[3]


def multibase(prefix, raw):
    return "z" + base58.b58encode(prefix + raw).decode()


def verify_key_from_multibase(value):
    raw = base58.b58decode(value[1:])
    if not value.startswith("z") or raw[:2] != ED25519_MULTICODEC:
        raise ValueError("chave Ed25519 multibase inválida")
    return VerifyKey(raw[2:])


@dataclass
class Identity:
    """Conta XRPL Ed25519 e a chave usada no DID mockado (a mesma da conta)."""

    account: str
    signing_key: SigningKey
    network: str = DEFAULT_NETWORK

    @classmethod
    def from_seed(cls, seed, network=DEFAULT_NETWORK):
        wallet = Wallet.from_seed(seed)
        if not wallet.private_key.startswith("ED"):
            raise ValueError("a camada simulada exige conta Ed25519 (seed sEd...)")
        key = SigningKey(bytes.fromhex(wallet.private_key[2:]))
        if key.verify_key.encode().hex().upper() != wallet.public_key[2:]:
            raise ValueError("chave derivada não confere com a conta")
        return cls(wallet.classic_address, key, network)

    @classmethod
    def generate(cls, network=DEFAULT_NETWORK):
        return cls.from_seed(Wallet.create(CryptoAlgorithm.ED25519).seed, network)

    @property
    def did(self):
        return did_for(self.account, self.network)

    @property
    def key_id(self):
        return f"{self.did}#chave-1"

    def did_document(self, methodology=None):
        vk = self.signing_key.verify_key
        x25519 = vk.to_curve25519_public_key().encode()
        doc = {
            "@context": ["https://www.w3.org/ns/did/v1",
                         "https://w3id.org/security/multikey/v1"],
            "id": self.did,
            "alsoKnownAs": [f"xrpl:{self.account}"],
            "verificationMethod": [
                {"id": self.key_id, "type": "Multikey", "controller": self.did,
                 "publicKeyMultibase": multibase(ED25519_MULTICODEC, vk.encode())},
                {"id": f"{self.did}#cifra-1", "type": "Multikey",
                 "controller": self.did,
                 "publicKeyMultibase": multibase(X25519_MULTICODEC, x25519)},
            ],
            "authentication": [self.key_id],
            "assertionMethod": [self.key_id],
            "keyAgreement": [f"{self.did}#cifra-1"],
        }
        if methodology:
            doc["service"] = [{"id": f"{self.did}#metodologia",
                               "type": "PistisCreditMethodology",
                               "serviceEndpoint": methodology}]
        return doc


class LocalDIDRegistry:
    """Registro local {did: documento}. Faz as vezes do resolvedor did:xrpl."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def publish(self, document):
        data = self._load()
        data[document["id"]] = document
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                             encoding="utf-8")

    def resolve(self, did):
        document = self._load().get(did)
        if document is None:
            raise KeyError(f"DID não registrado: {did}")
        return document

    def verify_key(self, method_id, relationship):
        """Chave pública de method_id, se listada em relationship do DID."""
        document = self.resolve(method_id.split("#")[0])
        if method_id not in document.get(relationship, []):
            raise KeyError(f"{method_id} não consta em {relationship}")
        for method in document["verificationMethod"]:
            if method["id"] == method_id:
                return verify_key_from_multibase(method["publicKeyMultibase"])
        raise KeyError(f"método de verificação ausente: {method_id}")
