"""Tests for the routing add-on (addons/routing.json, src/rt_m7.c), run on an emulated Cortex-M7 with
the real firmware around them: the add-on calls the firmware's own send, bus and event routines.

    BLUEBOX_BIN=/path/official/BLUEBOX.BIN python3 -m pytest tests/test_routing.py

Without the official file only the table checks run. unicorn and capstone as in the other tests.
"""
import os
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import patch_bluebox as pb  # noqa: E402

M = pb.load_manifest()
ADDONS = pb.load_addons()
RT = ADDONS["routing"]
BASE = int(M["base"], 16)
FIRMWARE = os.environ.get("BLUEBOX_BIN")

try:
    import capstone
except ImportError:
    capstone = None
try:
    import unicorn
    from unicorn import arm_const as A
except ImportError:
    unicorn = None

SYM = {k: int(v, 16) for k, v in RT["patches"][0]["symbols"].items()}
STATE = 0x2404C400
# struct rt_state (src/rt_m7.c)
S_MAGIC, S_MODE, S_OUT, S_FRESH, S_CUEB = 0x00, 0x04, 0x08, 0x0C, 0x10
S_PRE = 0x28
S_POST = S_PRE + 0x18 * 12
S_BL = S_POST + 0x18 * 12
S_BR = S_BL + 4 * 64
RET = 0x08000100
ID_CUEB, ID_CUE_MODE, T_GLOBAL = 0x2C0, 0x2C1, 0x18
N = 32

# where the test builds the engine's objects
CTX = 0x24010000            # graph context: queues at +4 + node * 0x604, buses at +0x150e4 + port * 20
MIXER = 0x24030000          # mixer node: strips of 0x130 from +0x20, count at +0xe68
OUTNODE = 0x24034000        # output node: Phones Src MAIN flag +0x88, phones level +0x8c
BUF = 0x24038000            # sample buffers
MIX_NODE = 0x0C


def bus_addr(port):
    return CTX + 0x150E4 + port * 20


def queue_addr(node):
    return CTX + 4 + node * 0x604


class Table(unittest.TestCase):
    def test_on_the_latest_patch(self):
        self.assertTrue(pb.addon_compatible(M, RT))

    def test_hooks_decode_as_stated(self):
        if capstone is None:
            self.skipTest("capstone not installed")
        md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
        norm = lambda s: " ".join(s.replace(",", ", ").split())  # noqa: E731
        for p in RT["patches"]:
            if "asm_old" not in p:
                continue
            at = int(p["address"], 16)
            for code, want in ((bytes.fromhex(p["old"]), p["asm_old"]), (bytes.fromhex(p["new"]), p["asm_new"])):
                ins = list(md.disasm(code, at))
                self.assertEqual([norm(i.mnemonic + " " + i.op_str) for i in ins], [norm(w) for w in want.split("; ")])

    def test_code_fits_the_gap_below_the_patch(self):
        code = RT["patches"][0]
        at, size = int(code["address"], 16), len(bytes.fromhex(code["new"]))
        self.assertGreaterEqual(at, 0x0808A0D0)
        self.assertLessEqual(at + size, 0x080D4000)


class Emu:
    def __init__(self, test, image):
        if unicorn is None:
            test.skipTest("unicorn not installed")
        # The firmware's DSP routines use the M7's double-precision FPU, which unicorn's M-profile
        # models don't run. These routines are plain Thumb-2 with no M-profile system instructions,
        # so an A-profile core in Thumb state with its FPU on runs them the same way.
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_MAX)
        uc.reg_write(A.UC_ARM_REG_C1_C0_2, uc.reg_read(A.UC_ARM_REG_C1_C0_2) | (0xF << 20))
        uc.reg_write(A.UC_ARM_REG_FPEXC, 0x40000000)
        uc.mem_map(0x08000000, 0x200000)
        uc.mem_map(0x24000000, 0x80000)
        uc.mem_write(BASE, image)
        uc.mem_write(RET, b"\x70\x47")
        uc.reg_write(A.UC_ARM_REG_SP, 0x24008000)
        self.uc = uc
        self.bufs = BUF

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def r32(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    def wf(self, a, vals):
        self.uc.mem_write(a, struct.pack("<%df" % len(vals), *vals))

    def rf(self, a, n=N):
        return list(struct.unpack("<%df" % n, self.uc.mem_read(a, 4 * n)))

    def reg(self, r, v=None):
        r = getattr(A, "UC_ARM_REG_" + r.upper())
        if v is None:
            return self.uc.reg_read(r)
        self.uc.reg_write(r, v)

    def run(self, at, stop, count=200000):
        h = self.uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, a, s, d: uc.emu_stop(), begin=stop, end=stop)
        self.uc.emu_start(at | 1, 0, count=count)
        self.uc.hook_del(h)
        assert self.reg("pc") == stop, "stopped at %#x, not %#x" % (self.reg("pc"), stop)

    def call(self, fn, *args):
        for r, v in zip(("r0", "r1", "r2", "r3"), args):
            self.reg(r, v)
        self.reg("lr", RET | 1)
        self.run(fn, RET)

    def buffer(self, vals=None):
        a = self.bufs
        self.bufs += 0x100
        self.wf(a, vals if vals is not None else [0.0] * 64)
        return a

    def bus(self, at, left, right, silent=0, stereo=1):
        """A bus as the engine keeps it; one whose +0x11 is 0 is mono (its left channel only)."""
        self.uc.mem_write(at, struct.pack("<IIIIBBH", 64, N, left, right, silent, stereo, 0))

    def event(self, node, target, pid, value):
        q = queue_addr(node)
        n = self.r32(q + 0x600)
        self.uc.mem_write(q + n * 24, struct.pack("<B7xIHHiI", 0x39, target, pid, 0, value, 0))
        self.w32(q + 0x600, n + 1)

    def clear_events(self):
        for node in (MIX_NODE, T_GLOBAL):
            self.w32(queue_addr(node) + 0x600, 0)


def ramp(n):
    return [0.25 * ((k % 7) - 3) / 3.0 + 0.01 * k for k in range(n)]


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.2 BLUEBOX.BIN")
class SplitCue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIRMWARE, "rb") as f:
            cls.image = pb.build(f.read(), M, ADDONS, "patched", "routing")

    def setUp(self):
        e = self.e = Emu(self, self.image)
        e.w32(MIXER + 0x18, MIX_NODE)
        e.w32(MIXER + 0xE68, 3)
        self.inp, self.post = [], []
        for i in range(3):
            strip = MIXER + 0x20 + i * 0x130
            src = [x * (i + 1) for x in ramp(N)]
            il, ir = e.buffer(src), e.buffer([-x for x in src])
            e.bus(bus_addr(i), il, ir)
            pl, pr = e.buffer([0.5 * x for x in src]), e.buffer([-0.5 * x for x in src])
            e.bus(strip + 0x14, pl, pr)
            self.inp.append((src, [-x for x in src]))
            self.post.append(([0.5 * x for x in src], [-0.5 * x for x in src]))
            e.uc.mem_write(strip + 6, b"\x01")               # an input is selected
            e.uc.mem_write(strip + 0xB8, b"\x01")            # stock CUE sends post-fader
        e.uc.mem_write(MIXER + 0x20 + 2 * 0x130 + 6, b"\x00")  # track 3 has no input
        self.phl, self.phr = e.buffer(), e.buffer()
        e.bus(bus_addr(0x0F), self.phl, self.phr, silent=1)
        # output node: Phones Src CUE, phones level 0.8, not idle
        e.uc.mem_write(OUTNODE + 0x88, b"\x00")
        e.uc.mem_write(OUTNODE + 0x8C + 0xC, b"\x00")
        e.wf(OUTNODE + 0x8C + 0x10, [0.8, 0.8])
        e.w32(STATE + S_OUT, 0)                                  # nothing seen yet; set when the state exists

    def block(self, settle=1):
        for _ in range(settle):
            self.e.call(SYM["rt_mix"], MIXER, CTX)
            self.e.clear_events()

    def cueb(self):
        return self.e.rf(STATE + S_BL), self.e.rf(STATE + S_BR)

    def level(self, rec):
        return struct.unpack("<f", self.e.uc.mem_read(rec + 4, 4))[0]

    def test_cue_b_follows_events_and_the_stock_pre_post_switch(self):
        e = self.e
        e.event(T_GLOBAL, T_GLOBAL, ID_CUE_MODE, 1)
        e.event(MIX_NODE, 0, ID_CUEB, 800)
        e.event(MIX_NODE, 1, ID_CUEB, 1000)
        e.event(MIX_NODE, 2, ID_CUEB, 1000)                  # no input: never mixed
        self.block()
        self.assertEqual(e.r32(STATE + S_MAGIC), 0x31545234)
        self.assertEqual(e.r32(STATE + S_MODE), 1, "CUE Mode Mono")
        pre0, post0 = STATE + S_PRE, STATE + S_POST
        g0, g1 = self.level(post0), self.level(post0 + 0x18)
        self.assertGreater(g1, g0)
        self.assertGreater(g0, 0)
        self.assertEqual(self.level(pre0), g0, "both records get the level")
        self.block(settle=400)                               # let the gain ramps finish
        l, r = self.cueb()
        for k in range(N):
            want_l = g0 * self.post[0][0][k] + g1 * self.post[1][0][k]
            want_r = g0 * self.post[0][1][k] + g1 * self.post[1][1][k]
            self.assertAlmostEqual(l[k], want_l, places=5)
            self.assertAlmostEqual(r[k], want_r, places=5)
        # the stock CUE switches to pre-fader: CUE B follows it, from the input buses
        for i in range(3):
            strip = MIXER + 0x20 + i * 0x130
            e.uc.mem_write(strip + 0xB8, b"\x00")
            e.uc.mem_write(strip + 0xA0, b"\x01")
        self.block(settle=400)
        l, r = self.cueb()
        for k in range(N):
            self.assertAlmostEqual(l[k], g0 * self.inp[0][0][k] + g1 * self.inp[1][0][k], places=5)

    def test_a_mono_track_reaches_both_sides(self):
        e = self.e
        strip = MIXER + 0x20
        e.uc.mem_write(strip + 0x14 + 0x11, b"\x00")       # track 1's post-fader bus is mono
        e.event(T_GLOBAL, T_GLOBAL, ID_CUE_MODE, 1)
        e.event(MIX_NODE, 0, ID_CUEB, 1000)
        self.block(settle=400)
        g = self.level(STATE + S_POST)
        l, r = self.cueb()
        for k in range(N):
            self.assertAlmostEqual(l[k], g * self.post[0][0][k], places=5)
            self.assertAlmostEqual(r[k], g * self.post[0][0][k], places=5)

    def test_stereo_mode_mixes_nothing(self):
        e = self.e
        e.event(MIX_NODE, 0, ID_CUEB, 1000)
        self.block(settle=50)
        self.assertEqual(e.r32(STATE + S_MODE), 0)
        self.assertEqual(e.uc.mem_read(STATE + S_CUEB + 0x10, 1)[0], 1, "the CUE B bus stays silent")

    def phones(self, left, right):
        """Run the final stage's right-channel copy through the hook, as the firmware calls it."""
        e = self.e
        src_r = e.buffer(right)
        dst_l, dst_r = e.buffer(left), e.buffer([9.0] * 64)    # left: the stage already copied it
        table = e.buffer()
        e.w32(table, dst_l)
        e.w32(table + 4, dst_r)
        e.reg("r0", src_r)
        e.reg("r1", N)
        e.reg("r2", dst_r)
        e.reg("r6", table)
        e.reg("lr", 0x08051F79)
        e.run(0x08051F74, 0x08051F78)
        return e.rf(dst_l), e.rf(dst_r)

    def test_phones_split_in_mono(self):
        e = self.e
        e.event(T_GLOBAL, T_GLOBAL, ID_CUE_MODE, 1)
        e.event(MIX_NODE, 1, ID_CUEB, 1000)
        self.block(settle=400)
        e.w32(STATE + S_OUT, OUTNODE)
        cl, cr = self.cueb()
        a, b = ramp(N), [0.3 - 0.02 * k for k in range(N)]
        self.block()
        e.w32(STATE + S_OUT, OUTNODE)
        l, r = self.phones(a, b)
        for k in range(N):
            self.assertAlmostEqual(l[k], 0.5 * (a[k] + b[k]), places=6)
            self.assertAlmostEqual(r[k], 0.8 * 0.5 * (cl[k] + cr[k]), places=5)
        # used once: a block the mixer didn't refill is silence, not a repeat
        l, r = self.phones(a, b)
        self.assertEqual(r, [0.0] * N)

    def test_phones_unchanged_in_stereo_and_with_phones_src_main(self):
        e = self.e
        a, b = ramp(N), [0.3 - 0.02 * k for k in range(N)]
        self.block()
        e.w32(STATE + S_OUT, OUTNODE)
        l, r = self.phones(a, b)
        for k in range(N):
            self.assertAlmostEqual(l[k], a[k], places=6)
            self.assertAlmostEqual(r[k], b[k], places=6)
        e.event(T_GLOBAL, T_GLOBAL, ID_CUE_MODE, 1)
        self.block()
        e.uc.mem_write(OUTNODE + 0x88, b"\x01")              # Phones Src MAIN
        l, r = self.phones(a, b)
        for k in range(N):
            self.assertAlmostEqual(l[k], a[k], places=6)
            self.assertAlmostEqual(r[k], b[k], places=6)

    def test_mixer_hook_keeps_the_mixer_going(self):
        e = self.e
        e.reg("r6", MIXER)
        e.reg("r7", CTX)
        e.reg("r4", 0x1234)
        e.reg("lr", 0x0804FD9B)
        e.run(0x0804FD96, 0x0804FD9A)
        self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("r4"), e.reg("r6"), e.reg("r7")),
                         (CTX, 0x0D, 0x1234, MIXER, CTX))
        self.assertEqual(e.r32(STATE + S_FRESH), 1, "rt_mix ran")

    def test_output_node_vtable(self):
        self.assertEqual(struct.unpack_from("<I", self.image, 0x0806AA00 - BASE)[0], SYM["rt_out"] | 1)


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.2 BLUEBOX.BIN")
class RealFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIRMWARE, "rb") as f:
            cls.data = f.read()
        cls.out = pb.build(cls.data, M, ADDONS, "patched", "routing")

    def test_round_trips(self):
        self.assertEqual(pb.build(self.out, M, ADDONS, "stock"), self.data)
        self.assertEqual(pb.build(self.out, M, ADDONS, "patched"), pb.build(self.data, M, ADDONS, "patched"))
        self.assertEqual(pb.build(self.out, M, ADDONS, "patched", "metrics"),
                         pb.build(self.data, M, ADDONS, "patched", "metrics"))

    def test_bcd_device_and_version(self):
        self.assertEqual(struct.unpack_from("<H", self.out, 0x0807623C - BASE)[0], 0x0170)
        self.assertEqual(self.out[0x080DFF00 - BASE:0x080DFF06 - BASE], b"1.5.3r")

    def test_hooks_replace_what_the_official_file_holds(self):
        for p in RT["patches"][1:4]:
            a = int(p["address"], 16) - BASE
            self.assertEqual(self.data[a:a + 4].hex(), p["old"])

    def test_the_state_ram_is_unused_by_both_cores(self):
        for o in range(0, len(self.data) - 3, 2):
            v = int.from_bytes(self.data[o:o + 4], "little")
            self.assertFalse(0x2404C400 <= v < 0x2404CC00, "%#x refers to %#x" % (o + BASE, v))


if __name__ == "__main__":
    unittest.main()
