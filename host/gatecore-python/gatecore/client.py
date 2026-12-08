"""GateCore host client (SDK alpha core): GC01 v0.3 requests with the §2.5 timeout/retry rules.

    from gatecore import GateCore
    gc = GateCore.open()                    # auto-detect by VID 0x29F1, or GateCore.open("COM17")
    gc.ping(); gc.device_info()
    dets = gc.detect_raw(tensor_u8_hwc)     # (20, 6) float32: [class, score, ymin, xmin, ymax, xmax], normalised
    for dets in gc.detect_stream(frames, inflight=2): ...   # pipelined (daemon v1, max_inflight >= 2)
    results = gc.start_async(inflight=2); gc.submit(t, tag); tag, dets = results.get()   # pipelined, two threads
"""
import collections
import json
import queue
import random
import struct
import threading
import time

import glob
import os

import numpy as np

try:                                   # pyserial where available (Windows, most Linux installs)
    import serial
    from serial.tools import list_ports
except ImportError:                    # e.g. Frigate's container: built-in POSIX fallback
    serial = None
    list_ports = None

from . import protocol as P

VID = 0x29F1
WRITE_CHUNK = 16 * 1024          # V3: 16 KiB writes sustain 9.3 MB/s vs 6.1-6.8 MB/s for larger writes


class GateCoreError(RuntimeError):
    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}")
        self.code = code


class GateCore:
    def __init__(self, port_name):
        if not isinstance(port_name, str):          # an already-open port object (tests: tests/fake_device.py)
            self.port = port_name
        elif serial is not None:
            self.port = serial.Serial(port_name, 115200, timeout=0.05, write_timeout=2)
        else:
            from .posix_serial import PosixSerial
            self.port = PosixSerial(port_name, 115200, timeout=0.05, write_timeout=2)
        self.reader = P.FrameReader(self.port)
        # Random first seq per session: a late response from an earlier session on the same port (host reconnected
        # while the device still answered) can then not match a request of this one (laptop round 2, 2026-10-07).
        self.seq = random.SystemRandom().getrandbits(32)
        # Every write and close() hold this lock, so the port is never closed under a half-written chunk. Reentrant:
        # the async sender holds it across seq assignment + _send().
        self._wlock = threading.RLock()
        self.stats = {"requests": 0, "retries": 0, "timeouts": 0, "crc_errors": 0, "stale_responses": 0, "failed": 0,
                      "lost": 0}
        self.max_inflight = None                          # from DEVICE_INFO, read by detect_stream()
        self.async_error = None                           # set when the start_async() session has stopped
        self._a_thread = None
        self.port.reset_input_buffer()

    @classmethod
    def open(cls, port=None, serial_number=None):
        if port is None:
            port = cls.find(serial_number)
        gc = cls(port)
        gc.ping()
        return gc

    @staticmethod
    def find(serial_number=None):
        """The first GateCore CDC-ACM port, matched by USB VID (and serial number if given)."""
        if list_ports is not None:
            ports = [p.device for p in list_ports.comports()
                     if p.vid == VID and (serial_number is None or p.serial_number == serial_number)]
        else:                                                  # Linux sysfs: /sys/class/tty/ttyACM*/device/../idVendor
            ports = []
            for tty in sorted(glob.glob("/sys/class/tty/ttyACM*")):
                usb = os.path.realpath(os.path.join(tty, "device", ".."))
                try:
                    vid = int(open(os.path.join(usb, "idVendor")).read(), 16)
                    sn = open(os.path.join(usb, "serial")).read().strip() if os.path.exists(os.path.join(usb, "serial")) else None
                except OSError:
                    continue
                if vid == VID and (serial_number is None or sn == serial_number):
                    ports.append("/dev/" + os.path.basename(tty))
        if not ports:
            raise GateCoreError("NOT_FOUND", f"no GateCore (VID 0x{VID:04X}) serial port")
        return ports[0]

    def close(self):
        if self._a_thread is not None:
            self.stop_async()
        with self._wlock:
            self.port.close()

    # -- transport -----------------------------------------------------------------------------------------------
    def _send(self, frame):
        with self._wlock:
            for i in range(0, len(frame), WRITE_CHUNK):
                self.port.write(frame[i: i + WRITE_CHUNK])
            self.port.flush()

    def _request(self, cmd, payload=b"", flags=0, ptype=P.NONE, timeout=0.2, retries=1):
        self.stats["requests"] += 1
        last = None
        for attempt in range(retries + 1):
            self.seq = (self.seq + 1) & 0xFFFFFFFF
            seq = self.seq
            self._send(P.encode(cmd, seq, payload, flags | (P.RETRY if attempt else 0), ptype))
            deadline = time.monotonic() + timeout
            while True:
                f = self.reader.read(deadline)
                if f is None:
                    self.stats["timeouts"] += 1
                    last = GateCoreError("TIMEOUT", f"seq {seq}")
                    break
                if f.seq != seq or not f.flags & P.RESPONSE:
                    self.stats["stale_responses"] += 1
                    continue
                if f.is_error:
                    err = json.loads(f.payload or b"{}")
                    code = err.get("error", "ERROR")
                    if code in P.RETRYABLE:
                        self.stats["crc_errors"] += code == "CRC_ERROR"
                        last = GateCoreError(code, err.get("message", ""))
                        break
                    raise GateCoreError(code, err.get("message", ""))
                return f
            if attempt < retries:
                self.stats["retries"] += 1
        self.stats["failed"] += 1
        raise last

    # -- API -------------------------------------------------------------------------------------------------------
    def ping(self):
        self._request(P.PING)

    def device_info(self):
        info = json.loads(self._request(P.DEVICE_INFO).payload)
        self.max_inflight = int(info.get("max_inflight", 1))
        return info

    def detect_raw(self, tensor, threshold=0.25, model_id=b""):
        """tensor: uint8 RGB (H, W, 3) or (1, H, W, 3) at the model input size -> (20, 6) float32 Frigate array."""
        t = np.ascontiguousarray(tensor, dtype=np.uint8).reshape(-1)
        payload = model_id.ljust(16, b"\0")[:16] + struct.pack("<f", threshold) + t.tobytes()
        f = self._request(P.DETECT, payload, P.BINARY_RESULT, P.RAW_U8_NHWC, timeout=0.4)
        if f.ptype != P.DET_F32_20x6 or len(f.payload) != 480:
            raise GateCoreError("BAD_RESPONSE", f"type {f.ptype} len {len(f.payload)}")
        return np.frombuffer(f.payload, dtype="<f4").reshape(20, 6).copy()

    def detect_stream(self, tensors, threshold=0.25, inflight=2, model_id=b"", timeout=0.4):
        """Pipelined DETECT (USB_PROTOCOL.md §2.5, v0.4 draft). Keeps up to `inflight` requests on the device (capped by
        its max_inflight; daemon v0 reports 1) and yields one (20, 6) float32 array per input tensor, in input order.
        A frame that still fails after its one retry yields None (counted in stats["failed"]). The device answers in
        arrival order, so a response to a later request means the earlier ones were lost on the link: they are retried
        at once (stats["lost"]) instead of waiting for their timeout. Tensors are pulled from the iterable only when a
        slot is free, so a generator can stamp the send time."""
        if self.max_inflight is None:
            self.device_info()
        inflight = max(1, min(inflight, self.max_inflight))
        prefix = model_id.ljust(16, b"\0")[:16] + struct.pack("<f", threshold)
        src = iter(tensors)
        retry = collections.deque()           # (idx, payload, attempt) to resend before new frames
        out = collections.OrderedDict()       # seq -> (idx, payload, attempt, t_sent), in send order
        done = {}
        nxt = n_in = 0
        exhausted = False

        def retry_or_fail(entry):
            idx, payload, attempt = entry[:3]
            if attempt < 1:
                self.stats["retries"] += 1
                retry.append((idx, payload, attempt + 1))
            else:
                self.stats["failed"] += 1
                done[idx] = None

        while True:
            while len(out) < inflight:
                if retry:
                    idx, payload, attempt = retry.popleft()
                elif not exhausted:
                    try:
                        t = next(src)
                    except StopIteration:
                        exhausted = True
                        continue
                    payload = prefix + np.ascontiguousarray(t, dtype=np.uint8).tobytes()
                    idx, attempt = n_in, 0
                    n_in += 1
                    self.stats["requests"] += 1
                else:
                    break
                self.seq = (self.seq + 1) & 0xFFFFFFFF
                self._send(P.encode(P.DETECT, self.seq, payload, P.BINARY_RESULT | (P.RETRY if attempt else 0),
                                    P.RAW_U8_NHWC))
                out[self.seq] = (idx, payload, attempt, time.monotonic())
            while nxt in done:
                yield done.pop(nxt)
                nxt += 1
            if not out:
                if exhausted and not retry:
                    return
                continue
            oldest = next(iter(out))
            f = self.reader.read(out[oldest][3] + timeout)
            if f is None:
                self.stats["timeouts"] += 1
                retry_or_fail(out.pop(oldest))
                continue
            if f.seq not in out or not f.flags & P.RESPONSE:
                self.stats["stale_responses"] += 1
                continue
            while next(iter(out)) != f.seq:   # sent before f's request and never answered: lost on the link
                self.stats["lost"] += 1
                retry_or_fail(out.popitem(last=False)[1])
            entry = out.pop(f.seq)
            if f.is_error:
                err = json.loads(f.payload or b"{}")
                code = err.get("error", "ERROR")
                if code not in P.RETRYABLE:
                    raise GateCoreError(code, err.get("message", ""))
                self.stats["crc_errors"] += code == "CRC_ERROR"
                retry_or_fail(entry)
            elif f.ptype != P.DET_F32_20x6 or len(f.payload) != 480:
                raise GateCoreError("BAD_RESPONSE", f"type {f.ptype} len {len(f.payload)}")
            else:
                done[entry[0]] = np.frombuffer(f.payload, dtype="<f4").reshape(20, 6).copy()

    # -- pipelined, two threads (submit / results) ----------------------------------------------------------------
    def start_async(self, results=None, inflight=2, threshold=0.25, model_id=b"", timeout=0.4):
        """Pipelined DETECT for callers that send frames and take results in different threads (e.g. Frigate's
        AsyncDetectorRunner). A background thread reads the responses. submit() returns once the frame is on the
        link; every frame it accepts produces exactly one (tag, dets) on `results` (a queue.Queue, created if not
        given), in submit order. dets is None if the frame failed after its one retry, or if the session stopped.
        Same retry and lost-request rules as detect_stream(). Up to `inflight` requests are on the device (capped by
        its max_inflight). The synchronous methods must not be used until stop_async()."""
        if self._a_thread is not None:
            raise GateCoreError("ASYNC_RUNNING", "start_async() called twice")
        if self.max_inflight is None:
            self.device_info()
        self.async_inflight = max(1, min(inflight, self.max_inflight))
        self._a_results = results if results is not None else queue.Queue()
        self._a_prefix = model_id.ljust(16, b"\0")[:16] + struct.pack("<f", threshold)
        self._a_timeout = timeout
        self._a_cv = threading.Condition()     # guards the session state below
        self._a_wlock = self._wlock            # seq assignment + write, so seq order == order on the link
        self._a_out = collections.OrderedDict()   # seq -> entry [idx, tag, payload, attempt, t_sent], link order
        self._a_resend = collections.deque()      # entries to send again (retry), drained by the reader thread
        self._a_done = {}                         # idx -> (tag, dets), finished but waiting for an earlier idx
        self._a_busy = 0                          # accepted frames still on the device (incl. retries)
        self._a_next_in = self._a_next_out = 0
        self._a_stop = False
        self.async_error = None
        self._a_thread = threading.Thread(target=self._a_reader, name="gatecore-reader", daemon=True)
        self._a_thread.start()
        return self._a_results

    def submit(self, tensor, tag=None, timeout=None):
        """Queue one frame (uint8 RGB at the model input size). Blocks while `inflight` requests are on the device.
        Raises GateCoreError if the session has stopped (no result follows for this frame then) or, with `timeout`,
        if no slot frees up in time."""
        payload = self._a_prefix + np.ascontiguousarray(tensor, dtype=np.uint8).tobytes()
        with self._a_cv:
            if not self._a_cv.wait_for(lambda: self.async_error is not None or self._a_busy < self.async_inflight,
                                       timeout):
                raise GateCoreError("BUSY", f"no free slot in {timeout} s")
            if self.async_error is not None:
                raise GateCoreError("ASYNC_STOPPED", str(self.async_error))
            entry = [self._a_next_in, tag, payload, 0, 0.0]
            self._a_next_in += 1
            self._a_busy += 1
            self.stats["requests"] += 1
        self._a_send(entry)

    def stop_async(self):
        """Stop the reader thread; frames still on the device produce (tag, None)."""
        if self._a_thread is None:
            return
        self._a_stop = True
        self._a_thread.join(timeout=2)
        self._a_fail(GateCoreError("STOPPED", "stop_async()"))
        self._a_thread = None

    def _a_send(self, entry):
        """Send (or resend) one entry. Lock order: _a_wlock, then _a_cv."""
        try:
            with self._a_wlock:
                with self._a_cv:
                    if self.async_error is not None:
                        self._a_finish(entry, None)
                        return
                    self.seq = (self.seq + 1) & 0xFFFFFFFF
                    seq = self.seq
                    entry[4] = time.monotonic()
                    self._a_out[seq] = entry
                self._send(P.encode(P.DETECT, seq, entry[2], P.BINARY_RESULT | (P.RETRY if entry[3] else 0),
                                    P.RAW_U8_NHWC))
                with self._a_cv:
                    entry[4] = time.monotonic()        # the timeout runs from the end of the write
        except Exception as e:  # noqa: BLE001  (port gone): fails this entry too, it is in _a_out
            self._a_fail(e)

    def _a_finish(self, entry, dets):
        """Under _a_cv: the frame is done; deliver everything that is now in submit order."""
        self._a_busy -= 1
        self._a_done[entry[0]] = (entry[1], dets)
        while self._a_next_out in self._a_done:
            self._a_results.put(self._a_done.pop(self._a_next_out))
            self._a_next_out += 1
        self._a_cv.notify_all()

    def _a_retry_or_fail(self, entry):
        """Under _a_cv, for an entry already removed from _a_out."""
        if entry[3] < 1:
            self.stats["retries"] += 1
            entry[3] += 1
            self._a_resend.append(entry)
        else:
            self.stats["failed"] += 1
            self._a_finish(entry, None)

    def _a_fail(self, exc):
        """The session is over: every frame still outstanding produces (tag, None); submit() raises from now on."""
        with self._a_cv:
            pending = list(self._a_out.values()) + list(self._a_resend)
            self._a_out.clear()
            self._a_resend.clear()
            for entry in sorted(pending, key=lambda e: e[0]):
                self.stats["failed"] += 1
                self._a_finish(entry, None)
            if self.async_error is None:
                self.async_error = exc
            self._a_cv.notify_all()

    def _a_reader(self):
        try:
            while not self._a_stop:
                with self._a_cv:
                    first = next(iter(self._a_out.values()), None)
                    deadline = first[4] + self._a_timeout if first else time.monotonic() + 0.1
                f = self.reader.read(deadline)
                with self._a_cv:
                    if f is None:
                        if self._a_out:
                            seq, entry = next(iter(self._a_out.items()))
                            if time.monotonic() >= entry[4] + self._a_timeout:
                                self.stats["timeouts"] += 1
                                del self._a_out[seq]
                                self._a_retry_or_fail(entry)
                    elif f.seq not in self._a_out or not f.flags & P.RESPONSE:
                        self.stats["stale_responses"] += 1
                    else:
                        while next(iter(self._a_out)) != f.seq:   # sent earlier, never answered: lost on the link
                            self.stats["lost"] += 1
                            self._a_retry_or_fail(self._a_out.popitem(last=False)[1])
                        entry = self._a_out.pop(f.seq)
                        if f.is_error:
                            code = json.loads(f.payload or b"{}").get("error", "ERROR")
                            if code in P.RETRYABLE:
                                self.stats["crc_errors"] += code == "CRC_ERROR"
                                self._a_retry_or_fail(entry)
                            else:                                 # not retryable: this frame fails, the session goes on
                                self.stats["failed"] += 1
                                self._a_finish(entry, None)
                        elif f.ptype != P.DET_F32_20x6 or len(f.payload) != 480:
                            self.stats["failed"] += 1
                            self._a_finish(entry, None)
                        else:
                            self._a_finish(entry, np.frombuffer(f.payload, dtype="<f4").reshape(20, 6).copy())
                    resend = list(self._a_resend)
                    self._a_resend.clear()
                for entry in resend:
                    self._a_send(entry)
        except Exception as e:  # noqa: BLE001  (port closed or unplugged)
            self._a_fail(e)
