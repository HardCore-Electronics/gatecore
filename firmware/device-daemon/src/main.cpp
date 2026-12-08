// gatecore-daemon v1 (restart plan W3): GC01 v0.3 over /dev/ttyGS0 -> AI2D -> KPU (default YOLOv9-T 320; YOLOv8n-compatible head) -> decode/NMS -> reply.
// One long-running process, three threads:
//   gc-rx      frames + CRC-checks requests (CRC runs while the payload arrives) and keeps reading the port while the
//              KPU runs, so request N+1 is on the device by the time N is answered when the host pipelines;
//   gc-worker  serves the requests strictly in arrival order (DETECT, PING, DEVICE_INFO, protocol errors). It is the
//              only writer to the port and the only nncase user;
//   gc-wdog    stall watchdog per stage + a heartbeat line on the console (R-HANG aid, see README); it also drives
//              the status LED through /dev/gc-led (gc_led module, D4): dim green idle, green blink while detecting,
//              red for 5 s after an error and while the worker is stalled. Before the daemon serves, gc_led shows dim blue.
// Up to --inflight requests are queued between the two (DEVICE_INFO "max_inflight"); the receiver blocks when the
// queue is full, which back-pressures the host through USB flow control. Commands: DETECT (RAW_U8_NHWC; binary 20×6
// or JSON result), PING, DEVICE_INFO. JPEG and the v1.1 commands answer BAD_PAYLOAD / BAD_COMMAND.
//
// Usage: gatecore-daemon --model <kmodel> [--dev /dev/ttyGS0] [--nms 0.45] [--stats 500] [--inflight 2]
//                        [--heartbeat 60] [--stall-ms 2000] [--no-kmsg] [--no-led] [--no-out-invalidate] [--verbose]
//                        [--verify] [--fence] [--serialize]
// The last three are diagnostics for the rare pipelined-only wrong results (laptop round 4, 2026-10-07), all off by
// default: --verify checks every stage's data against earlier runs of the same frame (counts in the heartbeat,
// first differences logged), --fence fences the input copy before AI2D, --serialize keeps the receiver idle while a
// frame is inferred (CPU-side overlap off; costs throughput).
// Started by /etc/init.d/S95gatecore_daemon (GC_DAEMON=yes in /etc/gatecore/usb.conf).

#include <dirent.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <termios.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "gc01.hpp"
#include "infer.hpp"

#ifndef GATECORE_VERSION
#define GATECORE_VERSION "0.2.3-v1"
#endif

using namespace gc01;
static size_t g_raw_len = 20 + 320 * 320 * 3;
static volatile sig_atomic_t g_stop = 0;
static int g_kmsg = -1;                                    // /dev/kmsg: watchdog/heartbeat lines reach the console
static std::atomic<int> g_fd{-1};
constexpr int kTxTimeoutMs = 1000;                         // drop a reply if the host reads nothing for 1 s

// ---- stage tracking for the watchdog ----------------------------------------------------------------------------
enum { ST_REPLY = 10, ST_INFO = 11 };
static std::atomic<int> g_stage{ST_IDLE};
static std::atomic<int64_t> g_stage_since{0};
static std::atomic<uint32_t> g_stage_seq{0};
static void set_stage(int s) {
    g_stage_since.store(now_ms());                         // seq_cst: the watchdog never sees a new stage with an old time
    g_stage.store(s);
}
static const char *stage_name(int s) {
    switch (s) {
    case ST_IDLE: return "IDLE";
    case ST_COPY: return "COPY";
    case ST_AI2D: return "AI2D";
    case ST_KPU: return "KPU";
    case ST_POST: return "POST";
    case ST_REPLY: return "REPLY";
    case ST_INFO: return "INFO";
    }
    return "?";
}
enum { RX_READ = 0, RX_QUEUE_FULL = 1, RX_REOPEN = 2 };
static std::atomic<int> g_rx_state{RX_READ};
static const char *rx_name(int s) { return s == RX_READ ? "reading" : s == RX_QUEUE_FULL ? "queue-full" : "reopening"; }

static std::atomic<uint64_t> g_inferences{0}, g_tx_frames{0}, g_tx_drops{0};
static std::atomic<int64_t> g_err_ms{0};                  // time of the last error (inference, port, stall): LED red

// ---- status LED (/dev/gc-led, D4) ----------------------------------------------------------------------------------
constexpr uint32_t kLedIdle = 0x001000, kLedBusyHi = 0x003000, kLedBusyLo = 0x000600, kLedError = 0x200000;
constexpr int64_t kLedErrorHoldMs = 5000, kLedBusyWindowMs = 500;
static int g_led = -1;                                     // -1: no LED (module not loaded, or --no-led)
static uint32_t g_led_rgb = 0xffffffff;
static void led_set(uint32_t rgb) {                        // gc-wdog only; writes on change, at most 4/s
    if (g_led < 0 || rgb == g_led_rgb) return;
    char b[8];
    snprintf(b, sizeof b, "%06x", (unsigned)(rgb & 0xffffff));
    if (write(g_led, b, 6) == 6) g_led_rgb = rgb;
}
static bool g_verify = false;
static std::atomic<uint64_t> g_v_frames{0}, g_v_nhwc_bad{0}, g_v_ai2d_diff{0}, g_v_out_diff{0};
static std::mutex g_link_mu;
static LinkCounters g_link;                                // receiver counters, published after every frame

// Log to stderr (/tmp/gatecore-daemon.log) and, for level <= 5, to the kernel log so it shows on the UART console
// even if /tmp is lost (hang + reset).
static void logmsg(int level, const char *fmt, ...) {
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    fprintf(stderr, "%s\n", b);
    if (g_kmsg >= 0 && level <= 5) {
        char k[540];
        int n = snprintf(k, sizeof k, "<%d>gatecore: %s", level, b);
        if (write(g_kmsg, k, (size_t)n) < 0) {}
    }
}

// ---- bounded queue rx -> worker -----------------------------------------------------------------------------------
struct Job {
    Event::Kind kind = Event::MESSAGE;
    Header h;
    std::string error;
    std::vector<uint8_t> payload;
    LinkCounters link;                                     // receiver counters when this request arrived
    int64_t t_rx = 0;
};

class JobQueue {
public:
    explicit JobQueue(size_t cap) : cap_(cap) {}
    void push(Job &&j) {
        std::unique_lock<std::mutex> l(mu_);
        if (q_.size() >= cap_) g_rx_state = RX_QUEUE_FULL;
        not_full_.wait(l, [&] { return q_.size() < cap_; });
        g_rx_state = RX_READ;
        q_.push_back(std::move(j));
        not_empty_.notify_one();
    }
    void pop(Job &j) {
        std::unique_lock<std::mutex> l(mu_);
        not_empty_.wait(l, [&] { return !q_.empty(); });
        j = std::move(q_.front());
        q_.pop_front();
        not_full_.notify_one();
    }
    size_t size() {
        std::lock_guard<std::mutex> l(mu_);
        return q_.size();
    }
    // Payload buffers circulate rx -> worker -> rx, so a 307 KB frame is never allocated on the hot path.
    std::vector<uint8_t> spare() {
        std::lock_guard<std::mutex> l(mu_);
        if (spares_.empty()) return {};
        auto v = std::move(spares_.back());
        spares_.pop_back();
        return v;
    }
    void give_back(std::vector<uint8_t> &&v) {
        std::lock_guard<std::mutex> l(mu_);
        if (spares_.size() < cap_ + 2) spares_.push_back(std::move(v));
    }

private:
    size_t cap_;
    std::mutex mu_;
    std::condition_variable not_full_, not_empty_;
    std::deque<Job> q_;
    std::vector<std::vector<uint8_t>> spares_;
};

static size_t bound(uint8_t cmd, uint8_t ptype) {
    if (cmd == DETECT && ptype == RAW_U8_NHWC) return g_raw_len;
    if (cmd == DETECT && ptype == JPEG) return 2u << 20;
    return 4096;
}

static int open_port(const char *dev) {
    int fd = open(dev, O_RDWR | O_NOCTTY | O_NONBLOCK);     // non-blocking open: never wait for carrier
    if (fd < 0) return -1;
    termios t;
    if (tcgetattr(fd, &t) == 0) {
        cfmakeraw(&t);
        t.c_cflag |= CLOCAL | CREAD;
        tcsetattr(fd, TCSANOW, &t);
    }
    tcflush(fd, TCIOFLUSH);
    return fd;                                               // stays non-blocking; the receiver polls
}

static bool reply(const Header &req, uint8_t cmd, uint8_t flags, uint8_t ptype, const void *p, size_t n) {
    Header h;
    h.cmd = cmd;
    h.flags = RESPONSE | flags;
    h.ptype = ptype;
    h.seq = req.seq;
    auto f = encode(h, (const uint8_t *)p, n);
    int fd = g_fd.load();
    bool ok = fd >= 0 && write_all(fd, f.data(), f.size(), kTxTimeoutMs);
    if (ok) g_tx_frames++;
    else logmsg(4, "reply seq %u dropped: host not reading for %d ms (drops %llu)", h.seq, kTxTimeoutMs,
                (unsigned long long)++g_tx_drops);
    return ok;
}

static bool error_reply(const Header &req, const char *code, const std::string &msg) {
    std::string j = std::string("{\"error\":\"") + code + "\",\"message\":\"" + msg + "\"}";
    return reply(req, ERROR, ERR, JSON, j.data(), j.size());
}

// SoC temperature. The SDK's canaan_thermal driver returns the RAW tsensor register (bit 12 = data valid, low 12 bits
// = code), not millidegrees. Convert with Canaan's polynomial (k230_docs, K230 Little Core Linux Driver API Reference,
// TS section: 0x1c08 -> 42.18 C). If a future kernel reports millidegrees, fall back to that. Each read power-cycles
// the sensor and sleeps 20 ms in the driver, so it is read only for DEVICE_INFO, never on the inference path.
static double temperature_c() {
    std::ifstream f("/sys/class/thermal/thermal_zone0/temp");
    long v = 0;
    if (!(f >> v)) return -1.0;
    if (v >= 0x1000 && v < 0x2000) {
        double c = (double)(v & 0xfff);
        return 1e-10 * c * c * c * c * 1.01472 - 1e-6 * c * c * c * 1.10063 + 4.36150e-3 * c * c - 7.10128 * c + 3565.87;
    }
    return v / 1000.0;
}

// "GateCore V1.0 rev A" on the board DTB, "devkit" otherwise.
static std::string hardware_version() {
    std::ifstream f("/proc/device-tree/model");
    std::string m;
    std::getline(f, m, '\0');
    return m.find("GateCore") != std::string::npos ? m : std::string("devkit");
}

// ---- gc-rx ---------------------------------------------------------------------------------------------------------
static void rx_loop(std::string dev, JobQueue *q) {
    pthread_setname_np(pthread_self(), "gc-rx");
    Receiver rx(g_fd.load(), bound);
    Event ev;
    while (!g_stop) {
        bool ok = rx.next(ev);
        release_gate();                                       // --serialize: never hold it while queueing or reopening
        if (!ok) {                                            // port error: reopen
            g_rx_state = RX_REOPEN;
            g_err_ms = now_ms();
            logmsg(4, "port error, reopening %s", dev.c_str());
            int old = g_fd.exchange(-1);
            if (old >= 0) close(old);
            int fd = -1;
            while (fd < 0 && !g_stop) {
                sleep(1);
                fd = open_port(dev.c_str());
            }
            g_fd = fd;
            LinkCounters keep = rx.counters;
            rx = Receiver(fd, bound);
            rx.counters = keep;
            g_rx_state = RX_READ;
            continue;
        }
        Job j;
        j.kind = ev.kind;
        j.h = ev.h;
        j.error = ev.error;
        j.link = rx.counters;
        j.t_rx = now_ms();
        if (ev.kind == Event::MESSAGE) {
            j.payload = q->spare();
            rx.take_payload(j.payload);
        }
        {
            std::lock_guard<std::mutex> l(g_link_mu);
            g_link = rx.counters;
        }
        q->push(std::move(j));
    }
}

// ---- gc-wdog -------------------------------------------------------------------------------------------------------
static void dump_threads() {
    DIR *d = opendir("/proc/self/task");
    if (!d) return;
    while (dirent *e = readdir(d)) {
        if (e->d_name[0] == '.') continue;
        std::string base = std::string("/proc/self/task/") + e->d_name;
        std::string comm, wchan, stat;
        std::ifstream(base + "/comm") >> comm;
        std::getline(std::ifstream(base + "/wchan"), wchan);
        std::getline(std::ifstream(base + "/stat"), stat);
        size_t rp = stat.rfind(')');
        char state = rp != std::string::npos && rp + 2 < stat.size() ? stat[rp + 2] : '?';
        logmsg(4, "  thread %s %s state %c wchan %s", e->d_name, comm.c_str(), state, wchan.empty() ? "-" : wchan.c_str());
    }
    closedir(d);
}

static void watchdog_loop(int heartbeat_s, int stall_ms, JobQueue *q, int64_t t_start) {
    pthread_setname_np(pthread_self(), "gc-wdog");
    int64_t last_hb = now_ms(), last_stall_log = 0;
    uint64_t inf_hb = g_inferences.load();
    bool stalled = false, blink = false;
    uint64_t inf_led = inf_hb;
    int64_t last_busy = 0;
    while (!g_stop) {
        usleep(250000);
        int64_t now = now_ms();
        int st = g_stage.load();
        int64_t in_stage = now - g_stage_since.load();
        int64_t lr = last_rx_ms();
        double rx_age = lr ? (now - lr) / 1000.0 : -1.0;
        if (st != ST_IDLE && in_stage > stall_ms) {
            g_err_ms = now;
            if (!stalled || now - last_stall_log >= 10000) {
                logmsg(4, "WATCHDOG: worker in %s for %.1f s (seq %u); rx %s, last rx byte %.1f s ago, queue %zu",
                       stage_name(st), in_stage / 1000.0, g_stage_seq.load(), rx_name(g_rx_state.load()), rx_age, q->size());
                dump_threads();
                last_stall_log = now;
                stalled = true;
            }
        } else if (stalled) {
            logmsg(4, "WATCHDOG: worker moved on (now %s, seq %u)", stage_name(st), g_stage_seq.load());
            stalled = false;
        }
        {                                                  // status LED
            uint64_t inf_now = g_inferences.load();
            int64_t err = g_err_ms.load();
            if (inf_now != inf_led) { last_busy = now; inf_led = inf_now; }
            if (stalled || (err && now - err < kLedErrorHoldMs)) led_set(kLedError);
            else if (now - last_busy < kLedBusyWindowMs) { blink = !blink; led_set(blink ? kLedBusyHi : kLedBusyLo); }
            else led_set(kLedIdle);
        }
        if (heartbeat_s > 0 && now - last_hb >= heartbeat_s * 1000LL) {
            uint64_t inf = g_inferences.load();
            LinkCounters c;
            {
                std::lock_guard<std::mutex> l(g_link_mu);
                c = g_link;
            }
            char vb[128] = "";
            if (g_verify)
                snprintf(vb, sizeof vb, " | verify %llu nhwc-bad %llu ai2d-diff %llu out-diff %llu",
                         (unsigned long long)g_v_frames.load(), (unsigned long long)g_v_nhwc_bad.load(),
                         (unsigned long long)g_v_ai2d_diff.load(), (unsigned long long)g_v_out_diff.load());
            logmsg(5, "hb up %llds inf %llu (%.1f/s) stage %s rx %s q %zu last-rx %.1fs | rx %llu tx %llu drop %llu "
                   "crc %llu to %llu hdr %llu len %llu resync %llu%s",
                   (long long)((now - t_start) / 1000), (unsigned long long)inf, (inf - inf_hb) * 1000.0 / (now - last_hb),
                   stage_name(st), rx_name(g_rx_state.load()), q->size(), rx_age, (unsigned long long)c.rx_frames,
                   (unsigned long long)g_tx_frames.load(), (unsigned long long)g_tx_drops.load(),
                   (unsigned long long)c.crc_errors, (unsigned long long)c.rx_timeouts, (unsigned long long)c.hdr_crc_errors,
                   (unsigned long long)c.bad_length, (unsigned long long)c.resync_bytes, vb);
            last_hb = now;
            inf_hb = inf;
        }
    }
}

int main(int argc, char **argv) {
    std::string model, dev = "/dev/ttyGS0";
    float nms = 0.45f;
    int stats_every = 500, inflight = 2, heartbeat_s = 60, stall_ms = 2000;
    bool verbose = false, use_kmsg = true, use_led = true, out_invalidate = true, fence = false, serialize = false;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--model" && i + 1 < argc) model = argv[++i];
        else if (a == "--dev" && i + 1 < argc) dev = argv[++i];
        else if (a == "--nms" && i + 1 < argc) nms = (float)atof(argv[++i]);
        else if (a == "--stats" && i + 1 < argc) stats_every = atoi(argv[++i]);
        else if (a == "--inflight" && i + 1 < argc) inflight = atoi(argv[++i]);
        else if (a == "--heartbeat" && i + 1 < argc) heartbeat_s = atoi(argv[++i]);
        else if (a == "--stall-ms" && i + 1 < argc) stall_ms = atoi(argv[++i]);
        else if (a == "--no-kmsg") use_kmsg = false;
        else if (a == "--no-led") use_led = false;
        else if (a == "--no-out-invalidate") out_invalidate = false;
        else if (a == "--verify") g_verify = true;
        else if (a == "--fence") fence = true;
        else if (a == "--serialize") serialize = true;
        else if (a == "--verbose") verbose = true;
        else {
            fprintf(stderr, "usage: %s --model <kmodel> [--dev %s] [--nms 0.45] [--stats 500] [--inflight 2] [--heartbeat 60] "
                    "[--stall-ms 2000] [--no-kmsg] [--no-led] [--no-out-invalidate] [--verbose] [--verify] [--fence] [--serialize]\n",
                    argv[0], dev.c_str());
            return 2;
        }
    }
    if (model.empty()) { fprintf(stderr, "--model is required\n"); return 2; }
    if (inflight < 1) inflight = 1;
    if (inflight > 4) inflight = 4;
    signal(SIGTERM, [](int) { g_stop = 1; exit(0); });
    signal(SIGINT, [](int) { g_stop = 1; exit(0); });
    signal(SIGPIPE, SIG_IGN);
    if (use_kmsg) g_kmsg = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);

    int64_t t_start = now_ms();
    logmsg(5, "gatecore-daemon %s: loading %s", GATECORE_VERSION, model.c_str());
    Engine eng(model, nms);
    eng.invalidate_outputs = out_invalidate;
    eng.fence = fence;
    static std::mutex work_mu;                             // --serialize: held by the worker while it infers
    if (serialize) set_gate(&work_mu);
    g_raw_len = 20 + eng.frame_bytes();
    eng.warmup(3);
    eng.on_stage = set_stage;
    fprintf(stderr, "gatecore-daemon: model ready, input %dx%d, raw DETECT payload %zu B\n", eng.width(), eng.height(), g_raw_len);

    int fd = -1;
    while (fd < 0) {
        fd = open_port(dev.c_str());
        if (fd < 0) { perror(dev.c_str()); sleep(1); }
    }
    g_fd = fd;
    if (use_led) g_led = open("/dev/gc-led", O_WRONLY | O_CLOEXEC);   // no module: LED left alone, not an error
    std::string hw = hardware_version();
    logmsg(5, "serving GC01 v0.3 on %s, max_inflight %d, hw %s, %s %s%s%s%s%s", dev.c_str(), inflight, hw.c_str(),
           GATECORE_VERSION, out_invalidate ? "out-invalidate" : "no-out-invalidate", g_verify ? " verify" : "",
           fence ? " fence" : "", serialize ? " serialize" : "", g_led >= 0 ? " led" : " no-led");

    JobQueue q((size_t)inflight);
    std::thread(rx_loop, dev, &q).detach();
    std::thread(watchdog_loop, heartbeat_s, stall_ms, &q, t_start).detach();

    // ---- gc-worker (main thread) -------------------------------------------------------------------------------
    pthread_setname_np(pthread_self(), "gc-worker");
    double acc_wait = 0, acc_copy = 0, acc_ai2d = 0, acc_kpu = 0, acc_post = 0;
    struct VRef { VerifyInfo first; uint64_t seen = 0; };
    std::unordered_map<uint32_t, VRef> vrefs;              // --verify: frame CRC -> CRCs of its first run
    uint64_t v_logged = 0;
    Job j;
    while (!g_stop) {
        q.pop(j);
        const Header &h = j.h;
        g_stage_seq = h.seq;
        if (j.kind == Event::PROTOCOL_ERROR) {
            if (verbose) fprintf(stderr, "seq %u: %s\n", h.seq, j.error.c_str());
            set_stage(ST_REPLY);
            error_reply(h, j.error.c_str(), "seq " + std::to_string(h.seq));
            set_stage(ST_IDLE);
            continue;
        }
        switch (h.cmd) {
        case PING:
            set_stage(ST_REPLY);
            reply(h, PING, 0, NONE, nullptr, 0);
            break;
        case DEVICE_INFO: {
            set_stage(ST_INFO);
            double up = (now_ms() - t_start) / 1000.0;
            const LinkCounters &c = j.link;
            char js[1100];
            int n = snprintf(js, sizeof js,
                "{\"firmware_version\":\"%s\",\"hardware_version\":\"%s\",\"protocol\":\"GC01 v0.3\",\"soc\":\"K230D\","
                "\"memory_mb\":128,\"active_model\":\"%s\",\"input_shape\":[1,%d,%d,3],\"payload_types\":[\"RAW_U8_NHWC\"],"
                "\"max_inflight\":%d,\"temperature_c\":%.1f,\"uptime_s\":%.0f,\"total_inferences\":%llu,"
                "\"link\":{\"rx_frames\":%llu,\"tx_frames\":%llu,\"tx_drops\":%llu,\"resync_bytes\":%llu,\"hdr_crc_errors\":%llu,"
                "\"crc_errors\":%llu,\"rx_timeouts\":%llu,\"bad_length\":%llu}}",
                GATECORE_VERSION, hw.c_str(), eng.model_name.c_str(), eng.height(), eng.width(), inflight, temperature_c(), up,
                (unsigned long long)g_inferences.load(), (unsigned long long)c.rx_frames,
                (unsigned long long)g_tx_frames.load(), (unsigned long long)g_tx_drops.load(),
                (unsigned long long)c.resync_bytes, (unsigned long long)c.hdr_crc_errors, (unsigned long long)c.crc_errors,
                (unsigned long long)c.rx_timeouts, (unsigned long long)c.bad_length);
            set_stage(ST_REPLY);
            reply(h, DEVICE_INFO, 0, JSON, js, (size_t)n);
            break;
        }
        case DETECT: {
            if (h.ptype != RAW_U8_NHWC) {
                set_stage(ST_REPLY);
                error_reply(h, "BAD_PAYLOAD", h.ptype == JPEG ? "JPEG not supported by daemon v1" : "bad payload type");
                break;
            }
            const uint8_t *pl = j.payload.data();
            char mid[17] = {0};
            memcpy(mid, pl, 16);
            if (mid[0] && eng.model_name.find(mid) == std::string::npos) {
                set_stage(ST_REPLY);
                error_reply(h, "MODEL_NOT_FOUND", mid);
                break;
            }
            float thr;
            memcpy(&thr, pl + 16, 4);
            if (!(thr > 0.f && thr < 1.f)) thr = 0.25f;
            InferTiming tm;
            VerifyInfo vi;
            std::vector<Det> dets;
            acc_wait += (double)(now_ms() - j.t_rx);
            int64_t rx_age = now_ms() - last_rx_ms();          // ms since the receiver last read; small = overlap
            try {
                std::unique_lock<std::mutex> gate(work_mu, std::defer_lock);
                if (serialize) gate.lock();
                dets = eng.detect(pl + 20, thr, &tm, g_verify ? &vi : nullptr);
            } catch (const std::exception &e) {
                g_err_ms = now_ms();
                logmsg(3, "inference failed (seq %u): %s", h.seq, e.what());
                set_stage(ST_REPLY);
                error_reply(h, "INFERENCE_FAILED", e.what());
                break;
            }
            uint64_t inferences = ++g_inferences;
            if (g_verify) {
                g_v_frames++;
                const char *what = nullptr;
                VRef &r = vrefs[vi.src];
                if (vi.nhwc != vi.src) { g_v_nhwc_bad++; what = "AI2D input in DRAM != received frame"; }
                if (r.seen) {
                    if (vi.ai2d != r.first.ai2d) { g_v_ai2d_diff++; what = what ? what : "AI2D output differs"; }
                    else if (vi.out != r.first.out) { g_v_out_diff++; what = what ? what : "KPU output differs"; }
                } else {
                    r.first = vi;
                }
                r.seen++;
                if (what && v_logged++ < 200)
                    logmsg(5, "VERIFY seq %u frame %08x run %llu: %s (ai2d %08x/%08x out %08x/%08x nhwc %08x) rx %lld ms ago",
                           h.seq, vi.src, (unsigned long long)r.seen, what, vi.ai2d, r.first.ai2d, vi.out, r.first.out,
                           vi.nhwc, (long long)rx_age);
                if (vrefs.size() > 4096) vrefs.clear();       // bound memory if the host never repeats frames
            }
            acc_copy += tm.copy_ms; acc_ai2d += tm.ai2d_ms; acc_kpu += tm.kpu_ms; acc_post += tm.post_ms;
            set_stage(ST_REPLY);
            if (h.flags & BINARY_RESULT) {
                float out[20][6] = {};
                for (size_t i = 0; i < dets.size(); i++) {
                    const Det &d = dets[i];
                    out[i][0] = d.cls; out[i][1] = d.score; out[i][2] = d.ymin; out[i][3] = d.xmin;
                    out[i][4] = d.ymax; out[i][5] = d.xmax;
                }
                reply(h, DETECT, BINARY_RESULT, DET_F32_20x6, out, sizeof out);
            } else {
                std::string js = "{\"model\":\"" + eng.model_name + "\",\"inference_ms\":" + std::to_string(tm.kpu_ms) +
                                 ",\"preprocess_ms\":" + std::to_string(tm.copy_ms + tm.ai2d_ms) +
                                 ",\"postprocess_ms\":" + std::to_string(tm.post_ms) + ",\"input_shape\":[" +
                                 std::to_string(eng.height()) + "," + std::to_string(eng.width()) + "],\"detections\":[";
                for (size_t i = 0; i < dets.size(); i++) {
                    const Det &d = dets[i];
                    char b[160];
                    snprintf(b, sizeof b, "%s{\"label_id\":%d,\"confidence\":%.4f,\"bbox\":[%.1f,%.1f,%.1f,%.1f]}",
                             i ? "," : "", (int)d.cls, d.score, d.xmin * eng.width(), d.ymin * eng.height(),
                             d.xmax * eng.width(), d.ymax * eng.height());
                    js += b;
                }
                js += "]}";
                reply(h, DETECT, 0, JSON, js.data(), js.size());
            }
            if (stats_every > 0 && inferences % stats_every == 0) {
                double n = (double)stats_every;
                LinkCounters c = j.link;
                fprintf(stderr, "stats: %llu inferences; mean queue %.2f copy %.2f ai2d %.2f kpu %.2f post %.2f ms; link rx %llu "
                        "crc %llu timeouts %llu resync %llu tx-drops %llu\n", (unsigned long long)inferences, acc_wait / n,
                        acc_copy / n, acc_ai2d / n, acc_kpu / n, acc_post / n, (unsigned long long)c.rx_frames,
                        (unsigned long long)c.crc_errors, (unsigned long long)c.rx_timeouts,
                        (unsigned long long)c.resync_bytes, (unsigned long long)g_tx_drops.load());
                acc_wait = acc_copy = acc_ai2d = acc_kpu = acc_post = 0;
            }
            break;
        }
        default:
            set_stage(ST_REPLY);
            error_reply(h, "BAD_COMMAND", "command not supported by daemon v1");
        }
        set_stage(ST_IDLE);
        q.give_back(std::move(j.payload));
        j.payload = {};
    }
    return 0;
}
