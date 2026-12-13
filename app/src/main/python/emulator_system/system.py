"""The emulated machine: CPU + RAM + MMIO bus + UART/terminal + disk + clock + RNG, running the kernel ROM.

Host code never executes system logic itself. A request is: bytes into the UART RX ring -> run the CPU until
the kernel executes WFI with an empty RX ring -> bytes out of the UART TX log.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from . import isa
from .asm import Program, assemble
from .cpu import CPU
from .disk import Disk
from .mmio import RNG, Bus, Clock, CpuControl
from .rom import build_rom
from .terminal import UART, Terminal

PROMPT = "> "
DEFAULT_SEED = 0x5EED
REQUEST_CYCLE_LIMIT = 20_000_000


class MachineError(Exception):
    pass


@dataclass
class Reply:
    text: str

    @property
    def ok(self) -> bool:
        return self.text.startswith("OK")

    @property
    def body(self) -> str:
        return self.text[3:] if self.text.startswith("OK ") else self.text[2:] if self.text.startswith("OK") else self.text

    def fields(self) -> dict[str, str]:
        """Parse 'k=v' tokens (values without spaces), e.g. 'OK exit=5 cycles=120 out=hi'."""
        out = {}
        for tok in self.text.split(" "):
            if "=" in tok:
                k, _, v = tok.partition("=")
                out[k] = v
        return out


class Machine:
    def __init__(self, disk_path: str | Path | None = None, *, seed: int = DEFAULT_SEED, disk_sectors: int = 256,
                 disk_data: bytes | None = None, rom: Program | None = None, boot: bool = True):
        self.rom = rom or build_rom()
        self.cpu = CPU()
        self.terminal = Terminal()
        self.uart = UART(self.terminal)
        self.disk = Disk(disk_path, disk_sectors, data=disk_data)
        self.disk.cpu = self.cpu
        self.rng = RNG(seed)
        self.seed = seed
        self.bus = Bus([self.uart, self.disk, Clock(self.cpu), self.rng, CpuControl(self.cpu)])
        self.cpu.bus = self.bus
        self.cpu.input_pending = lambda: bool(self.uart.rx)
        self.transcript: list[tuple[str, str]] = []
        self.banner = ""
        self._power_on()
        if boot:
            self.banner = self.boot()

    # -------------------------------------------------------------- lifecycle
    def _power_on(self) -> None:
        self.cpu.reset()
        self.cpu.ram[:] = bytes(len(self.cpu.ram))
        code = self.rom.code
        self.cpu.ram[self.rom.origin:self.rom.origin + len(code)] = code
        self.cpu.rom_end = self.rom.origin + len(code)
        self.cpu.pc = self.rom.origin

    def boot(self) -> str:
        mark = self.uart.tx_total
        self._run()
        return self._strip_prompt(self.uart.output_since(mark).decode("latin-1"))

    def reboot(self) -> str:
        """Cold reset: RAM wiped, ROM reloaded, CPU reset; the disk image (and so the KV store) survives."""
        self._power_on()
        self.banner = self.boot()
        return self.banner

    def _run(self, limit: int = REQUEST_CYCLE_LIMIT) -> None:
        st = self.cpu.run(limit)
        if st == "idle":
            return
        if st == "fault":
            raise MachineError(f"kernel fault: {self.cpu.fault}")
        if st == "limit":
            raise MachineError(f"kernel did not return to idle within {limit} cycles (pc=0x{self.cpu.pc:X})")
        raise MachineError(f"machine {st}")

    @staticmethod
    def _strip_prompt(s: str) -> str:
        if s.endswith(PROMPT):
            s = s[:-len(PROMPT)]
        return s[:-1] if s.endswith("\n") else s

    # -------------------------------------------------------------- requests
    def request(self, line: str, *, cycle_limit: int = REQUEST_CYCLE_LIMIT) -> Reply:
        if "\n" in line or "\r" in line:
            raise ValueError("one line per request")
        data = line.encode("latin-1")
        mark = self.uart.tx_total
        self.uart.send(data + b"\n")
        self._run(cycle_limit)
        text = self._strip_prompt(self.uart.output_since(mark).decode("latin-1"))
        self.transcript.append((line, text))
        return Reply(text)

    def type(self, text: str) -> str:
        """Scripted terminal session: type raw text (may span lines), run, return the guest's output."""
        mark = self.uart.tx_total
        self.uart.send(text.encode("latin-1"))
        self._run()
        return self.uart.output_since(mark).decode("latin-1")

    # convenience wrappers (each is just a UART line)
    def ping(self) -> Reply: return self.request("PING")
    def status(self) -> Reply: return self.request("STATUS")
    def set(self, key: str, value: str) -> Reply: return self.request(f"SET {key} {value}")
    def get(self, key: str) -> Reply: return self.request(f"GET {key}")
    def delete(self, key: str) -> Reply: return self.request(f"DEL {key}")
    def list(self) -> Reply: return self.request("LIST")
    def regs(self) -> Reply: return self.request("REGS")
    def mem(self, addr: int, length: int) -> Reply: return self.request(f"MEM {addr:x} {length}")
    def reset_store(self) -> Reply: return self.request("RESET")

    def exec_code(self, code: bytes) -> Reply:
        return self.request("EXEC " + code.hex())

    def exec_asm(self, source: str) -> Reply:
        return self.exec_code(assemble_guest(source).code)

    def keys(self) -> list[str]:
        r = self.list()
        parts = r.body.split(" ")
        return parts[1:] if r.ok else []

    def screen(self) -> str:
        return self.terminal.screen()

    # -------------------------------------------------------------- state
    def state_dict(self) -> dict:
        return {"cpu": self.cpu.state_dict(), "uart": self.uart.state_dict(), "terminal": self.terminal.state_dict(),
                "rng": {"state": self.rng.state, "seed": self.seed}, "disk_regs": self.disk.regs_dict(),
                "bus": {"accesses": self.bus.accesses}, "rom_sha256": hashlib.sha256(self.rom.code).hexdigest()}

    def digest(self) -> str:
        """SHA-256 over the complete machine state (registers, RAM, devices, disk image)."""
        h = hashlib.sha256()
        h.update(json.dumps(self.state_dict(), sort_keys=True, separators=(",", ":")).encode())
        h.update(hashlib.sha256(bytes(self.cpu.ram)).digest())
        h.update(hashlib.sha256(bytes(self.disk.data)).digest())
        return h.hexdigest()

    @classmethod
    def from_state(cls, state: dict, ram: bytes, disk: bytes, disk_path: str | Path | None = None) -> "Machine":
        rom = build_rom()
        if state["rom_sha256"] != hashlib.sha256(rom.code).hexdigest():
            raise MachineError("snapshot was taken with a different ROM")
        sectors = state["disk_regs"]["sectors"]
        m = cls(disk_path, seed=state["rng"]["seed"], disk_sectors=sectors, disk_data=disk, rom=rom, boot=False)
        if len(ram) != len(m.cpu.ram):
            raise MachineError("RAM image has the wrong size")
        m.cpu.ram[:] = ram
        m.cpu.load_state(state["cpu"])
        m.uart.load_state(state["uart"])
        m.terminal.load_state(state["terminal"])
        m.rng.state = state["rng"]["state"]
        m.disk.load_regs(state["disk_regs"])
        m.bus.accesses = state["bus"]["accesses"]
        return m


def assemble_guest(source: str) -> Program:
    """Assemble a guest program for the sandbox slot (origin USER_BASE unless the source sets .org)."""
    return assemble(source, origin=isa.USER_BASE)
