"""Combina as camadas de uma imagem OCI/Docker em um único rootfs .tar (para wsl --import).

Uso: python -I merge_layers.py <dir_com_layerN.tar.gz> <saida.tar>
Processa as camadas da última para a primeira; um caminho já emitido por uma camada
superior não é reemitido, e whiteouts (.wh.<nome>, .wh..wh..opq) ocultam o que está abaixo.
"""
import sys
import tarfile
from pathlib import Path


def norm(p: str) -> str:
    p = p.lstrip("./")
    return p.rstrip("/")


def main(src: Path, out: Path) -> None:
    layers = sorted(src.glob("layer*.tar.gz"), key=lambda p: int(p.stem.split(".")[0][5:]))
    seen: set[str] = set()
    hidden: set[str] = set()      # caminhos removidos por whiteout
    opaque: set[str] = set()      # diretórios opacos: nada abaixo deles em camadas inferiores
    with tarfile.open(out, "w", format=tarfile.GNU_FORMAT) as dst:
        for layer in reversed(layers):
            if layer.stat().st_size < 100:
                continue
            new_hidden: set[str] = set()
            new_opaque: set[str] = set()
            new_seen: set[str] = set()
            with tarfile.open(layer, "r:gz") as tf:
                for m in tf:
                    name = norm(m.name)
                    if not name:
                        continue
                    base = name.rsplit("/", 1)[-1]
                    parent = name.rsplit("/", 1)[0] if "/" in name else ""
                    if base == ".wh..wh..opq":
                        new_opaque.add(parent)
                        continue
                    if base.startswith(".wh."):
                        target = (parent + "/" if parent else "") + base[4:]
                        new_hidden.add(target)
                        continue
                    if name in seen or any(name == h or name.startswith(h + "/") for h in hidden):
                        continue
                    if any(name.startswith(o + "/") for o in opaque):
                        continue
                    m.name = "./" + name
                    if m.islnk():
                        m.linkname = "./" + norm(m.linkname)
                    f = tf.extractfile(m) if m.isfile() else None
                    dst.addfile(m, f)
                    new_seen.add(name)
            seen |= new_seen
            hidden |= new_hidden
            opaque |= new_opaque
            print(f"{layer.name}: {len(new_seen)} entradas", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
