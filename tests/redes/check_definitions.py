"""Compara o ``server_definitions`` dos nós com o codec do cliente (N09).

Uso: python -m tests.redes.check_definitions [--out arquivo.json] [--nos-proprios]
     [--alvo NOME=URL ...]

Alvos padrão (somente leitura: só ``server_info`` e ``server_definitions``):

- ``local`` (L, ``http://127.0.0.1:5005``) e ``privada-v1`` (P, ``http://127.0.0.1:5301``):
  comparados com xrpl-py 5.0.0 **mais** a extensão ``src/xrpl/extensions/codec/pistis.py``;
- ``testnet-publico`` (``https://s.altnet.rippletest.net:51234``) e ``devnet-publico``
  (``https://s.devnet.rippletest.net:51234``): comparados com o xrpl-py 5.0.0 puro. Os nós
  próprios T1/T2/D1 (N06) estão parados para economizar RAM; ``--nos-proprios`` acrescenta
  ``http://127.0.0.1:5105`` e ``:5205`` (se estiverem no ar).

Saída (JSON): para cada alvo, ``build_version``, ``network_id``, hash das definições e as
divergências em relação ao cliente: campos (código ``nth``, tipo e *flags*) dos tipos de
transação de interesse (pelo ``TRANSACTION_FORMATS`` do próprio servidor), campos só do
servidor ou só do cliente, tipos de transação, tipos de objeto e códigos ``TER``. Também: a
colisão dos campos Pistis (``BorrowerDomainID`` Hash256 nº 42, ``CredentialIssuer``
AccountID nº 32) com campos oficiais e a comparação dos formatos (``TRANSACTION_FORMATS`` e
``LEDGER_ENTRY_FORMATS``) de cada servidor com os do *fork* (nó local).
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlparse

import requests

from src.xrpl.extensions.codec.pistis import PISTIS_FIELDS

PROJECT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_OUT = PROJECT_DIR / "tests" / "redes" / "output" / "N09-definitions-diff.json"
READ_ONLY_METHODS = frozenset({"server_info", "server_definitions"})
PUBLIC_HOSTS = frozenset({"s.altnet.rippletest.net", "s.devnet.rippletest.net"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

TX_TYPES = ("LoanSet", "LoanBrokerSet", "LoanBrokerCoverDeposit", "LoanPay", "LoanManage",
            "LoanDelete", "VaultCreate", "VaultDeposit", "VaultWithdraw", "VaultSet",
            "CredentialCreate", "CredentialAccept", "CredentialDelete",
            "PermissionedDomainSet", "PermissionedDomainDelete", "DIDSet", "DIDDelete")
LEDGER_ENTRIES = ("Loan", "LoanBroker", "Vault", "Credential", "PermissionedDomain", "DID")
COMMON_FIELDS = ("TransactionType", "Account", "Fee", "Sequence", "Flags",
                 "LastLedgerSequence", "SigningPubKey", "TxnSignature", "NetworkID")
FIELD_ATTRS = ("nth", "type", "isVLEncoded", "isSerialized", "isSigningField")

DEFAULT_TARGETS = (
    ("local", "http://127.0.0.1:5005", "pistis"),
    ("privada-v1", "http://127.0.0.1:5301", "pistis"),
    ("testnet-publico", "https://s.altnet.rippletest.net:51234", "xrpl-py"),
    ("devnet-publico", "https://s.devnet.rippletest.net:51234", "xrpl-py"),
)
OWN_NODES = (("testnet-T1", "http://127.0.0.1:5105", "xrpl-py"),
             ("devnet-D1", "http://127.0.0.1:5205", "xrpl-py"))


def rpc(url, method, timeout=30, session=requests):
    """RPC somente leitura: só ``server_info``/``server_definitions`` e hosts conhecidos."""
    if method not in READ_ONLY_METHODS:
        raise ValueError(f"método {method} não é permitido aqui (somente leitura)")
    host = urlparse(url).hostname
    if host not in LOCAL_HOSTS | PUBLIC_HOSTS:
        raise ValueError(f"host {host} fora da lista permitida")
    response = session.post(url, json={"method": method, "params": [{}]}, timeout=timeout)
    response.raise_for_status()
    return response.json()["result"]


# --- definições do cliente -----------------------------------------------------------------

def client_definitions(with_pistis):
    """xrpl-py 5.0.0 do arquivo instalado (não o estado em memória) e, se pedido, os campos
    Pistis do jeito que ``register_pistis_fields`` os define."""
    from xrpl.core.binarycodec.definitions.definitions import load_definitions
    defs = load_definitions()
    defs = {k: dict(v) for k, v in defs.items()}
    if with_pistis:
        for name, template, ordinal in PISTIS_FIELDS:
            defs["FIELDS"][name] = {**defs["FIELDS"][template], "nth": ordinal}
    return defs


def server_fields(result):
    fields = result["FIELDS"]
    return dict(fields) if isinstance(fields, list) else fields


# --- comparação ----------------------------------------------------------------------------

def compare_fields(server, client, names):
    diverge, only_server, only_client = [], [], []
    for name in sorted(names):
        s, c = server.get(name), client.get(name)
        if s is None and c is None:
            continue
        if s is None:
            only_client.append({"campo": name, "cliente": {k: c.get(k) for k in FIELD_ATTRS}})
        elif c is None:
            only_server.append({"campo": name, "servidor": {k: s.get(k) for k in FIELD_ATTRS}})
        else:
            diff = {k: {"servidor": s.get(k), "cliente": c.get(k)}
                    for k in FIELD_ATTRS if s.get(k) != c.get(k)}
            if diff:
                diverge.append({"campo": name, "diferencas": diff})
    return diverge, only_server, only_client


def compare_codes(server, client, names=None):
    names = sorted(set(server) | set(client)) if names is None else sorted(names)
    out = {"divergentes": [], "so_servidor": [], "so_cliente": []}
    for name in names:
        s, c = server.get(name), client.get(name)
        if s is None and c is None:
            continue
        if s is None:
            out["so_cliente"].append({"nome": name, "cliente": c})
        elif c is None:
            out["so_servidor"].append({"nome": name, "servidor": s})
        elif s != c:
            out["divergentes"].append({"nome": name, "servidor": s, "cliente": c})
    return out


def pistis_collisions(fields):
    """Campos oficiais do servidor com o mesmo (tipo, nth) dos campos Pistis."""
    out = []
    for name, template, ordinal in PISTIS_FIELDS:
        type_name = {"DomainID": "Hash256", "Issuer": "AccountID"}[template]
        same_code = sorted(k for k, v in fields.items()
                           if v.get("type") == type_name and v.get("nth") == ordinal and k != name)
        out.append({"campo_pistis": name, "tipo": type_name, "nth": ordinal,
                    "no_servidor": name in fields,
                    "mesmo_codigo_no_servidor": same_code,
                    "colide": bool(same_code)})
    return out


def formats_diff(result, reference):
    """Formatos do servidor × do *fork* (nó local), para os tipos de interesse."""
    out = {}
    for section, names in (("TRANSACTION_FORMATS", TX_TYPES),
                           ("LEDGER_ENTRY_FORMATS", LEDGER_ENTRIES)):
        mine, ref = result.get(section) or {}, reference.get(section) or {}
        diffs = {}
        for name in names:
            a = {f["name"]: f.get("optionality") for f in mine.get(name, [])}
            b = {f["name"]: f.get("optionality") for f in ref.get(name, [])}
            if name not in mine and name not in ref:
                continue
            item = {}
            if name not in mine or name not in ref:
                item["presente"] = {"servidor": name in mine, "fork": name in ref}
            extra = sorted(set(a) - set(b))
            missing = sorted(set(b) - set(a))
            optional = sorted(k for k in set(a) & set(b) if a[k] != b[k])
            if extra:
                item["so_no_servidor"] = extra
            if missing:
                item["so_no_fork"] = missing
            if optional:
                item["opcionalidade_diferente"] = {k: {"servidor": a[k], "fork": b[k]}
                                                   for k in optional}
            if item:
                diffs[name] = item
        out[section] = diffs
    flags, ref_flags = result.get("TRANSACTION_FLAGS") or {}, reference.get("TRANSACTION_FLAGS") or {}
    flag_diffs = {}
    for name in TX_TYPES:
        a, b = flags.get(name) or {}, ref_flags.get(name) or {}
        if a != b:
            flag_diffs[name] = {"so_no_servidor": {k: v for k, v in a.items() if b.get(k) != v},
                                "so_no_fork": {k: v for k, v in b.items() if a.get(k) != v}}
    out["TRANSACTION_FLAGS"] = flag_diffs
    return out


def analyse(result, client, reference=None):
    fields = server_fields(result)
    formats = result.get("TRANSACTION_FORMATS") or {}
    relevant = set(COMMON_FIELDS)
    for tx in TX_TYPES:
        relevant.update(f["name"] for f in formats.get(tx, []))
    for name, _, _ in PISTIS_FIELDS:
        relevant.add(name)
    diverge, only_server, only_client = compare_fields(fields, client["FIELDS"], relevant)
    all_div, all_server, all_client = compare_fields(fields, client["FIELDS"],
                                                     set(fields) | set(client["FIELDS"]))
    report = {
        "hash_definicoes": result.get("hash"),
        "campos_de_interesse": {
            "total": len(relevant),
            "divergentes": diverge, "so_servidor": only_server, "so_cliente": only_client,
        },
        "campos_todos": {"divergentes": len(all_div), "so_servidor": len(all_server),
                         "so_cliente": len(all_client),
                         "nomes_so_servidor": [x["campo"] for x in all_server],
                         "nomes_so_cliente": [x["campo"] for x in all_client],
                         "nomes_divergentes": [x["campo"] for x in all_div]},
        "tipos_de_transacao_de_interesse": compare_codes(result["TRANSACTION_TYPES"],
                                                         client["TRANSACTION_TYPES"], TX_TYPES),
        "tipos_de_transacao_todos": compare_codes(result["TRANSACTION_TYPES"],
                                                  client["TRANSACTION_TYPES"]),
        "tipos_de_objeto_de_interesse": compare_codes(result["LEDGER_ENTRY_TYPES"],
                                                      client["LEDGER_ENTRY_TYPES"],
                                                      LEDGER_ENTRIES),
        "codigos_TER": compare_codes(result["TRANSACTION_RESULTS"],
                                     client["TRANSACTION_RESULTS"]),
        "tipos_de_campo": compare_codes(result["TYPES"], client["TYPES"]),
        "colisao_campos_pistis": pistis_collisions(fields),
        "formatos_de_interesse": {tx: [f["name"] for f in formats.get(tx, [])] for tx in TX_TYPES},
    }
    if reference is not None:
        report["formatos_vs_fork"] = formats_diff(result, reference)
    report["resumo"] = {
        "campos_de_interesse_divergentes": len(diverge),
        "campos_de_interesse_so_servidor": len(only_server),
        "campos_de_interesse_so_cliente": len(only_client),
        "tipos_tx_de_interesse_divergentes": len(report["tipos_de_transacao_de_interesse"]
                                                 ["divergentes"]),
        "TER_divergentes": len(report["codigos_TER"]["divergentes"]),
        "TER_so_servidor": len(report["codigos_TER"]["so_servidor"]),
        "TER_so_cliente": len(report["codigos_TER"]["so_cliente"]),
        "pistis_colide": [c["campo_pistis"] for c in report["colisao_campos_pistis"]
                          if c["colide"]],
    }
    return report


def collect(targets, session=requests):
    data = {}
    for name, url, _ in targets:
        try:
            info = rpc(url, "server_info", session=session)["info"]
            defs = rpc(url, "server_definitions", session=session)
            if defs.get("error"):
                raise RuntimeError(defs.get("error"))
            data[name] = {"url": url, "info": info, "defs": defs}
        except Exception as exc:  # noqa: BLE001 - alvo fora do ar fica registrado
            data[name] = {"url": url, "erro": f"{type(exc).__name__}: {exc}"}
    return data


def build_report(targets, data):
    reference = (data.get("local") or {}).get("defs")
    out = {}
    for name, url, base in targets:
        item = data[name]
        if "erro" in item:
            out[name] = {"url": url, "erro": item["erro"]}
            continue
        client = client_definitions(base == "pistis")
        info = item["info"]
        out[name] = {
            "url": url, "cliente_comparado": ("xrpl-py 5.0.0 + extensão Pistis" if base == "pistis"
                                              else "xrpl-py 5.0.0 (sem extensão)"),
            "build_version": info.get("build_version"), "network_id": info.get("network_id"),
            "server_state": info.get("server_state"),
            "validated_ledger": (info.get("validated_ledger") or {}).get("seq"),
            **analyse(item["defs"], client,
                      reference if reference is not None and name != "local" else None),
        }
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--nos-proprios", action="store_true",
                        help="inclui T1 (5105) e D1 (5205), se estiverem no ar")
    parser.add_argument("--alvo", action="append", default=[], metavar="NOME=URL[,pistis]",
                        help="alvo extra (somente leitura)")
    args = parser.parse_args(argv)
    targets = list(DEFAULT_TARGETS) + (list(OWN_NODES) if args.nos_proprios else [])
    for item in args.alvo:
        name, _, rest = item.partition("=")
        url, _, base = rest.partition(",")
        targets.append((name, url, base or "xrpl-py"))
    data = collect(targets)
    report = {
        "meta": {"gerado_utc": datetime.now(timezone.utc).isoformat(),
                 "xrpl_py": version("xrpl-py"),
                 "metodos": sorted(READ_ONLY_METHODS),
                 "nota": "somente leitura; nós próprios T1/T2/D1 parados (N06): testnet e devnet "
                         "consultadas nos servidores públicos da Ripple",
                 "tipos_de_transacao": list(TX_TYPES)},
        "alvos": build_report(targets, data),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    for name, item in report["alvos"].items():
        if "erro" in item:
            print(f"{name:16} ERRO {item['erro']}")
            continue
        r = item["resumo"]
        print(f"{name:16} {item['build_version']:12} net={item['network_id']} "
              f"campos!={r['campos_de_interesse_divergentes']} "
              f"só-servidor={r['campos_de_interesse_so_servidor']} "
              f"só-cliente={r['campos_de_interesse_so_cliente']} "
              f"tx!={r['tipos_tx_de_interesse_divergentes']} TER!={r['TER_divergentes']} "
              f"TER só-servidor={r['TER_so_servidor']} colisão={r['pistis_colide']}")
    print("->", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
