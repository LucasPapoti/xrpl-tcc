#!/bin/sh
# Atualiza os serviços Pistis na vps: compose do branch main e imagem :main do GHCR.
# Uso, depois que o CI publicar a imagem: ssh vps ~/xrpl-tcc/deploy/services/deploy.sh
# Idempotente: o `docker compose up -d` só recria um container quando a imagem ou a configuração mudou.
set -eu

REPO=${PISTIS_REPO:-/home/tiago/xrpl-tcc}
BRANCH=${PISTIS_BRANCH:-main}

exec 9>/tmp/pistis-deploy.lock
flock -n 9 || { echo "outro deploy em andamento"; exit 0; }

cd "$REPO"
git fetch -q origin "$BRANCH"
if [ "$(git rev-parse HEAD)" != "$(git rev-parse "origin/$BRANCH")" ]; then
    # --ff-only: uma mudança local no clone para o deploy em vez de ser sobrescrita.
    git merge -q --ff-only "origin/$BRANCH"
    echo "código em $(git rev-parse --short HEAD)"
fi

cd deploy/services
docker compose pull -q
docker compose up -d --remove-orphans 2>&1 | grep -vE "^ *Container .* (Running|Started)$" || true
docker image prune -f --filter "label=org.opencontainers.image.source=https://github.com/brunolima2696/xrpl-tcc" >/dev/null
