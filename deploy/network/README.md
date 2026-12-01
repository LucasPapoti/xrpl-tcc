# Redes privadas Pistis

Duas redes do fork `xrpl-module`, isoladas das redes públicas (peers fixos, porta de peer não publicada):

| Rede | Compose | `network_id` | Nós | RPC no host (127.0.0.1) |
|---|---|---|---|---|
| PoC | `compose.yaml` | 777 | `val-1`, `val-2`, `val-3`, `obs` (não valida), IPFS | 5005, 5015, 5025, 5035; IPFS 5001 |
| Linha de base | `compose.baseline.yaml` | 778 | `val-1`, `val-2`, `val-3` | 6005 |

A linha de base tem os mesmos amendments, exceto o `PistisLending`.

## Subir pela primeira vez

```bash
./gen-keys.sh pistis                                             # chaves em nodes-pistis/ (não versionado)
XRPLD_BOOT=--start docker compose up -d val-1 val-2 val-3 ipfs   # ledger gênese com os amendments votados
docker compose up -d obs                                         # o observador precisa existir antes do passo seguinte
docker compose up -d --force-recreate val-1 val-2 val-3          # recria com --load e resolve o nome do obs

./gen-keys.sh baseline
XRPLD_BOOT=--start docker compose -f compose.baseline.yaml up -d
docker compose -f compose.baseline.yaml up -d --force-recreate
```

Não deixe os validadores rodando com `--start`: um reinício recriaria o ledger gênese.
Com `peer_private`, um nó só aceita conexão dos peers fixos que ele resolveu ao iniciar. Se o `obs` ficar com 0 peers, reinicie os validadores.

## Conferir

```bash
docker exec pistis-val-1 xrpld --conf=/etc/xrpld/xrpld.cfg server_info   # validadores: proposing; obs: full
docker exec pistis-val-1 xrpld --conf=/etc/xrpld/xrpld.cfg feature       # PistisLending e DID enabled
docker exec pistis-val-1 xrpld --conf=/etc/xrpld/xrpld.cfg peers         # só os nós da própria rede
```

De outra máquina: `ssh -L 5005:127.0.0.1:5005 <host>` (repita para as outras portas).

## Desfazer

```bash
docker compose down -v && docker compose -f compose.baseline.yaml down -v   # apaga nós e ledgers
rm -rf nodes-pistis nodes-baseline                                          # apaga as chaves
```

## Limites

- 3 validadores têm quórum 3: se um parar, nenhum ledger novo fecha.
- Todos os nós estão na mesma máquina. Para separar, mova um container por máquina e troque os nomes em `[ips]`/`[ips_fixed]`.
