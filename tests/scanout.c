#ifdef NDEBUG
#undef NDEBUG
#endif
#include <stdint.h>
#include <string.h>
#include <assert.h>

#include "../vendor/xnu-8796/osfmk/console/m1721_scanout.h"
#include "../vendor/xnu-8796/osfmk/console/m1721_ramoops.h"

static uint32_t shadow[M1721_WIDTH * M1721_HEIGHT];
static uint32_t display[M1721_SCAN_SIZE / 4 + 2];
static uint32_t expected[M1721_SCAN_SIZE / 4 + 2];

static void
check_console(void)
{
	static struct m1721_ramoops log;
	assert(sizeof(log) == M1721_CONSOLE_SIZE);
	assert(M1721_CONSOLE_PA + M1721_CONSOLE_SIZE == 0x9fff7000u);
	m1721_console_append(NULL, 'x');
	m1721_console_append(&log, 'x');
	assert(log.next == 0 && log.used == 0 && log.data[0] == 0);
	log.magic = M1721_CONSOLE_MAGIC;
	m1721_console_append(&log, 'a');
	assert(log.next == 1 && log.used == 1 && log.data[0] == 'a');
	log.next = log.used = M1721_CONSOLE_BYTES - 1;
	m1721_console_append(&log, 'b');
	assert(log.next == 0 && log.used == M1721_CONSOLE_BYTES);
	m1721_console_append(&log, 'c');
	assert(log.data[M1721_CONSOLE_BYTES - 1] == 'b' && log.data[0] == 'c');
	assert(log.next == 1 && log.used == M1721_CONSOLE_BYTES);
	log.next = M1721_CONSOLE_BYTES;
	assert(!m1721_console_valid(&log));
	log.next = 0;
	log.used = 3;
	assert(!m1721_console_valid(&log));
}

static void
check_rect(unsigned x, unsigned y, unsigned width, unsigned height)
{
	memset(display, 0xa5, sizeof(display));
	memset(expected, 0xa5, sizeof(expected));
	m1721_present(display + 1, shadow, x, y, width, height);
	uint8_t *pixels = (uint8_t *)(expected + 1);
	for (unsigned row = y; row < y + height; row++) {
		for (unsigned col = x; col < x + width; col++) {
			unsigned index = row * M1721_WIDTH + col;
			memcpy(pixels + index * 3, &shadow[index], 3);
		}
	}
	assert(memcmp(display, expected, sizeof(expected)) == 0);
}

int
main(void)
{
	check_console();
	for (unsigned i = 0; i < M1721_WIDTH * M1721_HEIGHT; ++i) {
		shadow[i] = i * 0x19374b5u + 0xfeda6407u;
	}
	check_rect(0, 0, 8, 16);
	check_rect(1072, 1904, 8, 16);
	check_rect(0, 32, 1080, 16);
	check_rect(0, 0, 1080, 1920);

	memset(display, 0xa5, sizeof(display));
	memset(expected, 0xa5, sizeof(expected));
	m1721_present(display + 1, shadow, 1, 0, 8, 16);
	m1721_present(display + 1, shadow, 1076, 0, 8, 16);
	m1721_present(display + 1, shadow, 0, 1905, 8, 16);
	m1721_present(display + 1, shadow, 0, 0, 7, 16);
	m1721_present(display + 1, shadow, 0, 1, 8, UINT32_MAX);
	m1721_present(display + 1, NULL, 0, 0, 8, 16);
	assert(memcmp(display, expected, sizeof(expected)) == 0);
	return 0;
}
