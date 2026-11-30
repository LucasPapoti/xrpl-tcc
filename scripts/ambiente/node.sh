#!/bin/bash
# Equivalente ao docker/compose.yaml do xrpl-tcc, para a distro WSL1 pistis-xrpld.
# Uso (dentro da distro, como root): node.sh start | stop | status | reset
# Do Windows (Git Bash, raiz do xrpl-tcc):
#   MSYS_NO_PATHCONV=1 wsl.exe -d pistis-xrpld -u root -e /bin/bash "/mnt/c/<caminho do repo>/scripts/ambiente/node.sh" start
set -u
CFG=/etc/xrpld/pistis.cfg
SRC=${PISTIS_NODE_CFG:-$(cd "$(dirname "$0")/../.." && pwd)/docker/xrpld.cfg}  # docker/xrpld.cfg deste repo
LOG=/var/log/xrpld
case "${1:-start}" in
  start)
    if pgrep -x xrpld >/dev/null; then echo "xrpld já em execução; use stop antes" >&2; exit 1; fi
    mkdir -p /var/lib/xrpld /var/log/xrpld
    # Única diferença em relação ao cfg do repo: no WSL1 não há isolamento de rede do container,
    # então a porta pública é restrita a 127.0.0.1 (no compose, o mapeamento já é 127.0.0.1:5005).
    tr -d '\r' < "$SRC" | sed 's/^ip = 0\.0\.0\.0$/ip = 127.0.0.1/' > "$CFG"
    nohup /usr/local/bin/xrpld --standalone ${XRPLD_EXTRA:-} --conf="$CFG" > "$LOG/stdout.log" 2>&1 &
    echo $! > /var/run/xrpld.pid
    for i in $(seq 1 60); do
      /usr/local/bin/xrpld server_info --conf="$CFG" 2>/dev/null | grep -q '"server_state" : "full"' && break
      sleep 1
    done
    nohup bash -c "while true; do /usr/local/bin/xrpld ledger_accept --conf=$CFG >/dev/null 2>&1 || true; sleep 1; done" > /dev/null 2>&1 &
    echo $! > /var/run/closer.pid
    /usr/local/bin/xrpld server_info --conf="$CFG" | grep -E 'server_state|build_version|complete_ledgers'
    ;;
  run)
    # Primeiro plano: mantém a distro viva enquanto o processo do Windows existir.
    "$0" start
    exec tail -f /var/log/xrpld/stdout.log
    ;;
  stop)
    kill "$(cat /var/run/closer.pid 2>/dev/null)" 2>/dev/null
    /usr/local/bin/xrpld stop --conf="$CFG" >/dev/null 2>&1
    sleep 3; kill "$(cat /var/run/xrpld.pid 2>/dev/null)" 2>/dev/null
    pkill -f "ledger_accept" 2>/dev/null; pkill -f "tail -f /var/log/xrpld" 2>/dev/null; echo stopped
    ;;
  status)
    /usr/local/bin/xrpld server_info --conf="$CFG" | grep -E 'server_state|build_version|complete_ledgers'
    ;;
  reset)
    "$0" stop; rm -rf /var/lib/xrpld/*; echo reset
    ;;
esac
