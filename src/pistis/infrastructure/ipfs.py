"""Bounded access to the Kubo API: localhost or a host listed in PISTIS_IPFS_ALLOWED_HOSTS. No public gateway."""

import json
import re
from urllib.parse import urlsplit

import requests

from src.pistis.infrastructure.config import settings

MAX_DOCUMENT_BYTES = 262144


def cid_from_uri(value):
    cid = value.removeprefix("ipfs://")
    if not re.fullmatch(r"[A-Za-z0-9]{32,128}", cid):
        raise ValueError("Informe um CID ou ipfs://<CID>, sem caminhos adicionais.")
    return cid


class IPFS:
    def __init__(self, url=None, allowed_hosts=None):
        self.url = (url or settings.IPFS_API).rstrip("/")
        parsed = urlsplit(self.url)
        allowed = settings.IPFS_ALLOWED_HOSTS if allowed_hosts is None else allowed_hosts
        if parsed.username or parsed.password or "@" in parsed.netloc:
            raise ValueError("A URL da API do IPFS não pode conter credenciais.")
        if parsed.scheme != "http" or (parsed.hostname or "").lower() not in allowed:
            raise ValueError("O IPFS deve usar a API HTTP local ou um host listado em PISTIS_IPFS_ALLOWED_HOSTS.")

    def add_json(self, document):
        content = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
        if len(content) > MAX_DOCUMENT_BYTES * 2:
            raise ValueError("Documento excede o limite de publicação.")
        try:
            response = requests.post(self.url + "/api/v0/add", params={"pin": "true", "cid-version": "1"},
                                     files={"file": ("document.json", content, "application/json")}, timeout=30)
            response.raise_for_status()
            return cid_from_uri(response.json()["Hash"])
        except (requests.RequestException, KeyError, ValueError) as exc:
            raise ValueError("Não foi possível publicar no IPFS configurado (IPFS_API).") from exc

    def get_json(self, uri):
        cid = cid_from_uri(uri)
        try:
            with requests.post(self.url + "/api/v0/cat", params={"arg": cid}, stream=True, timeout=30) as response:
                response.raise_for_status()
                chunks, total = [], 0
                for chunk in response.iter_content(8192):
                    total += len(chunk)
                    if total > MAX_DOCUMENT_BYTES * 2:
                        raise ValueError("Documento IPFS excede o limite.")
                    chunks.append(chunk)
            document = json.loads(b"".join(chunks))
            if not isinstance(document, dict):
                raise ValueError("O documento deve ser um objeto JSON.")
            return document
        except (requests.RequestException, UnicodeError, ValueError) as exc:
            raise ValueError("Não foi possível ler um documento JSON do IPFS configurado (IPFS_API).") from exc
