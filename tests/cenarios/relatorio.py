"""Tabela Markdown e quadros LaTeX dos resultados da bateria, a partir do JSON.

Uso: python -m tests.cenarios.relatorio arquivo.json [--latex]

``--latex`` gera os dois quadros do Cap. 5 (``Cap5-Instanciacao-PoC.tex``), prontos
para colar: ``qua:resultados`` (autorização e confidencialidade/identidade: A01–A07,
P01–P06) e ``qua:resultados-rejeicao`` (C01–C10, com controle pareado e linha de base
BL-C01–BL-C07).
"""

import json
import sys
from pathlib import Path

ORDEM = ["A01", "A02", "A03", "A04", "A05", "A06", "A07", "C01", "C02", "C03", "C04", "C05",
         "C06", "C07", "C08a", "C08b", "C09", "C10", "BL-C01", "BL-C02", "BL-C03", "BL-C04",
         "BL-C05", "BL-C06", "BL-C07", "X01", "X02", "P01", "P02", "P03", "P04", "P05", "P06"]
QUADRO1 = ["A01", "A02", "A03", "A04", "A05", "A06", "A07",
           "P01", "P02", "P03", "P04", "P05", "P06"]
QUADRO2 = ["C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08a", "C08b", "C09", "C10"]
ESPERADO_Q1 = {
    "A01": "Aceitação do fluxo completo",
    "A02": "Aceitação com credencial do segundo Emissor",
    "A03": "Par do \\texttt{Loan} corresponde a atestação válida",
    "A04": "Política reconstituída a partir do \\texttt{VaultID}",
    "A05": "Pagamento e exclusão após revogação",
    "A06": "Aceitação em dois \\emph{Vaults} de Loan Brokers distintos",
    "A07": "Edição registrada no histórico, \\texttt{Loan} inalterado",
    "P01": "Nenhum valor da avaliação \\emph{on-chain}",
    "P02": "Leitura impedida sem apresentação",
    "P03": "Leitura pelo Loan Broker via VP",
    "P04": "Documento DID adulterado detectado pelo \\texttt{Data}",
    "P05": "VP rejeitada com o DID do Emissor apagado",
    "P06": "VP de outra conta com a mesma VC rejeitada",
}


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


# --- LaTeX ---------------------------------------------------------------------------------

def tex_code(value):
    return "\\texttt{" + str(value).replace("_", "\\_") + "}"


def hl(rec):
    """``\\texttt{HASH8}, ledger`` de um registro de transação."""
    if not rec or not rec.get("hash"):
        return "---"
    return f"\\texttt{{{rec['hash'][:8]}}}, {rec.get('ledger_index')}"


def _label(reg, prefixo):
    return next((r for r in reg.get("transacoes") or []
                 if r and str(r.get("label", "")).startswith(prefixo)), None)


def _obtido_q1(reg):
    rid, st = reg["id"], reg["status"]
    if st in ("divergente", "erro"):
        return f"Divergente ({reg.get('obtido')})".replace("_", "\\_")
    _, _, codigo = _tx(reg)
    base = {
        "A01": "\\texttt{tesSUCCESS} em todas as transações", "A03": "Corresponde",
        "A04": "Reconstituída", "P01": "Nenhum encontrado", "P02": "Impedida",
        "P03": "Lida", "P04": "Rejeitada (\\texttt{DIDIntegrityError})",
        "P05": "VP rejeitada; \\texttt{LoanSet} \\texttt{tesSUCCESS}",
        "P06": "Rejeitada nos dois casos",
    }.get(rid) or (tex_code(codigo) if codigo else str(reg.get("obtido")))
    return base + (" (parcial)" if st == "parcial" else "")


def _evidencia_q1(reg, por_id):
    rid, ev = reg["id"], reg.get("evidencias") or {}
    tx = reg.get("transacao_examinada") or {}
    if rid == "A01":
        verif = ev.get("verificacao_do_Loan_Broker_antes_do_LoanSet") or {}
        return (f"\\texttt{{LoanSet}} {hl(tx)}; \\texttt{{Loan}} com o par registrado, pago e "
                f"excluído ({hl(_label(reg, 'LoanDelete'))}); VP verificada no ledger "
                f"{verif.get('ledger_index')}")
    if rid == "A02":
        return f"{hl(tx)}; \\texttt{{CredentialIssuer}} = segundo Emissor"
    if rid == "A03":
        return (f"\\texttt{{Loan}} e credencial lidos no ledger {tx.get('ledger_index')} "
                "(existente, aceita, não expirada)")
    if rid == "A04":
        extra = "" if reg["status"] != "parcial" else "; documentos no armazenamento simulado"
        return ("pares, classes, par de cada \\texttt{Loan}, histórico, DIDs (XLS-40) e "
                f"metodologias lidos no ledger {tx.get('ledger_index')}{extra}")
    if rid == "A05":
        return (f"\\texttt{{LoanPay}} {hl(tx)}; \\texttt{{LoanDelete}} "
                f"{hl(ev.get('LoanDelete'))}")
    if rid == "A06":
        recs = [r for r in reg.get("transacoes") or [] if r and r.get("tx_type") == "LoanSet"]
        return "; ".join(hl(r) for r in recs) or hl(tx)
    if rid == "A07":
        return f"{hl(tx)}; \\texttt{{Loan}} inalterado"
    if rid == "P01":
        return (f"{ev.get('transacoes_inspecionadas')} transações e "
                f"{ev.get('objetos_inspecionados')} objetos de A01 inspecionados")
    if rid == "P02":
        onde = "no IPFS" if ev.get("armazenamento") == "IpfsStore" else "no armazenamento local"
        return (f"texto cifrado obtido {onde} pelo \\texttt{{URI}} da credencial; "
                "decifração falha")
    if rid == "P03":
        return (f"VP e assinatura do Emissor verificadas com DIDs e credencial do ledger "
                f"{tx.get('ledger_index')}; classe, limite e prazo lidos")
    if rid == "P04":
        ctrl = (reg.get("controle") or {}).get("transacao")
        return (f"\\texttt{{DIDSet}} só do \\texttt{{URI}} {hl(tx)}; restauração {hl(ctrl)}")
    if rid == "P05":
        return (f"\\texttt{{DIDDelete}} {hl(_label(reg, 'DIDDelete'))}; \\texttt{{LoanSet}} "
                f"{hl(tx)} aceito pelo protocolo (achado)")
    if rid == "P06":
        return ("VP própria da outra conta e VP em nome do Tomador rejeitadas; VP do Tomador "
                f"aceita no ledger {tx.get('ledger_index')}")
    return hl(tx)


def _controle_q2(reg):
    ctrl = reg.get("controle") or {}
    if "transacao" in ctrl:
        out = hl(ctrl["transacao"])
        return out + (" (antes da exclusão)" if reg["id"] == "C09" else "")
    if ctrl.get("itens"):
        return "; ".join(hl(i) for i in ctrl["itens"])
    return "---"


def _linha(cells):
    return "      " + " & ".join(cells) + " \\\\\n      \\hline"


def quadro_resultados(por_id):
    linhas = [_linha([rid, ESPERADO_Q1[rid], _obtido_q1(por_id[rid]),
                      _evidencia_q1(por_id[rid], por_id)])
              for rid in QUADRO1 if rid in por_id]
    return "\n".join([
        "\\begin{quadro}[H]", "  \\centering", "  \\begin{SingleSpace}",
        "    \\caption{Resultados dos cenários de autorização e de confidencialidade}",
        "    \\label{qua:resultados}", "    \\footnotesize",
        "    \\begin{tabularx}{\\textwidth}{|l|>{\\raggedright\\arraybackslash}p{3.4cm}|"
        ">{\\raggedright\\arraybackslash}p{2.6cm}|>{\\raggedright\\arraybackslash}X|}",
        "      \\hline", "      \\textbf{ID} & \\textbf{Esperado} & \\textbf{Obtido} &",
        "      \\textbf{Evidência (\\emph{hash}, ledger)} \\\\", "      \\hline",
        *linhas, "    \\end{tabularx}", "    \\fonte{Autoria própria.}", "  \\end{SingleSpace}",
        "\\end{quadro}"])


def quadro_rejeicao(por_id):
    linhas = []
    for rid in QUADRO2:
        reg = por_id.get(rid)
        if not reg:
            continue
        _, _, codigo = _tx(reg)
        bl = por_id.get(f"BL-{rid}")
        linhas.append(_linha([rid, tex_code(reg["esperado"]),
                              tex_code(codigo) if codigo else "---",
                              hl(reg.get("transacao_examinada")), _controle_q2(reg),
                              hl(bl.get("transacao_examinada")) if bl else "não se aplica"]))
    return "\n".join([
        "\\begin{quadro}[H]", "  \\centering", "  \\begin{SingleSpace}",
        "    \\caption{Resultados dos cenários de rejeição, controles pareados e linha de base}",
        "    \\label{qua:resultados-rejeicao}", "    \\scriptsize",
        "    \\begin{tabularx}{\\textwidth}{|l|>{\\raggedright\\arraybackslash}p{3.2cm}|"
        ">{\\raggedright\\arraybackslash}p{3.2cm}|>{\\raggedright\\arraybackslash}X|"
        ">{\\raggedright\\arraybackslash}X|>{\\raggedright\\arraybackslash}X|}",
        "      \\hline", "      \\textbf{ID} & \\textbf{Esperado} & \\textbf{Obtido} &",
        "      \\textbf{Transação examinada} & \\textbf{Controle pareado (\\texttt{tesSUCCESS})} &",
        "      \\textbf{Linha de base (\\texttt{tesSUCCESS})} \\\\", "      \\hline",
        *linhas, "    \\end{tabularx}", "    \\fonte{Autoria própria.}", "  \\end{SingleSpace}",
        "\\end{quadro}"])


def latex(regs):
    por_id = {r["id"]: r for r in regs}
    return quadro_resultados(por_id) + "\n\n" + quadro_rejeicao(por_id)


def main(path, fmt):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    regs = sorted(data["registros"], key=lambda r: ORDEM.index(r["id"]) if r["id"] in ORDEM else 99)
    out = latex(regs) if fmt == "latex" else markdown(regs)
    sys.stdout.reconfigure(encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main(sys.argv[1], "latex" if "--latex" in sys.argv else "md")
