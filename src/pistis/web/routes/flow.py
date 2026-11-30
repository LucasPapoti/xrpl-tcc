"""Read-only view of the four documented sequence diagrams."""

PAGE = {"title": "Visão do Fluxo", "template": "flow.html"}

DIAGRAMS = (
    ("Configuração de Identidade", "configuracao-identidade.mermaid"),
    ("Configuração do Lending Protocol", "configuracao-lending-protocol.mermaid"),
    ("Autorização e consulta do Depositante", "autorizacao-consulta-depositante.mermaid"),
    ("Autorização do Tomador e ciclo do empréstimo", "autorizacao-tomador-ciclo-emprestimo.mermaid"),
)
