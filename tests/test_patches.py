"""Tests for the patch table and the command-line patcher.

    python3 -m unittest discover -s tests -v
    BLUEBOX_BIN=/path/to/official/BLUEBOX.BIN python3 -m unittest discover -s tests -v

Without BLUEBOX_BIN the firmware tests are skipped: everything else runs on synthetic data. Capstone
(pip install capstone) checks that every code edit decodes to the instruction patches.json says.
"""
import hashlib
import json
import os
import random
import struct
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import patch_bluebox as pb  # noqa: E402

M = pb.load_manifest()
BASE = int(M["base"], 16)
FIRMWARE = os.environ.get("BLUEBOX_BIN")

try:
    import capstone
except ImportError:  # the decode test says so rather than passing quietly
    capstone = None
try:
    import unicorn
    from unicorn import arm_const as uc_arm
except ImportError:
    unicorn = None


def sites():
    for p in M["patches"]:
        a = int(p["address"], 16)
        yield a, bytes.fromhex(p["old"]), bytes.fromhex(p["new"]), p


class Table(unittest.TestCase):
    def test_each_site_is_well_formed(self):
        for a, old, new, p in sites():
            with self.subTest(p["address"]):
                self.assertEqual(len(old), len(new))
                self.assertNotEqual(old, new)
                self.assertGreaterEqual(a, BASE)
                self.assertLessEqual(a - BASE + len(old), M["size"])
                self.assertTrue(p["what"].strip())
                if "asm_old" in p:
                    self.assertEqual(a % 2, 0, "Thumb code is on 2-byte steps")

    def test_no_two_sites_overlap(self):
        spans = sorted((a, a + len(old)) for a, old, _, _ in sites())
        for (a0, e0), (a1, _) in zip(spans, spans[1:]):
            self.assertLessEqual(e0, a1, "%#x overlaps %#x" % (a0, a1))

    def test_code_edits_decode_as_stated(self):
        if capstone is None:
            self.skipTest("capstone not installed")
        md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
        norm = lambda s: " ".join(s.replace(",", ", ").split())  # noqa: E731
        for a, old, new, p in sites():
            if "asm_old" not in p:
                continue
            for code, want in ((old, p["asm_old"]), (new, p["asm_new"])):
                with self.subTest(p["address"], want=want):
                    ins = list(md.disasm(code, a))
                    self.assertEqual(len(ins), 1)
                    self.assertEqual(sum(i.size for i in ins), len(code))
                    self.assertEqual(norm(ins[0].mnemonic + " " + ins[0].op_str), norm(want))

    def test_new_code_decodes_as_stated(self):
        if capstone is None:
            self.skipTest("capstone not installed")
        md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
        norm = lambda s: " ".join(s.replace(",", ", ").split())  # noqa: E731
        for a, old, new, p in sites():
            if "code" not in p:
                continue
            with self.subTest(p["address"]):
                self.assertEqual(old, b"\0" * len(old), "new code goes only where the file has nothing")
                ins = list(md.disasm(new, a))
                self.assertEqual(sum(i.size for i in ins), len(new), "every byte decodes")
                self.assertEqual([norm(i.mnemonic + " " + i.op_str) for i in ins], [norm(c) for c in p["code"]])

    def test_version_labels_point_at_the_new_text(self):
        text = [p for p in M["patches"] if bytes.fromhex(p["new"]).startswith(M["shows"].encode() + b"\0")]
        self.assertEqual(len(text), 1, "one site writes the shown version, NUL-terminated")
        where = int(text[0]["address"], 16)
        self.assertEqual(bytes.fromhex(text[0]["old"]), b"\0" * len(bytes.fromhex(text[0]["old"])),
                         "the text goes only where the official file has nothing")
        labels = [p for p in M["patches"] if p["group"] == "Version" and p is not text[0]]
        self.assertEqual(len(labels), 3)
        for p in labels:
            self.assertEqual(int.from_bytes(bytes.fromhex(p["new"]), "little"), where)
            self.assertEqual(int.from_bytes(bytes.fromhex(p["old"]), "little"), 0x08146BD0,
                             "each label pointed at the official \"1.5.2\"")

    def test_the_official_version_string_is_left_alone(self):
        # its last byte is also the "2" in option lists and a keypad (linker tail merging)
        for a, old, _, p in sites():
            with self.subTest(p["address"]):
                self.assertFalse(a < 0x08146BD6 and a + len(old) > 0x08146BD0)

    def test_patcher_html_matches_the_table(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build_html.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class CaptureTrim(unittest.TestCase):
    """The capture routine run on an emulated Cortex-M (Thumb), on ring states around its limits."""

    RING, RET, SIZE = 0x24001000, 0x0800_0100, 0x900

    def run_trim(self, write, read):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        p = next(p for p in M["patches"] if "code" in p)
        code_at = int(p["address"], 16)
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB | unicorn.UC_MODE_MCLASS)
        uc.mem_map(0x08000000, 0x200000)
        uc.mem_map(0x24000000, 0x10000)
        uc.mem_write(code_at, bytes.fromhex(p["new"]))
        uc.mem_write(self.RET, b"\x00\xbf")                       # nop: where "bx lr" returns to
        ring = struct.pack("<IIIIII", 0x24002000, self.SIZE, 6, 0, write, read)
        uc.mem_write(self.RING, ring)
        uc.reg_write(uc_arm.UC_ARM_REG_R0, self.RING)
        uc.reg_write(uc_arm.UC_ARM_REG_LR, self.RET | 1)
        uc.reg_write(uc_arm.UC_ARM_REG_SP, 0x24008000)
        uc.emu_start(code_at | 1, self.RET, count=64)
        self.assertEqual(uc.reg_read(uc_arm.UC_ARM_REG_PC), self.RET, "returned")
        r2, r6 = uc.reg_read(uc_arm.UC_ARM_REG_R2), uc.reg_read(uc_arm.UC_ARM_REG_R6)
        stored = struct.unpack("<I", uc.mem_read(self.RING + 0x14, 4))[0]
        self.assertEqual(r2, write, "r2 is the write position, as the instruction it replaces gave")
        self.assertEqual(r6, stored, "r6 is the read position, as stored")
        return stored

    def fill(self, write, read):
        return (write - read) % self.SIZE // 6

    def test_left_alone_up_to_192_frames(self):
        for write, read in ((0, 0), (600, 0), (1152, 0), (0x900 - 6, 0), (300, 0x900 - 852), (96 * 6, 0)):
            if self.fill(write, read) > 192:
                continue
            with self.subTest(write=write, read=read):
                self.assertEqual(self.run_trim(write, read), read)

    def test_trimmed_to_96_above_192(self):
        for write, read in ((1158, 0), (0x900 - 6, 0), (0, 6), (300, 306), (1998, 96)):
            with self.subTest(write=write, read=read):
                self.assertGreater(self.fill(write, read), 192)
                new_read = self.run_trim(write, read)
                self.assertEqual(self.fill(write, new_read), 96)
                self.assertEqual(new_read % 6, 0, "on a frame")
                self.assertLess(new_read, self.SIZE)


INTEG, FB = 0x24009418, 0x2400941C


def emulator(image=None):
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB | unicorn.UC_MODE_MCLASS)
    uc.mem_map(0x08000000, 0x200000)
    uc.mem_map(0x24000000, 0x10000)
    if image is not None:
        uc.mem_write(BASE, image)
    else:
        for p in M["patches"]:
            if "code" in p:
                uc.mem_write(int(p["address"], 16), bytes.fromhex(p["new"]))
    uc.reg_write(uc_arm.UC_ARM_REG_SP, 0x24008000)
    return uc


def run_to(uc, start, stop, count=200):
    """Run from start until pc reaches stop (a code hook: emu_start's until isn't kept on cached blocks)."""
    def hook(u, addr, size, _):
        if addr == stop:
            u.emu_stop()
    h = uc.hook_add(unicorn.UC_HOOK_CODE, hook)
    uc.emu_start(start | 1, 0, count=count)
    uc.hook_del(h)
    assert uc.reg_read(uc_arm.UC_ARM_REG_PC) == stop, hex(uc.reg_read(uc_arm.UC_ARM_REG_PC))


def w32(uc, a, v):
    uc.mem_write(a, struct.pack("<i", v))


def r32(uc, a):
    return struct.unpack("<i", uc.mem_read(a, 4))[0]


class FeedbackRoutines(unittest.TestCase):
    """1.1.2's two routines, alone, as the code that calls them expects them to leave things."""

    RET = 0x0800_0100

    def setUp(self):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        self.at = {p["what"].split(":")[1].split(",")[0].strip(): int(p["address"], 16)
                   for p in M["patches"] if p["group"] == "Feedback" and "code" in p}
        self.start, self.integ = sorted(self.at.values())

    def call(self, uc, at):
        uc.mem_write(self.RET, b"\x00\xbf")
        uc.reg_write(uc_arm.UC_ARM_REG_LR, self.RET | 1)
        run_to(uc, at, self.RET)

    def test_stream_start_clears_the_integrator(self):
        uc = emulator()
        w32(uc, INTEG, 300)
        uc.reg_write(uc_arm.UC_ARM_REG_R2, 1234)
        self.call(uc, self.start)
        self.assertEqual(r32(uc, INTEG), 0)
        self.assertEqual(uc.reg_read(uc_arm.UC_ARM_REG_R2), 0, "r2 = 0, as movs r2, #0 gave")
        self.assertEqual(uc.reg_read(uc_arm.UC_ARM_REG_R0), FB, "r0 = the feedback value's address, as the ldr gave")
        self.assertTrue(uc.reg_read(uc_arm.UC_ARM_REG_CPSR) & (1 << 30), "Z set, as movs r2, #0 left it")

    def test_the_integrator_is_held_while_the_ring_is_nearly_empty(self):
        for free, err, want in ((100, -40, 50 - 5), (288, 0, 50), (352, 64, 50 + 8), (353, 65, 50), (384, 96, 50)):
            with self.subTest(free=free):
                uc = emulator()
                w32(uc, INTEG, 50)
                uc.reg_write(uc_arm.UC_ARM_REG_R1, free)
                uc.reg_write(uc_arm.UC_ARM_REG_R6, err & 0xFFFFFFFF)
                self.call(uc, self.integ)
                self.assertEqual(uc.reg_read(uc_arm.UC_ARM_REG_R4), INTEG)
                r3 = uc.reg_read(uc_arm.UC_ARM_REG_R3)
                after = (r3 + (err >> 3)) & 0xFFFFFFFF        # the add.w the firmware runs next
                self.assertEqual(after - (1 << 32) if after >> 31 else after, want)

def synthetic():
    """A random file with the official bytes at every site, and a manifest naming its hash."""
    rnd = random.Random(1)
    data = bytearray(rnd.getrandbits(8) for _ in range(M["size"]))
    for a, old, _, _ in sites():
        data[a - BASE:a - BASE + len(old)] = old
    m = dict(M, stock_sha256=hashlib.sha256(data).hexdigest())
    return bytes(data), m


class Patcher(unittest.TestCase):
    def test_patch_then_restore_gives_the_original(self):
        data, m = synthetic()
        self.assertEqual(pb.identify(data, m), "stock")
        out = pb.convert(data, m, restore=False)
        self.assertEqual(pb.identify(out, m), "patched")
        self.assertEqual(sum(x != y for x, y in zip(data, out)),
                         sum(sum(o != n for o, n in zip(old, new)) for _, old, new, _ in sites()))
        self.assertEqual(pb.convert(out, m, restore=True), data)

    def test_refuses_what_it_shouldnt_touch(self):
        data, m = synthetic()
        out = pb.convert(data, m, restore=False)
        with self.assertRaises(ValueError):
            pb.convert(data, m, restore=True)        # official: nothing to restore
        with self.assertRaises(ValueError):
            pb.convert(out, m, restore=False)        # already patched
        other = bytearray(data)
        other[12345] ^= 0xFF
        self.assertIsNone(pb.identify(bytes(other), m))
        with self.assertRaises(ValueError):
            pb.convert(bytes(other), m, restore=False)
        self.assertIsNone(pb.identify(data[:-1], m))
        # patched, then changed elsewhere: not this patch's output any more
        changed = bytearray(out)
        changed[54321] ^= 0xFF
        self.assertIsNone(pb.identify(bytes(changed), m))


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.2 BLUEBOX.BIN")
class RealFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIRMWARE, "rb") as f:
            cls.data = f.read()

    def test_it_is_the_official_file(self):
        self.assertEqual(pb.identify(self.data, M), "stock")

    def test_round_trip(self):
        out = pb.convert(self.data, M, restore=False)
        self.assertEqual(pb.identify(out, M), "patched")
        self.assertEqual(pb.convert(out, M, restore=True), self.data)

    def test_screens_read_the_new_version_and_the_lists_keep_their_2(self):
        out = pb.convert(self.data, M, restore=False)

        def u32(a):
            return int.from_bytes(out[a - BASE:a - BASE + 4], "little")

        def cstr(a):
            o = a - BASE
            return out[o:out.index(b"\0", o)].decode()

        for lit in (0x081315A0, 0x0813A1F4, 0x08141AB4):
            self.assertEqual(cstr(u32(lit)), M["shows"])
        self.assertEqual(cstr(0x08146BD0), "1.5.2")
        for table in (0x0814BF54, 0x0814C790):   # option lists / keypad: "1", "2", "3", ...
            self.assertEqual([cstr(u32(table + 4 * k)) for k in (-1, 0, 1)], ["1", "2", "3"])

    def test_the_gap_is_empty_and_nothing_points_into_what_the_patch_adds(self):
        self.assertFalse(any(self.data[0x0808A0D0 - BASE:0x080E0000 - BASE]))
        added = [(a, a + len(old)) for a, old, _, _ in sites() if not any(old)]
        self.assertEqual(len(added), 4, "the version text, the capture routine and the two feedback routines")
        for o in range(0, len(self.data) - 3, 4):   # aligned words: literal pools and tables
            v = int.from_bytes(self.data[o:o + 4], "little")
            for lo, hi in added:
                self.assertFalse(lo <= v < hi, "something at %#x points into %#x" % (o + BASE, lo))

    def window(self, integ, free, rate_sum=0):
        """The patched firmware's feedback window, from its target (free space less 240) to its end, emulated."""
        out = pb.convert(self.data, M, restore=False)
        uc = emulator(out)
        w32(uc, INTEG, integ)
        uc.reg_write(uc_arm.UC_ARM_REG_R1, free)
        uc.reg_write(uc_arm.UC_ARM_REG_R4, 0x24009490)           # the window's counters, as the code before sets
        uc.reg_write(uc_arm.UC_ARM_REG_R6, 0x240094CC)           # loaded just before, at 0x08065cd8
        uc.reg_write(uc_arm.UC_ARM_REG_R5, rate_sum)
        uc.reg_write(uc_arm.UC_ARM_REG_R0, 0x24009500)
        run_to(uc, 0x08065CDE, 0x08065D4A)
        return r32(uc, INTEG), r32(uc, FB)

    @staticmethod
    def err(free):
        return free - 0xF0 if free >= 0xF0 else free - 0xE9       # 1.1.3's target, 144 frames, and its 7-frame step

    def test_the_window_holds_the_integrator_when_the_host_stops_sending(self):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        rate = (0xC0000 >> 3) << 3                               # a window's sum giving 48 kHz
        held, _ = self.window(0, 384, rate)
        self.assertEqual(held, 0, "an empty ring: not wound up")
        moved, _ = self.window(0, 200, rate)
        self.assertEqual(moved, self.err(200) >> 3, "a ring the host keeps fed: integrated as before")
        moved, _ = self.window(-30, 100, rate)
        self.assertEqual(moved, -30 + (self.err(100) >> 3) if -30 + (self.err(100) >> 3) >= -40 else -40)

    def test_the_integrator_is_limited_to_40(self):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        rate = (0xC0000 >> 3) << 3
        for integ, free, want in ((35, 340, 40), (-35, 100, -40), (10, 340, 10 + (self.err(340) >> 3)), (40, 384, 40)):
            with self.subTest(integ=integ, free=free):
                got, fb = self.window(integ, free, rate)
                self.assertEqual(got, want)
                self.assertLessEqual(abs(fb - 0xC0000) * 1000 / 16384, 20 + 240 / 2 * 8 * 1000 / 16384 + 1, "feedback within the limit and the proportional term")

    def test_the_window_holds_the_ring_at_144_frames(self):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        rate = (0xC0000 >> 3) << 3
        for fill, sign in ((144, 0), (96, 1), (200, -1)):
            with self.subTest(fill=fill):
                integ, _ = self.window(0, 384 - fill, rate)
                self.assertEqual((integ > 0) - (integ < 0), sign)

    def test_a_stream_start_clears_the_integrator(self):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        out = pb.convert(self.data, M, restore=False)
        uc = emulator(out)
        w32(uc, INTEG, 300)
        w32(uc, 0x24009484, 0x24009600)                          # the feedback endpoint's buffer
        run_to(uc, 0x08065266, 0x08065292)
        self.assertEqual(r32(uc, INTEG), 0)
        self.assertEqual(r32(uc, FB), 0xC0000, "and the feedback starts at 48 kHz, as before")

    def test_a_stream_start_prefills_the_playback_ring_to_its_target(self):
        if unicorn is None:
            self.skipTest("unicorn not installed")
        out = pb.convert(self.data, M, restore=False)
        uc = emulator(out)
        ring = 0x24009800
        w32(uc, 0x240001D8, ring)
        for off, v in ((0x00, 0x24009A00), (0x04, 0x900), (0x08, 6), (0x10, 0x123), (0x14, 0x456), (0x1C, 1)):
            w32(uc, ring + off, v)
        uc.reg_write(uc_arm.UC_ARM_REG_R1, 1)                    # the new alternate setting
        run_to(uc, 0x080651FA, 0x0806521E)                       # up to the memset of the buffer
        self.assertEqual(r32(uc, ring + 0x14), 0, "read index")
        self.assertEqual(r32(uc, ring + 0x10), 144 * 6, "write index: 144 frames, the loop's target")
        self.assertEqual(r32(uc, ring + 0x18), 1)
        self.assertEqual(r32(uc, ring + 0x1C), 0, "running cleared")
        self.assertEqual(uc.reg_read(uc_arm.UC_ARM_REG_R2), 0x900, "the memset still clears the whole ring")

    def test_descriptors_as_the_host_will_read_them(self):
        out = pb.convert(self.data, M, restore=False)
        dev = out[0x08076230 - BASE:0x08076230 - BASE + 18]
        self.assertEqual(dev[:2], b"\x12\x01")
        self.assertEqual(struct.unpack_from("<H", dev, 12)[0], 0x0162, "bcdDevice 1.62")
        cfg = 0x08089F90 - BASE
        total = struct.unpack_from("<H", out, cfg + 2)[0]
        mps, j = {}, cfg
        while j < cfg + total:
            if out[j + 1] == 5:
                mps[out[j + 2]] = struct.unpack_from("<H", out, j + 4)[0]
            j += out[j]
        self.assertEqual(j, cfg + total, "the configuration still walks to its end")
        self.assertEqual(mps, {0x01: 294, 0x81: 3, 0x82: 294, 0x03: 64, 0x83: 64})


if __name__ == "__main__":
    unittest.main()
