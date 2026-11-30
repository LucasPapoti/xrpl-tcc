from .forms import field, step, subject_fields

PAGE = {
    "title": "Emissor de Credenciais",
    "description": "Consulte os pedidos e emita atestações para os participantes.",
    "template": "emissor_de_credenciais/index.html", "account": "Emissor",
    "steps": [
        step("Verificar Pedidos", "Selecione um pedido pendente dirigido à sua conta.", [],
             ("list_requests", "Verificar pedidos")),
        step("Emitir Credencial", "Selecione o pedido e confira os dados do solicitante.", [
            field("request_id", "Pedido selecionado", readonly=True),
            field("request_subject", "Solicitante", readonly=True),
            field("request_role", "Papel do solicitante", readonly=True),
            field("request_type", "CredentialType solicitado", readonly=True),
            field("expiration", "Data e hora de expiração (fuso local; obrigatória para Tomador)", input_type="datetime-local"),
            field("risk_class", "Classe de risco (Tomador; vazio = do CredentialType)"),
            field("recommended_limit", "Limite recomendado (XRP, Tomador)", "500"),
            field("max_term_days", "Prazo máximo (dias, Tomador)", "360"),
            field("assessment_date", "Data da avaliação (Tomador; vazio = hoje)", input_type="date"),
        ], ("list_requests", "Selecionar pedido"), ("issue_credential", "Emitir credencial")),
        step("Revogação", "Identifique a credencial que deseja revogar.",
             subject_fields(), ("revoke_credential", "Revogar credencial")),
        step("Consulta", "Filtre as credenciais emitidas por papel do titular.", [
            field("subject_role", "Papel do titular", options=[("depositante", "Depositante"), ("tomador", "Tomador")]),
        ], ("consult_credentials", "Consultar credenciais")),
    ],
}
