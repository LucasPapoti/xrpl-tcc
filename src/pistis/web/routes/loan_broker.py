from .forms import field, id_field, origination_step, step

PAGE = {
    "title": "Loan Broker",
    "description": "Configure o ambiente de crédito e organize a originação dos empréstimos.",
    "template": "loan_broker/index.html", "account": "Loan Broker",
    "steps": [
        step("Política", "Edite o rules.json de Depositantes e Tomadores. Isso não altera domínios já criados.", [],
             ("save_rules", "Salvar regras"), widget="policy"),
        step("Domínios", "Selecione as regras que cada domínio aceitará.", [],
             ("create_depositante_domain", "Criar domínio do Depositante"),
             ("create_tomador_domain", "Criar domínio do Tomador")),
        step("Vault", "Associe as duas políticas ao Vault privado.", [
            id_field("depositante_domain_id", "DomainID · Depositantes"),
            id_field("tomador_domain_id", "BorrowerDomainID · Tomadores"),
            field("assets_maximum", "Limite do Vault (XRP)", "100000"),
        ], ("create_private_vault", "Criar Vault privado")),
        step("Loan Broker", "Registre o Loan Broker antes de depositar sua cobertura.", [
            id_field("vault_id", "VaultID"), field("debt_maximum", "Limite total de crédito (XRP)", "10000"),
        ], ("set_loan_broker", "Registrar Loan Broker")),
        step("Cobertura", "Gerencie a cobertura de primeiras perdas.", [
            id_field("loan_broker_id", "LoanBrokerID"), field("amount", "Cobertura (XRP)", "1000"),
        ], ("deposit_cover", "Depositar cobertura"), ("withdraw_cover", "Retirar cobertura")),
        step("Subscrição", "Gere um desafio para o Tomador e verifique a VP recebida antes de propor o empréstimo.", [
            field("tomador_address", "Tomador", source="tomador_address"), id_field("vault_id", "VaultID"),
        ], ("issue_challenge", "Gerar desafio"), ("list_presentations", "Verificações recebidas")),
        origination_step("loan_broker"),
        step("Consulta", "Consulte um Vault ou um domínio no ledger. Para o domínio, são exibidos o proprietário e os pares Emissor/CredentialType aceitos; basta uma credencial válida compatível com um dos pares.", [
            id_field("vault_id", "VaultID"), field("domain_id", "DomainID"),
        ], ("consult_vault", "Consultar Vault"), ("consult_domain", "Consultar domínio")),
        step("Exclusão", "Exclua objetos somente após retirar liquidez, cobertura e obrigações.", [
            id_field("loan_broker_id", "LoanBrokerID"), id_field("vault_id", "VaultID"),
            field("subject_role", "Domínio a excluir", options=[("tomador", "Tomador"), ("depositante", "Depositante")]),
            id_field("tomador_domain_id", "BorrowerDomainID"), id_field("depositante_domain_id", "DomainID"),
        ], ("delete_loan_broker", "Excluir Loan Broker"), ("delete_vault", "Excluir Vault"),
             ("delete_permissioned_domain", "Excluir domínio selecionado")),
    ],
}
