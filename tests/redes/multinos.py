"""N16: cada parte no seu nó na testnet (T1 e T2), com a identidade do Pistis.

Rodar (opt-in de submissão pública **só** na linha de comando; IPFS só offline)::

    PISTIS_NETWORK=testnet python -m tests.redes.multinos peers --saida <pasta> --rotulo antes-j1
    PISTIS_NETWORK=testnet PISTIS_PUBLIC_SUBMIT=1 python -m tests.redes.multinos medir \
        --janela j1 --condicao par --n 30 --saida <pasta>
    PISTIS_NETWORK=testnet python -m tests.redes.multinos agregar --saida <pasta>
    PISTIS_NETWORK=testnet PISTIS_PUBLIC_SUBMIT=1 python -m tests.redes.multinos limpar \
        --saida <pasta>

Na N10 as 6 contas assinavam localmente e submetiam tudo por **um** nó próprio (T1). Aqui as
partes ficam em nós diferentes, e a contraparte lê o que a outra fez **pelo próprio nó**:

- direção **A**: Emissor → T1 (``DIDSet``, ``CredentialCreate``, ``CredentialDelete``,
  ``DIDDelete``); Tomador e Loan Broker → T2 (``DIDSet`` do Tomador, leitura da Credential e
  ``CredentialAccept``; ``PermissionedDomainSet`` com o par (Emissor, ``CREDIT-ELIG:B``),
  desafio da VP e verificação lendo Credential e DIDs do T2 num mesmo ledger validado);
- direção **B**: os papéis trocam de nó (Emissor → T2; Tomador e Loan Broker → T1).

As direções são intercaladas ABBA (``direcao(i)``). Em cada iteração, um terceiro sem chave
resolve o DID do Emissor em T1, T2 e no servidor público.

Medidas por transação: submissão no nó X → validada no cliente (``Waiter`` do próprio nó X)
e, por três ouvintes WebSocket permanentes (``accounts_proposed`` + ``accounts`` +
``ledger``) em T1, T2 e ``s.altnet``, a primeira chegada como proposta e como validada em
cada servidor. *Handoff*: ``CredentialCreate`` submetido no nó do Emissor → Credential no
ledger validado do nó do Tomador (sondagem a 50 ms) → ``CredentialAccept`` submetido no nó do
Tomador → aceite validado visto no nó do Emissor (ouvinte e sondagem). Revogação:
``CredentialDelete`` no nó do Emissor → Credential ausente no ledger validado do nó do Loan
Broker → VP rejeitada lá.

``--condicao``: ``par`` (``t2.cfg`` com ``[ips_fixed] 127.0.0.1 51236``: T2 é par direto do
T1) ou ``sem-par`` (T2 reiniciado com uma cópia do ``t2.cfg`` sem ``[ips_fixed]``). O
``peers`` grava, antes e depois de cada janela, se T1 e T2 são pares diretos (pela chave
pública do nó) e quantos pares de cada um são o servidor público (só contagens; nenhum IP de
terceiros é gravado).

Regras herdadas da N10: só ``tesSUCCESS`` validado entra nas estatísticas;
``terQUEUED``/``tel*``/``tef*`` ficam listadas e fora; mediana, p95 e IC 95 % da mediana por
*bootstrap*. As seeds ficam só em memória; o texto de cada arquivo é conferido contra elas
antes de gravar (``testnet.gravar_json``/``gravar_csv``).
"""

import argparse
import csv
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import requests
from xrpl.core.binarycodec import encode, encode_for_signing
from xrpl.core.keypairs import sign as sign_message

from src.pistis.infrastructure.config import networks
from src.pistis.offchain import (
    Identity, IpfsStore, RpcLedger, XrplDIDRegistry, create_presentation,
)
from src.pistis.offchain.did import network_for_profile
from src.pistis.offchain.flow import (
    broker_check, ensure_did, ensure_issuer_did, holder_presentation, new_challenge,
    prepare_issuance, read_credential,
)
from tests.cenarios import ambiente as A
from tests.cenarios.desempenho import estat
from tests.offchain.apoio import METHODOLOGY as METHODOLOGY_DOC, TrackingStore, pins
from tests.offchain.demo import CLAIMS
from tests.redes import testnet as TN
from tests.utils.common import PROFILE, text_hex

NOS = {
    "t1": {"rpc": "http://127.0.0.1:5105/", "ws": "ws://127.0.0.1:6105",
           "admin": "http://127.0.0.1:5115/", "log": "/var/log/xrpld-t1/debug.log"},
    "t2": {"rpc": "http://127.0.0.1:5106/", "ws": "ws://127.0.0.1:6106",
           "admin": "http://127.0.0.1:5116/", "log": "/var/log/xrpld-t2/debug.log"},
}
OUTRO = {"t1": "t2", "t2": "t1"}
LLS_MARGIN = 20
POLL_S = 0.05
EXCLUIR = TN.EXCLUIR
NAO_INCLUIDA = ("tem", "tef", "tel")
TX_CAMPOS = [
    "janela", "condicao", "iteracao", "direcao", "experimento", "rotulo", "tx_type", "papel",
    "account", "no_submissao", "no_outro", "hash", "sequence", "fee_drops", "blob_bytes",
    "last_ledger_sequence", "t_submit_utc", "t_submit_epoch", "ledger_aberto_na_submissao",
    "ledger_validado_na_submissao", "engine_result", "resultado", "incluida", "ledger_index",
    "ledgers_ate_validar", "submit_rpc_ms", "submit_validado_ms", "metodo_espera",
    "t1_proposta_ms", "t1_validada_ms", "t2_proposta_ms", "t2_validada_ms",
    "publico_proposta_ms", "publico_validada_ms", "owner_count_antes", "owner_count_depois",
    "delta_owner_count", "delta_saldo_drops", "contraparte_papel",
    "contraparte_delta_owner_count", "objetos_criados", "objetos_removidos", "excluida", "nota",
    "explorador",
]
ROTULOS = {  # rótulo da linha -> chave estável para a agregação
    "DIDSet Emissor": "DIDSet (Emissor)", "DIDSet Tomador": "DIDSet (Tomador)",
    "PermissionedDomainSet": "PermissionedDomainSet (1 par)",
    "CredentialCreate": "CredentialCreate", "CredentialAccept": "CredentialAccept",
    "CredentialDelete": "CredentialDelete (Emissor)", "DIDDelete Emissor": "DIDDelete (Emissor)",
    "DIDDelete Tomador": "DIDDelete (Tomador)",
    "PermissionedDomainDelete": "PermissionedDomainDelete",
}
# chaves equivalentes no agregado da N10 (N10-testnet.json, "por_transacao")
N10_EQUIV = {
    "DIDSet (Emissor)": "T-DID1 DIDSet", "DIDDelete (Emissor)": "T-DID1 DIDDelete",
    "CredentialCreate": "T-CRED1 CredentialCreate", "CredentialAccept": "T-CRED1 CredentialAccept",
    "CredentialDelete (Emissor)": "T-CRED1 CredentialDelete",
    "PermissionedDomainSet (1 par)": "T-DOM1 1", "PermissionedDomainDelete": "T-DOM1 1-delete",
}


def agora():
    return TN.agora()


def direcao(i):
    """ABBA: 0→A, 1→B, 2→B, 3→A, 4→A, ..."""
    return "A" if i % 4 in (0, 3) else "B"


def papeis_por_no(d):
    """Nó do Emissor e nó do Tomador/Loan Broker na direção ``d``."""
    if d not in ("A", "B"):
        raise ValueError(f"direção inválida: {d!r}")
    return ("t1", "t2") if d == "A" else ("t2", "t1")


def tx_hash(blob_hex):
    """Hash da transação assinada (SHA-512Half do prefixo ``TXN\\0`` + blob)."""
    return hashlib.sha512(bytes.fromhex("54584E00" + blob_hex)).digest()[:32].hex().upper()


def ms(a, b):
    return round((a - b) * 1000, 1) if a is not None and b is not None else None


# --- nós ---------------------------------------------------------------------------------------

class No:
    """Cliente de um nó próprio (RPC, WS e porta admin local), com o perfil ``testnet``."""

    def __init__(self, nome, cfg):
        self.nome = nome
        self.rpc_url, self.ws_url, self.admin_url = cfg["rpc"], cfg["ws"], cfg["admin"]
        self.log = cfg["log"]
        self.profile = replace(PROFILE, rpc_url=self.rpc_url, ws_url=self.ws_url)
        self._s = requests.Session()
        self._a = requests.Session()

    reconexoes = 0  # leituras repetidas depois de o nó fechar a conexão HTTP ociosa

    def _post(self, sessao, url, method, params):
        """Uma nova tentativa só para leituras: o ``submit`` nunca é repetido às cegas.

        Na j3 o T2 fechou a conexão *keep-alive* ociosa antes de uma leitura
        (``RemoteDisconnected``), e duas iterações caíram sem transação perdida; a partir da
        j4 a leitura é repetida uma vez numa conexão nova (contado em ``reconexoes``).
        """
        for tentativa in (1, 2):
            try:
                resp = sessao.post(url, json={"method": method, "params": [params]}, timeout=30)
                break
            except requests.ConnectionError:
                if method == "submit" or tentativa == 2:
                    raise
                No.reconexoes += 1
        resp.raise_for_status()
        return resp.json()["result"]

    def rpc(self, method, **params):
        return self._post(self._s, self.rpc_url, method, params)

    def admin(self, method, **params):
        return self._post(self._a, self.admin_url, method, params)

    def conferir(self, submeter=True):
        """``network_id`` 1, ``full``, sem *amendment block*, DID ativo; opt-in de submissão."""
        info = self.rpc("server_info")["info"]
        node_id = networks.check_server_network(info, self.profile)
        if node_id != 1:
            raise SystemExit(f"{self.nome}: network_id {node_id} (esperado 1, testnet)")
        if info.get("server_state") != "full" or info.get("amendment_blocked"):
            raise SystemExit(f"{self.nome}: {info.get('server_state')} / amendment_blocked="
                             f"{info.get('amendment_blocked')}")
        if submeter:
            networks.ensure_submit_allowed(self.profile, self.rpc)
        rede = networks.detect(self.rpc, self.profile, refresh=True)
        if not rede.did or rede.amendments.get("Credentials") is not True \
                or rede.amendments.get("PermissionedDomains") is not True:
            raise SystemExit(f"{self.nome}: DID/Credentials inativo")
        return {"network_id": node_id, "rede": rede.public(), "pubkey_node":
                info.get("pubkey_node"), "estado": TN.estado_no(self.rpc)}

    def validado(self):
        return int(self.rpc("ledger", ledger_index="validated")["ledger"]["ledger_index"])

    def conta(self, address):
        data = self.rpc("account_info", account=address, ledger_index="validated")[
            "account_data"]
        return int(data["OwnerCount"]), int(data["Balance"])

    def credencial(self, subject, issuer, ctype_hex):
        r = self.rpc("ledger_entry", credential={"subject": subject, "issuer": issuer,
                                                 "credential_type": ctype_hex},
                     ledger_index="validated")
        return r.get("node"), r.get("ledger_index")


# --- pares (T1 ↔ T2, servidor público) -----------------------------------------------------------

def analisar_pares(peers_por_no, pubkeys, ips_publicos):
    """Conclusões sem IPs de terceiros: nº de pares, T1↔T2 direto, pares que são o público."""
    out = {}
    for nome, peers in peers_por_no.items():
        outro = OUTRO[nome]
        chave_outro = pubkeys.get(outro)
        direto = [p for p in peers if chave_outro and p.get("public_key") == chave_outro]
        publicos = sum(1 for p in peers
                       if str(p.get("address", "")).rsplit(":", 1)[0].strip("[]") in ips_publicos)
        loopback = [p.get("address") for p in peers
                    if str(p.get("address", "")).startswith(("127.", "[::1]", "::1"))]
        out[nome] = {"peers": len(peers), f"par_direto_com_{outro}": bool(direto),
                     "detalhe_par_direto": [{k: p.get(k) for k in ("address", "inbound",
                                                                   "uptime", "latency")}
                                            for p in direto],
                     "peers_que_sao_o_servidor_publico": publicos,
                     "peers_em_loopback": loopback}
    out["t1_t2_pares_diretos"] = bool(out.get("t1", {}).get("par_direto_com_t2")
                                      or out.get("t2", {}).get("par_direto_com_t1"))
    return out


def instantaneo_pares(nos, rotulo):
    pubkeys, peers, erros = {}, {}, {}
    for nome, no in nos.items():
        try:
            pubkeys[nome] = no.rpc("server_info")["info"].get("pubkey_node")
            peers[nome] = no.admin("peers").get("peers") or []
        except Exception as exc:  # noqa: BLE001
            erros[nome] = f"{type(exc).__name__}: {exc}"[:200]
    try:
        ips = {a[4][0] for a in socket.getaddrinfo(TN.PUBLIC_HOST, 51235)}
    except OSError:
        ips = set()
    out = {"rotulo": rotulo, "t_utc": agora(), "ips_do_servidor_publico": len(ips),
           "pubkey_node": pubkeys, "erros": erros}
    out.update(analisar_pares(peers, pubkeys, ips))
    return out


# --- envio medido em um nó escolhido -------------------------------------------------------------

class Medidor:
    def __init__(self, nos, contas, janela, condicao, ouvintes):
        self.nos, self.contas = nos, contas
        self.por_endereco = {c.address: c for c in contas.values()}
        self.janela, self.condicao = janela, condicao
        self.ouvintes = ouvintes
        self.iteracao = self.direcao = None
        self.linhas = []
        self.lock = threading.Lock()

    def enviar(self, nome_no, tx, wallet, rotulo, experimento, contraparte=None):
        no = self.nos[nome_no]
        networks.ensure_submit_allowed(no.profile, no.rpc)  # opt-in + network_id deste nó
        networks.configure_codec(no.profile)
        conta = self.por_endereco[wallet.address]
        outra = self.por_endereco.get(contraparte) if contraparte else None
        oc0, bal0 = no.conta(conta.address)
        oc0_outra = no.conta(outra.address)[0] if outra else None
        tx = {"Account": wallet.address, **tx}
        tx["Sequence"] = int(no.rpc("account_info", account=wallet.address,
                                    ledger_index="current")["account_data"]["Sequence"])
        tx["Fee"] = networks.transaction_fee(no.rpc, tx["TransactionType"], no.profile)
        aberto = int(no.rpc("ledger_current")["ledger_current_index"])
        tx["LastLedgerSequence"] = aberto + LLS_MARGIN
        tx["SigningPubKey"] = wallet.public_key
        tx["TxnSignature"] = sign_message(encode_for_signing(tx), wallet.private_key)
        blob = encode(tx)
        h = tx_hash(blob)
        validado = no.validado()
        t_utc, t0 = agora(), time.time()
        res = no.rpc("submit", tx_blob=blob)
        t_rpc = time.time()
        engine = res.get("engine_result") or res.get("error") or ""
        rec = {"label": rotulo, "hash": (res.get("tx_json") or {}).get("hash") or h,
               "engine_result": engine, "fee_drops": int(tx["Fee"]), "blob_bytes": len(blob) // 2,
               "validated": False, "result": None, "ledger_index": None, "included": False}
        metodo, nota = None, None
        if engine.startswith(NAO_INCLUIDA) or not engine:
            nota = f"não incluída ({res.get('engine_result_message') or res.get('error')})"
        else:
            waiter = networks.waiter(no.rpc, no.profile, poll_s=0.1)
            timeout = networks.wait_timeout(no.rpc, tx["LastLedgerSequence"], no.profile,
                                            base=90)
            out = waiter.wait([{"hash": rec["hash"], "account": wallet.address,
                                "last_ledger_sequence": tx["LastLedgerSequence"]}],
                              timeout=timeout).get(rec["hash"]) or {"status": "timeout"}
            metodo = waiter.last_method
            if out["status"] == "validated":
                meta = out["tx"]["meta"]
                rec.update(validated=True, included=True, result=meta["TransactionResult"],
                           ledger_index=int(out["tx"]["ledger_index"]),
                           created=[{"type": n["CreatedNode"]["LedgerEntryType"],
                                     "id": n["CreatedNode"]["LedgerIndex"]}
                                    for n in meta["AffectedNodes"] if "CreatedNode" in n],
                           deleted=[{"type": n["DeletedNode"]["LedgerEntryType"],
                                     "id": n["DeletedNode"]["LedgerIndex"]}
                                    for n in meta["AffectedNodes"] if "DeletedNode" in n])
            else:
                nota = out["status"]
        t1 = time.time()
        oc1, bal1 = no.conta(conta.address)
        linha = {
            "janela": self.janela, "condicao": self.condicao, "iteracao": self.iteracao,
            "direcao": self.direcao, "experimento": experimento, "rotulo": rotulo,
            "tx_type": tx["TransactionType"], "papel": conta.papel, "account": conta.address,
            "no_submissao": nome_no, "no_outro": OUTRO[nome_no], "hash": rec["hash"],
            "sequence": tx["Sequence"], "fee_drops": int(tx["Fee"]),
            "blob_bytes": rec["blob_bytes"], "last_ledger_sequence": tx["LastLedgerSequence"],
            "t_submit_utc": t_utc, "t_submit_epoch": round(t0, 4),
            "ledger_aberto_na_submissao": aberto, "ledger_validado_na_submissao": validado,
            "engine_result": engine, "resultado": rec["result"], "incluida": rec["included"],
            "ledger_index": rec["ledger_index"],
            "ledgers_ate_validar": (rec["ledger_index"] - aberto) if rec["ledger_index"]
            else None, "submit_rpc_ms": ms(t_rpc, t0),
            "submit_validado_ms": ms(t1, t0) if rec["validated"] else None,
            "metodo_espera": metodo, "owner_count_antes": oc0, "owner_count_depois": oc1,
            "delta_owner_count": oc1 - oc0, "delta_saldo_drops": bal1 - bal0,
            "objetos_criados": [n["type"] for n in rec.get("created") or []],
            "objetos_removidos": [n["type"] for n in rec.get("deleted") or []],
            "excluida": engine.startswith(EXCLUIR), "nota": nota,
            "explorador": (TN.EXPLORER + rec["hash"]) if rec["included"] else None,
        }
        if outra:
            linha.update(contraparte_papel=outra.papel,
                         contraparte_delta_owner_count=no.conta(outra.address)[0] - oc0_outra)
        rec["_linha"], rec["_t0"] = linha, t0
        with self.lock:
            self.linhas.append(linha)
        print(f"  [{self.direcao} {nome_no}] {rotulo:28.28} {engine:14} {str(rec['result']):14}"
              f" L{rec['ledger_index']} {linha['submit_validado_ms']} ms", flush=True)
        return rec

    def completar_ouvintes(self):
        for linha in self.linhas:
            h, t0 = linha.get("hash"), linha.get("t_submit_epoch")
            if not h or t0 is None:
                continue
            for nome, ouv in self.ouvintes.items():
                linha[f"{nome}_proposta_ms"] = ms(ouv.chegada(h, False), t0)
                linha[f"{nome}_validada_ms"] = ms(ouv.chegada(h, True), t0)


def remetente(med, nome_no, experimento):
    """``send`` do ``RpcLedger`` (``XrplDIDRegistry.publish``/``deactivate``) preso a um nó."""
    def send(tx, wallet, label):
        papel = med.por_endereco[wallet.address].papel
        rotulo = {"emissor": "Emissor", "tomador": "Tomador"}.get(papel, papel)
        return med.enviar(nome_no, tx, wallet, f"{label} {rotulo}", experimento)
    return send


# --- preparação ----------------------------------------------------------------------------------

def preparar(janela, condicao, com_ouvintes=True, submeter=True):
    if PROFILE.name != "testnet":
        raise SystemExit("rode com PISTIS_NETWORK=testnet")
    nos = {n: No(n, c) for n, c in NOS.items()}
    conf = {n: no.conferir(submeter=submeter) for n, no in nos.items()}
    contas = TN.contas_da_rede()
    store = TrackingStore(IpfsStore(TN.IPFS_API))
    if store.store.online():
        raise SystemExit("kubo ONLINE: a N16 só usa o IPFS offline (decisão do usuário)")
    redes = {network_for_profile(no.rpc("server_info")["info"]) for no in nos.values()}
    if len(redes) != 1:
        raise SystemExit(f"T1 e T2 em redes diferentes: {redes}")
    network = redes.pop()
    ouvintes, parar = {}, threading.Event()
    if com_ouvintes:
        enderecos = sorted(c.address for c in contas.values())
        ouvintes = {"t1": TN.Ouvinte("t1", nos["t1"].ws_url, enderecos, parar),
                    "t2": TN.Ouvinte("t2", nos["t2"].ws_url, enderecos, parar),
                    "publico": TN.Ouvinte("publico", TN.PUBLIC_WS, enderecos, parar)}
        for o in ouvintes.values():
            o.start()
        time.sleep(3)
    med = Medidor(nos, contas, janela, condicao, ouvintes)
    escrita, leitura = {}, {}
    for n, no in nos.items():
        escrita[n] = XrplDIDRegistry(RpcLedger(no.rpc, remetente(med, n, "DID")), store, network)
        escrita[n].check_network()
        leitura[n] = XrplDIDRegistry(RpcLedger(no.rpc, TN._sem_envio), IpfsStore(TN.IPFS_API),
                                     network)
        leitura[n].check_network()
    leitura["publico"] = XrplDIDRegistry(RpcLedger(TN.rpc_publico, TN._sem_envio),
                                         IpfsStore(TN.IPFS_API), network)
    meta = {"janela": janela, "condicao": condicao, "inicio_utc": agora(),
            "nos": {n: {"rpc": no.rpc_url, "ws": no.ws_url, **conf[n]} for n, no in nos.items()},
            "servidor_publico": TN.PUBLIC_RPC, "no_publico": TN.estado_no(TN.rpc_publico),
            "rede_did": network, "kubo": store.store.version().get("Version"),
            "kubo_online": False, "pins_antes": pins(TN.IPFS_API),
            "repo_head": TN._git_head(), "contas": [c.public() for c in contas.values()],
            "pares_antes": instantaneo_pares(nos, f"antes-{janela}"),
            "atribuicao": {"A": {"emissor": "t1", "tomador_loan_broker": "t2"},
                           "B": {"emissor": "t2", "tomador_loan_broker": "t1"}}}
    return {"nos": nos, "contas": contas, "store": store, "escrita": escrita,
            "leitura": leitura, "med": med, "network": network, "parar": parar,
            "ouvintes": ouvintes, "meta": meta}


def encerrar(ctx):
    ctx["parar"].set()
    for o in ctx["ouvintes"].values():
        o.join(timeout=5)


# --- iteração ------------------------------------------------------------------------------------

def esperar(cond, timeout, passo=POLL_S):
    """Sonda ``cond()`` até devolver algo verdadeiro; ``(valor, epoch, tentativas)``."""
    fim, n = time.time() + timeout, 0
    while True:
        n += 1
        v = cond()
        t = time.time()
        if v:
            return v, t, n
        if t > fim:
            return None, t, n
        time.sleep(passo)


def iteracao(ctx, i, fluxo_rows, did_rows):
    med, contas, store = ctx["med"], ctx["contas"], ctx["store"]
    nos, escrita, leitura, ouv = ctx["nos"], ctx["escrita"], ctx["leitura"], ctx["ouvintes"]
    emissor, tomador, broker = contas["emissor"], contas["tomador"], contas["loan_broker"]
    d = direcao(i)
    no_e, no_t = papeis_por_no(d)
    med.iteracao, med.direcao = i, d
    tipo = text_hex(A.CRED_B)
    fluxo = {"janela": med.janela, "condicao": med.condicao, "iteracao": i, "direcao": d,
             "no_emissor": no_e, "no_tomador_loan_broker": no_t, "t_utc": agora()}
    t_it = time.perf_counter()
    issuer_id = Identity.from_seed(emissor.seed, ctx["network"])
    borrower_id = Identity.from_seed(tomador.seed, ctx["network"])
    # 1. DID do Emissor pelo nó do Emissor (metodologia + documento no kubo, DIDSet)
    ed = ensure_issuer_did(escrita[no_e], issuer_id, emissor.wallet, METHODOLOGY_DOC)
    if not ed.get("publicado"):
        raise RuntimeError("DID do Emissor já existia antes do DIDSet da iteração")
    # 2. DID do Tomador pelo nó do Tomador
    bd = ensure_did(escrita[no_t], borrower_id, tomador.wallet)
    if not bd.get("publicado"):
        raise RuntimeError("DID do Tomador já existia antes do DIDSet da iteração")
    # 3. domínio do Loan Broker (par Emissor + CREDIT-ELIG:B) pelo nó do Loan Broker
    rec = med.enviar(no_t, {"TransactionType": "PermissionedDomainSet",
                            "AcceptedCredentials": A.pares_json([(emissor, A.CRED_B)])},
                     broker.wallet, "PermissionedDomainSet", "DOM")
    domain_id = next((n["id"] for n in rec.get("created") or []
                      if n["type"] == "PermissionedDomain"), None)
    if rec.get("result") != "tesSUCCESS" or not domain_id:
        raise RuntimeError(f"PermissionedDomainSet: {rec['engine_result']} / {rec['result']}")
    fluxo["domain_id"] = domain_id
    # 4. terceiro sem chave resolve o DID do Emissor em T1, T2 e no servidor público
    esperado = issuer_id.did_document(ed["methodology_uri"],
                                      methodology_digest=ed["methodology_digest"])
    ordem = ["t1", "t2", "publico"] if i % 2 == 0 else ["publico", "t2", "t1"]
    for pos, nome in enumerate(ordem):
        r = TN.resolver(leitura[nome], issuer_id.did, nome)
        doc = r.pop("documento", None)
        r.update(janela=med.janela, condicao=med.condicao, iteracao=i, direcao=d, posicao=pos,
                 no_do_emissor=no_e, leitor_e_no_do_emissor=nome == no_e,
                 documento_igual=doc == esperado, didset_ledger=ed["ledger_index"])
        did_rows.append(r)
    # 5. handoff: CredentialCreate no nó do Emissor; o Tomador lê no próprio nó e aceita
    claims = {**CLAIMS, "methodology": ed["methodology_uri"]}
    emis = prepare_issuance(store, issuer_id, borrower_id.did,
                            borrower_id.signing_key.verify_key, A.CRED_B, claims)
    criar = {}
    tx_c = {"TransactionType": "CredentialCreate", "Subject": tomador.address,
            "CredentialType": tipo, "URI": emis["fields"]["URI"],
            "Expiration": emis["fields"]["Expiration"]}

    def emitir():
        try:
            criar["rec"] = med.enviar(no_e, tx_c, emissor.wallet, "CredentialCreate", "CRED",
                                      contraparte=tomador.address)
        except Exception as exc:  # noqa: BLE001
            criar["erro"] = exc
    th = threading.Thread(target=emitir, daemon=True)
    t_h0 = time.time()
    th.start()
    no_vis, t_vis, n_vis = esperar(
        lambda: nos[no_t].credencial(tomador.address, emissor.address, tipo)[0], timeout=60)
    if no_vis is None:
        th.join(120)
        raise RuntimeError(f"Credential não apareceu no ledger validado do {no_t} em 60 s")
    vc_lida, uri_lido = read_credential(store, no_vis, borrower_id)  # o Tomador confere a VC
    t_lida = time.time()
    acc = med.enviar(no_t, {"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                            "CredentialType": tipo}, tomador.wallet, "CredentialAccept", "CRED",
                     contraparte=emissor.address)
    th.join(180)
    if "erro" in criar:
        raise criar["erro"]
    cre = criar.get("rec") or {}
    if cre.get("result") != "tesSUCCESS" or acc.get("result") != "tesSUCCESS":
        raise RuntimeError(f"Create {cre.get('result')} / Accept {acc.get('result')}")
    t_acc0 = acc["_t0"]

    def aceito_no_emissor():
        node, _ = nos[no_e].credencial(tomador.address, emissor.address, tipo)
        return bool(node and int(node.get("Flags", 0)) & A.LSF_ACCEPTED)
    _, t_acc_e_sonda, n_acc_e = esperar(aceito_no_emissor, timeout=30)
    v_ouv_e, _, _ = esperar(lambda: ouv[no_e].chegada(acc["hash"], True) if ouv else None,
                            timeout=15, passo=0.1)
    c_ouv_t = ouv[no_t].chegada(cre["hash"], True) if ouv else None
    fluxo["handoff"] = {
        "create_hash": cre["hash"], "accept_hash": acc["hash"],
        "create_ledger": cre["ledger_index"], "accept_ledger": acc["ledger_index"],
        "create_validado_no_emissor_ms": cre["_linha"]["submit_validado_ms"],
        "create_validado_ouvinte_no_tomador_ms": ms(c_ouv_t, t_h0),
        "credencial_visivel_no_no_do_tomador_ms": ms(t_vis, t_h0),
        "sondagens_ate_visivel": n_vis,
        "leitura_vc_pelo_tomador_ms": ms(t_lida, t_vis),
        "visivel_ate_submissao_do_accept_ms": ms(t_acc0, t_vis),
        "accept_validado_no_tomador_ms": acc["_linha"]["submit_validado_ms"],
        "accept_validado_ouvinte_no_emissor_desde_accept_ms": ms(v_ouv_e, t_acc0),
        "accept_visivel_sonda_no_emissor_desde_accept_ms": ms(t_acc_e_sonda, t_acc0),
        "sondagens_no_emissor": n_acc_e,
        "total_create_ate_accept_validado_no_emissor_ms": ms(v_ouv_e, t_h0),
        "total_sonda_ms": ms(t_acc_e_sonda, t_h0),
        "ledgers_create_ate_accept": (acc["ledger_index"] - cre["ledger_index"]),
        "uri_lido_igual": uri_lido == emis["uri"],
        "vc_lida_igual": vc_lida == emis["vc"],
    }
    # 6. VP: desafio do Loan Broker, VP do Tomador, verificação lendo do nó do Loan Broker
    challenge = new_challenge()
    node_t, _ = nos[no_t].credencial(tomador.address, emissor.address, tipo)
    t0 = time.perf_counter()
    vp, _ = holder_presentation(store, node_t, borrower_id, challenge, domain_id)
    fluxo["vp_tomador_ms"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    verif = broker_check(vp, leitura[no_t], challenge, domain_id, nos[no_t].rpc)
    fluxo["verificacao_loan_broker_ms"] = (time.perf_counter() - t0) * 1000
    dom = nos[no_t].rpc("ledger_entry", index=domain_id,
                        ledger_index=verif.get("ledger_index") or "validated").get("node") or {}
    pares = [(c["Credential"]["Issuer"], c["Credential"]["CredentialType"].upper())
             for c in dom.get("AcceptedCredentials") or []]
    fluxo.update(vp_aceita=verif["aceita"], vp_motivo=verif.get("motivo"),
                 verificacao_ledger=verif.get("ledger_index"),
                 verificacao_no=no_t,
                 did_emissor_ledger=(verif.get("did_emissor") or {}).get("ledger_index"),
                 did_titular_ledger=(verif.get("did_titular") or {}).get("ledger_index"),
                 par_no_dominio=(emissor.address, tipo) in pares,
                 fluxo_ate_verificacao_ms=(time.perf_counter() - t_it) * 1000)
    # 7. revogação pelo nó do Emissor; o Loan Broker vê pelo próprio nó e rejeita a VP
    rd = med.enviar(no_e, {"TransactionType": "CredentialDelete", "Subject": tomador.address,
                           "Issuer": emissor.address, "CredentialType": tipo}, emissor.wallet,
                    "CredentialDelete", "CRED", contraparte=tomador.address)
    if rd.get("result") != "tesSUCCESS":
        raise RuntimeError(f"CredentialDelete: {rd['engine_result']} / {rd['result']}")
    _, t_rev, _ = esperar(lambda: nos[no_t].credencial(tomador.address, emissor.address,
                                                       tipo)[0] is None, timeout=30)
    ch2 = new_challenge()
    vp2 = create_presentation(vc_lida, borrower_id, ch2, domain_id)
    depois = broker_check(vp2, leitura[no_t], ch2, domain_id, nos[no_t].rpc)
    fluxo["revogacao"] = {"delete_hash": rd["hash"], "delete_ledger": rd["ledger_index"],
                          "ausente_no_no_do_loan_broker_ms": ms(t_rev, rd["_t0"]),
                          "vp_rejeitada_depois": not depois["aceita"],
                          "motivo": (depois.get("motivo") or "")[:200]}
    # 8. limpeza da iteração: DIDs e domínio, cada um pelo nó do dono
    escrita[no_e].deactivate(emissor.wallet)
    escrita[no_t].deactivate(tomador.wallet)
    rp = med.enviar(no_t, {"TransactionType": "PermissionedDomainDelete", "DomainID": domain_id},
                    broker.wallet, "PermissionedDomainDelete", "DOM")
    if rp.get("result") != "tesSUCCESS":
        raise RuntimeError(f"PermissionedDomainDelete: {rp['result']}")
    fluxo["iteracao_total_ms"] = (time.perf_counter() - t_it) * 1000
    fluxo_rows.append(fluxo)
    h = fluxo["handoff"]
    print(f"[{med.janela} it {i} {d}] VP {'aceita' if verif['aceita'] else verif.get('motivo')};"
          f" handoff {h['total_create_ate_accept_validado_no_emissor_ms']} ms; revogada "
          f"{'ok' if fluxo['revogacao']['vp_rejeitada_depois'] else 'FALHA'}; iteração "
          f"{fluxo['iteracao_total_ms'] / 1000:.1f} s", flush=True)


# --- limpeza -------------------------------------------------------------------------------------

def objetos(no, contas):
    out = {}
    for c in contas.values():
        objs = no.rpc("account_objects", account=c.address, ledger_index="validated",
                      limit=400).get("account_objects", [])
        out[c.papel] = sorted({o["LedgerEntryType"] for o in objs})
        out[c.papel + "_owner_count"], out[c.papel + "_saldo_drops"] = no.conta(c.address)
    return out


def limpar_estado(ctx, rotulo, no_nome="t1"):
    """Apaga Credentials, domínios e DIDs que tenham sobrado nas 6 contas (pelo ``no_nome``)."""
    med, contas, no = ctx["med"], ctx["contas"], ctx["nos"][no_nome]
    por_endereco = {c.address: c for c in contas.values()}
    feitos, vistos = [], set()
    for c in contas.values():
        for o in no.rpc("account_objects", account=c.address, ledger_index="validated",
                        limit=400).get("account_objects", []):
            idx, tipo = o.get("index"), o["LedgerEntryType"]
            if idx in vistos:
                continue
            vistos.add(idx)
            try:
                if tipo == "Credential" and o["Issuer"] in por_endereco:
                    rec = med.enviar(no_nome, {"TransactionType": "CredentialDelete",
                                               "Subject": o["Subject"], "Issuer": o["Issuer"],
                                               "CredentialType": o["CredentialType"]},
                                     por_endereco[o["Issuer"]].wallet,
                                     f"CredentialDelete (limpeza {rotulo})", "limpeza")
                elif tipo == "PermissionedDomain" and o.get("Owner") == c.address:
                    rec = med.enviar(no_nome, {"TransactionType": "PermissionedDomainDelete",
                                               "DomainID": idx}, c.wallet,
                                     f"PermissionedDomainDelete (limpeza {rotulo})", "limpeza")
                elif tipo == "DID" and o.get("Account") == c.address:
                    rec = med.enviar(no_nome, {"TransactionType": "DIDDelete"}, c.wallet,
                                     f"DIDDelete (limpeza {rotulo}, {c.papel})", "limpeza")
                else:
                    continue
                feitos.append({"tipo": tipo, "index": idx, "resultado": rec.get("result")})
            except Exception as exc:  # noqa: BLE001
                feitos.append({"tipo": tipo, "index": idx, "erro": repr(exc)[:200]})
    return feitos


def rotacoes(desde_utc):
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    out = {"desde_utc": desde_utc}
    for nome, cfg in NOS.items():
        try:
            txt = subprocess.run(["wsl.exe", "-d", "xrpld-oficial", "-u", "root", "-e",
                                  "/bin/grep", "-ah", "-i", "rotat", cfg["log"]],
                                 capture_output=True, timeout=60, env=env).stdout.decode(
                "utf-8", "replace")
            out[nome] = [x.strip() for x in txt.splitlines() if "SHAMapStore" in x][-20:]
        except Exception as exc:  # noqa: BLE001
            out[nome] = {"erro": repr(exc)}
    return out


# --- comandos ------------------------------------------------------------------------------------

def cmd_medir(args):
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    ctx = preparar(args.janela, args.condicao)
    med, contas, meta = ctx["med"], ctx["contas"], ctx["meta"]
    restos = objetos(ctx["nos"]["t1"], contas)
    if any(restos[c.papel] for c in contas.values()):
        meta["limpeza_inicial"] = limpar_estado(ctx, "inicio")
    fluxo_rows, did_rows, falhas = [], [], []
    try:
        for i in range(args.inicio, args.inicio + args.n):
            try:
                iteracao(ctx, i, fluxo_rows, did_rows)
            except Exception as exc:  # noqa: BLE001 - registra, limpa e segue
                falhas.append({"iteracao": i, "direcao": direcao(i),
                               "erro": f"{type(exc).__name__}: {exc}"[:500], "t_utc": agora()})
                print("FALHA", falhas[-1], flush=True)
                med.iteracao = f"recuperacao-{i}"
                limpar_estado(ctx, "recuperacao")
                if len(falhas) >= 3:
                    break
    finally:
        med.iteracao = "fim"
        meta["limpeza_fim"] = limpar_estado(ctx, "fim")
        time.sleep(8)  # últimas mensagens dos ouvintes
        med.completar_ouvintes()
        meta["pares_depois"] = instantaneo_pares(ctx["nos"], f"depois-{args.janela}")
        encerrar(ctx)
        desfeitos = ctx["store"].cleanup()
        meta.update(fim_utc=agora(), nos_fim={n: TN.estado_no(no.rpc)
                                              for n, no in ctx["nos"].items()},
                    no_publico_fim=TN.estado_no(TN.rpc_publico), pins_desfeitos=len(desfeitos),
                    pins_depois=pins(TN.IPFS_API), restantes=objetos(ctx["nos"]["t2"], contas),
                    falhas=falhas, reconexoes_http_leitura=No.reconexoes,
                    ouvintes={n: {"eventos": o.eventos, "mensagens": len(o.chegadas),
                                  "ledgers": len(o.ledgers)}
                              for n, o in ctx["ouvintes"].items()},
                    rotacoes=rotacoes(meta["inicio_utc"]))
        meta["pins_iguais_antes_e_depois"] = meta["pins_antes"] == meta["pins_depois"]
        base = saida / f"N16-medir-{args.janela}"
        TN.gravar_csv(f"{base}-tx.csv", med.linhas, TX_CAMPOS)
        TN.gravar_json(f"{base}.json", {
            "meta": meta, "fluxo": fluxo_rows, "resolucao_did": did_rows,
            "ledgers": {n: o.ledgers for n, o in ctx["ouvintes"].items()}})
        print("->", base, "falhas:", len(falhas), flush=True)
    return 0 if not falhas else 1


def cmd_peers(args):
    nos = {n: No(n, c) for n, c in NOS.items()}
    snap = instantaneo_pares(nos, args.rotulo or "manual")
    snap["estado"] = {}
    for n, no in nos.items():
        try:
            snap["estado"][n] = TN.estado_no(no.rpc)
        except Exception as exc:  # noqa: BLE001
            snap["estado"][n] = {"erro": repr(exc)[:200]}
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    TN.gravar_json(saida / f"N16-peers-{args.rotulo or 'manual'}.json", snap)
    print(json.dumps({k: snap[k] for k in ("t1_t2_pares_diretos", "t1", "t2")
                      if k in snap}, ensure_ascii=False, indent=1, default=str))


def cmd_limpar(args):
    ctx = preparar("limpeza", "-", com_ouvintes=False)
    try:
        feitos = limpar_estado(ctx, "manual")
        restantes = {n: objetos(no, ctx["contas"]) for n, no in ctx["nos"].items()}
    finally:
        encerrar(ctx)
    saida = Path(args.saida)
    TN.gravar_csv(saida / "N16-limpeza-tx.csv", ctx["med"].linhas, TX_CAMPOS)
    TN.gravar_json(saida / "N16-limpeza.json", {"t_utc": agora(), "feitos": feitos,
                                                "restantes": restantes})
    print(json.dumps(restantes, indent=1))


def cmd_estado(args):
    """Saldos e OwnerCount das 6 contas (só leitura) em T1, T2 e no servidor público."""
    contas = TN.contas_da_rede()
    out = {"t_utc": agora()}
    for n, c in NOS.items():
        no = No(n, c)
        try:
            out[n] = objetos(no, contas)
        except Exception as exc:  # noqa: BLE001
            out[n] = {"erro": repr(exc)[:200]}
    pub = {}
    for c in contas.values():
        d = TN.rpc_publico("account_info", account=c.address, ledger_index="validated")[
            "account_data"]
        pub[c.papel] = {"owner_count": int(d["OwnerCount"]), "saldo_drops": int(d["Balance"])}
    out["publico"] = pub
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    TN.gravar_json(saida / f"N16-estado-contas-{args.rotulo or 'manual'}.json", out)
    print(json.dumps(pub, indent=1))


# --- agregação -----------------------------------------------------------------------------------

def _f(x):
    return TN._num(x)


def chave_tx(rotulo):
    return ROTULOS.get(rotulo)


def propagacao_linha(linha):
    """Tempos relativos ao nó de submissão: submissor, outro nó próprio, servidor público."""
    sub, outro = linha["no_submissao"], linha["no_outro"]
    g = {}
    for ev in ("proposta", "validada"):
        a, b, p = (_f(linha.get(f"{sub}_{ev}_ms")), _f(linha.get(f"{outro}_{ev}_ms")),
                   _f(linha.get(f"publico_{ev}_ms")))
        g[f"submissor_{ev}_ms"], g[f"outro_{ev}_ms"], g[f"publico_{ev}_ms"] = a, b, p
        g[f"dif_outro_menos_submissor_{ev}_ms"] = (b - a) if a is not None and b is not None \
            else None
        g[f"dif_publico_menos_submissor_{ev}_ms"] = (p - a) if a is not None and p is not None \
            else None
    return g


def _est(xs):
    return estat([x for x in xs if x is not None])


def agregar_linhas(linhas, fluxos, dids, n10=None):
    validas = [l for l in linhas if str(l["excluida"]) == "False"
               and l["resultado"] == "tesSUCCESS" and chave_tx(l["rotulo"])
               and not str(l["janela"]).startswith("piloto")]
    excluidas = [{k: l[k] for k in ("janela", "rotulo", "engine_result", "resultado", "hash")}
                 for l in linhas if str(l["excluida"]) == "True"]
    grupos = {}
    for l in validas:
        for cond in (l["condicao"], "todas"):
            for d in (l["direcao"], "AB"):
                grupos.setdefault((cond, d, chave_tx(l["rotulo"])), []).append(l)
    por_tx = {}
    for (cond, d, k), xs in sorted(grupos.items()):
        props = [propagacao_linha(x) for x in xs]
        item = {"n": len(xs), "nos_de_submissao": TN._contagem(x["no_submissao"] for x in xs),
                "submit_validado_ms": _est([_f(x["submit_validado_ms"]) for x in xs]),
                "ledgers_ate_validar": TN._contagem(x["ledgers_ate_validar"] for x in xs),
                "fee_drops": TN._contagem(x["fee_drops"] for x in xs),
                "blob_bytes": TN._contagem(x["blob_bytes"] for x in xs),
                "metodo_espera": TN._contagem(x["metodo_espera"] for x in xs)}
        for c in ("submissor_proposta_ms", "outro_proposta_ms", "publico_proposta_ms",
                  "submissor_validada_ms", "outro_validada_ms", "publico_validada_ms",
                  "dif_outro_menos_submissor_proposta_ms",
                  "dif_publico_menos_submissor_proposta_ms",
                  "dif_outro_menos_submissor_validada_ms",
                  "dif_publico_menos_submissor_validada_ms"):
            item[c] = _est([p[c] for p in props])
        item["sem_proposta_no_outro"] = sum(1 for p in props if p["outro_proposta_ms"] is None)
        item["sem_proposta_no_publico"] = sum(1 for p in props
                                              if p["publico_proposta_ms"] is None)
        if n10 and d == "AB" and k in N10_EQUIV and N10_EQUIV[k] in n10:
            item["N10_um_no"] = n10[N10_EQUIV[k]]["submit_validado_ms"]
        por_tx[f"{cond} | {d} | {k}"] = item
    fl = [f for f in fluxos if not str(f["janela"]).startswith("piloto")]
    handoff = {}
    campos_h = ("create_validado_no_emissor_ms", "create_validado_ouvinte_no_tomador_ms",
                "credencial_visivel_no_no_do_tomador_ms", "leitura_vc_pelo_tomador_ms",
                "visivel_ate_submissao_do_accept_ms", "accept_validado_no_tomador_ms",
                "accept_validado_ouvinte_no_emissor_desde_accept_ms",
                "accept_visivel_sonda_no_emissor_desde_accept_ms",
                "total_create_ate_accept_validado_no_emissor_ms", "total_sonda_ms")
    for cond in sorted({f["condicao"] for f in fl}) + ["todas"]:
        for d in ("A", "B", "AB"):
            xs = [f for f in fl if (cond == "todas" or f["condicao"] == cond)
                  and (d == "AB" or f["direcao"] == d)]
            if not xs:
                continue
            h = {c: _est([_f(x["handoff"].get(c)) for x in xs]) for c in campos_h}
            h["ledgers_create_ate_accept"] = TN._contagem(x["handoff"]["ledgers_create_ate_accept"]
                                                          for x in xs)
            h["n"] = len(xs)
            h["vp_aceita"] = TN._contagem(x["vp_aceita"] for x in xs)
            h["revogacao_vp_rejeitada"] = TN._contagem(x["revogacao"]["vp_rejeitada_depois"]
                                                       for x in xs)
            h["revogacao_ausente_no_no_do_loan_broker_ms"] = _est(
                [_f(x["revogacao"]["ausente_no_no_do_loan_broker_ms"]) for x in xs])
            h["uri_e_vc_lidas_iguais"] = TN._contagem(
                x["handoff"]["uri_lido_igual"] and x["handoff"]["vc_lida_igual"] for x in xs)
            h["par_no_dominio"] = TN._contagem(x["par_no_dominio"] for x in xs)
            h["did_e_credential_no_mesmo_ledger"] = TN._contagem(
                x.get("did_emissor_ledger") == x.get("verificacao_ledger")
                == x.get("did_titular_ledger") for x in xs)
            h["verificacao_loan_broker_ms"] = _est([x.get("verificacao_loan_broker_ms")
                                                    for x in xs])
            h["vp_tomador_ms"] = _est([x.get("vp_tomador_ms") for x in xs])
            h["iteracao_total_ms"] = _est([x.get("iteracao_total_ms") for x in xs])
            handoff[f"{cond} | {d}"] = h
    dd = [r for r in dids if not str(r["janela"]).startswith("piloto")]
    resol = {}
    for leitor in ("t1", "t2", "publico"):
        for mesmo in (True, False):
            xs = [r for r in dd if r["leitor"] == leitor and r["ok"]
                  and (leitor == "publico" or r["leitor_e_no_do_emissor"] == mesmo)]
            if not xs or (leitor == "publico" and not mesmo):
                continue
            rot = leitor if leitor == "publico" else (
                f"{leitor} ({'nó do Emissor' if mesmo else 'outro nó'})")
            resol[rot] = {"n": len(xs), "total_ms": _est([r["total_ms"] for r in xs]),
                          "ledger_entry_ms": _est([r["ledger_entry_ms"] for r in xs]),
                          "tentativas": TN._contagem(r["tentativas"] for r in xs),
                          "documento_igual": TN._contagem(r["documento_igual"] for r in xs)}
    resol["falhas"] = sum(1 for r in dd if not r["ok"])
    return {"por_transacao": por_tx, "handoff_e_vp": handoff, "resolucao_did": resol,
            "excluidas_terQUEUED_tel_tef": excluidas,
            "nao_tesSUCCESS": [{k: l[k] for k in ("janela", "rotulo", "engine_result",
                                                  "resultado", "hash")}
                               for l in linhas if l["resultado"] != "tesSUCCESS"],
            "transacoes_total": len(linhas),
            "transacoes_tesSUCCESS": sum(1 for l in linhas if l["resultado"] == "tesSUCCESS"),
            "taxas_drops_total": sum(int(l["fee_drops"]) for l in linhas
                                     if str(l["incluida"]) == "True")}


def cmd_agregar(args):
    saida = Path(args.saida)
    linhas, fluxos, dids, janelas, intervalos = [], [], [], [], {}
    for f in sorted(saida.glob("N16-medir-*-tx.csv")):
        with f.open(encoding="utf-8") as fh:
            linhas += list(csv.DictReader(fh))
    for f in sorted(saida.glob("N16-medir-*.json")):
        m = json.loads(f.read_text(encoding="utf-8"))
        fluxos += m["fluxo"]
        dids += m["resolucao_did"]
        meta = m["meta"]
        janelas.append({k: meta.get(k) for k in ("janela", "condicao", "inicio_utc", "fim_utc",
                                                  "falhas", "pins_iguais_antes_e_depois",
                                                  "restantes", "rotacoes")}
                       | {"pares_antes": {k: meta["pares_antes"].get(k) for k in
                                          ("t1_t2_pares_diretos", "t1", "t2")},
                          "pares_depois": {k: (meta.get("pares_depois") or {}).get(k) for k in
                                           ("t1_t2_pares_diretos", "t1", "t2")},
                          "nos": {n: v["estado"] for n, v in meta["nos"].items()},
                          "ouvintes": meta.get("ouvintes")})
        if str(meta["janela"]).startswith("piloto"):
            continue
        for nome, ls in (m.get("ledgers") or {}).items():
            ls = sorted(ls)
            intervalos.setdefault((meta["condicao"], nome), []).extend(
                (b[3] - a[3]) * 1000 for a, b in zip(ls, ls[1:]) if b[0] == a[0] + 1)
    n10_path = Path(args.n10) if args.n10 else saida.parent / "N10-testnet.json"
    n10 = None
    if n10_path.exists():
        n10 = json.loads(n10_path.read_text(encoding="utf-8")).get("por_transacao")
    ag = agregar_linhas(linhas, fluxos, dids, n10)
    ag.update(t_utc=agora(), janelas=janelas,
              intervalo_entre_ledgers_ms={f"{c} | {n}": estat(xs)
                                          for (c, n), xs in sorted(intervalos.items())},
              nota="só tesSUCCESS validado, sem terQUEUED/tel*/tef*, sem o piloto; IC 95 % da "
                   "mediana por bootstrap (10 000 reamostragens, tests/cenarios/desempenho.py); "
                   "tempos dos ouvintes medidos desde o início do RPC submit no nó de submissão")
    TN.gravar_csv(saida / "N16-testnet-multinos.csv", linhas, TX_CAMPOS)
    TN.gravar_json(saida / "N16-agregado.json", ag)
    for k, v in ag["por_transacao"].items():
        s = v["submit_validado_ms"] or {}
        o = v["dif_outro_menos_submissor_proposta_ms"] or {}
        print(f"{k:58} n={v['n']:3} med={s.get('mediana', 0):.0f} p95={s.get('p95', 0):.0f} "
              f"outro-sub(prop)={o.get('mediana')}")
    for k, v in ag["handoff_e_vp"].items():
        t = v["total_create_ate_accept_validado_no_emissor_ms"] or {}
        print(f"handoff {k:16} n={v['n']} total med={t.get('mediana')} p95={t.get('p95')} "
              f"vp={v['vp_aceita']} rev={v['revogacao_vp_rejeitada']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for nome in ("medir", "agregar", "limpar", "peers", "estado"):
        p = sub.add_parser(nome)
        p.add_argument("--saida", required=True)
        if nome == "medir":
            p.add_argument("--janela", required=True)
            p.add_argument("--condicao", choices=("par", "sem-par"), required=True)
            p.add_argument("--n", type=int, default=10)
            p.add_argument("--inicio", type=int, default=0)
        if nome in ("peers", "estado"):
            p.add_argument("--rotulo", default=None)
        if nome == "agregar":
            p.add_argument("--n10", default=None)
    args = ap.parse_args(argv)
    return {"medir": cmd_medir, "agregar": cmd_agregar, "limpar": cmd_limpar,
            "peers": cmd_peers, "estado": cmd_estado}[args.cmd](args) or 0


if __name__ == "__main__":
    sys.exit(main())
