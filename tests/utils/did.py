"""Manual identity and origination flow using the interface's use cases, with isolated test storage."""

import json

from src.pistis.application.common import Context
from src.pistis.application import credentials, dids
from src.pistis.application.depositante import operations as depositante
from src.pistis.application.emissor_de_credenciais import operations as issuer
from src.pistis.application.loan_broker import operations as broker
from src.pistis.application.tomador import operations as tomador
from src.pistis.infrastructure.audit import capture_result, operation_log
from src.pistis.infrastructure.storage.json_store import JsonLinesStore, JsonStore
from tests.utils.common import PROJECT_DIR, STATE_FILE, PENDING_LOAN_FILE
from tests.utils.rules import RULES_FILE

ROLES = {"loan_broker": "loan_broker", "tomador": "tomador", "depositante": "depositante",
         "emissor_de_credenciais": "emissor_de_credenciais"}
MODULES = {"loan_broker": broker, "tomador": tomador, "depositante": depositante,
           "emissor_de_credenciais": issuer}


def context():
    ctx = Context(state=JsonStore(STATE_FILE), pending=JsonStore(PENDING_LOAN_FILE),
                  rules_file=RULES_FILE, log_root=PROJECT_DIR / "tests" / "data")
    ctx.data_root = PROJECT_DIR / "tests" / "data"
    ctx.requests = JsonLinesStore(PROJECT_DIR / "tests/data/emissor_de_credenciais/pending.jsonl")
    return ctx


def read_document(path):
    """File content, or "" when path is None (the use case then generates or omits the document)."""
    if path is None:
        return ""
    file = PROJECT_DIR / path
    return file.read_text(encoding="utf-8")


def run(role, operation, values):
    ctx = context()
    app_role = ROLES[role]
    with operation_log(PROJECT_DIR / "tests" / "data" / role / "logfile.jsonl", role, operation, "tests"):
        if operation in dids.OPERATIONS:
            if operation == "did_set" and not any(values.get(k) for k in ("data", "uri", "did_document_text")):
                values["uri"] = ctx.state.read().get("did_documents", {}).get(app_role, {}).get("uri", "")
            result = dids.OPERATIONS[operation](ctx, app_role, values)
        elif operation == "request_credential":
            result = credentials.request_credential(ctx, app_role, values)
        elif operation == "download_vc" and app_role in ("depositante", "tomador"):
            result = credentials.download_vc(ctx, app_role, values)
        else:
            result = getattr(MODULES[role], operation)(ctx, values)
        capture_result(result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
