"""N07: confirma por execução que DID e PistisLending estão ativos na rede privada.

Uso: python sonda_privada.py <saida.json> [url_rpc]
- DIDSet (conta do Depositante, URI fictícia) -> esperado tesSUCCESS validado;
- VaultCreate com BorrowerDomainID = 0...0 -> esperado temMALFORMED (não temDISABLED): prova PistisLending ativo
  (checkExtraFeatures roda antes do preflight); não entra no ledger;
- LoanSet com VaultID = 0...0 -> esperado temMALFORMED;
- RPC feature (estado do objeto Amendments) e fee/reservas do ledger validado.
Pressupõe as contas já financiadas (rodar depois do smoke_privada.py).
"""
import json
import os
import sys
import time
from pathlib import Path

URL = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:5301"
os.environ["PISTIS_JSON_RPC_URL"] = URL
os.environ["STATE_TEST_FILE_PATH"] = os.path.join(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes"),
                                                  "nos", "privada", "smoke", "state.json")
PROJECT = Path(__file__).resolve().parents[2]  # raiz do xrpl-tcc
sys.path.insert(0, str(PROJECT))
os.chdir(PROJECT)

from tests.utils import common  # noqa: E402
from xrpl.core.binarycodec import encode  # noqa: E402

ZERO = "0" * 64
out = {"rpc_url": URL}


def submit(tx, role):
    signed = common.sign_transaction(tx, common.wallet(role))
    common.register_pistis_fields()
    res = common.rpc("submit", tx_blob=encode(signed))
    return signed, res


# 1) DIDSet
signed, res = submit({"TransactionType": "DIDSet", "URI": common.text_hex("pistis-cas://sha256/n07-sonda"),
                      "Data": common.text_hex("N07")}, "depositante")
rec = {"engine_result": res.get("engine_result"), "hash": res.get("tx_json", {}).get("hash")}
if rec["engine_result"] == "tesSUCCESS":
    for _ in range(240):
        r = common.rpc("tx", transaction=rec["hash"])
        if r.get("validated"):
            rec.update(validated=True, result=r["meta"]["TransactionResult"], ledger_index=r["ledger_index"])
            break
        time.sleep(0.5)
    rec["did_object"] = common.rpc("ledger_entry", did=common.address("depositante")).get("node")
out["DIDSet"] = rec

# 2) VaultCreate com BorrowerDomainID nulo
state = common.load_state()
seq_before = common.rpc("account_info", account=common.address("loan_broker"))["account_data"]["Sequence"]
_, res = submit({"TransactionType": "VaultCreate", "Asset": {"currency": "XRP"}, "Flags": 65536,
                 "DomainID": state.get("depositor_domain_id", ZERO), "BorrowerDomainID": ZERO}, "loan_broker")
out["VaultCreate_BorrowerDomainID_zero"] = {"engine_result": res.get("engine_result"),
                                            "message": res.get("engine_result_message")}

# 3) LoanSet com VaultID nulo
_, res = submit({"TransactionType": "LoanSet", "LoanBrokerID": state.get("loan_broker_id", ZERO), "VaultID": ZERO,
                 "Counterparty": common.address("tomador"), "PrincipalRequested": "1000000",
                 "PaymentTotal": 1, "PaymentInterval": 86400, "GracePeriod": 3600}, "loan_broker")
out["LoanSet_VaultID_zero"] = {"engine_result": res.get("engine_result"), "message": res.get("engine_result_message")}

# 3b) LoanSet válido, mas com a contraparte assinada no prefixo 43505400 (fixCleanup3_4_0 ativo):
# esperado recusa por assinatura (o smoke já mostrou 53545800 aceito). Não entra no ledger.
loan = common.sign_transaction({
    "TransactionType": "LoanSet", "LoanBrokerID": state["loan_broker_id"], "VaultID": state["vault_id"],
    "Counterparty": common.address("tomador"), "PrincipalRequested": "1000000", "PaymentTotal": 1,
    "PaymentInterval": 86400, "GracePeriod": 3600, "InterestRate": 0, "LoanOriginationFee": "0",
    "LoanServiceFee": "0", "ClosePaymentFee": "0"}, common.wallet("loan_broker"))
signed = common.sign_counterparty(loan, common.wallet("tomador"), "43505400")
common.register_pistis_fields()
res = common.rpc("submit", tx_blob=encode(signed))
out["LoanSet_prefix_43505400"] = {"engine_result": res.get("engine_result"),
                                  "message": res.get("engine_result_message"),
                                  "error": res.get("error"), "error_exception": res.get("error_exception")}
time.sleep(12)
seq_after = common.rpc("account_info", account=common.address("loan_broker"), ledger_index="validated")["account_data"]["Sequence"]
out["loan_broker_sequence"] = {"before": seq_before, "after_validated": seq_after}

# 4) feature e taxas
feat = common.rpc("feature")["features"]
names = ["DID", "Credentials", "PermissionedDomains", "SingleAssetVault", "LendingProtocol", "PistisLending",
         "MPTokensV1", "fixCleanup3_4_0"]
out["feature"] = {v.get("name"): {"enabled": v.get("enabled"), "supported": v.get("supported")}
                  for v in feat.values() if v.get("name") in names}
out["feature_enabled_count"] = sum(1 for v in feat.values() if v.get("enabled"))
out["feature_total"] = len(feat)
out["validated_ledger"] = common.rpc("server_state")["state"]["validated_ledger"]
Path(sys.argv[1]).write_text(json.dumps(out, indent=2), encoding="utf-8")
print(json.dumps({k: v for k, v in out.items() if k != "feature"}, indent=2))
print(json.dumps(out["feature"], indent=2))
