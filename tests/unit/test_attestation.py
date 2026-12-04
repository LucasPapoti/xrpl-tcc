"""Offline checks of the Verifier: attestation receipts, verify_and_attest, sync and the Loan Broker link.

No ledger and no IPFS: an in-memory IPFS, DIDs built from the role wallets and a fake ledger that keeps
the Credentials created and deleted by the transactions the roles send.
Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import copy
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from uuid import uuid4

from xrpl.wallet import Wallet

from src.pistis.application import attestations, credentials, dids, methodology, presentations, status_list
from src.pistis.application.common import Context, text_hex
from src.pistis.application.verificador import operations as verifier
from src.pistis.infrastructure.document_crypto import ProofError, parse_datetime, sign_document
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.storage.json_store import JsonStore

WALLETS = {role: Wallet.create() for role in
           ("emissor_de_credenciais", "verificador", "tomador", "depositante", "loan_broker")}
CREDIT = "PISTIS:CREDIT-ELIG:A:v1"
DEPOSITOR = "PISTIS:DEPOSITOR:v1"
VAULT_ID, DOMAIN_ID = "AB" * 32, "CD" * 32
ACCEPTED = 0x00010000


def environment():
    values = {settings_name: WALLETS[role].seed for role, settings_name in (
        ("emissor_de_credenciais", "EMISSOR_DE_CREDENCIAIS_SEED"), ("verificador", "VERIFICADOR_SEED"),
        ("tomador", "TOMADOR_SEED"), ("depositante", "DEPOSITANTE_SEED"), ("loan_broker", "LOAN_BROKER_SEED"))}
    values.update(TOMADOR_ENCRYPTION_KEY="11" * 32, DEPOSITANTE_ENCRYPTION_KEY="22" * 32)
    return mock.patch.dict(os.environ, values)


def stamp(delta):
    return (datetime.now(timezone.utc) + delta).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeIPFS:
    def __init__(self):
        self.documents = {}

    def add_json(self, document):
        cid = "bafy" + "a" * 50 + str(len(self.documents)).zfill(4)
        self.documents[cid] = copy.deepcopy(document)
        return cid

    def get_json(self, uri):
        cid = uri.removeprefix("ipfs://")
        if cid not in self.documents:
            raise ValueError("Não foi possível ler um documento JSON do IPFS configurado (IPFS_API).")
        return copy.deepcopy(self.documents[cid])


class FakeLedger:
    """Credentials keyed by (subject, issuer, type hex), plus the Vault and its borrower domain."""

    def __init__(self):
        self.credentials = {}
        self.nodes = {VAULT_ID: {"LedgerEntryType": "Vault", "BorrowerDomainID": DOMAIN_ID},
                      DOMAIN_ID: {"LedgerEntryType": "PermissionedDomain", "AcceptedCredentials": [
                          {"Credential": {"Issuer": WALLETS["verificador"].address, "CredentialType": text_hex(CREDIT)}}]}}
        self.sent = []

    def rpc(self, method, **params):
        if method == "ledger":
            close = int(datetime.now(timezone.utc).timestamp()) - presentations.RIPPLE_EPOCH
            return {"ledger_hash": "EF" * 32, "ledger": {"ledger_hash": "EF" * 32, "close_time": close}}
        if method == "ledger_entry" and "credential" in params:
            key = params["credential"]
            node = self.credentials.get((key["subject"], key["issuer"], key["credential_type"]))
        elif method == "ledger_entry":
            node = self.nodes.get(params["index"])
        else:
            raise AssertionError(method)
        if node is None:
            raise LedgerError("entryNotFound")
        return {"node": copy.deepcopy(node)}

    def send(self, role, transaction, created=None, state_key=None):
        self.sent.append((role, copy.deepcopy(transaction)))
        key = (transaction["Subject"], WALLETS[role].address, transaction["CredentialType"])
        if transaction["TransactionType"] == "CredentialCreate":
            self.credentials[key] = {"LedgerEntryType": "Credential", "Subject": key[0], "Issuer": key[1],
                                     "CredentialType": key[2], "Flags": 0, "index": uuid4().hex.upper() * 2,
                                     **{k: transaction[k] for k in ("URI", "Expiration") if k in transaction}}
        elif transaction["TransactionType"] == "CredentialDelete":
            del self.credentials[key]
        return {"hash": f"HASH{len(self.sent)}", "result": "tesSUCCESS"}

    def accept(self, subject, kind):
        self.credentials[(subject, WALLETS["verificador"].address, text_hex(kind))]["Flags"] |= ACCEPTED

    def types(self):
        return [tx["TransactionType"] for _, tx in self.sent]


class AttestationCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = environment()
        self.env.start()
        self.ledger = FakeLedger()
        self.policy = root / "politica.json"
        self.write_policy(WALLETS["emissor_de_credenciais"].address)
        self.ctx = Context(ledger=self.ledger, state=JsonStore(root / "state.json"),
                           pending=JsonStore(root / "pending.json"), rules_file=root / "rules.json",
                           log_root=root, policy_file=self.policy, role=None, peers=mock.Mock())
        self.ctx.role = None
        self.ctx.ipfs = FakeIPFS()
        self.ctx.send = self.ledger.send
        catalog = json.loads(methodology.CATALOG_FILE.read_text(encoding="utf-8"))
        cid, rules = methodology.publish(self.ctx.ipfs, catalog)
        self.ctx.state.update(methodology_uri="ipfs://" + cid, methodology_rules=rules)
        self.published_policy = verifier.publish_policy(self.ctx, {})
        self.documents = {WALLETS[role].address: dids.build_did_document(self.ctx, role) for role in WALLETS}
        self.patches = [
            mock.patch.object(dids, "resolve", lambda ctx, account: {"document": copy.deepcopy(self.documents[account])}),
            mock.patch.object(status_list, "check", return_value=None),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def write_policy(self, issuer):
        self.policy.write_text(json.dumps({"version": 1, "accepted": [
            {"issuer": issuer, "credentialTypes": [CREDIT, DEPOSITOR]}]}), encoding="utf-8")

    def did(self, role):
        return dids.did_id(WALLETS[role].address)

    def make_vc(self, role="tomador", limit="800", term=180, index=0, valid_until=True):
        issuer = self.did("emissor_de_credenciais")
        credit = role == "tomador"
        vc = {"@context": ["https://www.w3.org/ns/credentials/v2"], "id": "urn:uuid:" + str(uuid4()),
              "type": ["VerifiableCredential", "PistisCreditEligibilityCredential" if credit else "PistisDepositorCredential"],
              "issuer": issuer, "validFrom": stamp(timedelta(minutes=-5)),
              "credentialStatus": status_list.entry(issuer, index),
              "credentialSubject": {"id": self.did(role), "credentialType": CREDIT if credit else DEPOSITOR}}
        if valid_until:
            vc["validUntil"] = stamp(timedelta(days=30))
        if credit:
            vc["credentialSubject"].update(riskClass="A", recommendedLimit={"value": limit, "currency": "XRP"},
                                           maxTermDays=term)
        return sign_document(vc, WALLETS["emissor_de_credenciais"], issuer + "#key-1", "assertionMethod")

    def present(self, vc, role="tomador", verifier_role="verificador"):
        record = {"id": vc["id"], "uri": "ipfs://bafy" + "v" * 50}
        if verifier_role == "loan_broker":
            presentations.issue_challenge(self.ctx, {})
        with mock.patch.object(credentials, "holder_vc", return_value=(record, record["uri"], vc)):
            return presentations.present_credential(self.ctx, role, {}, verifier=verifier_role)

    def attest(self, vc, role="tomador"):
        self.present(vc, role)
        return verifier.verify_and_attest(self.ctx, {})

    def attestations(self):
        return verifier.store(self.ctx, "attestations.jsonl").read()


class ReceiptTest(AttestationCase):
    def setUp(self):
        super().setUp()
        self.vc = self.make_vc()
        self.receipt = attestations.build_receipt(self.ctx, self.vc, self.did("tomador"), CREDIT, self.vc["validUntil"])
        self.uri = "ipfs://" + self.ctx.ipfs.add_json(self.receipt)

    def verify(self, uri=None, vc=None, attester="verificador"):
        return attestations.verify_receipt(self.ctx, uri or self.uri, vc or self.vc, self.did("tomador"), CREDIT,
                                           WALLETS[attester].address)

    def test_valid_and_without_credit_data(self):
        receipt = self.verify()
        self.assertEqual(receipt["issuer"], self.did("verificador"))
        self.assertEqual(receipt["credentialSubject"]["verifiedCredential"]["digest"], attestations.vc_digest(self.vc))
        self.assertEqual(receipt["validUntil"], self.vc["validUntil"])
        text = json.dumps(receipt)
        for field in ("recommendedLimit", "maxTermDays", "riskClass", "800"):
            self.assertNotIn(field, text)

    def test_other_vc_same_issuer_and_type(self):
        with self.assertRaisesRegex(ProofError, "não é a que o Verificador atestou"):
            self.verify(vc=self.make_vc())

    def test_same_id_other_content(self):
        forged = sign_document({**self.vc, "credentialSubject": {**self.vc["credentialSubject"], "maxTermDays": 360}},
                               WALLETS["emissor_de_credenciais"], self.did("emissor_de_credenciais") + "#key-1",
                               "assertionMethod")
        with self.assertRaisesRegex(ProofError, "digest"):
            self.verify(vc=forged)

    def test_tampered_digest(self):
        tampered = copy.deepcopy(self.receipt)
        tampered["credentialSubject"]["verifiedCredential"]["digest"] = "0" * 64
        with self.assertRaisesRegex(ProofError, "Prova do recibo"):
            self.verify(uri="ipfs://" + self.ctx.ipfs.add_json(tampered))

    def test_wrong_attester(self):
        with self.assertRaisesRegex(ProofError, "emissor da Credential"):
            self.verify(attester="emissor_de_credenciais")
        forged = sign_document(self.receipt, WALLETS["emissor_de_credenciais"], self.did("verificador") + "#key-1",
                               "assertionMethod")
        with self.assertRaisesRegex(ProofError, "Prova do recibo"):
            self.verify(uri="ipfs://" + self.ctx.ipfs.add_json(forged))


class VerifyAndAttestTest(AttestationCase):
    def test_happy_path(self):
        vc = self.make_vc()
        result = self.attest(vc)
        self.assertEqual(result["result"], "attested")
        self.assertEqual(len(self.ledger.sent), 1)
        role, tx = self.ledger.sent[0]
        self.assertEqual(role, "verificador")
        expiration = int(parse_datetime(vc["validUntil"]).timestamp()) - presentations.RIPPLE_EPOCH
        uri = bytes.fromhex(tx["URI"]).decode()
        self.assertEqual(tx, {"TransactionType": "CredentialCreate", "Subject": WALLETS["tomador"].address,
                              "CredentialType": text_hex(CREDIT), "Expiration": expiration, "URI": tx["URI"]})
        attestations.verify_receipt(self.ctx, uri, vc, self.did("tomador"), CREDIT, WALLETS["verificador"].address)
        [record] = self.attestations()
        self.assertEqual((record["status"], record["subject_role"], record["vc_id"], record["vc_issuer"],
                          record["receipt_uri"], record["expiration"]),
                         ("active", "tomador", vc["id"], WALLETS["emissor_de_credenciais"].address, uri, expiration))

    def test_depositor_without_valid_until(self):
        self.attest(self.make_vc("depositante", valid_until=False), "depositante")
        [(_, tx)] = self.ledger.sent
        self.assertNotIn("Expiration", tx)
        self.assertEqual(self.attestations()[0]["subject_role"], "depositante")

    def refused(self, vc, pattern):
        with self.assertRaisesRegex(ValueError, "Atestação recusada: .*" + pattern):
            self.attest(vc)
        self.assertEqual(self.ledger.sent, [])
        self.assertEqual(verifier.store(self.ctx, "verifications.jsonl").read()[-1]["status"], "rejected")

    def test_issuer_outside_policy(self):
        self.write_policy(WALLETS["loan_broker"].address)
        self.refused(self.make_vc(), "política do Verificador")

    def test_revoked_vc(self):
        with mock.patch.object(status_list, "check", side_effect=ProofError("A VC foi revogada pelo Emissor.")):
            self.refused(self.make_vc(), "revogada")

    def test_limit_above_methodology_ceiling(self):
        self.refused(self.make_vc(limit="1200"), "teto de 1000 XRP")

    def test_idempotent(self):
        vc = self.make_vc()
        self.attest(vc)
        self.assertEqual(self.attest(vc)["result"], "already_attested")
        self.assertEqual(self.ledger.types(), ["CredentialCreate"])
        self.assertEqual(len(self.attestations()), 1)

    def test_reattest_other_vc(self):
        old, new = self.make_vc(), self.make_vc(limit="500", index=1)
        self.attest(old)
        self.attest(new)
        self.assertEqual(self.ledger.types(), ["CredentialCreate", "CredentialDelete", "CredentialCreate"])
        first, second = self.attestations()
        self.assertEqual((first["vc_id"], first["status"]), (old["id"], "replaced"))
        self.assertEqual((second["vc_id"], second["status"]), (new["id"], "active"))

    def test_failed_replacement_is_recorded(self):
        old, new = self.make_vc(), self.make_vc(limit="500", index=1)
        self.attest(old)
        send = self.ledger.send

        def failing_create(role, transaction, **kwargs):
            if transaction["TransactionType"] == "CredentialCreate":
                raise LedgerError("telINSUF_FEE_P")
            return send(role, transaction, **kwargs)

        self.ctx.send = failing_create
        with self.assertRaisesRegex(ValueError, "Atestação recusada: A Credential anterior foi apagada"):
            self.attest(new)
        self.assertEqual(self.ledger.credentials, {})
        (record,) = self.attestations()
        self.assertEqual((record["vc_id"], record["status"], record["reason"]),
                         (old["id"], "missing", "replacement_failed"))


class SyncTest(AttestationCase):
    def setUp(self):
        super().setUp()
        self.attest(self.make_vc())

    def test_revoked_vc_deletes_credential(self):
        with mock.patch.object(status_list, "check_entry", side_effect=status_list.RevokedError("A VC foi revogada pelo Emissor.")):
            summary = verifier.sync_attestations(self.ctx, {})
        self.assertEqual((summary["checked"], len(summary["revoked"]), summary["errors"]), (1, 1, []))
        self.assertEqual(self.ledger.sent[-1][1], {"TransactionType": "CredentialDelete",
                                                   "Subject": WALLETS["tomador"].address,
                                                   "CredentialType": text_hex(CREDIT)})
        self.assertEqual(self.attestations()[0]["status"], "revoked")
        self.assertEqual(self.ledger.credentials, {})

    def test_ipfs_error_does_not_revoke(self):
        with mock.patch.object(status_list, "check_entry", side_effect=ValueError("IPFS indisponível")):
            summary = verifier.sync_attestations(self.ctx, {})
        self.assertEqual((summary["checked"], summary["revoked"], len(summary["errors"])), (1, [], 1))
        self.assertEqual(self.ledger.types(), ["CredentialCreate"])
        self.assertEqual(self.attestations()[0]["status"], "active")

    def test_valid_vc_kept(self):
        with mock.patch.object(status_list, "check_entry", return_value=None):
            summary = verifier.sync_attestations(self.ctx, {})
        self.assertEqual((summary["revoked"], summary["expired"], summary["missing"], summary["errors"]), ([], [], [], []))


class LoanBrokerTest(AttestationCase):
    def test_old_vc_refused_attested_vc_accepted(self):
        old, new = self.make_vc(limit="1000"), self.make_vc(limit="200", index=1)
        self.attest(old)
        self.attest(new)  # reissue: the Credential now points to the receipt of the new VC
        self.ledger.accept(WALLETS["tomador"].address, CREDIT)
        self.present(old, verifier_role="loan_broker")
        with self.assertRaisesRegex(ValueError, "VP recusada: A VC apresentada não é a que o Verificador atestou"):
            presentations.verify_presentation(self.ctx, {"vault_id": VAULT_ID})
        self.present(new, verifier_role="loan_broker")
        underwriting = presentations.verify_presentation(self.ctx, {"vault_id": VAULT_ID})["underwriting"]
        self.assertEqual((underwriting["attester"], underwriting["vc_issuer"], underwriting["issuer"]),
                         (WALLETS["verificador"].address, WALLETS["emissor_de_credenciais"].address,
                          WALLETS["emissor_de_credenciais"].address))
        self.assertEqual((underwriting["vc_id"], underwriting["recommended_limit"]["value"]), (new["id"], "200"))
        self.assertEqual(underwriting["receipt_uri"], self.attestations()[-1]["receipt_uri"])

    def test_credential_not_accepted(self):
        vc = self.make_vc()
        self.attest(vc)
        self.present(vc, verifier_role="loan_broker")
        with self.assertRaisesRegex(ValueError, "ainda não foi aceita"):
            presentations.verify_presentation(self.ctx, {"vault_id": VAULT_ID})

    def underwritten(self):
        vc = self.make_vc(limit="200")
        self.attest(vc)
        self.ledger.accept(WALLETS["tomador"].address, CREDIT)
        self.present(vc, verifier_role="loan_broker")
        presentations.verify_presentation(self.ctx, {"vault_id": VAULT_ID})
        return {"PrincipalRequested": "100000000", "PaymentTotal": "1", "PaymentInterval": "86400"}

    def gate(self, transaction):
        return presentations.require_underwriting(self.ctx, WALLETS["tomador"].address, transaction)

    def test_gate_rechecks_attestation(self):
        transaction = self.underwritten()
        with mock.patch.object(status_list, "check_entry", return_value=None):
            self.assertEqual(self.gate(transaction)["credential_type"], CREDIT)
        with mock.patch.object(status_list, "check_entry", side_effect=status_list.RevokedError("A VC foi revogada pelo Emissor.")):
            with self.assertRaisesRegex(ValueError, "deixou de valer: A VC foi revogada"):
                self.gate(transaction)
        self.attest(self.make_vc(limit="200", index=1))  # the Credential now attests another VC
        self.ledger.accept(WALLETS["tomador"].address, CREDIT)
        with mock.patch.object(status_list, "check_entry", return_value=None):
            with self.assertRaisesRegex(ValueError, "não é mais a que atestou"):
                self.gate(transaction)

    def test_gate_refuses_deleted_credential(self):
        transaction = self.underwritten()
        verifier.revoke_attestation(self.ctx, {"subject_address": WALLETS["tomador"].address, "credential_type": CREDIT})
        with mock.patch.object(status_list, "check_entry", return_value=None):
            with self.assertRaisesRegex(ValueError, "deixou de valer: Não há Credential"):
                self.gate(transaction)


class VerifierPolicyTest(AttestationCase):
    def test_did_points_to_published_policy(self):
        document = self.documents[WALLETS["verificador"].address]
        uri = dids.verifier_policy_uri(document)
        self.assertEqual(uri, self.published_policy["uri"])
        self.assertEqual(self.ctx.ipfs.get_json(uri), json.loads(self.policy.read_text(encoding="utf-8")))

    def test_did_requires_published_policy(self):
        state = self.ctx.state.read()
        state.pop("verifier_policy_uri")
        self.ctx.state.write(state)
        with self.assertRaisesRegex(ValueError, "Publique a política"):
            dids.build_did_document(self.ctx, "verificador")

    def test_document_without_policy_service_is_refused(self):
        document = copy.deepcopy(self.documents[WALLETS["verificador"].address])
        document.pop("service")
        with self.assertRaisesRegex(ValueError, "não referencia uma política"):
            dids.check_did_document(document, WALLETS["verificador"].address, "verificador")


if __name__ == "__main__":
    unittest.main()
