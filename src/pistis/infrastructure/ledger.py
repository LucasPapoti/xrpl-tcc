"""XRPL transport and local signing, using the validated PoC wire format."""

from time import monotonic, sleep

import requests
from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.keypairs import sign

from src.xrpl.extensions.codec.pistis import register_pistis_fields
from src.pistis.infrastructure.audit import capture_result, capture_transaction


class LedgerError(Exception):
    pass


class Ledger:
    def __init__(self, url):
        self.url = url
        register_pistis_fields()

    def rpc(self, method, **params):
        try:
            response = requests.post(
                self.url, json={"method": method, "params": [params]}, timeout=30,
            )
            response.raise_for_status()
            result = response.json()["result"]
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise LedgerError("Não foi possível consultar o nó XRPL configurado.") from exc
        capture_result(result)
        if result.get("error"):
            raise LedgerError(result["error"])
        return result

    def sign_transaction(self, transaction, wallet):
        tx = {"Account": wallet.address, **transaction}
        capture_transaction(tx)
        tx["Sequence"] = self.rpc("account_info", account=wallet.address)["account_data"]["Sequence"]
        multiplier = 5 if tx["TransactionType"] == "LoanSet" else 1
        tx["Fee"] = str(int(self.rpc("fee")["drops"]["base_fee"]) * multiplier)
        tx["LastLedgerSequence"] = self.rpc("ledger_current")["ledger_current_index"] + 1000
        tx["SigningPubKey"] = wallet.public_key
        tx["TxnSignature"] = sign(encode_for_signing(tx), wallet.private_key)
        return tx

    def sign_counterparty(self, transaction, wallet, prefix):
        if prefix not in ("53545800", "43505400"):
            raise ValueError("Prefixo da assinatura da contraparte inválido.")
        tx = dict(transaction)
        tx["CounterpartySignature"] = {
            "SigningPubKey": wallet.public_key,
            "TxnSignature": sign(prefix + encode_for_signing(tx)[8:], wallet.private_key),
        }
        return tx

    def submit(self, transaction):
        capture_transaction(transaction)
        result = self.rpc("submit", tx_blob=encode(transaction))
        if result["engine_result"] not in ("tesSUCCESS", "terQUEUED"):
            raise LedgerError(result["engine_result"])
        tx_hash = result["tx_json"]["hash"]
        deadline = monotonic() + 60
        while monotonic() < deadline:
            try:
                result = self.rpc("tx", transaction=tx_hash)
            except LedgerError as exc:
                if str(exc) != "txnNotFound":
                    raise
            else:
                if result.get("validated"):
                    code = result["meta"]["TransactionResult"]
                    if code != "tesSUCCESS":
                        raise LedgerError(f"{code} · transação {tx_hash}")
                    return result
            sleep(1)
        raise LedgerError(f"Validação ainda não confirmada. Consulte a transação {tx_hash} antes de repetir.")

    def send(self, transaction, wallet):
        return self.submit(self.sign_transaction(transaction, wallet))
