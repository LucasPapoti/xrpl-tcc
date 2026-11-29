"""Experimentos de identidade na testnet (N10): DID, Credentials, Permissioned Domains, VC/VP.

Rodar (opt-in de submissão pública **só** na linha de comando; IPFS só offline)::

    PISTIS_NETWORK=testnet python -m tests.redes.testnet feature --saida <pasta>
    PISTIS_NETWORK=testnet PISTIS_PUBLIC_SUBMIT=1 python -m tests.redes.testnet medir \
        --janela j1 --n 10 --saida <pasta>
    PISTIS_NETWORK=testnet PISTIS_PUBLIC_SUBMIT=1 python -m tests.redes.testnet expiracao \
        --janela j1 --saida <pasta>
    PISTIS_NETWORK=testnet PISTIS_PUBLIC_SUBMIT=1 python -m tests.redes.testnet cenarios \
        --saida <pasta>
    PISTIS_NETWORK=testnet python -m tests.redes.testnet agregar --saida <pasta>
    PISTIS_NETWORK=testnet PISTIS_PUBLIC_SUBMIT=1 python -m tests.redes.testnet limpar \
        --saida <pasta>

Contas: as 6 da N08 (``.env.testnet``: ``ISSUER``, ``ISSUER_B``, ``BORROWER``,
``LOAN_BROKER``, ``DEPOSITOR``, ``THIRD_PARTY``); nenhuma conta nova, sem faucet. As seeds
ficam só em memória (``Conta``); as evidências têm endereços, hashes, ledgers e tempos, e o
texto de cada arquivo é conferido contra as seeds antes de gravar.

``medir`` (uma janela de tempo; repetir em 2–3 janelas até N≥30 por condição). Por iteração,
na mesma ordem de experimentos e com o número de pares do domínio intercalado (quadrado
latino 1/2/5/10):

- T-DID1: ``DIDSet`` do Emissor (``URI=ipfs://<CID>``, ``Data``=sha256 do documento, serviço
  ``CreditMethodology`` com a metodologia no IPFS) → resolução → ``DIDDelete``;
- T-DID2: resolução do DID do Emissor por um leitor sem chave (``ledger_entry`` + ``cat`` no
  kubo) no nó próprio T1 e no servidor público, em ordem ABBA;
- T-DOM1/T-DOM2: ``PermissionedDomainSet`` com 1, 2, 5 e 10 pares declarados fora de ordem
  (ordem gravada lida do objeto) e ``PermissionedDomainDelete``; uma tentativa com 11 pares
  por janela;
- T-CRED1: ``CredentialCreate`` (Emissor → Tomador, ``URI`` da VC cifrada no IPFS,
  ``Expiration`` = ``validUntil``) → ``CredentialAccept`` → ``CredentialDelete`` (Emissor);
- T-VC1: tempos de cada etapa do fluxo (emissão off-chain, VP do Tomador com
  ``domain`` = ``DomainID`` do domínio de 1 par, verificação do Loan Broker);
- T-PROP: dois ouvintes WebSocket (T1 e servidor público, ``accounts_proposed`` +
  ``accounts`` + ``ledger``) registram quando cada transação aparece como proposta e como
  validada em cada servidor. T2 não é usado (decisão da N10: ver o ``N10-resultados.md``).

O DID do Tomador é publicado no início da janela e apagado no fim. Ao fim de cada janela,
``limpar`` apaga o que tiver sobrado (DID, Credential, PermissionedDomain das 6 contas) e os
pins novos do kubo são desfeitos.

Cada transação: hora UTC, ``Fee``, bytes do ``tx_blob``, ledger aberto e validado na
submissão, ledger de inclusão, submissão→validado no cliente (RPC ``submit`` até o
resultado validado lido pelo ``Waiter``) e no ouvinte do T1, ``OwnerCount`` e saldo antes e
depois das contas envolvidas. ``terQUEUED``/``tel*``/``tef*`` ficam listadas e fora das
estatísticas (``agregar``).
"""

import argparse
import csv
import json
import os
import platform
import random
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from nacl.exceptions import CryptoError
from xrpl.core.addresscodec import decode_classic_address
from xrpl.wallet import Wallet

from src.pistis.infrastructure.config import networks
from src.pistis.offchain import (
    DIDNotFound, DIDResolutionError, Identity, IpfsStore, RpcLedger, XrplDIDRegistry,
    create_presentation, decrypt_from_holder,
)
from src.pistis.offchain.did import network_for_profile
from src.pistis.offchain.flow import (
    _credential_valid, broker_check, ensure_did, ensure_issuer_did, holder_presentation,
    new_challenge, prepare_issuance, read_credential,
)
from src.pistis.offchain.storage import uri_hex
from src.pistis.offchain.vc import canonical, xrpl_expiration
from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.cenarios.desempenho import arred, estat
from tests.offchain.apoio import METHODOLOGY as METHODOLOGY_DOC, TrackingStore, pins
from tests.offchain.demo import CLAIMS
from tests.utils.common import JSON_RPC_URL, PROFILE, PROJECT_DIR, rpc, text_hex

PUBLIC_RPC = "https://s.altnet.rippletest.net:51234/"
PUBLIC_WS = "wss://s.altnet.rippletest.net:51233/"
PUBLIC_HOST = "s.altnet.rippletest.net"
EXPLORER = "https://testnet.xrpl.org/transactions/"
IPFS_API = os.getenv("IPFS_API") or "http://127.0.0.1:5001"
T1_LOG = "/var/log/xrpld-t1/debug.log"
PAPEIS = [("ISSUER", "emissor"), ("ISSUER_B", "emissor_b"), ("BORROWER", "tomador"),
          ("LOAN_BROKER", "loan_broker"), ("DEPOSITOR", "depositante"),
          ("THIRD_PARTY", "terceiro")]
TAMANHOS = (1, 2, 5, 10)
EXCLUIR = ("terQUEUED", "tel", "tef")
TX_CAMPOS = [
    "janela", "iteracao", "experimento", "condicao", "rotulo", "tx_type", "papel", "account",
    "hash", "sequence", "fee_drops", "blob_bytes", "last_ledger_sequence", "t_submit_utc",
    "ledger_aberto_na_submissao", "ledger_validado_na_submissao", "engine_result", "resultado",
    "incluida", "ledger_index", "ledgers_ate_validar", "submit_rpc_ms", "submit_validado_ms",
    "ws_t1_validado_ms", "close_time_iso", "objetos_criados", "objetos_removidos",
    "owner_count_antes", "owner_count_depois", "delta_owner_count", "delta_saldo_drops",
    "contraparte_papel", "contraparte_delta_owner_count", "metodo_espera", "excluida",
    "nota", "explorador",
]


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# --- contas -------------------------------------------------------------------------------

def contas_da_rede():
    contas = {}
    for var, papel in PAPEIS:
        seed = os.getenv(f"{var}_SEED")
        if not seed:
            raise SystemExit(f"{var}_SEED ausente no .env.testnet")
        conta = A.Conta(papel, Wallet.from_seed(seed))
        esperado = os.getenv(f"{var}_ADDRESS")
        if esperado and esperado != conta.address:
            raise SystemExit(f"{var}: seed não corresponde ao endereço do .env.testnet")
        contas[papel] = conta
    return contas


def segredos():
    return [v for k, v in os.environ.items() if k.endswith(("_SEED", "_PRIVATE_KEY")) and v]


def conferir_texto(texto, nome):
    for s in segredos():
        if s and s in texto:
            raise SystemExit(f"ABORTADO: segredo encontrado no texto de {nome}; nada gravado")


def _json_default(obj):
    if isinstance(obj, (set, tuple)):
        return list(obj)
    raise TypeError(f"tipo não serializável: {type(obj).__name__}")


def gravar_json(caminho, dados):
    texto = json.dumps(arred(dados, 3), indent=2, ensure_ascii=False, default=_json_default)
    conferir_texto(texto, caminho)
    Path(caminho).write_text(texto, encoding="utf-8")


def gravar_csv(caminho, linhas, campos):
    from io import StringIO
    buf = StringIO()
    w = csv.DictWriter(buf, fieldnames=campos, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for linha in linhas:
        w.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict))
                        else v) for k, v in linha.items()})
    texto = buf.getvalue()
    conferir_texto(texto, caminho)
    Path(caminho).write_text(texto, encoding="utf-8")


# --- RPC no servidor público (leitura) -------------------------------------------------------

_PUB = requests.Session()


def rpc_publico(method, **params):
    resp = _PUB.post(PUBLIC_RPC, json={"method": method, "params": [params]}, timeout=30)
    resp.raise_for_status()
    return resp.json()["result"]


def _sem_envio(tx, wallet, label):
    raise RuntimeError("registro somente de leitura")


def conta_info(address):
    data = rpc("account_info", account=address, ledger_index="validated")["account_data"]
    return int(data["OwnerCount"]), int(data["Balance"])


# --- ouvintes WebSocket (T-PROP e intervalo entre ledgers) -----------------------------------

class Ouvinte(threading.Thread):
    def __init__(self, nome, url, contas, parar):
        super().__init__(daemon=True, name=f"ouvinte-{nome}")
        self.nome, self.url, self.contas, self.parar = nome, url, contas, parar
        self.lock = threading.Lock()
        self.chegadas = {}  # (hash, validada) -> epoch s (primeira chegada)
        self.ledgers = []  # (ledger_index, ledger_time, txn_count, chegada)
        self.eventos = []  # conexões, quedas e erros

    def run(self):
        from websockets.sync.client import connect
        tentativas = 0
        while not self.parar.is_set() and tentativas < 20:
            tentativas += 1
            try:
                with connect(self.url, open_timeout=15, close_timeout=2,
                             max_size=2 ** 23) as ws:
                    ws.send(json.dumps({"id": "n10", "command": "subscribe",
                                        "accounts_proposed": self.contas,
                                        "accounts": self.contas, "streams": ["ledger"]}))
                    self.eventos.append({"t": agora(), "evento": "conectado"})
                    while not self.parar.is_set():
                        try:
                            raw = ws.recv(timeout=1.0)
                        except TimeoutError:
                            continue
                        t = time.time()
                        msg = json.loads(raw)
                        tipo = msg.get("type")
                        if tipo == "transaction":
                            tx = msg.get("tx_json") or msg.get("transaction") or {}
                            h = msg.get("hash") or tx.get("hash")
                            chave = (h, bool(msg.get("validated")))
                            with self.lock:
                                self.chegadas.setdefault(chave, t)
                        elif tipo == "ledgerClosed":
                            with self.lock:
                                self.ledgers.append((int(msg["ledger_index"]),
                                                     int(msg.get("ledger_time", 0)),
                                                     msg.get("txn_count"), t))
                        elif msg.get("id") == "n10" and msg.get("status") != "success":
                            self.eventos.append({"t": agora(), "evento": "subscribe recusado",
                                                 "erro": msg.get("error")})
                    return
            except Exception as exc:  # noqa: BLE001 - registra e tenta reconectar
                self.eventos.append({"t": agora(), "evento": "erro",
                                     "erro": f"{type(exc).__name__}: {exc}"[:300]})
                time.sleep(3)

    def chegada(self, tx_hash, validada):
        with self.lock:
            return self.chegadas.get((tx_hash, validada))


# --- envio medido ---------------------------------------------------------------------------

class Medidor:
    def __init__(self, contas, janela, ouvintes=None):
        self.contas = contas
        self.por_endereco = {c.address: c for c in contas.values()}
        self.janela = janela
        self.iteracao = None
        self.experimento = None
        self.condicao = None
        self.linhas = []
        self.ouvintes = ouvintes or {}
        self.submissoes = {}  # hash -> epoch s da submissão

    def contexto(self, experimento, condicao=None):
        self.experimento, self.condicao = experimento, condicao

    def enviar(self, tx, wallet, label, contraparte=None):
        conta = self.por_endereco[wallet.address]
        outra = self.por_endereco.get(contraparte) if contraparte else None
        oc0, bal0 = conta_info(conta.address)
        oc0_outra = conta_info(outra.address)[0] if outra else None
        signed = L.sign(tx, wallet)
        aberto = L.current_index()
        validado = L.validated_ledger()["ledger_index"]
        t_utc, t0 = agora(), time.time()
        rec = L.submit(signed, label)
        if rec.get("hash"):
            self.submissoes[rec["hash"]] = t0
        rec = L.wait([rec])[0]
        t1 = time.time()
        linha = {
            "janela": self.janela, "iteracao": self.iteracao, "experimento": self.experimento,
            "condicao": self.condicao, "rotulo": label, "tx_type": signed["TransactionType"],
            "papel": conta.papel, "account": conta.address, "hash": rec.get("hash"),
            "sequence": signed.get("Sequence"), "fee_drops": int(signed["Fee"]),
            "blob_bytes": rec.get("blob_bytes"),
            "last_ledger_sequence": signed.get("LastLedgerSequence"), "t_submit_utc": t_utc,
            "ledger_aberto_na_submissao": aberto, "ledger_validado_na_submissao": validado,
            "engine_result": rec.get("engine_result"), "resultado": rec.get("result"),
            "incluida": rec.get("included"), "ledger_index": rec.get("ledger_index"),
            "submit_rpc_ms": rec.get("submit_rpc_ms"),
            "submit_validado_ms": round((t1 - t0) * 1000, 1) if rec.get("validated") else None,
            "metodo_espera": L.LAST_WAIT.get("method"), "nota": rec.get("note") or
            rec.get("note_submit"),
            "objetos_criados": [n["type"] for n in rec.get("created") or []],
            "objetos_removidos": [n["type"] for n in rec.get("deleted") or []],
            "explorador": (EXPLORER + rec["hash"]) if rec.get("included") else None,
        }
        if rec.get("ledger_index"):
            linha["ledgers_ate_validar"] = int(rec["ledger_index"]) - aberto
            try:
                linha["close_time_iso"] = L.ledger_header(int(rec["ledger_index"]))[
                    "close_time_iso"]
            except Exception:  # noqa: BLE001
                linha["close_time_iso"] = None
        oc1, bal1 = conta_info(conta.address)
        linha.update(owner_count_antes=oc0, owner_count_depois=oc1, delta_owner_count=oc1 - oc0,
                     delta_saldo_drops=bal1 - bal0)
        if outra:
            linha.update(contraparte_papel=outra.papel,
                         contraparte_delta_owner_count=conta_info(outra.address)[0] - oc0_outra)
        code = rec.get("engine_result") or ""
        linha["excluida"] = code.startswith(EXCLUIR) or bool(rec.get("queued"))
        rec["_linha"] = linha
        rec["_t0"] = t0
        self.linhas.append(linha)
        print(f"  {label:42.42} {code:16} {str(rec.get('result')):16} "
              f"L{rec.get('ledger_index')} {linha['submit_validado_ms']} ms", flush=True)
        return rec

    def send(self, tx, wallet, label):  # interface do RpcLedger (XrplDIDRegistry)
        return self.enviar(tx, wallet, label)

    def completar_ws(self):
        """Tempos dos ouvintes (proposta e validação em T1 e no servidor público)."""
        t1 = self.ouvintes.get("t1")
        for linha in self.linhas:
            h, t0 = linha.get("hash"), self.submissoes.get(linha.get("hash"))
            if not h or t0 is None or not t1:
                continue
            v = t1.chegada(h, True)
            linha["ws_t1_validado_ms"] = round((v - t0) * 1000, 1) if v else None

    def propagacao(self):
        linhas = []
        for linha in self.linhas:
            h, t0 = linha.get("hash"), self.submissoes.get(linha.get("hash"))
            if not h or t0 is None or not linha.get("incluida"):
                continue
            item = {"janela": self.janela, "iteracao": linha["iteracao"], "hash": h,
                    "tx_type": linha["tx_type"], "t_submit_utc": linha["t_submit_utc"],
                    "ledger_index": linha["ledger_index"],
                    "ledgers_ate_validar": linha.get("ledgers_ate_validar")}
            for nome, ouv in self.ouvintes.items():
                p, v = ouv.chegada(h, False), ouv.chegada(h, True)
                item[f"{nome}_proposta_ms"] = round((p - t0) * 1000, 1) if p else None
                item[f"{nome}_validada_ms"] = round((v - t0) * 1000, 1) if v else None
            linhas.append(item)
        return linhas


# --- infraestrutura comum ---------------------------------------------------------------------

def preparar(janela, com_ouvintes=True):
    if PROFILE.name != "testnet":
        raise SystemExit("rode com PISTIS_NETWORK=testnet")
    networks.ensure_submit_allowed(PROFILE, rpc)
    rede = networks.detect(rpc, PROFILE, refresh=True)
    if not rede.did:
        raise SystemExit("DID (XLS-40) inativo no nó")
    divergente = networks.prefix_mismatch(rede, PROFILE)
    if divergente:
        raise SystemExit(divergente)
    info = rpc("server_info")["info"]
    if info.get("server_state") != "full" or info.get("amendment_blocked"):
        raise SystemExit(f"T1 fora de full ou amendment_blocked: {info.get('server_state')}")
    contas = contas_da_rede()
    store = TrackingStore(IpfsStore(IPFS_API))
    if store.store.online():
        raise SystemExit("kubo ONLINE: a N10 só usa o IPFS offline (decisão do usuário)")
    network = network_for_profile(info)
    ouvintes, parar = {}, threading.Event()
    if com_ouvintes:
        enderecos = sorted(c.address for c in contas.values())
        ouvintes = {"t1": Ouvinte("t1", PROFILE.ws_url, enderecos, parar),
                    "publico": Ouvinte("publico", PUBLIC_WS, enderecos, parar)}
        for o in ouvintes.values():
            o.start()
        time.sleep(3)
    med = Medidor(contas, janela, ouvintes)
    registry = XrplDIDRegistry(RpcLedger(rpc, med.send), store, network)
    registry.check_network()
    leitura_t1 = XrplDIDRegistry(RpcLedger(rpc, _sem_envio), IpfsStore(IPFS_API), network)
    leitura_pub = XrplDIDRegistry(RpcLedger(rpc_publico, _sem_envio), IpfsStore(IPFS_API),
                                  network)
    meta = {"janela": janela, "inicio_utc": agora(), "rpc": JSON_RPC_URL,
            "servidor_publico": PUBLIC_RPC, "rede": rede.public(), "no_t1": estado_no(),
            "no_publico": estado_no(rpc_publico), "rede_did": network,
            "kubo": store.store.version().get("Version"), "kubo_online": False,
            "pins_antes": pins(IPFS_API), "python": platform.python_version(),
            "repo_head": _git_head(), "contas": [c.public() for c in contas.values()],
            "pares_t1_publico": pares_em_comum()}
    return {"contas": contas, "store": store, "registry": registry, "leitura_t1": leitura_t1,
            "leitura_pub": leitura_pub, "med": med, "network": network, "parar": parar,
            "ouvintes": ouvintes, "meta": meta}


def encerrar(ctx):
    ctx["parar"].set()
    for o in ctx["ouvintes"].values():
        o.join(timeout=5)


def estado_no(chamada=None):
    chamada = chamada or rpc
    info = chamada("server_info")["info"]
    state = chamada("server_state")["state"]
    vl = state.get("validated_ledger") or {}
    return {"t_utc": agora(), "build_version": info.get("build_version"),
            "server_state": info.get("server_state"), "network_id": info.get("network_id"),
            "complete_ledgers": info.get("complete_ledgers"), "peers": info.get("peers"),
            "load_factor": info.get("load_factor"),
            "validated_seq": (info.get("validated_ledger") or {}).get("seq"),
            "reserve_base_drops": vl.get("reserve_base"), "reserve_inc_drops": vl.get("reserve_inc"),
            "base_fee_drops": vl.get("base_fee"),
            "amendment_blocked": info.get("amendment_blocked", False)}


def pares_em_comum():
    """O servidor público é par direto do T1? (só a conclusão; IPs de terceiros não são gravados)."""
    try:
        ips = {a[4][0] for a in socket.getaddrinfo(PUBLIC_HOST, 51235)}
        out = subprocess.run(["wsl.exe", "-d", "xrpld-oficial", "-u", "root", "-e",
                              "/usr/bin/xrpld", "peers", "--conf=/etc/xrpld/t1.cfg"],
                             capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
        peers = (json.loads(out[out.index("{"):]).get("result") or {}).get("peers") or []
        diretos = sum(1 for p in peers if str(p.get("address", "")).rsplit(":", 1)[0]
                      .strip("[]") in ips)
        return {"peers_do_t1": len(peers), "ips_do_servidor_publico": len(ips),
                "peers_do_t1_que_sao_o_servidor_publico": diretos}
    except Exception as exc:  # noqa: BLE001
        return {"erro": f"{type(exc).__name__}: {exc}"}


def _git_head():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_DIR, capture_output=True,
                              text=True).stdout.strip()
    except OSError:
        return None


def rotacoes_t1(desde_utc):
    """Linhas ``SHAMapStore ... rotation`` do debug.log do T1 (só leitura, distro xrpld-oficial)."""
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    try:
        out = subprocess.run(["wsl.exe", "-d", "xrpld-oficial", "-u", "root", "-e", "/bin/grep",
                              "-ah", "-i", "rotat", T1_LOG], capture_output=True, timeout=60,
                             env=env).stdout.decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return {"erro": repr(exc)}
    linhas = [l.strip() for l in out.splitlines() if "SHAMapStore" in l]
    return {"desde_utc": desde_utc, "linhas": linhas[-40:]}


# --- pares e domínios -------------------------------------------------------------------------

def pool_de_pares(contas):
    e, b = contas["emissor"], contas["emissor_b"]
    tipos = [A.CRED_A, A.CRED_C, "PISTIS:KYB:v1", "PISTIS:CAPACIDADE:v1"]
    pool = [(e, A.CRED_B)]
    pool += [(e, t) for t in tipos] + [(b, A.CRED_B)] + [(b, t) for t in tipos]
    pool.append((contas["terceiro"], A.CRED_DEPOSITANTE))
    return pool  # 11 pares distintos; o 1º, (Emissor, CREDIT-ELIG:B), está em todos


def chave_canonica(issuer, ctype_hex):
    return (decode_classic_address(issuer), bytes.fromhex(ctype_hex))


def ordem_gravada(node):
    pares = [(c["Credential"]["Issuer"], c["Credential"]["CredentialType"].upper())
             for c in node.get("AcceptedCredentials") or []]
    ordenada = sorted(pares, key=lambda p: chave_canonica(*p))
    por_texto = sorted(pares)
    return pares, pares == ordenada, pares == por_texto


def criar_dominio(ctx, k, rng, rotulo=None):
    med, contas = ctx["med"], ctx["contas"]
    pool = pool_de_pares(contas)
    escolhidos = [pool[0]] + rng.sample(pool[1:10], k - 1)
    declarados = escolhidos[:]
    rng.shuffle(declarados)
    tx = {"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": A.pares_json(declarados)}
    rec = med.enviar(tx, contas["loan_broker"].wallet, rotulo or f"PermissionedDomainSet ({k})")
    domain_id = L.created(rec, "PermissionedDomain") if rec.get("result") == "tesSUCCESS" \
        else None
    ordem = None
    if domain_id:
        node = L.entry(domain_id)
        gravados, canonica, texto = ordem_gravada(node)
        decl = [(i.address, text_hex(t)) for i, t in declarados]
        ordem = {"janela": med.janela, "iteracao": med.iteracao, "pares": k,
                 "domain_id": domain_id, "hash": rec["hash"],
                 "declarada_em_ordem_canonica": decl == sorted(
                     decl, key=lambda p: chave_canonica(*p)),
                 "gravada_igual_declarada": gravados == decl,
                 "gravada_em_ordem_canonica_accountid_tipo": canonica,
                 "gravada_em_ordem_do_texto_r_endereco": texto,
                 "conjunto_igual": sorted(gravados) == sorted(decl)}
    return domain_id, rec, ordem


def apagar_dominio(ctx, domain_id, rotulo):
    return ctx["med"].enviar({"TransactionType": "PermissionedDomainDelete",
                              "DomainID": domain_id}, ctx["contas"]["loan_broker"].wallet,
                             rotulo)


def tentativa_11(ctx):
    med, contas = ctx["med"], ctx["contas"]
    med.contexto("T-DOM1", "11")
    pool = pool_de_pares(contas)
    rec = med.enviar({"TransactionType": "PermissionedDomainSet",
                      "AcceptedCredentials": A.pares_json(pool)},
                     contas["loan_broker"].wallet, "PermissionedDomainSet (11, rejeição)")
    return {"engine_result": rec.get("engine_result"),
            "mensagem": rec.get("engine_result_message"), "incluida": rec.get("included"),
            "hash": rec.get("hash"), "delta_saldo_drops": rec["_linha"]["delta_saldo_drops"]}


# --- resolução T-DID2 -------------------------------------------------------------------------

def resolver(registry, did, nome, max_espera_s=20):
    t_ini, tentativas = time.time(), 0
    while True:
        tentativas += 1
        try:
            out = registry.resolve_with_metadata(did)
            tm = dict(registry.last_timings)
            return {"leitor": nome, "ok": True, "tentativas": tentativas,
                    "ledger_index": out["didDocumentMetadata"]["ledger_index"],
                    "documento_bytes": out["didDocumentMetadata"]["document_bytes"],
                    "ledger_entry_ms": tm["ledger_entry_ms"], "store_get_ms": tm["store_get_ms"],
                    "conferencias_ms": tm["conferencias_ms"], "total_ms": tm["total_ms"],
                    "documento": out["didDocument"]}
        except DIDNotFound as exc:
            if time.time() - t_ini > max_espera_s:
                return {"leitor": nome, "ok": False, "tentativas": tentativas, "erro": str(exc)}
            time.sleep(0.5)
        except Exception as exc:  # noqa: BLE001
            return {"leitor": nome, "ok": False, "tentativas": tentativas,
                    "erro": f"{type(exc).__name__}: {exc}"}


# --- medir ------------------------------------------------------------------------------------

def iteracao(ctx, i, rng, did_rows, fluxo_rows, ordem_rows, ids):
    med, contas, store, registry = ctx["med"], ctx["contas"], ctx["store"], ctx["registry"]
    emissor, tomador, broker = contas["emissor"], contas["tomador"], contas["loan_broker"]
    med.iteracao = i
    fluxo = {"janela": med.janela, "iteracao": i, "t_utc": agora()}
    t_fluxo = time.perf_counter()
    # T-DID1: DIDSet do Emissor (metodologia no IPFS + DIDSet validado)
    med.contexto("T-DID1", "DIDSet")
    issuer_id = Identity.from_seed(emissor.seed, ctx["network"])
    t0 = time.perf_counter()
    ed = ensure_issuer_did(registry, issuer_id, emissor.wallet, METHODOLOGY_DOC)
    fluxo["did_emissor_ms"] = (time.perf_counter() - t0) * 1000
    fluxo["did_emissor_timings"] = dict(registry.last_timings)
    if not ed.get("publicado"):
        raise L.SetupError("DID do Emissor já existia antes do DIDSet da iteração")
    fluxo.update(did_uri=ed["uri"], did_uri_bytes=ed["uri_bytes"],
                 did_documento_bytes=ed["document_bytes"], didset_hash=ed["hash"])
    # T-DID2: leitor sem chave, T1 e servidor público em ordem ABBA
    ordem = ["t1", "publico"] if i % 4 in (0, 3) else ["publico", "t1"]
    esperado = issuer_id.did_document(ed["methodology_uri"],
                                      methodology_digest=ed["methodology_digest"])
    for pos, nome in enumerate(ordem):
        reg = ctx["leitura_t1"] if nome == "t1" else ctx["leitura_pub"]
        r = resolver(reg, issuer_id.did, nome)
        doc = r.pop("documento", None)
        r.update(janela=med.janela, iteracao=i, posicao=pos, did=issuer_id.did,
                 documento_igual=doc == esperado, didset_ledger=ed["ledger_index"])
        did_rows.append(r)
    # j3 em diante: 2ª leitura no servidor público logo em seguida (conexão TLS reaproveitada);
    # a 1ª inclui o handshake, porque o servidor fecha a conexão ociosa entre iterações
    r = resolver(ctx["leitura_pub"], issuer_id.did, "publico_quente")
    doc = r.pop("documento", None)
    r.update(janela=med.janela, iteracao=i, posicao=2, did=issuer_id.did,
             documento_igual=doc == esperado, didset_ledger=ed["ledger_index"])
    did_rows.append(r)
    # T-DOM1/T-DOM2: domínios 1/2/5/10 intercalados (quadrado latino)
    tamanhos = TAMANHOS[i % 4:] + TAMANHOS[:i % 4]
    dominios = {}
    for k in tamanhos:
        med.contexto("T-DOM1", str(k))
        domain_id, rec, ordem_info = criar_dominio(ctx, k, rng)
        if not domain_id:
            raise L.SetupError(f"PermissionedDomainSet ({k}): {rec.get('engine_result')} / "
                               f"{rec.get('result')}")
        dominios[k] = domain_id
        ids["dominios"].append(domain_id)
        ordem_rows.append(ordem_info)
    # T-VC1 / T-CRED1: VC cifrada no IPFS e Credential com URI
    borrower_id = Identity.from_seed(tomador.seed, ctx["network"])
    claims = {**CLAIMS, "methodology": ed["methodology_uri"]}
    t0 = time.perf_counter()
    emis = prepare_issuance(store, issuer_id, borrower_id.did,
                            borrower_id.signing_key.verify_key, A.CRED_B, claims)
    fluxo["emissao_offchain_ms"] = (time.perf_counter() - t0) * 1000
    fluxo.update(vc_uri=emis["uri"], vc_cifrada_bytes=len(emis["ciphertext"]))
    med.contexto("T-CRED1", "CredentialCreate")
    t0 = time.perf_counter()
    r1 = med.enviar({"TransactionType": "CredentialCreate", "Subject": tomador.address,
                     "CredentialType": text_hex(A.CRED_B), "URI": emis["fields"]["URI"],
                     "Expiration": emis["fields"]["Expiration"]}, emissor.wallet,
                    "CredentialCreate (URI da VC cifrada)", contraparte=tomador.address)
    fluxo["credential_create_ms"] = (time.perf_counter() - t0) * 1000
    if r1.get("result") != "tesSUCCESS":
        raise L.SetupError(f"CredentialCreate: {r1.get('engine_result')} / {r1.get('result')}")
    ids["credenciais"].append((emissor, tomador, A.CRED_B))
    med.contexto("T-CRED1", "CredentialAccept")
    t0 = time.perf_counter()
    r2 = med.enviar({"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                     "CredentialType": text_hex(A.CRED_B)}, tomador.wallet, "CredentialAccept",
                    contraparte=emissor.address)
    fluxo["credential_accept_ms"] = (time.perf_counter() - t0) * 1000
    if r2.get("result") != "tesSUCCESS":
        raise L.SetupError(f"CredentialAccept: {r2.get('engine_result')} / {r2.get('result')}")
    # VP do Tomador (domain = DomainID do domínio de 1 par) e verificação do Loan Broker
    domain = dominios[1]
    challenge = new_challenge()
    t0 = time.perf_counter()
    node, _, _ = L.credential_entry(tomador.address, emissor.address, text_hex(A.CRED_B))
    vp, uri_lido = holder_presentation(store, node, borrower_id, challenge, domain)
    fluxo["vp_tomador_ms"] = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    verif = broker_check(vp, ctx["leitura_t1"], challenge, domain, rpc)
    fluxo["verificacao_loan_broker_ms"] = (time.perf_counter() - t0) * 1000
    fluxo.update(vp_aceita=verif["aceita"], vp_motivo=verif.get("motivo"),
                 verificacao_ledger=verif.get("ledger_index"), uri_lido_igual=uri_lido ==
                 emis["uri"], expiration_igual_validuntil=emis["fields"]["Expiration"] ==
                 xrpl_expiration(emis["vc"]))
    fluxo["fluxo_ate_verificacao_ms"] = (time.perf_counter() - t_fluxo) * 1000
    # T-CRED1: CredentialDelete (revogação pelo Emissor)
    med.contexto("T-CRED1", "CredentialDelete")
    r3 = med.enviar({"TransactionType": "CredentialDelete", "Subject": tomador.address,
                     "Issuer": emissor.address, "CredentialType": text_hex(A.CRED_B)},
                    emissor.wallet, "CredentialDelete (Emissor)", contraparte=tomador.address)
    if r3.get("result") == "tesSUCCESS":
        ids["credenciais"].remove((emissor, tomador, A.CRED_B))
    # T-DID1: DIDDelete do Emissor
    med.contexto("T-DID1", "DIDDelete")
    registry.deactivate(emissor.wallet)
    # domínios apagados na ordem de criação
    for k in tamanhos:
        med.contexto("T-DOM1", f"{k}-delete")
        rec = apagar_dominio(ctx, dominios[k], f"PermissionedDomainDelete ({k})")
        if rec.get("result") == "tesSUCCESS":
            ids["dominios"].remove(dominios[k])
    fluxo["iteracao_total_ms"] = (time.perf_counter() - t_fluxo) * 1000
    fluxo_rows.append(fluxo)
    print(f"[{med.janela} it {i}] VP {'aceita' if verif['aceita'] else verif.get('motivo')}; "
          f"iteração {fluxo['iteracao_total_ms'] / 1000:.1f} s", flush=True)


def cmd_medir(args):
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    ctx = preparar(args.janela)
    med, contas = ctx["med"], ctx["contas"]
    rng = random.Random(f"N10-{args.janela}")
    did_rows, fluxo_rows, ordem_rows, falhas = [], [], [], []
    ids = {"dominios": [], "credenciais": []}
    meta = ctx["meta"]
    extra = {}
    tomador = contas["tomador"]
    try:
        med.iteracao = "setup"
        med.contexto("setup", "DIDSet Tomador")
        out = ensure_did(ctx["registry"], Identity.from_seed(tomador.seed, ctx["network"]),
                         tomador.wallet)
        extra["did_tomador"] = {k: out.get(k) for k in ("did", "publicado", "hash",
                                                        "ledger_index", "uri")}
        extra["tentativa_11_pares"] = tentativa_11(ctx)
        for i in range(args.inicio, args.inicio + args.n):
            try:
                iteracao(ctx, i, rng, did_rows, fluxo_rows, ordem_rows, ids)
            except Exception as exc:  # noqa: BLE001 - registra, limpa e segue
                falhas.append({"iteracao": i, "erro": f"{type(exc).__name__}: {exc}"[:500],
                               "t_utc": agora()})
                print("FALHA", falhas[-1], flush=True)
                limpar_estado(ctx, ids, "recuperacao")
                if len(falhas) >= 3:
                    break
    finally:
        med.iteracao = "fim"
        limpar_estado(ctx, ids, "fim", apagar_did_tomador=True)
        time.sleep(8)  # últimas mensagens dos ouvintes
        med.completar_ws()
        prop = med.propagacao()
        encerrar(ctx)
        desfeitos = ctx["store"].cleanup()
        meta.update(fim_utc=agora(), no_t1_fim=estado_no(), no_publico_fim=estado_no(rpc_publico),
                    pins_desfeitos=len(desfeitos), pins_depois=pins(IPFS_API),
                    restantes=objetos_das_contas(contas), falhas=falhas, extra=extra,
                    ouvintes={n: {"eventos": o.eventos, "mensagens": len(o.chegadas),
                                  "ledgers": len(o.ledgers)}
                              for n, o in ctx["ouvintes"].items()},
                    rotacoes_t1=rotacoes_t1(meta["inicio_utc"]))
        meta["pins_iguais_antes_e_depois"] = meta["pins_antes"] == meta["pins_depois"]
        base = saida / f"N10-medir-{args.janela}"
        gravar_csv(f"{base}-tx.csv", med.linhas, TX_CAMPOS)
        gravar_json(f"{base}.json", {
            "meta": meta, "resolucao_T-DID2": did_rows, "fluxo_T-VC1": fluxo_rows,
            "ordem_T-DOM2": ordem_rows, "propagacao_T-PROP": prop,
            "ledgers": {n: o.ledgers for n, o in ctx["ouvintes"].items()}})
        print("->", base, "falhas:", len(falhas), flush=True)
    return 0 if not falhas else 1


# --- limpeza ----------------------------------------------------------------------------------

def objetos_das_contas(contas):
    out = {}
    for c in contas.values():
        objs = L.account_objects(c.address)
        out[c.papel] = sorted({o["LedgerEntryType"] for o in objs})
        out[c.papel + "_owner_count"] = conta_info(c.address)[0]
    return out


def limpar_estado(ctx, ids, rotulo, apagar_did_tomador=False):
    """Apaga Credentials, domínios e DIDs das 6 contas que tenham sobrado (o DID do Tomador
    só com ``apagar_did_tomador``)."""
    med, contas = ctx["med"], ctx["contas"]
    por_endereco = {c.address: c for c in contas.values()}
    med.contexto("limpeza", rotulo)
    feitos, vistos = [], set()
    for c in contas.values():
        for o in L.account_objects(c.address):
            idx, tipo = o.get("index"), o["LedgerEntryType"]
            if idx in vistos:
                continue
            vistos.add(idx)
            try:
                if tipo == "Credential" and o["Issuer"] in por_endereco:
                    emissor = por_endereco[o["Issuer"]]
                    rec = med.enviar({"TransactionType": "CredentialDelete",
                                      "Subject": o["Subject"], "Issuer": o["Issuer"],
                                      "CredentialType": o["CredentialType"]}, emissor.wallet,
                                     f"CredentialDelete (limpeza {rotulo})")
                elif tipo == "PermissionedDomain" and o.get("Owner") == c.address:
                    rec = med.enviar({"TransactionType": "PermissionedDomainDelete",
                                      "DomainID": idx}, c.wallet,
                                     f"PermissionedDomainDelete (limpeza {rotulo})")
                elif tipo == "DID" and o.get("Account") == c.address and (
                        apagar_did_tomador or c.papel != "tomador"):
                    rec = med.enviar({"TransactionType": "DIDDelete"}, c.wallet,
                                     f"DIDDelete (limpeza {rotulo}, {c.papel})")
                else:
                    continue
                feitos.append({"tipo": tipo, "index": idx, "resultado": rec.get("result")})
            except Exception as exc:  # noqa: BLE001
                feitos.append({"tipo": tipo, "index": idx, "erro": repr(exc)[:200]})
    ids["dominios"].clear()
    ids["credenciais"].clear()
    return feitos


def cmd_limpar(args):
    ctx = preparar(args.janela or "limpeza", com_ouvintes=False)
    try:
        feitos = limpar_estado(ctx, {"dominios": [], "credenciais": []}, "manual",
                               apagar_did_tomador=True)
        restantes = objetos_das_contas(ctx["contas"])
    finally:
        encerrar(ctx)
    saida = Path(args.saida)
    gravar_csv(saida / "N10-limpeza-tx.csv", ctx["med"].linhas, TX_CAMPOS)
    gravar_json(saida / "N10-limpeza.json", {"t_utc": agora(), "feitos": feitos,
                                             "restantes": restantes})
    print(json.dumps(restantes, indent=1))


# --- T-CRED2: expiração -----------------------------------------------------------------------

def cmd_expiracao(args):
    saida = Path(args.saida)
    ctx = preparar(f"{args.janela}-exp", com_ouvintes=False)
    med, contas = ctx["med"], ctx["contas"]
    emissor_b, tomador, deposit, terceiro = (contas["emissor_b"], contas["tomador"],
                                             contas["depositante"], contas["terceiro"])
    tipo = text_hex(A.CRED_B)
    reg = {"janela": args.janela, "margem_s": args.margem}
    med.iteracao = 0
    try:
        ref = L.validated_ledger()
        expiration = ref["close_time"] + args.margem
        reg.update(ledger_referencia=ref, Expiration=expiration)
        med.contexto("T-CRED2", "CredentialCreate (aceita antes)")
        a = med.enviar({"TransactionType": "CredentialCreate", "Subject": tomador.address,
                        "CredentialType": tipo, "Expiration": expiration}, emissor_b.wallet,
                       "CredentialCreate (Expiration curta, Tomador)",
                       contraparte=tomador.address)
        med.contexto("T-CRED2", "CredentialCreate (não aceita)")
        b = med.enviar({"TransactionType": "CredentialCreate", "Subject": deposit.address,
                        "CredentialType": tipo, "Expiration": expiration}, emissor_b.wallet,
                       "CredentialCreate (Expiration curta, Depositante)",
                       contraparte=deposit.address)
        med.contexto("T-CRED2", "CredentialAccept (antes de expirar)")
        c = med.enviar({"TransactionType": "CredentialAccept", "Issuer": emissor_b.address,
                        "CredentialType": tipo}, tomador.wallet, "CredentialAccept (antes)",
                       contraparte=emissor_b.address)
        med.contexto("T-CRED2", "CredentialDelete terceiro (antes; controle)")
        d = med.enviar({"TransactionType": "CredentialDelete", "Subject": tomador.address,
                        "Issuer": emissor_b.address, "CredentialType": tipo}, terceiro.wallet,
                       "CredentialDelete terceiro (antes de expirar)")
        node_antes, _, _ = L.credential_entry(tomador.address, emissor_b.address, tipo)
        lv = L.validated_ledger()
        reg["antes"] = {"ledger": lv, "valida": _credential_valid(node_antes, lv["close_time"]),
                        "existe": node_antes is not None}
        t_espera = time.time()
        after = L.wait_close_time_after(expiration, timeout=args.margem + 120)
        reg["espera_ate_expirar_s"] = round(time.time() - t_espera, 1)
        reg["primeiro_validado_apos_expirar"] = after
        node_exp, idx, _ = L.credential_entry(tomador.address, emissor_b.address, tipo)
        node_pub = rpc_publico("ledger_entry", credential={
            "subject": tomador.address, "issuer": emissor_b.address, "credential_type": tipo},
            ledger_index="validated")
        reg["apos_expirar"] = {
            "objeto_existe_t1": node_exp is not None, "credential_index": idx,
            "objeto_existe_publico": bool(node_pub.get("node")),
            "Expiration": (node_exp or {}).get("Expiration"),
            "close_time": after["close_time"],
            "valida": _credential_valid(node_exp, after["close_time"])}
        med.contexto("T-CRED2", "CredentialAccept (expirada)")
        e = med.enviar({"TransactionType": "CredentialAccept", "Issuer": emissor_b.address,
                        "CredentialType": tipo}, deposit.wallet,
                       "CredentialAccept (Depositante, já expirada)",
                       contraparte=emissor_b.address)
        node_dep, _, err_dep = L.credential_entry(deposit.address, emissor_b.address, tipo)
        med.contexto("T-CRED2", "CredentialDelete terceiro (expirada)")
        f = med.enviar({"TransactionType": "CredentialDelete", "Subject": tomador.address,
                        "Issuer": emissor_b.address, "CredentialType": tipo}, terceiro.wallet,
                       "CredentialDelete terceiro (expirada)", contraparte=tomador.address)
        node_fim, _, err_fim = L.credential_entry(tomador.address, emissor_b.address, tipo)
        hdr = L.ledger_header(int(f["ledger_index"])) if f.get("ledger_index") else None
        reg["resultados"] = {
            "CredentialCreate_tomador": a.get("result"), "CredentialCreate_depositante":
            b.get("result"), "CredentialAccept_antes": c.get("result"),
            "CredentialDelete_terceiro_antes": d.get("result"),
            "CredentialAccept_expirada": e.get("result"),
            "credencial_depositante_apos_accept_expirado": "existe" if node_dep else err_dep,
            "CredentialDelete_terceiro_expirada": f.get("result"),
            "credencial_tomador_apos_delete": "existe" if node_fim else err_fim,
            "ledger_do_delete": hdr,
            "parent_close_time_maior_que_Expiration": (hdr or {}).get("parent_close_time", 0)
            > expiration}
        reg["esperado"] = {"CredentialDelete_terceiro_antes": "tecNO_PERMISSION",
                           "CredentialAccept_expirada": "tecEXPIRED (objeto apagado)",
                           "CredentialDelete_terceiro_expirada": "tesSUCCESS"}
        reg["conforme"] = (d.get("result") == "tecNO_PERMISSION"
                           and e.get("result") == "tecEXPIRED" and node_dep is None
                           and f.get("result") == "tesSUCCESS" and node_fim is None
                           and reg["antes"]["valida"] and not reg["apos_expirar"]["valida"]
                           and reg["apos_expirar"]["objeto_existe_t1"])
    finally:
        reg["limpeza"] = limpar_estado(ctx, {"dominios": [], "credenciais": []}, "expiracao")
        reg["restantes"] = objetos_das_contas(contas)
        encerrar(ctx)
        base = saida / f"N10-expiracao-{args.janela}"
        gravar_csv(f"{base}-tx.csv", med.linhas, TX_CAMPOS)
        gravar_json(f"{base}.json", {"meta": ctx["meta"], "registro": reg})
    print("T-CRED2", "conforme" if reg.get("conforme") else "DIVERGENTE", json.dumps(
        reg.get("resultados"), ensure_ascii=False, default=str)[:600])
    return 0 if reg.get("conforme") else 1


# --- T-VC2: P01–P06 adaptados à testnet ------------------------------------------------------

def _scan_publico(hashes):
    """P01 adaptado: varre transações e objetos pelo servidor público (o que qualquer um vê)."""
    from tests.cenarios import cenarios as C
    txs, objetos, ids = [], [], set()
    for h in hashes:
        tx = rpc_publico("tx", transaction=h)
        txs.append({"hash": h, "tx": {k: v for k, v in tx.items() if k != "meta"},
                    "meta": tx.get("meta")})
        for n in (tx.get("meta") or {}).get("AffectedNodes", []):
            for kind in ("CreatedNode", "ModifiedNode", "DeletedNode"):
                if kind in n:
                    ids.add((n[kind]["LedgerIndex"], int(tx["ledger_index"])))
    for idx, lidx in sorted(ids):
        node = rpc_publico("ledger_entry", index=idx, ledger_index=lidx).get("node")
        if node is not None:
            objetos.append({"index": idx, "ledger_index": lidx, "node": node})
    return txs, objetos, C


def cmd_cenarios(args):
    saida = Path(args.saida)
    ctx = preparar("vc2", com_ouvintes=False)
    med, contas, store = ctx["med"], ctx["contas"], ctx["store"]
    emissor, tomador, broker, terceiro = (contas["emissor"], contas["tomador"],
                                          contas["loan_broker"], contas["terceiro"])
    net = ctx["network"]
    leitura, leitura_pub = ctx["leitura_t1"], ctx["leitura_pub"]
    regs, hashes = {}, []
    med.iteracao = 0
    unit = rodar_unittest_offchain()

    def h(rec):
        if rec and rec.get("hash") and rec.get("included"):
            hashes.append(rec["hash"])
        return rec

    try:
        med.contexto("T-VC2", "setup")
        issuer_id = Identity.from_seed(emissor.seed, net)
        borrower_id = Identity.from_seed(tomador.seed, net)
        broker_id = Identity.from_seed(broker.seed, net)
        ed = ensure_issuer_did(ctx["registry"], issuer_id, emissor.wallet, METHODOLOGY_DOC)
        hashes.append(ed["hash"])
        bd = ensure_did(ctx["registry"], borrower_id, tomador.wallet)
        if bd.get("hash"):
            hashes.append(bd["hash"])
        rng = random.Random("N10-vc2")
        domain_id, rec_dom, _ = criar_dominio(ctx, 1, rng, "PermissionedDomainSet (VP domain)")
        h(rec_dom)
        claims = {**CLAIMS, "methodology": ed["methodology_uri"]}
        emis = prepare_issuance(store, issuer_id, borrower_id.did,
                                borrower_id.signing_key.verify_key, A.CRED_B, claims)
        h(med.enviar({"TransactionType": "CredentialCreate", "Subject": tomador.address,
                      "CredentialType": text_hex(A.CRED_B), "URI": emis["fields"]["URI"],
                      "Expiration": emis["fields"]["Expiration"]}, emissor.wallet,
                     "CredentialCreate (VC2)", contraparte=tomador.address))
        acc = h(med.enviar({"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                            "CredentialType": text_hex(A.CRED_B)}, tomador.wallet,
                           "CredentialAccept (VC2)", contraparte=emissor.address))
        # P01 (adaptado): nada da avaliação on-chain, lido pelo servidor público
        esperar_publico(acc.get("ledger_index"))
        txs, objetos, C = _scan_publico(hashes)
        hits, revealed = [], []
        C._scan(txs, "transacoes", hits, revealed, emis["ciphertext"].hex()[:32])
        C._scan(objetos, "objetos", hits, revealed, emis["ciphertext"].hex()[:32])
        regs["P01"] = {"esperado": "nenhum valor da avaliação on-chain (a classe aparece no "
                       "CredentialType por decisão de projeto)",
                       "transacoes": len(txs), "objetos": len(objetos), "ocorrencias": hits,
                       "legiveis": sorted({r["valor"] for r in revealed}),
                       "fonte": "servidor público (s.altnet)", "conforme": not hits,
                       "adaptacao": "transações de identidade (DIDSet, PermissionedDomainSet, "
                                    "CredentialCreate/Accept); sem Vault/LoanSet na testnet"}
        # P02: terceiro obtém o texto cifrado pelo URI on-chain e não decifra
        node_pub = rpc_publico("ledger_entry", credential={
            "subject": tomador.address, "issuer": emissor.address,
            "credential_type": text_hex(A.CRED_B)}, ledger_index="validated").get("node")
        uri = bytes.fromhex(node_pub["URI"]).decode()
        cipher = IpfsStore(IPFS_API).get(uri)
        tentativas = {}
        for nome, ident in (("terceiro_sem_relacao", Identity.from_seed(terceiro.seed, net)),
                            ("loan_broker_sem_VP", broker_id)):
            try:
                decrypt_from_holder(cipher, ident.signing_key)
                tentativas[nome] = "decifrou (falha de confidencialidade)"
            except CryptoError:
                tentativas[nome] = "CryptoError: não decifrou"
        from tests.cenarios.cenarios import TEXT_TERMS
        texto = cipher.decode("latin-1")
        regs["P02"] = {"esperado": "falha ao decifrar (sem apresentação do titular)",
                       "URI_lido_no_servidor_publico": uri, "bytes_cifrados": len(cipher),
                       "tentativas": tentativas,
                       "termos_no_texto_cifrado": [t for t in TEXT_TERMS if t in texto],
                       "unittest_offchain_ok": unit["ok"],
                       "conforme": all(v.startswith("CryptoError") for v in tentativas.values())
                       and unit["ok"] and not [t for t in TEXT_TERMS if t in texto],
                       "limitacao": "texto cifrado obtido do kubo local offline pelo CID "
                                    "on-chain; T-IPFS (gateway público) não executado por "
                                    "decisão do usuário"}
        # P03: Loan Broker lê via VP (domain = DomainID) e confere pelo DID on-chain
        vc, _ = read_credential(store, node_pub, borrower_id)
        challenge = new_challenge()
        vp = create_presentation(vc, borrower_id, challenge, domain_id)
        v = broker_check(vp, leitura, challenge, domain_id, rpc)
        v_pub = broker_check(vp, leitura_pub, challenge, domain_id, rpc_publico)
        neg = {}
        lido = ({k: v["credentialSubject"].get(k) for k in ("riskClass", "maxTermDays")}
                if v["aceita"] else None)
        # cópia profunda: a adulteração não pode alterar a VC usada em P04–P06
        adult = create_presentation(json.loads(json.dumps(vc)), borrower_id, challenge,
                                    domain_id)
        adult["verifiableCredential"][0]["credentialSubject"]["riskClass"] = "A"
        neg["VC_adulterada_riskClass_A"] = broker_check(adult, leitura, challenge, domain_id, rpc)
        neg["VP_para_outro_domain"] = broker_check(
            create_presentation(vc, borrower_id, challenge, "0" * 63 + "1"), leitura, challenge,
            domain_id, rpc)
        neg["VP_com_outro_challenge"] = broker_check(
            create_presentation(vc, borrower_id, new_challenge(), domain_id), leitura, challenge,
            domain_id, rpc)
        regs["P03"] = {"esperado": "VP aceita; classe, limite e prazo lidos; negativos rejeitados",
                       "aceita_t1": v["aceita"], "aceita_servidor_publico": v_pub["aceita"],
                       "ledger_t1": v.get("ledger_index"), "ledger_publico": v_pub.get(
                           "ledger_index"), "motivo": v.get("motivo") or v_pub.get("motivo"),
                       "lido": lido,
                       "negativos": {k: r.get("motivo") or "aceita (falha)"
                                     for k, r in neg.items()},
                       "conforme": v["aceita"] and v_pub["aceita"] and lido
                       and lido["riskClass"] == "B" and not any(r["aceita"]
                                                                for r in neg.values()),
                       "adaptacao": "domain = DomainID do domínio do Loan Broker (sem Vault na "
                                    "testnet); verificação repetida lendo do servidor público"}
        # P04: documento DID do Emissor adulterado
        original = leitura.resolve(issuer_id.did)
        atacante = Identity.generate(net)
        adulterado = json.loads(json.dumps(original))
        adulterado["verificationMethod"][0]["publicKeyMultibase"] = \
            atacante.did_document()["verificationMethod"][0]["publicKeyMultibase"]
        dados = canonical(adulterado)

        def tentar(registry):
            try:
                registry.resolve(issuer_id.did)
                return {"resultado": "resolveu (falha)", "erro": None}
            except DIDResolutionError as exc:
                return {"resultado": "rejeitado", "erro": type(exc).__name__,
                        "pelo_Data": "não confere com o Data" in str(exc)}

        class EspelhoAdulterado:
            def get(self, uri_, max_bytes=None):
                if uri_ == ed["uri"]:
                    return dados
                return IpfsStore(IPFS_API).get(uri_, max_bytes=max_bytes)

        caso_a = tentar(XrplDIDRegistry(RpcLedger(rpc, _sem_envio), EspelhoAdulterado(), net))
        uri_adult = store.put(dados)
        med.contexto("T-VC2", "P04")
        rb = h(med.enviar({"TransactionType": "DIDSet", "URI": uri_hex(uri_adult)},
                          emissor.wallet, "DIDSet (só URI -> documento adulterado)"))
        caso_b = tentar(leitura)
        caso_b["ledger_publico_alcancou_o_DIDSet"] = esperar_publico(rb.get("ledger_index"))
        caso_b_pub = tentar(leitura_pub)
        rc = h(med.enviar({"TransactionType": "DIDSet", "URI": uri_hex(ed["uri"])},
                          emissor.wallet, "DIDSet (controle: URI original)"))
        try:
            restaurado = leitura.resolve(issuer_id.did) == original
        except DIDResolutionError:
            restaurado = False
        regs["P04"] = {"esperado": "DIDIntegrityError pelo Data nas duas adulterações",
                       "a_espelho": caso_a, "b_URI_trocado_t1": caso_b,
                       "b_URI_trocado_publico": caso_b_pub, "DIDSet_adulterado": rb.get("hash"),
                       "DIDSet_controle": rc.get("hash"), "controle_restaurado": restaurado,
                       "conforme": all(x["erro"] == "DIDIntegrityError" and x["pelo_Data"]
                                       for x in (caso_a, caso_b, caso_b_pub)) and restaurado}
        # P06: outra conta apresenta a VC do Tomador
        med.contexto("T-VC2", "P06")
        outra_id = Identity.from_seed(terceiro.seed, net)
        od = ensure_did(ctx["registry"], outra_id, terceiro.wallet)
        if od.get("hash"):
            hashes.append(od["hash"])

        def apresentar(holder):
            ch = new_challenge()
            return broker_check(create_presentation(vc, holder, ch, domain_id), leitura, ch,
                                domain_id, rpc)
        propria = apresentar(outra_id)
        em_nome = apresentar(Identity(borrower_id.account, outra_id.signing_key, net))
        controle = apresentar(borrower_id)
        regs["P06"] = {"esperado": "VP rejeitada nos dois casos; controle aceito",
                       "a_VP_da_outra_conta": propria.get("motivo") or "aceita (falha)",
                       "b_VP_em_nome_do_Tomador": em_nome.get("motivo") or "aceita (falha)",
                       "controle_aceito": controle["aceita"],
                       "conforme": not propria["aceita"]
                       and "titular da VP difere" in propria.get("motivo", "")
                       and not em_nome["aceita"]
                       and "assinatura inválida" in em_nome.get("motivo", "")
                       and controle["aceita"]}
        # P05: DID do Emissor apagado depois da emissão
        med.contexto("T-VC2", "P05")
        ch1 = new_challenge()
        antes = broker_check(create_presentation(vc, borrower_id, ch1, domain_id), leitura, ch1,
                             domain_id, rpc)
        dele = ctx["registry"].deactivate(emissor.wallet)
        hashes.append(dele["hash"])
        try:
            leitura.resolve(issuer_id.did)
            resolucao = "resolveu (falha)"
        except DIDNotFound as exc:
            resolucao = f"DIDNotFound: {exc}"
        ch2 = new_challenge()
        depois = broker_check(create_presentation(vc, borrower_id, ch2, domain_id), leitura,
                              ch2, domain_id, rpc)
        cred_node, _, _ = L.credential_entry(tomador.address, emissor.address,
                                             text_hex(A.CRED_B))
        lv = L.validated_ledger()
        regs["P05"] = {"esperado": "VP rejeitada depois do DIDDelete; a Credential segue válida "
                       "no ledger", "antes_aceita": antes["aceita"],
                       "DIDDelete": dele["hash"], "resolucao": resolucao,
                       "depois": {"aceita": depois["aceita"], "causa": depois.get("causa"),
                                  "motivo": (depois.get("motivo") or "")[:300]},
                       "credential_valida_no_ledger": _credential_valid(cred_node,
                                                                        lv["close_time"]),
                       "parte_nao_executada": "LoanSet: LendingProtocol inativo na testnet "
                                              "(a parte do LoanSet fica para a N11/N12)",
                       "conforme": antes["aceita"] and not depois["aceita"]
                       and resolucao.startswith("DIDNotFound")}
        for k in ("P01", "P02", "P03", "P04", "P05", "P06"):
            r = regs[k]
            r["status"] = ("parcial" if k == "P05" and r["conforme"] else
                           "conforme" if r["conforme"] else "divergente")
            print(k, r["status"], flush=True)
    finally:
        limpeza = limpar_estado(ctx, {"dominios": [], "credenciais": []}, "vc2",
                                apagar_did_tomador=True)
        desfeitos = store.cleanup()
        restantes = objetos_das_contas(contas)
        meta = ctx["meta"]
        meta.update(fim_utc=agora(), pins_desfeitos=len(desfeitos), pins_depois=pins(IPFS_API),
                    unittest_offchain={k: unit[k] for k in ("comando", "returncode", "ok")},
                    restantes=restantes, limpeza=limpeza, hashes_varridos=hashes)
        meta["pins_iguais_antes_e_depois"] = meta["pins_antes"] == meta["pins_depois"]
        gravar_csv(saida / "N10-vc2-tx.csv", med.linhas, TX_CAMPOS)
        gravar_json(saida / "N10-vc2.json", {"meta": meta, "registros": regs})
        encerrar(ctx)
    return 0 if all(r.get("conforme") for r in regs.values()) and len(regs) == 6 else 1


def esperar_publico(ledger_index, timeout=30):
    """Espera o ledger validado do servidor público alcançar ``ledger_index``."""
    if not ledger_index:
        return False
    fim = time.time() + timeout
    while time.time() < fim:
        if int(rpc_publico("ledger", ledger_index="validated")["ledger"]["ledger_index"]) \
                >= int(ledger_index):
            return True
        time.sleep(0.5)
    return False


def rodar_unittest_offchain():
    # sem as chaves injetadas do .env.testnet nem os opt-ins (os testes são offline)
    env = {k: v for k, v in os.environ.items()
           if k not in networks._STATE["injected"] and k not in networks.PROCESS_ONLY_KEYS
           and k != "PISTIS_NETWORK"}
    proc = subprocess.run([sys.executable, "-m", "unittest", "tests.offchain.test_offchain"],
                          cwd=PROJECT_DIR, capture_output=True, text=True, encoding="utf-8",
                          env=env)
    return {"comando": "python -m unittest tests.offchain.test_offchain",
            "returncode": proc.returncode, "ok": proc.returncode == 0}


# --- feature ----------------------------------------------------------------------------------

def cmd_feature(args):
    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    out = {"t_utc": agora()}
    for nome, chamada in (("t1", rpc), ("publico", rpc_publico)):
        feats = chamada("feature").get("features") or {}
        por_nome = {v.get("name"): {"enabled": v.get("enabled"), "supported": v.get("supported"),
                                    "id": k} for k, v in feats.items() if isinstance(v, dict)}
        out[nome] = {"no": estado_no(chamada),
                     "vigiados": {n: por_nome.get(n) for n in networks.WATCHED_AMENDMENTS},
                     "ativos": sorted(n for n, v in por_nome.items() if v["enabled"]),
                     "inativos": sorted(n for n, v in por_nome.items() if not v["enabled"]),
                     "total": len(por_nome)}
    rede = networks.detect(rpc, PROFILE, refresh=True)
    out["detect"] = rede.public()
    out["iguais_t1_publico"] = out["t1"]["ativos"] == out["publico"]["ativos"]
    gravar_json(saida / "N10-feature-testnet.json", out)
    for n in networks.WATCHED_AMENDMENTS:
        print(f"{n:22} t1={out['t1']['vigiados'][n]} publico={out['publico']['vigiados'][n]}")
    print("ativos iguais T1/público:", out["iguais_t1_publico"])


# --- agregar ----------------------------------------------------------------------------------

def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def cmd_agregar(args):
    saida = Path(args.saida)
    linhas = []
    for f in sorted(saida.glob("N10-*-tx.csv")):
        with f.open(encoding="utf-8") as fh:
            for l in csv.DictReader(fh):
                l["arquivo"] = f.name
                linhas.append(l)
    gravar_csv(saida / "N10-testnet.csv", linhas, TX_CAMPOS + ["arquivo"])
    validas = [l for l in linhas if l["excluida"] == "False" and l["resultado"] == "tesSUCCESS"
               and l["experimento"] in ("T-DID1", "T-CRED1", "T-DOM1")
               and l["janela"] != "piloto"]  # piloto = aquecimento, fora das estatísticas
    excluidas = [{k: l[k] for k in ("arquivo", "rotulo", "engine_result", "resultado", "hash",
                                    "t_submit_utc")}
                 for l in linhas if l["excluida"] == "True"]
    grupos = {}
    for l in validas:
        grupos.setdefault((l["experimento"], l["condicao"]), []).append(l)
    por_tx = {}
    for (exp, cond), xs in sorted(grupos.items()):
        chave = f"{exp} {cond}"
        por_tx[chave] = {
            "n": len(xs), "janelas": sorted({x["janela"] for x in xs}),
            "submit_validado_ms": estat([_num(x["submit_validado_ms"]) for x in xs
                                         if _num(x["submit_validado_ms"]) is not None]),
            "ws_t1_validado_ms": estat([_num(x["ws_t1_validado_ms"]) for x in xs
                                        if _num(x["ws_t1_validado_ms"]) is not None]),
            "ledgers_ate_validar": _contagem(x["ledgers_ate_validar"] for x in xs),
            "fee_drops": _contagem(x["fee_drops"] for x in xs),
            "blob_bytes": _contagem(x["blob_bytes"] for x in xs),
            "delta_owner_count": _contagem(x["delta_owner_count"] for x in xs),
            "contraparte_delta_owner_count": _contagem(x["contraparte_delta_owner_count"]
                                                       for x in xs),
            "delta_saldo_drops": _contagem(x["delta_saldo_drops"] for x in xs),
            "por_janela": {j: estat([_num(x["submit_validado_ms"]) for x in xs
                                     if x["janela"] == j]) for j in sorted({x["janela"]
                                                                            for x in xs})},
        }
    medir = [json.loads((saida / f).read_text(encoding="utf-8"))
             for f in sorted(p.name for p in saida.glob("N10-medir-*.json"))
             if "piloto" not in f]
    did2 = [r for m in medir for r in m["resolucao_T-DID2"]]
    fluxo = [r for m in medir for r in m["fluxo_T-VC1"]]
    ordem = [r for m in medir for r in m["ordem_T-DOM2"] if r]
    prop = [r for m in medir for r in m["propagacao_T-PROP"]]
    resol = {}
    for leitor in ("t1", "publico", "publico_quente"):
        xs = [r for r in did2 if r["leitor"] == leitor and r["ok"]]
        if not xs:
            continue
        resol[leitor] = {c: estat([r[c] for r in xs]) for c in
                         ("ledger_entry_ms", "store_get_ms", "conferencias_ms", "total_ms")}
        resol[leitor].update(n_ok=len(xs), n_falha=sum(1 for r in did2 if r["leitor"] == leitor
                                                       and not r["ok"]),
                             tentativas=_contagem(r["tentativas"] for r in xs),
                             documento_igual=_contagem(r["documento_igual"] for r in xs))
    etapas = ("did_emissor_ms", "emissao_offchain_ms", "credential_create_ms",
              "credential_accept_ms", "vp_tomador_ms", "verificacao_loan_broker_ms",
              "fluxo_ate_verificacao_ms", "iteracao_total_ms")
    fluxo_ag = {e: estat([r[e] for r in fluxo if r.get(e) is not None]) for e in etapas}
    fluxo_ag["vp_aceita"] = _contagem(r["vp_aceita"] for r in fluxo)
    ordem_ag = {}
    for k in TAMANHOS:
        xs = [r for r in ordem if r["pares"] == k]
        ordem_ag[str(k)] = {c: _contagem(r[c] for r in xs) for c in (
            "declarada_em_ordem_canonica", "gravada_igual_declarada",
            "gravada_em_ordem_canonica_accountid_tipo", "gravada_em_ordem_do_texto_r_endereco",
            "conjunto_igual")}
    prop_ag = {c: estat([r[c] for r in prop if r.get(c) is not None]) for c in
               ("t1_proposta_ms", "t1_validada_ms", "publico_proposta_ms",
                "publico_validada_ms")}
    prop_ag["n"] = len(prop)
    prop_ag["publico_sem_proposta"] = sum(1 for r in prop if r.get("publico_proposta_ms") is None)
    prop_ag["dif_publico_menos_t1_proposta_ms"] = estat(
        [r["publico_proposta_ms"] - r["t1_proposta_ms"] for r in prop
         if r.get("publico_proposta_ms") is not None and r.get("t1_proposta_ms") is not None])
    prop_ag["dif_publico_menos_t1_validada_ms"] = estat(
        [r["publico_validada_ms"] - r["t1_validada_ms"] for r in prop
         if r.get("publico_validada_ms") is not None and r.get("t1_validada_ms") is not None])
    intervalos = {}
    for nome in ("t1", "publico"):
        xs = []
        for m in medir:
            ls = sorted(m["ledgers"].get(nome) or [])
            xs += [b[3] - a[3] for a, b in zip(ls, ls[1:]) if b[0] == a[0] + 1]
        intervalos[nome] = estat([x * 1000 for x in xs])
    agregado = {
        "t_utc": agora(), "arquivos_tx": sorted({l["arquivo"] for l in linhas}),
        "transacoes_total": len(linhas),
        "transacoes_tesSUCCESS": sum(1 for l in linhas if l["resultado"] == "tesSUCCESS"),
        "excluidas_terQUEUED_tel_tef": excluidas,
        "nao_tesSUCCESS": [{k: l[k] for k in ("arquivo", "rotulo", "engine_result", "resultado",
                                              "hash")}
                           for l in linhas if l["resultado"] != "tesSUCCESS"],
        "por_transacao": por_tx, "resolucao_T-DID2": resol, "fluxo_T-VC1": fluxo_ag,
        "ordem_T-DOM2": ordem_ag, "propagacao_T-PROP": prop_ag,
        "intervalo_entre_ledgers_ms": intervalos,
        "janelas": [{"janela": m["meta"]["janela"], "inicio_utc": m["meta"]["inicio_utc"],
                     "fim_utc": m["meta"].get("fim_utc"), "falhas": m["meta"].get("falhas"),
                     "no_t1": m["meta"]["no_t1"], "no_publico": m["meta"]["no_publico"],
                     "tentativa_11": (m["meta"].get("extra") or {}).get("tentativa_11_pares"),
                     "pares_t1_publico": m["meta"].get("pares_t1_publico"),
                     "restantes": m["meta"].get("restantes"),
                     "pins_iguais": m["meta"].get("pins_iguais_antes_e_depois"),
                     "rotacoes_t1": (m["meta"].get("rotacoes_t1") or {}).get("linhas")}
                    for m in medir],
        "nota": "estatísticas só com tesSUCCESS validado, sem terQUEUED/tel*/tef*; IC 95 % da "
                "mediana por bootstrap (10 000 reamostragens, tests/cenarios/desempenho.py)",
    }
    gravar_json(saida / "N10-testnet.json", agregado)
    for k, v in por_tx.items():
        s = v["submit_validado_ms"]
        print(f"{k:34} n={v['n']:3} med={s['mediana']:.0f} p95={s['p95']:.0f} "
              f"ic={s['ic95_mediana']} fee={v['fee_drops']} blob={v['blob_bytes']} "
              f"dOC={v['delta_owner_count']} led={v['ledgers_ate_validar']}")
    print("resolução:", {k: (v["total_ms"] or {}).get("mediana") for k, v in resol.items()})
    print("prop:", {k: (v or {}).get("mediana") if isinstance(v, dict) else v
                    for k, v in prop_ag.items()})


def _contagem(valores):
    out = {}
    for v in valores:
        out[str(v)] = out.get(str(v), 0) + 1
    return dict(sorted(out.items()))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for nome in ("feature", "medir", "expiracao", "cenarios", "agregar", "limpar"):
        p = sub.add_parser(nome)
        p.add_argument("--saida", required=True)
        p.add_argument("--janela", default=None)
        if nome == "medir":
            p.add_argument("--n", type=int, default=10)
            p.add_argument("--inicio", type=int, default=0)
        if nome == "expiracao":
            p.add_argument("--margem", type=int, default=60)
    args = ap.parse_args(argv)
    if args.cmd in ("medir", "expiracao") and not args.janela:
        ap.error("--janela é obrigatório")
    return {"feature": cmd_feature, "medir": cmd_medir, "expiracao": cmd_expiracao,
            "cenarios": cmd_cenarios, "agregar": cmd_agregar, "limpar": cmd_limpar}[
        args.cmd](args) or 0


if __name__ == "__main__":
    sys.exit(main())
