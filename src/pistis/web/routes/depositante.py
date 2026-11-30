from .forms import credential_steps, field, id_field, step

PAGE = {
    "title": "Depositante",
    "description": "Solicite credenciais e gerencie a liquidez depositada no Vault.",
    "template": "depositante/index.html", "account": "Depositante",
    "steps": [
        *credential_steps(),
        step("Depósito", "Escolha o Vault privado e o valor que deseja depositar.", [
            id_field("vault_id", "VaultID"), field("amount", "Valor do depósito (XRP)", "1000"),
        ], ("deposit", "Depositar")),
        step("Saque", "Solicite a retirada de liquidez do Vault.", [
            id_field("vault_id", "VaultID"), field("amount", "Valor do saque (XRP)", "100"),
        ], ("withdraw", "Solicitar saque")),
        step("Consultar Vault", "Consulte as regras de credenciamento efetivamente associadas ao Vault.", [
            id_field("vault_id", "VaultID"),
        ], ("consult_vault", "Consultar Vault")),
    ],
}
