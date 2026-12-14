"""Validated declarative seed loader; no arbitrary Python execution."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


class SeedError(ValueError):
    pass


_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_ALLOWED = {"memory.set", "memory.get", "memory.delete", "memory.list", "system.status"}


class SeedDriver:
    def __init__(self, root: str | Path, memory):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.memory = memory
        self.active: dict[str, dict[str, Any]] = {}

    def load(self, source: str | Path) -> dict[str, Any]:
        path = Path(source)
        if not path.is_absolute():
            path = self.root / path
        try:
            seed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SeedError(f"cannot load seed: {exc}") from exc
        if not isinstance(seed, dict) or not _ID.fullmatch(str(seed.get("id", ""))):
            raise SeedError("seed id must be 2-64 lowercase letters, digits, '_' or '-' and start with a letter")
        if seed.get("version") != 1:
            raise SeedError("unsupported seed version (expected 1)")
        steps = seed.get("steps")
        if not isinstance(steps, list) or not steps or len(steps) > 32:
            raise SeedError("seed must contain 1-32 steps")
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("op") not in _ALLOWED:
                raise SeedError(f"step {index + 1}: unsupported operation")
            if step["op"] == "memory.set" and not isinstance(step.get("value"), (str, int, float, bool, type(None), list, dict)):
                raise SeedError(f"step {index + 1}: value must be JSON data")
        self.active[seed["id"]] = seed
        return seed

    def run(self, seed_id: str) -> list[str]:
        if seed_id not in self.active:
            raise SeedError(f"seed '{seed_id}' is not loaded")
        output = []
        for step in self.active[seed_id]["steps"]:
            op = step["op"]
            key = str(step.get("key", ""))
            if op == "memory.set":
                self.memory.set(key, step.get("value"))
                output.append(f"stored {key}")
            elif op == "memory.get":
                output.append(f"{key} = {self.memory.get(key)!r}")
            elif op == "memory.delete":
                output.append(f"deleted {key}" if self.memory.delete(key) else f"not found: {key}")
            elif op == "memory.list":
                output.append(json.dumps(self.memory.list(), ensure_ascii=False, sort_keys=True))
            elif op == "system.status":
                output.append(f"Universal AI runtime ready; loaded seeds={len(self.active)}")
        return output

    def list(self) -> list[str]:
        return sorted(self.active)
