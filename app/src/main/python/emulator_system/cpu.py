"""EMU32 virtual CPU: 16 GPRs + SP, PC, FLAGS, 64 KiB flat RAM, kernel/user modes, traps, cycle counter.

Execution is fully deterministic: same RAM + registers + device state + input bytes -> same cycles and results.

Kernel mode
    may touch all RAM and MMIO; ROM (0..rom_end) is read-only; any fault halts the machine (state "fault").
User mode (entered with URUN, left via a trap)
    may only touch [UBASE, ULIMIT); no MMIO; WFI/URUN/URET are privileged; a cycle budget (UBUDGET) is enforced.
    HALT, SYSCALL, faults and budget exhaustion trap to TVEC in kernel mode: hardware saves EPC/CAUSE/TVAL,
    banks the stack pointer (user SP -> USP, SP <- KSP) and leaves the user's GPRs for the kernel to read.
    URUN clears R0..R15 so no kernel data leaks into the guest.
"""
from __future__ import annotations

from . import isa
from .isa import FC, FN, FV, FZ, MASK, SP

KERNEL, USER = 0, 1


class Trap(Exception):
    def __init__(self, cause: int, tval: int = 0, detail: str = ""):
        super().__init__(detail or isa.CAUSE_NAMES.get(cause, str(cause)))
        self.cause, self.tval, self.detail = cause, tval & MASK, detail


class CPU:
    def __init__(self, ram_size: int = isa.RAM_SIZE):
        self.ram = bytearray(ram_size)
        self.bus = None                   # mmio.Bus
        self.input_pending = lambda: False
        self.reset()

    def reset(self) -> None:
        self.r = [0] * isa.NREGS
        self.pc = 0
        self.flags = 0
        self.mode = KERNEL
        self.cycles = 0
        self.instret = 0
        self.tvec = self.cause = self.epc = self.tval = 0
        self.ubase = self.ulimit = self.ubudget = self.uused = 0
        self.ksp = self.usp = 0
        self.rom_end = 0
        self.state = "running"            # running | idle | halted | fault
        self.fault: dict | None = None
        self.traps = 0

    # ------------------------------------------------------------------ memory
    def _check(self, addr: int, size: int, write: bool) -> bool:
        """Bounds/protection check. Returns True when the access goes to MMIO."""
        if addr + size > len(self.ram):
            raise Trap(isa.CAUSE_MEMFAULT, addr, f"address 0x{addr:X} out of bounds")
        if self.mode == USER and not (self.ubase <= addr and addr + size <= self.ulimit):
            raise Trap(isa.CAUSE_MEMFAULT, addr, f"user access to 0x{addr:X} outside sandbox")
        if addr >= isa.MMIO_BASE:
            return True
        if write and addr < self.rom_end:
            raise Trap(isa.CAUSE_MEMFAULT, addr, f"write to ROM at 0x{addr:X}")
        return False

    def _mmio(self, addr: int, write: bool, value: int = 0) -> int:
        if self.bus is None:
            raise Trap(isa.CAUSE_MEMFAULT, addr, "no MMIO bus")
        r = self.bus.access(addr, write, value)
        if r is None:
            raise Trap(isa.CAUSE_MEMFAULT, addr, f"unmapped MMIO 0x{addr:X}")
        return r & MASK

    def load32(self, addr: int) -> int:
        if self._check(addr, 4, False):
            return self._mmio(addr, False)
        return int.from_bytes(self.ram[addr:addr + 4], "little")

    def store32(self, addr: int, v: int) -> None:
        if self._check(addr, 4, True):
            self._mmio(addr, True, v)
            return
        self.ram[addr:addr + 4] = (v & MASK).to_bytes(4, "little")

    def load8(self, addr: int) -> int:
        if self._check(addr, 1, False):
            return self._mmio(addr, False) & 0xFF
        return self.ram[addr]

    def store8(self, addr: int, v: int) -> None:
        if self._check(addr, 1, True):
            self._mmio(addr, True, v & 0xFF)
            return
        self.ram[addr] = v & 0xFF

    # ------------------------------------------------------------------ traps
    def _enter_trap(self, cause: int, tval: int, epc: int) -> None:
        self.traps += 1
        self.usp = self.r[SP]
        self.r[SP] = self.ksp
        self.mode = KERNEL
        self.cause, self.tval, self.epc = cause, tval & MASK, epc & MASK
        if self.tvec == 0:
            self._fault(cause, tval, epc, "trap with no TVEC installed")
            return
        self.pc = self.tvec

    def _fault(self, cause: int, tval: int, pc: int, detail: str) -> None:
        self.state = "fault"
        self.fault = {"cause": cause, "name": isa.CAUSE_NAMES.get(cause, str(cause)), "tval": tval & MASK,
                      "pc": pc & MASK, "detail": detail}

    # ------------------------------------------------------------------ flags
    def _zn(self, res: int) -> None:
        self.flags = (FZ if res == 0 else 0) | (FN if res & 0x80000000 else 0)

    def _add(self, x: int, y: int) -> int:
        full = x + y
        res = full & MASK
        v = ((x ^ res) & (y ^ res)) >> 31 & 1
        self.flags = (FZ if res == 0 else 0) | (FN if res & 0x80000000 else 0) | (FC if full > MASK else 0) | (FV if v else 0)
        return res

    def _sub(self, x: int, y: int) -> int:
        res = (x - y) & MASK
        v = ((x ^ y) & (x ^ res)) >> 31 & 1
        self.flags = (FZ if res == 0 else 0) | (FN if res & 0x80000000 else 0) | (FC if x < y else 0) | (FV if v else 0)
        return res

    def _cond(self, mnem: str) -> bool:
        f = self.flags
        z, n, v = bool(f & FZ), bool(f & FN), bool(f & FV)
        return {"JMP": True, "JZ": z, "JNZ": not z, "JLT": n != v, "JGE": n == v,
                "JGT": (not z) and n == v, "JLE": z or n != v}[mnem]

    # ------------------------------------------------------------------ execution
    def run(self, max_cycles: int = 10_000_000) -> str:
        """Run until HALT (kernel), WFI with no input, a kernel fault, or max_cycles more cycles elapse."""
        if self.state in ("halted", "fault"):
            return self.state
        self.state = "running"
        limit = self.cycles + max_cycles
        while self.state == "running":
            if self.cycles >= limit:
                return "limit"
            self.step()
        return self.state

    def step(self) -> None:
        pc = self.pc
        if self.mode == USER and self.uused >= self.ubudget:
            self._enter_trap(isa.CAUSE_BUDGET, self.uused, pc)
            return
        try:
            cost = self._execute(pc)
        except Trap as t:
            if self.mode == USER:
                epc = pc + 8 if t.cause == isa.CAUSE_SYSCALL else pc
                self._enter_trap(t.cause, t.tval, epc)
            else:
                self._fault(t.cause, t.tval, pc, str(t))
            return
        self.cycles += cost
        self.instret += 1
        if self.mode == USER:
            self.uused += cost

    def _execute(self, pc: int) -> int:
        if pc >= isa.MMIO_BASE or pc + 8 > len(self.ram):
            raise Trap(isa.CAUSE_MEMFAULT, pc, f"instruction fetch at 0x{pc:X}")
        if self.mode == USER and not (self.ubase <= pc and pc + 8 <= self.ulimit):
            raise Trap(isa.CAUSE_MEMFAULT, pc, f"user fetch at 0x{pc:X} outside sandbox")
        ram = self.ram
        op, a, b, c = ram[pc], ram[pc + 1], ram[pc + 2], ram[pc + 3]
        imm = int.from_bytes(ram[pc + 4:pc + 8], "little", signed=True)
        info = isa.BY_OP.get(op)
        if info is None:
            raise Trap(isa.CAUSE_ILLEGAL, op, f"invalid opcode 0x{op:02X}")
        mnem, fmt, cost = info
        r = self.r
        if a >= isa.NREGS or c >= isa.NREGS or (b >= isa.NREGS and not (fmt == "MEM" and b == isa.ABS)):
            raise Trap(isa.CAUSE_ILLEGAL, op, "invalid register field")
        npc = pc + 8

        if fmt == "RRR":
            x, y = r[b], r[c]
            if mnem == "ADD":
                res = self._add(x, y)
            elif mnem == "SUB":
                res = self._sub(x, y)
            else:
                if mnem == "MUL":
                    res = (x * y) & MASK
                elif mnem in ("DIV", "MOD"):
                    if y == 0:
                        raise Trap(isa.CAUSE_DIV0, pc, "divide by zero")
                    sx, sy = isa.to_signed(x), isa.to_signed(y)
                    q = abs(sx) // abs(sy)
                    if (sx < 0) != (sy < 0):
                        q = -q
                    res = (q if mnem == "DIV" else sx - q * sy) & MASK
                elif mnem in ("DIVU", "MODU"):
                    if y == 0:
                        raise Trap(isa.CAUSE_DIV0, pc, "divide by zero")
                    res = x // y if mnem == "DIVU" else x % y
                elif mnem == "AND":
                    res = x & y
                elif mnem == "OR":
                    res = x | y
                elif mnem == "XOR":
                    res = x ^ y
                elif mnem == "SHL":
                    res = (x << (y & 31)) & MASK
                else:  # SHR (logical)
                    res = x >> (y & 31)
                self._zn(res)
            r[a] = res
        elif mnem == "MOVI":
            r[a] = imm & MASK
        elif mnem == "MOV":
            r[a] = r[b]
        elif mnem == "ADDI":
            r[a] = self._add(r[b], imm & MASK)
        elif mnem == "CMP":
            self._sub(r[a], r[b])
        elif mnem == "CMPI":
            self._sub(r[a], imm & MASK)
        elif fmt == "MEM":
            addr = imm & MASK if b == isa.ABS else (r[b] + imm) & MASK
            if mnem == "LOAD":
                r[a] = self.load32(addr)
            elif mnem == "STORE":
                self.store32(addr, r[a])
            elif mnem == "LOADB":
                r[a] = self.load8(addr)
            else:
                self.store8(addr, r[a])
        elif fmt == "I" and mnem != "SYSCALL":
            if mnem == "CALL":
                sp = (r[SP] - 4) & MASK
                self.store32(sp, npc)
                r[SP] = sp
                npc = imm & MASK
            elif self._cond(mnem):
                npc = imm & MASK
        elif mnem == "PUSH":
            sp = (r[SP] - 4) & MASK
            self.store32(sp, r[a])
            r[SP] = sp
        elif mnem == "POP":
            v = self.load32(r[SP])
            r[SP] = (r[SP] + 4) & MASK
            r[a] = v
        elif mnem == "RET":
            npc = self.load32(r[SP])
            r[SP] = (r[SP] + 4) & MASK
        elif mnem == "JMPR":
            npc = r[a]
        elif mnem == "CALLR":
            sp = (r[SP] - 4) & MASK
            self.store32(sp, npc)
            r[SP] = sp
            npc = r[a]
        elif mnem == "NOP":
            pass
        elif mnem == "HALT":
            if self.mode == USER:
                raise Trap(isa.CAUSE_HALT, r[0], "guest halt")
            self.state = "halted"
        elif mnem == "SYSCALL":
            raise Trap(isa.CAUSE_SYSCALL, imm, "syscall" if self.mode == USER else "syscall in kernel mode")
        elif self.mode == USER:          # WFI / URUN / URET
            raise Trap(isa.CAUSE_PRIV, op, f"privileged instruction {mnem} in user mode")
        elif mnem == "WFI":
            if not self.input_pending():
                self.state = "idle"
        elif mnem == "URUN":
            target = r[a]
            self.ksp = r[SP]
            for i in range(16):
                r[i] = 0
            r[SP] = self.ulimit
            self.flags = 0
            self.uused = 0
            self.mode = USER
            self.pc = target
            self.cycles += cost
            self.instret += 1
            return 0
        elif mnem == "URET":
            self.ksp = r[SP]
            r[SP] = self.usp
            self.mode = USER
            self.pc = self.epc
            self.cycles += cost
            self.instret += 1
            return 0
        self.pc = npc & MASK
        return cost

    # ------------------------------------------------------------------ state
    def state_dict(self) -> dict:
        return {"r": list(self.r), "pc": self.pc, "flags": self.flags, "mode": self.mode, "cycles": self.cycles,
                "instret": self.instret, "tvec": self.tvec, "cause": self.cause, "epc": self.epc, "tval": self.tval,
                "ubase": self.ubase, "ulimit": self.ulimit, "ubudget": self.ubudget, "uused": self.uused,
                "ksp": self.ksp, "usp": self.usp, "rom_end": self.rom_end, "state": self.state,
                "fault": self.fault, "traps": self.traps}

    def load_state(self, d: dict) -> None:
        if len(d["r"]) != isa.NREGS:
            raise ValueError("bad register file")
        for k, v in d.items():
            setattr(self, k, list(v) if k == "r" else v)
