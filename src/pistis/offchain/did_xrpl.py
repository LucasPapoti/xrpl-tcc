"""Registro de DIDs on-chain (XLS-40) com o documento DID no IPFS (N04).

Substitui o ``LocalDIDRegistry`` com a mesma interface usada por ``vc.py``
(``resolve(did)`` e ``verify_key(method_id, relationship)``), acrescentando
``publish(document, wallet)`` e ``deactivate(wallet)``.

Como o DID fica no ledger
-------------------------
``publish`` grava o JSON canônico do documento (``vc.canonical``) no
armazenamento (``IpfsStore``; ``ContentStore`` nos testes sem daemon) e envia um
``DIDSet`` da própria conta do DID com:

- ``URI``  = hex do URI do documento (``ipfs://<CIDv1>``, ~66 bytes; limite 256);
- ``Data`` = sha256 do documento canônico (32 bytes).

``resolve`` lê o objeto ``DID`` no ledger validado (``ledger_entry {"did":
<conta>}``), busca o documento pelo ``URI``, confere ``sha256(documento) ==
Data`` e ``documento["id"] == did``. O ``Data`` dá integridade ao documento
mesmo que o ``URI`` aponte para algo mutável (um gateway HTTP, por exemplo); com
``ipfs://`` o próprio CID já amarra o conteúdo e o ``Data`` é uma segunda
barreira, independente do armazenamento.

**O uso do ``Data`` como âncora de integridade (sha256 do documento) é convenção
do Pistis.** O XLS-40 descreve o ``Data`` como lugar de atestações públicas
("public attestations") e não define o formato; um resolvedor ``did:xrpl``
genérico ignora o resumo. A alternativa dentro da semântica seria um
``DIDDocument`` mínimo inline (até 256 B) com o URI e o resumo.

O documento lido do armazenamento tem tamanho máximo (``max_document_bytes``,
64 KiB por padrão): o ``URI`` é escolhido pelo dono do DID, e um objeto enorme
pesaria na memória e no tempo do Loan Broker. A loja lê no máximo
``max_document_bytes + 1`` bytes (``length`` no ``cat`` do kubo; ``stat`` no CAS)
e o excesso dá ``DIDIntegrityError``.

Formas do DID aceitas
---------------------
``parse_did`` aceita o idstring como AccountID ou como chave pública mestra (as
duas formas do XLS-40), mas o registro **só publica e só resolve a forma
AccountID**: o ``Identity`` publica ``id = did:xrpl:<rede>:<AccountID>`` e o
``resolve`` exige ``documento["id"] == did``. Pedir a forma de chave pública dá
"outro DID" (recusar é o lado seguro).

Ledger usado na resolução
-------------------------
``resolve_with_metadata`` devolve em ``didDocumentMetadata`` o ``ledger_index`` e o
``ledger_hash`` do ledger validado em que o objeto ``DID`` foi lido (RNF03) e
aceita ``ledger_index`` fixo, para ler DID do titular, DID do emissor e Credential
no mesmo ledger quando a decisão precisar ser reproduzida.

Por que não ``DIDDocument`` inline
---------------------------------
O XLS-40 limita ``URI``, ``Data`` e ``DIDDocument`` a 256 bytes cada. O documento
DID do Pistis (duas chaves Multikey, relações e, no Emissor, o serviço de
metodologia) tem ~1,1 a 1,2 KB em JSON canônico (1135 a 1163 bytes na medição
da N04), então não cabe no ``DIDDocument``. O campo fica vazio; se uma versão anterior o tiver preenchido,
``publish`` o apaga (``DIDDocument=""`` no ``DIDSet``, que remove o campo).

Quem pode publicar
------------------
Só a conta do DID assina o ``DIDSet`` do seu diretório, então o objeto ``DID``
lido em ``ledger_entry {"did": conta}`` pertence à conta (``Account`` conferido).
``publish`` recusa documento cujo ``id`` aponte para outra conta ou outra rede, e
``resolve`` recusa documento cujo ``id`` difira do DID pedido (conta que copiou
URI/Data de outra). O DID implícito do XLS-40 (conta sem objeto ``DID``) não é
aceito: sem objeto, ``resolve`` lança ``DIDNotFound``, o que também cobre o DID
desativado por ``DIDDelete``.

O cliente do ledger é injetado (``ledger``) com dois métodos:
``did_entry(account) -> node | None`` (ledger validado) e
``submit(tx, wallet, label) -> rec`` com ``result``/``validated``/``hash``/
``ledger_index`` do resultado final validado. ``RpcLedger`` adapta um par
``rpc``/``send`` (por exemplo ``tests.utils.common.rpc`` e
``tests.cenarios.ledger.send``) e ``RpcLedger.from_infrastructure`` adapta o
``src.pistis.infrastructure.ledger.Ledger``.
"""

import copy
import hashlib
import json
import time

import base58

from .did import (
    METHODOLOGY_SERVICE_TYPE, LEGACY_METHODOLOGY_SERVICE_TYPE, network_from_server_info,
    network_label, parse_did, verify_key_from_multibase,
)
from .storage import uri_hex
from .vc import canonical

XLS40_FIELD_MAX_BYTES = 256
DEFAULT_MAX_DOCUMENT_BYTES = 64 * 1024
SHA256_MULTIHASH_PREFIX = b"\x12\x20"  # multihash sha2-256, 32 bytes


class DIDResolutionError(Exception):
    """Falha ao resolver um did:xrpl (rede, ledger ou armazenamento)."""


class DIDNotFound(DIDResolutionError, KeyError):
    """Sem objeto DID no ledger validado (nunca publicado ou desativado)."""

    def __str__(self):  # KeyError põe a mensagem entre aspas
        return Exception.__str__(self)


class DIDIntegrityError(DIDResolutionError, ValueError):
    """Objeto DID ou documento inconsistente (Data, id, Account, URI)."""


class DIDPublishError(RuntimeError):
    """DIDSet/DIDDelete sem tesSUCCESS validado."""


def document_digest(document):
    data = canonical(document)
    return data, hashlib.sha256(data).digest()


def digest_multibase(data):
    """``digestMultibase`` (VC DM 2.0): multibase base58btc (``z``) do multihash sha2-256."""
    return "z" + base58.b58encode(SHA256_MULTIHASH_PREFIX + hashlib.sha256(data).digest()).decode()


def check_digest_multibase(data, value):
    """True se ``value`` (``z`` + multihash sha2-256) é o resumo de ``data``."""
    try:
        raw = base58.b58decode(value[1:]) if isinstance(value, str) and value[:1] == "z" else b""
    except ValueError:
        raw = b""
    if raw[:2] != SHA256_MULTIHASH_PREFIX or len(raw) != 34:
        raise DIDIntegrityError(f"digestMultibase fora do formato z+multihash sha2-256: {value!r}")
    return raw[2:] == hashlib.sha256(data).digest()


def _field_hex(value, name):
    raw = bytes.fromhex(value)
    if len(raw) > XLS40_FIELD_MAX_BYTES:
        raise ValueError(f"{name} com {len(raw)} bytes excede {XLS40_FIELD_MAX_BYTES} (XLS-40)")
    return value


def bounded_get(store, uri, max_bytes):
    """``store.get(uri)`` com no máximo ``max_bytes``; lojas sem o parâmetro leem e conferem."""
    try:
        data = store.get(uri, max_bytes=max_bytes)
    except TypeError as exc:
        if "max_bytes" not in str(exc):
            raise
        data = store.get(uri)
    if max_bytes is not None and len(data) > max_bytes:
        raise ValueError(f"documento com {len(data)} bytes excede o máximo de {max_bytes}")
    return data


class RpcLedger:
    """Adaptador do cliente XRPL: ``rpc(method, **params) -> result`` e
    ``send(tx, wallet, label) -> rec`` (formato de ``tests/cenarios/ledger.py``)."""

    def __init__(self, rpc, send):
        self._rpc = rpc
        self._send = send

    @classmethod
    def from_infrastructure(cls, ledger):
        """Adapta ``src.pistis.infrastructure.ledger.Ledger`` (que lança em erro de RPC)."""
        from src.pistis.infrastructure.ledger import LedgerError

        def rpc(method, **params):
            try:
                return ledger.rpc(method, **params)
            except LedgerError as exc:
                return {"error": str(exc)}

        def send(tx, wallet, label):
            try:
                result = ledger.send(tx, wallet)
            except LedgerError as exc:
                text = str(exc)
                rec = {"label": label, "result": None, "validated": False,
                       "engine_result": text, "fee_drops": None, "blob_bytes": None}
                if text.startswith("tec") and " · transação " in text:
                    # incluída e validada com código tec (Ledger.submit lança nesse caso)
                    code, tx_hash = text.split(" · transação ", 1)
                    rec.update(result=code, validated=True, hash=tx_hash.strip())
                elif text.startswith("Validação ainda não confirmada"):
                    rec["uncertain"] = True  # pode validar depois: consultar o hash
                return rec
            return {"label": label, "hash": result.get("hash"),
                    "ledger_index": result.get("ledger_index"),
                    "result": result["meta"]["TransactionResult"], "validated": True,
                    "fee_drops": int((result.get("tx_json") or result).get("Fee", 0)),
                    "blob_bytes": None}  # Ledger.submit não expõe o tx_blob

        return cls(rpc, send)

    def rpc(self, method, **params):
        return self._rpc(method, **params)

    def network(self):
        result = self._rpc("server_info")
        if result.get("error") or "info" not in result:
            raise DIDResolutionError(f"server_info: {result.get('error') or 'sem info'}")
        return network_from_server_info(result["info"])

    def did_entry_full(self, account, ledger_index="validated"):
        """``{"node", "ledger_index", "ledger_hash", "validated"}``; ``node`` None sem objeto."""
        result = self._rpc("ledger_entry", did=account, ledger_index=ledger_index)
        if result.get("error") == "entryNotFound":
            node = None
        elif result.get("error"):
            raise DIDResolutionError(f"ledger_entry did={account}: {result['error']}")
        else:
            node = result.get("node")
        if ledger_index == "validated" and node is not None and not result.get("validated"):
            raise DIDResolutionError(f"ledger_entry did={account}: ledger não validado")
        return {"node": node, "ledger_index": result.get("ledger_index"),
                "ledger_hash": result.get("ledger_hash"), "validated": result.get("validated")}

    def did_entry(self, account, ledger_index="validated"):
        return self.did_entry_full(account, ledger_index)["node"]

    def submit(self, tx, wallet, label):
        return self._send(tx, wallet, label)


class XrplDIDRegistry:
    """Publica e resolve did:xrpl no ledger (objeto DID) com o documento no ``store``."""

    def __init__(self, ledger, store, network, max_document_bytes=DEFAULT_MAX_DOCUMENT_BYTES):
        self.ledger = ledger
        self.store = store
        self.network = network_label(network)
        self.max_document_bytes = max_document_bytes
        self.ledger_index = "validated"  # ledger padrão de resolve/verify_key
        self.last_timings = {}

    def at_ledger(self, ledger_index):
        """Cópia que resolve sempre no ledger ``ledger_index`` (N05).

        Usada pelo Loan Broker para ler o DID do emissor, o do titular e a Credential
        no mesmo ledger validado e gravar esse ledger na trilha de auditoria
        (``verify_key``, chamado por ``vc.verify_presentation``, passa a usá-lo).
        """
        pinned = copy.copy(self)
        pinned.ledger_index = ledger_index
        pinned.last_timings = {}
        return pinned

    # --- conferências -------------------------------------------------------------------

    def check_network(self):
        """Confere que o nó do ``ledger`` é a rede do registro (usa ``ledger.network()``).

        Limitação: ``network_from_server_info`` trata a falta de ``network_id`` como
        ``standalone``, mas um nó da mainnet sem ``[network_id]`` também não mostra o
        campo. A rede deve vir do perfil (N09), não só do ``server_info``.
        """
        node_network = self.ledger.network()
        if node_network != self.network:
            raise DIDResolutionError(
                f"registro configurado para a rede {self.network}, mas o nó é {node_network}")
        return node_network

    def _account_of(self, did):
        network, account = parse_did(did)
        if network != self.network:
            raise DIDResolutionError(f"DID de outra rede ({network}); registro: {self.network}")
        return account

    @staticmethod
    def _check_document(document, did):
        methods = document.get("verificationMethod") or []
        for method in methods:
            if not str(method.get("id", "")).startswith(did + "#") \
                    or method.get("controller") != did:
                raise DIDIntegrityError(f"método {method.get('id')} não pertence a {did}")

    # --- escrita ------------------------------------------------------------------------

    def publish(self, document, wallet):
        """Grava o documento no ``store`` e o ancora com ``DIDSet`` (URI + sha256 em Data)."""
        did = document.get("id", "")
        account = self._account_of(did)
        if account != wallet.address:
            raise ValueError(f"documento de {account} não pode ser publicado pela conta "
                             f"{wallet.address}")
        self._check_document(document, did)
        data, digest = document_digest(document)
        t0 = time.perf_counter()
        uri = self.store.put(data)
        t1 = time.perf_counter()
        tx = {"TransactionType": "DIDSet", "URI": _field_hex(uri_hex(uri), "URI"),
              "Data": _field_hex(digest.hex().upper(), "Data")}
        previous = self.ledger.did_entry(account)
        if previous and previous.get("DIDDocument"):
            tx["DIDDocument"] = ""  # remove o DIDDocument inline de uma versão anterior
        t2 = time.perf_counter()
        rec = self.ledger.submit(tx, wallet, "DIDSet")
        t3 = time.perf_counter()
        if rec.get("result") != "tesSUCCESS" or not rec.get("validated"):
            incerto = (" (estado incerto: a transação pode validar depois; consultar o hash "
                       "antes de repetir)") if rec.get("uncertain") else ""
            raise DIDPublishError(f"DIDSet de {did}: {rec.get('engine_result')} / "
                                  f"{rec.get('result')}{incerto}")
        self.last_timings = {"store_put_ms": (t1 - t0) * 1000,
                             "did_entry_ms": (t2 - t1) * 1000,
                             "didset_validado_ms": (t3 - t2) * 1000,
                             "total_ms": (t3 - t0) * 1000}
        return {"did": did, "hash": rec.get("hash"), "ledger_index": rec.get("ledger_index"),
                "result": rec.get("result"), "uri": uri, "uri_bytes": len(uri.encode()),
                "sha256": digest.hex(), "document_bytes": len(data),
                "fee_drops": rec.get("fee_drops"), "blob_bytes": rec.get("blob_bytes"),
                "update": previous is not None}

    def deactivate(self, wallet):
        """``DIDDelete`` da conta; depois dele ``resolve`` lança ``DIDNotFound``."""
        rec = self.ledger.submit({"TransactionType": "DIDDelete"}, wallet, "DIDDelete")
        if rec.get("result") != "tesSUCCESS" or not rec.get("validated"):
            raise DIDPublishError(f"DIDDelete de {wallet.address}: "
                                  f"{rec.get('engine_result')} / {rec.get('result')}")
        return {"hash": rec.get("hash"), "ledger_index": rec.get("ledger_index"),
                "result": rec.get("result"), "fee_drops": rec.get("fee_drops"),
                "blob_bytes": rec.get("blob_bytes")}

    # --- leitura ------------------------------------------------------------------------

    def _did_entry(self, account, ledger_index):
        full = getattr(self.ledger, "did_entry_full", None)
        if full is not None:
            return full(account, ledger_index)
        return {"node": self.ledger.did_entry(account, ledger_index),
                "ledger_index": None, "ledger_hash": None, "validated": None}

    def resolve_with_metadata(self, did, ledger_index=None):
        """Documento e metadados (URI, sha256, PreviousTxnID/LgrSeq do objeto DID e o
        ``ledger_index``/``ledger_hash`` do ledger em que foi lido). Sem
        ``ledger_index``, usa o do registro (``validated``, ou o de ``at_ledger``)."""
        ledger_index = self.ledger_index if ledger_index is None else ledger_index
        account = self._account_of(did)
        t0 = time.perf_counter()
        entry = self._did_entry(account, ledger_index)
        node = entry["node"]
        t1 = time.perf_counter()
        if node is None:
            raise DIDNotFound(f"sem objeto DID no ledger {ledger_index} para {did}")
        if node.get("LedgerEntryType") != "DID":
            raise DIDIntegrityError(f"objeto lido para {did} não é DID "
                                    f"({node.get('LedgerEntryType')!r})")
        if node.get("Account") != account:
            raise DIDIntegrityError(f"objeto DID não pertence a {account}")
        uri_field, data_field = node.get("URI"), node.get("Data")
        if not uri_field:
            raise DIDResolutionError(f"objeto DID de {did} sem URI")
        try:
            digest = bytes.fromhex(data_field or "")
            uri = bytes.fromhex(uri_field).decode("ascii")
        except ValueError as exc:
            raise DIDIntegrityError(f"URI/Data mal formados no objeto DID de {did}") from exc
        if len(digest) != 32:
            raise DIDIntegrityError(f"Data do DID de {did} não é um sha256 (32 bytes)")
        try:
            data = bounded_get(self.store, uri, self.max_document_bytes)
        except ValueError as exc:  # URI fora do esquema, conteúdo que não confere, excesso
            raise DIDIntegrityError(f"documento de {did} em {uri}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001  (objeto ausente, nó IPFS fora do ar)
            raise DIDResolutionError(f"documento de {did} indisponível em {uri}: {exc}") from exc
        t2 = time.perf_counter()
        if hashlib.sha256(data).digest() != digest:
            raise DIDIntegrityError(f"documento em {uri} não confere com o Data do DID {did}")
        try:
            document = json.loads(data.decode("utf-8"))
        except ValueError as exc:
            raise DIDIntegrityError(f"documento de {did} não é JSON") from exc
        if not isinstance(document, dict) or document.get("id") != did:
            raise DIDIntegrityError(f"documento em {uri} é de outro DID "
                                    f"({document.get('id') if isinstance(document, dict) else '?'})")
        self._check_document(document, did)
        t3 = time.perf_counter()
        self.last_timings = {"ledger_entry_ms": (t1 - t0) * 1000,
                             "store_get_ms": (t2 - t1) * 1000,
                             "conferencias_ms": (t3 - t2) * 1000,
                             "total_ms": (t3 - t0) * 1000}
        return {"didDocument": document,
                "didDocumentMetadata": {"uri": uri, "sha256": digest.hex(),
                                        "previousTxnID": node.get("PreviousTxnID"),
                                        "previousTxnLgrSeq": node.get("PreviousTxnLgrSeq"),
                                        "ledgerObject": node.get("index"),
                                        "ledger_index": entry["ledger_index"],
                                        "ledger_hash": entry["ledger_hash"],
                                        "document_bytes": len(data)}}

    def resolve(self, did, ledger_index=None):
        return self.resolve_with_metadata(did, ledger_index)["didDocument"]

    def verify_key(self, method_id, relationship):
        """Chave pública de method_id, se listada em relationship do DID (como no registro local)."""
        document = self.resolve(method_id.split("#")[0])
        if method_id not in document.get(relationship, []):
            raise KeyError(f"{method_id} não consta em {relationship}")
        for method in document["verificationMethod"]:
            if method["id"] == method_id:
                return verify_key_from_multibase(method["publicKeyMultibase"])
        raise KeyError(f"método de verificação ausente: {method_id}")


# --- metodologia do Emissor (RNF05) ----------------------------------------------------------

def publish_methodology(store, methodology):
    """Grava o documento de metodologia (JSON canônico) e devolve o URI (``ipfs://...``)."""
    return store.put(canonical(methodology))


def methodology_service(document):
    for service in document.get("service") or []:
        if service.get("type") in (METHODOLOGY_SERVICE_TYPE, LEGACY_METHODOLOGY_SERVICE_TYPE):
            return service
    return None


def methodology_endpoint(document):
    service = methodology_service(document)
    return service.get("serviceEndpoint") if service else None


def resolve_methodology_with_metadata(registry, did, document=None):
    """Metodologia do Emissor recuperada só a partir do ledger (DID) e do armazenamento.

    Integridade: a do URI (o CID, com ``ipfs://``; o sha256, com ``pistis-cas://``) e,
    se o serviço trouxer ``digestMultibase`` (N05), também a do resumo próprio, que
    independe do armazenamento: resumo que não confere dá ``DIDIntegrityError``.
    O tipo de serviço ``CreditMethodology`` é do projeto (não consta do DID Spec
    Registries do W3C); o ``type`` interno do documento de metodologia é outro campo.
    ``document``: documento DID já resolvido (evita uma segunda leitura do ledger).
    """
    service = methodology_service(document if document is not None else registry.resolve(did))
    uri = (service or {}).get("serviceEndpoint")
    if not uri:
        raise DIDResolutionError(f"DID {did} não declara serviço {METHODOLOGY_SERVICE_TYPE}")
    data = bounded_get(registry.store, uri, getattr(registry, "max_document_bytes", None))
    digest = service.get("digestMultibase")
    if digest is not None and not check_digest_multibase(data, digest):
        raise DIDIntegrityError(f"metodologia em {uri} não confere com o digestMultibase "
                                f"do DID {did}")
    return {"uri": uri, "document": json.loads(data.decode("utf-8")), "bytes": len(data),
            "digestMultibase": digest, "digest_conferido": digest is not None}


def resolve_methodology(registry, did):
    """``(uri, documento)`` da metodologia; ver ``resolve_methodology_with_metadata``."""
    out = resolve_methodology_with_metadata(registry, did)
    return out["uri"], out["document"]


__all__ = ["XrplDIDRegistry", "RpcLedger", "DIDResolutionError", "DIDNotFound",
           "DIDIntegrityError", "DIDPublishError", "publish_methodology",
           "resolve_methodology", "resolve_methodology_with_metadata", "methodology_endpoint",
           "methodology_service", "document_digest", "digest_multibase",
           "check_digest_multibase", "bounded_get", "XLS40_FIELD_MAX_BYTES",
           "DEFAULT_MAX_DOCUMENT_BYTES"]
