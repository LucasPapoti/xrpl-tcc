#!/bin/bash
# N12, passo 5: bateria (A01, C01) e LoanSet cronometrado com 1 validador parado (4/5), depois religa.
# Uso (Git Bash, raiz do xrpl-tcc): bash scripts/ambiente/n12_falha.sh <validador-a-parar>
# Grava em C:\Poli\TCC\redes\evidencias\N12\ (N12-falha-*.{json,log,txt}). Não toca na pistis-xrpld.
set -u
V=${1:-5}
S=$(cd "$(dirname "$0")" && pwd)            # pasta deste script (scripts/ambiente do xrpl-tcc)
REPO=$(cd "$S/../.." && pwd)                 # raiz do xrpl-tcc
WORK=${PISTIS_WORK:-/c/Poli/TCC/redes}        # pasta de trabalho (dados, chaves, downloads); fora do git
to_mnt() { printf '%s' "$1" | sed 's#^/\([a-zA-Z]\)/#/mnt/\1/#'; }  # /c/... -> /mnt/c/... (caminho visto pelo WSL)
EV=${PISTIS_EVID:-$WORK/evidencias}
OUT=$EV/N12
PY=$REPO/.venv/Scripts/python.exe
RP="$(to_mnt "$S")/rede-privada.sh"
# MSYS_NO_PATHCONV só nas chamadas ao wsl.exe: exportado, ele impede a conversão dos caminhos
# /c/... passados ao Python, que gravava em C:\c\Poli\... (bug da 1a execução, 29/11/2026)
export PISTIS_NETWORK=privada PISTIS_STORE=ipfs PYTHONIOENCODING=utf-8
cd "$REPO" || exit 1
if [ "$V" = 5 ]; then conf="3 4"; else conf="3 5"; fi  # conferência em v1 e em dois validadores ativos
status() { MSYS_NO_PATHCONV=1 wsl.exe -d pistis-privada -u root -e /bin/bash $RP status; }
{
  echo "== estado antes ($(date -u +%FT%T.%3NZ))"; status
  echo "== parando v$V"; MSYS_NO_PATHCONV=1 wsl.exe -d pistis-privada -u root -e /bin/bash $RP stop "$V"
  T_STOP=$(date +%s.%N)
  sleep 15
  echo "== estado 15 s depois ($(date -u +%FT%T.%3NZ))"; status
} > $OUT/N12-falha-estado.txt 2>&1
"$PY" -m tests.redes.privada cadencia --segundos 900 --rotulo "4de5-sem-v$V" \
  --out $OUT/N12-cadencia-falha-4de5.json > $OUT/N12-cadencia-falha-4de5.log 2>&1 &
CAD=$!
"$PY" -m tests.cenarios.run --only A01 C01 --conferir-em 1 $conf \
  --out $EV/N12-falha-cenarios-4de5.json > $OUT/N12-falha-cenarios-4de5.log 2>&1
"$PY" -m tests.cenarios.desempenho loanset --rodada q4 --n 30 --dir $OUT/desempenho \
  --csv $EV/N12-desempenho.csv > $OUT/N12-falha-loanset-q4.log 2>&1
kill $CAD 2>/dev/null
{
  echo "== religando v$V ($(date -u +%FT%T.%3NZ))"
  T_START=$(date +%s.%N)
  MSYS_NO_PATHCONV=1 wsl.exe -d pistis-privada -u root -e /bin/bash $RP start "$V"
  for k in $(seq 1 120); do
    st=$(curl -s -m 2 -X POST http://127.0.0.1:$((5310 + V)) -d '{"method":"server_info","params":[{}]}' \
         | "$PY" -c "import sys,json
try:
    i=json.load(sys.stdin)['result']['info']; print(i.get('server_state'), (i.get('validated_ledger') or {}).get('seq'))
except Exception: print('down -')")
    echo "$(date -u +%T.%3N) v$V: $st"
    case "$st" in proposing*) break ;; esac
    sleep 1
  done
  T_OK=$(date +%s.%N)
  case "$st" in proposing*) ;; *) echo "ATENCAO: v$V NAO chegou a proposing (laço esgotado); religar manualmente"; exit 1 ;; esac
  echo "v$V em proposing apos $(awk "BEGIN{printf \"%.1f\", $T_OK - $T_START}") s (religar -> proposing)"
  sleep 10
  echo "== estado final ($(date -u +%FT%T.%3NZ))"; status
} > $OUT/N12-falha-religar.txt 2>&1
echo "ok"
