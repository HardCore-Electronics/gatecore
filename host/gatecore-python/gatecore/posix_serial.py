"""Minimal pyserial stand-in for Linux (termios + select), for hosts without pyserial (e.g. Frigate's container).

Implements only what the SDK uses: write, flush, read(n) honouring .timeout, in_waiting, reset_input_buffer, close.
"""
import fcntl
import os
import select
import termios
import time

FIONREAD = getattr(termios, "FIONREAD", 0x541B)


class PosixSerial:
    def __init__(self, path, baudrate=115200, timeout=0.05, write_timeout=2):
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = 0                                                    # iflag: raw
        attrs[1] = 0                                                    # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL        # cflag
        attrs[3] = 0                                                    # lflag: no echo, non-canonical
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.port = path

    @property
    def in_waiting(self):
        import array
        buf = array.array("i", [0])
        fcntl.ioctl(self.fd, FIONREAD, buf, True)
        return buf[0]

    def read(self, n=1):
        out = bytearray()
        deadline = time.monotonic() + (self.timeout or 0)
        while len(out) < n:
            left = deadline - time.monotonic()
            r, _, _ = select.select([self.fd], [], [], max(0.0, left))
            if not r:
                break
            chunk = os.read(self.fd, n - len(out))
            if not chunk:
                break
            out += chunk
            if self.in_waiting == 0 and len(out) >= 1 and left <= 0:
                break
        return bytes(out)

    def write(self, data):
        view = memoryview(data)
        deadline = time.monotonic() + self.write_timeout
        while view:
            _, w, _ = select.select([], [self.fd], [], max(0.0, deadline - time.monotonic()))
            if not w:
                raise TimeoutError("write timeout")
            n = os.write(self.fd, view)
            view = view[n:]
        return len(data)

    def flush(self):
        termios.tcdrain(self.fd)

    def reset_input_buffer(self):
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
