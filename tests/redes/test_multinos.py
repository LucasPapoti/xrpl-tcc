"""N16 (``tests/redes/multinos.py``), offline: nada aqui fala com nó, testnet ou IPFS.

Rodar: python -m unittest tests.redes.test_multinos -v
"""

import os
import unittest
from collections import Counter
from unittest.mock import patch

from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.keypairs import sign as sign_message
from xrpl.models.transactions import Transaction
from xrpl.wallet import Wallet

from src.pistis.infrastructure.config import networks
from tests.redes import multinos as M


class FakeNo:
    """Nó que falha se for contatado (o bloqueio tem de vir antes de qualquer RPC)."""

    def __init__(self):
        self.profile = networks.PROFILES["testnet"]
        self.chamadas = 0

    def rpc(self, method, **params):
        self.chamadas += 1
        raise AssertionError(f"RPC {method} não deveria ser chamado")

    conta = rpc


class TestMultinos(unittest.TestCase):
    def test_abba_e_equilibrio(self):
        self.assertEqual("".join(M.direcao(i) for i in range(8)), "ABBAABBA")
        for inicio in (0, 30, 60, 90):
            c = Counter(M.direcao(i) for i in range(inicio, inicio + 30))
            self.assertEqual(c, {"A": 15, "B": 15})

    def test_papeis_por_no(self):
        self.assertEqual(M.papeis_por_no("A"), ("t1", "t2"))
        self.assertEqual(M.papeis_por_no("B"), ("t2", "t1"))
        with self.assertRaises(ValueError):
            M.papeis_por_no("C")

    def test_hash_local_igual_ao_do_xrpl_py(self):
        w = Wallet.create()
        tx = {"TransactionType": "DIDDelete", "Account": w.address, "Sequence": 7,
              "Fee": "10", "LastLedgerSequence": 123, "SigningPubKey": w.public_key}
        tx["TxnSignature"] = sign_message(encode_for_signing(tx), w.private_key)
        blob = encode(tx)
        self.assertEqual(M.tx_hash(blob), Transaction.from_xrpl(tx).get_hash())

    def test_pares_sem_ips_de_terceiros(self):
        peers = {"t1": [{"address": "127.0.0.1:50000", "public_key": "n9T2", "inbound": True},
                        {"address": "203.0.113.5:51235", "public_key": "n9X"},
                        {"address": "198.51.100.7:51235", "public_key": "n9Y"}],
                 "t2": [{"address": "198.51.100.7:51235", "public_key": "n9Y"}]}
        out = M.analisar_pares(peers, {"t1": "n9T1", "t2": "n9T2"}, {"198.51.100.7"})
        self.assertTrue(out["t1_t2_pares_diretos"])
        self.assertTrue(out["t1"]["par_direto_com_t2"])
        self.assertFalse(out["t2"]["par_direto_com_t1"])
        self.assertEqual(out["t1"]["peers_que_sao_o_servidor_publico"], 1)
        self.assertEqual(out["t2"]["peers"], 1)
        texto = repr(out)
        self.assertNotIn("203.0.113.5", texto)
        self.assertNotIn("198.51.100.7", texto)
        sem = M.analisar_pares({"t1": peers["t1"][1:], "t2": peers["t2"]},
                               {"t1": "n9T1", "t2": "n9T2"}, set())
        self.assertFalse(sem["t1_t2_pares_diretos"])

    def test_propagacao_relativa_ao_no_de_submissao(self):
        linha = {"no_submissao": "t2", "no_outro": "t1", "t2_proposta_ms": "2.0",
                 "t1_proposta_ms": "5.5", "publico_proposta_ms": "300", "t2_validada_ms": "3000",
                 "t1_validada_ms": "3001", "publico_validada_ms": ""}
        g = M.propagacao_linha(linha)
        self.assertEqual(g["submissor_proposta_ms"], 2.0)
        self.assertEqual(g["dif_outro_menos_submissor_proposta_ms"], 3.5)
        self.assertEqual(g["dif_publico_menos_submissor_proposta_ms"], 298.0)
        self.assertIsNone(g["dif_publico_menos_submissor_validada_ms"])

    def test_agregacao_exclui_piloto_fila_e_falhas(self):
        def linha(janela, rotulo, ms_, res="tesSUCCESS", eng="tesSUCCESS", exc="False",
                  d="A", no="t1"):
            return {"janela": janela, "condicao": "par", "direcao": d, "rotulo": rotulo,
                    "resultado": res, "engine_result": eng, "excluida": exc, "hash": "H",
                    "no_submissao": no, "no_outro": M.OUTRO[no], "submit_validado_ms": ms_,
                    "ledgers_ate_validar": "1", "fee_drops": "10", "blob_bytes": "200",
                    "metodo_espera": "ws", "incluida": "True"}
        linhas = [linha("j1", "CredentialCreate", "3000"), linha("j1", "CredentialCreate", "3200"),
                  linha("piloto", "CredentialCreate", "9999"),
                  linha("j1", "CredentialCreate", "50", eng="terQUEUED", exc="True"),
                  linha("j1", "CredentialCreate", "3100", res="tecNO_PERMISSION"),
                  linha("j1", "CredentialAccept", "2900", d="B", no="t2")]
        ag = M.agregar_linhas(linhas, [], [])
        k = "par | A | CredentialCreate"
        self.assertEqual(ag["por_transacao"][k]["n"], 2)
        self.assertEqual(ag["por_transacao"][k]["submit_validado_ms"]["mediana"], 3100)
        self.assertEqual(ag["por_transacao"]["todas | AB | CredentialAccept"]["n"], 1)
        self.assertEqual(len(ag["excluidas_terQUEUED_tel_tef"]), 1)
        self.assertEqual(ag["taxas_drops_total"], 60)

    def test_leitura_repetida_uma_vez_e_submit_nunca(self):
        import requests

        class Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return {"result": {"ok": True}}

        class Sessao:
            def __init__(self, falhas):
                self.falhas, self.posts = falhas, 0

            def post(self, url, json=None, timeout=None):
                self.posts += 1
                if self.falhas:
                    self.falhas -= 1
                    raise requests.ConnectionError("RemoteDisconnected")
                return Resp()

        no = M.No("t1", M.NOS["t1"])
        antes = M.No.reconexoes
        no._s = Sessao(1)
        self.assertEqual(no.rpc("server_info"), {"ok": True})
        self.assertEqual((no._s.posts, M.No.reconexoes - antes), (2, 1))
        no._s = Sessao(1)
        with self.assertRaises(requests.ConnectionError):
            no.rpc("submit", tx_blob="00")
        self.assertEqual(no._s.posts, 1)
        no._s = Sessao(2)
        with self.assertRaises(requests.ConnectionError):
            no.rpc("account_info", account="r")

    def test_submissao_bloqueada_sem_opt_in_antes_de_qualquer_rpc(self):
        no = FakeNo()
        med = M.Medidor({"t1": no}, {}, "teste", "par", {})
        env = {k: v for k, v in os.environ.items() if k != "PISTIS_PUBLIC_SUBMIT"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(networks.PublicSubmitBlocked):
                med.enviar("t1", {"TransactionType": "DIDDelete"}, Wallet.create(), "x", "y")
        self.assertEqual(no.chamadas, 0)


if __name__ == "__main__":
    unittest.main()
