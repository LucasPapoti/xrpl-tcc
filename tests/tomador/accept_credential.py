"""CredentialAccept do Tomador; em seguida (N05) publica o DID do Tomador (``DIDSet``).

``--sem-did`` (ou ``SEM_DID = True``) reproduz o comportamento antigo (só o aceite).
Uso: python -m tests.tomador.accept_credential [--sem-did]
"""

import argparse

from tests.utils.common import address, send, text_hex, wallet, logged_operation
from tests.utils.rules import default_credential_type

SEED = None
ISSUER_ADDRESS = None
CREDENTIAL_TYPE = None
SEM_DID = False


def publish_holder_did():
    from src.pistis.offchain.flow import ensure_did, identity_for
    from tests.utils.offchain import registry

    reg = registry()
    holder_wallet = wallet("tomador", SEED)
    out = ensure_did(reg, identity_for(holder_wallet, reg.network), holder_wallet)
    print(f"DID do Tomador: {out['did']} ({'publicado' if out['publicado'] else 'já publicado'})"
          + (f"; {out['motivo']}" if out.get("motivo") else ""))
    return out


@logged_operation("tomador", "accept_credential")
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sem-did", action="store_true", help="não publica o DID do Tomador")
    args = parser.parse_args(argv)
    issuer = ISSUER_ADDRESS or address("emissor_de_credenciais")
    credential_type = CREDENTIAL_TYPE or default_credential_type("tomador", issuer)
    send({
        "TransactionType": "CredentialAccept",
        "Issuer": issuer,
        "CredentialType": text_hex(credential_type),
    }, "tomador", SEED)
    if not (args.sem_did or SEM_DID):
        publish_holder_did()


if __name__ == "__main__":
    main()
