"""Faucet das redes de teste da Ripple (N09): implementado, mas DESLIGADO por padrão.

- Só existe nos perfis públicos (``testnet``/``devnet``): em L e P as contas vêm da gênese.
- Liga só com ``PISTIS_FAUCET=1`` **e** ``PISTIS_PUBLIC_SUBMIT=1`` postos no ambiente do
  processo (linha de comando); nos arquivos ``.env``/``.env.<rede>`` os dois são ignorados
  (revisão N09, pontos 3 e 4). O faucet cria contas e transações públicas e permanentes;
  exige a autorização da N08. Desligado, ``fund`` levanta ``FaucetDisabled`` **sem** fazer
  nenhuma requisição.
- ``PISTIS_FAUCET_URL`` troca o endereço (os testes usam um servidor falso local).

O endereço padrão vem do perfil (``https://faucet.altnet.rippletest.net/accounts`` e
``https://faucet.devnet.rippletest.net/accounts``); o corpo é ``{"destination": <conta>}``
(a conta é gerada localmente; a seed nunca sai da máquina).
"""

from src.pistis.infrastructure.config import networks


class FaucetDisabled(RuntimeError):
    """Faucet desligado (``PISTIS_FAUCET`` ≠ 1) ou perfil sem faucet."""


class FaucetError(RuntimeError):
    """Resposta de erro do faucet; ``status_code`` e ``retry_after`` (s) quando informados.

    Quem chama decide se espera e repete (por exemplo, HTTP 429/503 com ``Retry-After``),
    sem contornar o limite do faucet (N08)."""

    def __init__(self, message, status_code=None, retry_after=None, limits=None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.limits = limits or {}  # cabeçalhos RateLimit-*/Retry-After da resposta


def enabled(profile=None):
    profile = profile or networks.active_profile()
    return (profile.funding == "faucet" and networks.process_flag("PISTIS_FAUCET")
            and networks.process_flag("PISTIS_PUBLIC_SUBMIT"))


def fund(address, profile=None, session=None, timeout=60):
    """Pede ao faucet do perfil para financiar ``address``; devolve a resposta JSON."""
    profile = profile or networks.active_profile()
    if profile.funding != "faucet" or not profile.faucet_url:
        raise FaucetDisabled(f"perfil {profile.name} não usa faucet (contas pela gênese)")
    if not networks.process_flag("PISTIS_FAUCET"):
        raise FaucetDisabled(
            f"faucet do perfil {profile.name} desligado (PISTIS_FAUCET=1 e "
            "PISTIS_PUBLIC_SUBMIT=1 na linha de comando ligam; cria contas públicas e "
            "permanentes, N08)")
    try:
        networks.ensure_submit_allowed(profile)  # o faucet também é ação pública
    except networks.PublicSubmitBlocked as exc:
        raise FaucetDisabled(f"faucet do perfil {profile.name}: {exc}") from exc
    if session is None:
        import requests as session
    response = session.post(profile.faucet_url, json={"destination": address}, timeout=timeout)
    if response.status_code >= 400:
        retry_after = None
        try:
            retry_after = float((getattr(response, "headers", None) or {}).get("Retry-After"))
        except (TypeError, ValueError):
            retry_after = None
        headers = getattr(response, "headers", None) or {}
        limits = {k: v for k, v in headers.items()
                  if k.lower().startswith(("ratelimit", "x-ratelimit", "retry-after"))}
        detail = (getattr(response, "text", "") or "")[:200].replace(chr(10), " ")
        raise FaucetError(f"faucet {profile.faucet_url}: HTTP {response.status_code}"
                          + (f" {detail}" if detail else ""),
                          status_code=response.status_code, retry_after=retry_after,
                          limits=limits)
    return response.json()


def ensure_balance(address, balance_drops, minimum_drops, profile=None, session=None):
    """Refinancia pelo faucet quando o saldo está abaixo de ``minimum_drops`` (se ligado)."""
    if balance_drops >= minimum_drops:
        return None
    return fund(address, profile, session)
