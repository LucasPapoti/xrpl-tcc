"""Estado isolado por cenário: contas novas, domínios, Vault, LoanBroker, cobertura e depósito.

Os parâmetros das transações repetem os das rotinas manuais de ``tests/loan_broker``,
``tests/depositante`` e ``tests/tomador`` (importados como constantes), para que a
bateria exercite as mesmas operações do fluxo de referência.

Financiamento por perfil (N09): em L e P, as contas novas recebem ``FUND_DROPS`` da gênese
(``GENESIS_SEED``; na rede privada só vale porque ela é isolada). Em T e D não há gênese: a
**conta financiadora** do ``.env.<rede>`` (``PISTIS_FUNDER_SEED``, uma por rede, criada pelo
faucet na N08) paga ``fund_drops`` do perfil (``PISTIS_FUND_DROPS``) a cada conta nova e é
refinanciada pelo faucet quando o saldo cai abaixo do necessário, **só** com
``PISTIS_FAUCET=1`` (desligado por padrão; sem ele, ``FaucetDisabled``). Escolha: manter o
isolamento por cenário (contas novas) com uma financiadora reutilizada, em vez de reutilizar
as contas dos cenários; as contas novas não são apagadas (``AccountDelete`` exige 256
ledgers). Os valores de depósito/cobertura/principal da bateria (1 000 XRP) excedem o que o
faucet entrega por pedido: a N10/N11 precisa reduzi-los ou somar pedidos.
"""

import os
from dataclasses import dataclass, field

from xrpl.constants import CryptoAlgorithm
from xrpl.wallet import Wallet

from src.pistis.infrastructure import faucet
from src.pistis.infrastructure.config import networks
from tests.cenarios import ledger as L
from tests.loan_broker import (
    create_private_vault, deposit_cover, prepare_loan, set_loan_broker,
)
from tests.depositante import deposit as depositor_deposit
from tests.tomador import pay_loan
from tests.utils.common import text_hex

CRED_DEPOSITANTE = "PISTIS:DEPOSITOR:v1"
CRED_A = "PISTIS:CREDIT-ELIG:A:v1"
CRED_B = "PISTIS:CREDIT-ELIG:B:v1"
CRED_C = "PISTIS:CREDIT-ELIG:C:v1"
FUND_DROPS = str(5_000 * 1_000_000)
LSF_ACCEPTED = 0x00010000
TF_VAULT_PRIVATE = 0x00010000


def decode_hex(value):
    try:
        return bytes.fromhex(value).decode("utf-8")
    except (ValueError, TypeError):
        return None


@dataclass
class Conta:
    papel: str
    wallet: Wallet

    @property
    def address(self):
        return self.wallet.address

    @property
    def seed(self):  # só em memória; nunca serializado
        return self.wallet.seed

    def public(self):
        return {"papel": self.papel, "address": self.address}


def nova_conta(papel):
    return Conta(papel, Wallet.create(CryptoAlgorithm.ED25519))


def genesis():
    return Conta("genesis", Wallet.from_seed(os.environ["GENESIS_SEED"]))


def financiadora(profile=None):
    """Conta que financia as contas novas: gênese (L/P) ou ``PISTIS_FUNDER_SEED`` (T/D)."""
    profile = profile or networks.active_profile()
    if profile.funding == "genesis":
        return genesis()
    seed = os.getenv("PISTIS_FUNDER_SEED")
    if not seed:
        raise L.SetupError(f"perfil {profile.name}: defina PISTIS_FUNDER_SEED no "
                           f".env.{profile.name} (conta do faucet, N08)")
    return Conta("financiadora", Wallet.from_seed(seed))


def valor_financiamento(profile=None):
    profile = profile or networks.active_profile()
    return FUND_DROPS if profile.funding == "genesis" else str(profile.fund_drops)


def garantir_saldo(conta, necessario, profile=None, session=None):
    """T/D: refinancia a financiadora pelo faucet se o saldo não cobrir ``necessario``."""
    profile = profile or networks.active_profile()
    if profile.funding == "genesis":
        return None
    saldo = L.balance(conta.address)
    return faucet.ensure_balance(conta.address, saldo, necessario, profile, session)


def financiar(contas, log):
    profile = networks.active_profile()
    g = financiadora(profile)
    valor = valor_financiamento(profile)
    garantir_saldo(g, int(valor) * len(contas) + 10_000_000, profile)
    recs = L.batch([({"TransactionType": "Payment", "Destination": c.address,
                      "Amount": valor}, g.wallet, f"financiar {c.papel}")
                    for c in contas])
    log.extend(recs)
    return recs


def pares_json(pares):
    return [{"Credential": {"Issuer": emissor.address, "CredentialType": text_hex(tipo)}}
            for emissor, tipo in pares]


def pares_legiveis(accepted):
    return [{"Issuer": item["Credential"]["Issuer"],
             "CredentialType": decode_hex(item["Credential"]["CredentialType"])}
            for item in accepted]


@dataclass
class Ambiente:
    nome: str
    broker: Conta
    emissores: list
    depositante: Conta
    extras: dict = field(default_factory=dict)
    depositor_domain_id: str = None
    borrower_domain_id: str = None
    vault_vincula_tomador: bool = True
    vault_id: str = None
    share_mpt_id: str = None
    loan_broker_id: str = None
    loan_broker_account: str = None
    pares_tomador: list = None
    setup: list = field(default_factory=list)

    @property
    def emissor(self):
        return self.emissores[0]

    def resumo(self):
        return {
            "nome": self.nome,
            "contas": [self.broker.public(), self.depositante.public()]
            + [e.public() for e in self.emissores]
            + [c.public() for c in self.extras.values()],
            "depositor_domain_id": self.depositor_domain_id,
            "borrower_domain_id": self.borrower_domain_id,
            "vault_tem_BorrowerDomainID": self.vault_vincula_tomador,
            "vault_id": self.vault_id,
            "share_mpt_id": self.share_mpt_id,
            "loan_broker_id": self.loan_broker_id,
            "pares_tomador": [{"Issuer": e.address, "CredentialType": t}
                              for e, t in (self.pares_tomador or [])],
            "transacoes_setup": [{k: r.get(k) for k in
                                  ("label", "tx_type", "result", "hash", "ledger_index")}
                                 for r in self.setup],
        }


def montar(nome, *, emissores=None, n_emissores=1, pares_tomador=None,
           vincular_tomador=True, extras=(), broker=None, depositar=True):
    """Monta domínios, Vault privado, LoanBroker, cobertura e depósito credenciado.

    pares_tomador: função (lista de emissores) -> [(Conta emissor, tipo)].
    vincular_tomador=False: o domínio de Tomadores é criado, mas o Vault não o
    referencia (linha de base: comportamento do XLS-66 original).
    """
    novos_emissores = [] if emissores else [nova_conta(f"emissor{i + 1}")
                                            for i in range(n_emissores)]
    emissores = list(emissores or novos_emissores)
    broker_novo = broker is None
    broker = broker or nova_conta("loan_broker")
    depositante = nova_conta("depositante")
    extras_contas = {papel: nova_conta(papel) for papel in extras}
    env = Ambiente(nome, broker, emissores, depositante, extras_contas,
                   vault_vincula_tomador=vincular_tomador)
    a_financiar = ([broker] if broker_novo else []) + novos_emissores + [depositante] \
        + list(extras_contas.values())
    financiar(a_financiar, env.setup)

    pares = (pares_tomador or (lambda es: [(es[0], CRED_A), (es[0], CRED_B)]))(emissores)
    env.pares_tomador = pares
    r = L.batch([
        ({"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": pares_json([(emissores[0], CRED_DEPOSITANTE)])},
         broker.wallet, "PermissionedDomainSet (Depositantes)"),
        ({"TransactionType": "PermissionedDomainSet",
          "AcceptedCredentials": pares_json(pares)},
         broker.wallet, "PermissionedDomainSet (Tomadores)"),
        ({"TransactionType": "CredentialCreate", "Subject": depositante.address,
          "CredentialType": text_hex(CRED_DEPOSITANTE)},
         emissores[0].wallet, "CredentialCreate (Depositante)"),
    ])
    env.setup.extend(r)
    env.depositor_domain_id = L.created(r[0], "PermissionedDomain")
    env.borrower_domain_id = L.created(r[1], "PermissionedDomain")

    vault_tx = vault_create_tx(env.depositor_domain_id,
                               env.borrower_domain_id if vincular_tomador else None)
    r = L.batch([
        (vault_tx, broker.wallet, "VaultCreate"),
        ({"TransactionType": "CredentialAccept", "Issuer": emissores[0].address,
          "CredentialType": text_hex(CRED_DEPOSITANTE)},
         depositante.wallet, "CredentialAccept (Depositante)"),
    ])
    env.setup.extend(r)
    env.vault_id = L.created(r[0], "Vault")
    env.share_mpt_id = L.entry(env.vault_id)["ShareMPTID"]

    items = [({"TransactionType": "LoanBrokerSet", "VaultID": env.vault_id,
               "DebtMaximum": set_loan_broker.DEBT_MAXIMUM_DROPS,
               "CoverRateMinimum": set_loan_broker.COVER_RATE_MINIMUM,
               "CoverRateLiquidation": 25000, "ManagementFeeRate": 0},
              broker.wallet, "LoanBrokerSet")]
    if depositar:
        items.append(({"TransactionType": "VaultDeposit", "VaultID": env.vault_id,
                       "Amount": depositor_deposit.AMOUNT_DROPS},
                      depositante.wallet, "VaultDeposit (Depositante)"))
    r = L.batch(items)
    env.setup.extend(r)
    env.loan_broker_id = L.created(r[0], "LoanBroker")
    env.loan_broker_account = L.entry(env.loan_broker_id)["Account"]

    r = L.batch([({"TransactionType": "LoanBrokerCoverDeposit",
                   "LoanBrokerID": env.loan_broker_id,
                   "Amount": deposit_cover.AMOUNT_DROPS},
                  broker.wallet, "LoanBrokerCoverDeposit")])
    env.setup.extend(r)
    return env


def vault_create_tx(domain_id, borrower_domain_id):
    tx = {"TransactionType": "VaultCreate", "Asset": {"currency": "XRP"},
          "Flags": TF_VAULT_PRIVATE, "DomainID": domain_id,
          "AssetsMaximum": create_private_vault.ASSETS_MAXIMUM_DROPS,
          "WithdrawalPolicy": 1}
    if borrower_domain_id:
        tx["BorrowerDomainID"] = borrower_domain_id
    return tx


def send_deposit(env, conta, amount, label, vault_id=None):
    return L.send({"TransactionType": "VaultDeposit", "VaultID": vault_id or env.vault_id,
                   "Amount": amount}, conta.wallet, label)


# --- credenciais -------------------------------------------------------------

def emitir(emissor, sujeito, tipo, label=None, expiration=None, uri_hex=None):
    tx = {"TransactionType": "CredentialCreate", "Subject": sujeito.address,
          "CredentialType": text_hex(tipo)}
    if expiration is not None:
        tx["Expiration"] = expiration
    if uri_hex is not None:
        tx["URI"] = uri_hex
    return L.send(tx, emissor.wallet, label or f"CredentialCreate {tipo}")


def aceitar(sujeito, emissor, tipo, label=None):
    return L.send({"TransactionType": "CredentialAccept", "Issuer": emissor.address,
                   "CredentialType": text_hex(tipo)},
                  sujeito.wallet, label or f"CredentialAccept {tipo}")


def revogar(emissor, sujeito, tipo, label=None, conta=None):
    tx = {"TransactionType": "CredentialDelete", "Subject": sujeito.address,
          "Issuer": emissor.address, "CredentialType": text_hex(tipo)}
    return L.send(tx, (conta or emissor).wallet, label or f"CredentialDelete {tipo}")


def credenciar(emissor, sujeito, tipo, log, **kwargs):
    r1 = emitir(emissor, sujeito, tipo, **kwargs)
    r2 = aceitar(sujeito, emissor, tipo)
    log.extend([r1, r2])
    for r in (r1, r2):
        if r["result"] != "tesSUCCESS":
            raise L.SetupError(f"{r['label']}: {r['result'] or r['engine_result']}")
    return r1, r2


def credenciais_de(sujeito, ledger_index="validated"):
    return [{"Issuer": o["Issuer"], "CredentialType": decode_hex(o["CredentialType"]),
             "aceita": bool(o.get("Flags", 0) & LSF_ACCEPTED),
             "Expiration": o.get("Expiration"), "index": o["index"]}
            for o in L.account_objects(sujeito.address, ledger_index, "credential")
            if o["Subject"] == sujeito.address]


# --- empréstimo ---------------------------------------------------------------

VAULT_ID_CORRETO = object()


def loanset_tx(env, tomador, vault_id=VAULT_ID_CORRETO):
    tx = {
        "TransactionType": "LoanSet",
        "LoanBrokerID": env.loan_broker_id,
        "Counterparty": tomador.address,
        "PrincipalRequested": prepare_loan.PRINCIPAL_DROPS,
        "PaymentTotal": prepare_loan.PAYMENT_TOTAL,
        "PaymentInterval": prepare_loan.PAYMENT_INTERVAL,
        "GracePeriod": 3600,
        "InterestRate": 0,
        "LoanOriginationFee": "0",
        "LoanServiceFee": "0",
        "ClosePaymentFee": "0",
    }
    if vault_id is VAULT_ID_CORRETO:
        tx["VaultID"] = env.vault_id
    elif vault_id is not None:
        tx["VaultID"] = vault_id
    return tx


def assinar_loanset(env, tomador, vault_id=VAULT_ID_CORRETO):
    """Loan Broker assina (Account) e o Tomador contra-assina; devolve o blob pronto."""
    signed = L.sign(loanset_tx(env, tomador, vault_id), env.broker.wallet)
    return L.countersign(signed, tomador.wallet)


def originar(env, tomador, label, vault_id=VAULT_ID_CORRETO):
    return L.submit_wait(assinar_loanset(env, tomador, vault_id), label)


def pagar(tomador, loan_id, label="LoanPay"):
    return L.send({"TransactionType": "LoanPay", "LoanID": loan_id,
                   "Amount": pay_loan.AMOUNT_DROPS, "Flags": pay_loan.FLAGS},
                  tomador.wallet, label)


def excluir(tomador, loan_id, label="LoanDelete"):
    return L.send({"TransactionType": "LoanDelete", "LoanID": loan_id},
                  tomador.wallet, label)


def loan_publico(loan_id, ledger_index="validated"):
    node = L.entry(loan_id, ledger_index)
    if node is None:
        return None
    out = {k: node.get(k) for k in ("Borrower", "LoanBrokerID", "LoanSequence",
                                    "PrincipalOutstanding", "CredentialIssuer",
                                    "CredentialType", "Flags", "PreviousTxnID")}
    out["CredentialType_texto"] = decode_hex(node.get("CredentialType"))
    out["index"] = loan_id
    return out


def foto(env, tomador):
    """Estado relevante para a evidência de rejeição (ledger validado)."""
    lb = L.entry(env.loan_broker_id) or {}
    vault = L.entry(env.vault_id) or {}
    loans_tomador = [o["index"] for o in L.account_objects(tomador.address)
                     if o.get("LedgerEntryType") == "Loan"]
    return {
        "ledger_index": L.validated_ledger()["ledger_index"],
        "saldo_tomador": L.balance(tomador.address),
        "saldo_loan_broker": L.balance(env.broker.address),
        "loanbroker_owner_count": int(lb.get("OwnerCount", 0)),
        "loanbroker_loan_sequence": lb.get("LoanSequence"),
        "loanbroker_debt_total": lb.get("DebtTotal", "0"),
        "vault_assets_available": vault.get("AssetsAvailable"),
        "loans_do_tomador": loans_tomador,
    }


def efeitos(antes, depois, rec):
    """Compara as fotos e resume a ausência (ou presença) de efeitos."""
    loan_criado = L.created(rec, "Loan") if rec.get("included") else None
    return {
        "antes": antes, "depois": depois,
        "loan_criado_no_meta": loan_criado,
        "delta_saldo_tomador": depois["saldo_tomador"] - antes["saldo_tomador"],
        "delta_saldo_loan_broker": depois["saldo_loan_broker"] - antes["saldo_loan_broker"],
        "taxa_paga_pelo_loan_broker": rec["fee_drops"] if rec.get("included") else 0,
        "delta_owner_count_loanbroker": depois["loanbroker_owner_count"]
        - antes["loanbroker_owner_count"],
        "loans_novos_do_tomador": sorted(set(depois["loans_do_tomador"])
                                         - set(antes["loans_do_tomador"])),
        "vault_assets_available_inalterado":
            antes["vault_assets_available"] == depois["vault_assets_available"],
    }


def sem_efeitos(ef):
    return (ef["loan_criado_no_meta"] is None and ef["delta_saldo_tomador"] == 0
            and ef["delta_owner_count_loanbroker"] == 0 and not ef["loans_novos_do_tomador"]
            and ef["vault_assets_available_inalterado"]
            and ef["delta_saldo_loan_broker"] == -ef["taxa_paga_pelo_loan_broker"])


def originar_com_evidencia(env, tomador, label, vault_id=VAULT_ID_CORRETO, signed=None):
    antes = foto(env, tomador)
    rec = (L.submit_wait(signed, label) if signed is not None
           else originar(env, tomador, label, vault_id))
    depois = foto(env, tomador)
    ef = efeitos(antes, depois, rec)
    loan_id = L.created(rec, "Loan")
    if loan_id:
        ef["loan"] = loan_publico(loan_id)
    return rec, ef, loan_id
