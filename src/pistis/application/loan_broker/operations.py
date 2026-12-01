"""Loan Broker use cases."""

import json

from src.pistis.application.common import drops, policy_pairs, text_hex
from src.pistis.application import presentations, proposals
from src.pistis.application.credentials import snapshot
from src.pistis.infrastructure.storage.json_store import JsonStore


def create_domain(ctx, values, role):
    key = "depositante_domain_id" if role == "depositante" else "tomador_domain_id"
    if ctx.state.read().get(key):
        raise ValueError("Este domínio já está registrado no estado da aplicação.")
    selected = json.loads(values.get("selected_credentials") or "[]")
    if not isinstance(selected, list):
        raise ValueError("Selecione as regras do domínio.")
    allowed = ctx.pairs(role)
    pairs = []
    for item in selected:
        if not isinstance(item, dict) or not isinstance(item.get("issuer"), str) or not isinstance(item.get("credential_type"), str):
            raise ValueError("Cada regra selecionada exige issuer e credential_type.")
        pair = (item["issuer"], item["credential_type"])
        if pair not in allowed:
            raise ValueError("Uma regra selecionada não consta mais no rules.json deste papel.")
        if pair not in pairs:
            pairs.append(pair)
    if not 1 <= len(pairs) <= 10:
        raise ValueError("Selecione de 1 a 10 regras para o domínio.")
    return ctx.send("loan_broker", {
        "TransactionType": "PermissionedDomainSet",
        "AcceptedCredentials": [{"Credential": {"Issuer": issuer, "CredentialType": text_hex(kind)}}
                                for issuer, kind in pairs],
    }, "PermissionedDomain", key)


def create_depositante_domain(ctx, values):
    return create_domain(ctx, values, "depositante")


def create_tomador_domain(ctx, values):
    return create_domain(ctx, values, "tomador")


def create_private_vault(ctx, values):
    if ctx.state.read().get("vault_id"):
        raise ValueError("Já existe um Vault registrado no estado da aplicação.")
    return ctx.send("loan_broker", {
        "TransactionType": "VaultCreate", "Asset": {"currency": "XRP"},
        "Flags": 0x00010000,
        "DomainID": ctx.identifier(values, "depositante_domain_id"),
        "BorrowerDomainID": ctx.identifier(values, "tomador_domain_id"),
        "AssetsMaximum": drops(values.get("assets_maximum") or "100000"),
        "WithdrawalPolicy": 1,
    }, "Vault", "vault_id")


def set_loan_broker(ctx, values):
    if ctx.state.read().get("loan_broker_id"):
        raise ValueError("Já existe um Loan Broker registrado no estado da aplicação.")
    return ctx.send("loan_broker", {
        "TransactionType": "LoanBrokerSet", "VaultID": ctx.identifier(values, "vault_id"),
        "DebtMaximum": drops(values.get("debt_maximum") or "10000"),
        "CoverRateMinimum": 10000, "CoverRateLiquidation": 25000, "ManagementFeeRate": 0,
    }, "LoanBroker", "loan_broker_id")


def cover(ctx, values, tx_type):
    return ctx.send("loan_broker", {
        "TransactionType": tx_type,
        "LoanBrokerID": ctx.identifier(values, "loan_broker_id"),
        "Amount": drops(values.get("amount") or "1000"),
    })


def deposit_cover(ctx, values):
    return cover(ctx, values, "LoanBrokerCoverDeposit")


def withdraw_cover(ctx, values):
    return cover(ctx, values, "LoanBrokerCoverWithdraw")


def issue_challenge(ctx, values):
    return presentations.issue_challenge(ctx, values)


def verify_presentation(ctx, values):
    return presentations.verify_presentation(ctx, values)


def list_presentations(ctx, values):
    return presentations.list_presentations(ctx, values)


def prepare_loan(ctx, values):
    return proposals.create_proposal(ctx, "loan_broker", values)


def list_proposals(ctx, values):
    return proposals.list_proposals(ctx, "loan_broker", values)


def accept_proposal(ctx, values):
    return proposals.accept_proposal(ctx, "loan_broker", values)


def discard_proposal(ctx, values):
    return proposals.discard_proposal(ctx, "loan_broker", values)


def consult_rules(ctx, values):
    return {"rules": JsonStore(ctx.rules_file).read()}


def save_rules(ctx, values):
    try:
        rules = json.loads(values["rules"])
        for role in ("depositante", "tomador"):
            policy_pairs(rules, role)
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Use depositante e tomador, cada um com issuers, address e credentialTypes.") from None
    JsonStore(ctx.rules_file).write(rules)
    return {"result": "saved", "rules": rules}


def set_tomador_domain(ctx, values):
    return ctx.send("loan_broker", {
        "TransactionType": "VaultSet", "VaultID": ctx.identifier(values, "vault_id"),
        "BorrowerDomainID": ctx.identifier(values, "tomador_domain_id"),
    })


def consult_vault(ctx, values):
    return ctx.consult(values, "vault_id")


def consult_domain(ctx, values):
    domain_id = ctx.identifier(values, "domain_id")
    ledger_hash, _ = snapshot(ctx)
    domain = ctx.ledger.rpc("ledger_entry", index=domain_id, ledger_hash=ledger_hash)["node"]
    if domain.get("LedgerEntryType") != "PermissionedDomain":
        raise ValueError("O identificador não corresponde a um Permissioned Domain.")
    rules = []
    for item in domain["AcceptedCredentials"]:
        pair = item["Credential"]
        kind = pair["CredentialType"]
        try:
            kind = bytes.fromhex(kind).decode("utf-8")
        except (ValueError, UnicodeError):
            pass
        rules.append({"issuer": pair["Issuer"], "credential_type": kind,
                      "credential_type_hex": pair["CredentialType"]})
    return {"domain_id": domain_id, "owner": domain.get("Owner"),
            "sequence": domain.get("Sequence"), "ledger_hash": ledger_hash,
            "matching": "any", "accepted_credentials": rules}


def delete_object(ctx, values, tx_type, field, key):
    object_id = ctx.identifier(values, key)
    result = ctx.send("loan_broker", {"TransactionType": tx_type, field: object_id})
    if ctx.state.read().get(key) == object_id:
        ctx.state.remove(key)
    return result


def delete_loan_broker(ctx, values):
    return delete_object(ctx, values, "LoanBrokerDelete", "LoanBrokerID", "loan_broker_id")


def delete_vault(ctx, values):
    return delete_object(ctx, values, "VaultDelete", "VaultID", "vault_id")


def delete_permissioned_domain(ctx, values):
    role = values.get("subject_role") or "tomador"
    if role not in ("tomador", "depositante"):
        raise ValueError("Papel inválido.")
    key = "tomador_domain_id" if role == "tomador" else "depositante_domain_id"
    return delete_object(ctx, values, "PermissionedDomainDelete", "DomainID", key)
