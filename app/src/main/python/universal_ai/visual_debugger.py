"""Deterministic single-step trace for compiled EMU32 programs."""
from __future__ import annotations

from emulator_system import isa
from emulator_system.cpu import CPU


class VisualDebugger:
    def __init__(self, code: bytes, origin: int = isa.USER_BASE):
        self.cpu = CPU()
        self.origin = origin
        self.end = origin + len(code)
        self.cpu.ram[origin:self.end] = code
        self.cpu.pc = origin
        self.cpu.r[isa.SP] = isa.RAM_SIZE - 4
        self.history: list[dict] = []

    def step(self) -> dict:
        cpu = self.cpu
        if cpu.state != "running":
            return {"done": True, "state": cpu.state, "pc": cpu.pc}
        pc = cpu.pc
        raw = bytes(cpu.ram[pc:pc + isa.INSN_SIZE])
        before = list(cpu.r)
        cycles_before = cpu.cycles
        decoded = isa.decode(raw)
        info = isa.BY_OP.get(decoded[0])
        mnemonic = info[0] if info else f"ILLEGAL 0x{decoded[0]:02X}"
        try:
            cpu.step()
            error = None
        except Exception as exc:
            error = str(exc)
            cpu.state = "fault"
            cpu.fault = {"detail": error, "pc": pc}
        changed = {isa.reg_name(i): {"before": before[i], "after": cpu.r[i]}
                   for i in range(len(before)) if before[i] != cpu.r[i]}
        row = {
            "index": len(self.history), "pc": pc, "next_pc": cpu.pc,
            "instruction": mnemonic, "raw": raw.hex(),
            "registers": changed, "all_registers": {
                isa.reg_name(i): cpu.r[i] for i in range(len(cpu.r))
            },
            "cycles": cpu.cycles - cycles_before, "total_cycles": cpu.cycles,
            "flags": cpu.flags, "state": cpu.state, "fault": cpu.fault,
            "done": cpu.state in ("halted", "fault")
        }
        self.history.append(row)
        return row

    def run(self, limit: int = 1000) -> list[dict]:
        rows = []
        for _ in range(limit):
            row = self.step()
            if row.get("done"):
                break
            rows.append(row)
        return rows

    def state(self) -> dict:
        return {
            "pc": self.cpu.pc, "cycles": self.cpu.cycles,
            "state": self.cpu.state, "registers": {
                isa.reg_name(i): self.cpu.r[i] for i in range(len(self.cpu.r))
            },
            "history": list(self.history)
        }
