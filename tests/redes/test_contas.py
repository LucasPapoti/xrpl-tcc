"""``tests/redes/contas.py`` (N08), offline: nó, servidor público e faucet falsos.

Rodar: python -m unittest tests.redes.test_contas -v

Confere: faucet desligado sem os dois opt-ins do processo (nenhum pedido); recusa de gravar
seeds se o ``.env.<rede>`` não for ignorado; criação das contas que faltam, uma por pedido,
com o ``.env.<rede>`` gravado e a evidência sem seeds; segunda execução sem pedidos novos;
repetição em HTTP 429 com ``Retry-After``; conta que some (reset da devnet) refinanciada com a
mesma seed. Nada aqui fala com testnet, devnet ou faucet real.
"""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from src.pistis.infrastructure.config import networks
from tests.redes import contas


class FakeRede:
    def __init__(self, network_id=1):
        self.network_id = network_id
        self.accounts = {}  # address -> (balance, ledger, tx)
        self.ledger = 1000
        self.faucet_requests = []
        self.fail_next = 0  # respostas 429 antes de aceitar

    def rpc(self, method, params):
        if method == "server_info":
            return {"info": {"build_version": "falso-3.5", "server_state": "full", "peers": 9,
                             "network_id": self.network_id,
                             "validated_ledger": {"seq": self.ledger}}}
        if method == "server_state":
            return {"state": {"validated_ledger": {"seq": self.ledger, "reserve_base": 1000000,
                                                   "reserve_inc": 200000, "base_fee": 10}}}
        if method == "feature":
            return {"features": {"H1": {"name": "fixCleanup3_4_0", "enabled": True}}}
        if method == "account_info":
            acc = self.accounts.get(params["account"])
            if acc is None:
                return {"error": "actNotFound", "ledger_index": self.ledger}
            bal, led, tx = acc
            return {"account_data": {"Account": params["account"], "Balance": str(bal),
                                     "Sequence": led, "OwnerCount": 0, "PreviousTxnLgrSeq": led,
                                     "PreviousTxnID": tx}, "ledger_index": self.ledger}
        if method == "tx":
            for addr, (_, led, tx) in self.accounts.items():
                if tx == params["transaction"]:
                    return {"validated": True, "ledger_index": led,
                            "close_time_iso": "2026-11-29T12:00:00Z",
                            "meta": {"AffectedNodes": [{"CreatedNode": {
                                "LedgerEntryType": "AccountRoot",
                                "NewFields": {"Account": addr}}}]}}
            return {"error": "txnNotFound"}
        return {"error": "unknownCmd"}

    def fund(self, body):
        self.faucet_requests.append(body)
        if self.fail_next:
            self.fail_next -= 1
            return 429, {"error": "rate limited"}
        self.ledger += 1
        tx = f"{len(self.faucet_requests):064X}"
        self.accounts[body["destination"]] = (10_000_000, self.ledger, tx)
        return 200, {"account": {"address": body["destination"]}, "amount": 10,
                     "transactionHash": tx}


def serve(fake):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 200
            if "method" in body:
                payload = {"result": fake.rpc(body["method"], (body.get("params") or [{}])[0])}
            else:
                status, payload = fake.fund(body)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if status == 429:
                self.send_header("Retry-After", "0")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class ContasTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRede()
        self.server, self.url = serve(self.fake)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / ".env").write_text("BORROWER_SEED=sFAKElocal\n", encoding="utf-8")
        self.env = patch.dict(os.environ, {})
        self.env.start()
        for key in networks.NETWORK_KEYS | {"PISTIS_NETWORK"}:
            os.environ.pop(key, None)
        os.environ["PISTIS_JSON_RPC_URL"] = self.url
        os.environ["PISTIS_FAUCET_URL"] = self.url + "/accounts"
        self.ignored = []

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()
        self.tmp.cleanup()
        networks.clear_cache()
        networks.load_environment(force=True)

    def check_ok(self, path, project_dir):
        self.ignored.append(path)
        return ".gitignore:3:.env.*\t" + path.name

    def run_contas(self, rede="testnet", **kw):
        evid = self.root / f"N08-contas-{rede}.json"
        kw.setdefault("check_ignored", self.check_ok)
        result = contas.run(rede, project_dir=self.root, evidencia=evid, intervalo=0,
                            espera_limite=0, timeout=5, poll_s=0.05, publico_url=self.url,
                            out=lambda *a: None, **kw)
        return result, evid

    def test_faucet_off_without_process_flags(self):
        with self.assertRaisesRegex(contas.ContasError, "faucet desligado"):
            self.run_contas()
        self.assertEqual(self.fake.faucet_requests, [])
        env = contas.read_env(self.root / ".env.testnet")  # seeds guardadas, nada financiado
        self.assertEqual(len([k for k in env if k.endswith("_SEED")]), 6)

    def test_refuses_when_env_not_ignored(self):
        def not_ignored(path, project_dir):
            raise contas.ContasError("não é ignorado")
        os.environ.update({"PISTIS_PUBLIC_SUBMIT": "1", "PISTIS_FAUCET": "1"})
        with self.assertRaisesRegex(contas.ContasError, "não é ignorado"):
            self.run_contas(check_ignored=not_ignored)
        self.assertFalse((self.root / ".env.testnet").exists())
        self.assertEqual(self.fake.faucet_requests, [])

    def test_creates_missing_accounts_and_evidence_has_no_seed(self):
        os.environ.update({"PISTIS_PUBLIC_SUBMIT": "1", "PISTIS_FAUCET": "1"})
        result, evid = self.run_contas("testnet")
        self.assertEqual(len(self.fake.faucet_requests), 6)
        self.assertTrue(all(set(r) == {"destination"} for r in self.fake.faucet_requests))
        env = contas.read_env(self.root / ".env.testnet")
        self.assertEqual(env["PISTIS_JSON_RPC_URL"], self.url)
        self.assertEqual(env["PISTIS_COUNTERPARTY_PREFIX"], networks.PREFIX_CLEANUP)
        text = evid.read_text(encoding="utf-8")
        for key, value in env.items():
            if key.endswith("_SEED"):
                self.assertNotIn(value, text)
                self.assertNotEqual(value, "sFAKElocal")  # seed do .env local não é usada
        self.assertEqual(result["reserva"]["base_xrp"], 1.0)
        self.assertEqual(result["reserva"]["incremento_xrp"], 0.2)
        for c in result["contas"]:
            self.assertTrue(c["criada_nesta_execucao"] and c["criacao_confirmada"])
            self.assertTrue(c["publico"]["existe"])
            self.assertEqual(c["saldo_drops"], 10_000_000)
        # segunda execução: as mesmas contas, nenhum pedido novo
        result2, _ = self.run_contas("testnet")
        self.assertEqual(len(self.fake.faucet_requests), 6)
        self.assertEqual(contas.read_env(self.root / ".env.testnet"), env)
        self.assertFalse(any(c["criada_nesta_execucao"] for c in result2["contas"]))

    def test_retry_after_429_and_reset_refunds_same_seed(self):
        self.fake.network_id = 2
        os.environ.update({"PISTIS_PUBLIC_SUBMIT": "1", "PISTIS_FAUCET": "1"})
        self.fake.fail_next = 1
        result, _ = self.run_contas("devnet")
        self.assertEqual(len(result["contas"]), 9)
        self.assertEqual(len(self.fake.faucet_requests), 10)  # 1 recusado + 9
        self.assertEqual([r["http"] for r in result["faucet_pedidos"]][:2], [429, 200])
        env = contas.read_env(self.root / ".env.devnet")
        gone = env["BORROWER_B_ADDRESS"]
        del self.fake.accounts[gone]  # reset da devnet
        result2, _ = self.run_contas("devnet")
        self.assertEqual(self.fake.faucet_requests[-1], {"destination": gone})
        self.assertEqual(len(result2["faucet_pedidos"]), 11)  # histórico acumulado
        self.assertEqual(contas.read_env(self.root / ".env.devnet"), env)
        self.assertEqual([c["var"] for c in result2["contas"] if c["criada_nesta_execucao"]],
                         ["BORROWER_B"])

    def test_wrong_network_is_refused_before_writing(self):
        self.fake.network_id = 2  # nó da devnet no perfil testnet
        os.environ.update({"PISTIS_PUBLIC_SUBMIT": "1", "PISTIS_FAUCET": "1"})
        with self.assertRaises(networks.NetworkError):
            self.run_contas("testnet")
        self.assertFalse((self.root / ".env.testnet").exists())
        self.assertEqual(self.fake.faucet_requests, [])

    def test_creation_falls_back_to_public_server(self):
        addr = "rEXAMPLE"
        data = {"Account": addr, "PreviousTxnLgrSeq": 7, "PreviousTxnID": "AB" * 32}
        tx = {"validated": True, "ledger_index": 7, "date": 0,
              "meta": {"AffectedNodes": [{"CreatedNode": {"LedgerEntryType": "AccountRoot",
                                                          "NewFields": {"Account": addr}}}]}}
        own = lambda method, **p: {"error": "txnNotFound"}  # noqa: E731 - histórico apagado
        pub = lambda method, **p: tx  # noqa: E731
        out = contas.creation(own, data, pub)
        self.assertTrue(out["criacao_confirmada"])
        self.assertEqual(out["fonte_criacao"], "servidor_publico")
        self.assertEqual(out["horario_criacao"], "2000-01-01T00:00:00Z")
        out = contas.creation(own, data, None)
        self.assertFalse(out["criacao_confirmada"])
        self.assertEqual(out["ledger_criacao"], 7)

    def test_real_gitignore_covers_env_files(self):
        for rede in contas.REDES:
            regra = contas.ensure_ignored(networks.PROJECT_DIR / f".env.{rede}",
                                          networks.PROJECT_DIR)
            self.assertIn(f".env.{rede}", regra)


if __name__ == "__main__":
    unittest.main()
