"""Memory-mapped I/O bus and the small on-board devices (clock/cycle timer, RNG, CPU control block).

MMIO map (all registers 32-bit, kernel mode only; user mode cannot reach 0xF000+):

    0xF000 UART      +0 TX (w: send byte)  +4 RX (r: pop byte, 0xFFFFFFFF if empty)  +8 RXCNT (r)  +C TXCNT (r)
    0xF100 DISK      +0 SECTOR  +4 DMA_ADDR  +8 COUNT  +C CMD (w: 1=read 2=write)  +10 STATUS (0 ok,1 bad sector,2 bad dma)
                     +14 NSECTORS (r)  +18 READS (r)  +1C WRITES (r)
    0xF200 CLOCK     +0 CYCLES_LO  +4 CYCLES_HI  +8 INSTRET_LO
    0xF300 RNG       +0 DATA (r: next xorshift32)  +4 SEED (w)
    0xF400 CPUCTL    +0 TVEC  +4 CAUSE  +8 EPC  +C TVAL  +10 UBASE  +14 ULIMIT  +18 UBUDGET  +1C UUSED (r)
                     +20 ROM_END (r)  +24 TRAPS (r)
"""
from __future__ import annotations

MASK = 0xFFFFFFFF


class Device:
    name = "device"
    base = 0
    size = 0x100

    def read(self, off: int) -> int | None:
        return None

    def write(self, off: int, value: int) -> bool:
        return False


class Bus:
    def __init__(self, devices: list[Device]):
        self.devices = sorted(devices, key=lambda d: d.base)
        self.accesses = 0

    def access(self, addr: int, write: bool, value: int = 0) -> int | None:
        for d in self.devices:
            if d.base <= addr < d.base + d.size:
                off = addr - d.base
                if off % 4:
                    return None
                self.accesses += 1
                if write:
                    return 0 if d.write(off, value & MASK) else None
                return d.read(off)
        return None


class Clock(Device):
    name, base = "clock", 0xF200

    def __init__(self, cpu):
        self.cpu = cpu

    def read(self, off):
        return {0: self.cpu.cycles & MASK, 4: (self.cpu.cycles >> 32) & MASK, 8: self.cpu.instret & MASK}.get(off)


class RNG(Device):
    """xorshift32 entropy device. Seeded => fully reproducible runs."""
    name, base = "rng", 0xF300

    def __init__(self, seed: int = 0x5EED):
        self.state = (seed & MASK) or 1

    def next(self) -> int:
        x = self.state
        x ^= (x << 13) & MASK
        x ^= x >> 17
        x ^= (x << 5) & MASK
        self.state = x & MASK
        return self.state

    def read(self, off):
        return self.next() if off == 0 else None

    def write(self, off, value):
        if off == 4:
            self.state = value or 1
            return True
        return False


class CpuControl(Device):
    name, base = "cpuctl", 0xF400
    _RW = {0: "tvec", 4: "cause", 8: "epc", 0xC: "tval", 0x10: "ubase", 0x14: "ulimit", 0x18: "ubudget"}
    _RO = {0x1C: "uused", 0x20: "rom_end", 0x24: "traps"}

    def __init__(self, cpu):
        self.cpu = cpu

    def read(self, off):
        attr = self._RW.get(off) or self._RO.get(off)
        return getattr(self.cpu, attr) & MASK if attr else None

    def write(self, off, value):
        attr = self._RW.get(off)
        if not attr:
            return False
        setattr(self.cpu, attr, value)
        return True
