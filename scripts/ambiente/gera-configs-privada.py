"""N07: gera v1..v5.cfg e validators.txt da rede privada a partir de nos/privada/chaves.json.

Uso: python -I gera-configs-privada.py [pasta_saida [chaves.json]]   (padrao: nos/privada e nos/privada/chaves.json)
chaves.json: [{"validator": "v1", "validation_seed": "...", "validation_public_key": "n9..."}, ...]
As seeds só vão para chaves.json e para os .cfg (nunca para evidência).
Porta peer de cada validador num endereço de loopback próprio (127.0.0.<i>): com todos em 127.0.0.1 o
PeerFinder trata os [ips_fixed] pelo endereço IP e cada nó só abria uma conexão (topologia em estrela por v1).
"""
import json
import os
from pathlib import Path

DIR = Path(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes")) / "nos" / "privada"
BASE = "/srv/pistis-priv"
ETC = f"{BASE}/etc"
NETWORK_ID = 77
FEATURES = ["MPTokensV1", "Credentials", "DID", "PermissionedDomains", "SingleAssetVault",
            "LendingProtocol", "PistisLending"]
DOCKER_CFG = Path(__file__).resolve().parents[2] / "docker" / "xrpld.cfg"  # docker/xrpld.cfg deste repo
# Revisor N07: veto explícito (idêntico nos 5) para nenhum amendment ser ativado por votação numa rede que fique
# semanas no ar. fixCleanup3_4_0 muda o prefixo da assinatura de contraparte do LoanSet (53545800 -> 43505400).
# Formato do rippled: "<ID hex do amendment> <nome>". ID conferido no RPC feature do v1 em 29/11/2026.
# Só vale para nós com wallet.db novo (votos gravados pelo RPC feature no wallet.db têm precedência).
VETO_AMENDMENTS = [
    ("98433DD001A5737F773D74F8CA2A25A065089C73B2E611C760BAF369E4FECA76", "fixCleanup3_4_0"),
]

TEMPLATE = """# Rede privada Pistis (N07) - validador {v}. Gerado por redes/scripts/gera-configs-privada.py.
# Base: xrpl-tcc/docker/xrpld.cfg (mesmas portas RPC/admin em formato, mesmos [features] + DID).
[server]
port_rpc_admin_local
port_rpc_public
port_peer

[port_rpc_admin_local]
port = {admin}
ip = 127.0.0.1
admin = 127.0.0.1
protocol = http

[port_rpc_public]
port = {rpc}
ip = 127.0.0.1
protocol = http

[port_peer]
port = {peer}
ip = 127.0.0.{i}
protocol = peer

[node_db]
type = NuDB
path = {base}/{v}/nudb
online_delete = 512
advisory_delete = 0
earliest_seq = 1

[database_path]
{base}/{v}/db

[debug_logfile]
{base}/{v}/log/debug.log

[ledger_history]
256

[node_size]
tiny

[network_id]
{network_id}

[peer_private]
1

[ips_fixed]
{ips_fixed}

[validators_file]
{etc}/validators.txt

[validation_seed]
{seed}

[voting]
reference_fee = 10
account_reserve = 1000000
owner_reserve = 200000

[rpc_startup]
{{ "command": "log_level", "severity": "warning" }}

[features]
{features}

[veto_amendments]
{veto}
"""


def features_docker():
    """Bloco [features] do xrpl-tcc/docker/xrpld.cfg (só leitura), para avisar se divergir de FEATURES."""
    if not DOCKER_CFG.exists():
        return None
    out, on = [], False
    for line in DOCKER_CFG.read_text(encoding="utf-8").splitlines():
        t = line.strip()
        if t.startswith("["):
            on = t == "[features]"
            continue
        if on and t and not t.startswith("#"):
            out.append(t)
    return out


def main(out_dir: Path = DIR, chaves: Path = DIR / "chaves.json"):
    fd = features_docker()
    if fd is not None and fd != FEATURES:
        print(f"AVISO: [features] do docker/xrpld.cfg difere de FEATURES: {fd}")
    keys = json.loads(chaves.read_text(encoding="utf-8"))
    assert len(keys) == 5
    for i, k in enumerate(keys, start=1):
        v = f"v{i}"
        assert k["validator"] == v
        others = "\n".join(f"127.0.0.{j} {52000 + j}" for j in range(1, 6) if j != i)
        cfg = TEMPLATE.format(v=v, i=i, admin=5310 + i, rpc=5300 + i, peer=52000 + i, base=BASE, etc=ETC,
                              network_id=NETWORK_ID, ips_fixed=others, seed=k["validation_seed"],
                              features="\n".join(FEATURES),
                              veto="\n".join(f"{h} {n}" for h, n in VETO_AMENDMENTS))
        (out_dir / f"{v}.cfg").write_text(cfg, encoding="utf-8", newline="\n")
    vals = "# Rede privada Pistis (N07): as 5 chaves publicas de validacao.\n[validators]\n" + \
        "\n".join(k["validation_public_key"] for k in keys) + "\n"
    (out_dir / "validators.txt").write_text(vals, encoding="utf-8", newline="\n")
    print(f"ok: v1..v5.cfg e validators.txt em {out_dir}")


if __name__ == "__main__":
    import sys
    # Opcional: pasta de saída (para testar sem sobrescrever os .cfg da rede em execução).
    a = sys.argv[1:]
    main(Path(a[0]) if a else DIR, Path(a[1]) if len(a) > 1 else DIR / "chaves.json")
