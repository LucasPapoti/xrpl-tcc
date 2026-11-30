# -*- coding: utf-8 -*-
"""N13: compara as fotos financeiras e os códigos do caso real em L (N09) e P (N12)."""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
EV = os.path.join(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes"), "evidencias") + os.sep


def carregar(n):
    with open(EV + n, encoding="utf-8") as f:
        return json.load(f)


def planificar(o, pref=""):
    out = {}
    if isinstance(o, dict):
        for k, v in o.items():
            out.update(planificar(v, pref + "/" + k))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            out.update(planificar(v, pref + "[%d]" % i))
    else:
        out[pref] = o
    return out


IGNORAR = ("hash", "ledger", "id", "_utc", "t_utc", "account", "Account", "address", "index", "close_time",
           "Sequence", "sequence", "PreviousTxn", "Borrower", "Owner", "Issuer", "Destination", "did", "uri",
           "MPTokenIssuanceID", "share", "vault", "Vault", "broker", "Broker", "domain", "Domain", "espera", "_ms", "_s",
           "Date", "date", "segundos", "rpc", "Counterparty", "pseudo", "Pseudo", "explor", "contas", "LoanID", "loan_id",
           "CredentialIssuer", "dono", "consulente", "Credential", "texto", "obtido", "motivo")

for ref_nome in ("N09\\caso-real-L.json", "N05\\caso-real.json"):
    L = carregar(ref_nome)
    P = carregar("N12-caso-real.json")
    print("==", ref_nome, "x N12-caso-real.json; status L", L["meta"]["status"], "P", P["meta"]["status"])
    for rl, rp in zip(L["roteiros"], P["roteiros"]):
        fl, fp = planificar(rl.get("financeiro")), planificar(rp.get("financeiro"))
        chaves = [k for k in fl if not any(s in k for s in IGNORAR)]
        dif = [(k, fl[k], fp.get(k)) for k in chaves if fl[k] != fp.get(k)]
        cl = [(p["passo"], p["obtido"] if isinstance(p["obtido"], str) else str(p["obtido"])) for p in rl["passos"]]
        cp = [(p["passo"], p["obtido"] if isinstance(p["obtido"], str) else str(p["obtido"])) for p in rp["passos"]]
        print("  ", rl["id"], "valores financeiros comparados:", len(chaves), "diferentes:", len(dif),
              "| passos iguais:", sum(a == b for a, b in zip(cl, cp)), "/", len(cl))
        for x in dif[:8]:
            print("     ", x)
        for a, b in zip(cl, cp):
            if a != b:
                print("      passo difere:", a, "|", b)
