"""Fluxo off-chain do Pistis ligado ao ledger: DID on-chain (XLS-40) e IPFS (N05).

Funções usadas pelos scripts manuais (``tests/emissor_de_credenciais``,
``tests/tomador``, ``tests/loan_broker``), pela aplicação (``src/pistis/application``)
e pela bateria (``tests/cenarios``). Os três papéis:

- **Emissor de Credenciais** (``prepare_issuance``): garante o próprio DID publicado
  (``ensure_did``, com a metodologia no armazenamento e o ``digestMultibase`` no
  serviço ``CreditMethodology``), emite a VC, cifra-a para o titular, grava o texto
  cifrado no armazenamento (``store.put``) e devolve os campos ``URI`` e
  ``Expiration`` (= ``validUntil`` da VC) do ``CredentialCreate``.
- **Tomador** (``ensure_did`` ao aceitar; ``holder_presentation`` na originação):
  lê o ``URI`` da própria Credential no ledger, decifra a VC e gera a VP com o
  ``challenge`` do Loan Broker e ``domain`` = ``VaultID``. O canal da VP é off-chain
  (arquivo, nos scripts; proposta local, na aplicação).
- **Loan Broker** (``broker_verify``): antes de assinar o ``LoanSet``, verifica a VP
  com o DID do emissor, o DID do titular e a Credential lidos **no mesmo ledger
  validado**, e devolve a trilha de auditoria (ledger, objetos DID, metodologia).

Isto é verificação off-chain do Loan Broker (parte do *underwriting*). A imposição
continua sendo do protocolo: o ``LoanSet`` com ``VaultID`` é aceito ou rejeitado pelo
``PistisLending`` conforme a Credential do Tomador e o ``BorrowerDomainID`` do Vault,
sem consultar DIDs nem a VP. Um Loan Broker que pule ``broker_verify`` ainda é barrado
pelo ledger se o Tomador não tiver credencial válida, mas o ledger não impede que ele
origine para quem tem a credencial e não tem DID (ver o cenário P05 da bateria).
"""

import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .did import Identity, account_of
from .did_xrpl import (
    DIDNotFound, DIDResolutionError, bounded_get, digest_multibase, methodology_service,
    publish_methodology, resolve_methodology_with_metadata,
)
from .storage import decrypt_from_holder, encrypt_for_holder, uri_hex
from .vc import (
    LSF_ACCEPTED, VerificationError, canonical, create_presentation, issue_credit_eligibility,
    verify_presentation_on_ledger, xrpl_expiration,
)

DEFAULT_VALIDITY_DAYS = 180
MAX_CREDENTIAL_DOCUMENT_BYTES = 64 * 1024


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def identity_for(wallet, network):
    """``Identity`` da conta (a chave do DID é a da conta; exige Ed25519)."""
    return Identity.from_seed(wallet.seed, network)


def new_challenge():
    return secrets.token_hex(16)


# --- DIDs -------------------------------------------------------------------------------------

def ensure_did(registry, identity, wallet, methodology=None, methodology_digest=None):
    """Publica o DID da conta se ele não existir ou diferir do documento esperado.

    Devolve ``{"did", "publicado", ...}``; com ``publicado=False`` o DID já estava no
    ledger validado com o mesmo documento (nenhuma transação). Um DID existente que
    não resolve (documento ausente ou adulterado) é republicado.
    """
    document = identity.did_document(methodology, methodology_digest=methodology_digest)
    try:
        if registry.resolve(identity.did) == document:
            return {"did": identity.did, "publicado": False}
    except DIDNotFound:
        pass
    except DIDResolutionError as exc:  # documento indisponível ou inconsistente
        out = registry.publish(document, wallet)
        return {**out, "publicado": True, "motivo": f"republicado: {exc}"}
    return {**registry.publish(document, wallet), "publicado": True}


def ensure_issuer_did(registry, identity, wallet, methodology):
    """Grava a metodologia (documento JSON) e garante o DID do Emissor apontando para ela."""
    uri = publish_methodology(registry.store, methodology)
    digest = digest_multibase(canonical(methodology))
    out = ensure_did(registry, identity, wallet, uri, methodology_digest=digest)
    return {**out, "methodology_uri": uri, "methodology_digest": digest}


# --- Emissor ----------------------------------------------------------------------------------

def prepare_issuance(store, issuer, holder_did, holder_verify_key, credential_type, claims,
                     valid_from=None, valid_until=None, validity_days=DEFAULT_VALIDITY_DAYS):
    """VC emitida, cifrada para o titular e gravada; campos do ``CredentialCreate``.

    ``holder_verify_key``: chave Ed25519 pública do titular (a mesma da conta XRPL).
    Devolve ``{"vc", "ciphertext", "uri", "fields": {"URI", "Expiration"}}``.
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    valid_from = valid_from or iso(now)
    valid_until = valid_until or iso(now + timedelta(days=validity_days))
    vc = issue_credit_eligibility(issuer, holder_did, credential_type, claims, valid_from,
                                  valid_until)
    ciphertext = encrypt_for_holder(vc, holder_verify_key)
    uri = store.put(ciphertext)
    return {"vc": vc, "ciphertext": ciphertext, "uri": uri, "uri_bytes": len(uri.encode()),
            "fields": {"URI": uri_hex(uri), "Expiration": xrpl_expiration(vc)}}


def holder_key_from_public_key(public_key_hex, expected_address=None):
    """Chave Ed25519 do titular a partir do ``SigningPubKey``/``public_key`` (``ED...``).

    Com ``expected_address``, exige que a chave seja a da conta (``derive_classic_address``):
    uma chave de outra conta cifraria a VC para quem não é o ``Subject``.
    """
    from nacl.signing import VerifyKey
    value = public_key_hex.upper()
    if not value.startswith("ED") or len(value) != 66:
        raise ValueError("a cifragem para o titular exige conta Ed25519 (chave pública ED...)")
    if expected_address is not None:
        from xrpl.core.keypairs import derive_classic_address
        if derive_classic_address(value) != expected_address:
            raise ValueError(f"a chave pública informada não é da conta {expected_address}")
    return VerifyKey(bytes.fromhex(value[2:]))


# --- Tomador ----------------------------------------------------------------------------------

def credential_uri(node):
    if not node or not node.get("URI"):
        raise VerificationError("Credential sem URI (emitida sem a camada off-chain)")
    try:
        return bytes.fromhex(node["URI"]).decode("ascii")
    except ValueError as exc:
        raise VerificationError("URI da Credential mal formado") from exc


def read_credential(store, node, holder):
    """VC em claro: texto cifrado pelo ``URI`` da Credential e decifrado pelo titular."""
    uri = credential_uri(node)
    ciphertext = bounded_get(store, uri, MAX_CREDENTIAL_DOCUMENT_BYTES)
    return decrypt_from_holder(ciphertext, holder.signing_key), uri


def holder_presentation(store, node, holder, challenge, domain):
    """VP do Tomador para o Loan Broker (``domain`` = ``VaultID``)."""
    vc, uri = read_credential(store, node, holder)
    return create_presentation(vc, holder, challenge, domain), uri


# --- Loan Broker ------------------------------------------------------------------------------

def validated_ledger(rpc):
    result = rpc("ledger", ledger_index="validated")
    ledger = result.get("ledger") or {}
    if "ledger_index" not in ledger:
        raise VerificationError(f"ledger validado indisponível: {result.get('error')}")
    return int(ledger["ledger_index"])


def _entry(rpc, index, ledger_index):
    return rpc("ledger_entry", index=index, ledger_index=ledger_index).get("node")


def _credential_valid(node, close_time):
    if not node or not int(node.get("Flags", 0)) & LSF_ACCEPTED:
        return False
    expiration = node.get("Expiration")
    return expiration is None or not int(close_time) > int(expiration)


def borrower_policy(rpc, vault_id, holder_account, credential, ledger_index, close_time):
    """Confere a VC contra a política de Tomadores do Vault (``BorrowerDomainID``).

    No ledger ``ledger_index``: lê o Vault e o domínio de Tomadores e exige que o par
    (``Issuer``, ``CredentialType``) da Credential da VC esteja nos
    ``AcceptedCredentials``. Exige também que esse seja o par que o ``PistisLending``
    gravaria no ``Loan`` (RF07): com credenciais válidas de mais de um par aceito, o
    ledger registra o **primeiro** da ordem persistida do domínio (cenário A02); se o
    Tomador tiver credencial válida de um par anterior ao da VC, o ``Loan`` não
    corresponderia à VC avaliada e a verificação recusa.
    """
    vault = _entry(rpc, vault_id, ledger_index)
    if not vault or vault.get("LedgerEntryType") != "Vault":
        raise VerificationError(f"Vault {vault_id} ausente no ledger {ledger_index}")
    domain_id = vault.get("BorrowerDomainID")
    if not domain_id:
        raise VerificationError("Vault sem BorrowerDomainID: não há política de Tomadores "
                                "imposta pelo protocolo para conferir a VC")
    domain = _entry(rpc, domain_id, ledger_index)
    if not domain or domain.get("LedgerEntryType") != "PermissionedDomain":
        raise VerificationError(f"domínio de Tomadores {domain_id} ausente no ledger "
                                f"{ledger_index}")
    pairs = [(c["Credential"]["Issuer"], str(c["Credential"]["CredentialType"]).upper())
             for c in domain.get("AcceptedCredentials") or []]
    pair = (credential["Issuer"], str(credential["CredentialType"]).upper())
    if pair not in pairs:
        raise VerificationError("par (Issuer, CredentialType) da VC fora do domínio de "
                                "Tomadores do Vault")
    for issuer, ctype in pairs[:pairs.index(pair)]:
        result = rpc("ledger_entry", credential={"subject": holder_account, "issuer": issuer,
                                                 "credential_type": ctype},
                     ledger_index=ledger_index)
        if _credential_valid(result.get("node"), close_time):
            raise VerificationError(
                "o Tomador tem credencial válida de um par anterior do domínio "
                f"({issuer}, {ctype}); o PistisLending gravaria esse par no Loan, e não o "
                "da VC apresentada")
    return {"VaultID": vault_id, "BorrowerDomainID": domain_id,
            "par_da_VC": {"Issuer": pair[0], "CredentialType": pair[1]},
            "posicao_no_dominio": pairs.index(pair), "pares_no_dominio": len(pairs),
            "par_que_o_Loan_registrara": {"Issuer": pair[0], "CredentialType": pair[1]}}


def check_terms(subject, terms):
    """Confere as cláusulas do ``LoanSet`` contra a avaliação da VC (limite e prazo).

    ``terms``: ``PrincipalRequested`` (drops), ``PaymentInterval`` (s) e
    ``PaymentTotal``. Só limite em XRP (os Vaults da PoC são de XRP).
    """
    limit = subject.get("recommendedLimit") or {}
    if limit.get("currency") != "XRP":
        raise VerificationError("limite recomendado da VC fora de XRP: não comparável")
    max_drops = int(Decimal(str(limit["value"])) * 1_000_000)
    principal = int(terms["PrincipalRequested"])
    if principal > max_drops:
        raise VerificationError(f"principal ({principal} drops) acima do limite recomendado "
                                f"da VC ({max_drops} drops)")
    term_s = int(terms["PaymentInterval"]) * int(terms["PaymentTotal"])
    max_days = subject.get("maxTermDays")
    if max_days is not None and term_s > int(max_days) * 86400:
        raise VerificationError(f"prazo ({term_s} s) acima do máximo da VC ({max_days} dias)")
    return {"principal_drops": principal, "limite_drops": max_drops, "prazo_s": term_s,
            "prazo_max_dias": max_days, "conforme": True}


def broker_verify(vp, registry, challenge, domain, rpc, ledger_index=None,
                  require_methodology_match=True, counterparty=None,
                  check_vault_policy=False, terms=None):
    """Verificação off-chain do Loan Broker antes de assinar o ``LoanSet``.

    Lê, no mesmo ledger validado (``ledger_index``; padrão: o último validado), a
    Credential (existência, aceite, expiração), o DID do emissor e o do titular, e
    confere a VP (``challenge``, ``domain``, provas). Com
    ``require_methodology_match``, o claim ``methodology`` da VC tem de ser o
    ``serviceEndpoint`` do serviço ``CreditMethodology`` do DID do emissor, e a
    metodologia é baixada e conferida pelo ``digestMultibase``.

    Amarração à transação que será assinada (revisão N05, ponto 2):

    - ``counterparty``: a conta do titular da VP tem de ser o ``Counterparty`` do
      ``LoanSet``;
    - ``check_vault_policy``: ``domain`` é o ``VaultID``; o par da VC tem de estar no
      domínio de Tomadores do Vault e ser o par que o ``Loan`` registrará
      (``borrower_policy``), lidos no mesmo ledger;
    - ``terms``: cláusulas do ``LoanSet`` (principal e prazo) dentro do limite e do
      prazo máximo da VC (``check_terms``).

    O ``challenge`` deve ser gerado pelo Loan Broker e usado uma vez: esta função não
    guarda os desafios consumidos; a proteção contra repetição é de quem chama (nos
    scripts, ``prepare_loan`` apaga o desafio depois do uso).

    Lança ``VerificationError`` se algo falhar; devolve a trilha de auditoria. Não é
    imposição de protocolo (ver o cabeçalho do módulo).
    """
    index = validated_ledger(rpc) if ledger_index is None else int(ledger_index)
    pinned = registry.at_ledger(index)
    reading = verify_presentation_on_ledger(vp, pinned, challenge, domain, rpc,
                                            ledger_index=index)
    holder_account = account_of(vp["holder"])
    if counterparty is not None and holder_account != counterparty:
        raise VerificationError("titular da VP não é o Counterparty (Tomador) do LoanSet")
    policy = None
    if check_vault_policy:
        policy = borrower_policy(rpc, domain, holder_account, reading["credential"],
                                 reading["ledger_index"], reading["close_time"])
    clauses = check_terms(reading["credentialSubject"], terms) if terms is not None else None
    vc = vp["verifiableCredential"][0]
    try:
        issuer = pinned.resolve_with_metadata(vc["issuer"])
        holder = pinned.resolve_with_metadata(vp["holder"])
    except DIDResolutionError as exc:  # já resolvidos na verificação; não deve ocorrer
        raise VerificationError(f"DID indisponível no ledger {index}: {exc}") from exc
    methodology = None
    service = methodology_service(issuer["didDocument"])
    claim = reading["credentialSubject"].get("methodology")
    if require_methodology_match:
        if not service or service.get("serviceEndpoint") != claim:
            raise VerificationError("metodologia da VC difere do serviço CreditMethodology "
                                    "do DID do emissor")
        try:
            meta = resolve_methodology_with_metadata(pinned, vc["issuer"],
                                                     document=issuer["didDocument"])
        except Exception as exc:  # noqa: BLE001
            raise VerificationError(f"metodologia do emissor indisponível: {exc}") from exc
        methodology = {k: meta[k] for k in ("uri", "bytes", "digestMultibase",
                                            "digest_conferido")}
        methodology["tipo"] = meta["document"].get("type")

    def did_meta(res):
        m = res["didDocumentMetadata"]
        return {"did": res["didDocument"]["id"], "uri": m["uri"], "sha256": m["sha256"],
                "objeto_DID": m["ledgerObject"], "PreviousTxnID": m["previousTxnID"],
                "ledger_index": m["ledger_index"]}

    return {
        "aceita": True, "credentialSubject": reading["credentialSubject"],
        "ledger_index": reading["ledger_index"], "ledger_hash": reading["ledger_hash"],
        "close_time": reading["close_time"], "credential_index": reading["credential_index"],
        "Credential": {k: reading["credential"].get(k) for k in
                       ("Issuer", "Subject", "CredentialType", "Flags", "Expiration", "URI")},
        "did_emissor": did_meta(issuer), "did_titular": did_meta(holder),
        "metodologia": methodology, "metodologia_da_VC": claim,
        "challenge": challenge, "domain": domain,
        "conta_titular": holder_account, "Counterparty": counterparty,
        "politica_do_Vault": policy, "clausulas": clauses,
        "nota": "verificação off-chain do Loan Broker (underwriting); a imposição é do "
                "PistisLending no LoanSet, que não consulta DIDs nem a VP",
    }


def broker_check(vp, registry, challenge, domain, rpc, **kwargs):
    """``broker_verify`` que devolve ``{"aceita": False, "motivo"}`` em vez de lançar."""
    try:
        return broker_verify(vp, registry, challenge, domain, rpc, **kwargs)
    except VerificationError as exc:
        cause = exc.__cause__
        motivo = str(exc) + (f" <- {type(cause).__name__}: {cause}" if cause else "")
        return {"aceita": False, "motivo": motivo, "erro": type(exc).__name__,
                "causa": type(cause).__name__ if cause else None}


__all__ = ["ensure_did", "ensure_issuer_did", "prepare_issuance", "holder_presentation",
           "read_credential", "credential_uri", "broker_verify", "broker_check",
           "new_challenge", "identity_for", "holder_key_from_public_key", "validated_ledger",
           "borrower_policy", "check_terms"]
