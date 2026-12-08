// Stand-in for infer.cpp (no KPU): lets the daemon's threading, framing and watchdog run natively on x86 (WSL)
// over a pty pair. The "detection" encodes the frame so the test can check ordering: cls = first byte % 80,
// score = 0.9, box from the second byte. GC_STUB_KPU_MS sets the fake KPU time (default 16.4 ms, as V1).
// A frame starting with bytes 0xAB 0xCD "hangs" in the KPU stage for GC_STUB_HANG_MS (default 3000; watchdog test).
// --verify: all CRCs derive from the frame; GC_STUB_GLITCH_EVERY=N corrupts the "AI2D output" CRC of every Nth frame.
#include <unistd.h>
#include <zlib.h>

#include <cstdlib>
#include <stdexcept>

#include "../src/infer.hpp"

struct Engine::Impl {
    long n = 0;
};

static double env(const char *k, double d) {
    const char *v = getenv(k);
    return v ? atof(v) : d;
}

Engine::Engine(const std::string &path, float nms_iou) : p_(new Impl), nms_iou_(nms_iou) {
    model_name = path.substr(path.find_last_of('/') + 1);
    w_ = h_ = 320;
}

Engine::~Engine() = default;

void Engine::warmup(int) {}

std::vector<Det> Engine::detect(const uint8_t *nhwc, float, InferTiming *t, VerifyInfo *v) {
    auto stage = [this](int s) { if (on_stage) on_stage(s); };
    ++p_->n;
    stage(ST_COPY);
    stage(ST_AI2D);
    stage(ST_KPU);
    double kpu = env("GC_STUB_KPU_MS", 16.4);
    if (nhwc[0] == 0xAB && nhwc[1] == 0xCD) kpu = env("GC_STUB_HANG_MS", 3000);
    usleep((useconds_t)(kpu * 1000));
    stage(ST_POST);
    if (v) {
        v->src = v->nhwc = (uint32_t)crc32(0, nhwc, (uInt)frame_bytes());
        v->ai2d = v->src ^ 0x5a5a5a5au;
        v->out = v->src ^ 0xa5a5a5a5u;
        long every = (long)env("GC_STUB_GLITCH_EVERY", 0);
        if (every > 0 && p_->n % every == 0) v->ai2d ^= 1;
    }
    Det d{(float)(nhwc[0] % 80), 0.9f, nhwc[1] / 512.f, 0.1f, 0.5f + nhwc[1] / 512.f, 0.6f};
    stage(ST_IDLE);
    if (t) { t->copy_ms = 0.15; t->ai2d_ms = 0.83; t->kpu_ms = kpu; t->post_ms = 0; }
    return {d};
}
