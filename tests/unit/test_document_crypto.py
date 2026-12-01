"""Offline checks of eddsa-jcs-2022 proofs and sealed-box VC envelopes.

Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import copy
import unittest

from nacl.public import PrivateKey
from nacl.signing import SigningKey
from xrpl.wallet import Wallet

from src.pistis.infrastructure.document_crypto import (
    ProofError, decrypt_vc, encrypt_vc, from_multibase, hash_data, jcs, multibase, multikey,
    from_multikey, sign_document, verify_document, xrpl_public_key,
)

DID = "did:xrpl:777:rExemplo"
VC = {
    "@context": ["https://www.w3.org/ns/credentials/v2", "https://pistis.example/credentials/v1"],
    "type": ["VerifiableCredential", "PistisCreditEligibilityCredential"],
    "issuer": DID, "validFrom": "2026-11-01T00:00:00Z", "validUntil": "2027-05-01T00:00:00Z",
    "credentialSubject": {"id": "did:xrpl:777:rTomador", "riskClass": "B",
                          "recommendedLimit": {"value": "500", "currency": "XRP"}, "maxTermDays": 360},
}


class DocumentCryptoTest(unittest.TestCase):
    def setUp(self):
        self.wallet = Wallet.create()  # Ed25519
        self.keys = {DID + "#key-1": xrpl_public_key(self.wallet.public_key)}

    def test_w3c_test_vector(self):
        # Data Integrity EdDSA Cryptosuites v1.0, eddsa-jcs-2022 test vectors (Examples 30-39).
        document = {
            "@context": ["https://www.w3.org/ns/credentials/v2", "https://www.w3.org/ns/credentials/examples/v2"],
            "id": "urn:uuid:58172aac-d8ba-11ed-83dd-0b3aef56cc33",
            "type": ["VerifiableCredential", "AlumniCredential"], "name": "Alumni Credential",
            "description": "A minimum viable example of an Alumni Credential.",
            "issuer": "https://vc.example/issuers/5678", "validFrom": "2023-01-01T00:00:00Z",
            "credentialSubject": {"id": "did:example:abcdefgh", "alumniOf": "The School of Examples"},
        }
        public = "z6MkrJVnaZkeFzdQyMZu1cgjg7k1pZZ6pvBQ7XJPt4swbTQ2"
        proof = {"type": "DataIntegrityProof", "cryptosuite": "eddsa-jcs-2022", "created": "2023-02-24T23:36:38Z",
                 "verificationMethod": f"did:key:{public}#{public}", "proofPurpose": "assertionMethod",
                 "@context": document["@context"]}
        self.assertEqual(hash_data(document, proof).hex(),
                         "66ab154f5c2890a140cb8388a22a160454f80575f6eae09e5a097cabe539a1db"
                         "59b7cb6251b8991add1ce0bc83107e3db9dbbab5bd2c28f687db1a03abc92f19")
        secret = from_multibase("z3u2en7t5LR2WtQH5PfFqMqwVHBeXouLzo6haApm8XHqvjxq")[2:]
        signature = SigningKey(secret).sign(hash_data(document, proof)).signature
        self.assertEqual(multibase(signature), "z2HnFSSPPBzR36zdDgK8PbEHeXbR56YF24jwMpt3R1eHXQzJDMWS93FCzpvJpwTWd3GAVFuUfjoJdcnTMuVor51aX")
        signed = {**document, "proof": {**proof, "proofValue": multibase(signature)}}
        verify_document(signed, f"did:key:{public}", {proof["verificationMethod"]: from_multikey(public)},
                        "assertionMethod")

    def test_sign_verify(self):
        signed = sign_document(VC, self.wallet, DID + "#key-1", "assertionMethod")
        self.assertEqual(signed["proof"]["cryptosuite"], "eddsa-jcs-2022")
        self.assertEqual(signed["proof"]["@context"], VC["@context"])
        self.assertTrue(signed["proof"]["proofValue"].startswith("z"))
        verify_document(signed, DID, self.keys, "assertionMethod")

    def test_tampering_fails(self):
        signed = sign_document(VC, self.wallet, DID + "#key-1", "assertionMethod")
        tampered = copy.deepcopy(signed)
        tampered["credentialSubject"]["recommendedLimit"]["value"] = "50000"
        with self.assertRaises(ProofError):
            verify_document(tampered, DID, self.keys, "assertionMethod")

    def test_wrong_key_purpose_and_controller_fail(self):
        signed = sign_document(VC, self.wallet, DID + "#key-1", "assertionMethod")
        other = {DID + "#key-1": xrpl_public_key(Wallet.create().public_key)}
        with self.assertRaises(ProofError):
            verify_document(signed, DID, other, "assertionMethod")
        with self.assertRaises(ProofError):
            verify_document(signed, DID, self.keys, "authentication")
        with self.assertRaises(ProofError):
            verify_document(signed, "did:xrpl:777:rOutro", self.keys, "assertionMethod")
        wrong_suite = copy.deepcopy(signed)
        wrong_suite["proof"]["cryptosuite"] = "eddsa-rdfc-2022"
        with self.assertRaises(ProofError):
            verify_document(wrong_suite, DID, self.keys, "assertionMethod")

    def test_challenge_and_domain(self):
        vp = {"@context": ["https://www.w3.org/ns/credentials/v2"], "type": ["VerifiablePresentation"],
              "holder": DID, "verifiableCredential": [VC]}
        signed = sign_document(vp, self.wallet, DID + "#key-1", "authentication", challenge="abc", domain="did:x")
        verify_document(signed, DID, self.keys, "authentication", challenge="abc", domain="did:x")
        with self.assertRaises(ProofError):
            verify_document(signed, DID, self.keys, "authentication", challenge="outro", domain="did:x")
        with self.assertRaises(ProofError):
            verify_document(signed, DID, self.keys, "authentication", challenge="abc", domain="did:y")

    def test_floats_rejected(self):
        with self.assertRaises(ValueError):
            jcs({"value": 1.5})

    def test_encrypt_decrypt(self):
        holder = PrivateKey.generate()
        signed = sign_document(VC, self.wallet, DID + "#key-1", "assertionMethod")
        envelope = encrypt_vc(signed, bytes(holder.public_key), "did:xrpl:777:rTomador#key-x25519")
        self.assertEqual(envelope["version"], 3)
        self.assertEqual(envelope["algorithm"], "X25519-XSalsa20-Poly1305-SealedBox")
        self.assertEqual(decrypt_vc(envelope, holder), signed)
        with self.assertRaises(ValueError):
            decrypt_vc(envelope, PrivateKey.generate())

    def test_multikey_roundtrip(self):
        key = xrpl_public_key(self.wallet.public_key)
        encoded = multikey(key)
        self.assertTrue(encoded.startswith("z6Mk"))
        self.assertEqual(from_multikey(encoded), key)


if __name__ == "__main__":
    unittest.main()
