"""Camada off-chain SIMULADA do Pistis (DID, VC, VP e armazenamento cifrado).

Tudo aqui roda localmente, sem nó XRPL:
- o documento DID é gerado e resolvido de um registro JSON local; NÃO é um
  objeto DID (XLS-40) no ledger. O amendment DID está habilitado no nó local
  desde a N01 (DIDSet/DIDDelete validados), mas esta camada ainda não o usa;
  a migração para o ledger é das tarefas N04/N05;
- a prova das VCs/VPs é uma simplificação do DataIntegrityProof
  eddsa-rdfc-2022 (Ed25519 sobre JSON canônico ordenado, sem canonicalização
  RDF);
- o armazenamento padrão (``PISTIS_STORE=cas``) é local e endereçado por
  conteúdo (sha256 do texto cifrado) e faz as vezes do IPFS; com
  ``PISTIS_STORE=ipfs`` (N03) os documentos cifrados vão para um nó IPFS real
  (kubo, ``IPFS_API``) pelo ``IpfsStore``, com a mesma interface put/get.
"""

from .did import Identity, LocalDIDRegistry, did_for
from .ipfs import IpfsError, IpfsIntegrityError, IpfsStore, IpfsTimeout, IpfsUnavailable
from .storage import ContentStore, decrypt_from_holder, encrypt_for_holder, make_store
from .vc import (
    VerificationError, create_presentation, issue_credit_eligibility,
    verify_presentation,
)

__all__ = [
    "Identity", "LocalDIDRegistry", "did_for", "ContentStore", "IpfsStore",
    "IpfsError", "IpfsUnavailable", "IpfsTimeout", "IpfsIntegrityError", "make_store",
    "encrypt_for_holder", "decrypt_from_holder", "VerificationError",
    "issue_credit_eligibility", "create_presentation", "verify_presentation",
]
