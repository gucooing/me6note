// SPDX-License-Identifier: BSD-2-Clause-Patent
// Boot CPU, before translation or caches. x20 is the physical boot_args.
// Mark XNU entry next to DarwinBoot's green square on the actual RGB888
// scanout. Only touch the panel when the m1721 shadow layout matches.
	add	x9, x20, #BA_VIDEO
	ldr	x10, [x9]
	mov	w11, #0x90600000
	cmp	x10, x11
	b.ne	Lm1721_entry_done
	ldr	x10, [x9, #16]
	mov	w11, #4320
	cmp	x10, x11
	b.ne	Lm1721_entry_done
	ldr	x10, [x9, #24]
	cmp	x10, #1080
	b.ne	Lm1721_entry_done
	ldr	x10, [x9, #32]
	cmp	x10, #1920
	b.ne	Lm1721_entry_done
	ldr	x10, [x9, #40]
	cmp	x10, #32
	b.ne	Lm1721_entry_done
	mov	w9, #0x90000000
	add	x9, x9, #1, lsl #12
	mov	w10, #3240
	mov	w11, #1872
	madd	x9, x10, x11, x9
	add	x9, x9, #2988
	mov	w11, #24
	mov	w12, #255
Lm1721_entry_row:
	mov	w13, #72
Lm1721_entry_pixel:
	sub	w13, w13, #1
	strb	w12, [x9, x13]
	cbnz	w13, Lm1721_entry_pixel
	add	x9, x9, x10
	subs	w11, w11, #1
	b.ne	Lm1721_entry_row
	dsb	sy
Lm1721_entry_done:
