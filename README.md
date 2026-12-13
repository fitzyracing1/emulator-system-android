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
