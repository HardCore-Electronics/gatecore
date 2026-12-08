/*
 * v3_rx: device side of the V3 USB CDC-ACM throughput test (restart plan W1, decision D2: raw vs JPEG).
 *
 * Reads frames from /dev/ttyGS0 (raw mode) and acknowledges each one, so the host can measure one-way
 * host->device throughput and per-frame latency, and verify every byte.
 *
 * Protocol (all integers little-endian):
 *   host   -> "V3GO" u32 frame_size u32 n_frames
 *   device -> "V3OK"
 *   n times:
 *     host   -> frame_size bytes
 *     device -> u32 frame_index u32 adler32(frame)        (8-byte ack, sent as soon as the frame is complete)
 *   device -> one text line "V3END bytes=.. secs=.. MBps=.. reads=.. avg_read=.. max_read=.. cpu_user=.. cpu_sys=..\n"
 * Echo test (host/tests/check_gadget.py --echo):
 *   host   -> "V3EC" u32 n, then n bytes;  device -> the same n bytes, written back as they arrive
 * After a session it waits for the next command. "V3QT" makes it exit (the boot service restarts it).
 *
 * Build: riscv64-unknown-linux-gnu-gcc -O2 -o v3_rx v3_rx.c   (firmware/tools/v3_rx/build.sh)
 * Run:   as the boot service /etc/init.d/S90gatecore_test (dev images): owns /dev/ttyGS0, restarted after every
 *        exit, so host tests need only the COM port. Starting it over this image's pty-only adbd was unreliable
 *        (hung or lost sessions, wedged adbd), 2026-10-04.
 *        Foreground: v3_rx [/dev/ttyGS0]
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#define BUF_SZ (1 << 20)
#define MAX_FRAME (8u << 20)

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

static int read_full(int fd, void *p, size_t n)
{
    uint8_t *b = p;
    while (n) {
        ssize_t r = read(fd, b, n);
        if (r < 0 && errno == EINTR)
            continue;
        if (r <= 0)
            return -1;
        b += r;
        n -= (size_t)r;
    }
    return 0;
}

static int write_full(int fd, const void *p, size_t n)
{
    const uint8_t *b = p;
    while (n) {
        ssize_t r = write(fd, b, n);
        if (r < 0 && errno == EINTR)
            continue;
        if (r <= 0)
            return -1;
        b += r;
        n -= (size_t)r;
    }
    return 0;
}

static uint32_t rd32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static void wr32(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }

/* Adler-32 state update; MOD 65521. Defer the modulo every 5552 bytes (the standard zlib bound). */
static void adler_update(uint32_t *a, uint32_t *b, const uint8_t *p, size_t n)
{
    while (n) {
        size_t k = n < 5552 ? n : 5552;
        n -= k;
        while (k--) {
            *a += *p++;
            *b += *a;
        }
        *a %= 65521;
        *b %= 65521;
    }
}

int main(int argc, char **argv)
{
    const char *dev = argc > 1 ? argv[1] : "/dev/ttyGS0";
    /* O_NONBLOCK: a tty open can wait for carrier (host side not open yet). Open without waiting, set CLOCAL,
     * then switch back to blocking reads. */
    int fd = open(dev, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) {
        perror(dev);
        return 1;
    }
    struct termios t;
    if (tcgetattr(fd, &t) == 0) {
        cfmakeraw(&t);
        t.c_cflag |= CLOCAL | CREAD;
        t.c_cc[VMIN] = 1;
        t.c_cc[VTIME] = 0;
        tcsetattr(fd, TCSANOW, &t);
    }
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK);
    tcflush(fd, TCIOFLUSH);
    uint8_t *buf = malloc(BUF_SZ);
    if (!buf)
        return 1;
    fprintf(stderr, "v3_rx: listening on %s\n", dev);

    for (;;) {
        uint8_t hdr[12];
        /* resync on the magic: read byte by byte until "V3" */
        if (read_full(fd, hdr, 4) < 0)
            break;
        while (memcmp(hdr, "V3GO", 4) && memcmp(hdr, "V3QT", 4) && memcmp(hdr, "V3EC", 4)) {
            memmove(hdr, hdr + 1, 3);
            if (read_full(fd, hdr + 3, 1) < 0)
                goto out;
        }
        if (!memcmp(hdr, "V3QT", 4))
            break;
        if (!memcmp(hdr, "V3EC", 4)) {           /* echo: n bytes back as they arrive */
            if (read_full(fd, hdr + 4, 4) < 0)
                break;
            size_t left = rd32(hdr + 4);
            while (left) {
                ssize_t r = read(fd, buf, left < BUF_SZ ? left : BUF_SZ);
                if (r < 0 && errno == EINTR)
                    continue;
                if (r <= 0 || write_full(fd, buf, (size_t)r) < 0)
                    goto out;
                left -= (size_t)r;
            }
            continue;
        }
        if (read_full(fd, hdr + 4, 8) < 0)
            break;
        uint32_t fsz = rd32(hdr + 4), nfr = rd32(hdr + 8);
        if (fsz == 0 || fsz > MAX_FRAME || nfr == 0) {
            fprintf(stderr, "v3_rx: bad header size=%u n=%u\n", fsz, nfr);
            continue;
        }
        write_full(fd, "V3OK", 4);
        fprintf(stderr, "v3_rx: session frame=%u n=%u\n", fsz, nfr);

        struct rusage ru0, ru1;
        getrusage(RUSAGE_SELF, &ru0);
        unsigned long reads = 0, maxr = 0;
        uint64_t total = 0;
        double t0 = 0;
        for (uint32_t i = 0; i < nfr; i++) {
            uint32_t a = 1, b = 0;
            size_t left = fsz;
            while (left) {
                ssize_t r = read(fd, buf, left < BUF_SZ ? left : BUF_SZ);
                if (r < 0 && errno == EINTR)
                    continue;
                if (r <= 0)
                    goto out;
                if (total == 0)
                    t0 = now_s();       /* clock starts at the first payload byte */
                reads++;
                if ((unsigned long)r > maxr)
                    maxr = (unsigned long)r;
                adler_update(&a, &b, buf, (size_t)r);
                left -= (size_t)r;
                total += (uint64_t)r;
            }
            uint8_t ack[8];
            wr32(ack, i);
            wr32(ack + 4, b << 16 | a);
            if (write_full(fd, ack, 8) < 0)
                goto out;
        }
        double secs = now_s() - t0;
        getrusage(RUSAGE_SELF, &ru1);
        double cu = (ru1.ru_utime.tv_sec - ru0.ru_utime.tv_sec) + (ru1.ru_utime.tv_usec - ru0.ru_utime.tv_usec) * 1e-6;
        double cs = (ru1.ru_stime.tv_sec - ru0.ru_stime.tv_sec) + (ru1.ru_stime.tv_usec - ru0.ru_stime.tv_usec) * 1e-6;
        char line[256];
        int n = snprintf(line, sizeof line,
                         "V3END bytes=%llu secs=%.4f MBps=%.2f reads=%lu avg_read=%.0f max_read=%lu cpu_user=%.3f cpu_sys=%.3f\n",
                         (unsigned long long)total, secs, secs > 0 ? total / secs / 1e6 : 0.0, reads,
                         reads ? (double)total / reads : 0.0, maxr, cu, cs);
        write_full(fd, line, (size_t)n);
        fputs(line, stderr);
    }
out:
    fprintf(stderr, "v3_rx: exit\n");
    close(fd);
    return 0;
}
