#!/usr/bin/env python3
"""Find where a firmware file holds an address: literal pools, pointer tables, descriptors.

    python3 tools/refs.py BLUEBOX.BIN 0x08146bd0              # one address
    python3 tools/refs.py BLUEBOX.BIN 0x080d0000-0x080e0000   # anything pointing into a range

Searched at every 2-byte step, so a hit inside code can be instruction bytes that only look like the
address: check it with disasm.py before trusting it.
"""
import struct
import sys

from fw import Firmware, num


def refs(fw, lo, hi):
    d = fw.data
    for o in range(0, len(d) - 3, 2):
        v = struct.unpack_from("<I", d, o)[0]
        if lo <= v < hi:
            yield fw.addr(o), v


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    fw = Firmware(sys.argv[1])
    for spec in sys.argv[2:]:
        lo, _, hi = spec.partition("-")
        lo = num(lo)
        hi = num(hi) if hi else lo + 1
        hits = list(refs(fw, lo, hi))
        print("%s: %d" % (spec, len(hits)))
        for where, v in hits:
            print("  at %#010x -> %#010x" % (where, v))


if __name__ == "__main__":
    main()
