"""Teste de fumaça do perfil de rede ativo (N09): o fluxo do readme pelos scripts manuais.

Uso: PISTIS_NETWORK=privada python -m tests.redes.smoke_perfil [--out arquivo.json]

Equivalente ao ``finalizacao/scripts/t01_flow.py`` (e ao ``smoke_privada.py`` da N07), mas
pelo próprio cliente multi-rede: chama os ``main()`` dos scripts de ``tests/`` na ordem do
readme, agora com o canal da VP (N05), e grava, por transação, o tipo, os resultados
preliminar e final, o hash, o ledger, o tempo submissão→validação e o método de espera.

- Contas novas (Ed25519), só em memória (``os.environ`` do processo); estado, ``LoanSet``
  pendente, desafio/VP e logs numa pasta temporária: ``tests/state.json`` e os
  ``logfile.jsonl`` reais não mudam. Seeds nunca vão para a saída.
- Financiamento pela gênese: só nos perfis ``local`` e ``privada`` (nas redes públicas a
  submissão é bloqueada sem ``PISTIS_PUBLIC_SUBMIT=1`` e não há gênese; N10/N11).
- Ao fim, ``DIDDelete`` dos DIDs criados e os pins novos desfeitos (modo ``ipfs``).
"""

import argparse
import contextlib
import importlib
import inspect
import io
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from src.pistis.infrastructure.config import networks
from tests.cenarios import ledger as L
from tests.offchain.apoio import TrackingStore
from tests.utils import common
from tests.utils import offchain as script_off

DEFAULT_OUT = common.PROJECT_DIR / "tests" / "redes" / "output" / "N09-smoke.json"
ROLES = {"loan_broker": "LOAN_BROKER", "emissor_de_credenciais": "ISSUER",
         "depositante": "DEPOSITOR", "tomador": "BORROWER"}
STEPS = [
    ("tests.loan_broker.fund_account", None),
    ("tests.emissor_de_credenciais.fund_account", None),
    ("tests.depositante.fund_account", None),
    ("tests.tomador.fund_account", None),
    ("tests.loan_broker.create_depositor_domain", None),
    ("tests.loan_broker.create_borrower_domain", None),
    ("tests.loan_broker.create_private_vault", None),
    ("tests.loan_broker.set_loan_broker", None),
    ("tests.loan_broker.deposit_cover", None),
    ("tests.emissor_de_credenciais.issue_credential", {"ROLE": "depositante"}),
    ("tests.depositante.accept_credential", None),
    ("tests.emissor_de_credenciais.issue_credential", {"ROLE": "tomador"}),
    ("tests.tomador.accept_credential", None),
    ("tests.depositante.deposit", None),
    ("tests.loan_broker.prepare_loan", "--desafio"),
    ("tests.tomador.present_credential", None),
    ("tests.loan_broker.prepare_loan", "assina"),
    ("tests.tomador.sign_submit_loan", None),
    ("tests.tomador.consult_loan", None),
    ("tests.tomador.pay_loan", None),
    ("tests.tomador.consult_loan", None),
    ("tests.tomador.delete_loan", None),
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    profile = common.PROFILE
    if profile.funding != "genesis":
        raise SystemExit(f"perfil {profile.name}: o smoke financia pela gênese (só local/privada)")
    networks.ensure_submit_allowed(profile, common.rpc)
    rede = networks.detect(common.rpc, profile, refresh=True)
    divergente = networks.prefix_mismatch(rede, profile)
    if divergente:  # revisão N09, ponto 6
        raise SystemExit(divergente)
    wallets = {role: Wallet.create(CryptoAlgorithm.ED25519) for role in ROLES}
    env = {}
    for role, prefix in ROLES.items():
        env[f"{prefix}_SEED"] = wallets[role].seed  # só em memória
        env[f"{prefix}_ADDRESS"] = wallets[role].address
        env[f"{prefix}_PUBLIC_KEY"] = wallets[role].public_key
    records, current = [], {}
    original_submit = common.submit_signed

    def timed_submit(transaction):
        t0 = time.perf_counter()
        rec = {"passo": current["step"], "tx_type": transaction["TransactionType"],
               "account_role": next((r for r, w in wallets.items()
                                     if w.address == transaction.get("Account")), "genesis"),
               "fee": transaction.get("Fee"),
               "last_ledger_sequence": transaction.get("LastLedgerSequence")}
        try:
            result = original_submit(transaction)
        except Exception as exc:
            rec.update(result=None, erro=f"{type(exc).__name__}: {exc}",
                       espera=dict(common.LAST_WAIT))
            records.append(rec)
            raise
        rec.update(hash=result.get("hash"), ledger_index=result.get("ledger_index"),
                   result=result["meta"]["TransactionResult"],
                   submit_to_validated_s=round(time.perf_counter() - t0, 3),
                   espera=common.LAST_WAIT.get("method"))
        records.append(rec)
        return result

    original_send = L.send

    def timed_l_send(transaction, wallet, label, sequence=None):
        t0 = time.perf_counter()
        rec = original_send(transaction, wallet, label, sequence)
        records.append({"passo": current["step"], "tx_type": rec["tx_type"],
                        "account_role": next((r for r, w in wallets.items()
                                              if w.address == rec["account"]), "?"),
                        "fee": str(rec["fee_drops"]), "hash": rec["hash"],
                        "ledger_index": rec["ledger_index"], "result": rec["result"],
                        "engine_result": rec["engine_result"],
                        "last_ledger_sequence": rec["last_ledger_sequence"],
                        "submit_to_validated_s": round(time.perf_counter() - t0, 3),
                        "espera": L.LAST_WAIT.get("method")})
        return rec

    store = TrackingStore(script_off.store())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshots, erro = {}, None
    t_start = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state, pending = root / "state.json", root / "pending_loan_set.json"
        from tests.utils import rules as rules_mod
        rules = json.loads(rules_mod.RULES_FILE.read_text(encoding="utf-8"))
        for policy in ("depositor", "borrower"):  # mesmas classes, emissor novo
            for issuer in rules[policy]["issuers"]:
                issuer["address"] = wallets["emissor_de_credenciais"].address
        rules_file = root / "rules.json"
        rules_file.write_text(json.dumps(rules), encoding="utf-8")
        patches = [patch.dict(os.environ, env),
                   patch.object(common, "STATE_FILE", state),
                   patch.object(common, "TEST_LOG_ROOT", root / "logs"),
                   patch.object(common, "submit_signed", timed_submit),
                   patch.object(L, "send", timed_l_send),
                   patch.multiple(script_off, VP_CHALLENGE_FILE=root / "vp_challenge.json",
                                  VP_FILE=root / "vp.json",
                                  USED_CHALLENGES_FILE=root / "vp_challenges_used.json"),
                   patch.object(script_off, "store", return_value=store),
                   patch.object(rules_mod, "RULES_FILE", rules_file)]
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                for name, option in STEPS:
                    mod = importlib.import_module(name)
                    for attr in ("PENDING_LOAN_FILE",):
                        if hasattr(mod, attr):
                            stack.enter_context(patch.object(mod, attr, pending))
                    if hasattr(mod, "submit_signed"):
                        stack.enter_context(patch.object(mod, "submit_signed", timed_submit))
                    if isinstance(option, dict):
                        for key, value in option.items():
                            stack.enter_context(patch.object(mod, key, value))
                    label = name.replace("tests.", "") + (
                        f" ({option})" if option else "")
                    current["step"] = label
                    print(f"### {label}", flush=True)
                    t0 = time.perf_counter()
                    with contextlib.redirect_stdout(out):
                        if option == "--desafio":
                            mod.main(["--desafio"])
                        elif inspect.signature(mod.main).parameters:  # argparse: sem sys.argv
                            mod.main([])
                        else:
                            mod.main()
                    snapshots.setdefault("passos", []).append(
                        {"passo": label, "wall_s": round(time.perf_counter() - t0, 3)})
                    st = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
                    if name.endswith("sign_submit_loan"):
                        loan = common.rpc("ledger_entry", index=st["loan_id"],
                                          ledger_index="validated").get("node") or {}
                        snapshots["loan_apos_LoanSet"] = {
                            k: loan.get(k) for k in ("Borrower", "LoanBrokerID",
                                                     "PrincipalOutstanding", "CredentialIssuer",
                                                     "CredentialType")}
                    if name.endswith("delete_loan"):
                        snapshots["loan_apos_LoanDelete"] = common.rpc(
                            "ledger_entry", index=st["loan_id"],
                            ledger_index="validated").get("error")
            except Exception as exc:  # noqa: BLE001 - grava a evidência mesmo assim
                erro = f"{type(exc).__name__}: {exc}"
            finally:
                snapshots["saida_scripts"] = [line for line in out.getvalue().splitlines()
                                              if "seed" not in line.lower()][-40:]
                current["step"] = "limpeza"
                limpeza = []
                try:
                    reg = script_off.registry()
                    for role in ("emissor_de_credenciais", "tomador"):
                        if reg.ledger.did_entry(wallets[role].address) is not None:
                            res = reg.deactivate(wallets[role])
                            limpeza.append({"DIDDelete": role, "result": res.get("result")})
                except Exception as exc:  # noqa: BLE001
                    limpeza.append({"erro": repr(exc)})
                try:
                    limpeza.append({"pins_desfeitos": len(store.cleanup())})
                except Exception as exc:  # noqa: BLE001
                    limpeza.append({"erro_pins": repr(exc)})
                snapshots["limpeza"] = limpeza
    txs = [r for r in records if r.get("hash") or r.get("erro")]
    ok = sum(r.get("result") == "tesSUCCESS" for r in txs)
    tempos = sorted(r["submit_to_validated_s"] for r in txs if r.get("submit_to_validated_s"))
    loanset = next((r for r in txs if r["tx_type"] == "LoanSet"), {})
    report = {
        "meta": {"inicio_utc": datetime.fromtimestamp(t_start, timezone.utc).isoformat(),
                 "duracao_s": round(time.time() - t_start, 1), "perfil": profile.name,
                 "rpc": profile.rpc_url, "ws": profile.ws_url, "rede": rede.public(),
                 "lls_margem_cliente": profile.lls_margin, "politica_taxa": profile.fee_policy,
                 "PISTIS_STORE": os.getenv("PISTIS_STORE") or "cas",
                 "xrpl_py": version("xrpl-py"), "carimbo": stamp,
                 "contas": {r: w.address for r, w in wallets.items()},
                 "nota": "seeds só em memória; contas novas; nada gravado em tests/state.json"},
        "transacoes": records,
        "snapshots": snapshots,
        "resumo": {"transacoes": len(txs), "tesSUCCESS": ok, "erro": erro,
                   "prefixo_contraparte": rede.counterparty_prefix,
                   "loanset_ledger": loanset.get("ledger_index"),
                   "metodos_de_espera": sorted({str(r.get("espera")) for r in txs}),
                   "mediana_submit_validado_s": tempos[len(tempos) // 2] if tempos else None,
                   "max_submit_validado_s": tempos[-1] if tempos else None},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{ok}/{len(txs)} tesSUCCESS (perfil {profile.name}) -> {args.out}")
    if erro:
        print("ERRO:", erro)
    return 0 if not erro and ok == len(txs) else 1


if __name__ == "__main__":
    sys.exit(main())
