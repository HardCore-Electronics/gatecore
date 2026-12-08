"""Simulated GateCore for host tests without hardware: a pyserial-like port whose other end answers GC01 v0.3 like
daemon v1 (PING, DEVICE_INFO, DETECT; requests served in arrival order, one at a time on the "KPU").

    link = FakeLink(infer_ms=26, mbps=9, drop={5: 1}, corrupt={9: 1}, error={13: 1})
    gc = GateCore(link)                         # GateCore accepts an open port object

Writes block for len / link speed, like the real USB link. Faults are keyed by the frame marker (mark()) and say
how many requests carrying it are hit, retries included: `drop={5: 1}` loses frame 5's first request (no response),
`corrupt` sends a response with a bad payload CRC, `error` answers CRC_ERROR. The fake result row 0 carries the
marker in the class field, so tests can check that every result belongs to its frame.
"""
import json
import queue
import struct
import sys
import os
import threading
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gatecore-python"))
from gatecore import protocol as P  # noqa: E402


def mark(tensor, n):
    """Stamp frame number n into the first 4 bytes of a uint8 tensor (read back by marker())."""
    flat = tensor.reshape(-1)
    flat[:4] = np.frombuffer(struct.pack("<I", n), np.uint8)
    return tensor


def marker(dets):
    return int(dets[0, 0])


class FakeLink:
    def __init__(self, infer_ms=26.0, mbps=9.0, max_inflight=2, drop=None, corrupt=None, error=None):
        self.infer_s = infer_ms / 1000
        self.byte_s = 1 / (mbps * 1e6)
        self.max_inflight = max_inflight
        self.drop, self.corrupt, self.error = dict(drop or {}), dict(corrupt or {}), dict(error or {})
        self.timeout = 0.05
        self.closed = False
        self.n_detect = 0
        self._dev_in = bytearray()
        self._host_in = bytearray()
        self._cv = threading.Condition()
        self._work = queue.Queue()
        threading.Thread(target=self._receiver, daemon=True).start()
        threading.Thread(target=self._worker, daemon=True).start()

    # -- host side (pyserial subset) ------------------------------------------------------------------------------
    def write(self, data):
        if self.closed:
            raise OSError("port closed")
        time.sleep(len(data) * self.byte_s)
        with self._cv:
            self._dev_in += data
            self._cv.notify_all()
        return len(data)

    def flush(self):
        if self.closed:
            raise OSError("port closed")

    @property
    def in_waiting(self):
        if self.closed:
            raise OSError("port closed")
        return len(self._host_in)

    def read(self, n=1):
        deadline = time.monotonic() + (self.timeout or 0)
        with self._cv:
            while not self._host_in:
                if self.closed:
                    raise OSError("port closed")
                left = deadline - time.monotonic()
                if left <= 0:
                    return b""
                self._cv.wait(left)
            if self.closed:
                raise OSError("port closed")
            out = bytes(self._host_in[:n])
            del self._host_in[:n]
            return out

    def reset_input_buffer(self):
        with self._cv:
            self._host_in.clear()

    def close(self):
        with self._cv:
            self.closed = True
            self._cv.notify_all()

    # -- device side ----------------------------------------------------------------------------------------------
    def _reply(self, data):
        with self._cv:
            if not self.closed:
                self._host_in += data
                self._cv.notify_all()

    def _receiver(self):
        while True:
            with self._cv:
                while not self.closed and len(self._dev_in) < P.HEADER:
                    self._cv.wait(0.1)
                if self.closed:
                    return
                h = bytes(self._dev_in[:P.HEADER])
                cmd, flags, seq, length = h[5], h[6], *struct.unpack_from("<II", h, 8)
                while not self.closed and len(self._dev_in) < P.HEADER + length:
                    self._cv.wait(0.1)
                if self.closed:
                    return
                payload = bytes(self._dev_in[P.HEADER: P.HEADER + length])
                del self._dev_in[: P.HEADER + length]
            if cmd == P.DETECT:
                self.n_detect += 1
                self._work.put((self.n_detect, seq, payload))
            elif cmd == P.PING:
                self._reply(P.encode(P.PING, seq, b"", P.RESPONSE))
            elif cmd == P.DEVICE_INFO:
                info = {"firmware_version": "fake", "active_model": "fake.kmodel", "protocol": "GC01 v0.3",
                        "input_shape": [1, 320, 320, 3], "max_inflight": self.max_inflight, "temperature_c": 40.0}
                self._reply(P.encode(P.DEVICE_INFO, seq, json.dumps(info).encode(), P.RESPONSE, P.JSON))

    def _worker(self):
        while not self.closed:
            try:
                n, seq, payload = self._work.get(timeout=0.1)
            except queue.Empty:
                continue
            m = struct.unpack_from("<I", payload, 20)[0]
            if self._hit(self.drop, m):
                continue
            if self._hit(self.error, m):
                self._reply(P.encode(P.DETECT, seq, json.dumps({"error": "CRC_ERROR"}).encode(),
                                     P.RESPONSE | P.ERR, P.JSON))
                continue
            time.sleep(self.infer_s)
            dets = np.zeros((20, 6), np.float32)
            dets[0] = [m, 0.9, 0.1, 0.2, 0.3, 0.4]
            frame = bytearray(P.encode(P.DETECT, seq, dets.astype("<f4").tobytes(), P.RESPONSE | P.BINARY_RESULT,
                                       P.DET_F32_20x6))
            if self._hit(self.corrupt, m):
                frame[-1] ^= 0xFF                      # payload CRC no longer matches: the host drops the frame
            self._reply(bytes(frame))

    @staticmethod
    def _hit(faults, m):
        if faults.get(m, 0) > 0:
            faults[m] -= 1
            return True
        return False
