# -*- coding: utf-8 -*-
"""N13: consolidação L × P × T × D a partir das amostras brutas.

Lê só arquivos de evidência (CSV/JSON) já gravados; não fala com nó algum.
Grava C:\\Poli\\TCC\\redes\\evidencias\\N13-consolidacao.json e imprime um resumo.
Estatística: mediana, p95 (interpolação linear) e IC 95 % da mediana por bootstrap
percentil (10 000 reamostragens), as mesmas funções de tests/cenarios/desempenho.py.
"""
import collections
import csv
import json
import os
import random
import statistics
import sys
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
EV = os.path.join(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes"), "evidencias") + os.sep
FIN = os.environ.get("PISTIS_FIN_EVID", r"C:\Poli\TCC\finalizacao\evidencias") + os.sep


# --- estatística (cópia de tests/cenarios/desempenho.py) --------------------------------------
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
    rng = random.Random(semente)
    d = sorted(statistics.median(rng.choices(xs, k=len(xs)))
               - statistics.median(rng.choices(ys, k=len(ys))) for _ in range(b))
    return [d[int(0.025 * b)], d[int(0.975 * b) - 1]]


def est(xs, nd=4):
    xs = [float(x) for x in xs]
    if not xs:
        return None
    r = {"n": len(xs), "mediana": statistics.median(xs), "p95": quantil(xs, 0.95),
         "media": statistics.fmean(xs), "min": min(xs), "max": max(xs),
         "ic95_mediana": ic_mediana(xs)}
    return arred(r, nd)


def dif(xs, ys, nd=4):
    xs = [float(x) for x in xs]
    ys = [float(y) for y in ys]
    return arred({"n_a": len(xs), "n_b": len(ys),
                  "dif_mediana": statistics.median(xs) - statistics.median(ys),
                  "ic95": ic_diferenca(xs, ys)}, nd)


def arred(o, nd=4):
    if isinstance(o, float):
        return round(o, nd)
    if isinstance(o, list):
        return [arred(x, nd) for x in o]
    if isinstance(o, dict):
        return {k: arred(v, nd) for k, v in o.items()}
    return o


def ler(c):
    with open(c, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def carregar(c):
    with open(c, encoding="utf-8") as f:
        return json.load(f)


def dist(xs):
    c = collections.Counter(xs)
    return {(" | ".join(map(str, k)) if isinstance(k, tuple) else k): v for k, v in sorted(c.items(), key=lambda kv: str(kv[0]))}


SAIDA = {"gerado_utc": datetime.now().astimezone().isoformat(timespec="seconds"),
         "convencoes": {
             "submit_validado": "do início do RPC submit até o cliente ter o resultado validado; segundos",
             "submit_ms": "duração do RPC submit no cliente; milissegundos",
             "ledgers_apos_o_aberto": "ledger de inclusão − ledger aberto no momento do submit (0 = entrou no ledger aberto); N11 gravou ledger_index − validado_antes, convertido aqui por −1",
             "ic95": "bootstrap percentil da mediana, 10 000 reamostragens, sementes 1 (mediana) e 2 (diferença)"},
         "fontes": {}}

# ================================================================================================
# T: testnet (N10)
# ================================================================================================
t = ler(EV + "N10-testnet.csv")
SAIDA["fontes"]["T"] = "N10-testnet.csv (453 linhas)"
tj = [r for r in t if r["janela"] in ("j1", "j2", "j3") and r["resultado"] == "tesSUCCESS"
      and r["incluida"] == "True" and r["experimento"] in ("T-DID1", "T-CRED1", "T-DOM1")]
grupos = collections.OrderedDict()
for r in tj:
    tipo, cond = r["tx_type"], r["condicao"]
    if cond in ("DIDSet Tomador", "fim"):
        continue
    if tipo == "PermissionedDomainSet":
        chave = "PermissionedDomainSet %s par(es)" % cond
    elif tipo == "PermissionedDomainDelete":
        chave = "PermissionedDomainDelete (todas)"
    else:
        chave = tipo
    grupos.setdefault(chave, []).append(r)
T = {}
todas_id = []
for k, rs in grupos.items():
    lat = [float(r["submit_validado_ms"]) / 1000 for r in rs]
    todas_id += lat
    T[k] = {"submit_validado_s": est(lat),
            "submit_ms": est([float(r["submit_rpc_ms"]) for r in rs]),
            "ledgers_apos_o_aberto": dist(int(r["ledgers_ate_validar"]) for r in rs),
            "fee_drops": sorted(set(int(r["fee_drops"]) for r in rs)),
            "blob_bytes": sorted(set(int(r["blob_bytes"]) for r in rs)),
            "janelas": dist(r["janela"] for r in rs)}
T["identidade (todas as linhas acima)"] = {"submit_validado_s": est(todas_id)}
fee_total = sum(int(r["fee_drops"]) for r in t if r["incluida"] == "True")
T["_totais"] = {"linhas": len(t), "incluidas": sum(r["incluida"] == "True" for r in t),
                "resultados": dist(r["resultado"] or r["engine_result"] for r in t),
                "fee_total_drops": fee_total,
                "max_owner_count": max(int(r["owner_count_depois"] or 0) for r in t if r["owner_count_depois"])}

# cadência e propagação
cad = {"t1": [], "publico": []}
prop = collections.defaultdict(list)
resol = collections.defaultdict(list)
vc1 = collections.defaultdict(list)
for jn in ("j1", "j2", "j3"):
    d = carregar(EV + "N10-medir-%s.json" % jn)
    for lado in ("t1", "publico"):
        ls = sorted(d["ledgers"][lado], key=lambda x: x[0])
        for a, b in zip(ls, ls[1:]):
            if b[0] == a[0] + 1:
                cad[lado].append(b[3] - a[3])
    for p in d["propagacao_T-PROP"]:
        for c in ("t1_proposta_ms", "publico_proposta_ms", "t1_validada_ms", "publico_validada_ms"):
            if p.get(c) is not None:
                prop[c].append(p[c])
        if p.get("t1_proposta_ms") is not None and p.get("publico_proposta_ms") is not None:
            prop["dif_proposta_ms"].append(p["publico_proposta_ms"] - p["t1_proposta_ms"])
        if p.get("t1_validada_ms") is not None and p.get("publico_validada_ms") is not None:
            prop["dif_validada_ms"].append(p["publico_validada_ms"] - p["t1_validada_ms"])
    for r in d["resolucao_T-DID2"]:
        resol[r["leitor"]].append(r["total_ms"])
    for r in d["fluxo_T-VC1"]:
        for c in ("emissao_offchain_ms", "vp_tomador_ms", "verificacao_loan_broker_ms"):
            vc1[c].append(r[c])
T["_cadencia_s"] = {k: est(v) for k, v in cad.items()}
T["_propagacao_ms"] = {k: est(v, 1) for k, v in prop.items()}
T["_resolucao_did_ms"] = {k: est(v, 1) for k, v in resol.items()}
T["_offchain_ms"] = {k: est(v, 1) for k, v in vc1.items()}
SAIDA["T"] = T

# ================================================================================================
# D: devnet (N11)
# ================================================================================================
d = [r for r in ler(EV + "N11\\N11-tempo.csv") if r["aquecimento"] == "0"]
SAIDA["fontes"]["D"] = "N11\\N11-tempo.csv (192 linhas, aquecimento=0), N11\\N11-transacoes.csv"
D = {}


def dsel(tipo, cond=None):
    return [r for r in d if r["tx_type"] == tipo and (cond is None or r["condicao"] == cond)
            and r["resultado"] == "tesSUCCESS"]


for tipo in ("LoanSet", "LoanPay", "LoanDelete"):
    for cond in (["tomador_com_credencial", "tomador_sem_credencial", None] if tipo == "LoanSet" else [None]):
        rs = dsel(tipo, cond)
        k = tipo + ("" if cond is None else " " + cond) + (" (todas)" if cond is None else "")
        D[k] = {"submit_validado_s": est([r["submit_validado_s"] for r in rs]),
                "submit_ms": est([r["submit_ms"] for r in rs]),
                "ping_ms": est([r["ping_ms"] for r in rs]),
                "ledgers_apos_o_aberto": dist(int(r["ledgers_ate_validar"]) - 1 for r in rs),
                "fee_drops": dist(int(r["fee_drops"]) for r in rs)}
com = dsel("LoanSet", "tomador_com_credencial")
sem = dsel("LoanSet", "tomador_sem_credencial")
D["_dif_LoanSet_com_menos_sem"] = {"submit_validado_s": dif([r["submit_validado_s"] for r in com], [r["submit_validado_s"] for r in sem]),
                                   "submit_ms": dif([r["submit_ms"] for r in com], [r["submit_ms"] for r in sem])}
ledg = sorted(int(r["ledger_index"]) for r in d)
tt = sorted(datetime.fromisoformat(r["t_utc"]) for r in d)
D["_janela"] = {"ledgers": [ledg[0], ledg[-1]], "t_utc": [tt[0].isoformat(), tt[-1].isoformat()]}
ag = carregar(EV + "N11\\N11-tempo-agregado.json")
D["_cadencia_media_s_registrada"] = ag["janelas"]["N11-tempo-r1.json"]
dt = ler(EV + "N11\\N11-transacoes.csv")
D["_totais"] = {"linhas": len(dt),
                "incluidas": sum(r["included"] == "True" for r in dt),
                "fee_total_drops_incluidas": sum(int(r["fee_drops"]) for r in dt if r["included"] == "True" and r["fee_drops"]),
                "linhas_sem_fee": sum(1 for r in dt if r["included"] == "True" and not r["fee_drops"])}
D["_bl_loanset"] = [(r["label"], r["result"]) for r in dt if r["etapa"] == "bl" and r["tx_type"] == "LoanSet"]
D["_dep"] = [(r["label"], r["tx_type"], r["result"] or r["engine_result"]) for r in dt if r["etapa"] == "dep" and r["tx_type"] == "VaultDeposit"]
D["_r01"] = [(r["label"], r["tx_type"], r["result"]) for r in dt if r["etapa"] == "r01" and r["tx_type"] in ("LoanSet", "CredentialDelete")]
D["_def"] = [(r["etapa"], r["label"], r["tx_type"], r["result"] or r["engine_result"]) for r in dt if r["etapa"] in ("def", "def-tardio") and r["tx_type"] == "LoanManage"]
D["_v12_ext_min"] = [(r["etapa"], r["label"], r["tx_type"], r["result"] or r["engine_result"]) for r in dt if r["etapa"] in ("v12", "ext", "minimos")]
SAIDA["D"] = D

# ================================================================================================
# P: rede privada (N12)
# ================================================================================================
p = [r for r in ler(EV + "N12-desempenho.csv") if r["aquecimento"] == "0" and r["resultado"] == "tesSUCCESS"]
SAIDA["fontes"]["P"] = "N12-desempenho.csv (aquecimento=0, tesSUCCESS), N12\\N12-cadencia-*.json, N12-consenso-*.json"
P = {}


def psel(rod, parte, cond):
    return [r for r in p if r["rodada"] == rod and r["parte"] == parte and r["condicao"] == cond]


def depois_aberto(rs):
    return dist(int(r["ledger_index"]) - int(r["ledger_aberto"]) for r in rs if r["ledger_aberto"])


for rod in ("r1", "r2", "q4"):
    for cond in ("com_extensao", "sem_extensao"):
        rs = psel(rod, "loanset", cond)
        P["LoanSet %s %s" % (rod, cond)] = {"submit_validado_s": est([r["submit_validado_s"] for r in rs]),
                                             "submit_ms": est([r["submit_ms"] for r in rs]),
                                             "ping_ms": est([r["ping_ms"] for r in rs]),
                                             "ledgers_apos_o_aberto": depois_aberto(rs),
                                             "fee_drops": dist(int(r["fee_drops"]) for r in rs)}
pc = psel("r1", "loanset", "com_extensao") + psel("r2", "loanset", "com_extensao")
ps = psel("r1", "loanset", "sem_extensao") + psel("r2", "loanset", "sem_extensao")
P["LoanSet r1+r2 (5/5, todas)"] = {"submit_validado_s": est([r["submit_validado_s"] for r in pc + ps]),
                                   "submit_ms": est([r["submit_ms"] for r in pc + ps]),
                                   "ledgers_apos_o_aberto": depois_aberto(pc + ps)}
P["_dif_com_menos_sem_r1r2"] = {"submit_ms": dif([r["submit_ms"] for r in pc], [r["submit_ms"] for r in ps]),
                                "submit_validado_s": dif([r["submit_validado_s"] for r in pc], [r["submit_validado_s"] for r in ps])}
q4 = psel("q4", "loanset", "com_extensao") + psel("q4", "loanset", "sem_extensao")
P["_dif_q4_menos_5de5"] = {"submit_validado_s": dif([r["submit_validado_s"] for r in q4], [r["submit_validado_s"] for r in pc + ps]),
                           "submit_ms": dif([r["submit_ms"] for r in q4], [r["submit_ms"] for r in pc + ps])}
esc = {}
for cond in ("pares01", "pares10-ultimo", "creds01", "creds20"):
    rs = psel("r1", "escala", cond)
    esc[cond] = {"n": len(rs), "submit_ms": est([r["submit_ms"] for r in rs]),
                 "submit_validado_s": est([r["submit_validado_s"] for r in rs])}
esc["dif pares10-ultimo − pares01 submit_ms"] = dif([r["submit_ms"] for r in psel("r1", "escala", "pares10-ultimo")],
                                                    [r["submit_ms"] for r in psel("r1", "escala", "pares01")])
P["_escala"] = esc
cads = {}
for nome in ("N12-cadencia-bateria.json", "N12-cadencia-casoreal-consenso.json"):
    c = carregar(EV + "N12\\" + nome)
    ms = c["mudancas"]
    ints = [b["t"] - a["t"] for a, b in zip(ms, ms[1:]) if b["seq"] == a["seq"] + 1]
    cads[nome] = {"recalculado": est(ints), "registrado": c.get("intervalo_s"),
                  "converge_s_registrado": c.get("converge_s"), "proposers": c.get("proposers"),
                  "janela": [c["meta"]["inicio_utc"], c["meta"]["fim_utc"]]}
P["_cadencia_s"] = cads
cor = carregar(EV + "N12-consenso-corrida.json")["repeticoes"]
P["_corrida"] = {"n": len(cor),
                 "mesmo_ledger": sum(r["mesmo_ledger"] for r in cor),
                 "ordem": dist(r["ordem_no_ledger"] for r in cor),
                 "final_por_ordem": dist((r["ordem_no_ledger"], r["LoanSet"]["final"]["resultado"]) for r in cor),
                 "preliminar_x_final": dist((r["LoanSet"]["engine_result"], r["LoanSet"]["final"]["resultado"]) for r in cor),
                 "consistentes": sum(r["consistente"] for r in cor),
                 "preliminar_difere": sum(r["preliminar_v1_difere_do_final"] for r in cor),
                 "atrasos": dist(r["atraso_LoanSet_s"] for r in cor)}
dup = carregar(EV + "N12-consenso-duplicada.json")["repeticoes"]
mb = [r for r in dup if r["caso"] == "mesmo_blob"]
msq = [r for r in dup if r["caso"] == "mesma_sequence"]
P["_duplicada"] = {"mesmo_blob": {"n": len(mb), "aplicada_uma_vez": sum(r["aplicada_uma_vez"] for r in mb),
                                  "preliminares": dist(s["engine_result"] for r in mb for s in r["submits"])},
                   "mesma_sequence": {"n": len(msq), "so_uma_aplicada": sum(r["so_uma_aplicada"] for r in msq),
                                      "preliminares": dist(s["engine_result"] for r in msq for s in r["submits"]),
                                      "vencedora": dist(r["vencedora"][0] for r in msq),
                                      "reenvio": dist(r["reenvio_da_perdedora_em_v1"]["engine_result"] for r in msq)}}
SAIDA["P"] = P

# ================================================================================================
# L: nó standalone (T04 da finalização; N04 para DID)
# ================================================================================================
l = [r for r in ler(FIN + "T04-desempenho.csv") if r["aquecimento"] == "0" and r["resultado"] == "tesSUCCESS"]
SAIDA["fontes"]["L"] = "finalizacao\\evidencias\\T04-desempenho.csv (r1–r3, aquecimento=0); redes\\evidencias\\N04\\medir-did-r1.csv"
L = {}
lc = [r for r in l if r["parte"] == "loanset" and r["condicao"] == "com_extensao"]
ls_ = [r for r in l if r["parte"] == "loanset" and r["condicao"] == "sem_extensao"]
L["LoanSet r1–r3 com_extensao"] = {"submit_validado_s": est([r["submit_validado_s"] for r in lc]), "submit_ms": est([r["submit_ms"] for r in lc]), "ping_ms": est([r["ping_ms"] for r in lc])}
L["LoanSet r1–r3 sem_extensao"] = {"submit_validado_s": est([r["submit_validado_s"] for r in ls_]), "submit_ms": est([r["submit_ms"] for r in ls_]), "ping_ms": est([r["ping_ms"] for r in ls_])}
L["LoanSet r1–r3 (todas)"] = {"submit_validado_s": est([r["submit_validado_s"] for r in lc + ls_]), "submit_ms": est([r["submit_ms"] for r in lc + ls_])}
L["_dif_com_menos_sem"] = {"submit_ms": dif([r["submit_ms"] for r in lc], [r["submit_ms"] for r in ls_])}
did = [r for r in ler(EV + "N04\\medir-did-r1.csv") if r["aquecimento"] == "False"]
L["DIDSet (N04, loja ipfs)"] = {"publish_didset_validado_ms": est([r["publish_didset_validado_ms"] for r in did if r["loja"] == "ipfs"], 1),
                                "resolve_total_ms": est([r["resolve_total_ms"] for r in did if r["loja"] == "ipfs"], 1),
                                "deactivate_ms": est([r["deactivate_ms"] for r in did if r["loja"] == "ipfs"], 1)}
L["DIDSet (N04, todas as lojas)"] = {"publish_didset_validado_ms": est([r["publish_didset_validado_ms"] for r in did], 1),
                                     "deactivate_ms": est([r["deactivate_ms"] for r in did], 1),
                                     "lojas": dist(r["loja"] for r in did)}
SAIDA["L"] = L

# ================================================================================================
# Bateria: L (N05 revisor, N09-L) × P (N12 run1, run2)
# ================================================================================================


def codigos(nome):
    dd = carregar(EV + nome)
    out = {}
    for r in dd["registros"]:
        ex = r.get("transacao_examinada") or {}
        ct = (r.get("controle") or {}).get("transacao") or {}
        out[r["id"]] = (r["status"], ex.get("result") or ex.get("engine_result"), ct.get("result") or ct.get("engine_result"))
    return out


bat = {n: codigos(n) for n in ("N05-cenarios-L-revisor.json", "N05-cenarios-L.json", "N09-cenarios-L.json",
                               "N12-cenarios-P-run1.json", "N12-cenarios-P-run2.json")}
rep = carregar(EV + "N12-cenarios-P-run1-X02-repeticao.json")
ref = bat["N05-cenarios-L-revisor.json"]
comp = {}
for n, cs in bat.items():
    iguais = [i for i in ref if cs.get(i) == ref[i]]
    difs = {i: [ref[i], cs.get(i)] for i in ref if cs.get(i) != ref[i]}
    comp[n] = {"cenarios": len(cs), "iguais_a_N05_revisor": len(iguais), "diferencas": difs,
               "status": dist(v[0] for v in cs.values())}
xr = rep["registros"][0] if "registros" in rep else None
if xr:
    ex = xr.get("transacao_examinada") or {}
    ct = (xr.get("controle") or {}).get("transacao") or {}
    comp["N12-cenarios-P-run1-X02-repeticao.json"] = {"X02": [xr["status"], ex.get("result") or ex.get("engine_result"), ct.get("result") or ct.get("engine_result")]}
SAIDA["bateria"] = {"referencia": "N05-cenarios-L-revisor.json", "comparacao": comp,
                    "codigos_L": {i: list(v) for i, v in ref.items()}}

# ================================================================================================
# Ambientes e custos (lidos dos snapshots citados; T/D conferidos em N10/N11-feature-*.json)
# ================================================================================================
ft = carregar(EV + "N10-feature-testnet.json")["t1"]
fd = carregar(EV + "N11\\N11-feature-devnet.json")
NOMES = ["PistisLending", "LendingProtocol", "LendingProtocolV1_1", "LendingProtocolV1_2", "SingleAssetVault",
         "DID", "Credentials", "PermissionedDomains", "fixCleanup3_4_0", "fixCleanup3_5_0"]


def estado_t(n):
    if n in ft["ativos"]:
        return "ativo"
    if n in ft["inativos"]:
        return "inativo"
    return "ausente"


txt_d = json.dumps(fd, ensure_ascii=False)


def estado_d(n):
    i = txt_d.find('"%s": ' % n)
    if i < 0:
        return "ausente"
    trecho = txt_d[i + len(n) + 4:]
    if trecho.startswith('"'):
        return "ausente"
    trecho = trecho[:trecho.find("}")]
    return "ativo" if '"enabled": true' in trecho else "inativo"


SAIDA["ambientes"] = {
    "L": {"binario": "xrpld 3.4.0-rc1 do fork (7fba894)", "fechamento": "ledger_accept a cada ~1 s (standalone)",
          "amendments": {"PistisLending": "ativo", "LendingProtocol": "ativo (preset)", "LendingProtocolV1_1": "não existe no binário",
                         "LendingProtocolV1_2": "não existe no binário", "SingleAssetVault": "ativo", "DID": "ativo (desde N01)",
                         "Credentials": "ativo", "PermissionedDomains": "ativo", "fixCleanup3_4_0": "inativo", "fixCleanup3_5_0": "não existe"},
          "reserva_base_inc_xrp": [10, 2], "taxa_base_drops": 10, "prefixo_contraparte": "53545800",
          "fonte": "README §1; N06-feature-local-*.json; N05/N09 meta.rede"},
    "P": {"binario": "o mesmo do L, 5 validadores (WSL1, loopback), quórum 4, network_id 77", "fechamento": "consenso",
          "amendments": "iguais ao L (mesmo binário e [features]; o RPC feature mostra enabled:false por serem presets; DIDSet tesSUCCESS na sonda N07; prefixo 53545800 conferido)",
          "reserva_base_inc_xrp": [1, 0.2], "taxa_base_drops": 10, "prefixo_contraparte": "53545800",
          "fonte": "N12-resultados §0; N12-cenarios-P-run2.json meta.rede; N07-rede-privada.md"},
    "T": {"binario": "xrpld 3.5.0-rc1 oficial (T1); servidor público 3.5.0-rc6", "fechamento": "consenso da UNL (network_id 1)",
          "amendments": {n: estado_t(n) for n in NOMES}, "reserva_base_inc_xrp": [1, 0.2], "taxa_base_drops": 10,
          "prefixo_contraparte": "43505400", "fonte": "N10-feature-testnet.json (t1; iguais_t1_publico = %s)" % carregar(EV + "N10-feature-testnet.json")["iguais_t1_publico"]},
    "D": {"binario": "xrpld 3.5.0-rc1 oficial (D1); servidor público 3.5.0-rc6", "fechamento": "consenso da UNL (network_id 2)",
          "amendments": {n: estado_d(n) for n in NOMES}, "reserva_base_inc_xrp": [1, 0.2], "taxa_base_drops": 1,
          "prefixo_contraparte": "43505400", "fonte": "N11\\N11-feature-devnet.json"},
}
SAIDA["custos"] = {
    "taxa_minima_LoanSet_drops": {"L": 20, "P": 20, "D": 2, "T": None,
                                  "regra": "2 × a taxa base (1× dá telINSUF_FEE_P)"},
    "A01_com_extensao": {"L": {"transacoes": 13, "taxas_drops": 170, "ledgers_sequencial": 13, "tempo_s": 13.5},
                         "P": {"transacoes": 13, "taxas_drops": 170, "ledgers_sequencial": 13, "tempo_s": 38.96}},
    "A01_sem_extensao": {"L": {"transacoes": 12, "taxas_drops": 160, "tempo_s": 12.5},
                         "P": {"transacoes": 12, "taxas_drops": 160, "tempo_s": 35.52}},
    "LoanSet_blob_bytes_com_sem": [417, 383],
    "reserva_owner_LoanBroker_com_extensao_xrp": {"L": 14.0, "P": 1.4, "D_nativo": 1.4,
                                                  "nota": "OwnerCount 7 × incremento; D: 2 (domínios) -> 5 (VaultCreate) -> 7 (LoanBrokerSet), sem extensão (N11 §2)"},
    "totais_taxas_drops": {"T": fee_total, "D": D["_totais"]["fee_total_drops_incluidas"]},
}

with open(EV + "N13-consolidacao.json", "w", encoding="utf-8") as f:
    json.dump(SAIDA, f, ensure_ascii=False, indent=1)
print(json.dumps(SAIDA, ensure_ascii=False, indent=1))
