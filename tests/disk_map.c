/* Exercise the actual XNU map decoder against a host-generated property. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "../vendor/xnu-8796/bsd/dev/m1721_disk.h"

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 3;
    uint32_t buffer[256] = {0};
    size_t bytes = fread(buffer, 1, sizeof(buffer), f);
    fclose(f);
    struct m6_map *map = (struct m6_map *)(void *)buffer;
    if (!m6_valid(map, (uint32_t)bytes, 267) || m6_valid(map, (uint32_t)bytes - 1, 267)) return 4;
    for (unsigned i = 0; i < 267; i++) {
        uint32_t lba;
        uint32_t run = m6_translate(map, i, &lba);
        uint32_t expected = i < 240 ? 800 + i : 80 + i - 240;
        if (lba != M6_P55_START + expected || run != (i < 240 ? 240 : 267) - i) return 5;
    }
    uint32_t lba = 0;
    if (m6_translate(map, 267, &lba) || m6_translate(map, UINT32_MAX, &lba)) return 6;
    map->extents[1].physical = M6_P55_LENGTH - 7;
    if (m6_valid(map, (uint32_t)bytes, 267)) return 7;
    map->extents[1].physical = 80;
    map->extents[1].logical--;
    if (m6_valid(map, (uint32_t)bytes, 267)) return 8;
    return 0;
}
