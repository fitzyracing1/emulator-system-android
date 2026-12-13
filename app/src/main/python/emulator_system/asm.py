r"""Two-pass assembler and round-trip disassembler for EMU32.

Syntax
    ; comment            # comment
    label:               (may share a line with an instruction or directive)
    .equ NAME, expr      constant
    .org addr            program origin (before any code/data)
    .text / .data        sections; .data is laid out after .text (8-byte aligned)
    .word e1, e2 ...     32-bit little-endian words
    .byte e1, e2 ...     bytes
    .ascii "s"   .asciz "s"     strings (escapes: \n \r \t \0 \\ \" \' \e \xHH)
    .space n             n zero bytes
    .align n             n in {1,2,4,8}
    MOVI R1, label+4     instructions: operands are registers, expressions, or [Rb+expr] / [Rb] / [expr]
Expressions: terms joined by + / -; a term is a decimal, 0x hex, 0b binary, 'c' char literal, label or .equ name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import isa


class AsmError(Exception):
    def __init__(self, msg: str, line: int | None = None):
        super().__init__(f"line {line}: {msg}" if line else msg)
        self.line = line


@dataclass
class Program:
    origin: int
    code: bytes
    symbols: dict[str, int] = field(default_factory=dict)
    text_size: int = 0

    @property
    def end(self) -> int:
        return self.origin + len(self.code)

    def hex(self) -> str:
        return self.code.hex()


_REG_RE = re.compile(r"^(R(1[0-5]|[0-9])|SP)$", re.I)
_ESC = {"n": 10, "r": 13, "t": 9, "0": 0, "\\": 92, '"': 34, "'": 39, "e": 27}


def _parse_reg(tok: str) -> int | None:
    t = tok.strip().upper()
    if not _REG_RE.match(t):
        return None
    return isa.SP if t == "SP" else int(t[1:])


def _unescape(body: str, ln: int) -> bytes:
    out, i = bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            i += 1
            if i >= len(body):
                raise AsmError("dangling escape", ln)
            e = body[i]
            if e == "x":
                hx = body[i + 1:i + 3]
                if len(hx) != 2:
                    raise AsmError("bad \\x escape", ln)
                out.append(int(hx, 16))
                i += 2
            elif e in _ESC:
                out.append(_ESC[e])
            else:
                raise AsmError(f"unknown escape \\{e}", ln)
        else:
            o = ord(ch)
            if o > 255:
                raise AsmError("non-latin-1 character in string", ln)
            out.append(o)
        i += 1
    return bytes(out)


def _strip_comment(line: str) -> str:
    out, q = [], None
    for i, ch in enumerate(line):
        if q:
            out.append(ch)
            if ch == "\\" and i + 1 < len(line):
                continue
            if ch == q and (i == 0 or line[i - 1] != "\\"):
                q = None
        elif ch in "\"'":
            q = ch
            out.append(ch)
        elif ch in ";#":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


def _split_operands(s: str) -> list[str]:
    parts, cur, depth, q = [], [], 0, None
    for i, ch in enumerate(s):
        if q:
            cur.append(ch)
            if ch == q and s[i - 1] != "\\":
                q = None
            continue
        if ch in "\"'":
            q = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def eval_expr(expr: str, syms: dict[str, int], ln: int | None = None) -> int:
    s = expr.replace(" ", "")
    if not s:
        raise AsmError("empty expression", ln)
    toks = re.findall(r"'(?:\\x[0-9a-fA-F]{2}|\\.|[^'])'|[+-]|[^+-]+", s)
    total, sign, expect_term = 0, 1, True
    for t in toks:
        if t in "+-" and len(t) == 1:
            if expect_term:
                sign = -sign if t == "-" else sign
            else:
                sign = -1 if t == "-" else 1
                expect_term = True
            continue
        if not expect_term:
            raise AsmError(f"bad expression {expr!r}", ln)
        total += sign * _term(t, syms, ln)
        sign, expect_term = 1, False
    if expect_term:
        raise AsmError(f"bad expression {expr!r}", ln)
    return total


def _term(t: str, syms: dict[str, int], ln) -> int:
    if t.startswith("'"):
        b = _unescape(t[1:-1], ln)
        if len(b) != 1:
            raise AsmError(f"bad char literal {t}", ln)
        return b[0]
    try:
        if t.lower().startswith("0x"):
            return int(t, 16)
        if t.lower().startswith("0b"):
            return int(t, 2)
        if t[0].isdigit():
            return int(t, 10)
    except ValueError:
        raise AsmError(f"bad number {t!r}", ln) from None
    if t in syms:
        return syms[t]
    raise AsmError(f"undefined symbol {t!r}", ln)


@dataclass
class _Item:
    kind: str           # "insn" | "data"
    section: str
    offset: int
    size: int
    line: int
    mnem: str = ""
    ops: list = field(default_factory=list)
    data: object = None  # ("word"|"byte", [exprs]) or bytes


def assemble(source: str, origin: int = 0) -> Program:
    syms: dict[str, int] = {}
    labels: dict[str, tuple[str, int]] = {}
    items: list[_Item] = []
    loc = {"text": 0, "data": 0}
    sec = "text"
    emitted = False

    for ln, raw in enumerate(source.splitlines(), 1):
        line = _strip_comment(raw)
        while True:
            m = re.match(r"^([A-Za-z_.$][\w.$]*)\s*:(.*)$", line)
            if not m or m.group(1).startswith("."):
                break
            name = m.group(1)
            if name in labels or name in syms:
                raise AsmError(f"duplicate symbol {name!r}", ln)
            labels[name] = (sec, loc[sec])
            line = m.group(2).strip()
        if not line:
            continue
        head, _, rest = line.partition(" ")
        head_u, rest = head.lower(), rest.strip()
        if head_u.startswith("."):
            if head_u == ".equ":
                ops = _split_operands(rest)
                if len(ops) != 2:
                    raise AsmError(".equ needs NAME, expr", ln)
                if ops[0] in syms or ops[0] in labels:
                    raise AsmError(f"duplicate symbol {ops[0]!r}", ln)
                syms[ops[0]] = eval_expr(ops[1], syms, ln)
            elif head_u == ".org":
                if emitted:
                    raise AsmError(".org must come before any code or data", ln)
                origin = eval_expr(rest, syms, ln)
            elif head_u in (".text", ".data"):
                sec = head_u[1:]
            elif head_u in (".word", ".byte"):
                exprs = _split_operands(rest)
                if not exprs:
                    raise AsmError(f"{head_u} needs values", ln)
                size = len(exprs) * (4 if head_u == ".word" else 1)
                items.append(_Item("data", sec, loc[sec], size, ln, data=(head_u[1:], exprs)))
                loc[sec] += size
                emitted = True
            elif head_u in (".ascii", ".asciz"):
                m = re.match(r'^"(.*)"$', rest)
                if not m:
                    raise AsmError(f"{head_u} needs a quoted string", ln)
                b = _unescape(m.group(1), ln) + (b"\x00" if head_u == ".asciz" else b"")
                items.append(_Item("data", sec, loc[sec], len(b), ln, data=b))
                loc[sec] += len(b)
                emitted = True
            elif head_u == ".space":
                n = eval_expr(rest, syms, ln)
                if n < 0:
                    raise AsmError(".space must be >= 0", ln)
                items.append(_Item("data", sec, loc[sec], n, ln, data=bytes(n)))
                loc[sec] += n
                emitted = True
            elif head_u == ".align":
                n = eval_expr(rest, syms, ln)
                if n not in (1, 2, 4, 8):
                    raise AsmError(".align must be 1, 2, 4 or 8", ln)
                pad = (-(origin + loc[sec])) % n if sec == "text" else (-loc[sec]) % n
                if pad:
                    items.append(_Item("data", sec, loc[sec], pad, ln, data=bytes(pad)))
                    loc[sec] += pad
            else:
                raise AsmError(f"unknown directive {head}", ln)
            continue
        mnem = head.upper()
        if mnem not in isa.BY_NAME:
            raise AsmError(f"unknown instruction {head!r}", ln)
        items.append(_Item("insn", sec, loc[sec], isa.INSN_SIZE, ln, mnem=mnem, ops=_split_operands(rest)))
        loc[sec] += isa.INSN_SIZE
        emitted = True

    text_size = loc["text"]
    data_base = origin + text_size + ((-(origin + text_size)) % 8)
    bases = {"text": origin, "data": data_base}
    for name, (s, off) in labels.items():
        syms[name] = bases[s] + off
    total = (data_base - origin) + loc["data"] if loc["data"] else text_size
    out = bytearray(total)

    for it in items:
        at = bases[it.section] + it.offset - origin
        if it.kind == "data":
            if isinstance(it.data, bytes):
                out[at:at + it.size] = it.data
            else:
                kind, exprs = it.data
                for i, e in enumerate(exprs):
                    v = eval_expr(e, syms, it.line)
                    if kind == "word":
                        if not (-(1 << 31) <= v <= isa.MASK):
                            raise AsmError(f".word value out of range: {v}", it.line)
                        out[at + 4 * i:at + 4 * i + 4] = (v & isa.MASK).to_bytes(4, "little")
                    else:
                        if not (-128 <= v <= 255):
                            raise AsmError(f".byte value out of range: {v}", it.line)
                        out[at + i] = v & 0xFF
        else:
            out[at:at + 8] = _encode_insn(it.mnem, it.ops, syms, it.line)
    return Program(origin, bytes(out), syms, text_size)


def _need_reg(tok: str, ln: int) -> int:
    r = _parse_reg(tok)
    if r is None:
        raise AsmError(f"expected register, got {tok!r}", ln)
    return r


def _parse_mem(tok: str, syms, ln) -> tuple[int, int]:
    t = tok.strip()
    if not (t.startswith("[") and t.endswith("]")):
        raise AsmError(f"expected memory operand [..], got {tok!r}", ln)
    inner = t[1:-1].replace(" ", "")
    m = re.match(r"^(R1[0-5]|R[0-9]|SP)(?![\w])(.*)$", inner, re.I)
    if m:
        base = _parse_reg(m.group(1))
        rest = m.group(2)
        if rest and rest[0] not in "+-":
            raise AsmError(f"bad memory operand {tok!r}", ln)
        return base, eval_expr("0" + rest, syms, ln) if rest else 0
    return isa.ABS, eval_expr(inner, syms, ln)


def _encode_insn(mnem: str, ops: list[str], syms, ln) -> bytes:
    op, fmt, _ = isa.BY_NAME[mnem]
    want = {"N": 0, "R": 1, "RR": 2, "RRR": 3, "RI": 2, "RRI": 3, "MEM": 2, "I": 1}[fmt]
    if len(ops) != want:
        raise AsmError(f"{mnem} takes {want} operand(s), got {len(ops)}", ln)
    try:
        if fmt == "N":
            return isa.encode(op)
        if fmt == "R":
            return isa.encode(op, _need_reg(ops[0], ln))
        if fmt == "RR":
            return isa.encode(op, _need_reg(ops[0], ln), _need_reg(ops[1], ln))
        if fmt == "RRR":
            return isa.encode(op, _need_reg(ops[0], ln), _need_reg(ops[1], ln), _need_reg(ops[2], ln))
        if fmt == "RI":
            return isa.encode(op, _need_reg(ops[0], ln), 0, 0, eval_expr(ops[1], syms, ln))
        if fmt == "RRI":
            return isa.encode(op, _need_reg(ops[0], ln), _need_reg(ops[1], ln), 0, eval_expr(ops[2], syms, ln))
        if fmt == "MEM":
            base, off = _parse_mem(ops[1], syms, ln)
            return isa.encode(op, _need_reg(ops[0], ln), base, 0, off)
        return isa.encode(op, 0, 0, 0, eval_expr(ops[0], syms, ln))
    except ValueError as e:
        raise AsmError(str(e), ln) from None


# ---------------------------------------------------------------- disassembler

def disassemble_one(raw: bytes) -> str | None:
    """Canonical text for one 8-byte instruction, or None if it is not a canonical encoding."""
    if len(raw) != 8:
        return None
    op, a, b, c, imm = isa.decode(raw)
    if op not in isa.BY_OP:
        return None
    mnem, fmt, _ = isa.BY_OP[op]
    R = isa.reg_name
    ok_reg = lambda x: x < isa.NREGS
    if fmt == "N":
        txt = mnem if (a, b, c, imm) == (0, 0, 0, 0) else None
    elif fmt == "R":
        txt = f"{mnem} {R(a)}" if ok_reg(a) and (b, c, imm) == (0, 0, 0) else None
    elif fmt == "RR":
        txt = f"{mnem} {R(a)}, {R(b)}" if ok_reg(a) and ok_reg(b) and (c, imm) == (0, 0) else None
    elif fmt == "RRR":
        txt = f"{mnem} {R(a)}, {R(b)}, {R(c)}" if ok_reg(a) and ok_reg(b) and ok_reg(c) and imm == 0 else None
    elif fmt == "RI":
        txt = f"{mnem} {R(a)}, {imm}" if ok_reg(a) and (b, c) == (0, 0) else None
    elif fmt == "RRI":
        txt = f"{mnem} {R(a)}, {R(b)}, {imm}" if ok_reg(a) and ok_reg(b) and c == 0 else None
    elif fmt == "MEM":
        if not ok_reg(a) or c != 0 or not (ok_reg(b) or b == isa.ABS):
            txt = None
        elif b == isa.ABS:
            txt = f"{mnem} {R(a)}, [0x{imm & isa.MASK:X}]"
        else:
            off = "" if imm == 0 else (f"+{imm}" if imm > 0 else f"{imm}")
            txt = f"{mnem} {R(a)}, [{R(b)}{off}]"
    else:
        if (a, b, c) != (0, 0, 0):
            txt = None
        elif mnem in isa.JUMPS:
            txt = f"{mnem} 0x{imm & isa.MASK:X}"
        else:
            txt = f"{mnem} {imm}"
    if txt is None:
        return None
    return txt


def disassemble(code: bytes, origin: int = 0) -> list[tuple[int, bytes, str]]:
    """-> [(address, raw bytes, text)]; non-instruction bytes become .byte lines."""
    out, i = [], 0
    while i < len(code):
        chunk = code[i:i + 8]
        txt = disassemble_one(chunk) if len(chunk) == 8 else None
        if txt is None:
            txt = ".byte " + ", ".join(f"0x{x:02X}" for x in chunk)
        out.append((origin + i, chunk, txt))
        i += len(chunk)
    return out


def disassemble_text(code: bytes, origin: int = 0, listing: bool = False) -> str:
    lines = [f".org 0x{origin:X}"]
    for addr, raw, txt in disassemble(code, origin):
        lines.append(f"    {txt:<36} ; {addr:08X}  {raw.hex()}" if listing else f"    {txt}")
    return "\n".join(lines) + "\n"
