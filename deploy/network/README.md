# Redes privadas Pistis

Duas redes do fork `xrpl-module`, isoladas das redes públicas por `network_id`, peers fixos e firewall:

| Rede | `network_id` | Nós | Onde |
|---|---|---|---|
| PoC | 777 | 5 validadores (`val-1`…`val-5`), quórum 4; observador `obs`; IPFS | um validador por máquina ([hosts-pistis.txt](hosts-pistis.txt)); `obs` e IPFS na vps |
| Linha de base | 778 | 3 validadores, sem `PistisLending` | vps |

A linha de base tem os mesmos amendments, exceto o `PistisLending`. A imagem do `xrpld` é fixada por
digest nos composes (`XRPLD_IMAGE` substitui).

| Arquivo | Papel |
|---|---|
| `hosts-pistis.txt` | nó → IP público; fonte dos peers fixos |
| `validators-pistis.txt` | chaves públicas dos 5 validadores (a UNL); versionado |
| `validator-key.sh <nó>` | gera a chave do validador **na própria máquina**; o seed fica em `nodes-pistis/<nó>/validation_seed` (600) e só a chave pública é impressa |
| `render-config.sh <nó>\|obs` | monta `nodes-pistis/<nó>/{xrpld.cfg,validators.txt}` |
| `compose.yaml` | vps: `val-1`, `obs`, IPFS |
| `compose.validator.yaml` | demais máquinas: um validador (`NODE=val-N`) |
| `compose.baseline.yaml`, `gen-keys.sh baseline` | linha de base |
| `firewall/` | porta de peer 51235 só para os IPs de `hosts-pistis.txt` |

## Montar a rede da PoC

Em cada máquina, com este diretório copiado (ou o repositório clonado):

```bash
# 1. Chave do validador (nesta máquina; o seed não sai dela)
./validator-key.sh val-3          # imprime só a chave pública
```

Junte as 5 chaves públicas em `validators-pistis.txt`, na ordem de `hosts-pistis.txt`, e distribua o
arquivo para todas as máquinas. Depois, em cada uma:

```bash
# 2. Firewall (uma vez): ajuste IFACE em firewall/pistis-firewall.conf
sudo install -m 755 firewall/pistis-firewall.sh /usr/local/sbin/
sudo install -m 644 firewall/pistis-firewall.conf /etc/
sudo install -m 644 firewall/pistis-firewall.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now pistis-firewall

# 3. Configuração do nó
./render-config.sh val-3                                       # na vps: val-1 e obs
```

Gênese: todos os validadores sobem com `--start` na mesma janela. Com os mesmos amendments votados,
todos criam o mesmo ledger gênese; o consenso começa quando 4 dos 5 se enxergam.

```bash
# vps
XRPLD_BOOT=--start docker compose up -d val-1 ipfs
# cada uma das outras máquinas
NODE=val-3 XRPLD_BOOT=--start docker compose -f compose.validator.yaml up -d
```

Quando o ledger avançar, recrie cada validador com `--load` (padrão) e suba o observador:

```bash
# vps
docker compose up -d obs && docker compose up -d --force-recreate val-1
# cada uma das outras máquinas
NODE=val-3 docker compose -f compose.validator.yaml up -d --force-recreate
```

Não deixe validadores rodando com `--start`: um reinício recriaria o ledger gênese.
Com `peer_private`, um nó só aceita os peers fixos que resolveu ao iniciar; se o `obs` ficar sem
peers, reinicie o `val-1`.

## Linha de base

```bash
./gen-keys.sh baseline
XRPLD_BOOT=--start docker compose -f compose.baseline.yaml up -d
docker compose -f compose.baseline.yaml up -d --force-recreate
```

## Conferir

```bash
docker exec pistis-val-1 xrpld --conf=/etc/xrpld/xrpld.cfg server_info   # validadores: proposing; obs: full
docker exec pistis-val-1 xrpld --conf=/etc/xrpld/xrpld.cfg validators    # 5 chaves, quórum 4
docker exec pistis-val-1 xrpld --conf=/etc/xrpld/xrpld.cfg peers         # só os nós de hosts-pistis.txt
```

De outra máquina: `ssh -L 5005:127.0.0.1:5005 <host>`.

## Desfazer

```bash
docker compose down -v                                    # vps: val-1, obs, IPFS e ledgers
NODE=val-3 docker compose -f compose.validator.yaml down -v
rm -rf nodes-pistis                                       # apaga a chave desta máquina
```

## Limites

- Quórum 4 de 5: a rede segue com um validador parado; com dois, nenhum ledger novo fecha.
- As 4 máquinas da AWS estão numa mesma conta: quem a controla tem 4 dos 5 votos. A rede mostra a
  mecânica do consenso e da tolerância a falhas, não independência entre operadores.
- Os serviços continuam todos na vps e leem `val-1` (Loan Broker) e `obs` (demais papéis).
