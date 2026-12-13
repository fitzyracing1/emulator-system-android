"""Sample guest programs (EMU32 assembly, loaded at the sandbox base 0x8000).

Guest ABI: entry at 0x8000 with all GPRs zero and SP = 0xC000 (top of the 16 KiB sandbox).
    HALT            exit; R0 is the exit value
    SYSCALL 0       exit with R1
    SYSCALL 1       putc(R1)
    SYSCALL 2       write(R1 = address inside the sandbox, R2 = length)
    SYSCALL 3       R0 = next value from the hardware RNG (seedable => reproducible)
    SYSCALL 4       R0 = cycles this guest has used so far
"""

FIB = r"""
; fib.asm - iterative fib(24), printed in decimal through SYSCALL 2, returned in R0
    MOVI R1, 0
    MOVI R2, 1
    MOVI R3, 24
fib_loop:
    CMPI R3, 0
    JZ fib_done
    ADD R4, R1, R2
    MOV R1, R2
    MOV R2, R4
    ADDI R3, R3, -1
    JMP fib_loop
fib_done:
    MOV R5, R1
    MOVI R1, label
    MOVI R2, 6
    SYSCALL 2
    MOVI R6, buf_end
    MOVI R7, 10
    MOV R8, R5
itoa:
    MODU R9, R8, R7
    ADDI R9, R9, '0'
    ADDI R6, R6, -1
    STOREB R9, [R6]
    DIVU R8, R8, R7
    CMPI R8, 0
    JNZ itoa
    MOV R1, R6
    MOVI R2, buf_end
    SUB R2, R2, R6
    SYSCALL 2
    MOV R0, R5
    HALT
label:   .ascii "fib24="
buf:     .space 12
buf_end:
"""

FACT = r"""
; fact.asm - recursive factorial(10) using CALL/RET/PUSH/POP on the guest stack
    MOVI R1, 10
    CALL fact
    HALT
fact:                 ; R1 = n -> R0 = n!
    CMPI R1, 1
    JGT fact_rec
    MOVI R0, 1
    RET
fact_rec:
    PUSH R1
    ADDI R1, R1, -1
    CALL fact
    POP R1
    MUL R0, R0, R1
    RET
"""

HELLO = r"""
; hello.asm - prints through putc and write, exits via SYSCALL 0
    MOVI R1, 'h'
    SYSCALL 1
    MOVI R1, msg
    MOVI R2, 12
    SYSCALL 2
    MOVI R1, 7
    SYSCALL 0
msg: .ascii "ello, guest!"
"""

DICE = r"""
; dice.asm - three hardware-RNG rolls (1..6) summed into R0
    MOVI R5, 0
    MOVI R6, 3
    MOVI R7, 6
roll:
    SYSCALL 3
    MODU R0, R0, R7
    ADDI R0, R0, 1
    ADD R5, R5, R0
    ADDI R1, R0, '0'
    SYSCALL 1
    ADDI R6, R6, -1
    CMPI R6, 0
    JNZ roll
    MOV R0, R5
    HALT
"""

# hostile guests: every one must be stopped by the hardware or the kernel, never crash the system
SPIN = "spin: JMP spin\n"
PEEK_KERNEL = "MOVI R1, 0x4F00\n    LOAD R0, [R1]\n    HALT\n"
POKE_ROM = "MOVI R1, 0\n    MOVI R2, 0x01\n    STOREB R2, [R1]\n    HALT\n"
POKE_UART = "MOVI R1, 0xF000\n    MOVI R2, 'X'\n    STORE R2, [R1]\n    HALT\n"
PRIV_URUN = "MOVI R1, 0x8000\n    URUN R1\n"
DIV_ZERO = "MOVI R1, 7\n    MOVI R2, 0\n    DIV R0, R1, R2\n    HALT\n"
BAD_WRITE = "MOVI R1, 0x3000\n    MOVI R2, 16\n    SYSCALL 2\n    HALT\n"
BAD_SYSCALL = "SYSCALL 99\n"
STACK_SMASH = "MOVI SP, 0x8000      ; stack pointer at the sandbox floor\nsmash:\n    PUSH R0             ; first push lands at 0x7FFC: outside the sandbox\n    JMP smash\n"

EXAMPLES = {"fib": FIB, "fact": FACT, "hello": HELLO, "dice": DICE}
HOSTILE = {"spin": SPIN, "peek_kernel": PEEK_KERNEL, "poke_rom": POKE_ROM, "poke_uart": POKE_UART,
           "priv_urun": PRIV_URUN, "div_zero": DIV_ZERO, "bad_write": BAD_WRITE, "bad_syscall": BAD_SYSCALL,
           "stack_smash": STACK_SMASH}
