#!/bin/sh
# Restringe as portas de peer publicadas pelo Docker aos nós externos permitidos.
# Idempotente: pode rodar várias vezes (boot, reinício do Docker, mudança da lista).
set -eu

CONF=/etc/pistis-firewall.conf
IFACE=eth0                 # interface externa
PORTS=51235:51237          # portas de peer publicadas (val-1, val-2, val-3)
PEERS=""                   # IPs IPv4 permitidos, separados por espaço
[ -r "$CONF" ] && . "$CONF"

apply() {
    tool=$1
    # O Docker cria DOCKER-USER ao iniciar; espera até 60 s.
    i=0
    until "$tool" -n -L DOCKER-USER >/dev/null 2>&1; do
        i=$((i + 1))
        [ "$i" -ge 60 ] && { echo "$tool: cadeia DOCKER-USER ausente" >&2; return 1; }
        sleep 1
    done
    "$tool" -n -L PISTIS-PEERS >/dev/null 2>&1 || "$tool" -N PISTIS-PEERS
    "$tool" -F PISTIS-PEERS
    if [ "$tool" = iptables ]; then
        for ip in $PEERS; do
            "$tool" -A PISTIS-PEERS -s "$ip" -j RETURN
        done
    fi
    "$tool" -A PISTIS-PEERS -j DROP
    jump="-i $IFACE -p tcp -m conntrack --ctorigdstport $PORTS --ctdir ORIGINAL -j PISTIS-PEERS"
    # shellcheck disable=SC2086
    "$tool" -C DOCKER-USER $jump 2>/dev/null || "$tool" -I DOCKER-USER $jump
}

apply iptables
# IPv6: nenhum peer externo usa IPv6; tudo é recusado.
if ip6tables -n -L DOCKER-USER >/dev/null 2>&1; then
    apply ip6tables
fi
