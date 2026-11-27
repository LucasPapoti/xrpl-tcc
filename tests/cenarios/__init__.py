"""Bateria de cenários funcionais do Pistis (T03).

Executar a partir da raiz do repositório, com o nó local em http://127.0.0.1:5005:

    python -m tests.cenarios.run [--only ID ...] [--out arquivo.json]

Cada cenário monta estado próprio (contas novas financiadas pela gênese, domínios,
Vault, LoanBroker, cobertura e depósito) e registra o resultado FINAL validado de
cada transação, inclusive quando o código é ``tec*``. Seeds e chaves privadas ficam
só em memória e nunca são gravadas na saída.
"""
