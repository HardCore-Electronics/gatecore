#include "gc01.hpp"

#include <errno.h>
#include <poll.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <zlib.h>

#include <algorithm>

#include <atomic>

namespace gc01 {

static void put32(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }
static uint32_t get32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static std::atomic<int64_t> g_last_rx{0};
static std::mutex *g_gate = nullptr;
static thread_local bool g_gate_held = false;

void set_gate(std::mutex *gate) { g_gate = gate; }

void release_gate() {
    if (g_gate_held) {
        g_gate_held = false;
        g_gate->unlock();
    }
}

int64_t now_ms() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000LL + ts.tv_nsec / 1000000;
}

int64_t last_rx_ms() { return g_last_rx.load(std::memory_order_relaxed); }

uint32_t crc32(const uint8_t *p, size_t n, uint32_t prev) { return (uint32_t)::crc32(prev, p, (uInt)n); }

std::vector<uint8_t> encode(const Header &h, const uint8_t *payload, size_t n) {
    std::vector<uint8_t> f(kHeader + n);
    uint8_t *b = f.data();
    memcpy(b, "GC01", 4);
    b[4] = h.version; b[5] = h.cmd; b[6] = h.flags; b[7] = h.ptype;
    put32(b + 8, h.seq);
    put32(b + 12, (uint32_t)n);
    put32(b + 16, n ? crc32(payload, n) : 0);
    put32(b + 20, crc32(b, 20));
    if (n) memcpy(b + kHeader, payload, n);
    return f;
}

bool write_all(int fd, const uint8_t *p, size_t n, int timeout_ms) {
    int64_t give_up = timeout_ms < 0 ? -1 : now_ms() + timeout_ms;
    while (n) {
        ssize_t r = write(fd, p, n);
        if (r < 0 && errno == EINTR) continue;
        if (r < 0 && errno == EAGAIN) {
            if (give_up >= 0 && now_ms() >= give_up) return false;
            pollfd pf{fd, POLLOUT, 0};
            poll(&pf, 1, 100);
            continue;
        }
        if (r <= 0) return false;
        p += r;
        n -= (size_t)r;
        if (give_up >= 0) give_up = now_ms() + timeout_ms;      // progress: restart the timeout
    }
    return true;
}

void Receiver::drop(size_t n) {
    start_ += n;
    if (start_ == buf_.size()) {
        buf_.clear();
        start_ = 0;
    } else if (start_ > (1u << 20)) {                 // compact occasionally
        buf_.erase(buf_.begin(), buf_.begin() + start_);
        start_ = 0;
    }
}

bool Receiver::fill(int timeout_ms) {
    release_gate();
    pollfd pf{fd_, POLLIN, 0};
    int r = poll(&pf, 1, timeout_ms);
    if (r < 0) return errno == EINTR;
    if (r == 0) return true;                          // timeout: no data, still healthy
    if (pf.revents & (POLLERR | POLLNVAL)) return false;
    if (g_gate) {
        g_gate->lock();
        g_gate_held = true;
    }
    uint8_t tmp[65536];
    ssize_t n = read(fd_, tmp, sizeof tmp);
    if (n < 0) return errno == EINTR || errno == EAGAIN;
    if (n == 0) {                                     // host closed the port: wait, the gadget stays bound
        usleep(20000);
        return true;
    }
    buf_.insert(buf_.end(), tmp, tmp + n);
    g_last_rx.store(now_ms(), std::memory_order_relaxed);
    return true;
}

bool Receiver::next(Event &ev) {
    for (;;) {
        // 1. find the magic
        size_t i = 0;
        bool found = false;
        while (i + 4 <= avail()) {
            if (memcmp(at(i), "GC01", 4) == 0) { found = true; break; }
            i++;
        }
        if (!found) {
            size_t keep = avail() < 3 ? avail() : 3;          // a magic may straddle the boundary
            counters.resync_bytes += avail() - keep;
            drop(avail() - keep);
            if (!fill(1000)) return false;
            continue;
        }
        if (i) { counters.resync_bytes += i; drop(i); }
        // 2. header
        if (avail() < kHeader) { if (!fill(1000)) return false; continue; }
        uint8_t *b = at(0);
        if (crc32(b, 20) != get32(b + 20)) {          // 3. header CRC: no reply, rescan from magic+1
            counters.hdr_crc_errors++;
            drop(1);
            continue;
        }
        Header h;
        h.version = b[4]; h.cmd = b[5]; h.flags = b[6]; h.ptype = b[7];
        h.seq = get32(b + 8); h.length = get32(b + 12); h.payload_crc = get32(b + 16);
        ev.h = h;
        // 4. version and bounds
        if (h.version != kVersion) {
            drop(kHeader);
            ev.kind = Event::PROTOCOL_ERROR; ev.error = "BAD_VERSION";
            return true;
        }
        size_t bound = bound_(h.cmd, h.ptype);
        bool exact = h.cmd == DETECT && h.ptype == RAW_U8_NHWC;
        if (h.length > kGlobalMax || h.length > bound || (exact && h.length != bound)) {
            counters.bad_length++;
            drop(kHeader);                            // never read the announced payload; resync
            ev.kind = Event::PROTOCOL_ERROR; ev.error = "BAD_LENGTH";
            return true;
        }
        // 5. payload within the deadline; 6a. CRC over each chunk as it arrives
        int64_t deadline = now_ms() + deadline_ms_;
        size_t crc_n = 0;
        uint32_t c = 0;
        auto crc_more = [&] {
            size_t have = std::min(avail() - kHeader, (size_t)h.length);
            if (have > crc_n) { c = crc32(at(kHeader + crc_n), have - crc_n, c); crc_n = have; }
        };
        crc_more();
        while (avail() < kHeader + h.length) {
            int64_t left = deadline - now_ms();
            if (left <= 0) break;
            if (!fill((int)left)) return false;
            crc_more();
        }
        if (avail() < kHeader + h.length) {
            counters.rx_timeouts++;
            drop(kHeader);                            // keep what arrived: it may contain the next magic
            ev.kind = Event::PROTOCOL_ERROR; ev.error = "RX_TIMEOUT";
            return true;
        }
        // 6b. payload CRC
        const uint8_t *p = at(kHeader);
        if (c != h.payload_crc) {
            counters.crc_errors++;
            drop(kHeader + h.length);
            ev.kind = Event::PROTOCOL_ERROR;
            char m[96];
            snprintf(m, sizeof m, "CRC_ERROR");
            ev.error = m;
            return true;
        }
        payload_.assign(p, p + h.length);
        drop(kHeader + h.length);
        counters.rx_frames++;
        ev.kind = Event::MESSAGE;
        ev.payload = payload_.data();
        return true;
    }
}

}  // namespace gc01
