"""VP do Tomador para o Loan Broker (N05), pelo canal off-chain dos scripts.

Lê o desafio do Loan Broker (``tests/vp_challenge.json``: ``challenge`` e ``domain`` =
``VaultID``), lê o ``URI`` da própria Credential no ledger validado, baixa o texto
cifrado do armazenamento (``PISTIS_STORE``), decifra a VC e grava a VP assinada em
``tests/vp.json``. Nenhuma transação é enviada.

Uso: python -m tests.tomador.present_credential
"""

from tests.utils.common import address, rpc, text_hex, wallet, logged_operation
from tests.utils.rules import default_credential_type

SEED = None
ISSUER_ADDRESS = None
CREDENTIAL_TYPE = None


@logged_operation("tomador", "present_credential")
def main():
    from src.pistis.offchain.flow import holder_presentation, identity_for
    from tests.utils.offchain import VP_CHALLENGE_FILE, VP_FILE, read_json, registry, write_json

    request = read_json(VP_CHALLENGE_FILE)
    holder_wallet = wallet("tomador", SEED)
    issuer = ISSUER_ADDRESS or address("emissor_de_credenciais")
    credential_type = CREDENTIAL_TYPE or default_credential_type("tomador", issuer)
    result = rpc("ledger_entry", credential={"subject": holder_wallet.address, "issuer": issuer,
                                             "credential_type": text_hex(credential_type)},
                 ledger_index="validated")
    if not result.get("node"):
        raise ValueError(f"Credential do Tomador não encontrada: {result.get('error')}")
    reg = registry()
    vp, uri = holder_presentation(reg.store, result["node"],
                                  identity_for(holder_wallet, reg.network),
                                  request["challenge"], request["domain"])
    write_json(VP_FILE, vp)
    print(f"VC lida de {uri}; VP gravada em {VP_FILE} (domain {request['domain']})")


if __name__ == "__main__":
    main()
