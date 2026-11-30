"""N07: teste de fumaça na rede privada (cópia adaptada de finalizacao/scripts/t01_flow.py).

Uso: python smoke_privada.py <saida.json> [url_rpc]   (padrão http://127.0.0.1:5301)

Diferenças em relação ao t01_flow.py (o original não foi alterado):
- PISTIS_JSON_RPC_URL aponta para a rede privada (definido antes de importar tests.utils.common;
  o load_dotenv não sobrescreve variáveis já definidas);
- estado, LoanSet pendente e logs de operação vão para C:\\Poli\\TCC\\redes\\nos\\privada\\smoke\\,
  para não sobrescrever tests/state.json nem tests/pending_loan_set.json do nó local;
- polling até 120 s (ledgers fechados por consenso, não por ledger_accept);
- no LoanSet, sonda os dois prefixos de contraparte: primeiro 53545800 (fixCleanup3_4_0 inativo) e,
  se a assinatura for recusada, 43505400 (ativo). A recusa por assinatura não entra no ledger e não
  consome a Sequence. Os dois resultados ficam no JSON (campo prefix_probe).
"""
import importlib
import json
import os
import sys
import time
from pathlib import Path

URL = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:5301"
WORK = Path(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes")) / "nos" / "privada" / "smoke"
WORK.mkdir(parents=True, exist_ok=True)
os.environ["PISTIS_JSON_RPC_URL"] = URL
os.environ["STATE_TEST_FILE_PATH"] = str(WORK / "state.json")
(WORK / "state.json").unlink(missing_ok=True)

PROJECT = Path(__file__).resolve().parents[2]  # raiz do xrpl-tcc
sys.path.insert(0, str(PROJECT))
os.chdir(PROJECT)

from tests.utils import common  # noqa: E402
from xrpl.core.binarycodec import encode  # noqa: E402

assert common.JSON_RPC_URL == URL, common.JSON_RPC_URL
common.TEST_LOG_ROOT = WORK / "logs"
PENDING = WORK / "pending_loan_set.json"

RECORDS = []
CURRENT = {}
PREFIX_PROBE = []


def wait_validated(tx_hash, t0, rec):
    deadline = time.time() + 120
    while time.time() < deadline:
        r = common.rpc("tx", transaction=tx_hash)
        if r.get("validated"):
            rec.update(hash=tx_hash, ledger_index=r["ledger_index"],
                       result=r["meta"]["TransactionResult"],
                       submit_to_validated_s=round(time.perf_counter() - t0, 3))
            RECORDS.append(rec)
            print(json.dumps({"hash": tx_hash, "result": rec["result"], "s": rec["submit_to_validated_s"]}))
            if rec["result"] != "tesSUCCESS":
                raise RuntimeError(rec["result"])
            return r
        time.sleep(0.05)
    raise TimeoutError(tx_hash)


def timed_submit(transaction):
    common.capture_transaction(transaction)
    common.register_pistis_fields()
    blob = encode(transaction)
    t0 = time.perf_counter()
    result = common.rpc("submit", tx_blob=blob)
    t_submit = time.perf_counter() - t0
    rec = {"step": CURRENT["step"], "tx_type": transaction["TransactionType"],
           "engine_result": result["engine_result"], "blob_bytes": len(blob) // 2,
           "fee": transaction.get("Fee"), "submit_rpc_s": round(t_submit, 4)}
    if result["engine_result"] not in ("tesSUCCESS", "terQUEUED"):
        rec["error"] = result["engine_result_message"]
        RECORDS.append(rec)
        raise RuntimeError(result["engine_result_message"])
    return wait_validated(result["tx_json"]["hash"], t0, rec)


common.submit_signed = timed_submit


def loan_set_with_probe():
    """Substitui tests.tomador.sign_submit_loan.main: sonda os prefixos e submete com o aceito."""
    transaction = json.loads(PENDING.read_text(encoding="utf-8"))
    tomador = common.wallet("tomador")
    for prefix in ("53545800", "43505400"):
        signed = common.sign_counterparty(transaction, tomador, prefix)
        common.capture_transaction(signed)
        common.register_pistis_fields()
        blob = encode(signed)
        t0 = time.perf_counter()
        res = common.rpc("submit", tx_blob=blob)
        t_submit = time.perf_counter() - t0
        PREFIX_PROBE.append({"prefix": prefix, "engine_result": res.get("engine_result"),
                             "engine_result_message": res.get("engine_result_message"),
                             "error": res.get("error"), "error_message": res.get("error_message")})
        print("prefixo", prefix, "->", res.get("engine_result") or res.get("error"))
        if res.get("engine_result") in ("tesSUCCESS", "terQUEUED"):
            rec = {"step": CURRENT["step"], "tx_type": "LoanSet", "engine_result": res["engine_result"],
                   "blob_bytes": len(blob) // 2, "fee": signed.get("Fee"), "submit_rpc_s": round(t_submit, 4),
                   "counterparty_prefix": prefix}
            result = wait_validated(res["tx_json"]["hash"], t0, rec)
            common.save_state(loan_id=common.created_id(result, "Loan"), counterparty_prefix=prefix)
            return
        if (res.get("engine_result") or "").startswith("tec"):
            # Revisor N07: tec* entra no ledger e consome a Sequence; o 2o prefixo daria tefPAST_SEQ.
            # Não é recusa de assinatura, então não tenta o outro prefixo.
            raise RuntimeError(f"LoanSet {res['engine_result']} com prefixo {prefix} (Sequence consumida): {PREFIX_PROBE}")
    raise RuntimeError(f"nenhum prefixo aceito: {PREFIX_PROBE}")


STEPS = [
    ("tests.loan_broker.fund_account", {}),
    ("tests.emissor_de_credenciais.fund_account", {}),
    ("tests.depositante.fund_account", {}),
    ("tests.tomador.fund_account", {}),
    ("tests.loan_broker.create_depositor_domain", {}),
    ("tests.loan_broker.create_borrower_domain", {}),
    ("tests.loan_broker.create_private_vault", {}),
    ("tests.loan_broker.set_loan_broker", {}),
    ("tests.loan_broker.deposit_cover", {}),
    ("tests.emissor_de_credenciais.issue_credential", {"ROLE": "depositante"}),
    ("tests.depositante.accept_credential", {}),
    ("tests.emissor_de_credenciais.issue_credential", {"ROLE": "tomador"}),
    ("tests.tomador.accept_credential", {}),
    ("tests.depositante.deposit", {}),
    ("tests.loan_broker.prepare_loan", {}),
    ("tests.tomador.sign_submit_loan", {}),
    ("tests.tomador.consult_loan", {}),
    ("tests.tomador.pay_loan", {}),
    ("tests.tomador.consult_loan", {}),
    ("tests.tomador.delete_loan", {}),
]

SNAP = {"rpc_url": URL}
for name, overrides in STEPS:
    mod = importlib.import_module(name)
    if hasattr(mod, "PENDING_LOAN_FILE"):
        mod.PENDING_LOAN_FILE = PENDING
    for k, v in overrides.items():
        setattr(mod, k, v)
    CURRENT["step"] = name.replace("tests.", "") + (f" (ROLE={overrides['ROLE']})" if overrides else "")
    print(f"\n### {CURRENT['step']}")
    t0 = time.perf_counter()
    if name.endswith("sign_submit_loan"):
        loan_set_with_probe()
    else:
        mod.main()
    wall = time.perf_counter() - t0
    if RECORDS and RECORDS[-1]["step"] == CURRENT["step"]:
        RECORDS[-1]["step_wall_s"] = round(wall, 3)
    else:
        RECORDS.append({"step": CURRENT["step"], "tx_type": "(consulta/preparo local)", "step_wall_s": round(wall, 3)})
    state = common.load_state()
    if name.endswith("create_private_vault"):
        SNAP["vault_after_create"] = common.rpc("ledger_entry", index=state["vault_id"])
    if name.endswith("sign_submit_loan"):
        SNAP["loan_after_create"] = common.rpc("ledger_entry", index=state["loan_id"])
        SNAP["vault_after_loan"] = common.rpc("ledger_entry", index=state["vault_id"])
    if name.endswith("delete_loan"):
        SNAP["loan_after_delete"] = common.rpc("ledger_entry", index=state["loan_id"])
        SNAP["vault_final"] = common.rpc("ledger_entry", index=state["vault_id"])

SNAP["state"] = common.load_state()
SNAP["prefix_probe"] = PREFIX_PROBE
SNAP["server_state"] = common.rpc("server_state")["state"]["validated_ledger"]
txs = [r for r in RECORDS if "hash" in r]
ok = sum(r.get("result") == "tesSUCCESS" for r in txs)
SNAP["summary"] = {"transactions": len(txs), "tesSUCCESS": ok}
out = Path(sys.argv[1])
out.write_text(json.dumps({"records": RECORDS, "snapshots": SNAP}, indent=2), encoding="utf-8")
print(f"\n{ok}/{len(txs)} tesSUCCESS -> {out}")
