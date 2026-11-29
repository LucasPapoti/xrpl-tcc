"""Testes do fluxo off-chain integrado (N05): ``src/pistis/offchain/flow.py``.

Rodar: python -m unittest tests.offchain.test_flow -v

- ``FluxoSemNoTest``: ledger falso (DIDs) + ``rpc`` falso (Credential e ledger) e
  ``ContentStore``; inclui a aplicação (``src/pistis/application/offchain.py``) com o
  registro trocado por um falso. Não precisa de nó nem de IPFS.
- ``FluxoComNoTest``: nó local e kubo; emissão com URI no IPFS, aceite, DIDs, VP e
  verificação do Loan Broker no ledger validado, inclusive pelo script
  ``tests/loan_broker/prepare_loan.py`` (canal da VP por arquivo). Sem nó ou IPFS
  aparece como *skip*; ``PISTIS_REQUIRE_NODE=1``/``PISTIS_REQUIRE_IPFS=1`` viram erro.
  Limpeza: Credentials revogadas, DIDs apagados e pins novos desfeitos.
- ``ScriptsComNoTest`` (revisão N05): os ``main()`` dos scripts manuais (emissão, aceite,
  desafio, VP, verificação e assinatura, contra-assinatura e consulta do Depositante)
  num ambiente próprio, com estado, arquivos da VP e logs em pasta temporária.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from nacl.exceptions import CryptoError
from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from src.pistis.offchain import (
    LSF_ACCEPTED, ContentStore, DIDIntegrityError, Identity, IpfsStore, RpcLedger,
    XrplDIDRegistry, create_presentation, decrypt_from_holder, did_for, digest_multibase,
    resolve_methodology_with_metadata,
)
from src.pistis.offchain.did_xrpl import check_digest_multibase
from src.pistis.offchain.flow import (
    broker_check, broker_verify, credential_uri, ensure_did, ensure_issuer_did,
    holder_key_from_public_key, holder_presentation, new_challenge, prepare_issuance,
    read_credential,
)
from src.pistis.offchain.ipfs import ipfs_up
from src.pistis.offchain.vc import VerificationError, canonical, xrpl_expiration
from tests.offchain.apoio import METHODOLOGY, TrackingStore
from tests.offchain.test_did_xrpl import FakeLedger, MutableStore, node_status

API = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
REQUIRE_IPFS = os.getenv("PISTIS_REQUIRE_IPFS") == "1"
REQUIRE_NODE = os.getenv("PISTIS_REQUIRE_NODE") == "1"
CTYPE = "PISTIS:CREDIT-ELIG:B:v1"
VAULT = "AB" * 32
CLAIMS = {"riskClass": "B", "recommendedLimit": {"value": "987654", "currency": "XRP"},
          "maxTermDays": 180, "assessmentDate": "2026-11-20"}


def party(network="standalone"):
    wallet = Wallet.create(CryptoAlgorithm.ED25519)
    return wallet, Identity.from_seed(wallet.seed, network)


class LedgerRpc:
    """``rpc`` falso: ledger validado e ``ledger_entry`` de Credential a partir de um dict."""

    def __init__(self):
        self.credentials = {}
        self.entries = {}
        self.ledger_index = 700

    def add(self, issuer, subject, uri_hex, expiration, flags=LSF_ACCEPTED, ctype=CTYPE):
        key = (subject, issuer, ctype.encode().hex().upper())
        self.credentials[key] = {"LedgerEntryType": "Credential", "Issuer": issuer,
                                 "Subject": subject, "CredentialType": key[2], "Flags": flags,
                                 "URI": uri_hex, "Expiration": expiration}
        return self.credentials[key]

    def vault(self, vault_id, pairs, borrower_domain=True):
        """Vault com domínio de Tomadores ``pairs`` [(issuer, tipo)], na ordem persistida."""
        domain_id = "DD" * 32
        self.entries[domain_id] = {"LedgerEntryType": "PermissionedDomain", "AcceptedCredentials": [
            {"Credential": {"Issuer": i, "CredentialType": t.encode().hex().upper()}}
            for i, t in pairs]}
        self.entries[vault_id] = {"LedgerEntryType": "Vault",
                                  **({"BorrowerDomainID": domain_id} if borrower_domain else {})}

    def __call__(self, method, **params):
        if method == "ledger":
            return {"ledger": {"ledger_index": str(self.ledger_index), "close_time": 849000000}}
        if method == "ledger_entry" and "index" in params:
            node = self.entries.get(params["index"])
            return {"node": node} if node else {"error": "entryNotFound"}
        if method == "ledger_entry" and "credential" in params:
            c = params["credential"]
            node = self.credentials.get((c["subject"], c["issuer"], c["credential_type"]))
            if node is None:
                return {"error": "entryNotFound"}
            return {"node": node, "index": "CD" * 32, "ledger_index": self.ledger_index,
                    "ledger_hash": "EF" * 32, "validated": True}
        return {"error": "unknownCmd"}


class FluxoSemNoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(Path(self.tmp.name) / "cas")
        self.ledger = FakeLedger()
        self.registry = XrplDIDRegistry(self.ledger, self.store, "standalone")
        self.rpc = LedgerRpc()
        (self.iw, self.issuer), (self.bw, self.borrower), (self.ow, self.other) = (
            party() for _ in range(3))

    def emitir(self):
        did = ensure_issuer_did(self.registry, self.issuer, self.iw, METHODOLOGY)
        out = prepare_issuance(self.store, self.issuer, self.borrower.did,
                               self.borrower.signing_key.verify_key, CTYPE,
                               {**CLAIMS, "methodology": did["methodology_uri"]})
        node = self.rpc.add(self.iw.address, self.bw.address, out["fields"]["URI"],
                            out["fields"]["Expiration"])
        ensure_did(self.registry, self.borrower, self.bw)
        return did, out, node

    def test_digest_multibase(self):
        data = canonical(METHODOLOGY)
        value = digest_multibase(data)
        self.assertTrue(value.startswith("zQm"))  # base58btc de 0x12 0x20 + sha256
        self.assertTrue(check_digest_multibase(data, value))
        self.assertFalse(check_digest_multibase(data + b" ", value))
        for bad in ("", "uABC", "z1111", None):
            with self.assertRaises(DIDIntegrityError):
                check_digest_multibase(data, bad)

    def test_ensure_did_idempotent(self):
        first = ensure_did(self.registry, self.borrower, self.bw)
        self.assertTrue(first["publicado"])
        n = len(self.ledger.txs)
        self.assertFalse(ensure_did(self.registry, self.borrower, self.bw)["publicado"])
        self.assertEqual(len(self.ledger.txs), n)  # nenhuma transação
        changed = ensure_did(self.registry, self.borrower, self.bw, methodology="ipfs://x")
        self.assertTrue(changed["publicado"])

    def test_ensure_did_republishes_broken_document(self):
        store = MutableStore()
        registry = XrplDIDRegistry(self.ledger, store, "standalone")
        out = ensure_did(registry, self.borrower, self.bw)
        store.data[out["uri"]] = b"{}"
        again = ensure_did(registry, self.borrower, self.bw)
        self.assertTrue(again["publicado"])
        self.assertIn("republicado", again["motivo"])
        self.assertEqual(registry.resolve(self.borrower.did), self.borrower.did_document())

    def test_issuer_did_with_methodology_digest(self):
        did = ensure_issuer_did(self.registry, self.issuer, self.iw, METHODOLOGY)
        service = self.registry.resolve(self.issuer.did)["service"][0]
        self.assertEqual(service["serviceEndpoint"], did["methodology_uri"])
        self.assertEqual(service["digestMultibase"], did["methodology_digest"])
        meta = resolve_methodology_with_metadata(self.registry, self.issuer.did)
        self.assertEqual(meta["document"], METHODOLOGY)
        self.assertTrue(meta["digest_conferido"])
        # metodologia trocada num armazenamento mutável: o digestMultibase barra
        store = MutableStore()
        registry = XrplDIDRegistry(FakeLedger(), store, "standalone")
        did2 = ensure_issuer_did(registry, self.issuer, self.iw, METHODOLOGY)
        store.data[did2["methodology_uri"]] = canonical({**METHODOLOGY, "version": "9"})
        with self.assertRaisesRegex(DIDIntegrityError, "digestMultibase"):
            resolve_methodology_with_metadata(registry, self.issuer.did)

    def test_prepare_issuance_fields(self):
        _, out, node = self.emitir()
        self.assertEqual(bytes.fromhex(out["fields"]["URI"]).decode(), out["uri"])
        self.assertEqual(out["fields"]["Expiration"], xrpl_expiration(out["vc"]))
        self.assertEqual(credential_uri(node), out["uri"])
        vc, _ = read_credential(self.store, node, self.borrower)
        self.assertEqual(vc, out["vc"])
        with self.assertRaises(CryptoError):
            read_credential(self.store, node, self.other)
        with self.assertRaisesRegex(VerificationError, "sem URI"):
            credential_uri({"LedgerEntryType": "Credential"})

    def test_holder_key_from_public_key(self):
        key = holder_key_from_public_key(self.bw.public_key)
        self.assertEqual(key.encode(), self.borrower.signing_key.verify_key.encode())
        with self.assertRaises(ValueError):
            holder_key_from_public_key(Wallet.create(CryptoAlgorithm.SECP256K1).public_key)

    def test_broker_verify_accepts_and_records_trail(self):
        did, _, node = self.emitir()
        ch = new_challenge()
        vp, uri = holder_presentation(self.store, node, self.borrower, ch, VAULT)
        out = broker_verify(vp, self.registry, ch, VAULT, self.rpc)
        self.assertTrue(out["aceita"])
        self.assertEqual(out["credentialSubject"]["riskClass"], "B")
        self.assertEqual(out["ledger_index"], 700)
        self.assertEqual(out["did_emissor"]["did"], self.issuer.did)
        self.assertEqual(out["did_titular"]["did"], self.borrower.did)
        self.assertEqual(out["metodologia"]["uri"], did["methodology_uri"])
        self.assertTrue(out["metodologia"]["digest_conferido"])
        self.assertEqual(out["domain"], VAULT)

    def test_broker_rejections(self):
        did, out, node = self.emitir()
        ch = new_challenge()
        vc = out["vc"]
        casos = {
            "domain": (create_presentation(vc, self.borrower, ch, "CD" * 32), "domínio"),
            "challenge": (create_presentation(vc, self.borrower, "x" * 32, VAULT), "desafio"),
            "outra_conta": (None, "titular da VP difere"),
        }
        ensure_did(self.registry, self.other, self.ow)
        casos["outra_conta"] = (create_presentation(vc, self.other, ch, VAULT),
                                "titular da VP difere")
        for nome, (vp, msg) in casos.items():
            with self.subTest(nome=nome):
                r = broker_check(vp, self.registry, ch, VAULT, self.rpc)
                self.assertFalse(r["aceita"])
                self.assertIn(msg, r["motivo"])
        # DID do Emissor apagado: a VP deixa de verificar (P05)
        vp = create_presentation(vc, self.borrower, ch, VAULT)
        self.registry.deactivate(self.iw)
        r = broker_check(vp, self.registry, ch, VAULT, self.rpc)
        self.assertFalse(r["aceita"])
        self.assertEqual(r["causa"], "DIDNotFound")

    def test_broker_binds_vp_to_loanset(self):
        """Revisão N05, ponto 2: titular = Counterparty e par da VC no domínio do Vault."""
        _, _, node = self.emitir()
        ch = new_challenge()
        vp, _ = holder_presentation(self.store, node, self.borrower, ch, VAULT)
        terms = {"PrincipalRequested": "100000000", "PaymentInterval": 86400, "PaymentTotal": 1}

        def check(**kw):
            return broker_check(vp, self.registry, ch, VAULT, self.rpc, **kw)
        r = check(counterparty=self.ow.address)
        self.assertFalse(r["aceita"])
        self.assertIn("Counterparty", r["motivo"])
        self.assertFalse(check(check_vault_policy=True)["aceita"])  # Vault ausente
        self.rpc.vault(VAULT, [(self.iw.address, CTYPE)], borrower_domain=False)
        self.assertIn("sem BorrowerDomainID", check(check_vault_policy=True)["motivo"])
        self.rpc.vault(VAULT, [(self.ow.address, CTYPE)])
        self.assertIn("fora do domínio", check(check_vault_policy=True)["motivo"])
        # o Tomador tem credencial válida de um par anterior: o Loan gravaria esse par
        self.rpc.vault(VAULT, [(self.ow.address, CTYPE), (self.iw.address, CTYPE)])
        self.rpc.add(self.ow.address, self.bw.address, "", None)
        self.assertIn("par anterior", check(check_vault_policy=True)["motivo"])
        # ... mas não se essa credencial não foi aceita
        self.rpc.add(self.ow.address, self.bw.address, "", None, flags=0)
        ok = check(counterparty=self.bw.address, check_vault_policy=True, terms=terms)
        self.assertTrue(ok["aceita"], ok.get("motivo"))
        self.assertEqual(ok["Counterparty"], self.bw.address)
        self.assertEqual(ok["politica_do_Vault"]["posicao_no_dominio"], 1)
        self.assertEqual(ok["politica_do_Vault"]["par_que_o_Loan_registrara"]["Issuer"],
                         self.iw.address)
        self.assertTrue(ok["clausulas"]["conforme"])
        # cláusulas fora da avaliação da VC (limite 987654 XRP, prazo 180 dias)
        acima = dict(terms, PrincipalRequested=str(987655 * 1_000_000))
        self.assertIn("limite", check(terms=acima)["motivo"])
        longo = dict(terms, PaymentTotal=181)
        self.assertIn("prazo", check(terms=longo)["motivo"])

    def test_consumed_challenges(self):
        from tests.utils import offchain as script_off
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usados.json"
            self.assertFalse(script_off.challenge_used("abc", path))
            script_off.consume_challenge("abc", path)
            script_off.consume_challenge("abc", path)
            self.assertTrue(script_off.challenge_used("abc", path))
            self.assertFalse(script_off.challenge_used("abd", path))
            self.assertNotIn("abc", path.read_text(encoding="utf-8"))  # só o sha256

    def test_holder_key_from_account_tx(self):
        from tests.utils import offchain as script_off
        holder = Wallet.create(CryptoAlgorithm.ED25519)
        other = Wallet.create(CryptoAlgorithm.ED25519)
        txs = [{"tx_json": {"Account": holder.address, "SigningPubKey": other.public_key}},
               {"tx_json": {"Account": "rOutra", "SigningPubKey": holder.public_key}},
               {"tx_json": {"Account": holder.address, "SigningPubKey": holder.public_key}}]
        rpc = Mock(return_value={"transactions": txs})
        key = script_off.holder_key_from_account_tx(holder.address, rpc)
        self.assertEqual(bytes(key).hex().upper(), holder.public_key[2:])
        rpc = Mock(return_value={"transactions": txs[:2]})  # só RegularKey/outra conta
        self.assertIsNone(script_off.holder_key_from_account_tx(holder.address, rpc))

    def test_holder_key_must_match_subject(self):
        key = holder_key_from_public_key(self.bw.public_key, expected_address=self.bw.address)
        self.assertEqual(key.encode(), self.borrower.signing_key.verify_key.encode())
        with self.assertRaisesRegex(ValueError, "não é da conta"):
            holder_key_from_public_key(self.bw.public_key, expected_address=self.ow.address)
        from tests.utils.offchain import holder_verify_key
        with patch.dict(os.environ, {"BORROWER_PUBLIC_KEY": self.bw.public_key}):
            with self.assertRaisesRegex(ValueError, "não é da conta"):
                holder_verify_key(self.registry, self.ow.address)  # sem DID: cai no .env
            self.assertEqual(holder_verify_key(self.registry, self.bw.address).encode(),
                             key.encode())

    def test_consult_policy_default_registry_without_env(self):
        """Revisão N05, ponto 1: sem PISTIS_STORE/PISTIS_CAS_ROOT a consulta não quebra."""
        from tests.depositante import consult_policy
        from tests.utils import offchain as script_off
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("PISTIS_STORE", "PISTIS_CAS_ROOT", "PISTIS_NETWORK_ID")}
        clean["PISTIS_NETWORK"] = "local"  # N09: o server_info falso não tem network_id
        with patch.dict(os.environ, clean, clear=True), \
                patch.object(consult_policy, "rpc", return_value={"info": {}}):
            reg = consult_policy.default_registry()
        self.assertIsInstance(reg.store, ContentStore)
        self.assertEqual(Path(reg.store.root), script_off.DEFAULT_CAS_ROOT)
        self.assertEqual(reg.network, "standalone")
        # PISTIS_CAS_ROOT relativo: resolvido a partir da raiz do projeto
        with patch.dict(os.environ, {**clean, "PISTIS_CAS_ROOT": "x/cas"}, clear=True):
            self.assertEqual(Path(script_off.store().root),
                             script_off.PROJECT_DIR / "x" / "cas")
        # sem registro (nó/armazenamento indisponível), o main degrada em vez de abortar
        import contextlib
        import io
        out = io.StringIO()
        with patch.object(consult_policy, "default_registry", side_effect=ValueError("x")), \
                patch.object(consult_policy, "consult_policy",
                             return_value={"dids_e_metodologias": {"fonte": "-"}}), \
                patch.object(consult_policy, "VAULT_ID", VAULT), \
                patch("tests.utils.common.TEST_LOG_ROOT", Path(self.tmp.name)), \
                contextlib.redirect_stdout(out):
            consult_policy.main()
        self.assertIn("DIDs não consultados: ValueError", out.getvalue())

    def test_methodology_claim_must_match_did(self):
        ensure_issuer_did(self.registry, self.issuer, self.iw, METHODOLOGY)
        out = prepare_issuance(self.store, self.issuer, self.borrower.did,
                               self.borrower.signing_key.verify_key, CTYPE,
                               {**CLAIMS, "methodology": "https://outra.example/m"})
        node = self.rpc.add(self.iw.address, self.bw.address, out["fields"]["URI"],
                            out["fields"]["Expiration"])
        ensure_did(self.registry, self.borrower, self.bw)
        ch = new_challenge()
        vp, _ = holder_presentation(self.store, node, self.borrower, ch, VAULT)
        r = broker_check(vp, self.registry, ch, VAULT, self.rpc)
        self.assertFalse(r["aceita"])
        self.assertIn("metodologia", r["motivo"])
        self.assertTrue(broker_check(vp, self.registry, ch, VAULT, self.rpc,
                                     require_methodology_match=False)["aceita"])

    def test_application_offchain_issue_and_accept(self):
        from src.pistis.application import offchain
        from src.pistis.application.common import Context
        from src.pistis.infrastructure.storage.json_store import JsonStore
        from src.pistis.web import api
        root = Path(self.tmp.name)
        wallets = {"credential_issuer": self.iw, "borrower": self.bw,
                   "loan_broker": Wallet.create(), "depositor": Wallet.create()}
        rules = root / "rules.json"
        JsonStore(rules).write({role: {"issuers": [{"address": self.iw.address,
                                                    "credentialTypes": [CTYPE]}]}
                                for role in ("depositor", "borrower")})
        sent = []
        ledger = Mock()
        ledger.send.side_effect = lambda tx, w: sent.append(tx) or {
            "hash": "A" * 64, "meta": {"TransactionResult": "tesSUCCESS", "AffectedNodes": []}}
        ctx = Context(ledger, JsonStore(root / "state.json"), JsonStore(root / "pending.json"),
                      rules, log_root=root / "application")
        ctx.wallet = lambda role: wallets[role]
        with patch.object(offchain, "registry", return_value=self.registry):
            req = api.execute("borrower", "request_credential", {}, ctx)["request"]
            res = api.execute("credential-issuer", "issue_credential",
                              {"request_id": req["id"], "offchain": "1"}, ctx)
            tx = sent[-1]
            self.assertEqual(tx["TransactionType"], "CredentialCreate")
            uri = bytes.fromhex(tx["URI"]).decode()
            self.assertEqual(res["offchain"]["uri"], uri)
            vc = decrypt_from_holder(self.store.get(uri), self.borrower.signing_key)
            self.assertEqual(tx["Expiration"], xrpl_expiration(vc))
            self.assertEqual(vc["issuer"], self.issuer.did)
            self.assertIsNotNone(self.ledger.did_entry(self.iw.address))  # DID do Emissor
            # sem a opção (ou com sem_uri), o comportamento antigo
            req2 = api.execute("borrower", "request_credential",
                               {"credential_type": "PISTIS:CREDIT-ELIG:A:v1"}, ctx)["request"]
            api.execute("credential-issuer", "issue_credential",
                        {"request_id": req2["id"], "offchain": "1", "sem_uri": "1"}, ctx)
            self.assertNotIn("URI", sent[-1])
            api.execute("borrower", "accept_credential",
                        {"issuer": self.iw.address, "offchain": "1"}, ctx)
            self.assertIsNotNone(self.ledger.did_entry(self.bw.address))  # DID do Tomador


class FluxoComNoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ok, info = node_status()
        if not ok:
            if REQUIRE_NODE:
                raise AssertionError(f"PISTIS_REQUIRE_NODE=1, mas {info}")
            raise unittest.SkipTest(info)
        if not ipfs_up(API):
            if REQUIRE_IPFS:
                raise AssertionError(f"PISTIS_REQUIRE_IPFS=1, mas o kubo não responde em {API}")
            raise unittest.SkipTest(f"kubo indisponível em {API}")
        from src.pistis.offchain.did import network_from_server_info
        from tests.cenarios import ambiente as A
        from tests.cenarios import ledger as L
        from tests.utils.common import rpc
        cls.A, cls.L, cls.rpc = A, L, staticmethod(rpc)
        cls.network = network_from_server_info(info)
        cls.store = TrackingStore(IpfsStore(API))
        cls.registry = XrplDIDRegistry(RpcLedger(rpc, L.send), cls.store, cls.network)
        cls.contas = {p: A.nova_conta(p) for p in ("emissor", "tomador")}
        cls.emitida = False
        try:
            A.financiar(list(cls.contas.values()), [])
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        erros = []
        if cls.emitida:
            try:
                cls.A.revogar(cls.contas["emissor"], cls.contas["tomador"], CTYPE, "limpeza")
            except Exception as exc:  # noqa: BLE001
                erros.append(repr(exc))
        for conta in cls.contas.values():
            try:
                if cls.registry.ledger.did_entry(conta.address) is not None:
                    cls.registry.deactivate(conta.wallet)
            except Exception as exc:  # noqa: BLE001
                erros.append(repr(exc))
        cls.store.cleanup()
        if erros:
            raise AssertionError(f"limpeza incompleta: {erros}")

    def test_full_flow_on_ledger_and_ipfs(self):
        A, L = self.A, self.L
        e, t = self.contas["emissor"], self.contas["tomador"]
        issuer = Identity.from_seed(e.seed, self.network)
        holder = Identity.from_seed(t.seed, self.network)
        did = ensure_issuer_did(self.registry, issuer, e.wallet, METHODOLOGY)
        self.assertTrue(did["methodology_uri"].startswith("ipfs://"))
        out = prepare_issuance(self.store, issuer, holder.did, holder.signing_key.verify_key,
                               CTYPE, {**CLAIMS, "methodology": did["methodology_uri"]})
        self.assertTrue(out["uri"].startswith("ipfs://"))
        rec = A.emitir(e, t, CTYPE, "CredentialCreate (URI)",
                       expiration=out["fields"]["Expiration"], uri_hex=out["fields"]["URI"])
        self.assertEqual(rec["result"], "tesSUCCESS")
        type(self).emitida = True
        self.assertEqual(A.aceitar(t, e, CTYPE)["result"], "tesSUCCESS")
        self.assertTrue(ensure_did(self.registry, holder, t.wallet)["publicado"])
        node = self.rpc("ledger_entry", credential={
            "subject": t.address, "issuer": e.address,
            "credential_type": CTYPE.encode().hex().upper()}, ledger_index="validated")["node"]
        self.assertEqual(credential_uri(node), out["uri"])
        self.assertEqual(node["Expiration"], xrpl_expiration(out["vc"]))
        # leitura só pelo ledger e por outra instância do IPFS
        fresh = XrplDIDRegistry(RpcLedger(self.rpc, L.send), IpfsStore(API), self.network)
        ch = new_challenge()
        vp, _ = holder_presentation(IpfsStore(API), node, holder, ch, VAULT)
        v = broker_verify(vp, fresh, ch, VAULT, self.rpc)
        self.assertTrue(v["aceita"])
        self.assertEqual(v["did_emissor"]["ledger_index"], v["ledger_index"])
        self.assertEqual(v["did_titular"]["ledger_index"], v["ledger_index"])
        self.assertTrue(v["metodologia"]["digest_conferido"])
        # o canal da VP dos scripts (main() de cada um) é exercitado em ScriptsComNoTest


class ScriptsComNoTest(unittest.TestCase):
    """Revisão N05, ponto 4: os ``main()`` dos scripts manuais contra o nó local e o kubo.

    Ambiente próprio (``tests.cenarios.ambiente.montar``: domínios, Vault com
    ``BorrowerDomainID``, LoanBroker, cobertura e depósito), com as seeds no ambiente
    (``patch.dict(os.environ)``) e ``STATE_FILE``, ``PENDING_LOAN_FILE``, os arquivos da VP
    e os logs em pasta temporária: o ``tests/state.json`` e os ``logfile.jsonl`` reais não
    mudam. Roteiro: ``issue_credential`` → ``accept_credential`` → ``prepare_loan
    --desafio`` → ``present_credential`` → ``prepare_loan`` → ``sign_submit_loan`` →
    ``consult_policy``. Limpeza: ``LoanPay``/``LoanDelete``, ``CredentialDelete``,
    ``DIDDelete`` e os pins novos desfeitos.
    """

    @classmethod
    def setUpClass(cls):
        ok, info = node_status()
        if not ok:
            if REQUIRE_NODE:
                raise AssertionError(f"PISTIS_REQUIRE_NODE=1, mas {info}")
            raise unittest.SkipTest(info)
        if not ipfs_up(API):
            if REQUIRE_IPFS:
                raise AssertionError(f"PISTIS_REQUIRE_IPFS=1, mas o kubo não responde em {API}")
            raise unittest.SkipTest(f"kubo indisponível em {API}")
        from src.pistis.offchain.did import network_from_server_info
        from tests.cenarios import ambiente as A
        from tests.cenarios import ledger as L
        from tests.utils.common import rpc
        cls.A, cls.L = A, L
        cls.store = TrackingStore(IpfsStore(API))
        cls.registry = XrplDIDRegistry(RpcLedger(rpc, L.send), cls.store,
                                       network_from_server_info(info))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.loan_id = None
        cls.env = None
        try:
            cls.env = A.montar("N05-scripts", extras=("tomador",))
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        erros = []
        env = cls.env
        if env is not None:
            t = env.extras["tomador"]
            steps = []
            if cls.loan_id:
                steps += [lambda: cls.A.pagar(t, cls.loan_id, "LoanPay (limpeza)"),
                          lambda: cls.A.excluir(t, cls.loan_id, "LoanDelete (limpeza)")]
            steps.append(lambda: cls.A.revogar(env.emissor, t, cls.A.CRED_B, "limpeza")
                         if cls.A.credenciais_de(t) else None)
            for step in steps:
                try:
                    step()
                except Exception as exc:  # noqa: BLE001
                    erros.append(repr(exc))
            for conta in (env.emissor, t):
                try:
                    if cls.registry.ledger.did_entry(conta.address) is not None:
                        cls.registry.deactivate(conta.wallet)
                except Exception as exc:  # noqa: BLE001
                    erros.append(repr(exc))
        cls.store.cleanup()
        cls.tmp.cleanup()
        if erros:
            raise AssertionError(f"limpeza incompleta: {erros}")

    def test_manual_scripts_end_to_end(self):
        import contextlib
        import io
        from tests.depositante import consult_policy
        from tests.emissor_de_credenciais import issue_credential
        from tests.loan_broker import prepare_loan
        from tests.tomador import accept_credential, present_credential, sign_submit_loan
        from tests.utils import common
        from tests.utils import offchain as script_off
        env, A = self.env, self.A
        t = env.extras["tomador"]
        root = Path(self.tmp.name)
        state = root / "state.json"
        state.write_text(json.dumps({"vault_id": env.vault_id,
                                     "loan_broker_id": env.loan_broker_id}), encoding="utf-8")
        pending = root / "pending_loan_set.json"
        vp_files = {"VP_CHALLENGE_FILE": root / "vp_challenge.json", "VP_FILE": root / "vp.json",
                    "USED_CHALLENGES_FILE": root / "vp_challenges_used.json"}
        seeds = {"ISSUER_SEED": env.emissor.seed, "BORROWER_SEED": t.seed,
                 "LOAN_BROKER_SEED": env.broker.seed,
                 "BORROWER_PUBLIC_KEY": t.wallet.public_key}  # só em memória
        out = io.StringIO()
        with patch.dict(os.environ, seeds), \
                patch.object(common, "STATE_FILE", state), \
                patch.object(common, "TEST_LOG_ROOT", root / "logs"), \
                patch.object(prepare_loan, "PENDING_LOAN_FILE", pending), \
                patch.object(sign_submit_loan, "PENDING_LOAN_FILE", pending), \
                patch.multiple(script_off, **vp_files), \
                patch.object(script_off, "store", return_value=self.store), \
                patch.object(issue_credential, "CREDENTIAL_TYPE", A.CRED_B), \
                patch.object(accept_credential, "CREDENTIAL_TYPE", A.CRED_B), \
                patch.object(present_credential, "CREDENTIAL_TYPE", A.CRED_B), \
                contextlib.redirect_stdout(out):
            issue_credential.main([])  # DID do Emissor, VC cifrada (chave do .env), URI
            accept_credential.main([])  # CredentialAccept + DID do Tomador
            prepare_loan.main(["--desafio"])
            present_credential.main()
            self.assertTrue(vp_files["VP_FILE"].exists())
            copia = {k: vp_files[k].read_text(encoding="utf-8")
                     for k in ("VP_CHALLENGE_FILE", "VP_FILE")}
            prepare_loan.main([])  # verifica a VP (Counterparty, domínio, cláusulas) e assina
            self.assertFalse(vp_files["VP_CHALLENGE_FILE"].exists())  # desafio de uso único
            self.assertFalse(vp_files["VP_FILE"].exists())  # VC em claro não fica no disco
            # N09 (revisão N05, ponto 8): a mesma VP com o mesmo desafio, depois do uso
            for k, texto in copia.items():
                vp_files[k].write_text(texto, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "já consumido"):
                prepare_loan.verify_borrower(env.vault_id, t.address)
            for k in copia:
                vp_files[k].unlink()
            sign_submit_loan.main()
            type(self).loan_id = json.loads(state.read_text(encoding="utf-8"))["loan_id"]
            # VP de quem não é o Counterparty da proposta: recusada antes de assinar
            prepare_loan.main(["--desafio"])
            present_credential.main()
            with self.assertRaisesRegex(ValueError, "não é do Tomador"):
                prepare_loan.verify_borrower(env.vault_id, env.emissor.address)
            mark = len(out.getvalue())
            consult_policy.main()
            consulta = json.loads(out.getvalue()[mark:])
        texto = out.getvalue()
        self.assertIn("VC cifrada para o titular: ipfs://", texto)
        self.assertIn("VP aceita no ledger", texto)
        loan = A.loan_publico(self.loan_id)
        self.assertEqual(loan["Borrower"], t.address)
        self.assertEqual(loan["CredentialIssuer"], env.emissor.address)
        self.assertEqual(loan["CredentialType_texto"], A.CRED_B)
        credencial = self.L.rpc("ledger_entry", credential={
            "subject": t.address, "issuer": env.emissor.address,
            "credential_type": A.CRED_B.encode().hex().upper()}, ledger_index="validated")["node"]
        self.assertTrue(credential_uri(credencial).startswith("ipfs://"))
        dids = consulta["dids_e_metodologias"]
        self.assertIn("XLS-40", dids["fonte"])
        emissor = next(e for e in dids["emissores"] if e["Issuer"] == env.emissor.address)
        self.assertTrue(emissor["resolvido"])
        self.assertTrue(emissor["metodologia_digest_conferido"])
        self.assertTrue((root / "logs" / "tomador" / "logfile.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
