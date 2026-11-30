"""Baixa do GHCR a imagem do fork (mesmo digest do docker/compose.yaml do xrpl-tcc) e confere cada camada.

Uso: python -I baixa-imagem-fork.py <pasta_destino>
Gera manifest.json, config.json, layer0..N.tar.gz e SHA256SUMS.txt. Depois:
  python -I redes/scripts/merge_layers.py <pasta_destino> <pasta_destino>/rootfs.tar  (copia do finalizacao/scripts)
Ou tudo de uma vez (download, rootfs, wsl --import, keygen, configs): bash redes/scripts/cria-distro-privada.sh
"""
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

REPO = "brunolima2696/xrpld"
DIGEST = "sha256:687a7c9fc389673fa996790d246c6aea5a314cbb4a390c13f96c54e44214ec3e"
ACCEPT = ", ".join([
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
])


def get(url, token, accept=None):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "oci-fetch"})
    if accept:
        req.add_header("Accept", accept)
    return urllib.request.urlopen(req, timeout=120)


def fetch_blob(token, digest, out):
    h = hashlib.sha256()
    with get(f"https://ghcr.io/v2/{REPO}/blobs/{digest}", token) as r, open(out, "wb") as f:
        while chunk := r.read(1 << 20):
            h.update(chunk)
            f.write(chunk)
    if "sha256:" + h.hexdigest() != digest:
        raise SystemExit(f"digest divergente em {out}")
    return h.hexdigest()


def main(dst: Path):
    dst.mkdir(parents=True, exist_ok=True)
    tok = json.load(urllib.request.urlopen(
        f"https://ghcr.io/token?scope=repository:{REPO}:pull&service=ghcr.io", timeout=60))["token"]
    raw = get(f"https://ghcr.io/v2/{REPO}/manifests/{DIGEST}", tok, ACCEPT).read()
    if "sha256:" + hashlib.sha256(raw).hexdigest() != DIGEST:
        raise SystemExit("manifesto não confere com o digest")
    (dst / "manifest.json").write_bytes(raw)
    man = json.loads(raw)
    sums = [f"{DIGEST[7:]} *manifest.json"]
    sums.append(f"{fetch_blob(tok, man['config']['digest'], dst / 'config.json')} *config.json")
    for i, layer in enumerate(man["layers"]):
        name = f"layer{i}.tar.gz"
        sums.append(f"{fetch_blob(tok, layer['digest'], dst / name)} *{name}")
        print(name, layer["size"], flush=True)
    (dst / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
    print(f"{len(man['layers'])} camadas conferidas")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
