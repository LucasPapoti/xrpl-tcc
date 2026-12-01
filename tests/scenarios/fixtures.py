"""Fixtures reaproveitáveis: contas, domínios, credenciais, Vault, Loan Broker e empréstimo."""

import os
from pathlib import Path
from time import sleep

import requests
from dotenv import dotenv_values
from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from tests.scenarios.evidence import ScenarioAbort, created
from tests.scenarios.ledger import RpcError

PROJECT_DIR = Path(__file__).resolve().parents[2]
TYPE_B = "PISTIS:CREDIT-ELIG:B:v1"
TYPE_A = "PISTIS:CREDIT-ELIG:A:v1"
TYPE_DEP = "PISTIS:DEPOSITOR:v1"
LSF_ACCEPTED = 0x00010000
TF_VAULT_PRIVATE = 0x00010000


def hexs(text):
    return text.encode().hex().upper()


def unhex(value):
    try:
        return bytes.fromhex(value).decode()
    except (ValueError, UnicodeError):
        return value


def drops(xrp):
    return str(int(xrp * 1_000_000))


# Contas ------------------------------------------------------------------

def genesis_wallet():
    seed = os.environ.get("GENESIS_SEED") or dotenv_values(PROJECT_DIR / ".env").get("GENESIS_SEED")
    if not seed:
        raise SystemExit("GENESIS_SEED ausente no ambiente e no .env.")
    return Wallet.from_seed(seed)


def new_accounts(ctx, *names):
    """Cria contas Ed25519 novas e as financia (gênese nas redes privadas, faucet na Devnet)."""
    wallets = {name: Wallet.create(algorithm=CryptoAlgorithm.ED25519) for name in names}
    for name, wallet in wallets.items():
        ctx.add_wallet(name, wallet)
    if ctx.network["funding"] == "genesis":
        genesis = genesis_wallet()
        amount = drops(ctx.network["xrp"]["fund"])
        ctx.batch([(f"financiar {n}", {"TransactionType": "Payment", "Destination": w.address,
                                        "Amount": amount}, genesis) for n, w in wallets.items()])
    else:
        for name, wallet in wallets.items():
            faucet(ctx, name, wallet.address)
    return wallets


def faucet(ctx, name, address):
    for attempt in range(6):
        response = requests.post(ctx.network["faucet"], json={"destination": address}, timeout=60)
        if response.ok:
            break
        sleep(10 * (attempt + 1))
    else:
        raise ScenarioAbort(f"faucet recusou {name}: HTTP {response.status_code} {response.text[:200]}")
    for _ in range(60):
        try:
            info = ctx.ledger.rpc("account_info", account=address, ledger_index="validated")
            ctx.note(f"{name} financiada pelo faucet com {int(info['account_data']['Balance']) / 1e6} XRP")
            return
        except RpcError as exc:
            if str(exc) != "actNotFound":
                raise
        sleep(2)
    raise ScenarioAbort(f"conta {name} não apareceu validada após o faucet")


def balance(ctx, name):
    data = ctx.ledger.rpc("account_info", account=ctx.addr(name), ledger_index="validated")
    return int(data["account_data"]["Balance"])


# Domínios e credenciais --------------------------------------------------

def domain_tx(ctx, pairs, domain_id=None):
    tx = {"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": [{"Credential": {"Issuer": ctx.addr(i), "CredentialType": hexs(t)}}
                                  for i, t in pairs]}
    if domain_id:
        tx["DomainID"] = domain_id
    return tx


def create_domain(ctx, owner, pairs, label):
    outcome = ctx.send(label, domain_tx(ctx, pairs), owner)
    return created(outcome["meta"], "PermissionedDomain")[0]


def credential_create(issuer, subject_address, kind, expiration=None):
    tx = {"TransactionType": "CredentialCreate", "Subject": subject_address, "CredentialType": hexs(kind)}
    if expiration is not None:
        tx["Expiration"] = expiration
    return tx


def credential_accept(issuer_address, kind):
    return {"TransactionType": "CredentialAccept", "Issuer": issuer_address, "CredentialType": hexs(kind)}


def credential_delete(ctx, issuer, subject, kind):
    return {"TransactionType": "CredentialDelete", "Subject": ctx.addr(subject),
            "Issuer": ctx.addr(issuer), "CredentialType": hexs(kind)}


def issue(ctx, issuer, subject, kind, accept=True, expiration=None):
    ctx.send(f"{issuer} emite {kind} para {subject}",
             credential_create(issuer, ctx.addr(subject), kind, expiration), issuer)
    if accept:
        ctx.send(f"{subject} aceita {kind}", credential_accept(ctx.addr(issuer), kind), subject)


def credentials_of(ctx, subject):
    nodes = ctx.ledger.rpc("account_objects", account=ctx.addr(subject), type="credential",
                           ledger_index="validated")["account_objects"]
    return [{"issuer": n["Issuer"], "credential_type": unhex(n["CredentialType"]),
             "aceita": bool(n.get("Flags", 0) & LSF_ACCEPTED), "expiration": n.get("Expiration")}
            for n in nodes if n.get("Subject") == ctx.addr(subject)]


def policy_check(ledger, domain_id, borrower_address):
    """Espelho, fora do ledger, da verificação que o fork faz em LoanSet (checkBorrowerCredentials)."""
    domain = ledger.entry(index=domain_id)
    if domain is None:
        return "tecOBJECT_NOT_FOUND"
    now = ledger.close_time()
    expired = False
    for item in domain["AcceptedCredentials"]:
        pair = item["Credential"]
        node = ledger.entry(credential={"subject": borrower_address, "issuer": pair["Issuer"],
                                        "credential_type": pair["CredentialType"]})
        if node is None:
            continue
        if "Expiration" in node and now > node["Expiration"]:
            expired = True
            continue
        if node.get("Flags", 0) & LSF_ACCEPTED:
            return "tesSUCCESS"
    return "tecEXPIRED" if expired else "tecNO_PERMISSION"


def wait_close_time_after(ctx, instant, label):
    """Espera um ledger validado com close_time estritamente posterior a `instant` (época Ripple)."""
    for _ in range(600):
        now = ctx.ledger.close_time()
        if now > instant:
            ctx.note(f"{label}: close_time validado {now} > {instant}")
            return now
        sleep(2)
    raise ScenarioAbort(f"{label}: tempo esgotado esperando close_time > {instant}")


# Vault, Loan Broker e liquidez -------------------------------------------

def vault_tx(ctx, depositor_domain, borrower_domain=None, subscription=None, redemption=None):
    tx = {"TransactionType": "VaultCreate", "Asset": {"currency": "XRP"},
          "Flags": TF_VAULT_PRIVATE, "DomainID": depositor_domain, "WithdrawalPolicy": 1}
    if borrower_domain:
        tx["BorrowerDomainID"] = borrower_domain
    if subscription is not None:
        tx.update(VaultKind=1, SubscriptionDate=subscription, RedemptionDate=redemption)
    return tx


def create_vault(ctx, owner, depositor_domain, borrower_domain=None, label="VaultCreate"):
    subscription = redemption = None
    if ctx.network["closed_ended"]:
        subscription = ctx.ledger.close_time() + ctx.network["subscription_margin"]
        redemption = subscription + ctx.network["investment_period"]
    outcome = ctx.send(label, vault_tx(ctx, depositor_domain, borrower_domain, subscription, redemption), owner)
    vault_id = created(outcome["meta"], "Vault")[0]
    return vault_id, subscription


def broker_tx(ctx, vault_id):
    xrp = ctx.network["xrp"]
    return {"TransactionType": "LoanBrokerSet", "VaultID": vault_id, "DebtMaximum": drops(xrp["debt_max"]),
            "CoverRateMinimum": 10000, "CoverRateLiquidation": 25000, "ManagementFeeRate": 0}


def deposit_tx(vault_id, amount_xrp):
    return {"TransactionType": "VaultDeposit", "VaultID": vault_id, "Amount": drops(amount_xrp)}


def lending_setup(ctx, owner, depositor, depositor_domain, borrower_domain, label=""):
    """VaultCreate, LoanBrokerSet, cobertura e depósito; devolve ids do Vault e do Loan Broker."""
    xrp = ctx.network["xrp"]
    use_borrower_domain = borrower_domain if ctx.network["pistis"] else None
    vault_id, subscription = create_vault(ctx, owner, depositor_domain, use_borrower_domain,
                                          f"VaultCreate{label}")
    broker_out, _ = ctx.batch([
        (f"LoanBrokerSet{label}", broker_tx(ctx, vault_id), owner),
        (f"VaultDeposit{label}", deposit_tx(vault_id, xrp["deposit"]), depositor),
    ])
    broker_id = created(broker_out["meta"], "LoanBroker")[0]
    ctx.send(f"LoanBrokerCoverDeposit{label}", {"TransactionType": "LoanBrokerCoverDeposit",
             "LoanBrokerID": broker_id, "Amount": drops(xrp["cover"])}, owner)
    return {"vault_id": vault_id, "broker_id": broker_id, "subscription": subscription}


def standard_fixture(ctx, extra=()):
    """Estado de referência do Cap. 5: dois Emissores aceitos, Depositante habilitado, Vault com cobertura."""
    new_accounts(ctx, "emissor_1", "emissor_2", "loan_broker", "depositante", "tomador", *extra)
    dep_out, bor_out, _ = ctx.batch([
        ("domínio de Depositantes", domain_tx(ctx, [("emissor_1", TYPE_DEP)]), "loan_broker"),
        ("domínio de Tomadores", domain_tx(ctx, [("emissor_1", TYPE_B), ("emissor_2", TYPE_B)]), "loan_broker"),
        ("emissor_1 emite DEPOSITOR para depositante",
         credential_create("emissor_1", ctx.addr("depositante"), TYPE_DEP), "emissor_1"),
    ])
    ctx.send("depositante aceita DEPOSITOR", credential_accept(ctx.addr("emissor_1"), TYPE_DEP), "depositante")
    fx = {"depositor_domain": created(dep_out["meta"], "PermissionedDomain")[0],
          "borrower_domain": created(bor_out["meta"], "PermissionedDomain")[0]}
    fx.update(lending_setup(ctx, "loan_broker", "depositante", fx["depositor_domain"], fx["borrower_domain"]))
    ctx.objects["fixture"] = dict(fx)
    return fx


# Empréstimo --------------------------------------------------------------

def loan_proposal(ctx, fx, borrower="tomador", owner="loan_broker", vault_id=None):
    """LoanSet assinado pelo Loan Broker e contra-assinado pelo Tomador (ainda não submetido).

    O LoanSet não leva VaultID: o Vault é o do Loan Broker. vault_id só existe para o cenário que
    confirma que o campo é recusado."""
    tx = {"TransactionType": "LoanSet", "LoanBrokerID": fx["broker_id"], "Counterparty": ctx.addr(borrower),
          "PrincipalRequested": drops(ctx.network["xrp"]["principal"]), "PaymentTotal": 1,
          "PaymentInterval": ctx.network["payment_interval"], "GracePeriod": ctx.network["grace_period"],
          "InterestRate": 0}
    if vault_id:
        tx["VaultID"] = vault_id
    signed = ctx.ledger.sign(tx, ctx.w(owner))
    return ctx.ledger.sign_counterparty(signed, ctx.w(borrower))


def broker_state(ctx, broker_id):
    node = ctx.ledger.entry(index=broker_id) or {}
    return {k: node.get(k) for k in ("LoanSequence", "OwnerCount", "DebtTotal")}


def loans_of(ctx, borrower):
    try:
        nodes = ctx.ledger.rpc("account_objects", account=ctx.addr(borrower), type="loan",
                               ledger_index="validated")["account_objects"]
    except RpcError as exc:
        return f"erro: {exc}"
    return [n["index"] for n in nodes]


def originate(ctx, fx, borrower="tomador", before_submit=None, label="LoanSet", **proposal):
    """Submete o LoanSet e registra saldo do Tomador, Loans e estado do Loan Broker antes e depois."""
    tx = loan_proposal(ctx, fx, borrower, **proposal)
    if before_submit:
        before_submit()
    snapshot = {"saldo_tomador_drops": balance(ctx, borrower), "loans_do_tomador": loans_of(ctx, borrower),
                "loan_broker": broker_state(ctx, fx["broker_id"])}
    outcome = ctx.submit_signed(label, tx)
    after = {"saldo_tomador_drops": balance(ctx, borrower), "loans_do_tomador": loans_of(ctx, borrower),
             "loan_broker": broker_state(ctx, fx["broker_id"])}
    loan_ids = created(outcome["meta"], "Loan")
    ctx.objects[label] = {"antes": snapshot, "depois": after, "loan_criado": loan_ids[0] if loan_ids else None,
                          "campos": {k: tx[k] for k in ("LoanBrokerID", "Counterparty", "PrincipalRequested",
                                                         "VaultID") if k in tx}}
    if outcome["code"] == "tesSUCCESS":
        ctx.objects[label]["loan"] = ctx.ledger.entry(index=loan_ids[0])
    else:
        ctx.check("nenhum Loan criado", not loan_ids and after["loans_do_tomador"] == snapshot["loans_do_tomador"],
                  {"criados": loan_ids})
        ctx.check("principal não transferido ao Tomador",
                  after["saldo_tomador_drops"] == snapshot["saldo_tomador_drops"],
                  {"antes": snapshot["saldo_tomador_drops"], "depois": after["saldo_tomador_drops"]})
    outcome["loan_id"] = loan_ids[0] if loan_ids else None
    return outcome


def pay_and_close(ctx, loan_id, borrower="tomador"):
    pay = ctx.send("LoanPay", {"TransactionType": "LoanPay", "LoanID": loan_id,
                               "Amount": drops(ctx.network["xrp"]["principal"])}, borrower, expect=None)
    delete = ctx.send("LoanDelete", {"TransactionType": "LoanDelete", "LoanID": loan_id}, borrower, expect=None)
    ctx.objects["loan_apos_encerramento"] = ctx.ledger.entry(index=loan_id)
    return pay["code"], delete["code"]
