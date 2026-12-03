"""Depositor use cases."""

from src.pistis.application.common import drops
from src.pistis.application import credentials, presentations


def accept_credential(ctx, values):
    return credentials.accept_credential(ctx, "depositante", values)


def request_credential(ctx, values):
    return credentials.request_credential(ctx, "depositante", values)


def pending_credentials(ctx, values):
    return credentials.list_credentials(ctx, "depositante", False)


def active_credentials(ctx, values):
    return credentials.list_credentials(ctx, "depositante", True)


def request_attestation(ctx, values):
    """Present the received VC to the Verifier, which then issues the on-ledger Credential."""
    return presentations.present_credential(ctx, "depositante", values, verifier="verificador")


def list_vcs(ctx, values):
    return credentials.list_vcs(ctx, "depositante")


def liquidity(ctx, values, tx_type):
    return ctx.send("depositante", {
        "TransactionType": tx_type, "VaultID": ctx.identifier(values, "vault_id"),
        "Amount": drops(values.get("amount") or "1000"),
    })


def deposit(ctx, values):
    return liquidity(ctx, values, "VaultDeposit")


def withdraw(ctx, values):
    return liquidity(ctx, values, "VaultWithdraw")


def consult_vault(ctx, values):
    return credentials.consult_vault(ctx, values)
