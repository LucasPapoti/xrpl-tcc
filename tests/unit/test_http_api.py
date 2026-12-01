"""Browser API guard: bearer token, CORS origins and Host header.

Run: PYTHONPATH=. python -m unittest discover -s tests/unit -t .
"""

import http.client
import json
import unittest
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest import mock

from src.pistis.infrastructure.config import settings
from src.pistis.web import app

TOKEN = "token-de-teste"
FRONT = "https://front.example"


class HttpApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patches = [mock.patch.object(settings, "API_TOKEN", TOKEN),
                       mock.patch.object(settings, "CORS_ORIGINS", [FRONT]),
                       mock.patch.object(settings, "ALLOWED_HOSTS", ["tomador.example"]),
                       mock.patch.object(app.api, "public_context", lambda role=None: {"role": role}),
                       mock.patch.object(app.api, "execute", lambda role, op, values: {"op": op}),
                       mock.patch.object(app.PistisHandler, "log_request", lambda *args: None)]
        for patch in cls.patches:
            patch.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.PistisHandler)
        Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        for patch in cls.patches:
            patch.stop()

    def call(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def auth(self, **extra):
        return {"Authorization": f"Bearer {TOKEN}", **extra}

    def test_health_without_token(self):
        status, _, body = self.call("GET", "/poc-pistis/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_token_required(self):
        self.assertEqual(self.call("GET", "/poc-pistis/api/context?role=tomador")[0], 401)
        self.assertEqual(self.call("GET", "/poc-pistis/api/context", {"Authorization": "Bearer outro"})[0], 401)
        status, _, body = self.call("GET", "/poc-pistis/api/context?role=tomador", self.auth())
        self.assertEqual((status, json.loads(body)), (200, {"role": "tomador"}))

    def test_open_without_token_setting(self):
        with mock.patch.object(settings, "API_TOKEN", ""):
            self.assertEqual(self.call("GET", "/poc-pistis/api/context?role=tomador")[0], 200)

    def test_cors_origin(self):
        status, headers, _ = self.call("GET", "/poc-pistis/api/context", self.auth(Origin=FRONT))
        self.assertEqual((status, headers.get("Access-Control-Allow-Origin")), (200, FRONT))
        status, headers, _ = self.call("GET", "/poc-pistis/api/context", self.auth(Origin="https://outro.example"))
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_preflight(self):
        status, headers, _ = self.call("OPTIONS", "/poc-pistis/api/tomador/consult_vault", {"Origin": FRONT})
        self.assertEqual(status, 204)
        self.assertIn("Authorization", headers["Access-Control-Allow-Headers"])
        self.assertEqual(self.call("OPTIONS", "/poc-pistis/api/tomador/consult_vault",
                                   {"Origin": "https://outro.example"})[0], 403)

    def test_host(self):
        self.assertEqual(self.call("GET", "/poc-pistis/api/context", self.auth(Host="outro.example"))[0], 403)
        self.assertEqual(self.call("GET", "/poc-pistis/api/context", self.auth(Host="tomador.example"))[0], 200)

    def test_post_operation(self):
        body = json.dumps({"vault_id": "x"})
        status, _, data = self.call("POST", "/poc-pistis/api/tomador/consult_vault",
                                    self.auth(**{"Content-Type": "application/json"}), body)
        self.assertEqual((status, json.loads(data)), (200, {"result": {"op": "consult_vault"}}))
        self.assertEqual(self.call("POST", "/poc-pistis/api/tomador/consult_vault",
                                   {"Content-Type": "application/json"}, body)[0], 401)

    def test_no_pages(self):
        self.assertEqual(self.call("GET", "/poc-pistis/", self.auth())[0], 404)


if __name__ == "__main__":
    unittest.main()
