"""Identificadores did:xrpl, chaves do DID e o registro LOCAL (simulado) de DIDs.

- ``did_for``/``account_of``/``parse_did`` seguem a sintaxe do XLS-40:
  ``did:xrpl:<network-id>:<xrpl-specific-idstring>``. O ``network-id`` é o
  chain ID da rede (NetworkID do XLS-37) e o idstring é o AccountID (endereço
  clássico) ou o hex da chave pública mestra da conta.
- ``LocalDIDRegistry`` é o resolvedor simulado da T05 (arquivo JSON, nenhum
  ``DIDSet``); segue para os testes sem nó. O registro on-chain (objeto ``DID``
  do XLS-40 + documento no IPFS) é o ``XrplDIDRegistry`` de ``did_xrpl.py`` (N04).

Convenção de rede (N04; fonte: XLS-40 "Final", XRPLF/XRPL-Standards,
``XLS-0040-decentralized-identity/README.md``, lido em 28/11/2026):

==================  ==========  ================================================
Ambiente            network-id  Observação
==================  ==========  ================================================
mainnet             ``0``       NetworkID 0
testnet             ``1``       NetworkID 1 (os exemplos do XLS-40 usam ``1``)
devnet              ``2``       NetworkID 2
rede privada (N07)  ``77``      ``[network_id] 77`` nos validadores do fork (do perfil)
nó standalone       standalone  sem ``[network_id]``: o NetworkID efetivo seria 0,
                                o da mainnet. Para o DID não se confundir com um
                                da mainnet (nem ser resolvido contra ela), o nó
                                local usa o rótulo ``standalone``. É um desvio
                                deliberado da sintaxe (o XLS-40 prevê um chain
                                ID numérico) e só vale no nó local.
==================  ==========  ================================================

Nomes (``"testnet"``, ``"privada"`` etc.) e inteiros são normalizados para o
número; o DID guarda sempre o número (ou ``standalone``).
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

import base58
from nacl.signing import SigningKey, VerifyKey
from xrpl.constants import CryptoAlgorithm
from xrpl.core.addresscodec import is_valid_classic_address
from xrpl.core.keypairs import derive_classic_address
from xrpl.wallet import Wallet

STANDALONE = "standalone"
DEFAULT_NETWORK = STANDALONE
NETWORK_IDS = {"mainnet": 0, "testnet": 1, "devnet": 2}
# N09: "privada" e "local" vêm do perfil de rede (networks.py): privada = PISTIS_NETWORK_ID do
# .env.privada (77 na N07); local = standalone (ou PISTIS_NETWORK_ID, se o nó local o tiver).
PROFILE_NETWORKS = ("privada", "local")


def _profile_did_network(name):
    from src.pistis.infrastructure.config import networks
    if networks.active_name() == name:
        return networks.active_profile(name).did_network
    return networks.PROFILES[name].did_network
ED25519_MULTICODEC = b"\xed\x01"
X25519_MULTICODEC = b"\xec\x01"
METHODOLOGY_SERVICE_TYPE = "CreditMethodology"
LEGACY_METHODOLOGY_SERVICE_TYPE = "PistisCreditMethodology"  # T05 (registro local)
_PUBLIC_KEY_HEX = re.compile(r"^(02|03|ED)[0-9A-F]{64}$")


def network_label(network=DEFAULT_NETWORK):
    """network-id do DID: inteiro, nome conhecido, número em texto ou ``standalone``."""
    if isinstance(network, bool):
        raise ValueError(f"rede inválida: {network!r}")
    if isinstance(network, int):
        if network < 0 or network > 0xFFFFFFFF:
            raise ValueError(f"NetworkID fora do intervalo UInt32: {network}")
        return str(network)
    text = str(network).strip().lower()
    if text == STANDALONE:
        return STANDALONE
    if text in NETWORK_IDS:
        return str(NETWORK_IDS[text])
    if text in PROFILE_NETWORKS:
        return network_label(_profile_did_network(text))
    if text.isdigit():
        return network_label(int(text))
    raise ValueError(f"rede desconhecida para did:xrpl: {network!r} "
                     f"(use {sorted([*NETWORK_IDS, *PROFILE_NETWORKS])}, um NetworkID ou "
                     f"{STANDALONE!r})")


def network_from_server_info(info):
    """network-id do nó a partir do ``server_info.info`` (``standalone`` se não houver).

    Limitação (revisão N04): a falta de ``network_id`` só diz que o nó não tem
    ``[network_id]`` configurado; um nó da mainnet sem a seção também não mostra o
    campo (NetworkID efetivo 0). Serve para o nó local desta PoC; nas demais redes a
    rede deve vir do perfil (N09), e ``standalone`` só quando o perfil o declarar.
    """
    network_id = info.get("network_id")
    return STANDALONE if network_id is None else network_label(int(network_id))


def network_for_profile(info=None):
    """network-id do DID pelo perfil ativo (N09), conferido com o ``server_info.info``.

    Substitui ``network_from_server_info`` no fluxo: a falta de ``network_id`` só vale como
    ``standalone`` no perfil ``local``; nos outros, o nó tem de informar o NetworkID do perfil.
    """
    from src.pistis.infrastructure.config import networks
    return network_label(networks.did_network(info))


def did_for(account, network=DEFAULT_NETWORK):
    return f"did:xrpl:{network_label(network)}:{account}"


def parse_did(did):
    """(network-id, AccountID) de um did:xrpl; aceita o idstring como chave pública."""
    parts = did.split(":") if isinstance(did, str) else []
    if len(parts) != 4 or parts[:2] != ["did", "xrpl"] or not parts[2] or not parts[3]:
        raise ValueError(f"DID fora do formato did:xrpl:<rede>:<conta>: {did}")
    network = network_label(parts[2])
    if network != parts[2]:
        raise ValueError(f"network-id não canônico em {did} (esperado {network})")
    idstring = parts[3]
    if is_valid_classic_address(idstring):
        return network, idstring
    if _PUBLIC_KEY_HEX.match(idstring.upper()):
        return network, derive_classic_address(idstring.upper())
    raise ValueError(f"idstring do DID não é AccountID nem chave pública: {did}")


def account_of(did):
    return parse_did(did)[1]


def network_of(did):
    return parse_did(did)[0]


def multibase(prefix, raw):
    return "z" + base58.b58encode(prefix + raw).decode()


def verify_key_from_multibase(value):
    raw = base58.b58decode(value[1:])
    if not value.startswith("z") or raw[:2] != ED25519_MULTICODEC:
        raise ValueError("chave Ed25519 multibase inválida")
    return VerifyKey(raw[2:])


@dataclass
class Identity:
    """Conta XRPL Ed25519 e a chave do DID (a mesma da conta)."""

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

    def did_document(self, methodology=None, methodology_digest=None):
        """Documento DID; ``methodology`` vira o serviço ``CreditMethodology``.

        ``methodology_digest`` (N05) é o ``digestMultibase`` do documento de
        metodologia (``did_xrpl.digest_multibase``), gravado no serviço para que a
        metodologia tenha âncora própria, além do URI. Sem ele o documento é igual
        ao da N04 (mesmos bytes, mesmos CIDs).
        """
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
            service = {"id": f"{self.did}#metodologia", "type": METHODOLOGY_SERVICE_TYPE,
                       "serviceEndpoint": methodology}
            if methodology_digest:
                service["digestMultibase"] = methodology_digest
            doc["service"] = [service]
        return doc


class LocalDIDRegistry:
    """Registro local {did: documento} (simulado, sem ledger). Ver ``XrplDIDRegistry``."""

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
