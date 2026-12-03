"""Peer API between role services: /poc-pistis/peer/<route>, served only on the internal peer port.

Each route belongs to the roles whose service receives it and lists the roles allowed to send it.
The sender role travels in a header and is checked against the public addresses of the payload;
authentication is the shared PISTIS_PEER_TOKEN, compared in constant time by the server.
"""

from src.pistis.application import credentials, presentations, proposals
from src.pistis.application.common import Context
from src.pistis.infrastructure.audit import operation_log

ROUTES = {
    ("GET", "state"): (("loan_broker",), ("depositante", "tomador", "emissor_de_credenciais", "verificador"),
                       lambda ctx, sender, payload: ctx.broker_public()),
    ("POST", "credential-requests"): (("emissor_de_credenciais",), ("depositante", "tomador"), credentials.receive_request),
    ("POST", "issued-credentials"): (("depositante", "tomador"), ("emissor_de_credenciais",), credentials.receive_vc),
    # The handlers narrow the senders per verifier: the Loan Broker serves only the Tomador.
    ("POST", "challenges"): (("loan_broker", "verificador"), ("depositante", "tomador"), presentations.peer_challenge),
    ("POST", "presentations"): (("loan_broker", "verificador"), ("depositante", "tomador"),
                                presentations.receive_presentation),
    ("POST", "proposals"): (("loan_broker", "tomador"), ("loan_broker", "tomador"), proposals.receive_proposal),
    ("POST", "proposals/status"): (("loan_broker", "tomador"), ("loan_broker", "tomador"), proposals.receive_status),
}


def execute(method, route, sender, payload, ctx=None):
    ctx = ctx or Context()
    spec = ROUTES.get((method, route))
    if spec is None or ctx.role not in spec[0]:
        raise LookupError(route)
    _, senders, handler = spec
    if sender not in senders or sender == ctx.role:
        raise PermissionError("Papel remetente não autorizado para esta rota.")
    if method == "GET":
        return handler(ctx, sender, payload)
    with operation_log(ctx.log_root / ctx.role / "logfile.jsonl", ctx.role, "peer:" + route, "peer:" + sender):
        return handler(ctx, sender, payload)
