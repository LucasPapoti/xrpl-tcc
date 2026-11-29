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
from src.pistis.offchain.did import network_for_profile, verify_key_from_multibase
from src.pistis.offchain.flow import holder_key_from_public_key
from src.pistis.infrastructure.config import networks
from tests.utils.common import PROFILE, PROJECT_DIR, rpc

# Revisão N09, ponto 10: arquivos da VP por rede fora do perfil local (x.<rede>.json).
VP_CHALLENGE_FILE = networks.profile_path(PROJECT_DIR / "tests" / "vp_challenge.json", PROFILE)
VP_FILE = networks.profile_path(PROJECT_DIR / "tests" / "vp.json", PROFILE)
USED_CHALLENGES_FILE = networks.profile_path(PROJECT_DIR / "tests" / "vp_challenges_used.json",
                                             PROFILE)
DEFAULT_CAS_ROOT = PROJECT_DIR / "tests" / "offchain" / "output" / "cas"
ROLE_PUBLIC_KEYS = {"tomador": "BORROWER_PUBLIC_KEY", "depositante": "DEPOSITOR_PUBLIC_KEY"}


def store():
    """Armazenamento de ``PISTIS_STORE``; no modo ``cas``, ``PISTIS_CAS_ROOT`` (relativo à
    raiz do projeto) ou ``tests/offchain/output/cas``."""
    return make_store(default_root=DEFAULT_CAS_ROOT, base_dir=PROJECT_DIR)


def registry():
    from tests.cenarios import ledger as L  # envio com espera da validação (resultado final)
    network = network_for_profile(rpc("server_info")["info"])  # N09: rede do perfil
    return XrplDIDRegistry(RpcLedger(rpc, L.send), store(), network)


def holder_key_from_account_tx(subject_address, rpc_call=None, limit=20):
    """Chave Ed25519 mestra do titular pelo ``SigningPubKey`` de uma transação dele (N09).

    Revisão N05, ponto 5: dispensa o ``*_PUBLIC_KEY`` do ``.env`` quando o titular já
    assinou alguma transação. Só aceita a chave cuja conta derivada é ``subject_address``
    (uma ``RegularKey`` é ignorada). Sem transação Ed25519 do titular, ``None``.
    """
    rpc_call = rpc_call or rpc
    result = rpc_call("account_tx", account=subject_address, ledger_index_min=-1,
                      ledger_index_max=-1, limit=limit, forward=False)
    for item in result.get("transactions") or []:
        tx = item.get("tx_json") or item.get("tx") or {}
        key = str(tx.get("SigningPubKey") or "").upper()
        if tx.get("Account") != subject_address or not key.startswith("ED"):
            continue
        try:
            return holder_key_from_public_key(key, expected_address=subject_address)
        except ValueError:
            continue
    return None


def holder_verify_key(reg, subject_address, role="tomador", public_key=None):
    """Chave Ed25519 do titular: explícita, do DID publicado, do ``account_tx`` ou do ``.env``.

    A chave explícita ou do ``.env`` tem de ser a da conta ``subject_address`` (revisão
    N05, ponto 5): senão a VC seria cifrada para outra conta. N09: antes do ``.env``, tenta
    o ``SigningPubKey`` de uma transação do próprio titular (``holder_key_from_account_tx``).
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
    try:
        key = holder_key_from_account_tx(subject_address)
    except Exception:  # noqa: BLE001 - nó sem account_tx: segue para o .env
        key = None
    if key is not None:
        return key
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


def _challenge_digest(challenge):
    import hashlib
    return hashlib.sha256(str(challenge).encode("utf-8")).hexdigest()


def challenge_used(challenge, path=None):
    """N09 (revisão N05, ponto 8): desafio já consumido por uma VP aceita?"""
    path = path or USED_CHALLENGES_FILE
    if not path.exists():
        return False
    return _challenge_digest(challenge) in set(json.loads(path.read_text(encoding="utf-8")))


def consume_challenge(challenge, path=None):
    """Registra o desafio (sha256) como consumido; a VP reapresentada depois é recusada."""
    path = path or USED_CHALLENGES_FILE
    used = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    digest = _challenge_digest(challenge)
    if digest not in used:
        used.append(digest)
        path.write_text(json.dumps(used, indent=0), encoding="utf-8")
