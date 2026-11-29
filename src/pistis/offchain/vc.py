"""VC de elegibilidade de crédito e VP, com prova Ed25519 simplificada.

A prova imita a estrutura do DataIntegrityProof (eddsa-rdfc-2022): assina-se
sha256(opções da prova) || sha256(documento sem a prova), mas a forma canônica
é JSON ordenado e sem espaços, e não a canonicalização RDF. Por isso o
cryptosuite recebe um nome próprio e não declara conformidade.
"""

import hashlib
import json
from datetime import datetime, timezone

import base58
from xrpl.utils import datetime_to_ripple_time

from .did import account_of, network_of

CRYPTOSUITE = "pistis-eddsa-json-sim"
CONTEXT = ["https://www.w3.org/ns/credentials/v2",
           "https://pistis.example/credentials/v1"]


class VerificationError(Exception):
    pass


def canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def _signing_input(document, options):
    unsigned = {k: v for k, v in document.items() if k != "proof"}
    return (hashlib.sha256(canonical(options)).digest()
            + hashlib.sha256(canonical(unsigned)).digest())


def _sign(document, identity, purpose, created, **extra):
    options = {"type": "DataIntegrityProof", "cryptosuite": CRYPTOSUITE,
               "created": created, "verificationMethod": identity.key_id,
               "proofPurpose": purpose, **extra}
    signature = identity.signing_key.sign(_signing_input(document, options)).signature
    return {**document,
            "proof": {**options,
                      "proofValue": "z" + base58.b58encode(signature).decode()}}


def _verify(document, registry, purpose, controller):
    proof = dict(document.get("proof") or {})
    value = proof.pop("proofValue", "")
    method = proof.get("verificationMethod", "")
    if proof.get("cryptosuite") != CRYPTOSUITE or proof.get("proofPurpose") != purpose:
        raise VerificationError("prova ausente ou de tipo inesperado")
    if method.split("#")[0] != controller:
        raise VerificationError("chave da prova não pertence ao DID esperado")
    try:
        key = registry.verify_key(method, purpose)
    except Exception as exc:  # DID ausente/não resolvido ou chave fora do documento
        raise VerificationError(f"chave de verificação indisponível ({method}): DID "
                                "ausente, não resolvido ou sem essa chave") from exc
    try:
        key.verify(_signing_input(document, proof), base58.b58decode(value[1:]))
    except Exception as exc:
        raise VerificationError(f"assinatura inválida ({method})") from exc
    return proof


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def xrpl_expiration(vc):
    """Expiration de CredentialCreate (época XRPL) igual ao validUntil da VC."""
    return datetime_to_ripple_time(parse_time(vc["validUntil"]))


def issue_credit_eligibility(issuer, subject_did, credential_type, claims,
                             valid_from, valid_until):
    """claims: riskClass, recommendedLimit, maxTermDays, methodology, assessmentDate."""
    vc = {
        "@context": CONTEXT,
        "type": ["VerifiableCredential", "PistisCreditEligibilityCredential"],
        "issuer": issuer.did,
        "validFrom": valid_from,
        "validUntil": valid_until,
        "credentialSubject": {"id": subject_did, **claims},
        "credentialStatus": {
            "type": "PistisXRPLCredentialStatus",
            "statusPurpose": "revocation",
            "credentialType": credential_type,
        },
    }
    return _sign(vc, issuer, "assertionMethod", valid_from)


def create_presentation(vc, holder, challenge, domain, created=None):
    created = created or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    vp = {"@context": [CONTEXT[0]], "type": ["VerifiablePresentation"],
          "holder": holder.did, "verifiableCredential": [vc]}
    return _sign(vp, holder, "authentication", created,
                 challenge=challenge, domain=domain)


LSF_ACCEPTED = 0x00010000  # Credential aceita pelo Subject (CredentialAccept), XLS-70


def check_on_chain_credential(credential, issuer, subject, credential_type_hex,
                              reference_time):
    """Confere o objeto Credential (XLS-70) lido do ledger contra a VC.

    ``credential`` é o ``node`` de ``ledger_entry {"credential": ...}``: tem de ser
    ``LedgerEntryType == "Credential"``, do ``Issuer``/``Subject``/``CredentialType``
    esperados, aceito (``Flags & lsfAccepted``) e não expirado. ``reference_time`` é
    o horário de referência em segundos da época XRPL. O ledger considera a
    Credential expirada quando o ``close_time`` passa do ``Expiration``
    (``closeTime > Expiration``), e aqui vale a mesma regra.
    """
    if not isinstance(credential, dict) or not credential:
        raise VerificationError("Credential on-chain obrigatória para verificar a VP")
    if credential.get("LedgerEntryType") != "Credential":
        raise VerificationError("objeto informado não é uma Credential on-chain "
                                f"(LedgerEntryType={credential.get('LedgerEntryType')!r})")
    if (credential.get("Issuer") != issuer or credential.get("Subject") != subject
            or str(credential.get("CredentialType", "")).upper() != credential_type_hex.upper()):
        raise VerificationError("VC não corresponde à Credential on-chain")
    if not int(credential.get("Flags", 0)) & LSF_ACCEPTED:
        raise VerificationError("Credential on-chain não aceita pelo titular (sem lsfAccepted)")
    expiration = credential.get("Expiration")
    if expiration is not None and int(reference_time) > int(expiration):
        raise VerificationError("Credential on-chain expirada (Expiration anterior ao "
                                "horário de referência)")


def verify_presentation(vp, registry, challenge, domain, credential, now=None,
                        ledger_time=None):
    """Verificação do Loan Broker; devolve o credentialSubject se tudo conferir.

    credential: o objeto Credential on-chain (XLS-70), isto é, o ``node`` de
    ``ledger_entry {"credential"}`` no ledger validado, com ``LedgerEntryType``,
    ``Issuer``, ``Subject``, ``CredentialType`` (hex), ``Flags`` e, se houver,
    ``Expiration``. É obrigatória (N04): sem ela o método recusa, pois aceitaria a
    VC de qualquer emissor com DID resolvível. Confere-se (``check_on_chain_credential``):

    - a conta do DID do emissor (``account_of``) é o ``Issuer``, a do titular é o
      ``Subject`` e o ``credentialType`` da VC é o ``CredentialType``; os dois DIDs
      são da mesma rede; com o ``XrplDIDRegistry`` o DID resolvido é o objeto ``DID``
      do diretório dessa mesma conta;
    - a Credential foi aceita (``lsfAccepted``) e não está expirada no horário de
      referência: ``ledger_time`` (``close_time`` do ledger validado em que ela foi
      lida, época XRPL) ou, sem ele, ``now``.

    A **existência** da Credential no ledger validado (isto é, que não foi revogada
    por ``CredentialDelete``) é garantida por quem obteve o ``node``: use
    ``verify_presentation_on_ledger``, que o busca com ``fetch_credential``. Um dict
    montado à mão (como no ``demo.py``, que roda sem nó) só exercita a
    correspondência. No fluxo on-chain, o ``LoanSet`` (``PistisLending``) volta a
    exigir a Credential.
    """
    if not credential:
        raise VerificationError("Credential on-chain obrigatória para verificar a VP")
    proof = _verify(vp, registry, "authentication", vp.get("holder"))
    if proof.get("challenge") != challenge or proof.get("domain") != domain:
        raise VerificationError("desafio ou domínio da VP não confere")
    credentials = vp.get("verifiableCredential") or []
    if len(credentials) != 1:
        raise VerificationError("a VP deve conter exatamente uma VC")
    vc = credentials[0]
    _verify(vc, registry, "assertionMethod", vc.get("issuer"))
    now = now or datetime.now(timezone.utc)
    if not parse_time(vc["validFrom"]) <= now < parse_time(vc["validUntil"]):
        raise VerificationError("VC fora do período de validade")
    subject = vc["credentialSubject"]
    if subject.get("id") != vp["holder"]:
        raise VerificationError("titular da VP difere do sujeito da VC")
    if network_of(vc["issuer"]) != network_of(subject["id"]):
        raise VerificationError("DIDs do emissor e do titular são de redes diferentes")
    expected_type = vc["credentialStatus"]["credentialType"].encode().hex()
    reference = ledger_time if ledger_time is not None else datetime_to_ripple_time(now)
    check_on_chain_credential(credential, account_of(vc["issuer"]), account_of(subject["id"]),
                              expected_type, reference)
    return subject


def fetch_credential(rpc, subject, issuer, credential_type_hex, ledger_index="validated"):
    """Lê a Credential (XLS-70) e o ``close_time`` do ledger em que foi lida.

    ``rpc(method, **params) -> result`` (``tests.utils.common.rpc``,
    ``RpcLedger.rpc``). Devolve ``{"node", "index", "ledger_index", "ledger_hash",
    "close_time"}``. Sem objeto (nunca criada ou revogada por ``CredentialDelete``)
    lança ``VerificationError``; com ``ledger_index="validated"`` exige
    ``validated: true``.
    """
    result = rpc("ledger_entry", credential={"subject": subject, "issuer": issuer,
                                             "credential_type": credential_type_hex},
                 ledger_index=ledger_index)
    if result.get("error") == "entryNotFound":
        raise VerificationError("Credential ausente no ledger (não emitida ou revogada)")
    if result.get("error") or not result.get("node"):
        raise VerificationError(f"falha ao ler a Credential: {result.get('error')}")
    if ledger_index == "validated" and not result.get("validated"):
        raise VerificationError("Credential lida de um ledger não validado")
    ledger = rpc("ledger", ledger_index=result["ledger_index"]).get("ledger") or {}
    if "close_time" not in ledger:
        raise VerificationError(f"close_time do ledger {result['ledger_index']} indisponível")
    return {"node": result["node"], "index": result.get("index"),
            "ledger_index": result["ledger_index"], "ledger_hash": result.get("ledger_hash"),
            "close_time": int(ledger["close_time"])}


def verify_presentation_on_ledger(vp, registry, challenge, domain, rpc, now=None,
                                  ledger_index="validated"):
    """``verify_presentation`` com a Credential buscada no ledger validado.

    Os campos usados para localizar a Credential (emissor, titular e tipo) vêm da
    VC apresentada, mas só servem de chave de busca: o ``node`` obtido passa por
    ``check_on_chain_credential`` e a VC pelas provas. A expiração é conferida contra
    o ``close_time`` desse ledger. Devolve o ``credentialSubject`` e o ledger usado
    (``ledger_index``/``ledger_hash``), para a trilha de auditoria (RNF03).
    ``ledger_index`` fixo (N05) lê a Credential num ledger validado determinado; para
    ler os DIDs no mesmo ledger, passe ``registry.at_ledger(ledger_index)``.
    """
    try:
        vc = (vp.get("verifiableCredential") or [None])[0]
        issuer = account_of(vc["issuer"])
        subject = account_of(vc["credentialSubject"]["id"])
        ctype = vc["credentialStatus"]["credentialType"].encode().hex().upper()
    except (TypeError, KeyError, ValueError, AttributeError) as exc:
        raise VerificationError("VP sem VC utilizável para localizar a Credential") from exc
    fetched = fetch_credential(rpc, subject, issuer, ctype, ledger_index=ledger_index)
    credential_subject = verify_presentation(vp, registry, challenge, domain, fetched["node"],
                                             now=now, ledger_time=fetched["close_time"])
    return {"credentialSubject": credential_subject, "credential": fetched["node"],
            "credential_index": fetched["index"], "ledger_index": fetched["ledger_index"],
            "ledger_hash": fetched["ledger_hash"], "close_time": fetched["close_time"]}
