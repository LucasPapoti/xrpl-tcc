"""Testes offline de tests/redes/privada.py (N12): conferência entre validadores sem nó."""

import unittest
from unittest.mock import patch

from tests.redes import privada

LOAN_ID = "AB" * 32
H_OK, H_REJ, H_NAO = "11" * 32, "22" * 32, "33" * 32


def fake_rpc(divergente=None):
    """Três validadores; ``divergente`` = nº do nó que devolve um meta diferente em H_OK."""
    def rpc(url, method, timeout=10, **params):
        no = int(url.rsplit(":", 1)[1]) - 5300
        if method == "tx":
            h = params["transaction"]
            if h == H_NAO:
                return {"error": "txnNotFound"}
            meta = {"TransactionResult": "tesSUCCESS" if h == H_OK else "tecNO_PERMISSION",
                    "TransactionIndex": 0,
                    "AffectedNodes": [{"CreatedNode": {"LedgerEntryType": "Loan",
                                                       "LedgerIndex": LOAN_ID}}] if h == H_OK else []}
            if no == divergente and h == H_OK:
                meta = {**meta, "TransactionIndex": 1}
            return {"validated": True, "ledger_index": 100 if h == H_OK else 101, "meta": meta}
        if method == "ledger":
            return {"ledger": {"ledger_hash": f"HASH{params['ledger_index']}"}}
        if method == "ledger_entry":
            return {"node": {"index": LOAN_ID, "CredentialIssuer": "rEmissor",
                             "CredentialType": "AA"}}
        raise AssertionError(method)
    return rpc


REG = {"id": "C01", "transacoes": [
    {"hash": H_OK, "tx_type": "LoanSet", "label": "controle", "included": True,
     "result": "tesSUCCESS", "ledger_index": 100},
    {"hash": H_REJ, "tx_type": "LoanSet", "label": "examinada", "included": True,
     "result": "tecNO_PERMISSION", "ledger_index": 101},
    {"hash": H_NAO, "tx_type": "VaultCreate", "label": "temMALFORMED", "included": False,
     "engine_result": "temMALFORMED", "result": None, "ledger_index": None}],
    "transacao_examinada": {"hash": H_REJ, "tx_type": "LoanSet", "included": True,
                            "result": "tecNO_PERMISSION", "ledger_index": 101}}


class ConferirTests(unittest.TestCase):
    def test_iguais_nos_tres_nos(self):
        with patch.object(privada, "rpc_em", side_effect=fake_rpc()):
            c = privada.conferir_registro(REG, (1, 3, 5))
        self.assertEqual(c["transacoes"], 3)
        self.assertEqual(c["iguais_em_todos"], 3)
        self.assertEqual(c["divergencias"], [])
        com_loan = [x for x in c["loanset"] if x["loan_id"]]
        self.assertEqual(len(com_loan), 1)
        self.assertTrue(all(p["existe"] for p in com_loan[0]["por_no"].values()))
        sem_loan = [x for x in c["loanset"] if not x["loan_id"]]
        self.assertEqual(sem_loan[0]["resultado"], "tecNO_PERMISSION")

    def test_meta_divergente_e_apontado(self):
        with patch.object(privada, "rpc_em", side_effect=fake_rpc(divergente=5)):
            c = privada.conferir_registro(REG, (1, 3, 5))
        self.assertEqual(c["divergencias"], [H_OK])

    def test_resumo(self):
        with patch.object(privada, "rpc_em", side_effect=fake_rpc()):
            c = privada.conferir_registro(REG, (1, 3, 5))
        self.assertIn("3/3 iguais", privada.resumo_conferencia(c))


if __name__ == "__main__":
    unittest.main()
