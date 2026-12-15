#!/usr/bin/env python3
"""List the USB device and configuration descriptors in a firmware file, decoded.

    python3 tools/usb_descriptors.py BLUEBOX.BIN
"""
import struct
import sys

from fw import Firmware

SYNC = {0: "", 1: " async", 2: " adaptive", 3: " sync"}
USAGE = {0: "", 1: " feedback", 2: " implicit-feedback"}


def devices(fw):
    d = fw.data
    for i in range(len(d) - 18):
        if d[i] == 18 and d[i + 1] == 1 and d[i + 2:i + 4] in (b"\x00\x02", b"\x10\x01", b"\x00\x01", b"\x01\x02"):
            bcd, cls, sub, proto, mps, vid, pid = struct.unpack_from("<HBBBBHH", d, i + 2)
            if mps in (8, 16, 32, 64):
                yield fw.addr(i), "DEVICE usb%x class %02x/%02x/%02x ep0 %d vid %04x pid %04x" % (
                    bcd, cls, sub, proto, mps, vid, pid)


def configs(fw):
    d = fw.data
    for i in range(len(d) - 9):
        if d[i] != 9 or d[i + 1] != 2:
            continue
        total, n = struct.unpack_from("<H", d, i + 2)[0], d[i + 4]
        if not (18 < total < 1024 and 1 <= n <= 12 and i + total <= len(d)):
            continue
        parts, j = [], i
        while j < i + total and d[j] >= 2:
            parts.append(d[j:j + d[j]])
            j += d[j]
        if j != i + total:
            continue
        lines = ["CONFIG total %d, %d interfaces, attributes %02x, %d mA" % (total, n, d[i + 7], d[i + 8] * 2)]
        for b in parts[1:]:
            t = b[1]
            if t == 4:
                lines.append("  interface %d alt %d: %d endpoints, class %02x/%02x/%02x" % (b[2], b[3], b[4], b[5], b[6], b[7]))
            elif t == 5:
                mps = struct.unpack_from("<H", b, 4)[0]
                kind = ["control", "iso", "bulk", "interrupt"][b[3] & 3]
                extra = "".join([SYNC[(b[3] >> 2) & 3], USAGE.get((b[3] >> 4) & 3, "")]) if kind == "iso" else ""
                audio = ", bRefresh %d, bSynchAddress %02x" % (b[7], b[8]) if len(b) >= 9 else ""
                lines.append("    endpoint %02x: %s%s, %d bytes, interval %d%s" % (b[2], kind, extra, mps, b[6], audio))
            elif t == 11:
                lines.append("  IAD: interfaces %d-%d, class %02x/%02x" % (b[2], b[2] + b[3] - 1, b[4], b[5]))
            else:
                lines.append("    %s %s" % ({0x24: "class-specific", 0x25: "class-specific ep"}.get(t, "type %02x" % t), b.hex(" ")))
        yield fw.addr(i), "\n".join(lines)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    fw = Firmware(sys.argv[1])
    for a, text in list(devices(fw)) + list(configs(fw)):
        print("%#010x  %s\n" % (a, text))


if __name__ == "__main__":
    main()
