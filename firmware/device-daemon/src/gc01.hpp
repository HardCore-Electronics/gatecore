// GC01 v0.3 framing (architecture/USB_PROTOCOL.md §2): 24-byte header, CRC32 over header and payload,
// receive loop with resync, length bounds and a payload deadline.
#pragma once
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

namespace gc01 {

constexpr uint8_t kVersion = 0x02;
constexpr size_t kHeader = 24;
constexpr size_t kGlobalMax = 2u << 20;

enum Cmd : uint8_t { DETECT = 0x01, CLASSIFY = 0x02, PERCEIVE = 0x03, LIST_MODELS = 0x10, LOAD_MODEL = 0x11,
                     DEVICE_INFO = 0x20, PING = 0x30, ERROR = 0xFF };
enum Flag : uint8_t { RESPONSE = 0x01, ERR = 0x02, BINARY_RESULT = 0x08, RETRY = 0x10 };
enum PType : uint8_t { NONE = 0, RAW_U8_NHWC = 1, JPEG = 2, JSON = 3, DET_F32_20x6 = 4 };

struct Header {
    uint8_t version = kVersion, cmd = 0, flags = 0, ptype = NONE;
    uint32_t seq = 0, length = 0, payload_crc = 0;
};

uint32_t crc32(const uint8_t *p, size_t n, uint32_t prev = 0);
std::vector<uint8_t> encode(const Header &h, const uint8_t *payload, size_t n);   // fills both CRCs

struct LinkCounters {
    uint64_t rx_frames = 0, tx_frames = 0, resync_bytes = 0, hdr_crc_errors = 0, crc_errors = 0,
             rx_timeouts = 0, bad_length = 0;
};

// What the receive loop hands back.
struct Event {
    enum Kind { MESSAGE, PROTOCOL_ERROR } kind;
    Header h;
    const uint8_t *payload = nullptr;   // valid until the next next() or take_payload()
    std::string error;                  // CRC_ERROR / RX_TIMEOUT / BAD_LENGTH / BAD_VERSION (reply with h.seq)
};

class Receiver {
public:
    // max_len(cmd, ptype) -> payload bound for this message (USB_PROTOCOL.md §2.3); 0 = not allowed
    using BoundFn = size_t (*)(uint8_t cmd, uint8_t ptype);
    Receiver(int fd, BoundFn bound, int payload_deadline_ms = 250) : fd_(fd), bound_(bound), deadline_ms_(payload_deadline_ms) {}
    // Blocks until a message or a protocol error is ready. Returns false if the fd failed (EOF/EIO).
    bool next(Event &ev);
    // Swap the last MESSAGE payload into `out` (no copy); the receiver keeps out's old buffer for reuse.
    void take_payload(std::vector<uint8_t> &out) { out.swap(payload_); }
    LinkCounters counters;

private:
    bool fill(int timeout_ms);              // read more bytes; false on fd error
    size_t avail() const { return buf_.size() - start_; }
    uint8_t *at(size_t i) { return buf_.data() + start_ + i; }
    void drop(size_t n);
    int fd_;
    BoundFn bound_;
    int deadline_ms_;
    std::vector<uint8_t> buf_;
    size_t start_ = 0;
    std::vector<uint8_t> payload_;
};

// timeout_ms < 0: wait forever (v0). Otherwise give up after timeout_ms without progress (host not reading).
bool write_all(int fd, const uint8_t *p, size_t n, int timeout_ms = -1);
// CLOCK_MONOTONIC ms of the last byte read from the port by any Receiver (0 = none yet); for the watchdog.
int64_t last_rx_ms();
int64_t now_ms();

// --serialize (0.2.2, diagnostic): with a gate set, the receiving thread takes it after each poll() that has data
// and holds it while it reads and frames those bytes; it lets go before the next poll() and when next() returns
// (the caller then calls release_gate()). The inference worker holds the same mutex while it runs a frame, so the
// receiver never processes data while a frame is being inferred. nullptr (default) = no gate.
void set_gate(std::mutex *gate);
void release_gate();

}  // namespace gc01
