"""DID publication, resolution and local downloads, shared by web and role scripts."""

import hashlib
import json
import re

from xrpl.core.addresscodec import decode_classic_address, is_valid_classic_address

from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.document_crypto import CURVE, jwk_point
from src.pistis.infrastructure.ipfs import IPFS, MAX_DOCUMENT_BYTES, cid_from_uri
from src.pistis.infrastructure.storage.json_store import JsonStore


def document_json(content):
    if not isinstance(content, str) or len(content.encode()) > MAX_DOCUMENT_BYTES:
        raise ValueError("Envie um documento JSON de até 256 KiB.")
    try:
        document = json.loads(content)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Arquivo JSON inválido.") from exc
    if not isinstance(document, dict):
        raise ValueError("O documento deve ser um objeto JSON.")
    return document


def did_id(account):
    if not is_valid_classic_address(account):
        raise ValueError("Conta XRPL inválida.")
    return f"did:xrpl:{settings.DID_NETWORK_ID}:{account}"


def account_from_did(identifier):
    prefix = f"did:xrpl:{settings.DID_NETWORK_ID}:"
    if not isinstance(identifier, str) or not identifier.startswith(prefix):
        raise ValueError("DID incompatível com a rede configurada.")
    account = identifier[len(prefix):]
    did_id(account)
    return account


def public_document(value):
    # Reject private material anywhere, including accidentally uploaded JWKs.
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in ("d", "seed", "privatekey", "private_key", "master_seed"):
                raise ValueError("Documentos públicos não podem conter chaves privadas ou seeds.")
            public_document(item)
    elif isinstance(value, list):
        for item in value:
            public_document(item)


def verification_key(document, relation):
    methods = {m["id"]: m for m in document.get("verificationMethod", []) if isinstance(m, dict)}
    for name in ("authentication", "assertionMethod", "keyAgreement"):
        methods.update({m["id"]: m for m in document.get(name, []) if isinstance(m, dict)})
    for reference in document.get(relation, []):
        method = reference if isinstance(reference, dict) else methods.get(reference)
        if method is None and isinstance(reference, str) and reference.startswith(document["id"] + "#"):
            method = methods.get(reference[len(document["id"]):])
        if method and method.get("controller") == document["id"]:
            jwk_point(method.get("publicKeyJwk", {}))
            return method
    raise ValueError(f"O DID não contém chave secp256k1 para {relation}.")


def ipfs(ctx):
    return getattr(ctx, "ipfs", None) or IPFS()


def role_directory(ctx, role):
    names = getattr(ctx, "role_directories", {})
    return ctx.log_root / names.get(role, role)


def save_download(ctx, role, name, document, folder="downloads"):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.json", name):
        raise ValueError("Nome de download inválido.")
    if folder not in ("downloads", "docs"):
        raise ValueError("Pasta de destino inválida.")
    path = role_directory(ctx, role) / folder / name
    directory = role_directory(ctx, role).resolve()
    if not path.resolve().is_relative_to(directory) or path.is_symlink():
        raise ValueError("Diretório de download inválido.")
    JsonStore(path).write(document)
    return {"filename": name, "saved_to": str(path), "document": document}


def upload_did(ctx, role, values):
    document = document_json(values.get("did_document", ""))
    public_document(document)
    identifier = did_id(ctx.address(role))
    if document.get("id") != identifier:
        raise ValueError("O id do documento deve corresponder à conta deste papel e à rede configurada.")
    key = verification_key(document, "authentication")
    point = jwk_point(key["publicKeyJwk"])
    if bytes(CURVE.encode_point(point, compressed=True)).hex().upper() != ctx.wallet(role).public_key:
        raise ValueError("A chave de autenticação deve corresponder à conta XRPL deste papel.")
    if role == "credential_issuer":
        verification_key(document, "assertionMethod")
        for service in document.get("service", []):
            if service.get("type") == "urn:pistis:service:methodology":
                if service.get("serviceEndpoint") == "ipfs://CID_METODOLOGIA":
                    service["serviceEndpoint"] = ctx.state.read().get("methodology_uri", "")
                cid_from_uri(service.get("serviceEndpoint", ""))
    else:
        verification_key(document, "keyAgreement")
    cid = ipfs(ctx).add_json(document)
    state = ctx.state.read().get("did_documents", {})
    state[role] = {"id": identifier, "cid": cid, "uri": "ipfs://" + cid}
    ctx.state.update(did_documents=state)
    return {"did": identifier, "cid": cid, "uri": "ipfs://" + cid}


def did_set(ctx, role, values):
    transaction = {"TransactionType": "DIDSet"}
    for name, field in (("data", "Data"), ("did_document_text", "DIDDocument"), ("uri", "URI")):
        text = values.get(name, "")
        if text:
            if len(text.encode()) > 256:
                raise ValueError(f"{field} excede 256 bytes antes da codificação hexadecimal.")
            if field == "URI":
                cid_from_uri(text)
            transaction[field] = text.encode().hex().upper()
    if len(transaction) == 1:
        raise ValueError("Preencha ao menos Data, DIDDocument ou URI. Prefira URI = ipfs://<CID>.")
    return ctx.send(role, transaction)


def resolve(ctx, account):
    did_id(account)
    index = hashlib.sha512(bytes.fromhex("0049") + decode_classic_address(account)).digest()[:32].hex().upper()
    result = ctx.ledger.rpc("ledger_entry", index=index, ledger_index="validated")
    node = result["node"]
    if node.get("LedgerEntryType") != "DID" or node.get("Account") != account:
        raise ValueError("Objeto DID inválido para esta conta.")
    try:
        uri = bytes.fromhex(node["URI"]).decode()
    except (ValueError, KeyError, UnicodeError) as exc:
        raise ValueError("O DID precisa de URI IPFS válida.") from exc
    document = ipfs(ctx).get_json(uri)
    public_document(document)
    if document.get("id") != did_id(account):
        raise ValueError("O documento recuperado não corresponde ao DID consultado.")
    return {"did": document["id"], "uri": uri, "document": document,
            "ledger_hash": result.get("ledger_hash"), "index": index}


def consult_did(ctx, role, values):
    result = resolve(ctx, values.get("account") or ctx.address(role))
    if values.get("download") == "1":
        account = account_from_did(result["did"])
        result.update(save_download(ctx, role, account + ".did.json", result["document"]))
    return result


def download_did(ctx, role, values):
    return consult_did(ctx, role, {**values, "download": "1"})


def upload_methodology(ctx, role, values):
    if role != "credential_issuer":
        raise ValueError("A metodologia é publicada pelo Emissor.")
    document = document_json(values.get("methodology_document", ""))
    public_document(document)
    cid = ipfs(ctx).add_json(document)
    ctx.state.update(methodology_uri="ipfs://" + cid)
    return {"cid": cid, "uri": "ipfs://" + cid}


def consult_issuer(ctx, role, values):
    account = values.get("issuer") or ctx.address("credential_issuer")
    result = resolve(ctx, account)
    for service in result["document"].get("service", []):
        if service.get("type") == "urn:pistis:service:methodology":
            uri = service["serviceEndpoint"]
            methodology = ipfs(ctx).get_json(uri)
            public_document(methodology)
            result["methodology"] = {"uri": uri, "document": methodology}
            result["downloads"] = [save_download(ctx, role, account + ".did.json", result["document"]),
                                   save_download(ctx, role, account + ".methodology.json", methodology)]
            return result
    raise ValueError("O DID do Emissor não referencia uma metodologia.")


OPERATIONS = {"upload_did": upload_did, "did_set": did_set, "consult_did": consult_did,
              "download_did": download_did, "upload_methodology": upload_methodology, "consult_issuer": consult_issuer}
