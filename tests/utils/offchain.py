"""Camada off-chain dos scripts manuais (N05): registro DID on-chain, armazenamento e VP.

Canal da VP nos scripts (off-chain, por arquivo, como o ``pending_loan_set.json``):

1. ``tests/loan_broker/prepare_loan.py --desafio`` grava ``tests/vp_challenge.json``
   (``challenge`` aleatório e ``domain`` = ``VaultID``);
2. ``tests/tomador/present_credential.py`` lê o desafio, lê o ``URI`` da própria
   Credential no ledger, decifra a VC e grava a VP em ``tests/vp.json``;
3. ``tests/loan_broker/prepare_loan.py`` verifica a VP (``flow.broker_verify``) antes
   de assinar o ``LoanSet``; ``--sem-vp`` reproduz o comportamento antigo.

O armazenamento vem de ``PISTIS_STORE`` (``ipfs`` ou ``cas``; com ``cas`` e sem
``PISTIS_CAS_ROOT``, ``tests/offchain/output/cas``).
"""

import json
import os

from src.pistis.offchain import RpcLedger, XrplDIDRegistry, make_store
from src.pistis.offchain.did import network_from_server_info, verify_key_from_multibase
from src.pistis.offchain.flow import holder_key_from_public_key
from tests.utils.common import PROJECT_DIR, rpc

VP_CHALLENGE_FILE = PROJECT_DIR / "tests" / "vp_challenge.json"
VP_FILE = PROJECT_DIR / "tests" / "vp.json"
DEFAULT_CAS_ROOT = PROJECT_DIR / "tests" / "offchain" / "output" / "cas"
ROLE_PUBLIC_KEYS = {"tomador": "BORROWER_PUBLIC_KEY", "depositante": "DEPOSITOR_PUBLIC_KEY"}


def store():
    """Armazenamento de ``PISTIS_STORE``; no modo ``cas``, ``PISTIS_CAS_ROOT`` (relativo à
    raiz do projeto) ou ``tests/offchain/output/cas``."""
    return make_store(default_root=DEFAULT_CAS_ROOT, base_dir=PROJECT_DIR)


def registry():
    from tests.cenarios import ledger as L  # envio com espera da validação (resultado final)
    network = network_from_server_info(rpc("server_info")["info"])
    return XrplDIDRegistry(RpcLedger(rpc, L.send), store(), network)


def holder_verify_key(reg, subject_address, role="tomador", public_key=None):
    """Chave Ed25519 do titular: explícita, do DID publicado ou do ``.env`` (``*_PUBLIC_KEY``).

    A chave explícita ou do ``.env`` tem de ser a da conta ``subject_address`` (revisão
    N05, ponto 5): senão a VC seria cifrada para outra conta.
    """
    if public_key:
        return holder_key_from_public_key(public_key, expected_address=subject_address)
    from src.pistis.offchain import DIDResolutionError, did_for
    try:
        document = reg.resolve(did_for(subject_address, reg.network))
        method = document["verificationMethod"][0]
        return verify_key_from_multibase(method["publicKeyMultibase"])
    except (DIDResolutionError, KeyError, IndexError):
        pass
    value = os.getenv(ROLE_PUBLIC_KEYS.get(role, ""), "")
    if not value:
        raise ValueError("chave pública do titular desconhecida: publique o DID do titular ou "
                         f"configure {ROLE_PUBLIC_KEYS.get(role)}")
    return holder_key_from_public_key(value, expected_address=subject_address)


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def read_json(path):
    if not path.exists():
        raise FileNotFoundError(f"{path.name} não encontrado: rode a etapa anterior do canal da VP")
    return json.loads(path.read_text(encoding="utf-8"))
