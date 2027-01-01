// SPDX-License-Identifier: BSD-2-Clause-Patent
// Mach-O payload for the m1721 firmware test. No stack, MMIO or disk access.
// Validate the physical boot_args pointer, Darwin 22 ABI and in-memory ADT.
// Return the observations in registers to the Linux continuation in entry.S.
.text
.balign 16
.Lstart:
    mov x8, x0
    mov w0, #0x6d000000
    mov w1, wzr
    mov w2, wzr
    mov w3, wzr
    mov w4, wzr
    mrs x5, cntfrq_el0
    add w0, w0, #1
    mrs x9, CurrentEL
    cmp x9, #4
    b.ne .Lreturn
    mrs x9, sctlr_el1
    tst x9, #1
    b.ne .Lreturn
    add w0, w0, #1
    adr x9, .Lstart
    sub x9, x9, #0x1000
    mov x10, #POOL_START
    cmp x9, x10
    b.lo .Lreturn
    mov x10, #LAST_START
    cmp x9, x10
    b.hi .Lreturn
    add x10, x9, #0x4000
    cmp x8, x10
    b.ne .Lreturn
    ldr x1, [x8, #0x10]              // physBase
    ldr x2, [x8, #0x2d8]             // memSizeActual
    ldr w3, [x8, #0x68]              // deviceTreeLength
    ldr x4, [x8, #0x28]              // Video.v_baseAddr
    add w0, w0, #1
    cmp x1, x9
    b.ne .Lreturn
    ldr w10, [x8]
    mov w11, #2
    movk w11, #2, lsl #16
    cmp w10, w11
    b.ne .Lreturn
    mov x10, #WINDOW_BYTES
    cmp x2, x10
    b.ne .Lreturn
    ldr x11, [x8, #0x18]
    cmp x10, x11
    b.ne .Lreturn
    ldr x11, [x8, #0x2d0]
    cbnz x11, .Lreturn
    add w0, w0, #1
    ldr x10, [x8, #0x60]             // translate deviceTreeP from VA
    ldr x11, [x8, #8]
    sub x10, x10, x11
    cmp x10, #0x8000
    b.ne .Lreturn
    add x10, x1, x10
    cmp w3, #64
    b.lo .Lreturn
    cmp w3, #0x100000
    b.hi .Lreturn
    ldr x11, [x8, #0x20]             // topOfKernelData
    add x12, x10, x3
    cmp x12, x11
    b.hi .Lreturn
    add x12, x1, x2
    cmp x11, x12
    b.hi .Lreturn
    add x10, x10, #44               // ADT root's first property value
    adr x11, .Lroot
    mov w12, #12
1:
    ldrb w13, [x10], #1
    ldrb w14, [x11], #1
    cmp w13, w14
    b.ne .Lreturn
    subs w12, w12, #1
    b.ne 1b
    add w0, w0, #1
    mov w10, #0x90600000
    cmp x4, x10
    b.ne .Lreturn
    ldr x10, [x8, #0x38]
    mov w11, #4320
    cmp x10, x11
    b.ne .Lreturn
    ldr x10, [x8, #0x40]
    cmp x10, #1080
    b.ne .Lreturn
    ldr x10, [x8, #0x48]
    cmp x10, #1920
    b.ne .Lreturn
    ldr x10, [x8, #0x50]
    cmp x10, #32
    b.ne .Lreturn
    mov w0, #0x2101
    movk w0, #0x6d17, lsl #16
.Lreturn:
    mov w9, #0x40080000
    add w9, w9, #0x400
    br x9
.Lroot:
    .asciz "device-tree"
