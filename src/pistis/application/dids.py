"""DID generation, publication, resolution and local downloads, shared by web and role scripts."""

import hashlib
import json
import re

from xrpl.core.addresscodec import decode_classic_address, is_valid_classic_address
from xrpl.core.keypairs import derive_classic_address

from src.pistis.application import methodology
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.document_crypto import (
    ED25519_PUB, X25519_PUB, from_multikey, multikey, xrpl_public_key,
)
from src.pistis.infrastructure.ipfs import IPFS, MAX_DOCUMENT_BYTES, cid_from_uri
from src.pistis.infrastructure.storage.json_store import JsonStore

DID_CONTEXT = ["https://www.w3.org/ns/did/v1", "https://w3id.org/security/multikey/v1"]
HOLDER_ROLES = ("tomador", "depositante")
METHODOLOGY_SERVICE = "urn:pistis:service:methodology"
# W3C Bitstring Status List of the Issuer's VCs, published on IPFS (see status_list.py).
STATUS_LIST_SERVICE = "urn:pistis:service:status-list"
STATUS_LIST_FRAGMENT = "#status-list"
VERIFIER_POLICY_SERVICE = "urn:pistis:service:verifier-policy"
VERIFIER_POLICY_FRAGMENT = "#politica"
SIGNING_KEY = "#key-1"
ENCRYPTION_KEY = "#key-x25519"
PRIVATE_FIELDS = ("d", "seed", "privatekey", "private_key", "master_seed",
                  "privatekeymultibase", "secretkeymultibase", "privatekeyjwk")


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
    # Reject private material anywhere, including accidentally uploaded keys.
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in PRIVATE_FIELDS:
                raise ValueError("Documentos públicos não podem conter chaves privadas ou seeds.")
            public_document(item)
    elif isinstance(value, list):
        for item in value:
            public_document(item)


def absolute(document_id, reference):
    return document_id + reference if isinstance(reference, str) and reference.startswith("#") else reference


def relation_keys(document, relation):
    """Raw public keys {absolute method id: bytes} usable for a verification relationship."""
    identifier = document.get("id")
    methods = {}
    for item in document.get("verificationMethod", []):
        if isinstance(item, dict):
            methods[absolute(identifier, item.get("id"))] = item
    codec = X25519_PUB if relation == "keyAgreement" else ED25519_PUB
    keys = {}
    for reference in document.get(relation, []):
        method = reference if isinstance(reference, dict) else methods.get(absolute(identifier, reference))
        if not isinstance(method, dict) or method.get("type") != "Multikey" or method.get("controller") != identifier:
            continue
        try:
            keys[absolute(identifier, method.get("id"))] = from_multikey(method.get("publicKeyMultibase"), codec)
        except ValueError:
            continue
    return keys


def verification_key(document, relation):
    keys = relation_keys(document, relation)
    if not keys:
        raise ValueError(f"O DID não contém chave Multikey válida para {relation}.")
    method_id, key = next(iter(keys.items()))
    return {"id": method_id, "key": key}


def methodology_uri(document):
    for service in document.get("service", []):
        if isinstance(service, dict) and service.get("type") == METHODOLOGY_SERVICE:
            uri = service.get("serviceEndpoint", "")
            cid_from_uri(uri)
            return uri
    raise ValueError("O DID do Emissor não referencia uma metodologia.")


def status_list_service(document):
    target = f"{document.get('id')}{STATUS_LIST_FRAGMENT}"
    for service in document.get("service", []):
        if isinstance(service, dict) and (absolute(document.get("id"), service.get("id")) == target
                                          or service.get("type") == STATUS_LIST_SERVICE):
            return service
    return None


def status_list_uri(document):
    """ipfs:// URI of the Issuer's current status list, from the #status-list service of its DID."""
    service = status_list_service(document)
    uri = service.get("serviceEndpoint") if service else None
    if not isinstance(uri, str):
        raise ValueError("O DID do Emissor não referencia uma lista de status.")
    cid_from_uri(uri)
    return uri


def verifier_policy_uri(document):
    for service in document.get("service", []):
        if isinstance(service, dict) and service.get("type") == VERIFIER_POLICY_SERVICE:
            return service["serviceEndpoint"]
    raise ValueError("O DID do Verificador não referencia uma política.")


def check_did_document(document, account, role=None):
    """Structural checks of the Pistis DID format; #key-1 must be the account's Ed25519 key."""
    public_document(document)
    identifier = did_id(account)
    if document.get("id") != identifier:
        raise ValueError("O id do documento deve corresponder à conta e à rede configurada.")
    context = document.get("@context")
    if not isinstance(context, list) or context[:2] != DID_CONTEXT:
        raise ValueError("O @context deve ser " + json.dumps(DID_CONTEXT) + ".")
    key_id = identifier + SIGNING_KEY
    for relation in ("authentication", "assertionMethod"):
        key = relation_keys(document, relation).get(key_id)
        if key is None:
            raise ValueError(f"{relation} deve referenciar {SIGNING_KEY} (Multikey Ed25519).")
        if derive_classic_address("ED" + key.hex().upper()) != account:
            raise ValueError(f"A chave {SIGNING_KEY} deve ser a chave Ed25519 da conta XRPL.")
    if role in HOLDER_ROLES:
        verification_key(document, "keyAgreement")
    if role == "emissor_de_credenciais":
        methodology_uri(document)
        if status_list_service(document) is not None:
            status_list_uri(document)
    if role == "verificador":
        verifier_policy_uri(document)
    return document


def build_did_document(ctx, role):
    account = ctx.address(role)
    identifier = did_id(account)
    document = {
        "@context": list(DID_CONTEXT), "id": identifier,
        "verificationMethod": [{
            "id": identifier + SIGNING_KEY, "type": "Multikey", "controller": identifier,
            "publicKeyMultibase": multikey(xrpl_public_key(ctx.wallet(role).public_key), ED25519_PUB),
        }],
        "authentication": [SIGNING_KEY], "assertionMethod": [SIGNING_KEY],
    }
    if role in HOLDER_ROLES:
        public = bytes(ctx.encryption_key(role).public_key)
        document["verificationMethod"].append({
            "id": identifier + ENCRYPTION_KEY, "type": "Multikey", "controller": identifier,
            "publicKeyMultibase": multikey(public, X25519_PUB),
        })
        document["keyAgreement"] = [ENCRYPTION_KEY]
    if role == "emissor_de_credenciais":
        uri = ctx.state.read().get("methodology_uri")
        if not uri:
            raise ValueError("Publique a metodologia antes de gerar o DID do Emissor.")
        document["service"] = [{"id": identifier + "#metodologia", "type": METHODOLOGY_SERVICE,
                                "serviceEndpoint": uri}]
        status_uri = ctx.state.read().get("status_list_uri")
        if status_uri:
            document["service"].append({"id": identifier + STATUS_LIST_FRAGMENT, "type": STATUS_LIST_SERVICE,
                                        "serviceEndpoint": status_uri})
    if role == "verificador":
        uri = ctx.state.read().get("verifier_policy_uri")
        if not uri:
            raise ValueError("Publique a política antes de gerar o DID do Verificador.")
        document["service"] = [{"id": identifier + VERIFIER_POLICY_FRAGMENT, "type": VERIFIER_POLICY_SERVICE,
                                "serviceEndpoint": uri}]
    return document


def ipfs(ctx):
    return getattr(ctx, "ipfs", None) or IPFS()


def role_directory(ctx, role):
    # data_root lets the test scripts isolate their files; the app uses its data directory (PISTIS_DATA_DIR).
    return (getattr(ctx, "data_root", None) or ctx.log_root) / role


def save_download(ctx, role, name, document, folder="download"):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.json", name):
        raise ValueError("Nome de download inválido.")
    if folder != "download":
        raise ValueError("Pasta de destino inválida.")
    path = role_directory(ctx, role) / folder / name
    directory = role_directory(ctx, role).resolve()
    if not path.resolve().is_relative_to(directory) or path.is_symlink():
        raise ValueError("Diretório de download inválido.")
    JsonStore(path).write(document)
    return {"filename": name, "saved_to": str(path), "document": document}


def generate_did(ctx, role, values):
    return {"did": did_id(ctx.address(role)), "document": build_did_document(ctx, role)}


def upload_did(ctx, role, values):
    """Publish the DID document; with no file, it is generated from this role's account."""
    if values.get("did_document"):
        document = document_json(values["did_document"])
        if role == "emissor_de_credenciais":
            state = ctx.state.read()
            for service in document.get("service", []):
                if isinstance(service, dict) and service.get("serviceEndpoint") == "ipfs://CID_METODOLOGIA":
                    service["serviceEndpoint"] = state.get("methodology_uri", "")
                if isinstance(service, dict) and service.get("serviceEndpoint") == "ipfs://CID_STATUS_LIST":
                    if not state.get("status_list_uri"):
                        raise ValueError("Publique a lista de status antes de usar ipfs://CID_STATUS_LIST no DID.")
                    service["serviceEndpoint"] = state["status_list_uri"]
    else:
        document = build_did_document(ctx, role)
    check_did_document(document, ctx.address(role), role)
    if role in HOLDER_ROLES and ctx.has_encryption_key(role):
        if verification_key(document, "keyAgreement")["key"] != bytes(ctx.encryption_key(role).public_key):
            raise ValueError("A chave keyAgreement deve corresponder à chave de cifragem configurada no .env.")
    cid = ipfs(ctx).add_json(document)
    identifier = document["id"]
    state = ctx.state.read().get("did_documents", {})
    state[role] = {"id": identifier, "cid": cid, "uri": "ipfs://" + cid}
    ctx.state.update(did_documents=state)
    return {"did": identifier, "cid": cid, "uri": "ipfs://" + cid, "document": document}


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
    check_did_document(document, account)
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
    """Publish the rules of each type and the catalog that points to them. No file: the project's catalog."""
    if role != "emissor_de_credenciais":
        raise ValueError("A metodologia é publicada pelo Emissor.")
    content = values.get("methodology_document") or methodology.CATALOG_FILE.read_text(encoding="utf-8")
    document = document_json(content)
    public_document(document)
    cid, rules = methodology.publish(ipfs(ctx), document)
    ctx.state.update(methodology_uri="ipfs://" + cid, methodology_rules=rules)
    return {"cid": cid, "uri": "ipfs://" + cid, "rules": {kind: item["uri"] for kind, item in rules.items()}}


def consult_issuer(ctx, role, values):
    account = values.get("issuer") or ctx.address("emissor_de_credenciais")
    result = resolve(ctx, account)
    uri = methodology_uri(result["document"])
    methodology = ipfs(ctx).get_json(uri)
    public_document(methodology)
    result["methodology"] = {"uri": uri, "document": methodology}
    result["downloads"] = [save_download(ctx, role, account + ".did.json", result["document"]),
                           save_download(ctx, role, account + ".methodology.json", methodology)]
    return result


def publish_status_list(ctx, role, values):
    # Imported here: status_list imports this module, so a top-level import would be circular.
    from src.pistis.application import status_list
    return status_list.publish_status_list(ctx, role, values)


OPERATIONS = {"generate_did": generate_did, "upload_did": upload_did, "did_set": did_set,
              "consult_did": consult_did, "download_did": download_did,
              "upload_methodology": upload_methodology, "consult_issuer": consult_issuer,
              "publish_status_list": publish_status_list}
