#include "infer.hpp"

#include <nncase/functional/ai2d/ai2d_builder.h>
#include <nncase/runtime/interpreter.h>
#include <nncase/runtime/runtime_op_utility.h>
#include <nncase/runtime/util.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <fstream>
#include <stdexcept>

#include <zlib.h>

#include "mmz.h"

using namespace nncase;
using namespace nncase::runtime;
using namespace nncase::runtime::k230;
using namespace nncase::F::k230;
using clk = std::chrono::steady_clock;

static double ms(clk::time_point a, clk::time_point b) { return std::chrono::duration<double, std::milli>(b - a).count(); }

static uint32_t crc(const void *p, size_t n, uint32_t prev = 0) { return (uint32_t)::crc32(prev, (const Bytef *)p, (uInt)n); }

static inline void io_fence() {
#if defined(__riscv)
    asm volatile("fence iorw, iorw" ::: "memory");
#else
    __sync_synchronize();
#endif
}

// CRC of a tensor's bytes as they are in DRAM: drop the CPU's cached copy first (the buffer is clean here, so
// nothing is lost), then read.
static uint32_t dram_crc(runtime_tensor &t) {
    hrt::sync(t, sync_op_t::sync_invalidate, true).expect("verify invalidate");
    auto hb = t.impl()->to_host().expect("to_host")->buffer().as_host().expect("as_host");
    auto m = hb.map(map_access_t::map_read).expect("verify map_read");
    return crc(m.buffer().data(), m.buffer().size());
}

struct Engine::Impl {
    interpreter interp;
    runtime_tensor nhwc, model_in;
    std::unique_ptr<ai2d_builder> ai2d;
    runtime_function *fn = nullptr;
};

Engine::Engine(const std::string &path, float nms_iou) : p_(new Impl), nms_iou_(nms_iou) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) throw std::runtime_error("cannot open model " + path);
    p_->interp.load_model(ifs).expect("invalid kmodel");
    model_name = path.substr(path.find_last_of('/') + 1);
    auto in_shape = p_->interp.input_shape(0);           // 1,3,H,W
    if (in_shape.size() != 4 || in_shape[1] != 3) throw std::runtime_error("unexpected model input shape");
    h_ = (int)in_shape[2];
    w_ = (int)in_shape[3];
    if (p_->interp.outputs_size() < 3) throw std::runtime_error("expected 3 YOLOv8 heads");
    auto dt = p_->interp.input_desc(0).datatype;
    if (dt != typecode_t::dt_uint8) throw std::runtime_error("model input must be uint8");
    p_->model_in = host_runtime_tensor::create(dt, in_shape, hrt::pool_shared).expect("create model input");
    p_->nhwc = host_runtime_tensor::create(typecode_t::dt_uint8, dims_t{1, (size_t)h_, (size_t)w_, 3}, hrt::pool_shared)
                   .expect("create nhwc");
    ai2d_datatype_t adt{ai2d_format::RGB_packed, ai2d_format::NCHW_FMT, typecode_t::dt_uint8, dt};
    ai2d_crop_param_t crop{false, 0, 0, 0, 0};
    ai2d_shift_param_t shift{false, 0};
    ai2d_pad_param_t pad{false, {{0, 0}, {0, 0}, {0, 0}, {0, 0}}, ai2d_pad_mode::constant, {0, 0, 0}};
    ai2d_resize_param_t resize{true, ai2d_interp_method::tf_bilinear, ai2d_interp_mode::half_pixel};
    ai2d_affine_param_t affine{false, ai2d_interp_method::cv2_bilinear, 0, 0, 127, 1, {0.5, 0.1, 0.0, 0.1, 0.5, 0.0}};
    dims_t ai_in = p_->nhwc.shape(), ai_out = p_->model_in.shape();
    p_->ai2d.reset(new ai2d_builder(ai_in, ai_out, adt, crop, shift, pad, resize, affine));
    p_->ai2d->build_schedule().expect("ai2d schedule");
    p_->fn = p_->interp.entry_function().expect("no entry_function");
}

Engine::~Engine() = default;

void Engine::warmup(int n) {
    std::vector<uint8_t> z(frame_bytes(), 114);
    for (int i = 0; i < n; i++) detect(z.data(), 0.99f);
}

static inline float sigmoid(float x) { return 1.f / (1.f + std::exp(-x)); }

static float iou(const Det &a, const Det &b) {
    float y1 = std::max(a.ymin, b.ymin), x1 = std::max(a.xmin, b.xmin);
    float y2 = std::min(a.ymax, b.ymax), x2 = std::min(a.xmax, b.xmax);
    float inter = std::max(0.f, y2 - y1) * std::max(0.f, x2 - x1);
    float aa = (a.ymax - a.ymin) * (a.xmax - a.xmin), bb = (b.ymax - b.ymin) * (b.xmax - b.xmin);
    return inter / (aa + bb - inter + 1e-9f);
}

std::vector<Det> Engine::detect(const uint8_t *nhwc, float threshold, InferTiming *t, VerifyInfo *v) {
    auto stage = [this](int s) { if (on_stage) on_stage(s); };
    stage(ST_COPY);
    auto t0 = clk::now();
    {
        auto hb = p_->nhwc.impl()->to_host().expect("to_host")->buffer().as_host().expect("as_host");
        auto m = hb.map(map_access_t::map_write).expect("map_write");
        memcpy(m.buffer().data(), nhwc, frame_bytes());
    }
    if (fence) io_fence();
    hrt::sync(p_->nhwc, sync_op_t::sync_write_back, true).expect("sync");
    if (fence) io_fence();
    if (v) {
        v->src = crc(nhwc, frame_bytes());
        v->nhwc = dram_crc(p_->nhwc);
    }
    auto t1 = clk::now();
    stage(ST_AI2D);
    p_->ai2d->invoke(p_->nhwc, p_->model_in).expect("ai2d");
    if (v) v->ai2d = dram_crc(p_->model_in);
    auto t2 = clk::now();
    stage(ST_KPU);
    std::vector<value_t> inputs{p_->model_in.impl()};
    auto ret = p_->fn->invoke(inputs).expect("kpu invoke");
    auto t3 = clk::now();
    stage(ST_POST);

    // Outputs: three (1,144,H,W) float32 heads; 144 = 64 DFL bins (4 sides × 16) + 80 class logits.
    std::vector<value_t> outs;
    if (ret.is_a<tensor>()) outs.push_back(ret);
    else for (auto &f : ret.as<tuple>().expect("tuple")->fields()) outs.push_back(f);

    const float thr = std::max(threshold, 1e-4f);
    const float logit_thr = std::log(thr / (1.f - thr));
    std::vector<Det> cand;
    for (auto &o : outs) {
        auto tn = o.as<tensor>().expect("tensor");
        auto shape = tn->shape();
        if (shape.size() != 4 || shape[1] != 144) continue;
        const int H = (int)shape[2], W = (int)shape[3], HW = H * W;
        const float stride = (float)h_ / H;
        auto hb = tn->to_host().expect("to_host")->buffer().as_host().expect("as_host");
        if (invalidate_outputs) hb.sync(sync_op_t::sync_invalidate, true).expect("sync_invalidate");
        auto m = hb.map(map_access_t::map_read).expect("map_read");
        const float *d = reinterpret_cast<const float *>(m.buffer().data());
        if (v) v->out = crc(m.buffer().data(), m.buffer().size(), v->out);
        for (int y = 0; y < H; y++)
            for (int x = 0; x < W; x++) {
                const int cell = y * W + x;
                int best = 0;
                float bl = d[64 * HW + cell];
                for (int c = 1; c < 80; c++) {
                    float v = d[(64 + c) * HW + cell];
                    if (v > bl) { bl = v; best = c; }
                }
                if (bl < logit_thr) continue;
                float side[4];
                for (int s = 0; s < 4; s++) {                 // softmax expectation over 16 bins
                    float mx = -1e30f;
                    for (int k = 0; k < 16; k++) mx = std::max(mx, d[(s * 16 + k) * HW + cell]);
                    float sum = 0, acc = 0;
                    for (int k = 0; k < 16; k++) {
                        float e = std::exp(d[(s * 16 + k) * HW + cell] - mx);
                        sum += e;
                        acc += e * k;
                    }
                    side[s] = acc / sum;
                }
                const float cx = x + 0.5f, cy = y + 0.5f;
                Det dt;
                dt.cls = (float)best;
                dt.score = sigmoid(bl);
                dt.xmin = std::clamp((cx - side[0]) * stride / w_, 0.f, 1.f);
                dt.ymin = std::clamp((cy - side[1]) * stride / h_, 0.f, 1.f);
                dt.xmax = std::clamp((cx + side[2]) * stride / w_, 0.f, 1.f);
                dt.ymax = std::clamp((cy + side[3]) * stride / h_, 0.f, 1.f);
                cand.push_back(dt);
            }
    }
    std::sort(cand.begin(), cand.end(), [](const Det &a, const Det &b) { return a.score > b.score; });
    if (cand.size() > 300) cand.resize(300);     // bound NMS cost at very low thresholds (as ultralytics max_nms)
    std::vector<Det> keep;
    for (const Det &c : cand) {
        bool ok = true;
        for (const Det &k : keep)
            if (k.cls == c.cls && iou(k, c) > nms_iou_) { ok = false; break; }
        if (ok) {
            keep.push_back(c);
            if (keep.size() == 20) break;
        }
    }
    auto t4 = clk::now();
    stage(ST_IDLE);
    if (t) { t->copy_ms = ms(t0, t1); t->ai2d_ms = ms(t1, t2); t->kpu_ms = ms(t2, t3); t->post_ms = ms(t3, t4); }
    return keep;
}

// Release the nncase/mmz pool on any exit (T4: leaking it exhausted the pool until reboot).
void __attribute__((destructor)) gatecore_mmz_cleanup() {
    shrink_memory_pool();
    kd_mpi_mmz_deinit();
}
