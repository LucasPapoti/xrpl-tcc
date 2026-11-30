"""Publish a public JSON document using the local Kubo service."""

from pathlib import Path

from src.pistis.application.dids import document_json, public_document
from src.pistis.infrastructure.audit import operation_log
from src.pistis.infrastructure.ipfs import IPFS

FILE_PATH = "data/emissor_de_credenciais/metodologia-emissor-de-credenciais.json"


def main():
    root = Path(__file__).resolve().parents[1]
    with operation_log(root / "ipfs/logs/logfile.jsonl", "ipfs", "upload", "standalone"):
        document = document_json((root / FILE_PATH).read_text(encoding="utf-8"))
        public_document(document)
        print("ipfs://" + IPFS().add_json(document))


if __name__ == "__main__":
    main()
