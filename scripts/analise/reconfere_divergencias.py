"""N12: reconfere, em v1/v3/v5, só as transações que a conferência em linha apontou como divergentes.

Uso (raiz do xrpl-tcc, PISTIS_NETWORK=privada): python <este arquivo> <bateria.json> [...] --out saida.json
Motivo: na run1 a conferência rodava logo depois do último ledger do cenário, sem espera; o v5
às vezes ainda não tinha esse ledger validado ("nao_validada"). A versão atual de
tests/redes/privada.py espera até 15 s e trata transações não incluídas (v1 tem o registro em
cache, os demais respondem txnNotFound). Esta reconferência aplica a versão atual a esses casos.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # raiz do xrpl-tcc
from tests.redes import privada  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("arquivos", nargs="+")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = []
    for arq in a.arquivos:
        dados = json.loads(Path(arq).read_text(encoding="utf-8"))
        for reg in dados["registros"]:
            c = reg.get("conferencia_nos") or {}
            div = c.get("divergencias") or []
            if not div:
                continue
            recs = privada._coletar(reg, {})
            sub = {"transacoes": [recs[h] for h in div]}
            nova = privada.conferir_registro(sub, (1, 3, 5))
            item = {"arquivo": arq, "id": reg["id"], "divergencias_em_linha": div,
                    "motivo_em_linha": [{"hash": l["hash"], "label": l["label"], "por_no": l["por_no"]}
                                        for l in c["linhas"] if l["hash"] in div],
                    "reconferencia": nova}
            out.append(item)
            print(reg["id"], Path(arq).name, privada.resumo_conferencia(nova))
    Path(a.out).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print("->", a.out)


if __name__ == "__main__":
    main()
