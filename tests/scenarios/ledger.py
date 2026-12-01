"""Transporte XRPL do executor: cópia mínima de src/pistis/infrastructure/ledger.py.

Diferenças em relação ao original, que está em edição por outra frente:
- não lança exceção quando o resultado não é tesSUCCESS: devolve o código, porque
  os cenários de rejeição precisam registrar os tec (que consomem taxa e sequência);
- aceita Sequence explícita, para submeter lotes sem esperar cada transação;
- registra no codec do xrpl-py os campos que a rede conhece e ele não, lidos do
  RPC server_definitions da própria rede (campos do fork ou da Devnet).
"""

from time import monotonic, sleep

import requests
from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.binarycodec.definitions import definitions
from xrpl.core.binarycodec.definitions.field_header import FieldHeader
from xrpl.core.binarycodec.definitions.field_info import FieldInfo
from xrpl.core.keypairs import sign

RIPPLE_EPOCH = 946684800
APPLIED_PREFIXES = ("tes", "tec", "ter")


class RpcError(Exception):
    """Erro devolvido pelo nó; `detail` traz error_exception ou error_message, quando houver."""

    def __init__(self, error, detail=None):
        super().__init__(error)
        self.detail = detail


def register_network_fields(url):
    """Acrescenta ao codec, em memória, os campos que só a rede conhece."""
    remote = Ledger(url, None).rpc("server_definitions")
    known = definitions._DEFINITIONS["FIELDS"]
    added = []
    for name, metadata in remote["FIELDS"]:
        if name in known or metadata["type"] not in definitions._TYPE_ORDINAL_MAP:
            continue
        known[name] = metadata
        definitions._FIELD_INFO_MAP[name] = FieldInfo(
            metadata["nth"], metadata["isVLEncoded"], metadata["isSerialized"],
            metadata["isSigningField"], metadata["type"],
        )
        header = FieldHeader(definitions._TYPE_ORDINAL_MAP[metadata["type"]], metadata["nth"])
        definitions._FIELD_HEADER_NAME_MAP[header] = name
        added.append(name)
    return added


class Ledger:
    def __init__(self, url, counterparty_prefix):
        self.url = url
        self.prefix = counterparty_prefix

    def rpc(self, method, **params):
        for attempt in range(3):
            try:
                response = requests.post(
                    self.url, json={"method": method, "params": [params]}, timeout=30,
                )
                response.raise_for_status()
                result = response.json()["result"]
                break
            except (requests.RequestException, ValueError, KeyError) as exc:
                if attempt == 2:
                    raise RpcError(f"falha de transporte em {self.url}: {exc}") from exc
                sleep(2)
        if result.get("error"):
            raise RpcError(result["error"], result.get("error_exception") or result.get("error_message"))
        return result

    def entry(self, **params):
        """ledger_entry validado; None quando o objeto não existe."""
        try:
            return self.rpc("ledger_entry", ledger_index="validated", **params)["node"]
        except RpcError as exc:
            if str(exc) == "entryNotFound":
                return None
            raise

    def validated(self):
        ledger = self.rpc("ledger", ledger_index="validated")
        return {"ledger_index": int(ledger["ledger_index"]), "ledger_hash": ledger["ledger_hash"],
                "close_time": ledger["ledger"]["close_time"]}

    def close_time(self):
        return self.validated()["close_time"]

    def next_sequence(self, address):
        return self.rpc("account_info", account=address, ledger_index="current")["account_data"]["Sequence"]

    def fee(self, multiplier=1):
        drops = self.rpc("fee")["drops"]
        base = max(int(drops["base_fee"]), int(drops.get("open_ledger_fee", 0)))
        return str(base * multiplier)

    def sign(self, transaction, wallet, sequence=None):
        tx = {"Account": wallet.address, **transaction}
        tx["Sequence"] = sequence if sequence is not None else self.next_sequence(wallet.address)
        tx["Fee"] = self.fee(5 if tx["TransactionType"] == "LoanSet" else 1)
        tx["LastLedgerSequence"] = self.rpc("ledger_current")["ledger_current_index"] + 200
        tx["SigningPubKey"] = wallet.public_key
        tx["TxnSignature"] = sign(encode_for_signing(tx), wallet.private_key)
        return tx

    def sign_counterparty(self, transaction, wallet):
        tx = dict(transaction)
        tx["CounterpartySignature"] = {
            "SigningPubKey": wallet.public_key,
            "TxnSignature": sign(self.prefix + encode_for_signing(tx)[8:], wallet.private_key),
        }
        return tx

    def submit(self, transaction):
        """Submete sem esperar; devolve (engine_result, hash)."""
        result = self.rpc("submit", tx_blob=encode(transaction))
        return result["engine_result"], result["tx_json"]["hash"]

    def wait(self, tx_hash, timeout=120):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            try:
                result = self.rpc("tx", transaction=tx_hash)
            except RpcError as exc:
                if str(exc) != "txnNotFound":
                    raise
            else:
                if result.get("validated"):
                    return result
            sleep(1)
        raise RpcError(f"transação {tx_hash} não validada em {timeout} s")
