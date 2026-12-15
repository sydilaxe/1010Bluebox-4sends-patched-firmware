#!/usr/bin/env python3
"""Printable strings in a firmware file with their flash addresses, optionally filtered.

    python3 tools/strings.py BLUEBOX.BIN usb
"""
import re
import sys

from fw import Firmware


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    fw = Firmware(sys.argv[1])
    pat = re.compile(sys.argv[2], re.I) if len(sys.argv) > 2 else None
    for m in re.finditer(rb"[\x20-\x7e]{4,}", fw.data):
        s = m.group().decode()
        if not pat or pat.search(s):
            print("%#010x  %s" % (fw.addr(m.start()), s))


if __name__ == "__main__":
    main()
