"""Bateria de desempenho e custo operacional (T04).

Executar a partir da raiz do repositório, com o nó local em http://127.0.0.1:5005:

    python -m tests.cenarios.desempenho custos              # medidas determinísticas (uma vez)
    python -m tests.cenarios.desempenho loanset --rodada r1  # LoanSet com x sem extensão (tempo)
    python -m tests.cenarios.desempenho escala --rodada r1   # nº de pares e de credenciais (tempo)
    python -m tests.cenarios.desempenho agregar              # CSV -> JSON de agregados

Saídas (padrão em ``tests/cenarios/output/``; ``--dir`` muda a pasta):
- ``T04-desempenho.csv``: uma linha por transação/amostra (acrescenta; não apaga);
- ``T04-custos.json``: medidas determinísticas (fases, objetos, reservas, bytes, taxa mínima);
- ``T04-desempenho.json``: agregados (mediana, p95, IC 95 % por bootstrap) gerados por ``agregar``.

Método de tempo: o RPC ``submit`` aplica a transação ao ledger aberto (preflight, preclaim e
doApply) e só então devolve o ``engine_result``; a latência dele, medida no cliente por uma
conexão HTTP persistente com TCP_NODELAY, é a métrica principal. Antes de cada amostra mede-se
o ``ping`` na mesma conexão (piso de transporte). Cada amostra espera a validação (laço externo
de ``ledger_accept`` a cada 1 s) antes da próxima, de modo que há um ``LoanSet`` por ledger e o
estado é comparável entre as condições. As condições são intercaladas (pares AB/BA alternados,
ou ordem embaralhada por rodada quando há mais de duas), com amostras de aquecimento descartadas.

Seeds e chaves privadas ficam só em memória.
"""

import argparse
import csv
import http.client
import json
import platform
import random
import socket
import statistics
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlparse

from xrpl.core.addresscodec import decode_classic_address
from xrpl.core.binarycodec import decode, encode

from src.pistis.infrastructure.config import networks
from src.xrpl.extensions.codec.pistis import register_pistis_fields
from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.loan_broker import deposit_cover, set_loan_broker
from tests.depositante import deposit as depositor_deposit
from tests.tomador import pay_loan
from tests.utils.common import JSON_RPC_URL, PROJECT_DIR, rpc, text_hex

DEFAULT_DIR = PROJECT_DIR / "tests" / "cenarios" / "output"
PRINCIPAL_MEDICAO = "10000000"  # 10 XRP: mesmo valor em todas as condições de tempo
POLL_VALIDADO_S = 0.02
CSV_CAMPOS = [
    "rodada", "parte", "condicao", "amostra", "aquecimento", "t_utc", "fase", "papel",
    "tx_type", "submit_ms", "ping_ms", "submit_validado_s", "engine_result", "resultado",
    "ledger_index", "fee_drops", "blob_bytes", "objetos_criados", "hash",
    "ledger_aberto",  # N12: ledger aberto no nó logo antes do submit (ledgers até validar)
]


# --- cliente HTTP com conexão persistente ----------------------------------------------

class Cliente:
    """JSON-RPC por uma única conexão HTTP/1.1 persistente, com TCP_NODELAY.

    O ``requests.post`` dos helpers abre uma conexão por chamada; neste ambiente (Windows +
    WSL1) isso custa ~15 ms por chamada e mascara o tempo de processamento.
    """

    def __init__(self, url=JSON_RPC_URL):
        parsed = urlparse(url)
        self.host, self.port = parsed.hostname, parsed.port or 80
        self.conn = None

    def _abrir(self):
        self.conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
        self.conn.connect()
        self.conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def chamar(self, method, **params):
        """Devolve (result, segundos). O tempo cobre envio, processamento e leitura da resposta."""
        body = json.dumps({"method": method, "params": [params]}).encode()
        for tentativa in (0, 1):
            if self.conn is None:
                self._abrir()
            try:
                t0 = time.perf_counter()
                self.conn.request("POST", "/", body=body,
                                  headers={"Content-Type": "application/json"})
                resp = self.conn.getresponse()
                data = resp.read()
                dt = time.perf_counter() - t0
                return json.loads(data)["result"], dt
            except (http.client.HTTPException, OSError):
                self.conn = None
                if tentativa:
                    raise
        raise RuntimeError("inalcançável")


CLIENTE = Cliente()


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def estado_no():
    s = rpc("server_state")["state"]
    v = s.get("validated_ledger", {})
    return {"build_version": s.get("build_version"), "server_state": s.get("server_state"),
            "uptime_s": s.get("uptime"), "io_latency_ms": s.get("io_latency_ms"),
            "load_factor": s.get("load_factor"), "complete_ledgers": s.get("complete_ledgers"),
            "base_fee_drops": v.get("base_fee"), "reserve_base_drops": v.get("reserve_base"),
            "reserve_inc_drops": v.get("reserve_inc"), "validated_seq": v.get("seq"),
            "t_utc": agora()}


# --- amostra de tempo ---------------------------------------------------------------------

def amostra_submit(signed, esperar=True):
    """ping (piso) + submit cronometrado + espera da validação. Devolve dict."""
    networks.ensure_submit_allowed(L.PROFILE, rpc)  # revisão N09, ponto 3 (bloqueio direto)
    register_pistis_fields()
    blob = encode(signed)
    aberto, _ = CLIENTE.chamar("ledger_current")  # fora do tempo medido (N12)
    CLIENTE.chamar("ping")  # aquece a conexão ociosa (1ª chamada após pausa custa ~5 ms)
    _, dt_ping = CLIENTE.chamar("ping")
    t_ini = time.perf_counter()
    res, dt = CLIENTE.chamar("submit", tx_blob=blob)
    out = {"t_utc": agora(), "submit_ms": round(dt * 1000, 3), "ping_ms": round(dt_ping * 1000, 3),
           "engine_result": res.get("engine_result") or res.get("error"),
           "hash": (res.get("tx_json") or {}).get("hash"), "blob_bytes": len(blob) // 2,
           "fee_drops": int(signed["Fee"]), "tx_type": signed["TransactionType"],
           "resultado": None, "ledger_index": None, "submit_validado_s": None,
           "ledger_aberto": aberto.get("ledger_current_index")}
    if not esperar or not out["hash"] or out["engine_result"][:3] in L.NOT_INCLUDED:
        return out
    limite = time.time() + 30
    while time.time() < limite:
        r, _ = CLIENTE.chamar("tx", transaction=out["hash"])
        if r.get("validated"):
            out["submit_validado_s"] = round(time.perf_counter() - t_ini, 4)
            out["resultado"] = r["meta"]["TransactionResult"]
            out["ledger_index"] = int(r["ledger_index"])
            out["loan_id"] = next((n["CreatedNode"]["LedgerIndex"] for n in r["meta"]["AffectedNodes"]
                                   if n.get("CreatedNode", {}).get("LedgerEntryType") == "Loan"),
                                  None)
            return out
        time.sleep(POLL_VALIDADO_S)
    out["resultado"] = "timeout"
    return out


class Sequencias:
    def __init__(self):
        self.seq = {}

    def proxima(self, conta):
        if conta.address not in self.seq:
            self.seq[conta.address] = L.next_sequence(conta.address)
        s = self.seq[conta.address]
        self.seq[conta.address] += 1
        return s


def loanset_assinado(env, tomador, seqs, com_vault_id, principal=PRINCIPAL_MEDICAO, fee=None):
    tx = A.loanset_tx(env, tomador, A.VAULT_ID_CORRETO if com_vault_id else None)
    tx["PrincipalRequested"] = principal
    if fee is not None:
        tx["Fee"] = str(fee)
    signed = L.sign(tx, env.broker.wallet, seqs.proxima(env.broker) if seqs else None)
    return L.countersign(signed, tomador.wallet)


# --- utilidades de saída ----------------------------------------------------------------------

def gravar_csv(caminho, linhas):
    novo = not caminho.exists()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_CAMPOS, extrasaction="ignore")
        if novo:
            w.writeheader()
        for linha in linhas:
            w.writerow(linha)


def gravar_json(caminho, dados):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(dados, indent=2, ensure_ascii=False, default=str),
                       encoding="utf-8")


def binario(index):
    r = rpc("ledger_entry", index=index, binary=True, ledger_index="validated")
    hexa = r.get("node_binary")
    if not hexa:
        return None
    register_pistis_fields()
    campos = sorted(decode(hexa).keys())
    return {"index": index, "bytes": len(hexa) // 2, "campos": campos}


def owner_counts(contas):
    out = {}
    for c in contas:
        d = rpc("account_info", account=c.address, ledger_index="validated")["account_data"]
        out[c.papel] = {"OwnerCount": int(d.get("OwnerCount", 0)), "Balance": int(d["Balance"])}
    return out


# --- parte 1: medidas determinísticas (fluxo A01 sequencial, com e sem extensão) -------------

FASES = [
    "1 Configuração do Loan Broker",
    "2 Credenciamento do Depositante",
    "3 Depósito",
    "4 Credenciamento do Tomador",
    "5 Originação",
    "6 Pagamento e encerramento",
]


def a01_sequencial(com_extensao, rodada):
    """Fluxo A01 com uma transação por ledger (como as rotinas manuais do readme)."""
    nome = "com_extensao" if com_extensao else "sem_extensao"
    broker, emissor, dep, tom = (A.nova_conta(p) for p in
                                 ("loan_broker", "emissor", "depositante", "tomador"))
    contas = [broker, emissor, dep, tom]
    t_fund = time.perf_counter()
    fund = A.financiar(contas, [])
    fund_s = time.perf_counter() - t_fund
    registros, fotos = [], {"0 inicial (após financiamento)": owner_counts(contas)}
    ids = {}
    linhas = []

    def tx(fase, conta, transacao, label):
        rec = L.send(transacao, conta.wallet, label)
        if rec["result"] != "tesSUCCESS":
            raise L.SetupError(f"{label}: {rec['engine_result']} / {rec['result']}")
        rec.update(fase=fase, papel=conta.papel)
        registros.append(rec)
        linhas.append({"rodada": rodada, "parte": "a01_sequencial", "condicao": nome,
                       "amostra": len(registros), "aquecimento": 0, "t_utc": agora(),
                       "fase": fase, "papel": conta.papel, "tx_type": rec["tx_type"],
                       "submit_ms": rec["submit_rpc_ms"], "engine_result": rec["engine_result"],
                       "resultado": rec["result"], "ledger_index": rec["ledger_index"],
                       "fee_drops": rec["fee_drops"], "blob_bytes": rec["blob_bytes"],
                       "objetos_criados": ";".join(n["type"] for n in rec.get("created") or []),
                       "hash": rec["hash"]})
        return rec

    t0 = time.perf_counter()
    led0 = L.validated_ledger()["ledger_index"]
    f = FASES[0]
    r = tx(f, broker, {"TransactionType": "PermissionedDomainSet",
                       "AcceptedCredentials": A.pares_json([(emissor, A.CRED_DEPOSITANTE)])},
           "PermissionedDomainSet (Depositantes)")
    ids["dominio_depositantes"] = L.created(r, "PermissionedDomain")
    if com_extensao:
        r = tx(f, broker, {"TransactionType": "PermissionedDomainSet",
                           "AcceptedCredentials": A.pares_json([(emissor, A.CRED_A),
                                                                (emissor, A.CRED_B)])},
               "PermissionedDomainSet (Tomadores)")
        ids["dominio_tomadores"] = L.created(r, "PermissionedDomain")
    r = tx(f, broker, A.vault_create_tx(ids["dominio_depositantes"],
                                        ids.get("dominio_tomadores")), "VaultCreate")
    ids["vault"] = L.created(r, "Vault")
    r = tx(f, broker, {"TransactionType": "LoanBrokerSet", "VaultID": ids["vault"],
                       "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
                       "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
                       "CoverRateLiquidation": 25000, "ManagementFeeRate": 0}, "LoanBrokerSet")
    ids["loan_broker"] = L.created(r, "LoanBroker")
    tx(f, broker, {"TransactionType": "LoanBrokerCoverDeposit", "LoanBrokerID": ids["loan_broker"],
                   "Amount": deposit_cover.AMOUNT_DROPS}, "LoanBrokerCoverDeposit")
    fotos[f] = owner_counts(contas)

    f = FASES[1]
    tx(f, emissor, {"TransactionType": "CredentialCreate", "Subject": dep.address,
                    "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, "CredentialCreate (Depositante)")
    tx(f, dep, {"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, "CredentialAccept (Depositante)")
    fotos[f] = owner_counts(contas)

    f = FASES[2]
    tx(f, dep, {"TransactionType": "VaultDeposit", "VaultID": ids["vault"],
                "Amount": depositor_deposit.AMOUNT_DROPS}, "VaultDeposit")
    fotos[f] = owner_counts(contas)

    f = FASES[3]
    tx(f, emissor, {"TransactionType": "CredentialCreate", "Subject": tom.address,
                    "CredentialType": text_hex(A.CRED_B)}, "CredentialCreate (Tomador)")
    tx(f, tom, {"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                "CredentialType": text_hex(A.CRED_B)}, "CredentialAccept (Tomador)")
    fotos[f] = owner_counts(contas)

    f = FASES[4]
    env = A.Ambiente(nome, broker, [emissor], dep, vault_id=ids["vault"],
                     loan_broker_id=ids["loan_broker"])
    signed = L.countersign(L.sign(A.loanset_tx(env, tom, A.VAULT_ID_CORRETO if com_extensao
                                               else None), broker.wallet), tom.wallet)
    rec = L.submit_wait(signed, "LoanSet")
    if rec["result"] != "tesSUCCESS":
        raise L.SetupError(f"LoanSet: {rec['engine_result']} / {rec['result']}")
    rec.update(fase=f, papel="loan_broker + tomador")
    registros.append(rec)
    linhas.append({"rodada": rodada, "parte": "a01_sequencial", "condicao": nome,
                   "amostra": len(registros), "aquecimento": 0, "t_utc": agora(), "fase": f,
                   "papel": "loan_broker (Account) + tomador (Counterparty)", "tx_type": "LoanSet",
                   "submit_ms": rec["submit_rpc_ms"], "engine_result": rec["engine_result"],
                   "resultado": rec["result"], "ledger_index": rec["ledger_index"],
                   "fee_drops": rec["fee_drops"], "blob_bytes": rec["blob_bytes"],
                   "objetos_criados": ";".join(n["type"] for n in rec.get("created") or []),
                   "hash": rec["hash"]})
    ids["loan"] = L.created(rec, "Loan")
    fotos[f] = owner_counts(contas)
    objetos = {"Vault": binario(ids["vault"]), "Loan": binario(ids["loan"]),
               "LoanBroker": binario(ids["loan_broker"]),
               "PermissionedDomain_depositantes": binario(ids["dominio_depositantes"])}
    if com_extensao:
        objetos["PermissionedDomain_tomadores"] = binario(ids["dominio_tomadores"])
    loanset_campos = sorted(k for k in signed if k not in ("TxnSignature", "SigningPubKey"))

    f = FASES[5]
    tx(f, tom, {"TransactionType": "LoanPay", "LoanID": ids["loan"],
                "Amount": pay_loan.AMOUNT_DROPS, "Flags": pay_loan.FLAGS}, "LoanPay")
    tx(f, tom, {"TransactionType": "LoanDelete", "LoanID": ids["loan"]}, "LoanDelete")
    fotos[f] = owner_counts(contas)
    total_s = time.perf_counter() - t0
    led1 = L.validated_ledger()["ledger_index"]

    por_fase = []
    for fase in FASES:
        rs = [r for r in registros if r["fase"] == fase]
        por_fase.append({
            "fase": fase, "transacoes": len(rs),
            "tipos": [r["tx_type"] for r in rs],
            "taxa_drops": sum(r["fee_drops"] for r in rs),
            "objetos_criados": [n["type"] for r in rs for n in r.get("created") or []],
            "objetos_removidos": [n["type"] for r in rs for n in r.get("deleted") or []],
            "por_papel": {p: sum(1 for r in rs if r["papel"] == p)
                          for p in sorted({r["papel"] for r in rs})},
        })
    return {
        "condicao": nome,
        "contas": [c.public() for c in contas],
        "financiamento": {"transacoes": len(fund), "segundos": round(fund_s, 3)},
        "ids": ids,
        "por_fase": por_fase,
        "total_transacoes": len(registros),
        "total_taxa_drops": sum(r["fee_drops"] for r in registros),
        "owner_count_por_fase": fotos,
        "objetos_binarios": objetos,
        "loanset_blob_bytes": rec["blob_bytes"],
        "loanset_campos": loanset_campos,
        "ponta_a_ponta": {"segundos": round(total_s, 3), "ledgers_validados": led1 - led0,
                          "ledger_inicial": led0, "ledger_final": led1},
        "transacoes": [{k: r.get(k) for k in ("label", "fase", "papel", "tx_type", "fee_drops",
                                              "blob_bytes", "result", "hash", "ledger_index",
                                              "submit_rpc_ms")}
                       | {"criados": [n["type"] for n in r.get("created") or []]}
                       for r in registros],
    }, linhas


def a01_em_lotes(rodada):
    """A01 com extensão submetendo juntas as transações independentes (cadeia de dependências)."""
    broker, emissor, dep, tom = (A.nova_conta(p) for p in
                                 ("loan_broker", "emissor", "depositante", "tomador"))
    A.financiar([broker, emissor, dep, tom], [])
    t0 = time.perf_counter()
    led0 = L.validated_ledger()["ledger_index"]
    niveis = []
    r = L.batch([
        ({"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": A.pares_json([(emissor, A.CRED_DEPOSITANTE)])}, broker.wallet, "PD dep"),
        ({"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": A.pares_json([(emissor, A.CRED_A), (emissor, A.CRED_B)])},
         broker.wallet, "PD tom"),
        ({"TransactionType": "CredentialCreate", "Subject": dep.address,
          "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, emissor.wallet, "CC dep"),
        ({"TransactionType": "CredentialCreate", "Subject": tom.address,
          "CredentialType": text_hex(A.CRED_B)}, emissor.wallet, "CC tom"),
    ])
    niveis.append([x["tx_type"] for x in r])
    dd, dt = L.created(r[0], "PermissionedDomain"), L.created(r[1], "PermissionedDomain")
    r = L.batch([
        (A.vault_create_tx(dd, dt), broker.wallet, "VaultCreate"),
        ({"TransactionType": "CredentialAccept", "Issuer": emissor.address,
          "CredentialType": text_hex(A.CRED_DEPOSITANTE)}, dep.wallet, "CA dep"),
        ({"TransactionType": "CredentialAccept", "Issuer": emissor.address,
          "CredentialType": text_hex(A.CRED_B)}, tom.wallet, "CA tom"),
    ])
    niveis.append([x["tx_type"] for x in r])
    vault = L.created(r[0], "Vault")
    r = L.batch([
        ({"TransactionType": "LoanBrokerSet", "VaultID": vault,
          "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
          "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
          "CoverRateLiquidation": 25000, "ManagementFeeRate": 0}, broker.wallet, "LBS"),
        ({"TransactionType": "VaultDeposit", "VaultID": vault,
          "Amount": depositor_deposit.AMOUNT_DROPS}, dep.wallet, "VD"),
    ])
    niveis.append([x["tx_type"] for x in r])
    lb = L.created(r[0], "LoanBroker")
    r = L.batch([({"TransactionType": "LoanBrokerCoverDeposit", "LoanBrokerID": lb,
                   "Amount": deposit_cover.AMOUNT_DROPS}, broker.wallet, "LBCD")])
    niveis.append([x["tx_type"] for x in r])
    env = A.Ambiente("lotes", broker, [emissor], dep, vault_id=vault, loan_broker_id=lb)
    rec = L.submit_wait(A.assinar_loanset(env, tom), "LoanSet")
    if rec["result"] != "tesSUCCESS":
        raise L.SetupError(f"LoanSet: {rec['result']}")
    niveis.append(["LoanSet"])
    loan = L.created(rec, "Loan")
    niveis.append([L.send({"TransactionType": "LoanPay", "LoanID": loan, "Amount": pay_loan.AMOUNT_DROPS,
                           "Flags": pay_loan.FLAGS}, tom.wallet, "LoanPay")["tx_type"]])
    rr = L.send({"TransactionType": "LoanDelete", "LoanID": loan}, tom.wallet, "LoanDelete")
    if rr["result"] != "tesSUCCESS":
        raise L.SetupError("LoanDelete")
    niveis.append(["LoanDelete"])
    return {"rodada": rodada, "niveis": niveis, "transacoes": sum(len(n) for n in niveis),
            "segundos": round(time.perf_counter() - t0, 3),
            "ledgers_validados": L.validated_ledger()["ledger_index"] - led0}


def taxa_minima_loanset(rodada):
    """Submete LoanSet com taxas crescentes até ser aceito (tel* não entra no ledger)."""
    env = A.montar("T04-taxa", extras=("tomador",))
    t = env.extras["tomador"]
    A.credenciar(env.emissor, t, A.CRED_B, [])
    tentativas = []
    for fee in (10, 19, 20):
        seq = L.next_sequence(env.broker.address)
        signed = L.countersign(L.sign({**A.loanset_tx(env, t), "Fee": str(fee),
                                       "PrincipalRequested": PRINCIPAL_MEDICAO},
                                      env.broker.wallet, seq), t.wallet)
        rec = L.submit_wait(signed, f"LoanSet fee={fee}")
        tentativas.append({"fee_drops": fee, "engine_result": rec["engine_result"],
                           "resultado": rec["result"], "incluida": rec["included"]})
        if rec["result"] == "tesSUCCESS":
            break
    return {"rodada": rodada, "base_fee_drops": estado_no()["base_fee_drops"],
            "tentativas": tentativas}


def parte_custos(args):
    inicio = estado_no()
    com, l1 = a01_sequencial(True, args.rodada)
    sem, l2 = a01_sequencial(False, args.rodada)
    lotes = a01_em_lotes(args.rodada)
    taxa = taxa_minima_loanset(args.rodada)
    gravar_csv(args.csv, l1 + l2)
    dados = {"inicio": inicio, "fim": estado_no(), "com_extensao": com, "sem_extensao": sem,
             "a01_em_lotes": lotes, "taxa_minima_loanset": taxa}
    gravar_json(args.dir / "T04-custos.json", dados)
    print(json.dumps({"com": com["total_transacoes"], "sem": sem["total_transacoes"],
                      "loanset_bytes": [com["loanset_blob_bytes"], sem["loanset_blob_bytes"]],
                      "ponta_a_ponta": [com["ponta_a_ponta"], sem["ponta_a_ponta"]],
                      "lotes": lotes, "taxa": taxa}, indent=1, default=str))


# --- parte 3: LoanSet com x sem extensão ------------------------------------------------------

def executar_amostras(condicoes, n, aquecimento, rodada, parte, ordem="abba", semente=0):
    """condicoes: {nome: (env, tomador, com_vault_id)}. Devolve linhas do CSV."""
    seqs = Sequencias()
    nomes = list(condicoes)
    rng = random.Random(semente)
    linhas = []
    contagem = {c: 0 for c in nomes}
    total = aquecimento + n
    for i in range(total):
        if ordem == "abba":
            seq_nomes = nomes if i % 2 == 0 else list(reversed(nomes))
        else:
            seq_nomes = nomes[:]
            rng.shuffle(seq_nomes)
        for nome in seq_nomes:
            env, tom, com_vid = condicoes[nome]
            signed = loanset_assinado(env, tom, seqs, com_vid)
            a = amostra_submit(signed)
            contagem[nome] += 1
            linhas.append({"rodada": rodada, "parte": parte, "condicao": nome,
                           "amostra": contagem[nome], "aquecimento": int(i < aquecimento),
                           **{k: a[k] for k in ("t_utc", "submit_ms", "ping_ms", "submit_validado_s",
                                                "engine_result", "resultado", "ledger_index",
                                                "fee_drops", "blob_bytes", "hash", "tx_type",
                                                "ledger_aberto")},
                           "objetos_criados": "Loan" if a.get("loan_id") else ""})
            if a["resultado"] != "tesSUCCESS":
                print("ATENÇÃO", nome, a["engine_result"], a["resultado"], flush=True)
        if i % 5 == 4:
            print(f"  {parte} {rodada}: {i + 1}/{total} rodadas de amostras", flush=True)
    return linhas


def parte_loanset(args):
    inicio = estado_no()
    com = A.montar(f"T04-{args.rodada}-com", extras=("tomador",))
    sem = A.montar(f"T04-{args.rodada}-sem", extras=("tomador",), vincular_tomador=False)
    for env in (com, sem):
        A.credenciar(env.emissor, env.extras["tomador"], A.CRED_B, [])
    condicoes = {"com_extensao": (com, com.extras["tomador"], True),
                 "sem_extensao": (sem, sem.extras["tomador"], False)}
    linhas = executar_amostras(condicoes, args.n, args.aquecimento, args.rodada, "loanset")
    gravar_csv(args.csv, linhas)
    meta = {"rodada": args.rodada, "inicio": inicio, "fim": estado_no(),
            "ambientes": {"com_extensao": com.resumo(), "sem_extensao": sem.resumo()},
            "n": args.n, "aquecimento": args.aquecimento}
    gravar_json(args.dir / f"T04-loanset-{args.rodada}.json", meta)
    resumo(linhas)


# --- partes 4 e 5: nº de pares e de credenciais -------------------------------------------------

def chave(conta):
    return decode_classic_address(conta.address)


def posicao_no_dominio(domain_id, emissor, tipo):
    node = L.entry(domain_id)
    lista = [(i["Credential"]["Issuer"], i["Credential"]["CredentialType"])
             for i in node["AcceptedCredentials"]]
    return lista.index((emissor.address, text_hex(tipo))) + 1, len(lista)


def parte_escala(args):
    inicio = estado_no()
    pool = [A.nova_conta(f"emissor{i + 1}") for i in range(10)]
    tom = A.nova_conta("tomador_pares")
    tom_c = {k: A.nova_conta(f"tomador_{k}cred") for k in (1, 10, 20)}
    A.financiar(pool + [tom] + list(tom_c.values()), [])
    pool.sort(key=chave)  # ordem canônica do ledger: AccountID crescente, depois tipo
    primeiro, ultimo = pool[0], pool[-1]
    filler = "PISTIS:FILLER:v1"

    # credenciais: Tomador das variações de pares tem (primeiro, B) e (último, B)
    pedidos = [(primeiro, tom, A.CRED_B), (ultimo, tom, A.CRED_B)]
    extras = [(pool[(k % 9) + 1], f"PISTIS:EXTRA:{k // 9}:v1") for k in range(19)]
    for k, t in tom_c.items():
        pedidos.append((primeiro, t, A.CRED_B))
        pedidos.extend((e, t, tipo) for e, tipo in extras[:k - 1])
    L.batch([({"TransactionType": "CredentialCreate", "Subject": s.address,
               "CredentialType": text_hex(tipo)}, e.wallet, f"CC {tipo}") for e, s, tipo in pedidos])
    L.batch([({"TransactionType": "CredentialAccept", "Issuer": e.address,
               "CredentialType": text_hex(tipo)}, s.wallet, f"CA {tipo}") for e, s, tipo in pedidos])
    contagem_cred = {k: len(A.credenciais_de(t)) for k, t in tom_c.items()}

    def pares(n, posicao):
        if n == 1:
            return [(primeiro, A.CRED_B)]
        if posicao == "primeiro":
            return [(primeiro, A.CRED_B)] + [(pool[j], filler) for j in range(1, n)]
        return [(pool[j], filler) for j in range(n - 1)] + [(ultimo, A.CRED_B)]

    configs = [("pares01", 1, "primeiro")] + [(f"pares{n:02d}-{p}", n, p)
                                              for n in (2, 5, 10) for p in ("primeiro", "ultimo")]
    condicoes, ambientes, dominios = {}, {}, {}
    for nome, n, p in configs:
        ps = pares(n, p)
        env = A.montar(f"T04-{args.rodada}-{nome}", emissores=[primeiro] + pool[1:],
                       pares_tomador=lambda es, ps=ps: ps)
        valido = ps[0] if p == "primeiro" else ps[-1]
        pos, tam = posicao_no_dominio(env.borrower_domain_id, *valido)
        dominios[nome] = {"pares": tam, "posicao_par_valido": pos,
                          "dominio_bytes": (binario(env.borrower_domain_id) or {}).get("bytes")}
        condicoes[nome] = (env, tom, True)
        ambientes[nome] = env.resumo()
    env_c = A.montar(f"T04-{args.rodada}-creds", emissores=[primeiro] + pool[1:],
                     pares_tomador=lambda es: [(primeiro, A.CRED_B)])
    ambientes["creds"] = env_c.resumo()
    for k, t in tom_c.items():
        condicoes[f"creds{k:02d}"] = (env_c, t, True)

    linhas = executar_amostras(condicoes, args.n, args.aquecimento, args.rodada, "escala",
                               ordem="aleatoria", semente=4)
    gravar_csv(args.csv, linhas)
    gravar_json(args.dir / f"T04-escala-{args.rodada}.json", {
        "rodada": args.rodada, "inicio": inicio, "fim": estado_no(), "n": args.n,
        "aquecimento": args.aquecimento, "dominios": dominios,
        "credenciais_por_tomador": contagem_cred,
        "emissores_ordem_canonica": [c.address for c in pool], "ambientes": ambientes})
    print(json.dumps({"dominios": dominios, "credenciais": contagem_cred}, indent=1))
    resumo(linhas)


# --- agregação ---------------------------------------------------------------------------------

def quantil(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def ic_mediana(xs, b=10000, semente=1):
    rng = random.Random(semente)
    n = len(xs)
    meds = sorted(statistics.median(rng.choices(xs, k=n)) for _ in range(b))
    return [meds[int(0.025 * b)], meds[int(0.975 * b) - 1]]


def ic_diferenca(xs, ys, b=10000, semente=2):
    """IC 95 % (bootstrap percentil) da diferença de medianas xs − ys."""
    rng = random.Random(semente)
    d = sorted(statistics.median(rng.choices(xs, k=len(xs)))
               - statistics.median(rng.choices(ys, k=len(ys))) for _ in range(b))
    return [d[int(0.025 * b)], d[int(0.975 * b) - 1]]


def estat(xs):
    if not xs:
        return None
    return {"n": len(xs), "mediana": statistics.median(xs), "p95": quantil(xs, 0.95),
            "media": statistics.fmean(xs), "dp": statistics.stdev(xs) if len(xs) > 1 else 0.0,
            "min": min(xs), "max": max(xs), "ic95_mediana": ic_mediana(xs)}


def arred(obj, nd=4):
    if isinstance(obj, float):
        return round(obj, nd)
    if isinstance(obj, list):
        return [arred(x, nd) for x in obj]
    if isinstance(obj, dict):
        return {k: arred(v, nd) for k, v in obj.items()}
    return obj


def ler_csv(caminho):
    with caminho.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def resumo(linhas):
    grupos = {}
    for l in linhas:
        if l["aquecimento"] or l["resultado"] != "tesSUCCESS":
            continue
        grupos.setdefault(l["condicao"], []).append(float(l["submit_ms"]))
    for c, xs in grupos.items():
        print(f"{c:20} n={len(xs):3} mediana={statistics.median(xs):.3f} ms "
              f"p95={quantil(xs, .95):.3f} ms")


def parte_agregar(args):
    linhas = [l for l in ler_csv(args.csv) if l["parte"] in ("loanset", "escala")]
    validas = [l for l in linhas if l["aquecimento"] == "0" and l["resultado"] == "tesSUCCESS"]
    falhas = [l for l in linhas if l["resultado"] != "tesSUCCESS"]
    grupos = {}
    for l in validas:
        grupos.setdefault((l["parte"], l["rodada"], l["condicao"]), []).append(l)
    agregados = []
    for (parte, rodada, cond), ls in sorted(grupos.items()):
        sub = [float(l["submit_ms"]) for l in ls]
        ping = [float(l["ping_ms"]) for l in ls]
        exc = [float(l["submit_ms"]) - float(l["ping_ms"]) for l in ls]
        val = [float(l["submit_validado_s"]) for l in ls if l["submit_validado_s"]]
        agregados.append({"parte": parte, "rodada": rodada, "condicao": cond,
                          "submit_ms": estat(sub), "ping_ms": estat(ping),
                          "submit_menos_ping_ms": estat(exc), "submit_validado_s": estat(val),
                          "blob_bytes": sorted({int(l["blob_bytes"]) for l in ls}),
                          "ledgers": [min(int(l["ledger_index"]) for l in ls),
                                      max(int(l["ledger_index"]) for l in ls)]})

    def serie(parte, rodada, cond, campo="submit_ms"):
        return [float(l[campo]) for l in validas if l["parte"] == parte
                and (rodada is None or l["rodada"] == rodada) and l["condicao"] == cond]

    comparacoes = []
    rodadas_ls = sorted({l["rodada"] for l in validas if l["parte"] == "loanset"})
    for rod in rodadas_ls + [None]:
        a, b = serie("loanset", rod, "com_extensao"), serie("loanset", rod, "sem_extensao")
        if a and b:
            ma, mb = statistics.median(a), statistics.median(b)
            ic = ic_diferenca(a, b)
            comparacoes.append({"parte": "loanset", "rodada": rod or "todas",
                                "a": "com_extensao", "b": "sem_extensao",
                                "mediana_a_ms": ma, "mediana_b_ms": mb, "dif_ms": ma - mb,
                                "dif_pct": 100 * (ma - mb) / mb, "ic95_dif_ms": ic,
                                "ic95_dif_pct": [100 * x / mb for x in ic]})
    rodadas_es = sorted({l["rodada"] for l in validas if l["parte"] == "escala"})
    pares_cmp = [(f"pares{n:02d}-ultimo", f"pares{n:02d}-primeiro") for n in (2, 5, 10)] + \
                [("pares10-ultimo", "pares01"), ("pares10-primeiro", "pares01"),
                 ("creds10", "creds01"), ("creds20", "creds01")]
    for rod in rodadas_es + ([None] if len(rodadas_es) > 1 else []):
        for ca, cb in pares_cmp:
            a, b = serie("escala", rod, ca), serie("escala", rod, cb)
            if a and b:
                ma, mb = statistics.median(a), statistics.median(b)
                ic = ic_diferenca(a, b)
                comparacoes.append({"parte": "escala", "rodada": rod or "todas", "a": ca, "b": cb,
                                    "mediana_a_ms": ma, "mediana_b_ms": mb, "dif_ms": ma - mb,
                                    "dif_pct": 100 * (ma - mb) / mb, "ic95_dif_ms": ic,
                                    "ic95_dif_pct": [100 * x / mb for x in ic]})
    custos = args.dir / "T04-custos.json"
    saida = {
        "gerado_utc": agora(),
        "metodo": {
            "metrica_principal": "latência do RPC submit no cliente (conexão HTTP persistente, "
                                 "TCP_NODELAY); inclui transporte local, verificação das duas "
                                 "assinaturas e aplicação ao ledger aberto",
            "piso": "ping na mesma conexão imediatamente antes de cada submit",
            "submit_validado": "do início do submit até tx validated=true (polling 20 ms); "
                               + ("dominado pelo ledger_accept de 1 s" if L.PROFILE.name == "local"
                                  else f"dominado pelo consenso (perfil {L.PROFILE.name})"),
            "perfil": L.PROFILE.name, "rpc": JSON_RPC_URL,
            "ic": "bootstrap percentil, 10.000 reamostragens, IC 95 % da mediana e da diferença "
                  "de medianas",
            "exclusoes": "amostras de aquecimento e qualquer resultado final != tesSUCCESS",
        },
        "falhas": [{k: l[k] for k in ("rodada", "parte", "condicao", "amostra", "engine_result",
                                      "resultado")} for l in falhas],
        "agregados": agregados,
        "comparacoes": comparacoes,
        "custos": json.loads(custos.read_text(encoding="utf-8")) if custos.exists() else None,
        "ambiente_python": {"python": platform.python_version(), "xrpl_py": version("xrpl-py"),
                            "plataforma": platform.platform(), "cpu_logicos": __import__("os").cpu_count()},
    }
    gravar_json(args.json, arred(saida))
    for c in comparacoes:
        print(f"{c['parte']:8} {c['rodada']:6} {c['a']:18} vs {c['b']:18} "
              f"{c['mediana_a_ms']:.3f} vs {c['mediana_b_ms']:.3f} ms  dif {c['dif_ms']:+.3f} ms "
              f"({c['dif_pct']:+.1f} %) IC95 [{c['ic95_dif_ms'][0]:+.3f}; {c['ic95_dif_ms'][1]:+.3f}]")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("parte", choices=("custos", "loanset", "escala", "agregar"))
    p.add_argument("--rodada", default="r1")
    p.add_argument("--n", type=int, default=None, help="amostras por condição")
    p.add_argument("--aquecimento", type=int, default=2)
    p.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    p.add_argument("--csv", type=Path, default=None)
    p.add_argument("--json", type=Path, default=None)
    args = p.parse_args(argv)
    args.csv = args.csv or args.dir / "T04-desempenho.csv"
    args.json = args.json or args.dir / "T04-desempenho.json"
    if args.n is None:
        args.n = 40 if args.parte == "loanset" else 20
    if args.parte != "agregar":
        networks.ensure_submit_allowed(L.PROFILE, rpc)  # falha logo, antes de criar contas
    {"custos": parte_custos, "loanset": parte_loanset, "escala": parte_escala,
     "agregar": parte_agregar}[args.parte](args)


if __name__ == "__main__":
    main()
