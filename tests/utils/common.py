"""Minimal helpers for manual operations on the local XRPL node."""

import json
import os
from functools import wraps
from pathlib import Path
from time import sleep

import requests
from dotenv import load_dotenv
from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.keypairs import sign as sign_message
from xrpl.wallet import Wallet

from src.xrpl.extensions.codec.pistis import register_pistis_fields
from src.pistis.infrastructure.audit import (
    capture_identifiers, capture_result, capture_transaction, operation_log,
)

PROJECT_DIR = Path(__file__).resolve().parents[2]
TEST_LOG_ROOT = PROJECT_DIR / "tests" / "data"
load_dotenv(PROJECT_DIR / ".env")
JSON_RPC_URL = os.getenv("PISTIS_JSON_RPC_URL", "http://127.0.0.1:5005")
STATE_FILE = Path(os.getenv("STATE_TEST_FILE_PATH") or "tests/data/state.json")
if not STATE_FILE.is_absolute():
    STATE_FILE = PROJECT_DIR / STATE_FILE
PENDING_LOAN_FILE = STATE_FILE.parent / "pending_loan_set.json"
ROLE_SEEDS = {
    "loan_broker": "LOAN_BROKER_SEED",
    "tomador": "TOMADOR_SEED",
    "depositante": "DEPOSITANTE_SEED",
    "emissor_de_credenciais": "EMISSOR_DE_CREDENCIAIS_SEED",
    "verificador": "VERIFICADOR_SEED",
    "genesis": "GENESIS_SEED",
}


def logged_operation(role, operation):
    def decorate(function):
        @wraps(function)
        def run(*args, **kwargs):
            with operation_log(TEST_LOG_ROOT / role / "logfile.jsonl", role, operation, "tests"):
                return function(*args, **kwargs)
        return run
    return decorate


def wallet(role, seed=None):
    # The seed encoding selects the algorithm: role accounts are Ed25519 (sEd...).
    return Wallet.from_seed(seed or os.environ[ROLE_SEEDS[role]])


def address(role):
    return wallet(role).address


def rpc(method, **params):
    result = requests.post(
        JSON_RPC_URL,
        json={"method": method, "params": [params]},
        timeout=30,
    ).json()["result"]
    capture_result(result)
    return result


def load_state():
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def save_state(**values):
    state = load_state()
    state.update(values)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    capture_identifiers(values)
    print(json.dumps(values, indent=2))


def text_hex(value):
    return value.encode("utf-8").hex().upper()


def sign_transaction(transaction, signer):
    register_pistis_fields()
    transaction = {"Account": signer.address, **transaction}
    capture_transaction(transaction)
    transaction.setdefault("Sequence", rpc("account_info", account=signer.address)["account_data"]["Sequence"])
    multiplier = 5 if transaction["TransactionType"] == "LoanSet" else 1
    transaction.setdefault("Fee", str(int(rpc("fee")["drops"]["base_fee"]) * multiplier))
    transaction.setdefault("LastLedgerSequence", rpc("ledger_current")["ledger_current_index"] + 1000)
    transaction["SigningPubKey"] = signer.public_key
    transaction["TxnSignature"] = sign_message(encode_for_signing(transaction), signer.private_key)
    return transaction


def sign_counterparty(transaction, signer, prefix="53545800"):
    register_pistis_fields()
    transaction = dict(transaction)
    payload = prefix + encode_for_signing(transaction)[8:]
    transaction["CounterpartySignature"] = {
        "SigningPubKey": signer.public_key,
        "TxnSignature": sign_message(payload, signer.private_key),
    }
    return transaction


def submit_signed(transaction):
    capture_transaction(transaction)
    register_pistis_fields()
    result = rpc("submit", tx_blob=encode(transaction))
    if result["engine_result"] not in ("tesSUCCESS", "terQUEUED"):
        raise RuntimeError(result["engine_result_message"])
    tx_hash = result["tx_json"]["hash"]
    for _ in range(60):
        result = rpc("tx", transaction=tx_hash)
        if result.get("validated"):
            code = result["meta"]["TransactionResult"]
            print(json.dumps({"hash": tx_hash, "result": code}, indent=2))
            if code != "tesSUCCESS":
                raise RuntimeError(code)
            return result
        sleep(1)
    raise TimeoutError(tx_hash)


def send(transaction, role, seed=None):
    return submit_signed(sign_transaction(transaction, wallet(role, seed)))


def created_id(result, object_type):
    return next(
        node["CreatedNode"]["LedgerIndex"]
        for node in result["meta"]["AffectedNodes"]
        if node.get("CreatedNode", {}).get("LedgerEntryType") == object_type
    )
