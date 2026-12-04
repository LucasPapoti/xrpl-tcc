#!/usr/bin/env bash
# Gera as chaves da linha de base (3 validadores na mesma máquina, sem PistisLending) e escreve
# nodes-baseline/<nó>/{xrpld.cfg,validators.txt}.
#   ./gen-keys.sh baseline
# A rede da PoC tem um validador por máquina: ver validator-key.sh e render-config.sh.
# O seed vai direto para o arquivo (permissão 600) e nunca é impresso.
set -euo pipefail
cd "$(dirname "$0")"

PROFILE="${1:?uso: ./gen-keys.sh baseline}"
IMAGE="${XRPLD_IMAGE:-ghcr.io/brunolima2696/xrpld@sha256:289c42c4a56c99e77e9d2c1af282a560d9dcbc01a0b51676c6d98641c24b5622}"
case "$PROFILE" in
  baseline) NETWORK_ID=778; VALIDATORS=(val-1 val-2 val-3); OBSERVERS=() ;;
  *) echo "perfil desconhecido: $PROFILE" >&2; exit 1 ;;
esac
OUT="nodes-$PROFILE"
KEYGEN="pistis-keygen-$PROFILE"

if [ -e "$OUT" ]; then
  echo "$OUT/ já existe. Apague-o para gerar chaves novas." >&2
  exit 1
fi

docker rm -f "$KEYGEN" >/dev/null 2>&1 || true
docker run -d --name "$KEYGEN" "$IMAGE" >/dev/null   # standalone, cfg embutido
trap 'docker rm -f "$KEYGEN" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 30); do
  docker exec "$KEYGEN" /usr/local/bin/xrpld server_info >/dev/null 2>&1 && break
  sleep 2
done

umask 077
mkdir -p "$OUT"
for n in "${VALIDATORS[@]}"; do
  mkdir -p "$OUT/$n"
  docker exec "$KEYGEN" /usr/local/bin/xrpld validation_create 2>/dev/null > "$OUT/$n/.keys.json"
done
for n in "${OBSERVERS[@]}"; do mkdir -p "$OUT/$n"; done

python3 -I - "$PROFILE" "$OUT" "$NETWORK_ID" "${#VALIDATORS[@]}" "${VALIDATORS[@]}" "${OBSERVERS[@]}" <<'PY'
import json, pathlib, sys
profile, out, network_id, count = sys.argv[1], pathlib.Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
validators, observers = sys.argv[5:5 + count], sys.argv[5 + count:]
amendments = {
    "MPTokensV1": "950AE2EA4654E47F04AA8739C0B214E242097E802FD372D24047A89AB1F5EC38",
    "Credentials": "1CB67D082CF7D9102412D34258CEDB400E659352D3B207348889297A6D90F5EF",
    "PermissionedDomains": "A730EB18A9D4BB52502C898589558B4CCEB4BE10044500EE5581137A2E80E849",
    "SingleAssetVault": "81BD2619B6B3C8625AC5D0BC01DE17F06C3F0AB95C7C87C93715B87A4FD240D8",
    "LendingProtocol": "565B90CA1AB2B9D42208ED10884188C64F9E19083DECB9634AAF06EB03299509",
    "DID": "DB432C3A09D9D5DFC7859F39AE5FF767ABC59AED0A9FB441E83B814D8946C109",
    "PistisLending": "9A2A9E9A873B720E10EDD64A2677B5AE1C40CA7A72756A05DDC71463FD5C249C",
}
veto = ""
if profile == "baseline":
    # O fork vota DefaultYes no PistisLending: sem o veto, o gênese (--start) já nasce com ele ligado.
    veto = f"\n[veto_amendments]\n{amendments.pop('PistisLending')} PistisLending\n"
template = pathlib.Path("node.cfg.template").read_text()
keys = {}
for n in validators:
    raw = json.loads((out / n / ".keys.json").read_text())
    result = raw.get("result", raw)
    keys[n] = (result["validation_public_key"], result["validation_seed"])
    (out / n / ".keys.json").unlink()
validators_txt = "[validators]\n" + "".join(f"{keys[n][0]}\n" for n in validators)
nodes = validators + observers
for n in nodes:
    peers = "\n".join(f"{p} 51235" for p in nodes if p != n)
    validation = f"[validation_seed]\n{keys[n][1]}\n" if n in keys else "# observador: não valida\n"
    cfg = (template.replace("__PEERS__", peers).replace("__VALIDATION__", validation)
           .replace("__NETWORK_ID__", network_id)
           .replace("__AMENDMENTS__", "\n".join(f"{h} {name}" for name, h in amendments.items()))) + veto
    (out / n / "xrpld.cfg").write_text(cfg)
    (out / n / "validators.txt").write_text(validators_txt)
    print(f"{profile}/{n}: {keys[n][0] if n in keys else 'observador'}")   # só a chave pública
PY

chmod 700 "$OUT" "$OUT"/*
chmod 600 "$OUT"/*/*
