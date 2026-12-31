// SPDX-License-Identifier: BSD-2-Clause-Patent
// Temporary m1721 Linux boot wrapper. No stack, storage or firmware calls.
// Optional scanout sampling only reads MDP5 on the active boot screen.
// x0..x3 go to the original Image at the next 2 MiB boundary unchanged.
.text
.balign 8
.Limage:
    b .Lentry
    nop
    .space 48                       // Filled with the ARM64 Image header by the builder.
    .ascii "ARM\x64"
    .word 0
.Lentry:
    adr x4, .Limage
    cbz x0, .Llinux
    tst x0, #7
    b.ne .Llinux
    ldr w5, [x0]
    rev w5, w5
    mov w6, #0xfeed
    movk w6, #0xd00d, lsl #16
    cmp w5, w6
    b.ne .Llinux
    ldr w5, [x0, #4]
    rev w5, w5
    cmp w5, #0x200, lsl #12         // 2 MiB protocol maximum
    b.hi .Llinux
    cmp w5, #(.Lend-.Lkey+40)
    b.lo .Llinux
    add x6, x0, x5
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
    // Replace just the placeholder bytes within the in-memory boot arguments.
    add x7, x7, #(.Lvalue-.Lkey)
    mov w10, w4
    bl .Lhex
    mov w10, w0
    bl .Lhex
    mrs x10, cntfrq_el0
    bl .Lhex
    mrs x10, CurrentEL
    lsr w10, w10, #2
    bl .Lhex
    mrs x10, mpidr_el1
    bl .Lhex
#ifdef SAMPLE_MDP5
    // msm8953: RGB0, then VIG0 if RGB0 has no source. Read the active pipe
    // settings, never the pixels. No clock, display or GPIO writes.
    movz x14, #0x1a1, lsl #16
    add x14, x14, #5, lsl #12
    ldr w10, [x14, #0x14]
    cbnz w10, .Lrgb
    sub x14, x14, #16, lsl #12
    ldr w10, [x14, #0x14]
.Lrgb:
    bl .Lhex
    ldr w10, [x14, #0x00]
    bl .Lhex
    ldr w10, [x14, #0x24]
    bl .Lhex
    ldr w10, [x14, #0x30]
    bl .Lhex
    ldr w10, [x14, #0x34]
    bl .Lhex
#ifdef TEST_STRIPE
    // Only use the observed m1721 RAM layout and the exact active RGB888
    // scanout. Keep a copy of the top 48 rows inside the unused prefix.
    mov w9, #0x40080000
    cmp x4, x9
    b.ne .Ldone
    mov w9, #0x43400000
    cmp x0, x9
    b.ne .Ldone
    ldr w15, [x14, #0x14]
    mov w9, #0x90000000
    add w9, w9, #1, lsl #12
    cmp w15, w9
    b.ne .Ldone
    ldr w10, [x14]
    mov w9, #1080
    movk w9, #1920, lsl #16
    cmp w10, w9
    b.ne .Ldone
    ldr w10, [x14, #0x24]
    cmp w10, #3240
    b.ne .Ldone
    ldr w10, [x14, #0x30]
    mov w9, #0x243f
    movk w9, #2, lsl #16
    cmp w10, w9
    b.ne .Ldone
    ldr w10, [x14, #0x34]
    mov w9, #1
    movk w9, #2, lsl #16
    cmp w10, w9
    b.ne .Ldone
    add x7, x7, #(.Lbarvalue-.Lbarkey)
    add x16, x4, #4096
    mov x17, x15
    mov w6, #19440
2:
    ldr x9, [x17], #8
    str x9, [x16], #8
    subs w6, w6, #1
    b.ne 2b
    mov x17, x15
    mov w6, #48
3:
    mov w9, #0xff
4:
    mov w10, #360
    lsr w11, w9, #8
    lsr w12, w9, #16
5:
    strb w9, [x17], #1
    strb w11, [x17], #1
    strb w12, [x17], #1
    subs w10, w10, #1
    b.ne 5b
    lsl w9, w9, #8
    tst w9, #0xffffff
    b.ne 4b
    subs w6, w6, #1
    b.ne 3b
    dsb sy
    ldrb w8, [x15]
    ldrb w9, [x15, #1081]
    ldrb w10, [x15, #2162]
    and w8, w8, w9
    and w8, w8, w10
    ldrb w9, [x17, #-1]
    and w8, w8, w9
    // About one second, bounded even if the virtual counter stops.
    mrs x10, cntvct_el0
    mrs x11, cntfrq_el0
    mov w12, #0x4000000
6:
    mrs x13, cntvct_el0
    sub x13, x13, x10
    cmp x13, x11
    b.hs 7f
    subs w12, w12, #1
    b.ne 6b
7:
    mov x17, x15
    add x16, x4, #4096
    mov w6, #19440
8:
    ldr x9, [x16], #8
    str x9, [x17], #8
    subs w6, w6, #1
    b.ne 8b
    dsb sy
    cmp w8, #255
    cset w10, eq
    bl .Lhex
.Ldone:
#endif
#endif
    dsb sy
    b .Llinux
.Ladvance:
    add x7, x7, #1
    cmp x7, x6
    b.ls .Lnext
.Llinux:
    b .Limage + 0x200000

.Lhex:
    mov w11, #8
1:
    lsr w12, w10, #28
    cmp w12, #10
    add w13, w12, #48
    add w12, w12, #87
    csel w12, w13, w12, lo
    strb w12, [x7], #1
    lsl w10, w10, #4
    subs w11, w11, #1
    b.ne 1b
    add x7, x7, #1
    ret
.Lkey:
    .ascii "androidboot.m6hand="
.Lvalue:
    .ascii "00000000-00000000-00000000-00000000-00000000"
#ifdef SAMPLE_MDP5
    .ascii "-00000000-00000000-00000000-00000000-00000000"
#ifdef TEST_STRIPE
    .ascii " "
.Lbarkey:
    .ascii "androidboot.m6bar="
.Lbarvalue:
    .ascii "00000000"
#endif
#endif
.Lend:
