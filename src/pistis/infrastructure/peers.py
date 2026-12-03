"""HTTP client for the peer API between role services (service mode only).

Each service exposes /poc-pistis/peer/... on a port reachable only inside the Docker network,
protected by a token shared among the services. Only public data crosses roles.
"""

import requests

from src.pistis.infrastructure.config import settings

PEER_PREFIX = "/poc-pistis/peer"
TOKEN_HEADER = "X-Pistis-Peer-Token"
ROLE_HEADER = "X-Pistis-Peer-Role"
LABELS = {"loan_broker": "Loan Broker", "depositante": "Depositante", "tomador": "Tomador",
          "emissor_de_credenciais": "Emissor de Credenciais", "verificador": "Verificador"}


class PeerClient:
    def __init__(self, role, urls=None, token=None, timeout=None):
        self.role = role
        self.urls = settings.PEER_URLS if urls is None else urls
        self.token = settings.PEER_TOKEN if token is None else token
        self.timeout = timeout or settings.PEER_TIMEOUT

    def url(self, target, path):
        base = self.urls.get(target)
        if not base:
            raise ValueError(f"Configure PISTIS_PEER_{target.upper()}_URL para falar com o serviço do {LABELS[target]}.")
        if not self.token:
            raise ValueError("Configure PISTIS_PEER_TOKEN para a comunicação entre os serviços.")
        return base + PEER_PREFIX + "/" + path

    def request(self, method, target, path, payload=None):
        headers = {TOKEN_HEADER: self.token, ROLE_HEADER: self.role}
        try:
            response = requests.request(method, self.url(target, path), json=payload, headers=headers,
                                        timeout=self.timeout)
        except requests.RequestException:
            raise ValueError(f"Serviço do {LABELS[target]} indisponível. Confira PISTIS_PEER_{target.upper()}_URL.") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok or not isinstance(body, dict) or "result" not in body:
            reason = body.get("error") if isinstance(body, dict) else None
            raise ValueError(f"{LABELS[target]} recusou a mensagem: {reason or 'HTTP ' + str(response.status_code)}")
        return body["result"]

    def get(self, target, path):
        return self.request("GET", target, path)

    def post(self, target, path, payload):
        return self.request("POST", target, path, payload)
