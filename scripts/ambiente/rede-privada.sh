#!/bin/bash
# N07: rede privada com 5 validadores do fork (xrpld 3.4.0-rc1, commit 7fba894, amendment PistisLending).
# Roda na distro WSL1 propria "pistis-privada" (NAO na pistis-xrpld). Tudo em 127.0.0.1:
#   peer 52001-52005, RPC publico 5301-5305, admin 5311-5315, network_id 77.
# Dados e logs em /srv/pistis-priv/v<i>/{nudb,db,log} (nada em /var/lib/xrpld* nem /var/log/xrpld*).
# Configs (com seeds de validacao) vem de C:\Poli\TCC\redes\nos\privada\ (gerados por gera-configs-privada.py).
#
# Uso (dentro da distro, como root):
#   rede-privada.sh keygen [--force]       gera as 5 chaves de validacao em nos/privada/chaves.json (idempotente:
#                                          nao faz nada se o arquivo ja tiver 5 chaves; --force regera, so com a
#                                          rede parada). Usa um xrpld --standalone temporario (admin 127.0.0.1:5320)
#                                          num diretorio mktemp com log_level fatal; o diretorio (com o debug.log)
#                                          e apagado ao final, mesmo em erro. Depois: python -I gera-configs-privada.py
#   rede-privada.sh install                copia v*.cfg e validators.txt para /srv/pistis-priv/etc (sem CR, chmod 600)
#   rede-privada.sh start-genesis [v1|all] [--force]
#                                          primeira vez: v1 com --start e os demais sem (padrao);
#                                          "all" = todos com --start no mesmo instante. Recusa se algum validador
#                                          estiver rodando ou ja tiver banco; --force faz reset (apaga os dados) antes
#   rede-privada.sh start <i|all>          i: sobe o validador i em modo rede (sincroniza pelos pares);
#                                          all: sobe os 5 com --load (retoma o ultimo ledger gravado)
#   rede-privada.sh stop <i>               para o validador i
#   rede-privada.sh stop-all               para os 5
#   rede-privada.sh status                 resumo de server_info de cada validador
#   rede-privada.sh run [genesis|genesis-all]  start (ou start-genesis) + primeiro plano (mantem a distro WSL1 viva).
#                                          Sem argumento: se os 5 ja estiverem rodando, nao mexe neles e so
#                                          mantem a distro viva (serve para "adotar" uma rede subida por outra sessao)
#   rede-privada.sh reset                  stop-all e apaga os dados (ledger descartavel)
# Do Windows (Git Bash):
#   MSYS_NO_PATHCONV=1 wsl.exe -d pistis-privada -u root -e /bin/bash /mnt/c/<caminho do repo>/scripts/ambiente/rede-privada.sh run
# Independente de qualquer sessao/terminal (PowerShell; o processo oculto mantem a distro viva):
#   Start-Process wsl.exe -WindowStyle Hidden -ArgumentList '-d','pistis-privada','-u','root','-e','/bin/bash','/mnt/c/<caminho do repo>/scripts/ambiente/rede-privada.sh','run'
# Criacao da distro do zero (download, rootfs, wsl --import, keygen, configs): cria-distro-privada.sh (Git Bash).
# Sem laco de ledger_accept: os ledgers sao fechados pelo consenso entre os validadores.
set -u
SRC=${PISTIS_PRIV_DIR:-/mnt/c/Poli/TCC/redes/nos/privada}  # chaves.json e v*.cfg (com seeds): fora do git
BASE=/srv/pistis-priv
ETC=$BASE/etc
BIN=${PRIV_BIN:-/usr/local/bin/xrpld}
ALL="1 2 3 4 5"

cfg() { echo "$ETC/v$1.cfg"; }
# Processo servidor do validador i (nao casa com chamadas de cliente como "server_info --conf=...").
pid_of() { pgrep -f -- "^$BIN --silent( --start| --load)? --conf=$ETC/v$1.cfg\$" | head -1; }
idx() { case "$1" in [1-5]) echo "$1" ;; v[1-5]) echo "${1#v}" ;; *) echo "validador invalido: $1" >&2; exit 2 ;; esac; }

install_cfg() {
  mkdir -p "$ETC"
  for f in v1.cfg v2.cfg v3.cfg v4.cfg v5.cfg validators.txt; do
    [ -f "$SRC/$f" ] || { echo "falta $SRC/$f" >&2; exit 1; }
    tr -d '\r' < "$SRC/$f" > "$ETC/$f"
  done
  chmod 600 "$ETC"/*.cfg
}

start_one() {  # start_one <i> [--start|--load|""]
  local i=$1 flag=${2:-}
  if [ -n "$(pid_of "$i")" ]; then echo "v$i ja em execucao (pid $(pid_of "$i"))" >&2; return 1; fi
  mkdir -p "$BASE/v$i/nudb" "$BASE/v$i/db" "$BASE/v$i/log"
  # shellcheck disable=SC2086
  nohup "$BIN" --silent $flag --conf="$(cfg "$i")" > "$BASE/v$i/log/stdout.log" 2>&1 &
  echo $! > "$BASE/v$i/pid"
  echo "v$i iniciado (pid $!, ${flag:-modo rede}) $(date -u +%FT%T.%3NZ)"
}

stop_one() {
  local i=$1 p
  p=$(pid_of "$i"); [ -z "$p" ] && { echo "v$i: ja parado"; return; }
  "$BIN" stop --conf="$(cfg "$i")" >/dev/null 2>&1
  for _ in $(seq 1 30); do [ -z "$(pid_of "$i")" ] && break; sleep 1; done
  p=$(pid_of "$i"); [ -n "$p" ] && kill "$p" 2>/dev/null
  rm -f "$BASE/v$i/pid"; echo "v$i: parado $(date -u +%FT%T.%3NZ)"
}

status_one() {
  local i=$1
  if [ -z "$(pid_of "$i")" ]; then echo "v$i: parado"; return; fi
  "$BIN" server_info --conf="$(cfg "$i")" 2>/dev/null \
    | grep -E '"(build_version|server_state|complete_ledgers|peers|validation_quorum|network_id|seq|amendment_blocked)"' \
    | tr -d ' ,"' | tr '\n' ' ' | sed "s/^/v$i: /"; echo
}

has_db() { [ -n "$(ls -A "$BASE/v$1/db" 2>/dev/null)" ] || [ -n "$(ls -A "$BASE/v$1/nudb" 2>/dev/null)" ]; }

# Indice do objeto Amendments (singleton). Majorities nao vazio = algum amendment ganhando votacao.
AMEND_INDEX=7DB0788C020F02780A673DC74757F23823FA3014C1866E72CC4CD8B226CD6EF4
amend_check() {
  [ -z "$(pid_of 1)" ] && return
  local out; out=$("$BIN" json ledger_entry "{\"index\":\"$AMEND_INDEX\",\"ledger_index\":\"validated\"}" \
    --conf="$(cfg 1)" 2>/dev/null)
  if ! printf '%s' "$out" | grep -q '"LedgerEntryType" : "Amendments"'; then
    echo "amendments: consulta do objeto Amendments falhou (conferir manualmente)"
  elif printf '%s' "$out" | grep -q '"Majorities"'; then
    echo "ATENCAO: objeto Amendments com Majorities (amendment em votacao); conferir 'feature' antes da bateria"
  else
    echo "amendments: sem Majorities (nenhum amendment em votacao)"
  fi
}

KEYGEN_PORT=5320
CHAVES=${PRIV_CHAVES:-$SRC/chaves.json}
keygen() (  # keygen [--force]; corpo em subshell para o trap EXIT valer so aqui
  local force=${1:-} n=0 kdir kpid i out seed pub
  if [ -f "$CHAVES" ]; then n=$(grep -c '"validation_public_key"' "$CHAVES"); fi
  if [ "$n" -eq 5 ] && [ "$force" != --force ]; then
    echo "chaves.json ja tem 5 chaves: nada a fazer (use keygen --force para regerar)"; return 0
  fi
  if [ "$force" = --force ]; then
    for i in $ALL; do [ -n "$(pid_of "$i")" ] && { echo "v$i em execucao: pare a rede antes de regerar as chaves" >&2; return 1; }; done
  fi
  umask 077
  kdir=$(mktemp -d /dev/shm/pistis-keygen.XXXXXX) || return 1
  # Apaga o diretorio temporario (debug.log incluso) em qualquer saida; mata o standalone se ficou de pe.
  trap '[ -n "${kpid:-}" ] && kill "$kpid" 2>/dev/null; wait "${kpid:-}" 2>/dev/null; rm -rf "$kdir"' EXIT
  trap 'exit 130' INT TERM
  cat > "$kdir/keygen.cfg" <<EOF
[server]
port_rpc_admin_local
[port_rpc_admin_local]
port = $KEYGEN_PORT
ip = 127.0.0.1
admin = 127.0.0.1
protocol = http
[node_db]
type = NuDB
path = $kdir/nudb
[database_path]
$kdir/db
[debug_logfile]
$kdir/debug.log
[rpc_startup]
{ "command": "log_level", "severity": "fatal" }
EOF
  "$BIN" --silent --standalone --conf="$kdir/keygen.cfg" > /dev/null 2>&1 &
  kpid=$!
  for _ in $(seq 1 60); do "$BIN" server_info --conf="$kdir/keygen.cfg" > /dev/null 2>&1 && break; sleep 1; done
  local tmp="$kdir/chaves.json" sep=""
  printf '[\n' > "$tmp"
  for i in $ALL; do
    out=$("$BIN" validation_create --conf="$kdir/keygen.cfg" 2>/dev/null)
    seed=$(printf '%s\n' "$out" | sed -n 's/.*"validation_seed" *: *"\([^"]*\)".*/\1/p')
    pub=$(printf '%s\n' "$out" | sed -n 's/.*"validation_public_key" *: *"\([^"]*\)".*/\1/p')
    [ -n "$seed" ] && [ -n "$pub" ] || { echo "validation_create falhou para v$i" >&2; return 1; }
    printf '%s  {"validator": "v%s", "validation_seed": "%s", "validation_public_key": "%s"}' "$sep" "$i" "$seed" "$pub" >> "$tmp"
    sep=$',\n'
    echo "v$i: $pub"
  done
  printf '\n]\n' >> "$tmp"
  unset out seed
  "$BIN" stop --conf="$kdir/keygen.cfg" > /dev/null 2>&1
  for _ in $(seq 1 30); do kill -0 "$kpid" 2>/dev/null || break; sleep 1; done
  mkdir -p "$(dirname "$CHAVES")"
  cp "$tmp" "$CHAVES"
  echo "chaves gravadas em $CHAVES (so as publicas acima aparecem na saida); diretorio temporario apagado"
)

cmd=${1:-status}; shift || true
case "$cmd" in
  keygen) keygen "${1:-}" ;;
  install) install_cfg; echo instalado ;;
  start-genesis)
    mode=v1; force=""
    for a in "$@"; do case "$a" in all|v1) mode=$a ;; --force) force=1 ;; *) echo "argumento invalido: $a" >&2; exit 2 ;; esac; done
    busy=""; for i in $ALL; do { [ -n "$(pid_of "$i")" ] || has_db "$i"; } && busy="$busy v$i"; done
    if [ -n "$busy" ]; then
      if [ -z "$force" ]; then
        echo "recusado: ja ha validador rodando ou com dados em$busy. Use 'reset' antes ou 'start-genesis $mode --force'" \
             "(apaga o ledger atual). Para retomar a rede existente: 'start all' ou 'run'." >&2
        exit 1
      fi
      echo "--force: reset antes da genese (dados atuais descartados)"
      for i in $ALL; do stop_one "$i"; done; rm -rf "$BASE"/v[1-5]
    fi
    install_cfg
    if [ "$mode" = all ]; then
      for i in $ALL; do start_one "$i" --start; done
    else
      start_one 1 --start; for i in 2 3 4 5; do start_one "$i"; done
    fi ;;
  start)
    install_cfg
    if [ "${1:-all}" = all ]; then
      for i in $ALL; do has_db "$i" || { echo "v$i sem banco: use start-genesis" >&2; exit 1; }; done
      for i in $ALL; do start_one "$i" --load; done
    else
      start_one "$(idx "$1")"
    fi ;;
  stop) [ $# -ge 1 ] || { echo "uso: stop <i>" >&2; exit 2; }; stop_one "$(idx "$1")" ;;
  stop-all) for i in $ALL; do stop_one "$i"; done ;;
  status) for i in $ALL; do status_one "$i"; done; amend_check ;;
  run)
    case "${1:-}" in
      genesis) "$0" start-genesis v1 || exit 1 ;;
      genesis-all) "$0" start-genesis all || exit 1 ;;
      *)
        up=0; for i in $ALL; do [ -n "$(pid_of "$i")" ] && up=$((up + 1)); done
        if [ "$up" -eq 5 ]; then
          echo "os 5 ja estao rodando: so mantendo a distro viva $(date -u +%FT%T.%3NZ)"
        elif [ "$up" -gt 0 ]; then
          echo "$up de 5 rodando: suba os que faltam com 'start <i>' ou faca 'stop-all' e 'run'" >&2; exit 1
        else
          "$0" start all || exit 1
        fi ;;
    esac
    # Primeiro plano: no WSL1 a distro (e os xrpld de fundo) vive enquanto este processo do Windows existir.
    exec sleep infinity ;;
  reset) for i in $ALL; do stop_one "$i"; done; rm -rf "$BASE"/v[1-5]; echo reset ;;
  *) echo "comando invalido: $cmd" >&2; exit 2 ;;
esac
