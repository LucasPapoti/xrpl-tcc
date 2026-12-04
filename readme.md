<div align="center" id="topo">

# <code><strong>PoC Pistis <br> XRP Ledger · Lending Protocol</strong></code>

![Python](https://img.shields.io/badge/Python-3.13-blue?style=for-the-badge&logo=python)
![Docker Compose](https://img.shields.io/badge/Docker_Compose-v2-2496ED?style=for-the-badge&logo=docker)
![xrpl-py](https://img.shields.io/badge/xrpl--py-5.0.0-23292F?style=for-the-badge)
![GNU Make](https://img.shields.io/badge/GNU_Make-build_tool-6D00CC?style=for-the-badge&logo=gnu)
![XRP Ledger](https://img.shields.io/badge/XRP_Ledger-PistisLending-23292F?style=for-the-badge&logo=xrp)
![IPFS Kubo](https://img.shields.io/badge/IPFS_Kubo-0.40.1-65C2CB?style=for-the-badge&logo=ipfs)
![Status](https://img.shields.io/badge/Status-PoC_local-yellow?style=for-the-badge)

</div>

Implementação local da Prova de Conceito (PoC) do Pistis. 

Protótipo com Vault privado e políticas independentes para Depositantes e Tomadores. A extensão `PistisLending` associa `BorrowerDomainID` ao Vault, valida o credenciamento do Tomador em `LoanSet` e registra `CredentialIssuer` e `CredentialType` no Loan. 

DIDs (`did:xrpl:777:<conta>`) identificam os participantes e referenciam seus documentos públicos no IPFS. O Emissor de Credenciais avalia e emite só a VC de resultado, assinada com Data Integrity `eddsa-jcs-2022` (W3C, Ed25519), cifrada para a chave X25519 do titular, publicada no IPFS e entregue ao titular; ele não envia transações de credencial. Cada VC traz um `credentialStatus` na lista de revogação do Emissor (W3C Bitstring Status List), publicada no IPFS e apontada pelo DID do Emissor no ledger: revogar a VC atualiza o DID (`DIDSet`).

O Verificador recebe a VC numa VP, confere as provas, o status, a própria política (pares Emissor–tipo aceitos) e os tetos da metodologia do Emissor e, então, emite a `Credential` XLS-70. A `URI` dessa `Credential` aponta para um recibo de atestação assinado pelo Verificador, com o `id` e o hash da VC verificada. Os Permissioned Domains listam o Verificador como emissor on-chain. Antes de propor o `LoanSet`, o Loan Broker exige do Tomador uma VP assinada sobre um desafio próprio e confere as provas, o status da VC, a `Credential` do Verificador no domínio do Vault e se o recibo atesta exatamente a VC apresentada. A avaliação de crédito em si é fictícia na PoC.

A aplicação organiza cinco papéis: Loan Broker, Depositante, Tomador, Emissor de Credenciais e Verificador. Pedidos de credencial, VCs, VPs e propostas circulam fora do ledger; atestação, aceite, depósitos e empréstimos são processados pelo ledger.

---

# 📑 Índice

- [📁 Estrutura do Projeto](#-estrutura-do-projeto)
- [🧬 Dependências do Projeto](#-dependências-do-projeto)
- [🚀 Instalação](#-instalação)
- [▶ Como Executar](#-como-executar)
- [🔌 API](#-api)
- [🔬 Testes Standalone](#-testes-standalone)
- [🧹 Limpeza](#-limpeza)
- [📄 Código-fonte](#-código-fonte)

---

# 📁 Estrutura do Projeto

```text
xrpl-tcc/
├── docker/                        # Execução de XRPL e IPFS por imagens prontas
│   ├── compose.yaml               # Nó XRPL, avanço dos ledgers e Kubo local
│   ├── xrpld.cfg                  # Portas, persistência e amendments locais
│   └── ipfs-init.sh               # Configuração local do Kubo
├── ipfs/                          # Utilitários de upload/download de documentos JSON
├── data/                          # Arquivos de estado, logs, DIDs, VCs e VPs
├── src/
│   ├── pistis/
│   │   ├── application/           # Operações por papel
│   │   │   ├── loan_broker/       # Políticas, Domínios, Vault e Originação
│   │   │   ├── depositante/         # Credenciamento e Liquidez
│   │   │   ├── tomador/          # Credenciamento, Originação e Pagamento
│   │   │   ├── emissor_de_credenciais/ # Pedidos, Emissão de VCs e Revogação na lista de status
│   │   │   └── verificador/       # Verificação da VC, Atestação on-chain e Sincronização
│   │   ├── infrastructure/        # Configuração, assinatura, RPC, persistência e logs
│   │   └── web/                   # API HTTP do navegador e API entre serviços
│   └── xrpl/extensions/           # Campos de Pistis no codec do xrpl-py
├── tests/
│   ├── loan_broker/               # Scripts standalone do Loan Broker
│   ├── depositante/               # Scripts standalone do Depositante
│   ├── tomador/                   # Scripts standalone do Tomador
│   ├── emissor_de_credenciais/    # Scripts standalone do Emissor
│   ├── verificador/               # Scripts standalone do Verificador
│   ├── fluxo/                     # Fluxo ponta a ponta do Verificador no nó local
│   ├── unit/                      # Testes unitários offline
│   └── utils/                     # RPC, assinatura, estado, regras e logs dos testes
├── docs/                          # Diagramas de sequência e plano do Verificador
├── scripts/project.py             # Rotinas auxiliares de orquestração do Makefile
├── Makefile                       # Preparação, execução e limpeza do ambiente
└── requirements.txt               # Dependências Python
```


[⬆ Voltar ao topo](#topo)

---

# 🧬 Dependências do projeto

| Dependência | Uso |
|---|---|
| [xrpl-module](https://github.com/brunolima2696/xrpl-module) | Fork do `rippled` com a extensão `PistisLending` |
| [Python 3.13](https://www.python.org/) | Execução da aplicação e dos testes da PoC. |
| [IPFS Kubo](https://github.com/ipfs/kubo) | Armazenamento local de documentos, executado via Docker. |

As versões das bibliotecas Python estão fixadas em [requirements.txt](requirements.txt). A API usa o servidor HTTP da biblioteca padrão; `requests` realiza as chamadas JSON-RPC e `python-dotenv` carrega o `.env`.

PyNaCl (libsodium) implementa as assinaturas Ed25519 das provas `eddsa-jcs-2022` e a cifragem das VCs (sealed box X25519); `base58` codifica as chaves Multikey e o `proofValue` em multibase base58btc.

O Compose em `docker/` baixa uma imagem publicada pelo build do GitHub Actions no GHCR. Não é necessário compilar o `rippled` localmente. 

As extensões são documentadas no [repositório do fork](https://github.com/brunolima2696/xrpl-module).

[⬆ Voltar ao topo](#topo)

---

# 🚀 Instalação

## Pré-requisitos

- Docker com Docker Compose v2. No Windows, Docker Desktop com containers Linux.
- Python 3.13, utilizado na validação do protótipo.
- Git; os comandos abaixo usam Bash, inclusive Git Bash no Windows.
- GNU Make 4.4.1, para executar os comandos abaixo.

## Clonar e instalar

```bash
git clone https://github.com/brunolima2696/xrpl-tcc
cd xrpl-tcc
make env
```

`make env` cria a `.venv`, instala as dependências e copia `.env.example` para `.env` caso o arquivo ainda não exista. Um `.env` existente é preservado. Os comandos do Makefile utilizam o Python da `.venv`.

O desenvolvimento e o build do protocolo ficam no repositório externo `xrpl-module`; este projeto usa apenas a imagem pronta.

## Configurar o .env

Preencha o `.env` criado por `make env` na raiz. O `.env.example` não traz seeds nem chaves: o repositório é público. Os comandos para gerar contas e chaves de cifragem estão no próprio `.env.example`.

As contas dos cinco papéis são **Ed25519** (seed `sEd...`), pois a chave da conta assina as VCs, as VPs, a lista de status e os recibos de atestação (`#key-1` do DID). Depositante e Tomador têm ainda uma chave **X25519** separada (`TOMADOR_ENCRYPTION_KEY`, `DEPOSITANTE_ENCRYPTION_KEY`), publicada em `keyAgreement` e usada só para decifrar a VC.

Duas políticas ligam os papéis. O `rules.json` do Loan Broker (`LOAN_BROKER_RULES_PATH`) lista, para cada papel, o **Verificador** e os tipos aceitos, pois é ele o emissor on-chain dos domínios. A política do Verificador (`VERIFICADOR_POLICY_PATH`, padrão `data/verificador/politica.json`; nos scripts, `VERIFICADOR_TEST_POLICY_PATH`) lista os Emissores de Credenciais e os tipos cujas VCs ele atesta:

```json
{"version": 1, "accepted": [{"issuer": "<Emissor>", "credentialTypes": ["PISTIS:DEPOSITOR:v1", "PISTIS:CREDIT-ELIG:B:v1"]}]}
```

Ao trocar uma conta, atualize o endereço do Verificador nos `rules.json`, o do Emissor nas políticas do Verificador e republique os DIDs. Os `rules.json` e `politica.json` do repositório ainda trazem o Emissor da implantação (`r4MjPAk…`); o endereço do Verificador da implantação ainda não existe, então ajuste os arquivos às contas do seu `.env` antes de criar domínios. `PISTIS_DID_NETWORK_ID` (padrão `777`) compõe o DID; `PISTIS_CHALLENGE_TTL` e `PISTIS_VERIFICATION_MAX_AGE` limitam, em segundos, a validade do desafio e da verificação da VP.


Os caminhos relativos partem da raiz do projeto. As portas do nó são definidas no Compose e no `xrpld.cfg`. Mudar somente o `.env` não altera essas portas.

[⬆ Voltar ao topo](#topo)

---

# ▶ Como Executar

Execute os comandos a partir da raiz `xrpl-tcc`.

## Comandos disponíveis

```bash
make help
```

O Makefile chama `scripts/project.py`, que organiza as operações Python e Docker Compose. A parada e a limpeza são descritas em [Limpeza](#-limpeza).

## 1. Iniciar a chain


```bash
make up
```

Com o Docker em execução, `make up` inicia XRPL e IPFS e aguarda os serviços ficarem saudáveis. Imagens ausentes são baixadas: XRPL do GHCR e Kubo do Docker Hub. Imagens já disponíveis são reutilizadas. Não há compilação local. `make status` mostra também containers parados.

Para apenas baixar a imagem antecipadamente, sem iniciar serviços, use `make pull`.

| Serviço | Função |
|---|---|
| `xrpld-local` | Executa o nó standalone com a extensão Pistis |
| `xrpld-ledger-closer` | Fecha os ledgers automaticamente, permitindo validar as transações |
| `pistis-ipfs` | Kubo v0.40.1 offline, para documentos públicos e VCs de resultado cifradas |

Confira o nó:

```bash
docker exec xrpld-local /usr/local/bin/xrpld \
  server_info --conf=/etc/xrpld/xrpld.cfg
```

Aguarde o estado `full` e os três serviços em execução. A seção `[features]` de `docker/xrpld.cfg` inclui `DID`, `PistisLending` e suas dependências. O entrypoint já está incluído na imagem; não é necessário um Dockerfile local.


| Serviço | Endereço |
|---|---|
| JSON-RPC público local | `http://127.0.0.1:5005` |
| JSON-RPC administrativo | `127.0.0.1:5006`, somente dentro do container |
| API Pistis | `http://localhost:8080/poc-pistis/api/`, com `PISTIS_API_PORT=8080` |
| API IPFS local | `http://127.0.0.1:5001`; não exposta na rede local |

## 2. Preparar e financiar as contas

Com as cinco seeds configuradas no `.env`, execute:

```bash
make fund
```

O comando executa os cinco scripts de funding, transferindo **10.000 XRP** da genesis para cada papel. Aguarde `tesSUCCESS` em cada operação. Se as contas já estiverem financiadas, não é necessário repetir esta etapa, pois cada execução envia novamente o saldo.

## 3. Iniciar a API

```bash
make run
```

A API fica em <http://localhost:8080/poc-pistis/api/>. A porta vem de `PISTIS_API_PORT`; para substituí-la, use `make run PORT=<numero_da_porta>`. O processo permanece em primeiro plano e é encerrado com `Ctrl+C`. Para usar a interface, rode o [pistis-frontend](https://github.com/brunolima2696/pistis-frontend) apontando para essa URL e inclua a origem dele em `PISTIS_CORS_ORIGINS`.

As seeds permanecem no servidor local. Os papéis representam contas configuradas, não sessões autenticadas de usuários. 

Para rodar um serviço por papel, cada um só com a própria chave e trocando mensagens por HTTP, defina `PISTIS_ROLE`; a implantação em containers está em [`deploy/services/README.md`](deploy/services/README.md).

## Persistência

Os volumes nomeados `xrpl-local_xrpld-data` e `xrpl-local_xrpld-logs` preservam o ledger e os logs do nó entre execuções. `make stop` e `make down` mantêm esses volumes.

O volume `xrpl-local_ipfs-data` preserva documentos e pins do Kubo. Ele opera offline, sem gateway público ou serviços externos; um CID ausente precisa ser publicado neste nó. `IPFS_API` configura a conexão da aplicação, não a porta publicada no Compose.


| Arquivo | Conteúdo |
|---|---|
| `data/state.json` | IDs usados pela API, conforme `STATE_FILE_PATH` |
| `data/proposals.jsonl` | Propostas abertas, aceitas e descartadas |
| `data/emissor_de_credenciais/pending.jsonl` | Pedidos de credencial e situação da emissão |
| `data/emissor_de_credenciais/issued.jsonl` | VCs emitidas pelo Emissor, com o índice na lista de status e a situação (ativa ou revogada) |
| `data/<titular>/vcs.jsonl` | VCs entregues pelo Emissor ao Depositante ou ao Tomador (URI do envelope cifrado, tipo e validade) |
| `data/verificador/politica.json` | Pares (Emissor, `CredentialType`) aceitos pelo Verificador, conforme `VERIFICADOR_POLICY_PATH` |
| `data/verificador/challenges.jsonl`, `presentations.jsonl`, `verifications.jsonl` | Desafios, VPs recebidas dos titulares e resultado de cada verificação do Verificador |
| `data/verificador/attestations.jsonl` | Atestações: titular, tipo, VC, recibo, hash do `CredentialCreate` e situação (ativa, substituída, revogada, expirada) |
| `logfile.jsonl` na pasta `data/<role>` de cada papel | Registros das operações da API ou dos testes |
| `data/http-logfile.jsonl` | Registros de acesso HTTP, também exibidos no terminal |
| `data/emissor_de_credenciais/upload/<pedido>.vp.json` | VP opcional associada ao pedido de credencial (caixa privada do Emissor) |
| `data/loan_broker/challenges.jsonl` | Desafios emitidos pelo Loan Broker (uso único, validade curta) |
| `data/loan_broker/presentations.jsonl` | VPs recebidas do Tomador |
| `data/loan_broker/verifications.jsonl` | Resultado de cada verificação (subscrição): conta, Emissor da VC, Verificador atestante, recibo, classe de risco, limite, prazo, horário e hash da VP |
| `data/<papel>/download/*.json` | Cópias locais de DIDs, metodologias e VPs, baixados via IPFS conforme o papel |
| `tests/data/state.json` | IDs dos scripts standalone, conforme `STATE_TEST_FILE_PATH` |
| `tests/data/proposals.jsonl` | Propostas `LoanSet` parcialmente assinadas pelos scripts (ao lado de `STATE_TEST_FILE_PATH`) |
| `tests/data/emissor_de_credenciais/pending.jsonl` | Pedidos independentes dos scripts standalone |

Esses arquivos são gerados durante o uso. Preservar os volumes do Docker não substitui a preservação dos arquivos locais de estado, pedidos e propostas.

[⬆ Voltar ao topo](#topo)

---

# 🔌 API

A interface fica no repositório [pistis-frontend](https://github.com/brunolima2696/pistis-frontend). Este projeto expõe a API que ela chama:

| Rota | Função |
|---|---|
| `GET /poc-pistis/api/context?role=<papel>` | Contas, estado público (domínios, Vault, LoanBroker), políticas, regras e identidade do papel |
| `POST /poc-pistis/api/<papel>/<operação>` | Executa uma operação do papel; corpo JSON com valores em texto; resposta `{"result": …}` ou `{"error": …}` |
| `GET /poc-pistis/health` | Verificação de vida, sem autenticação |

`<papel>` é `loan-broker`, `depositante`, `tomador`, `emissor-de-credenciais` ou `verificador`. As operações de cada papel estão em `OPERATIONS`, em [`src/pistis/web/api.py`](src/pistis/web/api.py). As ligadas ao Verificador:

| Papel | Operação | Função |
|---|---|---|
| `emissor-de-credenciais` | `publish_status_list` | Publica a lista de status no IPFS; se o DID já existe, republica-o e envia `DIDSet` |
| `emissor-de-credenciais` | `issue_credential` | Emite a VC (com `credentialStatus`) e a entrega ao titular, sem transação; a reemissão para o mesmo titular e tipo revoga a VC anterior |
| `emissor-de-credenciais` | `revoke_credential` | Liga o bit da VC (`vc_id`, ou papel, tipo e conta) e atualiza o DID |
| `emissor-de-credenciais` | `consult_credentials` | VCs emitidas para um papel, com a situação de cada uma |
| `depositante`, `tomador` | `list_vcs` | VCs recebidas do Emissor |
| `depositante`, `tomador` | `request_attestation` | Pede desafio ao Verificador e entrega a VP com a VC escolhida (`vc_id`; padrão: a mais recente) |
| `depositante`, `tomador` | `accept_credential` | `CredentialAccept`; o emissor padrão é o Verificador |
| `tomador` | `present_credential` | VP ao Loan Broker com a VC escolhida (`vc_id`) |
| `verificador` | `issue_challenge`, `list_presentations` | Desafio para um titular (`holder_address`) e VPs recebidas |
| `verificador` | `verify_and_attest` | Verifica a VP (`presentation_id`; padrão: a mais recente pendente) e emite a `Credential` com `URI` = recibo; com outra VC do mesmo titular e tipo, substitui a `Credential` (`CredentialDelete` + `CredentialCreate`) |
| `verificador` | `list_attestations`, `consult_policy`, `publish_policy` | Atestações registradas, política em uso e sua publicação (serviço `#politica` do DID) |
| `verificador` | `sync_attestations` | Relê o status e a validade de cada atestação ativa e dá `CredentialDelete` nas VCs revogadas ou expiradas |
| `verificador` | `revoke_attestation` | `CredentialDelete` de uma atestação (`attestation_id`, ou `subject_address` e `credential_type`) |

| Variável | Uso |
|---|---|
| `PISTIS_CORS_ORIGINS` | Origens do front aceitas pelo navegador (ex.: `http://localhost:5173`) |
| `PISTIS_API_TOKEN` | Opcional: quando definido, a API exige `Authorization: Bearer <token>` |
| `PISTIS_ALLOWED_HOSTS` | Hosts aceitos além de `127.0.0.1` e `localhost` na porta da API |

A implantação na vps, com HTTPS e atualização automática a partir do `main`, está em [`deploy/services/README.md`](deploy/services/README.md).

[⬆ Voltar ao topo](#topo)

---

# 🔬 Testes Standalone

## 1. Fluxo manual sobre a chain local

Os scripts de `tests/` executam uma operação por módulo, sem depender da interface. Parâmetros ficam após os imports; `None` usa `.env`, regras e estado dos testes. Valores monetários dos scripts são em **drops**: `1000000` equivale a 1 XRP.

Para executar esses módulos diretamente com `python`, ative a `.venv` preparada por `make env`:

```bash
# Git Bash no Windows
source .venv/Scripts/activate

# Linux/macOS
source .venv/bin/activate
```

Após o funding, publique e registre os documentos. Os scripts `upload_did` geram o DID a partir da conta (`DID_FILE = None`); o do Emissor referencia a metodologia e a lista de status publicadas antes. A publicação da metodologia sobe primeiro as regras de emissão de cada tipo (`data/emissor_de_credenciais/regras/`) e grava os CIDs delas no catálogo; o DID aponta para o catálogo e para a lista de status (serviço `#status-list`). O DID do Verificador publica a chave que assina os recibos de atestação e aponta para a política publicada antes (serviço `#politica`):

```bash
python -m tests.emissor_de_credenciais.upload_methodology
python -m tests.emissor_de_credenciais.publish_status_list
python -m tests.emissor_de_credenciais.upload_did
python -m tests.emissor_de_credenciais.did_set
python -m tests.verificador.publish_policy
python -m tests.verificador.upload_did
python -m tests.verificador.did_set
python -m tests.depositante.upload_did
python -m tests.depositante.did_set
python -m tests.tomador.upload_did
python -m tests.tomador.did_set
python -m tests.depositante.consult_issuer
python -m tests.tomador.consult_issuer
```

Cada pasta também possui `consult_did`; `loan_broker` oferece `upload_did` e `did_set` opcionais. Depois configure os objetos; os domínios usam os pares de `LOAN_BROKER_TEST_RULES_PATH`, que devem listar o Verificador:

```bash
python -m tests.loan_broker.create_depositor_domain
python -m tests.loan_broker.create_borrower_domain
python -m tests.loan_broker.create_private_vault
python -m tests.loan_broker.set_loan_broker
python -m tests.loan_broker.deposit_cover
```

Solicite as credenciais (a VP ao Emissor é opcional, `VP_FILE = None`) e examine os pedidos:

```bash
python -m tests.depositante.request_credential
python -m tests.tomador.request_credential
python -m tests.emissor_de_credenciais.list_requests
```

Em `tests/emissor_de_credenciais/issue_credential.py`, defina `ROLE = "depositante"` (ou informe `REQUEST_ID`). A expiração, o limite recomendado e o prazo máximo valem, por padrão, os tetos do tipo na metodologia publicada (classe A: 1.000 XRP, 360 dias, validade de 90 dias; B: 500 XRP, 180 dias, 60 dias; C: 100 XRP, 90 dias, 30 dias; Depositante: validade de 180 dias) e não podem excedê-los. A classe de risco é sempre a do `CredentialType`. A emissão não gera transação: a VC cifrada vai para o IPFS e para o registro do titular (`list_vcs`). O titular a apresenta ao Verificador, que a atesta no ledger, e aceita a `Credential`:

```bash
python -m tests.emissor_de_credenciais.issue_credential
python -m tests.depositante.list_vcs
python -m tests.depositante.request_attestation
python -m tests.verificador.verify_and_attest
python -m tests.depositante.accept_credential
python -m tests.depositante.deposit
```

Altere para `ROLE = "tomador"` antes de executar:

```bash
python -m tests.emissor_de_credenciais.issue_credential
python -m tests.tomador.request_attestation
python -m tests.verificador.verify_and_attest
python -m tests.tomador.accept_credential
```

`request_attestation`, `present_credential` e `download_vc` usam a VC mais recente; para outra, informe `VC_ID` (o `id` mostrado por `list_vcs`). O `verify_and_attest` recusa a VC revogada, de Emissor fora da política ou acima dos tetos da metodologia.

Apresente a credencial ao Loan Broker, prepare, submeta, pague e encerre. `prepare_loan` e o aceite pelo Tomador passam pelos casos de uso da API: sem verificação válida da VP, ou com principal ou prazo acima da VC, a proposta é recusada.

```bash
python -m tests.loan_broker.issue_challenge
python -m tests.tomador.present_credential
python -m tests.loan_broker.verify_presentation
python -m tests.loan_broker.prepare_loan
python -m tests.tomador.sign_submit_loan
python -m tests.tomador.consult_loan
python -m tests.tomador.pay_loan
python -m tests.tomador.consult_loan
python -m tests.tomador.delete_loan
```

O empréstimo padrão é de **100 XRP**, em uma parcela, sem juros ou taxas contratuais; taxas de transação do ledger continuam sendo cobradas. A liquidez permanece no Vault.

Os scripts usam os mesmos casos de uso DID/VC/VP da API, mas mantêm pedidos, VCs recebidas, desafios, VPs, atestações e propostas próprios em pastas de teste. Os domínios usam `LOAN_BROKER_TEST_RULES_PATH` e o Verificador, `VERIFICADOR_TEST_POLICY_PATH`.

Para revogar, o Emissor liga o bit da VC na lista de status (e atualiza o DID); o Verificador, ao sincronizar, apaga a `Credential` correspondente:

```bash
python -m tests.emissor_de_credenciais.consult_credentials
python -m tests.emissor_de_credenciais.revoke_credential
python -m tests.verificador.sync_attestations
python -m tests.verificador.list_attestations
```

### Operações adicionais

`python -m tests.<pasta>.<script>`:

| Pasta | Scripts |
|---|---|
| `loan_broker` | `consult_vault`, `set_borrower_domain`, `withdraw_cover`, `delete_loan_broker`, `delete_vault`, `delete_permissioned_domain` |
| `depositante` | `consult_vault`, `withdraw` |
| `emissor_de_credenciais` | `publish_status_list`, `consult_credentials`, `revoke_credential` |
| `verificador` | `issue_challenge`, `list_presentations`, `list_attestations`, `revoke_attestation`, `consult_policy`, `publish_policy` |
| `depositante`, `tomador` | `list_vcs`, `download_vc` |

A retirada de cobertura e a exclusão de objetos dependem das obrigações existentes. Não execute outra operação da conta do Loan Broker entre `prepare_loan` e `sign_submit_loan`.

O prefixo de contraparte padrão é `53545800`. Se `fixCleanup3_4_0` estiver ativo, use `43505400` em `tests/tomador/sign_submit_loan.py` e em `PISTIS_COUNTERPARTY_PREFIX` para a API. A correção diferencia a assinatura principal da assinatura da contraparte, impedindo que uma seja reutilizada no papel da outra.

Os parâmetros de cada script ficam imediatamente após os imports. Contas e regras devem corresponder ao `.env`.

Os testes unitários das provas, da cifragem, da lista de status, dos recibos e do Verificador rodam offline:

```bash
python -m unittest discover -s tests/unit -t .
```

## 2. Fluxo ponta a ponta do Verificador

`tests/fluxo/verificador.py` percorre o modelo inteiro no nó local, chamando as operações da API (`src.pistis.web.api.execute`). Com o nó e o IPFS no ar, na raiz do projeto (Git Bash):

```bash
PYTHONPATH=. .venv/Scripts/python.exe -m tests.fluxo.verificador
```

O script cria em memória contas Ed25519 novas para os cinco papéis e chaves X25519 para os titulares; do `.env` usa só `GENESIS_SEED`, para financiar as contas. Estado, logs, `rules.json` (com o Verificador da execução) e `politica.json` (com o Emissor da execução) ficam num diretório temporário, apagado ao fim de uma execução sem falhas (`PISTIS_KEEP_TMP=1` o preserva). Seeds e chaves privadas não vão para disco nem para a saída.

| Cenário | Resultado esperado |
|---|---|
| S1 preparação | Metodologia, lista de status, DIDs, domínios com o Verificador, Vault privado, LoanBroker e cobertura |
| S2 Depositante | VC → atestação → `Credential` com `Issuer` = Verificador e `URI` = recibo da VC → aceite → `VaultDeposit` |
| S3 Tomador | VC → atestação → aceite → VP ao Loan Broker → `LoanSet` (Loan com `CredentialIssuer` = Verificador) → `LoanPay` → `LoanDelete` |
| S4 rebaixamento | Reemissão com limite menor revoga a VC antiga; Verificador e Loan Broker recusam a antiga; a nova substitui a `Credential`; proposta acima do novo limite recusada |
| S5 revogação | `revoke_credential` → `sync_attestations` apaga a `Credential` → `LoanSet` montado sem o gate off-chain recusado pelo ledger (`tecNO_PERMISSION`) |
| S6 Emissor fora da política | O Verificador recusa a VC de um segundo Emissor |
| S7 `Credential` de quem não está no domínio | `Credential` emitida direto pelo Emissor e aceita; `LoanSet` sem o gate recusado pelo ledger (`tecNO_PERMISSION`) |

O script imprime uma linha `PASS`/`FAIL` por verificação, termina com código diferente de zero se algo falhar e grava as evidências em `evidence/verificador/<AAAAMMDD-HHMM>/` (um JSON por cenário, com hashes, resultados e verificações, e `summary.md`). Builds do fork anteriores à retirada do `VaultID` do `LoanSet` ainda exigem o campo; o S1 identifica a variante do nó e, nesse caso, o teste acrescenta o `VaultID` a cada `LoanSet` antes da primeira assinatura (registrado nas observações).

[⬆ Voltar ao topo](#topo)

---

# 🧹 Limpeza

Encerre a API com `Ctrl+C` antes de limpar o ambiente. Os comandos abaixo atuam sobre os containers.

| Comando | Efeito |
|---|---|
| `make stop` | Apenas **para** os containers. Preserva containers, volumes, imagem e arquivos locais. |
| `make down` | **Remove** containers e redes; preserva volumes, imagem e arquivos locais. |
| `make reset` | **Remove** containers, volumes e dados locais de execução. Preserva a imagem e exige confirmação `RESET`. |
| `make purge` | Executa o **reset** e **também remove** as referências das imagens XRPL e Kubo. Exige confirmação `PURGE`. |

Após `stop` ou `down`, use `make up` para retomar a chain com o mesmo ledger e `make run` para iniciar a API. Não é necessário financiar novamente contas que mantêm saldo.

`reset` e `purge` apagam os estados da aplicação e dos testes, os pedidos de credencial, as propostas, as transações parcialmente assinadas e os logs locais, incluindo os acessos HTTP. Respeitam os caminhos configurados no `.env` e preservam `.env`, `rules.json`, `.venv` e código-fonte. **Não há backup dos dados removidos.** Após a limpeza, execute `make up`, `make fund` e refaça a configuração pela API (ou pelo front).

A limpeza também remove o volume IPFS, os anexos de VP e os downloads JSON nas pastas de cada papel, tanto da API quanto dos testes. Preserva os documentos de exemplo em `data/` e suas cópias `.test.json` em `tests/data/`. Cópias salvas fora do projeto pelo navegador não são removidas.


[⬆ Voltar ao topo](#topo)

---

# 📄 Código-fonte

- [Projeto Pistis / xrpl-tcc](https://github.com/brunolima2696/xrpl-tcc)
- [Fork do rippled / xrpl-module](https://github.com/brunolima2696/xrpl-module)

[⬆ Voltar ao topo](#topo)
