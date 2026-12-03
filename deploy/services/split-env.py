"""Gera deploy/services/env/<papel>.env a partir do .env do projeto, um arquivo por serviço.

Cada arquivo leva só a seed (e a chave X25519, nos titulares) do próprio papel, os endereços
públicos dos cinco papéis e o token compartilhado da API entre serviços. Com --api-tokens, também
o token próprio da API do navegador (PISTIS_API_TOKEN, um por papel); sem ele, a API fica aberta.
GENESIS_SEED e as chaves dos outros papéis nunca entram. Tokens existentes são mantidos; --new-token
gera um novo token entre serviços. Os arquivos são gravados com permissão 600 e nenhum
valor é impresso: a saída lista apenas os nomes das variáveis de cada arquivo.

Uso (da raiz do projeto): python deploy/services/split-env.py [--env .env] [--new-token] [--api-tokens]
"""

import argparse
import os
import secrets
from pathlib import Path

from dotenv import dotenv_values
from xrpl.wallet import Wallet

SERVICE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SERVICE_DIR.parents[1]
OUTPUT_DIR = SERVICE_DIR / "env"
ROLES = {  # papel: (prefixo no .env, variável da chave X25519 ou None)
    "loan_broker": ("LOAN_BROKER", None),
    "depositante": ("DEPOSITANTE", "DEPOSITANTE_ENCRYPTION_KEY"),
    "tomador": ("TOMADOR", "TOMADOR_ENCRYPTION_KEY"),
    "emissor_de_credenciais": ("EMISSOR_DE_CREDENCIAIS", None),
    "verificador": ("VERIFICADOR", None),
}
TOKEN = "PISTIS_PEER_TOKEN"
API_TOKEN = "PISTIS_API_TOKEN"


def existing_token():
    for role in ROLES:
        path = OUTPUT_DIR / f"{role}.env"
        if path.exists():
            token = dotenv_values(path).get(TOKEN)
            if token:
                return token
    return None


def existing_api_token(role):
    path = OUTPUT_DIR / f"{role}.env"
    return dotenv_values(path).get(API_TOKEN) if path.exists() else None


def require(values, name):
    value = values.get(name)
    if not value:
        raise SystemExit(f"{name} ausente no .env.")
    return value


def write_private(path, lines):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("".join(f"{name}={value}\n" for name, value in lines))
    os.chmod(path, 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", default=str(PROJECT_DIR / ".env"))
    parser.add_argument("--new-token", action="store_true", help="gera um novo PISTIS_PEER_TOKEN")
    parser.add_argument("--api-tokens", action="store_true", help="exige token na API do navegador (um por papel)")
    args = parser.parse_args()
    values = dotenv_values(args.env)
    addresses = []
    for prefix, _ in ROLES.values():
        seed, address = require(values, prefix + "_SEED"), require(values, prefix + "_ADDRESS")
        if Wallet.from_seed(seed).address != address:
            raise SystemExit(f"{prefix}_SEED não corresponde a {prefix}_ADDRESS.")
        addresses.append((prefix + "_ADDRESS", address))
    token = (None if args.new_token else existing_token()) or secrets.token_urlsafe(32)
    for role, (prefix, encryption) in ROLES.items():
        lines = [(TOKEN, token), *addresses, (prefix + "_SEED", values[prefix + "_SEED"])]
        if args.api_tokens:
            lines.insert(1, (API_TOKEN, existing_api_token(role) or secrets.token_urlsafe(32)))
        if values.get(prefix + "_PUBLIC_KEY"):
            lines.append((prefix + "_PUBLIC_KEY", values[prefix + "_PUBLIC_KEY"]))
        if encryption:
            lines.append((encryption, require(values, encryption)))
        path = OUTPUT_DIR / f"{role}.env"
        write_private(path, lines)
        print(f"{path.relative_to(PROJECT_DIR)} (600): " + ", ".join(name for name, _ in lines))


if __name__ == "__main__":
    main()
