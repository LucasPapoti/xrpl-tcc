"""Cenário R01: reprodução roteirizada do caso Orthogonal Trading (Maple / M11 Credit, 2022).

    python -m tests.cenarios.caso_real [--out arquivo.json] [--sem-r01b]

Cenário ILUSTRATIVO (roteiro da T06, seção 5), não validação de eficácia no mundo real.
Valores escalados: 1 XRP de teste = US$ 1 milhão. Três execuções no mesmo nó:

- ``R01``: Vault com ``BorrowerDomainID`` (extensão ``PistisLending``) e ``LoanSet`` com ``VaultID``;
- ``BL-R01``: mesmo roteiro, Vault sem ``BorrowerDomainID`` e ``LoanSet`` sem ``VaultID``
  (comportamento do XLS-66 original);
- ``R01b``: variante Auros Global (prorrogação após alerta, quitada integralmente).

Passos de R01: (0) montagem; (1) Emissor terceiro credencia T-Orthogonal e T2; (2) L1, L2 (T) e
L3 (T2) originados; (3) pagamentos regulares (L1 parcela 1; L3 quitado e excluído); (4) sinal de
deterioração -> ``CredentialDelete``; (5b) L5 assinado pelas duas partes antes da revogação e
submetido depois; (5a) L4 assinado depois da revogação; (6a) L1 quitado; (6b) L2: ``LoanManage``
impair -> default antes da carência (controle, ``tecTOO_SOON``) -> default após a carência,
com consumo da First-Loss Capital; (7) consulta somente leitura da conta X, sem relação com o Vault.

Usa o ``close_time`` do ledger validado para a carência (nunca o relógio local). Nenhuma seed ou
chave privada é gravada.
"""

import argparse
import json
import platform
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal
from importlib.metadata import version
from pathlib import Path

from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.depositante.consult_policy import consult_policy
from tests.loan_broker import set_loan_broker
from tests.utils.common import JSON_RPC_URL, PROJECT_DIR, rpc, text_hex

DEFAULT_OUT = PROJECT_DIR / "tests" / "cenarios" / "output" / "T07-caso-real-poc.json"

XRP = 1_000_000
ESCALA = {
    "fator": "1 XRP de teste = US$ 1 milhão",
    "drops_por_xrp": XRP,
    "nota": "valores só ilustrativos; proporções entre depósitos, cobertura e empréstimos não "
            "reproduzem as do pool da M11 (as tabelas por empréstimo da M11 estão só em imagem)",
}
CRED_RESTRUCT = "PISTIS:CREDIT-ELIG:B:RESTRUCT:v1"
DEPOSITOS_XRP = {"D1": 30, "D2": 20}
COBERTURA_XRP = 5
COVER_RATE_MINIMUM = set_loan_broker.COVER_RATE_MINIMUM  # 10% (décimos de ponto-base)
COVER_RATE_LIQUIDATION = 25000                           # 25%, igual à bateria T03
GRACE_S = 60                                             # mínimo permitido (T00)
TERMOS = {
    "L1": {"tomador": "T", "principal": 10, "parcelas": 2, "intervalo": 3600},
    "L2": {"tomador": "T", "principal": 16, "parcelas": 1, "intervalo": 60},
    "L3": {"tomador": "T2", "principal": 10, "parcelas": 1, "intervalo": 3600},
    "L4": {"tomador": "T", "principal": 10, "parcelas": 1, "intervalo": 3600},
    "L5": {"tomador": "T", "principal": 10, "parcelas": 1, "intervalo": 3600},
}
TERMOS_R01B = {
    "La": {"tomador": "T-Auros", "principal": 10, "parcelas": 1, "intervalo": 3600},
    "Lprorrog": {"tomador": "T-Auros", "principal": 10, "parcelas": 1, "intervalo": 3600},
    "Lb": {"tomador": "T-Auros", "principal": 10, "parcelas": 1, "intervalo": 3600},
}
LSF_LOAN_DEFAULT = 0x00010000
LSF_LOAN_IMPAIRED = 0x00020000
TF_LOAN_DEFAULT = 0x00010000
TF_LOAN_IMPAIR = 0x00020000

# Linha do tempo real (T06, caso 1 e caso 2), por passo do roteiro.
MOMENTO_REAL = {
    "0": "Pool USDC/wETH da M11 Credit na Maple 1.0, com Pool Cover (primeira perda).",
    "1": "Credenciamento da Orthogonal Trading pela M11/Maple (KYC/KYB e aprovação off-chain; "
         "não havia Emissor independente).",
    "2": "Oito empréstimos à Orthogonal, cerca de US$ 36 mi [imprensa], originados em 2022.",
    "3": "Outros tomadores pagam; a concentração na Orthogonal sobe de 14% (USDC) e 18% (wETH) "
         "em 1/9/2022 para a 'maioria significativa' do saldo em dez/2022.",
    "4": "Nov/2022: a Orthogonal declara exposição de só US$ 2,5 mi à FTX [imprensa]; 3/12/2022: "
         "admite perdas maiores. A revogação por um Emissor é HIPOTÉTICA (não existiu no caso).",
    "5": "Não foi localizada originação nem prorrogação para a Orthogonal depois de 6/11/2022; "
         "os passos 5a/5b mostram o que o protocolo faria com uma tentativa de rollover.",
    "6a": "Empréstimos de outros tomadores seguem sendo pagos.",
    "6b": "4/12/2022: parcela de principal não paga e notice of default; 13/12/2022: default "
          "on-chain; Pool Cover executado (463.650 USDC + 121.292 MPL no pool USDC, entre outros).",
    "7": "5/12/2022: depositantes informados por post da M11; relatórios mensais em PDF.",
}


# --- utilidades ------------------------------------------------------------------------

def drops(valor_xrp):
    return str(int(Decimal(str(valor_xrp)) * XRP))


def em_xrp(valor):
    if valor is None:
        return None
    return float(Decimal(str(valor)) / XRP)


def code(rec):
    return rec.get("result") or f"{rec.get('engine_result')} (não incluída)"


def resumo_tx(rec):
    return {k: rec.get(k) for k in ("label", "tx_type", "account", "engine_result", "result",
                                    "hash", "ledger_index", "fee_drops")}


def git_head():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_DIR, capture_output=True,
                              text=True).stdout.strip()
    except OSError:
        return None


class Roteiro:
    """Acumula passos, transações e verificações de uma execução."""

    def __init__(self, id_, titulo):
        self.dados = {"id": id_, "titulo": titulo, "ambiente": None, "passos": [],
                      "financeiro": {}, "consulta_depositante": None, "verificacoes": {},
                      "status": None, "erro": None}
        self.transacoes = []

    def passo(self, numero, descricao, esperado):
        p = {"passo": numero,
             "momento_real": MOMENTO_REAL.get(numero) or MOMENTO_REAL.get(numero.rstrip("ab")),
             "descricao": descricao, "esperado": esperado, "obtido": None,
             "conforme": None, "transacoes": [], "evidencias": {}}
        self.dados["passos"].append(p)
        return p

    def tx(self, p, rec):
        self.transacoes.append(rec)
        p["transacoes"].append(resumo_tx(rec))
        return rec

    def checar(self, nome, valor):
        self.dados["verificacoes"][nome] = bool(valor)
        return bool(valor)


def exigir(rec, esperado="tesSUCCESS"):
    if rec.get("result") != esperado:
        raise L.SetupError(f"{rec['label']}: esperado {esperado}, obtido {code(rec)}")
    return rec


# --- montagem -------------------------------------------------------------------------

def montar_r01(nome, vincular):
    e = A.nova_conta("emissor_terceiro")
    lb = A.nova_conta("loan_broker")
    contas = {"T": A.nova_conta("T-Orthogonal"), "T2": A.nova_conta("T2-outro_tomador"),
              "D2": A.nova_conta("D2-depositante"), "X": A.nova_conta("X-conta_sem_relacao")}
    d1 = A.nova_conta("D1-depositante")
    env = A.Ambiente(nome, lb, [e], d1, contas, vault_vincula_tomador=vincular)
    env.pares_tomador = [(e, A.CRED_B)]
    A.financiar([lb, e, d1] + list(contas.values()), env.setup)
    d2 = contas["D2"]
    r = L.batch([
        ({"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": A.pares_json([(e, A.CRED_DEPOSITANTE)])},
         lb.wallet, "PermissionedDomainSet (Depositantes)"),
        ({"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": A.pares_json([(e, A.CRED_B)])},
         lb.wallet, "PermissionedDomainSet (Tomadores)"),
        ({"TransactionType": "CredentialCreate", "Subject": d1.address,
          "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, e.wallet, "CredentialCreate (D1)"),
        ({"TransactionType": "CredentialCreate", "Subject": d2.address,
          "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, e.wallet, "CredentialCreate (D2)"),
    ])
    env.setup.extend(r)
    env.depositor_domain_id = L.created(r[0], "PermissionedDomain")
    env.borrower_domain_id = L.created(r[1], "PermissionedDomain")
    r = L.batch([
        (A.vault_create_tx(env.depositor_domain_id, env.borrower_domain_id if vincular else None),
         lb.wallet, "VaultCreate"),
        ({"TransactionType": "CredentialAccept", "Issuer": e.address,
          "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, d1.wallet, "CredentialAccept (D1)"),
        ({"TransactionType": "CredentialAccept", "Issuer": e.address,
          "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, d2.wallet, "CredentialAccept (D2)"),
    ])
    env.setup.extend(r)
    env.vault_id = L.created(r[0], "Vault")
    env.share_mpt_id = L.entry(env.vault_id)["ShareMPTID"]
    r = L.batch([
        ({"TransactionType": "LoanBrokerSet", "VaultID": env.vault_id,
          "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
          "CoverRateMinimum": COVER_RATE_MINIMUM, "CoverRateLiquidation": COVER_RATE_LIQUIDATION,
          "ManagementFeeRate": 0}, lb.wallet, "LoanBrokerSet"),
        ({"TransactionType": "VaultDeposit", "VaultID": env.vault_id,
          "Amount": drops(DEPOSITOS_XRP["D1"])}, d1.wallet, "VaultDeposit (D1)"),
        ({"TransactionType": "VaultDeposit", "VaultID": env.vault_id,
          "Amount": drops(DEPOSITOS_XRP["D2"])}, d2.wallet, "VaultDeposit (D2)"),
    ])
    env.setup.extend(r)
    env.loan_broker_id = L.created(r[0], "LoanBroker")
    env.loan_broker_account = L.entry(env.loan_broker_id)["Account"]
    r = L.batch([({"TransactionType": "LoanBrokerCoverDeposit",
                   "LoanBrokerID": env.loan_broker_id, "Amount": drops(COBERTURA_XRP)},
                  lb.wallet, "LoanBrokerCoverDeposit (First-Loss Capital)")])
    env.setup.extend(r)
    return env


# --- empréstimos ------------------------------------------------------------------------

def loanset_tx(env, tomador, termos):
    tx = {"TransactionType": "LoanSet", "LoanBrokerID": env.loan_broker_id,
          "Counterparty": tomador.address, "PrincipalRequested": drops(termos["principal"]),
          "PaymentTotal": termos["parcelas"], "PaymentInterval": termos["intervalo"],
          "GracePeriod": GRACE_S, "InterestRate": 0, "LoanOriginationFee": "0",
          "LoanServiceFee": "0", "ClosePaymentFee": "0"}
    if env.vault_vincula_tomador:
        tx["VaultID"] = env.vault_id
    return tx


def assinar(env, termos):
    tomador = env.extras[termos["tomador"]]
    signed = L.sign(loanset_tx(env, tomador, termos), env.broker.wallet)
    return L.countersign(signed, tomador.wallet)


def originar(env, nome, termos, signed=None):
    tomador = env.extras[termos["tomador"]]
    signed = signed or assinar(env, termos)
    antes = A.foto(env, tomador)
    rec = L.submit_wait(signed, f"LoanSet {nome}")
    depois = A.foto(env, tomador)
    ef = A.efeitos(antes, depois, rec)
    loan_id = L.created(rec, "Loan")
    if loan_id:
        ef["loan"] = A.loan_publico(loan_id)
    ef["sem_efeitos"] = A.sem_efeitos(ef)
    return rec, ef, loan_id


def loan_estado(loan_id, ledger_index="validated"):
    node = L.entry(loan_id, ledger_index)
    if node is None:
        return {"LoanID": loan_id, "existe": False}
    flags = int(node.get("Flags", 0))
    return {
        "LoanID": loan_id, "existe": True, "Borrower": node.get("Borrower"),
        "CredentialIssuer": node.get("CredentialIssuer"),
        "CredentialType": A.decode_hex(node.get("CredentialType")),
        "PrincipalOutstanding": node.get("PrincipalOutstanding"),
        "TotalValueOutstanding": node.get("TotalValueOutstanding"),
        "PeriodicPayment": node.get("PeriodicPayment"),
        "PaymentRemaining": node.get("PaymentRemaining"),
        "StartDate": node.get("StartDate"), "PaymentInterval": node.get("PaymentInterval"),
        "GracePeriod": node.get("GracePeriod"),
        "NextPaymentDueDate": node.get("NextPaymentDueDate"),
        "Flags": flags, "default": bool(flags & LSF_LOAN_DEFAULT),
        "impaired": bool(flags & LSF_LOAN_IMPAIRED),
    }


def pagar(tomador, loan_id, label):
    node = L.entry(loan_id)
    amount = Decimal(str(node["PeriodicPayment"])).to_integral_value(rounding=ROUND_CEILING)
    return L.send({"TransactionType": "LoanPay", "LoanID": loan_id, "Amount": str(int(amount)),
                   "Flags": 0}, tomador.wallet, label)


def gerir(env, loan_id, flags, label):
    return L.send({"TransactionType": "LoanManage", "LoanID": loan_id, "Flags": flags},
                  env.broker.wallet, label)


def financeiro(env):
    v = L.entry(env.vault_id) or {}
    lb = L.entry(env.loan_broker_id) or {}
    mpt = rpc("ledger_entry", mpt_issuance=env.share_mpt_id,
              ledger_index="validated").get("node") or {}
    ledger = L.validated_ledger()
    bruto = {"AssetsTotal": v.get("AssetsTotal"), "AssetsAvailable": v.get("AssetsAvailable"),
             "LossUnrealized": v.get("LossUnrealized", "0"),
             "CoverAvailable": lb.get("CoverAvailable"), "DebtTotal": lb.get("DebtTotal", "0"),
             "cotas_em_circulacao": mpt.get("OutstandingAmount")}
    out = {"ledger_index": ledger["ledger_index"], "close_time": ledger["close_time"],
           "drops": bruto, "xrp": {k: em_xrp(val) for k, val in bruto.items()
                                   if k != "cotas_em_circulacao"}}
    if bruto["cotas_em_circulacao"] and bruto["AssetsTotal"] is not None:
        out["valor_por_cota_drops"] = float(Decimal(str(bruto["AssetsTotal"]))
                                            / Decimal(str(bruto["cotas_em_circulacao"])))
    return out


def cobertura_esperada(debt_total_drops, exposicao_drops, cover_available_drops):
    """XLS-66 §3.2.3.2 (LoanManage::defaultLoan): min(DebtTotal x CRM x CRL, exposição, cobertura)."""
    debt = Decimal(str(debt_total_drops))
    minimo = (debt * COVER_RATE_MINIMUM / Decimal(100_000)).to_integral_value(ROUND_CEILING)
    liquidavel = (minimo * COVER_RATE_LIQUIDATION / Decimal(100_000)).to_integral_value(ROUND_CEILING)
    return int(min(liquidavel, Decimal(str(exposicao_drops)), Decimal(str(cover_available_drops))))


# --- consulta do Depositante (conta X, somente leitura) ----------------------------------

def _account_tx_meta(account):
    out, marker = [], None
    while True:
        params = {"account": account, "ledger_index_min": -1, "ledger_index_max": -1,
                  "limit": 200, "forward": True}
        if marker:
            params["marker"] = marker
        result = rpc("account_tx", **params)
        for item in result.get("transactions", []):
            tx = item.get("tx_json") or item.get("tx") or {}
            out.append({"hash": item.get("hash") or tx.get("hash"),
                        "ledger_index": item.get("ledger_index") or tx.get("ledger_index"),
                        "tx": tx, "meta": item.get("meta") or {}})
        marker = result.get("marker")
        if not marker:
            return out


def _loan_criado(meta):
    for node in meta.get("AffectedNodes", []):
        c = node.get("CreatedNode", {})
        if c.get("LedgerEntryType") == "Loan":
            return c["LedgerIndex"], c.get("NewFields", {})
    return None, {}


def consulta_depositante(env):
    """Reconstrói, só com RPC de leitura, a política, o par de cada Loan e a revogação."""
    x = env.extras["X"]
    politica = consult_policy(env.vault_id)
    owner = politica["vault"]["Owner"]
    revogacoes = [h for h in politica["historico"] if h["TransactionType"] == "CredentialDelete"
                  and h["result"] == "tesSUCCESS"]
    gestoes = [h for h in politica["historico"] if h["TransactionType"] == "LoanManage"]

    originacoes, recusas = [], []
    for item in _account_tx_meta(owner):
        tx = item["tx"]
        if tx.get("TransactionType") != "LoanSet" or tx.get("LoanBrokerID") != env.loan_broker_id:
            continue
        resultado = item["meta"].get("TransactionResult")
        base = {"hash": item["hash"], "ledger_index": item["ledger_index"], "resultado": resultado,
                "Borrower": tx.get("Counterparty"), "PrincipalRequested": tx.get("PrincipalRequested"),
                "LoanSet_com_VaultID": "VaultID" in tx}
        loan_id, campos = _loan_criado(item["meta"])
        if resultado != "tesSUCCESS" or not loan_id:
            revogada_antes = [r for r in revogacoes if r["Subject"] == tx.get("Counterparty")
                              and r["ledger_index"] < item["ledger_index"]]
            base["revogacao_anterior_do_tomador"] = revogada_antes[-1]["hash"] if revogada_antes else None
            recusas.append(base)
            continue
        issuer = campos.get("CredentialIssuer")
        ctype_hex = campos.get("CredentialType")
        ctype = A.decode_hex(ctype_hex)
        par = {"Issuer": issuer, "CredentialType": ctype} if issuer else None
        credencial = None
        revogacao = None
        if par:
            node, _, err = L.credential_entry(tx.get("Counterparty"), issuer, ctype_hex)
            credencial = {"existe": node is not None, "erro_ledger_entry": err}
            rs = [r for r in revogacoes if r["Subject"] == tx.get("Counterparty")
                  and r["Account"] == issuer and r["CredentialType"] == ctype]
            if rs:
                revogacao = {"hash": rs[-1]["hash"], "ledger_index": rs[-1]["ledger_index"]}
        estado = loan_estado(loan_id)
        eventos_tomador = [{"TransactionType": t["tx"]["TransactionType"], "hash": t["hash"],
                            "ledger_index": t["ledger_index"],
                            "resultado": t["meta"].get("TransactionResult")}
                           for t in _account_tx_meta(tx.get("Counterparty"))
                           if t["tx"].get("LoanID") == loan_id
                           and t["tx"]["TransactionType"] in ("LoanPay", "LoanDelete")]
        eventos_broker = [g for g in gestoes if g["LoanID"] == loan_id]
        originacoes.append({
            **base, "LoanID": loan_id, "par_registrado_no_Loan": par,
            "credencial_hoje": credencial, "revogacao_da_credencial": revogacao,
            "originado_antes_da_revogacao": (revogacao is not None
                                             and item["ledger_index"] < revogacao["ledger_index"]),
            "estado_atual": "excluído (quitado e removido)" if not estado["existe"] else
                            ("inadimplente (default)" if estado["default"] else
                             "quitado" if estado["PaymentRemaining"] in (0, None) else
                             "impaired" if estado["impaired"] else "em curso"),
            "objeto_atual": estado, "pagamentos_e_exclusao": eventos_tomador,
            "LoanManage": eventos_broker,
        })
    return {
        "consulente": {"address": x.address,
                       "objetos_no_ledger": [o["LedgerEntryType"] for o in L.account_objects(x.address)],
                       "transacoes_assinadas": len([t for t in _account_tx_meta(x.address)
                                                    if t["tx"].get("Account") == x.address])},
        "metodo": "RPC somente leitura (ledger_entry, account_objects, account_tx) a partir do "
                  "VaultID; rotina consult_policy (A04) + histórico de LoanSet do dono do Vault",
        "politica": politica,
        "originacoes": originacoes,
        "originacoes_recusadas": recusas,
    }


# --- roteiro R01 / BL-R01 ----------------------------------------------------------------

def roteiro_r01(rid, vincular):
    titulo = ("Orthogonal: Vault com BorrowerDomainID (extensão PistisLending)" if vincular else
              "Linha de base: Vault sem BorrowerDomainID e LoanSet sem VaultID (XLS-66 original)")
    R = Roteiro(rid, titulo)
    rejeicao = "tecNO_PERMISSION" if vincular else "tesSUCCESS"
    try:
        env = montar_r01(rid, vincular)
        e, lb, t, t2 = env.emissor, env.broker, env.extras["T"], env.extras["T2"]
        R.dados["ambiente"] = env.resumo()
        R.dados["ambiente"]["termos"] = {k: {**v, "GracePeriod": GRACE_S} for k, v in TERMOS.items()}
        R.dados["ambiente"]["depositos_xrp"] = DEPOSITOS_XRP
        R.dados["ambiente"]["cobertura_xrp"] = COBERTURA_XRP
        R.dados["ambiente"]["CoverRateMinimum"] = COVER_RATE_MINIMUM
        R.dados["ambiente"]["CoverRateLiquidation"] = COVER_RATE_LIQUIDATION
        vault = L.entry(env.vault_id)
        p = R.passo("0", "Montagem: domínios, Vault privado, LoanBroker, depósitos de D1/D2 e "
                         "First-Loss Capital", "tesSUCCESS em todas")
        p["evidencias"]["vault_tem_BorrowerDomainID"] = "BorrowerDomainID" in vault
        p["evidencias"]["setup"] = [resumo_tx(r) for r in env.setup]
        R.dados["financeiro"]["0_montagem"] = financeiro(env)
        p["obtido"] = "tesSUCCESS"
        p["conforme"] = R.checar("vault_conforme_variante", ("BorrowerDomainID" in vault) == vincular)

        # 1. emissão
        p = R.passo("1", "Emissor terceiro emite PISTIS:CREDIT-ELIG:B:v1 a T-Orthogonal e a T2; "
                         "os dois aceitam", "tesSUCCESS; credenciais com lsfAccepted")
        for tom in (t, t2):
            for rec in A.credenciar(e, tom, A.CRED_B, []):
                R.tx(p, rec)
        p["evidencias"]["credenciais_T"] = A.credenciais_de(t)
        p["evidencias"]["credenciais_T2"] = A.credenciais_de(t2)
        ok = all(c["aceita"] for c in p["evidencias"]["credenciais_T"] + p["evidencias"]["credenciais_T2"])
        p["obtido"] = "tesSUCCESS" if ok else "falhou"
        p["conforme"] = R.checar("credenciais_emitidas_e_aceitas", ok)

        # 2. originação
        p = R.passo("2", "Originação em sequência: L1 (T, 10 XRP, 2 parcelas), L2 (T, 16 XRP, "
                         "intervalo e carência de 60 s), L3 (T2, 10 XRP)",
                    "tesSUCCESS; 3 Loan" + (" com CredentialIssuer/CredentialType" if vincular
                                            else " sem CredentialIssuer/CredentialType"))
        loans = {}
        for nome in ("L1", "L2", "L3"):
            rec, ef, loan_id = originar(env, nome, TERMOS[nome])
            R.tx(p, exigir(rec))
            loans[nome] = loan_id
            p["evidencias"][nome] = {"LoanID": loan_id, "loan": ef.get("loan"),
                                     "delta_saldo_tomador": ef["delta_saldo_tomador"]}
        pares = {n: (p["evidencias"][n]["loan"]["CredentialIssuer"],
                     p["evidencias"][n]["loan"]["CredentialType_texto"]) for n in loans}
        esperado_par = (e.address, A.CRED_B) if vincular else (None, None)
        ok = all(v == esperado_par for v in pares.values())
        p["obtido"] = "tesSUCCESS x3; par " + ("(E, B:v1) gravado" if vincular else "ausente") \
            + " em cada Loan"
        p["conforme"] = R.checar("originacoes_com_par_conforme_variante", ok)
        fin2 = financeiro(env)
        R.dados["financeiro"]["2_apos_originacao"] = fin2

        def concentracao_t(fin):
            exp_t = sum(Decimal(str(loan_estado(loans[n]).get("TotalValueOutstanding") or 0))
                        for n in ("L1", "L2"))
            debt = Decimal(str(fin["drops"]["DebtTotal"] or 0))
            return float(exp_t / debt) if debt else None
        p["evidencias"]["concentracao_T_no_DebtTotal"] = concentracao_t(fin2)

        # 3. pagamentos regulares
        p = R.passo("3", "Pagamentos regulares: LoanPay de L1 (parcela 1); L3 quitado (LoanPay) e "
                         "excluído (LoanDelete) por T2", "tesSUCCESS")
        R.tx(p, exigir(pagar(t, loans["L1"], "LoanPay L1 (parcela 1/2)")))
        R.tx(p, exigir(pagar(t2, loans["L3"], "LoanPay L3 (quitação)")))
        R.tx(p, exigir(A.excluir(t2, loans["L3"], "LoanDelete L3")))
        fin = financeiro(env)
        R.dados["financeiro"]["3_apos_pagamentos"] = fin
        p["evidencias"]["concentracao_T_no_DebtTotal"] = concentracao_t(fin)
        p["obtido"] = "tesSUCCESS"
        p["conforme"] = True

        # 4. sinal de deterioração e revogação (L5 pré-assinado antes: variante C04)
        p5b_signed = assinar(env, TERMOS["L5"])
        assinado_em = L.validated_ledger()["ledger_index"]
        p = R.passo("4", "Sinal de deterioração (off-chain: 'exposição não declarada'); Emissor "
                         "revoga a credencial de T-Orthogonal (CredentialDelete)",
                    "tesSUCCESS; credencial ausente; Loans existentes inalterados")
        loans_antes = {n: loan_estado(loans[n]) for n in ("L1", "L2")}
        rev = R.tx(p, exigir(A.revogar(e, t, A.CRED_B, "CredentialDelete (E -> T-Orthogonal)")))
        node, _, err = L.credential_entry(t.address, e.address, text_hex(A.CRED_B))
        loans_depois = {n: loan_estado(loans[n]) for n in ("L1", "L2")}
        campos = lambda s: {n: (v["CredentialIssuer"], v["CredentialType"], v["PrincipalOutstanding"])
                            for n, v in s.items()}
        p["evidencias"].update(
            sinal_off_chain="registro textual: Tomador declarou exposição limitada a uma contraparte "
                            "e depois admitiu perdas maiores (sem dado no ledger)",
            credencial_apos=("ausente" if node is None else "presente"), erro_ledger_entry=err,
            loans_inalterados=campos(loans_antes) == campos(loans_depois),
            L5_assinado_antes_no_ledger=assinado_em)
        ok = node is None and campos(loans_antes) == campos(loans_depois)
        p["obtido"] = f"{code(rev)}; credencial {'ausente' if node is None else 'presente'}"
        p["conforme"] = R.checar("revogacao_sem_efeito_nos_loans_existentes", ok)

        # 5b. L5 assinado antes, submetido depois
        p = R.passo("5b", "Rollover L5 assinado pelo Loan Broker e por T ANTES da revogação, "
                          "submetido DEPOIS", rejeicao + ("; sem Loan nem transferência" if vincular
                                                          else "; Loan criado"))
        rec, ef, l5 = originar(env, "L5", TERMOS["L5"], signed=p5b_signed)
        R.tx(p, rec)
        p["evidencias"]["efeitos"] = ef
        p["obtido"] = code(rec)
        ok = rec.get("result") == rejeicao and (ef["sem_efeitos"] if vincular else bool(l5))
        p["conforme"] = R.checar("L5_presubmetido_" + ("rejeitado" if vincular else "aceito"), ok)

        # 5a. nova originação depois da revogação
        p = R.passo("5a", "Nova originação / renovação L4 para T, assinada depois da revogação",
                    rejeicao + ("; sem Loan nem transferência" if vincular else "; Loan criado"))
        rec, ef, l4 = originar(env, "L4", TERMOS["L4"])
        R.tx(p, rec)
        p["evidencias"]["efeitos"] = ef
        p["obtido"] = code(rec)
        ok = rec.get("result") == rejeicao and (ef["sem_efeitos"] if vincular else bool(l4))
        p["conforme"] = R.checar("L4_" + ("rejeitado" if vincular else "aceito"), ok)
        if l4:
            loans["L4"] = l4
        if l5:
            loans["L5"] = l5

        # 6a. empréstimo em curso segue pagável
        p = R.passo("6a", "L1 segue pagável depois da revogação (LoanPay da parcela 2)",
                    "tesSUCCESS; PaymentRemaining = 0")
        R.tx(p, pagar(t, loans["L1"], "LoanPay L1 (parcela 2/2, após revogação)"))
        est = loan_estado(loans["L1"])
        p["evidencias"]["L1"] = est
        p["obtido"] = f"{code(p['transacoes'][-1])}; PaymentRemaining={est.get('PaymentRemaining') or 0}"
        p["conforme"] = R.checar("L1_pago_apos_revogacao",
                                 p["transacoes"][-1]["result"] == "tesSUCCESS"
                                 and est.get("PaymentRemaining") in (0, None))

        # 6b. inadimplência de L2
        p = R.passo("6b", "L2 em atraso: LoanManage tfLoanImpair; default antes da carência "
                          "(controle); default após NextPaymentDueDate + GracePeriod",
                    "impair tesSUCCESS; default precoce tecTOO_SOON; default tesSUCCESS com "
                    "consumo da First-Loss Capital e perda no Vault")
        fin_antes = financeiro(env)
        imp = R.tx(p, gerir(env, loans["L2"], TF_LOAN_IMPAIR, "LoanManage L2 (tfLoanImpair)"))
        fin_imp = financeiro(env)
        est_imp = loan_estado(loans["L2"])
        cedo = R.tx(p, gerir(env, loans["L2"], TF_LOAN_DEFAULT,
                             "LoanManage L2 (tfLoanDefault antes da carência)"))
        limite = int(est_imp["NextPaymentDueDate"]) + int(est_imp["GracePeriod"])
        espera_ini = time.time()
        apos = L.wait_close_time_after(limite, timeout=240)
        espera_s = round(time.time() - espera_ini, 1)
        fin_pre_def = financeiro(env)
        exposicao = Decimal(str(est_imp["TotalValueOutstanding"]))
        esperada = cobertura_esperada(fin_pre_def["drops"]["DebtTotal"], exposicao,
                                      fin_pre_def["drops"]["CoverAvailable"])
        dft = R.tx(p, gerir(env, loans["L2"], TF_LOAN_DEFAULT,
                            "LoanManage L2 (tfLoanDefault após a carência)"))
        fin_def = financeiro(env)
        est_def = loan_estado(loans["L2"])
        hdr = L.ledger_header(dft["ledger_index"]) if dft.get("ledger_index") else None
        cov_antes = int(Decimal(str(fin_pre_def["drops"]["CoverAvailable"])))
        cov_depois = int(Decimal(str(fin_def["drops"]["CoverAvailable"])))
        tot_antes = Decimal(str(fin_pre_def["drops"]["AssetsTotal"]))
        tot_depois = Decimal(str(fin_def["drops"]["AssetsTotal"]))
        consumida = cov_antes - cov_depois
        p["evidencias"].update(
            L2_apos_impair=est_imp, limite_default_close_time=limite,
            primeiro_validado_apos_limite=apos, espera_s=espera_s,
            ledger_do_default=hdr,
            parent_close_time_do_default_ge_limite=(hdr is not None
                                                    and hdr["parent_close_time"] >= limite),
            L2_apos_default=est_def,
            cobertura_consumida_drops=consumida, cobertura_esperada_drops=esperada,
            perda_realizada_no_Vault_drops=int(tot_antes - tot_depois),
            perda_realizada_no_Vault_xrp=em_xrp(tot_antes - tot_depois),
            parcela_coberta_pela_primeira_perda=float(Decimal(consumida) / exposicao),
            perda_relativa_ao_Vault=float((tot_antes - tot_depois) / tot_antes),
            formula="cobertura = min(DebtTotal x CoverRateMinimum x CoverRateLiquidation, "
                    "exposição do Loan, CoverAvailable) (LoanManage.cpp, defaultLoan)")
        R.dados["financeiro"]["6b_antes_impair"] = fin_antes
        R.dados["financeiro"]["6b_apos_impair"] = fin_imp
        R.dados["financeiro"]["6b_antes_default"] = fin_pre_def
        R.dados["financeiro"]["6b_apos_default"] = fin_def
        p["obtido"] = f"impair {code(imp)}; default precoce {code(cedo)}; default {code(dft)}"
        ok = (imp.get("result") == "tesSUCCESS" and cedo.get("result") == "tecTOO_SOON"
              and dft.get("result") == "tesSUCCESS" and est_def.get("default")
              and consumida == esperada
              and Decimal(str(fin_imp["drops"]["LossUnrealized"])) == exposicao)
        p["conforme"] = R.checar("L2_default_com_cobertura", ok)

        # 7. consulta do Depositante
        p = R.passo("7", "Conta X (sem relação com o Vault) reconstrói, só com leitura do ledger, "
                         "a política, o par de cada Loan, a revogação e as recusas",
                    "par (E, B:v1) em L1–L3; credencial de T inexistente e revogada depois de "
                    "L1/L2; credencial de T2 (L3) vigente; L4/L5 recusados" if vincular else
                    "Loans sem par registrado; política de Tomadores ausente no Vault")
        consulta = consulta_depositante(env)
        R.dados["consulta_depositante"] = consulta
        orig = {o["LoanID"]: o for o in consulta["originacoes"]}
        cons = consulta["consulente"]
        R.checar("consulente_sem_objetos_e_sem_tx", cons["objetos_no_ledger"] == []
                 and cons["transacoes_assinadas"] == 0)
        if vincular:
            ok = all(orig.get(loans[n], {}).get("par_registrado_no_Loan")
                     == {"Issuer": e.address, "CredentialType": A.CRED_B}
                     for n in ("L1", "L2", "L3")) and all(
                orig[loans[n]]["credencial_hoje"]["existe"] is False
                and orig[loans[n]]["originado_antes_da_revogacao"] for n in ("L1", "L2")) \
                and orig[loans["L3"]]["credencial_hoje"]["existe"] is True \
                and orig[loans["L3"]]["revogacao_da_credencial"] is None
            R.checar("consulta_par_por_loan_e_credencial_inexistente", ok)
            rec_hashes = {r["hash"] for r in consulta["originacoes_recusadas"]}
            ok2 = {x["hash"] for x in p_hashes(R, ("5a", "5b"))} <= rec_hashes and all(
                r["resultado"] == "tecNO_PERMISSION" and r["revogacao_anterior_do_tomador"] == rev["hash"]
                for r in consulta["originacoes_recusadas"])
            R.checar("consulta_recusas_apos_revogacao", ok2)
            estados = {n: orig[loans[n]]["estado_atual"] for n in ("L1", "L2", "L3")}
            R.checar("consulta_estados", estados == {"L1": "quitado", "L2": "inadimplente (default)",
                                                     "L3": "excluído (quitado e removido)"})
            p["evidencias"]["estados"] = estados
            p["conforme"] = ok and ok2
        else:
            ok = all(o["par_registrado_no_Loan"] is None for o in consulta["originacoes"]) \
                and consulta["politica"]["politica_tomadores"] is None \
                and len(consulta["originacoes"]) == 5
            R.checar("baseline_loans_sem_par_e_sem_politica", ok)
            p["conforme"] = ok
        p["obtido"] = (f"{len(consulta['originacoes'])} originações, "
                       f"{len(consulta['originacoes_recusadas'])} recusas reconstruídas")
        R.dados["loans"] = loans
        R.dados["status"] = "conforme" if all(R.dados["verificacoes"].values()) else "divergente"
    except Exception as exc:  # registra o erro sem inventar resultado
        R.dados["status"] = "erro"
        R.dados["erro"] = f"{type(exc).__name__}: {exc}"
        R.dados["traceback"] = traceback.format_exc()
    R.dados["transacoes"] = [resumo_tx(r) for r in R.transacoes]
    return R.dados


def p_hashes(R, numeros):
    return [t for p in R.dados["passos"] if p["passo"] in numeros for t in p["transacoes"]]


# --- R01b (Auros) --------------------------------------------------------------------------

def roteiro_r01b():
    R = Roteiro("R01b", "Auros: prorrogação após alerta exige reatestação explícita; quitada")
    try:
        env = A.montar("R01b", extras=("T-Auros",), pares_tomador=lambda es: [(es[0], A.CRED_B)])
        e, t = env.emissor, env.extras["T-Auros"]
        R.dados["ambiente"] = env.resumo()
        R.dados["ambiente"]["termos"] = TERMOS_R01B
        MOMENTO_REAL.update({
            "R1": "Auros Global: empréstimos da M11 (7,5 mi USDC + 8.400 wETH) originados antes "
                  "de nov/2022.",
            "R2": "10/11/2022: Auros informa fundos presos na FTX (alerta).",
            "R3": "13/11/2022: M11 prorroga 2 de 4 empréstimos com garantias adicionais.",
            "R4": "Fev/2023: reestruturação; 8/11/2023: 100% pago com juros.",
        })
        p = R.passo("R1", "Credencial B:v1 e originação La (10 XRP)", "tesSUCCESS")
        for rec in A.credenciar(e, t, A.CRED_B, []):
            R.tx(p, rec)
        rec, ef, la = originar(env, "La", TERMOS_R01B["La"])
        R.tx(p, exigir(rec))
        p["obtido"], p["conforme"] = "tesSUCCESS", True

        p = R.passo("R2", "Alerta -> Emissor revoga B:v1; prorrogação como novo LoanSet",
                    "tecNO_PERMISSION; sem Loan")
        R.tx(p, exigir(A.revogar(e, t, A.CRED_B, "CredentialDelete (alerta)")))
        rec, ef, lx = originar(env, "Lprorrog", TERMOS_R01B["Lprorrog"])
        R.tx(p, rec)
        p["evidencias"]["efeitos"] = ef
        p["obtido"] = code(rec)
        p["conforme"] = R.checar("prorrogacao_sem_reatestacao_rejeitada",
                                 rec.get("result") == "tecNO_PERMISSION" and ef["sem_efeitos"])

        p = R.passo("R3", "Emissor emite PISTIS:CREDIT-ELIG:B:RESTRUCT:v1; Loan Broker inclui o par "
                          "no domínio (PermissionedDomainSet); prorrogação Lb",
                    "tesSUCCESS; Loan Lb com CredentialType = RESTRUCT")
        for rec in A.credenciar(e, t, CRED_RESTRUCT, []):
            R.tx(p, rec)
        R.tx(p, exigir(L.send({"TransactionType": "PermissionedDomainSet",
                               "DomainID": env.borrower_domain_id,
                               "AcceptedCredentials": A.pares_json([(e, A.CRED_B), (e, CRED_RESTRUCT)])},
                              env.broker.wallet, "PermissionedDomainSet (inclui par RESTRUCT)")))
        rec, ef, lb_ = originar(env, "Lb", TERMOS_R01B["Lb"])
        R.tx(p, exigir(rec))
        loan_b = ef.get("loan") or {}
        p["evidencias"]["Lb"] = loan_b
        p["obtido"] = f"{code(rec)}; CredentialType={loan_b.get('CredentialType_texto')}"
        p["conforme"] = R.checar("prorrogacao_com_tipo_restruct",
                                 loan_b.get("CredentialType_texto") == CRED_RESTRUCT
                                 and loan_b.get("CredentialIssuer") == e.address)

        p = R.passo("R4", "Quitação integral: LoanPay de La e de Lb, LoanDelete dos dois",
                    "tesSUCCESS")
        R.tx(p, exigir(pagar(t, la, "LoanPay La (quitação com recursos de Lb)")))
        R.tx(p, exigir(pagar(t, lb_, "LoanPay Lb (quitação)")))
        R.tx(p, exigir(A.excluir(t, la, "LoanDelete La")))
        R.tx(p, exigir(A.excluir(t, lb_, "LoanDelete Lb")))
        hist = consult_policy(env.vault_id)["historico"]
        p["evidencias"]["historico_politica"] = hist
        p["obtido"], p["conforme"] = "tesSUCCESS", True
        R.checar("historico_registra_revogacao_e_edicao",
                 {"CredentialDelete", "PermissionedDomainSet"}
                 <= {h["TransactionType"] for h in hist})
        R.dados["loans"] = {"La": la, "Lb": lb_}
        R.dados["status"] = "conforme" if all(R.dados["verificacoes"].values()) else "divergente"
    except Exception as exc:
        R.dados["status"] = "erro"
        R.dados["erro"] = f"{type(exc).__name__}: {exc}"
        R.dados["traceback"] = traceback.format_exc()
    R.dados["transacoes"] = [resumo_tx(r) for r in R.transacoes]
    return R.dados


# --- executor ----------------------------------------------------------------------------

def linha(reg):
    return f"{reg['id']:7} {reg['status']:10} " + ", ".join(
        f"{p['passo']}={p['obtido']}" for p in reg["passos"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--sem-r01b", action="store_true")
    args = parser.parse_args(argv)
    info = rpc("server_info")["info"]
    meta = {"inicio_utc": datetime.now(timezone.utc).isoformat(), "rpc": JSON_RPC_URL,
            "build_version": info.get("build_version"),
            "complete_ledgers_inicio": info.get("complete_ledgers"),
            "ledger_validado_inicio": L.validated_ledger(), "repo_head": git_head(),
            "python": platform.python_version(), "xrpl_py": version("xrpl-py"),
            "escala": ESCALA, "enquadramento": "cenário ilustrativo roteirizado (T00, ajuste 34); "
            "não é validação de eficácia no mundo real",
            "nota": "seeds e chaves privadas não são gravadas; contas novas por roteiro"}
    t0 = time.time()
    resultados = []
    for fn in (lambda: roteiro_r01("R01", True), lambda: roteiro_r01("BL-R01", False)) + \
            (() if args.sem_r01b else (roteiro_r01b,)):
        reg = fn()
        resultados.append(reg)
        print(linha(reg), flush=True)
        if reg.get("erro"):
            print(reg["traceback"], file=sys.stderr)
    meta["fim_utc"] = datetime.now(timezone.utc).isoformat()
    meta["duracao_s"] = round(time.time() - t0, 1)
    meta["ledger_validado_fim"] = L.validated_ledger()
    meta["status"] = {r["id"]: r["status"] for r in resultados}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"meta": meta, "roteiros": resultados}, indent=2,
                                   ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(meta["status"]), "->", args.out)
    return 0 if all(s == "conforme" for s in meta["status"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
