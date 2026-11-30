"""Shared application context; no dependency on tests/."""

import json
import hashlib
import os
from decimal import Decimal, InvalidOperation

from xrpl.constants import CryptoAlgorithm
from xrpl.core.addresscodec import is_valid_classic_address
from xrpl.wallet import Wallet

from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.ledger import Ledger
from src.pistis.infrastructure.storage.json_store import JsonStore, JsonLinesStore
from src.pistis.infrastructure.audit import capture_identifiers


def text_hex(value):
    size = len(value.encode("utf-8"))
    if not 1 <= size <= 64:
        raise ValueError("CredentialType deve ter entre 1 e 64 bytes.")
    return value.encode("utf-8").hex().upper()


def drops(value):
    try:
        amount = Decimal(str(value)) * 1_000_000
        if not amount.is_finite() or amount <= 0 or amount != amount.to_integral_value():
            raise ValueError
        return str(int(amount))
    except (InvalidOperation, ValueError):
        raise ValueError("Informe um valor positivo em XRP, com até seis casas decimais.") from None


def integer(value, minimum=0):
    try:
        result = int(str(value))
    except (TypeError, ValueError):
        raise ValueError("Informe um número inteiro.") from None
    if result < minimum:
        raise ValueError(f"O valor mínimo é {minimum}.")
    return result


def proposal_id(transaction):
    return hashlib.sha256(json.dumps(transaction, sort_keys=True).encode("utf-8")).hexdigest()


def policy_pairs(rules, role):
    issuers = rules[role]["issuers"]
    if not isinstance(issuers, list) or not issuers:
        raise ValueError("Configure ao menos um emissor para cada papel.")
    pairs = []
    for issuer in issuers:
        if not isinstance(issuer.get("address"), str) or not is_valid_classic_address(issuer["address"]):
            raise ValueError("Endereço do emissor inválido em rules.json.")
        kinds = issuer.get("credentialTypes")
        if not isinstance(kinds, list) or not kinds:
            raise ValueError("Informe ao menos um tipo por emissor.")
        for kind in kinds:
            if not isinstance(kind, str):
                raise ValueError("Tipos de credencial devem ser textos.")
            text_hex(kind)
            pair = (issuer["address"], kind)
            if pair not in pairs:
                pairs.append(pair)
    return pairs


class Context:
    def __init__(self, ledger=None, state=None, pending=None, rules_file=None, log_root=None):
        self.ledger = ledger or Ledger(settings.JSON_RPC_URL)
        self.state = state or JsonStore(settings.STATE_FILE)
        self.pending = pending or JsonStore(settings.PENDING_LOAN_FILE)
        self.rules_file = rules_file or settings.RULES_FILE
        self.log_root = log_root or settings.PROJECT_DIR / "src" / "pistis" / "application"
        self.requests = JsonLinesStore(self.log_root / "credential_issuer" / "pending.jsonl")
        self.proposals = JsonLinesStore(self.state.path.parent / "proposals.jsonl")

    def wallet(self, role):
        seed = os.getenv(settings.ROLE_SEEDS[role])
        if not seed:
            raise ValueError(f"Configure {settings.ROLE_SEEDS[role]} no .env.")
        try:
            return Wallet.from_seed(seed, algorithm=CryptoAlgorithm.SECP256K1)
        except Exception:
            raise ValueError(f"Seed inválida para {role}.") from None

    def address(self, role):
        return self.wallet(role).address

    def pairs(self, role):
        return policy_pairs(json.loads(self.rules_file.read_text(encoding="utf-8")), role)

    def credential_type(self, role, issuer):
        for account, kind in self.pairs(role):
            if account == issuer:
                return kind
        raise ValueError("Emissor não configurado para este papel em rules.json.")

    def identifier(self, values, name):
        value = values.get(name) or self.state.read().get(name)
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
            raise ValueError(f"Informe {name} ou execute sua etapa de criação.")
        return value.upper()

    def ensure_no_pending(self, role="loan_broker"):
        from src.pistis.application.proposals import open_records
        if any(record["transaction"]["Account"] == self.address(role) for record in open_records(self)):
            raise ValueError("Esta conta iniciou uma proposta pendente. Aguarde seu aceite ou descarte-a antes de outra transação.")

    def send(self, role, transaction, created=None, state_key=None):
        if role in ("loan_broker", "borrower"):
            self.ensure_no_pending(role)
        result = self.ledger.send(transaction, self.wallet(role))
        if created:
            object_id = next(
                n["CreatedNode"]["LedgerIndex"] for n in result["meta"]["AffectedNodes"]
                if n.get("CreatedNode", {}).get("LedgerEntryType") == created
            )
            self.state.update(**{state_key: object_id})
            capture_identifiers({state_key: object_id})
        return {"hash": result["hash"], "result": result["meta"]["TransactionResult"]}

    def fund_account(self, role, values):
        return self.send("genesis", {
            "TransactionType": "Payment", "Destination": self.address(role),
            "Amount": drops(values.get("amount") or "10000"),
        })

    def consult(self, values, key):
        return self.ledger.rpc("ledger_entry", index=self.identifier(values, key), ledger_index="validated")
