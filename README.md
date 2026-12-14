# emulator-system-android — System on an Emulator, as an Android app

Android packaging of [System on an Emulator](https://github.com/fitzyracing1/emulator-system) (`emulator-system` at
main `94f8125`). The app runs the **unmodified** `emulator_system` Python package on the phone through
[Chaquopy](https://chaquo.com/chaquopy/) (CPython 3.13 embedded in the APK), with a terminal-style touch UI on top.
The original repo is not modified; its package is vendored here as a copy.

- Application ID: `com.fitzyracing1.emulatorsystem`, label "System on an Emulator", versionName 0.1.0
- minSdk 24 (Android 7.0), targetSdk/compileSdk 35
- ABIs: `arm64-v8a` (phones) and `x86_64` (emulators / Chromebooks)
- Python deps bundled: `cryptography 42.0.8` (Chaquopy wheel) for Ed25519-signed snapshots

## What the app does

- On first launch it runs `emusys init` into the app's private storage (`files/machine`), later launches cold-boot the
  saved machine (`emusys boot`), so the disk / KV store / signer identity persist between runs.
- Terminal view (green on black) + command line. Anything you type goes to the guest kernel over the virtual UART
  (`PING`, `STATUS`, `SET k v`, `GET k`, `DEL k`, `LIST`, `REGS`, `MEM addr len`, `EXEC hex`, `RUN k`, `RESET`, `HELP`).
  Lines starting with `emusys` (or `!`) run an `emusys` CLI subcommand; `--dir` is filled in automatically
  (e.g. `emusys rom`, `emusys examples`, `emusys exec --example fib`, `emusys snapshot --out a.emusys`, `emusys verify a.emusys`).
- Buttons: **Run demo** (the full 30-check end-to-end demo), PING, STATUS, LIST, REGS, HELP, **Examples** (fib, fact,
  hello, dice in the sandbox), Screen (80x24 virtual terminal), **Snapshot** (signed `.emusys` + verify), Reboot, ROM, Clear.

Tested on an Android 14 (API 34) x86_64 emulator: demo 30/30 in ~3 s, SET/GET, examples, snapshot + verify, and
persistence across an app restart all work. See `screenshots-device/`.

Limits: commands that read host files (`emusys asm FILE`, `store KEY FILE`, `exec FILE.asm`) only see the app's
private storage, and there is no file picker; `term` (stdin session) is not wired up, the command line replaces it.

## Build

Toolchain already on the box: JDK 17 at `/workspace/tools/jdk17`, Android SDK at `/workspace/tools/sdk`
(platform 35, build-tools 35.0.0), and `/usr/bin/python3.13` (Chaquopy's build Python must match the app's 3.13).

```bash
export JAVA_HOME=/workspace/tools/jdk17
export ANDROID_HOME=/workspace/tools/sdk
export PATH="$JAVA_HOME/bin:$PATH"
cd /workspace/emulator-system-android
echo "sdk.dir=$ANDROID_HOME" > local.properties   # if missing
./gradlew assembleDebug
cp app/build/outputs/apk/debug/app-debug.apk dist-apk/emulator-system.apk
```

The debug build is signed with the standard Android debug key (APK Signature Scheme v2).

Verify:

```bash
$ANDROID_HOME/build-tools/35.0.0/aapt dump badging dist-apk/emulator-system.apk | head
$ANDROID_HOME/build-tools/35.0.0/apksigner verify --print-certs dist-apk/emulator-system.apk
```

## Install

- Phone: copy `dist-apk/emulator-system.apk` to the device, open it, allow "install unknown apps" for your file
  manager / browser. Or over USB: `adb install -r dist-apk/emulator-system.apk`.
- Emulator: `adb install -r dist-apk/emulator-system.apk` then
  `adb shell am start -n com.fitzyracing1.emulatorsystem/.MainActivity`.

## Updating the Python core

`app/src/main/python/emulator_system/` is a copy of `/workspace/emulator-system/emulator_system` at `94f8125`.
To pick up changes: re-copy that folder (drop `__pycache__`) and rebuild. `app/src/main/python/emusys_bridge.py` is the
only Android-specific Python: it captures CLI output as text for the UI.


## Universal AI foundation (Android-local)

The Android terminal now includes a first local runtime under
`app/src/main/python/universal_ai/`, without replacing the emulator core:

- **Persistent local memory** stores JSON values in the app-private `files/universal_ai/memory/` directory.
- **Local Seed Driver** loads version-1 JSON seed definitions and runs a deliberately limited set of operations:
  `memory.set`, `memory.get`, `memory.delete`, `memory.list`, and `system.status`.
- Seed definitions are declarative data. They are validated against an allowlist and are **not** executed as Python or shell code.
- A bundled `welcome_seed.json` is loaded at startup.

Type these commands in the app terminal:

```text
ai help
ai memory set project universal-ai
ai memory get project
ai memory list
ai seed list
ai seed run welcome_seed
```

Memory is local to the app installation. Account login, cloud synchronization, a model-backed reasoning agent,
network tools, and a graphical file manager are not implemented by this first foundation yet.

Python tests for memory persistence and seed validation are in
`app/src/main/python/universal_ai/test_universal_ai.py`.


## Tiny compiler and visual debugger

The app includes a **Tiny IDE** panel for the EMU32 target. Open **Tiny IDE**, enter a program, and use **Compile**, **Step**, **Run**, and **Reset**.

Example:

```text
let a = 7
let b = 5
let total = a + b
halt
```

The compiler supports integer variables and expressions using `+`, `-`, `*`, `//`, and parentheses. It emits the existing EMU32 instructions, not a new CPU architecture.

The debugger runs compiled bytes in an isolated instance of the same EMU32 CPU implementation. Its state view displays PC, cycle count, registers, last instruction, register changes, flags, assembly, and machine-code bytes. It does not alter the saved guest machine state.

The first implementation is a small language subset (up to eight named variables and eight temporary registers). A fresh APK build and on-device validation are still required.
