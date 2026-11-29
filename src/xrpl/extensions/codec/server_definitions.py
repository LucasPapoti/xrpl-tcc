"""Definições do codec a partir do ``server_definitions`` do próprio nó (N09).

Uso previsto: nas redes públicas (perfis ``testnet``/``devnet``), se o XLS-66 do servidor
3.5.x divergir do xrpl-py 5.0.0 (ver ``tests/redes/check_definitions.py``), o cliente pode
carregar as definições do nó em tempo de execução (``PISTIS_CODEC_FROM_SERVER=1``), do
mesmo jeito que ``register_pistis_fields()`` muda o codec em memória. Os arquivos instalados
do xrpl-py não mudam. ``snapshot``/``restore`` permitem voltar ao estado anterior (testes).
"""

import copy

from xrpl.core.binarycodec.definitions import definitions as D
from xrpl.core.binarycodec.definitions.field_header import FieldHeader
from xrpl.core.binarycodec.definitions.field_info import FieldInfo

_MAPS = ("_DEFINITIONS", "_FIELD_INFO_MAP", "_FIELD_HEADER_NAME_MAP",
         "_TRANSACTION_TYPE_CODE_TO_STR_MAP", "_TRANSACTION_RESULTS_CODE_TO_STR_MAP",
         "_LEDGER_ENTRY_TYPES_CODE_TO_STR_MAP")
_APPLIED = {}
_ORIGINAL = {}  # definições do xrpl-py antes da primeira aplicação (restore_original)


def snapshot():
    return {name: copy.deepcopy(getattr(D, name)) for name in _MAPS}


def restore(state):
    for name, value in state.items():
        target = getattr(D, name)
        target.clear()
        target.update(copy.deepcopy(value))
    D._TYPE_ORDINAL_MAP = D._DEFINITIONS["TYPES"]
    _APPLIED.clear()


def restore_original():
    """Volta às definições do xrpl-py se ``apply_server_definitions`` já rodou no processo.

    ``configure_codec`` chama ao voltar a L/P ou ao desligar ``PISTIS_CODEC_FROM_SERVER``
    (revisão N09, ponto 2c). Sem aplicação anterior, não faz nada.
    """
    if _ORIGINAL:
        restore(_ORIGINAL["state"])
        _ORIGINAL.clear()
        return True
    return False


def to_client_format(result):
    """``server_definitions`` (FIELDS em lista de pares) → formato interno do xrpl-py."""
    fields = result["FIELDS"]
    if isinstance(fields, list):
        fields = {name: info for name, info in fields}
    return {"TYPES": dict(result["TYPES"]), "FIELDS": dict(fields),
            "LEDGER_ENTRY_TYPES": dict(result["LEDGER_ENTRY_TYPES"]),
            "TRANSACTION_RESULTS": dict(result["TRANSACTION_RESULTS"]),
            "TRANSACTION_TYPES": dict(result["TRANSACTION_TYPES"])}


def apply_server_definitions(result):
    """Substitui, em memória, as definições do codec pelas do nó. Devolve o hash aplicado."""
    defs = to_client_format(result)
    if not _ORIGINAL:
        _ORIGINAL["state"] = snapshot()
    for key in ("TYPES", "FIELDS", "LEDGER_ENTRY_TYPES", "TRANSACTION_RESULTS",
                "TRANSACTION_TYPES"):
        D._DEFINITIONS[key].clear()
        D._DEFINITIONS[key].update(defs[key])
    D._TYPE_ORDINAL_MAP = D._DEFINITIONS["TYPES"]
    D._FIELD_INFO_MAP.clear()
    D._FIELD_HEADER_NAME_MAP.clear()
    for name, info in D._DEFINITIONS["FIELDS"].items():
        if info["type"] not in D._TYPE_ORDINAL_MAP:
            continue
        D._FIELD_INFO_MAP[name] = FieldInfo(info["nth"], info["isVLEncoded"],
                                            info["isSerialized"], info["isSigningField"],
                                            info["type"])
        D._FIELD_HEADER_NAME_MAP[FieldHeader(D._TYPE_ORDINAL_MAP[info["type"]],
                                             info["nth"])] = name
    for target, source in ((D._TRANSACTION_TYPE_CODE_TO_STR_MAP, "TRANSACTION_TYPES"),
                           (D._TRANSACTION_RESULTS_CODE_TO_STR_MAP, "TRANSACTION_RESULTS"),
                           (D._LEDGER_ENTRY_TYPES_CODE_TO_STR_MAP, "LEDGER_ENTRY_TYPES")):
        target.clear()
        target.update({value: key for key, value in D._DEFINITIONS[source].items()})
    return result.get("hash")


def apply_from_node(url, rpc=None):
    """Busca ``server_definitions`` no nó ``url`` (uma vez por sessão) e aplica ao codec."""
    if url in _APPLIED:
        return _APPLIED[url]
    if rpc is None:
        import requests
        response = requests.post(url, json={"method": "server_definitions", "params": [{}]},
                                 timeout=30)
        response.raise_for_status()
        result = response.json()["result"]
    else:
        result = rpc("server_definitions")
    _APPLIED[url] = apply_server_definitions(result)
    return _APPLIED[url]
