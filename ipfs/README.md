# IPFS local

O serviço IPFS é iniciado junto à chain pelo Compose em `docker/compose.yaml`, usando `make up`. A API fica em `127.0.0.1:5001`; o nó opera offline, sem servidores externos. Publicações são fixadas por *pinning* no volume `ipfs-data`.

- `python -m ipfs.upload`: publica um JSON público, definido em `FILE_PATH`.
- `python -m ipfs.download`: baixa o JSON identificado por `CID` para `ipfs/downloads/`.


