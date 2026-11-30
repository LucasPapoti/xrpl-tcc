"""Executor dos cenários do Cap. 5.

    PYTHONPATH=. python -m tests.scenarios.run --network pistis|baseline|devnet [--only C01,C03]

Cada cenário cria as próprias contas Ed25519 (seeds só em memória) e grava
evidence/<rede>/<AAAAMMDD-HHMM>/<ID>.json, mais um summary.md.
Na Devnet, as contas fixas (Emissores, Loan Broker, Depositante) e o Vault fechado
são compartilhados entre C01-C07 por causa do faucet e das fases do Vault; cada
cenário tem o próprio Tomador.
"""

import argparse
import traceback
from datetime import datetime
from pathlib import Path

from tests.scenarios.authorization import AUTHORIZATION_SCENARIOS
from tests.scenarios.confidentiality import CONFIDENTIALITY_SCENARIOS
from tests.scenarios.evidence import Context, ScenarioAbort, write_evidence, write_summary
from tests.scenarios.fixtures import new_accounts, standard_fixture, wait_close_time_after
from tests.scenarios.ledger import Ledger, RpcError, register_network_fields
from tests.scenarios.networks import NETWORKS
from tests.scenarios.rejection import BASELINE_SCENARIOS, CREDENTIAL_SCENARIOS, REFERENCE_SCENARIOS

PROJECT_DIR = Path(__file__).resolve().parents[2]
ALL = (AUTHORIZATION_SCENARIOS + CREDENTIAL_SCENARIOS + REFERENCE_SCENARIOS
       + BASELINE_SCENARIOS + CONFIDENTIALITY_SCENARIOS)


def bind(scenario, network):
    return {**scenario, "expected": scenario["expected"][network["name"]]}


def finish(ctx, directory, error=None):
    payload = ctx.payload(error)
    write_evidence(directory, payload)
    status = "ok" if payload["passou"] else "FALHOU"
    print(f"{payload['id']}: esperado {payload['esperado']} | obtido {payload['obtido']} | {status}", flush=True)
    return payload


def run_one(network, ledger, scenario, directory):
    ctx = Context(network, scenario, ledger)
    try:
        scenario["run"](ctx)
    except (ScenarioAbort, RpcError) as exc:
        return finish(ctx, directory, str(exc))
    except Exception as exc:  # erro de programação: registra e segue para o próximo cenário
        traceback.print_exc()
        return finish(ctx, directory, f"{type(exc).__name__}: {exc}")
    return finish(ctx, directory)


def run_devnet(network, ledger, scenarios, directory):
    """C01-C07 na Devnet: fixture compartilhada num Vault fechado (XLS-65.4.4)."""
    fixture_meta = {"id": "FIXTURE", "description": "Contas e Vault fechado compartilhados por C01-C07 na Devnet.",
                    "condition": "nenhuma (preparação)", "expected": "tesSUCCESS"}
    shared = Context(network, fixture_meta, ledger)
    borrowers = [f"tomador_{s['id']}" for s in scenarios]
    extra = ["emissor_externo"] + borrowers
    try:
        fx = standard_fixture(shared, extra=tuple(extra))
        shared.obtained = "tesSUCCESS"
    except (ScenarioAbort, RpcError) as exc:
        finish(shared, directory, str(exc))
        return []
    shared.objects["vault"] = ledger.entry(index=fx["vault_id"])
    finish(shared, directory)
    contexts = []
    for scenario in scenarios:
        ctx = Context(network, scenario, ledger)
        for name, wallet in shared.wallets.items():
            if not name.startswith("tomador"):
                ctx.add_wallet(name, wallet)
        ctx.add_wallet("tomador", shared.w(f"tomador_{scenario['id']}"))
        ctx.objects["fixture"] = {**fx, "evidencia": "FIXTURE.json"}
        try:
            contexts.append((ctx, scenario["prepare"](ctx, fx), None))
        except (ScenarioAbort, RpcError) as exc:
            contexts.append((ctx, None, str(exc)))
    wait_close_time_after(shared, fx["subscription"], "início da fase de investimento")
    payloads = []
    for ctx, prep, error in contexts:
        if error is None:
            try:
                ctx.note(f"LoanSet na fase de investimento (SubscriptionDate {fx['subscription']}).")
                ctx.scenario["examine"](ctx, fx, prep)
            except (ScenarioAbort, RpcError) as exc:
                error = str(exc)
        payloads.append(finish(ctx, directory, error))
    return payloads


def main():
    parser = argparse.ArgumentParser(description="Cenários de avaliação da PoC Pistis (Cap. 5).")
    parser.add_argument("--network", choices=sorted(NETWORKS), required=True)
    parser.add_argument("--only", help="IDs separados por vírgula, por exemplo C01,C03")
    args = parser.parse_args()

    network = NETWORKS[args.network]
    only = {i.strip().upper() for i in args.only.split(",")} if args.only else None
    scenarios = [bind(s, network) for s in ALL
                 if network["name"] in s["expected"] and (only is None or s["id"] in only)]
    if not scenarios:
        raise SystemExit("Nenhum cenário selecionado para esta rede.")

    added = register_network_fields(network["url"])
    relevant = [f for f in added if f in ("BorrowerDomainID", "CredentialIssuer", "VaultKind",
                                          "SubscriptionDate", "RedemptionDate")]
    print(f"Rede {network['name']} ({network['url']}); {len(added)} campos acrescentados ao codec, "
          f"entre eles {relevant or 'nenhum dos usados pelos cenários'}")
    ledger = Ledger(network["url"], network["prefix"])
    directory = PROJECT_DIR / "evidence" / network["name"] / datetime.now().strftime("%Y%m%d-%H%M")

    if network["name"] == "devnet":
        payloads = run_devnet(network, ledger, scenarios, directory)
    else:
        payloads = [run_one(network, ledger, s, directory) for s in scenarios]
    print()
    print(write_summary(directory, network, payloads))
    print(f"\nEvidência em {directory}")


if __name__ == "__main__":
    main()
