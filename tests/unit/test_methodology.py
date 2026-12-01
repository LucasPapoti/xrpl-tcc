"""Issuer methodology: publication with real CIDs and the class ceilings applied at issuance.

Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import json
import unittest
from unittest import mock

from src.pistis.application import methodology
from src.pistis.application.emissor_de_credenciais.operations import assessment

TYPE_B = "PISTIS:CREDIT-ELIG:B:v1"


class FakeIPFS:
    def __init__(self):
        self.documents = {}

    def add_json(self, document):
        cid = "bafy" + str(len(self.documents)).rjust(40, "0")
        self.documents[cid] = json.loads(json.dumps(document))
        return cid


class FakeState:
    def __init__(self, values=None):
        self.values = values or {}

    def read(self):
        return self.values


def catalog():
    return json.loads(methodology.CATALOG_FILE.read_text(encoding="utf-8"))


class MethodologyTest(unittest.TestCase):
    def test_every_catalog_type_has_rules(self):
        rules = methodology.bundled_rules()
        kinds = [entry["credentialType"] for entry in methodology.catalog_types(catalog())]
        self.assertEqual(sorted(kinds), sorted(rules))
        for kind in kinds:
            self.assertIn("validadeDias", rules[kind]["parametros"])

    def test_class_ceilings_decrease_with_risk(self):
        rules = methodology.bundled_rules()
        ceilings = [rules[f"PISTIS:CREDIT-ELIG:{c}:v1"]["parametros"] for c in "ABC"]
        limits = [float(p["limiteRecomendadoMaximo"]["value"]) for p in ceilings]
        self.assertEqual(limits, sorted(limits, reverse=True))
        self.assertEqual([p["prazoMaximoDias"] for p in ceilings], [360, 180, 90])

    def test_publish_replaces_placeholders_with_real_cids(self):
        ipfs = FakeIPFS()
        catalog_cid, published = methodology.publish(ipfs, catalog())
        stored = ipfs.documents[catalog_cid]
        for entry in methodology.catalog_types(stored):
            self.assertIn(entry["cid"], ipfs.documents)
            self.assertEqual(ipfs.documents[entry["cid"]]["credentialType"], entry["credentialType"])
            self.assertEqual(entry["uri"], "ipfs://" + entry["cid"])
        self.assertEqual(published[TYPE_B]["parametros"]["prazoMaximoDias"], 180)
        self.assertEqual(stored["emissor"]["nome"], "Emissor de Credenciais Pistis (PoC)")

    def test_publish_refuses_type_without_rules(self):
        document = catalog()
        document["roles"][1]["credenciais"].append({"credentialType": "PISTIS:CREDIT-ELIG:Z:v1"})
        with self.assertRaisesRegex(ValueError, "Não há regras"):
            methodology.publish(FakeIPFS(), document)

    def test_parameters_prefer_published_state(self):
        ctx = mock.Mock(state=FakeState({"methodology_rules": {TYPE_B: {"uri": "ipfs://x", "parametros": {"validadeDias": 1}}}}))
        self.assertEqual(methodology.parameters(ctx, TYPE_B)["uri"], "ipfs://x")
        ctx = mock.Mock(state=FakeState())
        self.assertEqual(methodology.parameters(ctx, TYPE_B)["parametros"]["validadeDias"], 60)
        with self.assertRaisesRegex(ValueError, "não define"):
            methodology.parameters(ctx, "PISTIS:OUTRO:v1")

    def test_expiration_defaults_to_validity_and_never_exceeds_it(self):
        now = 800_000_000
        self.assertEqual(methodology.expiration("", 60, now), now + 60 * 86400)
        self.assertEqual(methodology.expiration(str(now + 86400), 60, now), now + 86400)
        with self.assertRaisesRegex(ValueError, "validade de 60 dias"):
            methodology.expiration(str(now + 61 * 86400), 60, now)
        with self.assertRaisesRegex(ValueError, "futuro"):
            methodology.expiration(str(now - 1), 60, now)


class AssessmentTest(unittest.TestCase):
    ceilings = methodology.bundled_rules()[TYPE_B]["parametros"]

    def test_defaults_are_the_class_ceilings(self):
        result = assessment({}, TYPE_B, self.ceilings)
        self.assertEqual((result["riskClass"], result["recommendedLimit"]["value"], result["maxTermDays"]),
                         ("B", "500", 180))

    def test_below_ceiling_is_kept(self):
        result = assessment({"recommended_limit": "250", "max_term_days": "90"}, TYPE_B, self.ceilings)
        self.assertEqual((result["recommendedLimit"]["value"], result["maxTermDays"]), ("250", 90))

    def test_above_ceiling_is_refused(self):
        with self.assertRaisesRegex(ValueError, "teto da classe B"):
            assessment({"recommended_limit": "501"}, TYPE_B, self.ceilings)
        with self.assertRaisesRegex(ValueError, "máximo da classe B"):
            assessment({"max_term_days": "181"}, TYPE_B, self.ceilings)

    def test_class_comes_from_the_type(self):
        with self.assertRaisesRegex(ValueError, "classe de risco é a do tipo"):
            assessment({"risk_class": "A"}, TYPE_B, self.ceilings)


if __name__ == "__main__":
    unittest.main()
