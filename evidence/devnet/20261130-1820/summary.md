# Cenários — rede `devnet`

Endpoint: `https://s.devnet.rippletest.net:51234`. Gerado em 2026-11-30T21:29:23.781104+00:00.

| ID | condição | esperado | obtido | ok |
|---|---|---|---|---|
| C01 | O Tomador não possui credencial. | tesSUCCESS | tesSUCCESS | sim |
| C02 | A credencial foi emitida, mas não aceita. | tesSUCCESS | tesSUCCESS | sim |
| C03 | A credencial está expirada. | tesSUCCESS | tesSUCCESS | sim |
| C04 | A credencial é revogada depois da assinatura de LoanSet e antes de seu processamento. | tesSUCCESS | tesSUCCESS | sim |
| C05 | A credencial é de Emissor não reconhecido pelo domínio. | tesSUCCESS | tesSUCCESS | sim |
| C06 | A credencial é de Emissor reconhecido, mas de tipo não aceito (PISTIS:CREDIT-ELIG:A:v1). | tesSUCCESS | tesSUCCESS | sim |
| C07 | A credencial é válida apenas para o domínio de Depositantes. | tesSUCCESS | tesSUCCESS | sim |

7 de 7 cenários conforme o esperado.
