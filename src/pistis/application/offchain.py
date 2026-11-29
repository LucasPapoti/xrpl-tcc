"""Camada off-chain na aplicação (N05): DID on-chain e VC com URI, sob demanda.

Ligada por ``PISTIS_OFFCHAIN=1`` no ``.env`` ou por ``offchain=1`` nos valores da
operação (``sem_uri=1`` desliga). Desligada, a aplicação mantém o comportamento
anterior (``CredentialCreate`` só com ``Subject``/``CredentialType``/``Expiration``).

- Emissor (``issue_credential``): garante o DID do Emissor (com a metodologia de
  ``credential_issuer/metodologia.json`` no armazenamento), emite a VC, cifra-a para o
  Tomador e preenche ``URI`` e ``Expiration`` (= ``validUntil`` da VC). Só para
  credenciais de Tomador (a VC é de elegibilidade de crédito).
- Tomador (``accept_credential``): publica o próprio DID depois do aceite.

A chave do titular para a cifragem vem do DID do titular, se já publicado; senão, da
conta do papel no ``.env`` (nesta PoC a aplicação local guarda as contas de todos os
papéis). As contas precisam ser Ed25519. A VP do Tomador e a verificação do Loan
Broker estão nos scripts e na bateria (``src/pistis/offchain/flow.py``); o canal de
propostas da interface ainda não transporta a VP.

Limites da PoC (revisão N05, ponto 7): o Loan Broker da aplicação assina o ``LoanSet``
sem verificar VP; a ``expiration`` do formulário não vale com a camada ligada (vale o
``validUntil`` da VC, e a resposta traz ``expiration_informada_ignorada``); se o
``DIDSet`` do Tomador falhar depois do aceite, a resposta traz ``did.erro`` sem perder o
aceite; um ``CredentialCreate`` que falhe depois do ``put`` deixa a VC cifrada gravada
(fixada, no IPFS) sem uso, como o pin órfão do ``DIDSet`` (N04, ponto 13).
"""

import json
import os
from pathlib import Path

from src.pistis.infrastructure.config import settings

METHODOLOGY_FILE = Path(__file__).resolve().parent / "credential_issuer" / "metodologia.json"
DEFAULT_CAS_ROOT = settings.PROJECT_DIR / "src" / "pistis" / "application" / "cas"
TRUE = ("1", "true", "on", "sim", "yes")
# Avaliação fictícia da PoC; "methodology" passa a ser o URI publicado no DID do Emissor.
CLAIMS = {"riskClass": "B", "recommendedLimit": {"value": "250000", "currency": "XRP"},
          "maxTermDays": 180, "assessmentDate": "2026-11-20"}


def enabled(values):
    if str(values.get("sem_uri") or "").lower() in TRUE:
        return False
    flag = values.get("offchain")
    if flag is None or flag == "":
        flag = os.getenv("PISTIS_OFFCHAIN", "")
    return str(flag).lower() in TRUE


def registry(ctx):
    from src.pistis.offchain import RpcLedger, XrplDIDRegistry, make_store
    from src.pistis.offchain.did import network_for_profile
    network = network_for_profile(ctx.ledger.rpc("server_info")["info"])  # N09: rede do perfil
    store = make_store(default_root=DEFAULT_CAS_ROOT, base_dir=settings.PROJECT_DIR)
    return XrplDIDRegistry(RpcLedger.from_infrastructure(ctx.ledger), store, network)


def _holder_key(reg, ctx, role, subject):
    from src.pistis.offchain import DIDResolutionError, did_for
    from src.pistis.offchain.did import verify_key_from_multibase
    from src.pistis.offchain.flow import holder_key_from_public_key
    try:
        document = reg.resolve(did_for(subject, reg.network))
        return verify_key_from_multibase(document["verificationMethod"][0]["publicKeyMultibase"])
    except (DIDResolutionError, KeyError, IndexError):
        pass
    holder = ctx.wallet(role)
    if holder.address != subject:
        raise ValueError("Chave do titular desconhecida: o titular precisa publicar o DID.")
    return holder_key_from_public_key(holder.public_key)


def issuance_fields(ctx, role, subject, credential_type):
    """Campos ``URI``/``Expiration`` do ``CredentialCreate`` e o resumo da emissão."""
    from src.pistis.offchain import did_for
    from src.pistis.offchain.flow import ensure_issuer_did, identity_for, prepare_issuance
    reg = registry(ctx)
    issuer_wallet = ctx.wallet("credential_issuer")
    try:
        issuer = identity_for(issuer_wallet, reg.network)
    except ValueError:
        raise ValueError("A camada off-chain exige conta Ed25519 para o Emissor.") from None
    methodology = json.loads(METHODOLOGY_FILE.read_text(encoding="utf-8"))
    did = ensure_issuer_did(reg, issuer, issuer_wallet, methodology)
    out = prepare_issuance(reg.store, issuer, did_for(subject, reg.network),
                           _holder_key(reg, ctx, role, subject), credential_type,
                           {**CLAIMS, "methodology": did["methodology_uri"]})
    summary = {"issuer_did": did["did"], "issuer_did_published": did["publicado"],
               "uri": out["uri"], "expiration": out["fields"]["Expiration"]}
    return out["fields"], summary


def publish_holder_did(ctx, role):
    from src.pistis.offchain.flow import ensure_did, identity_for
    reg = registry(ctx)
    holder = ctx.wallet(role)
    try:
        identity = identity_for(holder, reg.network)
    except ValueError:
        raise ValueError("A camada off-chain exige conta Ed25519 para o titular.") from None
    out = ensure_did(reg, identity, holder)
    return {"did": out["did"], "published": out["publicado"], "hash": out.get("hash")}
