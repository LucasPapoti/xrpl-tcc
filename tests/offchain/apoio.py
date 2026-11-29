"""Utilitários de teste da camada off-chain (N05): metodologia fictícia e controle de pins.

Movidos de ``tests/offchain/test_did_xrpl.py`` (nota 16 da revisão da N04) porque a
bateria (``tests/cenarios``) e as medições também os usam.
"""

# ``type`` do documento de metodologia (conteúdo) é distinto do tipo do *serviço* no DID
# (``CreditMethodology``); os dois são tipos do projeto, fora do DID Spec Registries do W3C.
METHODOLOGY = {
    "type": "PistisCreditMethodology", "version": "1.0", "issuer": "Emissor fictício (PoC)",
    "aviso": "Documento fictício para a prova de conceito; não é metodologia real.",
    "classes": {
        "A": "Risco baixo: alavancagem moderada, histórico sem atraso em 24 meses, "
             "KYB/AML regular. Limite até 20 % do patrimônio líquido, prazo até 360 dias.",
        "B": "Risco médio: histórico com atrasos curtos já regularizados, KYB/AML regular. "
             "Limite até 10 % do patrimônio líquido, prazo até 180 dias.",
    },
    "reavaliacao": "A credencial expira em 180 dias; nova avaliação é exigida.",
}


def methodology_variant(name, version="1.0"):
    """Metodologia fictícia de outro Emissor (conteúdo e CID distintos)."""
    return {**METHODOLOGY, "issuer": f"{name} (fictício, PoC)", "version": version}


class TrackingStore:
    """Loja que registra os pins novos (para desfazê-los) e não mexe nos anteriores.

    Com ``IpfsStore``, antes do ``put`` calcula o CID (``only-hash``) e só anota o URI
    se ele ainda não estava fixado; ``cleanup`` desfixa só esses. Com outra loja (o
    ``ContentStore`` do modo ``PISTIS_STORE=cas``), apenas repassa as chamadas.
    """

    def __init__(self, store):
        self.store = store
        self.created = []
        self.tracks = hasattr(store, "is_pinned") and hasattr(store, "_add")

    def put(self, data):
        already = True
        if self.tracks:
            cid = self.store._add(bytes(data), {"only-hash": "true", "pin": "false"})
            already = self.store.is_pinned("ipfs://" + cid)
        uri = self.store.put(data)
        if not already and uri not in self.created:
            self.created.append(uri)
        return uri

    def get(self, uri, **kw):
        return self.store.get(uri, **kw)

    def __getattr__(self, name):  # verify, stat, is_pinned, version...
        return getattr(self.store, name)

    def cleanup(self):
        removed = []
        for uri in self.created:
            if self.store.is_pinned(uri):
                self.store.unpin(uri)
                removed.append(uri)
        self.created.clear()
        return removed


def pins(api):
    """Pins recursivos do kubo (lista ordenada de CIDs), ou None se não houver IPFS."""
    import requests
    try:
        resp = requests.post(f"{api.rstrip('/')}/api/v0/pin/ls", params={"type": "recursive"},
                             headers={"User-Agent": "pistis-ipfs/1.0"}, timeout=10)
        resp.raise_for_status()
        return sorted(resp.json().get("Keys", {}))
    except Exception:  # noqa: BLE001
        return None
