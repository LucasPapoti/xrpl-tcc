"""Redes de avaliação: rede PoC (com PistisLending), linha de base privada e Devnet."""

PISTIS = {
    "name": "pistis",
    "url": "http://127.0.0.1:5005",
    # Um validador por máquina (deploy/network/hosts-pistis.txt), RPC por túnel SSH:
    # val-1 e obs na vps (5005, 5035); val-2..val-5 nas VMs (5015, 5025, 5045, 5055).
    "nodes": {"val-1": "http://127.0.0.1:5005", "val-2": "http://127.0.0.1:5015",
              "val-3": "http://127.0.0.1:5025", "val-4": "http://127.0.0.1:5045",
              "val-5": "http://127.0.0.1:5055", "obs": "http://127.0.0.1:5035"},
    "observer": "http://127.0.0.1:5035",
    "prefix": "53545800",
    "pistis": True,
    "closed_ended": False,
    "funding": "genesis",
    "xrp": {"fund": 10_000, "deposit": 1_000, "cover": 100, "debt_max": 10_000, "principal": 100},
    "payment_interval": 86400,
    "grace_period": 3600,
}

BASELINE = {
    **PISTIS,
    "name": "baseline",
    "url": "http://127.0.0.1:6005",
    "nodes": {"val-1": "http://127.0.0.1:6005"},
    "observer": None,
    "pistis": False,
}

DEVNET = {
    "name": "devnet",
    "url": "https://s.devnet.rippletest.net:51234",
    "nodes": {},
    "observer": None,
    "faucet": "https://faucet.devnet.rippletest.net/accounts",
    "prefix": "43505400",
    "pistis": False,
    "closed_ended": True,
    "funding": "faucet",
    "xrp": {"deposit": 30, "cover": 5, "debt_max": 50, "principal": 2},
    "payment_interval": 60,
    "grace_period": 60,
    # Margem entre a criação do Vault e o fim da subscrição (segundos), e duração
    # da fase de investimento (mínimo do protocolo: 180 s).
    "subscription_margin": 240,
    "investment_period": 3600,
}

NETWORKS = {n["name"]: n for n in (PISTIS, BASELINE, DEVNET)}
