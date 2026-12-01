# Cenários — rede `pistis`

Endpoint: `http://127.0.0.1:5005`. Gerado em 2026-12-01T14:00:38.350267+00:00.

| ID | condição | esperado | obtido | ok |
|---|---|---|---|---|
| A01 | Fluxo de referência. | LoanSet tesSUCCESS; LoanPay tesSUCCESS; LoanDelete tesSUCCESS | LoanSet tesSUCCESS; LoanPay tesSUCCESS; LoanDelete tesSUCCESS | sim |
| A02 | O Tomador apresenta credencial do segundo Emissor reconhecido. | LoanSet tesSUCCESS, par (emissor_2, PISTIS:CREDIT-ELIG:B:v1) | LoanSet tesSUCCESS, par (emissor_2, PISTIS:CREDIT-ELIG:B:v1) | sim |
| A03 | O Loan criado é consultado. | Loan com CredentialIssuer/CredentialType (emissor_1, PISTIS:CREDIT-ELIG:B:v1) | Loan com CredentialIssuer/CredentialType (emissor_1, PISTIS:CREDIT-ELIG:B:v1) | sim |
| A04 | Uma conta sem relação com o Vault executa a consulta a partir do VaultID (observador). | política e pares dos Loans legíveis no observador | política e pares dos Loans legíveis no observador | sim |
| A05 | A credencial é revogada após a originação, e o Tomador paga e encerra o empréstimo. | LoanPay tesSUCCESS; LoanDelete tesSUCCESS | LoanPay tesSUCCESS; LoanDelete tesSUCCESS | sim |
| A06 | Um segundo Vault, cujo domínio aceita o mesmo par, origina empréstimo ao mesmo Tomador. | LoanSet no segundo Vault tesSUCCESS | LoanSet no segundo Vault tesSUCCESS | sim |
| A07 | Os pares do domínio de Tomadores são editados com empréstimo ativo. | PermissionedDomainSet tesSUCCESS | PermissionedDomainSet tesSUCCESS | sim |
| C01 | O Tomador não possui credencial. | tecNO_PERMISSION | tecNO_PERMISSION | sim |
| C02 | A credencial foi emitida, mas não aceita. | tecNO_PERMISSION | tecNO_PERMISSION | sim |
| C03 | A credencial está expirada. | tecEXPIRED | tecEXPIRED | sim |
| C04 | A credencial é revogada depois da assinatura de LoanSet e antes de seu processamento. | tecNO_PERMISSION | tecNO_PERMISSION | sim |
| C05 | A credencial é de Emissor não reconhecido pelo domínio. | tecNO_PERMISSION | tecNO_PERMISSION | sim |
| C06 | A credencial é de Emissor reconhecido, mas de tipo não aceito (PISTIS:CREDIT-ELIG:A:v1). | tecNO_PERMISSION | tecNO_PERMISSION | sim |
| C07 | A credencial é válida apenas para o domínio de Depositantes. | tecNO_PERMISSION | tecNO_PERMISSION | sim |
| C08 | O LoanSet informa VaultID. | invalidTransaction | invalidTransaction | sim |
| C09 | O domínio indicado por BorrowerDomainID foi excluído após a criação do Vault. | tecOBJECT_NOT_FOUND | tecOBJECT_NOT_FOUND | sim |
| C10 | Tenta-se substituir BorrowerDomainID com empréstimo ativo. | tecHAS_OBLIGATIONS | tecHAS_OBLIGATIONS | sim |
| C11 | Tenta-se remover BorrowerDomainID do Vault. | tecNO_PERMISSION | tecNO_PERMISSION | sim |

18 de 18 cenários conforme o esperado.
