"""Cenários A01–A07, C01–C10, linha de base (BL-C01–BL-C07), extras (X01, X02) e P01–P06.

Cada função recebe o contexto da execução e devolve um registro (dict). Para cada
rejeição há um controle pareado aceito: mesma transação (mesmo Vault, Loan Broker e
termos), com a condição examinada restaurada.

Camada off-chain (N05): o contexto traz o ``XrplDIDRegistry`` (DIDs no ledger, XLS-40)
e o armazenamento escolhido por ``PISTIS_STORE`` (``ipfs``: kubo; ``cas``: armazenamento
local endereçado por conteúdo, modo compatível). A01, A04 e P02–P06 usam os DIDs
on-chain; A04, P02 e P03 só ficam completos (não parciais) com ``PISTIS_STORE=ipfs``.
"""

import json
import secrets
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

from nacl.exceptions import CryptoError

from src.pistis.offchain import (
    DIDNotFound, DIDResolutionError, Identity, RpcLedger, XrplDIDRegistry,
    create_presentation, decrypt_from_holder,
)
from src.pistis.offchain.flow import (
    broker_check, ensure_did, ensure_issuer_did, holder_presentation, new_challenge,
    prepare_issuance, read_credential,
)
from src.pistis.offchain.storage import uri_hex
from src.pistis.offchain.vc import canonical, xrpl_expiration
from tests.cenarios import ambiente as A
from tests.cenarios import ledger as L
from tests.depositante.consult_policy import consult_policy
from tests.offchain.apoio import METHODOLOGY as METHODOLOGY_DOC, methodology_variant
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


# --- camada off-chain (N05): DID on-chain e armazenamento -----------------------------------

def _completo(ctx):
    """DID on-chain e documentos no IPFS real; com PISTIS_STORE=cas o armazenamento é simulado."""
    return ctx.get("modo_offchain") == "ipfs"


def _ident(ctx, conta):
    return Identity.from_seed(conta.seed, ctx["network"])


def _did(ctx, reg, conta, metodologia=None, rotulo=None):
    """Garante o DID da conta (com metodologia, para o Emissor) e registra o DIDSet."""
    ident = _ident(ctx, conta)
    if conta not in ctx["contas_did"]:  # antes do DIDSet: um envio incerto também é limpo
        ctx["contas_did"].append(conta)
    if metodologia is not None:
        out = ensure_issuer_did(ctx["registry"], ident, conta.wallet, metodologia)
    else:
        out = ensure_did(ctx["registry"], ident, conta.wallet)
    if out.get("hash"):
        log(reg, {"label": f"DIDSet ({rotulo or conta.papel})", "tx_type": "DIDSet",
                  "account": conta.address, "hash": out["hash"],
                  "ledger_index": out["ledger_index"], "result": out["result"],
                  "included": True, "validated": True, "fee_drops": out.get("fee_drops"),
                  "blob_bytes": out.get("blob_bytes")})
    reg["evidencias"].setdefault("dids", {})[rotulo or conta.papel] = {
        k: out.get(k) for k in ("did", "publicado", "uri", "uri_bytes", "sha256",
                                "document_bytes", "hash", "ledger_index", "methodology_uri",
                                "methodology_digest")}
    return ident, out


def _resumo_verificacao(v):
    """Trilha de auditoria da verificação do Loan Broker, sem os valores da avaliação."""
    if not v.get("aceita"):
        return v
    return {k: v[k] for k in ("aceita", "ledger_index", "ledger_hash", "close_time",
                              "credential_index", "did_emissor", "did_titular",
                              "metodologia", "metodologia_da_VC", "domain", "nota")} | {
        k: v[k] for k in ("conta_titular", "Counterparty", "politica_do_Vault", "clausulas")
        if v.get(k) is not None} | {
        "challenge": v["challenge"][:8] + "…",
        "classe_lida": v["credentialSubject"].get("riskClass")}


def _desafio_do_loan_broker():
    """O Loan Broker gera o desafio (uso único) e o entrega ao Tomador (revisão N05, ponto 8)."""
    return new_challenge()


def _vp_do_tomador(ctx, env, tomador, ident, challenge, store=None):
    """Tomador lê o URI da própria Credential no ledger e responde ao desafio do Loan Broker
    com a VP (domain = VaultID)."""
    node, _, _ = L.credential_entry(tomador.address, env.emissor.address, text_hex(A.CRED_B))
    vp, uri = holder_presentation(store or ctx["store"], node, ident, challenge, env.vault_id)
    return vp, uri


def _emitir_com_uri(ctx, reg, env, tomador, rotulo="Tomador"):
    """Emissor: DID + metodologia, VC cifrada no armazenamento e CredentialCreate com URI."""
    issuer_id, ed = _did(ctx, reg, env.emissor, metodologia=METHODOLOGY_DOC, rotulo="emissor")
    borrower_id = _ident(ctx, tomador)
    claims = {**CLAIMS, "methodology": ed["methodology_uri"]}
    emis = prepare_issuance(ctx["store"], issuer_id, borrower_id.did,
                            borrower_id.signing_key.verify_key, A.CRED_B, claims)
    r1 = log(reg, exigir(A.emitir(env.emissor, tomador, A.CRED_B,
                                  f"CredentialCreate ({rotulo}, com URI)",
                                  expiration=emis["fields"]["Expiration"],
                                  uri_hex=emis["fields"]["URI"])))
    log(reg, exigir(A.aceitar(tomador, env.emissor, A.CRED_B, f"CredentialAccept ({rotulo})")))
    _did(ctx, reg, tomador, rotulo="tomador")  # o Tomador publica o DID ao aceitar
    return issuer_id, borrower_id, ed, emis, r1


# --- A01–A07 -------------------------------------------------------------------------

def a01(ctx):
    reg = registro("A01", "autorizacao", "Fluxo de referência completo até LoanDelete: DIDs "
                   "on-chain (XLS-40), credencial do Tomador com URI do armazenamento e VP "
                   "verificada pelo Loan Broker antes do LoanSet.",
                   "Aplicação vinculante", "RF01 a RF06", "tesSUCCESS em todas as transações")
    env = A.montar("A01", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    issuer_id, borrower_id, ed, emis, r1 = _emitir_com_uri(ctx, reg, env, t)
    vc, uri = emis["vc"], emis["uri"]
    # Loan Broker: desafio; Tomador: VP pelo canal off-chain; Loan Broker verifica antes de
    # assinar, amarrando a VP ao LoanSet (Counterparty, par do domínio do Vault, cláusulas)
    challenge = _desafio_do_loan_broker()
    vp, uri_lido = _vp_do_tomador(ctx, env, t, borrower_id, challenge)
    proposta = A.loanset_tx(env, t)
    verif = broker_check(vp, ctx["registry"], challenge, env.vault_id, L.rpc,
                         counterparty=proposta["Counterparty"], check_vault_policy=True,
                         terms=proposta)
    if not verif["aceita"]:
        raise L.SetupError(f"VP rejeitada pelo Loan Broker: {verif['motivo']}")
    rec, ef, loan_id = A.originar_com_evidencia(env, t, "LoanSet (A01)")
    log(reg, rec)
    reg["transacao_examinada"] = rec
    reg["obtido"] = code(rec)
    loan_orig = ef.get("loan")
    log(reg, A.pagar(t, loan_id) if loan_id else None)
    loan_pago = A.loan_publico(loan_id) if loan_id else None
    log(reg, A.excluir(t, loan_id) if loan_id else None)
    reg["evidencias"].update({
        "efeitos_LoanSet": ef, "loan_apos_originacao": loan_orig, "loan_apos_LoanPay": loan_pago,
        "loan_existe_apos_LoanDelete": L.entry(loan_id) is not None if loan_id else None,
        "credencial_URI": uri, "credencial_URI_bytes": len(uri),
        "URI_lido_pelo_Tomador_no_ledger": uri_lido,
        "Expiration_igual_validUntil": emis["fields"]["Expiration"] == xrpl_expiration(vc),
        "CredentialCreate_hash": r1["hash"],
        "verificacao_do_Loan_Broker_antes_do_LoanSet": _resumo_verificacao(verif),
        "armazenamento": type(ctx["store"].store).__name__,
    })
    ok = all(r and r.get("result") == "tesSUCCESS" for r in reg["transacoes"]) \
        and all(r["result"] == "tesSUCCESS" for r in env.setup) and loan_orig \
        and loan_orig["CredentialIssuer"] == env.emissor.address \
        and loan_orig["CredentialType_texto"] == A.CRED_B \
        and reg["evidencias"]["loan_existe_apos_LoanDelete"] is False \
        and uri_lido == uri and reg["evidencias"]["Expiration_igual_validUntil"] \
        and verif["conta_titular"] == proposta["Counterparty"] == loan_orig["Borrower"] \
        and (verif["politica_do_Vault"]["par_que_o_Loan_registrara"]
             == {"Issuer": loan_orig["CredentialIssuer"],
                 "CredentialType": text_hex(loan_orig["CredentialType_texto"])})
    reg["evidencias"]["VP_amarrada_ao_LoanSet"] = {
        "titular_da_VP_igual_Counterparty": verif["conta_titular"] == proposta["Counterparty"],
        "par_previsto_pelo_Loan_Broker": verif["politica_do_Vault"]["par_que_o_Loan_registrara"],
        "par_gravado_no_Loan": {"Issuer": (loan_orig or {}).get("CredentialIssuer"),
                                "CredentialType": (loan_orig or {}).get("CredentialType_texto")},
        "clausulas": verif["clausulas"]}
    reg["obtido"] = "tesSUCCESS em todas" if ok else "ver transações"
    broker_id = _ident(ctx, env.broker)
    ctx["A01"] = {"env": env, "tomador": t, "loan_id": loan_id, "loanset": rec, "vc": vc,
                  "uri": uri, "ciphertext": emis["ciphertext"], "registry": ctx["registry"],
                  "store": ctx["store"], "ids": (issuer_id, borrower_id, broker_id),
                  "methodology_uri": ed["methodology_uri"], "registro": reg}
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
    completo = _completo(ctx)
    reg = registro("A04", "autorizacao", "Consulta somente leitura, a partir só do VaultID, por "
                   "conta sem relação com o Vault.", "Legibilidade da política", "RNF05",
                   "pares aceitos, DomainID das cotas, par de cada Loan, DIDs (XLS-40) e "
                   "metodologias dos Emissores reconstituídos")
    env = A.montar("A04", n_emissores=2, extras=("tomador1", "tomador2", "conta_sem_relacao"),
                   pares_tomador=lambda es: [(es[0], A.CRED_B), (es[1], A.CRED_A)])
    reg["ambiente"] = env.resumo()
    e1, e2 = env.emissores
    t1, t2 = env.extras["tomador1"], env.extras["tomador2"]
    metodologias = {e1.address: methodology_variant("Emissor 1", "3.0"),
                    e2.address: methodology_variant("Emissor 2", "2026.1")}
    publicados = {}
    for i, e in enumerate((e1, e2), 1):
        _, out = _did(ctx, reg, e, metodologia=metodologias[e.address], rotulo=f"emissor{i}")
        publicados[e.address] = out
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
    # registro só de leitura, com outra instância do armazenamento (nada vem da execução)
    resultado = consult_policy(env.vault_id, ctx["registry_leitura"])
    reg["evidencias"]["consulta"] = resultado
    reg["evidencias"]["conta_que_consulta"] = {"address": consulente.address,
                                               "objetos_no_ledger": objetos_consulente,
                                               "transacoes_assinadas": 0}
    esperado_tom = {(e1.address, A.CRED_B), (e2.address, A.CRED_A), (e2.address, A.CRED_B)}
    pol = resultado["politica_tomadores"] or {}
    dep = resultado["politica_depositantes"] or {}
    emp = {e["LoanID"]: (e["CredentialIssuer"], e["CredentialType"]) for e in resultado["emprestimos"]}
    hist = {e["hash"] for e in resultado["historico"]}
    dids = {d["Issuer"]: d for d in resultado["dids_e_metodologias"]["emissores"]}
    checks = {
        "pares_tomadores": {(p["Issuer"], p["CredentialType"]) for p in pol.get("pares_aceitos", [])}
        == esperado_tom,
        "classes_legiveis": sorted({p["classe"] for p in pol.get("pares_aceitos", [])}) == ["A", "B"],
        "DomainID_das_cotas_e_pares_depositantes": dep.get("DomainID") == env.depositor_domain_id
        and [(p["Issuer"], p["CredentialType"]) for p in dep.get("pares_aceitos", [])]
        == [(e1.address, A.CRED_DEPOSITANTE)],
        "par_de_cada_loan": emp == {l1: (e1.address, A.CRED_B), l2: (e2.address, A.CRED_A)},
        "historico_com_edicao_e_revogacao": {edit["hash"], rev["hash"]} <= hist,
        "dids_resolvidos_no_ledger": set(dids) == {e1.address, e2.address}
        and all(d["resolvido"] and d.get("objeto_DID") for d in dids.values()),
        "documentos_DID_conferem_com_o_Data": all(
            dids.get(a, {}).get("sha256") == publicados[a]["sha256"] for a in publicados),
        "metodologias_recuperadas_e_conferidas": all(
            dids.get(a, {}).get("metodologia") == publicados[a]["methodology_uri"]
            and dids[a].get("metodologia_digest_conferido") is True
            and dids[a].get("metodologia_documento") == metodologias[a] for a in publicados),
        "conta_sem_relacao_sem_objetos": objetos_consulente == [],
    }
    reg["evidencias"]["verificacoes"] = checks
    reg["evidencias"]["fonte_dos_DIDs"] = resultado["dids_e_metodologias"]["fonte"]
    if not completo:
        reg["observacoes"].append("PISTIS_STORE=cas: DIDs on-chain, mas documentos DID e "
                                  "metodologias no armazenamento local simulado (parcial).")
    reg["transacao_examinada"] = {"tipo": "consulta RPC somente leitura",
                                  "ledger_index": L.validated_ledger()["ledger_index"]}
    ok = all(checks.values())
    reg["obtido"] = ("consulta reconstituiu a política, os DIDs e as metodologias" if ok
                     else "falhou")
    return finalizar(reg, ok, parcial=not completo)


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


# --- P01–P06 ---------------------------------------------------------------------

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
            if texto.startswith(("PISTIS:", "pistis-cas://", "ipfs://")):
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
    completo = _completo(ctx)
    reg = registro("P02", "confidencialidade", "Conta sem relação obtém pelo URI on-chain a "
                   "credencial cifrada no armazenamento e tenta lê-la.",
                   "Confidencialidade do Tomador", "RNF07",
                   "falha ao decifrar (sem apresentação do titular)")
    a = ctx["A01"]
    env, t = a["env"], a["tomador"]
    node, cidx, _ = L.credential_entry(t.address, env.emissor.address, text_hex(A.CRED_B))
    uri = A.decode_hex(node["URI"])
    leitura = ctx["store_leitura"]  # outra instância: só o URI do ledger e o armazenamento
    cipher = leitura.get(uri)
    integridade = (leitura.verify(uri, cipher) if hasattr(leitura, "verify")
                   else "conferida no get (sha256 do URI)")
    terceiro = Identity.generate(ctx["network"])
    tentativas = {}
    for nome, ident in (("conta_sem_relacao", terceiro), ("loan_broker_sem_VP", a["ids"][2])):
        try:
            decrypt_from_holder(cipher, ident.signing_key)
            tentativas[nome] = "decifrou (falha de confidencialidade)"
        except CryptoError:
            tentativas[nome] = "CryptoError: não decifrou"
    texto_cifrado = cipher.decode("latin-1")
    reg["evidencias"] = {"credential_index": cidx, "URI_lido_do_ledger": uri,
                         "armazenamento": type(leitura).__name__,
                         "integridade_do_conteudo": integridade,
                         "bytes_cifrados": len(cipher), "tentativas": tentativas,
                         "termos_no_texto_cifrado": [t_ for t_ in TEXT_TERMS
                                                     if t_ in texto_cifrado],
                         "offline": ctx.get("unittest_offchain")}
    reg["transacao_examinada"] = {"tipo": f"leitura RPC + {type(leitura).__name__}"}
    ok = all(v.startswith("CryptoError") for v in tentativas.values()) \
        and not reg["evidencias"]["termos_no_texto_cifrado"] and integridade is not False \
        and (ctx.get("unittest_offchain") or {}).get("ok", False)
    reg["obtido"] = "não decifrou (terceiro e Loan Broker sem VP); testes offline ok" if ok else "ver evidências"
    reg["observacoes"].append(
        "Resultado decorre da construção da cifra (SealedBox para o titular). "
        + ("Texto cifrado obtido do IPFS (kubo offline) pelo URI on-chain." if completo else
           "PISTIS_STORE=cas: armazenamento local endereçado por conteúdo simula o IPFS."))
    return finalizar(reg, ok, parcial=not completo)


def p03(ctx):
    completo = _completo(ctx)
    reg = registro("P03", "confidencialidade", "Loan Broker lê o conteúdo a partir de VP assinada "
                   "pelo Tomador (domain = VaultID) e verifica a assinatura do Emissor pelo DID "
                   "on-chain (XLS-40).", "Confidencialidade do Tomador", "RNF07",
                   "VP aceita; classe, limite e prazo lidos")
    a = ctx["A01"]
    env, t = a["env"], a["tomador"]
    issuer_id, borrower_id, broker_id = a["ids"]
    node, cidx, _ = L.credential_entry(t.address, env.emissor.address, text_hex(A.CRED_B))
    vc, uri = read_credential(ctx["store_leitura"], node, borrower_id)
    registry = ctx["registry_leitura"]
    domain = env.vault_id
    challenge = new_challenge()
    vp = create_presentation(vc, borrower_id, challenge, domain)
    on_chain = {k: node.get(k) for k in ("Issuer", "Subject", "CredentialType", "Flags",
                                         "Expiration")}
    v = broker_check(vp, registry, challenge, domain, L.rpc)
    if v["aceita"]:
        subject = v["credentialSubject"]
        lido = {k: subject.get(k) for k in ("riskClass", "recommendedLimit", "maxTermDays",
                                            "methodology")}
        resultado = "VP aceita"
    else:
        lido, resultado = None, f"VP rejeitada: {v['motivo']}"
    negativos = {}
    adulterada = create_presentation(vc, borrower_id, challenge, domain)
    adulterada["verifiableCredential"][0]["credentialSubject"]["riskClass"] = "A"
    negativos["VC_adulterada_riskClass_A"] = broker_check(adulterada, registry, challenge,
                                                          domain, L.rpc)
    outro_vault = create_presentation(vc, borrower_id, challenge, "0" * 63 + "1")
    negativos["VP_para_outro_VaultID"] = broker_check(outro_vault, registry, challenge, domain,
                                                      L.rpc)
    negativos["VP_com_outro_challenge"] = broker_check(
        create_presentation(vc, borrower_id, new_challenge(), domain), registry, challenge,
        domain, L.rpc)
    rejeitadas = {k: (not r["aceita"]) for k, r in negativos.items()}
    reg["evidencias"] = {"credential_index": cidx, "correspondencia_on_chain": on_chain,
                         "URI_da_credencial": uri,
                         "verificacao_do_Loan_Broker": _resumo_verificacao(v),
                         "resultado": resultado, "conteudo_lido_pelo_Loan_Broker": lido,
                         "negativos": {k: r.get("motivo") or "aceita (falha)"
                                       for k, r in negativos.items()},
                         "negativos_rejeitados": rejeitadas,
                         "offline": ctx.get("unittest_offchain")}
    reg["transacao_examinada"] = {"tipo": "verificação off-chain da VP",
                                  "ledger_index": v.get("ledger_index")}
    ok = resultado == "VP aceita" and lido and lido["riskClass"] == "B" \
        and all(rejeitadas.values()) and (ctx.get("unittest_offchain") or {}).get("ok", False)
    reg["obtido"] = "VP aceita; classe B, limite e prazo lidos" if ok else resultado
    reg["observacoes"].append(
        "DIDs do Emissor e do Tomador e a Credential lidos no mesmo ledger validado "
        f"({v.get('ledger_index')}); prova Ed25519 simplificada (pistis-eddsa-json-sim)."
        + ("" if completo else " PISTIS_STORE=cas: documentos no armazenamento simulado."))
    return finalizar(reg, ok, parcial=not completo)


def _sem_envio(tx, wallet, label):
    raise RuntimeError("registro somente de leitura")


def p04(ctx):
    reg = registro("P04", "identidade", "Documento DID do Emissor adulterado no armazenamento "
                   "(espelho que devolve outros bytes; URI on-chain trocado sem atualizar o "
                   "Data).", "Integridade do DID", "RNF03, RNF05",
                   "resolução falha pelo Data (DIDIntegrityError) nas duas adulterações")
    emissor = A.nova_conta("emissor")
    A.financiar([emissor], reg["transacoes"])
    ident, out = _did(ctx, reg, emissor, metodologia=METHODOLOGY_DOC, rotulo="emissor")
    leitura = ctx["registry_leitura"]
    original = leitura.resolve(ident.did)
    atacante = Identity.generate(ctx["network"])
    adulterado = json.loads(json.dumps(original))
    adulterado["verificationMethod"][0]["publicKeyMultibase"] = \
        atacante.did_document()["verificationMethod"][0]["publicKeyMultibase"]
    dados = canonical(adulterado)

    def tentar(registry):
        try:
            registry.resolve(ident.did)
            return {"resultado": "resolveu (falha)", "erro": None}
        except DIDResolutionError as exc:
            return {"resultado": "rejeitado", "erro": type(exc).__name__, "mensagem": str(exc),
                    "pelo_Data": "não confere com o Data" in str(exc)}

    # (a) espelho/gateway que devolve outros bytes para o mesmo URI (sem conferir o CID)
    class EspelhoAdulterado:
        def get(self, uri, max_bytes=None):
            if uri == out["uri"]:
                return dados
            return ctx["store_leitura"].get(uri, max_bytes=max_bytes)

    espelho = XrplDIDRegistry(RpcLedger(L.rpc, _sem_envio), EspelhoAdulterado(), ctx["network"])
    caso_a = tentar(espelho)
    # (b) URI on-chain trocado para o CID do documento adulterado, Data inalterado
    uri_adult = ctx["store"].put(dados)
    rec = log(reg, exigir(L.send({"TransactionType": "DIDSet", "URI": uri_hex(uri_adult)},
                                 emissor.wallet, "DIDSet (só URI -> documento adulterado)")))
    node = L.rpc("ledger_entry", did=emissor.address, ledger_index="validated").get("node") or {}
    caso_b = tentar(leitura)
    caso_b["armazenamento_aceita_o_conteudo_pelo_CID"] = \
        ctx["store_leitura"].get(uri_adult) == dados
    caso_b["objeto_DID"] = {"URI": A.decode_hex(node.get("URI")), "Data": node.get("Data"),
                            "Data_igual_ao_original": (node.get("Data") or "").lower()
                            == out["sha256"]}
    # controle: DIDSet restaura o URI original (Data já é o do documento original)
    ctrl = log(reg, exigir(L.send({"TransactionType": "DIDSet", "URI": uri_hex(out["uri"])},
                                  emissor.wallet, "DIDSet (controle: URI original)")))
    try:
        restaurado = leitura.resolve(ident.did) == original
    except DIDResolutionError:
        restaurado = False
    reg["evidencias"].update({
        "did": ident.did, "uri_original": out["uri"], "uri_adulterado": uri_adult,
        "adulteracao": "chave Ed25519 de assertionMethod trocada pela de um atacante",
        "a_espelho_devolve_outros_bytes": caso_a, "b_URI_trocado_sem_Data": caso_b,
        "controle_resolve_documento_original": restaurado,
        "nota": "com IpfsStore o CID também barra (a); o Data é a barreira que independe do "
                "armazenamento (vale para espelhos/gateways que não conferem o CID) e a única "
                "em (b), em que o conteúdo confere com o novo CID. (b) modela a atualização "
                "inconsistente do URI pela própria conta (só ela envia DIDSet); quem controla "
                "a chave da conta atualiza URI e Data juntos, e o Data não protege contra isso",
    })
    reg["transacao_examinada"] = rec
    reg["controle"] = {"descricao": "DIDSet com o URI original; o documento volta a resolver",
                       "transacao": ctrl, "esperado": "resolve", "obtido":
                       "resolve" if restaurado else "não resolve", "conforme": restaurado}
    ok = all(c["erro"] == "DIDIntegrityError" and c["pelo_Data"] for c in (caso_a, caso_b)) \
        and caso_b["armazenamento_aceita_o_conteudo_pelo_CID"] \
        and caso_b["objeto_DID"]["Data_igual_ao_original"] and restaurado
    reg["obtido"] = ("DIDIntegrityError (Data) nas duas adulterações" if ok else
                     f"(a) {caso_a.get('erro')} / (b) {caso_b.get('erro')}")
    return finalizar(reg, ok)


def p05(ctx):
    reg = registro("P05", "identidade", "DID do Emissor apagado (DIDDelete) depois da emissão; "
                   "Tomador apresenta VP ao Loan Broker e o LoanSet é submetido.",
                   "Dependência do DID", "RF06, RNF05",
                   "VP rejeitada pelo Loan Broker; LoanSet tesSUCCESS (achado: o PistisLending "
                   "não consulta DIDs)")
    env = A.montar("P05", extras=("tomador",))
    reg["ambiente"] = env.resumo()
    t = env.extras["tomador"]
    issuer_id, borrower_id, ed, emis, _ = _emitir_com_uri(ctx, reg, env, t)
    leitura = ctx["registry_leitura"]
    challenge = _desafio_do_loan_broker()
    vp, _ = _vp_do_tomador(ctx, env, t, borrower_id, challenge)
    antes = broker_check(vp, leitura, challenge, env.vault_id, L.rpc)
    dele = ctx["registry"].deactivate(env.emissor.wallet)
    log(reg, {"label": "DIDDelete (Emissor)", "tx_type": "DIDDelete",
              "account": env.emissor.address, "hash": dele["hash"],
              "ledger_index": dele["ledger_index"], "result": dele["result"], "included": True,
              "validated": True, "fee_drops": dele.get("fee_drops")})
    try:
        leitura.resolve(issuer_id.did)
        resolucao = "resolveu (falha)"
    except DIDNotFound as exc:
        resolucao = f"DIDNotFound: {exc}"
    challenge2 = _desafio_do_loan_broker()
    vp2, _ = _vp_do_tomador(ctx, env, t, borrower_id, challenge2)
    depois = broker_check(vp2, leitura, challenge2, env.vault_id, L.rpc)
    # o Loan Broker que ignorasse a verificação ainda conseguiria originar
    rec, ef, loan_id = A.originar_com_evidencia(env, t, "LoanSet (P05, DID do Emissor apagado)")
    log(reg, rec)
    loan = ef.get("loan") or {}
    reg["evidencias"].update({
        "verificacao_antes_do_DIDDelete": _resumo_verificacao(antes),
        "DIDDelete": dele, "resolucao_apos_DIDDelete": resolucao,
        "verificacao_apos_DIDDelete": depois,
        "LoanSet": {"resultado": code(rec), "hash": rec.get("hash"),
                    "ledger_index": rec.get("ledger_index"), "loan": loan},
        "credencial_ainda_valida_no_ledger": bool(A.credenciais_de(t)),
    })
    reg["achados"] = [
        "O LoanSet com VaultID foi aceito (tesSUCCESS) com o DID do Emissor apagado: o "
        "PistisLending exige a Credential (XLS-70) do par do domínio, não o DID (XLS-40). "
        "A dependência do DID é da verificação off-chain do Loan Broker (underwriting); um "
        "Loan Broker que a pule origina normalmente. Revogar a atestação exige "
        "CredentialDelete, não DIDDelete."]
    reg["observacoes"].extend(reg["achados"])
    reg["transacao_examinada"] = rec
    reg["controle"] = {"descricao": "mesma credencial e VP verificadas antes do DIDDelete",
                       "esperado": "VP aceita", "obtido": "VP aceita" if antes["aceita"]
                       else f"VP rejeitada: {antes.get('motivo')}", "conforme": antes["aceita"]}
    ok = antes["aceita"] and not depois["aceita"] and resolucao.startswith("DIDNotFound") \
        and rec.get("result") == "tesSUCCESS" and loan.get("CredentialIssuer") == env.emissor.address
    reg["obtido"] = (f"VP rejeitada ({depois.get('causa')}); LoanSet {code(rec)}"
                     if not depois["aceita"] else f"VP aceita (falha); LoanSet {code(rec)}")
    return finalizar(reg, ok)


def p06(ctx):
    reg = registro("P06", "identidade", "Outra conta apresenta a VC do Tomador de A01 numa VP "
                   "própria (e numa VP em nome do Tomador assinada com a própria chave).",
                   "Vínculo titular-VP", "RNF07", "VP rejeitada nos dois casos")
    a = ctx["A01"]
    env, t = a["env"], a["tomador"]
    _, borrower_id, _ = a["ids"]
    node, _, _ = L.credential_entry(t.address, env.emissor.address, text_hex(A.CRED_B))
    vc, _ = read_credential(ctx["store_leitura"], node, borrower_id)  # VC vazada pelo titular
    outra = A.nova_conta("outra_conta")
    A.financiar([outra], reg["transacoes"])
    outra_id, _ = _did(ctx, reg, outra, rotulo="outra_conta")
    leitura, domain = ctx["registry_leitura"], env.vault_id

    def tentar(holder):
        ch = new_challenge()
        return broker_check(create_presentation(vc, holder, ch, domain), leitura, ch, domain,
                            L.rpc)
    propria = tentar(outra_id)
    impostor = Identity(borrower_id.account, outra_id.signing_key, ctx["network"])
    em_nome = tentar(impostor)
    controle = tentar(borrower_id)
    reg["evidencias"].update({
        "conta_que_apresenta": outra.address, "titular_da_VC": t.address,
        "a_VP_da_outra_conta_com_a_VC": propria,
        "b_VP_em_nome_do_Tomador_assinada_pela_outra_conta": em_nome,
        "controle_VP_do_Tomador": _resumo_verificacao(controle),
    })
    reg["transacao_examinada"] = {"tipo": "verificação off-chain da VP",
                                  "ledger_index": controle.get("ledger_index")}
    reg["controle"] = {"descricao": "a mesma VC numa VP do próprio Tomador", "esperado":
                       "VP aceita", "obtido": "VP aceita" if controle["aceita"] else
                       f"VP rejeitada: {controle.get('motivo')}", "conforme": controle["aceita"]}
    ok = not propria["aceita"] and "titular da VP difere" in propria.get("motivo", "") \
        and not em_nome["aceita"] and "assinatura inválida" in em_nome.get("motivo", "") \
        and controle["aceita"]
    reg["obtido"] = "VP rejeitada nos dois casos" if ok else "ver evidências"
    return finalizar(reg, ok)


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
    "P01": p01, "P02": p02, "P03": p03, "P04": p04, "P05": p05, "P06": p06,
}
DEPENDENCIAS = {"A03": ["A01"], "P01": ["A01"], "P02": ["A01"], "P03": ["A01"],
                "P06": ["A01"]}


# N09: cenários que não usam Vault/LoanBroker/Loan (rodam sem LendingProtocol, ex.: testnet)
SEM_LENDING = {"P04"}
# Revisão N09, ponto 11: cenários que rodam sem a extensão PistisLending (devnet): a linha de
# base (Vault sem BorrowerDomainID, LoanSet sem VaultID) e o P04. Os demais usam
# BorrowerDomainID/VaultID/CredentialIssuer e saem ``nao_aplicavel`` sem a extensão.
SEM_EXTENSAO = SEM_LENDING | {f"BL-{cid}" for cid in CONDICOES}


def nao_aplicavel(cid, motivo):
    reg = registro(cid, "nao_aplicavel", "", "", "", "")
    reg.update(status="nao_aplicavel", conforme=None, obtido=motivo)
    return reg


def executar(cid, ctx):
    inicio = datetime.now(timezone.utc).isoformat()
    ledger_ini = L.validated_ledger()["ledger_index"]
    if ctx.get("lending") is False and cid not in SEM_LENDING:
        reg = nao_aplicavel(cid, "NAO_APLICAVEL: LendingProtocol (XLS-66) inativo na rede do "
                                 "perfil; o cenário usa Vault/LoanBroker/LoanSet")
        reg.update(inicio_utc=inicio, ledgers=[ledger_ini, ledger_ini])
        return reg
    if ctx.get("pistis_lending") is False and cid not in SEM_EXTENSAO:
        reg = nao_aplicavel(cid, "NAO_APLICAVEL: amendment PistisLending ausente na rede do "
                                 "perfil; o cenário usa BorrowerDomainID/VaultID no LoanSet")
        reg.update(inicio_utc=inicio, ledgers=[ledger_ini, ledger_ini])
        return reg
    try:
        reg = CENARIOS[cid](ctx)
    except Exception as exc:  # noqa: BLE001 - registra e segue
        reg = registro(cid, "erro", "", "", "", "")
        reg.update(status="erro", conforme=False, obtido=f"erro: {type(exc).__name__}: {exc}",
                   traceback=traceback.format_exc().splitlines()[-6:])
    reg["inicio_utc"] = inicio
    reg["ledgers"] = [ledger_ini, L.validated_ledger()["ledger_index"]]
    return reg
