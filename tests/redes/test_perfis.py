"""Perfis de rede (N09), offline: servidor JSON-RPC falso, WebSocket falso e faucet falso.

Rodar: python -m unittest tests.redes.test_perfis -v

Confere a seleção de URL, prefixo da contraparte, codec, taxa e ``LastLedgerSequence`` por
perfil, a precedência ``processo > .env.<rede> > .env``, o bloqueio de submissão em rede
pública, o faucet desligado por padrão (nenhuma requisição), a espera por WebSocket com
*fallback* para *polling* e o ``check_definitions`` sobre definições fabricadas. Nada aqui
fala com nó real, testnet, devnet ou faucet real.
"""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from xrpl.core.binarycodec import encode
from xrpl.core.binarycodec.definitions.definitions import load_definitions

from src.pistis.infrastructure import faucet
from src.pistis.infrastructure.config import networks
from src.pistis.infrastructure.wait import Waiter
from src.xrpl.extensions.codec import pistis as pistis_codec
from src.xrpl.extensions.codec import server_definitions as sdefs

ACCOUNT = "rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh"  # gênese conhecida do standalone (pública)
VAULT_TX = {"TransactionType": "VaultCreate", "Account": ACCOUNT, "Fee": "10",
            "Sequence": 1, "Asset": {"currency": "XRP"}, "Flags": 0x00010000,
            "DomainID": "AB" * 32, "BorrowerDomainID": "CD" * 32}


class FakeXrpl:
    """Nó falso: respostas configuráveis por método e registro das chamadas."""

    def __init__(self, network_id=None, features=None, drops=None, current=100, validated=99):
        self.network_id = network_id
        self.features = features or {}
        self.drops = drops or {"base_fee": "10", "open_ledger_fee": "10"}
        self.current = current
        self.validated = validated
        self.calls = []
        self.txs = {}
        self.definitions = None
        self.faucet_requests = []

    def handle(self, method, params):
        self.calls.append(method)
        if method == "server_info":
            info = {"build_version": "falso-1.0", "server_state": "full",
                    "validated_ledger": {"seq": self.validated}}
            if self.network_id is not None:
                info["network_id"] = self.network_id
            return {"info": info, "status": "success"}
        if method == "feature":
            return {"features": {f"H{i}": {"name": k, "enabled": v, "supported": True}
                                 for i, (k, v) in enumerate(self.features.items())},
                    "status": "success"}
        if method == "fee":
            return {"drops": dict(self.drops), "status": "success"}
        if method == "ledger_current":
            return {"ledger_current_index": self.current, "status": "success"}
        if method == "ledger":
            return {"ledger": {"ledger_index": str(self.validated)}, "status": "success"}
        if method == "tx":
            tx = self.txs.get(params.get("transaction"))
            return tx or {"error": "txnNotFound", "status": "error"}
        if method == "server_definitions":
            return self.definitions or {"error": "unknownCmd"}
        if method == "submit":
            return {"engine_result": "tesSUCCESS", "tx_json": {"hash": "AA" * 32}}
        return {"error": "unknownCmd", "status": "error"}


def serve(fake):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "method" in body:
                result = fake.handle(body["method"], (body.get("params") or [{}])[0])
                payload = {"result": result}
            else:  # faucet
                fake.faucet_requests.append(body)
                payload = {"account": {"address": body.get("destination")}, "amount": 100}
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class PerfisTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeXrpl()
        self.server, self.url = serve(self.fake)
        self.env = patch.dict(os.environ, {})
        self.env.start()
        for key in ("PISTIS_NETWORK", "PISTIS_JSON_RPC_URL", "JSON_RPC_URL", "PISTIS_WS_URL",
                    "PISTIS_COUNTERPARTY_PREFIX", "PISTIS_NETWORK_ID", "PISTIS_FAUCET",
                    "PISTIS_FAUCET_URL", "PISTIS_PUBLIC_SUBMIT", "PISTIS_LLS_MARGIN",
                    "PISTIS_FEE_CAP_DROPS", "PISTIS_LENDING", "PISTIS_DID_NETWORK",
                    "PISTIS_CODEC_FROM_SERVER", "PISTIS_WAIT"):
            os.environ.pop(key, None)
        networks.clear_cache()

    def tearDown(self):
        self.server.shutdown()
        self.env.stop()
        networks.clear_cache()
        networks.load_environment(force=True)
        networks.configure_codec()

    def profile(self, name, **env):
        """Perfil ``name`` apontado para o servidor falso; ``env`` substitui o anterior."""
        for key in networks.NETWORK_KEYS | {"PISTIS_CODEC_FROM_SERVER"}:
            os.environ.pop(key, None)
        os.environ.update({"PISTIS_NETWORK": name, "PISTIS_JSON_RPC_URL": self.url, **env})
        return networks.active_profile()

    # --- seleção de URL e ambiente --------------------------------------------------------

    def test_default_urls_and_flags(self):
        expected = {"local": ("http://127.0.0.1:5005", None, True, "genesis"),
                    "privada": ("http://127.0.0.1:5301", None, True, "genesis"),
                    "testnet": ("http://127.0.0.1:5105", "ws://127.0.0.1:6105", False, "faucet"),
                    "devnet": ("http://127.0.0.1:5205", "ws://127.0.0.1:6205", False, "faucet")}
        for name, (rpc, ws, codec, funding) in expected.items():
            os.environ["PISTIS_NETWORK"] = name
            p = networks.active_profile()
            self.assertEqual((p.rpc_url, p.ws_url, p.pistis_codec, p.funding),
                             (rpc, ws, codec, funding), name)
            self.assertEqual(p.public, name in ("testnet", "devnet"))
        os.environ["PISTIS_NETWORK"] = "mainnet"
        with self.assertRaises(networks.NetworkError):
            networks.active_profile()

    def test_env_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "PISTIS_JSON_RPC_URL=http://127.0.0.1:5005\nBORROWER_SEED=sFAKEbase\n"
                "BORROWER_PUBLIC_KEY=EDPUB\nIPFS_API=http://127.0.0.1:5001\n", encoding="utf-8")
            (root / ".env.testnet").write_text(
                "PISTIS_FUNDER_SEED=sFAKEfunder\n", encoding="utf-8")
            (root / ".env.privada").write_text("PISTIS_NETWORK_ID=91\n", encoding="utf-8")
            for key in ("BORROWER_SEED", "BORROWER_PUBLIC_KEY", "IPFS_API", "PISTIS_FUNDER_SEED"):
                os.environ.pop(key, None)
            p = networks.load_environment("testnet", project_dir=root, force=True)
            self.assertEqual(p.rpc_url, "http://127.0.0.1:5105")  # .env (local) não vale
            self.assertNotIn("BORROWER_SEED", os.environ)  # seed do standalone fora da testnet
            self.assertNotIn("BORROWER_PUBLIC_KEY", os.environ)  # identidade do standalone também
            self.assertEqual(os.environ["PISTIS_FUNDER_SEED"], "sFAKEfunder")
            p = networks.load_environment("privada", project_dir=root, force=True)
            self.assertEqual((p.rpc_url, p.network_id, p.did_network),
                             ("http://127.0.0.1:5301", 91, "91"))
            self.assertEqual(os.environ["BORROWER_SEED"], "sFAKEbase")  # gênese/fixtures em P
            self.assertNotIn("PISTIS_FUNDER_SEED", os.environ)  # desfeito
            os.environ["PISTIS_JSON_RPC_URL"] = "http://127.0.0.1:9999"  # processo vence
            p = networks.load_environment("local", project_dir=root, force=True)
            self.assertEqual(p.rpc_url, "http://127.0.0.1:9999")

    # --- detecção (servidor falso) --------------------------------------------------------

    def test_detect_public_uses_feature(self):
        self.fake.network_id = 1
        self.fake.features = {"fixCleanup3_4_0": True, "LendingProtocol": False, "DID": True}
        info = networks.detect(profile=self.profile("testnet"))
        self.assertEqual(info.counterparty_prefix, networks.PREFIX_CLEANUP)
        self.assertFalse(info.lending)
        self.assertTrue(info.did)
        self.assertEqual(info.did_network, "1")
        self.fake.network_id = 2
        self.fake.features = {"fixCleanup3_4_0": False, "LendingProtocol": True, "DID": True}
        info = networks.detect(profile=self.profile("devnet"))
        self.assertEqual((info.counterparty_prefix, info.lending), (networks.PREFIX_LEGACY, True))

    def test_detect_public_without_feature_uses_configured(self):
        self.fake.network_id = 2
        self.fake.handle = (lambda orig: lambda m, p: (
            {"error": "noPermission"} if m == "feature" else orig(m, p)))(self.fake.handle)
        info = networks.detect(profile=self.profile("devnet"))
        self.assertEqual(info.counterparty_prefix, networks.PREFIX_CLEANUP)
        self.assertIn("indisponível", info.prefix_source)

    def test_detect_local_and_privada_use_env(self):
        self.fake.features = {"fixCleanup3_4_0": False, "LendingProtocol": False, "DID": False}
        info = networks.detect(profile=self.profile("local"))  # presets: feature mostra false
        self.assertEqual((info.counterparty_prefix, info.lending, info.did),
                         (networks.PREFIX_LEGACY, True, True))
        self.assertEqual(info.did_network, "standalone")
        networks.clear_cache()
        info = networks.detect(profile=self.profile(
            "local", PISTIS_COUNTERPARTY_PREFIX=networks.PREFIX_CLEANUP))
        self.assertEqual(info.counterparty_prefix, networks.PREFIX_CLEANUP)
        self.fake.network_id = 77
        info = networks.detect(profile=self.profile("privada"))
        self.assertEqual((info.did_network, info.counterparty_prefix), ("77", networks.PREFIX_LEGACY))
        networks.clear_cache()
        self.fake.features["fixCleanup3_4_0"] = True  # votado de fato: o ledger manda
        info = networks.detect(profile=self.profile("privada"))
        self.assertEqual(info.counterparty_prefix, networks.PREFIX_CLEANUP)

    def test_network_mismatch_is_an_error(self):
        self.fake.network_id = 2
        with self.assertRaises(networks.NetworkError):
            networks.detect(profile=self.profile("testnet"))
        networks.clear_cache()
        self.fake.network_id = 77
        with self.assertRaises(networks.NetworkError):  # local espera nó sem [network_id]
            networks.detect(profile=self.profile("local"))
        self.fake.network_id = None
        with self.assertRaises(networks.NetworkError):  # ausência só vale no perfil local
            networks.did_network({"build_version": "x"}, self.profile("privada"))

    def test_counterparty_prefix_without_node(self):
        self.fake.network_id = 77  # P passou a consultar o feature (revisão N09, ponto 6)
        self.assertEqual(networks.counterparty_prefix(profile=self.profile("privada")),
                         networks.PREFIX_LEGACY)
        self.server.shutdown()
        self.server.server_close()
        p = self.profile("testnet")
        self.assertEqual(networks.counterparty_prefix(profile=p), networks.PREFIX_CLEANUP)
        self.server, self.url = serve(self.fake)  # para o tearDown
        with self.assertRaises(networks.NetworkError):
            self.profile("local", PISTIS_COUNTERPARTY_PREFIX="12345678")

    def test_did_network_label_from_profile(self):
        from src.pistis.offchain.did import did_for, network_label
        self.profile("privada", PISTIS_NETWORK_ID="91")
        self.assertEqual(network_label("privada"), "91")
        self.profile("local")
        self.assertEqual(network_label("privada"), "77")
        self.assertEqual(did_for(ACCOUNT, "local"), f"did:xrpl:standalone:{ACCOUNT}")

    # --- codec ----------------------------------------------------------------------------

    def test_codec_selection(self):
        self.assertEqual(networks.configure_codec(self.profile("local")), "pistis")
        self.assertTrue(encode(VAULT_TX))
        self.assertEqual(networks.configure_codec(self.profile("testnet")), "xrpl-py")
        self.assertFalse(pistis_codec.pistis_fields_registered())
        with self.assertRaises(Exception):
            encode(VAULT_TX)
        with self.assertRaises(pistis_codec.PistisCodecNotAllowed):
            pistis_codec.register_pistis_fields(self.profile("devnet"))
        self.assertEqual(networks.configure_codec(self.profile("privada")), "pistis")
        self.assertTrue(encode(VAULT_TX))

    def test_codec_from_server_definitions(self):
        defs = load_definitions()
        fields = [[k, v] for k, v in defs["FIELDS"].items()]
        fields.append(["CampoNovo35", {"nth": 250, "type": "UInt32", "isVLEncoded": False,
                                       "isSerialized": True, "isSigningField": True}])
        self.fake.definitions = {**{k: defs[k] for k in ("TYPES", "LEDGER_ENTRY_TYPES",
                                                         "TRANSACTION_RESULTS",
                                                         "TRANSACTION_TYPES")},
                                 "FIELDS": fields, "hash": "H" * 64}
        state = sdefs.snapshot()
        try:
            self.assertEqual(networks.configure_codec(self.profile(
                "devnet", PISTIS_CODEC_FROM_SERVER="1")), "server_definitions")
            from xrpl.core.binarycodec.definitions import definitions as D
            self.assertIn("CampoNovo35", D._FIELD_INFO_MAP)
            self.assertIn("server_definitions", self.fake.calls)
        finally:
            sdefs.restore(state)
        from xrpl.core.binarycodec.definitions import definitions as D
        self.assertNotIn("CampoNovo35", D._FIELD_INFO_MAP)

    # --- taxa, LLS, submissão --------------------------------------------------------------

    def test_fee_and_last_ledger_sequence(self):
        self.fake.drops = {"base_fee": "10", "open_ledger_fee": "5000"}
        rpc = networks._default_rpc(self.url)
        self.assertEqual(networks.transaction_fee(rpc, "LoanSet", self.profile("local")), "50")
        self.assertEqual(networks.transaction_fee(rpc, "Payment", self.profile("privada")), "10")
        self.assertEqual(networks.transaction_fee(rpc, "Payment", self.profile("testnet")), "1000")
        self.fake.drops = {"base_fee": "1", "open_ledger_fee": "1"}
        self.assertEqual(networks.transaction_fee(rpc, "LoanSet", self.profile("devnet")), "5")
        self.assertEqual(networks.last_ledger_sequence(rpc, self.profile("local")), 1100)
        self.assertEqual(networks.last_ledger_sequence(rpc, self.profile("testnet")), 120)
        self.assertEqual(networks.last_ledger_sequence(
            rpc, self.profile("privada", PISTIS_LLS_MARGIN="7")), 107)

    def test_public_submit_blocked_without_flag(self):
        from src.pistis.infrastructure.ledger import Ledger
        p = self.profile("testnet")
        ledger = Ledger(self.url, p)
        with self.assertRaises(networks.PublicSubmitBlocked):
            ledger.submit({"TransactionType": "Payment"})
        self.assertNotIn("submit", self.fake.calls)
        from tests.cenarios import ledger as L
        with patch.object(L, "PROFILE", p):
            with self.assertRaises(networks.PublicSubmitBlocked):
                L.submit({"TransactionType": "Payment"}, "x")
        self.assertNotIn("submit", self.fake.calls)

    def test_ledger_waits_by_polling_on_local_profile(self):
        from src.pistis.infrastructure.ledger import Ledger
        self.fake.txs["AA" * 32] = {"validated": True, "ledger_index": 99,
                                    "meta": {"TransactionResult": "tesSUCCESS"}}
        ledger = Ledger(self.url, self.profile("local"))
        result = ledger.submit({"TransactionType": "AccountSet", "Account": ACCOUNT,
                                "Fee": "10", "Sequence": 1, "SigningPubKey": ""})
        self.assertEqual(result["meta"]["TransactionResult"], "tesSUCCESS")
        self.fake.txs.clear()  # tec não esconde
        self.fake.txs["AA" * 32] = {"validated": True, "ledger_index": 99,
                                    "meta": {"TransactionResult": "tecNO_PERMISSION"}}
        with self.assertRaisesRegex(Exception, "tecNO_PERMISSION"):
            ledger.submit({"TransactionType": "AccountSet", "Account": ACCOUNT,
                           "Fee": "10", "Sequence": 1, "SigningPubKey": ""})

    # --- faucet ----------------------------------------------------------------------------

    def test_faucet_disabled_by_default(self):
        session = Mock()
        for name in ("testnet", "devnet"):
            with self.assertRaises(faucet.FaucetDisabled):
                faucet.fund(ACCOUNT, self.profile(name), session=session)
        with self.assertRaises(faucet.FaucetDisabled):
            faucet.fund(ACCOUNT, self.profile("local", PISTIS_FAUCET="1"), session=session)
        with self.assertRaises(faucet.FaucetDisabled):  # saldo baixo, faucet desligado
            faucet.ensure_balance(ACCOUNT, 0, 10, self.profile("testnet"), session=session)
        self.assertIsNone(faucet.ensure_balance(ACCOUNT, 10, 10, self.profile("testnet"),
                                                session=session))
        session.post.assert_not_called()
        self.assertFalse(faucet.enabled(self.profile("testnet")))

    def test_faucet_enabled_hits_configured_url_only(self):
        p = self.profile("testnet", PISTIS_FAUCET="1", PISTIS_FAUCET_URL=self.url + "/accounts")
        with self.assertRaises(faucet.FaucetDisabled):  # sem PISTIS_PUBLIC_SUBMIT: nada
            faucet.fund(ACCOUNT, p)
        self.assertEqual(self.fake.faucet_requests, [])
        os.environ["PISTIS_PUBLIC_SUBMIT"] = "1"
        self.assertTrue(faucet.enabled(p))
        out = faucet.fund(ACCOUNT, p)
        self.assertEqual(out["account"]["address"], ACCOUNT)
        self.assertEqual(self.fake.faucet_requests, [{"destination": ACCOUNT}])

    # --- revisão N09: opt-in só do processo, nó conferido, prefixo, LLS e espera -------------

    def test_opt_in_from_env_files_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("PISTIS_PUBLIC_SUBMIT=1\n", encoding="utf-8")
            (root / ".env.testnet").write_text(
                "PISTIS_PUBLIC_SUBMIT=1\nPISTIS_FAUCET=1\n", encoding="utf-8")
            p = networks.load_environment("testnet", project_dir=root, force=True)
            self.assertNotIn("PISTIS_PUBLIC_SUBMIT", os.environ)
            self.assertNotIn("PISTIS_FAUCET", os.environ)
            self.assertEqual(networks.ignored_opt_ins(), ["PISTIS_FAUCET", "PISTIS_PUBLIC_SUBMIT"])
            with self.assertRaises(networks.PublicSubmitBlocked):
                networks.ensure_submit_allowed(p)
            self.assertFalse(faucet.enabled(p))
            with self.assertRaises(faucet.FaucetDisabled):
                faucet.fund(ACCOUNT, p, session=Mock())

    def test_submit_checks_the_node_actually_contacted(self):
        from src.pistis.infrastructure.ledger import Ledger
        rpc = networks._default_rpc(self.url)
        for name, node_id in (("local", 1), ("local", 2), ("privada", 2), ("privada", 0)):
            networks.clear_cache()
            self.fake.network_id = node_id
            p = self.profile(name)
            with self.assertRaises(networks.NetworkError, msg=(name, node_id)):
                networks.ensure_submit_allowed(p, rpc)
            with self.assertRaises(networks.NetworkError):
                Ledger(self.url, p).submit({"TransactionType": "Payment"})
        self.assertNotIn("submit", self.fake.calls)
        networks.clear_cache()  # nó sem network_id fora do loopback (pode ser a mainnet)
        self.fake.network_id = None
        os.environ.update({"PISTIS_NETWORK": "local",
                           "PISTIS_JSON_RPC_URL": "http://xrpl.example.invalid:5005"})
        with self.assertRaises(networks.PublicSubmitBlocked):
            networks.check_node_for_submit(lambda method: {"info": {"server_state": "full"}},
                                           networks.active_profile())
        networks.clear_cache()  # o esperado passa
        self.fake.network_id = 77
        p = self.profile("privada")
        self.assertEqual(networks.ensure_submit_allowed(p, rpc), p)
        os.environ["PISTIS_PUBLIC_SUBMIT"] = "1"  # público com opt-in ainda confere o nó
        networks.clear_cache()
        self.fake.network_id = 2
        with self.assertRaises(networks.NetworkError):
            networks.ensure_submit_allowed(self.profile("testnet"), rpc)

    def test_prefix_mismatch_and_privada_queries_feature(self):
        rpc = networks._default_rpc(self.url)
        self.fake.network_id = 77
        self.fake.features = {"fixCleanup3_4_0": True}  # votado de fato na rede P
        p = self.profile("privada")
        info = networks.detect(rpc, p, refresh=True)
        self.assertEqual(info.counterparty_prefix, networks.PREFIX_CLEANUP)
        self.assertIn("difere", networks.prefix_mismatch(info, p))
        self.assertEqual(networks.counterparty_prefix(rpc, p), networks.PREFIX_CLEANUP)
        self.fake.features = {"fixCleanup3_4_0": False}
        info = networks.detect(rpc, p, refresh=True)
        self.assertIsNone(networks.prefix_mismatch(info, p))

    def test_loanset_lls_margin_fee_floor_and_wait_timeout(self):
        rpc = networks._default_rpc(self.url)
        for name in ("privada", "testnet", "devnet"):
            p = self.profile(name)
            self.assertEqual(networks.last_ledger_sequence(rpc, p), 120)
            self.assertEqual(networks.last_ledger_sequence(rpc, p, transaction_type="LoanSet"),
                             1100)
        p = self.profile("devnet", PISTIS_LOANSET_LLS_MARGIN="300")
        self.assertEqual(networks.last_ledger_sequence(rpc, p, transaction_type="LoanSet"), 400)
        self.fake.drops = {"base_fee": "10", "open_ledger_fee": "5000"}
        p = self.profile("testnet", PISTIS_FEE_CAP_DROPS="20")
        self.assertEqual(networks.transaction_fee(rpc, "LoanSet", p), "50")  # piso = base × 5
        self.assertEqual(networks.wait_timeout(rpc, 1000, self.profile("local")), 60)
        # P: validado 99, LLS 119 -> (20 + 2) × 4 + 10 = 98 s
        self.assertEqual(networks.wait_timeout(rpc, 119, self.profile("privada")), 98)
        self.assertEqual(networks.wait_timeout(rpc, 100, self.profile("privada")), 60)
        self.assertEqual(networks.wait_timeout(rpc, 99_999, self.profile("privada")), 900)

    def test_profile_paths(self):
        self.assertEqual(networks.profile_path("tests/state.json", self.profile("local")),
                         Path("tests/state.json"))
        self.assertEqual(networks.profile_path("tests/state.json", self.profile("devnet")),
                         Path("tests/state.devnet.json"))
        self.assertEqual(networks.profile_path("logfile.jsonl", self.profile("privada")).name,
                         "logfile.privada.jsonl")

    def test_scenarios_without_extension(self):
        from tests.cenarios import cenarios as C
        self.assertIn("BL-C01", C.SEM_EXTENSAO)
        self.assertIn("P04", C.SEM_EXTENSAO)
        self.assertNotIn("A01", C.SEM_EXTENSAO)
        with patch.object(C.L, "validated_ledger", return_value={"ledger_index": 5}):
            reg = C.executar("A01", {"lending": True, "pistis_lending": False})
        self.assertEqual(reg["status"], "nao_aplicavel")
        self.assertIn("PistisLending", reg["obtido"])

    def test_codec_restores_after_server_definitions(self):
        from xrpl.core.binarycodec.definitions import definitions as D
        defs = load_definitions()
        fields = [[k, v] for k, v in defs["FIELDS"].items()]
        server = {**{k: defs[k] for k in ("TYPES", "LEDGER_ENTRY_TYPES", "TRANSACTION_RESULTS",
                                            "TRANSACTION_TYPES")}, "FIELDS": fields,
                  "hash": "FALSO"}
        server["FIELDS"].append(["CampoSoDoServidor", {"nth": 250, "isVLEncoded": False,
                                                       "isSerialized": True,
                                                       "isSigningField": True,
                                                       "type": "UInt32"}])
        self.fake.definitions = server
        os.environ["PISTIS_CODEC_FROM_SERVER"] = "1"
        self.assertEqual(networks.configure_codec(self.profile("devnet", PISTIS_CODEC_FROM_SERVER="1")),
                         "server_definitions")
        self.assertIn("CampoSoDoServidor", D._FIELD_INFO_MAP)
        self.assertEqual(networks.configure_codec(self.profile("local")), "pistis")
        self.assertNotIn("CampoSoDoServidor", D._FIELD_INFO_MAP)
        self.assertTrue(pistis_codec.pistis_fields_registered())

    def test_ambiente_funder_per_profile(self):
        from tests.cenarios import ambiente as A
        self.assertEqual(A.financiadora(self.profile("local")).papel, "genesis")
        with self.assertRaises(A.L.SetupError):
            A.financiadora(self.profile("testnet"))
        self.assertEqual(A.valor_financiamento(self.profile("devnet")), str(20_000_000))

    # --- espera ----------------------------------------------------------------------------

    def test_waiter_polling_and_expiry(self):
        rpc = networks._default_rpc(self.url)
        self.fake.txs["01" * 32] = {"validated": True, "ledger_index": 99,
                                    "meta": {"TransactionResult": "tesSUCCESS"}}
        waiter = Waiter(rpc, None, poll_s=0.01)
        out = waiter.wait([{"hash": "01" * 32, "account": ACCOUNT, "last_ledger_sequence": 120},
                           {"hash": "02" * 32, "account": ACCOUNT, "last_ledger_sequence": 98}],
                          timeout=5)
        self.assertEqual(out["01" * 32]["status"], "validated")
        self.assertEqual(out["02" * 32]["status"], "expired")
        self.assertEqual(waiter.last_method, "poll")

    def test_waiter_falls_back_when_ws_unreachable(self):
        rpc = networks._default_rpc(self.url)
        self.fake.txs["03" * 32] = {"validated": True, "ledger_index": 99,
                                    "meta": {"TransactionResult": "tesSUCCESS"}}
        waiter = Waiter(rpc, "ws://127.0.0.1:1", poll_s=0.01, ws_open_timeout=0.5)
        out = waiter.wait([{"hash": "03" * 32, "account": ACCOUNT, "last_ledger_sequence": 120}],
                          timeout=5)
        self.assertEqual((out["03" * 32]["status"], waiter.last_method), ("validated", "ws->poll"))
        self.assertTrue(waiter.last_ws_error)

    def test_waiter_websocket(self):
        from websockets.sync.server import serve as ws_serve
        tx_hash = "04" * 32
        subscribed = []

        def handler(ws):
            msg = json.loads(ws.recv())
            subscribed.append(msg)
            ws.send(json.dumps({"id": msg["id"], "status": "success", "result": {}}))
            ws.send(json.dumps({"type": "ledgerClosed", "ledger_index": 100}))
            self.fake.txs[tx_hash] = {"validated": True, "ledger_index": 101,
                                      "meta": {"TransactionResult": "tesSUCCESS"}}
            ws.send(json.dumps({"type": "transaction", "validated": True, "hash": tx_hash,
                                "ledger_index": 101, "engine_result": "tesSUCCESS"}))
            try:
                ws.recv(timeout=2)
            except Exception:  # noqa: BLE001
                pass

        with ws_serve(handler, "127.0.0.1", 0) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            port = server.socket.getsockname()[1]
            waiter = Waiter(networks._default_rpc(self.url), f"ws://127.0.0.1:{port}",
                            poll_s=0.01)
            out = waiter.wait([{"hash": tx_hash, "account": ACCOUNT,
                                "last_ledger_sequence": 120}], timeout=5)
            server.shutdown()
        self.assertEqual((out[tx_hash]["status"], waiter.last_method), ("validated", "ws"))
        self.assertEqual(subscribed[0]["accounts"], [ACCOUNT])
        self.assertIn("ledger", subscribed[0]["streams"])

    # --- check_definitions ----------------------------------------------------------------

    def test_check_definitions_reports_divergences(self):
        from tests.redes import check_definitions as CD
        client = CD.client_definitions(with_pistis=False)
        fields = dict(client["FIELDS"])
        fields["Counterparty"] = {**fields["Counterparty"], "nth": 99}  # código divergente
        fields["ProposalID"] = {**fields["DomainID"], "nth": 42}  # colide com BorrowerDomainID
        server = {"TYPES": client["TYPES"], "FIELDS": [[k, v] for k, v in fields.items()],
                  "LEDGER_ENTRY_TYPES": client["LEDGER_ENTRY_TYPES"],
                  "TRANSACTION_RESULTS": {**client["TRANSACTION_RESULTS"], "tecNOVO": 250},
                  "TRANSACTION_TYPES": client["TRANSACTION_TYPES"],
                  "TRANSACTION_FORMATS": {"LoanSet": [{"name": "Counterparty", "optionality": 0}]},
                  "TRANSACTION_FLAGS": {}, "LEDGER_ENTRY_FORMATS": {}, "hash": "X"}
        self.fake.network_id = 2
        self.fake.definitions = server
        targets = [("falso", self.url, "xrpl-py")]
        report = CD.build_report(targets, CD.collect(targets))["falso"]
        self.assertEqual([d["campo"] for d in report["campos_de_interesse"]["divergentes"]],
                         ["Counterparty"])
        self.assertEqual(report["resumo"]["pistis_colide"], ["BorrowerDomainID"])
        self.assertIn("tecNOVO", [x["nome"] for x in report["codigos_TER"]["so_servidor"]])
        with self.assertRaises(ValueError):  # somente leitura
            CD.rpc(self.url, "submit")
        with self.assertRaises(ValueError):  # host fora da lista
            CD.rpc("https://example.com:51234", "server_info")


if __name__ == "__main__":
    unittest.main()
