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

DIDs (`did:xrpl:777:<conta>`) identificam os participantes e referenciam seus documentos públicos no IPFS. O Emissor emite uma VC de resultado assinada com Data Integrity `eddsa-jcs-2022` (W3C, Ed25519), cifrada para a chave X25519 do titular e publicada no IPFS, referenciada pela `Credential` no ledger. Antes de propor o `LoanSet`, o Loan Broker exige do Tomador uma VP assinada sobre um desafio próprio e verifica as duas provas, a `Credential` no ledger e o domínio do Vault. A avaliação de crédito em si é fictícia na PoC.

A aplicação organiza quatro papéis: Loan Broker, Depositante, Tomador e Emissor de Credenciais. Solicitações de credencial e propostas circulam localmente; emissão, aceite, depósitos e empréstimos são processados pelo ledger.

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
│   │   │   └── emissor_de_credenciais/ # Pedidos, Emissão e Revogação
│   │   ├── infrastructure/        # Configuração, assinatura, RPC, persistência e logs
│   │   └── web/                   # API HTTP do navegador e API entre serviços
│   └── xrpl/extensions/           # Campos de Pistis no codec do xrpl-py
├── tests/
│   ├── loan_broker/               # Scripts standalone do Loan Broker
│   ├── depositante/               # Scripts standalone do Depositante
│   ├── tomador/                   # Scripts standalone do Tomador
│   ├── emissor_de_credenciais/    # Scripts standalone do Emissor
│   └── utils/                     # RPC, assinatura, estado, regras e logs dos testes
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

As contas dos quatro papéis são **Ed25519** (seed `sEd...`), pois a chave da conta assina as VCs e VPs (`#key-1` do DID). Depositante e Tomador têm ainda uma chave **X25519** separada (`TOMADOR_ENCRYPTION_KEY`, `DEPOSITANTE_ENCRYPTION_KEY`), publicada em `keyAgreement` e usada só para decifrar a VC. Ao trocar uma conta, atualize o endereço do Emissor nos `rules.json` e republique os DIDs. `PISTIS_DID_NETWORK_ID` (padrão `777`) compõe o DID; `PISTIS_CHALLENGE_TTL` e `PISTIS_VERIFICATION_MAX_AGE` limitam, em segundos, a validade do desafio e da verificação da VP.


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

Com as quatro seeds configuradas no `.env`, execute:

```bash
make fund
```

O comando executa os quatro scripts de funding, transferindo **10.000 XRP** da genesis para cada papel. Aguarde `tesSUCCESS` em cada operação. Se as contas já estiverem financiadas, não é necessário repetir esta etapa, pois cada execução envia novamente o saldo.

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
| `logfile.jsonl` na pasta `data/<role>` de cada papel | Registros das operações da API ou dos testes |
| `data/http-logfile.jsonl` | Registros de acesso HTTP, também exibidos no terminal |
| `data/emissor_de_credenciais/upload/<pedido>.vp.json` | VP opcional associada ao pedido de credencial (caixa privada do Emissor) |
| `data/loan_broker/challenges.jsonl` | Desafios emitidos pelo Loan Broker (uso único, validade curta) |
| `data/loan_broker/presentations.jsonl` | VPs recebidas do Tomador |
| `data/loan_broker/verifications.jsonl` | Resultado de cada verificação (subscrição): conta, par, classe de risco, limite, prazo, horário e hash da VP |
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

`<papel>` é `loan-broker`, `depositante`, `tomador` ou `emissor-de-credenciais`. As operações de cada papel estão em `OPERATIONS`, em [`src/pistis/web/api.py`](src/pistis/web/api.py).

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

Após o funding, publique e registre os documentos. Os scripts `upload_did` geram o DID a partir da conta (`DID_FILE = None`); o do Emissor referencia a metodologia publicada antes. A publicação sobe primeiro as regras de emissão de cada tipo (`data/emissor_de_credenciais/regras/`) e grava os CIDs delas no catálogo; o DID aponta para o catálogo:

```bash
python -m tests.emissor_de_credenciais.upload_methodology
python -m tests.emissor_de_credenciais.upload_did
python -m tests.emissor_de_credenciais.did_set
python -m tests.depositante.upload_did
python -m tests.depositante.did_set
python -m tests.tomador.upload_did
python -m tests.tomador.did_set
python -m tests.depositante.consult_issuer
python -m tests.tomador.consult_issuer
```

Cada pasta também possui `consult_did`; `loan_broker` oferece `upload_did` e `did_set` opcionais. Depois configure os objetos:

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

Em `tests/emissor_de_credenciais/issue_credential.py`, defina `ROLE = "depositante"` (ou informe `REQUEST_ID`). A expiração, o limite recomendado e o prazo máximo valem, por padrão, os tetos do tipo na metodologia publicada (classe A: 1.000 XRP, 360 dias, validade de 90 dias; B: 500 XRP, 180 dias, 60 dias; C: 100 XRP, 90 dias, 30 dias; Depositante: validade de 180 dias) e não podem excedê-los. A classe de risco é sempre a do `CredentialType`:

```bash
python -m tests.emissor_de_credenciais.issue_credential
python -m tests.depositante.accept_credential
```

Altere para `ROLE = "tomador"` antes de executar:

```bash
python -m tests.emissor_de_credenciais.issue_credential
python -m tests.tomador.accept_credential
python -m tests.depositante.deposit
```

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

Os scripts usam os mesmos casos de uso DID/VC/VP da API, mas mantêm pedidos, desafios, VPs recebidas e propostas próprios em pastas de teste. A emissão gera uma VC de resultado cifrada no IPFS e sua `Credential` on-chain. Os domínios usam `LOAN_BROKER_TEST_RULES_PATH`.

### Operações adicionais

`python -m tests.<pasta>.<script>`:

| Pasta | Scripts |
|---|---|
| `loan_broker` | `consult_vault`, `set_borrower_domain`, `withdraw_cover`, `delete_loan_broker`, `delete_vault`, `delete_permissioned_domain` |
| `depositante` | `consult_vault`, `withdraw` |
| `emissor_de_credenciais` | `consult_credentials`, `revoke_credential` |

A retirada de cobertura e a exclusão de objetos dependem das obrigações existentes. Não execute outra operação da conta do Loan Broker entre `prepare_loan` e `sign_submit_loan`.

O prefixo de contraparte padrão é `53545800`. Se `fixCleanup3_4_0` estiver ativo, use `43505400` em `tests/tomador/sign_submit_loan.py` e em `PISTIS_COUNTERPARTY_PREFIX` para a API. A correção diferencia a assinatura principal da assinatura da contraparte, impedindo que uma seja reutilizada no papel da outra.

Os parâmetros de cada script ficam imediatamente após os imports. Contas e regras devem corresponder ao `.env`.

Os testes unitários das provas e da cifragem rodam offline:

```bash
python -m unittest discover -s tests/unit -t .
```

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
