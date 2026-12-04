from threading import Lock

from src.pistis.application.common import PUBLIC_STATE_KEYS, ROLE_OF, Context, policy_pairs
from src.pistis.application.loan_broker import operations as broker
from src.pistis.application.depositante import operations as depositante
from src.pistis.application.tomador import operations as tomador
from src.pistis.application.emissor_de_credenciais import operations as issuer
from src.pistis.application.verificador import operations as verifier
from src.pistis.application import credentials, dids
from src.pistis.infrastructure.config import settings
from src.pistis.infrastructure.ledger import LedgerError
from src.pistis.infrastructure.audit import capture_result, operation_log
from src.pistis.infrastructure.storage.json_store import JsonLinesStore

LOCK = Lock()
ROLE_NAMES = {"loan-broker": "loan_broker", "depositante": "depositante", "tomador": "tomador",
              "emissor-de-credenciais": "emissor_de_credenciais", "verificador": "verificador"}
OPERATIONS = {
    "loan-broker": {name: getattr(broker, name) for name in (
        "create_depositante_domain", "create_tomador_domain", "create_private_vault",
        "set_loan_broker", "deposit_cover", "withdraw_cover", "prepare_loan",
        "discard_proposal", "consult_vault", "consult_domain", "set_tomador_domain",
        "delete_loan_broker", "delete_vault", "delete_permissioned_domain",
        "consult_rules", "save_rules", "list_proposals", "accept_proposal",
        "issue_challenge", "verify_presentation", "list_presentations",
    )},
    "depositante": {name: getattr(depositante, name) for name in (
        "request_credential", "list_vcs", "request_attestation", "pending_credentials", "active_credentials",
        "accept_credential", "deposit", "withdraw", "consult_vault",
    )},
    "tomador": {name: getattr(tomador, name) for name in (
        "request_credential", "list_vcs", "request_attestation", "pending_credentials", "active_credentials",
        "accept_credential", "present_credential", "sign_submit_loan", "prepare_loan", "list_proposals",
        "discard_proposal", "pay_loan", "consult_loan", "consult_vault", "delete_loan",
    )},
    "emissor-de-credenciais": {name: getattr(issuer, name) for name in ("list_requests", "consult_request", "download_vp", "issue_credential", "revoke_credential", "consult_credentials")},
    "verificador": {name: getattr(verifier, name) for name in (
        "issue_challenge", "list_presentations", "verify_and_attest", "list_attestations",
        "sync_attestations", "revoke_attestation", "consult_policy", "publish_policy",
    )},
}


def execute(role, operation, values, ctx=None):
    if role not in OPERATIONS:
        raise ValueError("Papel desconhecido.")
    ctx = ctx or Context()
    if ctx.service and ROLE_NAMES[role] != ctx.role:
        raise ValueError(f"Este serviço é {ROLE_OF[ctx.role]} e não executa operações {ROLE_OF[ROLE_NAMES[role]]}; "
                         "use o serviço desse papel.")
    if operation == "consult_logs":
        return _execute(role, operation, values, ctx)
    log_root = ctx.log_root
    role_name = ROLE_NAMES[role]
    with operation_log(log_root / role_name / "logfile.jsonl", role_name, operation, "interface"):
        result = _execute(role, operation, values, ctx)
        capture_result(result)
        return result


def _execute(role, operation, values, ctx):
    if operation == "download_vc" and role in ("depositante", "tomador"):
        return credentials.download_vc(ctx, ROLE_NAMES[role], values)
    if operation in dids.OPERATIONS:
        return dids.OPERATIONS[operation](ctx, ROLE_NAMES[role], values)
    if operation == "consult_logs":
        source = values.get("log_source") or "application"
        if source == "application":
            root, name = ctx.log_root, ROLE_NAMES[role]
        elif source == "tests":
            root = settings.PROJECT_DIR / "tests" / "data"
            name = ROLE_NAMES[role]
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


def account_identity(ctx, role, account, state):
    published = state.get("did_documents", {}).get(ROLE_NAMES[role], {})
    info = {"did": dids.did_id(account), "did_status": "Não foi possível verificar",
            "did_uri": published.get("uri", ""), "vc_uris": [], "credentials_status": ""}
    if role == "emissor-de-credenciais":
        info["methodology_uri"] = state.get("methodology_uri", "")
    if role in ("depositante", "tomador"):
        # VCs received from the Issuer: the holder's local record, not the ledger.
        info["credentials"] = []
        try:
            info["vc_uris"] = credentials.received_vcs(ctx, ROLE_NAMES[role])
        except (ValueError, OSError, KeyError):
            info["credentials_status"] = "Não foi possível ler as VCs recebidas."
    if role == "verificador":
        try:
            info["attestations_count"] = len(verifier.store(ctx, "attestations.jsonl").read())
        except (ValueError, OSError):
            info["attestations_count"] = None
    try:
        ledger_hash, close_time = credentials.snapshot(ctx)
        result = ctx.ledger.rpc("account_objects", account=account, type="did", ledger_hash=ledger_hash)
        node = next((obj for obj in result["account_objects"] if obj.get("LedgerEntryType") == "DID"), None)
        info["did_status"] = "Registrado" if node else "Não registrado"
        if node:
            info["did_uri"] = bytes.fromhex(node.get("URI", "")).decode("utf-8") or info["did_uri"]
    except LedgerError as exc:
        if str(exc) == "actNotFound":
            info["did_status"] = "Não registrado"
        return info
    except (ValueError, KeyError, UnicodeError):
        return info
    if role in ("depositante", "tomador"):
        try:
            info["credentials"] = [credentials.describe_credential(obj, close_time)
                                   for obj in credentials.account_credentials(ctx, account, ledger_hash)
                                   if obj.get("Subject") == account]
            if not info["credentials"]:
                info["credentials_status"] = info["credentials_status"] or "Nenhuma Credential no ledger para esta conta."
        except (LedgerError, ValueError, KeyError):
            info["credentials_status"] = "Não foi possível consultar as Credentials no ledger."
    return info


def public_context(ctx=None, role=None):
    ctx = ctx or Context()
    requested_role = role
    accounts, warnings = {}, []
    for slug, role in ROLE_NAMES.items():
        try:
            accounts[slug] = ctx.address(role)
        except ValueError as exc:
            warnings.append(str(exc))
    try:
        broker = ctx.broker_public()
    except (ValueError, OSError) as exc:
        broker = {"state": {}, "rules": {}}
        warnings.append(str(exc) if isinstance(exc, ValueError) else "Confira rules.json do Loan Broker.")
    policies = {}
    for role in ("depositante", "tomador"):
        try:
            policies[role] = [{"issuer": account, "credential_type": kind}
                              for account, kind in policy_pairs(broker["rules"], role)]
        except (ValueError, KeyError, TypeError):
            warnings.append(f"Confira rules.json para {role}.")
    state = ctx.state.read()
    # In service mode the domains, Vault and LoanBroker come from the Loan Broker; own entries take precedence.
    public = {**broker["state"], **{key: state[key] for key in PUBLIC_STATE_KEYS if key in state}}
    return {
        "accounts": accounts, "state": public, "policies": policies,
        "warnings": warnings, "rules": broker["rules"],
        "did_uris": {slug: state.get("did_documents", {}).get(role, {}).get("uri", "")
                     for slug, role in ROLE_NAMES.items()},
        "endpoint": settings.JSON_RPC_URL, "service_role": ctx.role,
        "account_identity": account_identity(ctx, requested_role, accounts[requested_role], state)
                            if requested_role in ROLE_NAMES and requested_role in accounts else None,
    }
