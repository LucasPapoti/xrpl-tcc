"""Download a JSON document by CID from the local Kubo service."""

from pathlib import Path

from src.pistis.infrastructure.audit import operation_log
from src.pistis.infrastructure.ipfs import IPFS, cid_from_uri
from src.pistis.infrastructure.storage.json_store import JsonStore

CID = None


def main():
    root = Path(__file__).resolve().parents[1]
    with operation_log(root / "ipfs/logs/logfile.jsonl", "ipfs", "download", "standalone"):
        cid = cid_from_uri(CID or "")
        path = root / "ipfs/downloads" / (cid + ".json")
        JsonStore(path).write(IPFS().get_json(cid))
        print(path)


if __name__ == "__main__":
    main()
