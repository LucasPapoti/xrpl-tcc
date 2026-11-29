"""Custo e tempo de publicar e resolver um did:xrpl (N04), no nó local.

Rodar: python -m tests.redes.medir_did --n 30 --saida <pasta> [--rodada r1]

Cada iteração usa uma conta nova (Ed25519, financiada pela gênese no início) e, em
ordem ABBA entre as lojas ``ipfs`` (kubo em ``IPFS_API``) e ``cas`` (``ContentStore``
num diretório temporário), mede com o ``XrplDIDRegistry``:

- ``publish``: ``store.put`` do documento DID + ``DIDSet`` até o resultado validado
  (``tests/cenarios/ledger.py``: submit e espera com consulta a cada 0,1 s);
- ``resolve``: ``ledger_entry {"did"}`` no ledger validado + ``store.get`` + conferências
  (sha256 do ``Data``, ``id``, métodos);
- ``deactivate``: ``DIDDelete`` até o resultado validado.

Custos por ``DIDSet``: taxa (``Fee``), bytes do ``tx_blob``, bytes do URI e do
documento, variação de ``OwnerCount`` e a reserva de proprietário correspondente
(``reserve_inc`` do ``server_state``), e a variação de saldo (só a taxa; a reserva
fica bloqueada, não é cobrada). As ``--aquecimento`` primeiras iterações (múltiplo
de 4) são descartadas. No fim os DIDs já foram apagados (e, se uma iteração falhar,
o ``finally`` apaga os que restarem) e os pins criados são desfeitos; os blocos
despinados ficam no *blockstore* do kubo até um ``repo gc``, que não é rodado para
não apagar dados de outras tarefas. Seeds não são gravadas. Só roda contra RPC local.

Leitura do tempo de ``publish`` no nó *standalone*: o ``DIDSet`` até validado mede a
cadência do ``ledger_accept`` (~1 s), e não o custo do DID; não é comparável com
redes com consenso (P/T/D), onde esse tempo é justamente o que se quer medir.
"""

import argparse
import csv
import json
import platform
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from src.pistis.offchain import (
    ContentStore, Identity, IpfsStore, RpcLedger, XrplDIDRegistry, publish_methodology,
)
from src.pistis.offchain.did import network_from_server_info
from src.pistis.offchain.ipfs import DEFAULT_API
from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.cenarios.desempenho import arred, estat, ic_diferenca
from tests.offchain.test_did_xrpl import METHODOLOGY, TrackingStore
from tests.utils.common import JSON_RPC_URL, rpc

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
TEMPOS = ("publish_total_ms", "publish_store_put_ms", "publish_didset_validado_ms",
          "resolve_total_ms", "resolve_ledger_entry_ms", "resolve_store_get_ms",
          "deactivate_ms")


def conta_info(address):
    data = rpc("account_info", account=address, ledger_index="validated")["account_data"]
    return int(data["OwnerCount"]), int(data["Balance"])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--aquecimento", type=int, default=4)
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--saida", required=True)
    ap.add_argument("--rodada", default="r1")
    args = ap.parse_args(argv)
    if args.aquecimento % 4:
        ap.error("--aquecimento deve ser múltiplo de 4 (ordem ABBA)")
    if urlparse(JSON_RPC_URL).hostname not in LOCAL_HOSTS:
        raise SystemExit(f"RPC {JSON_RPC_URL} não é local")
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)

    info = rpc("server_info")["info"]
    state = rpc("server_state")["state"]["validated_ledger"]
    network = network_from_server_info(info)
    total = args.aquecimento + args.n
    contas = [A.nova_conta(f"did{i}") for i in range(2 * total)]
    for k in range(0, len(contas), 17):
        A.financiar(contas[k:k + 17], [])

    ipfs = TrackingStore(IpfsStore(args.api))
    kubo = ipfs.store.version()
    ledger = RpcLedger(rpc, L.send)
    linhas, hashes = [], []
    with tempfile.TemporaryDirectory() as tmp:
        lojas = {"ipfs": ipfs, "cas": ContentStore(Path(tmp) / "cas")}
        registros = {nome: XrplDIDRegistry(ledger, loja, network) for nome, loja in lojas.items()}
        metodologia = {nome: publish_methodology(loja, METHODOLOGY)
                       for nome, loja in lojas.items()}
        fila = iter(contas)
        try:
            for i in range(total):
                ordem = ["ipfs", "cas"] if i % 4 in (0, 3) else ["cas", "ipfs"]  # ABBA
                for pos, nome in enumerate(ordem):
                    reg = registros[nome]
                    conta = next(fila)
                    ident = Identity.from_seed(conta.seed, network)
                    doc = ident.did_document(metodologia[nome])
                    oc0, bal0 = conta_info(conta.address)
                    pub = reg.publish(doc, conta.wallet)
                    t_pub = dict(reg.last_timings)
                    oc1, bal1 = conta_info(conta.address)
                    resolvido = reg.resolve(ident.did)
                    t_res = dict(reg.last_timings)
                    if resolvido != doc:
                        raise SystemExit(f"{nome}: resolve devolveu outro documento ({ident.did})")
                    t0 = time.perf_counter()
                    dele = reg.deactivate(conta.wallet)
                    t_del = (time.perf_counter() - t0) * 1000
                    oc2, bal2 = conta_info(conta.address)
                    hashes.append({"iteracao": i, "loja": nome, "conta": conta.address,
                                   "DIDSet": [pub["hash"], pub["ledger_index"]],
                                   "DIDDelete": [dele["hash"], dele["ledger_index"]]})
                    linhas.append({
                        "iteracao": i, "aquecimento": i < args.aquecimento, "loja": nome,
                        "posicao": pos, "uri": pub["uri"], "uri_bytes": pub["uri_bytes"],
                        "documento_bytes": pub["document_bytes"],
                        "didset_fee_drops": pub["fee_drops"],
                        "didset_blob_bytes": pub["blob_bytes"],
                        "didset_ledger": pub["ledger_index"],
                        "diddelete_fee_drops": dele["fee_drops"],
                        "diddelete_blob_bytes": dele["blob_bytes"],
                        "owner_count_antes": oc0, "owner_count_com_did": oc1,
                        "owner_count_depois": oc2,
                        "delta_saldo_didset_drops": bal1 - bal0,
                        "delta_saldo_diddelete_drops": bal2 - bal1,
                        "publish_total_ms": t_pub["total_ms"],
                        "publish_store_put_ms": t_pub["store_put_ms"],
                        "publish_didset_validado_ms": t_pub["didset_validado_ms"],
                        "resolve_total_ms": t_res["total_ms"],
                        "resolve_ledger_entry_ms": t_res["ledger_entry_ms"],
                        "resolve_store_get_ms": t_res["store_get_ms"],
                        "deactivate_ms": t_del,
                    })
        finally:
            # se uma iteração falhou entre publish e deactivate, o DID ficaria no ledger
            pendentes = []
            for conta in contas:
                try:
                    if ledger.did_entry(conta.address) is not None:
                        registros["cas"].deactivate(conta.wallet)
                except Exception as exc:  # noqa: BLE001
                    pendentes.append(f"{conta.address}: {exc!r}")
            ipfs.cleanup()  # desfaz só os pins novos; ``repo gc`` não é rodado de propósito
            if pendentes:
                print("AVISO: DIDs não apagados:", pendentes)
    pins_restantes = sorted(ipfs.store._last_json(
        ipfs.store._post("pin/ls", {"type": "recursive"}), "pin/ls")["Keys"])

    amostra = [x for x in linhas if not x["aquecimento"]]
    resumo, diferenca = {}, {}
    for nome in ("ipfs", "cas"):
        xs = [x for x in amostra if x["loja"] == nome]
        resumo[nome] = {campo: estat([x[campo] for x in xs]) for campo in TEMPOS}
        for campo in ("uri_bytes", "documento_bytes", "didset_fee_drops", "didset_blob_bytes",
                      "diddelete_fee_drops", "diddelete_blob_bytes",
                      "delta_saldo_didset_drops", "delta_saldo_diddelete_drops"):
            resumo[nome][campo] = sorted({x[campo] for x in xs})
        resumo[nome]["owner_count_antes_com_depois"] = sorted(
            {(x["owner_count_antes"], x["owner_count_com_did"], x["owner_count_depois"])
             for x in xs})
    for campo in TEMPOS:
        a = [x[campo] for x in amostra if x["loja"] == "ipfs"]
        b = [x[campo] for x in amostra if x["loja"] == "cas"]
        diferenca[campo] = {"ipfs_menos_cas_mediana": estat(a)["mediana"] - estat(b)["mediana"],
                            "ic95": ic_diferenca(a, b)}
    dados = {
        "quando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rodada": args.rodada, "rpc": JSON_RPC_URL, "network_did": network,
        "build_version": info.get("build_version"), "kubo": kubo, "api_ipfs": args.api,
        "reserve_base_drops": int(state["reserve_base"]),
        "reserve_inc_drops": int(state["reserve_inc"]), "base_fee_drops": int(state["base_fee"]),
        "n": args.n, "aquecimento": args.aquecimento, "ordem": "ABBA ipfs/cas",
        "plataforma": platform.platform(), "python": platform.python_version(),
        "resumo": resumo, "diferenca_ipfs_menos_cas": diferenca,
        "pins_restantes": pins_restantes, "transacoes": hashes,
    }
    base = saida / f"medir-did-{args.rodada}"
    with open(f"{base}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0]))
        w.writeheader()
        w.writerows(linhas)
    Path(f"{base}.json").write_text(json.dumps(arred(dados, 3), indent=2, ensure_ascii=False,
                                               default=list), encoding="utf-8")
    for nome in ("ipfs", "cas"):
        r = resumo[nome]
        print(nome, " ".join(f"{c}={r[c]['mediana']:.1f}/{r[c]['p95']:.1f}" for c in TEMPOS))
    print("custos ipfs:", {k: resumo["ipfs"][k] for k in
                           ("uri_bytes", "documento_bytes", "didset_fee_drops",
                            "didset_blob_bytes", "owner_count_antes_com_depois")})
    print("->", f"{base}.json")


if __name__ == "__main__":
    main()
