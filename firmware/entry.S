// SPDX-License-Identifier: BSD-2-Clause-Patent
// LK enters at the measured Linux offset. Keep x0 (Qualcomm FDT) intact.
.text
.balign 16
.Lstart:
    b .Lcopy
    nop
    .quad 0x80000
#ifdef NATIVE_DISK_SIZE
    .quad NATIVE_DISK_SIZE + 0x400000
#else
    .quad LINUX_SPAN + 0x800000
#endif
    .quad 0xa
    .space 24
    .ascii "ARM\x64"
    .word 0
.Lcopy:
    // The return trampoline and the board BDS both use the measured LK layout.
    adr x4, .Lstart
    mov x5, #0x40080000
    cmp x4, x5
    b.ne .Lfallback
    mov x5, #0x43400000
    cmp x0, x5
    b.ne .Lfallback
    mrs x5, CurrentEL
    cmp x5, #4
    b.ne .Lfallback
    // Quiesce the MSM8953 APCS watchdog before decompression in SEC.
    mov w4, #0xb010000
    add w4, w4, #7, lsl #12
    mov w5, #1
    str wzr, [x4, #8]
    str w5, [x4, #4]
    str w5, [x4]
    dsb sy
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

    // Fixed offset shared with M1721Boot.h. The marker selects the FAT size
    // and whether Linux is present at 0x40880000.
.org 0x3f8
#ifdef NATIVE_DISK_SIZE
    .ascii "M6NATIVE"
.Lreturn:
    // Loader refused the image before XNU entry. Show one magenta bar per
    // stage on the measured RGB888 scanout, with no stack or firmware calls.
    lsr w6, w0, #24
    sub w7, w6, #1
    cmp w7, #3
    b.hi .Lfallback
    mov w8, #0x90000000
    add x8, x8, #1, lsl #12
    mov w9, #255
    mov w10, #3240
4:
    mov x11, #16
5:
    mov x12, x8
    mov x13, #96
6:
    strb w9, [x12], #1
    strb wzr, [x12], #1
    strb w9, [x12], #1
    subs x13, x13, #1
    b.ne 6b
    add x8, x8, x10
    subs x11, x11, #1
    b.ne 5b
    add x8, x8, x10, lsl #3
    subs w6, w6, #1
    b.ne 4b
    dsb sy
.Lfallback:
    // There is no Linux payload in this layout. Fail closed on a wrong
    // EL, entry address, FDT pointer or rejected kernel.
    msr daifset, #15
    wfe
    b .Lfallback
#else
    .ascii "M6RETURN"
.Lreturn:
    mov w16, w0
    mov w17, w1
    mov w18, w2
    mov w19, w3
    mov w20, w4
    mov w21, w5
    mov x0, #0x43400000
    ldr w6, [x0, #4]
    rev w6, w6
    cmp w6, #0x200, lsl #12
    b.hi .Llinux
    cmp w6, #(.Lend-.Lkey+40)
    b.lo .Llinux
    add x6, x0, x6
    sub x6, x6, #(.Lend-.Lkey)
    add x7, x0, #40
    adr x8, .Lkey
.Lnext:
    mov x9, #0
.Lcompare:
    ldrb w10, [x7, x9]
    ldrb w11, [x8, x9]
    cmp w10, w11
    b.ne .Ladvance
    add x9, x9, #1
    cmp x9, #(.Lend-.Lkey)
    b.ne .Lcompare
    add x7, x7, #(.Lvalue-.Lkey)
    mov w10, w16
    bl .Lhex
    lsr w9, w16, #24
    cmp w9, #0x6d
    b.ne .Llinux
    mov w10, w17
    bl .Lhex
    mov w10, w18
    bl .Lhex
    mov w10, w19
    bl .Lhex
    mov w10, w20
    bl .Lhex
    mov w10, w21
    bl .Lhex
    b .Llinux
.Ladvance:
    add x7, x7, #1
    cmp x7, x6
    b.ls .Lnext
.Llinux:
.Lfallback:
    msr daifset, #15
    mov x1, #0
    mov x2, #0
    mov x3, #0
    dsb sy
    ic iallu
    dsb sy
    isb
    b .Lstart + 0x800000
.Lhex:
    mov w11, #8
3:
    lsr w12, w10, #28
    cmp w12, #10
    add w13, w12, #48
    add w12, w12, #87
    csel w12, w13, w12, lo
    strb w12, [x7], #1
    lsl w10, w10, #4
    subs w11, w11, #1
    b.ne 3b
    add x7, x7, #1
    ret
.Lkey:
    .ascii "androidboot.m6uefi="
.Lvalue:
    .ascii "00000000-00000000-00000000-00000000-00000000-00000000"
.Lend:
#endif
.org 0x1000
.Lpayload:
