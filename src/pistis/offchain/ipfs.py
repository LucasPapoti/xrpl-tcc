"""Armazenamento em IPFS real (kubo) com a mesma interface do ``ContentStore``.

``IpfsStore.put(data) -> "ipfs://<CIDv1>"`` e ``IpfsStore.get(uri) -> bytes``.
O nó é acessado só pelo backend, pela API HTTP do kubo (por padrão
``http://127.0.0.1:5001``), sempre com POST e User-Agent próprio: a API recusa
GET (405) e requisições com cara de navegador (403), e não tem autenticação
própria. Se o nó tiver ``API.Authorizations``, passe ``token`` (ou defina
``IPFS_API_TOKEN``) e o cabeçalho ``Authorization: Bearer <token>`` é enviado.

O que o CID garante
-------------------
O CID é função dos bytes **e** dos parâmetros do ``add`` (versão do CID,
folhas ``raw``, chunker, hash, layout, máximo de links, *inline*). Por isso
``put`` e ``verify`` usam a mesma constante ``ADD_PARAMS``, que fixa tudo o que
o ``add`` aceita como parâmetro. Para um bloco único ``raw`` (até 256 KiB) o
CID só depende dos bytes. Para ``dag-pb`` (acima de 256 KiB) ainda dependem da
configuração do repositório opções sem parâmetro no ``add``
(``Import.UnixFSPBNodeFieldOrder``, hoje no padrão): quem compara CIDs
``dag-pb`` entre nós deve registrar a versão do kubo e a seção ``Import``.

O conteúdo guardado é a VC **cifrada** (``SealedBox``, chave efêmera). Cifrar
duas vezes o mesmo texto dá ciphertexts e, portanto, CIDs diferentes: o CID
atesta o ciphertext guardado, não a VC em claro. Quem tem os bytes cifrados
confere com ``verify(uri, data)``; quem decifra confere a VC pela assinatura.

Para arquivos de um só bloco (até 256 KiB com ``ADD_PARAMS``) o CID sai com
codec ``raw`` (``bafkrei...``), e o multihash é o próprio ``sha256(data)``:
``01 55 12 20 || sha256(data)``. Nesse caso ``verify_raw_local`` confere sem
daemon, e ``cas_uri_to_ipfs`` liga ``pistis-cas://sha256/<hex>`` ao CID. Acima
disso o CID sai ``dag-pb`` (``bafybei...``), cujo hash é o do nó raiz do DAG;
aí a equivalência com o sha256 do arquivo não vale, e a verificação usa
``only-hash`` no daemon.

Integridade do ``get``: o kubo informa erros no meio do ``cat`` por um
*trailer* HTTP (``X-Stream-Error``) que o ``requests`` não expõe, com status
200. Por isso o ``get`` confere o tamanho lido com ``X-Content-Length`` e o
conteúdo com o CID: ``sha256`` local para ``raw`` e ``only-hash`` no daemon
para ``dag-pb``.

Decisão sobre CIDv0: ``put`` nunca devolve ``Qm...`` (é erro se o daemon
devolver) e ``get`` rejeita ``ipfs://Qm...``. Só se aceitam CIDv1 em base32
minúsculo canônico (prefixo multibase ``b``, bits de preenchimento zerados),
codec ``raw`` ou ``dag-pb`` e multihash sha2-256, sem caminho nem parâmetros
depois do CID. Assim o URI gravado no ledger tem uma única grafia, e ``verify``
(que recalcula um CIDv1) sempre pode compará-lo por igualdade de texto.

Exceções: ``ValueError`` para URI/CID mal formado (nada chega ao nó);
``IpfsUnavailable`` quando não há conexão com a API; ``IpfsTimeout`` quando o
nó não responde no prazo (conteúdo possivelmente indisponível);
``IpfsIntegrityError`` (também ``ValueError``) quando os bytes não conferem
com o CID; ``IpfsError`` para os demais erros do kubo (por exemplo, bloco
ausente no modo offline).
"""

import base64
import hashlib
import json
import math
import os
from urllib.parse import urlparse

import requests

from .storage import uri_hex

DEFAULT_API = "http://127.0.0.1:5001"
URI_SCHEME = "ipfs://"
USER_AGENT = "pistis-ipfs/1.0"
UNAVAILABLE_HINT = ("rode C:\\Poli\\TCC\\redes\\scripts\\ipfs.ps1 start-offline "
                    "e confira IPFS_API")
CHUNK_SIZE = 262144  # bytes; até isso o arquivo é um bloco raw único

# Parâmetros do add que determinam o CID. Usados por put e verify; não omitir.
# inline e max-file-links ficam explícitos para não depender de Import.* nem de
# mudanças de padrão do kubo (max-file-links muda o CID acima de 174 blocos).
ADD_PARAMS = {
    "cid-version": "1",
    "raw-leaves": "true",
    "chunker": f"size-{CHUNK_SIZE}",
    "hash": "sha2-256",
    "trickle": "false",
    "wrap-with-directory": "false",
    "inline": "false",
    "max-file-links": "174",
}

CODEC_RAW = 0x55
CODEC_DAG_PB = 0x70
MH_SHA2_256 = 0x12
CODEC_NAMES = {CODEC_RAW: "raw", CODEC_DAG_PB: "dag-pb"}


class IpfsError(RuntimeError):
    """Resposta de erro do kubo ou resposta fora do formato esperado."""


class IpfsUnavailable(IpfsError):
    """Não foi possível conectar à API do kubo."""


class IpfsTimeout(IpfsError):
    """O kubo aceitou a conexão, mas não respondeu no prazo."""


class IpfsIntegrityError(IpfsError, ValueError):
    """Os bytes lidos não conferem com o CID do URI."""


# --- CID (só o necessário: CIDv1, base32, raw/dag-pb, sha2-256) ---------------------------------

def _varint(buf, pos):
    value = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("varint truncado no CID")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint longo demais no CID")


def _b32_decode(text):
    if not text or any(c not in "abcdefghijklmnopqrstuvwxyz234567" for c in text):
        raise ValueError("CID fora do base32 minúsculo sem padding")
    padded = text.upper() + "=" * (-len(text) % 8)
    try:
        return base64.b32decode(padded)
    except ValueError as exc:  # binascii.Error: comprimento impossível em base32
        raise ValueError(f"CID com comprimento inválido em base32 ({exc})") from exc


def _b32_encode(raw):
    return base64.b32encode(raw).decode("ascii").lower().rstrip("=")


def parse_cid(cid):
    """Decodifica um CIDv1 base32 e devolve {version, codec, hash, digest}.

    Levanta ``ValueError`` para não-texto, CIDv0 (``Qm...``), outra base
    multibase, base32 não canônico (bits de preenchimento diferentes de zero),
    outro codec, outro hash ou bytes sobrando.
    """
    if not isinstance(cid, str):
        raise ValueError(f"CID deve ser texto, não {type(cid).__name__}")
    if cid.startswith("Qm"):
        raise ValueError(f"CIDv0 não é aceito (use CIDv1 base32): {cid}")
    if not cid.startswith("b"):
        raise ValueError(f"CID fora da base32 minúscula (prefixo multibase 'b'): {cid}")
    raw = _b32_decode(cid[1:])
    if _b32_encode(raw) != cid[1:]:
        raise ValueError(f"CID em base32 não canônico (bits de preenchimento ≠ 0): {cid}")
    version, pos = _varint(raw, 0)
    if version != 1:
        raise ValueError(f"versão de CID {version} não suportada")
    codec, pos = _varint(raw, pos)
    if codec not in CODEC_NAMES:
        raise ValueError(f"codec 0x{codec:x} não suportado (só raw e dag-pb)")
    mh_code, pos = _varint(raw, pos)
    mh_len, pos = _varint(raw, pos)
    if mh_code != MH_SHA2_256 or mh_len != 32:
        raise ValueError("multihash diferente de sha2-256/32 bytes")
    digest = raw[pos:]
    if len(digest) != 32:
        raise ValueError("tamanho do digest não confere com o multihash")
    return {"version": 1, "codec": CODEC_NAMES[codec], "hash": "sha2-256",
            "digest": digest.hex()}


def cid_raw_sha256(data):
    """CIDv1 ``raw`` (bafkrei...) de um bloco único: 01 55 12 20 || sha256(data)."""
    return "b" + _b32_encode(bytes([1, CODEC_RAW, MH_SHA2_256, 32]) + hashlib.sha256(data).digest())


def cas_uri_to_ipfs(cas_uri):
    """Converte ``pistis-cas://sha256/<hex>`` no URI ``ipfs://bafkrei...`` equivalente.

    Só vale para conteúdo de um bloco (até 256 KiB com ``ADD_PARAMS``): acima
    disso o ``add`` produz um CID ``dag-pb`` diferente.
    """
    from .storage import URI_PREFIX
    if not cas_uri.startswith(URI_PREFIX):
        raise ValueError(f"URI fora do esquema {URI_PREFIX}: {cas_uri}")
    digest = bytes.fromhex(cas_uri[len(URI_PREFIX):])
    if len(digest) != 32:
        raise ValueError("resumo sha256 com tamanho errado")
    return URI_SCHEME + "b" + _b32_encode(bytes([1, CODEC_RAW, MH_SHA2_256, 32]) + digest)


def cid_from_uri(uri):
    """Extrai e valida o CID de ``ipfs://<CIDv1>`` (sem caminho, query ou fragmento)."""
    if not isinstance(uri, str) or not uri.startswith(URI_SCHEME):
        raise ValueError(f"URI fora do esquema {URI_SCHEME}: {uri!r}")
    cid = uri[len(URI_SCHEME):]
    if not cid or any(c in cid for c in "/?#"):
        raise ValueError(f"URI ipfs deve conter só o CID: {uri}")
    parse_cid(cid)
    return cid


def verify_raw_local(uri, data):
    """Verificação sem daemon para CIDs ``raw`` (bafkrei...): compara o sha256.

    Para CIDs ``dag-pb`` levanta ``ValueError``; use ``IpfsStore.verify``.
    """
    info = parse_cid(cid_from_uri(uri))
    if info["codec"] != "raw":
        raise ValueError("verificação local só vale para CIDs raw de bloco único")
    return hashlib.sha256(data).hexdigest() == info["digest"]


def check_api_url(api):
    """Valida ``http(s)://host[:porta]`` e devolve a URL sem ``/`` final (senão ``ValueError``)."""
    if not isinstance(api, str):
        raise ValueError(f"IPFS_API deve ser texto: {api!r}")
    api = api.strip().rstrip("/")
    parsed = urlparse(api)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"IPFS_API inválido (use http://host:porta): {api!r}")
    try:
        parsed.port  # levanta ValueError para porta não numérica ou fora da faixa
    except ValueError as exc:
        raise ValueError(f"IPFS_API com porta inválida: {api!r}") from exc
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError(f"IPFS_API deve ser só a origem, sem caminho: {api!r}")
    return api


# --- cliente --------------------------------------------------------------------------------

class IpfsStore:
    """Cliente mínimo da API HTTP do kubo, com a interface de ``ContentStore``."""

    def __init__(self, api=DEFAULT_API, timeout=30, pin=True, token=None):
        self.api = check_api_url(api or DEFAULT_API)
        self.timeout = timeout
        self.pin = pin
        self.session = requests.Session()
        self.session.trust_env = False  # nada de proxy do sistema para a API local
        self.session.headers["User-Agent"] = USER_AGENT
        token = token if token is not None else os.getenv("IPFS_API_TOKEN")
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def _kubo_timeout(self):
        # Prazo do próprio kubo (opção global "timeout"), um pouco menor que o do
        # cliente, para que uma busca sem provedores termine com erro do nó, e não
        # com ReadTimeout do requests.
        return {"timeout": f"{max(1, math.floor(self.timeout) - 1)}s"}

    def _post(self, command, params=None, files=None):
        url = f"{self.api}/api/v0/{command}"
        try:
            resp = self.session.post(url, params=params, files=files, timeout=self.timeout)
        except requests.ReadTimeout as exc:
            raise IpfsTimeout(f"{command}: o kubo em {self.api} não respondeu em {self.timeout} s; "
                              "conteúdo possivelmente indisponível (sem provedores ou nó "
                              "sobrecarregado)") from exc
        except requests.ConnectionError as exc:  # inclui ConnectTimeout e conexão recusada
            raise IpfsUnavailable(f"API do IPFS indisponível em {self.api} ({exc.__class__.__name__}); "
                                  f"{UNAVAILABLE_HINT}") from exc
        except requests.RequestException as exc:  # ChunkedEncodingError etc.
            raise IpfsError(f"{command}: resposta interrompida ou inválida do kubo "
                            f"({exc.__class__.__name__}: {exc})") from exc
        if resp.status_code != 200:
            detail = resp.text.strip()
            try:
                detail = resp.json().get("Message", detail)
            except (ValueError, AttributeError):
                pass
            raise IpfsError(f"{command}: HTTP {resp.status_code}: {str(detail)[:300]}")
        return resp

    @staticmethod
    def _last_json(resp, command):
        lines = [line for line in resp.text.splitlines() if line.strip()]
        if not lines:
            raise IpfsError(f"{command}: resposta vazia")
        try:
            out = json.loads(lines[-1])
        except ValueError as exc:
            raise IpfsError(f"{command}: resposta não é JSON: {lines[-1][:200]}") from exc
        if not isinstance(out, dict):
            raise IpfsError(f"{command}: resposta JSON fora do formato: {lines[-1][:200]}")
        return out

    def _add(self, data, extra):
        params = {**ADD_PARAMS, **extra}
        files = {"file": ("blob", data, "application/octet-stream")}
        entry = self._last_json(self._post("add", params, files), "add")
        cid = entry.get("Hash")
        if not cid or not isinstance(cid, str):
            raise IpfsError(f"add: resposta sem Hash: {entry}")
        return cid

    def version(self):
        return self._last_json(self._post("version"), "version")

    def online(self):
        """True se o nó está em modo online (``swarm/peers`` responde)."""
        try:
            self._post("swarm/peers")
            return True
        except IpfsUnavailable:
            raise
        except IpfsError as exc:
            if "online mode" in str(exc):
                return False
            raise

    def put(self, data):
        data = bytes(data)
        cid = self._add(data, {"pin": "true" if self.pin else "false"})
        try:
            parse_cid(cid)
        except ValueError as exc:
            raise IpfsError(f"add devolveu CID fora do formato esperado ({exc})") from exc
        # Conferência independente do daemon: até 256 KiB o CID tem de ser o raw sha256.
        if len(data) <= CHUNK_SIZE and cid != cid_raw_sha256(data):
            raise IpfsError(f"add devolveu {cid}, mas o CID raw esperado é {cid_raw_sha256(data)} "
                            "(o daemon ignorou ADD_PARAMS?)")
        uri = URI_SCHEME + cid
        uri_hex(uri)  # limite do campo URI; com CIDv1 sha256 o URI tem sempre 66 bytes
        return uri

    def get(self, uri, max_bytes=None):
        """Bytes do CID conferidos; com ``max_bytes`` o ``cat`` lê no máximo
        ``max_bytes + 1`` bytes (``length``) e o excesso dá ``IpfsIntegrityError``."""
        cid = cid_from_uri(uri)
        info = parse_cid(cid)
        params = {"arg": cid, **self._kubo_timeout()}
        if max_bytes is not None:
            params["length"] = str(int(max_bytes) + 1)
        resp = self._post("cat", params)
        data = resp.content
        if max_bytes is not None and len(data) > max_bytes:
            raise IpfsIntegrityError(f"objeto {cid} excede o máximo de {max_bytes} bytes")
        announced = resp.headers.get("X-Content-Length")
        if announced is not None and (not announced.isdigit() or int(announced) != len(data)):
            raise IpfsError(f"cat de {cid} truncado ou incompleto: {len(data)} bytes lidos, "
                            f"X-Content-Length={announced}")
        if info["codec"] == "raw":
            ok = hashlib.sha256(data).hexdigest() == info["digest"]
        else:
            ok = self.verify(uri, data)  # dag-pb: recalcula o CID (only-hash)
        if not ok:
            raise IpfsIntegrityError(f"conteúdo não confere com o CID {info['codec']} do URI ({cid})")
        return data

    def stat(self, uri):
        """Tamanho e estrutura do objeto (``files/stat`` em ``/ipfs/<cid>``)."""
        cid = cid_from_uri(uri)
        out = self._last_json(self._post("files/stat", {"arg": f"/ipfs/{cid}",
                                                        **self._kubo_timeout()}), "files/stat")
        return {"cid": out.get("Hash", cid), "size": out.get("Size"),
                "cumulative_size": out.get("CumulativeSize"), "blocks": out.get("Blocks"),
                "type": out.get("Type"), "codec": parse_cid(cid)["codec"]}

    def verify(self, uri, data):
        """Recalcula o CID de ``data`` com ``only-hash`` e os mesmos ``ADD_PARAMS``."""
        cid = cid_from_uri(uri)
        return self._add(bytes(data), {"only-hash": "true", "pin": "false"}) == cid

    def is_pinned(self, uri):
        """True se o CID tem pin recursivo neste nó."""
        cid = cid_from_uri(uri)
        try:
            out = self._last_json(self._post("pin/ls", {"arg": cid, "type": "recursive"}), "pin/ls")
        except IpfsUnavailable:
            raise
        except IpfsError as exc:
            if "not pinned" in str(exc):
                return False
            raise
        return cid in (out.get("Keys") or {})

    def unpin(self, uri):
        """Remove o pin recursivo do CID (os blocos saem no próximo ``repo gc``)."""
        cid = cid_from_uri(uri)
        self._post("pin/rm", {"arg": cid, "recursive": "true"})


def ipfs_up(api=None, timeout=2):
    """True se a API do kubo responde a ``version`` em ``api`` (ou ``IPFS_API``).

    Devolve ``False`` também para ``IPFS_API`` mal formado.
    """
    try:
        return "Version" in IpfsStore(api or os.getenv("IPFS_API") or DEFAULT_API,
                                      timeout=timeout).version()
    except (IpfsError, ValueError):
        return False
