"""Tiny expression compiler for the EMU32 target.

Language v0:
  let name = expression
  name = expression
  halt

Expressions: integer literals, variables, +, -, *, // and parentheses.
R0-R7 hold variables; R8-R15 are temporary registers.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from emulator_system.system import assemble_guest


class CompileError(ValueError):
    pass


@dataclass
class TinyProgram:
    source: str
    assembly: str
    code: bytes
    symbols: dict[str, int]


class TinyCompiler:
    def compile(self, source: str) -> TinyProgram:
        variables: dict[str, int] = {}
        lines: list[str] = []
        free_temps = list(range(15, 7, -1))
        halted = False

        def alloc_temp() -> str:
            if not free_temps:
                raise CompileError("expression is too deeply nested for the 8 temporary registers")
            return f"R{free_temps.pop()}"

        def release(reg: str) -> None:
            match = re.fullmatch(r"R([89]|1[0-5])", reg)
            if match:
                index = int(match.group(1))
                if index not in free_temps:
                    free_temps.append(index)

        def emit_expr(node: ast.AST) -> str:
            if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
                if not -(1 << 31) <= node.value < (1 << 31):
                    raise CompileError("integer literal is outside signed 32-bit range")
                target = alloc_temp()
                lines.append(f"MOVI {target}, {node.value}")
                return target
            if isinstance(node, ast.Name):
                if node.id not in variables:
                    raise CompileError(f"unknown variable: {node.id}")
                return f"R{variables[node.id]}"
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
                if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, int):
                    value = -node.operand.value
                    if not -(1 << 31) <= value < (1 << 31):
                        raise CompileError("integer literal is outside signed 32-bit range")
                    target = alloc_temp()
                    lines.append(f"MOVI {target}, {value}")
                    return target
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv)):
                left = emit_expr(node.left)
                right = emit_expr(node.right)
                target = alloc_temp()
                op = {ast.Add:"ADD", ast.Sub:"SUB", ast.Mult:"MUL", ast.FloorDiv:"DIV"}[type(node.op)]
                lines.append(f"{op} {target}, {left}, {right}")
                release(left)
                release(right)
                return target
            raise CompileError("unsupported expression; use integers, variables, +, -, *, // and parentheses")

        for number, raw in enumerate(source.splitlines(), 1):
            statement = raw.strip()
            if not statement or statement.startswith("#"):
                continue
            if statement == "halt":
                lines.append("HALT")
                halted = True
                continue
            match = re.fullmatch(r"(?:let\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)", statement)
            if not match:
                raise CompileError(f"line {number}: expected 'let name = expression', 'name = expression', or 'halt'")
            name, expr = match.groups()
            try:
                tree = ast.parse(expr, mode="eval").body
            except SyntaxError as exc:
                raise CompileError(f"line {number}: invalid expression") from exc
            if name not in variables:
                if len(variables) >= 8:
                    raise CompileError("tiny target supports at most 8 named variables")
                variables[name] = len(variables)
            result = emit_expr(tree)
            destination = f"R{variables[name]}"
            if result != destination:
                lines.append(f"MOV {destination}, {result}")
            release(result)

        if not halted:
            lines.append("HALT")
        assembly = ".text\n" + "\n".join(lines) + "\n"
        try:
            program = assemble_guest(assembly)
        except Exception as exc:
            raise CompileError(f"target assembly failed: {exc}") from exc
        return TinyProgram(source, assembly, program.code, dict(variables))
