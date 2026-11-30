"""Ponto de extensão para P01-P03 (Quadro qua:cenarios-confidencialidade do Cap. 5).

Dependem da emissão das credenciais com URI e da publicação da VC cifrada no IPFS,
que ainda não integram o fluxo do empréstimo. Cada cenário segue o mesmo formato dos
demais: {"id", "condition", "criterion", "description", "expected": {rede: esperado},
"run": função(ctx)}, e o executor os inclui automaticamente quando a lista não está vazia.
"""

CONFIDENTIALITY_SCENARIOS = []
