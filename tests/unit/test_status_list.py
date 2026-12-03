"""Offline checks of the W3C Bitstring Status List used for VC revocation (no ledger, no IPFS).

Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from xrpl.wallet import Wallet

from src.pistis.application import dids, status_list
from src.pistis.infrastructure.document_crypto import ProofError, multikey, sign_document, xrpl_public_key
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.storage.json_store import JsonStore


class FakeIPFS:
    def __init__(self):
        self.documents = {}

    def add_json(self, document):
        cid = "bafy" + "a" * 50 + str(len(self.documents)).zfill(4)
        self.documents[cid] = copy.deepcopy(document)
        return cid

    def get_json(self, uri):
        return copy.deepcopy(self.documents[uri.removeprefix("ipfs://")])


class FakeContext:
    def __init__(self, directory, wallet):
        self.state = JsonStore(Path(directory) / "state.json")
        self.ipfs = FakeIPFS()
        self._wallet = wallet

    def address(self, role):
        return self._wallet.address

    def wallet(self, role):
        return self._wallet


def did_document(wallet, status_uri=None):
    identifier = dids.did_id(wallet.address)
    document = {
        "@context": list(dids.DID_CONTEXT), "id": identifier,
        "verificationMethod": [{"id": identifier + "#key-1", "type": "Multikey", "controller": identifier,
                                "publicKeyMultibase": multikey(xrpl_public_key(wallet.public_key))}],
        "authentication": ["#key-1"], "assertionMethod": ["#key-1"],
        "service": [{"id": identifier + "#metodologia", "type": dids.METHODOLOGY_SERVICE,
                     "serviceEndpoint": "ipfs://bafy" + "m" * 50}],
    }
    if status_uri:
        document["service"].append({"id": identifier + "#status-list", "type": dids.STATUS_LIST_SERVICE,
                                    "serviceEndpoint": status_uri})
    return document


class EncodingTest(unittest.TestCase):
    def test_roundtrip_and_bit_order(self):
        bits = bytearray(status_list.SIZE // 8)
        bits[0] = 0x80  # index 0 = leftmost bit of the first byte
        bits[-1] = 0x01  # last index = rightmost bit of the last byte
        encoded = status_list.encode(bits)
        self.assertTrue(encoded.startswith("u"))
        self.assertNotIn("=", encoded)
        decoded = status_list.decode(encoded)
        self.assertEqual(decoded, bits)
        self.assertEqual(len(decoded) * 8, status_list.SIZE)
        self.assertTrue(status_list.is_set(decoded, 0))
        self.assertFalse(status_list.is_set(decoded, 1))
        self.assertFalse(status_list.is_set(decoded, 7))
        self.assertTrue(status_list.is_set(decoded, status_list.SIZE - 1))
        self.assertFalse(status_list.is_set(decoded, status_list.SIZE - 2))

    def test_decode_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            status_list.decode("z" + status_list.encode(bytes(status_list.SIZE // 8))[1:])
        with self.assertRaises(ValueError):
            status_list.decode(status_list.encode(bytes(16)))  # shorter than the minimum size
        with self.assertRaises(ValueError):
            status_list.decode("unot-gzip")

    def test_entry(self):
        did = "did:xrpl:777:rEmissor"
        self.assertEqual(status_list.entry(did, 7), {
            "id": did + "#status-list-7", "type": "BitstringStatusListEntry", "statusPurpose": "revocation",
            "statusListIndex": "7", "statusListCredential": did + "#status-list"})


class StateTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.wallet = Wallet.create()
        self.ctx = FakeContext(self.directory.name, self.wallet)

    def tearDown(self):
        self.directory.cleanup()

    def test_allocate(self):
        self.assertEqual([status_list.allocate(self.ctx) for _ in range(3)], [0, 1, 2])
        self.assertEqual(self.ctx.state.read()["status_list"]["next_index"], 3)
        self.ctx.state.update(status_list={**self.ctx.state.read()["status_list"], "next_index": status_list.SIZE})
        with self.assertRaises(ValueError):
            status_list.allocate(self.ctx)

    def test_revoke_sets_bit_and_publishes(self):
        index = status_list.allocate(self.ctx)
        with mock.patch.object(dids, "resolve", side_effect=LedgerError("entryNotFound")):
            self.assertFalse(status_list.is_revoked_locally(self.ctx, index))
            result = status_list.revoke(self.ctx, index)
            self.assertFalse(result["did_updated"])
            self.assertTrue(status_list.is_revoked_locally(self.ctx, index))
            again = status_list.revoke(self.ctx, index)  # a retry republishes, so a failed DIDSet can be redone
            self.assertTrue(again["already_revoked"])
            self.assertTrue(status_list.is_revoked_locally(self.ctx, index))
        self.assertEqual(self.ctx.state.read()["status_list_uri"], again["uri"])
        with self.assertRaises(ValueError):
            status_list.revoke(self.ctx, index + 1)  # never allocated

    def test_unreachable_did_is_not_taken_as_missing(self):
        index = status_list.allocate(self.ctx)
        with mock.patch.object(dids, "resolve", side_effect=LedgerError("Não foi possível consultar o nó XRPL configurado.")):
            with self.assertRaises(LedgerError):
                status_list.revoke(self.ctx, index)

    def test_republished_did_keeps_custom_entries(self):
        did = dids.did_id(self.wallet.address)
        current = {"id": did, "service": [{"id": did + "#extra", "type": "Custom", "serviceEndpoint": "https://x"},
                                          {"id": did + "#status-list", "type": dids.STATUS_LIST_SERVICE,
                                           "serviceEndpoint": "ipfs://old"}]}
        updated = status_list._with_status_service(current, "ipfs://new")
        self.assertEqual([s["serviceEndpoint"] for s in updated["service"]], ["https://x", "ipfs://new"])
        self.assertEqual(current["service"][1]["serviceEndpoint"], "ipfs://old")  # the input is not changed


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.wallet = Wallet.create()
        self.ctx = FakeContext(self.directory.name, self.wallet)
        self.did = dids.did_id(self.wallet.address)
        self.index = status_list.allocate(self.ctx)
        with mock.patch.object(dids, "resolve", side_effect=LedgerError("entryNotFound")):
            self.uri = status_list.publish(self.ctx)["uri"]
        self.entry = status_list.entry(self.did, self.index)

    def tearDown(self):
        self.directory.cleanup()

    def check(self, entry=None, document=None):
        document = document or did_document(self.wallet, self.ctx.state.read()["status_list_uri"])
        with mock.patch.object(dids, "resolve", return_value={"document": document}):
            status_list.check_entry(self.ctx, entry or self.entry, self.did)

    def test_valid(self):
        self.check()
        with mock.patch.object(dids, "resolve", return_value={"document": did_document(self.wallet, self.uri)}):
            status_list.check(self.ctx, {"issuer": self.did, "credentialStatus": self.entry})

    def test_revoked(self):
        with mock.patch.object(dids, "resolve", side_effect=LedgerError("entryNotFound")):
            status_list.revoke(self.ctx, self.index)
        with self.assertRaisesRegex(ProofError, "revogada"):
            self.check()
        # The DID still pointing to the old list keeps the VC valid: the ledger anchor is what counts.
        self.check(document=did_document(self.wallet, self.uri))

    def test_tampered_proof(self):
        cid = self.uri.removeprefix("ipfs://")
        self.ctx.ipfs.documents[cid]["credentialSubject"]["encodedList"] = status_list.encode(
            b"\xff" * (status_list.SIZE // 8))
        with self.assertRaises(ProofError):
            self.check()

    def test_list_signed_by_other_key(self):
        other = Wallet.create()
        forged = sign_document(self.ctx.ipfs.get_json(self.uri), other, self.did + "#key-1", "assertionMethod")
        uri = "ipfs://" + self.ctx.ipfs.add_json(forged)
        with self.assertRaises(ProofError):
            self.check(document=did_document(self.wallet, uri))

    def test_other_did_list(self):
        other = dids.did_id(Wallet.create().address)
        for entry in ({**self.entry, "statusListCredential": other + "#status-list"},
                      {**self.entry, "statusPurpose": "suspension"},
                      {**self.entry, "statusListIndex": str(status_list.SIZE)},
                      {**self.entry, "statusListIndex": 3}):
            with self.assertRaises(ProofError):
                self.check(entry=entry)

    def test_missing_status(self):
        with self.assertRaises(ProofError):
            status_list.check(self.ctx, {"issuer": self.did})
        with self.assertRaises(ProofError):
            self.check(document=did_document(self.wallet))  # DID without #status-list


if __name__ == "__main__":
    unittest.main()
