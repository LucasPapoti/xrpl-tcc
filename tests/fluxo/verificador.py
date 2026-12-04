"""Fluxo ponta a ponta do Verificador no nó local (standalone) com o IPFS local.

    PYTHONPATH=. .venv/Scripts/python.exe -m tests.fluxo.verificador

Pré-requisitos: nó `rippled` do fork em PISTIS_JSON_RPC_URL (padrão http://127.0.0.1:5005), fechando
ledgers, e Kubo em IPFS_API (padrão http://127.0.0.1:5001). O script não sobe nem para nenhum dos dois.

Isolamento: as cinco contas dos papéis são Ed25519 novas, criadas em memória a cada execução, assim como
as chaves X25519 do Depositante e do Tomador; nada do `.env` é usado além de GENESIS_SEED (só assina os
`Payment` de financiamento). Estado, logs, rules.json e politica.json ficam num diretório temporário próprio,
apagado ao fim de uma execução sem falhas (PISTIS_KEEP_TMP=1 o preserva). Seeds e chaves privadas nunca vão
para disco nem para a saída.

As etapas chamam as operações da aplicação pela mesma porta da API (src.pistis.web.api.execute). Só
contornam a aplicação os pontos que o cenário exige: o LoanSet montado e assinado pelas duas partes sem
o gate de subscrição do Loan Broker (S5 e S7) e a Credential emitida direto pelo Emissor (S7).

Cenários:
  S1 preparação: contas, metodologia, lista de status, DIDs, domínios (Verificador como emissor), Vault,
     LoanBroker e cobertura;
  S2 Depositante: pedido, VC, atestação pelo Verificador, aceite e depósito;
  S3 Tomador: pedido, VC, atestação, aceite, VP ao Loan Broker, LoanSet, pagamento e LoanDelete;
  S4 rebaixamento: VC reemitida com limite menor; a antiga é recusada pelo Verificador e pelo Loan Broker;
  S5 revogação: Emissor revoga, sync_attestations apaga a Credential e o ledger recusa o LoanSet;
  S6 Emissor fora da política do Verificador: atestação recusada;
  S7 Credential emitida direto por quem não está no domínio: o ledger recusa o LoanSet.

Evidências: evidence/verificador/<AAAAMMDD-HHMM>/<ID>.json e summary.md (endereços e chaves públicas;
nenhuma seed ou chave privada).
"""

import json
import os
import shutil
import sys
import tempfile
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep

from nacl.public import PrivateKey
from xrpl.constants import CryptoAlgorithm
from xrpl.core.binarycodec import encode
from xrpl.wallet import Wallet

from src.pistis.application import credentials, dids, status_list
from src.pistis.application.common import Context, drops, text_hex
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.storage.json_store import JsonStore
from src.pistis.web import api

PROJECT_DIR = Path(__file__).resolve().parents[2]
EVIDENCE_ROOT = PROJECT_DIR / "evidence" / "verificador"
ROLES = ("emissor_de_credenciais", "verificador", "loan_broker", "depositante", "tomador")
HOLDERS = ("depositante", "tomador")
SLUG = {"emissor_de_credenciais": "emissor-de-credenciais", "verificador": "verificador",
        "loan_broker": "loan-broker", "depositante": "depositante", "tomador": "tomador"}
TYPE_DEP = "PISTIS:DEPOSITOR:v1"
TYPE_A, TYPE_B, TYPE_C = ("PISTIS:CREDIT-ELIG:A:v1", "PISTIS:CREDIT-ELIG:B:v1", "PISTIS:CREDIT-ELIG:C:v1")
CREDIT_TYPES = (TYPE_A, TYPE_B, TYPE_C)
LSF_ACCEPTED = 0x00010000
LOAN_TERMS = {"payment_total": "1", "payment_interval": "86400", "interest_rate": "0"}
# Result keys kept in the evidence; documents (DIDs, receipts, lists) stay on IPFS, referenced by URI.
KEEP = {"hash", "result", "transaction_result", "vc_id", "vc_uri", "receipt_uri", "uri", "cid", "did",
        "did_uri", "did_updated", "loan_id", "status_index", "revoked_previous", "presentation_id", "verifier",
        "subject", "credential_type", "status", "reason", "attester", "vc_issuer", "risk_class",
        "recommended_limit", "max_term_days", "id", "fingerprint", "attestation_result", "already_revoked"}
NESTED = {"request", "proposal", "underwriting", "verification", "replaced_credential", "did_set", "delivered"}


class StepFailed(Exception):
    """An application step that should have succeeded failed: the scenario cannot go on."""


# Evidence ---------------------------------------------------------------------------------------

def utc_now():
    return datetime.now(timezone.utc).isoformat()


def summary_of(result, depth=0):
    if not isinstance(result, dict):
        return result
    kept = {}
    for key, value in result.items():
        if key in NESTED and isinstance(value, dict) and depth < 2:
            nested = summary_of(value, depth + 1)
            if nested:
                kept[key] = nested
        elif key in KEEP and (isinstance(value, (str, int, float, bool)) or value is None
                              or (isinstance(value, list) and all(isinstance(v, str) for v in value))
                              or (key == "recommended_limit" and isinstance(value, dict))):
            kept[key] = value
    return kept


class Scenario:
    def __init__(self, sid, description):
        self.id, self.description = sid, description
        self.steps, self.checks, self.notes, self.objects = [], [], [], {}
        self.error = None
        self.started = utc_now()
        self.finished = None

    def check(self, description, ok, detail=None):
        ok = bool(ok)
        self.checks.append({"descricao": description, "ok": ok, "detalhe": detail})
        print(f"{'PASS' if ok else 'FAIL'} [{self.id}] {description}"
              + ("" if ok or detail is None else f" -> {json.dumps(detail, ensure_ascii=False, default=str)[:400]}"),
              flush=True)
        return ok

    def note(self, text):
        self.notes.append(text)
        print(f"NOTA [{self.id}] {text}", flush=True)

    @property
    def passed(self):
        return self.error is None and bool(self.checks) and all(c["ok"] for c in self.checks)

    def payload(self, accounts):
        return {"id": self.id, "descricao": self.description, "passou": self.passed, "erro": self.error,
                "contas": accounts, "etapas": self.steps, "verificacoes": self.checks, "objetos": self.objects,
                "observacoes": self.notes, "inicio": self.started, "fim": self.finished}


# Flow -------------------------------------------------------------------------------------------

class Flow:
    def __init__(self, root):
        self.root = root
        self.wallets = {role: Wallet.create(algorithm=CryptoAlgorithm.ED25519) for role in ROLES}
        self.extra = {}  # accounts outside the five roles (S6, S7): address and public key only in the evidence
        self.encryption = {role: bytes(PrivateKey.generate()).hex() for role in HOLDERS}
        os.environ.update(role_environment(self.wallets, self.encryption))
        self.rules_file = root / "rules.json"
        self.policy_file = root / "politica.json"
        self.ctx = make_context(root, self.rules_file, self.policy_file)
        self.vcs = {}

    def address(self, role):
        return self.wallets[role].address

    def accounts(self):
        accounts = {role: {"address": w.address, "public_key": w.public_key} for role, w in self.wallets.items()}
        accounts.update({name: {"address": w.address, "public_key": w.public_key} for name, w in self.extra.items()})
        return accounts

    # Application steps --------------------------------------------------------------------------

    def op(self, sc, role, operation, values=None, ctx=None, refused=None):
        """Run an operation of the application (the API's entry point); refused = expected error text."""
        values = dict(values or {})
        entry = {"etapa": f"{role}.{operation}", "valores": dict(values)}
        try:
            result = api.execute(SLUG[role], operation, values, ctx or self.ctx)
        except (ValueError, LedgerError) as exc:
            entry.update(ok=False, erro=str(exc))
            sc.steps.append(entry)
            if refused is None:
                raise StepFailed(f"{role}.{operation}: {exc}") from exc
            sc.check(f"{role}.{operation} recusada ({refused})", refused.lower() in str(exc).lower(), str(exc))
            return exc
        entry.update(ok=True, resultado=summary_of(result))
        sc.steps.append(entry)
        if refused is not None:
            sc.check(f"{role}.{operation} deveria ser recusada ({refused})", False, summary_of(result))
        return result

    def direct(self, sc, label, transaction, wallet):
        """Transaction sent outside the application's use cases (the scenario requires it)."""
        signed = self.ctx.ledger.sign_transaction(transaction, wallet)
        code, tx_hash = self.submit(signed)
        sc.steps.append({"etapa": label, "direta": True, "tipo": transaction["TransactionType"],
                         "conta": wallet.address, "hash": tx_hash, "codigo": code})
        if code != "tesSUCCESS":
            raise StepFailed(f"{label}: {code}")
        return tx_hash

    def submit(self, signed):
        """Submit and wait for the validated result; returns (final code, hash) even for tec codes."""
        result = self.ctx.ledger.rpc("submit", tx_blob=encode(signed))
        engine, tx_hash = result["engine_result"], result["tx_json"]["hash"]
        if not engine.startswith(("tes", "tec", "ter")):
            return engine, tx_hash
        deadline = monotonic() + 60
        while monotonic() < deadline:
            try:
                found = self.ctx.ledger.rpc("tx", transaction=tx_hash)
                if found.get("validated"):
                    return found["meta"]["TransactionResult"], tx_hash
            except LedgerError as exc:
                if str(exc) != "txnNotFound":
                    raise
            sleep(1)
        raise StepFailed(f"transação {tx_hash} não validada em 60 s")

    # Ledger queries -----------------------------------------------------------------------------

    def credential(self, subject, issuer, kind):
        try:
            return self.ctx.ledger.rpc("ledger_entry", credential={"subject": subject, "issuer": issuer,
                                       "credential_type": text_hex(kind)}, ledger_index="validated")["node"]
        except LedgerError as exc:
            if str(exc) == "entryNotFound":
                return None
            raise

    def entry(self, index):
        try:
            return self.ctx.ledger.rpc("ledger_entry", index=index, ledger_index="validated")["node"]
        except LedgerError as exc:
            if str(exc) == "entryNotFound":
                return None
            raise

    def balance(self, account):
        return int(self.ctx.ledger.rpc("account_info", account=account,
                                       ledger_index="validated")["account_data"]["Balance"])

    def loans(self, account):
        return [n["index"] for n in self.ctx.ledger.rpc("account_objects", account=account, type="loan",
                                                        ledger_index="validated")["account_objects"]]

    def receipt_of(self, node):
        uri = bytes.fromhex(node.get("URI", "")).decode("utf-8")
        return uri, dids.ipfs(self.ctx).get_json(uri)

    def attestation(self, vc_id):
        return next((r for r in self.op_quiet("verificador", "list_attestations")["attestations"]
                     if r["vc_id"] == vc_id), None)

    def op_quiet(self, role, operation, values=None, ctx=None):
        return api.execute(SLUG[role], operation, dict(values or {}), ctx or self.ctx)

    def bypass_loan_set(self, sc, label, borrower, principal="50"):
        """LoanSet signed by the Loan Broker and countersigned by the borrower without the underwriting gate."""
        terms = {"TransactionType": "LoanSet", "LoanBrokerID": self.ctx.identifier({}, "loan_broker_id"),
                 "Counterparty": borrower.address, "PrincipalRequested": drops(principal),
                 "PaymentTotal": 1, "PaymentInterval": 86400, "GracePeriod": 3600, "InterestRate": 0,
                 "LoanOriginationFee": "0", "LoanServiceFee": "0", "ClosePaymentFee": "0"}
        signed = self.ctx.ledger.sign_transaction(terms, self.ctx.wallet("loan_broker"))
        signed = self.ctx.ledger.sign_counterparty(signed, borrower, settings.COUNTERPARTY_PREFIX)
        before = {"saldo_tomador_drops": self.balance(borrower.address), "loans_do_tomador": self.loans(borrower.address)}
        code, tx_hash = self.submit(signed)
        after = {"saldo_tomador_drops": self.balance(borrower.address), "loans_do_tomador": self.loans(borrower.address)}
        sc.steps.append({"etapa": label, "direta": True, "tipo": "LoanSet", "conta": signed["Account"],
                         "contraparte": borrower.address, "hash": tx_hash, "codigo": code})
        sc.objects[label] = {"codigo": code, "hash": tx_hash, "antes": before, "depois": after}
        sc.check(f"{label}: ledger recusa com código tec ({code})", code.startswith("tec"), code)
        sc.check(f"{label}: nenhum Loan criado", after["loans_do_tomador"] == before["loans_do_tomador"], after)
        sc.check(f"{label}: principal não transferido ao Tomador",
                 after["saldo_tomador_drops"] == before["saldo_tomador_drops"], {"antes": before, "depois": after})
        return code


def role_environment(wallets, encryption):
    env = {}
    for role, wallet in wallets.items():
        env[settings.ROLE_SEEDS[role]] = wallet.seed
        env[settings.ROLE_ADDRESSES[role]] = wallet.address
    for role, key in encryption.items():
        env[settings.ROLE_ENCRYPTION_KEYS[role]] = key
    return env


@contextmanager
def swapped_environment(values):
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def make_context(root, rules_file, policy_file):
    root.mkdir(parents=True, exist_ok=True)
    ctx = Context(state=JsonStore(root / "state.json"), pending=JsonStore(root / "pending_loan_set.json"),
                  rules_file=rules_file, log_root=root, policy_file=policy_file)
    ctx.data_root = root
    return ctx


# Scenarios --------------------------------------------------------------------------------------

def s1_setup(flow, sc):
    for role in ROLES:
        flow.op(sc, role, "fund_account", {"amount": "10000"})
    for role in ROLES:
        sc.check(f"conta {role} financiada", flow.balance(flow.address(role)) >= 9_000_000_000)

    flow.op(sc, "emissor_de_credenciais", "upload_methodology")
    published = flow.op(sc, "emissor_de_credenciais", "publish_status_list")
    sc.check("lista de status publicada antes do DID (sem DIDSet)", published["did_updated"] is False, summary_of(published))
    policy = flow.op(sc, "verificador", "publish_policy")
    for role in ROLES:
        uploaded = flow.op(sc, role, "upload_did")
        flow.op(sc, role, "did_set", {"uri": uploaded["uri"]})
    issuer_document = dids.resolve(flow.ctx, flow.address("emissor_de_credenciais"))["document"]
    status_uri = flow.ctx.state.read().get("status_list_uri")
    sc.check("DID do Emissor aponta para a lista de status (#status-list)",
             dids.status_list_uri(issuer_document) == status_uri, status_uri)
    sc.objects["status_list_uri"] = status_uri
    verifier_document = dids.resolve(flow.ctx, flow.address("verificador"))["document"]
    sc.check("DID do Verificador aponta para a política publicada (#politica)",
             dids.verifier_policy_uri(verifier_document) == policy["uri"], policy["uri"])
    sc.objects["did_documents"] = flow.ctx.state.read().get("did_documents")

    verifier = flow.address("verificador")
    flow.op(sc, "loan_broker", "create_depositante_domain", {"selected_credentials": json.dumps(
        [{"issuer": verifier, "credential_type": TYPE_DEP}])})
    flow.op(sc, "loan_broker", "create_tomador_domain", {"selected_credentials": json.dumps(
        [{"issuer": verifier, "credential_type": kind} for kind in CREDIT_TYPES])})
    flow.op(sc, "loan_broker", "create_private_vault")
    flow.op(sc, "loan_broker", "set_loan_broker")
    flow.op(sc, "loan_broker", "deposit_cover", {"amount": "1000"})
    state = flow.ctx.state.read()
    for key in ("depositante_domain_id", "tomador_domain_id"):
        domain = flow.op_quiet("loan_broker", "consult_domain", {"domain_id": state[key]})
        issuers = {item["issuer"] for item in domain["accepted_credentials"]}
        sc.check(f"{key}: único emissor aceito é o Verificador", issuers == {verifier}, domain["accepted_credentials"])
    vault = flow.entry(state["vault_id"])
    sc.check("Vault privado com BorrowerDomainID do domínio de Tomadores",
             vault and vault.get("BorrowerDomainID") == state["tomador_domain_id"], vault)
    sc.objects["estado"] = {key: state.get(key) for key in
                            ("depositante_domain_id", "tomador_domain_id", "vault_id", "loan_broker_id")}
    detect_loan_set_variant(flow, sc)


def detect_loan_set_variant(flow, sc):
    """Find out whether this node's fork still takes VaultID in LoanSet (builds before the field was dropped).

    The current fork refuses a LoanSet with VaultID when reading it (invalidTransaction, nothing applied).
    Older builds of the fork require the field: without it, LoanSet ends in tecNO_PERMISSION. The probe is
    a LoanSet with VaultID for the Tomador, who has no Credential yet, so an older build refuses it on the
    ledger (tec, no Loan). On such a node the flow adds VaultID to every LoanSet before the first signature.
    """
    state = flow.ctx.state.read()
    terms = {"TransactionType": "LoanSet", "LoanBrokerID": state["loan_broker_id"], "VaultID": state["vault_id"],
             "Counterparty": flow.address("tomador"), "PrincipalRequested": drops("1"), "PaymentTotal": 1,
             "PaymentInterval": 86400, "GracePeriod": 3600, "InterestRate": 0}
    signed = flow.ctx.ledger.sign_transaction(terms, flow.ctx.wallet("loan_broker"))
    signed = flow.ctx.ledger.sign_counterparty(signed, flow.wallets["tomador"], settings.COUNTERPARTY_PREFIX)
    try:
        code, tx_hash = flow.submit(signed)
    except LedgerError as exc:
        code, tx_hash = str(exc), None
    sc.steps.append({"etapa": "sonda: LoanSet com VaultID (Tomador sem Credential)", "direta": True,
                     "hash": tx_hash, "codigo": code})
    if code == "invalidTransaction":
        sc.objects["variante_loanset"] = {"VaultID": "recusado", "sonda": code}
        sc.note("fork atual: o LoanSet não leva VaultID")
    elif code.startswith("tec"):
        sc.objects["variante_loanset"] = {"VaultID": "exigido", "sonda": code, "hash": tx_hash}
        sc.note(f"fork anterior à retirada do VaultID do LoanSet (a sonda com VaultID terminou em {code}): "
                "o teste acrescenta o VaultID do Vault a todo LoanSet antes da primeira assinatura")
        require_vault_id(flow.ctx, state["vault_id"])
    else:
        raise StepFailed(f"sonda do LoanSet com VaultID: resultado inesperado {code}")
    sc.check("variante do LoanSet do nó identificada", True, sc.objects["variante_loanset"])


def require_vault_id(ctx, vault_id):
    """Add VaultID to the LoanSet this context signs (shim for older builds of the fork only)."""
    sign = ctx.ledger.sign_transaction

    def sign_with_vault(transaction, wallet):
        if transaction.get("TransactionType") == "LoanSet" and "VaultID" not in transaction:
            transaction = {**transaction, "VaultID": vault_id}
        return sign(transaction, wallet)
    ctx.ledger.sign_transaction = sign_with_vault


def attest(flow, sc, holder, vc_id):
    presented = flow.op(sc, holder, "request_attestation", {"vc_id": vc_id})
    sc.check(f"{holder}: VP entregue ao Verificador com a VC {vc_id}",
             presented["verifier"] == "verificador" and presented["vc_id"] == vc_id, summary_of(presented))
    return flow.op(sc, "verificador", "verify_and_attest", {"presentation_id": presented["presentation_id"]})


def check_credential(flow, sc, holder, kind, vc_id, accepted):
    node = flow.credential(flow.address(holder), flow.address("verificador"), kind)
    sc.check(f"{holder}: Credential {kind} no ledger com Issuer = Verificador", node is not None
             and node["Issuer"] == flow.address("verificador"), node)
    if node is None:
        return None
    uri, receipt = flow.receipt_of(node)
    verified = receipt.get("credentialSubject", {}).get("verifiedCredential", {})
    sc.check(f"{holder}: URI da Credential é recibo cujo verifiedCredential.id é a VC atestada",
             "PistisAttestationReceipt" in receipt.get("type", []) and verified.get("id") == vc_id,
             {"uri": uri, "verifiedCredential": verified})
    sc.check(f"{holder}: recibo assinado pelo Verificador e com o Emissor da VC",
             receipt.get("issuer") == dids.did_id(flow.address("verificador"))
             and verified.get("issuer") == dids.did_id(flow.address("emissor_de_credenciais"))
             and receipt.get("proof", {}).get("cryptosuite") == "eddsa-jcs-2022", receipt.get("proof"))
    sc.check(f"{holder}: Credential {'aceita' if accepted else 'pendente de aceite'}",
             bool(node.get("Flags", 0) & LSF_ACCEPTED) == accepted, node.get("Flags"))
    return {"index": node.get("index"), "uri": uri, "expiration": node.get("Expiration"),
            "flags": node.get("Flags"), "receipt_id": receipt.get("id"), "vc_id": verified.get("id"),
            "vc_digest": verified.get("digest")}


def s2_depositor(flow, sc):
    request = flow.op(sc, "depositante", "request_credential")["request"]
    sc.check("pedido do Depositante para PISTIS:DEPOSITOR:v1 ao Emissor",
             request["credential_type"] == TYPE_DEP and request["issuer"] == flow.address("emissor_de_credenciais"), request)
    issued = flow.op(sc, "emissor_de_credenciais", "issue_credential", {"request_id": request["id"]})
    vc_id = issued["vc_id"]
    flow.vcs["depositante"] = vc_id
    sc.check("Emissor não cria Credential no ledger (só a VC)",
             flow.credential(flow.address("depositante"), flow.address("emissor_de_credenciais"), TYPE_DEP) is None)
    received = flow.op_quiet("depositante", "list_vcs")["vcs"]
    sc.check("VC registrada no Depositante (vcs.jsonl)", any(r["id"] == vc_id for r in received), received)
    attested = attest(flow, sc, "depositante", vc_id)
    sc.check("Verificador atesta: CredentialCreate tesSUCCESS",
             attested["result"] == "attested" and attested["transaction_result"] == "tesSUCCESS", summary_of(attested))
    sc.objects["credential_antes_do_aceite"] = check_credential(flow, sc, "depositante", TYPE_DEP, vc_id, False)
    flow.op(sc, "depositante", "accept_credential")
    sc.objects["credential"] = check_credential(flow, sc, "depositante", TYPE_DEP, vc_id, True)
    deposit = flow.op(sc, "depositante", "deposit", {"amount": "1000"})
    sc.check("VaultDeposit validado (tesSUCCESS)", deposit["result"] == "tesSUCCESS", deposit)
    sc.objects["vault_apos_deposito"] = {k: flow.entry(flow.ctx.state.read()["vault_id"]).get(k)
                                         for k in ("AssetsTotal", "AssetsAvailable")}


def present_to_broker(flow, sc, vc_id, refused=None):
    flow.op(sc, "loan_broker", "issue_challenge")
    presented = flow.op(sc, "tomador", "present_credential", {"vc_id": vc_id})
    return flow.op(sc, "loan_broker", "verify_presentation", {"presentation_id": presented["presentation_id"]},
                   refused=refused)


def s3_borrower(flow, sc):
    request = flow.op(sc, "tomador", "request_credential", {"credential_type": TYPE_B})["request"]
    issued = flow.op(sc, "emissor_de_credenciais", "issue_credential", {"request_id": request["id"]})
    vc_id = issued["vc_id"]
    flow.vcs["tomador_1"] = vc_id
    flow.vcs["tomador_1_status_index"] = issued["status_index"]
    attested = attest(flow, sc, "tomador", vc_id)
    sc.check("Verificador atesta a VC do Tomador (tesSUCCESS)",
             attested["result"] == "attested" and attested["transaction_result"] == "tesSUCCESS", summary_of(attested))
    flow.op(sc, "tomador", "accept_credential", {"credential_type": TYPE_B})
    sc.objects["credential"] = check_credential(flow, sc, "tomador", TYPE_B, vc_id, True)

    verified = present_to_broker(flow, sc, vc_id)["underwriting"]
    sc.check("Loan Broker aceita a VP: atestador = Verificador, VC = a do recibo, Emissor da VC",
             verified["attester"] == flow.address("verificador") and verified["vc_id"] == vc_id
             and verified["vc_issuer"] == flow.address("emissor_de_credenciais"), summary_of(verified))
    sc.check("subscrição com limite de 500 XRP (teto da classe B)",
             verified["recommended_limit"] == {"value": "500", "currency": "XRP"}, verified["recommended_limit"])
    proposal = flow.op(sc, "loan_broker", "prepare_loan", {"principal": "100", **LOAN_TERMS})["proposal"]
    try:
        signed = flow.op(sc, "tomador", "sign_submit_loan", {"proposal_id": proposal["id"],
                                                             "proposal_fingerprint": proposal["fingerprint"]})
    except StepFailed:
        # The proposal stays open after a refused LoanSet; discard it so the next scenarios can run.
        flow.op(sc, "loan_broker", "discard_proposal", {"proposal_id": proposal["id"],
                                                         "proposal_fingerprint": proposal["fingerprint"]})
        raise
    sc.check("LoanSet validado (tesSUCCESS)", signed["result"] == "tesSUCCESS", summary_of(signed))
    loan_id = signed["loan_id"]
    loan = flow.op(sc, "tomador", "consult_loan", {"loan_id": loan_id})["node"]
    sc.objects["loan"] = {k: loan.get(k) for k in ("index", "Borrower", "LoanBrokerID", "PrincipalOutstanding",
                                                   "TotalValueOutstanding", "PaymentRemaining",
                                                   "CredentialIssuer", "CredentialType")}
    sc.check("Loan registra CredentialIssuer = Verificador e CredentialType = classe B",
             loan.get("CredentialIssuer") == flow.address("verificador")
             and loan.get("CredentialType") == text_hex(TYPE_B), sc.objects["loan"])
    for _ in range(3):
        outstanding = int(loan.get("TotalValueOutstanding", "0"))
        if not loan.get("PaymentRemaining") or outstanding <= 0:
            break
        flow.op(sc, "tomador", "pay_loan", {"loan_id": loan_id, "amount": str(outstanding / 1_000_000)})
        loan = flow.op_quiet("tomador", "consult_loan", {"loan_id": loan_id})["node"]
    sc.check("empréstimo quitado (sem parcelas e sem saldo)",
             loan.get("PaymentRemaining") == 0 and int(loan.get("TotalValueOutstanding", "0")) == 0,
             {k: loan.get(k) for k in ("PaymentRemaining", "TotalValueOutstanding")})
    deleted = flow.op(sc, "tomador", "delete_loan", {"loan_id": loan_id})
    sc.check("LoanDelete validado e Loan removido do ledger",
             deleted["result"] == "tesSUCCESS" and flow.entry(loan_id) is None, deleted)


def s4_downgrade(flow, sc):
    old = flow.vcs["tomador_1"]
    request = flow.op(sc, "tomador", "request_credential", {"credential_type": TYPE_B})["request"]
    issued = flow.op(sc, "emissor_de_credenciais", "issue_credential",
                     {"request_id": request["id"], "recommended_limit": "50"})
    new = issued["vc_id"]
    flow.vcs["tomador_2"] = new
    sc.check("reemissão revoga a VC anterior na lista de status", issued["revoked_previous"] == [old]
             and status_list.is_revoked_locally(flow.ctx, flow.vcs["tomador_1_status_index"]), summary_of(issued))
    record = flow.attestation(old)
    try:
        status_list.check_entry(flow.ctx, record["credential_status"], dids.did_id(flow.address("emissor_de_credenciais")))
        revoked_on_ledger = False
    except status_list.RevokedError:
        revoked_on_ledger = True
    sc.check("status lido a partir do DID do Emissor no ledger: VC antiga revogada", revoked_on_ledger)
    issued_list = flow.op_quiet("emissor_de_credenciais", "consult_credentials", {"subject_role": "tomador"})
    statuses = {r["vc_id"]: r["status"] for r in issued_list["credentials"]}
    sc.check("registro do Emissor: antiga revoked, nova active",
             statuses.get(old) == "revoked" and statuses.get(new) == "active", statuses)

    # (a) The Verifier refuses the old VC.
    presented = flow.op(sc, "tomador", "request_attestation", {"vc_id": old})
    flow.op(sc, "verificador", "verify_and_attest", {"presentation_id": presented["presentation_id"]}, refused="revogada")
    node = flow.credential(flow.address("tomador"), flow.address("verificador"), TYPE_B)
    sc.check("(a) Credential do ledger inalterada após a recusa", node is not None
             and flow.receipt_of(node)[1]["credentialSubject"]["verifiedCredential"]["id"] == old)

    # (b) The new VC replaces the Credential (CredentialDelete + CredentialCreate).
    attested = attest(flow, sc, "tomador", new)
    replaced = attested.get("replaced_credential") or {}
    sc.check("(b) Verificador substitui a Credential (Delete + Create)",
             attested["result"] == "attested" and replaced.get("result") == "tesSUCCESS"
             and attested["transaction_result"] == "tesSUCCESS", summary_of(attested))
    sc.objects["credential_substituida_pendente"] = check_credential(flow, sc, "tomador", TYPE_B, new, False)
    flow.op(sc, "tomador", "accept_credential", {"credential_type": TYPE_B})
    sc.objects["credential"] = check_credential(flow, sc, "tomador", TYPE_B, new, True)
    sc.check("(b) atestação antiga marcada como replaced", (flow.attestation(old) or {}).get("status") == "replaced")

    # (c) The Loan Broker refuses a VP with the old VC.
    present_to_broker(flow, sc, old, refused="revogada")

    # (d) The new VC is accepted, with the new limit.
    verified = present_to_broker(flow, sc, new)["underwriting"]
    sc.check("(d) Loan Broker aceita a VP com a VC nova (limite 50 XRP)", verified["vc_id"] == new
             and verified["recommended_limit"]["value"] == "50", summary_of(verified))
    flow.op(sc, "loan_broker", "prepare_loan", {"principal": "100", **LOAN_TERMS},
            refused="excede o limite recomendado")
    proposal = flow.op(sc, "loan_broker", "prepare_loan", {"principal": "50", **LOAN_TERMS})["proposal"]
    sc.check("(d) proposta dentro do novo limite (50 XRP) é preparada", proposal["status"] == "open", proposal)
    flow.op(sc, "loan_broker", "discard_proposal", {"proposal_id": proposal["id"],
                                                     "proposal_fingerprint": proposal["fingerprint"]})


def s5_revocation(flow, sc):
    vc_id = flow.vcs["tomador_2"]
    revoked = flow.op(sc, "emissor_de_credenciais", "revoke_credential", {"vc_id": vc_id})
    sc.check("Emissor revoga a VC e atualiza o DID (DIDSet)", revoked["result"] == "revoked"
             and revoked["did_updated"] is True, summary_of(revoked))
    synced = flow.op(sc, "verificador", "sync_attestations")
    sc.objects["sync_attestations"] = synced
    hit = [item for item in synced["revoked"] if item["vc_id"] == vc_id]
    sc.check("sync_attestations dá CredentialDelete da atestação revogada",
             len(hit) == 1 and hit[0].get("hash") and not synced["errors"], synced)
    sc.check("sync_attestations mantém a atestação do Depositante",
             not any(item["vc_id"] == flow.vcs["depositante"] for item in synced["revoked"] + synced["expired"]))
    if hit:
        found = flow.ctx.ledger.rpc("tx", transaction=hit[0]["hash"])
        sc.check("CredentialDelete validado (tesSUCCESS)", found.get("validated")
                 and found["meta"]["TransactionResult"] == "tesSUCCESS", found.get("meta", {}).get("TransactionResult"))
    sc.check("Credential do Tomador removida do ledger",
             flow.credential(flow.address("tomador"), flow.address("verificador"), TYPE_B) is None)
    sc.check("atestação marcada como revoked", (flow.attestation(vc_id) or {}).get("status") == "revoked")
    present_to_broker(flow, sc, vc_id, refused="revogada")

    # The latest valid verification predates the revocation: the off-ledger gate must recheck the
    # Credential and the status list and refuse the proposal.
    try:
        prepared = api.execute("loan-broker", "prepare_loan", {"principal": "50", **LOAN_TERMS}, flow.ctx)
        proposal = prepared["proposal"]
        sc.objects["gate_apos_revogacao"] = {"preparada": True, "proposta": proposal["id"]}
        api.execute("loan-broker", "discard_proposal", {"proposal_id": proposal["id"],
                                                         "proposal_fingerprint": proposal["fingerprint"]}, flow.ctx)
        sc.check("gate off-chain recusa a proposta após a revogação", False, "proposta preparada")
    except ValueError as exc:
        sc.objects["gate_apos_revogacao"] = {"preparada": False, "erro": str(exc)}
        sc.check("gate off-chain recusa a proposta após a revogação", "deixou de valer" in str(exc), str(exc))

    flow.bypass_loan_set(sc, "LoanSet sem o gate após a revogação", flow.wallets["tomador"])


def s6_issuer_outside_policy(flow, sc):
    issuer2 = Wallet.create(algorithm=CryptoAlgorithm.ED25519)
    borrower2 = Wallet.create(algorithm=CryptoAlgorithm.ED25519)
    flow.extra.update(emissor_fora_da_politica=issuer2, tomador_s6=borrower2)
    env = role_environment({"emissor_de_credenciais": issuer2, "tomador": borrower2},
                           {"tomador": bytes(PrivateKey.generate()).hex()})
    with swapped_environment(env):
        ctx = make_context(flow.root / "s6", flow.rules_file, flow.policy_file)
        sc.note("Context separado (estado, pedidos e caixas próprios) com a seed do papel Emissor trocada pela de "
                "um segundo Emissor e a do Tomador por um Tomador novo; Verificador e política são os da execução")
        for role in ("emissor_de_credenciais", "tomador"):
            flow.op(sc, role, "fund_account", {"amount": "1000"}, ctx)
        flow.op(sc, "emissor_de_credenciais", "upload_methodology", ctx=ctx)
        flow.op(sc, "emissor_de_credenciais", "publish_status_list", ctx=ctx)
        for role in ("emissor_de_credenciais", "tomador"):
            uploaded = flow.op(sc, role, "upload_did", ctx=ctx)
            flow.op(sc, role, "did_set", {"uri": uploaded["uri"]}, ctx)
        # The holder's pre-check refuses the pair locally; the Issuer's own inbox (peer route) has no such check.
        flow.op(sc, "tomador", "request_credential", {"credential_type": TYPE_B}, ctx, refused="não aceita este par")
        request = credentials.register_request(ctx, "tomador", borrower2.address, issuer2.address, TYPE_B, None)
        sc.steps.append({"etapa": "emissor_de_credenciais.register_request (caixa do Emissor, como a rota peer)",
                         "ok": True, "resultado": {"id": request["id"]}})
        issued = flow.op(sc, "emissor_de_credenciais", "issue_credential", {"request_id": request["id"]}, ctx)
        presented = flow.op(sc, "tomador", "request_attestation", {"vc_id": issued["vc_id"]}, ctx)
        flow.op(sc, "verificador", "verify_and_attest", {"presentation_id": presented["presentation_id"]}, ctx,
                refused="não consta da política do Verificador")
    sc.check("nenhuma Credential do Verificador para o Tomador da VC fora da política",
             flow.credential(borrower2.address, flow.address("verificador"), TYPE_B) is None)


def s7_direct_credential(flow, sc):
    borrower3 = Wallet.create(algorithm=CryptoAlgorithm.ED25519)
    flow.extra["tomador_s7"] = borrower3
    issuer = flow.address("emissor_de_credenciais")
    funded = flow.ctx.send("genesis", {"TransactionType": "Payment", "Destination": borrower3.address,
                                       "Amount": drops("1000")})
    sc.steps.append({"etapa": "gênese financia tomador_s7", "direta": True, "hash": funded["hash"],
                     "codigo": funded["result"]})
    flow.direct(sc, "Emissor emite CredentialCreate direto para tomador_s7",
                {"TransactionType": "CredentialCreate", "Subject": borrower3.address,
                 "CredentialType": text_hex(TYPE_B)}, flow.ctx.wallet("emissor_de_credenciais"))
    flow.direct(sc, "tomador_s7 aceita a Credential do Emissor",
                {"TransactionType": "CredentialAccept", "Issuer": issuer, "CredentialType": text_hex(TYPE_B)},
                borrower3)
    node = flow.credential(borrower3.address, issuer, TYPE_B)
    sc.check("Credential do Emissor (fora do domínio) aceita no ledger",
             node is not None and bool(node.get("Flags", 0) & LSF_ACCEPTED), node)
    domain = flow.op_quiet("loan_broker", "consult_domain", {"domain_id": flow.ctx.state.read()["tomador_domain_id"]})
    sc.check("domínio de Tomadores não lista o Emissor",
             all(item["issuer"] != issuer for item in domain["accepted_credentials"]), domain["accepted_credentials"])
    flow.bypass_loan_set(sc, "LoanSet sem o gate com Credential do Emissor", borrower3)


SCENARIOS = (
    ("S1", "Preparação: contas, metodologia, lista de status, DIDs, domínios, Vault e LoanBroker", s1_setup),
    ("S2", "Depositante: VC, atestação pelo Verificador, aceite e depósito", s2_depositor),
    ("S3", "Tomador: VC, atestação, VP ao Loan Broker, LoanSet, pagamento e LoanDelete", s3_borrower),
    ("S4", "Rebaixamento: reemissão com limite menor; VC antiga recusada", s4_downgrade),
    ("S5", "Revogação: sync_attestations apaga a Credential e o ledger recusa o LoanSet", s5_revocation),
    ("S6", "Emissor fora da política do Verificador", s6_issuer_outside_policy),
    ("S7", "Credential emitida direto por quem não está no domínio", s7_direct_credential),
)


# Run --------------------------------------------------------------------------------------------

def preflight():
    if os.getenv("PISTIS_ROLE"):
        raise SystemExit("Rode sem PISTIS_ROLE: o fluxo usa os cinco papéis num processo.")
    if not os.getenv("GENESIS_SEED"):
        raise SystemExit("GENESIS_SEED ausente no ambiente e no .env.")
    from src.pistis.infrastructure.ledger import Ledger
    try:
        info = Ledger(settings.JSON_RPC_URL).rpc("server_info")["info"]
    except LedgerError as exc:
        raise SystemExit(f"Nó XRPL indisponível em {settings.JSON_RPC_URL}: {exc}") from None
    try:
        dids.ipfs(None).add_json({"pistis": "preflight"})
    except ValueError as exc:
        raise SystemExit(f"IPFS indisponível em {settings.IPFS_API}: {exc}") from None
    return {"build_version": info.get("build_version"), "server_state": info.get("server_state"),
            "endpoint": settings.JSON_RPC_URL, "ipfs": settings.IPFS_API}


def write_inputs(flow):
    verifier = flow.address("verificador")
    rules = {"version": 1,
             "depositante": {"issuers": [{"address": verifier, "credentialTypes": [TYPE_DEP]}]},
             "tomador": {"issuers": [{"address": verifier, "credentialTypes": list(CREDIT_TYPES)}]}}
    policy = {"version": 1, "accepted": [{"issuer": flow.address("emissor_de_credenciais"),
                                          "credentialTypes": [TYPE_DEP, *CREDIT_TYPES]}]}
    JsonStore(flow.rules_file).write(rules)
    JsonStore(flow.policy_file).write(policy)
    return {"rules.json": rules, "politica.json": policy}


def write_evidence(directory, node, inputs, flow, scenarios):
    directory.mkdir(parents=True, exist_ok=True)
    accounts = flow.accounts()
    for sc in scenarios:
        payload = sc.payload(accounts)
        if sc.id == "S1":
            payload["no"] = node
            payload["entradas"] = inputs
        (directory / f"{sc.id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                                                 encoding="utf-8", newline="\n")
    lines = ["# Fluxo do Verificador — nó local", "",
             f"Endpoint `{node['endpoint']}` (`{node['build_version']}`), IPFS `{node['ipfs']}`. "
             f"Gerado em {utc_now()}.", "",
             "| ID | cenário | verificações | ok |", "|---|---|---|---|"]
    for sc in scenarios:
        ok = sum(c["ok"] for c in sc.checks)
        lines.append(f"| {sc.id} | {sc.description} | {ok}/{len(sc.checks)} | {'sim' if sc.passed else 'NÃO'} |")
    codes = [f"- {sc.id}: `{obj['codigo']}` ({label}, hash `{obj['hash']}`)"
             for sc in scenarios for label, obj in sc.objects.items()
             if isinstance(obj, dict) and "codigo" in obj and "hash" in obj]
    if codes:
        lines += ["", "Códigos do ledger nos LoanSet montados sem o gate off-chain:", "", *codes]
    notes = [f"- {sc.id}: {note}" for sc in scenarios for note in sc.notes]
    if notes:
        lines += ["", "Observações:", "", *notes]
    errors = [f"- {sc.id}: {sc.error}" for sc in scenarios if sc.error]
    if errors:
        lines += ["", "Erros:", "", *errors]
    passed = sum(sc.passed for sc in scenarios)
    lines += ["", f"{passed} de {len(scenarios)} cenários conforme o esperado."]
    (directory / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main():
    node = preflight()
    root = Path(tempfile.mkdtemp(prefix="pistis-verificador-"))
    flow = Flow(root)
    inputs = write_inputs(flow)
    print(f"Diretório temporário: {root}", flush=True)
    scenarios = []
    for sid, description, function in SCENARIOS:
        sc = Scenario(sid, description)
        scenarios.append(sc)
        print(f"--- {sid}: {description}", flush=True)
        try:
            function(flow, sc)
        except StepFailed as exc:
            sc.error = str(exc)
            print(f"FAIL [{sid}] etapa interrompida: {exc}", flush=True)
        except Exception as exc:  # programming or environment error: record it and go on
            traceback.print_exc()
            sc.error = f"{type(exc).__name__}: {exc}"
            print(f"FAIL [{sid}] erro: {sc.error}", flush=True)
        sc.finished = utc_now()
        if sid == "S1" and not sc.passed:
            print("A preparação falhou; os demais cenários dependem dela.", flush=True)
            break
    directory = EVIDENCE_ROOT / datetime.now().strftime("%Y%m%d-%H%M")
    write_evidence(directory, node, inputs, flow, scenarios)
    checks = [c for sc in scenarios for c in sc.checks]
    failed = [sc.id for sc in scenarios if not sc.passed]
    print("", flush=True)
    print(f"Verificações: {sum(c['ok'] for c in checks)}/{len(checks)} PASS; cenários com falha: "
          f"{', '.join(failed) or 'nenhum'}", flush=True)
    print(f"Evidências: {directory}", flush=True)
    if failed or len(scenarios) < len(SCENARIOS):
        print(f"Diretório temporário preservado: {root}", flush=True)
        return 1
    if os.getenv("PISTIS_KEEP_TMP") == "1":
        print(f"Diretório temporário preservado: {root}", flush=True)
    else:
        shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
