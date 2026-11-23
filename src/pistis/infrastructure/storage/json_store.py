"""Atomic local JSON persistence. Access is serialized by the web dispatcher."""

import json
import os
import tempfile
from pathlib import Path


class JsonStore:
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def write(self, value):
        self._write_text(json.dumps(value, indent=2, ensure_ascii=False))

    def _write_text(self, content):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".pistis-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(content)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def update(self, **values):
        state = self.read()
        state.update(values)
        self.write(state)

    def remove(self, *keys):
        state = self.read()
        for key in keys:
            state.pop(key, None)
        self.write(state)

    def clear(self):
        self.path.unlink(missing_ok=True)


class JsonLinesStore(JsonStore):
    """Mutable JSONL inbox, atomically replaced under the application's lock."""

    def read(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def write(self, records):
        self._write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records))

    def append(self, record):
        self.write([*self.read(), record])

    def change(self, record_id, **values):
        records = self.read()
        record = next((r for r in records if r["id"] == record_id), None)
        if record is None:
            raise ValueError("Registro não encontrado.")
        record.update(values)
        self.write(records)
