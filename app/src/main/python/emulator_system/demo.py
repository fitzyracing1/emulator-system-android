"""End-to-end demo: boot ROM -> terminal commands -> guest bytecode -> disk persistence -> signed snapshot ->
tamper rejection -> restore -> deterministic replay. Every check is evaluated live; the run fails if any check fails."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import programs as P
from . import snapshot as S
from .asm import assemble, disassemble_text
from .rom import KERNEL_SOURCE, build_rom
from .system import Machine, assemble_guest

SEED = 0xC0FFEE


class Checks:
    def __init__(self, out=print):
        self.items: list[dict] = []
        self.out = out

    def __call__(self, name: str, ok: bool, detail: str = "") -> bool:
        self.items.append({"check": name, "ok": bool(ok), "detail": detail})
        self.out(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -- {detail}" if detail else ""))
        return ok

    @property
    def passed(self) -> int:
        return sum(i["ok"] for i in self.items)


def _rejects(fn) -> tuple[bool, str]:
    try:
        fn()
    except S.SnapshotError as e:
        return True, str(e)
    return False, "accepted!"


def run_demo(artifacts: str | Path, quiet: bool = False) -> dict:
    out = (lambda *a, **k: None) if quiet else print
    art = Path(artifacts)
    art.mkdir(parents=True, exist_ok=True)
    for f in ("demo-disk.img", "replay-a.img", "replay-b.img"):
        (art / f).unlink(missing_ok=True)
    c = Checks(out)
    t0 = time.perf_counter()
    owner, attacker = S.Identity.from_label("emusys-demo-owner"), S.Identity.from_label("emusys-demo-attacker")

    out("== 1. ROM: assemble the kernel, disassemble it, reassemble it")
    rom = build_rom()
    rt = assemble(disassemble_text(rom.code, 0))
    c("kernel ROM assembles", len(rom.code) > 0, f"{len(rom.code)} bytes, {rom.text_size // 8} instructions")
    c("disassembler round-trip is byte-exact", rt.code == rom.code, hashlib.sha256(rom.code).hexdigest()[:16])
    (art / "kernel.asm").write_text(KERNEL_SOURCE)
    (art / "kernel.lst").write_text(disassemble_text(rom.code, 0, listing=True))
    (art / "kernel.bin").write_bytes(rom.code)

    out("== 2. boot the emulated machine (ROM runs inside the virtual CPU)")
    m = Machine(art / "demo-disk.img", seed=SEED)
    c("boot banner over the virtual UART", "EMUSYS ROM v1.0" in m.banner and m.banner.endswith("boot #1"),
      m.banner.split("\x1b[H")[-1])
    c("CPU parked in WFI waiting for the terminal", m.cpu.state == "idle", f"{m.cpu.cycles} cycles to boot")

    out("== 3. virtual terminal session")
    session = []

    def say(line):
        r = m.request(line)
        session.append({"in": line, "out": r.text})
        out(f"     > {line[:70]}{'...' if len(line) > 70 else ''}\n       {r.text[:110]}")
        return r

    c("PING", say("PING").text == "OK PONG")
    say("SET greeting hello from inside an emulator")
    say("SET owner joshua")
    say("SET temp 21C")
    c("GET returns the stored value", say("GET greeting").text == "OK hello from inside an emulator")
    c("LIST", say("LIST").text == "OK 3 greeting owner temp")
    c("DEL then GET -> not found", say("DEL temp").ok and say("GET temp").text == "ERR not found")
    c("unknown command is rejected by the kernel", say("FROB").text == "ERR unknown command")

    out("== 4. assemble guest bytecode and run it in the sandbox slot")
    results = {}
    for name, src in P.EXAMPLES.items():
        code = assemble_guest(src).code
        (art / f"{name}.asm").write_text(src)
        (art / f"{name}.bin").write_bytes(code)
        results[name] = say("EXEC " + code.hex())
    f = results["fib"].fields()
    c("fib(24) computed by guest code", f.get("exit") == "46368" and f.get("out") == "fib24=46368", results["fib"].text)
    c("recursive factorial via CALL/RET/PUSH/POP", results["fact"].fields().get("exit") == "3628800")
    c("guest syscalls putc/write/exit", results["hello"].text.startswith("OK exit=7 ") and results["hello"].text.endswith("out=hello, guest!"))
    say("SET prog.fact " + assemble_guest(P.FACT).code.hex())
    c("RUN a program stored in the disk-backed KV store", say("RUN prog.fact").fields().get("exit") == "3628800")

    out("== 5. hostile guests are contained")
    want = {"spin": "budget", "peek_kernel": "memfault", "poke_rom": "memfault", "poke_uart": "memfault",
            "priv_urun": "priv", "div_zero": "div0", "bad_write": "badaddr", "bad_syscall": "badsyscall",
            "stack_smash": "memfault"}
    contained = []
    for name, src in P.HOSTILE.items():
        r = say("EXEC " + assemble_guest(src).code.hex())
        contained.append(r.fields().get("trap") == want[name])
    c("9 hostile guests trapped (budget, memfault x4, priv, div0, badaddr, badsyscall)", all(contained),
      f"{sum(contained)}/{len(contained)}")
    c("kernel still healthy afterwards", say("PING").text == "OK PONG" and say("GET owner").text == "OK joshua")
    regs = say("REGS")
    c("REGS shows the last guest's trapped registers", regs.ok and "R0=" in regs.text)
    c("MEM inspects emulated RAM (ROM entry bytes)", say("MEM 0 8").text == "OK 00000000:" + rom.code[:8].hex())

    out("== 6. persistence: cold reboot from the disk image alone")
    banner = m.reboot()
    c("reboot increments the on-disk boot counter", banner.endswith("boot #2"))
    c("KV data survived in the disk image", m.get("greeting").text == "OK hello from inside an emulator")
    m2 = Machine(art / "demo-disk.img", seed=SEED)
    c("a brand-new machine on the same image sees the data", m2.get("owner").text == "OK joshua" and m2.banner.endswith("boot #3"))
    m = m2
    st = m.status()
    out(f"     > STATUS\n       {st.text}")

    out("== 7. signed snapshot")
    bundle = art / "demo.emusys"
    man = S.save(m, bundle, owner, meta={"demo": True})
    c("snapshot verifies (signature + part hashes + state digest)", S.verify(bundle, owner.public)["state_digest"] == m.digest(),
      man["state_digest"][:16])
    S.save(m, art / "demo-again.emusys", owner, meta={"demo": True})
    c("snapshots are byte-identical for identical state",
      bundle.read_bytes() == (art / "demo-again.emusys").read_bytes())
    (art / "demo-again.emusys").unlink()

    out("== 8. tamper checks")
    cases = {
        "RAM byte flipped (kernel variable)": ("ram.bin", S.flip_byte(0x4F9C)),
        "disk byte flipped (KV slot)": ("disk.bin", S.flip_byte(512 + 76)),
        "register R7 edited": ("cpu.json", S.set_register(7, 0x41414141)),
    }
    for label, (part, fn) in cases.items():
        p = art / f"demo_tampered_{part.split('.')[0]}.emusys"
        S.tamper_part(bundle, p, part, fn)
        ok, why = _rejects(lambda: S.load(p, owner.public))
        c(f"rejects: {label}", ok, why)
    p = art / "demo_resigned.emusys"
    S.tamper_and_resign(bundle, p, "disk.bin", S.flip_byte(512 + 76), attacker)
    ok, why = _rejects(lambda: S.load(p, owner.public))
    c("rejects: tampered + re-signed by another key (pinned signer)", ok, why)

    out("== 9. restore and deterministic replay")
    a = S.load(bundle, owner.public, disk_path=art / "replay-a.img")
    b = S.load(bundle, owner.public, disk_path=art / "replay-b.img")
    c("restored machine is bit-identical to the snapshot", a.digest() == m.digest() == man["state_digest"])
    script = ["SET replay 1", "EXEC " + assemble_guest(P.DICE).code.hex(), "GET greeting", "STATUS"]
    ra = [a.request(x).text for x in script]
    rb = [b.request(x).text for x in script]
    rm = [m.request(x).text for x in script]
    c("replay: identical replies from both restores and the original", ra == rb == rm, ra[1])
    c("replay: identical full machine digests afterwards", a.digest() == b.digest() == m.digest(), a.digest()[:16])
    c("replay: identical cycle counts", a.cpu.cycles == b.cpu.cycles == m.cpu.cycles, str(a.cpu.cycles))

    elapsed = time.perf_counter() - t0
    (art / "demo_screen.txt").write_text(m.screen() + "\n")
    summary = {"checks": c.items, "passed": c.passed, "total": len(c.items), "session": session,
               "final_status": m.status().text, "cycles": m.cpu.cycles, "instret": m.cpu.instret,
               "elapsed_s": round(elapsed, 3), "snapshot": str(bundle), "state_digest": m.digest()}
    (art / "demo_session.json").write_text(json.dumps(summary, indent=1))
    out(f"\n== virtual terminal (80x24) at the end of the run\n{m.screen()}\n")
    out(f"{c.passed}/{len(c.items)} checks passed in {elapsed:.2f}s  "
        f"(the emulated machine ran {m.cpu.instret:,} instructions / {m.cpu.cycles:,} cycles since its last boot)")
    out(f"artifacts: {art}")
    return summary
