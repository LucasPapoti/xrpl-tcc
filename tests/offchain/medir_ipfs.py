"""Tempos de put/get de uma VC cifrada: IpfsStore (kubo) × ContentStore (CAS local).

Rodar: python -m tests.offchain.medir_ipfs --n 30 --saida <pasta> [--rodada r1]

Cada iteração cifra a VC de novo (ciphertext e CID novos, como numa emissão real)
e, para cada loja, em ordem ABBA entre IPFS e CAS, mede:

- ``put``: add com pin (IPFS) ou gravação do ``.bin`` (CAS);
- ``get_imediato``: 1ª leitura logo depois do put;
- ``get_repetido``: 2ª leitura imediata do mesmo objeto (cache quente);
- ``get_adiado``: 1ª leitura de um objeto gravado na iteração anterior, depois de
  um intervalo (``--intervalo``, padrão 0,5 s).

Separar as leituras evita comparar lojas em estados de cache diferentes: no
Windows a 1ª abertura de um arquivo recém-gravado custa milissegundos (filtros
de arquivo, como o antivírus), e o kubo serve do seu cache logo depois do add.
As primeiras ``--aquecimento`` iterações (múltiplo de 4, padrão 4) são
descartadas. No fim todos os pins criados são removidos (os blocos ficam até um
``repo gc``). Grava CSV e JSON com os CIDs.
"""

import argparse
import csv
import json
import platform
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from src.pistis.offchain import ContentStore, Identity, IpfsStore, encrypt_for_holder
from src.pistis.offchain.ipfs import ADD_PARAMS, DEFAULT_API
from tests.cenarios.desempenho import arred, estat, ic_diferenca
from tests.offchain.test_ipfs import make_vc_ciphertext

OPERACOES = ("put", "get_imediato", "get_repetido", "get_adiado")


def medir(fn, *args):
    t0 = time.perf_counter()
    out = fn(*args)
    return (time.perf_counter() - t0) * 1000.0, out


def config_kubo(ipfs):
    cfg = ipfs._last_json(ipfs._post("config/show"), "config/show")
    mounts = (cfg.get("Datastore", {}).get("Spec", {}) or {}).get("mounts", [])
    return {"Import": cfg.get("Import"),
            "Datastore.HashOnRead": cfg.get("Datastore", {}).get("HashOnRead"),
            "flatfs.sync": [m.get("sync") for m in mounts if m.get("type") == "flatfs"]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--aquecimento", type=int, default=4)
    ap.add_argument("--intervalo", type=float, default=0.5)
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--saida", required=True)
    ap.add_argument("--rodada", default="r1")
    args = ap.parse_args(argv)
    if args.aquecimento % 4:
        ap.error("--aquecimento deve ser múltiplo de 4 (ordem ABBA)")
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)

    ipfs = IpfsStore(args.api)
    versao = ipfs.version()
    modo = "online" if ipfs.online() else "offline"
    pins_antes = len(ipfs._last_json(ipfs._post("pin/ls", {"type": "recursive"}), "pin/ls")["Keys"])
    issuer, holder = Identity.generate(), Identity.generate()
    vc, _ = make_vc_ciphertext(issuer, holder)
    linhas, fixados = [], []
    with tempfile.TemporaryDirectory() as tmp:
        cas = ContentStore(Path(tmp) / "cas")
        lojas = {"ipfs": ipfs, "cas": cas}
        pendente = {"ipfs": None, "cas": None}
        try:
            for i in range(args.aquecimento + args.n):
                ordem = ["ipfs", "cas"] if i % 4 in (0, 3) else ["cas", "ipfs"]  # ABBA
                for pos, nome in enumerate(ordem):
                    loja = lojas[nome]
                    t_adiado = None
                    if pendente[nome]:
                        uri_y, dados_y = pendente[nome]
                        t_adiado, lido = medir(loja.get, uri_y)
                        if lido != dados_y:
                            raise SystemExit(f"{nome}: get adiado devolveu bytes diferentes ({uri_y})")
                    dados = encrypt_for_holder(vc, holder.signing_key.verify_key)
                    t_put, uri = medir(loja.put, dados)
                    if nome == "ipfs":
                        fixados.append(uri)
                    t_get1, lido1 = medir(loja.get, uri)
                    t_get2, lido2 = medir(loja.get, uri)
                    if lido1 != dados or lido2 != dados:
                        raise SystemExit(f"{nome}: get devolveu bytes diferentes ({uri})")
                    dados_y = encrypt_for_holder(vc, holder.signing_key.verify_key)
                    uri_y = loja.put(dados_y)  # lido só na próxima iteração
                    if nome == "ipfs":
                        fixados.append(uri_y)
                    pendente[nome] = (uri_y, dados_y)
                    linhas.append({"iteracao": i, "aquecimento": i < args.aquecimento,
                                   "loja": nome, "posicao": pos, "bytes": len(dados), "uri": uri,
                                   "uri_bytes": len(uri.encode()), "put_ms": t_put,
                                   "get_imediato_ms": t_get1, "get_repetido_ms": t_get2,
                                   "get_adiado_ms": t_adiado})
                time.sleep(args.intervalo)
        finally:
            for uri in fixados:
                ipfs.unpin(uri)
    pins_depois = len(ipfs._last_json(ipfs._post("pin/ls", {"type": "recursive"}), "pin/ls")["Keys"])

    amostra = [x for x in linhas if not x["aquecimento"]]
    resumo, diferenca = {}, {}
    for nome in ("ipfs", "cas"):
        xs = [x for x in amostra if x["loja"] == nome]
        resumo[nome] = {op: estat([x[f"{op}_ms"] for x in xs if x[f"{op}_ms"] is not None])
                        for op in OPERACOES}
        resumo[nome]["bytes"] = sorted({x["bytes"] for x in xs})
        resumo[nome]["uri_bytes"] = sorted({x["uri_bytes"] for x in xs})
    for op in OPERACOES:
        a = [x[f"{op}_ms"] for x in amostra if x["loja"] == "ipfs" and x[f"{op}_ms"] is not None]
        b = [x[f"{op}_ms"] for x in amostra if x["loja"] == "cas" and x[f"{op}_ms"] is not None]
        diferenca[op] = {"ipfs_menos_cas_mediana": estat(a)["mediana"] - estat(b)["mediana"],
                         "ic95": ic_diferenca(a, b)}
    dados = {"quando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "rodada": args.rodada, "kubo": versao, "config_kubo": config_kubo(ipfs),
             "api": args.api, "modo": modo, "add_params": ADD_PARAMS,
             "n": args.n, "aquecimento": args.aquecimento, "intervalo_s": args.intervalo,
             "ordem": "ABBA ipfs/cas", "cas_root": "TemporaryDirectory (%TEMP%)",
             "pins": {"antes": pins_antes, "criados_e_removidos": len(fixados),
                      "depois": pins_depois},
             "maquina": {"sistema": platform.platform(), "python": platform.python_version(),
                         "processador": platform.processor()},
             "resumo": arred(resumo, 3), "diferenca_ipfs_cas": arred(diferenca, 3),
             "exemplos_uri": [x["uri"] for x in amostra if x["loja"] == "ipfs"][:3]}
    with (saida / f"medicoes-{args.rodada}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0]))
        w.writeheader()
        w.writerows(linhas)
    (saida / f"medicoes-{args.rodada}.json").write_text(
        json.dumps(dados, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"resumo": dados["resumo"], "diferenca": dados["diferenca_ipfs_cas"],
                      "pins": dados["pins"], "modo": modo}, indent=1))


if __name__ == "__main__":
    main()
