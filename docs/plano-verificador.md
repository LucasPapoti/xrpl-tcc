# Plano: Verificador como emissor on-chain da `Credential`

Branch: `verificador-credential` (a partir da `main` em `2b6c966`).

## 1. Objetivo

Separar quem avalia de quem atesta no ledger:

- **Emissor de Credenciais**: avalia e emite só a **VC** (off-chain, assinada, cifrada para o titular, no IPFS). Não envia mais `CredentialCreate`.
- **Verificador** (papel novo, `verificador`): recebe a VC numa VP, verifica e então emite (e revoga) a **`Credential` XLS-70** no ledger. É o emissor on-chain listado nos Permissioned Domains.
- **Titular** (Depositante ou Tomador): pede a VC ao Emissor, apresenta ao Verificador, aceita a `Credential` (`CredentialAccept`).
- **Loan Broker**: continua exigindo a VP antes do `LoanSet` (limite e prazo vêm da VC), agora conferindo o vínculo entre a VC e a `Credential`.
- **Ledger** (`PistisLending`): sem mudança. Confere a `Credential` pelo domínio, como hoje.

"VC on-chain ou off-chain": a VC fica off-chain; o que vai on-chain é a âncora do **status** dela. O DID do Emissor (XLS-40) aponta para a lista de status mais recente (W3C Bitstring Status List). Assim, revogar a VC muda um objeto on-chain (`DIDSet`), e qualquer verificador confere o status a partir do ledger.

O furo do rebaixamento (VC antiga apresentada com uma `Credential` nova do mesmo trio) é fechado de duas formas:
1. a `URI` da `Credential` aponta para um **recibo de atestação** assinado pelo Verificador, com o `id` e o hash da VC verificada; o Loan Broker exige que a VC apresentada seja essa;
2. ao reemitir, o Emissor revoga a VC anterior na lista de status.

## 2. Fluxo novo

```
Emissor:     upload_methodology → publish_status_list → upload_did → did_set
Verificador: upload_did → did_set (DID com assertionMethod para assinar recibos)
Titular:     request_credential (ao Emissor)
Emissor:     issue_credential → VC cifrada no IPFS + entrega ao titular (sem transação)
Titular:     request_attestation (pede desafio ao Verificador, monta VP com a VC, entrega)
Verificador: verify_and_attest → confere VP/VC/status/política → recibo no IPFS → CredentialCreate(URI = recibo)
Titular:     accept_credential (Issuer = Verificador)
Depositante: deposit (o ledger confere o domínio)
Tomador:     present_credential (ao Loan Broker, como hoje)
Loan Broker: verify_presentation → confere VP/VC/status + Credential do ledger + recibo (vc.id e hash) + domínio
             → prepare_loan → Tomador sign_submit_loan → LoanSet (o ledger confere o BorrowerDomainID)
Revogação:   Emissor revoke_credential (bit na lista + DIDSet) → Verificador sync_attestations → CredentialDelete
```

## 3. Decisões

| Tema | Decisão |
|---|---|
| Quem é o Verificador | Papel independente (`verificador`), conta própria Ed25519 e DID próprio. Mantém a portabilidade: vários Loan Brokers podem aceitar o mesmo Verificador. |
| Política do Verificador | `data/verificador/politica.json`: pares (Emissor, `CredentialType`) aceitos, publicada por `publish_policy` e apontada pelo serviço `#politica` do DID do Verificador, para que o Depositante veja quais Emissores estão por trás da `Credential`. `rules.json` do Loan Broker passa a listar o **Verificador** como emissor (é o emissor on-chain). |
| `CredentialType` | O mesmo texto na VC (`credentialSubject.credentialType`) e na `Credential`. |
| Status da VC | Bitstring Status List (W3C), 131072 bits, GZIP + base64url multibase, credencial de lista assinada pelo Emissor, publicada no IPFS e apontada pelo serviço `#status-list` do DID do Emissor. `credentialStatus` na VC: `BitstringStatusListEntry`, `statusPurpose: revocation`, `statusListCredential: <DID do Emissor>#status-list`. |
| `URI` da `Credential` | `ipfs://<CID do recibo>`. O recibo (`PistisAttestationReceipt`) é público, sem dados de crédito: Verificador, titular, tipo, `vc.id`, `vc.issuer` (DID do Emissor), `vc.digest` = SHA-256 do JCS da VC assinada, `credentialStatus`, `verifiedAt`, `validUntil`, prova `eddsa-jcs-2022` do Verificador. Dá ao depositante a transparência de quem avaliou. |
| `Expiration` | O `validUntil` da VC, convertido para a época da Ripple. Sem `validUntil`, sem `Expiration`. |
| Reatestação | Se já existe `Credential` do trio com o mesmo `vc.id` no recibo, a operação é idempotente. Com outra VC (reemissão), o Verificador dá `CredentialDelete` e cria de novo. |
| Reemissão no Emissor | Emitir nova VC para o mesmo titular e tipo revoga a anterior na lista de status. |
| Revogação on-chain | `sync_attestations` (manual na PoC) relê o status e a validade de cada atestação ativa e dá `CredentialDelete` quando a VC foi revogada ou expirou. `revoke_attestation` revoga uma atestação específica. |
| Entrega da VC ao titular | Em processo único, registro em `data/<titular>/vcs.jsonl`. Em modo serviço, rota peer `POST issued-credentials` (Emissor → titular). O titular passa a ler a VC desse registro, não mais da `URI` da `Credential`. |
| Tetos da metodologia | O Verificador confere, para a VC de crédito, limite e prazo contra os tetos publicados na metodologia do Emissor (via DID do Emissor). |
| Protocolo (`xrpl-module`) | Sem mudança. Os cenários de `tests/scenarios` (nível de protocolo) continuam válidos. |
| Frontend (`pistis-frontend`) | Fora deste repo. A API ganha o papel `verificador` e operações novas; o front precisa ser atualizado à parte. |

## 4. Contratos entre módulos

### `src/pistis/application/status_list.py` (novo)
- `SIZE = 131072`; `encode(bits: bytes) -> str`; `decode(encoded: str) -> bytearray`; `is_set(bits, index) -> bool`.
- `entry(issuer_did, index) -> dict` (o `credentialStatus` da VC).
- `allocate(ctx) -> int`: próximo índice livre (estado `status_list.next_index`).
- `publish(ctx) -> str`: monta e assina a credencial da lista (Emissor), publica no IPFS, grava `status_list_uri` no estado; se o Emissor já tem DID on-chain, republica o DID (`upload_did` + `did_set`). Retorna a URI.
- `revoke(ctx, index) -> str`: liga o bit e chama `publish`.
- `check_entry(ctx, entry, issuer_did) -> None` e `check(ctx, vc) -> None`: resolvem o DID do Emissor no ledger, buscam o serviço `#status-list`, verificam a prova da lista e lançam `ProofError` se o bit estiver ligado.

### `src/pistis/application/attestations.py` (novo)
- `vc_digest(vc) -> str` (SHA-256 hex do JCS).
- `build_receipt(ctx, vc, holder_did, kind, valid_until) -> dict` (assinado pelo Verificador).
- `verify_receipt(ctx, uri, vc, holder_did, kind, attester_account) -> dict`: busca no IPFS, confere a prova do atestador e o vínculo (`vc.id`, `vc.digest`, titular, tipo). Lança `ProofError`.

### `credentials.py` (titular)
- `received_vcs(ctx, role) -> list`; `store_vc(ctx, role, record)`; `deliver_vc(ctx, role, record)`; `receive_vc(ctx, sender, payload)` (rota peer).
- `holder_vc(ctx, role, values) -> (record, uri, vc)`, com `values["vc_id"]` opcional; `record` tem `id`, `uri`, `issuer`, `credential_type`.
- `accept_credential`: emissor padrão = `ctx.address("verificador")`.
- `request_credential`: tipo padrão vem dos pares do `rules.json` para o papel.

### `presentations.py`
- `present_credential(ctx, role, values, verifier="loan_broker")`: o desafio e a entrega vão para `verifier` (`loan_broker` ou `verificador`).
- Núcleo de verificação de VP reaproveitado pelo Loan Broker e pelo Verificador.

### Papel e configuração
- `VERIFICADOR_SEED` / `VERIFICADOR_ADDRESS`; `PISTIS_PEER_VERIFICADOR_URL`; `VERIFICADOR_POLICY_PATH` (padrão `data/verificador/politica.json`); `Context.policy_file`.

## 5. Divisão do trabalho (subagentes, sem arquivos em comum)

| Etapa | Arquivos | Depende de |
|---|---|---|
| **A. Base** | `infrastructure/config/settings.py`, `application/common.py`, `infrastructure/peers.py`, `application/dids.py`, `application/status_list.py` (novo), `.env.example`, `scripts/project.py`, `deploy/services/*`, `tests/utils/common.py`, `tests/utils/did.py` | — |
| **B. Emissor e titular** | `application/emissor_de_credenciais/operations.py`, `application/credentials.py`, `application/tomador/operations.py`, `application/depositante/operations.py` | A |
| **C. Verificador e Loan Broker** | `application/verificador/` (novo), `application/attestations.py` (novo), `application/presentations.py`, `application/loan_broker/operations.py`, `web/api.py`, `web/peer.py` | A (contratos de B) |
| **D. Testes, dados e docs** | `tests/unit/*`, `tests/verificador/*` (novo), scripts de `tests/tomador`, `tests/depositante`, `tests/emissor_de_credenciais`, `tests/fluxo/verificador.py` (novo, ponta a ponta), `data/verificador/*`, `tests/data/verificador/*`, `readme.md`, `docs/diagrams/*` | B, C |

B e C rodam em paralelo depois de A.

## 6. Validação

1. Testes unitários offline (`python -m unittest discover -s tests/unit -t .`), incluindo os novos: lista de status, recibo, verificação do Verificador e rejeição da VC antiga.
2. Fluxo ponta a ponta no nó local (`pistis-xrpld`, standalone) com IPFS offline, contas do `.env` e regras geradas para elas em diretório temporário:
   - caminho feliz do Depositante (atestação → aceite → depósito) e do Tomador (atestação → aceite → VP ao Loan Broker → `LoanSet` → pagamento → `LoanDelete`);
   - **rebaixamento**: Emissor reemite com limite menor; a VC antiga é recusada pelo Verificador (revogada) e pelo Loan Broker (status e recibo);
   - **revogação**: Emissor revoga; `sync_attestations` dá `CredentialDelete`; o `LoanSet` é recusado pelo ledger;
   - **Emissor fora da política**: o Verificador recusa;
   - **`Credential` de quem não está no domínio** (Emissor emitindo direto): o ledger recusa o `LoanSet`.
3. `/code-review` no diff da branch; correções; apresentação das mudanças antes de qualquer commit.

## 7. Pendências fora do escopo

- Na implantação, os domínios atuais listam o Emissor como emissor on-chain: precisam ser recriados (ou editados) com o Verificador (`r9jbcd4W…`, já em `data/rules.json`) antes de novas originações.
- `sync_attestations` é manual: a revogação da VC só chega ao ledger quando o Verificador o executa.
- Atualizar o `pistis-frontend` para o papel `verificador`.
- Texto do TCC (Caps. 4 e 5): ator novo, modelo de confiança e fases do fluxo.
