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

from .did import account_of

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


def verify_presentation(vp, registry, challenge, domain, credential=None, now=None):
    """Verificação do Loan Broker; devolve o credentialSubject se tudo conferir.

    credential: campos da Credential on-chain ({"Issuer", "Subject",
    "CredentialType" em hex}), para a correspondência VC x XLS-70.
    """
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
    if credential is not None:
        expected_type = vc["credentialStatus"]["credentialType"].encode().hex()
        if (account_of(vc["issuer"]) != credential["Issuer"]
                or account_of(subject["id"]) != credential["Subject"]
                or expected_type.upper() != credential["CredentialType"].upper()):
            raise VerificationError("VC não corresponde à Credential on-chain")
    return subject
