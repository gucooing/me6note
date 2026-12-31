/*
 * MSM8953 SDCC1 on Meizu m1721. Poll SDHCI in PIO mode. The only card
 * configuration changes are the volatile bus width and high-speed timing.
 * Clock/reset sequence cross-checked with the msm8953 GCC frequency table
 * and the UniXNU vince and daisy ports. Leave PMIC rails and CPU clocks alone.
 */
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/errno.h>
#include <kern/clock.h>
#include <mach/mach_time.h>
#include "m1721_disk.h"

extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);

static volatile uint32_t *gcc, *core, *host;
static uint32_t settle_us;
static uint32_t last_cmd, status, response;

/* 32-bit register offsets in bytes. The controller is clocked by SDCC1_APPS. */
enum {
	MCI_PWR = 0x00, MCI_STAT = 0x6c, MCI_MODE = 0x78, PWR_REQ = 0xdc,
	PWR_CLEAR = 0xe4, PWR_REPLY = 0xe8,
	SD_BLOCK = 0x04, SD_ARG = 0x08, SD_CMD = 0x0c, SD_RESP = 0x10,
	SD_DATA = 0x20, SD_STATE = 0x24, SD_CTL = 0x28, SD_CLOCK = 0x2c,
	SD_STATUS = 0x30, SD_ENABLE = 0x34, SD_SIGNAL = 0x38, SD_CTL2 = 0x3c,
	SD_VENDOR = 0x10c,
	SD_R1 = 0x1a, SD_R1B = 0x1b, SD_R2 = 0x09, SD_R3 = 0x02,
	SD_DONE = 1, SD_TRANSFER = 2, SD_READ = 0x20, SD_ERROR = 0x8000,
	SD_RESET_LINES = 6u << 24, SD_RCA = 2u << 16,
};

static uint64_t
deadline(uint32_t ms)
{
	uint64_t limit;
	clock_interval_to_deadline(ms, 1000000u, &limit);
	return limit;
}

static int
wait_bits(volatile uint32_t *reg, uint32_t mask, uint32_t value, uint32_t ms)
{
	uint64_t limit = deadline(ms);
	do {
		status = *reg;
		if ((status & mask) == value) {
			return 0;
		}
	} while (mach_absolute_time() < limit);
	return ETIMEDOUT;
}

static void
sd_write(uint32_t offset, uint32_t value)
{
	host[offset / 4] = value;
	if (settle_us) {
		delay(settle_us);
	}
}

static int
event(uint32_t mask)
{
	uint64_t limit = deadline(mask == SD_DONE ? 100 : 1000);
	do {
		status = host[SD_STATUS / 4];
		if (status & SD_ERROR) {
			return EIO;
		}
		if (status & mask) {
			sd_write(SD_STATUS, mask);
			return 0;
		}
	} while (mach_absolute_time() < limit);
	return ETIMEDOUT;
}

static void
ack_power(void)
{
	uint32_t request = core[PWR_REQ / 4] & 15;
	if (request) {
		core[PWR_CLEAR / 4] = request;
		core[PWR_REPLY / 4] = ((request & 3) ? 1 : 0) | ((request & 12) ? 4 : 0);
	}
}

static int
set_source(int slow)
{
	/* 19.2 MHz / 12 / 4 for identification, GPLL0 / 16 for HS SDR. */
	gcc[2] = slow ? 0x2017 : 0x011f;
	if (slow) {
		gcc[3] = 1;
		gcc[4] = 0xfc;
		gcc[5] = 0xfb;
	}
	gcc[1] = 1;
	return wait_bits(&gcc[1], 1, 0, 10);
}

static int
card_clock(int slow)
{
	sd_write(SD_CLOCK, 0xe0001);
	if (set_source(slow)) {
		return EIO;
	}
	settle_us = slow ? 10 : 0;
	if (wait_bits(&host[SD_CLOCK / 4], 2, 2, 20)) {
		return ETIMEDOUT;
	}
	sd_write(SD_CLOCK, 0xe0005);
	delay(1000);
	return 0;
}

static int
reset_lines(void)
{
	sd_write(SD_STATUS, ~0u);
	sd_write(SD_CLOCK, host[SD_CLOCK / 4] | SD_RESET_LINES);
	return wait_bits(&host[SD_CLOCK / 4], SD_RESET_LINES, 0, 100);
}

static int
command(uint32_t index, uint32_t arg, uint32_t type, uint32_t blocks)
{
	last_cmd = index;
	response = 0;
	uint32_t inhibit = (blocks || type == SD_R1B) ? 3 : 1;
	if (wait_bits(&host[SD_STATE / 4], inhibit, 0, 100)) {
		return ETIMEDOUT;
	}
	uint32_t mode = 0;
	sd_write(SD_STATUS, ~0u);
	if (blocks) {
		if ((index != 8 && index != 17 && index != 18) || blocks > M6_CHUNK) {
			return EINVAL;
		}
		sd_write(SD_BLOCK, (blocks << 16) | M6_SECTOR);
		mode = blocks == 1 ? 0x12 : 0x36; /* read, count, optional multi + auto CMD12 */
	}
	sd_write(SD_ARG, arg);
	sd_write(SD_CMD, (index << 24) | ((type | (blocks ? 0x20 : 0)) << 16) | mode);
	int error = event(SD_DONE);
	if (error) {
		return error;
	}
	response = host[SD_RESP / 4];
	if (type == SD_R1B && event(SD_TRANSFER)) {
		return EIO;
	}
	if ((type == SD_R1 || type == SD_R1B) && (response & 0xfd380080u)) {
		return EIO;
	}
	return 0;
}

static int
in_state(uint32_t state)
{
	return !command(13, SD_RCA, SD_R1, 0) && ((response >> 9) & 15) == state;
}

static int
receive(uint32_t *dst, uint32_t blocks)
{
	for (uint32_t i = 0; i < blocks; i++) {
		int error = event(SD_READ);
		if (error) {
			return error;
		}
		for (unsigned j = 0; j < M6_SECTOR / sizeof(*dst); j++) {
			*dst++ = host[SD_DATA / 4];
		}
	}
	return event(SD_TRANSFER);
}

static int
setup_card(void)
{
	if (command(0, 0, 0, 0)) {
		return EIO;
	}
	uint64_t limit = deadline(1200);
	do {
		delay(1000);
		if (command(1, 0x40ff8080u, SD_R3, 0)) {
			return EIO;
		}
	} while (!(response & 0x80000000u) && mach_absolute_time() < limit);
	if ((response & 0xc0000000u) != 0xc0000000u || command(2, 0, SD_R2, 0)) {
		return ENXIO;
	}
	if (command(3, SD_RCA, SD_R1, 0) && (reset_lines() || !in_state(3))) {
		return EIO;
	}
	if (command(7, SD_RCA, SD_R1B, 0) ||
	    command(6, (3u << 24) | (183u << 16) | (2u << 8), SD_R1B, 0) || !in_state(4)) {
		return EIO;
	}
	sd_write(SD_CTL, 0xb20); /* 1.8 V signalling, 8-bit SDR */
	if (command(6, (3u << 24) | (185u << 16) | (1u << 8), SD_R1B, 0) || !in_state(4)) {
		return EIO;
	}
	sd_write(SD_CTL, 0xb24);
	if (card_clock(0) || !in_state(4)) {
		return EIO;
	}
	/* EXT_CSD: insist on the user area of this sector-addressed 32 GB SKU. */
	uint32_t ext[128];
	if (command(8, 0, SD_R1, 1) || receive(ext, 1)) {
		return EIO;
	}
	if ((((uint8_t *)ext)[179] & 7) || ext[212 / 4] != M6_CARD_LENGTH) {
		return ENXIO;
	}
	return 0;
}

int
m1721_sdcc_init(void)
{
	printf("m1721: SDCC1 enabling AHB and APPS\n");
	gcc = (volatile uint32_t *)ml_io_map(0x01842000, 4096);
	core = (volatile uint32_t *)ml_io_map(0x07824000, 4096);
	if (!gcc || !core) {
		return ENOMEM;
	}
	host = core + 0x900 / 4;
	for (int i = 7; i >= 6; i--) {
		gcc[i] |= 1;
		if (wait_bits(&gcc[i], 1u << 31, 0, 10)) {
			printf("m1721: SDCC1 clock %d stopped (%08x)\n", i, status);
			return ETIMEDOUT;
		}
	}
	sd_write(SD_CLOCK, 0xe0001);
	if (set_source(0)) {
		return ETIMEDOUT;
	}
	delay(10);
	core[MCI_PWR / 4] |= 0x80;
	if (wait_bits(&core[MCI_STAT / 4], 1, 0, 10) ||
	    wait_bits(&core[MCI_PWR / 4], 0x80, 0, 10)) {
		printf("m1721: SDCC1 reset timed out (%08x)\n", status);
		return ETIMEDOUT;
	}
	core[MCI_MODE / 4] = 1;
	core[MCI_MODE / 4] = 0x2001;
	ack_power();
	/* Drop the bootloader's HS400 select and use MCLK, with 1.8 V pads. */
	sd_write(SD_VENDOR, (host[SD_VENDOR / 4] & ~((15u << 18) | (3u << 8))) |
	    (2u << 8) | (3u << 15));
	sd_write(SD_SIGNAL, 0);
	sd_write(SD_ENABLE, 0x03ff0023);
	sd_write(SD_CTL, 0xb00);
	delay(1000);
	ack_power();
	sd_write(SD_CTL2, 1u << 19);
	delay(1000);
	ack_power();
	if (card_clock(1)) {
		printf("m1721: SDCC1 identification clock failed\n");
		return EIO;
	}
	int error = setup_card();
	if (error) {
		printf("m1721: SDCC1 init CMD%u err=%d sts=%08x resp=%08x\n",
		    last_cmd, error, status, response);
	} else {
		printf("m1721: SDCC1 eMMC %u sectors, 8-bit HS PIO\n", M6_CARD_LENGTH);
	}
	return error;
}

int
m1721_sdcc_read(uint32_t lba, uint32_t count, uint32_t *dst)
{
	if (lba < M6_P55_START || lba >= M6_P55_START + M6_P55_LENGTH ||
	    !count || count > M6_CHUNK || count > M6_P55_START + M6_P55_LENGTH - lba) {
		return EINVAL;
	}
	int error = command(count == 1 ? 17 : 18, lba, SD_R1, count);
	if (!error) {
		error = receive(dst, count);
	}
	if (error) {
		printf("m1721: SDCC1 CMD%u read err=%d sts=%08x resp=%08x\n",
		    last_cmd, error, status, response);
		(void)reset_lines();
	}
	return error;
}
