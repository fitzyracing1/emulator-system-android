"""Small, durable, app-private JSON memory store."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class LocalMemory:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "memory.json"
        if not self.path.exists():
            self._write({"version": 1, "items": {}})

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"memory store is unreadable: {exc}") from exc
        if data.get("version") != 1 or not isinstance(data.get("items"), dict):
            raise ValueError("unsupported or invalid memory format")
        return data

    def _write(self, data: dict[str, Any]) -> None:
        fd, temp_name = tempfile.mkstemp(prefix="memory-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, self.path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def set(self, key: str, value: Any) -> None:
        key = key.strip()
        if not key or len(key) > 120:
            raise ValueError("key must contain 1-120 characters")
        data = self._read()
        data["items"][key] = value
        self._write(data)

    def get(self, key: str) -> Any:
        return self._read()["items"].get(key)

    def delete(self, key: str) -> bool:
        data = self._read()
        existed = key in data["items"]
        data["items"].pop(key, None)
        if existed:
            self._write(data)
        return existed

    def list(self) -> dict[str, Any]:
        return dict(self._read()["items"])
