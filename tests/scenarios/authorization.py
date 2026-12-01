"""Cenários de autorização A01-A07 (Quadro qua:cenarios-autorizacao do Cap. 5), só na rede PoC."""

from time import sleep

from tests.scenarios.evidence import ScenarioAbort, created
from tests.scenarios.fixtures import (
    TYPE_A, TYPE_B, TYPE_DEP, credential_delete, credentials_of, domain_tx, issue, lending_setup,
    originate, pay_and_close, standard_fixture, unhex,
)
from tests.scenarios.ledger import Ledger


def names_by_address(ctx):
    return {w.address: n for n, w in ctx.wallets.items()}


def pair_of(ctx, loan):
    issuer = names_by_address(ctx).get(loan.get("CredentialIssuer"), loan.get("CredentialIssuer"))
    return f"({issuer}, {unhex(loan.get('CredentialType', ''))})"


def reference_loan(ctx, issuer="emissor_1", **fixture):
    fx = standard_fixture(ctx, **fixture)
    issue(ctx, issuer, "tomador", TYPE_B)
    outcome = originate(ctx, fx)
    if outcome["code"] != "tesSUCCESS":
        raise ScenarioAbort(f"LoanSet de referência: {outcome['code']}")
    return fx, outcome


def run_a01(ctx):
    fx, outcome = reference_loan(ctx)
    loan = ctx.objects["LoanSet"]["loan"]
    delta = ctx.objects["LoanSet"]["depois"]["saldo_tomador_drops"] - ctx.objects["LoanSet"]["antes"]["saldo_tomador_drops"]
    ctx.check("principal transferido ao Tomador", delta == int(loan["PrincipalOutstanding"]),
              {"delta_drops": delta})
    ctx.check("Loan registra o par (emissor_1, B)", pair_of(ctx, loan) == f"(emissor_1, {TYPE_B})", pair_of(ctx, loan))
    pay, delete = pay_and_close(ctx, outcome["loan_id"])
    ctx.check("Loan removido após LoanDelete", ctx.objects["loan_apos_encerramento"] is None)
    ctx.obtained = f"LoanSet {outcome['code']}; LoanPay {pay}; LoanDelete {delete}"


def run_a02(ctx):
    fx, outcome = reference_loan(ctx, issuer="emissor_2")
    ctx.objects["credenciais_do_tomador"] = credentials_of(ctx, "tomador")
    ctx.obtained = f"LoanSet {outcome['code']}, par {pair_of(ctx, ctx.objects['LoanSet']['loan'])}"


def run_a03(ctx):
    fx, outcome = reference_loan(ctx)
    loan = ctx.ledger.rpc("ledger_entry", index=outcome["loan_id"], ledger_index="validated")["node"]
    ctx.objects["consulta_loan"] = loan
    ctx.check("Borrower do Loan é o Tomador", loan.get("Borrower") == ctx.addr("tomador"))
    ctx.check("o par corresponde a uma credencial aceita do Tomador",
              {"issuer": loan.get("CredentialIssuer"), "credential_type": unhex(loan.get("CredentialType", "")),
               "aceita": True, "expiration": None} in credentials_of(ctx, "tomador"))
    ctx.obtained = f"Loan com CredentialIssuer/CredentialType {pair_of(ctx, loan)}"


def decode_domain(node):
    return [{"issuer": i["Credential"]["Issuer"], "credential_type": unhex(i["Credential"]["CredentialType"])}
            for i in node["AcceptedCredentials"]]


def observer_query(observer, vault_id):
    """Consulta do Depositante (Seção sec:consulta-depositante): só o VaultID, sem conta, no observador."""
    vault = observer.entry(index=vault_id)
    issuance = observer.entry(mpt_issuance=vault["ShareMPTID"])
    depositor_domain = vault.get("DomainID") or issuance.get("DomainID")
    result = {"vault": {k: vault.get(k) for k in ("Owner", "Account", "DomainID", "BorrowerDomainID", "ShareMPTID")},
              "dominio_depositantes": {"id": depositor_domain,
                                       "pares": decode_domain(observer.entry(index=depositor_domain))},
              "dominio_tomadores": {"id": vault.get("BorrowerDomainID"),
                                    "pares": decode_domain(observer.entry(index=vault["BorrowerDomainID"]))},
              "loan_brokers": []}
    brokers = observer.rpc("account_objects", account=vault["Account"], type="loan_broker",
                           ledger_index="validated")["account_objects"]
    for broker in brokers:
        loans = observer.rpc("account_objects", account=broker["Account"], type="loan",
                             ledger_index="validated")["account_objects"]
        result["loan_brokers"].append({
            "id": broker["index"], "owner": broker["Owner"], "vault_id": broker["VaultID"],
            "loans": [{"id": l["index"], "borrower": l["Borrower"], "credential_issuer": l.get("CredentialIssuer"),
                       "credential_type": unhex(l.get("CredentialType", ""))} for l in loans]})
    return result


def run_a04(ctx):
    fx, outcome = reference_loan(ctx)
    observer = Ledger(ctx.network["observer"], None)
    for _ in range(30):
        if observer.validated()["ledger_index"] >= outcome["ledger_index"]:
            break
        sleep(1)
    query = observer_query(observer, fx["vault_id"])
    ctx.objects["consulta_observador"] = {"endpoint": ctx.network["observer"], "entrada": {"VaultID": fx["vault_id"]},
                                          "conta_usada": None, "resultado": query}
    accepted = {(p["issuer"], p["credential_type"]) for p in query["dominio_tomadores"]["pares"]}
    loans = [l for b in query["loan_brokers"] for l in b["loans"]]
    ctx.check("domínio de Tomadores com os dois pares aceitos", accepted == {
        (ctx.addr("emissor_1"), TYPE_B), (ctx.addr("emissor_2"), TYPE_B)}, sorted(accepted))
    ctx.check("domínio de Depositantes legível", query["dominio_depositantes"]["pares"] == [
        {"issuer": ctx.addr("emissor_1"), "credential_type": TYPE_DEP}])
    ctx.check("o Loan criado aparece com seu par", any(l["id"] == outcome["loan_id"] for l in loans),
              [l["id"] for l in loans])
    ctx.check("todo Loan listado tem par contido na política",
              all((l["credential_issuer"], l["credential_type"]) in accepted for l in loans))
    ctx.note("A consulta não usa conta: só RPC público de leitura no observador (porta 5035). DIDs dos Emissores "
             "e metodologias dependem da camada de identidade e não fazem parte desta rotina.")
    complete = all(c["ok"] for c in ctx.checks)
    ctx.obtained = "política e pares dos Loans legíveis no observador" if complete else "consulta incompleta"


def run_a05(ctx):
    fx, outcome = reference_loan(ctx)
    ctx.send("emissor_1 revoga a credencial após a originação",
             credential_delete(ctx, "emissor_1", "tomador", TYPE_B), "emissor_1")
    ctx.check("o Tomador não tem mais credencial", credentials_of(ctx, "tomador") == [])
    pay, delete = pay_and_close(ctx, outcome["loan_id"])
    ctx.obtained = f"LoanPay {pay}; LoanDelete {delete}"


def run_a06(ctx):
    fx, first = reference_loan(ctx, extra=("loan_broker_2",))
    dep_out, bor_out = ctx.batch([
        ("domínio de Depositantes do segundo Vault", domain_tx(ctx, [("emissor_1", TYPE_DEP)]), "loan_broker_2"),
        ("domínio de Tomadores do segundo Vault (mesmo par)", domain_tx(ctx, [("emissor_1", TYPE_B)]), "loan_broker_2"),
    ])
    fx2 = {"depositor_domain": created(dep_out["meta"], "PermissionedDomain")[0],
           "borrower_domain": created(bor_out["meta"], "PermissionedDomain")[0]}
    fx2.update(lending_setup(ctx, "loan_broker_2", "depositante", fx2["depositor_domain"],
                             fx2["borrower_domain"], label=" (segundo Vault)"))
    ctx.objects["fixture_segundo_vault"] = fx2
    second = originate(ctx, fx2, owner="loan_broker_2", label="LoanSet no segundo Vault")
    loan = ctx.objects["LoanSet no segundo Vault"].get("loan") or {}
    ctx.check("os dois Loans registram o mesmo par",
              pair_of(ctx, loan) == pair_of(ctx, ctx.objects["LoanSet"]["loan"]), pair_of(ctx, loan))
    ctx.obtained = f"LoanSet no segundo Vault {second['code']}"


def run_a07(ctx):
    fx, outcome = reference_loan(ctx)
    new_pairs = [("emissor_1", TYPE_B), ("emissor_2", TYPE_B), ("emissor_1", TYPE_A)]
    edit = ctx.send("PermissionedDomainSet edita os pares do domínio de Tomadores",
                    domain_tx(ctx, new_pairs, fx["borrower_domain"]), "loan_broker", expect=None)
    ctx.obtained = f"PermissionedDomainSet {edit['code']}"
    current = decode_domain(ctx.ledger.entry(index=fx["borrower_domain"]))
    ctx.check("o domínio passou a ter os três pares", len(current) == 3, current)
    history = ctx.ledger.rpc("account_tx", account=ctx.addr("loan_broker"), ledger_index_min=-1,
                             ledger_index_max=-1, forward=True)["transactions"]
    versions = []
    for item in history:
        tx = item.get("tx_json") or item.get("tx")
        meta = item.get("meta", {})
        if tx["TransactionType"] != "PermissionedDomainSet":
            continue
        ids = created(meta, "PermissionedDomain") or [tx.get("DomainID")]
        if fx["borrower_domain"] in ids:
            versions.append({"hash": item.get("hash") or tx.get("hash"), "ledger_index": item.get("ledger_index") or tx.get("ledger_index"),
                             "pares": decode_domain(tx)})
    ctx.objects["historico_do_dominio"] = versions
    ctx.check("o histórico (account_tx do dono) tem a criação e a edição", len(versions) == 2,
              [len(v["pares"]) for v in versions])
    loan = ctx.ledger.entry(index=outcome["loan_id"])
    ctx.check("o Loan ativo mantém o par registrado na originação",
              pair_of(ctx, loan) == f"(emissor_1, {TYPE_B})", pair_of(ctx, loan))


def scenario(sid, condition, criterion, expected, run):
    return {"id": sid, "condition": condition, "criterion": criterion, "description": condition,
            "expected": {"pistis": expected}, "run": run}


AUTHORIZATION_SCENARIOS = [
    scenario("A01", "Fluxo de referência.", "Aplicação vinculante.",
             "LoanSet tesSUCCESS; LoanPay tesSUCCESS; LoanDelete tesSUCCESS", run_a01),
    scenario("A02", "O Tomador apresenta credencial do segundo Emissor reconhecido.",
             "Aplicação vinculante (pares alternativos).", f"LoanSet tesSUCCESS, par (emissor_2, {TYPE_B})", run_a02),
    scenario("A03", "O Loan criado é consultado.", "Rastreabilidade por empréstimo.",
             f"Loan com CredentialIssuer/CredentialType (emissor_1, {TYPE_B})", run_a03),
    scenario("A04", "Uma conta sem relação com o Vault executa a consulta a partir do VaultID (observador).",
             "Legibilidade da política.", "política e pares dos Loans legíveis no observador", run_a04),
    scenario("A05", "A credencial é revogada após a originação, e o Tomador paga e encerra o empréstimo.",
             "Continuidade da obrigação.", "LoanPay tesSUCCESS; LoanDelete tesSUCCESS", run_a05),
    scenario("A06", "Um segundo Vault, cujo domínio aceita o mesmo par, origina empréstimo ao mesmo Tomador.",
             "Reutilização da atestação.", "LoanSet no segundo Vault tesSUCCESS", run_a06),
    scenario("A07", "Os pares do domínio de Tomadores são editados com empréstimo ativo.",
             "Estabilidade da política (histórico).", "PermissionedDomainSet tesSUCCESS", run_a07),
]
