"""Shared helpers for the analysis tools: the firmware file and its flash addresses."""
import struct

BASE = 0x08040000  # flash address of BLUEBOX.BIN's first byte (the M7 core's vector table)


class Firmware:
    def __init__(self, path, base=BASE):
        with open(path, "rb") as f:
            self.data = f.read()
        self.base = base

    def off(self, addr):
        return addr - self.base

    def addr(self, off):
        return off + self.base

    def u32(self, addr):
        return struct.unpack_from("<I", self.data, self.off(addr))[0]

    def bytes(self, addr, n):
        o = self.off(addr)
        return self.data[o:o + n]

    def cstr(self, addr):
        o = self.off(addr)
        return self.data[o:self.data.find(b"\0", o)].decode("latin-1")


def num(s):
    return int(s, 0) if not all(c in "0123456789abcdefABCDEF" for c in s) else int(s, 16)
