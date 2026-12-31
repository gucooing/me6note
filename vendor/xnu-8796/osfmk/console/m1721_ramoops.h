/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef M1721_RAMOOPS_H
#define M1721_RAMOOPS_H

/* Only the console partition of this board's 1 MiB reserved RAM.
 * Layout matches the m1721 Android kernel fs/pstore/ram{,_core}.c, ECC off. */
#define M1721_CONSOLE_PA     0x9ff77000u
#define M1721_CONSOLE_SIZE   0x80000u
#define M1721_CONSOLE_MAGIC  0x43474244u
#define M1721_CONSOLE_BYTES  (M1721_CONSOLE_SIZE - 12u)

struct m1721_ramoops {
	uint32_t magic;
	uint32_t next;
	uint32_t used;
	uint8_t data[M1721_CONSOLE_BYTES];
};

static inline int
m1721_console_valid(volatile struct m1721_ramoops *log)
{
	return log && log->magic == M1721_CONSOLE_MAGIC &&
	       log->next < M1721_CONSOLE_BYTES && log->used <= M1721_CONSOLE_BYTES &&
	       (log->used == M1721_CONSOLE_BYTES || log->next == log->used);
}

/* Called under the console lock. Preserve Android's ring and append in place. */
static inline void
m1721_console_append(volatile struct m1721_ramoops *log, char c)
{
	if (!m1721_console_valid(log)) {
		return;
	}
	uint32_t next = log->next;
	if (next >= M1721_CONSOLE_BYTES) {
		return;
	}
	log->data[next++] = (uint8_t)c;
	if (log->used < M1721_CONSOLE_BYTES) {
		log->used++;
	}
	log->next = next == M1721_CONSOLE_BYTES ? 0 : next;
}

#endif
