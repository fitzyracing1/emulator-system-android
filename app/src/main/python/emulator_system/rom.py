"""The EMUSYS kernel ROM: EMU32 assembly that boots inside the virtual CPU and *is* the system.

Everything below runs as guest machine code: UART line discipline, command parser, disk-backed key-value
store with a journal, guest-program loader (hex -> sandbox RAM), the trap handler and syscall layer, and the
REGS/MEM/STATUS inspection commands. Python only moves bytes in and out of the UART and the disk image.

Disk layout (512-byte sectors, 256 sectors = 128 KiB):
    sector 0          superblock: +0 magic "EMUS"  +4 version  +8 boot count  +12 journal sequence
    sectors 1..128    32 key-value slots x 4 sectors (2048 B): +0 used  +4 klen  +8 vlen  +12 key[64]  +76 value[1972]
    sectors 129..160  journal ring (32 entries): +0 seq  +4 len  +8 the command line (<= 504 B)
"""
from __future__ import annotations

from functools import lru_cache

from .asm import Program, assemble

ROM_VERSION = "1.0"

KERNEL_SOURCE = r"""
; ======================================================================== EMUSYS kernel ROM v1.0
.equ UART_TX,     0xF000
.equ UART_RX,     0xF004
.equ UART_RXCNT,  0xF008
.equ DISK_SECTOR, 0xF100
.equ DISK_ADDR,   0xF104
.equ DISK_COUNT,  0xF108
.equ DISK_CMD,    0xF10C
.equ DISK_STATUS, 0xF110
.equ CLK_LO,      0xF200
.equ RNG_DATA,    0xF300
.equ CPU_TVEC,    0xF400
.equ CPU_CAUSE,   0xF404
.equ CPU_EPC,     0xF408
.equ CPU_TVAL,    0xF40C
.equ CPU_UBASE,   0xF410
.equ CPU_ULIMIT,  0xF414
.equ CPU_UBUDGET, 0xF418
.equ CPU_UUSED,   0xF41C

.equ LINEBUF,     0x3000      ; 4096-byte command line
.equ LINE_MAX,    4095
.equ KEYBUF,      0x4100
.equ SECBUF,      0x4200      ; one 2048-byte KV slot
.equ SUPER,       0x4A00      ; superblock copy
.equ LOGBUF,      0x4C00      ; journal sector
.equ OUTBUF,      0x4E00      ; guest program output
.equ OUT_MAX,     256
.equ UREGS,       0x4F00      ; guest registers saved at trap time (16 words)
.equ V_LINELEN,   0x4F80
.equ V_ARGP,      0x4F84
.equ V_KEYLEN,    0x4F88
.equ V_FREE,      0x4F8C
.equ V_OUTLEN,    0x4F90
.equ V_EXIT,      0x4F94
.equ V_KCAUSE,    0x4F98
.equ V_EXECS,     0x4F9C
.equ V_TMP,       0x4FA0
.equ DECBUF_END,  0x4FD0
.equ KSTACK_TOP,  0x7000
.equ USER_BASE,   0x8000
.equ USER_LIMIT,  0xC000
.equ USER_SIZE,   0x4000
.equ USER_MAXPROG, 0x3000
.equ USER_BUDGET, 200000
.equ NSLOTS,      32
.equ SLOT_SECTORS, 4
.equ KEY_MAX,     64
.equ VAL_OFF,     76
.equ VAL_MAX,     1972
.equ LOG_BASE,    129
.equ MAGIC,       0x53554D45
.equ SB_MAGIC,    0
.equ SB_VERSION,  4
.equ SB_BOOTS,    8
.equ SB_SEQ,      12

.org 0
; ------------------------------------------------------------------------ boot
boot:
    MOVI SP, KSTACK_TOP
    MOVI R1, trap
    STORE R1, [CPU_TVEC]
    MOVI R1, USER_BASE
    STORE R1, [CPU_UBASE]
    MOVI R1, USER_LIMIT
    STORE R1, [CPU_ULIMIT]
    MOVI R1, USER_BUDGET
    STORE R1, [CPU_UBUDGET]
    MOVI R1, 0
    STORE R1, [V_EXECS]
    CALL super_read
    LOAD R1, [SUPER+SB_MAGIC]
    MOVI R2, MAGIC
    CMP R1, R2
    JZ boot_mounted
    CALL format_disk
boot_mounted:
    LOAD R1, [SUPER+SB_BOOTS]
    ADDI R1, R1, 1
    STORE R1, [SUPER+SB_BOOTS]
    CALL super_write
    MOVI R1, s_banner
    CALL puts
    LOAD R1, [SUPER+SB_BOOTS]
    CALL print_udec
    MOVI R1, s_banner2
    CALL puts
main_loop:
    MOVI R1, s_prompt
    CALL puts
    CALL readline
    STORE R0, [V_LINELEN]
    CMPI R0, 0
    JLT main_toolong
    JZ main_loop
    CALL dispatch
    JMP main_loop
main_toolong:
    MOVI R1, s_err_toolong
    CALL puts
    JMP main_loop

; ------------------------------------------------------------------------ dispatch
dispatch:
    CALL upcase_cmd
    MOVI R1, k_ping
    CALL match
    CMPI R0, 1
    JZ cmd_ping
    MOVI R1, k_status
    CALL match
    CMPI R0, 1
    JZ cmd_status
    MOVI R1, k_set
    CALL match
    CMPI R0, 1
    JZ cmd_set
    MOVI R1, k_get
    CALL match
    CMPI R0, 1
    JZ cmd_get
    MOVI R1, k_del
    CALL match
    CMPI R0, 1
    JZ cmd_del
    MOVI R1, k_list
    CALL match
    CMPI R0, 1
    JZ cmd_list
    MOVI R1, k_exec
    CALL match
    CMPI R0, 1
    JZ cmd_exec
    MOVI R1, k_run
    CALL match
    CMPI R0, 1
    JZ cmd_run
    MOVI R1, k_regs
    CALL match
    CMPI R0, 1
    JZ cmd_regs
    MOVI R1, k_mem
    CALL match
    CMPI R0, 1
    JZ cmd_mem
    MOVI R1, k_reset
    CALL match
    CMPI R0, 1
    JZ cmd_reset
    MOVI R1, k_help
    CALL match
    CMPI R0, 1
    JZ cmd_help
    MOVI R1, s_err_unknown
    CALL puts
    RET

; command handlers are entered by a jump from dispatch and return with RET; they never PUSH at top level.
err_badkey:
    MOVI R1, s_err_badkey
    CALL puts
    RET
err_notfound:
    MOVI R1, s_err_notfound
    CALL puts
    RET
err_toolong:
    MOVI R1, s_err_toolong
    CALL puts
    RET
err_full:
    MOVI R1, s_err_full
    CALL puts
    RET
err_badhex:
    MOVI R1, s_err_badhex
    CALL puts
    RET
err_badarg:
    MOVI R1, s_err_badarg
    CALL puts
    RET

cmd_ping:
    MOVI R1, s_pong
    CALL puts
    RET

cmd_help:
    MOVI R1, s_help
    CALL puts
    RET

cmd_status:
    MOVI R1, s_st_boots
    CALL puts
    LOAD R1, [SUPER+SB_BOOTS]
    CALL print_udec
    MOVI R1, s_st_ops
    CALL puts
    LOAD R1, [SUPER+SB_SEQ]
    CALL print_udec
    MOVI R1, s_st_keys
    CALL puts
    CALL count_keys
    MOV R1, R0
    CALL print_udec
    MOVI R1, s_st_execs
    CALL puts
    LOAD R1, [V_EXECS]
    CALL print_udec
    MOVI R1, s_st_cycles
    CALL puts
    LOAD R1, [CLK_LO]
    CALL print_udec
    MOVI R1, 10
    CALL putc
    RET

cmd_set:
    CALL parse_key
    CMPI R0, 0
    JLT err_badkey
    LOAD R1, [V_ARGP]
    CALL strlen
    MOV R6, R0
    CMPI R6, VAL_MAX
    JGT err_toolong
    CALL find_key
    MOV R7, R0
    CMPI R7, 0
    JGE set_have
    LOAD R7, [V_FREE]
    CMPI R7, 0
    JLT err_full
set_have:
    MOVI R1, SECBUF
    MOVI R2, 2048
    CALL memzero
    MOVI R1, 1
    STORE R1, [SECBUF]
    LOAD R1, [V_KEYLEN]
    STORE R1, [SECBUF+4]
    STORE R6, [SECBUF+8]
    MOVI R1, SECBUF+12
    MOVI R2, KEYBUF
    LOAD R3, [V_KEYLEN]
    CALL memcpy
    MOVI R1, SECBUF+VAL_OFF
    LOAD R2, [V_ARGP]
    MOV R3, R6
    CALL memcpy
    MOV R1, R7
    MOVI R4, 2
    CALL slot_io
    CALL journal
    MOVI R1, s_ok
    CALL puts
    RET

cmd_get:
    CALL parse_key
    CMPI R0, 0
    JLT err_badkey
    CALL find_key
    CMPI R0, 0
    JLT err_notfound
    MOVI R1, s_ok_sp
    CALL puts
    MOVI R1, SECBUF+VAL_OFF
    LOAD R2, [SECBUF+8]
    CALL putn
    MOVI R1, 10
    CALL putc
    RET

cmd_del:
    CALL parse_key
    CMPI R0, 0
    JLT err_badkey
    CALL find_key
    CMPI R0, 0
    JLT err_notfound
    MOV R1, R0
    MOVI R2, 0
    STORE R2, [SECBUF]
    MOVI R4, 2
    CALL slot_io
    CALL journal
    MOVI R1, s_ok
    CALL puts
    RET

cmd_list:
    MOVI R1, s_ok_sp
    CALL puts
    CALL count_keys
    MOV R1, R0
    CALL print_udec
    MOVI R6, 0
cl_loop:
    CMPI R6, NSLOTS
    JGE cl_done
    MOV R1, R6
    MOVI R4, 1
    CALL slot_io
    LOAD R1, [SECBUF]
    CMPI R1, 0
    JZ cl_next
    MOVI R1, 32
    CALL putc
    MOVI R1, SECBUF+12
    LOAD R2, [SECBUF+4]
    CALL putn
cl_next:
    ADDI R6, R6, 1
    JMP cl_loop
cl_done:
    MOVI R1, 10
    CALL putc
    RET

cmd_reset:
    MOVI R6, 0
    MOVI R7, 0
rs_loop:
    CMPI R6, NSLOTS
    JGE rs_done
    MOV R1, R6
    MOVI R4, 1
    CALL slot_io
    LOAD R1, [SECBUF]
    CMPI R1, 0
    JZ rs_next
    MOVI R1, 0
    STORE R1, [SECBUF]
    MOV R1, R6
    MOVI R4, 2
    CALL slot_io
    ADDI R7, R7, 1
rs_next:
    ADDI R6, R6, 1
    JMP rs_loop
rs_done:
    CALL journal
    MOVI R1, s_cleared
    CALL puts
    MOV R1, R7
    CALL print_udec
    MOVI R1, 10
    CALL putc
    RET

cmd_regs:
    MOVI R1, s_okw
    CALL puts
    MOVI R6, 0
rg_loop:
    CMPI R6, 16
    JGE rg_done
    MOVI R1, s_sp_r
    CALL puts
    MOV R1, R6
    CALL print_udec
    MOVI R1, 61
    CALL putc
    MOVI R2, 4
    MUL R2, R6, R2
    LOAD R1, [R2+UREGS]
    CALL print_hex32
    ADDI R6, R6, 1
    JMP rg_loop
rg_done:
    MOVI R1, s_epc
    CALL puts
    LOAD R1, [CPU_EPC]
    CALL print_hex32
    MOVI R1, 10
    CALL putc
    RET

cmd_mem:
    CALL parse_hex
    MOV R6, R0
    LOAD R1, [V_TMP]
    CMPI R1, 0
    JZ err_badarg
    CMPI R1, 8
    JGT err_badarg
    CALL parse_dec
    MOV R7, R0
    LOAD R1, [V_TMP]
    CMPI R1, 0
    JZ err_badarg
    CMPI R1, 4
    JGT err_badarg
    CMPI R7, 1
    JLT err_badarg
    CMPI R7, 256
    JGT err_badarg
    CMPI R6, 0
    JLT err_badarg
    ADD R1, R6, R7
    MOVI R2, 0xF000
    CMP R1, R2
    JGT err_badarg
    MOVI R1, s_ok_sp
    CALL puts
    MOV R1, R6
    CALL print_hex32
    MOVI R1, 58
    CALL putc
mm_loop:
    CMPI R7, 0
    JLE mm_done
    LOADB R1, [R6]
    CALL print_hex8
    ADDI R6, R6, 1
    ADDI R7, R7, -1
    JMP mm_loop
mm_done:
    MOVI R1, 10
    CALL putc
    RET

; ------------------------------------------------------------------------ guest programs
cmd_exec:
    LOAD R1, [V_ARGP]
    CALL strlen
    MOV R2, R0
    LOAD R1, [V_ARGP]
    JMP exec_hex
cmd_run:
    CALL parse_key
    CMPI R0, 0
    JLT err_badkey
    CALL find_key
    CMPI R0, 0
    JLT err_notfound
    MOVI R1, SECBUF+VAL_OFF
    LOAD R2, [SECBUF+8]
exec_hex:                        ; R1 = hex text, R2 = its length
    MOV R8, R1
    MOV R9, R2
    MOVI R1, USER_BASE
    MOVI R2, USER_SIZE
    CALL memzero                 ; wipe the sandbox: nothing leaks from the previous guest
    MOV R1, R8
    MOV R2, R9
    CALL hexload
    CMPI R0, 0
    JLE err_badhex
    MOVI R1, 0
    STORE R1, [V_OUTLEN]
    STORE R1, [V_EXIT]
    MOVI R1, USER_BASE
    URUN R1                      ; -> user mode; control comes back through 'trap'

; trap vector: entered in kernel mode with SP = the kernel SP saved by URUN/URET
trap:
    STORE R0, [UREGS+0]
    STORE R1, [UREGS+4]
    STORE R2, [UREGS+8]
    STORE R3, [UREGS+12]
    STORE R4, [UREGS+16]
    STORE R5, [UREGS+20]
    STORE R6, [UREGS+24]
    STORE R7, [UREGS+28]
    STORE R8, [UREGS+32]
    STORE R9, [UREGS+36]
    STORE R10, [UREGS+40]
    STORE R11, [UREGS+44]
    STORE R12, [UREGS+48]
    STORE R13, [UREGS+52]
    STORE R14, [UREGS+56]
    STORE R15, [UREGS+60]
    LOAD R1, [CPU_CAUSE]
    CMPI R1, 1
    JZ trap_syscall
    STORE R1, [V_KCAUSE]
    CMPI R1, 2
    JNZ exec_fail
    LOAD R1, [UREGS+0]
    STORE R1, [V_EXIT]
    JMP exec_ok
trap_syscall:
    LOAD R1, [CPU_TVAL]
    CMPI R1, 0
    JZ sys_exit
    CMPI R1, 1
    JZ sys_putc
    CMPI R1, 2
    JZ sys_write
    CMPI R1, 3
    JZ sys_rand
    CMPI R1, 4
    JZ sys_clock
    MOVI R1, 8
    STORE R1, [V_KCAUSE]
    JMP exec_fail
sys_exit:
    LOAD R1, [UREGS+4]
    STORE R1, [V_EXIT]
    JMP exec_ok
sys_putc:
    LOAD R1, [UREGS+4]
    CALL out_putc
    JMP trap_resume
sys_write:                       ; R1 = guest address, R2 = length; must lie inside the sandbox
    LOAD R1, [UREGS+4]
    LOAD R2, [UREGS+8]
    CMPI R2, 0
    JLT sw_bad
    CMPI R2, USER_SIZE
    JGT sw_bad
    MOVI R3, USER_BASE
    CMP R1, R3
    JLT sw_bad
    MOVI R4, USER_LIMIT
    CMP R1, R4
    JGT sw_bad
    ADD R3, R1, R2
    CMP R3, R4
    JGT sw_bad
    MOV R3, R1
sw_loop:
    CMPI R2, 0
    JLE trap_resume
    LOADB R1, [R3]
    CALL out_putc
    ADDI R3, R3, 1
    ADDI R2, R2, -1
    JMP sw_loop
sw_bad:
    MOVI R1, 9
    STORE R1, [V_KCAUSE]
    JMP exec_fail
sys_rand:
    LOAD R1, [RNG_DATA]
    STORE R1, [UREGS+0]
    JMP trap_resume
sys_clock:
    LOAD R1, [CPU_UUSED]
    STORE R1, [UREGS+0]
    JMP trap_resume
trap_resume:
    LOAD R0, [UREGS+0]
    LOAD R1, [UREGS+4]
    LOAD R2, [UREGS+8]
    LOAD R3, [UREGS+12]
    LOAD R4, [UREGS+16]
    LOAD R5, [UREGS+20]
    LOAD R6, [UREGS+24]
    LOAD R7, [UREGS+28]
    LOAD R8, [UREGS+32]
    LOAD R9, [UREGS+36]
    LOAD R10, [UREGS+40]
    LOAD R11, [UREGS+44]
    LOAD R12, [UREGS+48]
    LOAD R13, [UREGS+52]
    LOAD R14, [UREGS+56]
    LOAD R15, [UREGS+60]
    URET

exec_ok:
    LOAD R1, [V_EXECS]
    ADDI R1, R1, 1
    STORE R1, [V_EXECS]
    MOVI R1, s_exec_ok
    CALL puts
    LOAD R1, [V_EXIT]
    CALL print_dec
    MOVI R1, s_cycles
    CALL puts
    LOAD R1, [CPU_UUSED]
    CALL print_udec
    MOVI R1, s_out
    CALL puts
    CALL print_outbuf
    MOVI R1, 10
    CALL putc
    RET                          ; returns to main_loop (the frame that was live at URUN)

exec_fail:
    LOAD R1, [V_EXECS]
    ADDI R1, R1, 1
    STORE R1, [V_EXECS]
    MOVI R1, s_exec_err
    CALL puts
    LOAD R1, [V_KCAUSE]
    CALL print_cause
    MOVI R1, s_pc
    CALL puts
    LOAD R1, [CPU_EPC]
    CALL print_hex32
    MOVI R1, s_tval
    CALL puts
    LOAD R1, [CPU_TVAL]
    CALL print_hex32
    MOVI R1, s_cycles
    CALL puts
    LOAD R1, [CPU_UUSED]
    CALL print_udec
    MOVI R1, s_out
    CALL puts
    CALL print_outbuf
    MOVI R1, 10
    CALL putc
    RET

out_putc:                        ; R1 = byte -> OUTBUF (counted even when full)
    PUSH R2
    LOAD R2, [V_OUTLEN]
    CMPI R2, OUT_MAX
    JGE op_full
    STOREB R1, [R2+OUTBUF]
op_full:
    ADDI R2, R2, 1
    STORE R2, [V_OUTLEN]
    POP R2
    RET

print_outbuf:
    PUSH R1
    PUSH R2
    LOAD R2, [V_OUTLEN]
    CMPI R2, OUT_MAX
    JLE po_len
    MOVI R2, OUT_MAX
po_len:
    MOVI R1, OUTBUF
    CALL putn
    POP R2
    POP R1
    RET

print_cause:                     ; R1 = cause code -> name
    PUSH R1
    PUSH R2
    CMPI R1, 0
    JLT pc_num
    CMPI R1, 9
    JGT pc_num
    MOVI R2, 4
    MUL R1, R1, R2
    LOAD R1, [R1+cause_table]
    CALL puts
    JMP pc_ret
pc_num:
    CALL print_udec
pc_ret:
    POP R2
    POP R1
    RET

hexload:                         ; R1 = src, R2 = len -> R0 = bytes written at USER_BASE, or -1
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    PUSH R5
    PUSH R6
    MOVI R3, 1
    AND R4, R2, R3
    CMPI R4, 0
    JNZ hl_bad
    SHR R6, R2, R3
    CMPI R6, USER_MAXPROG
    JGT hl_bad
    MOVI R5, USER_BASE
hl_loop:
    CMPI R2, 0
    JLE hl_ok
    PUSH R1
    LOADB R1, [R1]
    CALL hexval
    MOV R3, R0
    POP R1
    CMPI R3, 0
    JLT hl_bad
    PUSH R1
    LOADB R1, [R1+1]
    CALL hexval
    MOV R4, R0
    POP R1
    CMPI R4, 0
    JLT hl_bad
    MOVI R0, 4
    SHL R3, R3, R0
    OR R3, R3, R4
    STOREB R3, [R5]
    ADDI R5, R5, 1
    ADDI R1, R1, 2
    ADDI R2, R2, -2
    JMP hl_loop
hl_ok:
    MOV R0, R6
    JMP hl_ret
hl_bad:
    MOVI R0, -1
hl_ret:
    POP R6
    POP R5
    POP R4
    POP R3
    POP R2
    POP R1
    RET

hexval:                          ; R1 = ascii -> R0 = 0..15 or -1
    CMPI R1, 48
    JLT hv_bad
    CMPI R1, 57
    JLE hv_dig
    CMPI R1, 65
    JLT hv_bad
    CMPI R1, 70
    JLE hv_up
    CMPI R1, 97
    JLT hv_bad
    CMPI R1, 102
    JLE hv_lo
hv_bad:
    MOVI R0, -1
    RET
hv_dig:
    ADDI R0, R1, -48
    RET
hv_up:
    ADDI R0, R1, -55
    RET
hv_lo:
    ADDI R0, R1, -87
    RET

; ------------------------------------------------------------------------ parsing
readline:                        ; -> R0 = length (LINEBUF NUL-terminated) or -1 if too long
    PUSH R1
    PUSH R2
    PUSH R4
    MOVI R2, 0
    MOVI R4, 0
rl_loop:
    LOAD R1, [UART_RXCNT]
    CMPI R1, 0
    JNZ rl_have
    WFI
    JMP rl_loop
rl_have:
    LOAD R1, [UART_RX]
    CMPI R1, 10
    JZ rl_done
    CMPI R1, 13
    JZ rl_loop
    CMPI R2, LINE_MAX
    JGE rl_over
    STOREB R1, [R2+LINEBUF]
    ADDI R2, R2, 1
    JMP rl_loop
rl_over:
    MOVI R4, 1
    JMP rl_loop
rl_done:
    MOVI R1, 0
    STOREB R1, [R2+LINEBUF]
    MOV R0, R2
    CMPI R4, 0
    JZ rl_ret
    MOVI R0, -1
rl_ret:
    POP R4
    POP R2
    POP R1
    RET

upcase_cmd:
    PUSH R1
    PUSH R2
    MOVI R1, LINEBUF
uc_loop:
    LOADB R2, [R1]
    CMPI R2, 0
    JZ uc_done
    CMPI R2, 32
    JZ uc_done
    CMPI R2, 97
    JLT uc_next
    CMPI R2, 122
    JGT uc_next
    ADDI R2, R2, -32
    STOREB R2, [R1]
uc_next:
    ADDI R1, R1, 1
    JMP uc_loop
uc_done:
    POP R2
    POP R1
    RET

match:                           ; R1 = command word -> R0 = 1 and V_ARGP = first argument, else 0
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    MOVI R2, LINEBUF
m_loop:
    LOADB R3, [R1]
    CMPI R3, 0
    JZ m_end
    LOADB R4, [R2]
    CMP R3, R4
    JNZ m_fail
    ADDI R1, R1, 1
    ADDI R2, R2, 1
    JMP m_loop
m_end:
    LOADB R4, [R2]
    CMPI R4, 0
    JZ m_ok
    CMPI R4, 32
    JNZ m_fail
m_skip:
    LOADB R4, [R2]
    CMPI R4, 32
    JNZ m_ok
    ADDI R2, R2, 1
    JMP m_skip
m_ok:
    STORE R2, [V_ARGP]
    MOVI R0, 1
    JMP m_ret
m_fail:
    MOVI R0, 0
m_ret:
    POP R4
    POP R3
    POP R2
    POP R1
    RET

parse_key:                       ; V_ARGP -> KEYBUF/V_KEYLEN; R0 = key length or -1
    PUSH R1
    PUSH R2
    PUSH R3
    LOAD R1, [V_ARGP]
    MOVI R2, 0
pk_loop:
    LOADB R3, [R1]
    CMPI R3, 0
    JZ pk_end
    CMPI R3, 32
    JZ pk_end
    CMPI R2, KEY_MAX
    JGE pk_bad
    STOREB R3, [R2+KEYBUF]
    ADDI R1, R1, 1
    ADDI R2, R2, 1
    JMP pk_loop
pk_end:
    CMPI R2, 0
    JZ pk_bad
pk_skip:
    LOADB R3, [R1]
    CMPI R3, 32
    JNZ pk_done
    ADDI R1, R1, 1
    JMP pk_skip
pk_done:
    STORE R1, [V_ARGP]
    STORE R2, [V_KEYLEN]
    MOV R0, R2
    JMP pk_ret
pk_bad:
    MOVI R0, -1
pk_ret:
    POP R3
    POP R2
    POP R1
    RET

parse_hex:                       ; V_ARGP -> R0 = value, V_TMP = digit count (optional 0x prefix)
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    LOAD R2, [V_ARGP]
    MOVI R3, 0
    MOVI R4, 0
    LOADB R1, [R2]
    CMPI R1, 48
    JNZ ph_loop
    LOADB R1, [R2+1]
    CMPI R1, 120
    JZ ph_prefix
    CMPI R1, 88
    JNZ ph_loop
ph_prefix:
    ADDI R2, R2, 2
ph_loop:
    LOADB R1, [R2]
    CALL hexval
    CMPI R0, 0
    JLT ph_skip
    MOVI R1, 4
    SHL R3, R3, R1
    OR R3, R3, R0
    ADDI R2, R2, 1
    ADDI R4, R4, 1
    JMP ph_loop
ph_skip:
    LOADB R1, [R2]
    CMPI R1, 32
    JNZ ph_done
    ADDI R2, R2, 1
    JMP ph_skip
ph_done:
    STORE R2, [V_ARGP]
    STORE R4, [V_TMP]
    MOV R0, R3
    POP R4
    POP R3
    POP R2
    POP R1
    RET

parse_dec:                       ; V_ARGP -> R0 = value, V_TMP = digit count
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    PUSH R5
    LOAD R2, [V_ARGP]
    MOVI R3, 0
    MOVI R4, 0
    MOVI R5, 10
pd2_loop:
    LOADB R1, [R2]
    CMPI R1, 48
    JLT pd2_skip
    CMPI R1, 57
    JGT pd2_skip
    MUL R3, R3, R5
    ADDI R1, R1, -48
    ADD R3, R3, R1
    ADDI R2, R2, 1
    ADDI R4, R4, 1
    JMP pd2_loop
pd2_skip:
    LOADB R1, [R2]
    CMPI R1, 32
    JNZ pd2_done
    ADDI R2, R2, 1
    JMP pd2_skip
pd2_done:
    STORE R2, [V_ARGP]
    STORE R4, [V_TMP]
    MOV R0, R3
    POP R5
    POP R4
    POP R3
    POP R2
    POP R1
    RET

; ------------------------------------------------------------------------ key-value store on the virtual disk
find_key:                        ; KEYBUF -> R0 = slot or -1 (SECBUF holds it); V_FREE = first free slot or -1
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    PUSH R5
    MOVI R5, -1
    STORE R5, [V_FREE]
    MOVI R5, 0
fk_loop:
    CMPI R5, NSLOTS
    JGE fk_none
    MOV R1, R5
    MOVI R4, 1
    CALL slot_io
    LOAD R1, [SECBUF]
    CMPI R1, 0
    JNZ fk_used
    LOAD R1, [V_FREE]
    CMPI R1, -1
    JNZ fk_next
    STORE R5, [V_FREE]
    JMP fk_next
fk_used:
    LOAD R1, [SECBUF+4]
    LOAD R2, [V_KEYLEN]
    CMP R1, R2
    JNZ fk_next
    MOVI R1, SECBUF+12
    MOVI R2, KEYBUF
    LOAD R3, [V_KEYLEN]
    CALL memcmp
    CMPI R0, 0
    JNZ fk_next
    MOV R0, R5
    JMP fk_ret
fk_next:
    ADDI R5, R5, 1
    JMP fk_loop
fk_none:
    MOVI R0, -1
fk_ret:
    POP R5
    POP R4
    POP R3
    POP R2
    POP R1
    RET

count_keys:                      ; -> R0
    PUSH R1
    PUSH R2
    PUSH R4
    PUSH R5
    MOVI R5, 0
    MOVI R2, 0
ck_loop:
    CMPI R2, NSLOTS
    JGE ck_done
    MOV R1, R2
    MOVI R4, 1
    CALL slot_io
    LOAD R1, [SECBUF]
    CMPI R1, 0
    JZ ck_next
    ADDI R5, R5, 1
ck_next:
    ADDI R2, R2, 1
    JMP ck_loop
ck_done:
    MOV R0, R5
    POP R5
    POP R4
    POP R2
    POP R1
    RET

journal:                         ; append LINEBUF to the on-disk journal ring, bump the sequence
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    MOVI R1, LOGBUF
    MOVI R2, 512
    CALL memzero
    LOAD R1, [SUPER+SB_SEQ]
    STORE R1, [LOGBUF]
    LOAD R3, [V_LINELEN]
    CMPI R3, 504
    JLE jr_len
    MOVI R3, 504
jr_len:
    STORE R3, [LOGBUF+4]
    MOVI R1, LOGBUF+8
    MOVI R2, LINEBUF
    CALL memcpy
    LOAD R1, [SUPER+SB_SEQ]
    MOVI R2, 31
    AND R1, R1, R2
    ADDI R1, R1, LOG_BASE
    MOVI R2, LOGBUF
    MOVI R3, 1
    MOVI R4, 2
    CALL disk_io
    LOAD R1, [SUPER+SB_SEQ]
    ADDI R1, R1, 1
    STORE R1, [SUPER+SB_SEQ]
    CALL super_write
    POP R4
    POP R3
    POP R2
    POP R1
    RET

format_disk:                     ; fresh superblock + empty slots (clobbers R1, R2, R4)
    MOVI R1, SUPER
    MOVI R2, 512
    CALL memzero
    MOVI R1, SECBUF
    MOVI R2, 2048
    CALL memzero
    MOVI R1, MAGIC
    STORE R1, [SUPER+SB_MAGIC]
    MOVI R1, 1
    STORE R1, [SUPER+SB_VERSION]
    MOVI R1, 0
    MOVI R4, 2
fmt_loop:
    CMPI R1, NSLOTS
    JGE fmt_done
    CALL slot_io
    ADDI R1, R1, 1
    JMP fmt_loop
fmt_done:
    CALL super_write
    RET

; ------------------------------------------------------------------------ disk driver
disk_io:                         ; R1 sector, R2 dma addr, R3 count, R4 cmd -> R0 status
    STORE R1, [DISK_SECTOR]
    STORE R2, [DISK_ADDR]
    STORE R3, [DISK_COUNT]
    STORE R4, [DISK_CMD]
    LOAD R0, [DISK_STATUS]
    RET

slot_io:                         ; R1 slot, R4 cmd: SECBUF <-> sectors 1+4*slot .. +3
    PUSH R1
    PUSH R2
    PUSH R3
    MOVI R2, SLOT_SECTORS
    MUL R1, R1, R2
    ADDI R1, R1, 1
    MOVI R2, SECBUF
    MOVI R3, SLOT_SECTORS
    CALL disk_io
    POP R3
    POP R2
    POP R1
    RET

super_read:
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    MOVI R1, 0
    MOVI R2, SUPER
    MOVI R3, 1
    MOVI R4, 1
    CALL disk_io
    POP R4
    POP R3
    POP R2
    POP R1
    RET

super_write:
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    MOVI R1, 0
    MOVI R2, SUPER
    MOVI R3, 1
    MOVI R4, 2
    CALL disk_io
    POP R4
    POP R3
    POP R2
    POP R1
    RET

; ------------------------------------------------------------------------ memory + console helpers
memzero:                         ; R1 addr, R2 len (multiple of 4)
    PUSH R1
    PUSH R2
    PUSH R3
    MOVI R3, 0
mz_loop:
    CMPI R2, 0
    JLE mz_done
    STORE R3, [R1]
    ADDI R1, R1, 4
    ADDI R2, R2, -4
    JMP mz_loop
mz_done:
    POP R3
    POP R2
    POP R1
    RET

memcpy:                          ; R1 dst, R2 src, R3 len
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
mcp_loop:
    CMPI R3, 0
    JLE mcp_done
    LOADB R4, [R2]
    STOREB R4, [R1]
    ADDI R1, R1, 1
    ADDI R2, R2, 1
    ADDI R3, R3, -1
    JMP mcp_loop
mcp_done:
    POP R4
    POP R3
    POP R2
    POP R1
    RET

memcmp:                          ; R1, R2, R3 len -> R0 = 0 if equal
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    PUSH R5
mc_loop:
    CMPI R3, 0
    JLE mc_eq
    LOADB R4, [R1]
    LOADB R5, [R2]
    CMP R4, R5
    JNZ mc_ne
    ADDI R1, R1, 1
    ADDI R2, R2, 1
    ADDI R3, R3, -1
    JMP mc_loop
mc_eq:
    MOVI R0, 0
    JMP mc_ret
mc_ne:
    MOVI R0, 1
mc_ret:
    POP R5
    POP R4
    POP R3
    POP R2
    POP R1
    RET

strlen:                          ; R1 -> R0
    PUSH R1
    PUSH R2
    MOVI R0, 0
sl_loop:
    LOADB R2, [R1]
    CMPI R2, 0
    JZ sl_done
    ADDI R0, R0, 1
    ADDI R1, R1, 1
    JMP sl_loop
sl_done:
    POP R2
    POP R1
    RET

putc:
    STORE R1, [UART_TX]
    RET

puts:                            ; R1 = NUL-terminated string
    PUSH R1
    PUSH R2
puts_loop:
    LOADB R2, [R1]
    CMPI R2, 0
    JZ puts_done
    STORE R2, [UART_TX]
    ADDI R1, R1, 1
    JMP puts_loop
puts_done:
    POP R2
    POP R1
    RET

putn:                            ; R1 addr, R2 len
    PUSH R1
    PUSH R2
    PUSH R3
putn_loop:
    CMPI R2, 0
    JLE putn_done
    LOADB R3, [R1]
    STORE R3, [UART_TX]
    ADDI R1, R1, 1
    ADDI R2, R2, -1
    JMP putn_loop
putn_done:
    POP R3
    POP R2
    POP R1
    RET

print_udec:                      ; R1 unsigned
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    MOVI R4, DECBUF_END
    MOVI R2, 10
pu_loop:
    MODU R3, R1, R2
    ADDI R3, R3, 48
    ADDI R4, R4, -1
    STOREB R3, [R4]
    DIVU R1, R1, R2
    CMPI R1, 0
    JNZ pu_loop
    MOVI R2, DECBUF_END
    SUB R2, R2, R4
    MOV R1, R4
    CALL putn
    POP R4
    POP R3
    POP R2
    POP R1
    RET

print_dec:                       ; R1 signed
    PUSH R1
    PUSH R2
    CMPI R1, 0
    JGE pd_pos
    MOVI R2, 45
    STORE R2, [UART_TX]
    MOVI R2, 0
    SUB R1, R2, R1
pd_pos:
    CALL print_udec
    POP R2
    POP R1
    RET

print_hex32:
    PUSH R1
    PUSH R2
    PUSH R3
    PUSH R4
    MOVI R4, 8
ph32_loop:
    MOVI R2, 28
    SHR R3, R1, R2
    LOADB R3, [R3+hexdigits]
    STORE R3, [UART_TX]
    MOVI R2, 4
    SHL R1, R1, R2
    ADDI R4, R4, -1
    CMPI R4, 0
    JNZ ph32_loop
    POP R4
    POP R3
    POP R2
    POP R1
    RET

print_hex8:
    PUSH R1
    PUSH R2
    PUSH R3
    MOVI R2, 4
    SHR R3, R1, R2
    MOVI R2, 15
    AND R3, R3, R2
    LOADB R3, [R3+hexdigits]
    STORE R3, [UART_TX]
    AND R3, R1, R2
    LOADB R3, [R3+hexdigits]
    STORE R3, [UART_TX]
    POP R3
    POP R2
    POP R1
    RET

; ------------------------------------------------------------------------ read-only data
.data
hexdigits:     .ascii "0123456789abcdef"
s_banner:      .asciz "\e[2J\e[HEMUSYS ROM v1.0 | EMU32 | 64K RAM | 128K disk | boot #"
s_banner2:     .asciz "\n"
s_prompt:      .asciz "> "
s_ok:          .asciz "OK\n"
s_okw:         .asciz "OK"
s_ok_sp:       .asciz "OK "
s_pong:        .asciz "OK PONG\n"
s_cleared:     .asciz "OK cleared="
s_help:        .asciz "OK PING STATUS SET GET DEL LIST EXEC RUN REGS MEM RESET HELP\n"
s_st_boots:    .asciz "OK boots="
s_st_ops:      .asciz " ops="
s_st_keys:     .asciz " keys="
s_st_execs:    .asciz " execs="
s_st_cycles:   .asciz " cycles="
s_sp_r:        .asciz " R"
s_epc:         .asciz " EPC="
s_exec_ok:     .asciz "OK exit="
s_exec_err:    .asciz "ERR trap="
s_cycles:      .asciz " cycles="
s_out:         .asciz " out="
s_pc:          .asciz " pc="
s_tval:        .asciz " tval="
s_err_unknown: .asciz "ERR unknown command\n"
s_err_badkey:  .asciz "ERR bad key\n"
s_err_notfound: .asciz "ERR not found\n"
s_err_toolong: .asciz "ERR too long\n"
s_err_full:    .asciz "ERR store full\n"
s_err_badhex:  .asciz "ERR bad program\n"
s_err_badarg:  .asciz "ERR bad argument\n"
k_ping:        .asciz "PING"
k_status:      .asciz "STATUS"
k_set:         .asciz "SET"
k_get:         .asciz "GET"
k_del:         .asciz "DEL"
k_list:        .asciz "LIST"
k_exec:        .asciz "EXEC"
k_run:         .asciz "RUN"
k_regs:        .asciz "REGS"
k_mem:         .asciz "MEM"
k_reset:       .asciz "RESET"
k_help:        .asciz "HELP"
c_none:        .asciz "none"
c_syscall:     .asciz "syscall"
c_halt:        .asciz "halt"
c_budget:      .asciz "budget"
c_illegal:     .asciz "illegal"
c_div0:        .asciz "div0"
c_memfault:    .asciz "memfault"
c_priv:        .asciz "priv"
c_badsys:      .asciz "badsyscall"
c_badaddr:     .asciz "badaddr"
.align 4
cause_table:   .word c_none, c_syscall, c_halt, c_budget, c_illegal, c_div0, c_memfault, c_priv, c_badsys, c_badaddr
"""


@lru_cache(maxsize=1)
def build_rom() -> Program:
    prog = assemble(KERNEL_SOURCE, origin=0)
    if prog.end > 0x3000:
        raise RuntimeError(f"ROM overflows its 12 KiB region: {prog.end} bytes")
    return prog
