"""N12: agrega N12-desempenho.csv (rede privada) e monta a comparação com L, T e D.

Uso (raiz do xrpl-tcc): .venv/Scripts/python.exe scripts/analise/agrega_n12.py
Lê:  redes\\evidencias\\N12-desempenho.csv (partes loanset/escala; rodadas r1, r2 em 5/5 e q4 em 4/5)
     finalizacao\\evidencias\\T04-desempenho.json (L), redes\\evidencias\\N11\\N11-tempo-agregado.json (D)
Grava: redes\\evidencias\\N12-desempenho.json
Estatística: mediana, p95, IC 95 % da mediana e da diferença de medianas por bootstrap (10 000),
as mesmas funções de tests/cenarios/desempenho.py. Exclui aquecimento e resultado != tesSUCCESS.
"""
import csv
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # raiz do xrpl-tcc
from tests.cenarios.desempenho import arred, estat, ic_diferenca  # noqa: E402

EV = Path(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes")) / "evidencias"
CSV = EV / "N12-desempenho.csv"
OUT = EV / "N12-desempenho.json"
T04 = Path(os.environ.get("PISTIS_FIN_EVID", r"C:\Poli\TCC\finalizacao\evidencias")) / "T04-desempenho.json"
N11 = EV / "N11" / "N11-tempo-agregado.json"


def main():
    linhas = list(csv.DictReader(CSV.open(encoding="utf-8")))
    linhas = [l for l in linhas if l["parte"] in ("loanset", "escala")]
    validas = [l for l in linhas if l["aquecimento"] == "0" and l["resultado"] == "tesSUCCESS"]
    falhas = [{k: l[k] for k in ("rodada", "parte", "condicao", "amostra", "engine_result",
                                 "resultado", "hash")}
              for l in linhas if l["resultado"] != "tesSUCCESS"]

    def ser(campo, parte, cond, rodadas):
        return [float(l[campo]) for l in validas if l["parte"] == parte and l["condicao"] == cond
                and l["rodada"] in rodadas and l[campo] not in ("", None)]

    def apos_aberto(parte, cond, rodadas):
        return [int(l["ledger_index"]) - int(l["ledger_aberto"]) for l in validas
                if l["parte"] == parte and l["condicao"] == cond and l["rodada"] in rodadas
                and l.get("ledger_aberto")]

    grupos = sorted({(l["parte"], l["rodada"], l["condicao"]) for l in validas})
    agregados = []
    for parte, rod, cond in grupos:
        r = (rod,)
        sub, ping = ser("submit_ms", parte, cond, r), ser("ping_ms", parte, cond, r)
        ls = [l for l in validas if (l["parte"], l["rodada"], l["condicao"]) == (parte, rod, cond)]
        agregados.append({
            "parte": parte, "rodada": rod, "condicao": cond,
            "validadores": "4/5" if rod.startswith("q4") else "5/5",
            "submit_ms": estat(sub), "ping_ms": estat(ping),
            "submit_menos_ping_ms": estat([a - b for a, b in zip(sub, ping)]),
            "submit_validado_s": estat(ser("submit_validado_s", parte, cond, r)),
            "ledgers_apos_o_aberto": estat(apos_aberto(parte, cond, r)),
            "distribuicao_ledgers_apos_o_aberto": {str(k): v for k, v in sorted(
                __import__("collections").Counter(apos_aberto(parte, cond, r)).items())},
            "blob_bytes": sorted({int(l["blob_bytes"]) for l in ls}),
            "ledgers": [min(int(l["ledger_index"]) for l in ls), max(int(l["ledger_index"]) for l in ls)],
            "janela_utc": [min(l["t_utc"] for l in ls), max(l["t_utc"] for l in ls)],
        })

    comparacoes = []

    def comparar(rotulo, parte, ca, ra, cb, rb):
        for campo, nome in (("submit_ms", "submit_ms"), ("submit_validado_s", "submit_validado_s")):
            a, b = ser(campo, parte, ca, ra), ser(campo, parte, cb, rb)
            if not a or not b:
                continue
            ea, eb = estat(a), estat(b)
            ic = ic_diferenca(a, b)
            comparacoes.append({"comparacao": rotulo, "metrica": nome, "a": f"{ca} {'+'.join(ra)}",
                                "b": f"{cb} {'+'.join(rb)}", "n_a": len(a), "n_b": len(b),
                                "mediana_a": ea["mediana"], "mediana_b": eb["mediana"],
                                "dif": ea["mediana"] - eb["mediana"],
                                "dif_pct": 100 * (ea["mediana"] - eb["mediana"]) / eb["mediana"],
                                "ic95_dif": ic})

    rods_ls = sorted({l["rodada"] for l in validas if l["parte"] == "loanset" and not l["rodada"].startswith("q4")})
    for rod in rods_ls:
        comparar(f"loanset {rod}: com x sem extensão", "loanset", "com_extensao", (rod,), "sem_extensao", (rod,))
    if len(rods_ls) > 1:
        comparar("loanset 5/5 (todas): com x sem extensão", "loanset", "com_extensao", tuple(rods_ls),
                 "sem_extensao", tuple(rods_ls))
    q4 = sorted({l["rodada"] for l in validas if l["rodada"].startswith("q4")})
    for cond in ("com_extensao", "sem_extensao"):
        if q4:
            comparar(f"loanset {cond}: 4/5 x 5/5", "loanset", cond, tuple(q4), cond, tuple(rods_ls))
    if q4:
        comparar("loanset 4/5: com x sem extensão", "loanset", "com_extensao", tuple(q4),
                 "sem_extensao", tuple(q4))
    rods_es = sorted({l["rodada"] for l in validas if l["parte"] == "escala"})
    pares = [(f"pares{n:02d}-ultimo", f"pares{n:02d}-primeiro") for n in (2, 5, 10)] + \
            [("pares10-ultimo", "pares01"), ("pares10-primeiro", "pares01"), ("pares05-ultimo", "pares01"),
             ("pares02-ultimo", "pares01"), ("creds10", "creds01"), ("creds20", "creds01")]
    for ca, cb in pares:
        comparar(f"escala: {ca} x {cb}", "escala", ca, tuple(rods_es), cb, tuple(rods_es))

    ref_l = json.loads(T04.read_text(encoding="utf-8")) if T04.exists() else None
    ref_d = json.loads(N11.read_text(encoding="utf-8")) if N11.exists() else None
    ref = {}
    if ref_l:
        ref["L_T04_loanset"] = [a for a in ref_l["agregados"] if a["parte"] == "loanset"]
        ref["L_T04_comparacoes"] = [c for c in ref_l["comparacoes"] if c["rodada"] == "todas"]
    if ref_d:
        ref["D_N11_LoanSet"] = [a for a in ref_d["agregados"] if a["tx_type"] == "LoanSet"]
    saida = {"metodo": {
        "fonte": str(CSV), "perfil": "privada (v1, 127.0.0.1:5301)",
        "submit_ms": "latência do RPC submit em v1 (conexão HTTP persistente, TCP_NODELAY): "
                     "verificação das assinaturas e aplicação ao ledger aberto do v1",
        "submit_validado_s": "do início do submit até tx validated=true em v1 (polling 20 ms)",
        "ledgers_apos_o_aberto": "ledger de inclusão − ledger aberto em v1 logo antes do submit "
                                 "(0 = entrou no ledger aberto; convenção da N10; a N11 usa "
                                 "inclusão − validado, que dá este valor + 1)",
        "exclusoes": "aquecimento (2 por condição) e resultado final != tesSUCCESS",
        "ic": "bootstrap percentil, 10 000 reamostragens"},
        "falhas": falhas, "agregados": agregados, "comparacoes": comparacoes,
        "referencias": ref}
    OUT.write_text(json.dumps(arred(saida), indent=2, ensure_ascii=False), encoding="utf-8")
    for a in agregados:
        sv, sm, la = a["submit_validado_s"], a["submit_ms"], a["ledgers_apos_o_aberto"]
        print(f"{a['parte']:7} {a['rodada']:3} {a['condicao']:17} n={sm['n']:3} submit "
              f"{sm['mediana']:.3f} ms [{sm['ic95_mediana'][0]:.3f};{sm['ic95_mediana'][1]:.3f}] "
              f"p95 {sm['p95']:.3f} | validado {sv['mediana']:.3f} s "
              f"[{sv['ic95_mediana'][0]:.3f};{sv['ic95_mediana'][1]:.3f}] p95 {sv['p95']:.3f} "
              f"| apos_aberto {a['distribuicao_ledgers_apos_o_aberto']}")
    for c in comparacoes:
        print(f"{c['comparacao']:45} {c['metrica']:17} {c['mediana_a']:.4f} x {c['mediana_b']:.4f} "
              f"dif {c['dif']:+.4f} ({c['dif_pct']:+.1f} %) IC [{c['ic95_dif'][0]:+.4f}; {c['ic95_dif'][1]:+.4f}]")
    print("falhas:", falhas)
    print("->", OUT)


if __name__ == "__main__":
    main()
