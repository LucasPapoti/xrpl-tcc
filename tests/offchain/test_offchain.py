"""P02/P03 da camada off-chain simulada. Rodar: python -m unittest tests.offchain.test_offchain -v"""

import copy
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nacl.exceptions import CryptoError

from src.pistis.offchain import (
    LSF_ACCEPTED, ContentStore, Identity, LocalDIDRegistry, VerificationError,
    create_presentation, decrypt_from_holder, encrypt_for_holder,
    issue_credit_eligibility, verify_presentation,
)
from src.pistis.offchain.storage import uri_hex
from src.pistis.offchain.vc import xrpl_expiration

CREDENTIAL_TYPE = "PISTIS:CREDIT-ELIG:B:v1"
CLAIMS = {"riskClass": "B",
          "recommendedLimit": {"value": "987654", "currency": "XRP"},
          "maxTermDays": 360,
          "methodology": "https://emissor.example/metodologia/credito-v3",
          "assessmentDate": "2026-11-20"}
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
DOMAIN = "loan-broker.pistis.example"


class OffchainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.issuer, cls.borrower, cls.broker, cls.outsider = (
            Identity.generate() for _ in range(4))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.registry = LocalDIDRegistry(root / "did-registry.json")
        self.store = ContentStore(root / "cas")
        self.registry.publish(self.issuer.did_document(CLAIMS["methodology"]))
        for identity in (self.borrower, self.broker, self.outsider):
            self.registry.publish(identity.did_document())
        self.vc = issue_credit_eligibility(
            self.issuer, self.borrower.did, CREDENTIAL_TYPE, CLAIMS,
            "2026-11-25T00:00:00Z", "2027-05-24T00:00:00Z")
        self.ciphertext = encrypt_for_holder(self.vc, self.borrower.signing_key.verify_key)
        self.uri = self.store.put(self.ciphertext)
        # objeto Credential (ledger_entry) simulado: aceito e com Expiration = validUntil
        self.on_chain = {"LedgerEntryType": "Credential", "Issuer": self.issuer.account,
                         "Subject": self.borrower.account,
                         "CredentialType": CREDENTIAL_TYPE.encode().hex().upper(),
                         "Flags": LSF_ACCEPTED, "Expiration": xrpl_expiration(self.vc)}

    def tearDown(self):
        self.tmp.cleanup()

    def presentation(self, challenge="nonce-123", vc=None):
        holder_vc = vc or decrypt_from_holder(self.store.get(self.uri),
                                              self.borrower.signing_key)
        return create_presentation(holder_vc, self.borrower, challenge, DOMAIN)

    def verify(self, vp, challenge="nonce-123", now=NOW):
        return verify_presentation(vp, self.registry, challenge, DOMAIN,
                                   self.on_chain, now)

    def test_uri_fits_xls70_field(self):
        self.assertLessEqual(len(bytes.fromhex(uri_hex(self.uri))), 256)

    def test_p02_outsider_cannot_read(self):
        data = self.store.get(self.uri)
        for key in (self.outsider.signing_key, self.broker.signing_key):
            with self.assertRaises(CryptoError):
                decrypt_from_holder(data, key)
        for marker in (b"riskClass", b"recommendedLimit", b"987654",
                       b"maxTermDays", b'"maxTermDays":360', b"credentialSubject"):
            self.assertNotIn(marker, data)
            self.assertNotIn(marker, self.uri.encode())

    def test_p03_broker_reads_via_presentation(self):
        subject = self.verify(self.presentation())
        self.assertEqual(subject["riskClass"], "B")
        self.assertEqual(subject["recommendedLimit"]["value"], "987654")
        self.assertEqual(subject["maxTermDays"], 360)

    def test_tampered_vc_rejected(self):
        forged = copy.deepcopy(self.vc)
        forged["credentialSubject"]["riskClass"] = "A"
        with self.assertRaisesRegex(VerificationError, "assinatura"):
            self.verify(self.presentation(vc=forged))  # VP íntegra, VC adulterada

    def test_tampered_presentation_rejected(self):
        vp = self.presentation()
        vp["verifiableCredential"][0]["credentialSubject"]["maxTermDays"] = 720
        with self.assertRaisesRegex(VerificationError, "assinatura"):
            self.verify(vp)

    def test_wrong_nonce_rejected(self):
        with self.assertRaisesRegex(VerificationError, "desafio"):
            self.verify(self.presentation(challenge="nonce-antigo"))

    def test_expired_vc_rejected(self):
        with self.assertRaisesRegex(VerificationError, "validade"):
            self.verify(self.presentation(),
                        now=datetime(2027, 6, 1, tzinfo=timezone.utc))

    def test_presentation_by_other_holder_rejected(self):
        vp = create_presentation(self.vc, self.outsider, "nonce-123", DOMAIN)
        with self.assertRaisesRegex(VerificationError, "titular"):
            self.verify(vp)

    def test_presentation_without_credential_rejected(self):
        with self.assertRaisesRegex(VerificationError, "obrigatória"):
            verify_presentation(self.presentation(), self.registry, "nonce-123", DOMAIN,
                                None, NOW)

    def test_mismatch_with_on_chain_credential_rejected(self):
        self.on_chain["Issuer"] = self.outsider.account
        with self.assertRaisesRegex(VerificationError, "on-chain"):
            self.verify(self.presentation())

    def test_credential_not_accepted_rejected(self):
        self.on_chain["Flags"] = 0  # CredentialCreate sem CredentialAccept
        with self.assertRaisesRegex(VerificationError, "lsfAccepted"):
            self.verify(self.presentation())

    def test_credential_expired_on_ledger_rejected(self):
        vp = self.presentation()
        exp = self.on_chain["Expiration"]
        self.on_chain["Expiration"] = exp - 10 * 86400  # Credential expira antes da VC
        with self.assertRaisesRegex(VerificationError, "expirada"):
            self.verify(vp, now=datetime(2027, 5, 20, tzinfo=timezone.utc))
        # o horário do ledger (close_time) prevalece sobre o "now" informado
        with self.assertRaisesRegex(VerificationError, "expirada"):
            verify_presentation(vp, self.registry, "nonce-123", DOMAIN, self.on_chain, NOW,
                                ledger_time=exp)
        self.assertEqual(verify_presentation(vp, self.registry, "nonce-123", DOMAIN,
                                             self.on_chain, NOW,
                                             ledger_time=exp - 10 * 86400)["riskClass"], "B")

    def test_object_that_is_not_a_credential_rejected(self):
        for bad in ({k: v for k, v in self.on_chain.items() if k != "LedgerEntryType"},
                    dict(self.on_chain, LedgerEntryType="DID")):
            with self.assertRaisesRegex(VerificationError, "não é uma Credential"):
                verify_presentation(self.presentation(), self.registry, "nonce-123", DOMAIN,
                                    bad, NOW)


if __name__ == "__main__":
    unittest.main()
