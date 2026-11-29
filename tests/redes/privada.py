"""N12: experimentos de consenso na rede privada (5 validadores do fork, ``network_id`` 77).

Uso (sempre com ``PISTIS_NETWORK=privada``; o perfil recusa outro nó):

    python -m tests.redes.privada conferir <bateria.json> [--nos 1 3 5] [--out saida.json]
    python -m tests.redes.privada duplicada --rep 10 --out N12-consenso-duplicada.json
    python -m tests.redes.privada corrida --rep 12 --out N12-consenso-corrida.json
    python -m tests.redes.privada cadencia --segundos 600 --out N12-cadencia-<janela>.json

- ``conferir``: para cada transação de um JSON da bateria (ou do caso real), lê ``tx`` e o
  cabeçalho do ledger em vários validadores e compara resultado, ledger, posição no ledger,
  ``meta`` inteiro e ``ledger_hash``; os ``Loan`` criados são lidos no ledger da criação em
  cada validador (existência e objeto idêntico). ``conferir_registro`` é usada pela bateria
  (``run.py --conferir-em``) logo depois de cada cenário, antes de o ``online_delete`` (512)
  apagar o histórico.
- ``duplicada``: (a) o **mesmo** ``LoanSet`` (mesmo blob) submetido em v1 e v4 ao mesmo
  tempo; (b) dois ``LoanSet`` **diferentes** com a mesma ``Sequence`` do Loan Broker (principal
  de 10 e de 11 XRP), um em v1 e outro em v4. Registra o resultado preliminar de cada nó, qual
  entrou no ledger e o destino da outra.
- ``corrida``: C04 em corrida. Com as duas assinaturas do ``LoanSet`` prontas, o
  ``CredentialDelete`` (Emissor) vai para v2 e o ``LoanSet`` para v1 no mesmo instante.
  Registra o ledger e o ``TransactionIndex`` de cada um, a ordem que o consenso escolheu e se o
  resultado final do ``LoanSet`` corresponde ao estado do ledger no ponto em que foi aplicado.
- ``cadencia``: observador passivo (``server_info`` em v1–v5, porta admin, a cada 0,25 s):
  instante de cada novo ledger validado, ``converge_time_s``, ``proposers`` e estado dos nós.

Nenhuma seed ou chave é gravada (contas novas Ed25519 em memória; financiamento pela gênese
da rede isolada).
"""

import argparse
import json
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from xrpl.core.binarycodec import encode

from src.pistis.infrastructure.config import networks
from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.utils.common import PROFILE, configure_codec, text_hex

RPC = {i: f"http://127.0.0.1:{5300 + i}" for i in range(1, 6)}
ADMIN = {i: f"http://127.0.0.1:{5310 + i}" for i in range(1, 6)}
NETWORK_ID = 77
PRINCIPAL = "10000000"  # 10 XRP
RETRY_S = 15  # conferência: espera máxima por um validador atrasado em relação ao v1
_SESS = {}


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def rpc_em(url, method, timeout=10, **params):
    s = _SESS.get(url)
    if s is None:
        s = _SESS[url] = requests.Session()
    r = s.post(url, json={"method": method, "params": [params]}, timeout=timeout)
    r.raise_for_status()
    return r.json()["result"]


def exigir_privada():
    if PROFILE.name != "privada":
        raise SystemExit("este script só roda no perfil privada (PISTIS_NETWORK=privada)")


_CONFERIDOS = set()


def conferir_no_para_submit(i):
    """Antes de submeter a um validador que não é o do perfil: network_id 77 e loopback."""
    exigir_privada()
    if i in _CONFERIDOS:
        return
    info = rpc_em(RPC[i], "server_info")["info"]
    if info.get("network_id") != NETWORK_ID:
        raise SystemExit(f"v{i}: network_id {info.get('network_id')} != {NETWORK_ID}; recusado")
    _CONFERIDOS.add(i)


def submit_em(i, blob):
    conferir_no_para_submit(i)
    t0 = time.perf_counter()
    r = rpc_em(RPC[i], "submit", tx_blob=blob)
    return {"no": f"v{i}", "t_utc": agora(), "submit_ms": round((time.perf_counter() - t0) * 1000, 2),
            "engine_result": r.get("engine_result") or r.get("error"),
            "engine_result_message": r.get("engine_result_message") or r.get("error_message"),
            "hash": (r.get("tx_json") or {}).get("hash"),
            "ledger_aberto": r.get("ledger_current_index")}


def em_paralelo(funcs):
    """Executa as funções ao mesmo tempo (barreira) e devolve os resultados na ordem."""
    barreira = threading.Barrier(len(funcs))
    out = [None] * len(funcs)

    def alvo(k, f):
        barreira.wait()
        out[k] = f()
    ths = [threading.Thread(target=alvo, args=(k, f)) for k, f in enumerate(funcs)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return out


def esperar_tx(hashes, lls, no=1, timeout=120):
    """Lê ``tx`` em ``no`` até cada hash validar ou o ledger validado passar do LLS."""
    fim = time.time() + timeout
    res = {h: None for h in hashes}
    while time.time() < fim:
        for h in hashes:
            if res[h] is not None:
                continue
            r = rpc_em(RPC[no], "tx", transaction=h)
            if r.get("validated"):
                m = r["meta"]
                res[h] = {"status": "validada", "ledger_index": int(r["ledger_index"]),
                          "resultado": m["TransactionResult"],
                          "transaction_index": m.get("TransactionIndex"),
                          "loan_criado": next((n["CreatedNode"]["LedgerIndex"]
                                               for n in m["AffectedNodes"]
                                               if n.get("CreatedNode", {}).get("LedgerEntryType")
                                               == "Loan"), None)}
        if all(v is not None for v in res.values()):
            return res
        val = int(rpc_em(RPC[no], "ledger", ledger_index="validated")["ledger"]["ledger_index"])
        if val > lls:
            for h in hashes:
                if res[h] is None:
                    r = rpc_em(RPC[no], "tx", transaction=h)
                    res[h] = ({"status": "nao_incluida_ate_LLS", "ledger_validado": val,
                               "tx_rpc": r.get("error") or ("validated" if r.get("validated")
                                                            else "pendente")}
                              if not r.get("validated") else None)
            if all(v is not None for v in res.values()):
                return res
        time.sleep(0.1)
    return {h: v or {"status": "timeout"} for h, v in res.items()}


# --- conferência entre validadores --------------------------------------------------------

def _coletar(obj, acc):
    if isinstance(obj, dict):
        if obj.get("hash") and obj.get("tx_type"):
            acc.setdefault(obj["hash"], obj)
        for v in obj.values():
            _coletar(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            _coletar(v, acc)
    return acc


def conferir_registro(obj, nos=(1, 3, 5)):
    """Compara, em cada validador, as transações de ``obj`` (registro de cenário ou JSON)."""
    txs = _coletar(obj, {})
    hashes_ledger = {}
    linhas, divergencias, loans = [], [], []

    def header(no, idx):
        chave = (no, idx)
        if chave not in hashes_ledger:
            r = rpc_em(RPC[no], "ledger", ledger_index=idx)
            hashes_ledger[chave] = (r.get("ledger") or {}).get("ledger_hash") or r.get("error")
        return hashes_ledger[chave]

    for h, rec in txs.items():
        incluida = rec.get("included") is not False and not str(
            rec.get("engine_result") or "").startswith(L.NOT_INCLUDED)
        por_no = {}
        for no in nos:
            try:
                r = rpc_em(RPC[no], "tx", transaction=h)
                # 1ª execução (run1): logo depois do último ledger do cenário, um validador
                # pode ainda não ter o ledger validado; espera até RETRY_S antes de comparar.
                fim = time.time() + RETRY_S
                while incluida and not r.get("validated") and time.time() < fim:
                    time.sleep(0.5)
                    r = rpc_em(RPC[no], "tx", transaction=h)
            except Exception as exc:  # noqa: BLE001
                por_no[no] = {"erro": f"{type(exc).__name__}"}
                continue
            if r.get("validated"):
                idx = int(r["ledger_index"])
                por_no[no] = {"resultado": r["meta"]["TransactionResult"], "ledger_index": idx,
                              "transaction_index": r["meta"].get("TransactionIndex"),
                              "meta": json.dumps(r["meta"], sort_keys=True),
                              "ledger_hash": header(no, idx)}
            else:
                por_no[no] = {"resultado": None, "tx_rpc": r.get("error") or "nao_validada"}
        ref = por_no.get(nos[0], {})
        if incluida:
            iguais = all(
                {k: v for k, v in p.items() if k != "erro"} == {k: v for k, v in ref.items()}
                for p in por_no.values())
        else:  # não incluída: nenhum nó a tem validada (o v1, que a recebeu, pode ainda tê-la
            # em cache como não validada; os outros respondem txnNotFound)
            iguais = all(p.get("resultado") is None and "erro" not in p for p in por_no.values())
        linha = {"hash": h, "tx_type": rec.get("tx_type"), "label": rec.get("label"),
                 "esperado_incluida": incluida,
                 "resultado_registro": rec.get("result"),
                 "por_no": {f"v{no}": {k: v for k, v in p.items() if k != "meta"}
                            for no, p in por_no.items()},
                 "meta_e_ledger_iguais": iguais}
        if incluida:
            linha["confere_com_registro"] = (ref.get("resultado") == rec.get("result")
                                             and ref.get("ledger_index") == rec.get("ledger_index"))
        else:
            linha["confere_com_registro"] = all(p.get("resultado") is None
                                                for p in por_no.values())
        if not iguais or not linha["confere_com_registro"]:
            divergencias.append(h)
        linhas.append(linha)
        if rec.get("tx_type") == "LoanSet" and ref.get("resultado"):
            meta = json.loads(ref["meta"])
            loan_id = next((n["CreatedNode"]["LedgerIndex"] for n in meta["AffectedNodes"]
                            if n.get("CreatedNode", {}).get("LedgerEntryType") == "Loan"), None)
            item = {"hash": h, "label": rec.get("label"), "resultado": ref["resultado"],
                    "ledger_index": ref["ledger_index"], "loan_id": loan_id, "por_no": {}}
            objs = set()
            for no in nos:
                if loan_id:
                    e = rpc_em(RPC[no], "ledger_entry", index=loan_id,
                               ledger_index=ref["ledger_index"])
                    node = e.get("node")
                    item["por_no"][f"v{no}"] = {"existe": node is not None,
                                                "erro": e.get("error"),
                                                "CredentialIssuer": (node or {}).get("CredentialIssuer"),
                                                "CredentialType": (node or {}).get("CredentialType")}
                    objs.add(json.dumps(node, sort_keys=True))
                else:
                    m = json.loads(por_no[no]["meta"]) if por_no[no].get("meta") else {}
                    item["por_no"][f"v{no}"] = {"existe": False, "loan_no_meta": any(
                        n.get("CreatedNode", {}).get("LedgerEntryType") == "Loan"
                        for n in m.get("AffectedNodes", []))}
            item["objeto_igual_nos_nos"] = len(objs) <= 1
            loans.append(item)
    return {"nos": [f"v{n}" for n in nos], "transacoes": len(linhas),
            "incluidas": sum(1 for x in linhas if x["esperado_incluida"]),
            "iguais_em_todos": sum(1 for x in linhas if x["meta_e_ledger_iguais"]
                                   and x["confere_com_registro"]),
            "divergencias": divergencias, "loanset": loans, "linhas": linhas,
            "conferido_utc": agora()}


def resumo_conferencia(c):
    ls = c["loanset"]
    return (f"conferência {','.join(c['nos'])}: {c['iguais_em_todos']}/{c['transacoes']} iguais; "
            f"LoanSet {len(ls)} ({sum(1 for x in ls if x['loan_id'])} com Loan); "
            f"divergências {len(c['divergencias'])}")


def cmd_conferir(args):
    exigir_privada()
    dados = json.loads(Path(args.arquivo).read_text(encoding="utf-8"))
    regs = dados.get("registros") or [dados]
    out = {"arquivo": str(args.arquivo), "nos": args.nos, "por_registro": []}
    for reg in regs:
        c = conferir_registro(reg, tuple(args.nos))
        c.pop("linhas") if not args.completo else None
        out["por_registro"].append({"id": reg.get("id"), **c})
        print(reg.get("id"), resumo_conferencia(c), flush=True)
    gravar(args.out, out)


# --- consenso: duplicada / mesma Sequence --------------------------------------------------

def montar_ambiente(nome):
    env = A.montar(nome, extras=("tomador",))
    t = env.extras["tomador"]
    A.credenciar(env.emissor, t, A.CRED_B, env.setup)
    return env, t


def loanset_blob(env, t, seq, principal=PRINCIPAL):
    tx = A.loanset_tx(env, t)
    tx["PrincipalRequested"] = principal
    signed = L.countersign(L.sign(tx, env.broker.wallet, seq), t.wallet)
    configure_codec()
    return signed, encode(signed)


def cmd_duplicada(args):
    exigir_privada()
    networks.ensure_submit_allowed(PROFILE, L.rpc)
    for i in (1, 4):
        conferir_no_para_submit(i)
    env, t = montar_ambiente("N12-duplicada")
    reps = []
    for k in range(args.rep):
        # (a) mesmo blob em v1 e v4
        seq = L.next_sequence(env.broker.address)
        signed, blob = loanset_blob(env, t, seq)
        ordem = (1, 4) if k % 2 == 0 else (4, 1)
        subs = em_paralelo([lambda i=i: submit_em(i, blob) for i in ordem])
        h = subs[0]["hash"]
        fim = esperar_tx([h], int(signed["LastLedgerSequence"]))
        seq_depois = L.next_sequence(env.broker.address)
        reps.append({"caso": "mesmo_blob", "rep": k + 1, "ordem_threads": [f"v{i}" for i in ordem],
                     "Sequence": seq, "hash": h, "hashes_iguais": len({s["hash"] for s in subs}) == 1,
                     "submits": subs, "final": fim[h],
                     "sequence_avancou": seq_depois - seq,
                     "aplicada_uma_vez": fim[h].get("status") == "validada" and seq_depois - seq == 1})
        print("mesmo_blob", k + 1, [s["engine_result"] for s in subs], fim[h].get("resultado"),
              fim[h].get("ledger_index"), flush=True)
        # (b) dois LoanSet diferentes com a mesma Sequence
        seq = L.next_sequence(env.broker.address)
        s1, b1 = loanset_blob(env, t, seq, "10000000")
        s4, b4 = loanset_blob(env, t, seq, "11000000")
        par = [(1, b1, s1), (4, b4, s4)] if k % 2 == 0 else [(4, b4, s4), (1, b1, s1)]
        subs = em_paralelo([lambda i=i, b=b: submit_em(i, b) for i, b, _ in par])
        hs = [s["hash"] for s in subs]
        lls = max(int(s1["LastLedgerSequence"]), int(s4["LastLedgerSequence"]))
        fim = esperar_tx(hs, lls, timeout=args.timeout)
        seq_depois = L.next_sequence(env.broker.address)
        vencedora = [s["no"] for s in subs if fim[s["hash"]].get("status") == "validada"]
        resubm = None
        perdedora = [s for s in subs if fim[s["hash"]].get("status") != "validada"]
        if perdedora:  # a outra, reenviada a v1 depois: tem de dar tefPAST_SEQ
            resubm = submit_em(1, b1 if perdedora[0]["no"] == "v1" else b4)
        reps.append({"caso": "mesma_sequence", "rep": k + 1,
                     "ordem_threads": [f"v{i}" for i, _, _ in par], "Sequence": seq,
                     "principal_por_no": {"v1": "10 XRP", "v4": "11 XRP"},
                     "submits": subs, "final": {s["no"]: fim[s["hash"]] for s in subs},
                     "vencedora": vencedora, "sequence_avancou": seq_depois - seq,
                     "reenvio_da_perdedora_em_v1": resubm,
                     "so_uma_aplicada": len(vencedora) == 1 and seq_depois - seq == 1})
        print("mesma_sequence", k + 1, [(s["no"], s["engine_result"]) for s in subs],
              "vencedora", vencedora, "reenvio", (resubm or {}).get("engine_result"), flush=True)
    out = {"meta": meta_execucao("duplicada"), "ambiente": env.resumo(), "repeticoes": reps,
           "resumo": {
               "mesmo_blob": {"n": sum(1 for r in reps if r["caso"] == "mesmo_blob"),
                              "aplicada_uma_vez": sum(1 for r in reps if r["caso"] == "mesmo_blob"
                                                      and r["aplicada_uma_vez"]),
                              "preliminares": contar([s["engine_result"] for r in reps
                                                      if r["caso"] == "mesmo_blob"
                                                      for s in r["submits"]])},
               "mesma_sequence": {"n": sum(1 for r in reps if r["caso"] == "mesma_sequence"),
                                  "so_uma_aplicada": sum(1 for r in reps
                                                         if r["caso"] == "mesma_sequence"
                                                         and r["so_uma_aplicada"]),
                                  "vencedora_por_no": contar([v for r in reps
                                                              if r["caso"] == "mesma_sequence"
                                                              for v in r["vencedora"]]),
                                  "vencedora_por_ordem_de_thread": contar([
                                      "primeira" if r["vencedora"] and r["vencedora"][0]
                                      == r["ordem_threads"][0] else "segunda"
                                      for r in reps if r["caso"] == "mesma_sequence"
                                      and r["vencedora"]]),
                                  "reenvio_perdedora": contar([
                                      (r["reenvio_da_perdedora_em_v1"] or {}).get("engine_result")
                                      for r in reps if r["caso"] == "mesma_sequence"])}}}
    gravar(args.out, out)
    print(json.dumps(out["resumo"], indent=1, ensure_ascii=False))


def contar(xs):
    out = {}
    for x in xs:
        out[str(x)] = out.get(str(x), 0) + 1
    return out


# --- consenso: corrida CredentialDelete (v2) x LoanSet (v1) --------------------------------

def cmd_corrida(args):
    exigir_privada()
    networks.ensure_submit_allowed(PROFILE, L.rpc)
    for i in (1, 2):
        conferir_no_para_submit(i)
    env = A.montar("N12-corrida", extras=("tomador",))
    t = env.extras["tomador"]
    reps = []
    for k in range(args.rep):
        A.credenciar(env.emissor, t, A.CRED_B, env.setup)
        seq_b = L.next_sequence(env.broker.address)
        s_loan, b_loan = loanset_blob(env, t, seq_b)
        s_del = L.sign({"TransactionType": "CredentialDelete", "Subject": t.address,
                        "Issuer": env.emissor.address,
                        "CredentialType": text_hex(A.CRED_B)}, env.emissor.wallet,
                       L.next_sequence(env.emissor.address))
        configure_codec()
        b_del = encode(s_del)
        atraso = args.atrasos[k % len(args.atrasos)]  # s; >0 = LoanSet depois; <0 = antes

        def f_loan():
            if atraso > 0:
                time.sleep(atraso)
            return submit_em(1, b_loan)

        def f_del():
            if atraso < 0:
                time.sleep(-atraso)
            return submit_em(2, b_del)
        sub_loan, sub_del = em_paralelo([f_loan, f_del])
        lls = max(int(s_loan["LastLedgerSequence"]), int(s_del["LastLedgerSequence"]))
        fim = esperar_tx([sub_loan["hash"], sub_del["hash"]], lls, timeout=args.timeout)
        fl, fd = fim[sub_loan["hash"]], fim[sub_del["hash"]]
        ordem = None
        if fl.get("status") == "validada" and fd.get("status") == "validada":
            if fl["ledger_index"] != fd["ledger_index"]:
                ordem = ("LoanSet_antes" if fl["ledger_index"] < fd["ledger_index"]
                         else "CredentialDelete_antes")
                mesmo_ledger = False
            else:
                mesmo_ledger = True
                ordem = ("LoanSet_antes" if fl["transaction_index"] < fd["transaction_index"]
                         else "CredentialDelete_antes")
            esperado = "tesSUCCESS" if ordem == "LoanSet_antes" else "tecNO_PERMISSION"
            consistente = fl["resultado"] == esperado and fd["resultado"] == "tesSUCCESS"
        else:
            mesmo_ledger, esperado, consistente = None, None, False
        loan = A.loan_publico(fl["loan_criado"], fl["ledger_index"]) if fl.get("loan_criado") else None
        if fl.get("loan_criado"):  # quita e apaga para não acumular dívida no LoanBroker
            A.pagar(t, fl["loan_criado"], "LoanPay (limpeza)")
            A.excluir(t, fl["loan_criado"], "LoanDelete (limpeza)")
        reps.append({"rep": k + 1, "atraso_LoanSet_s": atraso,
                     "LoanSet": {**sub_loan, "final": fl, "Sequence": seq_b},
                     "CredentialDelete": {**sub_del, "final": fd},
                     "mesmo_ledger": mesmo_ledger, "ordem_no_ledger": ordem,
                     "resultado_esperado_pelo_estado": esperado,
                     "preliminar_v1_difere_do_final": sub_loan["engine_result"] != fl.get("resultado"),
                     "consistente": consistente,
                     "loan": loan})
        print(k + 1, f"atraso={atraso:+.2f}", "LoanSet", sub_loan["engine_result"], "->",
              fl.get("resultado"), fl.get("ledger_index"), fl.get("transaction_index"),
              "| Delete", sub_del["engine_result"], "->", fd.get("resultado"),
              fd.get("ledger_index"), fd.get("transaction_index"), "|", ordem, consistente,
              flush=True)
    out = {"meta": meta_execucao("corrida"), "ambiente": env.resumo(), "repeticoes": reps,
           "resumo": {"n": len(reps), "consistentes": sum(1 for r in reps if r["consistente"]),
                      "mesmo_ledger": sum(1 for r in reps if r["mesmo_ledger"]),
                      "ordem": contar([r["ordem_no_ledger"] for r in reps]),
                      "ordem_mesmo_ledger": contar([r["ordem_no_ledger"] for r in reps
                                                    if r["mesmo_ledger"]]),
                      "LoanSet_final": contar([r["LoanSet"]["final"].get("resultado")
                                               for r in reps]),
                      "LoanSet_preliminar_v1": contar([r["LoanSet"]["engine_result"]
                                                       for r in reps]),
                      "preliminar_difere_do_final": sum(1 for r in reps
                                                        if r["preliminar_v1_difere_do_final"])}}
    gravar(args.out, out)
    print(json.dumps(out["resumo"], indent=1, ensure_ascii=False))


# --- cadência ------------------------------------------------------------------------------

def info_admin(i):
    try:
        return rpc_em(ADMIN[i], "server_info", timeout=2)["info"]
    except Exception as exc:  # noqa: BLE001 - nó parado
        return {"erro": type(exc).__name__}


def cmd_cadencia(args):
    exigir_privada()
    fim = time.time() + args.segundos
    ultimo, mudancas, estados = None, [], []
    k = 0
    while time.time() < fim:
        t = time.time()
        i1 = info_admin(1)
        vl = (i1.get("validated_ledger") or {})
        seq = vl.get("seq")
        if seq and seq != ultimo:
            lc = i1.get("last_close") or {}
            mudancas.append({"t": round(t, 3), "seq": seq, "converge_s": lc.get("converge_time_s"),
                             "proposers": lc.get("proposers"), "state_v1": i1.get("server_state")})
            ultimo = seq
        if k % 120 == 0:  # a cada ~30 s: estado dos 5
            estados.append({"t_utc": agora(), "nos": {
                f"v{i}": {"state": x.get("server_state"), "seq": (x.get("validated_ledger") or {}).get("seq"),
                          "peers": x.get("peers"), "quorum": x.get("validation_quorum"),
                          "erro": x.get("erro")}
                for i, x in ((i, info_admin(i)) for i in range(1, 6))}})
        k += 1
        time.sleep(max(0.0, 0.25 - (time.time() - t)))
    inter = [(b["t"] - a["t"]) / (b["seq"] - a["seq"]) for a, b in zip(mudancas, mudancas[1:])
             if b["seq"] > a["seq"]]
    saltos = sum(1 for a, b in zip(mudancas, mudancas[1:]) if b["seq"] - a["seq"] > 1)
    out = {"meta": {"inicio_utc": datetime.fromtimestamp(fim - args.segundos, timezone.utc).isoformat(),
                    "fim_utc": agora(), "segundos": args.segundos, "periodo_s": 0.25,
                    "fonte": "server_info (porta admin) de v1; estado dos 5 a cada ~30 s",
                    "rotulo": args.rotulo},
           "intervalo_s": estat(inter), "ledgers": (mudancas[-1]["seq"] - mudancas[0]["seq"]) if mudancas else 0,
           "saltos_de_mais_de_um_ledger_entre_amostras": saltos,
           "converge_s": estat([m["converge_s"] for m in mudancas if m["converge_s"] is not None]),
           "proposers": contar([m["proposers"] for m in mudancas]),
           "mudancas": mudancas, "estados": estados}
    gravar(args.out, out)
    print(json.dumps({k: out[k] for k in ("intervalo_s", "ledgers", "converge_s", "proposers")},
                     ensure_ascii=False))


# --- utilidades ----------------------------------------------------------------------------

def quantil(xs, q):
    xs = sorted(xs)
    pos = (len(xs) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def estat(xs):
    if not xs:
        return None
    return {"n": len(xs), "mediana": round(statistics.median(xs), 4),
            "p95": round(quantil(xs, 0.95), 4), "media": round(statistics.fmean(xs), 4),
            "min": round(min(xs), 4), "max": round(max(xs), 4)}


def meta_execucao(nome):
    i = rpc_em(RPC[1], "server_info")["info"]
    return {"experimento": nome, "t_utc": agora(), "perfil": PROFILE.name,
            "build_version": i.get("build_version"), "network_id": i.get("network_id"),
            "validation_quorum": i.get("validation_quorum"),
            "validated_ledger": (i.get("validated_ledger") or {}).get("seq"),
            "rede": networks.detect(L.rpc, PROFILE).public(),
            "nota": "contas novas Ed25519 só em memória; nenhuma seed gravada"}


def gravar(caminho, dados):
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(dados, indent=2, ensure_ascii=False, default=str),
                       encoding="utf-8")
    print("->", caminho)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("conferir")
    c.add_argument("arquivo", type=Path)
    c.add_argument("--nos", type=int, nargs="+", default=[1, 3, 5])
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--completo", action="store_true")
    d = sub.add_parser("duplicada")
    d.add_argument("--rep", type=int, default=10)
    d.add_argument("--timeout", type=float, default=120)
    d.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("corrida")
    r.add_argument("--rep", type=int, default=12)
    r.add_argument("--atrasos", type=float, nargs="+", default=[0.0])
    r.add_argument("--timeout", type=float, default=120)
    r.add_argument("--out", type=Path, required=True)
    k = sub.add_parser("cadencia")
    k.add_argument("--segundos", type=float, default=600)
    k.add_argument("--rotulo", default="")
    k.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)
    {"conferir": cmd_conferir, "duplicada": cmd_duplicada, "corrida": cmd_corrida,
     "cadencia": cmd_cadencia}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
