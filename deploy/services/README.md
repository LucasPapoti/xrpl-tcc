# Serviços Pistis por papel

Um container por papel, a mesma imagem para os quatro. Cada serviço guarda só a própria chave, fala
com o próprio nó da rede PoC e conversa com os outros papéis por HTTP.

| Serviço | `PISTIS_ROLE` | Nó (`PISTIS_JSON_RPC_URL`) | Interface no host | Recebe dos peers |
|---|---|---|---|---|
| `loan-broker` | `loan_broker` | `val-2:5005` | `127.0.0.1:8081` | estado público, desafios, VPs, propostas |
| `depositante` | `depositante` | `obs:5005` (observador) | `127.0.0.1:8082` | — |
| `tomador` | `tomador` | `val-1:5005` | `127.0.0.1:8083` | propostas e avisos de aceite/descarte |
| `emissor-de-credenciais` | `emissor_de_credenciais` | `val-3:5005` | `127.0.0.1:8084` | pedidos de credencial |

Todos usam o IPFS `http://ipfs:5001` da rede Docker externa `pistis-network_pistis` (ver `../network`).

## O que cruza papéis

A API entre serviços fica em `/poc-pistis/peer/...`, numa segunda porta (8090) que o compose não
publica: só os containers da rede interna a alcançam. Toda chamada exige o cabeçalho
`X-Pistis-Peer-Token` (comparado em tempo constante) e vem de endereço privado.

| Rota | Dono | Quem chama | Substitui |
|---|---|---|---|
| `GET state` | Loan Broker | todos | `state.json` compartilhado (domínios, Vault, LoanBroker, `rules.json`) |
| `POST credential-requests` | Emissor | Depositante, Tomador | `emissor_de_credenciais/pending.jsonl` |
| `POST challenges` | Loan Broker | Tomador | `request_challenge()` |
| `POST presentations` | Loan Broker | Tomador | `deliver_presentation()` |
| `POST proposals` | LB e Tomador | a outra parte | `proposals.jsonl` comum |
| `POST proposals/status` | LB e Tomador | a outra parte | aceite e descarte |

Cada lado guarda a própria cópia das propostas. Quem recebe uma proposta confere a assinatura e as
contas; um aviso de aceite só vale se o ledger confirmar o `LoanSet` validado com o Loan informado.

Sem `PISTIS_ROLE`, nada muda: um processo com todas as chaves e as trocas por arquivo.

## Implantar

```bash
# 1. Na raiz do projeto: segredos por papel em env/<papel>.env (600, fora do git; não imprime valores)
python deploy/services/split-env.py

# 2. Financiar as contas (a conta gênese fica no seu computador, não em um serviço)
PYTHONPATH=. python deploy/services/fund-accounts.py --amount 1000   # via túnel 127.0.0.1:5005

# 3. Copiar para a vps e subir
rsync -a --exclude .env --exclude 'deploy/services/env/' --exclude '.venv' --exclude '__pycache__' \
      --exclude 'tests/scenarios' --exclude evidence --exclude .git ./ vps:~/pistis-services/
ssh vps 'mkdir -p -m 700 ~/pistis-services/deploy/services/env'
scp -p deploy/services/env/*.env vps:~/pistis-services/deploy/services/env/
ssh vps 'cd ~/pistis-services/deploy/services && docker compose up -d --build'
```

Para usar a interface de um papel: `ssh -N -L 8081:127.0.0.1:8081 vps` e abrir
<http://127.0.0.1:8081/poc-pistis/>. Cada serviço mostra só a página do próprio papel; o Host aceito
vem de `PISTIS_ALLOWED_HOSTS`.

O estado de cada papel (estado, caixas, logs, downloads) fica no volume `/data` do serviço.
`docker compose down` preserva os volumes; `down -v` os apaga.

## Conferir a separação

```bash
for s in loan-broker depositante tomador emissor-de-credenciais; do
  docker exec pistis-svc-$s sh -c 'env | cut -d= -f1 | grep -E "SEED|KEY" | sort | tr "\n" " "'; echo
done
```
