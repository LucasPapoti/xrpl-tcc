from threading import Lock

from src.pistis.application.common import Context
from src.pistis.application.loan_broker import operations as broker
from src.pistis.application.depositor import operations as depositor
from src.pistis.application.borrower import operations as borrower
from src.pistis.application.credential_issuer import operations as issuer
from src.pistis.application import credentials, dids
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.audit import capture_result, operation_log
from src.pistis.infrastructure.storage.json_store import JsonLinesStore, JsonStore

LOCK = Lock()
ROLE_NAMES = {"loan-broker": "loan_broker", "depositor": "depositor", "borrower": "borrower", "credential-issuer": "credential_issuer"}
OPERATIONS = {
    "loan-broker": {name: getattr(broker, name) for name in (
        "create_depositor_domain", "create_borrower_domain", "create_private_vault",
        "set_loan_broker", "deposit_cover", "withdraw_cover", "prepare_loan",
        "discard_proposal", "consult_vault", "consult_domain", "set_borrower_domain",
        "delete_loan_broker", "delete_vault", "delete_permissioned_domain",
        "consult_rules", "save_rules", "list_proposals", "accept_proposal",
    )},
    "depositor": {name: getattr(depositor, name) for name in ("request_credential", "pending_credentials", "active_credentials", "accept_credential", "deposit", "withdraw", "consult_vault")},
    "borrower": {name: getattr(borrower, name) for name in ("request_credential", "pending_credentials", "active_credentials", "accept_credential", "sign_submit_loan", "prepare_loan", "list_proposals", "discard_proposal", "pay_loan", "consult_loan", "consult_vault", "delete_loan")},
    "credential-issuer": {name: getattr(issuer, name) for name in ("list_requests", "consult_request", "download_vp", "issue_credential", "revoke_credential", "consult_credentials")},
}


def execute(role, operation, values, ctx=None):
    if role not in OPERATIONS:
        raise ValueError("Papel desconhecido.")
    ctx = ctx or Context()
    if operation == "consult_logs":
        return _execute(role, operation, values, ctx)
    log_root = ctx.log_root
    role_name = ROLE_NAMES[role]
    with operation_log(log_root / role_name / "logfile.jsonl", role_name, operation, "interface"):
        result = _execute(role, operation, values, ctx)
        capture_result(result)
        return result


def _execute(role, operation, values, ctx):
    if operation == "download_vc" and role in ("depositor", "borrower"):
        return credentials.download_vc(ctx, ROLE_NAMES[role], values)
    if operation in dids.OPERATIONS:
        return dids.OPERATIONS[operation](ctx, ROLE_NAMES[role], values)
    if operation == "consult_logs":
        source = values.get("log_source") or "application"
        if source == "application":
            root, name = ctx.log_root, ROLE_NAMES[role]
        elif source == "tests":
            root = settings.PROJECT_DIR / "tests"
            name = {"loan-broker": "loan_broker", "borrower": "tomador", "depositor": "depositante", "credential-issuer": "emissor_de_credenciais"}[role]
        else:
            raise ValueError("Origem de logs inválida.")
        return {"source": source, "entries": JsonLinesStore(root / name / "logfile.jsonl").read()}
    if operation == "fund_account":
        return ctx.fund_account(ROLE_NAMES[role], values)
    if operation == "consult_account":
        return ctx.ledger.rpc("account_info", account=ctx.address(ROLE_NAMES[role]), ledger_index="validated")
    handler = OPERATIONS[role].get(operation)
    if handler is None:
        raise ValueError("Operação desconhecida para este papel.")
    return handler(ctx, values)


def public_context(ctx=None):
    ctx = ctx or Context()
    accounts, warnings = {}, []
    for slug, role in ROLE_NAMES.items():
        try:
            accounts[slug] = ctx.address(role)
        except ValueError as exc:
            warnings.append(str(exc))
    policies = {}
    for role in ("depositor", "borrower"):
        try:
            policies[role] = [{"issuer": account, "credential_type": kind} for account, kind in ctx.pairs(role)]
        except (ValueError, KeyError, OSError):
            warnings.append(f"Confira rules.json para {role}.")
    state = ctx.state.read()
    return {
        "accounts": accounts, "state": {key: state[key] for key in (
            "depositor_domain_id", "borrower_domain_id", "vault_id", "loan_broker_id", "loan_id",
        ) if key in state}, "policies": policies,
        "warnings": warnings, "rules": JsonStore(ctx.rules_file).read(),
        "did_uris": {slug: state.get("did_documents", {}).get(role, {}).get("uri", "")
                     for slug, role in ROLE_NAMES.items()},
        "endpoint": settings.JSON_RPC_URL,
    }
