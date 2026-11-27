"""Executor da bateria: python -m tests.cenarios.run [--only ID ...] [--out arquivo.json]."""

import argparse
import json
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from tests.cenarios import cenarios as C
from tests.cenarios import ledger as L
from tests.utils.common import JSON_RPC_URL, PROJECT_DIR, rpc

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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="+", metavar="ID", help="cenários a executar")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--offchain-dir", type=Path, default=None,
                        help="pasta do registro DID e do armazenamento simulados")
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

    info = rpc("server_info")["info"]
    meta = {
        "inicio_utc": datetime.now(timezone.utc).isoformat(),
        "rpc": JSON_RPC_URL, "build_version": info.get("build_version"),
        "complete_ledgers_inicio": info.get("complete_ledgers"),
        "ledger_validado_inicio": L.validated_ledger(),
        "repo_head": _git_head(), "python": platform.python_version(),
        "xrpl_py": version("xrpl-py"), "cenarios": ids,
        "offchain_dir": str(offchain_dir),
        "unittest_offchain": ctx.get("unittest_offchain"),
        "nota": "seeds e chaves privadas não são gravadas; contas novas por cenário",
    }
    registros = []
    t0 = time.time()
    for cid in ids:
        reg = C.executar(cid, ctx)
        registros.append(reg)
        print(resumo_linha(reg), flush=True)
    meta["fim_utc"] = datetime.now(timezone.utc).isoformat()
    meta["duracao_s"] = round(time.time() - t0, 1)
    meta["ledger_validado_fim"] = L.validated_ledger()
    meta["totais"] = {s: sum(1 for r in registros if r["status"] == s)
                      for s in ("conforme", "parcial", "divergente", "erro")}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"meta": meta, "registros": registros}, indent=2,
                                   ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(meta["totais"]), "->", args.out)
    return 0 if not meta["totais"]["divergente"] and not meta["totais"]["erro"] else 1


if __name__ == "__main__":
    sys.exit(main())
