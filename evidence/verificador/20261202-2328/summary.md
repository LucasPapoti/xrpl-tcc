# Fluxo do Verificador — nó local

Endpoint `http://127.0.0.1:5005` (`3.4.0-rc1`), IPFS `http://127.0.0.1:5001`. Gerado em 2026-12-03T02:28:02.451212+00:00.

| ID | cenário | verificações | ok |
|---|---|---|---|
| S1 | Preparação: contas, metodologia, lista de status, DIDs, domínios, Vault e LoanBroker | 11/11 | sim |
| S2 | Depositante: VC, atestação pelo Verificador, aceite e depósito | 14/14 | sim |
| S3 | Tomador: VC, atestação, VP ao Loan Broker, LoanSet, pagamento e LoanDelete | 12/12 | sim |
| S4 | Rebaixamento: reemissão com limite menor; VC antiga recusada | 20/20 | sim |
| S5 | Revogação: sync_attestations apaga a Credential e o ledger recusa o LoanSet | 11/11 | sim |
| S6 | Emissor fora da política do Verificador | 3/3 | sim |
| S7 | Credential emitida direto por quem não está no domínio | 5/5 | sim |

Códigos do ledger nos LoanSet montados sem o gate off-chain:

- S5: `tecNO_PERMISSION` (LoanSet sem o gate após a revogação, hash `35552F2E0E8E443FBBC90F1820224008D3379B660BB61C0AB0F2BB770036946B`)
- S7: `tecNO_PERMISSION` (LoanSet sem o gate com Credential do Emissor, hash `D386A84ABA33AD2140231651F4C83EF6F9866E306755DCC300B777937B588776`)

Observações:

- S1: fork anterior à retirada do VaultID do LoanSet (a sonda com VaultID terminou em tecNO_PERMISSION): o teste acrescenta o VaultID do Vault a todo LoanSet antes da primeira assinatura
- S6: Context separado (estado, pedidos e caixas próprios) com a seed do papel Emissor trocada pela de um segundo Emissor e a do Tomador por um Tomador novo; Verificador e política são os da execução

7 de 7 cenários conforme o esperado.
