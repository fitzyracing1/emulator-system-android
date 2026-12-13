"""emusys - System on an Emulator

  machine (state lives in a directory: identity.json, disk.img, machine.emusys)
    init --dir D [--seed N] [--force]     new machine: format + boot, write the signed snapshot
    boot --dir D                          cold reboot (RAM wiped, ROM reloaded, disk kept); prints the banner
    ping | status | list | regs | help --dir D
    set --dir D KEY VALUE...    get --dir D KEY    del --dir D KEY    mem --dir D ADDR_HEX LEN    reset --dir D
    exec --dir D (FILE.asm | --hex HEX | --bin FILE | --example NAME)   run a guest program in the sandbox
    store --dir D KEY FILE.asm            assemble and store a program in the KV store (then: run --dir D KEY)
    run --dir D KEY                       run a program stored in the KV store
    send --dir D LINE                     raw line to the kernel over the virtual UART
    term --dir D [--script FILE]          terminal session (stdin or script), prints the 80x24 screen
    screen --dir D                        print the virtual terminal screen
  snapshots
    snapshot --dir D --out F    verify F [--dir D | --pubkey HEX]    restore F --dir D
  toolchain
    asm FILE.asm [-o OUT.bin] [--origin N] [--hex]    disasm FILE.bin [--origin N] [--listing]
    rom [--listing | --source]            the kernel ROM    examples [--out DIR]   sample guest programs
  demo [--artifacts DIR] [--quiet]        end-to-end demo (all checks live)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from . import isa
from . import programs as P
from . import snapshot as S
from .asm import AsmError, assemble, disassemble_text
from .rom import KERNEL_SOURCE, build_rom
from .system import Machine, MachineError, assemble_guest

ROOT = Path(__file__).resolve().parent.parent


def _paths(d: str) -> tuple[Path, Path, Path]:
    p = Path(d)
    return p / "identity.json", p / "machine.emusys", p / "disk.img"


def _load(d: str) -> tuple[Machine, S.Identity]:
    idp, snap, disk = _paths(d)
    if not snap.exists():
        raise SystemExit(f"no machine in {d} (run: emusys init --dir {d})")
    ident = S.Identity.load(idp)
    manifest, _ = S.read_bundle(snap)
    want = manifest.get("parts", {}).get("disk.bin", {}).get("sha256")
    if not disk.exists() or hashlib.sha256(disk.read_bytes()).hexdigest() != want:
        raise SystemExit(f"{disk} does not match the signed snapshot (tampered or out of sync); refusing to run")
    return S.load(snap, ident.public, disk_path=disk), ident


def _save(d: str, m: Machine, ident: S.Identity) -> None:
    S.save(m, _paths(d)[1], ident)


def _req(d: str, line: str) -> int:
    m, ident = _load(d)
    r = m.request(line)
    _save(d, m, ident)
    print(r.text)
    return 0 if r.ok else 2


def _guest_code(a) -> bytes:
    if a.hex:
        return bytes.fromhex(a.hex)
    if a.bin:
        return Path(a.bin).read_bytes()
    if a.example:
        if a.example not in P.EXAMPLES:
            raise SystemExit(f"unknown example {a.example!r}; have: {', '.join(P.EXAMPLES)}")
        return assemble_guest(P.EXAMPLES[a.example]).code
    if a.file:
        return assemble_guest(Path(a.file).read_text()).code
    raise SystemExit("exec needs FILE.asm, --hex, --bin or --example")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="emusys", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def dir_cmd(name):
        s = sub.add_parser(name)
        s.add_argument("--dir", required=True)
        return s

    s = dir_cmd("init"); s.add_argument("--seed", type=lambda x: int(x, 0), default=0x5EED); s.add_argument("--force", action="store_true")
    dir_cmd("boot")
    for n in ("ping", "status", "list", "regs", "help", "reset", "screen"):
        dir_cmd(n)
    s = dir_cmd("set"); s.add_argument("key"); s.add_argument("value", nargs="*")
    s = dir_cmd("get"); s.add_argument("key")
    s = dir_cmd("del"); s.add_argument("key")
    s = dir_cmd("mem"); s.add_argument("addr"); s.add_argument("length", type=int)
    s = dir_cmd("exec"); s.add_argument("file", nargs="?"); s.add_argument("--hex"); s.add_argument("--bin"); s.add_argument("--example")
    s = dir_cmd("store"); s.add_argument("key"); s.add_argument("file")
    s = dir_cmd("run"); s.add_argument("key")
    s = dir_cmd("send"); s.add_argument("line", nargs="+")
    s = dir_cmd("term"); s.add_argument("--script")
    s = dir_cmd("snapshot"); s.add_argument("--out", required=True)
    s = sub.add_parser("verify"); s.add_argument("file"); s.add_argument("--dir"); s.add_argument("--pubkey")
    s = dir_cmd("restore"); s.add_argument("file")
    s = sub.add_parser("asm"); s.add_argument("file"); s.add_argument("-o", "--out"); s.add_argument("--origin", type=lambda x: int(x, 0), default=None); s.add_argument("--hex", action="store_true")
    s = sub.add_parser("disasm"); s.add_argument("file"); s.add_argument("--origin", type=lambda x: int(x, 0), default=isa.USER_BASE); s.add_argument("--listing", action="store_true")
    s = sub.add_parser("rom"); s.add_argument("--listing", action="store_true"); s.add_argument("--source", action="store_true")
    s = sub.add_parser("examples"); s.add_argument("--out")
    s = sub.add_parser("demo"); s.add_argument("--artifacts", default=str(ROOT / "artifacts")); s.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    try:
        return _dispatch(a)
    except (AsmError, S.SnapshotError, MachineError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _dispatch(a) -> int:
    c = a.cmd
    if c == "init":
        idp, snap, disk = _paths(a.dir)
        if snap.exists() and not a.force:
            raise SystemExit(f"{a.dir} already has a machine (use --force to replace it)")
        Path(a.dir).mkdir(parents=True, exist_ok=True)
        if disk.exists() and a.force:
            disk.unlink()
        ident = S.Identity.load(idp) if idp.exists() else S.Identity.generate("emusys")
        ident.save(idp)
        m = Machine(disk, seed=a.seed)
        _save(a.dir, m, ident)
        print(m.screen())
        print(f"\nmachine ready in {a.dir}  signer={ident.public.hex()[:16]}...  boot cycles={m.cpu.cycles}")
        return 0
    if c == "boot":
        m, ident = _load(a.dir)
        banner = m.reboot()
        _save(a.dir, m, ident)
        print(banner.split("\x1b[H")[-1])
        return 0
    simple = {"ping": "PING", "status": "STATUS", "list": "LIST", "regs": "REGS", "help": "HELP", "reset": "RESET"}
    if c in simple:
        return _req(a.dir, simple[c])
    if c == "set":
        return _req(a.dir, f"SET {a.key} {' '.join(a.value)}".rstrip())
    if c in ("get", "del", "run"):
        return _req(a.dir, f"{c.upper()} {a.key}")
    if c == "mem":
        return _req(a.dir, f"MEM {a.addr.lower().removeprefix('0x')} {a.length}")
    if c == "exec":
        return _req(a.dir, "EXEC " + _guest_code(a).hex())
    if c == "store":
        return _req(a.dir, f"SET {a.key} " + assemble_guest(Path(a.file).read_text()).code.hex())
    if c == "send":
        return _req(a.dir, " ".join(a.line))
    if c == "screen":
        m, _ = _load(a.dir)
        print(m.screen())
        return 0
    if c == "term":
        m, ident = _load(a.dir)
        src = open(a.script) if a.script else sys.stdin
        interactive = not a.script and sys.stdin.isatty()
        if interactive:
            print(m.screen(), end=" ", flush=True)
        rc = 0
        for raw in src:
            line = raw.rstrip("\r\n")
            if line.lower() in ("exit", "quit"):
                break
            r = m.request(line)
            if interactive:
                print(r.text + ("\n> " if r.text else "> "), end="", flush=True)
            rc = rc or (0 if r.ok or not line else 2)
        if a.script:
            src.close()
        _save(a.dir, m, ident)
        if not interactive:
            print(m.screen())
        return rc
    if c == "snapshot":
        m, ident = _load(a.dir)
        man = S.save(m, a.out, ident)
        print(f"wrote {a.out}  state={man['state_digest'][:16]}  pc=0x{m.cpu.pc:X}  cycles={m.cpu.cycles}")
        return 0
    if c == "verify":
        pub = bytes.fromhex(a.pubkey) if a.pubkey else (S.Identity.load(_paths(a.dir)[0]).public if a.dir else None)
        try:
            man = S.verify(a.file, pub)
        except S.SnapshotError as e:
            print(f"INVALID: {e}")
            return 3
        pinned = "pinned signer" if pub else "UNPINNED (signature valid for the embedded key only)"
        print(f"VALID  {pinned}  signer={man['signer'][:16]}...  state={man['state_digest'][:16]}  "
              f"cycles={man['summary']['cycles']}")
        return 0
    if c == "restore":
        idp, snap, disk = _paths(a.dir)
        ident = S.Identity.load(idp)
        S.load(a.file, ident.public, disk_path=disk)  # verifies, then writes disk.img
        m = S.load(a.file, ident.public)
        _save(a.dir, m, ident)
        print(f"restored {a.file} into {a.dir}  state={m.digest()[:16]}")
        return 0
    if c == "asm":
        src = Path(a.file).read_text()
        prog = assemble(src, origin=a.origin if a.origin is not None else 0) if a.origin is not None or ".org" in src else assemble_guest(src)
        if a.hex:
            print(prog.hex())
        if a.out:
            Path(a.out).write_bytes(prog.code)
        if not a.hex:
            print(f"{len(prog.code)} bytes at 0x{prog.origin:X}" + (f" -> {a.out}" if a.out else ""))
        return 0
    if c == "disasm":
        print(disassemble_text(Path(a.file).read_bytes(), a.origin, listing=a.listing), end="")
        return 0
    if c == "rom":
        rom = build_rom()
        if a.source:
            print(KERNEL_SOURCE)
        elif a.listing:
            print(disassemble_text(rom.code, 0, listing=True), end="")
        else:
            print(f"kernel ROM v1.0: {len(rom.code)} bytes, {rom.text_size // 8} instructions, "
                  f"sha256={hashlib.sha256(rom.code).hexdigest()}")
        return 0
    if c == "examples":
        for name, src in {**P.EXAMPLES, **{f"hostile_{k}": v for k, v in P.HOSTILE.items()}}.items():
            if a.out:
                Path(a.out).mkdir(parents=True, exist_ok=True)
                (Path(a.out) / f"{name}.asm").write_text(src)
            print(name)
        return 0
    if c == "demo":
        from .demo import run_demo
        s = run_demo(a.artifacts, quiet=a.quiet)
        if a.quiet:
            print(f"{s['passed']}/{s['total']} checks passed")
        return 0 if s["passed"] == s["total"] else 1
    raise SystemExit(f"unknown command {c}")
