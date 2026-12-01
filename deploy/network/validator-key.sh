#!/usr/bin/env bash
# Gera a chave de um validador NESTA máquina e imprime só a chave pública.
#   ./validator-key.sh val-3
# O seed vai para nodes-pistis/<nó>/validation_seed (600) e nunca sai da máquina.
set -euo pipefail
cd "$(dirname "$0")"

NODE="${1:?uso: ./validator-key.sh <nó de hosts-pistis.txt>}"
grep -qE "^$NODE[[:space:]]" hosts-pistis.txt || { echo "$NODE não está em hosts-pistis.txt" >&2; exit 1; }
IMAGE="${XRPLD_IMAGE:-$(sed -n 's/.*XRPLD_IMAGE:-\([^}]*\)}.*/\1/p' compose.validator.yaml | head -1)}"
DIR="nodes-pistis/$NODE"
if [ -e "$DIR/validation_seed" ]; then
  echo "$DIR/validation_seed já existe. Apague-o para gerar outra chave." >&2
  exit 1
fi

KEYGEN="pistis-keygen-$NODE"
docker rm -f "$KEYGEN" >/dev/null 2>&1 || true
docker run -d --name "$KEYGEN" "$IMAGE" >/dev/null   # standalone, cfg embutido
trap 'docker rm -f "$KEYGEN" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 60); do
  docker exec "$KEYGEN" /usr/local/bin/xrpld server_info >/dev/null 2>&1 && break
  sleep 2
done

umask 077
mkdir -p "$DIR"
docker exec "$KEYGEN" /usr/local/bin/xrpld validation_create 2>/dev/null | python3 -I -c '
import json, sys, pathlib
raw = json.load(sys.stdin); result = raw.get("result", raw)
pathlib.Path(sys.argv[1]).write_text(result["validation_seed"] + "\n")
print(result["validation_public_key"])' "$DIR/validation_seed"
chmod 700 "$DIR"; chmod 600 "$DIR/validation_seed"
