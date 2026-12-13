r"""Virtual UART and a VT100-style terminal emulator.

UART: RX ring (host -> guest) and TX log (guest -> host) behind MMIO registers at 0xF000.
Terminal: 80x24 character grid with a cursor; understands \n \r \b \t and the ANSI CSI sequences
ESC[2J (clear), ESC[H / ESC[r;cH (cursor position), ESC[K (erase to end of line), ESC[...m (SGR, ignored).
"""
from __future__ import annotations

from collections import deque

from .mmio import Device

TX_TAIL_MAX = 1 << 16


class Terminal:
    def __init__(self, cols: int = 80, rows: int = 24):
        self.cols, self.rows = cols, rows
        self.clear()
        self.esc = ""          # pending escape sequence
        self.scrolled = 0
        self.bytes_in = 0

    def clear(self) -> None:
        self.grid = [[" "] * self.cols for _ in range(self.rows)]
        self.x = self.y = 0

    def _scroll(self) -> None:
        self.grid.pop(0)
        self.grid.append([" "] * self.cols)
        self.scrolled += 1

    def _newline(self) -> None:
        self.x = 0
        if self.y == self.rows - 1:
            self._scroll()
        else:
            self.y += 1

    def feed(self, data: bytes) -> None:
        for byte in data:
            self.bytes_in += 1
            ch = chr(byte)
            if self.esc:
                self.esc += ch
                if self.esc == "\x1b[" or (len(self.esc) > 2 and not ch.isalpha()):
                    if len(self.esc) > 16:
                        self.esc = ""
                    continue
                if len(self.esc) == 2 and ch != "[":
                    self.esc = ""
                    continue
                self._csi(self.esc[2:-1], ch)
                self.esc = ""
                continue
            if ch == "\x1b":
                self.esc = ch
            elif ch == "\n":
                self._newline()
            elif ch == "\r":
                self.x = 0
            elif ch == "\b":
                self.x = max(0, self.x - 1)
            elif ch == "\t":
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif 32 <= byte < 127 or byte >= 160:
                if self.x >= self.cols:
                    self._newline()
                self.grid[self.y][self.x] = ch
                self.x += 1

    def _csi(self, params: str, final: str) -> None:
        nums = [int(p) if p.isdigit() else 0 for p in params.split(";")] if params else []
        if final == "J" and (nums or [0])[0] == 2:
            self.clear()
        elif final == "H":
            row = (nums[0] if len(nums) > 0 and nums[0] else 1) - 1
            col = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
            self.y, self.x = min(max(row, 0), self.rows - 1), min(max(col, 0), self.cols - 1)
        elif final == "K":
            for i in range(self.x, self.cols):
                self.grid[self.y][i] = " "
        # SGR (m) and anything else: accepted and ignored

    def lines(self) -> list[str]:
        return ["".join(r).rstrip() for r in self.grid]

    def screen(self) -> str:
        ls = self.lines()
        while ls and not ls[-1]:
            ls.pop()
        return "\n".join(ls)

    def state_dict(self) -> dict:
        return {"cols": self.cols, "rows": self.rows, "grid": ["".join(r) for r in self.grid], "x": self.x, "y": self.y,
                "esc": self.esc, "scrolled": self.scrolled, "bytes_in": self.bytes_in}

    def load_state(self, d: dict) -> None:
        self.cols, self.rows = d["cols"], d["rows"]
        self.grid = [list(row) for row in d["grid"]]
        self.x, self.y, self.esc, self.scrolled, self.bytes_in = d["x"], d["y"], d["esc"], d["scrolled"], d["bytes_in"]


class UART(Device):
    name, base = "uart", 0xF000

    def __init__(self, terminal: Terminal | None = None):
        self.terminal = terminal
        self.rx: deque[int] = deque()
        self.tx_tail = bytearray()
        self.tx_total = 0
        self.rx_total = 0

    # host side
    def send(self, data: bytes, echo: bool = True) -> None:
        """Host types bytes into the guest's RX ring (with local echo onto the terminal, like a real terminal)."""
        self.rx.extend(data)
        self.rx_total += len(data)
        if echo and self.terminal:
            self.terminal.feed(data)

    def output_since(self, mark: int) -> bytes:
        n = self.tx_total - mark
        if n < 0 or n > len(self.tx_tail):
            raise ValueError("output mark is outside the retained TX window")
        return bytes(self.tx_tail[len(self.tx_tail) - n:]) if n else b""

    # guest side (MMIO)
    def read(self, off):
        if off == 4:
            return self.rx.popleft() if self.rx else 0xFFFFFFFF
        if off == 8:
            return len(self.rx)
        if off == 0xC:
            return self.tx_total & 0xFFFFFFFF
        return None

    def write(self, off, value):
        if off != 0:
            return False
        b = bytes((value & 0xFF,))
        self.tx_tail += b
        if len(self.tx_tail) > TX_TAIL_MAX:
            del self.tx_tail[:len(self.tx_tail) - TX_TAIL_MAX]
        self.tx_total += 1
        if self.terminal:
            self.terminal.feed(b)
        return True

    def state_dict(self) -> dict:
        return {"rx": bytes(self.rx).hex(), "tx_tail": bytes(self.tx_tail).hex(), "tx_total": self.tx_total,
                "rx_total": self.rx_total}

    def load_state(self, d: dict) -> None:
        self.rx = deque(bytes.fromhex(d["rx"]))
        self.tx_tail = bytearray(bytes.fromhex(d["tx_tail"]))
        self.tx_total, self.rx_total = d["tx_total"], d["rx_total"]
