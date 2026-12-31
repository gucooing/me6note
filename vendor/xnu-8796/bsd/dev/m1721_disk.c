/*
 * Read-only OS and SystemOS disks from the verified D20AP 20H392 release.
 * No ext4 code or raw user partition device is exposed. Check the content of
 * each chunk against the pinned disk before copying any bytes out of it.
 */
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/buf.h>
#include <sys/conf.h>
#include <sys/disk.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/proc.h>
#include <miscfs/devfs/devfs.h>
#include <kern/locks.h>
#include <libkern/crypto/sha2.h>
#include <libkern/libkern.h>
#include "m1721_disk.h"

static LCK_GRP_DECLARE(m6_group, "m1721 images");
static LCK_MTX_DECLARE(m6_gate, &m6_group);
static const struct m6_map *images[2];
static uint32_t cache[M6_CHUNK * M6_SECTOR / 4];
static const struct m6_map *cached_map;
static uint32_t cached_chunk;
static int online;

/* SHA-256 of each image's sequence of per-chunk digests, including a short tail. */
static const uint8_t table_digests[2][32] = {
	"\xbc\x57\x2f\xe4\xa3\x24\xd4\x7a\x78\x46\x3e\xdc\x48\xef\xd4\x83"
	    "\x6d\x0c\xc0\xb6\x49\x83\x67\xa4\x2c\x07\x63\x68\x57\x84\xbc\xb9",
	"\x34\xe1\xa7\xc1\x9d\xc8\xb1\xab\x00\x13\x29\x76\x55\x2a\x84\x3f"
	    "\xf5\x3f\x80\xc7\x06\xa0\x5d\x6e\x08\x75\x3d\xdb\xa9\xbd\xb5\xc0",
};

static int
check_bytes(const void *data, uint32_t length, const uint8_t *expected)
{
	uint8_t actual[SHA256_DIGEST_LENGTH];
	SHA256_CTX ctx;
	SHA256_Init(&ctx);
	SHA256_Update(&ctx, data, length);
	SHA256_Final(actual, &ctx);
	return memcmp(actual, expected, sizeof(actual)) == 0;
}

/* Serialized by m6_gate after publication. */
static int
load_chunk(const struct m6_map *map, uint32_t chunk)
{
	if (cached_map == map && cached_chunk == chunk) {
		return 0;
	}
	cached_map = NULL;
	uint32_t first = chunk * M6_CHUNK;
	uint32_t count = MIN(M6_CHUNK, map->sectors - first);
	for (uint32_t done = 0; done < count;) {
		uint32_t lba = 0;
		uint32_t run = m6_translate(map, first + done, &lba);
		if (!run) {
			return EINVAL;
		}
		uint32_t n = MIN(run, count - done);
		int error = m1721_sdcc_read(lba, n, &cache[done * (M6_SECTOR / 4)]);
		if (error) {
			return error;
		}
		done += n;
	}
	if (!check_bytes(cache, count * M6_SECTOR, m6_hashes(map) + 32 * chunk)) {
		printf("m1721: %s chunk %u digest mismatch, check file extents\n",
		    map == images[0] ? "OS" : "SystemOS", chunk);
		return EIO;
	}
	cached_chunk = chunk;
	cached_map = map;
	return 0;
}

static int
read_image(const struct m6_map *map, uint64_t offset, uint8_t *dst, uint32_t length)
{
	uint64_t capacity = (uint64_t)map->sectors * M6_SECTOR;
	if (offset > capacity || length > capacity - offset) {
		return EINVAL;
	}
	while (length) {
		int error = load_chunk(map, (uint32_t)(offset / sizeof(cache)));
		if (error) {
			return error;
		}
		uint32_t skip = offset % sizeof(cache);
		uint32_t n = MIN(length, (uint32_t)sizeof(cache) - skip);
		memcpy(dst, (const uint8_t *)cache + skip, n);
		offset += n;
		dst += n;
		length -= n;
	}
	return 0;
}

/* Both IOKit and devfs share the cache and SDCC1 command engine. */
int
m1721_image_read(unsigned index, uint64_t offset, void *dst, uint32_t bytes)
{
	if (!online || index >= 2) {
		return ENXIO;
	}
	if (!dst || !bytes) {
		return EINVAL;
	}
	lck_mtx_lock(&m6_gate);
	int error = read_image(images[index], offset, dst, bytes);
	lck_mtx_unlock(&m6_gate);
	return error;
}

static int
check_headers(void)
{
	/* The OS image keeps its outer GPT. SystemOS is a bare container. */
	static const uint8_t uuid[16] = "\xca\x53\x88\x15\x24\xc1\x4e\xb7\x92\x95\x4d\x7b\x0f\x5b\xb9\xee";
	uint8_t sector[M6_SECTOR];
	uint64_t base = 34u * M6_SECTOR;
	if (read_image(images[0], M6_SECTOR, sector, sizeof(sector)) ||
	    memcmp(sector, "EFI PART", 8) ||
	    read_image(images[0], base, sector, sizeof(sector)) ||
	    memcmp(sector + 32, "NXSB", 4)) {
		printf("m1721: OS GPT or APFS container unavailable\n");
		return EIO;
	}
	/* Physical superblock resolved through the object map in this exact IPSW. */
	if (read_image(images[0], base + 21386u * 4096, sector, sizeof(sector)) ||
	    memcmp(sector + 32, "APSB", 4) || memcmp(sector + 240, uuid, 16)) {
		printf("m1721: OS volume superblock mismatch\n");
		return EIO;
	}
	printf("m1721: OS GPT, NXSB and APFS System UUID verified\n");
	if (read_image(images[1], 0, sector, sizeof(sector)) || memcmp(sector + 32, "NXSB", 4)) {
		printf("m1721: SystemOS APFS container unavailable\n");
		return EIO;
	}
	/* Exercise the last extent and the OS disk's partial final chunk. */
	for (unsigned i = 0; i < 2; i++) {
		if (read_image(images[i], (uint64_t)(images[i]->sectors - 1) * M6_SECTOR,
		    sector, sizeof(sector))) {
			return EIO;
		}
	}
	printf("m1721: SystemOS NXSB and both disk tails verified\n");
	return 0;
}

static int
image_open(dev_t dev, int flags, __unused int type, __unused struct proc *p)
{
	if (!online || (unsigned)minor(dev) >= 2) {
		return ENXIO;
	}
	return (flags & FWRITE) ? EROFS : 0;
}

static int
image_close(__unused dev_t dev, __unused int flags, __unused int type, __unused struct proc *p)
{
	return 0;
}

static int
image_size(dev_t dev)
{
	return (online && (unsigned)minor(dev) < 2) ? (int)images[minor(dev)]->sectors : -1;
}

static int
image_ioctl(dev_t dev, u_long request, caddr_t data, __unused int flags, __unused struct proc *p)
{
	int sectors = image_size(dev);
	if (sectors < 0) {
		return ENXIO;
	}
	switch (request) {
	case DKIOCGETBLOCKCOUNT:
		*(uint64_t *)data = (unsigned)sectors;
		return 0;
	case DKIOCGETBLOCKSIZE:
	case DKIOCGETPHYSICALBLOCKSIZE:
		*(uint32_t *)data = M6_SECTOR;
		return 0;
	case DKIOCSETBLOCKSIZE:
		return *(uint32_t *)data == M6_SECTOR ? 0 : EINVAL;
	case DKIOCISWRITABLE:
		*(uint32_t *)data = 0;
		return 0;
	case DKIOCGETMAXBLOCKCOUNTREAD:
		*(uint64_t *)data = M6_CHUNK;
		return 0;
	case DKIOCGETMAXSEGMENTCOUNTREAD:
		*(uint64_t *)data = 1;
		return 0;
	case DKIOCGETMAXBLOCKCOUNTWRITE:
	case DKIOCGETMAXSEGMENTCOUNTWRITE:
		*(uint64_t *)data = 0;
		return 0;
	default:
		return ENOTTY;
	}
}

static void
image_strategy(buf_t bp)
{
	dev_t dev = buf_device(bp);
	daddr64_t block = buf_blkno(bp);
	uint32_t bytes = buf_count(bp);
	caddr_t dst = NULL;
	int error = 0;
	buf_setresid(bp, bytes);
	if (!(buf_flags(bp) & B_READ)) {
		error = EROFS;
	} else if (block < 0 || block > image_size(dev)) {
		error = EINVAL;
	} else if (bytes && !(error = buf_map(bp, &dst))) {
		error = m1721_image_read(minor(dev), (uint64_t)block * M6_SECTOR, dst, bytes);
		buf_unmap(bp);
		if (!error) {
			buf_setresid(bp, 0);
		}
	}
	if (error) {
		buf_seterror(bp, error);
	}
	buf_biodone(bp);
}

static const struct bdevsw m6_bdev = {
	.d_open = image_open,
	.d_close = image_close,
	.d_strategy = image_strategy,
	.d_ioctl = image_ioctl,
	.d_dump = eno_dump,
	.d_psize = image_size,
	.d_type = D_DISK,
};

int
m1721_images_start(const void *os, uint32_t os_bytes, const void *sys, uint32_t sys_bytes)
{
	if (online) {
		return EBUSY;
	}
	if (!m6_valid(os, os_bytes, M6_OS_SECTORS) || !m6_valid(sys, sys_bytes, M6_SYS_SECTORS)) {
		return EINVAL;
	}
	images[0] = os;
	images[1] = sys;
	for (unsigned i = 0; i < 2; i++) {
		if (!check_bytes(m6_hashes(images[i]), m6_table_bytes(images[i]->sectors), table_digests[i])) {
			printf("m1721: unexpected 20H392 disk hash table %u\n", i);
			return EINVAL;
		}
	}
	int error = m1721_sdcc_init();
	if (error || (error = check_headers())) {
		return error;
	}
	int major_no = bdevsw_add(-1, &m6_bdev);
	if (major_no < 0) {
		return ENXIO;
	}
	void *node = devfs_make_node(makedev(major_no, 0), DEVFS_BLOCK, UID_ROOT, GID_OPERATOR, 0400, "m6os");
	if (!node || !devfs_make_node(makedev(major_no, 1), DEVFS_BLOCK, UID_ROOT, GID_OPERATOR, 0400, "m6systemos")) {
		if (node) {
			devfs_remove(node);
		}
		bdevsw_remove(major_no, &m6_bdev);
		return ENXIO;
	}
	online = 1;
	printf("m1721: /dev/m6os and /dev/m6systemos online, read only\n");
	return 0;
}
