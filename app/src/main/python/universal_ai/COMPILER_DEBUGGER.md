# Tiny compiler and visual debugger

The first EMU32 compiler target is intentionally small and auditable. It compiles a tiny expression language into the existing EMU32 instruction set using the project's assembler.

Example:

```text
let a = 7
let b = 5
let total = a + b
halt
```

Supported: integer constants, variables, assignment, parentheses, addition, subtraction, multiplication, integer division (`//`), and halt. It rejects unknown variables, unsupported syntax, and register exhaustion.

The visual-debugger backend runs the resulting bytes on the actual EMU32 CPU implementation one instruction at a time. Each step captures PC, decoded instruction, changed registers, full register view, flags, cycle counts, state, and faults. This provides the data model for the Android step/run/register/memory panes.

This is a first compiler/debugger slice, not a general-purpose language or production IDE.
