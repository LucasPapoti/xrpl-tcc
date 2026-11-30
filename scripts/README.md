# Scripts de ambiente e de análise

Scripts usados na rodada DID/IPFS/redes (nov/2026) para montar os ambientes e consolidar os dados. Ficam aqui para a avaliação poder ser refeita em outra máquina. O passo a passo completo está no guia `GUIA-REPLICACAO.md` da pasta de trabalho (`C:\Poli\TCC\redes\` na máquina original).

## `ambiente/`

| Script | Onde roda | Para quê |
|---|---|---|
| `node.sh` | dentro da distro WSL1 `pistis-xrpld` | Nó local *standalone* do fork, equivalente ao `docker/compose.yaml`: `start`, `stop`, `status` e `reset`. |
| `ipfs.ps1` | PowerShell | Nó IPFS (kubo) **offline**: `start-offline`, `status` e `stop`. |
| `baixa-imagem-fork.py`, `merge_layers.py` | Windows | Baixam a imagem do fork pelo digest e montam o rootfs para `wsl --import`. |
| `cria-distro-privada.sh` | Git Bash | Cria do zero a distro `pistis-privada`, as chaves e as configs da rede privada. É idempotente. |
| `gera-configs-privada.py` | Windows | Gera `v1..v5.cfg` e `validators.txt` a partir do `chaves.json`. |
| `rede-privada.sh` | dentro da distro `pistis-privada` | Rede privada de 5 validadores: `keygen`, `install`, `start-genesis`, `start`, `stop`, `stop-all`, `status`, `run` e `reset`. |
| `smoke_privada.py`, `sonda_privada.py`, `observa_privada.py` | Windows | Teste de fumaça, sonda dos amendments e observação ou falha da rede privada. |
| `n12_falha.sh` | Git Bash, na raiz do repo | Experimento com um validador parado (4/5). |
| `nos-publicos.sh` + `cfg-publicos/` | dentro da distro `xrpld-oficial` | Nós próprios T1 e T2 (testnet) e D1 (devnet), com o binário oficial 3.5.0-rc1. |

Do Windows, os scripts `.sh` que rodam dentro de uma distro são chamados assim, no Git Bash:

```bash
MSYS_NO_PATHCONV=1 wsl.exe -d <distro> -u root -e /bin/bash "/mnt/c/<caminho do repo>/scripts/ambiente/<script>.sh" <comando>
```

## `analise/`

| Script | Para quê |
|---|---|
| `n13_consolidar.py` | Consolida L × P × T × D a partir dos dados brutos e grava `evidencias/N13-consolidacao.json`. |
| `n13_casoreal.py`, `n13_features.py` | Comparam o caso real entre L e P e listam os amendments por ambiente. |
| `compara_n12.py`, `agrega_n12.py`, `reconfere_divergencias.py` | Comparam a bateria entre L e P, agregam o desempenho da N12 e reconferem as divergências entre validadores. |

## Variáveis

Os dados, as chaves e os downloads ficam **fora do git**, numa pasta de trabalho. Os valores padrão são os da máquina original.

| Variável | Padrão | Usada por |
|---|---|---|
| `PISTIS_WORK` | `C:\Poli\TCC\redes` (`/c/Poli/TCC/redes` no Git Bash) | Downloads, `nos/privada` (chaves), `nos/wsl-privada` e `evidencias`. |
| `PISTIS_FIN_EVID` | `C:\Poli\TCC\finalizacao\evidencias` | Medições T04 da rodada anterior, usadas na análise. |
| `PISTIS_PRIV_DIR` | `/mnt/c/Poli/TCC/redes/nos/privada` | `rede-privada.sh`: chaves e configs dos validadores. |
| `PISTIS_PUB_CFG` | `cfg-publicos/`, ao lado do script | `nos-publicos.sh`. |
| `PISTIS_NODE_CFG` | `docker/xrpld.cfg` deste repo | `node.sh`. |
| `PISTIS_IPFS_BASE` | `C:\Poli\TCC\redes\nos\ipfs` | `ipfs.ps1`: binário em `bin\ipfs.exe` e repositório em `repo\`. |

**Nunca versionar:**
- `nos/privada/chaves.json` e os `v*.cfg`, que têm as seeds de validação;
- o repositório do IPFS, que tem a chave do nó;
- os arquivos `.env.*`.
