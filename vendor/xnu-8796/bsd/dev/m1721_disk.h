/* m1721 /chosen image maps. Fields are little-endian, in 512-byte sectors. */
#ifndef M1721_DISK_H
#define M1721_DISK_H

#define M6_P55_START    12189696u
#define M6_P55_LENGTH   48881631u
#define M6_CARD_LENGTH  61071360u
#define M6_CHUNK        256u
#define M6_SECTOR       512u
#define M6_OS_SECTORS   10719299u
#define M6_SYS_SECTORS  5357568u

int m1721_sdcc_init(void);
int m1721_sdcc_read(uint32_t, uint32_t, uint32_t *);
int m1721_images_start(const void *, uint32_t, const void *, uint32_t);
int m1721_image_read(unsigned, uint64_t, void *, uint32_t);

struct m6_extent {
	uint32_t logical;
	uint32_t physical; /* relative to p55 */
	uint32_t length;
};

struct m6_map {
	uint32_t version;
	uint32_t sectors;
	uint32_t chunk;
	uint32_t count;
	struct m6_extent extents[]; /* then SHA-256 for each chunk, in logical order */
};

static inline uint32_t
m6_table_bytes(uint32_t sectors)
{
	return 32u * ((sectors + M6_CHUNK - 1) / M6_CHUNK);
}

static inline const uint8_t *
m6_hashes(const struct m6_map *map)
{
	return (const uint8_t *)(map->extents + map->count);
}

static inline int
m6_valid(const struct m6_map *map, uint32_t bytes, uint32_t sectors)
{
	if (!map || bytes < sizeof(*map) || map->version != 1 || map->sectors != sectors ||
	    map->chunk != M6_CHUNK || !map->count || map->count > 4096 ||
	    bytes != sizeof(*map) + sizeof(struct m6_extent) * map->count + m6_table_bytes(sectors)) {
		return 0;
	}
	uint32_t pos = 0;
	for (uint32_t i = 0; i < map->count; i++) {
		const struct m6_extent *e = &map->extents[i];
		if (e->logical != pos || !e->length || e->length > sectors - pos ||
		    !e->physical || e->physical >= M6_P55_LENGTH || (e->physical | pos) % 8 ||
		    e->length > M6_P55_LENGTH - e->physical) {
			return 0;
		}
		pos += e->length;
	}
	return pos == sectors;
}

/* Translate one run at a time. A hash chunk can straddle extents. */
static inline uint32_t
m6_translate(const struct m6_map *map, uint32_t pos, uint32_t *lba)
{
	if (pos >= map->sectors) {
		return 0;
	}
	uint32_t lo = 0, hi = map->count;
	while (hi - lo > 1) {
		uint32_t mid = lo + (hi - lo) / 2;
		if (pos < map->extents[mid].logical) {
			hi = mid;
		} else {
			lo = mid;
		}
	}
	const struct m6_extent *e = &map->extents[lo];
	uint32_t skip = pos - e->logical;
	*lba = M6_P55_START + e->physical + skip;
	return e->length - skip;
}

#endif
