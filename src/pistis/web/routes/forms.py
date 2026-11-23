"""Declarative forms: stable parameter names, independent of visible labels."""


def field(name, label, value="", source="", readonly=False, options=None, input_type="text", placeholder="", hint=""):
    return {"name": name, "label": label, "value": value, "source": source,
            "readonly": readonly, "options": options, "input_type": input_type, "placeholder": placeholder, "hint": hint}


def step(title, description, fields, *buttons, widget=""):
    return {"title": title, "description": description, "fields": fields, "buttons": buttons, "widget": widget}


def id_field(key, label):
    return field(key, label, source="state." + key)


def credential_fields():
    return [field("issuer", "Emissor", source="issuer"),
            field("credential_type", "CredentialType", source="credential_type")]


def subject_fields():
    return [field("subject_role", "Papel do titular", options=[("depositor", "Depositante"), ("borrower", "Tomador")]),
            field("subject_address", "Conta do titular", source="subject_address"),
            field("credential_type", "CredentialType", source="credential_type")]


def credential_steps():
    return [
        step("Solicitar Credencial", "Solicite ao Emissor uma credencial específica para sua conta.",
             credential_fields(), ("request_credential", "Solicitar credencial"), widget="credential-request"),
        step("Credenciais Pendentes", "Consulte e selecione uma credencial emitida para aceitar.", [],
             ("pending_credentials", "Consultar credenciais pendentes")),
        step("Verificar Credenciais", "Liste suas credenciais aceitas e não expiradas no ledger.", [],
             ("active_credentials", "Verificar credenciais")),
    ]


def origination_step(role):
    other = field("borrower_address", "Tomador", source="borrower_address") if role == "loan_broker" else field("broker_address", "Loan Broker", source="broker_address")
    return step("Originação", "Consulte propostas recebidas ou crie uma proposta para a contraparte.", [
        id_field("loan_broker_id", "LoanBrokerID"), id_field("vault_id", "VaultID"), other,
        field("principal", "Valor do empréstimo (XRP)", "100"), field("payment_total", "Número de parcelas", "1"),
        field("payment_interval", "Intervalo entre parcelas (DIAS:HORAS:MINUTOS)", "01:00:00", placeholder="DD:HH:MM",
              hint="Define o vencimento se o número de parcelas for 1"),
        field("interest_rate", "Juros (%)", "0"),
    ], ("list_proposals", "Consultar Propostas"), ("prepare_loan", "Criar Proposta"), widget="origination")
