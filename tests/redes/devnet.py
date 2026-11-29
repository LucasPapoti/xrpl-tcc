"""N11: experimentos na devnet (lending nativo XLS-65/66 como linha de base real).

Uso (Git Bash, na raiz do xrpl-tcc; perfil e opt-ins só na linha de comando):

    PISTIS_NETWORK=devnet .venv/Scripts/python.exe -m tests.redes.devnet feature --dir <pasta>
    PISTIS_NETWORK=devnet PISTIS_PUBLIC_SUBMIT=1 .venv/Scripts/python.exe -m tests.redes.devnet <etapa> --dir <pasta>

Etapas (cada uma grava ``N11-<etapa>.json`` em ``--dir``; o ``tx`` + ``meta`` de cada transação
validada é exportado logo depois da validação, porque a devnet pode ser reiniciada e o D1 só
guarda ~512 ledgers):

- ``feature``  (só leitura) amendments do D1 e de ``s.devnet``, ``LendingProtocolV1_2``, taxa, reservas;
- ``cfg``      D-CFG e D-DEP1: domínios, Vault privado com ``DomainID``, ``LoanBrokerSet``, cobertura, depósito;
- ``minimos``  mínimos do XLS-66 na devnet (``PaymentInterval``/``GracePeriod``, taxa do ``LoanSet``, cobertura);
- ``dep``      D-DEP2: ``VaultDeposit`` sem credencial / não aceita / expirada / fora da política, com controle;
- ``bl``       D-BL1 a D-BL7 (C01–C07, *LoanBroker* público), cada empréstimo quitado e apagado;
- ``ext``      D-EXT: campos da extensão Pistis (``VaultID`` no ``LoanSet``, ``BorrowerDomainID``) sem ``PistisLending``;
- ``v12``      ``LoanBrokerSet`` com ``DomainID`` e com ``tfLoanBrokerPrivate`` (``LendingProtocolV1_2`` ausente);
- ``ciclo``    D-CICLO: ``LoanPay`` até quitar e ``LoanDelete`` (1 e 2 parcelas);
- ``def``      D-DEF: segundo Vault (Loan Broker B), ``LoanManage`` impair -> default, First-Loss Capital;
- ``r01``      D-R01: linha de base do caso real (credencial revogada; novas ``LoanSet`` aceitas);
- ``tempo``    D-TEMPO: N ``LoanSet`` por condição, intercaladas (ABBA), submissão -> validado;
- ``agregar``  (só leitura) estatísticas do CSV de tempo e comparação com o nó local (T04);
- ``limpar``   apaga os objetos criados (devolve reservas e saldos);
- ``seeds``    (só leitura) confere que nenhum arquivo de ``--dir`` contém seed do ``.env.devnet``.

Escala (a mesma em todas as condições; N08 §4): principal 10 XRP, 1 parcela, intervalo 86 400 s,
carência 3 600 s, sem juros; depósito do Depositante 50 XRP; cobertura 10 XRP; depósitos de
teste (D-DEP2, C07) 10 XRP; D-DEF: depósito 30 XRP, cobertura 5 XRP, intervalo e carência 60 s.
Contas: as 9 da N08 (``.env.devnet``). Seeds e chaves privadas ficam só em memória.
"""

import argparse
import csv
import hashlib
import json
import os
import statistics
import sys
import time
import traceback
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

if (os.environ.get("PISTIS_NETWORK") or "").strip().lower() != "devnet":
    raise SystemExit("N11: rode com PISTIS_NETWORK=devnet na linha de comando")
# O XLS-65/66 do 3.5 (LendingProtocolV1_1, ativo na devnet) tem campos que o xrpl-py 5.0.0 não
# conhece (VaultKind, SubscriptionDate, RedemptionDate; check_definitions, N11): o codec usa o
# server_definitions do próprio D1 (mecanismo da N09, networks.configure_codec).
os.environ["PISTIS_CODEC_FROM_SERVER"] = "1"

import requests  # noqa: E402
from xrpl.core.binarycodec import encode  # noqa: E402
from xrpl.wallet import Wallet  # noqa: E402

from src.pistis.infrastructure.config import networks  # noqa: E402
from src.xrpl.extensions.codec import server_definitions as sdefs  # noqa: E402
from src.xrpl.extensions.codec.pistis import PISTIS_FIELDS  # noqa: E402
from tests.cenarios import ambiente as A  # noqa: E402
from tests.cenarios import caso_real as CR  # noqa: E402
from tests.cenarios import cenarios as C  # noqa: E402
from tests.cenarios import ledger as L  # noqa: E402
from tests.cenarios.desempenho import Cliente, estat, ic_diferenca  # noqa: E402
from tests.loan_broker import prepare_loan, set_loan_broker  # noqa: E402
from tests.tomador import pay_loan  # noqa: E402
from tests.utils.common import PROFILE, PROJECT_DIR, rpc, text_hex  # noqa: E402

PUBLIC_URL = "https://s.devnet.rippletest.net:51234"
EXPLORER = "https://devnet.xrpl.org/transactions/"
XRP = 1_000_000
PRINCIPAL = str(10 * XRP)
DEPOSITO = str(50 * XRP)
DEPOSITO_TESTE = str(10 * XRP)
COBERTURA = str(10 * XRP)
DEPOSITO_DEF = str(30 * XRP)
COBERTURA_DEF = str(5 * XRP)
INTERVALO_DEF = 60
CARENCIA_DEF = 60
COVER_RATE_LIQUIDATION = 25000
# Vault fechado (XLS-65.4.4/66.4.2, LendingProtocolV1_1): LoanBrokerSet exige VaultKind
# ClosedEnded; depósitos só na subscrição (até SubscriptionDate); LoanSet só no investimento e com
# StartDate + PaymentInterval x PaymentTotal + 60 s <= RedemptionDate; resgate só a partir de
# RedemptionDate. Por isso o intervalo e a carência são curtos (300 s) em todas as condições.
VAULT_KIND_CLOSED = 1
INTERVALO = 300
CARENCIA = 300
# loanset_tx/pagar leem estes atributos na chamada: a escala vale para todas as condições.
prepare_loan.PRINCIPAL_DROPS = PRINCIPAL
prepare_loan.PAYMENT_INTERVAL = INTERVALO
pay_loan.AMOUNT_DROPS = PRINCIPAL
_LOANSET_TX_ORIGINAL = A.loanset_tx


def _loanset_tx_devnet(env, tomador, vault_id=A.VAULT_ID_CORRETO):
    tx = _LOANSET_TX_ORIGINAL(env, tomador, vault_id)
    tx["PaymentInterval"] = INTERVALO
    tx["GracePeriod"] = CARENCIA
    return tx


A.loanset_tx = _loanset_tx_devnet  # também vale para C.cond_c04 (A.assinar_loanset)


def vault_fechado_tx(domain_id, subscricao, resgate):
    tx = A.vault_create_tx(domain_id, None)
    tx.update(VaultKind=VAULT_KIND_CLOSED, SubscriptionDate=int(subscricao),
              RedemptionDate=int(resgate))
    return tx
ESCALA = {
    "principal_drops": PRINCIPAL, "parcelas": prepare_loan.PAYMENT_TOTAL,
    "PaymentInterval_s": INTERVALO, "GracePeriod_s": CARENCIA, "InterestRate": 0,
    "vault": "privado (DomainID) e fechado (VaultKind 1, SubscriptionDate/RedemptionDate): "
             "exigência do LendingProtocolV1_1 para o LoanBrokerSet",
    "deposito_depositante_drops": DEPOSITO, "cobertura_drops": COBERTURA,
    "deposito_teste_drops": DEPOSITO_TESTE,
    "D-DEF": {"deposito_drops": DEPOSITO_DEF, "cobertura_drops": COBERTURA_DEF,
              "PaymentInterval_s": INTERVALO_DEF, "GracePeriod_s": CARENCIA_DEF},
    "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
    "CoverRateLiquidation": COVER_RATE_LIQUIDATION,
    "DebtMaximum_drops": set_loan_broker.DEBT_MAXIMUM_DROPS,
    "local_T03_T04": "bateria local: depósito 1 000 XRP, cobertura 1 000 XRP, principal 100 XRP "
                     "(T03) e 10 XRP (T04, tempo); escala reduzida aqui pelo orçamento do faucet",
}
CONTAS = {"emissor": "ISSUER", "emissor_b": "ISSUER_B", "tomador": "BORROWER",
          "tomador_b": "BORROWER_B", "loan_broker": "LOAN_BROKER",
          "loan_broker_b": "LOAN_BROKER_B", "depositante": "DEPOSITOR",
          "depositante_b": "DEPOSITOR_B", "terceiro": "THIRD_PARTY"}
TF_LOAN_BROKER_PRIVATE = 0x00010000
LSF_LOAN_BROKER_PRIVATE = 0x00010000
POLL_S = 0.1
DEFAULT_DIR = PROJECT_DIR / "tests" / "redes" / "output" / "N11"
CSV_CAMPOS = ["etapa", "condicao", "amostra", "aquecimento", "t_utc", "tx_type", "label",
              "submit_ms", "ping_ms", "submit_validado_s", "validado_antes", "ledger_index",
              "ledgers_ate_validar", "engine_result", "resultado", "fee_drops", "blob_bytes",
              "complete_ledgers_min", "rotacao_proxima", "hash"]


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# --- contas e estado -----------------------------------------------------------------------

def contas():
    out = {}
    for papel, var in CONTAS.items():
        seed = os.environ.get(f"{var}_SEED")
        if not seed:
            raise SystemExit(f"{var}_SEED ausente no .env.devnet")
        wallet = Wallet.from_seed(seed)
        esperado = os.environ.get(f"{var}_ADDRESS")
        if esperado and esperado != wallet.address:
            raise SystemExit(f"{var}: o endereço derivado da seed não confere com {var}_ADDRESS")
        out[papel] = A.Conta(papel, wallet)
    return out


def _seeds():
    return [v for k, v in os.environ.items() if k.endswith("_SEED") and v]


def checar_texto(texto):
    for seed in _seeds():
        if seed in texto:
            raise RuntimeError("evidência conteria uma seed: gravação abortada")
    return texto


def estado_path(args):
    return args.dir / "N11-estado.json"


def carregar_estado(args):
    p = estado_path(args)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def salvar_estado(args, **valores):
    est = carregar_estado(args)
    est.update(valores)
    est["atualizado_utc"] = agora()
    args.dir.mkdir(parents=True, exist_ok=True)
    estado_path(args).write_text(checar_texto(json.dumps(est, indent=2, ensure_ascii=False)),
                                 encoding="utf-8")
    return est


def montar_env(c, est, qual="1"):
    if qual == "1":
        env = A.Ambiente("N11-D", c["loan_broker"], [c["emissor"]], c["depositante"],
                         extras={"tomador": c["tomador"], "emissor_nao_reconhecido": c["emissor_b"]},
                         vault_vincula_tomador=False)
        chaves = ("depositor_domain_id", "borrower_domain_id", "vault_id", "share_mpt_id",
                  "loan_broker_id", "loan_broker_account")
        for k in chaves:
            setattr(env, k, est.get(k))
    else:
        env = A.Ambiente("N11-D-DEF", c["loan_broker_b"], [c["emissor"]], c["depositante"],
                         extras={"tomador": c["tomador_b"]}, vault_vincula_tomador=False)
        for k in ("depositor_domain_id", "vault_id", "share_mpt_id", "loan_broker_id",
                  "loan_broker_account"):
            setattr(env, k, est.get(f"b_{k}"))
    env.pares_tomador = [(c["emissor"], A.CRED_A), (c["emissor"], A.CRED_B)]
    return env


# --- nó e leitura ----------------------------------------------------------------------------

def rpc_publico(method, **params):
    r = requests.post(PUBLIC_URL, json={"method": method, "params": [params]}, timeout=30)
    r.raise_for_status()
    return r.json()["result"]


def estado_no(fonte=rpc):
    s = fonte("server_state")["state"]
    v = s.get("validated_ledger", {})
    try:
        f = fonte("fee")
        fee = {"drops": f.get("drops"), "current_queue_size": f.get("current_queue_size"),
               "expected_ledger_size": f.get("expected_ledger_size")}
    except Exception as exc:  # noqa: BLE001
        fee = {"erro": repr(exc)}
    return {"t_utc": agora(), "build_version": s.get("build_version"),
            "server_state": s.get("server_state"), "network_id": s.get("network_id"),
            "load_factor": s.get("load_factor"), "load_base": s.get("load_base"),
            "complete_ledgers": s.get("complete_ledgers"), "peers": s.get("peers"),
            "amendment_blocked": s.get("amendment_blocked", False),
            "base_fee_drops": v.get("base_fee"), "reserve_base_drops": v.get("reserve_base"),
            "reserve_inc_drops": v.get("reserve_inc"), "validated_seq": v.get("seq"),
            "fee": fee}


def preflight(c=None):
    """Antes de submeter: nó da devnet, sincronizado, prefixo da contraparte e codec oficial."""
    networks.ensure_submit_allowed(PROFILE, rpc)
    info = networks.detect(rpc, PROFILE, refresh=True)
    erro = networks.prefix_mismatch(info, PROFILE)
    if erro:
        raise SystemExit(erro)
    if not info.lending or info.pistis_lending:
        raise SystemExit(f"devnet sem LendingProtocol ou com PistisLending: {info.public()}")
    s = estado_no()
    if s["server_state"] != "full" or s["amendment_blocked"]:
        raise SystemExit(f"D1 não está pronto: {s}")
    if networks.configure_codec(PROFILE) != "server_definitions":
        raise SystemExit("codec esperado: server_definitions do D1 (PISTIS_CODEC_FROM_SERVER=1)")
    return info, s


def exportar(tx_hash):
    """``tx`` + ``meta`` do D1 (ou do servidor público, se o D1 já descartou o ledger)."""
    for fonte, nome in ((rpc, "D1"), (rpc_publico, "s.devnet")):
        try:
            r = fonte("tx", transaction=tx_hash)
        except Exception as exc:  # noqa: BLE001
            r = {"error": repr(exc)}
        if r.get("validated"):
            r = {k: v for k, v in r.items() if k not in ("status", "warnings")}
            r["fonte"] = nome
            return r
    return {"hash": tx_hash, "erro": "não encontrada validada no D1 nem em s.devnet"}


def resumo_tx(rec):
    out = {k: rec.get(k) for k in (
        "label", "tx_type", "account", "sequence", "fee_drops", "last_ledger_sequence",
        "blob_bytes", "engine_result", "engine_result_message", "hash", "submit_rpc_ms",
        "ping_ms", "submit_validado_s", "validado_antes", "ledgers_ate_validar", "included",
        "result", "ledger_index", "note", "note_submit", "queued")}
    if rec.get("hash") and rec.get("included"):
        out["explorer"] = EXPLORER + rec["hash"]
    return {k: v for k, v in out.items() if v is not None}


def conta_estado(contas_):
    out = {}
    for conta in contas_:
        r = rpc("account_info", account=conta.address, ledger_index="validated")
        d = r.get("account_data")
        if d is None:
            out[conta.papel] = {"address": conta.address, "erro": r.get("error")}
            continue
        out[conta.papel] = {"address": conta.address, "Balance": int(d["Balance"]),
                            "OwnerCount": int(d.get("OwnerCount", 0)),
                            "Sequence": int(d["Sequence"])}
    return out


def cotas(env, conta):
    r = rpc("ledger_entry", mptoken={"mpt_issuance_id": env.share_mpt_id,
                                     "account": conta.address}, ledger_index="validated")
    node = r.get("node")
    return int(node.get("MPTAmount", 0)) if node else None


def vault_estado(env):
    v = L.entry(env.vault_id) or {}
    return {k: v.get(k) for k in ("AssetsTotal", "AssetsAvailable", "LossUnrealized",
                                  "AssetsMaximum", "DomainID", "Flags", "ShareMPTID")}


# --- submissão cronometrada --------------------------------------------------------------

CLI = Cliente(PROFILE.rpc_url)


def medir(signed, label, timeout=None):
    """ping (piso) + submit cronometrado + sondagem de ``tx`` (0,1 s) até validar ou passar o LLS."""
    networks.ensure_submit_allowed(PROFILE, rpc)
    networks.configure_codec(PROFILE)
    blob = encode(signed)
    led, _ = CLI.chamar("ledger", ledger_index="validated")
    validado_antes = int(led["ledger"]["ledger_index"])
    CLI.chamar("ping")
    _, dt_ping = CLI.chamar("ping")
    t_ini = time.perf_counter()
    res, dt = CLI.chamar("submit", tx_blob=blob)
    rec = {
        "label": label, "tx_type": signed["TransactionType"], "account": signed["Account"],
        "sequence": signed.get("Sequence"), "fee_drops": int(signed["Fee"]),
        "last_ledger_sequence": signed.get("LastLedgerSequence"), "blob_bytes": len(blob) // 2,
        "engine_result": res.get("engine_result") or res.get("error"),
        "engine_result_message": res.get("engine_result_message") or res.get("error_message")
        or res.get("error_exception"),
        "hash": (res.get("tx_json") or {}).get("hash"), "t_utc": agora(),
        "submit_rpc_ms": round(dt * 1000, 3), "ping_ms": round(dt_ping * 1000, 3),
        "validado_antes": validado_antes, "included": None, "result": None,
        "ledger_index": None, "submit_validado_s": None,
        "submit_info": {k: res.get(k) for k in ("applied", "broadcast", "queued", "kept",
                                               "accepted", "open_ledger_cost",
                                               "validated_ledger_index",
                                               "account_sequence_next") if k in res},
    }
    code = rec["engine_result"] or ""
    if code == "terQUEUED":
        rec["queued"] = True
    if not rec["hash"] or code.startswith(L.NOT_INCLUDED):
        rec.update(included=False, validated=False,
                   note="não incluída no ledger (rejeição antes do processamento)")
        return rec
    lls = int(signed.get("LastLedgerSequence") or 0)
    limite = time.time() + (timeout or networks.wait_timeout(rpc, lls, PROFILE, base=120))
    while time.time() < limite:
        r, _ = CLI.chamar("tx", transaction=rec["hash"])
        if r.get("validated"):
            rec["submit_validado_s"] = round(time.perf_counter() - t_ini, 4)
            meta = r["meta"]
            rec.update(included=True, validated=True, result=meta["TransactionResult"],
                       ledger_index=int(r["ledger_index"]),
                       ledgers_ate_validar=int(r["ledger_index"]) - validado_antes,
                       created=[{"type": n["CreatedNode"]["LedgerEntryType"],
                                 "id": n["CreatedNode"]["LedgerIndex"]}
                                for n in meta["AffectedNodes"] if "CreatedNode" in n],
                       deleted=[{"type": n["DeletedNode"]["LedgerEntryType"],
                                 "id": n["DeletedNode"]["LedgerIndex"]}
                                for n in meta["AffectedNodes"] if "DeletedNode" in n])
            rec["_export"] = {k: v for k, v in r.items() if k not in ("status", "warnings")}
            rec["_export"]["fonte"] = "D1"
            return rec
        if lls:
            v, _ = CLI.chamar("ledger", ledger_index="validated")
            if int(v["ledger"]["ledger_index"]) > lls:
                r, _ = CLI.chamar("tx", transaction=rec["hash"])
                if not r.get("validated"):
                    rec.update(included=False, validated=False,
                               note="não incluída até o LastLedgerSequence")
                    return rec
                continue
        time.sleep(POLL_S)
    rec.update(included=False, validated=False, note="tempo de espera esgotado")
    return rec


def enviar(tx, conta, label, sequence=None):
    """Assina (helpers do projeto) e submete com ``medir``."""
    return medir(L.sign(tx, conta.wallet, sequence), label)


# --- registro de etapa ---------------------------------------------------------------------

class Etapa:
    def __init__(self, nome, args):
        self.nome = nome
        self.args = args
        self.dados = {"etapa": nome, "inicio_utc": agora(), "perfil": PROFILE.name,
                      "rpc": PROFILE.rpc_url, "no_inicio": estado_no(),
                      "publico_inicio": _try(lambda: estado_no(rpc_publico)),
                      "escala": ESCALA, "registros": [], "transacoes": [], "export": {},
                      "observacoes": []}

    def tx(self, rec, reg=None):
        exp = rec.pop("_export", None)
        if reg is not None:
            reg["transacoes"].append(rec)
        self.dados["transacoes"].append(resumo_tx(rec))
        if rec.get("hash") and rec.get("included") and rec["hash"] not in self.dados["export"]:
            self.dados["export"][rec["hash"]] = exp or exportar(rec["hash"])
        return rec

    def varrer(self, obj):
        """Exporta as transações validadas registradas por funções da bateria (C.cond_*)."""
        if isinstance(obj, dict):
            exp = obj.pop("_export", None)
            h = obj.get("hash")
            if h and obj.get("included") and h not in self.dados["export"] and "tx_type" in obj:
                self.dados["export"][h] = exp or exportar(h)
                self.dados["transacoes"].append(resumo_tx(obj))
            for v in list(obj.values()):
                self.varrer(v)
        elif isinstance(obj, list):
            for v in obj:
                self.varrer(v)

    def gravar(self):
        self.varrer(self.dados["registros"])
        self.dados["fim_utc"] = agora()
        self.dados["no_fim"] = estado_no()
        self.args.dir.mkdir(parents=True, exist_ok=True)
        texto = json.dumps(self.dados, indent=2, ensure_ascii=False, default=str)
        caminho = self.args.dir / f"N11-{self.nome}.json"
        caminho.write_text(checar_texto(texto), encoding="utf-8")
        print(f"-> {caminho} ({len(self.dados['export'])} transações exportadas)", flush=True)


def _try(fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return {"erro": repr(exc)}


def exigir(rec, esperado="tesSUCCESS"):
    if rec.get("result") != esperado:
        raise L.SetupError(f"{rec['label']}: esperado {esperado}, obtido "
                           f"{rec.get('result') or rec.get('engine_result')}")
    return rec


def code(rec):
    return rec.get("result") or f"{rec.get('engine_result')} (não incluída)"


def limpar_credenciais(E, conta, reg=None):
    out = []
    for cred in A.credenciais_de(conta):
        tx = {"TransactionType": "CredentialDelete", "Subject": conta.address,
              "Issuer": cred["Issuer"], "CredentialType": text_hex(cred["CredentialType"])}
        out.append(E.tx(exigir(enviar(tx, conta, f"CredentialDelete (limpeza) "
                                                 f"{cred['CredentialType']}")), reg))
    return out


def credenciar(E, emissor, sujeito, tipo, reg=None, expiration=None):
    tx = {"TransactionType": "CredentialCreate", "Subject": sujeito.address,
          "CredentialType": text_hex(tipo)}
    if expiration is not None:
        tx["Expiration"] = expiration
    r1 = E.tx(exigir(enviar(tx, emissor, f"CredentialCreate {tipo}")), reg)
    r2 = E.tx(exigir(enviar({"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                             "CredentialType": text_hex(tipo)}, sujeito,
                            f"CredentialAccept {tipo}")), reg)
    return r1, r2


def originar_ev(env, tomador, label, signed):
    antes = A.foto(env, tomador)
    rec = medir(signed, label)
    depois = A.foto(env, tomador)
    ef = A.efeitos(antes, depois, rec)
    loan_id = L.created(rec, "Loan")
    if loan_id:
        ef["loan"] = A.loan_publico(loan_id)
        ef["loan_estado"] = CR.loan_estado(loan_id)
    return rec, ef, loan_id


def loanset(env, tomador, **termos):
    tx = A.loanset_tx(env, tomador, vault_id=None)  # XLS-66 nativo: sem VaultID
    tx.update(termos)
    signed = L.sign(tx, env.broker.wallet)
    return L.countersign(signed, tomador.wallet)


def quitar(E, env, tomador, loan_id, reg=None, rotulo=""):
    """LoanPay de cada parcela restante (PeriodicPayment arredondado para cima) e LoanDelete."""
    recs = []
    for _ in range(12):
        est = CR.loan_estado(loan_id)
        if not est.get("existe") or not est.get("PaymentRemaining"):
            break
        amount = Decimal(str(est["PeriodicPayment"])).to_integral_value(rounding=ROUND_CEILING)
        recs.append(E.tx(exigir(enviar({"TransactionType": "LoanPay", "LoanID": loan_id,
                                        "Amount": str(int(amount)), "Flags": 0}, tomador,
                                       f"LoanPay {rotulo}".strip())), reg))
    recs.append(E.tx(exigir(enviar({"TransactionType": "LoanDelete", "LoanID": loan_id},
                                   tomador, f"LoanDelete {rotulo}".strip())), reg))
    return recs


# --- etapas ----------------------------------------------------------------------------------

def etapa_feature(args, c):
    """Snapshot de amendments (D1 e s.devnet), definições e mínimos de rede. Só leitura."""
    out = {"t_utc": agora()}
    watch = ("LendingProtocol", "LendingProtocolV1_1", "LendingProtocolV1_2", "SingleAssetVault",
             "PermissionedDomains", "Credentials", "DID", "fixCleanup3_4_0", "fixCleanup3_5_0",
             "PistisLending", "fixBatchV1_2", "Batch")
    for nome, fonte in (("D1", rpc), ("s.devnet", rpc_publico)):
        info = fonte("server_info")["info"]
        feat = fonte("feature").get("features", {})
        by_name = {v.get("name"): {"id": k, **{kk: v.get(kk) for kk in
                                               ("enabled", "supported", "vetoed", "majority")
                                               if kk in v}}
                   for k, v in feat.items()}
        consulta = _try(lambda: fonte("feature", feature="LendingProtocolV1_2"))
        out[nome] = {
            "build_version": info.get("build_version"), "network_id": info.get("network_id"),
            "server_state": info.get("server_state"),
            "validated_ledger": info.get("validated_ledger"),
            "amendment_blocked": info.get("amendment_blocked", False),
            "total_amendments_listados": len(feat),
            "observados": {n: by_name.get(n, "AUSENTE do feature") for n in watch},
            "LendingProtocolV1_2_listado": "LendingProtocolV1_2" in by_name,
            "consulta_feature_LendingProtocolV1_2": {k: consulta.get(k) for k in
                                                    ("error", "error_message", "status")
                                                    if k in consulta} or consulta,
            "todos": by_name,
        }
    admin = _try(lambda: requests.post("http://127.0.0.1:5215", json={
        "method": "feature", "params": [{"feature": "LendingProtocolV1_2"}]},
        timeout=10).json()["result"])
    out["D1_admin_consulta_LendingProtocolV1_2"] = {k: admin.get(k) for k in
                                                     ("error", "error_message", "status")}
    out["estado_D1"] = estado_no()
    out["estado_publico"] = estado_no(rpc_publico)
    det = networks.detect(rpc, PROFILE, refresh=True)
    out["deteccao_perfil"] = det.public()
    out["prefixo_configurado"] = networks.configured_prefix(PROFILE)
    out["prefixo_confere"] = networks.prefix_mismatch(det, PROFILE) is None
    out["contas"] = conta_estado(c.values())
    texto = json.dumps(out, indent=2, ensure_ascii=False, default=str)
    args.dir.mkdir(parents=True, exist_ok=True)
    (args.dir / "N11-feature-devnet.json").write_text(checar_texto(texto), encoding="utf-8")
    for nome in ("D1", "s.devnet"):
        o = out[nome]["observados"]
        print(nome, out[nome]["build_version"], {n: (v if isinstance(v, str) else v.get("enabled"))
                                                for n, v in o.items()})
    print("contas:", {k: v.get("Balance") for k, v in out["contas"].items()})


def fase(env_or_vault_id, close_time=None):
    """Fase do Vault fechado pelo close_time do último ledger validado (XLS-65.4.4)."""
    vid = env_or_vault_id if isinstance(env_or_vault_id, str) else env_or_vault_id.vault_id
    v = L.entry(vid) or {}
    ct = close_time if close_time is not None else L.validated_ledger()["close_time"]
    sub, red = v.get("SubscriptionDate"), v.get("RedemptionDate")
    if sub is None:
        return "NoPhase", ct, sub, red
    if ct <= int(sub):
        return "Subscription", ct, sub, red
    if ct < int(red):
        return "Investment", ct, sub, red
    return "Redemption", ct, sub, red


def exigir_fase(env, desejada, esperar_s=1800):
    """Espera (até ``esperar_s``) o Vault chegar à fase; aborta se já passou dela."""
    ordem = ["Subscription", "Investment", "Redemption"]
    inicio = time.time()
    while True:
        f, ct, sub, red = fase(env)
        if f == desejada:
            return {"fase": f, "close_time": ct, "SubscriptionDate": sub, "RedemptionDate": red}
        if ordem.index(f) > ordem.index(desejada):
            raise SystemExit(f"Vault {env.vault_id} já está em {f} (queria {desejada})")
        alvo = int(sub) if desejada == "Investment" else int(red) - 1
        if time.time() - inicio > esperar_s:
            raise SystemExit(f"tempo esgotado esperando a fase {desejada}")
        print(f"  esperando a fase {desejada}: close_time {ct}, faltam ~{alvo - ct + 1} s",
              flush=True)
        time.sleep(min(30, max(2, alvo - ct)))


def etapa_recuperar(args, c):
    """Exporta a 1ª tentativa do cfg (Vault aberto; LoanBrokerSet tecNO_PERMISSION) e a desfaz."""
    preflight()
    E = Etapa("cfg-tentativa1", args)
    vistos = {}
    for papel in ("loan_broker", "depositante", "emissor"):
        r = rpc_publico("account_tx", account=c[papel].address, ledger_index_min=args.desde,
                ledger_index_max=-1, limit=200, forward=True)
        for item in r.get("transactions", []):
            tx = item.get("tx") or item.get("tx_json") or {}
            h = tx.get("hash") or item.get("hash")
            if h and h not in vistos:
                vistos[h] = {"hash": h, "ledger_index": tx.get("ledger_index"),
                             "tx_type": tx.get("TransactionType"), "account": tx.get("Account"),
                             "result": item["meta"]["TransactionResult"],
                             "included": True, "validated": item.get("validated")}
                E.dados["export"][h] = exportar(h)
    recs = sorted(vistos.values(), key=lambda x: (x["ledger_index"] or 0))
    E.dados["transacoes"] = recs
    dom_dep = dom_tom = vault_open = None
    for h, x in E.dados["export"].items():
        meta = x.get("meta") or {}
        for n in meta.get("AffectedNodes", []):
            cn = n.get("CreatedNode", {})
            if cn.get("LedgerEntryType") == "PermissionedDomain":
                tipos = {A.decode_hex(a["Credential"]["CredentialType"])
                         for a in cn.get("NewFields", {}).get("AcceptedCredentials", [])}
                if A.CRED_DEPOSITANTE in tipos:
                    dom_dep = cn["LedgerIndex"]
                else:
                    dom_tom = cn["LedgerIndex"]
            if cn.get("LedgerEntryType") == "Vault":
                vault_open = cn["LedgerIndex"]
    E.dados["achado"] = {
        "VaultCreate_aberto": "tesSUCCESS (VaultKind ausente = OpenEnded)",
        "LoanBrokerSet_no_Vault_aberto": [x["result"] for x in recs
                                          if x["tx_type"] == "LoanBrokerSet"],
        "regra": "LendingProtocolV1_1 (XLS-66.4.2, Closed-Ended Loan Gates): LoanBrokerSet de "
                 "criação exige Vault ClosedEnded, senão tecNO_PERMISSION "
                 "(LoanBrokerSet.cpp, preclaim, tag 3.5.0-rc1)",
        "vault_aberto": vault_open,
        "vault_aberto_objeto": L.entry(vault_open) if vault_open else None}
    salvar_estado(args, depositor_domain_id=dom_dep, borrower_domain_id=dom_tom,
                  tentativa1_vault_id=vault_open)
    # desfaz o Vault aberto (resgate liberado: Vault aberto não tem fases)
    if vault_open and L.entry(vault_open):
        share = L.entry(vault_open)["ShareMPTID"]
        r = rpc("ledger_entry", mptoken={"mpt_issuance_id": share,
                                         "account": c["depositante"].address},
                ledger_index="validated").get("node")
        if r and int(r.get("MPTAmount", 0)):
            E.tx(exigir(enviar({"TransactionType": "VaultWithdraw", "VaultID": vault_open,
                                "Amount": {"mpt_issuance_id": share,
                                           "value": str(r["MPTAmount"])}},
                               c["depositante"], "VaultWithdraw (Vault aberto da 1ª tentativa)")))
        E.tx(exigir(enviar({"TransactionType": "VaultDelete", "VaultID": vault_open},
                           c["loan_broker"], "VaultDelete (Vault aberto da 1ª tentativa)")))
    E.dados["contas_fim"] = conta_estado(c.values())
    E.gravar()
    print(json.dumps(E.dados["achado"]["LoanBrokerSet_no_Vault_aberto"]), dom_dep, dom_tom,
          vault_open)


def etapa_cfg(args, c):
    """D-CFG e D-DEP1 (Vault 1 fechado, Loan Broker A)."""
    est = carregar_estado(args)
    if est.get("vault_id"):
        raise SystemExit("cfg já executada (N11-estado.json); rode 'limpar' antes de refazer")
    info, _ = preflight()
    E = Etapa("cfg", args)
    E.dados["deteccao"] = info.public()
    broker, emissor, dep = c["loan_broker"], c["emissor"], c["depositante"]
    envolvidas = [broker, emissor, dep]
    passos = []

    def passo(nome, items):
        antes = conta_estado(envolvidas)
        t0 = time.time()
        recs = [E.tx(r) for r in L.batch(items, require_success=False)]
        passos.append({"passo": nome, "duracao_s": round(time.time() - t0, 2),
                       "transacoes": [resumo_tx(r) for r in recs],
                       "contas_antes": antes, "contas_depois": conta_estado(envolvidas)})
        for r in recs:
            if r.get("result") != "tesSUCCESS":
                raise L.SetupError(f"{r['label']}: {r['engine_result']} / {r['result']}")
        return recs

    try:
        dom_dep, dom_tom = est.get("depositor_domain_id"), est.get("borrower_domain_id")
        if not (dom_dep and dom_tom):
            r = passo("1 domínios (Depositantes, Tomadores)", [
                ({"TransactionType": "PermissionedDomainSet",
                  "AcceptedCredentials": A.pares_json([(emissor, A.CRED_DEPOSITANTE)])},
                 broker.wallet, "PermissionedDomainSet (Depositantes)"),
                ({"TransactionType": "PermissionedDomainSet",
                  "AcceptedCredentials": A.pares_json([(emissor, A.CRED_A),
                                                       (emissor, A.CRED_B)])},
                 broker.wallet, "PermissionedDomainSet (Tomadores; não vinculado, como na BL)"),
            ])
            dom_dep = L.created(r[0], "PermissionedDomain")
            dom_tom = L.created(r[1], "PermissionedDomain")
            salvar_estado(args, depositor_domain_id=dom_dep, borrower_domain_id=dom_tom)
        else:
            E.dados["observacoes"].append("domínios reaproveitados da 1ª tentativa "
                                          "(N11-cfg-tentativa1.json)")
        cred = [x for x in A.credenciais_de(dep) if x["Issuer"] == emissor.address
                and x["CredentialType"] == A.CRED_DEPOSITANTE and x["aceita"]]
        if not cred:
            passo("1b credencial do Depositante", [
                ({"TransactionType": "CredentialCreate", "Subject": dep.address,
                  "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, emissor.wallet,
                 "CredentialCreate (Depositante)")])
            passo("1c aceite", [({"TransactionType": "CredentialAccept",
                                  "Issuer": emissor.address,
                                  "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, dep.wallet,
                                 "CredentialAccept (Depositante)")])
        else:
            E.dados["observacoes"].append("credencial do Depositante (aceita) da 1ª tentativa "
                                          "reaproveitada")
        ct = L.validated_ledger()["close_time"]
        sub = ct + int(args.subscricao_min * 60)
        red = sub + int(args.investimento_min * 60)
        E.dados["datas_vault"] = {"close_time_referencia": ct, "SubscriptionDate": sub,
                                  "RedemptionDate": red, "subscricao_min": args.subscricao_min,
                                  "investimento_min": args.investimento_min}
        r = passo("2 VaultCreate privado (DomainID) e fechado (VaultKind 1)", [
            (vault_fechado_tx(dom_dep, sub, red), broker.wallet,
             "VaultCreate (privado, DomainID, fechado)")])
        vault_id = L.created(r[0], "Vault")
        share = L.entry(vault_id)["ShareMPTID"]
        salvar_estado(args, vault_id=vault_id, share_mpt_id=share, subscription_date=sub,
                      redemption_date=red)
        r = passo("3 LoanBrokerSet (público) + VaultDeposit do Depositante credenciado (D-DEP1)", [
            ({"TransactionType": "LoanBrokerSet", "VaultID": vault_id,
              "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
              "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
              "CoverRateLiquidation": COVER_RATE_LIQUIDATION, "ManagementFeeRate": 0},
             broker.wallet, "LoanBrokerSet"),
            ({"TransactionType": "VaultDeposit", "VaultID": vault_id, "Amount": DEPOSITO},
             dep.wallet, "VaultDeposit (Depositante credenciado, D-DEP1)"),
        ])
        lb_id = L.created(r[0], "LoanBroker")
        lb = L.entry(lb_id)
        salvar_estado(args, loan_broker_id=lb_id, loan_broker_account=lb["Account"])
        passo("4 LoanBrokerCoverDeposit", [
            ({"TransactionType": "LoanBrokerCoverDeposit", "LoanBrokerID": lb_id,
              "Amount": COBERTURA}, broker.wallet, "LoanBrokerCoverDeposit")])
        est = salvar_estado(args, cfg_utc=agora())
        env = montar_env(c, est)
        E.dados["objetos"] = {"vault": L.entry(vault_id), "loan_broker": L.entry(lb_id),
                              "dominio_depositantes": L.entry(dom_dep),
                              "dominio_tomadores": L.entry(dom_tom),
                              "share_mpt": rpc("ledger_entry", mpt_issuance=share,
                                               ledger_index="validated").get("node")}
        lbo = E.dados["objetos"]["loan_broker"]
        vo = E.dados["objetos"]["vault"]
        E.dados["D-CFG"] = {
            "resultado": "tesSUCCESS em todas" if all(
                t.get("result") == "tesSUCCESS" for p in passos for t in p["transacoes"])
            else "falha", "vault_privado": bool(int(vo["Flags"]) & A.TF_VAULT_PRIVATE),
            "vault_DomainID": vo.get("DomainID"), "vault_VaultKind": vo.get("VaultKind"),
            "vault_tem_BorrowerDomainID": "BorrowerDomainID" in vo,
            "loanbroker_publico": not (int(lbo.get("Flags", 0)) & LSF_LOAN_BROKER_PRIVATE),
            "loanbroker_tem_DomainID": "DomainID" in lbo,
            "taxa_total_drops": sum(t.get("fee_drops", 0) for p in passos
                                    for t in p["transacoes"]),
        }
        E.dados["D-DEP1"] = {"resultado": passos[-2]["transacoes"][1].get("result"),
                             "cotas_do_depositante": cotas(env, dep), "vault": vault_estado(env),
                             "fase": fase(env)}
        print(json.dumps(E.dados["D-CFG"], ensure_ascii=False), E.dados["D-DEP1"]["resultado"])
    finally:
        E.dados["passos"] = passos
        E.gravar()


def etapa_minimos(args, c):
    """Mínimos do XLS-66 na devnet: só rejeições pré-ledger (tem/tel), exceto a taxa aceita."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("minimos", args)
    env = montar_env(c, est)
    E.dados["fase"] = exigir_fase(env, "Investment")
    t = c["tomador"]
    sondas = []

    def sonda(nome, termos=None, fee=None):
        tx = A.loanset_tx(env, t, vault_id=None)
        tx.update(termos or {})
        if fee is not None:
            tx["Fee"] = str(fee)
        signed = L.countersign(L.sign(tx, env.broker.wallet), t.wallet)
        rec = E.tx(medir(signed, f"LoanSet sonda: {nome}"))
        item = {"sonda": nome, "termos": termos, "fee_drops": int(signed["Fee"]),
                "engine_result": rec["engine_result"], "mensagem": rec["engine_result_message"],
                "resultado": rec.get("result"), "incluida": rec.get("included"),
                "hash": rec.get("hash")}
        sondas.append(item)
        loan = L.created(rec, "Loan")
        if loan:
            item["quitado"] = [resumo_tx(r) for r in quitar(E, env, t, loan, rotulo=f"({nome})")]
        return rec

    sonda("PaymentInterval 59 s", {"PaymentInterval": 59, "GracePeriod": 59})
    sonda("GracePeriod 59 s (intervalo 60 s)", {"PaymentInterval": 60, "GracePeriod": 59})
    sonda("GracePeriod maior que o intervalo (60/61 s)", {"PaymentInterval": 60, "GracePeriod": 61})
    base = int(estado_no()["base_fee_drops"])
    for mult in (1, 2):
        rec = sonda(f"taxa {mult}x a base ({base * mult} drops)", fee=base * mult)
        if rec.get("result") == "tesSUCCESS":
            break
    rec = E.tx(enviar({"TransactionType": "LoanBrokerCoverDeposit",
                       "LoanBrokerID": env.loan_broker_id, "Amount": "0"},
                      env.broker, "LoanBrokerCoverDeposit Amount 0"))
    sondas.append({"sonda": "LoanBrokerCoverDeposit Amount 0", "engine_result": rec["engine_result"],
                   "mensagem": rec["engine_result_message"], "incluida": rec.get("included")})
    E.dados["sondas"] = sondas
    E.gravar()
    for s in sondas:
        print(s["sonda"], "->", s["engine_result"], s.get("resultado"))


def etapa_dep(args, c):
    """D-DEP2: o VaultDeposit nativo impõe a política dos Depositantes (XLS-65 + XLS-80)."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("dep", args)
    env = montar_env(c, est)
    d, emissor, emissor_b = c["depositante_b"], c["emissor"], c["emissor_b"]
    E.dados["fase_inicio"] = fase(env)

    def deposito(reg, label, esperado):
        f = fase(env)
        reg["evidencias"]["fase_do_vault_antes"] = f
        if f[0] != "Subscription":
            raise SystemExit(f"D-DEP2 fora da subscrição ({f}): a rejeição seria pela fase")
        antes = {"vault": vault_estado(env), "cotas": cotas(env, d),
                 "saldo": L.balance(d.address)}
        rec = E.tx(enviar({"TransactionType": "VaultDeposit", "VaultID": env.vault_id,
                           "Amount": DEPOSITO_TESTE}, d, label), reg)
        depois = {"vault": vault_estado(env), "cotas": cotas(env, d),
                  "saldo": L.balance(d.address)}
        reg["transacao_examinada"] = rec
        reg["obtido"] = code(rec)
        reg["evidencias"]["antes"] = antes
        reg["evidencias"]["depois"] = depois
        reg["evidencias"]["credenciais_no_ledger_depois"] = A.credenciais_de(d)
        sem_efeito = (antes["vault"]["AssetsTotal"] == depois["vault"]["AssetsTotal"]
                      and antes["cotas"] == depois["cotas"])
        reg["evidencias"]["sem_efeito_no_vault"] = sem_efeito
        if esperado == "tesSUCCESS":
            ok = rec.get("result") == "tesSUCCESS"
        else:
            ok = rec.get("result", "").startswith("tec") and rec["result"] != "tesSUCCESS" \
                and sem_efeito
        reg["esperado"] = esperado
        C.finalizar(reg, ok)
        E.dados["registros"].append(reg)
        print(reg["id"], reg["obtido"], reg["status"], flush=True)
        return rec

    casos = []
    reg = C.registro("D-DEP2a", "deposito", "Depositante sem credencial.", "Política nativa",
                     "XLS-65/XLS-80", "rejeição nativa")
    limpar_credenciais(E, d, reg)
    casos.append(deposito(reg, "VaultDeposit (sem credencial)", "rejeição nativa (tec)"))

    reg = C.registro("D-DEP2b", "deposito", "Credencial emitida, não aceita.", "Política nativa",
                     "XLS-65/XLS-80", "")
    E.tx(exigir(enviar({"TransactionType": "CredentialCreate", "Subject": d.address,
                        "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, emissor,
                       "CredentialCreate (não aceita)")), reg)
    casos.append(deposito(reg, "VaultDeposit (credencial não aceita)", "rejeição nativa (tec)"))

    reg = C.registro("D-DEP2c", "deposito", "Credencial aceita e expirada.", "Política nativa",
                     "XLS-65/XLS-80", "")
    limpar_credenciais(E, d, reg)
    ref = L.validated_ledger()
    expiration = ref["close_time"] + C.EXPIRATION_MARGIN_S
    credenciar(E, emissor, d, A.CRED_DEPOSITANTE, reg, expiration=expiration)
    after = L.wait_close_time_after(expiration)
    reg["evidencias"]["expiracao"] = {"Expiration": expiration, "close_time_referencia": ref,
                                      "primeiro_validado_apos_expirar": after}
    rec = deposito(reg, "VaultDeposit (credencial expirada)", "rejeição nativa (tec)")
    if rec.get("ledger_index"):
        hdr = L.ledger_header(rec["ledger_index"])
        reg["evidencias"]["expiracao"].update(
            ledger_do_VaultDeposit=hdr,
            parent_close_time_maior_que_Expiration=hdr["parent_close_time"] > expiration,
            credencial_apagada_pela_rejeicao=not A.credenciais_de(d))
    casos.append(rec)

    reg = C.registro("D-DEP2d", "deposito", "Credencial de Emissor fora do domínio (Emissor B).",
                     "Política nativa", "XLS-65/XLS-80", "")
    limpar_credenciais(E, d, reg)
    credenciar(E, emissor_b, d, A.CRED_DEPOSITANTE, reg)
    casos.append(deposito(reg, "VaultDeposit (Emissor não reconhecido)", "rejeição nativa (tec)"))

    reg = C.registro("D-DEP2e", "deposito", "Credencial do Emissor reconhecido, tipo fora do "
                     "domínio (PISTIS:CREDIT-ELIG:B:v1).", "Política nativa", "XLS-65/XLS-80", "")
    limpar_credenciais(E, d, reg)
    credenciar(E, emissor, d, A.CRED_B, reg)
    casos.append(deposito(reg, "VaultDeposit (tipo fora do domínio)", "rejeição nativa (tec)"))

    reg = C.registro("D-DEP2-ctrl", "deposito", "Controle pareado: credencial do domínio "
                     "emitida e aceita, sem Expiration.", "Política nativa", "XLS-65/XLS-80", "")
    limpar_credenciais(E, d, reg)
    credenciar(E, emissor, d, A.CRED_DEPOSITANTE, reg)
    casos.append(deposito(reg, "VaultDeposit (controle)", "tesSUCCESS"))

    # C07 (D-BL7) precisa do depósito do Tomador com a credencial de Depositante; no Vault
    # fechado o depósito só é aceito na subscrição, então ele é feito aqui e citado na D-BL7.
    t = c["tomador"]
    reg = C.registro("D-DEP-C07", "deposito", "Tomador com credencial de Depositante deposita "
                     "(evidência da condição C07, feita na fase de subscrição).",
                     "Política nativa", "RF01", "tesSUCCESS")
    limpar_credenciais(E, t, reg)
    credenciar(E, emissor, t, A.CRED_DEPOSITANTE, reg)
    rec = E.tx(enviar({"TransactionType": "VaultDeposit", "VaultID": env.vault_id,
                       "Amount": DEPOSITO_TESTE}, t,
                      "VaultDeposit do Tomador (credencial de Depositante)"), reg)
    reg["transacao_examinada"] = rec
    reg["obtido"] = code(rec)
    C.finalizar(reg, rec.get("result") == "tesSUCCESS")
    E.dados["registros"].append(reg)
    salvar_estado(args, c07_deposito={"hash": rec.get("hash"), "ledger": rec.get("ledger_index"),
                                      "resultado": rec.get("result")})
    print(reg["id"], reg["obtido"], flush=True)
    E.dados["fase_fim"] = fase(env)
    E.gravar()


def etapa_bl(args, c):
    """D-BL1 a D-BL7: LoanSet nativo (LoanBroker público) aceita o Tomador em C01–C07."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("bl", args)
    env = montar_env(c, est)
    E.dados["fase"] = exigir_fase(env, "Investment")
    t = c["tomador"]
    lb = L.entry(env.loan_broker_id)
    vault = L.entry(env.vault_id)
    E.dados["contexto"] = {
        "loanbroker_flags": lb.get("Flags"),
        "loanbroker_publico": not (int(lb.get("Flags", 0)) & LSF_LOAN_BROKER_PRIVATE),
        "loanbroker_tem_DomainID": "DomainID" in lb,
        "vault_tem_BorrowerDomainID": "BorrowerDomainID" in vault,
        "tomador": t.public(), "emissor_reconhecido": c["emissor"].public(),
        "emissor_nao_reconhecido": c["emissor_b"].public(),
        "dominio_de_tomadores_criado_e_nao_vinculado": env.borrower_domain_id,
    }
    so = args.only or list(C.CONDICOES)
    for i, cid in enumerate(C.CONDICOES, start=1):
        if cid not in so:
            continue
        titulo, cond = C.CONDICOES[cid]
        reg = C.registro(f"D-BL{i}", "linha_de_base",
                         f"{titulo} LoanBroker público (sem tfLoanBrokerPrivate); Vault sem "
                         "BorrowerDomainID; LoanSet sem VaultID.",
                         "Contraste (XLS-66 nativo em rede pública)", C.REQUISITOS[cid],
                         "tesSUCCESS")
        reg["condicao"] = cid
        reg["equivalente_local"] = f"BL-{cid}"
        reg["esperado_com_extensao_local"] = C.ESPERADO[cid]
        try:
            limpar_credenciais(E, t, reg)
            if cid == "C07":  # depósito do Tomador feito na subscrição (etapa dep, D-DEP-C07)
                log_creds = credenciar(E, c["emissor"], t, A.CRED_DEPOSITANTE, reg)
                reg["evidencias"]["credencial_valida_para_depositos"] = {
                    "VaultDeposit": est.get("c07_deposito"),
                    "leitura": "a mesma credencial (Emissor A, PISTIS:DEPOSITOR:v1) satisfez o "
                               "DomainID do Vault no depósito do Tomador, feito na fase de "
                               "subscrição (Vault fechado: depósito só até SubscriptionDate)"}
                signed = None
                del log_creds
            else:
                signed = cond(env, t, reg, None)
            if signed is None:
                signed = loanset(env, t)
            reg["evidencias"]["credenciais_do_tomador_antes"] = A.credenciais_de(t)
            rec, ef, loan_id = originar_ev(env, t, f"LoanSet (D-BL{i}, {cid})", signed)
            E.tx(rec, reg)
            reg["transacao_examinada"] = rec
            reg["evidencias"]["efeitos"] = ef
            reg["obtido"] = code(rec)
            loan = ef.get("loan") or {}
            sem_campos = loan_id is not None and loan.get("CredentialIssuer") is None \
                and loan.get("CredentialType") is None
            reg["evidencias"]["loan_sem_CredentialIssuer_CredentialType"] = sem_campos
            if cid == "C03" and rec.get("ledger_index"):
                hdr = L.ledger_header(rec["ledger_index"])
                exp = reg["evidencias"]["expiracao"]["Expiration"]
                reg["evidencias"]["expiracao"].update(
                    ledger_do_LoanSet=hdr,
                    parent_close_time_maior_que_Expiration=hdr["parent_close_time"] > exp)
            if loan_id:
                reg["ciclo"] = [resumo_tx(r) for r in quitar(E, env, t, loan_id, reg,
                                                             f"(D-BL{i})")]
            C.finalizar(reg, rec.get("result") == "tesSUCCESS" and sem_campos)
        except Exception as exc:  # noqa: BLE001
            reg.update(status="erro", conforme=False, obtido=f"{type(exc).__name__}: {exc}")
            reg["observacoes"].append(traceback.format_exc())
        E.varrer(reg)
        E.dados["registros"].append(reg)
        tx = reg.get("transacao_examinada") or {}
        print(f"{reg['id']} {cid} {reg['status']} obtido={reg['obtido']} hash={tx.get('hash')} "
              f"ledger={tx.get('ledger_index')} {tx.get('submit_validado_s')}s", flush=True)
    E.gravar()


def submeter_bruto(E, label, blob, tx, conta):
    """Submete um blob que o nó deve recusar na desserialização; confere que nada entrou."""
    seq_antes = L.next_sequence(conta.address)
    h = hashlib.sha512(bytes.fromhex("54584E00" + blob)).digest()[:32].hex().upper()
    try:
        res = rpc("submit", tx_blob=blob)
    except Exception as exc:  # noqa: BLE001
        res = {"excecao_cliente": repr(exc)}
    L.wait_ledgers(2)
    seq_depois = L.next_sequence(conta.address)
    no_d1 = _try(lambda: rpc("tx", transaction=h))
    no_pub = _try(lambda: rpc_publico("tx", transaction=h))
    item = {"label": label, "tx_type": tx["TransactionType"], "account": conta.address,
            "blob_bytes": len(blob) // 2, "hash_calculado": h,
            "resposta_submit": {k: v for k, v in res.items() if k not in ("tx_blob",)},
            "Sequence_antes": seq_antes, "Sequence_depois": seq_depois,
            "sequence_consumida": seq_depois != seq_antes,
            "tx_no_D1": {k: no_d1.get(k) for k in ("error", "error_message", "validated")
                         if k in no_d1},
            "tx_no_s.devnet": {k: no_pub.get(k) for k in ("error", "error_message", "validated")
                               if k in no_pub},
            "tx_json_submetido": {k: v for k, v in tx.items()
                                  if k not in ("TxnSignature", "CounterpartySignature")}}
    E.dados["transacoes"].append({"label": label, "tx_type": tx["TransactionType"],
                                  "engine_result": res.get("engine_result") or res.get("error"),
                                  "included": False, "hash_calculado": h})
    return item


def cabecalho(tipo, nth):
    """Bytes do cabeçalho de campo do formato binário do XRPL (tipo e número do campo)."""
    if tipo < 16 and nth < 16:
        b = [(tipo << 4) | nth]
    elif tipo < 16:
        b = [tipo << 4, nth]
    elif nth < 16:
        b = [nth, tipo]
    else:
        b = [0, tipo, nth]
    return bytes(b).hex().upper()


def etapa_ext(args, c):
    """D-EXT: campos do Pistis numa rede sem PistisLending (resultado esperado corrigido, N09)."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("ext", args)
    E.dados["observacoes"].append(
        "1ª execução (18:06Z) parou por erro do script depois de submeter o caso 1 (LoanSet "
        "com VaultID), antes de gravar; esta execução repete o caso 1 e confere a Sequence")
    env = montar_env(c, est)
    t, broker = c["tomador"], c["loan_broker"]
    casos = []
    # 1. LoanSet com VaultID (campo oficial Hash256 nº 35, fora do template do LoanSet)
    networks.configure_codec(PROFILE)
    tx = A.loanset_tx(env, t, vault_id=env.vault_id)
    signed = L.countersign(L.sign(tx, broker.wallet), t.wallet)
    item = submeter_bruto(E, "LoanSet com VaultID (codec do server_definitions do D1; VaultID "
                             "é campo oficial)", encode(signed), signed, broker)
    item["campo"] = {"nome": "VaultID", "tipo": "Hash256", "nth": 35, "oficial": True,
                     "no_template_LoanSet_do_servidor": False}
    casos.append(item)
    # 2. VaultCreate com BorrowerDomainID pelo codec oficial do xrpl-py: o cliente nem codifica
    tx2 = A.vault_create_tx(env.depositor_domain_id, env.borrower_domain_id)
    os.environ.pop("PISTIS_CODEC_FROM_SERVER", None)
    try:
        networks.configure_codec(PROFILE)  # xrpl-py 5.0.0 puro
        L.sign(tx2, broker.wallet)
        erro = None
    except Exception as exc:  # noqa: BLE001
        erro = f"{type(exc).__name__}: {exc}"
    finally:
        os.environ["PISTIS_CODEC_FROM_SERVER"] = "1"
        networks.configure_codec(PROFILE)
    casos.append({"label": "VaultCreate com BorrowerDomainID (codec oficial do xrpl-py)",
                  "erro_no_cliente": erro, "submetido": False,
                  "leitura": "o campo não existe no codec oficial; nada chega ao nó"})
    # 3. VaultCreate/VaultSet com ProposalID (mesmo cabeçalho Hash256 nº 42 do BorrowerDomainID)
    hdr_fork = None
    for nome, _base, nth in PISTIS_FIELDS:
        if nome == "BorrowerDomainID":
            hdr_fork = cabecalho(5, nth)  # Hash256 = tipo 5
    try:
        hash_defs = sdefs.apply_from_node(PROFILE.rpc_url)
        from xrpl.core.binarycodec.definitions import definitions as D
        fh = D.get_field_header_from_name("ProposalID")
        hdr_prop = cabecalho(fh.type_code, fh.field_code)
        for tipo, base_tx in (("VaultCreate", A.vault_create_tx(env.depositor_domain_id, None)),
                              ("VaultSet", {"TransactionType": "VaultSet",
                                            "VaultID": env.vault_id})):
            txp = dict(base_tx, ProposalID=env.borrower_domain_id)
            sp = L.sign(txp, broker.wallet)
            blob = encode(sp)
            item = submeter_bruto(E, f"{tipo} com ProposalID = BorrowerDomainID do fork "
                                     "(codec do server_definitions do D1)", blob, sp, broker)
            item["equivalencia_de_cabecalho"] = {
                "BorrowerDomainID_fork": {"tipo": "Hash256", "nth": 42, "cabecalho": hdr_fork},
                "ProposalID_3_5": {"tipo": "Hash256", "nth": 42, "cabecalho": hdr_prop},
                "mesmos_bytes": hdr_fork == hdr_prop,
                "blob_contem_cabecalho_e_valor": (hdr_prop + env.borrower_domain_id) in blob,
                "codec": f"server_definitions do D1 ({hash_defs})"}
            casos.append(item)
    finally:
        networks.configure_codec(PROFILE)
    casos.append({"label": "CredentialIssuer (AccountID nº 32 = SigningFor no 3.5)",
                  "submetido": False,
                  "leitura": "campo só do objeto Loan no fork (RF07); não há transação a testar"})
    E.dados["casos"] = casos
    E.gravar()
    for it in casos:
        r = it.get("resposta_submit") or {}
        print(it["label"], "->", r.get("error") or r.get("engine_result") or it.get("erro_no_cliente"),
              "|", (r.get("error_exception") or r.get("error_message") or r.get(
                  "engine_result_message") or "")[:160], "| seq consumida:",
              it.get("sequence_consumida"))


def etapa_v12(args, c):
    """LendingProtocolV1_2 ausente: DomainID e tfLoanBrokerPrivate no LoanBrokerSet (tem*)."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("v12", args)
    env = montar_env(c, est)
    base = {"TransactionType": "LoanBrokerSet", "VaultID": env.vault_id,
            "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
            "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
            "CoverRateLiquidation": COVER_RATE_LIQUIDATION, "ManagementFeeRate": 0}
    casos = [
        ("LoanBrokerSet (criação) com DomainID", dict(base, DomainID=env.borrower_domain_id),
         "temDISABLED"),
        ("LoanBrokerSet (criação) com tfLoanBrokerPrivate", dict(base, Flags=TF_LOAN_BROKER_PRIVATE),
         "temINVALID_FLAG"),
        ("LoanBrokerSet (criação) com tfLoanBrokerPrivate + DomainID",
         dict(base, Flags=TF_LOAN_BROKER_PRIVATE, DomainID=env.borrower_domain_id),
         "temINVALID_FLAG ou temDISABLED"),
        ("LoanBrokerSet (atualização) com DomainID",
         {"TransactionType": "LoanBrokerSet", "VaultID": env.vault_id,
          "LoanBrokerID": env.loan_broker_id, "DomainID": env.borrower_domain_id},
         "temDISABLED"),
    ]
    out = []
    for label, tx, esperado in casos:
        rec = E.tx(enviar(tx, env.broker, label))
        out.append({"label": label, "esperado": esperado, "engine_result": rec["engine_result"],
                    "mensagem": rec["engine_result_message"], "incluida": rec.get("included"),
                    "resultado": rec.get("result"), "conforme": rec["engine_result"] in esperado})
        print(label, "->", rec["engine_result"], rec.get("result"))
        if rec.get("included") and L.created(rec, "LoanBroker"):
            E.dados["observacoes"].append(f"ATENÇÃO: {label} criou um LoanBroker "
                                          f"{L.created(rec, 'LoanBroker')}")
    E.dados["casos"] = out
    E.gravar()


def etapa_ciclo(args, c):
    """D-CICLO: LoanPay até quitar e LoanDelete (1 parcela e 2 parcelas)."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("ciclo", args)
    env = montar_env(c, est)
    E.dados["fase"] = exigir_fase(env, "Investment")
    t = c["tomador"]
    for nome, termos in (("1 parcela", {}), ("2 parcelas", {"PaymentTotal": 2})):
        reg = C.registro(f"D-CICLO ({nome})", "ciclo", f"LoanSet -> LoanPay até quitar -> "
                         f"LoanDelete ({nome})", "Ciclo de vida nativo", "RF13", "tesSUCCESS")
        antes = {"vault": vault_estado(env), "tomador": conta_estado([t]),
                 "loan_broker": {k: (L.entry(env.loan_broker_id) or {}).get(k)
                                 for k in ("DebtTotal", "CoverAvailable", "OwnerCount")}}
        rec, ef, loan_id = originar_ev(env, t, f"LoanSet (D-CICLO {nome})", loanset(env, t, **termos))
        E.tx(rec, reg)
        reg["transacao_examinada"] = rec
        reg["evidencias"]["loan_apos_LoanSet"] = ef.get("loan_estado")
        estados = []
        if loan_id:
            for r in quitar(E, env, t, loan_id, reg, f"(D-CICLO {nome})"):
                estados.append({"tx": r["label"], "result": r.get("result"),
                                "loan": CR.loan_estado(loan_id)})
        depois = {"vault": vault_estado(env), "tomador": conta_estado([t]),
                  "loan_broker": {k: (L.entry(env.loan_broker_id) or {}).get(k)
                                  for k in ("DebtTotal", "CoverAvailable", "OwnerCount")}}
        reg["evidencias"].update(estados_apos_cada_tx=estados, antes=antes, depois=depois)
        ok = all(r.get("result") == "tesSUCCESS" for r in reg["transacoes"]) and loan_id \
            and not CR.loan_estado(loan_id).get("existe")
        reg["obtido"] = "; ".join(f"{r['tx_type']} {code(r)} ({r.get('submit_validado_s')} s)"
                                  for r in reg["transacoes"])
        C.finalizar(reg, ok)
        E.dados["registros"].append(reg)
        print(reg["id"], reg["status"], reg["obtido"], flush=True)
    E.gravar()


def etapa_r01(args, c):
    """D-R01: linha de base do caso real (BL-R01 da T07) com LoanBroker público."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("r01", args)
    env = montar_env(c, est)
    E.dados["fase"] = exigir_fase(env, "Investment")
    t, emissor = c["tomador"], c["emissor"]
    reg = C.registro("D-R01", "caso_real", "Credencial do Tomador revogada (sinal de "
                     "deterioração); LoanSet assinado antes (L5) e depois (L4) da revogação.",
                     "Contraste (BL-R01 da T07)", "RF06 (ausente no nativo)",
                     "tesSUCCESS em L1, L5 e L4")
    limpar_credenciais(E, t, reg)
    credenciar(E, emissor, t, A.CRED_B, reg)
    r1, ef1, l1 = originar_ev(env, t, "LoanSet L1 (credencial vigente)", loanset(env, t))
    E.tx(r1, reg)
    l5_signed = loanset(env, t)  # assinado pelas duas partes ANTES da revogação
    rev = E.tx(exigir(enviar({"TransactionType": "CredentialDelete", "Subject": t.address,
                              "Issuer": emissor.address, "CredentialType": text_hex(A.CRED_B)},
                             emissor, "CredentialDelete (Emissor revoga: deterioração)")), reg)
    r5, ef5, l5 = originar_ev(env, t, "LoanSet L5 (assinado antes, submetido depois da "
                                      "revogação)", l5_signed)
    E.tx(r5, reg)
    r4, ef4, l4 = originar_ev(env, t, "LoanSet L4 (assinado depois da revogação)", loanset(env, t))
    E.tx(r4, reg)
    reg["evidencias"].update(
        L1=ef1, L5=ef5, L4=ef4, revogacao={"hash": rev["hash"], "ledger": rev["ledger_index"]},
        credenciais_do_tomador_apos_revogacao=A.credenciais_de(t),
        loans_sem_par_registrado=all(
            (e.get("loan") or {}).get("CredentialIssuer") is None for e in (ef1, ef5, ef4)))
    reg["obtido"] = f"L1 {code(r1)}; L5 {code(r5)}; L4 {code(r4)}"
    ok = all(r.get("result") == "tesSUCCESS" for r in (r1, r5, r4))
    C.finalizar(reg, ok)
    reg["ciclo"] = []
    for lid, nome in ((l1, "L1"), (l5, "L5"), (l4, "L4")):
        if lid:
            reg["ciclo"] += [resumo_tx(r) for r in quitar(E, env, t, lid, reg, f"(D-R01 {nome})")]
    E.dados["registros"].append(reg)
    E.gravar()
    print(reg["id"], reg["status"], reg["obtido"])


def etapa_def(args, c):
    """D-DEF: Vault 2 (Loan Broker B), LoanManage impair -> default, First-Loss Capital."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("def-tardio" if args.impair_tardio else "def", args)
    broker, emissor, dep, t = c["loan_broker_b"], c["emissor"], c["depositante"], c["tomador_b"]
    if not est.get("b_vault_id"):
        r = [E.tx(x) for x in L.batch([
            ({"TransactionType": "PermissionedDomainSet",
              "AcceptedCredentials": A.pares_json([(emissor, A.CRED_DEPOSITANTE)])},
             broker.wallet, "PermissionedDomainSet (Depositantes, Loan Broker B)")])]
        dom = L.created(r[0], "PermissionedDomain")
        ct = L.validated_ledger()["close_time"]
        sub_b = ct + int(args.subscricao_min * 60)
        red_b = sub_b + int(args.investimento_min * 60)
        r = [E.tx(x) for x in L.batch([(vault_fechado_tx(dom, sub_b, red_b), broker.wallet,
                                        "VaultCreate (Loan Broker B, privado e fechado)")])]
        vault_id = L.created(r[0], "Vault")
        r = [E.tx(x) for x in L.batch([
            ({"TransactionType": "LoanBrokerSet", "VaultID": vault_id,
              "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
              "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
              "CoverRateLiquidation": COVER_RATE_LIQUIDATION, "ManagementFeeRate": 0},
             broker.wallet, "LoanBrokerSet (B)"),
            ({"TransactionType": "VaultDeposit", "VaultID": vault_id, "Amount": DEPOSITO_DEF},
             dep.wallet, "VaultDeposit (mesmo Depositante, mesma credencial: portabilidade)")])]
        lb_id = L.created(r[0], "LoanBroker")
        [E.tx(x) for x in L.batch([({"TransactionType": "LoanBrokerCoverDeposit",
                                     "LoanBrokerID": lb_id, "Amount": COBERTURA_DEF},
                                    broker.wallet, "LoanBrokerCoverDeposit (B)")])]
        est = salvar_estado(args, b_depositor_domain_id=dom, b_vault_id=vault_id,
                            b_share_mpt_id=L.entry(vault_id)["ShareMPTID"], b_loan_broker_id=lb_id,
                            b_loan_broker_account=L.entry(lb_id)["Account"])
    env = montar_env(c, est, "2")
    E.dados["fase"] = exigir_fase(env, "Investment")
    reg = C.registro("D-DEF2" if args.impair_tardio else "D-DEF", "inadimplencia", "LoanManage impair -> default antes da carência "
                     "(controle) -> default após NextPaymentDueDate + GracePeriod",
                     "Comparável à T07 (6b)", "First-Loss Capital (XLS-66)",
                     "impair tesSUCCESS; default precoce tecTOO_SOON; default tesSUCCESS; "
                     "cobertura = min(DebtTotal x CRM x CRL, exposição, CoverAvailable)")
    termos = {"PaymentInterval": INTERVALO_DEF, "GracePeriod": CARENCIA_DEF}
    rec, ef, loan_id = originar_ev(env, t, "LoanSet (D-DEF)", loanset(env, t, **termos))
    E.tx(rec, reg)
    exigir(rec)
    salvar_estado(args, b_loan_default=loan_id)
    if args.impair_tardio:
        # fixCleanup3_4_0 (ativo na devnet): impair só de empréstimo em atraso
        # (LoanManage.cpp, impairLoan: "Cannot impair a loan that is not late")
        venc = int(CR.loan_estado(loan_id)["NextPaymentDueDate"])
        reg["evidencias"]["espera_ate_atraso"] = {
            "NextPaymentDueDate": venc, "primeiro_validado_apos": L.wait_close_time_after(
                venc, timeout=300)}
    fin_antes = CR.financeiro(env)
    imp = E.tx(enviar({"TransactionType": "LoanManage", "LoanID": loan_id,
                       "Flags": CR.TF_LOAN_IMPAIR}, env.broker, "LoanManage (tfLoanImpair)"), reg)
    fin_imp = CR.financeiro(env)
    est_imp = CR.loan_estado(loan_id)
    cedo = E.tx(enviar({"TransactionType": "LoanManage", "LoanID": loan_id,
                        "Flags": CR.TF_LOAN_DEFAULT}, env.broker,
                       "LoanManage (tfLoanDefault antes da carência)"), reg)
    limite = int(est_imp["NextPaymentDueDate"]) + int(est_imp["GracePeriod"])
    t0 = time.time()
    apos = L.wait_close_time_after(limite, timeout=400)
    espera_s = round(time.time() - t0, 1)
    fin_pre = CR.financeiro(env)
    exposicao = Decimal(str(est_imp["TotalValueOutstanding"]))
    esperada = CR.cobertura_esperada(fin_pre["drops"]["DebtTotal"], exposicao,
                                     fin_pre["drops"]["CoverAvailable"])
    dft = E.tx(enviar({"TransactionType": "LoanManage", "LoanID": loan_id,
                       "Flags": CR.TF_LOAN_DEFAULT}, env.broker,
                      "LoanManage (tfLoanDefault após a carência)"), reg)
    fin_def = CR.financeiro(env)
    est_def = CR.loan_estado(loan_id)
    hdr = L.ledger_header(dft["ledger_index"]) if dft.get("ledger_index") else None
    cov_antes = int(Decimal(str(fin_pre["drops"]["CoverAvailable"])))
    cov_depois = int(Decimal(str(fin_def["drops"]["CoverAvailable"])))
    tot_antes = Decimal(str(fin_pre["drops"]["AssetsTotal"]))
    tot_depois = Decimal(str(fin_def["drops"]["AssetsTotal"]))
    consumida = cov_antes - cov_depois
    reg["evidencias"].update(
        loan_apos_LoanSet=ef.get("loan_estado"), loan_apos_impair=est_imp,
        limite_default_close_time=limite, primeiro_validado_apos_limite=apos, espera_s=espera_s,
        ledger_do_default=hdr, loan_apos_default=est_def,
        financeiro={"antes_impair": fin_antes, "apos_impair": fin_imp, "antes_default": fin_pre,
                    "apos_default": fin_def},
        cobertura_consumida_drops=consumida, cobertura_esperada_drops=esperada,
        perda_realizada_no_Vault_drops=int(tot_antes - tot_depois),
        parcela_coberta_pela_primeira_perda=float(Decimal(consumida) / exposicao),
        perda_relativa_ao_Vault=float((tot_antes - tot_depois) / tot_antes),
        valor_por_cota_antes=fin_pre.get("valor_por_cota_drops"),
        valor_por_cota_depois=fin_def.get("valor_por_cota_drops"),
        LossUnrealized_apos_impair=fin_imp["drops"]["LossUnrealized"],
        formula="cobertura = min(DebtTotal x CoverRateMinimum x CoverRateLiquidation, exposição "
                "do Loan, CoverAvailable) (LoanManage.cpp, defaultLoan)")
    reg["obtido"] = f"impair {code(imp)}; default precoce {code(cedo)}; default {code(dft)}"
    ok = (imp.get("result") == "tesSUCCESS" and cedo.get("result") == "tecTOO_SOON"
          and dft.get("result") == "tesSUCCESS" and est_def.get("default")
          and consumida == esperada)
    C.finalizar(reg, ok)
    E.dados["registros"].append(reg)
    E.gravar()
    print(reg["id"], reg["status"], reg["obtido"], "consumida", consumida, "esperada", esperada,
          "perda", int(tot_antes - tot_depois))


def etapa_tempo(args, c):
    """D-TEMPO: N LoanSet nativos por condição (ABBA), submissão -> validado; LoanPay/LoanDelete."""
    est = carregar_estado(args)
    preflight()
    E = Etapa(f"tempo-{args.rodada}", args)
    env = montar_env(c, est)
    E.dados["fase"] = exigir_fase(env, "Investment")
    com, sem = c["tomador"], c["tomador_b"]
    limpar_credenciais(E, sem)
    if not [x for x in A.credenciais_de(com) if x["CredentialType"] == A.CRED_B and x["aceita"]]:
        limpar_credenciais(E, com)
        credenciar(E, c["emissor"], com, A.CRED_B)
    condicoes = {"tomador_com_credencial": com, "tomador_sem_credencial": sem}
    nomes = list(condicoes)
    csv_path = args.dir / "N11-tempo.csv"
    novo = not csv_path.exists()
    linhas = []
    contagem = {n: 0 for n in nomes}
    total = args.aquecimento + args.n
    v_ini, t_ini = L.validated_ledger(), time.time()
    cl_min_prev = None

    def cl_min():
        cl = estado_no().get("complete_ledgers") or ""
        try:
            return int(cl.split(",")[-1].split("-")[0])
        except ValueError:
            return None

    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_CAMPOS, extrasaction="ignore")
        if novo:
            w.writeheader()
        for i in range(total):
            ordem = nomes if i % 2 == 0 else list(reversed(nomes))
            aq = int(i < args.aquecimento)
            loans = []
            par = []
            for nome in ordem:
                tom = condicoes[nome]
                contagem[nome] += 1
                rec = E.tx(medir(loanset(env, tom), f"LoanSet D-TEMPO {nome} #{contagem[nome]}"))
                par.append((nome, rec))
                lid = L.created(rec, "Loan")
                if lid:
                    loans.append((nome, tom, lid))
                if rec.get("result") != "tesSUCCESS":
                    print("ATENÇÃO", nome, rec["engine_result"], rec.get("result"), flush=True)
            for nome, tom, lid in loans:
                for r in quitar(E, env, tom, lid, rotulo=f"D-TEMPO {nome}"):
                    par.append((nome, r))
            m = cl_min()
            rot = cl_min_prev is not None and m is not None and m != cl_min_prev
            cl_min_prev = m
            for nome, rec in par:
                linha = {"etapa": f"tempo-{args.rodada}", "condicao": nome,
                         "amostra": contagem[nome], "aquecimento": aq,
                         "label": rec["label"], "resultado": rec.get("result"),
                         "submit_ms": rec.get("submit_rpc_ms"), "complete_ledgers_min": m,
                         "rotacao_proxima": int(rot),
                         **{k: rec.get(k) for k in ("t_utc", "tx_type", "ping_ms",
                                                    "submit_validado_s", "validado_antes",
                                                    "ledger_index", "ledgers_ate_validar",
                                                    "engine_result", "fee_drops", "blob_bytes",
                                                    "hash")}}
                linhas.append(linha)
                w.writerow(linha)
            f.flush()
            if i % 5 == 4 or i == total - 1:
                print(f"  tempo {args.rodada}: {i + 1}/{total} pares", flush=True)
    v_fim, t_fim = L.validated_ledger(), time.time()
    E.dados["janela"] = {"validado_inicio": v_ini, "validado_fim": v_fim,
                         "duracao_s": round(t_fim - t_ini, 1),
                         "ledgers": v_fim["ledger_index"] - v_ini["ledger_index"],
                         "intervalo_medio_entre_ledgers_s": round(
                             (t_fim - t_ini) / max(1, v_fim["ledger_index"] - v_ini["ledger_index"]),
                             3)}
    E.dados["n"] = args.n
    E.dados["aquecimento"] = args.aquecimento
    E.dados["condicoes"] = {n: condicoes[n].public() for n in nomes}
    E.dados["falhas"] = [l for l in linhas if l["resultado"] != "tesSUCCESS"]
    E.gravar()


def etapa_agregar(args, c):
    """Estatísticas do CSV de tempo (sem aquecimento, só tesSUCCESS) e comparação com L (T04)."""
    linhas = list(csv.DictReader((args.dir / "N11-tempo.csv").open(encoding="utf-8")))

    def serie(tx_type, cond=None, campo="submit_validado_s", excluir_rotacao=False):
        out = []
        for l in linhas:
            if l["tx_type"] != tx_type or l["aquecimento"] == "1" or l["resultado"] != "tesSUCCESS":
                continue
            if cond and l["condicao"] != cond:
                continue
            if excluir_rotacao and l["rotacao_proxima"] == "1":
                continue
            if l[campo] not in ("", None):
                out.append(float(l[campo]))
        return out

    ag = []
    for tx_type in ("LoanSet", "LoanPay", "LoanDelete"):
        for cond in ("tomador_com_credencial", "tomador_sem_credencial", None):
            item = {"tx_type": tx_type, "condicao": cond or "todas"}
            for campo in ("submit_validado_s", "submit_ms", "ping_ms", "ledgers_ate_validar"):
                item[campo] = estat(serie(tx_type, cond, campo))
            item["submit_validado_s_sem_rotacao"] = estat(serie(tx_type, cond, excluir_rotacao=True))
            ag.append(item)
    a = serie("LoanSet", "tomador_com_credencial")
    b = serie("LoanSet", "tomador_sem_credencial")
    comp = {"submit_validado_s": {"dif_mediana_com_menos_sem": (
        statistics.median(a) - statistics.median(b)) if a and b
        else None, "ic95": ic_diferenca(a, b) if a and b else None}}
    am = serie("LoanSet", "tomador_com_credencial", "submit_ms")
    bm = serie("LoanSet", "tomador_sem_credencial", "submit_ms")
    comp["submit_ms"] = {"ic95": ic_diferenca(am, bm) if am and bm else None}
    local = {}
    t04 = Path(r"C:\Poli\TCC\finalizacao\evidencias\T04-desempenho.json")
    if t04.exists():
        d = json.loads(t04.read_text(encoding="utf-8"))
        for x in d.get("agregados", []):
            if x.get("parte") == "loanset":
                local[f"{x['rodada']}/{x['condicao']}"] = {
                    k: x.get(k) for k in ("submit_ms", "submit_validado_s", "ping_ms")}
    tempo_json = sorted(args.dir.glob("N11-tempo-*.json"))
    janelas = {}
    for p in tempo_json:
        dd = json.loads(p.read_text(encoding="utf-8"))
        janelas[p.name] = dd.get("janela")
    out = {"gerado_utc": agora(), "agregados": ag, "comparacao_condicoes_devnet": comp,
           "local_T04_loanset": local, "janelas": janelas,
           "n_linhas_csv": len(linhas),
           "falhas": [l for l in linhas if l["resultado"] != "tesSUCCESS"],
           "metodo": "submit_validado_s: do início do submit até tx validated:true (sondagem de "
                     "0,1 s numa conexão HTTP persistente ao D1); submit_ms: latência do RPC "
                     "submit; ledgers_ate_validar: ledger da inclusão - ledger validado antes do "
                     "submit; aquecimento descartado; IC 95 % por bootstrap percentil (10 000)"}
    texto = json.dumps(out, indent=2, ensure_ascii=False, default=str)
    (args.dir / "N11-tempo-agregado.json").write_text(checar_texto(texto), encoding="utf-8")
    for x in ag:
        s = x["submit_validado_s"]
        if s:
            print(x["tx_type"], x["condicao"], "n", s["n"], "med", round(s["mediana"], 3), "p95",
                  round(s["p95"], 3), "ic", [round(v, 3) for v in s["ic95_mediana"]],
                  "| submit_ms med", round(x["submit_ms"]["mediana"], 2))
    print("dif LoanSet com-sem:", comp)


def etapa_limpar(args, c):
    """Apaga Loans, cotas, cobertura, LoanBrokers, Vaults, domínios e credenciais criados."""
    est = carregar_estado(args)
    preflight()
    E = Etapa("limpar", args)
    passos = []

    def tentar(label, tx, conta):
        rec = E.tx(enviar(tx, conta, label))
        passos.append(resumo_tx(rec))
        print(label, "->", code(rec), flush=True)
        return rec

    for qual, prefixo in (("1", ""), ("2", "b_")):
        if not est.get(f"{prefixo}vault_id"):
            continue
        env = montar_env(c, est, qual)
        broker = env.broker
        # Loans restantes (de qualquer Tomador) deste LoanBroker
        for tom in (c["tomador"], c["tomador_b"]):
            for o in L.account_objects(tom.address):
                if o.get("LedgerEntryType") == "Loan" and o.get("LoanBrokerID") == env.loan_broker_id:
                    lid = o["index"]
                    estl = CR.loan_estado(lid)
                    if estl.get("PaymentRemaining") and not estl.get("default"):
                        quitar(E, env, tom, lid, rotulo="(limpeza)")
                    else:
                        tentar("LoanDelete (limpeza)", {"TransactionType": "LoanDelete",
                                                        "LoanID": lid}, broker)
        # cotas: cada titular resgata tudo (Vault fechado: só a partir de RedemptionDate)
        titulares = [x for x in (c["depositante"], c["depositante_b"], c["tomador"],
                                 c["tomador_b"]) if cotas(env, x)]
        if titulares and L.entry(env.vault_id):
            E.dados.setdefault("fase_no_resgate", {})[qual] = exigir_fase(
                env, "Redemption", esperar_s=args.esperar_resgate_min * 60)
        for conta in titulares:
            n = cotas(env, conta)
            if n:
                tentar(f"VaultWithdraw (todas as cotas de {conta.papel})",
                       {"TransactionType": "VaultWithdraw", "VaultID": env.vault_id,
                        "Amount": {"mpt_issuance_id": env.share_mpt_id, "value": str(n)}}, conta)
        lb = L.entry(env.loan_broker_id) or {}
        cover = int(Decimal(str(lb.get("CoverAvailable", "0"))))
        if cover:
            tentar("LoanBrokerCoverWithdraw (toda a cobertura)",
                   {"TransactionType": "LoanBrokerCoverWithdraw",
                    "LoanBrokerID": env.loan_broker_id, "Amount": str(cover)}, broker)
        if lb:
            tentar("LoanBrokerDelete", {"TransactionType": "LoanBrokerDelete",
                                        "LoanBrokerID": env.loan_broker_id}, broker)
        if L.entry(env.vault_id):
            E.dados.setdefault("vault_antes_do_delete", {})[qual] = vault_estado(env)
            tentar("VaultDelete", {"TransactionType": "VaultDelete", "VaultID": env.vault_id},
                   broker)
        for dom in (env.depositor_domain_id, getattr(env, "borrower_domain_id", None)):
            if dom and L.entry(dom):
                tentar("PermissionedDomainDelete", {"TransactionType": "PermissionedDomainDelete",
                                                    "DomainID": dom}, broker)
    for conta in (c["depositante"], c["depositante_b"], c["tomador"], c["tomador_b"]):
        for rec in limpar_credenciais(E, conta):
            passos.append(resumo_tx(rec))
    E.dados["passos"] = passos
    E.dados["restante"] = {
        p.papel: [{"tipo": o.get("LedgerEntryType"), "index": o.get("index")}
                  for o in L.account_objects(p.address)] for p in c.values()}
    E.dados["contas_fim"] = conta_estado(c.values())
    E.gravar()
    print("restante:", {k: len(v) for k, v in E.dados["restante"].items()})


def etapa_seeds(args, c):
    seeds = _seeds()
    achados = {}
    n = 0
    for p in sorted(args.dir.rglob("*")):
        if p.is_file():
            n += 1
            txt = p.read_bytes().decode("utf-8", errors="ignore")
            hits = sum(1 for s in seeds if s in txt)
            if hits:
                achados[str(p)] = hits
    print(f"varredura: {n} arquivos, {len(seeds)} seeds do .env.devnet, achados: {achados or 0}")
    return achados


ETAPAS = {"feature": etapa_feature, "recuperar": etapa_recuperar, "cfg": etapa_cfg, "minimos": etapa_minimos,
          "dep": etapa_dep, "bl": etapa_bl, "ext": etapa_ext, "v12": etapa_v12,
          "ciclo": etapa_ciclo, "r01": etapa_r01, "def": etapa_def, "tempo": etapa_tempo,
          "agregar": etapa_agregar, "limpar": etapa_limpar, "seeds": etapa_seeds}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("etapa", choices=list(ETAPAS))
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--only", nargs="+", help="bl: condições (C01 ... C07)")
    parser.add_argument("--n", type=int, default=30)
    parser.add_argument("--aquecimento", type=int, default=2)
    parser.add_argument("--rodada", default="r1")
    parser.add_argument("--impair-tardio", action="store_true",
                        help="def: espera o vencimento antes do impair (D-DEF2)")
    parser.add_argument("--esperar-resgate-min", type=float, default=150.0,
                        help="limpar: espera máxima pela fase de resgate (RedemptionDate)")
    parser.add_argument("--desde", type=int, default=100700, help="recuperar: ledger mínimo")
    parser.add_argument("--subscricao-min", type=float, default=15.0,
                        help="cfg/def: minutos até SubscriptionDate (fim dos depósitos)")
    parser.add_argument("--investimento-min", type=float, default=120.0,
                        help="cfg/def: minutos entre SubscriptionDate e RedemptionDate")
    args = parser.parse_args(argv)
    c = contas()
    ETAPAS[args.etapa](args, c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
