"""Financia as contas dos cinco papéis a partir da conta gênese, rodando FORA dos serviços.

A conta gênese não vai para nenhum container: este script lê GENESIS_SEED e os endereços do .env
local e envia as transações por um nó da rede PoC acessível deste computador (por padrão o túnel
http://127.0.0.1:5005). Não imprime seeds.

Uso (da raiz do projeto): PYTHONPATH=. python deploy/services/fund-accounts.py [--amount 1000] [--url URL]
"""

import argparse
import sys
from pathlib import Path

from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.pistis.application.common import drops  # noqa: E402
from src.pistis.infrastructure.ledger import Ledger  # noqa: E402
from xrpl.wallet import Wallet  # noqa: E402

PROJECT_DIR = Path(__file__).resolve().parents[2]
ROLES = ("LOAN_BROKER", "DEPOSITANTE", "TOMADOR", "EMISSOR_DE_CREDENCIAIS", "VERIFICADOR")


def main():
    parser = argparse.ArgumentParser(description="Financia as contas dos papéis pela conta gênese.")
    parser.add_argument("--amount", default="1000", help="XRP por conta (padrão 1000)")
    parser.add_argument("--url", default="http://127.0.0.1:5005", help="JSON-RPC de um nó da rede PoC")
    parser.add_argument("--env", default=str(PROJECT_DIR / ".env"))
    args = parser.parse_args()
    values = dotenv_values(args.env)
    if not values.get("GENESIS_SEED"):
        raise SystemExit("GENESIS_SEED ausente no .env.")
    genesis = Wallet.from_seed(values["GENESIS_SEED"])
    ledger = Ledger(args.url)
    for prefix in ROLES:
        address = values.get(prefix + "_ADDRESS")
        if not address:
            raise SystemExit(f"{prefix}_ADDRESS ausente no .env.")
        result = ledger.send({"TransactionType": "Payment", "Destination": address,
                              "Amount": drops(args.amount)}, genesis)
        balance = ledger.rpc("account_info", account=address, ledger_index="validated")["account_data"]["Balance"]
        print(f"{prefix:12} {address} +{args.amount} XRP {result['meta']['TransactionResult']} "
              f"{result['hash']} saldo={int(balance) / 1_000_000:g} XRP")


if __name__ == "__main__":
    main()
