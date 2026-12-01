"""Cenários de rejeição C01-C11 (Quadro qua:cenarios-rejeicao do Cap. 5).

C01-C07 alteram o credenciamento do Tomador e rodam também na linha de base e na
Devnet; ali, sem a extensão, o esperado é que o ledger aceite o LoanSet. Cada um é
dividido em `prepare` (estado do Tomador) e `examine` (originação), para que a
Devnet possa preparar todos durante a subscrição do Vault fechado e originar todos
na fase de investimento.
"""

from tests.scenarios.evidence import ScenarioAbort
from tests.scenarios.fixtures import (
    TYPE_A, TYPE_B, TYPE_DEP, credential_delete, credentials_of, deposit_tx, domain_tx,
    issue, loan_proposal, loans_of, originate, policy_check, standard_fixture, vault_tx, wait_close_time_after,
)
from tests.scenarios.ledger import RpcError
from tests.scenarios.evidence import created

NO_LEDGER_CHECK = "tesSUCCESS"


# Preparação do Tomador em C01-C07 ------------------------------------------

def prep_c01(ctx, fx):
    return {}


def prep_c02(ctx, fx):
    issue(ctx, "emissor_1", "tomador", TYPE_B, accept=False)
    return {}


def prep_c03(ctx, fx):
    expiration = ctx.ledger.close_time() + 20
    issue(ctx, "emissor_1", "tomador", TYPE_B, expiration=expiration)
    ctx.objects["expiration"] = expiration
    return {"wait_until": expiration}


def prep_c04(ctx, fx):
    issue(ctx, "emissor_1", "tomador", TYPE_B)

    def revoke():
        ctx.send("emissor_1 revoga a credencial (CredentialDelete) após as duas assinaturas",
                 credential_delete(ctx, "emissor_1", "tomador", TYPE_B), "emissor_1")
    return {"before_submit": revoke}


def prep_c05(ctx, fx):
    issue(ctx, "emissor_externo", "tomador", TYPE_B)
    return {}


def prep_c06(ctx, fx):
    issue(ctx, "emissor_1", "tomador", TYPE_A)
    return {}


def prep_c07(ctx, fx):
    issue(ctx, "emissor_1", "tomador", TYPE_DEP)
    # A credencial de fato autoriza depósitos no mesmo Vault, mas não a tomada.
    ctx.send("tomador deposita no Vault com a credencial de Depositante", deposit_tx(fx["vault_id"], 1), "tomador")
    return {}


def examine_credential(ctx, fx, prep):
    if prep.get("wait_until"):
        wait_close_time_after(ctx, prep["wait_until"], "expiração da credencial")
    ctx.objects["credenciais_do_tomador_antes"] = credentials_of(ctx, "tomador")
    ctx.objects["verificacao_aplicacao_na_proposta"] = policy_check(
        ctx.ledger, fx["borrower_domain"], ctx.addr("tomador"))

    def before_submit():
        if prep.get("before_submit"):
            prep["before_submit"]()
        ctx.objects["verificacao_aplicacao_na_submissao"] = policy_check(
            ctx.ledger, fx["borrower_domain"], ctx.addr("tomador"))

    outcome = originate(ctx, fx, before_submit=before_submit)
    ctx.obtained = outcome["code"]
    if prep.get("wait_until") and ctx.network["pistis"]:
        after = credentials_of(ctx, "tomador")
        ctx.objects["credenciais_do_tomador_depois"] = after
        ctx.check("o tecEXPIRED apagou a credencial expirada do ledger",
                  outcome["code"] == "tecEXPIRED" and not any(c["credential_type"] == TYPE_B for c in after),
                  {"antes": ctx.objects["credenciais_do_tomador_antes"], "depois": after})
    pistis_code = ctx.scenario["pistis_expected"]
    ctx.check("a verificação da política (espelho fora do ledger) recusaria o Tomador na submissão",
              ctx.objects["verificacao_aplicacao_na_submissao"] == pistis_code,
              ctx.objects["verificacao_aplicacao_na_submissao"])
    if outcome["code"] == "tesSUCCESS":
        loan = ctx.objects["LoanSet"]["loan"]
        ctx.objects["par_no_loan"] = {k: loan.get(k) for k in ("CredentialIssuer", "CredentialType")}
        delta = (ctx.objects["LoanSet"]["depois"]["saldo_tomador_drops"]
                 - ctx.objects["LoanSet"]["antes"]["saldo_tomador_drops"])
        ctx.check("principal transferido ao Tomador sem credencial válida", delta > 0, {"delta_drops": delta})


def credential_scenario(sid, condition, prepare, pistis_expected, extra=()):
    def run(ctx):
        fx = standard_fixture(ctx, extra=extra)
        examine_credential(ctx, fx, prepare(ctx, fx))
    return {"id": sid, "condition": condition, "criterion": "Aplicação vinculante.",
            "description": f"{condition} Fluxo de referência com apenas essa condição alterada.",
            "pistis_expected": pistis_expected,
            "expected": {"pistis": pistis_expected, "baseline": NO_LEDGER_CHECK, "devnet": NO_LEDGER_CHECK},
            "prepare": prepare, "examine": examine_credential, "extra": extra, "run": run}


CREDENTIAL_SCENARIOS = [
    credential_scenario("C01", "O Tomador não possui credencial.", prep_c01, "tecNO_PERMISSION"),
    credential_scenario("C02", "A credencial foi emitida, mas não aceita.", prep_c02, "tecNO_PERMISSION"),
    credential_scenario("C03", "A credencial está expirada.", prep_c03, "tecEXPIRED"),
    credential_scenario("C04", "A credencial é revogada depois da assinatura de LoanSet e antes de seu "
                        "processamento.", prep_c04, "tecNO_PERMISSION"),
    credential_scenario("C05", "A credencial é de Emissor não reconhecido pelo domínio.", prep_c05,
                        "tecNO_PERMISSION", extra=("emissor_externo",)),
    credential_scenario("C06", "A credencial é de Emissor reconhecido, mas de tipo não aceito "
                        f"({TYPE_A}).", prep_c06, "tecNO_PERMISSION"),
    credential_scenario("C07", "A credencial é válida apenas para o domínio de Depositantes.", prep_c07,
                        "tecNO_PERMISSION"),
]
CREDENTIAL_SCENARIOS[3]["criterion"] = "Aplicação no momento do processamento."
CREDENTIAL_SCENARIOS[6]["criterion"] = "Aplicação vinculante (políticas distintas)."
CREDENTIAL_SCENARIOS[2]["description"] += " Na rede PoC, confere também que o tecEXPIRED apaga a credencial."


# C08-C11: referências e configuração do Vault (só na rede PoC) -------------

def run_c08(ctx):
    fx = standard_fixture(ctx)
    issue(ctx, "emissor_1", "tomador", TYPE_B)
    # O LoanSet não tem mais VaultID: o Vault é sempre o do Loan Broker, sem referência a conferir.
    # O nó recusa o campo ao ler a transação, antes de qualquer verificação: não há engine_result.
    tx = loan_proposal(ctx, fx, vault_id=fx["vault_id"])
    loans_before = loans_of(ctx, "tomador")
    try:
        engine, _ = ctx.ledger.submit(tx)
        ctx.obtained = engine
    except RpcError as exc:
        ctx.obtained = str(exc)
        ctx.objects["LoanSet com VaultID"] = {"erro": str(exc), "detalhe": exc.detail, "VaultID": tx["VaultID"]}
        ctx.check("o nó aponta o VaultID como campo não permitido", "VaultID" in (exc.detail or ""), exc.detail)
    ctx.check("nenhum Loan criado", loans_of(ctx, "tomador") == loans_before)


def run_c09(ctx):
    fx = standard_fixture(ctx)
    issue(ctx, "emissor_1", "tomador", TYPE_B)
    ctx.send("PermissionedDomainDelete do domínio de Tomadores",
             {"TransactionType": "PermissionedDomainDelete", "DomainID": fx["borrower_domain"]}, "loan_broker")
    vault = ctx.ledger.entry(index=fx["vault_id"])
    ctx.objects["vault_apos_exclusao"] = {"BorrowerDomainID": vault.get("BorrowerDomainID")}
    ctx.check("o Vault continua apontando para o domínio excluído",
              vault.get("BorrowerDomainID") == fx["borrower_domain"])
    outcome = originate(ctx, fx)
    ctx.obtained = outcome["code"]


def vault_set(ctx, label, fx, domain_id):
    return ctx.send(label, {"TransactionType": "VaultSet", "VaultID": fx["vault_id"],
                            "BorrowerDomainID": domain_id}, "loan_broker", expect=None)["code"]


def run_c10(ctx):
    fx = standard_fixture(ctx)
    issue(ctx, "emissor_1", "tomador", TYPE_B)
    loan = originate(ctx, fx)
    if loan["code"] != "tesSUCCESS":
        raise ScenarioAbort(f"originação de referência falhou: {loan['code']}")
    replacement = ctx.send("novo domínio de Tomadores", domain_tx(ctx, [("emissor_1", TYPE_B)]), "loan_broker")
    new_domain = created(replacement["meta"], "PermissionedDomain")[0]
    ctx.objects["dominio_substituto"] = new_domain
    issuance = ctx.ledger.entry(mpt_issuance=ctx.ledger.entry(index=fx["vault_id"])["ShareMPTID"])
    ctx.objects["cotas_em_circulacao"] = issuance.get("OutstandingAmount")
    ctx.obtained = vault_set(ctx, "VaultSet troca BorrowerDomainID com empréstimo ativo", fx, new_domain)
    ctx.note("Com empréstimo ativo há necessariamente cotas em circulação; o VaultSet do fork recusa já pela "
             "primeira condição (OutstandingAmount != 0). As etapas complementares isolam a condição do Loan.")
    # Etapas complementares: sem cotas, o Loan quitado ainda impede a troca; após LoanDelete, ela passa.
    pay = ctx.send("LoanPay", {"TransactionType": "LoanPay", "LoanID": loan["loan_id"],
                               "Amount": str(ctx.objects["LoanSet"]["campos"]["PrincipalRequested"])}, "tomador")
    available = ctx.ledger.entry(index=fx["vault_id"])["AssetsAvailable"]
    ctx.send("depositante resgata todo o Vault", {"TransactionType": "VaultWithdraw", "VaultID": fx["vault_id"],
                                                  "Amount": str(available)}, "depositante")
    issuance = ctx.ledger.entry(mpt_issuance=ctx.ledger.entry(index=fx["vault_id"])["ShareMPTID"])
    no_shares = vault_set(ctx, "VaultSet sem cotas, com Loan quitado presente", fx, new_domain)
    ctx.check("sem cotas, o Loan quitado ainda impede a troca (tecHAS_OBLIGATIONS)",
              no_shares == "tecHAS_OBLIGATIONS",
              {"OutstandingAmount": issuance.get("OutstandingAmount", "0"), "codigo": no_shares})
    ctx.send("LoanDelete", {"TransactionType": "LoanDelete", "LoanID": loan["loan_id"]}, "tomador")
    after = vault_set(ctx, "VaultSet após LoanDelete", fx, new_domain)
    ctx.check("após LoanDelete, a troca é aceita", after == "tesSUCCESS", after)
    ctx.objects["vault_final"] = {"BorrowerDomainID": ctx.ledger.entry(index=fx["vault_id"]).get("BorrowerDomainID")}


def run_c11(ctx):
    fx = standard_fixture(ctx)
    # Sem cotas nem Loan, nenhuma obrigação impede a troca: só a regra de remoção pode recusar.
    available = ctx.ledger.entry(index=fx["vault_id"])["AssetsAvailable"]
    ctx.send("depositante resgata todo o Vault", {"TransactionType": "VaultWithdraw", "VaultID": fx["vault_id"],
                                                  "Amount": str(available)}, "depositante")
    ctx.obtained = vault_set(ctx, "VaultSet remove BorrowerDomainID (valor zero)", fx, "0" * 64)
    vault = ctx.ledger.entry(index=fx["vault_id"])
    ctx.objects["vault_apos_tentativa"] = {"BorrowerDomainID": vault.get("BorrowerDomainID")}
    ctx.check("o Vault continua com a política de Tomadores",
              vault.get("BorrowerDomainID") == fx["borrower_domain"], vault.get("BorrowerDomainID"))


REFERENCE_SCENARIOS = [
    {"id": "C08", "condition": "O LoanSet informa VaultID.",
     "criterion": "Aplicação vinculante (referências).", "expected": {"pistis": "invalidTransaction"},
     "description": "LoanSet com o VaultID do próprio Loan Broker; o campo não existe mais e a transação é recusada "
                    "antes do ledger. O Vault é sempre o associado ao Loan Broker.",
     "run": run_c08},
    {"id": "C09", "condition": "O domínio indicado por BorrowerDomainID foi excluído após a criação do Vault.",
     "criterion": "Aplicação vinculante (referências).", "expected": {"pistis": "tecOBJECT_NOT_FOUND"},
     "description": "PermissionedDomainDelete do domínio de Tomadores e LoanSet com credencial válida.",
     "run": run_c09},
    {"id": "C10", "condition": "Tenta-se substituir BorrowerDomainID com empréstimo ativo.",
     "criterion": "Estabilidade da política.", "expected": {"pistis": "tecHAS_OBLIGATIONS"},
     "description": "VaultSet com novo BorrowerDomainID enquanto há Loan ativo; complementos sem cotas e após LoanDelete.",
     "run": run_c10},
    {"id": "C11", "condition": "Tenta-se remover BorrowerDomainID do Vault.",
     "criterion": "Estabilidade da política.", "expected": {"pistis": "tecNO_PERMISSION"},
     "description": "VaultSet com BorrowerDomainID zero num Vault sem cotas nem Loan; a política não pode ser retirada.",
     "run": run_c11},
]


# Linha de base: a extensão está desabilitada ---------------------------------

def run_base01(ctx):
    fx = standard_fixture(ctx)
    issue(ctx, "emissor_1", "tomador", TYPE_B)
    vault = ctx.send("VaultCreate com BorrowerDomainID",
                     vault_tx(ctx, fx["depositor_domain"], fx["borrower_domain"]), "loan_broker", expect=None)
    ctx.obtained = f"VaultCreate {vault['code']}"


BASELINE_SCENARIOS = [
    {"id": "BASE01", "condition": "Campo da extensão (BorrowerDomainID) sem PistisLending.",
     "criterion": "Linha de base.", "expected": {"baseline": "VaultCreate temDISABLED"},
     "description": "Na rede sem PistisLending, os campos novos são recusados em preflight.",
     "run": run_base01},
]
