/* SPDX-License-Identifier: MIT */
/* bbstat: read the bluebox's USB metrics (firmware 1.5.3u or later with the metrics add-on) on Linux.
 *
 * The bluebox answers one USB vendor request (device, IN, bRequest 0xB1) with a 172-byte snapshot of
 * its counters. It asks nothing of the audio driver: device-level vendor requests go through usbfs
 * without claiming an interface, so this runs while a stream plays. Needs root (or a udev rule) for
 * /dev/bus/usb. Layout and meaning of every field: docs/metrics.md.
 *
 *   bbstat                 one snapshot, as text
 *   bbstat -w 100          every 100 ms, one line each, with what changed (Ctrl-C to stop)
 *   bbstat -w 100 -n 600   600 lines, then stop
 *   bbstat -w 30000        a line every 30 s (it still reads every 500 ms: the cycle totals wrap every ~10 s)
 *   bbstat -c -w 100       the same as CSV (a header, then one row per sample)
 *   bbstat -r              reset the peaks (engine, period, fills) after reading (with -w: each line's)
 *   bbstat -f reply.bin    print a saved raw reply instead of asking a bluebox
 *   bbstat -f a.bin b.bin  saved replies in order: the last, with what changed (clock, load) since the first
 *
 * Build:  cc -O2 -Wall -o bbstat bbstat.c
 * Brick:  zig cc -target aarch64-linux-gnu.2.28 -O2 -o bbstat bbstat.c
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/usbdevice_fs.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define VID 0x368e
#define PID 0x0018
#define REQ 0xB1
#define MAGIC 0x314D4242u /* "BBM1" */
#define RING 0x900u       /* both rings, bytes */
#define FRAME 6u          /* bytes a frame: 2 channels, 3 bytes */

enum { /* word index in the reply */
    W_MAGIC, W_LAYOUT, W_TICK, W_RATE, W_FB, W_INTEG, W_TREND, W_SILENT,
    W_WIN_OUT_DROPS, W_WIN_PMIN, W_WIN_PMAX, W_WIN_CAP_INC, W_WIN_FB_INC,
    W_P_WRITE, W_P_READ, W_P_ALT, W_P_RUN, W_C_WRITE, W_C_READ, W_C_ALT, W_C_RUN,
    W_CONNECTS, W_CAP_DROP_BYTES, W_CAP_DROP_EVENTS, W_TRIMS, W_CAP_MIN, W_CAP_MAX, W_OUT_INC,
    W_OUT_DROPS, W_CAP_INC, W_FB_INC, W_PMIN, W_PMAX, W_PMIN_LAST, W_PMAX_LAST, W_WINDOWS,
    W_BLOCKS, W_BUSY_LAST, W_BUSY_MAX, W_BUSY_SUM, W_PERIOD_LAST, W_PERIOD_SUM, W_PERIOD_MAX,
    W_COUNT
};

typedef struct { uint32_t w[W_COUNT]; double t; } snap;

/* What changed over a stretch of reads, added up a read at a time: the cycle totals wrap every ~10.7 s at
 * the M7's 400 MHz, and the silent blocks (word 7) and the window counts start again every 1.6 s. */
typedef struct {
    uint64_t busy, period, blocks, out_missed, cap_drop_bytes, trims;
    uint64_t out_drops, cap_missed, fb_missed, silent;
} delta;

/* a count kept as finished windows' total plus the current window's (a sum that went down: 0) */
static uint32_t both(const uint32_t *v, const uint32_t *w, int total, int win)
{
    uint32_t d = (w[total] + w[win]) - (v[total] + v[win]);
    return (int32_t)d < 0 ? 0 : d;
}

static void add(delta *d, const snap *a, const snap *b)
{
    const uint32_t *v = a->w, *w = b->w;
    d->busy += w[W_BUSY_SUM] - v[W_BUSY_SUM];
    d->period += w[W_PERIOD_SUM] - v[W_PERIOD_SUM];
    d->blocks += w[W_BLOCKS] - v[W_BLOCKS];
    d->out_missed += w[W_OUT_INC] - v[W_OUT_INC];
    d->cap_drop_bytes += w[W_CAP_DROP_BYTES] - v[W_CAP_DROP_BYTES];
    d->trims += w[W_TRIMS] - v[W_TRIMS];
    d->out_drops += both(v, w, W_OUT_DROPS, W_WIN_OUT_DROPS);
    d->cap_missed += both(v, w, W_CAP_INC, W_WIN_CAP_INC);
    d->fb_missed += both(v, w, W_FB_INC, W_WIN_FB_INC);
    /* the firmware clears it with its window: a count that went down started again */
    d->silent += w[W_SILENT] >= v[W_SILENT] ? w[W_SILENT] - v[W_SILENT] : w[W_SILENT];
}

static volatile sig_atomic_t stop;
static void on_signal(int s) { (void)s; stop = 1; }

static int read_sys(const char *dir, const char *name, char *out, size_t n)
{
    char p[512];
    snprintf(p, sizeof p, "/sys/bus/usb/devices/%s/%s", dir, name);
    FILE *f = fopen(p, "r");
    if (!f) return 0;
    int ok = fgets(out, (int)n, f) != NULL;
    fclose(f);
    return ok;
}

/* The bluebox's /dev/bus/usb node, or -1. */
static int open_bluebox(void)
{
    DIR *d = opendir("/sys/bus/usb/devices");
    if (!d) return -1;
    struct dirent *e;
    int fd = -1;
    while (fd < 0 && (e = readdir(d))) {
        char v[16], p[16], bus[16], dev[16], node[64];
        if (e->d_name[0] == '.' || strchr(e->d_name, ':')) continue;
        if (!read_sys(e->d_name, "idVendor", v, sizeof v) || !read_sys(e->d_name, "idProduct", p, sizeof p))
            continue;
        if (strtoul(v, 0, 16) != VID || strtoul(p, 0, 16) != PID) continue;
        if (!read_sys(e->d_name, "busnum", bus, sizeof bus) || !read_sys(e->d_name, "devnum", dev, sizeof dev))
            continue;
        snprintf(node, sizeof node, "/dev/bus/usb/%03d/%03d", atoi(bus), atoi(dev));
        fd = open(node, O_RDWR);
        if (fd < 0) fprintf(stderr, "bbstat: %s: %s\n", node, strerror(errno));
    }
    closedir(d);
    return fd;
}

static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

/* Check a raw reply and copy it into s. 0 on success; -1 with a message. */
static int parse(const uint8_t *buf, int n, snap *s)
{
    if (n < 8) { fprintf(stderr, "bbstat: short reply (%d bytes)\n", n); return -1; }
    memcpy(s->w, buf, 8);
    if (s->w[W_MAGIC] != MAGIC) { fprintf(stderr, "bbstat: not a metrics reply\n"); return -1; }
    unsigned version = s->w[W_LAYOUT] & 0xffff, len = s->w[W_LAYOUT] >> 16;
    if (version != 1 || len != W_COUNT * 4 || n < (int)len) {
        fprintf(stderr, "bbstat: layout %u, %u bytes (got %d): this bbstat reads layout 1\n", version, len, n);
        return -1;
    }
    memcpy(s->w, buf, len);
    return 0;
}

static int get(int fd, int reset, snap *s)
{
    uint8_t buf[256];
    struct usbdevfs_ctrltransfer c = {
        .bRequestType = 0xC0, .bRequest = REQ, .wValue = reset ? 1 : 0, .wIndex = 0,
        .wLength = sizeof buf, .timeout = 200, .data = buf,
    };
    int n = ioctl(fd, USBDEVFS_CONTROL, &c);
    s->t = now();
    if (n < 0) {
        fprintf(stderr, "bbstat: request failed: %s%s\n", strerror(errno),
                errno == EPIPE ? " (stalled: this firmware has no metrics; flash 1.5.3u or later with the metrics add-on)" : "");
        return -1;
    }
    return parse(buf, n, s);
}

static int get_file(const char *path, snap *s)
{
    uint8_t buf[256];
    FILE *f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "bbstat: %s: %s\n", path, strerror(errno)); return -1; }
    int n = (int)fread(buf, 1, sizeof buf, f);
    fclose(f);
    s->t = now();
    return parse(buf, n, s);
}

static unsigned fill(uint32_t write, uint32_t read) { return ((write - read + RING) % RING) / FRAME; }
static double fb_hz(uint32_t fb) { return fb * 1000.0 / 16384.0; }
#define BLOCK_US (32e6 / 48000) /* one engine block: 32 frames at 48 kHz */
/* Cycles a microsecond: from the blocks between reads when there are some, else from the last block's
 * period alone (one block: a rough figure). 0 if neither. */
static double mhz(const delta *d, const snap *s)
{
    if (d && d->blocks >= 2) return d->period / (d->blocks * BLOCK_US);
    return s->w[W_PERIOD_LAST] / BLOCK_US;
}

static void print_one(const snap *s, const delta *d)
{
    const uint32_t *w = s->w;
    printf("bluebox metrics (layout 1), up %.1f s, connections %u\n", w[W_TICK] / 1000.0, w[W_CONNECTS]);
    printf("  rate          %u Hz\n", w[W_RATE]);
    printf("  feedback      %.3f Hz (0x%06x), integrator %d, trend %d\n", fb_hz(w[W_FB]), w[W_FB],
           (int32_t)w[W_INTEG], (int32_t)w[W_TREND]);
    printf("  playback      %s, fill %u frames; low/high %u/%u (all), %u/%u (last 1.6 s window)\n",
           w[W_P_RUN] & 0xff ? "running" : "stopped", fill(w[W_P_WRITE], w[W_P_READ]), w[W_PMIN], w[W_PMAX],
           w[W_PMIN_LAST], w[W_PMAX_LAST]);
    printf("                packets dropped (ring full) %u, missed %u; engine blocks played silent %u (this 1.6 s window)\n",
           w[W_OUT_DROPS] + w[W_WIN_OUT_DROPS], w[W_OUT_INC], w[W_SILENT]);
    printf("  capture       %s, fill %u frames; low/high %u/%u; trims %u\n",
           w[W_C_RUN] & 0xff ? "running" : "stopped", fill(w[W_C_WRITE], w[W_C_READ]),
           w[W_CAP_MIN] / FRAME, w[W_CAP_MAX] / FRAME, w[W_TRIMS]);
    printf("                frames dropped (ring full) %u in %u blocks; packets missed %u\n",
           w[W_CAP_DROP_BYTES] / FRAME, w[W_CAP_DROP_EVENTS], w[W_CAP_INC] + w[W_WIN_CAP_INC]);
    printf("  feedback ep   reads missed %u\n", w[W_FB_INC] + w[W_WIN_FB_INC]);
    double f = mhz(d, s);
    printf("  engine        %u blocks; last %u cycles, peak %u", w[W_BLOCKS], w[W_BUSY_LAST], w[W_BUSY_MAX]);
    if (f > 0) {
        printf(" (%.0f / %.0f us of %.0f); peak gap between blocks %.0f us; ~%.0f MHz", w[W_BUSY_LAST] / f,
               w[W_BUSY_MAX] / f, BLOCK_US, w[W_PERIOD_MAX] / f, f);
        if (d && d->period) printf("; load %.1f %%", 100.0 * d->busy / d->period);
    }
    printf("\n");
}

static void header(void)
{
    printf("t_s,up_ms,rate,fb_hz,integ,trend,play_fill,play_min,play_max,out_drops,out_missed,silent,"
           "cap_fill,cap_min,cap_max,cap_drop_frames,cap_missed,trims,fb_missed,load_pct,busy_peak_us,"
           "gap_peak_us,blocks\n");
}

/* One line: the state at b, and what changed over d, CSV or text. */
static void print_delta(const delta *d, const snap *b, double t0, int csv)
{
    const uint32_t *w = b->w;
    double f = mhz(d, b), load = d->period ? 100.0 * d->busy / d->period : 0;
    if (csv) {
        printf("%.3f,%u,%u,%.3f,%d,%d,%u,%u,%u,%llu,%llu,%llu,%u,%u,%u,%llu,%llu,%llu,%llu,%.2f,%.0f,%.0f,%llu\n",
               b->t - t0, w[W_TICK], w[W_RATE], fb_hz(w[W_FB]), (int32_t)w[W_INTEG], (int32_t)w[W_TREND],
               fill(w[W_P_WRITE], w[W_P_READ]), w[W_PMIN], w[W_PMAX], (unsigned long long)d->out_drops,
               (unsigned long long)d->out_missed, (unsigned long long)d->silent, fill(w[W_C_WRITE], w[W_C_READ]),
               w[W_CAP_MIN] / FRAME, w[W_CAP_MAX] / FRAME, (unsigned long long)(d->cap_drop_bytes / FRAME),
               (unsigned long long)d->cap_missed, (unsigned long long)d->trims, (unsigned long long)d->fb_missed, load,
               f ? w[W_BUSY_MAX] / f : 0, f ? w[W_PERIOD_MAX] / f : 0, (unsigned long long)d->blocks);
        return;
    }
    printf("%7.2fs fb %.3f  play %3u (%u-%u) drop %llu miss %llu silent %llu  cap %3u (%u-%u) drop %llu miss %llu trim %llu"
           "  fbmiss %llu  load %.1f%% peak %.0fus gap %.0fus\n",
           b->t - t0, fb_hz(w[W_FB]), fill(w[W_P_WRITE], w[W_P_READ]), w[W_PMIN], w[W_PMAX],
           (unsigned long long)d->out_drops, (unsigned long long)d->out_missed, (unsigned long long)d->silent,
           fill(w[W_C_WRITE], w[W_C_READ]), w[W_CAP_MIN] / FRAME, w[W_CAP_MAX] / FRAME,
           (unsigned long long)(d->cap_drop_bytes / FRAME), (unsigned long long)d->cap_missed,
           (unsigned long long)d->trims, (unsigned long long)d->fb_missed, load, f ? w[W_BUSY_MAX] / f : 0,
           f ? w[W_PERIOD_MAX] / f : 0);
}

int main(int argc, char **argv)
{
    int every = 0, count = 0, csv = 0, reset = 0, o;
    const char *file = NULL;
    while ((o = getopt(argc, argv, "w:n:crf:")) != -1) {
        switch (o) {
        case 'w': every = atoi(optarg); break;
        case 'n': count = atoi(optarg); break;
        case 'c': csv = 1; break;
        case 'r': reset = 1; break;
        case 'f': file = optarg; break;
        default:
            fprintf(stderr, "usage: bbstat [-w ms [-n count]] [-c] [-r] | bbstat -f reply.bin [later.bin ...]\n");
            return 2;
        }
    }
    snap a, b;
    if (file) {
        if (get_file(file, &a)) return 1;
        delta d = {0};
        int more = optind < argc;
        for (; optind < argc; optind++) {
            if (get_file(argv[optind], &b)) return 1;
            add(&d, &a, &b);
            a = b;
        }
        print_one(&a, more ? &d : NULL);
        return 0;
    }
    int fd = open_bluebox();
    if (fd < 0) {
        fprintf(stderr, "bbstat: no bluebox (368e:0018) found, or no access (run as root)\n");
        return 1;
    }
    if (get(fd, reset && every, &a)) return 1;
    if (!every) {
        /* a second read half a second on: the clock and the load from 750 blocks, not one */
        delta d = {0};
        usleep(500000);
        if (get(fd, reset, &b)) return 1;
        add(&d, &a, &b);
        print_one(&b, &d);
        return 0;
    }
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    if (csv) header();
    double t0 = a.t;
    /* read at least every 500 ms (the cycle totals wrap every ~10.7 s); a line every `every` ms */
    int step = every < 500 ? every : 500;
    for (int k = 0; !stop && (!count || k < count); k++) {
        delta d = {0};
        double due = a.t + every / 1000.0;
        int last;
        do {
            double left = (due - now()) * 1000;
            last = left <= step;
            usleep((useconds_t)((last ? (left > 0 ? left : 0) : step) * 1000));
            if (get(fd, reset && last, &b)) return 1; /* -r: the peaks start again with each line */
            add(&d, &a, &b);
            a = b;
        } while (!stop && !last);
        print_delta(&d, &b, t0, csv);
        fflush(stdout);
    }
    return 0;
}
