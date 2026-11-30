# -*- coding: utf-8 -*-
"""N13: conjunto de amendments relevantes por ambiente, lido das evidências."""
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
EV = os.path.join(os.environ.get("PISTIS_WORK", r"C:\Poli\TCC\redes"), "evidencias") + os.sep
NOMES = ["PistisLending", "LendingProtocol", "LendingProtocolV1_1", "LendingProtocolV1_2", "SingleAssetVault",
         "DID", "Credentials", "PermissionedDomains", "fixCleanup3_4_0", "fixCleanup3_5_0", "fixBatchV1_2"]


def achar_features(o, caminho=""):
    """Procura recursivamente dicionários {hash: {name, enabled, supported}} ou {nome: bool}."""
    achados = []
    if isinstance(o, dict):
        vals = list(o.values())
        if vals and all(isinstance(v, dict) and "name" in v for v in vals[:5]):
            achados.append((caminho, {v["name"]: (v.get("enabled"), v.get("supported")) for v in vals}))
        else:
            for k, v in o.items():
                achados += achar_features(v, caminho + "/" + str(k))
    elif isinstance(o, list):
        for i, v in enumerate(o[:3]):
            achados += achar_features(v, caminho + "[%d]" % i)
    return achados


for nome in sys.argv[1:]:
    with open(EV + nome, encoding="utf-8") as f:
        d = json.load(f)
    ach = achar_features(d)
    print("==", nome, "blocos:", len(ach))
    for cam, feats in ach[:4]:
        print("  ", cam, {n: feats.get(n, "ausente") for n in NOMES})
    if not ach:
        txt = json.dumps(d, ensure_ascii=False)
        for n in NOMES:
            i = txt.find('"' + n + '"')
            print("   ", n, txt[i:i + 120] if i >= 0 else "ausente")
