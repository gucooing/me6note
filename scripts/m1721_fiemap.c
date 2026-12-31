/* Read-only Android helper. Run from the directory containing the two images. */
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/fiemap.h>
#include <linux/fs.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

#define BATCH 128
#define SECTOR 512
#define PART_BYTES (48881631ULL * SECTOR)

static void check(int pass, const char *message)
{
    if (!pass) {
        fprintf(stderr, "%s (errno %d)\n", message, errno);
        exit(1);
    }
}

static void compare(int file, int part, uint64_t off, uint64_t physical, uint64_t length)
{
    static unsigned char a[1024 * 1024], b[sizeof a];
    while (length) {
        ssize_t n = length < sizeof a ? (ssize_t)length : (ssize_t)sizeof a;
        check(pread(file, a, n, off) == n && pread(part, b, n, physical) == n,
              "short image or partition read");
        check(!memcmp(a, b, n), "file and partition disagree");
        length -= n;
        off += n;
        physical += n;
    }
}

static void image(int part, dev_t device, const char *name, uint64_t bytes, int full)
{
    struct stat st;
    int fd = open(name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    check(fd >= 0 && !fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_dev == device &&
          st.st_nlink == 1 && !(st.st_mode & 0222) && (uint64_t)st.st_size == bytes,
          "expected a read-only raw image on userdata");
    size_t space = sizeof(struct fiemap) + BATCH * sizeof(struct fiemap_extent);
    struct fiemap *map = malloc(space);
    check(map != NULL, "fiemap allocation");
    uint64_t pos = 0;
    int last = 0;
    while (!last && pos < bytes) {
        memset(map, 0, space);
        map->fm_start = pos;
        map->fm_length = FIEMAP_MAX_OFFSET;
        map->fm_flags = FIEMAP_FLAG_SYNC;
        map->fm_extent_count = BATCH;
        check(!ioctl(fd, FS_IOC_FIEMAP, map) && map->fm_mapped_extents &&
              map->fm_mapped_extents <= BATCH, "cannot map image");
        for (unsigned i = 0; i < map->fm_mapped_extents; i++) {
            struct fiemap_extent *e = &map->fm_extents[i];
            uint64_t p = e->fe_physical, n = e->fe_length;
            check(!last && pos < bytes && !(e->fe_flags & ~FIEMAP_EXTENT_LAST) &&
                  e->fe_logical == pos && n && p && !((p | n) % 4096) &&
                  p < PART_BYTES && n <= PART_BYTES - p && n <= ((bytes + 4095) & ~4095ULL) - pos,
                  "hole, unsafe flags or out-of-bounds extent");
            last = e->fe_flags & FIEMAP_EXTENT_LAST;
            if (n > bytes - pos) n = bytes - pos;
            if (full || n <= 8192) {
                compare(fd, part, pos, p, n);
            } else {
                compare(fd, part, pos, p, 4096);
                compare(fd, part, pos + n - 4096, p + n - 4096, 4096);
            }
            printf("%s %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
                   name, pos / SECTOR, p / SECTOR, n / SECTOR);
            pos += n;
        }
    }
    check(last && pos == bytes, "incomplete image map");
    free(map);
    close(fd);
}

int main(int argc, char **argv)
{
    int full = argc == 2 && !strcmp(argv[1], "--full");
    check(argc == 1 || full, "usage: m1721_fiemap [--full]");
    int part = open("/dev/block/mmcblk0p55", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    struct stat st;
    uint64_t size = 0;
    check(part >= 0 && !fstat(part, &st) && S_ISBLK(st.st_mode) &&
          !ioctl(part, BLKGETSIZE64, &size) && size == PART_BYTES, "wrong userdata partition");
    image(part, st.st_rdev, "OS.raw", 5488281088ULL, full);
    image(part, st.st_rdev, "SystemOS.raw", 2743074816ULL, full);
    close(part);
    puts("OK");
    return 0;
}
