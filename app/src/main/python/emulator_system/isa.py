"""EMU32 instruction set.

Every instruction is 8 bytes, little-endian:

    byte 0   opcode
    byte 1   a      register (R0..R15 = 0..15, SP = 16)
    byte 2   b      register, or 0xFF = absolute address (memory operands only)
    byte 3   c      register
    byte 4-7 imm    32-bit two's-complement immediate

Formats (which of a/b/c/imm an opcode uses; unused fields must be zero):
    N    -                      HALT, NOP, RET, WFI, URET
    R    a                      PUSH, POP, JMPR, CALLR, URUN
    RR   a, b                   MOV, CMP
    RRR  a, b, c                ADD SUB MUL DIV MOD DIVU MODU AND OR XOR SHL SHR
    RI   a, imm                 MOVI, CMPI
    RRI  a, b, imm              ADDI
    MEM  a, [b + imm]           LOAD, STORE, LOADB, STOREB
    I    imm                    JMP JZ JNZ JLT JGT JLE JGE CALL SYSCALL
"""
from __future__ import annotations

INSN_SIZE = 8
NREGS = 17          # R0..R15 + SP
SP = 16
ABS = 0xFF          # "no base register" marker for MEM operands
MASK = 0xFFFFFFFF

# flags
FZ, FN, FC, FV = 1, 2, 4, 8

# memory map
RAM_SIZE = 0x10000
MMIO_BASE = 0xF000
USER_BASE = 0x8000
USER_LIMIT = 0xC000

# trap causes (CAUSE register)
CAUSE_NONE, CAUSE_SYSCALL, CAUSE_HALT, CAUSE_BUDGET, CAUSE_ILLEGAL, CAUSE_DIV0, CAUSE_MEMFAULT, CAUSE_PRIV = range(8)
CAUSE_NAMES = {0: "none", 1: "syscall", 2: "halt", 3: "budget", 4: "illegal", 5: "div0", 6: "memfault", 7: "priv",
               8: "badsyscall", 9: "badaddr"}

#            name       opcode fmt   cycles
_TABLE = [
    ("NOP",     0x00, "N",   1),
    ("HALT",    0x01, "N",   1),
    ("MOV",     0x02, "RR",  1),
    ("MOVI",    0x03, "RI",  1),
    ("ADD",     0x10, "RRR", 1),
    ("SUB",     0x11, "RRR", 1),
    ("MUL",     0x12, "RRR", 3),
    ("DIV",     0x13, "RRR", 10),
    ("MOD",     0x14, "RRR", 10),
    ("AND",     0x15, "RRR", 1),
    ("OR",      0x16, "RRR", 1),
    ("XOR",     0x17, "RRR", 1),
    ("SHL",     0x18, "RRR", 1),
    ("SHR",     0x19, "RRR", 1),
    ("DIVU",    0x1A, "RRR", 10),
    ("MODU",    0x1B, "RRR", 10),
    ("ADDI",    0x1C, "RRI", 1),
    ("CMP",     0x1D, "RR",  1),
    ("CMPI",    0x1E, "RI",  1),
    ("LOAD",    0x20, "MEM", 2),
    ("STORE",   0x21, "MEM", 2),
    ("LOADB",   0x22, "MEM", 2),
    ("STOREB",  0x23, "MEM", 2),
    ("PUSH",    0x28, "R",   2),
    ("POP",     0x29, "R",   2),
    ("JMP",     0x30, "I",   1),
    ("JZ",      0x31, "I",   1),
    ("JNZ",     0x32, "I",   1),
    ("JLT",     0x33, "I",   1),
    ("JGT",     0x34, "I",   1),
    ("JLE",     0x35, "I",   1),
    ("JGE",     0x36, "I",   1),
    ("CALL",    0x37, "I",   2),
    ("RET",     0x38, "N",   2),
    ("JMPR",    0x39, "R",   1),
    ("CALLR",   0x3A, "R",   2),
    ("SYSCALL", 0x40, "I",   4),
    ("WFI",     0x41, "N",   1),
    ("URUN",    0x42, "R",   4),
    ("URET",    0x43, "N",   4),
]

BY_NAME = {n: (op, fmt, cyc) for n, op, fmt, cyc in _TABLE}
BY_OP = {op: (n, fmt, cyc) for n, op, fmt, cyc in _TABLE}
JUMPS = {"JMP", "JZ", "JNZ", "JLT", "JGT", "JLE", "JGE", "CALL"}
PRIVILEGED = {"WFI", "URUN", "URET"}


def reg_name(i: int) -> str:
    return "SP" if i == SP else f"R{i}"


def encode(op: int, a: int = 0, b: int = 0, c: int = 0, imm: int = 0) -> bytes:
    if not (-(1 << 31) <= imm <= MASK):
        raise ValueError(f"immediate out of 32-bit range: {imm}")
    return bytes((op, a, b, c)) + (imm & MASK).to_bytes(4, "little")


def decode(raw: bytes) -> tuple[int, int, int, int, int]:
    """-> (opcode, a, b, c, signed imm)"""
    return raw[0], raw[1], raw[2], raw[3], int.from_bytes(raw[4:8], "little", signed=True)


def to_signed(x: int) -> int:
    x &= MASK
    return x - (1 << 32) if x & 0x80000000 else x
