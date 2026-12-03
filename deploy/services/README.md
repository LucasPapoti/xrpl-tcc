# Serviços Pistis por papel

Um container por papel, a mesma imagem para os cinco. Cada serviço guarda só a própria chave, fala
com o próprio nó da rede PoC e conversa com os outros papéis por HTTP. A interface fica no repositório
[pistis-frontend](https://github.com/brunolima2696/pistis-frontend) e chama a API de cada papel pelo
navegador.

| Serviço | `PISTIS_ROLE` | Nó (`PISTIS_JSON_RPC_URL`) | API no host | Recebe dos peers |
|---|---|---|---|---|
| `loan-broker` | `loan_broker` | `val-1:5005` (validador da vps) | `127.0.0.1:8081` | estado público, desafios, VPs, propostas |
| `depositante` | `depositante` | `obs:5005` (observador) | `127.0.0.1:8082` | — |
| `tomador` | `tomador` | `obs:5005` (observador) | `127.0.0.1:8083` | propostas e avisos de aceite/descarte |
| `emissor-de-credenciais` | `emissor_de_credenciais` | `obs:5005` (observador) | `127.0.0.1:8084` | pedidos de credencial |
| `verificador` | `verificador` | `obs:5005` (observador) | `127.0.0.1:8085` | desafios e VPs para atestação |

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

## API do navegador

| Papel | URL pública |
|---|---|
| Loan Broker | `https://loan-broker.76-13-164-141.sslip.io/poc-pistis/api/` |
| Depositante | `https://depositante.76-13-164-141.sslip.io/poc-pistis/api/` |
| Tomador | `https://tomador.76-13-164-141.sslip.io/poc-pistis/api/` |
| Emissor de Credenciais | `https://emissor-de-credenciais.76-13-164-141.sslip.io/poc-pistis/api/` |
| Verificador | `https://verificador.76-13-164-141.sslip.io/poc-pistis/api/` |

- `GET context?role=<papel>` e `POST <papel>/<operação>` (corpo JSON com valores em texto).
- A API é aberta: qualquer um com a URL opera a demo (XRP de teste, rede privada). Para exigir
  `Authorization: Bearer <token do papel>`, gere os arquivos com `split-env.py --api-tokens`.
- O navegador só é atendido a partir das origens de `PISTIS_CORS_ORIGINS`; chamadas sem `Origin` (curl) passam.
- `GET /poc-pistis/health` responde sem token, para monitoramento.

O `sslip.io` resolve `<nome>.76-13-164-141.sslip.io` para `76.13.164.141`. Quando um papel mudar de
máquina, só o nome muda.

## Atualizar a vps

```
merge no main ─▶ CI (.github/workflows/services-image.yml): testes + imagem no GHCR
                     ghcr.io/brunolima2696/pistis-services:main
quem quiser publicar ─▶ deploy.sh na vps: git pull --ff-only + docker compose pull + up -d
```

O deploy é manual: a demo só muda quando alguém roda o script. Espere o CI terminar e rode:

```bash
ssh vps ~/xrpl-tcc/deploy/services/deploy.sh
```

O script só recria os containers cuja imagem ou configuração mudou; sem mudança, não faz nada. O CI
não tem acesso à vps e nenhum segredo vai para o GitHub. Para fixar uma versão, ponha
`PISTIS_IMAGE_TAG=sha-<commit>` no `.env` de `deploy/services`.

## Instalar na vps (uma vez)

```bash
# 1. No seu computador, na raiz do projeto: segredos por papel em env/<papel>.env
#    (600, fora do git; mantém os tokens existentes e não imprime valores)
python deploy/services/split-env.py

# 2. Financiar as contas (a conta gênese fica no seu computador, não em um serviço)
PYTHONPATH=. python deploy/services/fund-accounts.py --amount 1000   # via túnel 127.0.0.1:5005

# 3. Clone na vps e segredos
ssh vps 'git clone https://github.com/brunolima2696/xrpl-tcc.git ~/xrpl-tcc && mkdir -p -m 700 ~/xrpl-tcc/deploy/services/env'
scp -p deploy/services/env/{loan_broker,depositante,tomador,emissor_de_credenciais,verificador}.env vps:~/xrpl-tcc/deploy/services/env/
ssh vps 'printf "PISTIS_CORS_ORIGINS=https://<site>.netlify.app\n" > ~/xrpl-tcc/deploy/services/.env'

# 4. Na vps: nginx e certificado (pede a senha do sudo)
cd ~/xrpl-tcc/deploy/services
sudo cp nginx/pistis-limits.conf /etc/nginx/conf.d/
sudo cp nginx/pistis-api.conf /etc/nginx/sites-available/pistis-api
sudo ln -s /etc/nginx/sites-available/pistis-api /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx --redirect $(for r in loan-broker depositante tomador emissor-de-credenciais verificador; do printf -- "-d %s.76-13-164-141.sslip.io " $r; done)

# 5. Primeira subida
~/xrpl-tcc/deploy/services/deploy.sh
```

O estado de cada papel (estado, caixas, logs, downloads) fica no volume `/data` do serviço.
`docker compose down` preserva os volumes; `down -v` os apaga.

## Conferir a separação

```bash
for s in loan-broker depositante tomador emissor-de-credenciais verificador; do
  docker exec pistis-svc-$s sh -c 'env | cut -d= -f1 | grep -E "SEED|KEY" | sort | tr "\n" " "'; echo
done
```
