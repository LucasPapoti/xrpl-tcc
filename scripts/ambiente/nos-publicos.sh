#!/bin/bash
# Nos proprios de tracking (N06): T1 e T2 na testnet, D1 na devnet.
# Binario oficial xrpld 3.5.0-rc1 (imagem xrplf/xrpld, publicada pela XRPL Foundation), distro WSL1 xrpld-oficial.
# Uso (dentro da distro, como root):
#   nos-publicos.sh start  <t1|t2|d1|all>   sobe o(s) no(s) em segundo plano (pula os ja vivos)
#   nos-publicos.sh run    <t1|t2|d1|all>   start + primeiro plano (mantem a distro viva no WSL1)
#   nos-publicos.sh stop   [t1|t2|d1|all]   para o(s) no(s) (padrao: all); so encerra o(s) laco(s)
#                                           'run' quando nao sobra nenhum no vivo
#   nos-publicos.sh status [t1|t2|d1|all]   checagem de amendments + resumo do server_info
#   nos-publicos.sh check  [t1|t2|d1|all]   so a checagem de amendments (rc != 0 se houver ALERTA)
#   nos-publicos.sh info   <t1|t2|d1>       server_info completo (JSON)
# Do Windows (Git Bash):
#   MSYS_NO_PATHCONV=1 wsl.exe -d xrpld-oficial -u root -e /bin/bash /mnt/c/<caminho do repo>/scripts/ambiente/nos-publicos.sh run t1
# RAM: cada no usa ~1 GB (node_size tiny). Ligar UM no por vez, so quando for usado, e parar ao terminar.
# Nao ha laco de ledger_accept: o consenso e o da rede publica.
set -u
SRC=${PISTIS_PUB_CFG:-$(cd "$(dirname "$0")" && pwd)/cfg-publicos}  # configs versionadas ao lado deste script
ETC=/etc/xrpld
BIN=/usr/bin/xrpld
ALL="t1 t2 d1"
LOG_MAX_MB=50      # rotacao do debug.log no laco do run
LOG_KEEP=3         # quantos debug.log antigos manter

nodes() { case "${1:-all}" in all) echo $ALL ;; t1|t2|d1) echo "$1" ;; *) echo "no invalido: $1" >&2; exit 2 ;; esac; }
cfg() { echo "$ETC/$1.cfg"; }
pid_of() { pgrep -f -- "xrpld --net --silent --conf=$(cfg "$1")\$" | head -1; }
any_alive() { local n; for n in $ALL; do [ -n "$(pid_of "$n")" ] && return 0; done; return 1; }

install_cfg() {
  mkdir -p "$ETC"
  for f in t1.cfg t2.cfg d1.cfg validators-testnet.txt validators-devnet.txt ca-bundle.crt; do
    tr -d '\r' < "$SRC/$f" > "$ETC/$f"
  done
}

# Guarda o debug.log anterior com data e mantem so os LOG_KEEP mais recentes.
archive_log() {
  local d=/var/log/xrpld-$1
  [ -s "$d/debug.log" ] && mv "$d/debug.log" "$d/debug.log.$(date -u +%Y%m%dT%H%M%SZ)"
  ls -1t "$d"/debug.log.* 2>/dev/null | tail -n +$((LOG_KEEP + 1)) | xargs -r rm -f
}

# Rotacao com o no vivo: renomeia e pede ao xrpld para reabrir o arquivo.
rotate_if_big() {
  local n=$1 f=/var/log/xrpld-$1/debug.log sz
  [ -f "$f" ] || return 0
  sz=$(( $(stat -c %s "$f") / 1048576 ))
  if [ "$sz" -ge "$LOG_MAX_MB" ]; then
    archive_log "$n"; "$BIN" logrotate --conf="$(cfg "$n")" >/dev/null 2>&1
    echo "$n: debug.log rotacionado (${sz} MB)"
  fi
}

# Checagem de versao/amendments (N06, ponto #2): o binario e a 3.5.0-rc1, mais antigo que o
# dos servidores publicos (3.5.0-rc6, nao publicada). ALERTA se o no estiver amendment_blocked
# ou se houver amendment ATIVO na rede que o binario nao suporta; AVISO se houver amendment
# com maioria em andamento (pode ativar em ~2 semanas e bloquear o no).
# So funciona com o no vivo: o 'feature' e respondido pelo proprio xrpld.
check_one() {
  local n=$1 out
  [ -z "$(pid_of "$n")" ] && { echo "$n: parado (sem checagem de amendments)"; return 0; }
  out=$( { "$BIN" server_info --conf="$(cfg "$n")" 2>/dev/null \
             | grep -q '"amendment_blocked" *: *true' && echo "ALERTA $n: amendment_blocked = true (binario velho demais)"
           "$BIN" feature --conf="$(cfg "$n")" 2>/dev/null | awk -v n="$n" '
             function flush() { if (inb) {
                 if (en && !sup) print "ALERTA " n ": amendment ativo na rede e NAO suportado: " nm
                 if (maj)        print "AVISO "  n ": amendment com maioria em andamento: " nm " (" sup_s ")" }
               inb=0; en=0; sup=0; maj=0; nm="?"; sup_s="" }
             /"[0-9A-F]+" : \{/ { flush(); inb=1; nm=$1; gsub(/"/,"",nm); next }
             inb && /"enabled"/   { en  = ($0 ~ /true/) }
             inb && /"supported"/ { sup = ($0 ~ /true/); sup_s = sup ? "suportado" : "NAO suportado" }
             inb && /"majority"/  { maj = 1 }
             inb && /"name"/      { nm = $0; sub(/.*"name" *: *"/,"",nm); sub(/".*/,"",nm) }
             END { flush() }'; } )
  if [ -n "$out" ]; then echo "$out"; echo "$out" | grep -q '^ALERTA' && return 1; return 0; fi
  echo "$n: amendments ok (sem amendment_blocked, nada ativo sem suporte, nada com maioria)"
}

start_one() {
  local n=$1
  if [ -n "$(pid_of "$n")" ]; then echo "$n ja em execucao (pid $(pid_of "$n")); pulando" >&2; return 1; fi
  mkdir -p "/var/lib/xrpld-$n" "/var/log/xrpld-$n"
  archive_log "$n"
  echo "=== $(date -u +%FT%TZ) start" >> "/var/log/xrpld-$n/stdout.log"
  nohup "$BIN" --net --silent --conf="$(cfg "$n")" >> "/var/log/xrpld-$n/stdout.log" 2>&1 &
  echo $! > "/var/run/xrpld-$n.pid"
  echo "$n iniciado (pid $!); a checagem de amendments roda no 'status' e no laco do 'run' (~1 min apos subir)"
}

status_one() {
  local n=$1
  if [ -z "$(pid_of "$n")" ]; then echo "$n: parado"; return; fi
  "$BIN" server_info --conf="$(cfg "$n")" 2>/dev/null \
    | grep -E '"(build_version|server_state|complete_ledgers|peers|amendment_blocked|network_id|validation_quorum|load_factor|uptime|server_state_duration_us)"' \
    | tr -d ' ,"' | tr '\n' ' ' | sed "s/^/$n: /"; echo
}

stop_one() {
  local n=$1 p
  p=$(pid_of "$n"); [ -z "$p" ] && { echo "$n: ja parado"; return; }
  "$BIN" stop --conf="$(cfg "$n")" >/dev/null 2>&1
  for i in $(seq 1 30); do [ -z "$(pid_of "$n")" ] && break; sleep 1; done
  p=$(pid_of "$n"); [ -n "$p" ] && kill "$p" 2>/dev/null
  rm -f "/var/run/xrpld-$n.pid"; echo "$n: parado"
}

cmd=${1:-status}; shift || true
alvo=${1:-all}
case "$cmd" in
  start)
    install_cfg; rc=0; for n in $(nodes "$alvo"); do start_one "$n" || rc=1; done; exit $rc ;;
  run)
    install_cfg
    # Sobe os que estao parados e segue para o laco mesmo que algum ja esteja vivo
    # (assim nenhum no fica sem o processo de primeiro plano que mantem a distro viva).
    for n in $(nodes "$alvo"); do start_one "$n" || true; done
    # Primeiro plano: enquanto este processo existir, a distro WSL1 continua viva.
    i=0
    while true; do
      vivos=0; for n in $(nodes "$alvo"); do [ -n "$(pid_of "$n")" ] && vivos=1; done
      [ $vivos -eq 0 ] && { echo "nenhum no em execucao; saindo"; exit 0; }
      # Checagem de amendments ~1 min apos subir e depois a cada ~10 min; rotacao de log.
      if [ $i -eq 2 ] || [ $(( i % 20 )) -eq 0 -a $i -gt 0 ]; then
        for n in $(nodes "$alvo"); do
          [ -n "$(pid_of "$n")" ] || continue
          check_one "$n" | grep -E '^(ALERTA|AVISO)' | sed "s/^/$(date -u +%FT%TZ) /" | tee -a "/var/log/xrpld-$n/alertas.log"
          rotate_if_big "$n"
        done
      fi
      i=$((i + 1)); sleep 30
    done ;;
  stop)
    for n in $(nodes "$alvo"); do stop_one "$n"; done
    # Encerra o(s) laco(s) 'run' so quando nao sobra no vivo; senao o laco continua
    # mantendo a distro viva para os demais (e sai sozinho quando todos pararem).
    if any_alive; then echo "ainda ha nos vivos; laco 'run' mantido"
    else pkill -f "nos-publicos.sh run" 2>/dev/null; fi
    true ;;
  status) rc=0; for n in $(nodes "$alvo"); do check_one "$n" || rc=1; status_one "$n"; done; exit $rc ;;
  check)  rc=0; for n in $(nodes "$alvo"); do check_one "$n" || rc=1; done; exit $rc ;;
  info) "$BIN" server_info --conf="$(cfg "${1:?no}")" ;;
  *) echo "uso: $0 start|run|stop|status|check|info [t1|t2|d1|all]" >&2; exit 2 ;;
esac
