// KPU inference for gatecore-daemon: model loaded once, buffers allocated once (T4), AI2D NHWC -> model layout,
// YOLOv8 multi-scale-head decode + class-aware NMS -> Frigate's (20, 6) array.
#pragma once
#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

struct Det {
    float cls, score, ymin, xmin, ymax, xmax;     // Frigate order; coords normalised 0..1
};

// Pipeline stage, reported through Engine::on_stage for the daemon's stall watchdog (R-HANG aid).
enum InferStage { ST_IDLE = 0, ST_COPY, ST_AI2D, ST_KPU, ST_POST };

struct InferTiming {
    double copy_ms = 0, ai2d_ms = 0, kpu_ms = 0, post_ms = 0;
};

// --verify (0.2.2, diagnostic): CRC32 of what each stage really saw. The same frame must always give the same four.
//   src  = the frame as received;  nhwc = the AI2D input buffer as it is in DRAM (cache invalidated, then read);
//   ai2d = AI2D's output (the KPU input), from DRAM;  out = the KPU outputs as decoded (all heads).
struct VerifyInfo {
    uint32_t src = 0, nhwc = 0, ai2d = 0, out = 0;
};

class Engine {
public:
    explicit Engine(const std::string &kmodel_path, float nms_iou = 0.45f);
    ~Engine();
    int width() const { return w_; }
    int height() const { return h_; }
    size_t frame_bytes() const { return (size_t)w_ * h_ * 3; }
    // nhwc: uint8 RGB, height × width × 3 (exactly frame_bytes()). Returns at most 20 detections, score-sorted.
    // v != nullptr: also fill the --verify CRCs (costs a few ms per frame).
    std::vector<Det> detect(const uint8_t *nhwc, float threshold, InferTiming *t = nullptr, VerifyInfo *v = nullptr);
    void warmup(int n);
    std::string model_name;
    void (*on_stage)(int stage) = nullptr;     // called at each stage change; must be cheap and thread-safe
    // Invalidate the CPU cache over each KPU output before reading it (0.2.1). The KPU writes its outputs by DMA; a
    // buffer reused from the previous inference can still have that frame's lines in the D-cache. Suspect for the
    // rare near-miss/empty results seen early after boot (laptop rounds 2-3, 2026-10-07). --no-out-invalidate = 0.2.0.
    bool invalidate_outputs = true;
    // --fence (0.2.2, diagnostic): full memory + I/O fence after the input copy and its cache write-back, before
    // AI2D reads the buffer by DMA. Tests whether the end of the copy can still be on its way when AI2D starts.
    bool fence = false;

private:
    struct Impl;
    std::unique_ptr<Impl> p_;
    int w_ = 0, h_ = 0;
    float nms_iou_;
};
