"""Consulta do Depositante (Cap. 4, sec:consulta-depositante), somente leitura.

A partir apenas do VaultID, reconstitui com chamadas RPC públicas:
1. o Vault, seu proprietário e o domínio de Tomadores (BorrowerDomainID);
2. o domínio de Depositantes (DomainID das cotas, no MPTokenIssuance) e os pares
   aceitos de cada domínio, com o proprietário e a classe lida do tipo;
3. DIDs dos Emissores e metodologias -- SOMENTE pelo registro local simulado da
   camada off-chain (src/pistis/offchain); esta etapa ainda não vem do ledger
   (o amendment DID (XLS-40) está habilitado no nó local desde a N01, mas a
   integração dos DIDs on-chain é das tarefas N04/N05);
4. os empréstimos do(s) LoanBroker(s) do Vault, com o par registrado em cada um
   (CredentialIssuer/CredentialType);
5. o histórico (account_tx) de PermissionedDomainSet/Delete dos proprietários
   dos domínios, de CredentialDelete dos Emissores e de LoanManage do Loan Broker.

Nenhuma transação é assinada; a conta que consulta não precisa ter relação com o Vault.
"""

import json

from tests.utils.common import load_state, logged_operation, rpc

VAULT_ID = None
DID_REGISTRY = None  # caminho do registro DID local (camada simulada), opcional
LEDGER_INDEX = "validated"
HISTORY_TYPES = {"PermissionedDomainSet", "PermissionedDomainDelete",
                 "CredentialDelete", "LoanManage"}


def _hex_text(value):
    try:
        return bytes.fromhex(value).decode("utf-8")
    except (TypeError, ValueError):
        return None


def _entry(index, ledger_index):
    return rpc("ledger_entry", index=index, ledger_index=ledger_index).get("node")


def _objects(account, ledger_index):
    objects, marker = [], None
    while True:
        params = {"account": account, "ledger_index": ledger_index, "limit": 400}
        if marker:
            params["marker"] = marker
        result = rpc("account_objects", **params)
        objects.extend(result.get("account_objects", []))
        marker = result.get("marker")
        if not marker:
            return objects


def _history(account):
    events, marker = [], None
    while True:
        params = {"account": account, "ledger_index_min": -1, "ledger_index_max": -1,
                  "limit": 200, "forward": True}
        if marker:
            params["marker"] = marker
        result = rpc("account_tx", **params)
        for item in result.get("transactions", []):
            tx = item.get("tx_json") or item.get("tx") or {}
            if tx.get("TransactionType") in HISTORY_TYPES and tx.get("Account") == account:
                events.append({
                    "TransactionType": tx["TransactionType"], "Account": account,
                    "hash": item.get("hash") or tx.get("hash"),
                    "ledger_index": item.get("ledger_index") or tx.get("ledger_index"),
                    "result": (item.get("meta") or {}).get("TransactionResult"),
                    "DomainID": tx.get("DomainID") or _created_domain(item.get("meta")),
                    "Subject": tx.get("Subject"),
                    "CredentialType": _hex_text(tx.get("CredentialType")),
                    "LoanID": tx.get("LoanID"),
                    "AcceptedCredentials": _pairs(tx.get("AcceptedCredentials") or []),
                })
        marker = result.get("marker")
        if not marker:
            return events


def _created_domain(meta):
    for node in (meta or {}).get("AffectedNodes", []):
        created = node.get("CreatedNode", {})
        if created.get("LedgerEntryType") == "PermissionedDomain":
            return created["LedgerIndex"]
    return None


def _pairs(accepted):
    pairs = []
    for item in accepted:
        credential_type = _hex_text(item["Credential"]["CredentialType"])
        parts = (credential_type or "").split(":")
        pairs.append({
            "Issuer": item["Credential"]["Issuer"],
            "CredentialType": credential_type,
            "classe": parts[2] if len(parts) == 4 and parts[1] == "CREDIT-ELIG" else None,
        })
    return pairs


def _domain(domain_id, ledger_index):
    if not domain_id:
        return None
    node = _entry(domain_id, ledger_index)
    if node is None:
        return {"DomainID": domain_id, "existe": False}
    return {"DomainID": domain_id, "existe": True, "Owner": node["Owner"],
            "pares_aceitos": _pairs(node["AcceptedCredentials"])}


def _dids(issuers, registry_path):
    if not registry_path:
        return {"fonte": "não consultado (sem registro DID)", "emissores": []}
    from src.pistis.offchain import LocalDIDRegistry, did_for
    registry = LocalDIDRegistry(registry_path)
    out = []
    for issuer in issuers:
        did = did_for(issuer)
        try:
            document = registry.resolve(did)
        except KeyError:
            out.append({"Issuer": issuer, "did": did, "resolvido": False})
            continue
        services = [s["serviceEndpoint"] for s in document.get("service", [])
                    if s.get("type") in ("CreditMethodology", "PistisCreditMethodology")]
        out.append({"Issuer": issuer, "did": did, "resolvido": True,
                    "assertionMethod": document.get("assertionMethod"),
                    "metodologia": services[0] if services else None})
    return {"fonte": "registro DID local simulado (T05); não é objeto DID XLS-40 no ledger",
            "emissores": out}


def consult_policy(vault_id, did_registry=None, ledger_index=LEDGER_INDEX):
    vault = _entry(vault_id, ledger_index)
    if vault is None:
        raise ValueError(f"Vault não encontrado: {vault_id}")
    shares = rpc("ledger_entry", mpt_issuance=vault["ShareMPTID"],
                 ledger_index=ledger_index).get("node") or {}
    borrower_domain = _domain(vault.get("BorrowerDomainID"), ledger_index)
    depositor_domain = _domain(shares.get("DomainID"), ledger_index)

    brokers = [o for o in _objects(vault["Owner"], ledger_index)
               if o.get("LedgerEntryType") == "LoanBroker" and o.get("VaultID") == vault_id]
    loans = []
    for broker in brokers:
        for obj in _objects(broker["Account"], ledger_index):
            if obj.get("LedgerEntryType") == "Loan" and obj.get("LoanBrokerID") == broker["index"]:
                loans.append({
                    "LoanID": obj["index"], "LoanBrokerID": broker["index"],
                    "Borrower": obj.get("Borrower"), "LoanSequence": obj.get("LoanSequence"),
                    "PrincipalOutstanding": obj.get("PrincipalOutstanding"),
                    "CredentialIssuer": obj.get("CredentialIssuer"),
                    "CredentialType": _hex_text(obj.get("CredentialType")),
                })

    issuers = sorted({p["Issuer"] for d in (borrower_domain, depositor_domain)
                      if d and d.get("existe") for p in d["pares_aceitos"]})
    owners = sorted({d["Owner"] for d in (borrower_domain, depositor_domain)
                     if d and d.get("existe")} | {vault["Owner"]})
    history = []
    for account in sorted(set(owners) | set(issuers)):
        history.extend(_history(account))
    history.sort(key=lambda e: (e["ledger_index"] or 0))

    return {
        "vault": {"VaultID": vault_id, "Owner": vault["Owner"],
                  "privado": bool(vault.get("Flags", 0) & 0x00010000),
                  "BorrowerDomainID": vault.get("BorrowerDomainID"),
                  "AssetsTotal": vault.get("AssetsTotal"),
                  "AssetsAvailable": vault.get("AssetsAvailable"),
                  "ShareMPTID": vault["ShareMPTID"]},
        "politica_tomadores": borrower_domain,
        "politica_depositantes": depositor_domain,
        "dids_e_metodologias": _dids(issuers, did_registry),
        "loan_brokers": [{"LoanBrokerID": b["index"], "Owner": b["Owner"],
                          "CoverAvailable": b.get("CoverAvailable"),
                          "DebtTotal": b.get("DebtTotal", "0")} for b in brokers],
        "emprestimos": loans,
        "historico": history,
    }


@logged_operation("depositante", "consult_policy")
def main():
    result = consult_policy(VAULT_ID or load_state()["vault_id"], DID_REGISTRY)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
