# Universal AI local runtime

First Android-local foundation added alongside the existing emulator core.

- **LocalMemory** persists JSON values under the app-private files directory. Writes use a temporary file, fsync, and atomic replacement.
- **SeedDriver** loads versioned JSON seed files, validates each operation against a fixed allowlist, and executes declarative steps. Seed content is never evaluated as Python or shell code.

Supported seed operations: `memory.set`, `memory.get`, `memory.delete`, `memory.list`, and `system.status`.

The Android bridge exposes these through `ai help`, `ai memory ...`, and `ai seed ...`. Memory remains local to this app installation; cloud sync is not implemented.
