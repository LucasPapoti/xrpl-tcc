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
- [🖥 Interface](#-interface)
- [🧪 Exemplos de Uso](#-exemplos-de-uso)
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
│   │   └── web/                   # API local, rotas, templates, CSS e JavaScript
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

As versões das bibliotecas Python estão fixadas em [requirements.txt](requirements.txt). A interface usa o servidor HTTP da biblioteca padrão, HTML, CSS e JavaScript; `requests` realiza as chamadas JSON-RPC e `python-dotenv` carrega o `.env`.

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


| Interface | Endereço |
|---|---|
| JSON-RPC público local | `http://127.0.0.1:5005` |
| JSON-RPC administrativo | `127.0.0.1:5006`, somente dentro do container |
| Interface Pistis | `http://localhost:8080/poc-pistis/`, com `GUI_PORT=8080` |
| API IPFS local | `http://127.0.0.1:5001`; não exposta na rede local |

## 2. Preparar e financiar as contas

Com as quatro seeds configuradas no `.env`, execute:

```bash
make fund
```

O comando executa os quatro scripts de funding, transferindo **10.000 XRP** da genesis para cada papel. Aguarde `tesSUCCESS` em cada operação. Se as contas já estiverem financiadas, não é necessário repetir esta etapa, pois cada execução envia novamente o saldo.

## 3. Iniciar a interface

```bash
make run
```

Abra <http://localhost:8080/poc-pistis/>. A porta vem de `GUI_PORT`; para substituí-la, use `make run PORT=<numero_da_porta>`. A interface permanece em primeiro plano e é encerrada com `Ctrl+C`.

As seeds permanecem no servidor local. Os papéis representam contas configuradas, não sessões autenticadas de usuários. 

Para rodar um serviço por papel, cada um só com a própria chave e trocando mensagens por HTTP, defina `PISTIS_ROLE`; a implantação em containers está em [`deploy/services/README.md`](deploy/services/README.md).

## Persistência

Os volumes nomeados `xrpl-local_xrpld-data` e `xrpl-local_xrpld-logs` preservam o ledger e os logs do nó entre execuções. `make stop` e `make down` mantêm esses volumes.

O volume `xrpl-local_ipfs-data` preserva documentos e pins do Kubo. Ele opera offline, sem gateway público ou serviços externos; um CID ausente precisa ser publicado neste nó. `IPFS_API` configura a conexão da aplicação, não a porta publicada no Compose.


| Arquivo | Conteúdo |
|---|---|
| `data/state.json` | IDs usados pela interface, conforme `STATE_FILE_PATH` |
| `data/proposals.jsonl` | Propostas abertas, aceitas e descartadas |
| `data/emissor_de_credenciais/pending.jsonl` | Pedidos de credencial e situação da emissão |
| `logfile.jsonl` na pasta `data/<role>` de cada papel | Registros das operações da interface ou dos testes |
| `src/pistis/web/logfile.jsonl` | Registros de acesso HTTP, também exibidos no terminal |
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

# 🖥 Interface

A página inicial permite escolher o papel. Todas as áreas oferecem **Atualizar contexto** para recarregar IDs e regras. Ao abrir **Logs**, o `logfile.jsonl` da interface é carregado automaticamente para o papel atual. Na aba **DID**, cada botão abre uma janela com os campos específicos; use **Confirmar** para executar ou **Fechar** para sair sem executar.

| Página | Função |
|---|---|
| **Visão geral** | Acesso às áreas dos quatro papéis. |
| **Visão do Fluxo** | Exibe os quatro diagramas do fluxo pela interface. |
| **Documentação** | Exibe o README do projeto. |

## DID  e Identidade

**Upload DID** gera o documento DID a partir da conta do papel (ou valida um JSON enviado), publica-o no IPFS e salva sua URI, preenchida automaticamente ao abrir **XRPL DIDSet**, que registra a referência no ledger. **Consultar DID** lê o objeto e o documento no IPFS; **Baixar DID** salva uma cópia local e oferece download pelo navegador. **Consultar e baixar DID e metodologia do Emissor** resolve o serviço de metodologia publicado no DID. `Data` e `DIDDocument` aceitam conteúdo UTF-8 opcional. Prefira preencher apenas `URI = ipfs://<CID>`; cada campo admite 256 bytes, convertidos para hexadecimal pela aplicação. Ao menos um deve ser preenchido. Cada role possui um exemplo de documento DID em `data/<role>`.

O documento gerado usa `@context` `["https://www.w3.org/ns/did/v1", "https://w3id.org/security/multikey/v1"]` e um `verificationMethod` `#key-1` do tipo `Multikey`, com `publicKeyMultibase` = `z` + base58btc(`0xed01` + chave pública Ed25519 da conta), referenciado em `authentication` e `assertionMethod`. Depositante e Tomador têm também `#key-x25519` (prefixo `0xec01`) em `keyAgreement`; o Emissor, o `service` de metodologia. Na resolução, a aplicação confere que `#key-1` deriva o endereço da conta do DID.

## Loan Broker

Rota: `/poc-pistis/loan-broker`.

| Tela | Operações |
|---|---|
| **DID** | Publicar e registrar seu DID; consultar e baixar DIDs e a metodologia do Emissor. |
| **Política** | Adicionar/remover emissores, editar os tipos de Depositantes e Tomadores e salvar o `rules.json` da aplicação. |
| **Domínios** | Criar o domínio do Depositante ou do Tomador, escolhendo na janela de seleção de 1 a 10 pares emissor/tipo do catálogo. |
| **Vault** | Criar o Vault privado com `DomainID`, `BorrowerDomainID` e limite em XRP. |
| **Loan Broker** | Registrar o Loan Broker associado ao Vault e definir seu limite total de crédito. |
| **Cobertura** | Depositar ou retirar cobertura de primeiras perdas. |
| **Subscrição** | **Gerar desafio** para o Tomador; em **Verificações recebidas**, listar as VPs recebidas e verificar a selecionada. |
| **Originação** | Criar e assinar uma proposta; consultar propostas recebidas/enviadas, aceitar uma recebida ou descartar uma enviada. |
| **Consulta** | Consultar os objetos Vault e Domain no ledger. |
| **Exclusão** | Excluir Loan Broker, Vault ou domínio selecionado. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

Em **Criar Proposta**, informe os IDs, a contraparte, o valor, as parcelas, o intervalo em `DD:HH:MM` (dias, horas e minutos) e os juros. O intervalo é convertido automaticamente para segundos. O primeiro clique abre o formulário; **Preparar e assinar proposta** registra a proposta local. Em **Consultar Propostas**, a contraparte revisa os termos e aceita, adicionando sua assinatura e submetendo `LoanSet`.

Cada conta pode iniciar uma proposta pendente por vez. Não execute outras transações dessa conta, inclusive por scripts, até o aceite ou descarte: a assinatura depende de sua sequência.

Salvar `rules.json` altera o catálogo local, não as regras dos domínios já criados.

A verificação da VP exige, todas: prova `eddsa-jcs-2022` da VP pela chave de `authentication` do DID do Tomador; desafio emitido por este Loan Broker, não usado e não expirado (é consumido); `domain` igual ao DID do Loan Broker; prova da VC pela `assertionMethod` do DID do Emissor; `credentialSubject.id` igual ao `holder`; `validFrom ≤ agora ≤ validUntil`; `Credential` aceita e não expirada no ledger com o mesmo titular, Emissor e `CredentialType`; e o par (Emissor, `CredentialType`) entre os aceitos pelo domínio `BorrowerDomainID` do Vault. Criar ou aceitar proposta é recusado sem verificação válida recente do Tomador, ou se o principal exceder `recommendedLimit` ou o prazo (parcelas × intervalo) exceder `maxTermDays`.

## Depositante

Rota: `/poc-pistis/depositante`.

| Tela | Operações |
|---|---|
| **DID** | Publicar e registrar seu DID; consultar e baixar DIDs e a metodologia do Emissor. |
| **Solicitar Credencial** | Selecionar Emissor e tipo; opcionalmente anexar uma VP JSON e registrar o pedido local no `pending.jsonl` do Emissor. |
| **Credenciais Pendentes** | Listar credenciais emitidas para a conta, ainda não aceitas e não expiradas; selecionar e aceitar uma delas ou usar **Baixar VC cifrada**. |
| **Verificar Credenciais** | Listar as credenciais aceitas e não expiradas; selecionar uma e usar **Baixar VC cifrada** para recuperar o envelope sem decifrá-lo. |
| **Depósito** | Informar `VaultID` e valor em XRP; submeter `VaultDeposit`. |
| **Saque** | Informar `VaultID` e valor em XRP; submeter `VaultWithdraw`. |
| **Consultar Vault** | Resolver as regras dos dois domínios associados ao Vault no ledger. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

O exemplo de DID do Depositante fica em `data/depositante/`; os scripts standalone usam uma cópia independente em `tests/data/depositante/`, com sufixo `.test.json`.

A VP ao Emissor é opcional e serve só de evidência para a avaliação dele. A emissão e o aceite no ledger são operações separadas.

## Tomador

Rota: `/poc-pistis/tomador`.

| Tela | Operações |
|---|---|
| **DID** | Publicar e registrar seu DID; consultar e baixar DIDs e a metodologia do Emissor. |
| **Solicitar Credencial** | Selecionar Emissor e tipo; opcionalmente anexar uma VP JSON e registrar o pedido local no `pending.jsonl` do Emissor. |
| **Credenciais Pendentes** | Listar credenciais emitidas para a conta, ainda não aceitas e não expiradas; selecionar e aceitar uma delas ou usar **Baixar VC cifrada**. |
| **Verificar Credenciais** | Listar as credenciais aceitas e não expiradas; selecionar uma e usar **Baixar VC cifrada** para recuperar o envelope sem decifrá-lo. |
| **Apresentar Credencial** | Decifrar a VC da `Credential` com a chave X25519, montar a VP com o desafio do Loan Broker (`domain` = DID do Loan Broker), assiná-la e entregá-la. |
| **Originação** | Criar proposta para o Loan Broker ou consultar e aceitar uma proposta recebida; descartar uma proposta enviada. |
| **Pagamento** | Informar `LoanID` e valor em XRP; submeter `LoanPay`. |
| **Consultar Empréstimo** | Consultar o Loan, seus campos de credenciamento e o estado após pagamento. |
| **Consultar Vault** | Consultar as regras de credenciamento associadas ao Vault. |
| **Encerramento** | Excluir o objeto Loan quitado com `LoanDelete`. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

O exemplo de DID do Tomador fica em `data/tomador/`; os scripts standalone usam uma cópia independente em `tests/data/tomador/`, com sufixo `.test.json`.

A VP ao Emissor é opcional. A VP que importa é a entregue ao Loan Broker em **Apresentar Credencial**; por ora a entrega usa a caixa local do Loan Broker (`data/loan_broker/presentations.jsonl`).

Em **Criar Proposta**, informe os IDs, a contraparte, o valor, as parcelas, o intervalo em `DD:HH:MM` (dias, horas e minutos) e os juros. O intervalo é convertido automaticamente para segundos. O primeiro clique abre o formulário; **Preparar e assinar proposta** registra a proposta local. Em **Consultar Propostas**, a contraparte revisa os termos e aceita, adicionando sua assinatura e submetendo `LoanSet`.

Cada conta pode iniciar uma proposta pendente por vez. Não execute outras transações dessa conta, inclusive por scripts, até o aceite ou descarte: a assinatura depende de sua sequência.

## Emissor de Credenciais

Rota: `/poc-pistis/emissor-de-credenciais`.

| Tela | Operações |
|---|---|
| **DID** | Publicar a metodologia e seu DID no IPFS, registrar a URI com **XRPL DIDSet**, consultar e baixar DIDs. |
| **Verificar Pedidos** | Listar pedidos pendentes destinados à conta do Emissor; selecionar um, consultar a VP ao lado, usar **Baixar VP** ou usar o pedido na emissão. |
| **Emitir Credencial** | Conferir o pedido selecionado, informar a expiração (obrigatória para Tomador) e, para Tomador, a avaliação fictícia (classe de risco, limite recomendado em XRP, prazo máximo, data); emitir `CredentialCreate`. |
| **Revogação** | Informar papel, conta e tipo; excluir a credencial com `CredentialDelete`. |
| **Consulta** | Filtrar por Depositante ou Tomador e listar as credenciais emitidas para esse papel. |
| **Logs** | Carregar os registros das operações deste papel na interface. |


**Publicar metodologia** envia o JSON ao IPFS. Faça isso antes de **Upload DID**: o DID gerado referencia a metodologia salva no estado (num JSON enviado, o placeholder `CID_METODOLOGIA` é substituído). Os exemplos estão em `data/emissor_de_credenciais/`; os scripts standalone usam cópias independentes em `tests/data/emissor_de_credenciais/`, com sufixo `.test.json`.

**Baixar VP** salva a VP opcional do pedido em `data/emissor_de_credenciais/download/<conta>-<pedido>.vp.json` e oferece download pelo navegador. Ela permanece local, não é publicada no IPFS nem enviada ao Loan Broker, e não é verificada.

Ao emitir, a aplicação gera a VC de resultado: `PistisCreditEligibilityCredential` para o Tomador (`credentialSubject` com `id`, `credentialType`, `riskClass`, `recommendedLimit` em XRP, `maxTermDays`, `methodology` e `assessmentDate`) ou `PistisDepositorCredential` para o Depositante (só `credentialType`); `validUntil` é a `Expiration` da `Credential`. A VC é assinada com Data Integrity `eddsa-jcs-2022` (JCS, RFC 8785; SHA-256; Ed25519; `proofValue` em multibase base58btc), pela `assertionMethod` `#key-1` do Emissor, e cifrada com sealed box da libsodium (X25519-XSalsa20-Poly1305) para a chave `keyAgreement` do titular. Somente o envelope `{"type": "PistisEncryptedVC", "version": 3, ...}` é publicado no IPFS; `CredentialCreate.URI` recebe essa referência. A implementação reproduz o vetor de teste `eddsa-jcs-2022` da recomendação W3C (`tests/unit`).

O pedido de credencial é local; a emissão cria o objeto no ledger, e o titular ainda precisa aceitá-lo. A expiração opcional é escolhida por data e hora no fuso local do navegador e convertida automaticamente para o formato XRPL. Deixar o campo vazio emite a credencial de Depositante sem expiração; a do Tomador exige expiração.

[⬆ Voltar ao topo](#topo)

---

# 🧪 Exemplos de Uso

## Fluxo pela interface

O fluxo é dividido em quatro etapas, documentadas pelos diagramas em `docs/diagrams`:

[1. Configuração de Identidade;](docs/diagrams/configuracao-identidade.mermaid)

[2. Configuração do Lending Protocol;](docs/diagrams/configuracao-lending-protocol.mermaid)

[3. Autorização e Consulta do Depositante;](docs/diagrams/autorizacao-consulta-depositante.mermaid)

[4. Autorização do Tomador e Ciclo do Empréstimo.](docs/diagrams/autorizacao-tomador-ciclo-emprestimo.mermaid)


## Roteiro de execução

Com XRPL e IPFS saudáveis (`make status`), as quatro contas financiadas (`make fund`) e a interface em execução (`make run`):

### 1. Configuração de Identidade

1.1. **Emissor → DID → Publicar metodologia:** selecione `data/emissor_de_credenciais/metodologia-emissor-de-credenciais.json` e publique no IPFS. Confira o CID retornado.

1.2. **Emissor → DID → Upload DID:** deixe o arquivo vazio para gerar o DID a partir da conta; ele referencia a metodologia publicada. Depois clique em **XRPL DIDSet**, mantendo a URI retornada. Os campos `Data` e `DIDDocument` podem ficar vazios.

1.3. **Depositante e Tomador → DID:** cada papel usa **Upload DID** sem arquivo (o DID é gerado com a chave da conta e a chave X25519 do `.env`) e executa **XRPL DIDSet** com a URI preenchida.

1.4. **Depositante e Tomador → DID:** clique em **Consultar e baixar DID e metodologia do Emissor** para conferir o catálogo de metodologias do Emissor.

### 2. Configuração do Lending Protocol

2.1. **Loan Broker → Política:** confira o endereço do Emissor e defina as políticas de acesso: `PISTIS:DEPOSITOR:v1` para Depositantes e `PISTIS:CREDIT-ELIG:B:v1` para Tomadores; salve as regras.

2.2. **Domínios:** crie o domínio do Depositante selecionando suas regras; repita para o domínio do Tomador.

2.3. **Vault:** confira os IDs preenchidos e crie o Vault privado.

2.4. **Loan Broker:** registre o Loan Broker; em **Cobertura**, deposite o valor da cobertura inicial: **1.000 XRP**.

### 3. Autorização e Consulta do Depositante

3.1. **Depositante → Consultar Vault:** confira as regras dos domínios associados.

3.2. **Depositante → Solicitar Credencial:** selecione o tipo aceito pelo domínio; a VP é opcional.

3.3. **Emissor → Verificar Pedidos:** selecione o pedido do Depositante. Use o pedido na emissão e, em **Emitir Credencial**, defina expiração e emita. A aplicação publica a VC de resultado cifrada no IPFS e registra sua URI na Credential emitida.

3.4. **Depositante → Credenciais Pendentes:** selecione e aceite sua credencial. Em **Verificar Credenciais**, selecione-a e use **Baixar VC cifrada** para baixar a VC de resultado associada, em `data/depositante/download`

3.5. **Depositante → Depósito:** Defina **Valor do depósito (XRP)** e deposite a liquidez no Vault.

### 4. Autorização do Tomador e Ciclo do Empréstimo

4.1. **Tomador → Consultar Vault:** confira as regras dos domínios associados.

4.2. **Tomador → Solicitar Credencial:** selecione o tipo aceito pelo domínio; a VP é opcional.

4.3. **Emissor → Verificar Pedidos:** selecione o pedido do Tomador. Use o pedido na emissão e, em **Emitir Credencial**, defina a expiração e a avaliação (padrão: limite de 500 XRP, 360 dias) e emita. A aplicação publica a VC de resultado cifrada no IPFS e registra sua URI na Credencial emitida.

4.4. **Tomador → Credenciais Pendentes:** selecione e aceite sua credencial. Em **Verificar Credenciais**, selecione-a e use **Baixar VC cifrada** para baixar a VC de resultado associada, em `data/tomador/download`.

4.5. **Loan Broker → Subscrição → Gerar desafio.** Em seguida, **Tomador → Apresentar Credencial** (campos vazios usam a primeira `Credential` com URI e o último desafio aberto). Por fim, **Loan Broker → Subscrição → Verificações recebidas**: selecione a VP e verifique.

4.6. **Loan Broker → Originação → Criar Proposta:** defina o **Valor do empréstimo (XRP)**, **Número de parcelas**, **Intervalo entre parcelas (DIAS:HORAS:MINUTOS)** e **Juros (%)**; prepare e assine.

4.7. **Tomador → Originação → Consultar Propostas:** selecione a proposta recebida, revise os termos e aceite.

4.8. **Tomador → Consultar Empréstimo:** confira o Loan criado. Os campos `CredentialIssuer` e `CredentialType` são visíveis no objeto.

4.9. **Tomador → Pagamento:** pague o empréstimo. Consulte novamente para conferir a quitação.

4.10. **Tomador → Encerramento:** exclua o Loan quitado.


Aguarde `tesSUCCESS` nas transações. Pedidos e preparação de propostas são locais; consultas não criam transações. Os logs ficam disponíveis na aba **Logs** de cada papel.

Para testar a outra direção, o **Tomador** cria a proposta e o **Loan Broker** a consulta e aceita; o aceite também exige a verificação da VP. O pagamento continua sendo responsabilidade do Tomador.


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

Após o funding, publique e registre os documentos. Os scripts `upload_did` geram o DID a partir da conta (`DID_FILE = None`); o do Emissor referencia a metodologia publicada antes:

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

Em `tests/emissor_de_credenciais/issue_credential.py`, defina `ROLE = "depositante"` (ou informe `REQUEST_ID`). A expiração padrão é de 180 dias; a avaliação fictícia do Tomador fica em `RISK_CLASS`, `RECOMMENDED_LIMIT`, `MAX_TERM_DAYS` e `ASSESSMENT_DATE`:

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

Apresente a credencial ao Loan Broker, prepare, submeta, pague e encerre. `prepare_loan` e o aceite pelo Tomador passam pelos casos de uso da interface: sem verificação válida da VP, ou com principal ou prazo acima da VC, a proposta é recusada.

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

Os scripts usam os mesmos casos de uso DID/VC/VP da interface, mas mantêm pedidos, desafios, VPs recebidas e propostas próprios em pastas de teste. A emissão gera uma VC de resultado cifrada no IPFS e sua `Credential` on-chain. Os domínios usam `LOAN_BROKER_TEST_RULES_PATH`.

### Operações adicionais

`python -m tests.<pasta>.<script>`:

| Pasta | Scripts |
|---|---|
| `loan_broker` | `consult_vault`, `set_borrower_domain`, `withdraw_cover`, `delete_loan_broker`, `delete_vault`, `delete_permissioned_domain` |
| `depositante` | `consult_vault`, `withdraw` |
| `emissor_de_credenciais` | `consult_credentials`, `revoke_credential` |

A retirada de cobertura e a exclusão de objetos dependem das obrigações existentes. Não execute outra operação da conta do Loan Broker entre `prepare_loan` e `sign_submit_loan`.

O prefixo de contraparte padrão é `53545800`. Se `fixCleanup3_4_0` estiver ativo, use `43505400` em `tests/tomador/sign_submit_loan.py` e em `PISTIS_COUNTERPARTY_PREFIX` para a interface. A correção diferencia a assinatura principal da assinatura da contraparte, impedindo que uma seja reutilizada no papel da outra.

Os parâmetros de cada script ficam imediatamente após os imports. Contas e regras devem corresponder ao `.env`.

Os testes unitários das provas e da cifragem rodam offline:

```bash
python -m unittest discover -s tests/unit -t .
```

[⬆ Voltar ao topo](#topo)

---

# 🧹 Limpeza

Encerre a interface com `Ctrl+C` antes de limpar o ambiente. Os comandos abaixo atuam sobre os containers.

| Comando | Efeito |
|---|---|
| `make stop` | Apenas **para** os containers. Preserva containers, volumes, imagem e arquivos locais. |
| `make down` | **Remove** containers e redes; preserva volumes, imagem e arquivos locais. |
| `make reset` | **Remove** containers, volumes e dados locais de execução. Preserva a imagem e exige confirmação `RESET`. |
| `make purge` | Executa o **reset** e **também remove** as referências das imagens XRPL e Kubo. Exige confirmação `PURGE`. |

Após `stop` ou `down`, use `make up` para retomar a chain com o mesmo ledger e `make run` para iniciar a interface. Não é necessário financiar novamente contas que mantêm saldo.

`reset` e `purge` apagam os estados da aplicação e dos testes, os pedidos de credencial, as propostas, as transações parcialmente assinadas e os logs locais, incluindo os acessos HTTP. Respeitam os caminhos configurados no `.env` e preservam `.env`, `rules.json`, `.venv` e código-fonte. **Não há backup dos dados removidos.** Após a limpeza, execute `make up`, `make fund` e refaça a configuração pela interface.

A limpeza também remove o volume IPFS, os anexos de VP e os downloads JSON nas pastas de cada papel, tanto da interface quanto dos testes. Preserva os documentos de exemplo em `data/` e suas cópias `.test.json` em `tests/data/`. Cópias salvas fora do projeto pelo navegador não são removidas.


[⬆ Voltar ao topo](#topo)

---

# 📄 Código-fonte

- [Projeto Pistis / xrpl-tcc](https://github.com/brunolima2696/xrpl-tcc)
- [Fork do rippled / xrpl-module](https://github.com/brunolima2696/xrpl-module)

[⬆ Voltar ao topo](#topo)
