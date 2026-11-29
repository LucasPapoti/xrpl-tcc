"""Smoke test do DID (XLS-40) no nó local: python -m tests.redes.smoke_did [--out arquivo.json].

Passos:
1. financia uma conta nova (Ed25519, só em memória) pela gênese;
2. envia ``DIDSet`` com ``URI`` (hex de ``ipfs://teste``), ``Data`` (32 bytes) e
   ``DIDDocument`` vazio, e espera a validação;
3. lê o objeto com ``ledger_entry {"did": <conta>}`` no ledger validado;
4. envia ``DIDDelete`` e confere que o objeto deixou de existir;
5. confere a reserva de proprietário (``OwnerCount`` 0 -> 1 -> 0).

Se algo falhar no meio e a conta tiver ficado com um DID no ledger validado, o
``finally`` envia um ``DIDDelete`` de limpeza para não deixar DID órfão, e o JSON
é gravado mesmo assim, com ``meta.erro``. Código de saída: 0 aprovado, 1 reprovado, 2 erro de ambiente/execução.

As transações são montadas com os modelos ``DIDSet``/``DIDDelete`` do xrpl-py e
submetidas pelo helper ``tests/cenarios/ledger.py``, que devolve o resultado final
validado mesmo em ``tec*``. Seeds e chaves privadas não são gravadas na saída.

Só roda contra um RPC local (127.0.0.1/localhost): não é para testnet nem devnet.
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlparse

from xrpl.core.binarycodec import decode, encode
from xrpl.models.transactions import DIDDelete, DIDSet

from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.utils.common import JSON_RPC_URL, PROJECT_DIR, rpc

DEFAULT_OUT = PROJECT_DIR / "tests" / "redes" / "output" / "N01-smoke-did.json"
URI_TEXTO = "ipfs://teste"
URI_HEX = URI_TEXTO.encode("utf-8").hex().upper()
DATA_HEX = hashlib.sha256(b"pistis:N01:smoke-did").hexdigest().upper()  # 32 bytes fictícios
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def exigir_rpc_local():
    host = urlparse(JSON_RPC_URL).hostname
    if host not in LOCAL_HOSTS:
        raise SystemExit(f"RPC {JSON_RPC_URL} não é local; o smoke test só roda no nó local")


def did_entry(address, ledger_index="validated"):
    result = rpc("ledger_entry", did=address, ledger_index=ledger_index)
    return {"index": result.get("index"), "ledger_index": result.get("ledger_index"),
            "node": result.get("node"), "error": result.get("error")}


def modelo_para_dict(model, address):
    """Serializa o modelo do xrpl-py e confere a ida e volta pelo codec binário."""
    tx = model.to_xrpl()
    tx.pop("SigningPubKey", None)  # preenchido na assinatura
    probe = dict(tx, Account=address, Fee="10", Sequence=1, SigningPubKey="")
    roundtrip = decode(encode(probe))
    if roundtrip != probe:
        raise AssertionError(f"codec não preserva {model.transaction_type}: {roundtrip}")
    return tx


def resumo(rec):
    return {k: rec.get(k) for k in ("label", "tx_type", "engine_result", "result", "hash",
                                     "ledger_index", "validated", "fee_drops", "blob_bytes",
                                     "note")}


def owner_count(address):
    return rpc("account_info", account=address, ledger_index="validated")[
        "account_data"]["OwnerCount"]


def executar(saida, conta):
    """Corpo do smoke test; preenche ``saida`` e devolve True se tudo passou."""
    v = saida["verificacoes"]
    fund = A.financiar([conta], [])[0]
    saida["transacoes"].append(resumo(fund))
    saida["_financiada"] = True
    v["owner_count_inicial"] = owner_count(conta.address)

    did_set = modelo_para_dict(
        DIDSet(account=conta.address, uri=URI_HEX, data=DATA_HEX, did_document=""),
        conta.address)
    saida["did_set_campos"] = {"URI": URI_HEX, "URI_texto": URI_TEXTO, "Data": DATA_HEX,
                               "DIDDocument": did_set.get("DIDDocument")}
    rec_set = L.send(did_set, conta.wallet, "DIDSet")
    saida["transacoes"].append(resumo(rec_set))
    v["did_set_tesSUCCESS_validado"] = rec_set["result"] == "tesSUCCESS" and bool(
        rec_set.get("validated"))
    v["did_set_criou_DID_no_meta"] = L.created(rec_set, "DID")

    lido = did_entry(conta.address)
    saida["ledger_entry_apos_DIDSet"] = lido
    node = lido["node"] or {}
    v["objeto_DID_presente"] = node.get("LedgerEntryType") == "DID"
    v["objeto_DID_index_igual_meta"] = lido["index"] == v["did_set_criou_DID_no_meta"]
    v["campos_conferem"] = (node.get("URI") == URI_HEX and node.get("Data") == DATA_HEX
                            and "DIDDocument" not in node and node.get("Account") == conta.address)
    v["account_objects_did_apos_set"] = len(L.account_objects(conta.address, type_="did"))
    v["owner_count_apos_set"] = owner_count(conta.address)

    did_delete = modelo_para_dict(DIDDelete(account=conta.address), conta.address)
    rec_del = L.send(did_delete, conta.wallet, "DIDDelete")
    saida["transacoes"].append(resumo(rec_del))
    v["did_delete_tesSUCCESS_validado"] = rec_del["result"] == "tesSUCCESS" and bool(
        rec_del.get("validated"))
    v["did_delete_apagou_DID_no_meta"] = any(
        d["type"] == "DID" and d["id"] == lido["index"] for d in rec_del.get("deleted") or [])

    depois = did_entry(conta.address)
    saida["ledger_entry_apos_DIDDelete"] = depois
    v["objeto_DID_ausente"] = depois["node"] is None and depois["error"] == "entryNotFound"
    v["account_objects_did_apos_delete"] = len(L.account_objects(conta.address, type_="did"))
    v["owner_count_apos_delete"] = owner_count(conta.address)

    return bool(v["did_set_tesSUCCESS_validado"] and v["objeto_DID_presente"]
                and v["objeto_DID_index_igual_meta"] and v["campos_conferem"]
                and v["account_objects_did_apos_set"] == 1
                and v["did_delete_tesSUCCESS_validado"] and v["did_delete_apagou_DID_no_meta"]
                and v["objeto_DID_ausente"] and v["account_objects_did_apos_delete"] == 0
                and (v["owner_count_inicial"], v["owner_count_apos_set"],
                     v["owner_count_apos_delete"]) == (0, 1, 0))


def limpar_did_orfao(saida, conta):
    """Se a conta ficou com um DID no ledger validado, apaga-o (melhor esforço)."""
    if not saida.pop("_financiada", False):
        return
    try:
        if did_entry(conta.address)["node"] is None:
            return
        rec = L.send(modelo_para_dict(DIDDelete(account=conta.address), conta.address),
                     conta.wallet, "DIDDelete-limpeza")
        saida["transacoes"].append(resumo(rec))
        saida["meta"]["limpeza"] = rec["result"]
    except Exception as exc:  # noqa: BLE001
        saida["meta"]["limpeza"] = f"falhou: {exc!r}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    exigir_rpc_local()

    conta = A.nova_conta("did_smoke")
    saida = {"meta": {
        "inicio_utc": datetime.now(timezone.utc).isoformat(), "rpc": JSON_RPC_URL,
        "xrpl_py": version("xrpl-py"), "conta": conta.address,
        "nota": "seed e chave privada não são gravadas; conta nova a cada execução",
    }, "transacoes": [], "verificacoes": {}}
    ok, codigo = False, 2
    try:
        info = rpc("server_info")["info"]
        saida["meta"]["build_version"] = info.get("build_version")
        saida["meta"]["complete_ledgers_inicio"] = info.get("complete_ledgers")
        saida["meta"]["reserve_base_xrp"] = (info.get("validated_ledger") or {}).get(
            "reserve_base_xrp")
        saida["meta"]["reserve_inc_xrp"] = (info.get("validated_ledger") or {}).get(
            "reserve_inc_xrp")
        ok = executar(saida, conta)
        codigo = 0 if ok else 1
    except Exception as exc:  # noqa: BLE001  (erro de ambiente/RPC: grava o parcial)
        saida["meta"]["erro"] = repr(exc)
    finally:
        limpar_did_orfao(saida, conta)
        saida.pop("_financiada", None)
        saida["meta"]["fim_utc"] = datetime.now(timezone.utc).isoformat()
        saida["meta"]["aprovado"] = bool(ok)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(saida, indent=2, ensure_ascii=False, default=str),
                            encoding="utf-8")

    for rec in saida["transacoes"]:
        print(f"{str(rec['label']):10} prelim={str(rec['engine_result']):<14} "
              f"final={rec['result']} ledger={rec['ledger_index']} hash={rec['hash']}")
    print(json.dumps(saida["verificacoes"], ensure_ascii=False))
    if "erro" in saida["meta"]:
        print("ERRO:", saida["meta"]["erro"], file=sys.stderr)
    print({0: "APROVADO", 1: "REPROVADO", 2: "ERRO"}[codigo], "->", args.out)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
