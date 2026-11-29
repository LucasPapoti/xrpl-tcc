"""Testes do XrplDIDRegistry (N04): did:xrpl no ledger (XLS-40) com o documento no IPFS.

Rodar: python -m unittest tests.offchain.test_did_xrpl -v

- ``DIDXrplSemNoTest``: ledger falso (dicionário com a semântica do DIDSet/DIDDelete)
  e ``ContentStore``/loja mutável; não precisam de nó XRPL nem de IPFS.
- ``DIDXrplComNoTest``: nó local (``PISTIS_JSON_RPC_URL``, só 127.0.0.1/localhost) com
  o amendment DID e o kubo em ``IPFS_API``. Sem um dos dois a classe aparece como
  *skip*; com ``PISTIS_REQUIRE_NODE=1``/``PISTIS_REQUIRE_IPFS=1`` a ausência vira erro,
  para que nenhum teste passe pulado. Os DIDs criados são apagados (``DIDDelete``),
  as Credentials revogadas e os pins novos desfeitos no ``tearDownClass``; as contas
  financiadas ficam no ledger local (descartável).
"""

import functools
import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from src.pistis.offchain import (
    LSF_ACCEPTED, ContentStore, DIDIntegrityError, DIDNotFound, DIDPublishError,
    DIDResolutionError, Identity, IpfsStore, RpcLedger, VerificationError, XrplDIDRegistry,
    account_of, create_presentation, decrypt_from_holder, did_for, encrypt_for_holder,
    issue_credit_eligibility, network_label, parse_did, publish_methodology,
    resolve_methodology, verify_presentation, verify_presentation_on_ledger,
)
from src.pistis.offchain.did import network_from_server_info
from src.pistis.offchain.did_xrpl import document_digest
from src.pistis.offchain.ipfs import ipfs_up
from src.pistis.offchain.storage import uri_hex
from src.pistis.offchain.vc import xrpl_expiration

API = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
REQUIRE_IPFS = os.getenv("PISTIS_REQUIRE_IPFS") == "1"
REQUIRE_NODE = os.getenv("PISTIS_REQUIRE_NODE") == "1"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CREDENTIAL_TYPE = "PISTIS:CREDIT-ELIG:B:v1"
DOMAIN = "loan-broker.pistis.example"
# ``type`` do documento de metodologia (conteúdo) é distinto do tipo do *serviço* no DID
# (``CreditMethodology``); os dois são tipos do projeto, fora do DID Spec Registries do W3C.
METHODOLOGY = {
    "type": "PistisCreditMethodology", "version": "1.0", "issuer": "Emissor fictício (PoC)",
    "aviso": "Documento fictício para a prova de conceito; não é metodologia real.",
    "classes": {
        "A": "Risco baixo: alavancagem moderada, histórico sem atraso em 24 meses, "
             "KYB/AML regular. Limite até 20 % do patrimônio líquido, prazo até 360 dias.",
        "B": "Risco médio: histórico com atrasos curtos já regularizados, KYB/AML regular. "
             "Limite até 10 % do patrimônio líquido, prazo até 180 dias.",
    },
    "reavaliacao": "A credencial expira em 180 dias; nova avaliação é exigida.",
}


def claims(methodology_uri):
    return {"riskClass": "B", "recommendedLimit": {"value": "987654", "currency": "XRP"},
            "maxTermDays": 360, "methodology": methodology_uri,
            "assessmentDate": "2026-11-20"}


def party(network="standalone"):
    wallet = Wallet.create(CryptoAlgorithm.ED25519)
    return wallet, Identity.from_seed(wallet.seed, network)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def credential_node(issuer, subject, ctype=CREDENTIAL_TYPE, flags=LSF_ACCEPTED, **extra):
    """Objeto Credential como o ``ledger_entry`` o devolve (simulado, sem nó)."""
    return {"LedgerEntryType": "Credential", "Issuer": issuer, "Subject": subject,
            "CredentialType": ctype.encode().hex().upper(), "Flags": flags, **extra}


# --- dublês ---------------------------------------------------------------------------------

class FakeLedger:
    """Diretório {conta: objeto DID} com a semântica do XLS-40 para DIDSet/DIDDelete."""

    FIELDS = ("URI", "Data", "DIDDocument")

    def __init__(self, network="standalone"):
        self._network = network
        self.objects = {}
        self.ledger_index = 100
        self.txs = []

    def network(self):
        return self._network

    def did_entry(self, account, ledger_index="validated"):
        node = self.objects.get(account)
        return dict(node) if node else None

    def submit(self, tx, wallet, label):
        self.ledger_index += 1
        account = wallet.address
        tx_hash = hashlib.sha256(json.dumps([account, tx, self.ledger_index]).encode()) \
            .hexdigest().upper()
        result = "tesSUCCESS"
        if tx["TransactionType"] == "DIDSet":
            if any(len(bytes.fromhex(tx.get(f, ""))) > 256 for f in self.FIELDS):
                result = "temMALFORMED"
            else:
                node = dict(self.objects.get(account)
                            or {"LedgerEntryType": "DID", "Account": account})
                for f in self.FIELDS:
                    if f in tx:
                        if tx[f] == "":
                            node.pop(f, None)
                        else:
                            node[f] = tx[f]
                if not any(f in node for f in self.FIELDS):
                    result = "tecEMPTY_DID"
                else:
                    node.update(PreviousTxnID=tx_hash, PreviousTxnLgrSeq=self.ledger_index)
                    self.objects[account] = node
        elif tx["TransactionType"] == "DIDDelete":
            if self.objects.pop(account, None) is None:
                result = "tecNO_ENTRY"
        self.txs.append((label, account, tx, result))
        return {"label": label, "hash": tx_hash, "ledger_index": self.ledger_index,
                "result": result, "validated": not result.startswith("tem"),
                "fee_drops": 10, "blob_bytes": None}


class MutableStore:
    """Loja não endereçada por conteúdo (como um gateway HTTP): o conteúdo pode mudar."""

    def __init__(self):
        self.data = {}

    def put(self, data):
        uri = f"https://gateway.example/doc/{len(self.data)}"
        self.data[uri] = bytes(data)
        return uri

    def get(self, uri):
        if uri not in self.data:
            raise FileNotFoundError(uri)
        return self.data[uri]


class TrackingStore:
    """IpfsStore que registra os pins novos (para desfazê-los) e não mexe nos anteriores."""

    def __init__(self, store):
        self.store = store
        self.created = []

    def put(self, data):
        cid = self.store._add(bytes(data), {"only-hash": "true", "pin": "false"})
        already = self.store.is_pinned("ipfs://" + cid)
        uri = self.store.put(data)
        if not already and uri not in self.created:
            self.created.append(uri)
        return uri

    def get(self, uri, **kw):
        return self.store.get(uri, **kw)

    def cleanup(self):
        for uri in self.created:
            if self.store.is_pinned(uri):
                self.store.unpin(uri)
        self.created.clear()


# --- sem nó ---------------------------------------------------------------------------------

class DIDXrplSemNoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(Path(self.tmp.name) / "cas")
        self.ledger = FakeLedger()
        self.registry = XrplDIDRegistry(self.ledger, self.store, "standalone")
        (self.iw, self.issuer), (self.bw, self.borrower), (self.ow, self.outsider) = (
            party() for _ in range(3))
        self.methodology_uri = publish_methodology(self.store, METHODOLOGY)
        self.issuer_doc = self.issuer.did_document(self.methodology_uri)

    def test_network_convention(self):
        a = self.iw.address
        self.assertEqual(did_for(a, "mainnet"), f"did:xrpl:0:{a}")
        self.assertEqual(did_for(a, "testnet"), f"did:xrpl:1:{a}")
        self.assertEqual(did_for(a, "devnet"), f"did:xrpl:2:{a}")
        self.assertEqual(did_for(a, "privada"), f"did:xrpl:77:{a}")
        self.assertEqual(did_for(a, 77), f"did:xrpl:77:{a}")
        self.assertEqual(did_for(a), f"did:xrpl:standalone:{a}")
        self.assertEqual(Identity.from_seed(self.iw.seed, "testnet").did, f"did:xrpl:1:{a}")
        for bad in ("foo", "-1", True, 2 ** 32):
            with self.assertRaises(ValueError):
                network_label(bad)
        with self.assertRaisesRegex(ValueError, "não canônico"):
            parse_did(f"did:xrpl:01:{a}")
        for bad in ("did:xrpl:1", f"did:web:1:{a}", "did:xrpl:1:naoeconta", ""):
            with self.assertRaises(ValueError):
                parse_did(bad)
        # exemplo do próprio XLS-40: idstring como chave pública mestra (hex) ou AccountID
        pk = "0330E7FC9D56BB25D6893BA3F317AE5BCF33B3291BD63DB32654A313222F7FD020"
        self.assertEqual(parse_did(f"did:xrpl:1:{pk}"),
                         ("1", "rHb9CJAWyB4rj91VRWn96DkukG4bwdtyTh"))
        self.assertEqual(account_of(self.issuer.did), self.iw.address)
        self.assertEqual(network_from_server_info({"network_id": 77}), "77")
        self.assertEqual(network_from_server_info({"network_id": 1}), "1")
        self.assertEqual(network_from_server_info({}), "standalone")

    def test_publish_resolve_verify_key(self):
        out = self.registry.publish(self.issuer_doc, self.iw)
        node = self.ledger.objects[self.iw.address]
        data, digest = document_digest(self.issuer_doc)
        self.assertEqual(bytes.fromhex(node["URI"]).decode(), out["uri"])
        self.assertEqual(node["Data"], digest.hex().upper())
        self.assertNotIn("DIDDocument", node)
        self.assertGreater(len(data), 256)  # não caberia no DIDDocument inline
        self.assertLessEqual(len(bytes.fromhex(node["URI"])), 256)
        self.assertEqual(self.registry.resolve(self.issuer.did), self.issuer_doc)
        key = self.registry.verify_key(self.issuer.key_id, "assertionMethod")
        self.assertEqual(key.encode(), self.issuer.signing_key.verify_key.encode())
        with self.assertRaises(KeyError):
            self.registry.verify_key(self.issuer.key_id, "keyAgreement")
        meta = self.registry.resolve_with_metadata(self.issuer.did)["didDocumentMetadata"]
        self.assertEqual(meta["sha256"], out["sha256"])
        self.assertEqual(meta["previousTxnLgrSeq"], out["ledger_index"])

    def test_update_replaces_document_and_clears_inline(self):
        self.registry.publish(self.borrower.did_document(), self.bw)
        self.ledger.objects[self.bw.address]["DIDDocument"] = "7B7D"  # versão antiga inline
        doc2 = self.borrower.did_document(self.methodology_uri)
        out = self.registry.publish(doc2, self.bw)
        self.assertTrue(out["update"])
        self.assertNotIn("DIDDocument", self.ledger.objects[self.bw.address])
        self.assertEqual(self.ledger.txs[-1][2].get("DIDDocument"), "")
        self.assertEqual(self.registry.resolve(self.borrower.did), doc2)

    def test_tampered_document_detected_by_data(self):
        registry = XrplDIDRegistry(self.ledger, MutableStore(), "standalone")
        out = registry.publish(self.issuer_doc, self.iw)
        forged = json.loads(registry.store.data[out["uri"]])
        forged["assertionMethod"] = [self.outsider.key_id]
        registry.store.data[out["uri"]] = json.dumps(forged).encode()
        with self.assertRaisesRegex(DIDIntegrityError, "Data"):
            registry.resolve(self.issuer.did)

    def test_tampered_cas_file_detected(self):
        out = self.registry.publish(self.issuer_doc, self.iw)
        digest = out["uri"].rsplit("/", 1)[1]
        (Path(self.tmp.name) / "cas" / f"{digest}.bin").write_bytes(b'{"id":"x"}')
        with self.assertRaises(DIDIntegrityError):
            self.registry.resolve(self.issuer.did)

    def test_deactivated_did_not_found(self):
        self.registry.publish(self.issuer_doc, self.iw)
        self.registry.deactivate(self.iw)
        with self.assertRaises(DIDNotFound) as ctx:
            self.registry.resolve(self.issuer.did)
        self.assertIsInstance(ctx.exception, KeyError)  # mesmo contrato do registro local
        with self.assertRaises(KeyError):
            self.registry.verify_key(self.issuer.key_id, "assertionMethod")
        with self.assertRaises(DIDNotFound):
            self.registry.resolve(self.outsider.did)  # nunca publicado (DID implícito recusado)

    def test_wrong_account_rejected(self):
        with self.assertRaisesRegex(ValueError, "não pode ser publicado"):
            self.registry.publish(self.issuer_doc, self.ow)
        self.assertEqual(self.ledger.txs, [])
        # conta que copia URI/Data do documento de outra: o id não confere
        self.registry.publish(self.issuer_doc, self.iw)
        node = self.ledger.objects[self.iw.address]
        self.ledger.submit({"TransactionType": "DIDSet", "URI": node["URI"],
                            "Data": node["Data"]}, self.ow, "cópia")
        with self.assertRaisesRegex(DIDIntegrityError, "outro DID"):
            self.registry.resolve(self.outsider.did)
        # objeto que não é da conta pedida
        self.ledger.objects[self.ow.address]["Account"] = self.iw.address
        with self.assertRaisesRegex(DIDIntegrityError, "não pertence"):
            self.registry.resolve(self.outsider.did)

    def test_document_with_foreign_key_rejected(self):
        doc = self.borrower.did_document()
        doc["verificationMethod"].append(dict(self.issuer_doc["verificationMethod"][0]))
        with self.assertRaisesRegex(DIDIntegrityError, "não pertence"):
            self.registry.publish(doc, self.bw)

    def test_other_network_rejected(self):
        self.registry.publish(self.issuer_doc, self.iw)
        privada = XrplDIDRegistry(self.ledger, self.store, "privada")
        self.assertEqual(privada.network, "77")
        with self.assertRaisesRegex(DIDResolutionError, "outra rede"):
            privada.resolve(self.issuer.did)
        with self.assertRaisesRegex(DIDResolutionError, "outra rede"):
            privada.publish(self.issuer_doc, self.iw)
        with self.assertRaisesRegex(DIDResolutionError, "rede 77"):
            privada.check_network()
        self.assertEqual(self.registry.check_network(), "standalone")

    def test_methodology_resolvable_from_did(self):
        self.registry.publish(self.issuer_doc, self.iw)
        uri, doc = resolve_methodology(self.registry, self.issuer.did)
        self.assertEqual(uri, self.methodology_uri)
        self.assertEqual(doc, METHODOLOGY)
        self.registry.publish(self.borrower.did_document(), self.bw)
        with self.assertRaisesRegex(DIDResolutionError, "CreditMethodology"):
            resolve_methodology(self.registry, self.borrower.did)

    def test_presentation_with_xrpl_registry(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.registry.publish(self.issuer_doc, self.iw)
        self.registry.publish(self.borrower.did_document(), self.bw)
        vc = issue_credit_eligibility(self.issuer, self.borrower.did, CREDENTIAL_TYPE,
                                      claims(self.methodology_uri),
                                      "2026-11-25T00:00:00Z", "2027-05-24T00:00:00Z")
        vp = create_presentation(vc, self.borrower, "n-1", DOMAIN)
        on_chain = credential_node(self.iw.address, self.bw.address)
        subject = verify_presentation(vp, self.registry, "n-1", DOMAIN, on_chain, now)
        self.assertEqual(subject["methodology"], self.methodology_uri)
        for missing in (None, {}):
            with self.assertRaisesRegex(VerificationError, "obrigatória"):
                verify_presentation(vp, self.registry, "n-1", DOMAIN, missing, now)
        with self.assertRaisesRegex(VerificationError, "on-chain"):
            verify_presentation(vp, self.registry, "n-1", DOMAIN,
                                dict(on_chain, Issuer=self.ow.address), now)
        # VC de um emissor sem DID no ledger: a chave não é resolvível
        self.registry.deactivate(self.iw)
        with self.assertRaisesRegex(VerificationError, "assinatura"):
            verify_presentation(vp, self.registry, "n-1", DOMAIN, on_chain, now)

    def test_presentation_mixing_networks_rejected(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        local = Identity.from_seed(self.bw.seed)  # mesma conta, DID standalone
        testnet_issuer = Identity.from_seed(self.iw.seed, "testnet")
        vc = issue_credit_eligibility(testnet_issuer, local.did, CREDENTIAL_TYPE,
                                      claims(self.methodology_uri),
                                      "2026-11-25T00:00:00Z", "2027-05-24T00:00:00Z")
        vp = create_presentation(vc, local, "n-1", DOMAIN)
        registry = XrplDIDRegistry(self.ledger, self.store, "standalone")
        registry.verify_key = lambda method_id, rel: (  # isola a conferência de rede
            testnet_issuer if method_id.startswith("did:xrpl:1:") else local
        ).signing_key.verify_key
        on_chain = credential_node(self.iw.address, self.bw.address)
        with self.assertRaisesRegex(VerificationError, "redes diferentes"):
            verify_presentation(vp, registry, "n-1", DOMAIN, on_chain, now)


class DIDXrplEntradaMalformadaTest(unittest.TestCase):
    """Objetos DID e documentos mal formados (ledger falso, sem nó)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "cas"
        self.store = ContentStore(self.root)
        self.ledger = FakeLedger()
        self.registry = XrplDIDRegistry(self.ledger, self.store, "standalone")
        self.wallet, self.ident = party()
        self.registry.publish(self.ident.did_document(), self.wallet)
        self.node = self.ledger.objects[self.wallet.address]

    def resolve_raises(self, exc, regex):
        with self.assertRaisesRegex(exc, regex):
            self.registry.resolve(self.ident.did)

    def test_data_absent_or_wrong_length(self):
        data = self.node.pop("Data")
        self.resolve_raises(DIDIntegrityError, "sha256")
        self.node["Data"] = data[:62]  # 31 bytes
        self.resolve_raises(DIDIntegrityError, "sha256")
        self.node["Data"] = "ZZ" * 32
        self.resolve_raises(DIDIntegrityError, "mal formados")

    def test_uri_absent_or_unsupported_scheme(self):
        uri = self.node.pop("URI")
        self.resolve_raises(DIDResolutionError, "sem URI")
        self.node["URI"] = uri_hex("https://gateway.example/doc")
        self.resolve_raises(DIDIntegrityError, "esquema")
        self.node["URI"] = uri_hex("pistis-cas://sha256/../../segredo")  # caminho no URI
        self.resolve_raises(DIDIntegrityError, "resumo do URI")

    def test_document_not_json(self):
        data = b"\xff\xfe nao e json"
        uri = self.store.put(data)
        self.node.update(URI=uri_hex(uri), Data=hashlib.sha256(data).hexdigest().upper())
        self.resolve_raises(DIDIntegrityError, "não é JSON")

    def test_document_too_large(self):
        doc = self.ident.did_document()
        doc["padding"] = "x" * 70000
        data, digest = document_digest(doc)
        uri = self.store.put(data)
        self.node.update(URI=uri_hex(uri), Data=digest.hex().upper())
        self.resolve_raises(DIDIntegrityError, "excede")
        grande = XrplDIDRegistry(self.ledger, self.store, "standalone",
                                 max_document_bytes=128 * 1024)
        self.assertEqual(grande.resolve(self.ident.did)["padding"], doc["padding"])

    def test_ledger_entry_type_not_did(self):
        self.node["LedgerEntryType"] = "Credential"
        self.resolve_raises(DIDIntegrityError, "não é DID")
        del self.node["LedgerEntryType"]
        self.resolve_raises(DIDIntegrityError, "não é DID")

    def test_public_key_form_is_not_resolved(self):
        pk_did = f"did:xrpl:standalone:{self.wallet.public_key}"
        self.assertEqual(account_of(pk_did), self.wallet.address)
        with self.assertRaisesRegex(DIDIntegrityError, "outro DID"):
            self.registry.resolve(pk_did)

    def test_content_store_rejects_path_in_uri(self):
        (self.root.parent / "fora.bin").write_bytes(b"x")
        for bad in ("pistis-cas://sha256/../fora", "pistis-cas://sha256/" + "A" * 64):
            with self.assertRaisesRegex(ValueError, "resumo do URI"):
                self.store.get(bad)


class FakeRpc:
    """``rpc(method, **params)`` com respostas do rippled para ``ledger_entry``/``server_info``."""

    def __init__(self, entries, info=None):
        self.entries, self.info, self.calls = entries, info, []

    def __call__(self, method, **params):
        self.calls.append((method, params))
        if method == "server_info":
            return {"info": self.info} if self.info is not None else {"error": "noNetwork"}
        if method == "ledger_entry":
            node = self.entries.get(params.get("did"))
            if node is None:
                return {"error": "entryNotFound", "ledger_index": 501, "validated": True}
            return {"node": node, "index": "AB" * 32, "ledger_index": 501,
                    "ledger_hash": "CD" * 32, "validated": True}
        if method == "ledger":
            return {"ledger": {"close_time": 849000000}}
        return {"error": "unknownCmd"}


class DIDXrplLedgerAdapterTest(unittest.TestCase):
    """``RpcLedger`` (ledger usado na resolução) e ``from_infrastructure``, sem nó."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ContentStore(Path(self.tmp.name) / "cas")
        self.wallet, self.ident = party()

    def test_resolution_records_validated_ledger(self):
        fake = FakeLedger()
        XrplDIDRegistry(fake, self.store, "standalone").publish(self.ident.did_document(),
                                                                self.wallet)
        rpc = FakeRpc(dict(fake.objects))
        registry = XrplDIDRegistry(RpcLedger(rpc, None), self.store, "standalone")
        meta = registry.resolve_with_metadata(self.ident.did)["didDocumentMetadata"]
        self.assertEqual((meta["ledger_index"], meta["ledger_hash"]), (501, "CD" * 32))
        registry.resolve(self.ident.did, ledger_index=480)
        self.assertEqual(rpc.calls[-1][1]["ledger_index"], 480)
        with self.assertRaisesRegex(DIDResolutionError, "server_info"):
            registry.check_network()
        self.assertEqual(XrplDIDRegistry(RpcLedger(FakeRpc({}, {"network_id": 77}), None),
                                         self.store, "privada").check_network(), "77")

    def test_from_infrastructure(self):
        from src.pistis.infrastructure.ledger import LedgerError

        class FakeInfraLedger:
            def __init__(self):
                self.mode = "ok"
                self.objects = {}

            def rpc(self, method, **params):
                if method == "ledger_entry":
                    node = self.objects.get(params["did"])
                    if node is None:
                        raise LedgerError("entryNotFound")
                    return {"node": node, "ledger_index": 9, "ledger_hash": "EF" * 32,
                            "validated": True}
                if method == "server_info":
                    raise LedgerError("Não foi possível consultar o nó XRPL configurado.")
                raise LedgerError("unknownCmd")

            def send(self, tx, wallet):
                if self.mode == "tec":
                    raise LedgerError("tecEMPTY_DID · transação " + "11" * 32)
                if self.mode == "timeout":
                    raise LedgerError("Validação ainda não confirmada. Consulte a transação "
                                      + "22" * 32 + " antes de repetir.")
                if self.mode == "rejeitada":
                    raise LedgerError("temMALFORMED")
                self.objects[wallet.address] = {"LedgerEntryType": "DID",
                                                "Account": wallet.address,
                                                "URI": tx["URI"], "Data": tx["Data"]}
                return {"hash": "33" * 32, "ledger_index": 9, "Fee": "10",
                        "meta": {"TransactionResult": "tesSUCCESS"}}

        infra = FakeInfraLedger()
        registry = XrplDIDRegistry(RpcLedger.from_infrastructure(infra), self.store,
                                   "standalone")
        with self.assertRaises(DIDNotFound):  # entryNotFound (LedgerError) vira "sem objeto"
            registry.resolve(self.ident.did)
        out = registry.publish(self.ident.did_document(), self.wallet)
        self.assertEqual((out["result"], out["fee_drops"], out["ledger_index"]),
                         ("tesSUCCESS", 10, 9))
        meta = registry.resolve_with_metadata(self.ident.did)["didDocumentMetadata"]
        self.assertEqual(meta["ledger_hash"], "EF" * 32)
        infra.mode = "tec"
        rec = registry.ledger.submit({"TransactionType": "DIDSet"}, self.wallet, "x")
        self.assertEqual((rec["result"], rec["validated"], rec["hash"]),
                         ("tecEMPTY_DID", True, "11" * 32))
        with self.assertRaisesRegex(DIDPublishError, "tecEMPTY_DID"):
            registry.publish(self.ident.did_document(), self.wallet)
        infra.mode = "timeout"
        with self.assertRaisesRegex(DIDPublishError, "estado incerto"):
            registry.publish(self.ident.did_document(), self.wallet)
        infra.mode = "rejeitada"
        with self.assertRaisesRegex(DIDPublishError, "temMALFORMED"):
            registry.deactivate(self.wallet)
        with self.assertRaisesRegex(DIDResolutionError, "server_info"):
            registry.check_network()


# --- com o nó local e o IPFS ----------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def node_status():
    """(ok, motivo). Só consulta RPC local; importa os helpers do nó sob demanda."""
    try:
        from tests.utils.common import JSON_RPC_URL, rpc
    except Exception as exc:  # noqa: BLE001
        return False, f"helpers do nó indisponíveis: {exc!r}"
    if urlparse(JSON_RPC_URL).hostname not in LOCAL_HOSTS:
        return False, f"RPC {JSON_RPC_URL} não é local"
    try:
        info = rpc("server_info")["info"]
    except Exception as exc:  # noqa: BLE001
        return False, f"nó XRPL fora do ar em {JSON_RPC_URL} ({type(exc).__name__})"
    if info.get("server_state") not in ("full", "proposing", "validating"):
        return False, f"nó em {info.get('server_state')}"
    return True, info


class DIDXrplComNoTest(unittest.TestCase):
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
        from tests.cenarios import ambiente as A
        from tests.cenarios import ledger as L
        from tests.utils.common import rpc
        cls.A, cls.L, cls.rpc = A, L, staticmethod(rpc)
        cls.network = network_from_server_info(info)
        cls.store = TrackingStore(IpfsStore(API))
        cls.ledger = RpcLedger(rpc, L.send)
        cls.registry = XrplDIDRegistry(cls.ledger, cls.store, cls.network)
        cls.registry.check_network()
        cls.contas = {p: A.nova_conta(p) for p in
                      ("emissor", "tomador", "adulterado", "copia", "apagado")}
        cls.ids = {p: Identity.from_seed(c.seed, cls.network) for p, c in cls.contas.items()}
        cls.credenciais = []
        try:
            A.financiar(list(cls.contas.values()), [])
            cls.methodology_uri = publish_methodology(cls.store, METHODOLOGY)
            cls.publicados = {
                "emissor": cls.registry.publish(
                    cls.ids["emissor"].did_document(cls.methodology_uri),
                    cls.contas["emissor"].wallet),
                "tomador": cls.registry.publish(cls.ids["tomador"].did_document(),
                                                cls.contas["tomador"].wallet),
            }
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        erros = []
        for emissor, sujeito, tipo in cls.credenciais:
            try:
                cls.A.revogar(emissor, sujeito, tipo, "CredentialDelete (limpeza)")
            except Exception as exc:  # noqa: BLE001
                erros.append(repr(exc))
        for conta in cls.contas.values():
            try:
                if cls.ledger.did_entry(conta.address) is not None:
                    cls.registry.deactivate(conta.wallet)
            except Exception as exc:  # noqa: BLE001
                erros.append(repr(exc))
        cls.store.cleanup()
        if erros:
            raise AssertionError(f"limpeza incompleta: {erros}")

    def owner_count(self, conta):
        return self.rpc("account_info", account=conta.address,
                        ledger_index="validated")["account_data"]["OwnerCount"]

    def test_resolvable_only_from_ledger_and_ipfs(self):
        fresh = XrplDIDRegistry(RpcLedger(self.rpc, self.L.send), IpfsStore(API), self.network)
        for papel in ("emissor", "tomador"):
            with self.subTest(papel=papel):
                ident, out = self.ids[papel], self.publicados[papel]
                self.assertEqual(out["result"], "tesSUCCESS")
                self.assertTrue(out["uri"].startswith("ipfs://bafkrei"), out["uri"])
                result = self.rpc("ledger_entry", did=ident.account, ledger_index="validated")
                node = result["node"]
                self.assertEqual(node["LedgerEntryType"], "DID")
                self.assertEqual(bytes.fromhex(node["URI"]).decode(), out["uri"])
                self.assertEqual(node["Data"].lower(), out["sha256"])
                self.assertNotIn("DIDDocument", node)
                doc = fresh.resolve(ident.did)
                self.assertEqual(doc["id"], ident.did)
                self.assertEqual(
                    fresh.verify_key(ident.key_id, "authentication").encode(),
                    ident.signing_key.verify_key.encode())
                self.assertEqual(len(self.L.account_objects(ident.account, type_="did")), 1)
        uri, methodology = resolve_methodology(fresh, self.ids["emissor"].did)
        self.assertEqual((uri, methodology), (self.methodology_uri, METHODOLOGY))

    def test_presentation_against_on_chain_credential(self):
        A = self.A
        emissor, tomador = self.contas["emissor"], self.contas["tomador"]
        now = datetime.now(timezone.utc)
        vc = issue_credit_eligibility(self.ids["emissor"], self.ids["tomador"].did,
                                      CREDENTIAL_TYPE, claims(self.methodology_uri),
                                      iso(now - timedelta(days=1)),
                                      iso(now + timedelta(days=30)))
        vc_uri = self.store.put(encrypt_for_holder(
            vc, self.ids["tomador"].signing_key.verify_key))
        self.credenciais.append((emissor, tomador, CREDENTIAL_TYPE))
        A.credenciar(emissor, tomador, CREDENTIAL_TYPE, [], expiration=xrpl_expiration(vc),
                     uri_hex=uri_hex(vc_uri))
        node, _, error = self.L.credential_entry(tomador.address, emissor.address,
                                                 CREDENTIAL_TYPE.encode().hex().upper())
        self.assertIsNone(error)
        # o Tomador recupera a VC pelo URI da Credential e a apresenta
        uri = bytes.fromhex(node["URI"]).decode()
        holder_vc = decrypt_from_holder(self.store.get(uri), self.ids["tomador"].signing_key)
        vp = create_presentation(holder_vc, self.ids["tomador"], "nonce-n04", DOMAIN)
        subject = verify_presentation(vp, self.registry, "nonce-n04", DOMAIN, node)
        self.assertEqual(subject["riskClass"], "B")
        self.assertEqual(account_of(vc["issuer"]), node["Issuer"])
        # Credential buscada pelo próprio verificador no ledger validado
        lido = verify_presentation_on_ledger(vp, self.registry, "nonce-n04", DOMAIN, self.rpc)
        self.assertEqual(lido["credentialSubject"]["riskClass"], "B")
        self.assertTrue(lido["credential"]["Flags"] & LSF_ACCEPTED)
        self.assertIsInstance(lido["ledger_index"], int)
        self.assertEqual(len(lido["ledger_hash"]), 64)
        with self.assertRaisesRegex(VerificationError, "obrigatória"):
            verify_presentation(vp, self.registry, "nonce-n04", DOMAIN, None)
        with self.assertRaisesRegex(VerificationError, "on-chain"):
            verify_presentation(vp, self.registry, "nonce-n04", DOMAIN,
                                dict(node, Issuer=self.contas["copia"].address))
        # revogada (CredentialDelete): some do ledger validado e a VP é recusada
        rec = A.revogar(emissor, tomador, CREDENTIAL_TYPE, "CredentialDelete (teste)")
        self.assertEqual(rec["result"], "tesSUCCESS")
        self.credenciais.remove((emissor, tomador, CREDENTIAL_TYPE))
        with self.assertRaisesRegex(VerificationError, "ausente"):
            verify_presentation_on_ledger(vp, self.registry, "nonce-n04", DOMAIN, self.rpc)

    def vp_for_type(self, ctype, now):
        vc = issue_credit_eligibility(self.ids["emissor"], self.ids["tomador"].did, ctype,
                                      claims(self.methodology_uri),
                                      iso(now - timedelta(days=1)),
                                      iso(now + timedelta(days=30)))
        return create_presentation(vc, self.ids["tomador"], "nonce-n04b", DOMAIN)

    def test_credential_not_accepted_or_expired_on_ledger(self):
        A = self.A
        emissor, tomador = self.contas["emissor"], self.contas["tomador"]
        now = datetime.now(timezone.utc)
        # criada e não aceita (sem CredentialAccept): sem lsfAccepted
        nao_aceita = "PISTIS:CREDIT-ELIG:NA:v1"
        self.credenciais.append((emissor, tomador, nao_aceita))
        self.assertEqual(A.emitir(emissor, tomador, nao_aceita)["result"], "tesSUCCESS")
        with self.assertRaisesRegex(VerificationError, "lsfAccepted"):
            verify_presentation_on_ledger(self.vp_for_type(nao_aceita, now), self.registry,
                                          "nonce-n04b", DOMAIN, self.rpc)
        # aceita, mas com Expiration poucos segundos à frente do close_time
        curta = "PISTIS:CREDIT-ELIG:EXP:v1"
        close = self.rpc("ledger", ledger_index="validated")["ledger"]["close_time"]
        self.credenciais.append((emissor, tomador, curta))
        A.credenciar(emissor, tomador, curta, [], expiration=close + 6)
        deadline = time.time() + 30
        while self.rpc("ledger", ledger_index="validated")["ledger"]["close_time"] <= close + 6:
            if time.time() > deadline:
                self.fail("o ledger não passou do Expiration em 30 s")
            time.sleep(0.5)
        with self.assertRaisesRegex(VerificationError, "expirada"):
            verify_presentation_on_ledger(self.vp_for_type(curta, now), self.registry,
                                          "nonce-n04b", DOMAIN, self.rpc)

    def test_document_size_limit_with_ipfs(self):
        pequeno = XrplDIDRegistry(self.ledger, self.store, self.network, max_document_bytes=200)
        with self.assertRaisesRegex(DIDIntegrityError, "excede"):
            pequeno.resolve(self.ids["emissor"].did)
        meta = self.registry.resolve_with_metadata(self.ids["emissor"].did)
        self.assertGreater(meta["didDocumentMetadata"]["document_bytes"], 200)
        self.assertIsInstance(meta["didDocumentMetadata"]["ledger_index"], int)

    def test_tampered_document_detected_by_data(self):
        conta, ident = self.contas["adulterado"], self.ids["adulterado"]
        out = self.registry.publish(ident.did_document(), conta.wallet)
        forged = ident.did_document()
        forged["assertionMethod"] = [self.ids["emissor"].key_id]
        forged_uri = self.store.put(document_digest(forged)[0])
        rec = self.L.send({"TransactionType": "DIDSet", "URI": uri_hex(forged_uri),
                           "Data": out["sha256"].upper()}, conta.wallet, "DIDSet adulterado")
        self.assertEqual(rec["result"], "tesSUCCESS")
        with self.assertRaisesRegex(DIDIntegrityError, "Data"):
            self.registry.resolve(ident.did)

    def test_copied_document_and_wrong_account_rejected(self):
        conta, ident = self.contas["copia"], self.ids["copia"]
        with self.assertRaisesRegex(ValueError, "não pode ser publicado"):
            self.registry.publish(self.ids["emissor"].did_document(self.methodology_uri),
                                  conta.wallet)
        node = self.ledger.did_entry(self.contas["emissor"].address)
        rec = self.L.send({"TransactionType": "DIDSet", "URI": node["URI"],
                           "Data": node["Data"]}, conta.wallet, "DIDSet cópia")
        self.assertEqual(rec["result"], "tesSUCCESS")
        with self.assertRaisesRegex(DIDIntegrityError, "outro DID"):
            self.registry.resolve(ident.did)

    def test_deactivated_did_not_resolvable(self):
        conta, ident = self.contas["apagado"], self.ids["apagado"]
        self.registry.publish(ident.did_document(), conta.wallet)
        self.assertEqual(self.registry.resolve(ident.did)["id"], ident.did)
        self.assertEqual(self.owner_count(conta), 1)
        out = self.registry.deactivate(conta.wallet)
        self.assertEqual(out["result"], "tesSUCCESS")
        result = self.rpc("ledger_entry", did=conta.address, ledger_index="validated")
        self.assertEqual(result.get("error"), "entryNotFound")
        with self.assertRaises(DIDNotFound):
            self.registry.resolve(ident.did)
        self.assertEqual(self.owner_count(conta), 0)


if __name__ == "__main__":
    unittest.main()
