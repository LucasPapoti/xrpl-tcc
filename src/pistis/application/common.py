"""Shared application context; no dependency on tests/."""

import json
import hashlib
import os
from decimal import Decimal, InvalidOperation

from xrpl.core.addresscodec import is_valid_classic_address
from xrpl.wallet import Wallet

from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.document_crypto import encryption_private_key
from src.pistis.infrastructure.ledger import Ledger
from src.pistis.infrastructure.peers import PeerClient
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


def issuer_pairs(issuers, field, source):
    """Validated (issuer address, CredentialType) pairs from [{field: address, "credentialTypes": [...]}]."""
    if not isinstance(issuers, list) or not issuers:
        raise ValueError(f"Configure ao menos um emissor em {source}.")
    pairs = []
    for issuer in issuers:
        if (not isinstance(issuer, dict) or not isinstance(issuer.get(field), str)
                or not is_valid_classic_address(issuer[field])):
            raise ValueError(f"Endereço do emissor inválido em {source}.")
        kinds = issuer.get("credentialTypes")
        if not isinstance(kinds, list) or not kinds:
            raise ValueError("Informe ao menos um tipo por emissor.")
        for kind in kinds:
            if not isinstance(kind, str):
                raise ValueError("Tipos de credencial devem ser textos.")
            text_hex(kind)
            pair = (issuer[field], kind)
            if pair not in pairs:
                pairs.append(pair)
    return pairs


def policy_pairs(rules, role):
    issuers = rules[role]["issuers"]
    if not isinstance(issuers, list) or not issuers:
        raise ValueError("Configure ao menos um emissor para cada papel.")
    return issuer_pairs(issuers, "address", "rules.json")


def verifier_pairs(policy):
    """Pairs of the Verifier policy {"version": 1, "accepted": [{"issuer": ..., "credentialTypes": [...]}]}."""
    if not isinstance(policy, dict) or policy.get("version") != 1:
        raise ValueError("A política do Verificador deve ter version 1.")
    return issuer_pairs(policy.get("accepted"), "issuer", "politica.json do Verificador")


# Loan Broker state that the other roles read through the peer API in service mode.
PUBLIC_STATE_KEYS = ("depositante_domain_id", "tomador_domain_id", "vault_id", "loan_broker_id", "loan_id")
ROLE_OF = {"loan_broker": "do Loan Broker", "depositante": "do Depositante", "tomador": "do Tomador",
           "emissor_de_credenciais": "do Emissor de Credenciais", "verificador": "do Verificador",
           "genesis": "da conta gênese"}


class Context:
    def __init__(self, ledger=None, state=None, pending=None, rules_file=None, log_root=None, role=None, peers=None,
                 policy_file=None):
        self.ledger = ledger or Ledger(settings.JSON_RPC_URL)
        self.state = state or JsonStore(settings.STATE_FILE)
        self.pending = pending or JsonStore(settings.PENDING_LOAN_FILE)
        self.rules_file = rules_file or settings.RULES_FILE
        self.policy_file = policy_file or settings.VERIFIER_POLICY_FILE
        self.log_root = log_root or settings.DATA_DIR
        self.requests = JsonLinesStore(self.log_root / "emissor_de_credenciais" / "pending.jsonl")
        self.proposals = JsonLinesStore(self.state.path.parent / "proposals.jsonl")
        # Service mode: this process acts only as `role`; the other roles are reached through `peers`.
        self.role = role or settings.ROLE
        self.peers = peers or (PeerClient(self.role) if self.role else None)
        self._broker_public = None

    @property
    def service(self):
        return self.role is not None

    def own(self, role):
        if self.role and role != self.role:
            raise ValueError(f"Este serviço é {ROLE_OF[self.role]} e não guarda a chave {ROLE_OF.get(role, role)}. "
                             "Execute a operação no serviço desse papel.")

    def broker_public(self):
        """Public Loan Broker state and rules: local in the Loan Broker, read over HTTP elsewhere."""
        if not self.service or self.role == "loan_broker":
            state = self.state.read()
            return {"state": {key: state[key] for key in PUBLIC_STATE_KEYS if key in state},
                    "rules": json.loads(self.rules_file.read_text(encoding="utf-8"))}
        if self._broker_public is None:
            self._broker_public = self.peers.get("loan_broker", "state")
        return self._broker_public

    def wallet(self, role):
        self.own(role)
        seed = os.getenv(settings.ROLE_SEEDS[role])
        if not seed:
            raise ValueError(f"Configure {settings.ROLE_SEEDS[role]} no .env.")
        try:
            # The seed encoding selects the algorithm: role accounts are Ed25519 (sEd...).
            return Wallet.from_seed(seed)
        except Exception:
            raise ValueError(f"Seed inválida para {role}.") from None

    def has_encryption_key(self, role):
        if self.role and role != self.role:
            return False
        return bool(os.getenv(settings.ROLE_ENCRYPTION_KEYS.get(role, ""), ""))

    def encryption_key(self, role):
        self.own(role)
        variable = settings.ROLE_ENCRYPTION_KEYS.get(role)
        if variable is None:
            raise ValueError("Somente Depositante e Tomador têm chave de cifragem.")
        if not os.getenv(variable):
            raise ValueError(f"Configure {variable} no .env.")
        return encryption_private_key(os.getenv(variable))

    def address(self, role):
        if self.role and role != self.role:
            variable = settings.ROLE_ADDRESSES.get(role)
            value = os.getenv(variable or "", "")
            if not variable or not is_valid_classic_address(value):
                raise ValueError(f"Configure {variable or role.upper() + '_ADDRESS'} (endereço público) neste serviço.")
            return value
        return self.wallet(role).address

    def rules(self):
        if self.service and self.role != "loan_broker":
            return self.broker_public()["rules"]
        return json.loads(self.rules_file.read_text(encoding="utf-8"))

    def pairs(self, role):
        return policy_pairs(self.rules(), role)

    def verifier_policy(self):
        """(Credential Issuer, CredentialType) pairs accepted by the Verifier (its own politica.json)."""
        try:
            policy = json.loads(self.policy_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ValueError(f"Política do Verificador ausente: {self.policy_file}.") from None
        except ValueError:
            raise ValueError("A política do Verificador não é um JSON válido.") from None
        return verifier_pairs(policy)

    def credential_type(self, role, issuer):
        for account, kind in self.pairs(role):
            if account == issuer:
                return kind
        raise ValueError("Emissor não configurado para este papel em rules.json.")

    def identifier(self, values, name):
        value = values.get(name) or self.state.read().get(name)
        if not value and self.service and self.role != "loan_broker" and name in PUBLIC_STATE_KEYS:
            value = self.broker_public()["state"].get(name)
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
            raise ValueError(f"Informe {name} ou execute sua etapa de criação.")
        return value.upper()

    def ensure_no_pending(self, role="loan_broker"):
        from src.pistis.application.proposals import open_records
        if any(record["transaction"]["Account"] == self.address(role) for record in open_records(self)):
            raise ValueError("Esta conta iniciou uma proposta pendente. Aguarde seu aceite ou descarte-a antes de outra transação.")

    def send(self, role, transaction, created=None, state_key=None):
        if role in ("loan_broker", "tomador"):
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
        if self.service:
            raise ValueError("Em modo serviço nenhum serviço guarda a conta gênese: financie as contas com "
                             "deploy/services/fund-accounts.py.")
        return self.send("genesis", {
            "TransactionType": "Payment", "Destination": self.address(role),
            "Amount": drops(values.get("amount") or "10000"),
        })

    def consult(self, values, key):
        return self.ledger.rpc("ledger_entry", index=self.identifier(values, key), ledger_index="validated")
