"""Perfis de rede do Pistis (N09): o mesmo código em L, P, T e D trocando ``PISTIS_NETWORK``.

``PISTIS_NETWORK=local|privada|testnet|devnet`` (padrão ``local``). Ambientes do README da
pasta de tarefas (``tarefas-redes-did-ipfs``):

========  ===============  =======================  ========  ======  ==========  ==========
perfil    RPC (padrão)     fundos                   consenso  codec   prefixo     lending
========  ===============  =======================  ========  ======  ==========  ==========
local     127.0.0.1:5005   gênese                   não       Pistis  .env/53545800  sim
privada   127.0.0.1:5301   gênese (rede isolada)    sim       Pistis  .env/53545800  sim
testnet   127.0.0.1:5105   conta financiadora +     sim       oficial ``feature``     ``feature``
                           faucet (desligado)                         (43505400)  (inativo)
devnet    127.0.0.1:5205   idem                     sim       oficial ``feature``     ``feature``
                                                                      (43505400)  (ativo)
========  ===============  =======================  ========  ======  ==========  ==========

Carga do ambiente (``load_environment``), por precedência decrescente:

1. variáveis já definidas no processo (por exemplo, ``PISTIS_JSON_RPC_URL`` posta à mão);
2. ``.env.<PISTIS_NETWORK>`` (ignorado pelo git; seeds das redes públicas ficam só nele);
3. ``.env``, **sem** as chaves de rede (``NETWORK_KEYS``) quando o perfil não é ``local`` e
   sem as seeds/chaves privadas quando o perfil é público (as seeds do ``.env`` são do nó
   *standalone*: nunca são usadas em testnet/devnet, revisão N05, ponto 16);
4. os padrões do perfil (tabela acima).

Detecção ao conectar (``detect``, com cache por sessão): ``server_info`` (``network_id``,
``build_version``) e ``feature``. Nas redes públicas o ``feature`` decide o prefixo da
assinatura de contraparte (``fixCleanup3_4_0`` ativo → ``43505400``), se há *lending*
(``LendingProtocol``) e se há DID (``DID``). Em L e P os amendments vêm dos *presets* do
``[features]`` e o RPC ``feature`` mostra ``enabled: false`` para eles: valem o ``.env`` e o
perfil, salvo se o ``feature`` mostrar um amendment ativo de fato (votado).

Rede do DID (``did_network``): vem do perfil e é conferida com o ``server_info``; a falta de
``network_id`` só é aceita como ``standalone`` no perfil ``local`` (revisão N04, pontos 2 e 4).
"""

import os
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[4]

PREFIX_LEGACY = "53545800"  # "STX\0": fixCleanup3_4_0 inativo
PREFIX_CLEANUP = "43505400"  # "CPT\0": fixCleanup3_4_0 ativo
VALID_PREFIXES = (PREFIX_LEGACY, PREFIX_CLEANUP)
DEFAULT_FEE_CAP_DROPS = 1000

# Chaves que dependem da rede: do .env (perfil local) não valem para os outros perfis.
NETWORK_KEYS = frozenset({
    "PISTIS_JSON_RPC_URL", "JSON_RPC_URL", "JSON_RPC_PORT", "JSON_RPC_ADMIN_PORT",
    "PISTIS_WS_URL", "PISTIS_COUNTERPARTY_PREFIX", "PISTIS_NETWORK_ID", "PISTIS_DID_NETWORK",
    "PISTIS_LLS_MARGIN", "PISTIS_FEE_CAP_DROPS", "PISTIS_FUND_DROPS", "PISTIS_FAUCET",
    "PISTIS_FAUCET_URL", "PISTIS_FUNDER_SEED", "PISTIS_PUBLIC_SUBMIT", "PISTIS_LENDING",
    "PISTIS_LOANSET_LLS_MARGIN", "PISTIS_WAIT_MAX_S",
})
SECRET_SUFFIXES = ("_SEED", "_PRIVATE_KEY")
SECRET_KEYS = frozenset({"SEED"})
# Identidades do .env (contas do standalone): também fora dos perfis públicos (revisão N09, 10).
IDENTITY_SUFFIXES = ("_ADDRESS", "_PUBLIC_KEY")
IDENTITY_KEYS = frozenset({"ADDRESS"})
# Opt-in de ações públicas: valem só se postos no ambiente do processo (linha de comando),
# nunca vindos de um arquivo .env/.env.<rede> (revisão N09, pontos 3 e 4; N00: autorização
# por vez).
PROCESS_ONLY_KEYS = frozenset({"PISTIS_PUBLIC_SUBMIT", "PISTIS_FAUCET"})
# NetworkID das redes públicas da Ripple (mainnet, testnet, devnet): nunca aceitos fora dos
# perfis públicos (revisão N09, ponto 5).
PUBLIC_NETWORK_IDS = frozenset({0, 1, 2})


class NetworkError(RuntimeError):
    """Perfil desconhecido, nó de outra rede ou configuração incoerente."""


class PublicSubmitBlocked(NetworkError):
    """Submissão numa rede pública sem ``PISTIS_PUBLIC_SUBMIT=1``."""


@dataclass(frozen=True)
class Profile:
    name: str
    sigla: str
    rpc_url: str
    ws_url: str | None
    funding: str  # "genesis" | "faucet"
    faucet_url: str | None
    consensus: bool
    pistis_codec: bool  # campos Pistis (BorrowerDomainID, CredentialIssuer) no codec
    counterparty_prefix: str | None  # None: decidir pelo ``feature``
    network_id: int | None  # NetworkID esperado no server_info (None: sem [network_id])
    did_network: str  # network-id do did:xrpl ("standalone" ou número)
    lending: bool | None  # None: decidir pelo ``feature`` (LendingProtocol)
    did: bool | None  # None: decidir pelo ``feature`` (DID)
    lls_margin: int
    loanset_lls_margin: int  # LoanSet preparado para contra-assinatura (fluxo em duas etapas)
    ledger_s: float  # intervalo típico entre ledgers (dimensiona a espera pela validação)
    fee_policy: str  # "fixed" (base_fee × multiplicador) | "rpc" (open_ledger_fee, com teto)
    fund_drops: int  # por conta nova da bateria
    public: bool  # rede pública: submissão só com PISTIS_PUBLIC_SUBMIT=1
    notes: tuple = field(default=())


PROFILES = {
    "local": Profile(
        name="local", sigla="L", rpc_url="http://127.0.0.1:5005", ws_url=None,
        funding="genesis", faucet_url=None, consensus=False, pistis_codec=True,
        counterparty_prefix=PREFIX_LEGACY, network_id=None, did_network="standalone",
        lending=True, did=True, lls_margin=1000, loanset_lls_margin=1000, ledger_s=1.0,
        fee_policy="fixed",
        fund_drops=5_000 * 1_000_000, public=False,
        notes=("nó standalone do fork (ledger_accept a cada 1 s); sem [port_ws] no pistis.cfg",)),
    "privada": Profile(
        name="privada", sigla="P", rpc_url="http://127.0.0.1:5301", ws_url=None,
        funding="genesis", faucet_url=None, consensus=True, pistis_codec=True,
        counterparty_prefix=PREFIX_LEGACY, network_id=77, did_network="77",
        lending=True, did=True, lls_margin=20, loanset_lls_margin=1000, ledger_s=4.0,
        fee_policy="fixed",
        fund_drops=5_000 * 1_000_000, public=False,
        notes=("5 validadores do fork (N07); v<i>.cfg sem [port_ws]: espera por polling",)),
    "testnet": Profile(
        name="testnet", sigla="T", rpc_url="http://127.0.0.1:5105", ws_url="ws://127.0.0.1:6105",
        funding="faucet", faucet_url="https://faucet.altnet.rippletest.net/accounts",
        consensus=True, pistis_codec=False, counterparty_prefix=None, network_id=1,
        did_network="1", lending=None, did=None, lls_margin=20, loanset_lls_margin=1000,
        ledger_s=4.0, fee_policy="rpc",
        fund_drops=20 * 1_000_000, public=True,
        notes=("nó próprio T1 (N06); LendingProtocol inativo em 28/11/2026",)),
    "devnet": Profile(
        name="devnet", sigla="D", rpc_url="http://127.0.0.1:5205", ws_url="ws://127.0.0.1:6205",
        funding="faucet", faucet_url="https://faucet.devnet.rippletest.net/accounts",
        consensus=True, pistis_codec=False, counterparty_prefix=None, network_id=2,
        did_network="2", lending=None, did=None, lls_margin=20, loanset_lls_margin=1000,
        ledger_s=4.0, fee_policy="rpc",
        fund_drops=20 * 1_000_000, public=True,
        notes=("nó próprio D1 (N06); XLS-65/66 nativos, sem PistisLending",)),
}

_LOCK = threading.RLock()
_STATE = {"loaded": None, "injected": {}, "ignored_from_files": []}
_DETECTED = {}
_NODE_CHECKED = {}


# --- ambiente ---------------------------------------------------------------------------

def _dotenv_values(path):
    if not path.exists():
        return {}
    from dotenv import dotenv_values
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def _is_secret(key):
    return key in SECRET_KEYS or key.endswith(SECRET_SUFFIXES)


def _is_identity(key):
    return key in IDENTITY_KEYS or key.endswith(IDENTITY_SUFFIXES)


def active_name(environ=None):
    """Nome do perfil: ``PISTIS_NETWORK`` do processo, depois do ``.env``; padrão ``local``."""
    environ = os.environ if environ is None else environ
    name = (environ.get("PISTIS_NETWORK") or "").strip().lower()
    if not name:
        name = (_dotenv_values(PROJECT_DIR / ".env").get("PISTIS_NETWORK") or "local").strip().lower()
    if name not in PROFILES:
        raise NetworkError(f"PISTIS_NETWORK={name!r} desconhecido (use {sorted(PROFILES)})")
    return name


def load_environment(name=None, project_dir=None, force=False):
    """Carrega ``.env`` e ``.env.<rede>`` em ``os.environ`` (precedência no docstring do módulo).

    Idempotente; ``force=True`` (ou outro ``name``/pasta) desfaz o que foi injetado antes e
    recarrega. Devolve o ``Profile`` ativo.
    """
    project_dir = Path(project_dir or PROJECT_DIR)
    with _LOCK:
        if name is None:
            name = active_name()
        if name not in PROFILES:
            raise NetworkError(f"PISTIS_NETWORK={name!r} desconhecido (use {sorted(PROFILES)})")
        if _STATE["loaded"] == (name, str(project_dir)) and not force:
            return active_profile(name)
        for key, (previous, value) in _STATE["injected"].items():  # desfaz a carga anterior
            if os.environ.get(key) == value:
                if previous is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = previous
        _STATE["injected"] = {}
        process_keys = set(os.environ)  # o que não foi injetado por esta função
        profile = PROFILES[name]
        base = _dotenv_values(project_dir / ".env")
        if name != "local":
            base = {k: v for k, v in base.items() if k not in NETWORK_KEYS}
        if profile.public:
            base = {k: v for k, v in base.items() if not (_is_secret(k) or _is_identity(k))}
        own = _dotenv_values(project_dir / f".env.{name}")
        merged = {**base, **own}
        _STATE["ignored_from_files"] = sorted(k for k in merged if k in PROCESS_ONLY_KEYS)
        merged = {k: v for k, v in merged.items() if k not in PROCESS_ONLY_KEYS}
        for key, value in merged.items():
            if key in process_keys or key == "PISTIS_NETWORK":
                continue
            _STATE["injected"][key] = (None, value)
            os.environ[key] = value
        if os.environ.get("PISTIS_NETWORK") != name:
            _STATE["injected"]["PISTIS_NETWORK"] = (os.environ.get("PISTIS_NETWORK"), name)
            os.environ["PISTIS_NETWORK"] = name
        _STATE["loaded"] = (name, str(project_dir))
        _DETECTED.clear()
        _NODE_CHECKED.clear()
        return active_profile(name)


def ignored_opt_ins():
    """Chaves de opt-in (``PROCESS_ONLY_KEYS``) achadas em arquivos ``.env`` e ignoradas."""
    return list(_STATE["ignored_from_files"])


def process_flag(key):
    """``True`` só se ``key`` = 1 veio do processo (nunca de um ``.env`` carregado aqui)."""
    if key in _STATE["injected"]:  # defesa: nunca injetado, mas não confiar
        return False
    return os.environ.get(key) == "1"


def active_profile(name=None):
    """Perfil ativo com as sobreposições do ambiente (URL, WS, prefixo, NetworkID, margens)."""
    name = name or active_name()
    base = PROFILES[name]
    env = os.environ
    rpc_url = env.get("PISTIS_JSON_RPC_URL") or (
        env.get("JSON_RPC_URL") if name == "local" else None) or base.rpc_url
    ws_url = env.get("PISTIS_WS_URL", base.ws_url or "") or None
    if ws_url and ws_url.lower() in ("0", "none", "off"):
        ws_url = None
    prefix = env.get("PISTIS_COUNTERPARTY_PREFIX") or base.counterparty_prefix
    if prefix is not None and prefix not in VALID_PREFIXES:
        raise NetworkError(f"PISTIS_COUNTERPARTY_PREFIX={prefix!r} inválido (use {VALID_PREFIXES})")
    network_id = base.network_id
    did_network = base.did_network
    if env.get("PISTIS_NETWORK_ID"):
        network_id = int(env["PISTIS_NETWORK_ID"])
        did_network = str(network_id)
    if env.get("PISTIS_DID_NETWORK"):
        did_network = env["PISTIS_DID_NETWORK"].strip()
    lending = base.lending
    if env.get("PISTIS_LENDING") in ("0", "1"):
        lending = env["PISTIS_LENDING"] == "1"
    return replace(
        base, rpc_url=rpc_url, ws_url=ws_url, counterparty_prefix=prefix,
        network_id=network_id, did_network=did_network, lending=lending,
        lls_margin=int(env.get("PISTIS_LLS_MARGIN") or base.lls_margin),
        loanset_lls_margin=int(env.get("PISTIS_LOANSET_LLS_MARGIN") or base.loanset_lls_margin),
        fund_drops=int(env.get("PISTIS_FUND_DROPS") or base.fund_drops),
        faucet_url=env.get("PISTIS_FAUCET_URL") or base.faucet_url,
    )


def profile_path(path, profile=None):
    """Arquivo de estado/log por rede: ``x.json`` no ``local``; ``x.<rede>.json`` nos outros.

    O estado do fluxo manual (``tests/state.json``, ``pending_loan_set.json``, desafios da VP,
    ``logfile.jsonl``) não é compartilhado entre redes; ``tests/state.json`` (perfil
    ``local``) continua o mesmo (revisão N09, ponto 10).
    """
    profile = profile or active_profile()
    path = Path(path)
    if profile.name == "local":
        return path
    return path.with_name(f"{path.stem}.{profile.name}{path.suffix}")


def fee_cap_drops():
    return int(os.getenv("PISTIS_FEE_CAP_DROPS") or DEFAULT_FEE_CAP_DROPS)


def _is_loopback(url):
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    return host == "localhost" or host == "::1" or host.startswith("127.")


def check_node_for_submit(rpc, profile):
    """Confere o nó de fato contatado antes de submeter (cache por perfil e URL).

    - o ``network_id`` do ``server_info`` tem de bater com o perfil (``check_server_network``);
    - fora dos perfis públicos, um nó com ``network_id`` 0/1/2 (mainnet/testnet/devnet) é
      recusado, e um nó sem ``network_id`` (perfil ``local``) só é aceito em loopback.
    """
    key = (profile.name, profile.rpc_url, profile.network_id)
    with _LOCK:
        if key in _NODE_CHECKED:
            return _NODE_CHECKED[key]
    try:
        result = rpc("server_info")
    except Exception as exc:  # noqa: BLE001 - sem conferência, sem submissão
        raise NetworkError(f"perfil {profile.name}: não foi possível conferir o nó "
                           f"{profile.rpc_url} antes de submeter ({type(exc).__name__})") from exc
    info = (result or {}).get("info") or {}
    if not info:
        raise NetworkError(f"perfil {profile.name}: server_info sem 'info' em {profile.rpc_url}")
    node_id = check_server_network(info, profile)
    if not profile.public:
        if node_id in PUBLIC_NETWORK_IDS:
            raise PublicSubmitBlocked(
                f"perfil {profile.name} apontado para um nó de rede pública (network_id "
                f"{node_id}) em {profile.rpc_url}: submissão bloqueada")
        if node_id is None and not _is_loopback(profile.rpc_url):
            raise PublicSubmitBlocked(
                f"perfil {profile.name}: nó sem network_id fora do loopback ({profile.rpc_url}); "
                "pode ser a mainnet. Submissão bloqueada")
    with _LOCK:
        _NODE_CHECKED[key] = node_id
    return node_id


def ensure_submit_allowed(profile=None, rpc=None):
    """Antes de qualquer ``submit`` (e do faucet).

    Redes públicas: exige ``PISTIS_PUBLIC_SUBMIT=1`` **no ambiente do processo** (um valor em
    ``.env``/``.env.<rede>`` é ignorado). Com ``rpc``, confere também o nó contatado
    (``check_node_for_submit``), para o bloqueio não depender só do nome do perfil.
    """
    profile = profile or active_profile()
    if profile.public and not process_flag("PISTIS_PUBLIC_SUBMIT"):
        raise PublicSubmitBlocked(
            f"submissão bloqueada no perfil {profile.name}: rede pública (dados públicos e "
            "permanentes). Só com autorização (N10/N11), com PISTIS_PUBLIC_SUBMIT=1 na linha "
            "de comando (não vale no .env.<rede>).")
    if rpc is not None:
        check_node_for_submit(rpc, profile)
    return profile


# --- codec -------------------------------------------------------------------------------

def configure_codec(profile=None):
    """Campos Pistis no codec só em L e P; nas redes públicas, o codec oficial do xrpl-py.

    Com ``PISTIS_CODEC_FROM_SERVER=1`` (T/D), aplica o ``server_definitions`` do nó ao codec
    (``src/xrpl/extensions/codec/server_definitions.py``), caso o XLS-66 do 3.5 divirja.
    """
    from src.xrpl.extensions.codec import pistis
    from src.xrpl.extensions.codec import server_definitions as sdefs
    profile = profile or active_profile()
    if profile.pistis_codec:
        sdefs.restore_original()  # volta ao xrpl-py se outro perfil aplicou o do servidor
        pistis.register_pistis_fields(profile)
        return "pistis"
    pistis.unregister_pistis_fields()
    if os.getenv("PISTIS_CODEC_FROM_SERVER") == "1":
        sdefs.apply_from_node(profile.rpc_url)
        return "server_definitions"
    sdefs.restore_original()
    return "xrpl-py"


# --- detecção ----------------------------------------------------------------------------

@dataclass
class NetworkInfo:
    profile: str
    url: str
    build_version: str | None
    network_id: int | None
    server_state: str | None
    amendments: dict  # nome -> True/False (None: feature indisponível)
    counterparty_prefix: str
    prefix_source: str
    lending: bool
    did: bool
    pistis_lending: bool
    did_network: str
    notes: list
    validated_ledger: int | None = None  # ledger validado no momento da detecção

    def public(self):
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


WATCHED_AMENDMENTS = ("fixCleanup3_4_0", "LendingProtocol", "SingleAssetVault", "DID",
                     "Credentials", "PermissionedDomains", "PistisLending")


def _default_rpc(url):
    import requests

    def rpc(method, **params):
        response = requests.post(url, json={"method": method, "params": [params]}, timeout=30)
        response.raise_for_status()
        return response.json()["result"]
    return rpc


def _features(rpc):
    try:
        result = rpc("feature")
    except Exception:  # noqa: BLE001 - nó sem ``feature`` público: decide o perfil
        return None
    features = result.get("features") if isinstance(result, dict) else None
    if not isinstance(features, dict):
        return None
    by_name = {}
    for item in features.values():
        if isinstance(item, dict) and item.get("name"):
            by_name[item["name"]] = bool(item.get("enabled"))
    return by_name


def check_server_network(info, profile=None):
    """Confere o ``network_id`` do ``server_info.info`` com o perfil; devolve o NetworkID."""
    profile = profile or active_profile()
    node_id = info.get("network_id")
    node_id = None if node_id is None else int(node_id)
    if profile.network_id is None:
        if node_id is not None:
            raise NetworkError(f"perfil {profile.name} espera um nó sem [network_id], mas o nó "
                               f"informa network_id {node_id}")
    elif node_id != profile.network_id:
        raise NetworkError(f"perfil {profile.name} espera network_id {profile.network_id}, mas "
                           f"o nó informa {node_id}")
    return node_id


def did_network(info=None, profile=None):
    """network-id do did:xrpl pelo perfil, conferido com o ``server_info`` quando dado."""
    profile = profile or active_profile()
    if info is not None:
        check_server_network(info, profile)
    return profile.did_network


def detect(rpc=None, profile=None, refresh=False):
    """``NetworkInfo`` do nó do perfil (cache por URL e perfil durante a sessão)."""
    profile = profile or active_profile()
    key = (profile.name, profile.rpc_url, profile.counterparty_prefix, profile.network_id)
    with _LOCK:
        if not refresh and key in _DETECTED:
            return _DETECTED[key]
    rpc = rpc or _default_rpc(profile.rpc_url)
    info = rpc("server_info")["info"]
    node_id = check_server_network(info, profile)
    features = _features(rpc)
    amendments = {name: (features.get(name) if features is not None else None)
                  for name in WATCHED_AMENDMENTS}
    notes = []
    cleanup = amendments["fixCleanup3_4_0"]
    if cleanup is True:
        prefix, source = PREFIX_CLEANUP, "feature: fixCleanup3_4_0 ativo"
        if profile.counterparty_prefix and profile.counterparty_prefix != PREFIX_CLEANUP:
            notes.append(f"PISTIS_COUNTERPARTY_PREFIX={profile.counterparty_prefix} ignorado: o "
                         "ledger tem fixCleanup3_4_0 ativo")
    elif profile.pistis_codec or cleanup is None:
        prefix = profile.counterparty_prefix or PREFIX_CLEANUP
        source = ("perfil/.env (feature não reflete os presets do [features])"
                  if profile.pistis_codec else "perfil/.env (feature indisponível)")
        if cleanup is None:
            notes.append("prefixo da contraparte pelo valor configurado (fallback): RPC "
                         "feature indisponível")
    else:
        prefix, source = PREFIX_LEGACY, "feature: fixCleanup3_4_0 inativo"

    def decide(flag, amendment):
        if flag is not None:
            if amendments[amendment] is True and not flag:
                notes.append(f"{amendment} ativo no ledger, mas desligado no perfil")
            return flag
        return bool(amendments[amendment])

    lending = decide(profile.lending, "LendingProtocol")
    did = decide(profile.did, "DID")
    pistis_lending = profile.pistis_codec or bool(amendments["PistisLending"])
    if not profile.pistis_codec and features is not None and "PistisLending" in features:
        notes.append("PistisLending listado no feature de uma rede pública (inesperado)")
    result = NetworkInfo(
        profile=profile.name, url=profile.rpc_url, build_version=info.get("build_version"),
        network_id=node_id, server_state=info.get("server_state"), amendments=amendments,
        counterparty_prefix=prefix, prefix_source=source, lending=lending, did=did,
        pistis_lending=pistis_lending, did_network=profile.did_network, notes=notes,
        validated_ledger=(info.get("validated_ledger") or {}).get("seq"))
    with _LOCK:
        _DETECTED[key] = result
    return result


def configured_prefix(profile=None):
    """Prefixo configurado, sem consultar o nó: ``.env.<rede>`` ou o padrão do perfil."""
    profile = profile or active_profile()
    return profile.counterparty_prefix or (
        PREFIX_LEGACY if profile.pistis_codec else PREFIX_CLEANUP)


def counterparty_prefix(rpc=None, profile=None, query=None):
    """Prefixo da assinatura de contraparte do ``LoanSet`` para o perfil ativo.

    L: ``PISTIS_COUNTERPARTY_PREFIX`` (``.env``) ou ``53545800``; o nó só é consultado se
    ``query=True`` (o ``feature`` não reflete os *presets*; no standalone não há votação).
    P: como L, mas consulta o ``feature``, porque há votação real de amendments sob consenso
    e um ``fixCleanup3_4_0`` ativado passa a valer (revisão N09, ponto 6).
    T/D: ``feature`` (``fixCleanup3_4_0``) pelo ``detect``; com o nó fora do ar, o valor
    configurado (``43505400``). Nó de outra rede (``NetworkError``) não é escondido.
    """
    profile = profile or active_profile()
    if query is None:
        query = (not profile.pistis_codec) or profile.consensus
    if not query:
        return configured_prefix(profile)
    try:
        return detect(rpc, profile).counterparty_prefix
    except NetworkError:
        raise
    except Exception:  # noqa: BLE001 - nó fora do ar: o valor configurado
        return configured_prefix(profile)


def clear_cache():
    with _LOCK:
        _DETECTED.clear()


# --- parâmetros de transação por perfil ---------------------------------------------------

LOANSET_FEE_MULTIPLIER = 5  # como antes da N09 (helpers e aplicação)


def prefix_mismatch(info, profile=None):
    """Mensagem se o prefixo detectado (``info``) difere do configurado; ``None`` se iguais.

    A bateria e o *smoke* abortam nesse caso, para não assinar com um prefixo e registrar
    outro (revisão N09, ponto 6).
    """
    profile = profile or active_profile()
    configured = configured_prefix(profile)
    if info.counterparty_prefix != configured:
        return (f"prefixo da contraparte detectado {info.counterparty_prefix} "
                f"({info.prefix_source}) difere do configurado {configured} no perfil "
                f"{profile.name}; ajuste PISTIS_COUNTERPARTY_PREFIX no .env.{profile.name}")
    return None


def fee_multiplier(transaction_type):
    return LOANSET_FEE_MULTIPLIER if transaction_type == "LoanSet" else 1


def transaction_fee(rpc, transaction_type, profile=None):
    """Taxa em drops (texto). ``fixed`` (L/P): ``base_fee`` × multiplicador, como antes.

    ``rpc`` (T/D): ``max(open_ledger_fee, base_fee)`` × multiplicador, limitado a
    ``PISTIS_FEE_CAP_DROPS`` (padrão 1000). Acima do teto a taxa fica no teto e a transação
    pode voltar ``terQUEUED`` (registrado pelo chamador, não escondido).
    """
    profile = profile or active_profile()
    drops = rpc("fee")["drops"]
    multiplier = fee_multiplier(transaction_type)
    if profile.fee_policy == "fixed":
        return str(int(drops["base_fee"]) * multiplier)
    minimum = int(drops["base_fee"]) * multiplier
    needed = max(int(drops.get("open_ledger_fee") or 0), int(drops["base_fee"])) * multiplier
    # o teto nunca fica abaixo do mínimo (senão telINSUF_FEE_P, e não terQUEUED; N09, 13)
    return str(max(minimum, min(needed, fee_cap_drops())))


def last_ledger_sequence(rpc, profile=None, margin=None, transaction_type=None):
    """``ledger_current_index`` + margem do perfil (L: 1000, como antes; P/T/D: 20).

    ``LoanSet`` preparado pelo Loan Broker para o Tomador contra-assinar depois (fluxo em
    duas etapas do readme e da interface) usa ``loanset_lls_margin`` (padrão 1000 ledgers,
    ~1 h com ledgers de 3–4 s; ``PISTIS_LOANSET_LLS_MARGIN``), para a pausa humana entre as
    assinaturas não expirar a proposta (revisão N09, ponto 7).
    """
    profile = profile or active_profile()
    if margin is None:
        margin = (profile.loanset_lls_margin if transaction_type == "LoanSet"
                  else profile.lls_margin)
    return int(rpc("ledger_current")["ledger_current_index"]) + int(margin)


WAIT_MAX_S = 900  # teto da espera derivada do LLS (PISTIS_WAIT_MAX_S)


def wait_timeout(rpc, last_ledger_sequence, profile=None, base=60):
    """Espera pela validação compatível com a janela do ``LastLedgerSequence``.

    Sem consenso (L) devolve ``base`` (como antes). Com consenso (P/T/D), espera até o ledger
    validado passar o LLS: ``(LLS − validado + 2) × ledger_s + 10`` s, no mínimo ``base`` e no
    máximo ``PISTIS_WAIT_MAX_S`` (900 s). Assim o desfecho sai ``validated``/``expired``, e
    não ``timeout`` ambíguo (revisão N09, ponto 8).
    """
    profile = profile or active_profile()
    if not profile.consensus or not last_ledger_sequence:
        return base
    try:
        validated = int(rpc("ledger", ledger_index="validated")["ledger"]["ledger_index"])
    except Exception:  # noqa: BLE001 - sem leitura: a margem inteira do perfil
        validated = int(last_ledger_sequence) - profile.lls_margin
    remaining = max(0, int(last_ledger_sequence) - validated) + 2
    cap = int(os.getenv("PISTIS_WAIT_MAX_S") or WAIT_MAX_S)
    return min(cap, max(base, remaining * profile.ledger_s + 10))


def waiter(rpc, profile=None, poll_s=1.0):
    """``Waiter`` do perfil: WebSocket se houver ``ws_url`` (``PISTIS_WS_URL``), senão polling."""
    from src.pistis.infrastructure.wait import Waiter, mode_from_env
    profile = profile or active_profile()
    return Waiter(rpc, profile.ws_url, poll_s=poll_s, mode=mode_from_env())
