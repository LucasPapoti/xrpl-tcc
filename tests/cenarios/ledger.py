"""Submissão que espera a validação e devolve o resultado final, inclusive ``tec*``.

Os helpers de ``tests/utils/common.py`` (``submit_signed``) abortam quando o
``engine_result`` preliminar não é ``tesSUCCESS``. Aqui a transação é submetida,
o resultado preliminar é registrado e, se a transação puder entrar no ledger,
espera-se a validação para ler ``meta.TransactionResult``.

- ``tec*``: entra no ledger, cobra taxa e consome a ``Sequence``; o resultado final
  vem do ledger validado.
- ``tem*``/``tef*``/``tel*``: não entram no ledger; registra-se "não incluída", sem
  ``ledger_index``.
- ``ter*``: espera-se até a validação ou até passar o ``LastLedgerSequence``.

A assinatura reutiliza ``sign_transaction``/``sign_counterparty`` de
``tests/utils/common.py`` sem alterar seu comportamento.

N09 (perfis de rede): o prefixo da contraparte vem do perfil (``PISTIS_COUNTERPARTY_PREFIX``
em L/P; ``feature`` em T/D), o codec só recebe os campos Pistis em L/P, a espera usa o
``Waiter`` (WebSocket se o perfil tiver ``ws_url``; senão *polling* de ``tx`` a cada
``POLL_S`` = 0,1 s, como antes) e ``terQUEUED``/``tefPAST_SEQ`` ficam anotados no registro.
``LastLedgerSequence`` continua +``LLS_MARGIN`` (20) em todos os perfis (a bateria assina e
contra-assina sem pausa). Revisão N09: a espera cobre a janela do LLS nos perfis com
consenso (``networks.wait_timeout``) e o nó contatado é conferido antes do primeiro
``submit`` (``networks.ensure_submit_allowed(PROFILE, rpc)``).
"""

import time

from xrpl.core.binarycodec import encode

from src.pistis.infrastructure.config import networks
from tests.utils.common import (
    PROFILE, configure_codec, counterparty_prefix, rpc, sign_counterparty, sign_transaction,
)

NOT_INCLUDED = ("tem", "tef", "tel")
LLS_MARGIN = 20
POLL_S = 0.1
COUNTERPARTY_PREFIX = None  # None: do perfil (L/P: .env.<rede>; T/D: feature do nó)


class SetupError(RuntimeError):
    pass


def validated_ledger():
    ledger = rpc("ledger", ledger_index="validated")["ledger"]
    return {"ledger_index": int(ledger["ledger_index"]),
            "close_time": int(ledger["close_time"]),
            "parent_close_time": int(ledger["parent_close_time"]),
            "ledger_hash": ledger["ledger_hash"]}


def ledger_header(index):
    ledger = rpc("ledger", ledger_index=index)["ledger"]
    return {"ledger_index": int(ledger["ledger_index"]),
            "close_time": int(ledger["close_time"]),
            "close_time_iso": ledger.get("close_time_iso"),
            "parent_close_time": int(ledger["parent_close_time"]),
            "ledger_hash": ledger["ledger_hash"]}


def current_index():
    return int(rpc("ledger_current")["ledger_current_index"])


def next_sequence(address):
    return int(rpc("account_info", account=address,
                   ledger_index="current")["account_data"]["Sequence"])


def sign(transaction, wallet, sequence=None):
    """Assina com o helper existente, fixando um LastLedgerSequence curto."""
    transaction = dict(transaction)
    if sequence is not None:
        transaction["Sequence"] = sequence
    transaction.setdefault("LastLedgerSequence", current_index() + LLS_MARGIN)
    return sign_transaction(transaction, wallet)


def countersign(transaction, wallet):
    return sign_counterparty(transaction, wallet, COUNTERPARTY_PREFIX or counterparty_prefix())


def submit(signed, label):
    networks.ensure_submit_allowed(PROFILE, rpc)
    configure_codec()
    blob = encode(signed)
    t0 = time.perf_counter()
    result = rpc("submit", tx_blob=blob)
    elapsed = time.perf_counter() - t0
    rec = {
        "label": label,
        "tx_type": signed["TransactionType"],
        "account": signed["Account"],
        "sequence": signed.get("Sequence"),
        "fee_drops": int(signed["Fee"]),
        "last_ledger_sequence": signed.get("LastLedgerSequence"),
        "blob_bytes": len(blob) // 2,
        "engine_result": result.get("engine_result") or result.get("error"),
        "engine_result_message": result.get("engine_result_message")
        or result.get("error_message"),
        "hash": (result.get("tx_json") or {}).get("hash"),
        "submit_rpc_ms": round(elapsed * 1000, 2),
        "included": None,
        "result": None,
        "ledger_index": None,
    }
    if rec["engine_result"] == "terQUEUED":
        rec["queued"] = True
        rec["note_submit"] = "terQUEUED: na fila do TxQ; espera até validar ou passar o LLS"
    elif rec["engine_result"] == "tefPAST_SEQ":
        rec["note_submit"] = "tefPAST_SEQ: Sequence já usada (repetição ou concorrência)"
    return rec


LAST_WAIT = {"method": None, "ws_error": None}


def wait(recs, timeout=90):
    """Espera a validação de cada registro; preenche result/ledger_index/included."""
    pending = []
    for rec in recs:
        code = rec["engine_result"] or ""
        if not rec["hash"] or code.startswith(NOT_INCLUDED):
            rec.update(included=False, validated=False,
                       note="não incluída no ledger (rejeição antes do processamento)")
        else:
            pending.append(rec)
    waiter = networks.waiter(rpc, PROFILE, poll_s=POLL_S)
    lls_max = max((int(r["last_ledger_sequence"]) for r in pending
                   if r.get("last_ledger_sequence")), default=None)
    timeout = networks.wait_timeout(rpc, lls_max, PROFILE, base=timeout)
    outcome = waiter.wait([{"hash": rec["hash"], "account": rec["account"],
                            "last_ledger_sequence": rec.get("last_ledger_sequence")}
                           for rec in pending], timeout=timeout)
    LAST_WAIT.update(method=waiter.last_method, ws_error=waiter.last_ws_error)
    for rec in pending:
        out = outcome.get(rec["hash"]) or {"status": "timeout"}
        if out["status"] == "validated":
            result = out["tx"]
            meta = result["meta"]
            rec.update(
                included=True, validated=True,
                result=meta["TransactionResult"],
                ledger_index=int(result["ledger_index"]),
                created=[{"type": n["CreatedNode"]["LedgerEntryType"],
                          "id": n["CreatedNode"]["LedgerIndex"]}
                         for n in meta["AffectedNodes"] if "CreatedNode" in n],
                deleted=[{"type": n["DeletedNode"]["LedgerEntryType"],
                          "id": n["DeletedNode"]["LedgerIndex"]}
                         for n in meta["AffectedNodes"] if "DeletedNode" in n],
            )
        elif out["status"] == "expired":
            rec.update(included=False, validated=False,
                       note="não incluída até o LastLedgerSequence")
        else:
            rec.update(included=False, validated=False, note="tempo de espera esgotado")
    return recs


def submit_wait(signed, label):
    return wait([submit(signed, label)])[0]


def send(transaction, wallet, label, sequence=None):
    return submit_wait(sign(transaction, wallet, sequence), label)


def batch(items, require_success=True):
    """items: [(transaction, wallet, label)]. Contas repetidas recebem Sequences consecutivas."""
    sequences = {}
    signed = []
    for transaction, wallet, label in items:
        if wallet.address not in sequences:
            sequences[wallet.address] = next_sequence(wallet.address)
        signed.append((sign(transaction, wallet, sequences[wallet.address]), label))
        sequences[wallet.address] += 1
    recs = wait([submit(tx, label) for tx, label in signed])
    if require_success:
        for rec in recs:
            if rec["result"] != "tesSUCCESS":
                raise SetupError(f"{rec['label']}: {rec['engine_result']} / {rec['result']}")
    return recs


def created(rec, entry_type):
    for node in rec.get("created") or []:
        if node["type"] == entry_type:
            return node["id"]
    return None


def entry(index, ledger_index="validated"):
    result = rpc("ledger_entry", index=index, ledger_index=ledger_index)
    return result.get("node")


def credential_entry(subject, issuer, credential_type_hex, ledger_index="validated"):
    result = rpc("ledger_entry", credential={
        "subject": subject, "issuer": issuer, "credential_type": credential_type_hex,
    }, ledger_index=ledger_index)
    return result.get("node"), result.get("index"), result.get("error")


def balance(address, ledger_index="validated"):
    result = rpc("account_info", account=address, ledger_index=ledger_index)
    return int(result["account_data"]["Balance"])


def account_objects(address, ledger_index="validated", type_=None):
    params = {"account": address, "ledger_index": ledger_index, "limit": 400}
    if type_:
        params["type"] = type_
    objects, marker = [], None
    while True:
        if marker:
            params["marker"] = marker
        result = rpc("account_objects", **params)
        objects.extend(result.get("account_objects", []))
        marker = result.get("marker")
        if not marker:
            return objects


def account_tx(address, ledger_min=-1, ledger_max=-1):
    transactions, marker = [], None
    while True:
        params = {"account": address, "ledger_index_min": ledger_min,
                  "ledger_index_max": ledger_max, "limit": 200, "forward": True}
        if marker:
            params["marker"] = marker
        result = rpc("account_tx", **params)
        for item in result.get("transactions", []):
            tx = item.get("tx_json") or item.get("tx") or {}
            transactions.append({
                "hash": item.get("hash") or tx.get("hash"),
                "ledger_index": item.get("ledger_index") or tx.get("ledger_index"),
                "validated": item.get("validated"),
                "tx": tx,
                "result": (item.get("meta") or {}).get("TransactionResult"),
            })
        marker = result.get("marker")
        if not marker:
            return transactions


def wait_close_time_after(expiration, timeout=180):
    """Espera até o close_time do último ledger validado passar de ``expiration``."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        ledger = validated_ledger()
        if ledger["close_time"] > expiration:
            return ledger
        time.sleep(0.5)
    raise TimeoutError(f"close_time não passou de {expiration}")


def wait_ledgers(count=1):
    target = validated_ledger()["ledger_index"] + count
    while validated_ledger()["ledger_index"] < target:
        time.sleep(POLL_S)
