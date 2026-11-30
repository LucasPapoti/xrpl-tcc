"""Contexto de um cenário: envia transações, acumula verificações e grava a evidência.

A evidência leva endereços e chaves públicas; seeds e chaves privadas ficam só nos
objetos Wallet em memória e nunca são serializados.
"""

import json
from datetime import datetime, timezone

from tests.scenarios.ledger import APPLIED_PREFIXES, Ledger, RpcError


def created(meta, entry_type):
    return [n["CreatedNode"]["LedgerIndex"] for n in meta.get("AffectedNodes", [])
            if n.get("CreatedNode", {}).get("LedgerEntryType") == entry_type]


class Context:
    def __init__(self, network, scenario, ledger):
        self.network = network
        self.ledger = ledger
        self.scenario = scenario
        self.wallets = {}
        self.transactions = []
        self.checks = []
        self.objects = {}
        self.notes = []
        self.obtained = None
        self.started = datetime.now(timezone.utc).isoformat()

    # Contas -------------------------------------------------------------
    def add_wallet(self, name, wallet):
        self.wallets[name] = wallet

    def w(self, name):
        return self.wallets[name]

    def addr(self, name):
        return self.wallets[name].address

    # Transações ---------------------------------------------------------
    def _record(self, label, tx, code, tx_hash, result=None):
        entry = {"etapa": label, "tipo": tx["TransactionType"], "conta": tx["Account"],
                 "hash": tx_hash, "codigo": code,
                 "ledger_index": result.get("ledger_index") if result else None,
                 "validada": bool(result and result.get("validated"))}
        self.transactions.append(entry)
        return {"code": code, "hash": tx_hash, "meta": (result or {}).get("meta", {}),
                "ledger_index": entry["ledger_index"], "tx": tx}

    def submit_signed(self, label, tx):
        engine, tx_hash = self.ledger.submit(tx)
        if not engine.startswith(APPLIED_PREFIXES):
            return self._record(label, tx, engine, tx_hash)
        result = self.ledger.wait(tx_hash)
        return self._record(label, tx, result["meta"]["TransactionResult"], tx_hash, result)

    def send(self, label, tx, wallet_name, expect="tesSUCCESS"):
        outcome = self.submit_signed(label, self.ledger.sign(tx, self.w(wallet_name)))
        if expect and outcome["code"] != expect:
            raise ScenarioAbort(f"{label}: esperado {expect}, obtido {outcome['code']}")
        return outcome

    def batch(self, items, expect="tesSUCCESS"):
        """Assina e submete transações independentes de uma vez; espera todas."""
        sequences, pending = {}, []
        for label, tx, name in items:
            wallet = self.w(name) if isinstance(name, str) else name
            if wallet.address not in sequences:
                sequences[wallet.address] = self.ledger.next_sequence(wallet.address)
            signed = self.ledger.sign(tx, wallet, sequences[wallet.address])
            sequences[wallet.address] += 1
            pending.append((label, signed, *self.ledger.submit(signed)))
        outcomes = []
        for label, signed, engine, tx_hash in pending:
            if engine.startswith(APPLIED_PREFIXES):
                result = self.ledger.wait(tx_hash)
                outcomes.append(self._record(label, signed, result["meta"]["TransactionResult"], tx_hash, result))
            else:
                outcomes.append(self._record(label, signed, engine, tx_hash))
        for outcome, (label, *_rest) in zip(outcomes, pending):
            if expect and outcome["code"] != expect:
                raise ScenarioAbort(f"{label}: esperado {expect}, obtido {outcome['code']}")
        return outcomes

    # Verificações -------------------------------------------------------
    def check(self, description, ok, detail=None):
        self.checks.append({"descricao": description, "ok": bool(ok), "detalhe": detail})
        return ok

    def note(self, text):
        self.notes.append(text)

    # Evidência ----------------------------------------------------------
    def node_states(self):
        """Último ledger validado em cada nó e o hash de um índice comum a todos."""
        nodes = self.network["nodes"]
        if not nodes:
            try:
                return {"endpoint": self.ledger.validated()}
            except RpcError as exc:
                return {"erro": str(exc)}
        states = {}
        for name, url in nodes.items():
            try:
                states[name] = Ledger(url, None).validated()
            except RpcError as exc:
                states[name] = {"erro": str(exc)}
        indexes = [s["ledger_index"] for s in states.values() if "ledger_index" in s]
        common = {}
        if indexes:
            target = min(indexes)
            for name, url in nodes.items():
                try:
                    common[name] = Ledger(url, None).rpc("ledger", ledger_index=target)["ledger_hash"]
                except RpcError as exc:
                    common[name] = f"erro: {exc}"
            self.check(f"todos os nós concordam no hash do ledger {target}",
                       len(set(common.values())) == 1, common)
        return {"ultimo_validado": states, "indice_comum": min(indexes) if indexes else None,
                "hash_no_indice_comum": common}

    def payload(self, error=None):
        expected = self.scenario["expected"]
        passed = error is None and self.obtained == expected and all(c["ok"] for c in self.checks)
        return {
            "id": self.scenario["id"],
            "descricao": self.scenario["description"],
            "criterio": self.scenario.get("criterion"),
            "rede": self.network["name"],
            "endpoint": self.network["url"],
            "condicao_alterada": self.scenario["condition"],
            "esperado": expected,
            "obtido": self.obtained if error is None else f"erro: {error}",
            "passou": passed,
            "contas": {n: {"address": w.address, "public_key": w.public_key}
                       for n, w in self.wallets.items()},
            "transacoes": self.transactions,
            "verificacoes": self.checks,
            "objetos": self.objects,
            "observacoes": self.notes,
            "nos": self.node_states(),
            "inicio": self.started,
            "fim": datetime.now(timezone.utc).isoformat(),
        }


class ScenarioAbort(Exception):
    """Etapa de preparação falhou: o cenário não chegou à condição examinada."""


def write_evidence(directory, payload):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{payload['id']}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def write_summary(directory, network, payloads):
    lines = [f"# Cenários — rede `{network['name']}`", "",
             f"Endpoint: `{network['url']}`. Gerado em {datetime.now(timezone.utc).isoformat()}.", "",
             "| ID | condição | esperado | obtido | ok |", "|---|---|---|---|---|"]
    for p in payloads:
        condition = p["condicao_alterada"].replace("|", "/")
        lines.append(f"| {p['id']} | {condition} | {p['esperado']} | {p['obtido']} | "
                     f"{'sim' if p['passou'] else 'NÃO'} |")
    ok = sum(p["passou"] for p in payloads)
    lines += ["", f"{ok} de {len(payloads)} cenários conforme o esperado."]
    (directory / "summary.md").write_text("\n".join(lines) + "\n")
    return "\n".join(lines)
