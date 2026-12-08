"""GC01 v0.3 framing (architecture/USB_PROTOCOL.md §2): 24-byte header, CRC32 over header and payload, resync."""
import struct
import time
import zlib

MAGIC = b"GC01"
VERSION = 0x02
HEADER = 24

# commands
DETECT, CLASSIFY, PERCEIVE, LIST_MODELS, LOAD_MODEL, DEVICE_INFO, PING, ERROR = 0x01, 0x02, 0x03, 0x10, 0x11, 0x20, 0x30, 0xFF
# flags
RESPONSE, ERR, BINARY_RESULT, RETRY = 0x01, 0x02, 0x08, 0x10
# payload types
NONE, RAW_U8_NHWC, JPEG, JSON, DET_F32_20x6 = 0, 1, 2, 3, 4
RETRYABLE = {"CRC_ERROR", "RX_TIMEOUT"}


def crc32(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def encode(cmd, seq, payload=b"", flags=0, ptype=NONE):
    head = MAGIC + bytes([VERSION, cmd, flags, ptype]) + struct.pack("<III", seq, len(payload), crc32(payload) if payload else 0)
    return head + struct.pack("<I", crc32(head)) + payload


class Frame:
    __slots__ = ("cmd", "flags", "ptype", "seq", "payload")

    def __init__(self, cmd, flags, ptype, seq, payload):
        self.cmd, self.flags, self.ptype, self.seq, self.payload = cmd, flags, ptype, seq, payload

    @property
    def is_error(self):
        return bool(self.flags & ERR) or self.cmd == ERROR


class FrameReader:
    """Reads GC01 frames from a pyserial port with the §2.4 rules; corrupt frames are skipped (resync)."""

    def __init__(self, port, payload_deadline=0.25):
        self.port = port
        self.buf = bytearray()
        self.payload_deadline = payload_deadline
        self.stats = {"resync_bytes": 0, "hdr_crc_errors": 0, "crc_errors": 0, "rx_timeouts": 0}

    def _fill(self, deadline):
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        self.port.timeout = min(left, 0.05)
        b = self.port.read(max(1, self.port.in_waiting or 1))
        if b:
            self.buf += b
        return True

    def read(self, deadline):
        """Next valid frame before `deadline` (time.monotonic()), or None on timeout."""
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                keep = min(3, len(self.buf))
                self.stats["resync_bytes"] += len(self.buf) - keep
                del self.buf[: len(self.buf) - keep]
                if not self._fill(deadline):
                    return None
                continue
            if i:
                self.stats["resync_bytes"] += i
                del self.buf[:i]
            if len(self.buf) < HEADER:
                if not self._fill(deadline):
                    return None
                continue
            h = bytes(self.buf[:HEADER])
            if crc32(h[:20]) != struct.unpack_from("<I", h, 20)[0]:
                self.stats["hdr_crc_errors"] += 1
                del self.buf[:1]
                continue
            ver, cmd, flags, ptype = h[4], h[5], h[6], h[7]
            seq, length, pcrc = struct.unpack_from("<III", h, 8)
            if ver != VERSION or length > (64 << 10):        # responses are <= 64 KiB (§2.3)
                del self.buf[:HEADER]
                continue
            pd = min(deadline, time.monotonic() + self.payload_deadline)
            while len(self.buf) < HEADER + length:
                if not self._fill(pd):
                    break
            if len(self.buf) < HEADER + length:
                self.stats["rx_timeouts"] += 1
                del self.buf[:HEADER]
                if time.monotonic() >= deadline:
                    return None
                continue
            payload = bytes(self.buf[HEADER: HEADER + length])
            del self.buf[: HEADER + length]
            if (crc32(payload) if length else 0) != pcrc:
                self.stats["crc_errors"] += 1
                continue
            return Frame(cmd, flags, ptype, seq, payload)
