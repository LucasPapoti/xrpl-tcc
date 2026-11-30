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
    return [field("subject_role", "Papel do titular", options=[("depositante", "Depositante"), ("tomador", "Tomador")]),
            field("subject_address", "Conta do titular", source="subject_address"),
            field("credential_type", "CredentialType", source="credential_type")]


def credential_steps():
    return [
        step("Solicitar Credencial", "Solicite ao Emissor uma credencial específica para sua conta.",
             [*credential_fields(), field("vp_document", "VP do titular (JSON, opcional)", input_type="file",
                   hint="Evidências para a avaliação do Emissor. Não é exigida para a emissão.")],
             ("request_credential", "Solicitar credencial"), widget="credential-request"),
        step("Credenciais Pendentes", "Consulte e selecione uma credencial emitida para aceitar.", [],
             ("pending_credentials", "Consultar credenciais pendentes")),
        step("Verificar Credenciais", "Liste suas credenciais aceitas e não expiradas no ledger.", [],
             ("active_credentials", "Verificar credenciais")),
    ]


def did_step(role):
    downloads = f"data/{role.replace('-', '_')}/download/"
    dialogs = {
        "upload_did": {"fields": [field("did_document", "Documento DID (JSON, opcional)", input_type="file",
                                         hint="Vazio = gerar a partir da conta Ed25519 deste papel.")]},
        "did_set": {"fields": [field("uri", "URI · ipfs://<CID>", source="did_uri"),
                              field("data", "Data (opcional, texto UTF-8)"),
                              field("did_document_text", "DIDDocument (opcional, conteúdo UTF-8)",
                                    hint="Prefira manter o documento completo no IPFS e registrar apenas a URI.")]},
        "consult_did": {"fields": [field("account", "Conta para consulta (vazio = conta deste papel)")]},
        "download_did": {"fields": [field("account", "Conta para download (vazio = conta deste papel)")]},
    }
    buttons = [("upload_did", "Upload DID"), ("did_set", "XRPL DIDSet"),
               ("consult_did", "Consultar DID"), ("download_did", "Baixar DID")]
    if role == "emissor-de-credenciais":
        dialogs["upload_methodology"] = {"fields": [field("methodology_document", "Metodologia (JSON)", input_type="file")]}
        buttons.append(("upload_methodology", "Publicar metodologia"))
    else:
        dialogs["consult_issuer"] = {"fields": [field("issuer", "Emissor para consultar DID e metodologia", source="issuer")]}
        buttons.append(("consult_issuer", "Consultar e baixar DID e metodologia do Emissor"))
    for name, label in buttons:
        dialogs[name]["title"] = label
        dialogs[name]["description"] = {
            "upload_did": "Gera o documento DID (Multikey Ed25519 da conta; X25519 em keyAgreement para titulares; metodologia para o Emissor), ou valida o JSON enviado, e o publica no IPFS. O registro no ledger é feito separadamente por XRPL DIDSet.",
            "did_set": "Registra ou atualiza o DID desta conta no XRPL. Prefira informar a URI ipfs://<CID> do documento publicado.",
            "consult_did": "Consulta o DID da conta no ledger e exibe o documento referenciado no IPFS, sem alterar seu registro.",
            "download_did": f"Recupera o documento DID do IPFS e salva uma cópia em {downloads}",
            "upload_methodology": "Publica o catálogo de metodologias do Emissor no IPFS e retorna seu CID, para referência no documento DID.",
            "consult_issuer": f"Consulta o DID do Emissor e o catálogo de metodologias referenciado no IPFS. Salva os arquivos em {downloads}",
        }[name]
    result = step("DID", "Escolha uma operação para preencher os campos e confirmar sua execução.", [],
                  *buttons, widget="did")
    result["dialogs"] = dialogs
    return result


def origination_step(role):
    other = field("tomador_address", "Tomador", source="tomador_address") if role == "loan_broker" else field("broker_address", "Loan Broker", source="broker_address")
    return step("Originação", "Consulte propostas recebidas ou crie uma proposta para a contraparte.", [
        id_field("loan_broker_id", "LoanBrokerID"), id_field("vault_id", "VaultID"), other,
        field("principal", "Valor do empréstimo (XRP)", "100"), field("payment_total", "Número de parcelas", "1"),
        field("payment_interval", "Intervalo entre parcelas (DIAS:HORAS:MINUTOS)", "01:00:00", placeholder="DD:HH:MM",
              hint="Define o vencimento se o número de parcelas for 1"),
        field("interest_rate", "Juros (%)", "0"),
    ], ("list_proposals", "Consultar Propostas"), ("prepare_loan", "Criar Proposta"), widget="origination")
