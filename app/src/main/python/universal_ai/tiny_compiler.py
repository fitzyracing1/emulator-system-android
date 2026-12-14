"""Tiny expression compiler for the EMU32 target.

Language v0:
  let name = expression
  name = expression
  halt

Expressions support integer literals, variables, +, -, *, // and parentheses.
Each variable is assigned a virtual register R0..R15. Output is EMU32 machine code.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from emulator_system import isa
from emulator_system.asm import assemble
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
        halted = False

        def reg(name: str) -> str:
            if name not in variables:
                raise CompileError(f"unknown variable: {name}")
            return f"R{variables[name]}"

        def expression(node: ast.AST) -> str:
            if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
                return self._literal(node.value)
            if isinstance(node, ast.Name):
                return reg(node.id)
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
                if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, int):
                    return self._literal(-node.operand.value)
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv)):
                left, right = expression(node.left), expression(node.right)
                target = self._temp(variables)
                op = {ast.Add:"ADD", ast.Sub:"SUB", ast.Mult:"MUL", ast.FloorDiv:"DIV"}[type(node.op)]
                lines.append(f"MOVI {target}, {left}" if self._is_literal(left) else f"MOV {target}, {left}")
                rhs = self._temp(variables)
                lines.append(f"MOVI {rhs}, {right}" if self._is_literal(right) else f"MOV {rhs}, {right}")
                lines.append(f"{op} {target}, {target}, {rhs}")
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
            match = re.fullmatch(r"(?:let\\s+)?([A-Za-z_][A-Za-z0-9_]*)\\s*=\\s*(.+)", statement)
            if not match:
                raise CompileError(f"line {number}: expected 'let name = expression', 'name = expression', or 'halt'")
            name, expr = match.groups()
            try:
                tree = ast.parse(expr, mode="eval").body
            except SyntaxError as exc:
                raise CompileError(f"line {number}: invalid expression") from exc
            value = expression(tree)
            if name not in variables:
                if len(variables) >= 16:
                    raise CompileError("tiny target supports at most 16 named variables")
                variables[name] = len(variables)
            destination = f"R{variables[name]}"
            if value == destination:
                continue
            lines.append(f"MOVI {destination}, {value}" if self._is_literal(value) else f"MOV {destination}, {value}")

        if not halted:
            lines.append("HALT")
        assembly = ".text\\n" + "\\n".join(lines) + "\\n"
        try:
            program = assemble_guest(assembly)
        except Exception as exc:
            raise CompileError(f"target assembly failed: {exc}") from exc
        return TinyProgram(source, assembly, program.code, dict(variables))

    @staticmethod
    def _literal(value: int) -> str:
        if not -(1 << 31) <= value < (1 << 31):
            raise CompileError("integer literal is outside signed 32-bit range")
        return str(value)

    @staticmethod
    def _is_literal(value: str) -> bool:
        return bool(re.fullmatch(r"-?\\d+", value))

    @staticmethod
    def _temp(variables: dict[str, int]) -> str:
        used = set(variables.values())
        for i in range(15, -1, -1):
            if i not in used:
                variables[f"__tmp{i}"] = i
                return f"R{i}"
        raise CompileError("register pressure exceeded: expression needs more temporary registers")
