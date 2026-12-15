#!/usr/bin/env python3
"""Disassemble Thumb-2 code from a firmware file, with literal-pool values shown.

    python3 tools/disasm.py BLUEBOX.BIN 0x08065ce0 0x40      # address, length in bytes
    python3 tools/disasm.py BLUEBOX.BIN 0x08040000 0xa0000 > m7.txt

Needs capstone (pip install capstone). Data inside code shows as .byte lines.
"""
import struct
import sys

import capstone

from fw import Firmware, num


def disasm(fw, start, length):
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    md.skipdata = True
    o = fw.off(start)
    for ins in md.disasm(fw.data[o:o + length], start):
        line = "%x: %-8s %s" % (ins.address, ins.mnemonic, ins.op_str)
        if ins.mnemonic.startswith("ldr") and "[pc" in ins.op_str:
            imm = ins.op_str.split("#")[-1].rstrip("]") if "#" in ins.op_str else "0"
            lit = ((ins.address + 4) & ~3) + int(imm, 16)
            if 0 <= fw.off(lit) <= len(fw.data) - 4:
                line += "   ; =%#x" % struct.unpack_from("<I", fw.data, fw.off(lit))[0]
        yield line


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    fw = Firmware(sys.argv[1])
    for line in disasm(fw, num(sys.argv[2]), num(sys.argv[3])):
        print(line)


if __name__ == "__main__":
    main()
