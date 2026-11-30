#!/bin/bash
# N07 (revisor): cria do zero a distro WSL1 "pistis-privada" e as chaves/configs da rede privada. Idempotente:
# cada passo e pulado se ja estiver feito. Roda no Git Bash do Windows (o wsl --import so existe do lado Windows).
#
# Uso: bash cria-distro-privada.sh [--dry-run]
#   1. baixa a imagem do fork do GHCR pelo digest (baixa-imagem-fork.py), se faltar o SHA256SUMS.txt
#   2. confere as camadas com sha256sum -c
#   3. monta o rootfs.tar com merge_layers.py, se faltar (sha256 de referencia abaixo)
#   4. wsl --import pistis-privada <WSLDIR> rootfs.tar --version 1, se a distro nao existir
#   5. confere o sha256 do /usr/local/bin/xrpld na distro (mesmo binario do T01, commit 7fba894)
#   6. rede-privada.sh keygen (nao faz nada se o chaves.json ja tiver 5 chaves)
#   7. gera-configs-privada.py, se faltar algum v<i>.cfg
# Depois (primeira partida): rede-privada.sh start-genesis (ou run genesis). Nada aqui inicia validadores.
set -euo pipefail
export MSYS_NO_PATHCONV=1
DRY=${1:-}
S=$(cd "$(dirname "$0")" && pwd)            # pasta deste script (scripts/ambiente do xrpl-tcc)
REPO=$(cd "$S/../.." && pwd)                 # raiz do xrpl-tcc
WORK=${PISTIS_WORK:-/c/Poli/TCC/redes}        # pasta de trabalho (dados, chaves, downloads); fora do git
to_mnt() { printf '%s' "$1" | sed 's#^/\([a-zA-Z]\)/#/mnt/\1/#'; }  # /c/... -> /mnt/c/... (caminho visto pelo WSL)
DL=$WORK/downloads/xrpld-fork-7fba894
WSLDIR=$(cygpath -w "$WORK/nos/wsl-privada")
PRIV=$WORK/nos/privada
DISTRO=pistis-privada
BIN_SHA=d99ceeb604ddef5e39af2204530692f39bb962de87b5e014670829bd28856a09   # T01 e N07
ROOTFS_SHA=d2e81ce01cef4ba4b57ccaa18a57fd3a929a11a35c208d74db708d501526562f # rootfs.tar da N07 (29/11/2026)
PY=${PY:-python}

run() { echo "+ $*"; [ "$DRY" = --dry-run ] || "$@"; }
distro_existe() { wsl.exe -l -q 2>/dev/null | tr -d '\0\r' | grep -qx "$DISTRO"; }

if [ -f "$DL/SHA256SUMS.txt" ]; then echo "1. download ja feito ($DL)"; else run "$PY" -I "$S/baixa-imagem-fork.py" "$DL"; fi
if [ "$DRY" != --dry-run ]; then echo "2. conferindo camadas"; (cd "$DL" && sha256sum -c --quiet SHA256SUMS.txt); fi
if [ -f "$DL/rootfs.tar" ]; then
  echo "3. rootfs.tar ja existe"
else
  run "$PY" -I "$S/merge_layers.py" "$DL" "$DL/rootfs.tar"
  if [ "$DRY" != --dry-run ]; then
    got=$(sha256sum "$DL/rootfs.tar" | cut -d' ' -f1)
    [ "$got" = "$ROOTFS_SHA" ] || echo "AVISO: sha256 do rootfs.tar ($got) difere do da N07; o que vale e o do binario (passo 5)"
  fi
fi
if distro_existe; then
  echo "4. distro $DISTRO ja registrada"
else
  mkdir -p "$WORK/nos/wsl-privada"
  run wsl.exe --import "$DISTRO" "$WSLDIR" "$(cygpath -w "$DL/rootfs.tar")" --version 1
fi
if [ "$DRY" != --dry-run ]; then
  got=$(wsl.exe -d "$DISTRO" -u root -e sha256sum /usr/local/bin/xrpld | cut -d' ' -f1)
  [ "$got" = "$BIN_SHA" ] || { echo "ERRO: sha256 do xrpld na distro ($got) difere do esperado" >&2; exit 1; }
  echo "5. binario conferido ($BIN_SHA)"
fi
run wsl.exe -d "$DISTRO" -u root -e /bin/bash "$(to_mnt "$S")/rede-privada.sh" keygen
falta=""; for i in 1 2 3 4 5; do [ -f "$PRIV/v$i.cfg" ] || falta=1; done
if [ -z "$falta" ] && [ -f "$PRIV/validators.txt" ]; then
  echo "7. configs ja existem (para regerar: $PY -I $S/gera-configs-privada.py)"
else
  run "$PY" -I "$(cygpath -w "$S/gera-configs-privada.py")" "$(cygpath -w "$PRIV")" "$(cygpath -w "$PRIV/chaves.json")"
fi
echo "pronto. Primeira partida: MSYS_NO_PATHCONV=1 wsl.exe -d $DISTRO -u root -e /bin/bash "$(to_mnt "$S")/rede-privada.sh" start-genesis"
