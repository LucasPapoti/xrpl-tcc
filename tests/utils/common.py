"""Minimal helpers for manual operations on the XRPL node of the active network profile.

N09: ``PISTIS_NETWORK=local|privada|testnet|devnet`` (padrão ``local``) escolhe o perfil
(``src/pistis/infrastructure/config/networks.py``): ``.env`` e depois ``.env.<rede>``, URL
do RPC, codec (campos Pistis só em L/P), taxa, ``LastLedgerSequence``, prefixo da
assinatura de contraparte (``PISTIS_COUNTERPARTY_PREFIX``/``feature``) e espera pela
validação (WebSocket com *fallback* para *polling*). Em rede pública, nenhuma submissão sem
``PISTIS_PUBLIC_SUBMIT=1``.
"""

import json
import os
from functools import wraps
from pathlib import Path

import requests
from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.keypairs import sign as sign_message
from xrpl.wallet import Wallet

from src.pistis.infrastructure.config import networks
from src.pistis.infrastructure.audit import (
    capture_identifiers, capture_result, capture_transaction, operation_log,
)

PROJECT_DIR = Path(__file__).resolve().parents[2]
TEST_LOG_ROOT = PROJECT_DIR / "tests"
PROFILE = networks.load_environment()
JSON_RPC_URL = PROFILE.rpc_url
# N09 (revisão, ponto 10): estado, pendente e logs por rede fora do ``local``
# (``tests/state.<rede>.json`` etc.); ``tests/state.json`` segue sendo o do perfil local.
STATE_FILE = Path(os.getenv("STATE_TEST_FILE_PATH")
                  or networks.profile_path("tests/state.json", PROFILE))
if not STATE_FILE.is_absolute():
    STATE_FILE = PROJECT_DIR / STATE_FILE
PENDING_LOAN_FILE = networks.profile_path(PROJECT_DIR / "tests" / "pending_loan_set.json",
                                          PROFILE)
LOG_FILE_NAME = networks.profile_path("logfile.jsonl", PROFILE).name
ROLE_SEEDS = {
    "loan_broker": "LOAN_BROKER_SEED",
    "tomador": "BORROWER_SEED",
    "depositante": "DEPOSITOR_SEED",
    "emissor_de_credenciais": "ISSUER_SEED",
    "genesis": "GENESIS_SEED",
}


def logged_operation(role, operation):
    def decorate(function):
        @wraps(function)
        def run(*args, **kwargs):
            with operation_log(TEST_LOG_ROOT / role / LOG_FILE_NAME, role, operation, "tests"):
                return function(*args, **kwargs)
        return run
    return decorate


def wallet(role, seed=None):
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


def configure_codec():
    """Campos Pistis no codec só nos perfis L/P (``networks.configure_codec``)."""
    return networks.configure_codec(PROFILE)


def counterparty_prefix():
    """``PISTIS_COUNTERPARTY_PREFIX`` do perfil (L/P) ou o ``feature`` do nó (T/D)."""
    return networks.counterparty_prefix(rpc, PROFILE)


def sign_transaction(transaction, signer):
    configure_codec()
    transaction = {"Account": signer.address, **transaction}
    capture_transaction(transaction)
    transaction.setdefault("Sequence", rpc("account_info", account=signer.address)["account_data"]["Sequence"])
    if "Fee" not in transaction:
        transaction["Fee"] = networks.transaction_fee(rpc, transaction["TransactionType"], PROFILE)
    if "LastLedgerSequence" not in transaction:
        transaction["LastLedgerSequence"] = networks.last_ledger_sequence(
            rpc, PROFILE, transaction_type=transaction["TransactionType"])
    transaction["SigningPubKey"] = signer.public_key
    transaction["TxnSignature"] = sign_message(encode_for_signing(transaction), signer.private_key)
    return transaction


def sign_counterparty(transaction, signer, prefix=None):
    configure_codec()
    prefix = prefix or counterparty_prefix()
    if prefix not in networks.VALID_PREFIXES:
        raise ValueError(f"prefixo da assinatura de contraparte inválido: {prefix!r}")
    transaction = dict(transaction)
    payload = prefix + encode_for_signing(transaction)[8:]
    transaction["CounterpartySignature"] = {
        "SigningPubKey": signer.public_key,
        "TxnSignature": sign_message(payload, signer.private_key),
    }
    return transaction


POLL_S = 1.0  # polling de tx (fallback do WebSocket), como antes da N09
LAST_WAIT = {"method": None, "ws_error": None}


def submit_signed(transaction):
    networks.ensure_submit_allowed(PROFILE, rpc)
    capture_transaction(transaction)
    configure_codec()
    result = rpc("submit", tx_blob=encode(transaction))
    engine = result["engine_result"]
    if engine not in ("tesSUCCESS", "terQUEUED"):
        raise RuntimeError(f"{engine}: {result['engine_result_message']}")
    tx_hash = result["tx_json"]["hash"]
    if engine == "terQUEUED":
        print(json.dumps({"hash": tx_hash, "engine_result": engine,
                          "nota": "na fila (TxQ): esperando a validação"}, indent=2))
    lls = transaction.get("LastLedgerSequence")
    waiter = networks.waiter(rpc, PROFILE, poll_s=POLL_S)
    try:
        timeout = networks.wait_timeout(rpc, lls, PROFILE,
                                        base=60 if engine == "tesSUCCESS" else 120)
        outcome = waiter.wait([{"hash": tx_hash, "account": transaction.get("Account"),
                                "last_ledger_sequence": lls}], timeout=timeout)[tx_hash]
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise RuntimeError(f"{tx_hash}: falha ao consultar o nó durante a espera "
                           f"({type(exc).__name__}); a transação já foi submetida") from exc
    LAST_WAIT.update(method=waiter.last_method, ws_error=waiter.last_ws_error)
    if outcome["status"] == "validated":
        result = outcome["tx"]
        code = result["meta"]["TransactionResult"]
        print(json.dumps({"hash": tx_hash, "result": code}, indent=2))
        if code != "tesSUCCESS":
            raise RuntimeError(code)
        return result
    if outcome["status"] == "expired":
        raise RuntimeError(f"{tx_hash}: não incluída até o LastLedgerSequence ({engine})")
    raise TimeoutError(tx_hash)


def send(transaction, role, seed=None):
    return submit_signed(sign_transaction(transaction, wallet(role, seed)))


def created_id(result, object_type):
    return next(
        node["CreatedNode"]["LedgerIndex"]
        for node in result["meta"]["AffectedNodes"]
        if node.get("CreatedNode", {}).get("LedgerEntryType") == object_type
    )
