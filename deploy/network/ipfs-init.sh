#!/bin/sh
# Roda a cada início do container, antes do daemon. Nó público: participa da rede IPFS e anuncia
# só o conteúdo fixado (DIDs, metodologia, regras e VCs cifradas). API e gateway continuam privados.
set -eu
ipfs config Addresses.API /ip4/0.0.0.0/tcp/5001        # só na rede Docker e em 127.0.0.1 do host
ipfs config Addresses.Gateway /ip4/127.0.0.1/tcp/8080  # gateway local; a leitura pública é por gateways da rede
ipfs bootstrap rm --all >/dev/null
ipfs bootstrap add auto >/dev/null   # lista padrão (AutoConf)
# Endereço público anunciado aos outros nós (o container só vê o IP da rede Docker).
ipfs config --json Addresses.Announce "[\"/ip4/${IPFS_PUBLIC_IP}/tcp/4001\", \"/ip4/${IPFS_PUBLIC_IP}/udp/4001/quic-v1\"]"
# Poucas conexões: a vps também roda validador e serviços.
ipfs config --json Swarm.ConnMgr '{"Type": "basic", "LowWater": 20, "HighWater": 60, "GracePeriod": "1m"}'
ipfs config --json Swarm.ResourceMgr.MaxMemory '"256MB"'
# Anuncia só o que está fixado; não vira provedor de conteúdo alheio.
ipfs config --json Reprovider '{}'   # campo antigo; o Kubo 0.40 recusa subir com ele preenchido
ipfs config Provide.Strategy pinned
ipfs config Routing.Type autoclient
