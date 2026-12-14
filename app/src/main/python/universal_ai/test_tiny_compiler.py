import unittest

from universal_ai.tiny_compiler import TinyCompiler, CompileError
from universal_ai.visual_debugger import VisualDebugger


class TinyCompilerTests(unittest.TestCase):
    def test_compile_and_step_arithmetic(self):
        program = TinyCompiler().compile("let a = 7\\nlet b = 5\\nlet total = a + b\\nhalt")
        debugger = VisualDebugger(program.code)
        for _ in range(20):
            row = debugger.step()
            if row.get("done"):
                break
        self.assertEqual(debugger.cpu.state, "halted")
        self.assertEqual(debugger.cpu.r[program.symbols["total"]], 12)

    def test_rejects_unknown_variable(self):
        with self.assertRaises(CompileError):
            TinyCompiler().compile("let a = missing + 1")


if __name__ == "__main__":
    unittest.main()
