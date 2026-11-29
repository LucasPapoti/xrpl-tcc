"""Espera pela validação de transações: WebSocket (``subscribe``) com *fallback* para *polling*.

N09. ``Waiter.wait(items)`` recebe ``[{"hash", "account", "last_ledger_sequence"}]`` e devolve
``{hash: {"status": "validated"|"expired"|"timeout", "tx": <resultado do RPC tx>|None}}``.

- WebSocket: ``subscribe`` em ``accounts`` (as contas das transações) e no *stream*
  ``ledger``. Depois da inscrição, um passe de ``tx`` por RPC cobre as que já validaram
  antes dela. Mensagens ``transaction`` validadas disparam a leitura do ``tx`` por RPC (a
  mesma forma de resultado do *polling*); ``ledgerClosed`` acima do ``LastLedgerSequence``
  dispara a conferência final de expiração.
- *Polling*: ``tx`` a cada ``poll_s`` (1 s no cliente; 0,1 s na bateria, como antes da N09)
  e o ledger validado para detectar a passagem do ``LastLedgerSequence``.
- Qualquer falha do WebSocket (nó sem ``[port_ws]``, como L e P hoje, conexão recusada,
  queda) cai no *polling*, registrado em ``last_method`` (``ws``, ``poll`` ou ``ws->poll``).
"""

import json
import time

MODES = ("auto", "ws", "poll")


class Waiter:
    def __init__(self, rpc, ws_url=None, poll_s=1.0, mode="auto", ws_open_timeout=3.0):
        if mode not in MODES:
            raise ValueError(f"modo de espera inválido: {mode!r} (use {MODES})")
        self.rpc = rpc
        self.ws_url = ws_url
        self.poll_s = poll_s
        self.mode = mode
        self.ws_open_timeout = ws_open_timeout
        self.last_method = None
        self.last_ws_error = None

    # --- comum -----------------------------------------------------------------------

    def _check(self, item):
        result = self.rpc("tx", transaction=item["hash"])
        if result.get("validated"):
            return result
        return None

    def _validated_index(self):
        ledger = self.rpc("ledger", ledger_index="validated")["ledger"]
        return int(ledger["ledger_index"])

    def wait(self, items, timeout=60):
        items = [i for i in items if i.get("hash")]
        out = {}
        if not items:
            self.last_method = None
            return out
        deadline = time.time() + timeout
        use_ws = self.mode == "ws" or (self.mode == "auto" and self.ws_url)
        self.last_method = "poll"
        if use_ws and self.ws_url:
            try:
                self._wait_ws(items, out, deadline)
                self.last_method = "ws"
            except Exception as exc:  # noqa: BLE001 - fallback documentado
                self.last_ws_error = f"{type(exc).__name__}: {exc}"
                self.last_method = "ws->poll"
        pending = [i for i in items if i["hash"] not in out]
        if pending:
            self._wait_poll(pending, out, deadline)
        return out

    def _expire_or_keep(self, pending, out, validated_index):
        for item in list(pending):
            lls = item.get("last_ledger_sequence")
            if lls and validated_index > int(lls):
                result = self._check(item)  # última conferência antes de declarar expirada
                out[item["hash"]] = ({"status": "validated", "tx": result} if result
                                     else {"status": "expired", "tx": None})
                pending.remove(item)

    # --- polling ---------------------------------------------------------------------

    def _wait_poll(self, pending, out, deadline):
        pending = list(pending)
        while pending and time.time() < deadline:
            validated = None
            for item in list(pending):
                result = self._check(item)
                if result:
                    out[item["hash"]] = {"status": "validated", "tx": result}
                    pending.remove(item)
                    continue
                if validated is None:
                    validated = self._validated_index()
            if validated is not None:  # mesma conferência final do caminho WS (revisão N09, 9)
                self._expire_or_keep(pending, out, validated)
            if pending:
                time.sleep(self.poll_s)
        for item in pending:
            out[item["hash"]] = {"status": "timeout", "tx": None}

    # --- websocket -------------------------------------------------------------------

    def _wait_ws(self, items, out, deadline):
        from websockets.sync.client import connect

        accounts = sorted({i["account"] for i in items if i.get("account")})
        pending = list(items)
        with connect(self.ws_url, open_timeout=self.ws_open_timeout,
                     close_timeout=1) as ws:
            ws.send(json.dumps({"id": "pistis-wait", "command": "subscribe",
                                "accounts": accounts, "streams": ["ledger"]}))
            while True:  # resposta da inscrição
                msg = json.loads(ws.recv(timeout=max(0.1, deadline - time.time())))
                if msg.get("id") == "pistis-wait":
                    if msg.get("status") != "success":
                        raise ConnectionError(f"subscribe recusado: {msg.get('error')}")
                    break
            for item in list(pending):  # validadas antes da inscrição
                result = self._check(item)
                if result:
                    out[item["hash"]] = {"status": "validated", "tx": result}
                    pending.remove(item)
            by_hash = {i["hash"]: i for i in pending}
            while pending and time.time() < deadline:
                try:
                    raw = ws.recv(timeout=min(1.0, max(0.05, deadline - time.time())))
                except TimeoutError:
                    continue
                msg = json.loads(raw)
                kind = msg.get("type")
                if kind == "transaction" and msg.get("validated"):
                    tx = msg.get("tx_json") or msg.get("transaction") or {}
                    tx_hash = msg.get("hash") or tx.get("hash")
                    item = by_hash.get(tx_hash)
                    if item and item in pending:
                        result = self._check(item) or {
                            **tx, "hash": tx_hash, "meta": msg.get("meta"),
                            "ledger_index": msg.get("ledger_index"), "validated": True}
                        out[tx_hash] = {"status": "validated", "tx": result}
                        pending.remove(item)
                elif kind == "ledgerClosed":
                    self._expire_or_keep(pending, out, int(msg.get("ledger_index", 0)))
            try:
                ws.send(json.dumps({"command": "unsubscribe", "accounts": accounts,
                                    "streams": ["ledger"]}))
            except Exception:  # noqa: BLE001
                pass
        for item in pending:
            out[item["hash"]] = {"status": "timeout", "tx": None}


def mode_from_env(environ=None):
    import os
    value = ((environ or os.environ).get("PISTIS_WAIT") or "auto").strip().lower()
    if value not in MODES:
        raise ValueError(f"PISTIS_WAIT={value!r} inválido (use {MODES})")
    return value
