"""Bridge between Android UI, emulator_system, and the Universal AI local runtime."""
from __future__ import annotations

import contextlib
import io
import shlex
import traceback
from pathlib import Path

from emulator_system import cli
from universal_ai import LocalMemory, SeedDriver, SeedError

STATE: Path | None = None
ART: Path | None = None
AI_ROOT: Path | None = None
MEMORY: LocalMemory | None = None
SEEDS: SeedDriver | None = None


def setup(files_dir: str) -> str:
    """Create or boot the guest and initialize persistent local AI services."""
    global STATE, ART, AI_ROOT, MEMORY, SEEDS
    base = Path(files_dir)
    STATE = base / "machine"
    ART = base / "artifacts"
    AI_ROOT = base / "universal_ai"
    MEMORY = LocalMemory(AI_ROOT / "memory")
    SEEDS = SeedDriver(AI_ROOT / "seeds", MEMORY)
    bundled = Path(__file__).resolve().parent / "universal_ai" / "welcome_seed.json"
    if bundled.exists():
        try:
            SEEDS.load(bundled)
        except SeedError:
            pass
    if not (STATE / "machine.emusys").exists():
        return _cli(["init", "--dir", str(STATE)])
    return _cli(["boot", "--dir", str(STATE)])


def _cli(argv: list[str]) -> str:
    out = io.StringIO()
    rc = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            rc = cli.main(argv)
        except SystemExit as e:
            if isinstance(e.code, str):
                print(e.code)
                rc = 1
            else:
                rc = e.code or 0
        except Exception:
            traceback.print_exc()
            rc = 1
    result = out.getvalue().rstrip("\n")
    if rc:
        result += f"\n[exit {rc}]"
    return result


def kernel(line: str) -> str:
    line = line.strip()
    if not line:
        return ""
    return _cli(["send", "--dir", str(STATE), "--", *line.split(" ")])


def emusys(argline: str) -> str:
    argv = shlex.split(argline)
    if not argv:
        return cli.__doc__ or ""
    no_dir = {"asm", "disasm", "rom", "examples", "demo", "verify"}
    if argv[0] == "demo" and "--artifacts" not in argv:
        argv += ["--artifacts", str(ART)]
    elif argv[0] not in no_dir and "--dir" not in argv:
        argv[1:1] = ["--dir", str(STATE)]
    if argv[0] == "verify" and "--dir" not in argv and "--pubkey" not in argv:
        argv += ["--dir", str(STATE)]
    if argv[0] in ("snapshot", "verify", "restore"):
        argv = [a if a.startswith("-") or "/" in a or not a.endswith(".emusys") else str(STATE.parent / a) for a in argv]
    return _cli(argv)


def ai_help() -> str:
    return (
        "Universal AI local commands:\n"
        "  ai memory list\n"
        "  ai memory get KEY\n"
        "  ai memory set KEY VALUE\n"
        "  ai memory delete KEY\n"
        "  ai seed list\n"
        "  ai seed load FILE.json\n"
        "  ai seed run SEED_ID\n"
        "Seeds are declarative JSON; arbitrary Python/shell execution is not supported."
    )


def ai(line: str) -> str:
    """Run a constrained local memory or seed-driver command."""
    if MEMORY is None or SEEDS is None or AI_ROOT is None:
        return "Universal AI is not initialized; restart the app."
    args = shlex.split(line)
    if not args or args[0] == "help":
        return ai_help()
    if args[0] == "memory":
        if len(args) < 2:
            return ai_help()
        action = args[1]
        if action == "list" and len(args) == 2:
            return __import__("json").dumps(MEMORY.list(), ensure_ascii=False, indent=2)
        if action == "get" and len(args) == 3:
            value = MEMORY.get(args[2])
            return f"{args[2]} = {value!r}"
        if action == "set" and len(args) >= 4:
            value = " ".join(args[3:])
            MEMORY.set(args[2], value)
            return f"stored {args[2]}"
        if action == "delete" and len(args) == 3:
            return f"deleted {args[2]}" if MEMORY.delete(args[2]) else f"not found: {args[2]}"
        return ai_help()
    if args[0] == "seed":
        if len(args) < 2:
            return ai_help()
        action = args[1]
        if action == "list" and len(args) == 2:
            return "\n".join(SEEDS.list()) or "no seeds loaded"
        if action == "load" and len(args) == 3:
            candidate = (AI_ROOT / "seeds" / args[2]).resolve()
            if candidate != (AI_ROOT / "seeds").resolve() and (AI_ROOT / "seeds").resolve() not in candidate.parents:
                return "seed path must remain inside the local seeds directory"
            seed = SEEDS.load(candidate)
            return f"loaded seed: {seed['id']}"
        if action == "run" and len(args) == 3:
            return "\n".join(SEEDS.run(args[2]))
        return ai_help()
    return ai_help()


def handle(line: str) -> str:
    s = line.strip()
    if s.startswith("emusys"):
        return emusys(s[len("emusys"):])
    if s.startswith("!"):
        return emusys(s[1:])
    if s == "ai" or s.startswith("ai "):
        return ai(s[2:].strip())
    return kernel(s)


def demo() -> str:
    return emusys("demo")


def screen() -> str:
    return _cli(["screen", "--dir", str(STATE)])


def examples() -> list[str]:
    from emulator_system import programs as P
    return list(P.EXAMPLES)


def run_example(name: str) -> str:
    return _cli(["exec", "--dir", str(STATE), "--example", name])


def snapshot_and_verify() -> str:
    snap = str(STATE.parent / "manual.emusys")
    return _cli(["snapshot", "--dir", str(STATE), "--out", snap]) + "\n" + _cli(["verify", snap, "--dir", str(STATE)])


# Tiny compiler / visual debugger session (isolated EMU32 CPU, not the saved machine).
DEBUGGER = None
TINY_PROGRAM = None


def tiny_compile(source: str) -> str:
    """Compile tiny-language source and create a fresh visual-debugger session."""
    global DEBUGGER, TINY_PROGRAM
    import json
    from universal_ai.tiny_compiler import TinyCompiler
    from universal_ai.visual_debugger import VisualDebugger
    try:
        TINY_PROGRAM = TinyCompiler().compile(source)
        DEBUGGER = VisualDebugger(TINY_PROGRAM.code)
        return json.dumps({
            "ok": True,
            "assembly": TINY_PROGRAM.assembly,
            "hex": TINY_PROGRAM.code.hex(),
            "symbols": TINY_PROGRAM.symbols,
            "state": DEBUGGER.state()
        })
    except Exception as exc:
        DEBUGGER = None
        TINY_PROGRAM = None
        return json.dumps({"ok": False, "error": str(exc)})


def tiny_step() -> str:
    import json
    if DEBUGGER is None:
        return json.dumps({"ok": False, "error": "Compile a program first."})
    row = DEBUGGER.step()
    return json.dumps({"ok": True, "step": row, "state": DEBUGGER.state()})


def tiny_run(limit: int = 1000) -> str:
    import json
    if DEBUGGER is None:
        return json.dumps({"ok": False, "error": "Compile a program first."})
    rows = DEBUGGER.run(max(1, min(int(limit), 10000)))
    return json.dumps({"ok": True, "steps": rows, "state": DEBUGGER.state()})


def tiny_state() -> str:
    import json
    if DEBUGGER is None:
        return json.dumps({"ok": False, "error": "Compile a program first."})
    return json.dumps({"ok": True, "state": DEBUGGER.state(),
                       "assembly": TINY_PROGRAM.assembly if TINY_PROGRAM else ""})


def tiny_reset() -> str:
    import json
    if TINY_PROGRAM is None:
        return json.dumps({"ok": False, "error": "Compile a program first."})
    from universal_ai.visual_debugger import VisualDebugger
    global DEBUGGER
    DEBUGGER = VisualDebugger(TINY_PROGRAM.code)
    return tiny_state()
