"""Virtual block disk: 512-byte sectors, DMA to/from guest RAM, backed by a flat binary image file.

Writes go straight through to the image file, so the guest's data survives the emulator process.
"""
from __future__ import annotations

import os
from pathlib import Path

from .mmio import Device

SECTOR = 512
ST_OK, ST_BAD_SECTOR, ST_BAD_DMA = 0, 1, 2


class Disk(Device):
    name, base = "disk", 0xF100

    def __init__(self, path: str | os.PathLike | None = None, sectors: int = 256, data: bytes | None = None):
        self.path = Path(path) if path else None
        self.sectors = sectors
        if data is not None:
            if len(data) != sectors * SECTOR:
                raise ValueError("disk image size does not match sector count")
            self.data = bytearray(data)
            self.flush()
        elif self.path and self.path.exists():
            raw = self.path.read_bytes()
            if len(raw) != sectors * SECTOR:
                raise ValueError(f"{self.path}: expected {sectors * SECTOR} bytes, found {len(raw)}")
            self.data = bytearray(raw)
        else:
            self.data = bytearray(sectors * SECTOR)
            self.flush()
        self.cpu = None
        self.sector = self.dma = self.status = 0
        self.count = 1
        self.reads = self.writes = 0

    def flush(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_bytes(self.data)
            os.replace(tmp, self.path)

    def read_sector(self, n: int) -> bytes:
        return bytes(self.data[n * SECTOR:(n + 1) * SECTOR])

    def _xfer(self, cmd: int) -> None:
        cpu, n, cnt = self.cpu, self.sector, self.count
        if cnt < 1 or n + cnt > self.sectors:
            self.status = ST_BAD_SECTOR
            return
        size = cnt * SECTOR
        lo, hi = self.dma, self.dma + size
        if hi > 0xF000 or (cmd == 1 and lo < cpu.rom_end):
            self.status = ST_BAD_DMA
            return
        d0 = n * SECTOR
        if cmd == 1:
            cpu.ram[lo:hi] = self.data[d0:d0 + size]
            self.reads += cnt
        else:
            self.data[d0:d0 + size] = cpu.ram[lo:hi]
            self.writes += cnt
            self.flush()
        self.status = ST_OK

    def read(self, off):
        return {0: self.sector, 4: self.dma, 8: self.count, 0xC: 0, 0x10: self.status, 0x14: self.sectors,
                0x18: self.reads, 0x1C: self.writes}.get(off)

    def write(self, off, value):
        if off == 0:
            self.sector = value
        elif off == 4:
            self.dma = value
        elif off == 8:
            self.count = value
        elif off == 0xC:
            if value in (1, 2):
                self._xfer(value)
            else:
                self.status = ST_BAD_SECTOR
        else:
            return False
        return True

    def regs_dict(self) -> dict:
        return {"sector": self.sector, "dma": self.dma, "count": self.count, "status": self.status,
                "reads": self.reads, "writes": self.writes, "sectors": self.sectors}

    def load_regs(self, d: dict) -> None:
        for k in ("sector", "dma", "count", "status", "reads", "writes"):
            setattr(self, k, d[k])
