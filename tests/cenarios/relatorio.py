"""Gera a tabela Markdown e as linhas LaTeX do quadro de resultados a partir do JSON.

Uso: python -m tests.cenarios.relatorio arquivo.json [--latex]
"""

import json
import sys
from pathlib import Path

ORDEM = ["A01", "A02", "A03", "A04", "A05", "A06", "A07", "C01", "C02", "C03", "C04", "C05",
         "C06", "C07", "C08a", "C08b", "C09", "C10", "BL-C01", "BL-C02", "BL-C03", "BL-C04",
         "BL-C05", "BL-C06", "BL-C07", "X01", "X02", "P01", "P02", "P03"]


def _tx(reg):
    tx = reg.get("transacao_examinada") or {}
    return tx.get("hash"), tx.get("ledger_index"), tx.get("result") or tx.get("engine_result")


def _ctrl(reg):
    c = reg.get("controle")
    if not c:
        return "—"
    if "transacao" in c:
        t = c["transacao"]
        return f"{c['obtido']} `{(t.get('hash') or '')[:8]}` L{t.get('ledger_index')}"
    return f"{c['obtido']} " + "; ".join(
        f"`{(i.get('hash') or '')[:8]}` L{i.get('ledger_index')}" for i in c.get("itens", []))


def markdown(regs):
    linhas = ["| ID | Esperado | Obtido | Código | Hash | Ledger | Controle pareado | Status |",
              "|---|---|---|---|---|---|---|---|"]
    for reg in regs:
        h, lidx, codigo = _tx(reg)
        linhas.append(f"| {reg['id']} | {reg['esperado']} | {reg['obtido']} | {codigo or '—'} | "
                      f"`{(h or '—')[:8]}` | {lidx or '—'} | {_ctrl(reg)} | {reg['status']} |")
    return "\n".join(linhas)


def tex_code(value):
    return "\\texttt{" + str(value).replace("_", "\\_") + "}"


def latex(regs):
    out = []
    for reg in regs:
        h, lidx, codigo = _tx(reg)
        ctrl = reg.get("controle") or {}
        if "transacao" in ctrl:
            t = ctrl["transacao"]
            c = f"{tex_code(t.get('result'))}, \\texttt{{{(t.get('hash') or '')[:8]}}}, {t.get('ledger_index')}"
        elif ctrl.get("itens"):
            c = "; ".join(f"{tex_code(i['obtido'])}, \\texttt{{{(i['hash'] or '')[:8]}}}, {i['ledger_index']}"
                          for i in ctrl["itens"])
        else:
            c = "---"
        ev = f"\\texttt{{{h[:8]}}}, {lidx}" if h else "---"
        out.append(f"      {reg['id']} & {tex_code(codigo) if codigo else '---'} & {ev} & {c} \\\\\n      \\hline")
    return "\n".join(out)


def main(path, fmt):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    regs = sorted(data["registros"], key=lambda r: ORDEM.index(r["id"]) if r["id"] in ORDEM else 99)
    print(latex(regs) if fmt == "latex" else markdown(regs))


if __name__ == "__main__":
    main(sys.argv[1], "latex" if "--latex" in sys.argv else "md")
