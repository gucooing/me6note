/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef M1721_SCANOUT_H
#define M1721_SCANOUT_H

#define M1721_PANEL_PA  0x90001000u
#define M1721_SHADOW_PA 0x90600000u
#define M1721_WIDTH     1080u
#define M1721_HEIGHT    1920u
#define M1721_SCAN_SIZE (M1721_WIDTH * M1721_HEIGHT * 3u)

/* The LK scanout and ramoops console have 4K-aligned, fixed physical
 * addresses. Reserve and release whole VM pages, then apply the byte
 * offset only to the pointer used by the console. */
struct m1721_mapping {
	uint32_t base;
	uint32_t length;
	uint32_t offset;
};

static inline struct m1721_mapping
m1721_console_mapping(uint32_t address, uint32_t size, uint32_t page)
{
	uint32_t mask = page - 1;
	uint32_t offset = address & mask;
	return (struct m1721_mapping){ address - offset, (size + offset + mask) & ~mask, offset };
}

/* Four BGRX pixels become three aligned stores to the little-endian
 * RGB888 surface. Text cells and scanlines both start on 4-pixel boundaries.
 * Volatile word accesses also work for the early uncached mappings. */
static inline void
m1721_present(volatile uint32_t *panel, const volatile uint32_t *shadow,
    unsigned x, unsigned y, unsigned width, unsigned height)
{
	if (!panel || !shadow || ((x | width) & 3u) ||
	    x >= M1721_WIDTH || width > M1721_WIDTH - x ||
	    y >= M1721_HEIGHT || height > M1721_HEIGHT - y) {
		return;
	}
	for (unsigned row = y; row < y + height; ++row) {
		unsigned start = row * M1721_WIDTH + x;
		const volatile uint32_t *src = shadow + start;
		volatile uint32_t *dst = panel + start / 4 * 3;
		for (unsigned col = 0; col < width; col += 4, src += 4, dst += 3) {
			uint32_t a = src[0] & 0xffffffu;
			uint32_t b = src[1] & 0xffffffu;
			uint32_t c = src[2] & 0xffffffu;
			uint32_t d = src[3];
			dst[0] = a | (b << 24);
			dst[1] = (b >> 8) | (c << 16);
			dst[2] = (c >> 16) | (d << 8);
		}
	}
}

#endif
