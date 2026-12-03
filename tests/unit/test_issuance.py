"""Offline checks of VC issuance by the Issuer and the holder's register of received VCs (no ledger, no IPFS).

Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nacl.public import PrivateKey
from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from src.pistis.application import credentials, dids, status_list
from src.pistis.application.common import Context
from src.pistis.application.emissor_de_credenciais import operations as issuer_ops
from src.pistis.infrastructure.document_crypto import verify_document
from src.pistis.infrastructure.storage.json_store import JsonLinesStore, JsonStore

WALLETS = {role: Wallet.create(CryptoAlgorithm.ED25519) for role in
           ("emissor_de_credenciais", "depositante", "tomador", "verificador", "loan_broker")}
ENCRYPTION = {role: PrivateKey.generate() for role in ("depositante", "tomador")}
DEPOSITOR_TYPE = "PISTIS:DEPOSITOR:v1"
CREDIT_TYPE = "PISTIS:CREDIT-ELIG:B:v1"
OTHER_CREDIT_TYPE = "PISTIS:CREDIT-ELIG:A:v1"


def environment():
    values = {"GENESIS_SEED": ""}
    for role, wallet in WALLETS.items():
        values[role.upper() + "_SEED"] = wallet.seed
        values[role.upper() + "_ADDRESS"] = wallet.address
    for role, key in ENCRYPTION.items():
        values[role.upper() + "_ENCRYPTION_KEY"] = bytes(key).hex()
    return mock.patch.dict(os.environ, values)


class FakeIPFS:
    def __init__(self):
        self.documents = {}

    def add_json(self, document):
        cid = "bafy" + str(len(self.documents)).rjust(50, "0")
        self.documents[cid] = copy.deepcopy(document)
        return cid

    def get_json(self, uri):
        return copy.deepcopy(self.documents[uri.removeprefix("ipfs://")])


class FakeLedger:
    def __init__(self):
        self.send = mock.Mock(return_value={"hash": "AB" * 32, "meta": {"TransactionResult": "tesSUCCESS"}})

    def rpc(self, method, **params):
        raise AssertionError("sem ledger nos testes offline")


class IssuanceTest(unittest.TestCase):
    def setUp(self):
        self.env = environment()
        self.env.start()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ledger = FakeLedger()
        self.ctx = Context(ledger=self.ledger, state=JsonStore(root / "state.json"),
                           pending=JsonStore(root / "pending.json"), rules_file=root / "rules.json",
                           log_root=root, policy_file=root / "politica.json")
        self.ctx.role, self.ctx.peers = None, None  # single process, whatever PISTIS_ROLE says
        self.ctx.ipfs = FakeIPFS()
        verifier, issuer = WALLETS["verificador"].address, WALLETS["emissor_de_credenciais"].address
        (root / "rules.json").write_text(json.dumps({
            "depositante": {"issuers": [{"address": verifier, "credentialTypes": [DEPOSITOR_TYPE]}]},
            "tomador": {"issuers": [{"address": verifier, "credentialTypes": [CREDIT_TYPE, OTHER_CREDIT_TYPE]}]},
        }), encoding="utf-8")
        (root / "politica.json").write_text(json.dumps({"version": 1, "accepted": [
            {"issuer": issuer, "credentialTypes": [DEPOSITOR_TYPE, CREDIT_TYPE, OTHER_CREDIT_TYPE]}]}),
            encoding="utf-8")
        self.ctx.state.update(methodology_uri="ipfs://bafy" + "m" * 50)
        self.patches = [mock.patch.object(status_list, "_current_did", return_value=None),
                        mock.patch.object(issuer_ops, "resolve", side_effect=self.resolve)]
        for patch in self.patches:
            patch.start()
        status_list.publish(self.ctx)
        self.documents = {self.ctx.address(role): dids.build_did_document(self.ctx, role)
                          for role in ("emissor_de_credenciais", "depositante", "tomador")}

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def resolve(self, ctx, account):
        return {"document": self.documents[account]}

    def request(self, role, kind=None):
        values = {"credential_type": kind} if kind else {}
        return credentials.request_credential(self.ctx, role, values)["request"]["id"]

    def issue(self, role, kind=None, **values):
        return issuer_ops.issue_credential(self.ctx, {"request_id": self.request(role, kind), **values})

    def issued(self):
        return {r["vc_id"]: r for r in issuer_ops.issued(self.ctx).read()}

    def test_issue_vc_without_transaction(self):
        result = self.issue("tomador", recommended_limit="100")
        self.assertEqual(result["result"], "issued")
        self.assertEqual(result["revoked_previous"], [])
        self.ledger.send.assert_not_called()
        record, uri, vc = credentials.holder_vc(self.ctx, "tomador", {})
        issuer_did = self.documents[self.ctx.address("emissor_de_credenciais")]
        self.assertEqual(uri, result["vc_uri"])
        self.assertEqual(vc["id"], result["vc_id"])
        self.assertEqual(vc["credentialStatus"], status_list.entry(issuer_did["id"], result["status_index"]))
        verify_document(vc, issuer_did["id"], dids.relation_keys(issuer_did, "assertionMethod"), "assertionMethod")
        self.assertEqual(vc["credentialSubject"]["recommendedLimit"]["value"], "100")
        envelope = self.ctx.ipfs.get_json(result["vc_uri"])
        self.assertEqual(envelope["type"], "PistisEncryptedVC")
        self.assertNotIn("recommendedLimit", json.dumps(envelope))
        self.assertEqual(record["issuer"], self.ctx.address("emissor_de_credenciais"))
        self.assertEqual(record["credential_type"], CREDIT_TYPE)  # first type of the role in rules.json
        self.assertEqual(record["valid_until"], vc["validUntil"])
        request = next(r for r in self.ctx.requests.read() if r["id"] == record["request_id"])
        self.assertEqual((request["status"], request["vc_id"]), ("issued", vc["id"]))
        self.assertNotIn("hash", request)
        self.assertEqual(self.issued()[vc["id"]]["status"], "active")
        listed = issuer_ops.consult_credentials(self.ctx, {"subject_role": "tomador"})["credentials"]
        self.assertEqual([(c["vc_id"], c["status"]) for c in listed], [(vc["id"], "active")])

    def test_issue_requires_status_list(self):
        self.ctx.state.remove("status_list_uri")
        with self.assertRaisesRegex(ValueError, "publish_status_list"):
            self.issue("depositante")

    def test_reissue_revokes_previous(self):
        deposit = self.issue("depositante")
        first = self.issue("tomador", recommended_limit="300")
        other = self.issue("tomador", OTHER_CREDIT_TYPE)  # class change: the type changes too
        self.assertEqual(other["revoked_previous"], [first["vc_id"]])
        second = self.issue("tomador", recommended_limit="100")
        self.assertEqual(second["revoked_previous"], [other["vc_id"]])
        self.assertTrue(status_list.is_revoked_locally(self.ctx, first["status_index"]))
        self.assertTrue(status_list.is_revoked_locally(self.ctx, other["status_index"]))
        self.assertFalse(status_list.is_revoked_locally(self.ctx, second["status_index"]))
        self.assertFalse(status_list.is_revoked_locally(self.ctx, deposit["status_index"]))
        records = self.issued()
        self.assertEqual((records[first["vc_id"]]["status"], records[first["vc_id"]]["reason"]), ("revoked", "reissued"))
        self.assertEqual(records[other["vc_id"]]["status"], "revoked")
        self.assertEqual(records[deposit["vc_id"]]["status"], "active")
        self.ledger.send.assert_not_called()
        # The holder keeps both VCs; the latest of the type is the one selected by default.
        self.assertEqual(credentials.holder_vc(self.ctx, "tomador", {"credential_type": CREDIT_TYPE})[2]["id"],
                         second["vc_id"])

    def test_revoke_by_vc_id_and_by_role(self):
        deposit = self.issue("depositante")
        credit = self.issue("tomador")
        result = issuer_ops.revoke_credential(self.ctx, {"vc_id": credit["vc_id"]})
        self.assertEqual((result["result"], result["vc_id"], result["did_updated"]), ("revoked", credit["vc_id"], False))
        self.assertEqual(result["status_list_uri"], self.ctx.state.read()["status_list_uri"])
        self.assertTrue(status_list.is_revoked_locally(self.ctx, credit["status_index"]))
        with self.assertRaisesRegex(ValueError, "Nenhuma VC ativa"):
            issuer_ops.revoke_credential(self.ctx, {"vc_id": credit["vc_id"]})
        with self.assertRaisesRegex(ValueError, "Nenhuma VC ativa"):
            issuer_ops.revoke_credential(self.ctx, {"subject_role": "depositante", "credential_type": CREDIT_TYPE})
        result = issuer_ops.revoke_credential(self.ctx, {"subject_role": "depositante", "credential_type": DEPOSITOR_TYPE})
        self.assertEqual(result["vc_id"], deposit["vc_id"])
        self.assertTrue(status_list.is_revoked_locally(self.ctx, deposit["status_index"]))
        self.assertEqual({r["status"] for r in self.issued().values()}, {"revoked"})
        self.ledger.send.assert_not_called()

    def test_holder_vc_selection(self):
        deposit = self.issue("depositante")
        with self.assertRaisesRegex(ValueError, "Nenhuma VC recebida"):
            credentials.holder_vc(self.ctx, "tomador", {})
        first = self.issue("tomador")
        second = self.issue("tomador", OTHER_CREDIT_TYPE)
        self.assertEqual(credentials.holder_vc(self.ctx, "tomador", {})[2]["id"], second["vc_id"])
        self.assertEqual(credentials.holder_vc(self.ctx, "tomador", {"vc_id": first["vc_id"]})[2]["id"], first["vc_id"])
        self.assertEqual(credentials.holder_vc(self.ctx, "depositante", {})[2]["id"], deposit["vc_id"])
        with self.assertRaisesRegex(ValueError, "corresponde"):
            credentials.holder_vc(self.ctx, "tomador", {"vc_id": deposit["vc_id"]})
        listed = credentials.list_vcs(self.ctx, "tomador")["vcs"]
        self.assertEqual([r["id"] for r in listed], [second["vc_id"], first["vc_id"]])
        saved = credentials.download_vc(self.ctx, "tomador", {"vc_id": first["vc_id"]})
        self.assertTrue(Path(saved["saved_to"]).is_file())
        # A register pointing to a VC sealed for another holder is refused.
        store = JsonLinesStore(Path(self.tmp.name) / "tomador" / "vcs.jsonl")
        records = store.read()
        records[0]["uri"] = deposit["vc_uri"]
        store.write(records)
        with self.assertRaisesRegex(ValueError, "envelope"):
            credentials.holder_vc(self.ctx, "tomador", {"vc_id": first["vc_id"]})

    def test_store_and_receive_vc(self):
        record = {"id": "urn:uuid:12345678-1234-5678-1234-567812345678", "uri": "ipfs://bafy" + "1" * 50,
                  "issuer": self.ctx.address("emissor_de_credenciais"), "subject": self.ctx.address("depositante"),
                  "subject_role": "depositante", "credential_type": DEPOSITOR_TYPE,
                  "valid_until": "2030-01-01T00:00:00Z", "request_id": "ab" * 16}
        stored = credentials.store_vc(self.ctx, "depositante", record)
        self.assertEqual(credentials.store_vc(self.ctx, "depositante", {**record, "uri": "ipfs://bafy" + "2" * 50}), stored)
        self.assertEqual(len(credentials.received_vcs(self.ctx, "depositante")), 1)
        for bad in ({**record, "subject": self.ctx.address("tomador")}, {**record, "subject_role": "tomador"},
                    {**record, "id": "vc-1"}, {**record, "uri": "https://example.com/vc"},
                    {**record, "credential_type": "x" * 65}):
            with self.assertRaises(ValueError):
                credentials.store_vc(self.ctx, "depositante", bad)
        self.ctx.role = "depositante"
        with self.assertRaisesRegex(ValueError, "Somente o Emissor"):
            credentials.receive_vc(self.ctx, "tomador", record)
        with self.assertRaisesRegex(ValueError, "Emissor configurado"):
            credentials.receive_vc(self.ctx, "emissor_de_credenciais", {**record, "issuer": self.ctx.address("tomador")})
        self.assertEqual(credentials.receive_vc(self.ctx, "emissor_de_credenciais", record),
                         {"result": "stored", "id": record["id"]})

    def test_service_delivery_uses_peer(self):
        self.ctx.role, self.ctx.peers = "emissor_de_credenciais", mock.Mock()
        self.ctx.peers.post.return_value = {"result": "stored", "id": "x"}
        record = {"id": "urn:uuid:" + "0" * 32}
        self.assertEqual(credentials.deliver_vc(self.ctx, "tomador", record), {"result": "stored", "id": "x"})
        self.ctx.peers.post.assert_called_once_with("tomador", "issued-credentials", record)

    def test_request_type_and_verifier_policy(self):
        self.assertEqual(credentials.request_credential(self.ctx, "depositante", {})["request"]["credential_type"],
                         DEPOSITOR_TYPE)
        with self.assertRaisesRegex(ValueError, "Verificador não aceita"):
            credentials.request_credential(self.ctx, "tomador", {"credential_type": "PISTIS:CREDIT-ELIG:C:v1"})

    def pending(self, *kinds, issuer=None):
        issuer = issuer or self.ctx.address("verificador")
        items = [{"issuer": issuer, "credential_type_hex": kind.encode().hex().upper()} for kind in kinds]
        return mock.patch.object(credentials, "list_credentials", return_value={"credentials": items})

    def test_accept_credential_defaults_to_verifier(self):
        with self.pending(DEPOSITOR_TYPE):
            result = credentials.accept_credential(self.ctx, "depositante", {})
        self.assertEqual(result, {"hash": "AB" * 32, "result": "tesSUCCESS"})
        transaction, wallet = self.ledger.send.call_args.args
        self.assertEqual(transaction, {"TransactionType": "CredentialAccept", "Issuer": self.ctx.address("verificador"),
                                       "CredentialType": DEPOSITOR_TYPE.encode().hex().upper()})
        self.assertEqual(wallet.address, self.ctx.address("depositante"))

    def test_accept_credential_needs_single_pending(self):
        with self.pending():
            with self.assertRaisesRegex(ValueError, "Nenhuma Credential pendente"):
                credentials.accept_credential(self.ctx, "tomador", {})
        with self.pending("PISTIS:CREDIT-ELIG:A:v1", "PISTIS:CREDIT-ELIG:B:v1"):
            with self.assertRaisesRegex(ValueError, "mais de uma"):
                credentials.accept_credential(self.ctx, "tomador", {})
        with self.pending("PISTIS:CREDIT-ELIG:B:v1", issuer=self.ctx.address("emissor_de_credenciais")):
            with self.assertRaisesRegex(ValueError, "Nenhuma Credential pendente"):
                credentials.accept_credential(self.ctx, "tomador", {})


if __name__ == "__main__":
    unittest.main()
