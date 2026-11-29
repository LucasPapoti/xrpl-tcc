"""Executor da bateria: python -m tests.cenarios.run [--only ID ...] [--out arquivo.json].

Camada off-chain (N05): ``PISTIS_STORE=ipfs`` grava VCs cifradas, documentos DID e
metodologias no kubo (``IPFS_API``); ``PISTIS_STORE=cas`` (padrão, modo compatível) usa
o armazenamento local endereçado por conteúdo em ``<offchain-dir>/cas``. Nos dois modos
os DIDs ficam no ledger (XLS-40). Ao fim, os DIDs criados são apagados (``DIDDelete``)
e os pins novos desfeitos, salvo com ``--manter-offchain``.

Perfis de rede (N09): ``PISTIS_NETWORK=local|privada|testnet|devnet`` (padrão ``local``). Ao
conectar, o perfil é conferido com o nó (``networks.detect``: ``network_id``, ``feature``).
Sem ``LendingProtocol`` (testnet), os cenários de *lending* saem ``nao_aplicavel`` em vez de
falhar; sem ``DID`` (XLS-40), a bateria não roda (a camada off-chain depende dele). Nas redes
públicas, nada é submetido sem ``PISTIS_PUBLIC_SUBMIT=1`` (N10/N11).
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from src.pistis.offchain import RpcLedger, XrplDIDRegistry, make_store
from src.pistis.infrastructure.config import networks
from src.pistis.offchain.did import network_for_profile
from tests.cenarios import cenarios as C
from tests.cenarios import ledger as L
from tests.offchain.apoio import TrackingStore, pins
from tests.utils.common import JSON_RPC_URL, PROFILE, PROJECT_DIR, rpc

DEFAULT_OUT = PROJECT_DIR / "tests" / "cenarios" / "output" / "T03-cenarios.json"


def _git_head():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_DIR, capture_output=True,
                              text=True).stdout.strip()
    except OSError:
        return None


def resumo_linha(reg):
    tx = reg.get("transacao_examinada") or {}
    ctrl = reg.get("controle") or {}
    return (f"{reg['id']:7} {str(reg['status']):10} esperado={reg['esperado']!s:28.28} "
            f"obtido={reg['obtido']!s:40.40} hash={str(tx.get('hash'))[:10]} "
            f"ledger={tx.get('ledger_index')} controle={ctrl.get('obtido')}")


def preparar_offchain(ctx, offchain_dir, info):
    """Armazenamento (PISTIS_STORE) e registros DID: um que publica e um só de leitura."""
    kind = (os.getenv("PISTIS_STORE") or "cas").strip().lower()
    root = offchain_dir / "cas"
    store = TrackingStore(make_store(root=root))
    network = network_for_profile(info)  # N09: do perfil, conferido com o server_info
    registry = XrplDIDRegistry(RpcLedger(rpc, L.send), store, network)
    registry.check_network()
    leitura = make_store(root=root)  # outra instância: lê só o que está no armazenamento
    ctx.update(modo_offchain=kind, network=network, store=store, registry=registry,
               store_leitura=leitura,
               registry_leitura=XrplDIDRegistry(RpcLedger(rpc, C._sem_envio), leitura, network),
               contas_did=[])
    api = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
    info_off = {"PISTIS_STORE": kind, "armazenamento": type(store.store).__name__,
                "rede_did": network, "pins_antes": pins(api) if kind == "ipfs" else None}
    if kind == "ipfs":
        info_off["kubo"] = store.store.version().get("Version")
        info_off["kubo_online"] = store.store.online()
    return info_off


def limpar_offchain(ctx, info_off):
    """DIDDelete dos DIDs criados e desfaz os pins novos (padrão das N03/N04)."""
    apagados, erros = [], []
    for conta in ctx.get("contas_did", []):
        try:
            if ctx["registry"].ledger.did_entry(conta.address) is not None:
                out = ctx["registry"].deactivate(conta.wallet)
                apagados.append({"address": conta.address, "hash": out["hash"],
                                 "ledger_index": out["ledger_index"]})
        except Exception as exc:  # noqa: BLE001
            erros.append(f"{conta.address}: {exc!r}")
    try:
        desfeitos = ctx["store"].cleanup() if ctx.get("store") else []
    except Exception as exc:  # noqa: BLE001
        desfeitos = []
        erros.append(f"pins: {exc!r}")
    restantes = [c.address for c in ctx.get("contas_did", [])
                 if ctx["registry"].ledger.did_entry(c.address) is not None]
    api = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
    info_off.update(dids_apagados=apagados, dids_restantes=restantes,
                    pins_desfeitos=len(desfeitos), erros_limpeza=erros,
                    pins_depois=pins(api) if info_off["PISTIS_STORE"] == "ipfs" else None)
    info_off["pins_iguais_antes_e_depois"] = (
        info_off["pins_antes"] == info_off["pins_depois"]
        if info_off["PISTIS_STORE"] == "ipfs" else "n/a (modo cas: sem pins; arquivos do CAS "
                                                    "ficam em <out>/offchain-*/cas)")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="+", metavar="ID", help="cenários a executar")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--offchain-dir", type=Path, default=None,
                        help="pasta do armazenamento local (PISTIS_STORE=cas)")
    parser.add_argument("--manter-offchain", action="store_true",
                        help="não apaga os DIDs nem desfaz os pins criados pela bateria")
    parser.add_argument("--conferir-em", type=int, nargs="+", metavar="N", default=None,
                        help="perfil privada (N12): depois de cada cenário, confere as transações "
                             "nos validadores N (ex.: 1 3 5): resultado, meta, ledger_hash e Loan")
    args = parser.parse_args(argv)

    ids = list(C.CENARIOS) if not args.only else []
    for cid in args.only or []:
        if cid not in C.CENARIOS:
            parser.error(f"cenário desconhecido: {cid}")
        for dep in C.DEPENDENCIAS.get(cid, []):
            if dep not in ids:
                ids.append(dep)
        if cid not in ids:
            ids.append(cid)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    offchain_dir = args.offchain_dir or (args.out.parent / f"offchain-{stamp}")
    ctx = {"offchain_dir": offchain_dir}
    if any(cid in ids for cid in ("P02", "P03")):
        ctx["unittest_offchain"] = C.rodar_unittest_offchain()

    if args.conferir_em and PROFILE.name != "privada":
        parser.error("--conferir-em só no perfil privada")
    networks.ensure_submit_allowed(PROFILE, rpc)  # falha logo (rede pública/nó errado)
    info = rpc("server_info")["info"]
    rede = networks.detect(rpc, PROFILE, refresh=True)
    divergente = networks.prefix_mismatch(rede, PROFILE)
    if divergente:  # revisão N09, ponto 6: não assinar com um prefixo e registrar outro
        raise SystemExit(divergente)
    if not rede.did:
        raise SystemExit(f"perfil {PROFILE.name}: amendment DID (XLS-40) inativo no nó; a "
                         "bateria publica DIDs on-chain e não roda sem ele")
    ctx["lending"] = rede.lending
    ctx["pistis_lending"] = rede.pistis_lending
    info_off = preparar_offchain(ctx, offchain_dir, info)
    meta = {
        "inicio_utc": datetime.now(timezone.utc).isoformat(),
        "rpc": JSON_RPC_URL, "build_version": info.get("build_version"),
        "perfil": PROFILE.name, "rede": rede.public(),
        "espera": None,
        "complete_ledgers_inicio": info.get("complete_ledgers"),
        "ledger_validado_inicio": L.validated_ledger(),
        "repo_head": _git_head(), "python": platform.python_version(),
        "xrpl_py": version("xrpl-py"), "cenarios": ids,
        "offchain_dir": str(offchain_dir), "offchain": info_off,
        "unittest_offchain": ctx.get("unittest_offchain"),
        "nota": "seeds e chaves privadas não são gravadas; contas novas por cenário",
    }
    registros = []
    t0 = time.time()
    try:
        for cid in ids:
            reg = C.executar(cid, ctx)
            if args.conferir_em:  # N12: antes de o online_delete apagar o histórico
                from tests.redes import privada
                try:
                    reg["conferencia_nos"] = privada.conferir_registro(reg, tuple(args.conferir_em))
                    print("        " + privada.resumo_conferencia(reg["conferencia_nos"]), flush=True)
                except Exception as exc:  # noqa: BLE001 - registra e segue
                    reg["conferencia_nos"] = {"erro": f"{type(exc).__name__}: {exc}"}
            registros.append(reg)
            print(resumo_linha(reg), flush=True)
    finally:
        if not args.manter_offchain:
            limpar_offchain(ctx, info_off)
    meta["espera"] = dict(L.LAST_WAIT)
    meta["fim_utc"] = datetime.now(timezone.utc).isoformat()
    meta["duracao_s"] = round(time.time() - t0, 1)
    meta["ledger_validado_fim"] = L.validated_ledger()
    meta["totais"] = {s: sum(1 for r in registros if r["status"] == s)
                      for s in ("conforme", "parcial", "divergente", "erro", "nao_aplicavel")}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"meta": meta, "registros": registros}, indent=2,
                                   ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(meta["totais"]), "->", args.out)
    return 0 if not meta["totais"]["divergente"] and not meta["totais"]["erro"] else 1


if __name__ == "__main__":
    sys.exit(main())
