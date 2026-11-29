"""Contas de teste das redes públicas pelo faucet (N08).

Uso (autorizado na N00, 29/11/2026; os dois opt-ins valem só na linha de comando)::

    PISTIS_PUBLIC_SUBMIT=1 PISTIS_FAUCET=1 python -m tests.redes.contas --rede testnet
    PISTIS_PUBLIC_SUBMIT=1 PISTIS_FAUCET=1 python -m tests.redes.contas --rede devnet

O que faz, na ordem:

1. carrega o perfil (``networks.load_environment``) e confere o nó próprio do perfil
   (``server_info``: ``network_id`` do perfil e ``server_state = full``); lê a reserva base e
   o incremento do ``server_state``;
2. **antes de gravar qualquer seed**, confere com ``git check-ignore -v`` que o
   ``.env.<rede>`` é ignorado pelo git (senão aborta);
3. para cada papel da rede (``PAPEIS``), reaproveita a seed já gravada no ``.env.<rede>`` ou
   gera uma carteira Ed25519 local; a seed é gravada no ``.env.<rede>`` **antes** do pedido
   ao faucet (para não perder uma conta financiada) e nunca sai da máquina: o faucet recebe
   só ``{"destination": <endereço>}`` (``src/pistis/infrastructure/faucet.py``);
4. pede o faucet só para as contas que não existem no ledger validado (contas novas, ou que
   sumiram num *reset* da devnet), um pedido por vez, com ``--intervalo`` segundos entre
   pedidos; HTTP 429/503 espera o ``Retry-After`` (ou ``--espera-limite``) e repete no máximo
   ``--tentativas`` vezes, sem contornar o limite;
5. espera o ``account_info`` **validado** de cada conta pelo nó próprio e confere a mesma
   conta no servidor público da rede (``SERVIDOR_PUBLICO``);
6. grava a evidência (``--evidencia``, padrão ``C:\\Poli\\TCC\\redes\\evidencias\\
   N08-contas-<rede>.json``) só com endereços, saldos, ledger e transação de criação e
   horários; o texto é conferido contra as seeds antes de gravar.

Sem ``PISTIS_FAUCET=1`` e ``PISTIS_PUBLIC_SUBMIT=1`` no processo, as contas que faltam não são
financiadas (``FaucetDisabled``, nenhuma requisição) e o script termina com erro, depois de
registrar o estado das que já existem.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from src.pistis.infrastructure import faucet
from src.pistis.infrastructure.config import networks

REDES = ("testnet", "devnet")
# (prefixo da variável no .env.<rede>, papel). Nomes no formato do .env.example.
PAPEIS = {
    "testnet": [
        ("ISSUER", "Emissor de Credenciais A"),
        ("ISSUER_B", "Emissor de Credenciais B"),
        ("BORROWER", "Tomador"),
        ("LOAN_BROKER", "Loan Broker (só Domains)"),
        ("DEPOSITOR", "Depositante"),
        ("THIRD_PARTY", "Terceiro sem relação"),
    ],
    "devnet": [
        ("ISSUER", "Emissor de Credenciais A"),
        ("ISSUER_B", "Emissor de Credenciais B"),
        ("BORROWER", "Tomador (com credencial)"),
        ("BORROWER_B", "Tomador (sem credencial)"),
        ("LOAN_BROKER", "Loan Broker"),
        ("LOAN_BROKER_B", "Loan Broker B (A06)"),
        ("DEPOSITOR", "Depositante (com credencial)"),
        ("DEPOSITOR_B", "Depositante (sem credencial)"),
        ("THIRD_PARTY", "Terceiro sem relação"),
    ],
}
SERVIDOR_PUBLICO = {
    "testnet": "https://s.altnet.rippletest.net:51234/",
    "devnet": "https://s.devnet.rippletest.net:51234/",
}
EVIDENCIAS = Path(r"C:\Poli\TCC\redes\evidencias")
RIPPLE_EPOCH = 946_684_800
RETRY_STATUS = (429, 503)


class ContasError(RuntimeError):
    pass


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def make_rpc(url, session=None, timeout=30):
    if session is None:
        import requests as session

    def rpc(method, **params):
        response = session.post(url, json={"method": method, "params": [params]},
                                timeout=timeout)
        response.raise_for_status()
        return response.json()["result"]
    return rpc


# --- .env.<rede> --------------------------------------------------------------------------

def ensure_ignored(path, project_dir):
    """``git check-ignore -v``: devolve a regra que ignora ``path``; aborta se não houver."""
    try:
        out = subprocess.run(["git", "check-ignore", "-v", path.name], cwd=project_dir,
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ContasError(f"git check-ignore falhou ({type(exc).__name__}); nada gravado") from exc
    if out.returncode != 0 or not out.stdout.strip():
        raise ContasError(f"{path.name} NÃO é ignorado pelo git (git check-ignore rc "
                          f"{out.returncode}); nenhuma seed gravada")
    return out.stdout.strip()


def read_env(path):
    if not path.exists():
        return {}
    from dotenv import dotenv_values
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def write_env(path, rede, profile, wallets, extra, prefix):
    """Reescreve o ``.env.<rede>``: bloco gerido (URL, prefixo e contas) + chaves de fora."""
    lines = [
        f"# Perfil {rede} (N08, tests/redes/contas.py). Ignorado pelo git; NUNCA commitar.",
        "# Seeds de contas de teste da rede pública (sem valor); não reutilizar em outra rede.",
        "# PISTIS_PUBLIC_SUBMIT e PISTIS_FAUCET não valem aqui: só na linha de comando.",
        f"PISTIS_JSON_RPC_URL={profile.rpc_url}",
        f"PISTIS_COUNTERPARTY_PREFIX={prefix}",
        "",
    ]
    managed = {"PISTIS_JSON_RPC_URL", "PISTIS_COUNTERPARTY_PREFIX"}
    for var, papel in PAPEIS[rede]:
        w = wallets[var]
        lines += [f"# {papel}", f"{var}_SEED={w.seed}", f"{var}_ADDRESS={w.address}",
                  f"{var}_PUBLIC_KEY={w.public_key}", ""]
        managed |= {f"{var}_SEED", f"{var}_ADDRESS", f"{var}_PUBLIC_KEY"}
    others = {k: v for k, v in extra.items() if k not in managed}
    if others:
        lines.append("# Outras chaves (preservadas)")
        lines += [f"{k}={v}" for k, v in others.items()]
        lines.append("")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)


def load_wallets(rede, env):
    """Carteiras do ``.env.<rede>`` (seed → endereço conferido) ou novas (Ed25519)."""
    wallets, novas = {}, []
    for var, _ in PAPEIS[rede]:
        seed = env.get(f"{var}_SEED")
        if seed:
            w = Wallet.from_seed(seed)
            addr = env.get(f"{var}_ADDRESS")
            if addr and addr != w.address:
                raise ContasError(f"{var}_ADDRESS não corresponde à {var}_SEED no .env.{rede}")
        else:
            w = Wallet.create(CryptoAlgorithm.ED25519)
            novas.append(var)
        wallets[var] = w
    return wallets, novas


# --- ledger -------------------------------------------------------------------------------

def check_node(rpc, profile):
    info = rpc("server_info")["info"]
    node_id = networks.check_server_network(info, profile)
    if info.get("server_state") not in ("full", "proposing", "validating"):
        raise ContasError(f"nó {profile.rpc_url} em server_state={info.get('server_state')} "
                          "(esperado full)")
    if info.get("amendment_blocked"):
        raise ContasError(f"nó {profile.rpc_url} amendment_blocked")
    state = rpc("server_state")["state"]
    vl = state.get("validated_ledger") or {}
    return {
        "rpc": profile.rpc_url, "network_id": node_id, "build_version": info.get("build_version"),
        "server_state": info.get("server_state"), "peers": info.get("peers"),
        "validated_ledger": vl.get("seq"),
        "reserve_base_drops": int(vl["reserve_base"]), "reserve_inc_drops": int(vl["reserve_inc"]),
        "base_fee_drops": int(vl["base_fee"]) if "base_fee" in vl else None,
    }


def account_root(rpc, address):
    """``AccountRoot`` validado ou ``None`` (``actNotFound``)."""
    result = rpc("account_info", account=address, ledger_index="validated")
    if result.get("error") == "actNotFound":
        return None, result.get("ledger_index")
    if result.get("error"):
        raise ContasError(f"account_info {address}: {result.get('error')}")
    return result["account_data"], result.get("ledger_index")


def wait_validated(rpc, address, timeout, poll_s):
    deadline = time.monotonic() + timeout
    while True:
        data, _ = account_root(rpc, address)
        if data is not None:
            return data
        if time.monotonic() >= deadline:
            raise ContasError(f"{address}: sem account_info validado em {timeout:.0f} s")
        time.sleep(poll_s)


def creation(rpc, data, fallback_rpc=None):
    """Ledger, transação e horário de criação: o ``PreviousTxn*`` da conta recém-criada,
    confirmado pela ``tx`` (``CreatedNode`` ``AccountRoot`` da conta, validada).

    O nó próprio guarda poucos ledgers (``online_delete``); se ele não tiver mais a ``tx``,
    consulta ``fallback_rpc`` (o servidor público da rede). ``fonte_criacao`` diz qual
    respondeu."""
    out = {"ledger_criacao": data.get("PreviousTxnLgrSeq"), "tx_criacao": data.get("PreviousTxnID"),
           "horario_criacao": None, "criacao_confirmada": False, "fonte_criacao": None}
    for fonte, call in (("no_proprio", rpc), ("servidor_publico", fallback_rpc)):
        if call is None:
            continue
        try:
            tx = call("tx", transaction=data["PreviousTxnID"])
        except Exception:  # noqa: BLE001 - tenta a próxima fonte
            continue
        if tx.get("error") or not tx.get("validated"):
            continue
        nodes = (tx.get("meta") or {}).get("AffectedNodes") or []
        created = any((n.get("CreatedNode") or {}).get("LedgerEntryType") == "AccountRoot"
                      and (n["CreatedNode"].get("NewFields") or {}).get("Account") == data["Account"]
                      for n in nodes)
        out["criacao_confirmada"] = bool(created)
        out["fonte_criacao"] = fonte
        out["ledger_criacao"] = tx.get("ledger_index", out["ledger_criacao"])
        if tx.get("close_time_iso"):
            out["horario_criacao"] = tx["close_time_iso"]
        elif tx.get("date") is not None:
            out["horario_criacao"] = datetime.fromtimestamp(
                int(tx["date"]) + RIPPLE_EPOCH, timezone.utc).isoformat().replace("+00:00", "Z")
        break
    return out


# --- faucet -------------------------------------------------------------------------------

def pedir_faucet(address, profile, session, tentativas, espera_limite, log):
    """Um pedido ao faucet (com repetição só para 429/503); registra só metadados."""
    for tentativa in range(1, tentativas + 1):
        t0 = time.monotonic()
        rec = {"address": address, "inicio": agora(), "tentativa": tentativa}
        try:
            resp = faucet.fund(address, profile, session=session)
        except faucet.FaucetError as exc:
            rec.update({"http": exc.status_code, "erro": str(exc), "limites": exc.limits,
                        "duracao_s": round(time.monotonic() - t0, 3)})
            log.append(rec)
            if exc.status_code in RETRY_STATUS and tentativa < tentativas:
                espera = exc.retry_after or espera_limite
                print(f"  faucet HTTP {exc.status_code}: esperando {espera:.0f} s "
                      f"(tentativa {tentativa}/{tentativas})", flush=True)
                time.sleep(espera)
                continue
            raise
        rec.update({"http": 200, "duracao_s": round(time.monotonic() - t0, 3),
                    "amount_xrp": resp.get("amount"),
                    "tx_hash": resp.get("transactionHash") or resp.get("hash")})
        account = resp.get("account") or {}
        got = account.get("address") or account.get("classicAddress")
        if got and got != address:
            raise ContasError(f"faucet financiou {got}, e não {address}")
        log.append(rec)
        return rec
    raise ContasError("faucet: tentativas esgotadas")


# --- principal ----------------------------------------------------------------------------

def run(rede, project_dir=None, evidencia=None, intervalo=10.0, tentativas=3,
        espera_limite=60.0, timeout=180.0, poll_s=2.0, publico_url=None, session=None,
        check_ignored=ensure_ignored, out=print):
    if rede not in REDES:
        raise ContasError(f"rede {rede!r} inválida (use {REDES})")
    project_dir = Path(project_dir or networks.PROJECT_DIR)
    os.environ["PISTIS_NETWORK"] = rede
    profile = networks.load_environment(rede, project_dir=project_dir, force=True)
    if not profile.public or profile.funding != "faucet":
        raise ContasError(f"perfil {rede} não é público com faucet")
    rpc = make_rpc(profile.rpc_url, session)
    node = check_node(rpc, profile)
    out(f"nó próprio {profile.rpc_url}: {node['build_version']}, network_id "
        f"{node['network_id']}, {node['server_state']}, ledger {node['validated_ledger']}")

    detected = networks.detect(rpc, profile, refresh=True)
    node["counterparty_prefix"] = detected.counterparty_prefix
    node["prefix_source"] = detected.prefix_source
    node["amendments"] = detected.amendments

    env_path = project_dir / f".env.{rede}"
    regra = check_ignored(env_path, project_dir)  # antes de gravar qualquer seed
    out(f"{env_path.name} ignorado pelo git: {regra}")
    env = read_env(env_path)
    wallets, novas = load_wallets(rede, env)
    write_env(env_path, rede, profile, wallets, env, detected.counterparty_prefix)  # antes do faucet

    faucet_log, contas, erros = [], [], []
    faltam, financiadas = [], set()
    for var, papel in PAPEIS[rede]:
        data, _ = account_root(rpc, wallets[var].address)
        if data is None:
            faltam.append(var)
    out(f"contas: {len(PAPEIS[rede])} ({len(novas)} novas no .env; {len(faltam)} sem conta no "
        "ledger validado)")
    if faltam and not faucet.enabled(profile):
        erros.append("faucet desligado: faltam " + ", ".join(faltam) + " (PISTIS_PUBLIC_SUBMIT=1 "
                     "PISTIS_FAUCET=1 na linha de comando)")
    else:
        for i, var in enumerate(faltam):
            if i:
                time.sleep(intervalo)
            try:
                rec = pedir_faucet(wallets[var].address, profile, session, tentativas,
                                   espera_limite, faucet_log)
            except faucet.FaucetError as exc:  # para de pedir; registra o que já existe
                erros.append(f"faucet {var}: {exc} (tentativas esgotadas; rodar de novo "
                             "mais tarde reaproveita as seeds)")
                break
            rec["var"] = var
            financiadas.add(var)
            out(f"  faucet {var}: {wallets[var].address} ({rec.get('amount_xrp')} XRP, "
                f"{rec['duracao_s']} s)")

    pub_rpc = make_rpc(publico_url or SERVIDOR_PUBLICO[rede], session)
    for var, papel in PAPEIS[rede]:
        address = wallets[var].address
        if var in faltam and var not in financiadas:
            contas.append({"var": var, "papel": papel, "address": address, "existe": False})
            continue
        data = wait_validated(rpc, address, timeout, poll_s)
        reg = {"var": var, "papel": papel, "address": address, "existe": True,
               "criada_nesta_execucao": var in faltam,
               "saldo_drops": int(data["Balance"]), "saldo_xrp": int(data["Balance"]) / 1e6,
               "sequence": data.get("Sequence"), "owner_count": data.get("OwnerCount", 0),
               **creation(rpc, data, pub_rpc), "conferida_em": agora()}
        try:
            pdata, pledger = account_root(pub_rpc, address)
            reg["publico"] = {"existe": pdata is not None, "ledger": pledger,
                              "saldo_drops": int(pdata["Balance"]) if pdata else None,
                              "previous_txn_lgr_seq": pdata.get("PreviousTxnLgrSeq") if pdata else None}
        except Exception as exc:  # noqa: BLE001 - registrado, não escondido
            reg["publico"] = {"erro": type(exc).__name__}
        contas.append(reg)
        out(f"  {var:<14} {address} {reg['saldo_xrp']:.6f} XRP, ledger {reg['ledger_criacao']}, "
            f"público: {reg['publico'].get('existe')}")

    reserva = {"base_xrp": node["reserve_base_drops"] / 1e6,
               "incremento_xrp": node["reserve_inc_drops"] / 1e6,
               "fonte": "server_state.validated_ledger do nó próprio"}
    evid = {
        "tarefa": "N08", "rede": rede, "gerado_em": agora(), "no_proprio": node,
        "servidor_publico": publico_url or SERVIDOR_PUBLICO[rede],
        "faucet_url": profile.faucet_url, "reserva": reserva,
        "contas": contas, "faucet_pedidos": faucet_log, "erros": erros,
        "observacao": "Sem seeds: só endereços, saldos, ledgers/transações de criação e horários.",
    }
    text = json.dumps(evid, ensure_ascii=False, indent=2)
    for w in wallets.values():  # nunca uma seed na evidência
        if w.seed in text or w.private_key in text:
            raise ContasError("seed/chave privada na evidência: nada gravado")
    evidencia = Path(evidencia or EVIDENCIAS / f"N08-contas-{rede}.json")
    evidencia.parent.mkdir(parents=True, exist_ok=True)
    try:  # histórico dos pedidos ao faucet: acumula entre execuções
        anteriores = json.loads(evidencia.read_text(encoding="utf-8")).get("faucet_pedidos") or []
    except (OSError, ValueError):
        anteriores = []
    if anteriores:
        evid["faucet_pedidos"] = anteriores + faucet_log
        text = json.dumps(evid, ensure_ascii=False, indent=2)
        for w in wallets.values():
            if w.seed in text or w.private_key in text:
                raise ContasError("seed/chave privada na evidência: nada gravado")
    evidencia.write_text(text + "\n", encoding="utf-8")
    out(f"evidência: {evidencia}")
    if erros:
        raise ContasError("; ".join(erros))
    if not all(c.get("publico", {}).get("existe") for c in contas):
        out("AVISO: alguma conta não apareceu no servidor público (ver evidência)")
    return evid


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rede", required=True, choices=REDES)
    parser.add_argument("--evidencia", help="JSON de saída (sem seeds)")
    parser.add_argument("--intervalo", type=float, default=10.0,
                        help="segundos entre pedidos ao faucet (padrão 10)")
    parser.add_argument("--tentativas", type=int, default=3,
                        help="tentativas por conta em HTTP 429/503 (padrão 3)")
    parser.add_argument("--espera-limite", type=float, default=60.0,
                        help="espera em 429/503 sem Retry-After (padrão 60 s)")
    parser.add_argument("--timeout", type=float, default=180.0,
                        help="espera pelo account_info validado, por conta (padrão 180 s)")
    args = parser.parse_args(argv)
    try:
        run(args.rede, evidencia=args.evidencia, intervalo=args.intervalo,
            tentativas=args.tentativas, espera_limite=args.espera_limite, timeout=args.timeout)
    except (ContasError, networks.NetworkError, faucet.FaucetDisabled, faucet.FaucetError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
