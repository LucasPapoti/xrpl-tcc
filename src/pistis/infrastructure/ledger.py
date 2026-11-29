"""XRPL transport and local signing, using the validated PoC wire format.

N09: parâmetros por perfil de rede (``src/pistis/infrastructure/config/networks.py``):
codec (campos Pistis só em L/P), ``LastLedgerSequence`` (L: +1000, como antes; P/T/D: +20),
taxa (L/P: ``base_fee`` fixa; T/D: ``open_ledger_fee`` com teto), prefixo da contraparte
(L/P: ``.env``; T/D: ``feature``), espera pela validação (WebSocket com *fallback* para
*polling* de 1 s) e bloqueio de submissão em rede pública sem ``PISTIS_PUBLIC_SUBMIT=1``.
"""

from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.keypairs import sign

import requests

from src.pistis.infrastructure.audit import capture_result, capture_transaction
from src.pistis.infrastructure.config import networks


class LedgerError(Exception):
    pass


class Ledger:
    def __init__(self, url, profile=None):
        self.url = url
        self.profile = profile or networks.active_profile()
        networks.configure_codec(self.profile)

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

    def _raw_rpc(self, method, **params):
        """Como ``rpc``, mas devolve o resultado com ``error`` (usado na espera e na detecção)."""
        try:
            response = requests.post(
                self.url, json={"method": method, "params": [params]}, timeout=30,
            )
            response.raise_for_status()
            return response.json()["result"]
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise LedgerError("Não foi possível consultar o nó XRPL configurado.") from exc

    def sign_transaction(self, transaction, wallet):
        tx = {"Account": wallet.address, **transaction}
        capture_transaction(tx)
        tx["Sequence"] = self.rpc("account_info", account=wallet.address)["account_data"]["Sequence"]
        tx["Fee"] = networks.transaction_fee(self.rpc, tx["TransactionType"], self.profile)
        tx["LastLedgerSequence"] = networks.last_ledger_sequence(
            self.rpc, self.profile, transaction_type=tx["TransactionType"])
        tx["SigningPubKey"] = wallet.public_key
        tx["TxnSignature"] = sign(encode_for_signing(tx), wallet.private_key)
        return tx

    def counterparty_prefix(self):
        return networks.counterparty_prefix(self._raw_rpc, self.profile)

    def sign_counterparty(self, transaction, wallet, prefix=None):
        prefix = prefix or self.counterparty_prefix()
        if prefix not in networks.VALID_PREFIXES:
            raise ValueError("Prefixo da assinatura da contraparte inválido.")
        tx = dict(transaction)
        tx["CounterpartySignature"] = {
            "SigningPubKey": wallet.public_key,
            "TxnSignature": sign(prefix + encode_for_signing(tx)[8:], wallet.private_key),
        }
        return tx

    def submit(self, transaction):
        networks.ensure_submit_allowed(self.profile, self._raw_rpc)
        capture_transaction(transaction)
        result = self.rpc("submit", tx_blob=encode(transaction))
        engine = result["engine_result"]
        if engine == "tefPAST_SEQ":
            raise LedgerError("tefPAST_SEQ: a Sequence já foi usada (transação repetida ou "
                              "concorrente); consulte a conta antes de repetir.")
        if engine not in ("tesSUCCESS", "terQUEUED"):
            raise LedgerError(engine)
        tx_hash = result["tx_json"]["hash"]
        lls = transaction.get("LastLedgerSequence")
        try:
            waiter = networks.waiter(self._raw_rpc, self.profile, poll_s=1.0)
            timeout = networks.wait_timeout(self._raw_rpc, lls, self.profile,
                                            base=60 if engine == "tesSUCCESS" else 120)
            outcome = waiter.wait([{"hash": tx_hash, "account": transaction.get("Account"),
                                    "last_ledger_sequence": lls}], timeout=timeout)[tx_hash]
        except LedgerError as exc:  # a transação já foi submetida: não perder o hash
            raise LedgerError(f"{exc} Transação {tx_hash} já submetida; consulte-a antes de "
                              "repetir.") from exc
        if outcome["status"] == "validated":
            result = outcome["tx"]
            code = result["meta"]["TransactionResult"]
            if code != "tesSUCCESS":
                raise LedgerError(f"{code} · transação {tx_hash}")
            return result
        if outcome["status"] == "expired":
            raise LedgerError(f"Transação {tx_hash} não incluída até o LastLedgerSequence "
                              f"({'terQUEUED' if engine == 'terQUEUED' else engine}).")
        raise LedgerError(f"Validação ainda não confirmada. Consulte a transação {tx_hash} antes de repetir.")

    def send(self, transaction, wallet):
        return self.submit(self.sign_transaction(transaction, wallet))
