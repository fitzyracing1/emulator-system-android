"""Tamper-evident, Ed25519-signed machine snapshots (.emusys).

A .emusys file is a deterministic zip (fixed timestamps, sorted entries):

    manifest.json   format, per-part sha256 + size, whole-machine state digest, summary, signer, signature
    cpu.json        registers R0..R15/SP, PC, FLAGS, mode, cycle/instret counters, trap + sandbox registers
    devices.json    UART rings, terminal screen buffer, RNG state, disk controller registers, ROM hash
    ram.bin         the full 64 KiB of guest RAM
    disk.bin        the full virtual disk image

The signature covers DOMAIN || canonical-JSON(manifest without "signature"). Loading checks, in order:
format -> pinned signer (if given) -> Ed25519 signature -> exact part set -> every part's size and sha256 ->
rebuilds the machine and recomputes the state digest. Any mismatch raises SnapshotError and nothing is loaded.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .system import Machine

FORMAT = "emusys-snapshot/1"
DOMAIN = b"emusys/snapshot/1\x00"
PARTS = ("cpu.json", "devices.json", "ram.bin", "disk.bin")
_ZDATE = (1980, 1, 1, 0, 0, 0)


class SnapshotError(Exception):
    pass


class Identity:
    """Ed25519 signing identity (plain JSON file, mode 0600)."""

    def __init__(self, private: Ed25519PrivateKey, name: str = "emusys"):
        self.private, self.name = private, name
        self.public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    @classmethod
    def generate(cls, name: str = "emusys") -> "Identity":
        return cls(Ed25519PrivateKey.generate(), name)

    @classmethod
    def from_label(cls, label: str) -> "Identity":
        """Deterministic identity for tests/demos (NOT for real use)."""
        return cls(Ed25519PrivateKey.from_private_bytes(hashlib.sha256(label.encode()).digest()), label)

    def sign(self, data: bytes) -> bytes:
        return self.private.sign(data)

    def save(self, path: str | Path) -> None:
        raw = self.private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                         serialization.NoEncryption())
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"name": self.name, "private": raw.hex(), "public": self.public.hex()}, indent=1))
        os.chmod(p, 0o600)

    @classmethod
    def load(cls, path: str | Path) -> "Identity":
        d = json.loads(Path(path).read_text())
        return cls(Ed25519PrivateKey.from_private_bytes(bytes.fromhex(d["private"])), d.get("name", "emusys"))


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _write_zip(path: str | Path, files: dict[str, bytes]) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name in sorted(files):
            zi = zipfile.ZipInfo(name, date_time=_ZDATE)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, files[name])
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(buf.getvalue())
    os.replace(tmp, p)


def _parts(m: Machine) -> dict[str, bytes]:
    st = m.state_dict()
    cpu = st.pop("cpu")
    return {"cpu.json": _canon(cpu), "devices.json": _canon(st), "ram.bin": bytes(m.cpu.ram), "disk.bin": bytes(m.disk.data)}


def build_manifest(m: Machine, parts: dict[str, bytes], signer: bytes, meta: dict | None = None) -> dict:
    return {
        "format": FORMAT,
        "parts": {n: {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for n, b in sorted(parts.items())},
        "state_digest": m.digest(),
        "summary": {"pc": m.cpu.pc, "cycles": m.cpu.cycles, "instret": m.cpu.instret, "mode": m.cpu.mode,
                    "state": m.cpu.state, "tx_total": m.uart.tx_total, "disk_writes": m.disk.writes},
        "meta": meta or {},
        "signer": signer.hex(),
    }


def sign_manifest(manifest: dict, ident: Identity) -> dict:
    body = {k: v for k, v in manifest.items() if k != "signature"}
    body["signer"] = ident.public.hex()
    body["signature"] = ident.sign(DOMAIN + _canon({k: v for k, v in body.items() if k != "signature"})).hex()
    return body


def save(m: Machine, path: str | Path, ident: Identity, meta: dict | None = None) -> dict:
    """Pause point: serialize the whole machine into a signed .emusys bundle."""
    parts = _parts(m)
    manifest = sign_manifest(build_manifest(m, parts, ident.public, meta), ident)
    _write_zip(path, {**parts, "manifest.json": json.dumps(manifest, indent=1, sort_keys=True).encode()})
    return manifest


def read_bundle(path: str | Path) -> tuple[dict, dict[str, bytes]]:
    try:
        with zipfile.ZipFile(path) as z:
            files = {n: z.read(n) for n in z.namelist()}
    except (zipfile.BadZipFile, OSError, KeyError) as e:
        raise SnapshotError(f"unreadable snapshot: {e}") from None
    if "manifest.json" not in files:
        raise SnapshotError("missing manifest.json")
    try:
        manifest = json.loads(files.pop("manifest.json"))
    except ValueError:
        raise SnapshotError("manifest.json is not valid JSON") from None
    return manifest, files


def _check(manifest: dict, files: dict[str, bytes], pubkey: bytes | None) -> None:
    if manifest.get("format") != FORMAT:
        raise SnapshotError(f"unknown format {manifest.get('format')!r}")
    try:
        signer = bytes.fromhex(manifest["signer"])
        sig = bytes.fromhex(manifest["signature"])
    except (KeyError, ValueError):
        raise SnapshotError("manifest is missing signer/signature") from None
    if pubkey is not None and signer != pubkey:
        raise SnapshotError("snapshot is signed by an untrusted key (signer is not the pinned key)")
    body = {k: v for k, v in manifest.items() if k != "signature"}
    try:
        Ed25519PublicKey.from_public_bytes(signer).verify(sig, DOMAIN + _canon(body))
    except (InvalidSignature, ValueError):
        raise SnapshotError("bad Ed25519 signature on manifest") from None
    if set(files) != set(PARTS) or set(manifest.get("parts", {})) != set(PARTS):
        raise SnapshotError(f"part set mismatch: {sorted(files)}")
    for name in PARTS:
        want = manifest["parts"][name]
        b = files[name]
        if len(b) != want["size"] or hashlib.sha256(b).hexdigest() != want["sha256"]:
            raise SnapshotError(f"{name} does not match its signed digest (tampered)")


def _rebuild(manifest: dict, files: dict[str, bytes], disk_path=None) -> Machine:
    try:
        state = json.loads(files["devices.json"])
        state["cpu"] = json.loads(files["cpu.json"])
        m = Machine.from_state(state, files["ram.bin"], files["disk.bin"], disk_path=disk_path)
    except SnapshotError:
        raise
    except Exception as e:
        raise SnapshotError(f"cannot rebuild machine: {e}") from None
    if m.digest() != manifest["state_digest"]:
        raise SnapshotError("rebuilt machine state does not match the signed state digest")
    return m


def verify(path: str | Path, pubkey: bytes | None = None) -> dict:
    """Full verification (including a rebuild + digest check). Returns the manifest or raises SnapshotError."""
    manifest, files = read_bundle(path)
    _check(manifest, files, pubkey)
    _rebuild(manifest, files)
    return manifest


def load(path: str | Path, pubkey: bytes | None = None, disk_path: str | Path | None = None) -> Machine:
    """Resume point: verify, then rebuild the exact machine (it continues from the very next instruction)."""
    manifest, files = read_bundle(path)
    _check(manifest, files, pubkey)
    if disk_path is not None:
        _rebuild(manifest, files)  # verify fully before touching the image on disk
    return _rebuild(manifest, files, disk_path)


# ---------------------------------------------------------------- tamper tools (used by tests and the demo)

def tamper_part(src: str | Path, dst: str | Path, name: str, fn) -> None:
    """Rewrite one part with fn(bytes)->bytes, keeping the original signed manifest."""
    manifest, files = read_bundle(src)
    files[name] = fn(files[name])
    _write_zip(dst, {**files, "manifest.json": json.dumps(manifest, indent=1, sort_keys=True).encode()})


def tamper_and_resign(src: str | Path, dst: str | Path, name: str, fn, attacker: Identity) -> None:
    """Rewrite a part, recompute every hash and re-sign with a different key (defeated by signer pinning)."""
    manifest, files = read_bundle(src)
    files[name] = fn(files[name])
    state = json.loads(files["devices.json"])
    state["cpu"] = json.loads(files["cpu.json"])
    m = Machine.from_state(state, files["ram.bin"], files["disk.bin"])
    new = sign_manifest(build_manifest(m, files, attacker.public, manifest.get("meta")), attacker)
    _write_zip(dst, {**files, "manifest.json": json.dumps(new, indent=1, sort_keys=True).encode()})


def flip_byte(offset: int, mask: int = 0x01):
    def fn(b: bytes) -> bytes:
        ba = bytearray(b)
        ba[offset] ^= mask
        return bytes(ba)
    return fn


def set_register(reg: int, value: int):
    def fn(b: bytes) -> bytes:
        d = json.loads(b)
        d["r"][reg] = value
        return _canon(d)
    return fn
