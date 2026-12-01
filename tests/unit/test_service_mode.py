"""Offline checks of the service mode: key isolation, peer routing, proposal mirroring and IPFS hosts.

Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from xrpl.core.binarycodec import encode_for_signing
from xrpl.core.keypairs import sign
from xrpl.wallet import Wallet

from src.pistis.application import proposals
from src.pistis.application.common import Context
from src.pistis.infrastructure.ipfs import IPFS
from src.pistis.infrastructure.storage.json_store import JsonStore
from src.pistis.web import peer
from src.xrpl.extensions.codec.pistis import register_pistis_fields

BROKER, BORROWER = Wallet.create(), Wallet.create()
ISSUER, DEPOSITOR = Wallet.create(), Wallet.create()


class FakeLedger:
    def rpc(self, method, **params):
        raise AssertionError("sem ledger nos testes offline")


def service_env(role_wallet, prefix):
    values = {"LOAN_BROKER_ADDRESS": BROKER.address, "TOMADOR_ADDRESS": BORROWER.address,
              "EMISSOR_DE_CREDENCIAIS_ADDRESS": ISSUER.address, "DEPOSITANTE_ADDRESS": DEPOSITOR.address,
              prefix + "_SEED": role_wallet.seed}
    for other in ("LOAN_BROKER", "TOMADOR", "EMISSOR_DE_CREDENCIAIS", "DEPOSITANTE", "GENESIS"):
        if other != prefix:
            values[other + "_SEED"] = ""
    return mock.patch.dict(os.environ, values)


class ServiceModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ctx = Context(ledger=FakeLedger(), state=JsonStore(root / "state.json"),
                           pending=JsonStore(root / "pending.json"), rules_file=root / "rules.json",
                           log_root=root, role="tomador", peers=mock.Mock())

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_own_wallet(self):
        with service_env(BORROWER, "TOMADOR"):
            self.assertEqual(self.ctx.wallet("tomador").address, BORROWER.address)
            with self.assertRaisesRegex(ValueError, "não guarda a chave do Loan Broker"):
                self.ctx.wallet("loan_broker")
            with self.assertRaisesRegex(ValueError, "não guarda a chave"):
                self.ctx.encryption_key("depositante")
            self.assertEqual(self.ctx.address("loan_broker"), BROKER.address)
            with self.assertRaisesRegex(ValueError, "fund-accounts"):
                self.ctx.fund_account("tomador", {})

    def test_identifiers_come_from_loan_broker(self):
        self.ctx.peers.get.return_value = {"state": {"vault_id": "AB" * 32}, "rules": {}}
        self.assertEqual(self.ctx.identifier({}, "vault_id"), "AB" * 32)
        self.ctx.peers.get.assert_called_once_with("loan_broker", "state")

    def test_peer_routes_by_role(self):
        with self.assertRaises(LookupError):
            peer.execute("POST", "credential-requests", "depositante", {}, self.ctx)
        with self.assertRaises(PermissionError):
            peer.execute("POST", "proposals", "depositante", {}, self.ctx)

    def test_receive_proposal_checks_signature(self):
        register_pistis_fields()
        tx = {"TransactionType": "LoanSet", "Account": BROKER.address, "Counterparty": BORROWER.address,
              "VaultID": "AB" * 32, "LoanBrokerID": "CD" * 32, "PrincipalRequested": "100000000",
              "Sequence": 1, "Fee": "50", "LastLedgerSequence": 100, "SigningPubKey": BROKER.public_key}
        tx["TxnSignature"] = sign(encode_for_signing(tx), BROKER.private_key)
        payload = {"id": "a" * 32, "created_at": "2026-11-30T00:00:00Z", "status": "open", "transaction": tx}
        with service_env(BORROWER, "TOMADOR"), mock.patch("src.pistis.web.peer.operation_log"):
            result = peer.execute("POST", "proposals", "loan_broker", payload, self.ctx)
            self.assertEqual(result["result"], "received")
            with self.assertRaisesRegex(ValueError, "já recebida"):
                proposals.receive_proposal(self.ctx, "loan_broker", payload)
            forged = {**payload, "id": "b" * 32, "transaction": {**tx, "PrincipalRequested": "999000000"}}
            with self.assertRaisesRegex(ValueError, "assinatura"):
                proposals.receive_proposal(self.ctx, "loan_broker", forged)

    def test_ipfs_hosts(self):
        IPFS("http://127.0.0.1:5001")
        IPFS("http://ipfs:5001", allowed_hosts=["localhost", "127.0.0.1", "ipfs"])
        with self.assertRaisesRegex(ValueError, "credenciais"):
            IPFS("http://user:pw@ipfs:5001", allowed_hosts=["ipfs"])
        with self.assertRaisesRegex(ValueError, "PISTIS_IPFS_ALLOWED_HOSTS"):
            IPFS("http://other:5001", allowed_hosts=["localhost", "127.0.0.1", "ipfs"])


if __name__ == "__main__":
    unittest.main()
