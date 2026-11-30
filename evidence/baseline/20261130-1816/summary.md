# Cenários — rede `baseline`

Endpoint: `http://127.0.0.1:6005`. Gerado em 2026-11-30T21:23:04.503479+00:00.

| ID | condição | esperado | obtido | ok |
|---|---|---|---|---|
| C01 | O Tomador não possui credencial. | tesSUCCESS | tesSUCCESS | sim |
| C02 | A credencial foi emitida, mas não aceita. | tesSUCCESS | tesSUCCESS | sim |
| C03 | A credencial está expirada. | tesSUCCESS | tesSUCCESS | sim |
| C04 | A credencial é revogada depois da assinatura de LoanSet e antes de seu processamento. | tesSUCCESS | tesSUCCESS | sim |
| C05 | A credencial é de Emissor não reconhecido pelo domínio. | tesSUCCESS | tesSUCCESS | sim |
| C06 | A credencial é de Emissor reconhecido, mas de tipo não aceito (PISTIS:CREDIT-ELIG:A:v1). | tesSUCCESS | tesSUCCESS | sim |
| C07 | A credencial é válida apenas para o domínio de Depositantes. | tesSUCCESS | tesSUCCESS | sim |
| BASE01 | Campos da extensão (BorrowerDomainID, VaultID em LoanSet) sem PistisLending. | VaultCreate temDISABLED; LoanSet temDISABLED | VaultCreate temDISABLED; LoanSet temDISABLED | sim |

8 de 8 cenários conforme o esperado.
