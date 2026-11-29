"""Camada off-chain do Pistis (DID, VC, VP e armazenamento cifrado).

- DID: ``XrplDIDRegistry`` (N04, ``did_xrpl.py``) publica o documento DID no
  armazenamento (IPFS) e o ancora num objeto ``DID`` (XLS-40) da própria conta
  (``DIDSet`` com ``URI`` e o sha256 do documento em ``Data``); ``resolve`` lê do
  ledger validado. O ``LocalDIDRegistry`` (registro JSON local, sem ledger) segue
  para os testes offline e para a bateria antiga até a N05 migrar o fluxo.
  Identificadores ``did:xrpl:<network-id>:<conta>`` (convenção em ``did.py``);
- a prova das VCs/VPs é uma simplificação do DataIntegrityProof
  eddsa-rdfc-2022 (Ed25519 sobre JSON canônico ordenado, sem canonicalização
  RDF); ``verify_presentation`` exige o objeto Credential on-chain (XLS-70):
  correspondência, ``lsfAccepted`` e ``Expiration``;
  ``verify_presentation_on_ledger`` busca esse objeto no ledger validado;
- o armazenamento padrão (``PISTIS_STORE=cas``) é local e endereçado por
  conteúdo (sha256 do texto cifrado) e faz as vezes do IPFS; com
  ``PISTIS_STORE=ipfs`` (N03) os documentos vão para um nó IPFS real
  (kubo, ``IPFS_API``) pelo ``IpfsStore``, com a mesma interface put/get;
- ``flow.py`` (N05) junta as peças no fluxo dos papéis: o Emissor publica o DID e
  emite com ``URI``/``Expiration``, o Tomador publica o DID e gera a VP
  (``domain`` = ``VaultID``) e o Loan Broker verifica a VP antes do ``LoanSet``
  (verificação off-chain; a imposição é do ``PistisLending``).
"""

from .did import Identity, LocalDIDRegistry, account_of, did_for, network_label, parse_did
from .did_xrpl import (
    DIDIntegrityError, DIDNotFound, DIDPublishError, DIDResolutionError, RpcLedger,
    XrplDIDRegistry, digest_multibase, publish_methodology, resolve_methodology,
    resolve_methodology_with_metadata,
)
from .ipfs import IpfsError, IpfsIntegrityError, IpfsStore, IpfsTimeout, IpfsUnavailable
from .storage import ContentStore, decrypt_from_holder, encrypt_for_holder, make_store
from .vc import (
    LSF_ACCEPTED, VerificationError, check_on_chain_credential, create_presentation,
    fetch_credential, issue_credit_eligibility, verify_presentation,
    verify_presentation_on_ledger,
)

__all__ = [
    "Identity", "LocalDIDRegistry", "did_for", "account_of", "parse_did", "network_label",
    "XrplDIDRegistry", "RpcLedger", "DIDResolutionError", "DIDNotFound",
    "DIDIntegrityError", "DIDPublishError", "publish_methodology", "resolve_methodology",
    "ContentStore", "IpfsStore",
    "IpfsError", "IpfsUnavailable", "IpfsTimeout", "IpfsIntegrityError", "make_store",
    "encrypt_for_holder", "decrypt_from_holder", "VerificationError",
    "issue_credit_eligibility", "create_presentation", "verify_presentation",
    "verify_presentation_on_ledger", "fetch_credential", "check_on_chain_credential",
    "LSF_ACCEPTED", "digest_multibase", "resolve_methodology_with_metadata",
]
