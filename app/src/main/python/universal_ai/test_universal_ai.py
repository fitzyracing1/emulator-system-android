from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from universal_ai import LocalMemory, SeedDriver, SeedError


class UniversalAITests(unittest.TestCase):
    def test_memory_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as temp:
            LocalMemory(temp).set("project", "universal-ai")
            self.assertEqual(LocalMemory(temp).get("project"), "universal-ai")

    def test_seed_executes_allowlisted_steps(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "hello.json").write_text(json.dumps({
                "id": "hello_seed", "version": 1,
                "steps": [
                    {"op": "memory.set", "key": "hello", "value": "world"},
                    {"op": "memory.get", "key": "hello"}
                ]
            }), encoding="utf-8")
            driver = SeedDriver(root, LocalMemory(root / "memory"))
            driver.load("hello.json")
            self.assertIn("hello = 'world'", driver.run("hello_seed"))

    def test_unknown_operation_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "bad.json").write_text(json.dumps({
                "id": "bad_seed", "version": 1,
                "steps": [{"op": "python.exec"}]
            }), encoding="utf-8")
            with self.assertRaises(SeedError):
                SeedDriver(root, LocalMemory(root / "memory")).load("bad.json")


if __name__ == "__main__":
    unittest.main()
