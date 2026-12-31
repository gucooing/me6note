// SPDX-License-Identifier: BSD-2-Clause-Patent
// LK enters at the measured Linux offset. Keep x0 (Qualcomm FDT) intact.
.text
.balign 16
.Lstart:
    b .Lcopy
    nop
    .quad 0x80000
    .quad FD_SIZE + (.Lpayload - .Lstart)
    .quad 0xa
    .space 24
    .ascii "ARM\x64"
    .word 0
.Lcopy:
    adr x4, .Lpayload
    mov x5, #FD_BASE
    mov x6, #FD_SIZE
    mov x7, x5
1:
    ldp x8, x9, [x4], #16
    stp x8, x9, [x7], #16
    subs x6, x6, #16
    b.ne 1b
    dsb sy
    // Publish the relocated instructions before entering SEC.
    mrs x10, ctr_el0
    ubfx x10, x10, #16, #4
    mov x11, #4
    lsl x10, x11, x10
    mov x8, x5
2:
    dc cvac, x8
    add x8, x8, x10
    cmp x8, x7
    b.lo 2b
    dsb sy
    ic iallu
    dsb sy
    isb
    br x5
.balign 16
.Lpayload:
