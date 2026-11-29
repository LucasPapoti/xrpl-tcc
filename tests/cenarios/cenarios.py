"""Cenários A01–A07, C01–C10, linha de base (BL-C01–BL-C07), extras (X01, X02) e P01–P03.

Cada função recebe o contexto da execução e devolve um registro (dict). Para cada
rejeição há um controle pareado aceito: mesma transação (mesmo Vault, Loan Broker e
termos), com a condição examinada restaurada.
"""

import secrets
import subprocess
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nacl.exceptions import CryptoError

from src.pistis.offchain import (
    ContentStore, Identity, LocalDIDRegistry, create_presentation,
    decrypt_from_holder, encrypt_for_holder, issue_credit_eligibility,
    verify_presentation, verify_presentation_on_ledger,
)
from src.pistis.offchain.storage import uri_hex
from src.pistis.offchain.vc import xrpl_expiration
from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.depositante.consult_policy import consult_policy
from tests.offchain.demo import CLAIMS, METHODOLOGY
from tests.utils.common import PROJECT_DIR, text_hex

EXPIRATION_MARGIN_S = 25


# --- registro -------------------------------------------------------------------

def registro(id_, grupo, titulo, criterio, requisitos, esperado):
    return {"id": id_, "grupo": grupo, "titulo": titulo, "criterio": criterio,
            "requisitos": requisitos, "esperado": esperado, "obtido": None,
            "status": None, "conforme": None, "transacao_examinada": None,
            "controle": None, "evidencias": {}, "transacoes": [], "ambiente": None,
            "observacoes": []}


def finalizar(reg, conforme, parcial=False):
    reg["conforme"] = bool(conforme)
    reg["status"] = ("parcial" if parcial and conforme else
                     "conforme" if conforme else "divergente")
    return reg


def code(rec):
    return rec.get("result") or f"{rec.get('engine_result')} (não incluída)"


def log(reg, *recs):
    reg["transacoes"].extend(recs)
    return recs[0] if len(recs) == 1 else recs


def exigir(rec, esperado="tesSUCCESS"):
    if rec.get("result") != esperado:
        raise L.SetupError(f"{rec['label']}: esperado {esperado}, obtido {code(rec)}")
    return rec


# --- condições de credenciamento (comuns a C01–C07 e à linha de base) -------------

def cond_c01(env, t, reg, vault_id):
    reg["observacoes"].append("Tomador sem nenhuma credencial.")


def cond_c02(env, t, reg, vault_id):
    log(reg, exigir(A.emitir(env.emissor, t, A.CRED_B, "CredentialCreate (não aceita)")))


def cond_c03(env, t, reg, vault_id):
    ref = L.validated_ledger()
    expiration = ref["close_time"] + EXPIRATION_MARGIN_S
    log(reg, exigir(A.emitir(env.emissor, t, A.CRED_B, "CredentialCreate (Expiration curta)",
                             expiration=expiration)))
    log(reg, exigir(A.aceitar(t, env.emissor, A.CRED_B, "CredentialAccept (antes de expirar)")))
    after = L.wait_close_time_after(expiration)
    reg["evidencias"]["expiracao"] = {
        "Expiration": expiration, "close_time_referencia": ref,
        "primeiro_validado_apos_expirar": after,
        "regra": "expirada se parent_close_time do ledger que processa > Expiration",
    }


def cond_c04(env, t, reg, vault_id):
    """Assinaturas completas -> revogação validada -> devolve o blob para submissão."""
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    signed = A.assinar_loanset(env, t, vault_id)
    seq_broker = signed["Sequence"]
    assinado_em = L.validated_ledger()["ledger_index"]
    rev = log(reg, exigir(A.revogar(env.emissor, t, A.CRED_B,
                                    "CredentialDelete (após as duas assinaturas)")))
    seq_atual = L.next_sequence(env.broker.address)
    reg["evidencias"]["revogacao_entre_assinatura_e_submissao"] = {
        "ledger_validado_na_assinatura": assinado_em,
        "LastLedgerSequence_do_LoanSet": signed["LastLedgerSequence"],
        "CredentialDelete_hash": rev["hash"], "CredentialDelete_ledger": rev["ledger_index"],
        "Sequence_do_LoanSet": seq_broker,
        "Sequence_do_Loan_Broker_antes_da_submissao": seq_atual,
        "nenhuma_tx_do_Loan_Broker_entre_assinatura_e_submissao": seq_atual == seq_broker,
        "credencial_existe_na_submissao": A.credenciais_de(t) != [],
    }
    return signed


def cond_c05(env, t, reg, vault_id):
    en = env.extras["emissor_nao_reconhecido"]
    log(reg, *A.credenciar(en, t, A.CRED_B, []))
    reg["observacoes"].append(
        f"Credencial {A.CRED_B} emitida por {en.address}, conta fora dos pares do domínio.")


def cond_c06(env, t, reg, vault_id):
    log(reg, *A.credenciar(env.emissor, t, A.CRED_C, []))
    reg["observacoes"].append(f"Credencial {A.CRED_C}: Emissor reconhecido, tipo fora da política.")


def cond_c07(env, t, reg, vault_id):
    log(reg, *A.credenciar(env.emissor, t, A.CRED_DEPOSITANTE, []))
    dep = log(reg, A.send_deposit(env, t, "10000000", "VaultDeposit do Tomador (credencial de Depositante)"))
    reg["evidencias"]["credencial_valida_para_depositos"] = {
        "VaultDeposit_hash": dep["hash"], "resultado": code(dep),
        "leitura": "a mesma credencial satisfaz o domínio de Depositantes (DomainID das cotas)"}
    exigir(dep)


CONDICOES = {
    "C01": ("O Tomador não possui credencial.", cond_c01),
    "C02": ("A credencial foi emitida, mas não aceita.", cond_c02),
    "C03": ("A credencial está expirada.", cond_c03),
    "C04": ("A credencial é revogada depois das duas assinaturas e antes da submissão.", cond_c04),
    "C05": ("A credencial é de Emissor não reconhecido pelo domínio.", cond_c05),
    "C06": ("A credencial é de Emissor reconhecido, mas de tipo não aceito (classe C).", cond_c06),
    "C07": ("A credencial é válida apenas para o domínio de Depositantes.", cond_c07),
}
ESPERADO = {"C01": "tecNO_PERMISSION", "C02": "tecNO_PERMISSION", "C03": "tecEXPIRED",
            "C04": "tecNO_PERMISSION", "C05": "tecNO_PERMISSION", "C06": "tecNO_PERMISSION",
            "C07": "tecNO_PERMISSION"}
REQUISITOS = {"C01": "RF06", "C02": "H01, RF06", "C03": "RF06", "C04": "RF06, RNF01",
              "C05": "RF06", "C06": "RF06", "C07": "RF01"}


def restaurar_credencial(env, t, reg, cid):
    """Restaura a condição: credencial B:v1 do Emissor reconhecido, aceita e sem Expiration."""
    existentes = A.credenciais_de(t)
    alvo = [c for c in existentes if c["Issuer"] == env.emissor.address
            and c["CredentialType"] == A.CRED_B]
    if alvo and not alvo[0]["aceita"] and alvo[0]["Expiration"] is None:
        log(reg, exigir(A.aceitar(t, env.emissor, A.CRED_B, "CredentialAccept (controle)")))
        return "aceite da credencial já emitida"
    if alvo:  # expirada
        log(reg, exigir(A.revogar(env.emissor, t, A.CRED_B,
                                  "CredentialDelete da credencial expirada (controle)")))
    log(reg, exigir(A.emitir(env.emissor, t, A.CRED_B, "CredentialCreate (controle)")))
    log(reg, exigir(A.aceitar(t, env.emissor, A.CRED_B, "CredentialAccept (controle)")))
    return "credencial B:v1 do Emissor reconhecido emitida e aceita"


def cenario_c(cid):
    def run(ctx):
        titulo, cond = CONDICOES[cid]
        reg = registro(cid, "rejeicao", titulo, "Aplicação vinculante" if cid != "C04"
                       else "Aplicação no momento do processamento", REQUISITOS[cid],
                       ESPERADO[cid])
        extras = ("tomador", "emissor_nao_reconhecido") if cid == "C05" else ("tomador",)
        env = A.montar(cid, extras=extras)
        reg["ambiente"] = env.resumo()
        t = env.extras["tomador"]
        signed = cond(env, t, reg, A.VAULT_ID_CORRETO)
        reg["evidencias"]["credenciais_do_tomador_antes"] = A.credenciais_de(t)
        rec, ef, _ = A.originar_com_evidencia(env, t, f"LoanSet ({cid})", signed=signed)
        log(reg, rec)
        reg["transacao_examinada"] = rec
        reg["evidencias"]["efeitos"] = ef
        reg["obtido"] = code(rec)
        if cid == "C03":
            hdr = L.ledger_header(rec["ledger_index"])
            exp = reg["evidencias"]["expiracao"]["Expiration"]
            reg["evidencias"]["expiracao"].update(
                ledger_do_LoanSet=hdr, parent_close_time_maior_que_Expiration=
                hdr["parent_close_time"] > exp,
                credencial_ainda_existe_apos_LoanSet=bool(A.credenciais_de(t)))
        rejeitou = rec.get("result") == ESPERADO[cid] and A.sem_efeitos(ef)
        # controle pareado: mesma operação com a condição restaurada
        if cid == "C04":
            log(reg, exigir(A.emitir(env.emissor, t, A.CRED_B, "CredentialCreate (controle)")))
            log(reg, exigir(A.aceitar(t, env.emissor, A.CRED_B, "CredentialAccept (controle)")))
            signed2 = A.assinar_loanset(env, t)
            L.wait_ledgers(1)  # mesmo intervalo entre assinatura e submissão, sem revogar
            descricao = ("credencial reemitida e aceita; LoanSet assinado pelas duas partes e "
                         "submetido um ledger depois, sem revogação")
            crec, cef, loan_id = A.originar_com_evidencia(env, t, "LoanSet controle (C04)",
                                                          signed=signed2)
        else:
            descricao = restaurar_credencial(env, t, reg, cid)
            crec, cef, loan_id = A.originar_com_evidencia(env, t, f"LoanSet controle ({cid})")
        log(reg, crec)
        ok_ctrl = crec.get("result") == "tesSUCCESS" and loan_id is not None \
            and (cef.get("loan") or {}).get("CredentialIssuer") == env.emissor.address \
            and (cef.get("loan") or {}).get("CredentialType_texto") == A.CRED_B
        reg["controle"] = {"descricao": descricao, "transacao": crec, "efeitos": cef,
                           "esperado": "tesSUCCESS", "obtido": code(crec), "conforme": ok_ctrl}
        return finalizar(reg, rejeitou and ok_ctrl)
    return run


def cenario_bl(cid):
    def run(ctx):
        titulo, cond = CONDICOES[cid]
        reg = registro(f"BL-{cid}", "linha_de_base",
                       f"{titulo} Vault sem BorrowerDomainID; LoanSet sem VaultID.",
                       "Contraste (XLS-66 original)", REQUISITOS[cid], "tesSUCCESS")
        extras = ("tomador", "emissor_nao_reconhecido") if cid == "C05" else ("tomador",)
        env = A.montar(f"BL-{cid}", extras=extras, vincular_tomador=False)
        reg["ambiente"] = env.resumo()
        vault = L.entry(env.vault_id)
        reg["evidencias"]["vault_sem_BorrowerDomainID"] = "BorrowerDomainID" not in vault
        t = env.extras["tomador"]
        signed = cond(env, t, reg, None)  # LoanSet sem VaultID (XLS-66 original)
        reg["evidencias"]["credenciais_do_tomador_antes"] = A.credenciais_de(t)
        rec, ef, loan_id = A.originar_com_evidencia(env, t, f"LoanSet (BL-{cid})",
                                                    vault_id=None, signed=signed)
        log(reg, rec)
        reg["transacao_examinada"] = rec
        reg["evidencias"]["efeitos"] = ef
        reg["obtido"] = code(rec)
        loan = ef.get("loan") or {}
        sem_campos = loan_id is not None and loan.get("CredentialIssuer") is None \
            and loan.get("CredentialType") is None
        reg["evidencias"]["loan_sem_CredentialIssuer_CredentialType"] = sem_campos
        return finalizar(reg, rec.get("result") == "tesSUCCESS" and sem_campos
                         and reg["evidencias"]["vault_sem_BorrowerDomainID"])
    return run


# --- C08–C10 -------------------------------------------------------------------------

def c08a(ctx):
    reg = registro("C08a", "rejeicao", "O VaultID informado é de outro Vault existente.",
                   "Aplicação vinculante (referências)", "RF04, RNF02", "tecNO_PERMISSION")
    env = A.montar("C08a", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    outro = log(reg, exigir(L.send(A.vault_create_tx(env.depositor_domain_id,
                                                     env.borrower_domain_id),
                                   env.broker.wallet, "VaultCreate (segundo Vault, divergente)")))
    outro_id = L.created(outro, "Vault")
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    reg["evidencias"]["vault_do_loan_broker"] = env.vault_id
    reg["evidencias"]["vault_informado"] = outro_id
    return _par_vault(reg, env, t, outro_id, "VaultID do segundo Vault")


def c08b(ctx):
    reg = registro("C08b", "rejeicao", "O VaultID é omitido e o Vault possui BorrowerDomainID.",
                   "Aplicação vinculante (referências)", "RF03", "tecNO_PERMISSION")
    env = A.montar("C08b", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    return _par_vault(reg, env, t, None, "sem VaultID")


def _par_vault(reg, env, t, vault_id, descr):
    rec, ef, _ = A.originar_com_evidencia(env, t, f"LoanSet ({reg['id']}, {descr})",
                                          vault_id=vault_id)
    log(reg, rec)
    reg["transacao_examinada"], reg["evidencias"]["efeitos"] = rec, ef
    reg["obtido"] = code(rec)
    ok = rec.get("result") == reg["esperado"] and A.sem_efeitos(ef)
    crec, cef, loan_id = A.originar_com_evidencia(env, t, f"LoanSet controle ({reg['id']})")
    log(reg, crec)
    ok_ctrl = crec.get("result") == "tesSUCCESS" and loan_id is not None
    reg["controle"] = {"descricao": "mesmo LoanSet com o VaultID do Loan Broker",
                       "transacao": crec, "efeitos": cef, "esperado": "tesSUCCESS",
                       "obtido": code(crec), "conforme": ok_ctrl}
    return finalizar(reg, ok and ok_ctrl)


def c09(ctx):
    reg = registro("C09", "rejeicao",
                   "O domínio de Tomadores é excluído após a criação do Vault.",
                   "Aplicação vinculante (referências)", "RF05", "tecOBJECT_NOT_FOUND")
    env = A.montar("C09", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    # controle ANTES da exclusão (o domínio não pode ser recriado com o mesmo ID);
    # o empréstimo de controle é pago e excluído para restaurar o estado.
    crec, cef, loan_id = A.originar_com_evidencia(env, t, "LoanSet controle (C09, domínio existente)")
    log(reg, crec)
    ok_ctrl = crec.get("result") == "tesSUCCESS" and loan_id is not None
    if ok_ctrl:
        log(reg, exigir(A.pagar(t, loan_id, "LoanPay (controle C09)")))
        log(reg, exigir(A.excluir(t, loan_id, "LoanDelete (controle C09)")))
    reg["controle"] = {"descricao": "mesmo LoanSet antes da exclusão do domínio; o empréstimo "
                       "foi quitado e excluído em seguida para restaurar o estado",
                       "transacao": crec, "efeitos": cef, "esperado": "tesSUCCESS",
                       "obtido": code(crec), "conforme": ok_ctrl}
    dele = log(reg, exigir(L.send({"TransactionType": "PermissionedDomainDelete",
                                   "DomainID": env.borrower_domain_id},
                                  env.broker.wallet, "PermissionedDomainDelete (Tomadores)")))
    vault = L.entry(env.vault_id)
    reg["evidencias"]["apos_exclusao"] = {
        "PermissionedDomainDelete_hash": dele["hash"],
        "vault_BorrowerDomainID": vault.get("BorrowerDomainID"),
        "dominio_existe": L.entry(env.borrower_domain_id) is not None,
    }
    rec, ef, _ = A.originar_com_evidencia(env, t, "LoanSet (C09)")
    log(reg, rec)
    reg["transacao_examinada"], reg["evidencias"]["efeitos"] = rec, ef
    reg["obtido"] = code(rec)
    ok = rec.get("result") == reg["esperado"] and A.sem_efeitos(ef)
    return finalizar(reg, ok and ok_ctrl)


def _vault_set(env, vault_id, domain_id, label):
    return L.send({"TransactionType": "VaultSet", "VaultID": vault_id,
                   "BorrowerDomainID": domain_id}, env.broker.wallet, label)


def _obrigacoes(env, vault_id):
    vault = L.entry(vault_id)
    mpt = L.rpc("ledger_entry", mpt_issuance=vault["ShareMPTID"],
                ledger_index="validated").get("node") or {}
    brokers = [o for o in L.account_objects(env.broker.address)
               if o.get("LedgerEntryType") == "LoanBroker" and o.get("VaultID") == vault_id]
    return {"BorrowerDomainID": vault.get("BorrowerDomainID"),
            "cotas_em_circulacao": mpt.get("OutstandingAmount", "0"),
            "loanbroker_owner_count": [int(b.get("OwnerCount", 0)) for b in brokers]}


def c10(ctx):
    reg = registro("C10", "rejeicao",
                   "VaultSet troca BorrowerDomainID com cotas em circulação e empréstimo ativo.",
                   "Estabilidade da política", "RF08", "tecHAS_OBLIGATIONS")
    env = A.montar("C10", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    alt = log(reg, exigir(L.send({"TransactionType": "PermissionedDomainSet",
                                  "AcceptedCredentials": A.pares_json([(env.emissor, A.CRED_A)])},
                                 env.broker.wallet, "PermissionedDomainSet (domínio alternativo)")))
    alt_id = L.created(alt, "PermissionedDomain")
    reg["evidencias"]["dominio_alternativo"] = alt_id
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    lrec, _, loan_id = A.originar_com_evidencia(env, t, "LoanSet (empréstimo ativo)")
    log(reg, exigir(lrec))
    sub = []

    def tentativa(vid, label, esperado, descr):
        antes = _obrigacoes(env, vid)
        rec = log(reg, _vault_set(env, vid, alt_id, label))
        depois = _obrigacoes(env, vid)
        item = {"descricao": descr, "esperado": esperado, "obtido": code(rec),
                "hash": rec["hash"], "ledger_index": rec["ledger_index"],
                "obrigacoes_antes": antes, "BorrowerDomainID_depois": depois["BorrowerDomainID"],
                "conforme": rec.get("result") == esperado and (
                    esperado == "tesSUCCESS" and depois["BorrowerDomainID"] == alt_id
                    or esperado != "tesSUCCESS"
                    and depois["BorrowerDomainID"] == antes["BorrowerDomainID"])}
        sub.append(item)
        return rec, item

    rec, principal = tentativa(env.vault_id, "VaultSet (cotas + empréstimo ativo)",
                               "tecHAS_OBLIGATIONS", "cotas em circulação e Loan ativo")
    reg["transacao_examinada"] = rec
    reg["obtido"] = code(rec)
    # isola a condição "LoanBroker com objetos": quita, resgata todas as cotas, mantém o Loan
    log(reg, exigir(A.pagar(t, loan_id, "LoanPay")))
    mpt = [o for o in L.account_objects(env.depositante.address)
           if o.get("LedgerEntryType") == "MPToken"
           and o.get("MPTokenIssuanceID") == env.share_mpt_id][0]
    log(reg, exigir(L.send({"TransactionType": "VaultWithdraw", "VaultID": env.vault_id,
                            "Amount": {"mpt_issuance_id": env.share_mpt_id,
                                       "value": mpt["MPTAmount"]}},
                           env.depositante.wallet, "VaultWithdraw (todas as cotas)")))
    tentativa(env.vault_id, "VaultSet (só Loan quitado não excluído)", "tecHAS_OBLIGATIONS",
              "sem cotas; Loan quitado ainda não excluído (OwnerCount do LoanBroker = 1)")
    log(reg, exigir(A.excluir(t, loan_id, "LoanDelete")))
    _, ctrl2 = tentativa(env.vault_id, "VaultSet (controle: mesmo Vault sem obrigações)",
                         "tesSUCCESS", "controle 2: mesmo Vault após LoanDelete e resgate total")
    # Vault só com cotas (sem LoanBroker) e Vault sem cotas nem empréstimo
    vc = log(reg, exigir(L.send(A.vault_create_tx(env.depositor_domain_id, env.borrower_domain_id),
                                env.broker.wallet, "VaultCreate (Vault só com cotas)")))
    vc_id = L.created(vc, "Vault")
    log(reg, exigir(A.send_deposit(env, env.depositante, "10000000", "VaultDeposit (Vault só com cotas)",
                                   vault_id=vc_id)))
    tentativa(vc_id, "VaultSet (só cotas)", "tecHAS_OBLIGATIONS",
              "Vault com cotas em circulação e sem LoanBroker/empréstimo")
    vd = log(reg, exigir(L.send(A.vault_create_tx(env.depositor_domain_id, env.borrower_domain_id),
                                env.broker.wallet, "VaultCreate (Vault vazio)")))
    _, ctrl1 = tentativa(L.created(vd, "Vault"), "VaultSet (controle: Vault sem cotas nem empréstimo)",
                         "tesSUCCESS", "controle 1: Vault sem cotas nem empréstimo")
    reg["evidencias"]["tentativas_VaultSet"] = sub
    reg["controle"] = {"descricao": "dois controles aceitos: (1) Vault sem cotas nem empréstimo; "
                       "(2) o mesmo Vault após quitar, resgatar todas as cotas e excluir o Loan",
                       "itens": [ctrl1, ctrl2], "esperado": "tesSUCCESS",
                       "obtido": f"{ctrl1['obtido']} / {ctrl2['obtido']}",
                       "conforme": ctrl1["conforme"] and ctrl2["conforme"]}
    reg["observacoes"].append(
        "Com empréstimo ativo há necessariamente cotas em circulação; as condições foram "
        "isoladas em tentativas separadas (só cotas; só Loan quitado não excluído).")
    return finalizar(reg, all(i["conforme"] for i in sub))


# --- A01–A07 -------------------------------------------------------------------------

def a01(ctx):
    reg = registro("A01", "autorizacao", "Fluxo de referência completo até LoanDelete, com "
                   "credencial do Tomador emitida com URI da camada off-chain simulada.",
                   "Aplicação vinculante", "RF01 a RF06", "tesSUCCESS em todas as transações")
    env = A.montar("A01", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    out = ctx["offchain_dir"] / "A01"
    registry = LocalDIDRegistry(out / "did-registry.json")
    store = ContentStore(out / "cas")
    issuer_id, borrower_id, broker_id = (Identity.from_seed(c.seed)
                                         for c in (env.emissor, t, env.broker))
    registry.publish(issuer_id.did_document(METHODOLOGY))
    registry.publish(borrower_id.did_document())
    registry.publish(broker_id.did_document())
    now = datetime.now(timezone.utc).replace(microsecond=0)
    vc = issue_credit_eligibility(issuer_id, borrower_id.did, A.CRED_B, CLAIMS,
                                  now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                  (now + timedelta(days=180)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    ciphertext = encrypt_for_holder(vc, borrower_id.signing_key.verify_key)
    uri = store.put(ciphertext)
    r1 = log(reg, exigir(A.emitir(env.emissor, t, A.CRED_B, "CredentialCreate (Tomador, com URI)",
                                  expiration=xrpl_expiration(vc), uri_hex=uri_hex(uri))))
    log(reg, exigir(A.aceitar(t, env.emissor, A.CRED_B, "CredentialAccept (Tomador)")))
    rec, ef, loan_id = A.originar_com_evidencia(env, t, "LoanSet (A01)")
    log(reg, rec)
    reg["transacao_examinada"] = rec
    reg["obtido"] = code(rec)
    loan_orig = ef.get("loan")
    pay = log(reg, A.pagar(t, loan_id) if loan_id else None)
    loan_pago = A.loan_publico(loan_id) if loan_id else None
    dele = log(reg, A.excluir(t, loan_id) if loan_id else None)
    reg["evidencias"].update({
        "efeitos_LoanSet": ef, "loan_apos_originacao": loan_orig, "loan_apos_LoanPay": loan_pago,
        "loan_existe_apos_LoanDelete": L.entry(loan_id) is not None if loan_id else None,
        "credencial_URI": uri, "credencial_URI_bytes": len(uri),
        "CredentialCreate_hash": r1["hash"],
    })
    ok = all(r and r.get("result") == "tesSUCCESS" for r in reg["transacoes"]) \
        and all(r["result"] == "tesSUCCESS" for r in env.setup) and loan_orig \
        and loan_orig["CredentialIssuer"] == env.emissor.address \
        and loan_orig["CredentialType_texto"] == A.CRED_B \
        and reg["evidencias"]["loan_existe_apos_LoanDelete"] is False
    reg["obtido"] = "tesSUCCESS em todas" if ok else "ver transações"
    ctx["A01"] = {"env": env, "tomador": t, "loan_id": loan_id, "loanset": rec, "vc": vc,
                  "uri": uri, "ciphertext": ciphertext, "registry": registry, "store": store,
                  "ids": (issuer_id, borrower_id, broker_id), "registro": reg}
    return finalizar(reg, ok)


def a02(ctx):
    reg = registro("A02", "autorizacao", "Credencial do segundo Emissor reconhecido; domínio "
                   "com dois pares (dois Emissores).", "Aplicação vinculante (pares alternativos)",
                   "H02, RF06", "tesSUCCESS; Loan com CredentialIssuer = segundo Emissor")
    env = A.montar("A02", n_emissores=2, extras=("tomador", "tomador_dois_emissores"),
                   pares_tomador=lambda es: [(es[0], A.CRED_B), (es[1], A.CRED_B)])
    reg["ambiente"] = env.resumo()
    e1, e2 = env.emissores
    t = env.extras["tomador"]
    log(reg, *A.credenciar(e2, t, A.CRED_B, []))
    rec, ef, loan_id = A.originar_com_evidencia(env, t, "LoanSet (A02, só 2º Emissor)")
    log(reg, rec)
    reg["transacao_examinada"], reg["obtido"] = rec, code(rec)
    reg["evidencias"]["loan"] = ef.get("loan")
    ok = rec.get("result") == "tesSUCCESS" and ef.get("loan", {}).get("CredentialIssuer") == e2.address
    # observação: Tomador com credenciais dos dois Emissores -> primeiro par da ordem persistida
    t2 = env.extras["tomador_dois_emissores"]
    log(reg, *A.credenciar(e1, t2, A.CRED_B, []))
    log(reg, *A.credenciar(e2, t2, A.CRED_B, []))
    rec2, ef2, _ = A.originar_com_evidencia(env, t2, "LoanSet (A02, credenciais dos dois Emissores)")
    log(reg, rec2)
    persistido = A.pares_legiveis(L.entry(env.borrower_domain_id)["AcceptedCredentials"])
    reg["evidencias"]["dois_emissores"] = {
        "ordem_declarada": [e1.address, e2.address],
        "ordem_persistida_no_dominio": persistido,
        "CredentialIssuer_registrado": (ef2.get("loan") or {}).get("CredentialIssuer"),
        "igual_ao_primeiro_par_persistido": (ef2.get("loan") or {}).get("CredentialIssuer")
        == persistido[0]["Issuer"], "resultado": code(rec2),
    }
    return finalizar(reg, ok)


def a03(ctx):
    reg = registro("A03", "autorizacao", "Consulta do Loan de A01: CredentialIssuer/CredentialType "
                   "conferem com credencial válida no ledger da originação.",
                   "Rastreabilidade por empréstimo", "RF07, RNF06",
                   "par do Loan = credencial existente, aceita e não expirada no ledger da originação")
    a = ctx["A01"]
    lidx = a["loanset"]["ledger_index"]
    loan = A.loan_publico(a["loan_id"], ledger_index=lidx)
    node, cidx, err = L.credential_entry(loan["Borrower"], loan["CredentialIssuer"],
                                         loan["CredentialType"], ledger_index=lidx)
    hdr = L.ledger_header(lidx)
    dom = L.entry(a["env"].borrower_domain_id, lidx)
    pares = A.pares_legiveis(dom["AcceptedCredentials"])
    exp = (node or {}).get("Expiration")
    checks = {
        "credencial_existe_no_ledger_da_originacao": node is not None,
        "credencial_aceita": bool(node and node.get("Flags", 0) & A.LSF_ACCEPTED),
        "nao_expirada": node is not None and (exp is None or not hdr["parent_close_time"] > exp),
        "subject_igual_ao_Borrower": node is not None and node["Subject"] == loan["Borrower"],
        "par_no_dominio_de_Tomadores_na_originacao": {"Issuer": loan["CredentialIssuer"],
                                                       "CredentialType": loan["CredentialType_texto"]}
        in pares,
    }
    reg["evidencias"] = {"ledger_da_originacao": hdr, "loan_na_originacao": loan,
                         "credencial": {"index": cidx, "Issuer": (node or {}).get("Issuer"),
                                        "Subject": (node or {}).get("Subject"),
                                        "CredentialType": A.decode_hex((node or {}).get("CredentialType")),
                                        "Flags": (node or {}).get("Flags"), "Expiration": exp,
                                        "URI_presente": bool((node or {}).get("URI"))},
                         "pares_do_dominio_na_originacao": pares, "verificacoes": checks,
                         "loan_no_ledger_validado_atual": A.loan_publico(a["loan_id"]),
                         "nota": "o Loan de A01 foi excluído ao fim do fluxo; a consulta usa "
                                 "ledger_entry com ledger_index histórico"}
    reg["transacao_examinada"] = {k: a["loanset"][k] for k in ("hash", "ledger_index", "result")}
    ok = all(checks.values())
    reg["obtido"] = "par confere" if ok else "par não confere"
    return finalizar(reg, ok)


def a04(ctx):
    reg = registro("A04", "autorizacao", "Consulta somente leitura, a partir só do VaultID, por "
                   "conta sem relação com o Vault.", "Legibilidade da política", "RNF05",
                   "pares aceitos, DomainID das cotas e par de cada Loan reconstituídos; "
                   "DIDs/metodologias só pela camada simulada (parcial)")
    env = A.montar("A04", n_emissores=2, extras=("tomador1", "tomador2", "conta_sem_relacao"),
                   pares_tomador=lambda es: [(es[0], A.CRED_B), (es[1], A.CRED_A)])
    reg["ambiente"] = env.resumo()
    e1, e2 = env.emissores
    t1, t2 = env.extras["tomador1"], env.extras["tomador2"]
    out = ctx["offchain_dir"] / "A04"
    registry = LocalDIDRegistry(out / "did-registry.json")
    for e, metod in ((e1, "https://emissor1.example/metodologia/credito-v3"),
                     (e2, "https://emissor2.example/metodologia/rating-2026")):
        registry.publish(Identity.from_seed(e.seed).did_document(metod))
    log(reg, *A.credenciar(e1, t1, A.CRED_B, []))
    log(reg, *A.credenciar(e2, t2, A.CRED_A, []))
    r1, _, l1 = A.originar_com_evidencia(env, t1, "LoanSet (Tomador 1)")
    r2, _, l2 = A.originar_com_evidencia(env, t2, "LoanSet (Tomador 2)")
    log(reg, exigir(r1), exigir(r2))
    rev = log(reg, exigir(A.revogar(e1, t1, A.CRED_B, "CredentialDelete (Tomador 1, após originação)")))
    edit = log(reg, exigir(L.send({"TransactionType": "PermissionedDomainSet",
                                   "DomainID": env.borrower_domain_id,
                                   "AcceptedCredentials": A.pares_json(
                                       [(e1, A.CRED_B), (e2, A.CRED_A), (e2, A.CRED_B)])},
                                  env.broker.wallet, "PermissionedDomainSet (edição de pares)")))
    consulente = env.extras["conta_sem_relacao"]
    objetos_consulente = [o["LedgerEntryType"] for o in L.account_objects(consulente.address)]
    resultado = consult_policy(env.vault_id, registry.path)
    reg["evidencias"]["consulta"] = resultado
    reg["evidencias"]["conta_que_consulta"] = {"address": consulente.address,
                                               "objetos_no_ledger": objetos_consulente,
                                               "transacoes_assinadas": 0}
    esperado_tom = {(e1.address, A.CRED_B), (e2.address, A.CRED_A), (e2.address, A.CRED_B)}
    pol = resultado["politica_tomadores"] or {}
    dep = resultado["politica_depositantes"] or {}
    emp = {e["LoanID"]: (e["CredentialIssuer"], e["CredentialType"]) for e in resultado["emprestimos"]}
    hist = {e["hash"] for e in resultado["historico"]}
    dids = resultado["dids_e_metodologias"]["emissores"]
    checks = {
        "pares_tomadores": {(p["Issuer"], p["CredentialType"]) for p in pol.get("pares_aceitos", [])}
        == esperado_tom,
        "classes_legiveis": sorted({p["classe"] for p in pol.get("pares_aceitos", [])}) == ["A", "B"],
        "DomainID_das_cotas_e_pares_depositantes": dep.get("DomainID") == env.depositor_domain_id
        and [(p["Issuer"], p["CredentialType"]) for p in dep.get("pares_aceitos", [])]
        == [(e1.address, A.CRED_DEPOSITANTE)],
        "par_de_cada_loan": emp == {l1: (e1.address, A.CRED_B), l2: (e2.address, A.CRED_A)},
        "historico_com_edicao_e_revogacao": {edit["hash"], rev["hash"]} <= hist,
        "dids_e_metodologias_pela_camada_simulada": len(dids) == 2
        and all(d["resolvido"] and d["metodologia"] for d in dids),
        "conta_sem_relacao_sem_objetos": objetos_consulente == [],
    }
    reg["evidencias"]["verificacoes"] = checks
    reg["observacoes"].append(
        "Etapa 3 (DIDs e metodologias) atendida só pelo registro DID local simulado da T05; "
        "o amendment DID (XLS-40) está habilitado no nó desde a N01, mas a integração dos "
        "DIDs on-chain é da N04/N05. Por isso o cenário é PARCIAL.")
    reg["transacao_examinada"] = {"tipo": "consulta RPC somente leitura",
                                  "ledger_index": L.validated_ledger()["ledger_index"]}
    ok = all(checks.values())
    reg["obtido"] = "consulta reconstituiu a política (DIDs simulados)" if ok else "falhou"
    return finalizar(reg, ok, parcial=True)


def a05(ctx):
    reg = registro("A05", "autorizacao", "Revogação após a originação; LoanPay e LoanDelete seguem.",
                   "Continuidade da obrigação", "---", "tesSUCCESS em LoanPay e LoanDelete")
    env = A.montar("A05", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    rec, ef, loan_id = A.originar_com_evidencia(env, t, "LoanSet (A05)")
    log(reg, exigir(rec))
    antes = A.loan_publico(loan_id)
    rev = log(reg, exigir(A.revogar(env.emissor, t, A.CRED_B, "CredentialDelete (após originação)")))
    depois_rev = A.loan_publico(loan_id)
    nova, nef, _ = A.originar_com_evidencia(env, t, "LoanSet (nova originação após revogação)")
    log(reg, nova)
    pay = log(reg, A.pagar(t, loan_id))
    depois_pay = A.loan_publico(loan_id)
    dele = log(reg, A.excluir(t, loan_id))
    reg["transacao_examinada"] = pay
    reg["obtido"] = f"LoanPay {code(pay)}; LoanDelete {code(dele)}"
    def campos(loan):
        return (loan or {}).get("CredentialIssuer"), (loan or {}).get("CredentialType")

    reg["evidencias"] = {
        "CredentialDelete": {"hash": rev["hash"], "ledger_index": rev["ledger_index"]},
        "credencial_existe_apos_revogacao": bool(A.credenciais_de(t)),
        "loan_antes_da_revogacao": antes, "loan_apos_revogacao": depois_rev,
        "loan_apos_LoanPay": depois_pay,
        "campos_preservados": campos(antes) == campos(depois_rev) == campos(depois_pay),
        "nova_originacao_apos_revogacao": {"resultado": code(nova), "hash": nova["hash"],
                                           "ledger_index": nova["ledger_index"],
                                           "sem_efeitos": A.sem_efeitos(nef)},
        "LoanDelete": {"hash": dele["hash"], "ledger_index": dele["ledger_index"],
                       "resultado": code(dele)},
    }
    ok = pay.get("result") == "tesSUCCESS" and dele.get("result") == "tesSUCCESS" \
        and reg["evidencias"]["campos_preservados"]
    return finalizar(reg, ok)


def a06(ctx):
    reg = registro("A06", "autorizacao", "A mesma credencial origina em um segundo Vault de outro "
                   "Loan Broker, cujo domínio aceita o mesmo par.", "Reutilização da atestação",
                   "RF06", "tesSUCCESS nos dois Vaults")
    env1 = A.montar("A06-broker1", extras=("tomador",))
    env2 = A.montar("A06-broker2", emissores=[env1.emissor],
                    pares_tomador=lambda es: [(es[0], A.CRED_B)])
    reg["ambiente"] = {"broker1": env1.resumo(), "broker2": env2.resumo()}
    t = env1.extras["tomador"]
    c1, _ = log(reg, *A.credenciar(env1.emissor, t, A.CRED_B, []))
    cred = A.credenciais_de(t)
    r1, ef1, l1 = A.originar_com_evidencia(env1, t, "LoanSet (Vault 1, Loan Broker 1)")
    r2, ef2, l2 = A.originar_com_evidencia(env2, t, "LoanSet (Vault 2, Loan Broker 2)")
    log(reg, r1, r2)
    reg["transacao_examinada"] = r2
    reg["obtido"] = f"{code(r1)} / {code(r2)}"
    reg["evidencias"] = {"credencial_unica": cred, "loan_vault1": ef1.get("loan"),
                         "loan_vault2": ef2.get("loan"),
                         "loan_brokers_distintos": env1.broker.address != env2.broker.address,
                         "vaults": [env1.vault_id, env2.vault_id]}
    ok = all(r.get("result") == "tesSUCCESS" for r in (r1, r2)) and len(cred) == 1 \
        and all((e.get("loan") or {}).get("CredentialIssuer") == env1.emissor.address
                for e in (ef1, ef2))
    return finalizar(reg, ok)


def a07(ctx):
    reg = registro("A07", "autorizacao", "PermissionedDomainSet edita os pares do domínio de "
                   "Tomadores com empréstimo ativo.", "Estabilidade da política (histórico)",
                   "RNF06", "tesSUCCESS; edição no account_tx do dono; Loan inalterado")
    env = A.montar("A07", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    rec, _, loan_id = A.originar_com_evidencia(env, t, "LoanSet (A07)")
    log(reg, exigir(rec))
    loan_antes = L.entry(loan_id)
    dom_antes = A.pares_legiveis(L.entry(env.borrower_domain_id)["AcceptedCredentials"])
    ledger_antes = L.validated_ledger()["ledger_index"]
    edit = log(reg, L.send({"TransactionType": "PermissionedDomainSet",
                            "DomainID": env.borrower_domain_id,
                            "AcceptedCredentials": A.pares_json([(env.emissor, A.CRED_A)])},
                           env.broker.wallet, "PermissionedDomainSet (edição: só A:v1)"))
    loan_depois = L.entry(loan_id)
    dom_depois = A.pares_legiveis(L.entry(env.borrower_domain_id)["AcceptedCredentials"])
    dom_hist = A.pares_legiveis(L.entry(env.borrower_domain_id, ledger_antes)["AcceptedCredentials"])
    hist = [e for e in L.account_tx(env.broker.address) if e["hash"] == edit["hash"]]
    nova, nef, _ = A.originar_com_evidencia(env, t, "LoanSet (nova originação após edição)")
    log(reg, nova)
    reg["transacao_examinada"], reg["obtido"] = edit, code(edit)
    reg["evidencias"] = {
        "pares_antes": dom_antes, "pares_depois": dom_depois,
        "pares_no_ledger_anterior_via_ledger_entry_historico": {"ledger_index": ledger_antes,
                                                                 "pares": dom_hist},
        "edicao_no_account_tx_do_dono": [{"hash": e["hash"], "ledger_index": e["ledger_index"],
                                          "TransactionType": e["tx"].get("TransactionType"),
                                          "result": e["result"]} for e in hist],
        "loan_inalterado": loan_antes == loan_depois,
        "loan_par_registrado": {"CredentialIssuer": loan_depois.get("CredentialIssuer"),
                                "CredentialType": A.decode_hex(loan_depois.get("CredentialType"))},
        "nova_originacao_com_credencial_B_apos_edicao": {"resultado": code(nova),
                                                         "hash": nova["hash"],
                                                         "sem_efeitos": A.sem_efeitos(nef)},
    }
    ok = edit.get("result") == "tesSUCCESS" and len(hist) == 1 and loan_antes == loan_depois
    return finalizar(reg, ok)


# --- extras ----------------------------------------------------------------------

def x01(ctx):
    reg = registro("X01", "extra", "VaultCreate com BorrowerDomainID inexistente.",
                   "Aplicação vinculante (referências)", "RF02, RNF02", "tecOBJECT_NOT_FOUND")
    env = A.montar("X01", extras=())
    reg["ambiente"] = env.resumo()
    fake = secrets.token_hex(32).upper()
    rec = log(reg, L.send(A.vault_create_tx(env.depositor_domain_id, fake), env.broker.wallet,
                          "VaultCreate (domínio inexistente)"))
    ctrl = log(reg, L.send(A.vault_create_tx(env.depositor_domain_id, env.borrower_domain_id),
                           env.broker.wallet, "VaultCreate controle (domínio existente)"))
    reg["transacao_examinada"], reg["obtido"] = rec, code(rec)
    reg["evidencias"] = {"BorrowerDomainID_inexistente": fake,
                         "vault_criado_no_meta": L.created(rec, "Vault")}
    reg["controle"] = {"descricao": "mesmo VaultCreate com domínio existente", "transacao": ctrl,
                       "esperado": "tesSUCCESS", "obtido": code(ctrl),
                       "conforme": ctrl.get("result") == "tesSUCCESS"}
    return finalizar(reg, rec.get("result") == "tecOBJECT_NOT_FOUND"
                     and not reg["evidencias"]["vault_criado_no_meta"]
                     and reg["controle"]["conforme"])


def x02(ctx):
    reg = registro("X02", "extra", "LoanSet com VaultID nulo (0...0).",
                   "Aplicação vinculante (referências)", "RF04",
                   "temMALFORMED, não incluída no ledger")
    env = A.montar("X02", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    log(reg, *A.credenciar(env.emissor, t, A.CRED_B, []))
    seq_antes = L.next_sequence(env.broker.address)
    rec, ef, _ = A.originar_com_evidencia(env, t, "LoanSet (VaultID nulo)", vault_id="0" * 64)
    log(reg, rec)
    seq_depois = L.next_sequence(env.broker.address)
    reg["transacao_examinada"], reg["obtido"] = rec, code(rec)
    reg["evidencias"] = {"efeitos": ef, "Sequence_Loan_Broker_antes": seq_antes,
                         "Sequence_Loan_Broker_depois": seq_depois}
    crec, cef, loan_id = A.originar_com_evidencia(env, t, "LoanSet controle (X02)")
    log(reg, crec)
    reg["controle"] = {"descricao": "mesmo LoanSet com o VaultID correto", "transacao": crec,
                       "esperado": "tesSUCCESS", "obtido": code(crec),
                       "conforme": crec.get("result") == "tesSUCCESS" and loan_id is not None}
    ok = rec.get("engine_result") == "temMALFORMED" and rec["included"] is False \
        and seq_antes == seq_depois and ef["delta_saldo_loan_broker"] == 0
    return finalizar(reg, ok and reg["controle"]["conforme"])


# --- P01–P03 ---------------------------------------------------------------------

TEXT_TERMS = ["riskClass", "recommendedLimit", "maxTermDays", "methodology", "metodologia",
              "assessmentDate", "credentialSubject", METHODOLOGY, CLAIMS["assessmentDate"],
              CLAIMS["recommendedLimit"]["value"]]
NUMBER_TERMS = {int(CLAIMS["recommendedLimit"]["value"]),
                int(CLAIMS["recommendedLimit"]["value"]) * 1_000_000, CLAIMS["maxTermDays"]}
HEX = set("0123456789ABCDEFabcdef")


def _scan(obj, path, hits, revealed, cipher_probe):
    if isinstance(obj, dict):
        for k, v in obj.items():
            _scan(v, f"{path}.{k}", hits, revealed, cipher_probe)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _scan(v, f"{path}[{i}]", hits, revealed, cipher_probe)
    elif isinstance(obj, bool) or obj is None:
        return
    elif isinstance(obj, (int, float)):
        if obj in NUMBER_TERMS:
            hits.append({"caminho": path, "valor": obj, "tipo": "número igual a valor da avaliação"})
    elif isinstance(obj, str):
        if obj.isdigit() and int(obj) in NUMBER_TERMS:
            hits.append({"caminho": path, "valor": obj, "tipo": "número igual a valor da avaliação"})
        is_hex = len(obj) % 2 == 0 and obj and set(obj) <= HEX
        textos = []
        if is_hex:
            dec = A.decode_hex(obj)
            if dec and dec.isprintable():
                textos.append(("hex decodificado", dec))
            if cipher_probe.lower() in obj.lower():
                hits.append({"caminho": path, "tipo": "trecho do texto cifrado"})
        else:
            textos.append(("texto", obj))
        for origem, texto in textos:
            for term in TEXT_TERMS:
                if term.lower() in texto.lower():
                    hits.append({"caminho": path, "termo": term, "origem": origem})
            if texto.startswith("PISTIS:") or texto.startswith("pistis-cas://"):
                revealed.append({"caminho": path, "valor": texto})


def p01(ctx):
    reg = registro("P01", "confidencialidade", "Objetos e metadados das transações de A01 "
                   "inspecionados em busca dos valores da avaliação.", "Confidencialidade do Tomador",
                   "RNF03, RNF08", "nenhum valor da avaliação on-chain (a classe aparece no "
                   "CredentialType por decisão de projeto)")
    a = ctx["A01"]
    env, reg_a01 = a["env"], a["registro"]
    recs = [r for r in env.setup + reg_a01["transacoes"] if r and r.get("hash")]
    txs, objetos, ids = [], [], set()
    for r in recs:
        tx = L.rpc("tx", transaction=r["hash"])
        txs.append({"hash": r["hash"], "tx": {k: v for k, v in tx.items() if k != "meta"},
                    "meta": tx.get("meta")})
        for n in (tx.get("meta") or {}).get("AffectedNodes", []):
            for kind in ("CreatedNode", "ModifiedNode", "DeletedNode"):
                if kind in n:
                    ids.add((n[kind]["LedgerIndex"], int(tx["ledger_index"])))
    for idx, lidx in sorted(ids):
        node = L.entry(idx, lidx)
        if node is not None:
            objetos.append({"index": idx, "ledger_index": lidx, "node": node})
    hits, revealed = [], []
    probe = a["ciphertext"].hex()[:32]
    _scan(txs, "transacoes", hits, revealed, probe)
    _scan(objetos, "objetos", hits, revealed, probe)
    revelados = sorted({r["valor"] for r in revealed})
    reg["evidencias"] = {
        "transacoes_inspecionadas": len(txs), "objetos_inspecionados": len(objetos),
        "termos_texto": TEXT_TERMS, "termos_numericos": sorted(NUMBER_TERMS),
        "ocorrencias": hits, "valores_legiveis_encontrados": revelados,
        "campos_varridos": "todos os campos das transações (inclusive Memos, URI, Data) e dos "
                           "objetos criados/modificados/excluídos, nos ledgers em que cada "
                           "transação foi validada; campos hexadecimais decodificados",
        "decisao_de_projeto": "o CredentialType PISTIS:CREDIT-ELIG:B:v1 expõe a classe B em "
                              "claro (Cap. 4, qua:visibilidade-tomador)",
    }
    reg["transacao_examinada"] = {"tipo": "varredura", "transacoes": len(txs), "objetos": len(objetos)}
    ok = not hits
    reg["obtido"] = (f"0 ocorrências em {len(txs)} transações e {len(objetos)} objetos; "
                     f"legíveis: {', '.join(revelados)}") if ok else f"{len(hits)} ocorrências"
    return finalizar(reg, ok)


def p02(ctx):
    reg = registro("P02", "confidencialidade", "Conta sem relação obtém pelo URI on-chain a "
                   "credencial cifrada e tenta lê-la.", "Confidencialidade do Tomador", "RNF07",
                   "falha ao decifrar (sem apresentação do titular)")
    a = ctx["A01"]
    env, t = a["env"], a["tomador"]
    node, cidx, _ = L.credential_entry(t.address, env.emissor.address, text_hex(A.CRED_B))
    uri = A.decode_hex(node["URI"])
    cipher = a["store"].get(uri)
    terceiro = Identity.generate()
    tentativas = {}
    for nome, ident in (("conta_sem_relacao", terceiro), ("loan_broker_sem_VP", a["ids"][2])):
        try:
            decrypt_from_holder(cipher, ident.signing_key)
            tentativas[nome] = "decifrou (falha de confidencialidade)"
        except CryptoError:
            tentativas[nome] = "CryptoError: não decifrou"
    texto_cifrado = cipher.decode("latin-1")
    reg["evidencias"] = {"credential_index": cidx, "URI_lido_do_ledger": uri,
                         "bytes_cifrados": len(cipher), "tentativas": tentativas,
                         "termos_no_texto_cifrado": [t_ for t_ in TEXT_TERMS
                                                     if t_ in texto_cifrado],
                         "offline": ctx.get("unittest_offchain")}
    reg["transacao_examinada"] = {"tipo": "leitura RPC + armazenamento local simulado"}
    ok = all(v.startswith("CryptoError") for v in tentativas.values()) \
        and not reg["evidencias"]["termos_no_texto_cifrado"] \
        and (ctx.get("unittest_offchain") or {}).get("ok", False)
    reg["obtido"] = "não decifrou (terceiro e Loan Broker sem VP); testes offline ok" if ok else "ver evidências"
    reg["observacoes"].append("Resultado decorre da construção da cifra (SealedBox para o titular); "
                              "armazenamento local endereçado por conteúdo simula o IPFS.")
    return finalizar(reg, ok, parcial=True)


def p03(ctx):
    reg = registro("P03", "confidencialidade", "Loan Broker lê o conteúdo a partir de VP assinada "
                   "pelo Tomador e verifica a assinatura do Emissor pelo DID (simulado).",
                   "Confidencialidade do Tomador", "RNF07", "VP aceita; classe, limite e prazo lidos")
    a = ctx["A01"]
    env, t = a["env"], a["tomador"]
    issuer_id, borrower_id, broker_id = a["ids"]
    node, cidx, _ = L.credential_entry(t.address, env.emissor.address, text_hex(A.CRED_B))
    vc = decrypt_from_holder(a["store"].get(A.decode_hex(node["URI"])), borrower_id.signing_key)
    challenge = secrets.token_hex(16)
    vp = create_presentation(vc, borrower_id, challenge, broker_id.did)
    on_chain = {k: node.get(k) for k in ("Issuer", "Subject", "CredentialType", "Flags",
                                         "Expiration")}
    leitura = None
    try:
        # Credential buscada no ledger validado (existência, lsfAccepted, Expiration)
        leitura = verify_presentation_on_ledger(vp, a["registry"], challenge, broker_id.did,
                                                L.rpc)
        subject = leitura["credentialSubject"]
        lido = {k: subject.get(k) for k in ("riskClass", "recommendedLimit", "maxTermDays",
                                            "methodology")}
        resultado = "VP aceita"
    except Exception as exc:  # noqa: BLE001
        lido, resultado = None, f"VP rejeitada: {exc}"
    adulterada = create_presentation(vc, borrower_id, challenge, broker_id.did)
    adulterada["verifiableCredential"][0]["credentialSubject"]["riskClass"] = "A"
    try:
        verify_presentation_on_ledger(adulterada, a["registry"], challenge, broker_id.did,
                                      L.rpc)
        adult = "aceita (falha)"
    except Exception:  # noqa: BLE001
        adult = "rejeitada"
    reg["evidencias"] = {"credential_index": cidx, "correspondencia_on_chain": on_chain,
                         "ledger_validado_da_credential": (
                             {k: leitura[k] for k in ("ledger_index", "ledger_hash",
                                                      "close_time")} if leitura else None),
                         "resultado": resultado, "conteudo_lido_pelo_Loan_Broker": lido,
                         "VC_adulterada_riskClass_A": adult,
                         "offline": ctx.get("unittest_offchain")}
    reg["transacao_examinada"] = {"tipo": "verificação off-chain da VP"}
    ok = resultado == "VP aceita" and lido and lido["riskClass"] == "B" and adult == "rejeitada" \
        and (ctx.get("unittest_offchain") or {}).get("ok", False)
    reg["obtido"] = "VP aceita; classe B, limite e prazo lidos" if ok else resultado
    reg["observacoes"].append("DID resolvido de registro local simulado (não XLS-40); prova "
                              "Ed25519 simplificada (pistis-eddsa-json-sim).")
    return finalizar(reg, ok, parcial=True)


def rodar_unittest_offchain():
    proc = subprocess.run([sys.executable, "-m", "unittest", "tests.offchain.test_offchain", "-v"],
                          cwd=PROJECT_DIR, capture_output=True, text=True, encoding="utf-8")
    saida = (proc.stdout + proc.stderr).strip().splitlines()
    return {"comando": "python -m unittest tests.offchain.test_offchain -v",
            "returncode": proc.returncode, "ok": proc.returncode == 0, "saida": saida}


# --- registro de cenários -----------------------------------------------------------

CENARIOS = {
    "A01": a01, "A02": a02, "A03": a03, "A04": a04, "A05": a05, "A06": a06, "A07": a07,
    **{cid: cenario_c(cid) for cid in CONDICOES},
    "C08a": c08a, "C08b": c08b, "C09": c09, "C10": c10,
    **{f"BL-{cid}": cenario_bl(cid) for cid in CONDICOES},
    "X01": x01, "X02": x02,
    "P01": p01, "P02": p02, "P03": p03,
}
DEPENDENCIAS = {"A03": ["A01"], "P01": ["A01"], "P02": ["A01"], "P03": ["A01"]}


def executar(cid, ctx):
    inicio = datetime.now(timezone.utc).isoformat()
    ledger_ini = L.validated_ledger()["ledger_index"]
    try:
        reg = CENARIOS[cid](ctx)
    except Exception as exc:  # noqa: BLE001 - registra e segue
        reg = registro(cid, "erro", "", "", "", "")
        reg.update(status="erro", conforme=False, obtido=f"erro: {type(exc).__name__}: {exc}",
                   traceback=traceback.format_exc().splitlines()[-6:])
    reg["inicio_utc"] = inicio
    reg["ledgers"] = [ledger_ini, L.validated_ledger()["ledger_index"]]
    return reg
