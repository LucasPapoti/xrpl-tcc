"""Testes do IpfsStore (N03).

Rodar: python -m unittest tests.offchain.test_offchain tests.offchain.test_ipfs -v

- ``IpfsSemDaemonTest``: servidor HTTP falso numa thread e cálculo local de CID;
  não precisam de nó IPFS.
- ``IpfsComDaemonTest``: usam o kubo em ``IPFS_API`` (padrão 127.0.0.1:5001).
  Sem daemon a classe aparece como *skip*; com ``PISTIS_REQUIRE_IPFS=1`` a
  ausência do daemon vira erro, para que nenhum teste de IPFS passe pulado.
  O daemon só é consultado no ``setUpClass`` (importar o módulo não faz rede).
  Tudo o que os testes fixam (pin) é desfixado no ``tearDownClass``; os blocos
  ficam no repositório até um ``repo gc``.
"""

import functools
import hashlib
import json
import os
import random
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

import requests
from nacl.exceptions import CryptoError

from src.pistis.offchain import (
    ContentStore, Identity, IpfsError, IpfsIntegrityError, IpfsStore, IpfsTimeout,
    IpfsUnavailable, decrypt_from_holder, encrypt_for_holder, issue_credit_eligibility,
    make_store,
)
from src.pistis.offchain.ipfs import (
    ADD_PARAMS, USER_AGENT, cas_uri_to_ipfs, cid_raw_sha256, ipfs_up, parse_cid,
    verify_raw_local, _b32_decode, _b32_encode,
)
from src.pistis.offchain.storage import uri_hex
from tests.offchain.test_offchain import CLAIMS, CREDENTIAL_TYPE

API = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
REQUIRE = os.getenv("PISTIS_REQUIRE_IPFS") == "1"
IPFS_BIN = os.getenv("IPFS_BIN") or r"C:\Poli\TCC\redes\nos\ipfs\bin\ipfs.exe"

# CIDs de referência (kubo 0.43.2, ADD_PARAMS) dos arquivos fixos dos testes; servem
# para detectar mudança de padrão do kubo ou da configuração Import.* do nó.
REFERENCE_CIDS = {
    (300 * 1024, 300): "bafybeihmpwsrzzgownszwbob6kuzdigx47kgl73itx3vvkhox7zwpv566u",
    (2 * 1024 * 1024, 2048): "bafybeibppw6gyykyesq7qrziljsaxpw2ajeboyu4xyp3x7paxlh6jbrfnq",
}
SMALL_DOC = b'{"exemplo":"documento ficticio N03"}'
SMALL_CID = "bafkreibnpp3ltjnhljjaw4ea6xwqxnxs3jkabhfqvskihnhjaxdvw26w6m"


def make_vc_ciphertext(issuer, holder):
    vc = issue_credit_eligibility(issuer, holder.did, CREDENTIAL_TYPE, CLAIMS,
                                  "2026-11-25T00:00:00Z", "2027-05-24T00:00:00Z")
    return vc, encrypt_for_holder(vc, holder.signing_key.verify_key)


def fixed_bytes(n, seed):
    return random.Random(seed).randbytes(n)


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@functools.lru_cache(maxsize=1)
def daemon_up():
    return ipfs_up(API)


# --- servidor falso -------------------------------------------------------------------------

class FakeKubo:
    """API mínima do kubo: /api/v0/add, /api/v0/cat e /api/v0/version, só POST.

    ``override[path]`` troca a resposta de um comando: chaves ``status``,
    ``body``, ``ctype``, ``delay`` (segundos antes de responder),
    ``content_length`` (cabeçalho maior que o corpo simula conexão cortada) e
    ``x_content_length``. Só ``delay`` mantém a resposta normal depois da espera.
    """

    def __init__(self):
        self.requests = []
        self.add_hash = None      # Hash devolvido pelo add (None = sha256 raw do corpo)
        self.cat_body = b""
        self.status = 200
        self.override = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, code, body, ctype="application/json", headers=None,
                       content_length=None):
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length",
                                     str(len(body) if content_length is None else content_length))
                    for k, v in (headers or {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(body)
                except ConnectionError:
                    pass  # o cliente já desistiu (teste de timeout)

            def do_GET(self):
                fake.requests.append({"method": "GET", "path": self.path,
                                      "headers": dict(self.headers)})
                self._reply(405, b"405 - Method Not Allowed", "text/plain")

            def do_POST(self):
                url = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                fake.requests.append({"method": "POST", "path": url.path,
                                      "query": {k: v[0] for k, v in parse_qs(url.query).items()},
                                      "headers": dict(self.headers), "body": body})
                ov = fake.override.get(url.path)
                if ov:
                    time.sleep(ov.get("delay", 0))
                    if "body" in ov or "status" in ov:
                        xl = ov.get("x_content_length")
                        return self._reply(ov.get("status", 200), ov.get("body", b""),
                                           ov.get("ctype", "application/json"),
                                           {"X-Content-Length": str(xl)} if xl is not None else None,
                                           ov.get("content_length"))
                if fake.status != 200:
                    return self._reply(fake.status, json.dumps(
                        {"Message": "erro simulado", "Code": 0, "Type": "error"}).encode())
                if url.path == "/api/v0/add":
                    payload = body.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
                    cid = fake.add_hash or cid_raw_sha256(payload)
                    return self._reply(200, json.dumps(
                        {"Name": "blob", "Hash": cid, "Size": str(len(payload))}).encode() + b"\n")
                if url.path == "/api/v0/cat":
                    return self._reply(200, fake.cat_body, "text/plain",
                                       {"X-Content-Length": str(len(fake.cat_body))})
                if url.path == "/api/v0/version":
                    return self._reply(200, b'{"Version":"0.0.0-falso"}')
                self._reply(404, b"404 page not found", "text/plain")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.api = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class IpfsSemDaemonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.issuer, cls.holder = Identity.generate(), Identity.generate()
        cls.vc, cls.ciphertext = make_vc_ciphertext(cls.issuer, cls.holder)

    def setUp(self):
        self.fake = FakeKubo()
        self.store = IpfsStore(self.fake.api, timeout=5)

    def tearDown(self):
        self.fake.close()

    # formato do URI e parâmetros do add
    def test_put_uri_format_and_add_params(self):
        uri = self.store.put(self.ciphertext)
        cid = uri[len("ipfs://"):]
        self.assertTrue(uri.startswith("ipfs://b"))
        self.assertFalse(cid.startswith("Qm"))
        self.assertEqual(cid, cid_raw_sha256(self.ciphertext))
        self.assertEqual(len(uri.encode()), 66)
        self.assertLessEqual(len(bytes.fromhex(uri_hex(uri))), 256)
        req = self.fake.requests[-1]
        self.assertEqual((req["method"], req["path"]), ("POST", "/api/v0/add"))
        self.assertEqual(req["query"], {**ADD_PARAMS, "pin": "true"})
        self.assertEqual(ADD_PARAMS["inline"], "false")
        self.assertEqual(ADD_PARAMS["max-file-links"], "174")
        self.assertEqual(req["headers"].get("User-Agent"), USER_AGENT)
        self.assertNotIn("Authorization", req["headers"])

    def test_verify_uses_only_hash_with_same_params(self):
        uri = self.store.put(self.ciphertext)
        self.assertTrue(self.store.verify(uri, self.ciphertext))
        self.assertFalse(self.store.verify(uri, self.ciphertext + b"x"))
        req = self.fake.requests[-1]
        self.assertEqual(req["query"], {**ADD_PARAMS, "only-hash": "true", "pin": "false"})

    def test_all_calls_are_post(self):
        uri = self.store.put(self.ciphertext)
        self.fake.cat_body = self.ciphertext
        self.store.get(uri)
        self.store.version()
        self.assertTrue(self.fake.requests)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"POST"})
        self.assertEqual(requests.get(self.fake.api + "/api/v0/version").status_code, 405)

    def test_get_posts_cat_and_checks_raw_digest(self):
        uri = self.store.put(self.ciphertext)
        self.fake.cat_body = self.ciphertext
        self.assertEqual(self.store.get(uri), self.ciphertext)
        req = self.fake.requests[-1]
        self.assertEqual(req["path"], "/api/v0/cat")
        self.assertEqual(req["query"], {"arg": uri[7:], "timeout": "4s"})  # prazo do kubo
        self.fake.cat_body = self.ciphertext[:-1] + bytes([self.ciphertext[-1] ^ 1])
        with self.assertRaisesRegex(IpfsIntegrityError, "não confere") as ctx:
            self.store.get(uri)
        self.assertIsInstance(ctx.exception, ValueError)

    def test_get_dag_pb_verifies_with_only_hash(self):
        data = b"conteudo dag-pb simulado"
        dag_cid = "b" + _b32_encode(bytes.fromhex("01701220") + hashlib.sha256(b"raiz").digest())
        uri = "ipfs://" + dag_cid
        self.fake.cat_body = data
        self.fake.add_hash = dag_cid
        self.assertEqual(self.store.get(uri), data)
        self.assertEqual([r["path"] for r in self.fake.requests], ["/api/v0/cat", "/api/v0/add"])
        self.assertEqual(self.fake.requests[-1]["query"].get("only-hash"), "true")
        self.fake.add_hash = cid_raw_sha256(b"outro")  # o recálculo dá outro CID
        with self.assertRaises(IpfsIntegrityError):
            self.store.get(uri)

    def test_get_truncated_is_error(self):
        uri = self.store.put(self.ciphertext)
        # 200 com corpo menor que X-Content-Length (erro no meio do stream, via trailer)
        self.fake.override["/api/v0/cat"] = {"body": self.ciphertext[:500], "ctype": "text/plain",
                                             "x_content_length": len(self.ciphertext)}
        with self.assertRaisesRegex(IpfsError, "truncado") as ctx:
            self.store.get(uri)
        self.assertNotIsInstance(ctx.exception, IpfsUnavailable)
        # conexão cortada antes do fim do corpo (daemon cai no meio do cat)
        self.fake.override["/api/v0/cat"] = {"body": self.ciphertext[:500], "ctype": "text/plain",
                                             "content_length": len(self.ciphertext)}
        with self.assertRaisesRegex(IpfsError, "interrompida") as ctx:
            self.store.get(uri)
        self.assertNotIsInstance(ctx.exception, IpfsUnavailable)

    def test_uri_limit_is_structural(self):
        # Com CIDv1 sha256 o URI tem sempre 66 bytes (raw e dag-pb); o limite de 256
        # bytes do XLS-70 é conferido por uri_hex, que put sempre chama.
        dag = "ipfs://b" + _b32_encode(bytes.fromhex("01701220") + bytes(32))
        self.assertEqual(len(dag.encode()), 66)
        with self.assertRaisesRegex(ValueError, "excede 256"):
            uri_hex("ipfs://b" + "a" * 300)
        self.fake.add_hash = "b" + "a" * 300  # CID longo e inválido devolvido pelo daemon
        with self.assertRaises(IpfsError):
            self.store.put(b"qualquer")

    def test_put_rejects_cidv0_from_daemon(self):
        self.fake.add_hash = "QmeTL2AkGopZhzqy3qQYzJVSTtNTy7PXWs8UJtvVMeKpWV"
        with self.assertRaisesRegex(IpfsError, "CIDv0"):
            self.store.put(b"qualquer")

    def test_put_checks_raw_cid_independently(self):
        self.fake.add_hash = cid_raw_sha256(b"outro conteudo")  # CID válido, mas de outros bytes
        with self.assertRaisesRegex(IpfsError, "ADD_PARAMS"):
            self.store.put(b"qualquer")

    def test_scheme_errors(self):
        good = "ipfs://" + cid_raw_sha256(b"x")
        bad = ["pistis-cas://sha256/" + hashlib.sha256(b"x").hexdigest(),
               "https://ipfs.io/ipfs/" + cid_raw_sha256(b"x"),
               "ipfs://", "ipfs://QmeTL2AkGopZhzqy3qQYzJVSTtNTy7PXWs8UJtvVMeKpWV",
               good + "/arquivo.json", good + "?filename=a", good + "#x",
               "ipfs://" + cid_raw_sha256(b"x").upper(), "IPFS://" + cid_raw_sha256(b"x"),
               "ipfs://z" + "1" * 40, "ipfs://bafkreiinvalido!", "ipfs://b" + "a" * 9,
               "ipfs://" + SMALL_CID[:-1] + "n", None, b"ipfs://x"]
        for uri in bad:
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                self.store.get(uri)
        self.assertEqual(self.fake.requests, [])  # nada chega ao nó

    def test_non_canonical_base32_rejected(self):
        self.assertEqual(SMALL_CID, cid_raw_sha256(SMALL_DOC))
        alias = SMALL_CID[:-1] + "n"  # mesmos bytes, bits de preenchimento ≠ 0
        self.assertEqual(_b32_decode(alias[1:]), _b32_decode(SMALL_CID[1:]))
        with self.assertRaisesRegex(ValueError, "não canônico"):
            parse_cid(alias)
        self.assertEqual(parse_cid(SMALL_CID)["digest"], hashlib.sha256(SMALL_DOC).hexdigest())
        with self.assertRaises(ValueError):
            parse_cid(None)

    def test_unavailable(self):
        store = IpfsStore(f"http://127.0.0.1:{closed_port()}", timeout=3)
        with self.assertRaisesRegex(IpfsUnavailable, "start-offline"):
            store.put(b"x")
        with self.assertRaises(IpfsUnavailable):
            store.get("ipfs://" + cid_raw_sha256(b"x"))
        self.assertFalse(ipfs_up(store.api))
        self.assertTrue(issubclass(IpfsUnavailable, IpfsError))

    def test_read_timeout_is_not_unavailable(self):
        self.fake.override["/api/v0/cat"] = {"delay": 2}
        store = IpfsStore(self.fake.api, timeout=0.5)
        with self.assertRaisesRegex(IpfsTimeout, "possivelmente indisponível") as ctx:
            store.get("ipfs://" + cid_raw_sha256(b"x"))
        self.assertNotIsInstance(ctx.exception, IpfsUnavailable)
        self.assertEqual(self.fake.requests[-1]["query"]["timeout"], "1s")

    def test_invalid_api_url(self):
        for api in ("127.0.0.1:5001", "localhost", "http://127.0.0.1:5001x", "ftp://127.0.0.1:5001",
                    "http://", "http://127.0.0.1:5001/api/v0", "http://127.0.0.1:99999", 5001):
            with self.subTest(api=api):
                with self.assertRaises(ValueError):
                    IpfsStore(api)
                self.assertFalse(ipfs_up(api))
        self.assertEqual(IpfsStore(self.fake.api + "/").api, self.fake.api)

    def test_error_responses(self):
        cases = [
            ("403 text/plain (cara de navegador)",
             {"status": 403, "body": b"403 - Forbidden", "ctype": "text/plain"}, "HTTP 403"),
            ("500 sem JSON", {"status": 500, "body": b"internal", "ctype": "text/plain"},
             "HTTP 500: internal"),
            ("200 não JSON", {"body": b"<html>ok</html>", "ctype": "text/html"}, "não é JSON"),
            ("200 vazio", {"body": b""}, "resposta vazia"),
            ("200 JSON sem Hash", {"body": b'{"Name":"blob","Size":"3"}\n'}, "sem Hash"),
            ("200 JSON lista", {"body": b'["x"]\n'}, "fora do formato"),
        ]
        for name, override, pattern in cases:
            with self.subTest(name):
                self.fake.override["/api/v0/add"] = override
                with self.assertRaisesRegex(IpfsError, pattern) as ctx:
                    self.store.put(b"x")
                self.assertNotIsInstance(ctx.exception, IpfsUnavailable)

    def test_http_error_becomes_ipfs_error(self):
        self.fake.status = 500
        with self.assertRaisesRegex(IpfsError, "HTTP 500: erro simulado"):
            self.store.put(b"x")

    def test_token_header(self):
        store = IpfsStore(self.fake.api, token="token-de-teste")
        store.version()
        self.assertEqual(self.fake.requests[-1]["headers"].get("Authorization"),
                         "Bearer token-de-teste")

    # CID raw = sha256 (bafkrei), sem daemon
    def test_bafkrei_multihash_is_sha256(self):
        cid = cid_raw_sha256(self.ciphertext)
        self.assertTrue(cid.startswith("bafkrei"))
        raw = _b32_decode(cid[1:])
        self.assertEqual(raw[:4], bytes.fromhex("01551220"))
        self.assertEqual(raw[4:], hashlib.sha256(self.ciphertext).digest())
        self.assertEqual(parse_cid(cid)["digest"], hashlib.sha256(self.ciphertext).hexdigest())
        self.assertEqual(parse_cid(cid)["codec"], "raw")

    def test_verify_raw_local_and_cas_link(self):
        uri = "ipfs://" + cid_raw_sha256(self.ciphertext)
        self.assertTrue(verify_raw_local(uri, self.ciphertext))
        self.assertFalse(verify_raw_local(uri, self.ciphertext + b"\0"))
        with tempfile.TemporaryDirectory() as tmp:
            cas_uri = ContentStore(tmp).put(self.ciphertext)
        self.assertEqual(cas_uri_to_ipfs(cas_uri), uri)
        dag_pb = "ipfs://b" + _b32_encode(bytes.fromhex("01701220") + bytes(32))
        self.assertEqual(parse_cid(dag_pb[7:])["codec"], "dag-pb")
        with self.assertRaisesRegex(ValueError, "raw"):
            verify_raw_local(dag_pb, b"")

    def test_make_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsInstance(make_store(tmp, env={}), ContentStore)
            self.assertIsInstance(make_store(env={"PISTIS_STORE": "cas", "PISTIS_CAS_ROOT": tmp}),
                                  ContentStore)
        with mock.patch.dict(os.environ, {"IPFS_API_TOKEN": "token-do-ambiente"}):
            store = make_store(env={"PISTIS_STORE": "ipfs", "IPFS_API": self.fake.api + "/",
                                    "IPFS_TIMEOUT": "7"})
        self.assertIsInstance(store, IpfsStore)
        self.assertEqual((store.api, store.timeout), (self.fake.api, 7.0))
        self.assertNotIn("Authorization", store.session.headers)  # env= explícito não vaza
        self.assertEqual(store.put(b"fabrica"), "ipfs://" + cid_raw_sha256(b"fabrica"))
        with self.assertRaises(ValueError):
            make_store(env={"PISTIS_STORE": "cas"})
        with self.assertRaises(ValueError):
            make_store("x", env={"PISTIS_STORE": "s3"})
        with self.assertRaises(ValueError):
            make_store(env={"PISTIS_STORE": "ipfs", "IPFS_API": "localhost:5001"})


# --- com o daemon ---------------------------------------------------------------------------

class IpfsComDaemonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not daemon_up():
            if REQUIRE:
                raise AssertionError(f"PISTIS_REQUIRE_IPFS=1, mas o kubo não responde em {API}")
            raise unittest.SkipTest(f"kubo indisponível em {API} (rode scripts/ipfs.ps1 start-offline)")
        cls.store = IpfsStore(API)
        cls.created = []  # URIs que estes testes fixaram (e que não estavam fixados antes)
        cls.issuer, cls.holder, cls.broker, cls.outsider = (
            Identity.generate() for _ in range(4))
        cls.vc, cls.ciphertext = make_vc_ciphertext(cls.issuer, cls.holder)
        cls.uri = cls.put_tracked(cls.ciphertext)

    @classmethod
    def tearDownClass(cls):
        for uri in cls.created:
            cls.store.unpin(uri)

    @classmethod
    def put_tracked(cls, data):
        """put que registra o pin novo para desfazê-lo no fim (não mexe em pins anteriores)."""
        cid = cls.store._add(bytes(data), {"only-hash": "true", "pin": "false"})
        already = cls.store.is_pinned("ipfs://" + cid)
        uri = cls.store.put(data)
        if not already and uri not in cls.created:
            cls.created.append(uri)
        return uri

    def test_roundtrip_encrypted_vc(self):
        cid = self.uri[len("ipfs://"):]
        self.assertTrue(cid.startswith("bafk") or cid.startswith("bafy"))
        self.assertEqual(cid, cid_raw_sha256(self.ciphertext))  # bloco único: raw = sha256
        self.assertLessEqual(len(self.uri.encode()), 256)
        self.assertTrue(self.store.is_pinned(self.uri))
        data = self.store.get(self.uri)
        self.assertEqual(data, self.ciphertext)
        self.assertEqual(decrypt_from_holder(data, self.holder.signing_key), self.vc)
        info = self.store.stat(self.uri)
        self.assertEqual(info["size"], len(self.ciphertext))
        self.assertEqual(info["codec"], "raw")

    def test_same_bytes_same_cid_new_encryption_new_cid(self):
        self.assertEqual(self.put_tracked(self.ciphertext), self.uri)
        self.assertTrue(self.store.verify(self.uri, self.ciphertext))
        self.assertFalse(self.store.verify(self.uri, self.ciphertext + b"\0"))
        again = encrypt_for_holder(self.vc, self.holder.signing_key.verify_key)
        self.assertNotEqual(again, self.ciphertext)  # SealedBox: chave efêmera
        uri2 = self.put_tracked(again)
        self.assertNotEqual(uri2, self.uri)
        self.assertEqual(decrypt_from_holder(self.store.get(uri2), self.holder.signing_key),
                         self.vc)

    def test_p02_outsider_cannot_read_from_ipfs(self):
        data = self.store.get(self.uri)
        for key in (self.outsider.signing_key, self.broker.signing_key):
            with self.assertRaises(CryptoError):
                decrypt_from_holder(data, key)
        for marker in (b"riskClass", b"recommendedLimit", b"987654",
                       b"maxTermDays", b"credentialSubject"):
            self.assertNotIn(marker, data)
            self.assertNotIn(marker, self.uri.encode())

    @classmethod
    def cli_only_hash(cls, path):
        """CID pela CLI ``ipfs add -n --offline`` num repositório temporário recém-criado.

        Não usa o daemon nem o repositório do nó: é outro processo, com a
        configuração padrão de um ``ipfs init`` novo (o mesmo binário do kubo).
        """
        if not Path(IPFS_BIN).exists():
            raise AssertionError(f"ipfs.exe não encontrado em {IPFS_BIN} (defina IPFS_BIN)")
        if not hasattr(cls, "_cli_repo"):
            cls._cli_tmp = tempfile.TemporaryDirectory()
            cls._cli_repo = str(Path(cls._cli_tmp.name) / "repo")
            out = subprocess.run([IPFS_BIN, "init", "-e"], capture_output=True, text=True,
                                 timeout=60, env={**os.environ, "IPFS_PATH": cls._cli_repo})
            if out.returncode != 0:
                raise AssertionError(out.stderr)
            cls.addClassCleanup(cls._cli_tmp.cleanup)
        flags = [f"--{k}={v}" for k, v in ADD_PARAMS.items()]
        out = subprocess.run([IPFS_BIN, "add", "--offline", "-n", "-Q", *flags, str(path)],
                             capture_output=True, text=True, timeout=120,
                             env={**os.environ, "IPFS_PATH": cls._cli_repo})
        if out.returncode != 0:
            raise AssertionError(out.stderr)
        return out.stdout.strip()

    def test_files_larger_than_one_chunk(self):
        for (size, seed), reference in REFERENCE_CIDS.items():
            with self.subTest(size=size):
                data = fixed_bytes(size, seed)
                uri = self.put_tracked(data)
                cid = uri[len("ipfs://"):]
                self.assertTrue(cid.startswith("bafybei"), cid)  # dag-pb, multi-bloco
                self.assertEqual(parse_cid(cid)["codec"], "dag-pb")
                self.assertNotEqual(cid, cid_raw_sha256(data))
                self.assertEqual(cid, reference)  # CID de referência registrado na N03
                self.assertEqual(self.store.get(uri), data)  # get confere via only-hash
                self.assertTrue(self.store.verify(uri, data))
                self.assertFalse(self.store.verify(uri, data[:-1]))
                info = self.store.stat(uri)
                self.assertEqual(info["size"], size)
                self.assertGreater(info["blocks"], 1)
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "dados.bin"
                    path.write_bytes(data)
                    self.assertEqual(self.cli_only_hash(path), cid)

    def test_cidv0_uri_rejected_by_get(self):
        # CIDv0 do mesmo conteúdo, calculado sem gravar (only-hash), existe para o kubo,
        # mas o get do Pistis só aceita CIDv1 base32.
        resp = self.store._post("add", {"cid-version": "0", "only-hash": "true", "pin": "false"},
                                {"file": ("blob", self.ciphertext)})
        qm = self.store._last_json(resp, "add")["Hash"]
        self.assertTrue(qm.startswith("Qm"), qm)
        with self.assertRaisesRegex(ValueError, "CIDv0"):
            self.store.get("ipfs://" + qm)

    def test_non_canonical_alias_rejected_although_kubo_serves_it(self):
        alias = "ipfs://" + cid_raw_sha256(self.ciphertext)[:-1]
        last = self.uri[-1]
        # troca o último caractere por outro que só muda os bits de preenchimento
        for c in "abcdefghijklmnopqrstuvwxyz234567":
            cand = alias + c
            if c != last and _b32_decode(cand[8:]) == _b32_decode(self.uri[8:]):
                break
        else:
            self.fail("CIDv1 de 36 bytes deveria ter 2 bits de preenchimento")
        # o kubo canoniza e serve a grafia alternativa; o IpfsStore a recusa
        self.assertEqual(self.store._post("cat", {"arg": cand[7:]}).content, self.ciphertext)
        with self.assertRaisesRegex(ValueError, "não canônico"):
            self.store.get(cand)

    def test_unpin_roundtrip(self):
        data = os.urandom(64)
        uri = self.store.put(data)
        self.addCleanup(lambda: self.store.is_pinned(uri) and self.store.unpin(uri))
        self.assertTrue(self.store.is_pinned(uri))
        self.store.unpin(uri)
        self.assertFalse(self.store.is_pinned(uri))

    def test_missing_cid_is_error_offline(self):
        if self.store.online():
            self.skipTest("nó online: um CID ausente esperaria provedores até o timeout")
        missing = "ipfs://" + cid_raw_sha256(os.urandom(32))
        with self.assertRaises(IpfsError) as ctx:
            self.store.get(missing)
        self.assertNotIsInstance(ctx.exception, IpfsUnavailable)
        self.assertNotIsInstance(ctx.exception, IpfsTimeout)


if __name__ == "__main__":
    unittest.main()
