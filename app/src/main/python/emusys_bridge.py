"""Bridge between the Android UI and the unmodified emulator_system package.

Every call returns plain text for the terminal view. Machine state lives in the app's private
files dir (identity.json, disk.img, machine.emusys), exactly like `emusys --dir D` on a desktop."""
from __future__ import annotations

import contextlib
import io
import shlex
import traceback
from pathlib import Path

from emulator_system import cli

STATE: Path | None = None
ART: Path | None = None


def setup(files_dir: str) -> str:
    """Create the machine on first launch, otherwise cold-boot the saved one. Returns the screen text."""
    global STATE, ART
    STATE = Path(files_dir) / "machine"
    ART = Path(files_dir) / "artifacts"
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
    text = out.getvalue().rstrip("\n")
    if rc:
        text += f"\n[exit {rc}]"
    return text


def kernel(line: str) -> str:
    """Send one raw line (PING, SET k v, GET k, LIST, EXEC hex ...) to the guest kernel over the virtual UART."""
    line = line.strip()
    if not line:
        return ""
    return _cli(["send", "--dir", str(STATE), "--", *line.split(" ")])


def emusys(argline: str) -> str:
    """Run an `emusys` CLI subcommand. --dir is filled in for commands that take it."""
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


def handle(line: str) -> str:
    """Terminal input: `emusys ...` (or `!...`) runs a CLI subcommand, anything else goes to the kernel."""
    s = line.strip()
    if s.startswith("emusys"):
        return emusys(s[len("emusys"):])
    if s.startswith("!"):
        return emusys(s[1:])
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
