<div align="center" id="topo">

# <code><strong>PoC Pistis <br> XRP Ledger · Lending Protocol</strong></code>

![Python](https://img.shields.io/badge/Python-3.13-blue?style=for-the-badge&logo=python)
![Docker Compose](https://img.shields.io/badge/Docker_Compose-v2-2496ED?style=for-the-badge&logo=docker)
![xrpl-py](https://img.shields.io/badge/xrpl--py-5.0.0-23292F?style=for-the-badge)
![Status](https://img.shields.io/badge/Status-PoC_local-yellow?style=for-the-badge)

</div>

Implementação local da Prova de Conceito (PoC) do Pistis. 

Protótipo com Vault privado e políticas independentes para Depositantes e Tomadores. A extensão `PistisLending` associa `BorrowerDomainID` ao Vault, valida o credenciamento do Tomador em `LoanSet` e registra `CredentialIssuer` e `CredentialType` no Loan.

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
- [📄 Código-fonte](#-código-fonte)

---

# 📁 Estrutura do Projeto

```text
xrpl-tcc/
├── docker/                        # Execução da chain pela imagem pronta do GHCR
│   ├── compose.yaml               # Nó XRPL e avanço automático dos ledgers
│   └── xrpld.cfg                  # Portas, persistência e amendments locais
├── src/
│   ├── pistis/
│   │   ├── application/           # Operações por papel
│   │   │   ├── loan_broker/       # Políticas, domínios, Vault e originação
│   │   │   ├── depositor/         # Credenciamento e liquidez
│   │   │   ├── borrower/          # Credenciamento, originação e pagamento
│   │   │   └── credential_issuer/ # Pedidos, emissão e revogação
│   │   ├── infrastructure/        # Configuração, assinatura, RPC, persistência e logs
│   │   └── web/                   # API local, rotas, templates, CSS e JavaScript
│   └── xrpl/extensions/           # Campos de Pistis no codec do xrpl-py
├── tests/
│   ├── loan_broker/               # Scripts standalone do Loan Broker
│   ├── depositante/               # Scripts standalone do Depositante
│   ├── tomador/                   # Scripts standalone do Tomador
│   ├── emissor_de_credenciais/    # Scripts standalone do Emissor
│   ├── utils/                     # RPC, assinatura, estado, regras e logs dos testes
│   └── integration/               # Verificações offline e teste de navegador
└── requirements.txt               # Dependências Python
```


[⬆ Voltar ao topo](#topo)

---

# 🧬 Dependências do projeto

| Dependência | Uso |
|---|---|
| [xrpl-module](https://github.com/brunolima2696/xrpl-module) | Fork do `rippled` com a extensão `PistisLending` |
| [Python 3.13](https://www.python.org/) | Execução da aplicação e dos testes da PoC. |

As versões das bibliotecas Python estão fixadas em [requirements.txt](requirements.txt). A interface usa o servidor HTTP da biblioteca padrão, HTML, CSS e JavaScript; `requests` realiza as chamadas JSON-RPC e `python-dotenv` carrega o `.env`.

O Compose em `docker/` baixa uma imagem publicada pelo build do GitHub Actions no GHCR. Não é necessário compilar o `rippled` localmente. 

As extensões são documentadas no [repositório do fork](https://github.com/brunolima2696/xrpl-module).

[⬆ Voltar ao topo](#topo)

---

# 🚀 Instalação

## Pré-requisitos

- Docker com Docker Compose v2; no Windows, Docker Desktop com containers Linux.
- Python 3.13, utilizado na validação do protótipo.
- Git; os comandos abaixo usam Bash, inclusive Git Bash no Windows.

## Clonar e instalar

```bash
git clone https://github.com/brunolima2696/xrpl-tcc
cd xrpl-tcc
python -m venv .venv
```

Ative o ambiente:

```bash
# Git Bash no Windows
source .venv/Scripts/activate

# Linux/macOS
source .venv/bin/activate
```

```bash
python -m pip install -r requirements.txt
```

O desenvolvimento e o build do protocolo ficam no repositório externo `xrpl-module`; este projeto usa apenas a imagem pronta.

## Configurar o .env

Crie ou ajuste o `.env` na raiz. O projeto disponibiliza um conjunto de contas para cada role, já configurado no `.env.example`. 

```bash
cp .env.example .env
```

Não use as contas disponibilizadas pelo projeto em redes públicas.


Os caminhos relativos partem da raiz do projeto. As portas do nó são definidas no Compose e no `xrpld.cfg`. Mudar somente o `.env` não altera essas portas.

### Perfis de rede (`PISTIS_NETWORK`)

O mesmo código (aplicação, `tests/` e `tests/cenarios/`) roda em quatro ambientes trocando só `PISTIS_NETWORK` (padrão `local`); a tabela está em `src/pistis/infrastructure/config/networks.py`:

| Perfil | RPC padrão | Contas | Codec | Prefixo da contraparte | Lending |
|---|---|---|---|---|---|
| `local` | `127.0.0.1:5005` | gênese | campos Pistis | `.env` (`53545800`) | sim |
| `privada` | `127.0.0.1:5301` (v1) | gênese (rede isolada) | campos Pistis | `.env.privada` (`53545800`) | sim |
| `testnet` | `127.0.0.1:5105` (T1) | financiadora + faucet (desligado) | oficial | `feature` (`43505400`) | `feature` (inativo) |
| `devnet` | `127.0.0.1:5205` (D1) | financiadora + faucet (desligado) | oficial | `feature` (`43505400`) | `feature` (ativo) |

- Carga: variáveis do processo > `.env.<rede>` > `.env` > padrão do perfil. Fora do perfil `local`, as chaves de rede do `.env` (URL, prefixo, `PISTIS_NETWORK_ID`...) não valem; nos perfis públicos, as seeds do `.env` também não (são do *standalone*): cada rede pública tem o próprio `.env.testnet`/`.env.devnet` (ignorados pelo git), com `PISTIS_FUNDER_SEED`.
- Ao conectar, o perfil é conferido com o nó (`server_info.network_id`) e, nas redes públicas, o `feature` decide o prefixo da assinatura de contraparte, o *lending* e o DID. Os campos Pistis (`BorrowerDomainID`, `CredentialIssuer`) só entram no codec em `local`/`privada`; nas redes públicas eles colidem com campos oficiais do 3.5 (`ProposalID`, `SigningFor`), ver `python -m tests.redes.check_definitions`.
- `LastLedgerSequence`: `local` +1000 (como antes), demais +20 (`PISTIS_LLS_MARGIN`); o `LoanSet` preparado pelo Loan Broker para o Tomador contra-assinar depois usa +1000 em todos os perfis (`PISTIS_LOANSET_LLS_MARGIN`; ~1 h com ledgers de 3–4 s), e o `prepare_loan` mostra o ledger-limite. Nos perfis com consenso a espera pela validação vai até o ledger validado passar o LLS (teto `PISTIS_WAIT_MAX_S`, 900 s), para o desfecho sair validada/expirada, e não "tempo esgotado"; taxa: `base_fee` em `local`/`privada`, `open_ledger_fee` com teto `PISTIS_FEE_CAP_DROPS` (1000) nas públicas. Espera pela validação por WebSocket (`PISTIS_WS_URL`, `subscribe accounts`) com *fallback* para *polling* de `tx` (`PISTIS_WAIT=auto|ws|poll`); os nós L e P não têm `[port_ws]` e usam *polling*.
- Redes públicas: **nenhuma submissão** sem `PISTIS_PUBLIC_SUBMIT=1`; faucet só com `PISTIS_FAUCET=1` **e** `PISTIS_PUBLIC_SUBMIT=1` (cria contas públicas e permanentes). As duas variáveis valem só no ambiente do processo (linha de comando de cada execução autorizada); se estiverem num `.env`/`.env.<rede>`, são ignoradas.
- Antes do primeiro `submit`, o nó contatado é conferido (`server_info.network_id`, com cache por URL): o `network_id` tem de bater com o perfil, `local`/`privada` recusam um nó com `network_id` 0/1/2 (mainnet, testnet, devnet), e `local` (nó sem `[network_id]`) só aceita host de loopback.
- Prefixo da contraparte: `privada` também consulta o `feature` (há votação real de amendments); a bateria e o *smoke* abortam se o prefixo detectado diferir do configurado (ajustar `PISTIS_COUNTERPARTY_PREFIX` no `.env.privada`).
- Estado por rede: fora do `local`, o fluxo manual usa `tests/state.<rede>.json`, `tests/pending_loan_set.<rede>.json`, `tests/vp*.<rede>.json`, `tests/<papel>/logfile.<rede>.jsonl` e `tests/loan_broker/rules.<rede>.json` (a criar com os emissores daquela rede); a aplicação usa `src/pistis/application/redes/<rede>/`. Os arquivos do `local` não mudam. Nos perfis públicos, `*_ADDRESS`/`*_PUBLIC_KEY` do `.env` também são ignorados.
- Na bateria sem a extensão `PistisLending` (devnet), só a linha de base `BL-*` e o `P04` rodam; os demais cenários saem `nao_aplicavel`.
- Um perfil por processo: `PROFILE`/`JSON_RPC_URL` são lidos na importação; trocar `PISTIS_NETWORK` no meio do processo só é feito nos testes, que recarregam o perfil.
- Exemplos: `PISTIS_NETWORK=privada python -m tests.redes.smoke_perfil` (fluxo do readme na rede privada) e `PISTIS_NETWORK=local python -m tests.cenarios.run`.

[⬆ Voltar ao topo](#topo)

---

# ▶ Como Executar

Execute os comandos a partir da raiz `xrpl-tcc`.

## 1. Iniciar a chain


```bash
docker compose -f docker/compose.yaml up -d --no-build
docker compose -f docker/compose.yaml ps
```

| Serviço | Função |
|---|---|
| `xrpld-local` | Executa o nó standalone com a extensão Pistis |
| `xrpld-ledger-closer` | Fecha os ledgers automaticamente, permitindo validar as transações |

Confira o nó:

```bash
docker exec xrpld-local /usr/local/bin/xrpld \
  server_info --conf=/etc/xrpld/xrpld.cfg
```

Aguarde o estado `full` e os dois serviços em execução. A seção `[features]` de `docker/xrpld.cfg` habilita localmente `PistisLending` e suas dependências, e também o `DID` (XLS-40), para `DIDSet`/`DIDDelete` (sem ele, essas transações dão `temDISABLED`). Os `[features]` entram como *presets* das regras, então o RPC `feature` continua mostrando `enabled:false`; um volume já existente passa a aceitar o `DID` só com o reinício do nó, sem apagar o ledger. O entrypoint já está incluído na imagem; não é necessário um Dockerfile local.


| Interface | Endereço |
|---|---|
| JSON-RPC público local | `http://127.0.0.1:5005` |
| JSON-RPC administrativo | `127.0.0.1:5006`, somente dentro do container |
| Interface Pistis | `http://localhost:8080/poc-pistis/`, com `GUI_PORT=8080` |

## 2. Preparar e financiar as contas

Com as quatro seeds configuradas no `.env`, execute:

```bash
python -m tests.loan_broker.fund_account
python -m tests.emissor_de_credenciais.fund_account
python -m tests.depositante.fund_account
python -m tests.tomador.fund_account
```

Cada script transfere **10.000 XRP** da genesis para o respectivo papel. Aguarde `tesSUCCESS` em cada operação. Se as contas já estiverem financiadas, repetir esta etapa envia novamente o saldo.

## 3. Iniciar a interface

```bash
python -m src.pistis.web.app
```

Abra <http://localhost:8080/poc-pistis/>. A porta vem de `GUI_PORT` e pode ser substituída com a flag `--port <numero_da_porta>`.

As seeds permanecem no servidor local. Os papéis representam contas configuradas, não sessões autenticadas de usuários. 

## Encerrar e persistir

Encerre a interface com `Ctrl+C`. Para parar a chain:

```bash
docker compose -f docker/compose.yaml down
```

Os volumes nomeados `xrpl-local_xrpld-data` e `xrpl-local_xrpld-logs` preservam o ledger e os logs do nó. Não use `down -v` para uma parada comum.

| Arquivo | Conteúdo |
|---|---|
| `src/pistis/application/state.json` | IDs usados pela interface, conforme `STATE_FILE_PATH` |
| `proposals.jsonl`, ao lado do estado da aplicação | Propostas abertas, aceitas e descartadas |
| `src/pistis/application/credential_issuer/pending.jsonl` | Pedidos de credencial e situação da emissão |
| `tests/state.json` | IDs dos scripts standalone, conforme `STATE_TEST_FILE_PATH` |
| `tests/pending_loan_set.json` | `LoanSet` parcialmente assinado pelos scripts |
| `logfile.jsonl` em cada pasta de papel | Registros das operações da interface ou dos testes |

Esses arquivos são gerados durante o uso. Preservar os volumes do Docker não substitui a preservação dos arquivos locais de estado, pedidos e propostas.

[⬆ Voltar ao topo](#topo)

---

# 🖥 Interface

A página inicial permite escolher o papel. Todas as áreas oferecem **Atualizar contexto** para recarregar IDs e regras. Ao abrir **Logs**, o `logfile.jsonl` da interface é carregado automaticamente para o papel atual.

## Páginas gerais

| Página | Função |
|---|---|
| **Visão geral** | Acesso às áreas dos quatro papéis. |
| **Visão do Fluxo** | Exibe os três diagramas do fluxo pela interface. |
| **Documentação** | Exibe o README do projeto. |


## Loan Broker

Rota: `/poc-pistis/loan-broker`.

| Tela | Operações |
|---|---|
| **Política** | Adicionar/remover emissores, editar os tipos de Depositantes e Tomadores e salvar o `rules.json` da aplicação. |
| **Domínios** | Criar o domínio do Depositante ou do Tomador, escolhendo na janela de seleção de 1 a 10 pares emissor/tipo do catálogo. |
| **Vault** | Criar o Vault privado com `DomainID`, `BorrowerDomainID` e limite em XRP. |
| **Loan Broker** | Registrar o Loan Broker associado ao Vault e definir seu limite total de crédito. |
| **Cobertura** | Depositar ou retirar cobertura de primeiras perdas. |
| **Originação** | Criar e assinar uma proposta; consultar propostas recebidas/enviadas, aceitar uma recebida ou descartar uma enviada. |
| **Consulta** | Consultar os objetos Vault e Domain no ledger. |
| **Exclusão** | Excluir Loan Broker, Vault ou domínio selecionado. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

Salvar `rules.json` altera o catálogo local, não as regras dos domínios já criados.

## Depositante

Rota: `/poc-pistis/depositor`.

| Tela | Operações |
|---|---|
| **Solicitar Credencial** | Informar Emissor e tipo; registrar um pedido local no `pending.jsonl` do Emissor. |
| **Credenciais Pendentes** | Listar credenciais emitidas para a conta, ainda não aceitas e não expiradas; selecionar e aceitar uma delas. |
| **Verificar Credenciais** | Listar as credenciais aceitas e não expiradas da conta no ledger. |
| **Depósito** | Informar `VaultID` e valor em XRP; submeter `VaultDeposit`. |
| **Saque** | Informar `VaultID` e valor em XRP; submeter `VaultWithdraw`. |
| **Consultar Vault** | Resolver as regras dos dois domínios associados ao Vault no ledger. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

## Tomador

Rota: `/poc-pistis/borrower`.

| Tela | Operações |
|---|---|
| **Solicitar Credencial** | Solicitar uma credencial específica a um Emissor. |
| **Credenciais Pendentes** | Selecionar e aceitar uma credencial emitida para a conta. |
| **Verificar Credenciais** | Listar as credenciais aceitas e não expiradas. |
| **Originação** | Criar proposta para o Loan Broker ou consultar e aceitar uma proposta recebida; descartar uma proposta enviada. |
| **Pagamento** | Informar `LoanID` e valor em XRP; submeter `LoanPay`. |
| **Consultar Empréstimo** | Consultar o Loan, seus campos de credenciamento e o estado após pagamento. |
| **Consultar Vault** | Consultar as regras de credenciamento associadas ao Vault. |
| **Encerramento** | Excluir o objeto Loan quitado com `LoanDelete`. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

Em **Criar Proposta**, informe os IDs, a contraparte, o valor, as parcelas, o intervalo em `DD:HH:MM` (dias, horas e minutos) e os juros. O intervalo é convertido automaticamente para segundos. O primeiro clique abre o formulário; **Preparar e assinar proposta** registra a proposta local. Em **Consultar Propostas**, a contraparte revisa os termos e aceita, adicionando sua assinatura e submetendo `LoanSet`.

Cada conta pode iniciar uma proposta pendente por vez. Não execute outras transações dessa conta, inclusive por scripts, até o aceite ou descarte: a assinatura depende de sua sequência.

## Emissor de Credenciais

Rota: `/poc-pistis/credential-issuer`.

| Tela | Operações |
|---|---|
| **Verificar Pedidos** | Listar pedidos pendentes destinados à conta do Emissor e selecionar um para emissão. |
| **Emitir Credencial** | Conferir o pedido selecionado, informar expiração opcional e emitir `CredentialCreate`; após sucesso, marcar o pedido como `issued`. |
| **Revogação** | Informar papel, conta e tipo; excluir a credencial com `CredentialDelete`. |
| **Consulta** | Filtrar por Depositante ou Tomador e listar as credenciais emitidas para esse papel. |
| **Logs** | Carregar os registros das operações deste papel na interface. |

O pedido de credencial é local; a emissão cria o objeto no ledger, e o titular ainda precisa aceitá-lo. A expiração opcional é escolhida por data e hora no fuso local do navegador e convertida automaticamente para o formato XRPL. Deixar o campo vazio emite a credencial sem expiração.

[⬆ Voltar ao topo](#topo)

---

# 🧪 Exemplos de Uso

## Fluxo pela interface

O fluxo compreende as três etapas do protocolo, documentadas pelos diagramas em `docs/diagrams`:


[1. Configuração do Lending Protocol;](docs/diagrams/configuracao-lending-protocol.mermaid)

[2. Autorização e Consulta do Depositante;](docs/diagrams/autorizacao-consulta-depositante.mermaid)

[3. Autorização do Tomador e Ciclo do Empréstimo.](docs/diagrams/autorizacao-tomador-ciclo-emprestimo.mermaid)


## Roteiro de execução

Com a chain iniciada e as quatro contas financiadas:

1. **Loan Broker → Política:** confira o endereço do Emissor e mantenha um tipo para cada papel; salve as regras.
2. **Domínios:** crie o domínio do Depositante selecionando sua regra; repita para o Tomador.
3. **Vault:** confira os IDs preenchidos e crie o Vault privado.
4. **Loan Broker:** registre o Loan Broker; em **Cobertura**, deposite **1.000 XRP**.
5. **Depositante → Solicitar Credencial:** solicite ao Emissor o tipo aceito pelo domínio do Depositante.
6. **Tomador → Solicitar Credencial:** solicite o tipo aceito pelo domínio do Tomador.
7. **Emissor → Verificar Pedidos:** selecione o pedido do Depositante e use-o na emissão; em **Emitir Credencial**, emita. Repita para o Tomador.
8. **Depositante e Tomador → Credenciais Pendentes:** cada papel seleciona e aceita sua credencial.
9. **Depositante → Depósito:** deposite **1.000 XRP** no Vault.
10. **Loan Broker → Originação → Criar Proposta:** mantenha **100 XRP**, **uma parcela**, intervalo de **01:00:00** (1 dia) e **juros zero**; prepare e assine.
11. **Tomador → Originação → Consultar Propostas:** selecione a proposta recebida, revise os termos e aceite.
12. **Tomador → Consultar Empréstimo:** confira os dados do objeto Loan criado. Os campos `CredentialIssuer` e `CredentialType` podem ser vistos na consulta.
13. **Pagamento:** pague **100 XRP**. Consulte novamente para conferir a quitação.
14. **Encerramento:** exclua o Loan quitado. Mantenha a liquidez no Vault.

Aguarde `tesSUCCESS` nas transações. Pedidos e preparação de propostas são locais; consultas não criam transações. Os logs ficam disponíveis na aba **Logs** de cada papel.

Para testar a outra direção, o **Tomador** cria a proposta e o **Loan Broker** a consulta e aceita. O pagamento continua sendo responsabilidade do Tomador.


[⬆ Voltar ao topo](#topo)

---

# 🔬 Testes Standalone

## 1. Fluxo manual sobre a chain local

Os scripts de `tests/` executam uma operação por módulo, sem depender da interface. Parâmetros ficam após os imports; `None` usa `.env`, regras e estado dos testes. Valores monetários dos scripts são em **drops**: `1000000` equivale a 1 XRP.

Após o funding descrito acima, configure os objetos:

```bash
python -m tests.loan_broker.create_depositor_domain
python -m tests.loan_broker.create_borrower_domain
python -m tests.loan_broker.create_private_vault
python -m tests.loan_broker.set_loan_broker
python -m tests.loan_broker.deposit_cover
```

Em `tests/emissor_de_credenciais/issue_credential.py`, defina `ROLE = "depositante"`:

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

Para o Tomador, `issue_credential` publica o DID do Emissor (XLS-40, `DIDSet`, com a metodologia no armazenamento), emite a VC, cifra-a para o Tomador, grava-a no armazenamento e preenche `URI` e `Expiration` do `CredentialCreate`; `accept_credential` publica o DID do Tomador depois do aceite. O armazenamento vem de `PISTIS_STORE` (`ipfs`: kubo em `IPFS_API`; `cas`, o padrão: `PISTIS_CAS_ROOT` ou `tests/offchain/output/cas`). `--sem-uri` e `--sem-did` reproduzem o comportamento antigo. As contas do Emissor e do Tomador precisam ser Ed25519.

Prepare (com a VP do Tomador), submeta, pague e encerre:

```bash
python -m tests.loan_broker.prepare_loan --desafio   # desafio da VP (domain = VaultID)
python -m tests.tomador.present_credential           # VP do Tomador em tests/vp.json
python -m tests.loan_broker.prepare_loan             # verifica a VP e assina o LoanSet
python -m tests.tomador.sign_submit_loan
python -m tests.tomador.consult_loan
python -m tests.tomador.pay_loan
python -m tests.tomador.consult_loan
python -m tests.tomador.delete_loan
```

A verificação da VP (DIDs do Emissor e do Tomador e Credential lidos no mesmo ledger validado) é do Loan Broker, off-chain; quem impõe a política é o protocolo (`PistisLending`), que não consulta DIDs. O `prepare_loan` também exige que o titular da VP seja o `Counterparty`, que o par (`Issuer`, `CredentialType`) da VC esteja no domínio de Tomadores do Vault e seja o que o `Loan` registrará (o primeiro par válido da ordem persistida), e que principal e prazo caibam no limite e no prazo da VC. Aceita a VP, apaga `tests/vp_challenge.json` (uso único) e `tests/vp.json` (que traz a VC em claro); rejeitada, os dois ficam para nova tentativa. `prepare_loan --sem-vp` assina sem verificar; depois de `accept_credential --sem-did`, use `--sem-vp`, porque a VP exige o DID do Tomador.

Armazenamento no modo `cas`: os scripts usam `tests/offchain/output/cas` e a aplicação `src/pistis/application/cas`, salvo se `PISTIS_CAS_ROOT` (relativo à raiz do projeto) estiver definido; só com ele os dois leem as mesmas VCs. Na aplicação web, a camada off-chain é opt-in (`PISTIS_OFFCHAIN=1` no `.env`). Nos fluxos manuais, cada emissão fixa um CID novo no IPFS e cada republicação de DID deixa o documento anterior fixado; a bateria e os testes desfazem os seus pins, os scripts não (o `ipfs repo gc` fica a critério do grupo).

O empréstimo padrão é de **100 XRP**, em uma parcela, sem juros ou taxas contratuais; taxas de transação do ledger continuam sendo cobradas. A liquidez permanece no Vault.

Os scripts emitem credenciais diretamente, sem pedidos em `pending.jsonl`, e criam domínios com os pares do arquivo definido em `LOAN_BROKER_TEST_RULES_PATH`. 

### Operações adicionais

`python -m tests.<pasta>.<script>`:

| Pasta | Scripts |
|---|---|
| `loan_broker` | `consult_vault`, `set_borrower_domain`, `withdraw_cover`, `delete_loan_broker`, `delete_vault`, `delete_permissioned_domain` |
| `depositante` | `consult_vault`, `withdraw` |
| `emissor_de_credenciais` | `consult_credentials`, `revoke_credential` |

A retirada de cobertura e a exclusão de objetos dependem das obrigações existentes. Não execute outra operação da conta do Loan Broker entre `prepare_loan` e `sign_submit_loan`.

O prefixo de contraparte vem do perfil de rede: `PISTIS_COUNTERPARTY_PREFIX` do `.env`/`.env.<rede>` em `local` e `privada` (`53545800`, `fixCleanup3_4_0` inativo) e o `feature` do nó nas redes públicas (`43505400`, `fixCleanup3_4_0` ativo). Vale para os scripts, a bateria e a interface. A correção diferencia a assinatura principal da assinatura da contraparte, impedindo que uma seja reutilizada no papel da outra.

Veja [tests/README.md](tests/README.md) para o roteiro comentado e os parâmetros dos scripts.

## 2. Testes de integração offline

```bash
python -m unittest tests.integration.test_web_application -v
```

Verifica os casos de uso, API HTTP, serialização, logs, pedidos, seleção de regras, consultas e originação nos dois sentidos. Usa ledger simulado e arquivos temporários: não precisa da chain iniciada e não altera o estado operacional.


[⬆ Voltar ao topo](#topo)

---

# 📄 Código-fonte

- [Projeto Pistis / xrpl-tcc](https://github.com/brunolima2696/xrpl-tcc)
- [Fork do rippled / xrpl-module](https://github.com/brunolima2696/xrpl-module)

[⬆ Voltar ao topo](#topo)
