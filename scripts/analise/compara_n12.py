"""N12: compara as baterias P (rede privada) com a referência L (revisão da N05 e N09-L).

Uso: python compara_n12.py <run1.json> [<run2.json> ...] --out N12-comparacao.json
Mesmo critério do compara_n09.py (status, código da transação examinada, controle pareado e
sequência de transações sem DIDSet/DIDDelete), mais o resumo da conferência entre validadores
(``conferencia_nos``, gravada pela bateria com ``--conferir-em 1 3 5``).
"""
import argparse
import json
import os
from collections import Counter
from pathlib import Path

EV = Path(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes")) / "evidencias"
REFS = {"N05": EV / "N05-cenarios-L-revisor.json", "N09-L": EV / "N09-cenarios-L.json"}


def load(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {r["id"]: r for r in data["registros"]}, data.get("meta", {})


def chave(r):
    te = r.get("transacao_examinada") or {}
    ct = r.get("controle") or {}
    return {"status": r.get("status"),
            "examinada": te.get("result") if isinstance(te, dict) else None,
            "controle": (ct.get("esperado"), ct.get("obtido"), ct.get("conforme"))
            if isinstance(ct, dict) else None}


def seq(r):
    return [(t.get("tx_type"), t.get("result")) for t in r.get("transacoes") or []
            if t and t.get("tx_type") not in ("DIDSet", "DIDDelete")]


def examinado(r):
    te = r.get("transacao_examinada") or {}
    if not isinstance(te, dict) or not te:
        return str(r.get("obtido"))[:60]
    return te.get("result") or f"{te.get('engine_result')} (não incluída)"


def conf(r):
    c = r.get("conferencia_nos") or {}
    if "erro" in c or not c:
        return {"ok": False, "texto": c.get("erro", "sem conferência")}
    te = (r.get("transacao_examinada") or {}).get("hash")
    linha = next((x for x in c["linhas"] if x["hash"] == te), None) if te else None
    loan = next((x for x in c["loanset"] if x["hash"] == te), None) if te else None
    ex = None
    if linha:
        ex = {n: (p.get("resultado") or p.get("tx_rpc")) for n, p in linha["por_no"].items()}
    return {"ok": not c["divergencias"], "iguais": c["iguais_em_todos"], "total": c["transacoes"],
            "loansets": len(c["loanset"]),
            "loans_em_todos": sum(1 for x in c["loanset"] if x["loan_id"] and all(
                p.get("existe") for p in x["por_no"].values())),
            "loans_criados": sum(1 for x in c["loanset"] if x["loan_id"]),
            "objetos_iguais": all(x["objeto_igual_nos_nos"] for x in c["loanset"]),
            "examinada_por_no": ex,
            "loan_examinada": None if not loan else {n: p.get("existe") for n, p in loan["por_no"].items()},
            "divergencias": c["divergencias"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    refs = {k: load(v)[0] for k, v in REFS.items()}
    out = {"referencias": {k: str(v) for k, v in REFS.items()}, "runs": [], "tabela": []}
    runs = []
    for path in a.runs:
        novo, meta = load(path)
        problemas = {k: [] for k in refs}
        for cid in novo:
            for k, ref in refs.items():
                if cid not in ref:
                    problemas[k].append(f"{cid}: ausente em {k}")
                elif chave(ref[cid]) != chave(novo[cid]):
                    problemas[k].append(f"{cid}: {k} {chave(ref[cid])} x P {chave(novo[cid])}")
                elif seq(ref[cid]) != seq(novo[cid]):
                    problemas[k].append(f"{cid}: sequência de transações difere de {k}")
        confs = {cid: conf(r) for cid, r in novo.items()}
        off = meta.get("offchain") or {}
        resumo = {"arquivo": str(path), "cenarios": len(novo),
                  "status": dict(Counter(r["status"] for r in novo.values())),
                  "iguais": {k: len(novo) - len(v) for k, v in problemas.items()},
                  "problemas": problemas,
                  "conferencia_ok": sum(1 for c in confs.values() if c["ok"]),
                  "conferencia_tx": [sum(c.get("iguais", 0) for c in confs.values()),
                                     sum(c.get("total", 0) for c in confs.values())],
                  "loans_criados": sum(c.get("loans_criados", 0) for c in confs.values()),
                  "loans_em_v1_v3_v5": sum(c.get("loans_em_todos", 0) for c in confs.values()),
                  "loansets_conferidos": sum(c.get("loansets", 0) for c in confs.values()),
                  "duracao_s": meta.get("duracao_s"), "totais": meta.get("totais"),
                  "ledgers": [meta.get("ledger_validado_inicio", {}).get("ledger_index"),
                              meta.get("ledger_validado_fim", {}).get("ledger_index")],
                  "inicio_utc": meta.get("inicio_utc"), "fim_utc": meta.get("fim_utc"),
                  "espera": meta.get("espera"),
                  "prefixo": (meta.get("rede") or {}).get("counterparty_prefix"),
                  "rede_did": off.get("rede_did"),
                  "limpeza": {k: off.get(k) for k in ("PISTIS_STORE", "kubo_online", "dids_restantes",
                                                      "pins_desfeitos", "erros_limpeza",
                                                      "pins_iguais_antes_e_depois")},
                  "dids_apagados": len(off.get("dids_apagados") or [])}
        out["runs"].append(resumo)
        runs.append((novo, confs))
        print(json.dumps({k: resumo[k] for k in ("arquivo", "status", "iguais", "conferencia_ok",
                                                  "conferencia_tx", "loans_criados",
                                                  "loans_em_v1_v3_v5", "duracao_s")},
                         ensure_ascii=False))
        for k, v in problemas.items():
            if v:
                print("  problemas", k, v)
    ref = refs["N05"]
    for cid in ref:
        linha = {"id": cid, "L_N05": examinado(ref[cid]), "L_status": ref[cid]["status"],
                 "controle_L": (ref[cid].get("controle") or {}).get("obtido")
                 if isinstance(ref[cid].get("controle"), dict) else None}
        for k, (novo, confs) in enumerate(runs, 1):
            r = novo.get(cid)
            if r is None:
                continue
            c = confs[cid]
            linha[f"P{k}"] = examinado(r)
            linha[f"P{k}_status"] = r["status"]
            linha[f"P{k}_controle"] = (r.get("controle") or {}).get("obtido") \
                if isinstance(r.get("controle"), dict) else None
            linha[f"P{k}_ledger"] = (r.get("transacao_examinada") or {}).get("ledger_index") \
                if isinstance(r.get("transacao_examinada"), dict) else None
            linha[f"P{k}_conf"] = (f"{c.get('iguais')}/{c.get('total')}" if c["ok"] or "total" in c
                                   else c.get("texto"))
            linha[f"P{k}_exam_nos"] = c.get("examinada_por_no")
            linha[f"P{k}_loan_nos"] = c.get("loan_examinada")
        out["tabela"].append(linha)
    Path(a.out).write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str),
                           encoding="utf-8")
    print("->", a.out)


if __name__ == "__main__":
    main()
