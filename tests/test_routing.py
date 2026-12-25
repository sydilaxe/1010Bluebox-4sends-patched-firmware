"""Tests for the routing add-on (addons/routing.json, src/rt_m7.c, src/rt_m4.c), run in an emulator with
the real firmware around them: the add-on calls the firmware's own send, bus, event and settings
routines.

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

CODE = [p for p in RT["patches"] if "symbols" in p]
SYM = {k: int(v, 16) for k, v in CODE[0]["symbols"].items()}       # audio core (M7)
SYM4 = {k: int(v, 16) for k, v in CODE[1]["symbols"].items()}      # screens (M4)
STATE = 0x2404C400
# struct rt_state (src/rt_m7.c)
S_MAGIC, S_MODE, S_OUT, S_FRESH, S_CUEB = 0x00, 0x04, 0x08, 0x0C, 0x10
S_PRE = 0x28
S_POST = S_PRE + 0x18 * 12
S_BL = S_POST + 0x18 * 12
S_BR = S_BL + 4 * 64
S_USB_ON = S_BR + 4 * 64
S_USB_FRESH = S_USB_ON + 4
S_USBB = S_USB_FRESH + 4
S_USB_PRE_AT = S_USBB + 0x14
S_USB = S_USBB + 0x18
S_UL = S_USB + 0x18 * 12
S_UR = S_UL + 4 * 64
S_FB_HOLD = S_UR + 4 * 64 + 8 * 4 + 0x14 + 4 + 2 * 4 * 64
S_MIDI_WANT, S_MIDI_OFF = S_FB_HOLD + 4, S_FB_HOLD + 8
S_OWED = S_FB_HOLD + 4 * 6                     # after the USB MIDI words
S_CLK = S_OWED + 4 * 5
MIDI_OFF = 0x46464F4D
RT_MAGIC = 0x32545237
INTEG, PB_RING, PB_SILENT = 0x24009508, 0x240001DC, 0x24009588
RET = 0x08000100
ID_CUEB, ID_CUE_MODE, T_GLOBAL = 0x1D9, 0x1DA, 0x18
ID_USB, ID_USB_TYPE, ID_USB_IN = 0x1DB, 0x1DC, 0x1DD
ID_USB_MIDI = 0x1DE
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
        for code, (lo, hi) in zip(CODE, ((0x080D0000, 0x080D4000), (0x080D4000, 0x080D6000))):
            at, size = int(code["address"], 16), len(bytes.fromhex(code["new"]))
            self.assertGreaterEqual(at, lo)
            self.assertLessEqual(at + size, hi)

    def test_new_ids_are_in_the_settings_table(self):
        # the M4 keeps definitions in a table indexed by id, up to 0x20b (0x0813533c)
        self.assertLessEqual(max(ID_CUEB, ID_CUE_MODE, ID_USB_MIDI), 0x20B)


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
        """A setting from the screens core, as the engine's loop takes it: rt_route, then a node's queue."""
        ev = 0x24007F00
        self.uc.mem_write(ev, struct.pack("<B7xIHHiI", 0x39, target, pid, 0, value, 0))
        self.call(SYM["rt_route"], ev)
        self.call(0x0804E378, queue_addr(node), ev)

    def clear_events(self):
        for node in (MIX_NODE, T_GLOBAL):
            self.w32(queue_addr(node) + 0x600, 0)


def ramp(n):
    return [0.25 * ((k % 7) - 3) / 3.0 + 0.01 * k for k in range(n)]


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.5 BLUEBOX.BIN")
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
        self.assertEqual(e.r32(STATE + S_MAGIC), RT_MAGIC)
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

    def test_cue_mode_from_main(self):
        # the screens' setter sends MAIN's settings with target 0x0c, which lands in the mixer's queue
        e = self.e
        e.event(MIX_NODE, MIX_NODE, ID_CUE_MODE, 1)
        self.block()
        self.assertEqual(e.r32(STATE + S_MODE), 1)
        e.event(MIX_NODE, MIX_NODE, ID_CUE_MODE, 0)
        self.block()
        self.assertEqual(e.r32(STATE + S_MODE), 0)
        e.event(MIX_NODE, 3, ID_CUE_MODE, 1)                  # a track's: not ours
        self.block()
        self.assertEqual(e.r32(STATE + S_MODE), 0)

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
        e.reg("r5", table)
        e.reg("lr", 0x08052151)
        e.run(0x0805214C, 0x08052150)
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
        e.reg("lr", 0x0804FF4B)
        e.run(0x0804FF46, 0x0804FF4A)
        self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("r4"), e.reg("r6"), e.reg("r7")),
                         (CTX, 0x0D, 0x1234, MIXER, CTX))
        self.assertEqual(e.r32(STATE + S_FRESH), 1, "rt_mix ran")

    def level_reported(self, selected, index):
        """Run the strip routine's pick of the level it reports for the shown send (0x0804fb56)."""
        e = self.e
        strip = MIXER + 0x20 + index * 0x130
        e.wf(strip + 0x30, [0.123])
        e.uc.mem_write(MIXER + 0xE6C, struct.pack("<H", selected))
        sp = e.reg("sp")
        e.uc.mem_write(sp + 0x14, struct.pack("<I", index))
        e.reg("r4", strip)
        e.reg("r8", MIXER)
        e.reg("r0", 0x1111)
        e.reg("r1", 0x2222)
        e.reg("lr", 0x0804FB57)
        e.run(0x0804FB56, 0x0804FB5A)
        self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("sp")), (0x1111, 0x2222, sp), "registers kept")
        return struct.unpack("<f", struct.pack("<I", e.reg("s1")))[0]

    def test_mixer_page_shows_cue_b_levels(self):
        e = self.e
        e.event(MIX_NODE, 1, ID_CUEB, 700)
        self.block()
        value = lambda i: struct.unpack("<f", e.uc.mem_read(STATE + S_PRE + 0x18 * i + 8, 4))[0]  # noqa: E731
        self.assertAlmostEqual(value(1), -12.0, places=3, msg="the value as set: dB, as the stock sends keep it")
        self.assertLess(value(0), -60.0, "a track never set shows as off, not 0 dB")
        self.assertAlmostEqual(self.level_reported(ID_CUEB, 1), value(1), places=6)
        self.assertAlmostEqual(self.level_reported(ID_CUEB, 0), value(0), places=6)
        self.assertAlmostEqual(self.level_reported(0x180, 1), 0.123, places=6, msg="other ids: as stock")

    # the USB send ---------------------------------------------------------------------------

    def usb_copy(self, src):
        """Run the audio object's USB Send pick (0x0804c5b6) with USB Send = src. Returns where it went
        on to, r3 and the USB capture's two buffers."""
        e = self.e
        obj = e.buffer()                                    # the audio object + 0x1000
        e.uc.mem_write(obj, b"\0" * 0x600)
        e.w32(obj + 0x500, src)
        ul, ur = e.buffer([7.0] * 64), e.buffer([7.0] * 64)
        table = e.buffer()
        e.w32(table + 0x54, ul)
        e.w32(table + 0x58, ur)
        e.reg("r6", obj)
        e.reg("r7", N)
        e.reg("r4", table)
        for r, v in (("r0", 0x10), ("r1", 0x11), ("r2", 0x12), ("r12", 0x13)):
            e.reg(r, v)
        sp = e.reg("sp")
        e.reg("lr", 0x0804C5BB)
        stops = []
        hooks = [e.uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, a, sz, d: (stops.append(a), uc.emu_stop()),
                               begin=a, end=a) for a in (0x0804C5BA, 0x0804C5DE)]
        e.uc.emu_start(0x0804C5B6 | 1, 0, count=200000)
        for h in hooks:
            e.uc.hook_del(h)
        self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("r2"), e.reg("r12"), e.reg("sp")),
                         (0x10, 0x11, 0x12, 0x13, sp), "registers kept")
        return stops[0], e.reg("r3"), e.rf(ul), e.rf(ur)

    def test_usb_send_stock_choices_go_on_as_before(self):
        for src in (0, 1, 2):
            at, r3, l, r = self.usb_copy(src)
            self.assertEqual((at, r3), (0x0804C5BA, src))
            self.assertEqual(l, [7.0] * N, "untouched: the stock copy does it")
        self.assertEqual(self.e.r32(STATE + S_USB_ON), 0)

    def test_usb_bus(self):
        e = self.e
        e.event(MIX_NODE, 0, ID_USB, 1000)
        e.event(MIX_NODE, 1, ID_USB, 800)
        e.event(MIX_NODE, 2, ID_USB, 1000)                  # no input: never mixed
        self.block()
        self.assertEqual(e.uc.mem_read(STATE + S_USBB + 0x10, 1)[0], 1, "off until USB Send picks it")
        self.usb_copy(3)                                    # USB Send = the bus: mixed from now on
        self.assertEqual(e.r32(STATE + S_USB_ON), 1)
        self.block(settle=400)
        g0, g1 = self.level(STATE + S_USB), self.level(STATE + S_USB + 0x18)
        self.assertGreater(g0, g1)
        self.assertGreater(g1, 0)
        at, r3, l, r = self.usb_copy(3)
        self.assertEqual(at, 0x0804C5DE, "past the stock copy")
        for k in range(N):
            self.assertAlmostEqual(l[k], g0 * self.post[0][0][k] + g1 * self.post[1][0][k], places=5)
            self.assertAlmostEqual(r[k], g0 * self.post[0][1][k] + g1 * self.post[1][1][k], places=5)
        # used once: a block the mixer didn't refill is silence, not a repeat
        at, r3, l, r = self.usb_copy(3)
        self.assertEqual((l, r), ([0.0] * N, [0.0] * N))
        # CUE B is unaffected (Stereo): its bus stays silent
        self.assertEqual(e.uc.mem_read(STATE + S_CUEB + 0x10, 1)[0], 1)

    def test_usb_bus_pre_fader(self):
        e = self.e
        e.event(MIX_NODE, 0, ID_USB, 1000)
        e.event(MIX_NODE, MIX_NODE, ID_USB_TYPE, 0)         # Pre Fader, from MAIN
        self.block()
        self.assertEqual(e.r32(STATE + S_USB_PRE_AT), 1)
        self.usb_copy(3)
        self.block(settle=400)
        g = self.level(STATE + S_USB)
        at, r3, l, r = self.usb_copy(3)
        for k in range(N):
            self.assertAlmostEqual(l[k], g * self.inp[0][0][k], places=5)
            self.assertAlmostEqual(r[k], g * self.inp[0][1][k], places=5)
        e.event(T_GLOBAL, T_GLOBAL, ID_USB_TYPE, 1)         # Post Fader
        self.block()
        self.assertEqual(e.r32(STATE + S_USB_PRE_AT), 0)

    def test_mixer_page_shows_usb_levels(self):
        e = self.e
        e.event(MIX_NODE, 1, ID_USB, 700)
        self.block()
        value = struct.unpack("<f", e.uc.mem_read(STATE + S_USB + 0x18 + 8, 4))[0]
        self.assertAlmostEqual(value, -12.0, places=3)
        self.assertAlmostEqual(self.level_reported(ID_USB, 1), value, places=6)
        self.assertLess(self.level_reported(ID_USB, 0), -60.0)

    # the USB return as a track's input ----------------------------------------------------------

    INNODE = 0x24036000         # input node: records of 0x20 from +0x20 (+0 port, +4 kind), count +0x1a0

    def in_node(self):
        e = self.e
        e.uc.mem_write(self.INNODE, b"\0" * 0x1A4)
        e.w32(self.INNODE + 0x18, 0x13)                       # its queue: empty
        e.w32(self.INNODE + 0x1A0, 3)
        for t in range(12):                                   # as its constructor (0x0804d304) does
            e.call(0x080522D4, self.INNODE + 0x28 + t * 0x20)
            e.call(0x08052340, self.INNODE + 0x28 + t * 0x20, 1)
            e.wf(self.INNODE + 0x28 + t * 0x20 + 4, [1.0, 0.0])           # input gain 0 dB
            e.uc.mem_write(self.INNODE + 0x28 + t * 0x20 + 0xC, b"\0")
            e.wf(self.INNODE + 0x28 + t * 0x20 + 0x10, [1.0, 1.0])
        rec = self.INNODE + 0x20 + 0x20                       # track 2: In1 left
        e.w32(rec, 0)
        e.uc.mem_write(rec + 4, b"\x01")

    def usb_rcv(self, play_l, play_r):
        """USB Rcv's three reads, as the routine makes them, then the USB playback written where the
        routine's table (its copy, on its stack) says port 0's two channels are."""
        e = self.e
        obj = e.buffer()
        e.uc.mem_write(obj, b"\0" * 0x600)                    # USB Rcv OFF
        e.reg("r7", obj)
        e.reg("lr", 0x0804C81D)
        e.run(0x0804C818, 0x0804C81C)
        on = e.reg("r4")
        e.reg("lr", 0x0804C84F)
        e.run(0x0804C84A, 0x0804C84E)
        mask = e.reg("r4") & 3                               # the routine's own "and" comes next
        sp = e.reg("sp")
        p0l, p0r = e.buffer([5.0] * 64), e.buffer([5.0] * 64)  # the real port 0's channels
        e.w32(sp + 0x8, p0l)                                 # port 0: left at sp + 8, right at sp + 0xc
        e.w32(sp + 0xC, p0r)
        e.reg("r6", N)
        e.reg("lr", 0x0804C859)
        e.run(0x0804C854, 0x0804C858)
        port = e.reg("r8")
        self.assertEqual((e.reg("r7"), e.reg("r6"), e.reg("sp")), (obj, N, sp), "registers kept")
        dl, dr = e.r32(sp + 0x8), e.r32(sp + 0xC)
        if on and dl != p0l:
            e.wf(dl, play_l)
            e.wf(dr, play_r)
        return on, mask, port, (dl, dr) != (p0l, p0r)

    def test_usb_in_through_the_whole_usb_rcv_routine(self):
        """The official USB Rcv routine (0x0804c808) from start to end with the hooks in it: the playback
        ring's samples reach the USB In track's buffers, and no input port is written."""
        e = self.e
        self.in_node()
        obj, ring, data = 0x24050000, 0x24070000, 0x24071000
        e.uc.mem_write(obj, b"\0" * 0x1600)
        ports = [e.buffer([5.0] * 64) for _ in range(12)]
        e.uc.mem_write(obj, struct.pack("<12I", *ports))
        s24 = lambda v: struct.pack("<i", v)[:3]  # noqa: E731
        frames = [(1000 * (k + 1), -2000 * (k + 1)) for k in range(144)]

        def play():                                           # 144 frames waiting, the stream running
            e.uc.mem_write(data, b"".join(s24(a) + s24(b) for a, b in frames))
            e.uc.mem_write(ring, struct.pack("<IIIIIIII", data, 0x900, 6, 0, 144 * 6, 0, 0, 1))
            e.w32(PB_RING, ring)
            e.w32(0x240095C8, 1)                              # the host reads the feedback: no slips
            e.call(0x0804C808, obj, N)

        want = [[f[c] / 8388608.0 for f in frames[:N]] for c in (0, 1)]
        close = lambda a, b: all(abs(x - y) < 1e-6 for x, y in zip(a, b))  # noqa: E731
        # USB In off, USB Rcv on for port 2 (both channels): as stock
        e.uc.mem_write(obj + 0x14F7, b"\1")
        e.uc.mem_write(obj + 0x14F8, struct.pack("<HxxI", 3, 1))
        play()
        self.assertTrue(close(e.rf(ports[2]), want[0]) and close(e.rf(ports[3]), want[1]), "port 2, stock")
        self.assertEqual(e.r32(ring + 0x14), N * 6, "one block read")
        for p in ports:
            e.wf(p, [5.0] * 64)
        # USB In track 2, USB Rcv off
        e.uc.mem_write(obj + 0x14F7, b"\0")
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 2)
        self.block()
        self.input_block()
        play()
        for p in ports:
            self.assertEqual(e.rf(p), [5.0] * N, "no input port written")
        e.call(SYM["rt_in"], self.INNODE, CTX)
        for c in (0, 1):
            self.assertTrue(close(e.rf(e.r32(bus_addr(1) + 8 + 4 * c)), want[c]), "track 2 hears channel %d" % c)
        e.w32(PB_RING, 0)

    def input_block(self):
        e = self.e
        e.call(SYM["rt_in"], self.INNODE, CTX)
        self.block()

    def test_usb_in(self):
        e = self.e
        self.in_node()
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 2)             # USB In: track 2
        self.block()
        self.assertEqual(self.usb_rcv(ramp(N), ramp(N)), (0, 0, 0, False), "not until the input node has it")
        self.input_block()
        rec = self.INNODE + 0x40
        self.assertEqual((e.r32(rec), e.uc.mem_read(rec + 4, 1)[0]), (6, 3), "track 2 reads the USB return")
        self.assertEqual(e.uc.mem_read(MIXER + 0x20 + 0x130 + 6, 1)[0], 3, "its strip takes a stereo source")
        pl, pr = ramp(N), [0.1 * x for x in ramp(N)]
        self.assertEqual(self.usb_rcv(pl, pr), (1, 3, 0, True), "on, both channels, into our buffers")
        e.call(SYM["rt_in"], self.INNODE, CTX)
        l, r = e.rf(e.r32(bus_addr(1) + 8)), e.rf(e.r32(bus_addr(1) + 12))
        for k in range(N):                                    # input gain 0 dB: as played
            self.assertAlmostEqual(l[k], pl[k], places=6)
            self.assertAlmostEqual(r[k], pr[k], places=6)
        self.assertEqual(e.uc.mem_read(bus_addr(1) + 0x10, 1)[0], 0, "not silent")
        self.block()
        e.call(SYM["rt_in"], self.INNODE, CTX)                # no USB playback this block: silence
        self.assertEqual(e.uc.mem_read(bus_addr(1) + 0x10, 1)[0], 1)
        # OFF: track 2's own source back, and USB Rcv as stock
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 0)
        self.block()
        self.input_block()
        self.assertEqual((e.r32(rec), e.uc.mem_read(rec + 4, 1)[0]), (0, 1))
        self.assertEqual(e.uc.mem_read(MIXER + 0x20 + 0x130 + 6, 1)[0], 1)
        self.assertEqual(self.usb_rcv(pl, pr), (0, 0, 0, False))

    def test_usb_in_beyond_the_tracks_does_nothing(self):
        e = self.e
        self.in_node()
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 9)
        self.block()
        self.input_block()
        self.assertEqual(self.usb_rcv(ramp(N), ramp(N)), (0, 0, 0, False))

    def test_settings_do_not_depend_on_the_queue(self):
        """A project load sends more than a queue's 64 events: the last value sent counts, also when the
        queue holds an older one and dropped it."""
        e = self.e
        self.in_node()
        e.event(MIX_NODE, MIX_NODE, ID_CUE_MODE, 0)
        for k in range(63):
            e.event(MIX_NODE, MIX_NODE, 0x150, k)
        e.event(MIX_NODE, MIX_NODE, ID_CUE_MODE, 1)
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 2)
        self.assertEqual(e.r32(queue_addr(MIX_NODE) + 0x600), 64, "the last two were dropped")
        self.input_block()
        self.assertEqual(e.r32(STATE + S_MODE), 1)
        self.assertEqual(self.usb_rcv(ramp(N), ramp(N))[:3], (1, 3, 0))

    def engine_block(self):
        """A block: the input node, then the mixer's own reading of its events (0x0804fd5c), then rt_mix."""
        e = self.e
        e.w32(self.INNODE + 0x18, MIX_NODE)
        e.call(SYM["rt_in"], self.INNODE, CTX)
        sp = e.reg("sp")
        e.reg("r0", MIXER)
        e.reg("r1", CTX)
        e.run(0x0804FD5C, 0x0804FEA0)
        e.reg("sp", sp)
        self.block()

    def source(self, track, value):
        self.e.event(MIX_NODE, track, 0x112, value)

    def kinds(self, track):
        """(port, kind) of a track's input record, and its mixer strip's kind."""
        e, rec = self.e, self.INNODE + 0x20 + track * 0x20
        return e.r32(rec), e.uc.mem_read(rec + 4, 1)[0], e.uc.mem_read(MIXER + 0x26 + track * 0x130, 1)[0]

    # Source (0x112) -> what kinds() reads for it: None, In1, In1 L, In1 R, In2, In3 L
    SOURCES = {0: (0, 0, 0), 1: (0, 3, 3), 2: (0, 1, 1), 3: (0, 2, 1), 4: (1, 3, 3), 8: (2, 1, 1)}

    def test_a_track_gets_the_source_set_while_usb_in_had_it(self):
        """The Source may change under USB In, by hand or by loading a project, before, with or after USB In."""
        e = self.e
        for first in self.SOURCES:
            for then, want in self.SOURCES.items():
                for order in ("source, off", "source|off", "off, source", "off|source", "source||off"):
                    self.in_node()
                    self.source(2, first)
                    self.engine_block()
                    self.assertEqual(self.kinds(2), self.SOURCES[first])
                    e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 3)
                    self.engine_block()
                    self.assertEqual(self.kinds(2), (6, 3, 3))
                    for step in order.replace(", ", ",").replace("|", ",|,").split(","):   # "|": a block goes by
                        if step == "source":
                            self.source(2, then)
                        elif step == "off":
                            e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 0)
                        else:
                            self.engine_block()
                    self.engine_block()
                    self.engine_block()
                    self.assertEqual(self.kinds(2), want, (first, then, order))

    def test_usb_in_moves_to_another_track(self):
        e = self.e
        self.in_node()
        self.source(0, 2)
        self.source(1, 4)
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 1)
        self.engine_block()
        self.engine_block()
        self.assertEqual(self.kinds(0), (6, 3, 3))
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 2)
        self.engine_block()
        self.assertEqual((self.kinds(0), self.kinds(1)), (self.SOURCES[2], (6, 3, 3)))

    def test_fewer_tracks_than_usb_in(self):
        """Chan Count goes below the USB In track: USB Rcv is as stock again, not sent where nobody listens."""
        e = self.e
        self.in_node()
        e.event(MIX_NODE, MIX_NODE, ID_USB_IN, 3)
        self.engine_block()
        self.assertEqual(self.usb_rcv(ramp(N), ramp(N))[:3], (1, 3, 0))
        e.event(MIX_NODE, MIX_NODE, 0x113, 2)
        self.engine_block()
        self.engine_block()
        self.assertEqual(self.usb_rcv(ramp(N), ramp(N)), (0, 0, 0, False))
        e.event(MIX_NODE, MIX_NODE, 0x113, 3)
        self.engine_block()
        self.engine_block()
        self.assertEqual(self.kinds(2), (6, 3, 3), "and back")

    def test_route_hook_goes_on_to_the_router(self):
        p = [p for p in RT["patches"] if p["address"] == "0x0804c4e0"][0]
        self.assertEqual(p["old"], "05f0b4fb")
        self.assertIn(struct.pack("<I", 0x08051C4D), self.image[SYM["rt_route_hook"] - BASE:SYM["rt_route_hook"] - BASE + 0x40])

    def test_output_node_vtable(self):
        self.assertEqual(struct.unpack_from("<I", self.image, 0x0806B3A0 - BASE)[0], SYM["rt_out"] | 1)

    def integ_step(self, free, err=80, integ=5):
        """The clock loop's integrator step as the USB IRQ calls it (0x0806668a): r1 free frames,
        r6 the error; r3 comes back as the new value, r4 at the integrator."""
        e = self.e
        e.w32(INTEG, integ)
        e.reg("r1", free)
        e.reg("r6", err)
        e.call(SYM["rt_fb_integ_hook"])
        self.assertEqual(e.reg("r4"), INTEG)
        self.assertEqual(e.reg("r1"), free, "r1 kept")
        return e.reg("r3") - (1 << 32) if e.reg("r3") >> 31 else e.reg("r3")

    def test_clock_loop_skips_windows_that_ran_short(self):
        e = self.e
        self.assertEqual(self.integ_step(200), 5, "ring not too empty: as 1.1.2, no step")
        self.assertEqual(self.integ_step(400), -5, "more than 352 free: steps")
        e.w32(STATE + S_FB_HOLD, 0)
        self.block()                                     # USB playback fine: nothing held
        self.assertEqual(self.integ_step(200), 5)
        e.w32(PB_SILENT, 1)                              # the bluebox played silence this window
        self.block()
        e.w32(PB_SILENT, 0)
        self.assertEqual(e.r32(STATE + S_FB_HOLD), 1)
        self.assertEqual(self.integ_step(200), -5, "held: the window doesn't count")
        self.assertEqual(e.r32(STATE + S_FB_HOLD), 0, "cleared for the next window")
        self.assertEqual(self.integ_step(200), 5)
        ring = 0x24070000                                # a playback ring 0x900 bytes, 6 a frame
        e.uc.mem_write(ring, struct.pack("<IIIIII", 0, 0x900, 6, 0, 0x60, 0))
        e.w32(PB_RING, ring)
        self.block()                                     # 16 frames in the ring: ran short
        self.assertEqual(e.r32(STATE + S_FB_HOLD), 1)
        self.integ_step(200)
        e.w32(ring + 0x10, 144 * 6)
        self.block()                                     # 144 frames: fine
        self.assertEqual(e.r32(STATE + S_FB_HOLD), 0)
        e.w32(PB_RING, 0)

class Stream:
    """The computer and the bluebox playing and recording together, a millisecond at a time, through the
    firmware's own playback packet, recording packet and feedback window routines; the engine's reads and
    writes of the rings are here. held is what the computer has ready to play, against where it started:
    like the apps, it plays one frame for each it records."""
    PLAY, REC, PBUF, RBUF = 0x24070000, 0x24070040, 0x24071000, 0x24072000

    def __init__(self, test, image, state=True):
        e = self.e = Emu(test, image)
        for ring, buf, at, fill in ((self.PLAY, self.PBUF, PB_RING, 144), (self.REC, self.RBUF, 0x240001E0, 96)):
            e.uc.mem_write(ring, struct.pack("<8I", buf, 0x900, 6, 0, fill * 6, 0, 1, 1))
            e.w32(at, ring)
        e.w32(0x240001D8, 48000)
        e.w32(0x24009578, 0x24073000)                        # the packets' own buffers
        e.w32(0x24009580, 0x24073400)
        e.uc.mem_write(0x24073400, b"\x11" * 320)
        e.w32(0x2400009C, 96 * 256)
        e.w32(0x2400950C, 0xC0000)
        if state:
            e.w32(STATE + S_MAGIC, RT_MAGIC)
        self.length, self.sizes = 0, []

        def leave(value=None):
            if value is not None:
                e.reg("r0", value)
            e.reg("pc", e.reg("lr"))
        for at, fn in ((0x08066EAC, lambda: leave(self.length)), (0x08066E94, leave),
                       (0x08066E7C, lambda: (self.sizes.append(e.reg("r3") // 6), leave()))):
            e.uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, a, n, d, fn=fn: fn(), begin=at, end=at)
        self.ms, self.held, self.engine, self.due, self.lost = 0, 0, 0.0, 0.0, 0
        self.silent, self.ran = 0, []

    def fill(self, ring):
        w, r = struct.unpack("<II", self.e.uc.mem_read(ring + 0x10, 8))
        return (w - r) % 0x900 // 6

    def move(self, ring, field, frames):
        at = ring + field
        self.e.w32(at, (self.e.r32(at) + frames * 6) % 0x900)

    def rate(self):
        return self.e.r32(0x2400950C) / 16.384

    def window(self):
        """The feedback window's end (0x08066630), with the clock's count for it."""
        e = self.e
        sp = e.reg("sp")
        count = round(2457600 * (1 + self.ppm * 1e-6) * (1 + self.lost / 1600))
        for r, v in (("r0", 0x24009518), ("r1", 0x24009510), ("r3", count), ("r4", 0x24009588), ("r5", PB_RING)):
            e.reg(r, v)
        e.run(0x08066630, 0x08066530)
        e.reg("sp", sp)
        self.lost = 0

    def run(self, ms, ppm=0, paused=False, playing=True, recording=True):
        e, self.ppm = self.e, ppm
        for _ in range(ms):
            self.engine += 48 * (1 + ppm * 1e-6)
            while self.engine >= 32:                         # the engine's blocks
                self.engine -= 32
                if self.fill(self.PLAY) >= 32:
                    self.move(self.PLAY, 0x14, 32)
                else:
                    self.silent += 1
                if self.fill(self.REC) + 32 < 384:
                    self.move(self.REC, 0x10, 32)
            if not paused:
                if playing:
                    self.due += self.rate() / 1000
                    out = max(47, min(49, int(self.due + 1e-6)))
                    self.due -= out
                    self.length = out * 6
                    e.reg("r1", 1)
                    e.reg("lr", RET | 1)
                    e.run(0x0806612C, RET)
                if recording:
                    e.reg("r1", 0x82)
                    e.reg("lr", RET | 1)
                    e.run(0x08065D3C, RET)
                if playing and recording:
                    self.held += self.sizes[-1] - out
            self.ms += 1
            if self.ms % 1600 == 0:
                self.window()
            self.ran.append((self.held, self.fill(self.PLAY), self.fill(self.REC)))


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.5 BLUEBOX.BIN")
class UsbInStep(unittest.TestCase):
    """USB in step (0.6.2): the computer's reserve stays put through what drained it on 0.6.1."""
    HOOKS = ("0x0806618c", "0x08065db2", "0x080666b6")

    @classmethod
    def setUpClass(cls):
        with open(FIRMWARE, "rb") as f:
            cls.image = pb.build(f.read(), M, ADDONS, "patched", "routing")
        before = bytearray(cls.image)                        # as 0.6.1: without the three hooks
        for p in RT["patches"]:
            if p["address"] in cls.HOOKS:
                at = int(p["address"], 16) - BASE
                before[at:at + 4] = bytes.fromhex(p["old"])
        cls.before = bytes(before)

    def lost_interrupts(self, image):
        s = Stream(self, image)
        s.run(6400)
        start = s.held
        s.lost = 2
        s.run(9600)
        return min(h for h, _, _ in s.ran[6400:]) - start, s

    def test_a_wrong_clock_measurement(self):
        self.assertLess(self.lost_interrupts(self.before)[0], -60, "0.6.1: two lost interrupts take the reserve")
        low, s = self.lost_interrupts(self.image)
        self.assertGreaterEqual(low, -4)
        self.assertEqual(s.silent, 0)

    def pause(self, image):
        s = Stream(self, image)
        s.run(6400)
        s.run(60, paused=True)
        start, at = s.held, len(s.ran)
        s.silent = 0
        s.run(16000)
        return min(h for h, _, _ in s.ran[at:]) - start, s, at

    def test_after_a_pause(self):
        self.assertLess(self.pause(self.before)[0], -60, "0.6.1: the ring refills from the computer")
        low, s, at = self.pause(self.image)
        self.assertGreaterEqual(low, -4)
        self.assertLessEqual(s.silent, 2, "the computer back, no more silence")
        self.assertTrue(all(75 <= p <= 210 for _, p, _ in s.ran[at + 5:]), "the ring is back at once")

    def test_the_silence_goes_after_what_is_there(self):
        s = Stream(self, self.image)
        e = s.e
        e.uc.mem_write(s.PBUF, b"\x22" * 0x900)
        e.w32(s.PLAY + 0x14, 0x900 - 60)                     # 20 frames left, across the end of the buffer
        e.w32(s.PLAY + 0x10, 60)
        s.length = 288
        e.reg("r1", 1)
        e.reg("lr", RET | 1)
        e.run(0x0806612C, RET)
        got = bytes(e.uc.mem_read(s.PBUF, 60 + 600 + 288 + 6))
        self.assertEqual(got, b"\x22" * 60 + b"\0" * 600 + b"\x11" * 288 + b"\x22" * 6)
        self.assertEqual(e.r32(s.PLAY + 0x10), 60 + 600 + 288)

    def test_a_bluebox_fast_or_slow(self):
        for ppm in (-300, -20, 20, 300):
            s = Stream(self, self.image)
            s.run(16000, ppm=ppm)
            held = [h for h, _, _ in s.ran]
            self.assertGreaterEqual(min(held), -10, "%d ppm" % ppm)
            self.assertLessEqual(max(held), 30, "%d ppm" % ppm)
            self.assertEqual(s.silent, 0)
            self.assertAlmostEqual(s.rate(), 48000 * (1 + ppm * 1e-6), delta=6)
            left = [c for _, _, c in s.ran[1000:]]
            self.assertTrue(0 <= min(left) and max(left) <= 130, "%d ppm: %d to %d" % (ppm, min(left), max(left)))
            self.assertTrue(set(s.sizes) <= {47, 48, 49})

    def test_recording_alone_is_steered_as_before(self):
        a, b = Stream(self, self.image), Stream(self, self.before)
        for s in (a, b):
            s.run(6000, ppm=300, playing=False)
        self.assertEqual(a.sizes, b.sizes)

    def test_playing_alone_leaves_nothing_to_give_back(self):
        s = Stream(self, self.image)
        s.run(3000, ppm=300, recording=False)
        self.assertEqual(s.e.r32(STATE + S_OWED), 0)

    def test_as_before_until_the_state_exists(self):
        a, b = Stream(self, self.image, state=False), Stream(self, self.before, state=False)
        for s in (a, b):
            s.run(4000, ppm=100)
        self.assertEqual((a.sizes, a.ran), (b.sizes, b.ran))

    def test_the_clock_measurement(self):
        e = Emu(self, self.image)
        e.w32(STATE + S_MAGIC, RT_MAGIC)

        def clock(now):
            e.call(SYM["rt_clock"], now)
            return e.reg("r0")
        self.assertEqual(clock(98310), 98310, "near 48 kHz: as measured")
        self.assertEqual(clock(98310 + 61), 98310, "one lost interrupt: the last one instead")
        self.assertEqual(clock(98312), 98312)
        self.assertEqual([clock(v) for v in (98380, 98382, 98381)], [98312, 98382, 98381],
                         "really that far off: from the second")
        self.assertEqual(clock(98304), 98304, "and straight back")



# the M4's own objects, where the firmware has them (RAM at 0x30000000)
DEFS_PTR = 0x3001EEF8       # -> the settings definitions table, 0x1c bytes per id
SETTINGS = 0x30017798       # settings: track sets at +0xc08 + track * 0x30, MAIN's at +0xe78
@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.5 BLUEBOX.BIN")
class UsbMidi(unittest.TestCase):
    """USB MIDI OFF: the bluebox's MIDI port off USB, through the firmware's own USB class and reconnect
    code. The device library and the HAL are recorders; the USB core's registers are a stub."""
    TICK, IDLE, PLAYING = 0x240091F8, 1, 0
    LIB = {"stop": 0x080648BC, "deinit": 0x08064848, "init": 0x08064820, "class": 0x0806487C, "start": 0x080648B8,
           "delay": 0x0805E1B8, "watchdog": 0x08063AA0, "irq_off": 0x0805E2B0, "irq_on": 0x0805E294,
           "boot": 0x080654C8, "open": 0x08066DC8, "receive": 0x08066E94, "send": 0x08066E7C}

    @classmethod
    def setUpClass(cls):
        with open(FIRMWARE, "rb") as f:
            cls.image = pb.build(f.read(), M, ADDONS, "patched", "routing")

    def setUp(self):
        e = self.e = Emu(self, self.image)
        self.calls = []
        for name, at in self.LIB.items():
            e.uc.hook_add(unicorn.UC_HOOK_CODE, self.recorder(name), begin=at, end=at)
        self.usb_regs = {}

        def read(uc, off, size, data):
            return 0x80000000 if off == 0x10 else self.usb_regs.get(off, 0)

        def write(uc, off, size, v, data):
            if off == 0x804:
                self.calls.append(("off the bus" if v & 2 else "on the bus",))
            self.usb_regs[off] = v
        e.uc.mmio_map(0x40040000, 0x1000, read, None, write, None)
        e.uc.mem_map(0x58024000, 0x1000)                        # the power block: no USB supply seen
        e.uc.mem_write(0x24000000, self.image[0x0808A890 - BASE:0x0808AA7C - BASE])   # the audio core's .data
        e.w32(0x24009224, 1)                                    # USB runs, as audio (and MIDI)
        e.w32(0x2400921C, 1)
        e.w32(0x24009200, 1)
        for p, ring in ((0x240001DC, 0x24070000), (0x240001E0, 0x24070040)):
            e.w32(p, ring)
        self.now = 0
        self.ms(1000)

    def recorder(self, name):
        def hook(uc, at, size, data):
            e = self.e
            self.calls.append((name, e.reg("r1")) if name in ("open", "receive", "send") else (name,))
            e.reg("r0", 0)
            e.reg("pc", e.reg("lr"))
        return hook

    def ms(self, n):
        self.now += n
        self.e.w32(self.TICK, self.now)

    def route(self, kind, target, pid, value):
        ev = 0x24071000
        self.e.uc.mem_write(ev, struct.pack("<B7xIHHiI", kind, target, pid, 0, value, 0))
        self.e.call(SYM["rt_route"], ev)

    def off_bus(self):
        return bool(self.usb_regs.get(0x804, 0) & 2)

    def power_on(self):
        """The firmware's start of USB (0x0805de32), which connects; the hook around it."""
        e = self.e
        self.calls.clear()
        self.usb_regs[0x804] = 0x800
        e.reg("r0", 1)
        e.run(0x0805DE32, 0x0805DE36)
        self.assertEqual(self.calls, [("boot",), ("off the bus",)])
        self.assertEqual(self.usb_regs[0x804], 0x802, "the core's other bits as they were")

    def service(self, idle=1):
        """The engine loop's call; returns everything it did to USB, waits included."""
        e = self.e
        self.calls.clear()
        saved = {r: 0x1000 + k for k, r in enumerate(("r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11"))}
        for r, v in saved.items():
            e.reg(r, v)
        sp = e.reg("sp")
        e.reg("r0", idle)
        e.reg("lr", 0x080410D9)
        e.run(0x080410D4, 0x080410D8, count=5000000)
        self.assertEqual({r: e.reg(r) for r in saved}, saved)
        self.assertEqual(e.reg("sp"), sp)
        return [c[0] for c in self.calls]

    def descriptor(self, slot=0):
        """As the device library reads it: through the class's table. Returns its interfaces and endpoints."""
        e = self.e
        fn = struct.unpack_from("<I", self.image, 0x08076BC8 + 4 * slot - BASE)[0]
        e.call(fn & ~1, 0x24072000)
        n = struct.unpack("<H", e.uc.mem_read(0x24072000, 2))[0]
        d = bytes(e.uc.mem_read(e.reg("r0"), n))
        self.assertEqual(struct.unpack_from("<H", d, 2)[0], n, "wTotalLength")
        ifs, eps, j = [], [], 0
        while j < n:
            if d[j + 1] == 4 and d[j + 2] not in ifs:
                ifs.append(d[j + 2])
            if d[j + 1] == 5:
                eps.append(d[j + 2])
            j += d[j]
        self.assertEqual(j, n, "whole descriptors")
        self.assertEqual(d[4], len(ifs), "bNumInterfaces")
        return n, ifs, eps

    WHOLE = (291, [0, 1, 2, 3, 4], [0x01, 0x81, 0x82, 0x03, 0x83])
    AUDIO = (191, [0, 1, 2], [0x01, 0x81, 0x82])

    def set_midi(self, on):
        self.route(0x39, T_GLOBAL, ID_USB_MIDI, on)

    def test_on_at_power_on(self):
        self.power_on()
        self.assertEqual(self.service(), [], "waits for the setting")
        self.set_midi(1)
        self.assertEqual(self.service(), ["on the bus"])
        self.assertEqual(self.usb_regs[0x804], 0x800)
        for slot in range(3):
            self.assertEqual(self.descriptor(slot), self.WHOLE)

    def test_off_at_power_on(self):
        self.power_on()
        self.set_midi(0)
        self.route(0x7B, T_GLOBAL, 0, 0)                        # a project's load right after: no need to wait
        self.assertEqual(self.service(self.PLAYING), ["on the bus"], "nothing that holds the engine up")
        for slot in range(3):
            self.assertEqual(self.descriptor(slot), self.AUDIO)

    def test_a_change_waits_for_the_next_power_on(self):
        # 0.6.1 restarted USB here, under a running computer
        for saved, shape, other in ((1, self.WHOLE, self.AUDIO), (0, self.AUDIO, self.WHOLE)):
            self.power_on()
            self.set_midi(saved)
            self.service()
            self.set_midi(1 - saved)
            for idle in (self.PLAYING, self.IDLE):
                for _ in range(20):
                    self.ms(200)
                    self.assertEqual(self.service(idle), [], "USB and the engine are left alone")
            self.assertFalse(self.off_bus())
            self.assertEqual(self.descriptor(), shape)
            self.power_on()                                     # the RAM kept its content: a reset, not a power cut
            self.assertEqual(self.service(), [], "the setting before the reset doesn't count")
            self.set_midi(1 - saved)
            self.assertEqual(self.service(), ["on the bus"])
            self.assertEqual(self.descriptor(), other)

    def test_nothing_is_left_from_before_a_restart(self):
        """The state's RAM outlives a restart, but the engine's nodes are new: what we held of them is void."""
        e = self.e
        self.route(0x39, 0x0C, ID_USB_IN, 3)
        self.route(0x39, 0x0C, ID_CUE_MODE, 1)
        self.set_midi(0)
        for a in range(STATE + S_UR + 4 * 64, STATE + S_UR + 4 * 64 + 6 * 4, 4):    # USB In's records
            e.w32(a, 3)
        self.power_on()
        self.assertEqual(e.r32(STATE + S_MAGIC), RT_MAGIC)
        self.assertEqual(e.r32(STATE + S_MODE), 0)
        self.assertEqual(bytes(e.uc.mem_read(STATE + S_UR + 4 * 64, 6 * 4)), b"\0" * 24)

    def test_without_settings_usb_still_comes_up(self):
        self.power_on()
        self.ms(9999)
        self.assertEqual(self.service(), [])
        self.ms(1)
        self.assertEqual(self.service(), ["on the bus"])
        self.assertEqual(self.descriptor(), self.WHOLE)

    def class_init(self):
        """The audio class's Init (0x08065894), from its call of MIDI's: what it opens, and the busy flag."""
        e = self.e
        self.calls.clear()
        e.w32(0x24009220, 0)
        e.reg("r0", 0x24009228)
        e.run(0x080658EE, 0x080658F2)
        self.assertEqual(e.r32(0x24009220), 1, "USB marked configured")
        return [c for c in self.calls if c[0] in ("open", "receive", "send")]

    def test_class_init_opens_midi_only_when_on(self):
        self.assertEqual(self.class_init(), [("open", 0x83), ("open", 3), ("receive", 3), ("send", 0x83)])
        self.e.w32(STATE + S_MIDI_OFF, MIDI_OFF)
        self.assertEqual(self.class_init(), [])

    def transmit(self):
        e = self.e
        self.calls.clear()
        e.uc.mem_write(0x24071000, bytes((0, 0x90, 60, 100)))
        sp = e.reg("sp")
        e.reg("r4", 0x4444)
        e.call(0x08067084, 0x24071000)
        self.assertEqual((e.reg("sp"), e.reg("r4")), (sp, 0x4444))
        return e.reg("r0"), [c for c in self.calls if c[0] == "send"]

    def test_midi_out(self):
        e = self.e
        self.class_init()
        e.w32(0x24000090, 0x24009228)                            # the device, configured
        e.uc.mem_write(0x24009228 + 0x29C, b"\3")
        e.w32(0x24009CF0, 0)
        self.assertEqual(self.transmit(), (0, [("send", 0x83)]))
        e.w32(0x24009CF0, 0)
        e.w32(STATE + S_MIDI_OFF, MIDI_OFF)
        self.assertEqual(self.transmit(), (1, []))

    def test_firmware_reconnect_check_still_runs(self):
        seen = []
        self.e.uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, a, s, d: seen.append(self.e.reg("r0")),
                           begin=0x08065548, end=0x08065548)
        self.power_on()
        self.service(1)
        self.assertEqual(seen, [], "not while USB is held off the bus")
        self.set_midi(1)
        self.service(1)
        self.assertEqual(seen, [])
        self.service(1)
        self.service(0)
        self.assertEqual(seen, [1, 0])


PAGE = 0x24040000           # a MIXER page object (the test's)
TABLE = 0x24060000          # the definitions table (the test's)


class Screens(unittest.TestCase):
    """src/rt_m4.c in the M4 firmware around it. Routines that draw (the page's own select, button
    labels and lights, a fader's colour) are replaced by recorders; the settings ones are real."""

    @classmethod
    def setUpClass(cls):
        if not FIRMWARE:
            raise unittest.SkipTest("set BLUEBOX_BIN to the official desktop 1.5.5 BLUEBOX.BIN")
        with open(FIRMWARE, "rb") as f:
            cls.image = pb.build(f.read(), M, ADDONS, "patched", "routing")

    def setUp(self):
        e = self.e = Emu(self, self.image)
        e.uc.mem_map(0x30000000, 0x40000)
        self.calls = []
        for name, at in (("select", 0x0812EA18), ("label", 0x081388DC), ("lit", 0x081388F0),
                         ("arrow", 0x0812DE40), ("knob_event", 0x081285D0), ("knob_show", 0x081282BC),
                         ("arrow_range", 0x08141A9A), ("arrow_set", 0x08141A68)):
            e.uc.hook_add(unicorn.UC_HOOK_CODE, self.recorder(name), begin=at, end=at)
        show, vt = 0x08000180, 0x30038000                       # a stub, and a button vtable using it
        e.uc.hook_add(unicorn.UC_HOOK_CODE, self.recorder("show"), begin=show, end=show)
        e.w32(vt + 0x2C, show | 1)
        for b in self.OUT3_BUTTONS:
            e.w32(b, vt)

    def recorder(self, name):
        def hook(uc, at, size, data):
            e = self.e
            r0, r1 = e.reg("r0"), e.reg("r1")
            if name == "label":
                r1 = bytes(uc.mem_read(r1, 16)).split(b"\0")[0].decode()
            if name in ("label", "lit", "show") and r0 in self.OUT3_BUTTONS and not self.watch_out3:
                e.reg("pc", e.reg("lr"))
                return
            f = lambda r: round(struct.unpack("<f", struct.pack("<I", e.reg(r)))[0], 3)  # noqa: E731
            if name == "knob_show":
                self.calls.append((name, r0, r1, e.reg("r2"), e.reg("r3")))
            elif name == "arrow_range":
                self.calls.append((name, r0, r1, f("s0"), f("s1")))
            elif name == "arrow_set":
                self.calls.append((name, r0, r1, f("s0"), e.reg("r2")))
            else:
                self.calls.append((name, r0, r1))
            if name == "select":                                 # as the page does: remember the index
                mode = e.r32(PAGE + 0xD26C)
                e.w32(PAGE + 0xD270 + 4 * mode, r1)
            e.reg("pc", e.reg("lr"))
        return hook

    def cstr(self, a):
        return bytes(self.e.uc.mem_read(a, 32)).split(b"\0")[0].decode()

    # settings -------------------------------------------------------------------------------

    def test_definitions(self):
        e = self.e
        e.w32(DEFS_PTR, TABLE)
        key, label = TABLE + 0x4000, TABLE + 0x4010
        e.uc.mem_write(key, b"stock\0")
        e.uc.mem_write(label, b"Stock:\0")
        sp = e.reg("sp")
        e.uc.mem_write(sp, struct.pack("<iiI", -5, 5, key))     # the builder's stack arguments
        e.call(SYM4["rt_defs"], TABLE, 0x117, 3, label)
        rec = lambda i: struct.unpack_from("<HBxIIIiiI", e.uc.mem_read(TABLE + i * 0x1C, 0x1C))  # noqa: E731
        self.assertEqual(rec(0x117)[:3] + rec(0x117)[5:], (0x117, 3, label, -5, 5, key), "the stock one, as passed")
        i, kind, lab, names, count, lo, hi, k = rec(ID_CUEB)
        self.assertEqual((i, kind, lo, hi), (ID_CUEB, 8, 0, 1000), "a send, like CUE")
        self.assertEqual((self.cstr(lab), self.cstr(k)), ("CUE2:", "aux1bsend"))
        i, kind, lab, names, count, lo, hi, k = rec(ID_CUE_MODE)
        self.assertEqual((i, kind, count), (ID_CUE_MODE, 5, 2), "a list of two")
        self.assertEqual((self.cstr(lab), self.cstr(k)), ("CUE Mode:", "cuemode"))
        self.assertEqual([self.cstr(e.r32(names + 4 * n)) for n in range(2)], ["Stereo", "Mono"])
        i, kind, lab, names, count, lo, hi, k = rec(ID_USB)
        self.assertEqual((i, kind, lo, hi, self.cstr(lab), self.cstr(k)), (ID_USB, 8, 0, 1000, "USB:", "usbsend"))
        i, kind, lab, names, count, lo, hi, k = rec(ID_USB_TYPE)
        self.assertEqual((i, kind, count, self.cstr(lab), self.cstr(k)), (ID_USB_TYPE, 5, 2, "USB Bus:", "usbmixtype"))
        self.assertEqual([self.cstr(e.r32(names + 4 * n)) for n in range(2)], ["Pre Fader", "Post Fader"])
        i, kind, lab, names, count, lo, hi, k = rec(0x203)
        self.assertEqual((i, kind, count, self.cstr(lab), self.cstr(k)), (0x203, 5, 4, "USB Send:", "usbsendsrc"),
                         "stock's USB Send, with a fourth choice (the same key: projects load as before)")
        self.assertEqual([self.cstr(e.r32(names + 4 * n)) for n in range(4)], ["MAIN", "CUE", "OUT2", "BUS"])
        i, kind, lab, names, count, lo, hi, k = rec(ID_USB_IN)
        self.assertEqual((i, kind, count, self.cstr(lab), self.cstr(k)), (ID_USB_IN, 5, 13, "USB In:", "usbintrack"))
        self.assertEqual([self.cstr(e.r32(names + 4 * n)) for n in (0, 1, 12)], ["OFF", "1", "12"])
        # the key a project is saved under, as the firmware looks it up (0x08136808)
        e.call(0x08136808, ID_CUEB)
        self.assertEqual(self.cstr(e.reg("r0")), "aux1bsend")
        e.call(0x08136808, ID_USB)
        self.assertEqual(self.cstr(e.reg("r0")), "usbsend")

        # USB MIDI: a switch like MIDIStopRcv
        i, kind, lab, names, count, lo, hi, k = rec(ID_USB_MIDI)
        self.assertEqual((i, kind, lo, hi, self.cstr(lab), self.cstr(k)), (ID_USB_MIDI, 4, 0, 1, "USB MIDI:", "usbmidi"))
        e.call(0x08136808, ID_USB_MIDI)
        self.assertEqual(self.cstr(e.reg("r0")), "usbmidi")

    GLOBALS = SETTINGS + 0x737C                                  # the bluebox's own settings

    def global_defaults(self):
        """The bluebox's own settings, made by the firmware's routine (0x0812104e)."""
        e = self.e
        entries = 0x30030000
        e.uc.mem_write(self.GLOBALS, struct.pack("<IIBxHH", 0, entries, 0, 0, 0x44) + b"\0" * 2)
        e.uc.mem_write(entries, b"\0" * 0x44 * 8)
        e.uc.hook_add(unicorn.UC_HOOK_CODE, self.recorder("string"), begin=0x081055BE, end=0x081055BE)
        e.call(0x0812104E, self.GLOBALS)
        n = struct.unpack("<H", e.uc.mem_read(self.GLOBALS + 0xA, 2))[0]
        return [struct.unpack("<Hxxi", e.uc.mem_read(entries + 8 * k, 8)) for k in range(n)]

    def test_usb_midi_on_tools(self):
        e = self.e
        got = self.global_defaults()
        self.assertEqual(got[-2:], [(0x204, 0), (ID_USB_MIDI, 1)], "on by default")
        sent, saved = [], []

        def post(uc, at, size, data):
            sent.append((e.reg("r1"), e.reg("r2"), e.reg("r3")))
            e.reg("pc", e.reg("lr"))

        def save(uc, at, size, data):
            saved.append((self.cstr(e.reg("r1")), e.reg("r2")))
            e.reg("pc", e.reg("lr"))
        e.uc.hook_add(unicorn.UC_HOOK_CODE, post, begin=0x08108B08, end=0x08108B08)
        e.uc.hook_add(unicorn.UC_HOOK_CODE, save, begin=0x0811EF34, end=0x0811EF34)
        e.uc.hook_add(unicorn.UC_HOOK_CODE, self.recorder("tell pages"), begin=0x0813CA54, end=0x0813CA54)
        ch, lst = 0x24060000, 0x24061000
        e.uc.mem_write(ch, struct.pack("<H", T_GLOBAL))
        # turned off on TOOLS: the firmware's setter (0x08125264) sends it to the audio core and keeps it
        e.call(0x08125264, SETTINGS, ch, ID_USB_MIDI, 0)
        self.assertEqual(sent, [(T_GLOBAL, ID_USB_MIDI, 0)])
        self.assertIn("tell pages", [c[0] for c in self.calls])
        # TOOLS then makes its list again (0x081222f4), which also saves settings.tml
        e.call(0x081222F4, SETTINGS, ch, lst)
        n = e.r32(lst)
        rows = [(struct.unpack("<H", e.uc.mem_read(lst + 4 + 12 * k, 2))[0], e.r32(lst + 12 + 12 * k)) for k in range(n)]
        self.assertEqual([r[0] for r in rows], [0x80, 0x81, 0x117, ID_USB_MIDI])
        self.assertEqual(rows[-1][1], 0)
        self.assertEqual(saved, [("settings.tml", self.GLOBALS)])

    def defaults(self, kind, at):
        """A settings set made by the firmware's own defaults routine (0x081208cc)."""
        e = self.e
        entries = at + 0x100
        e.uc.mem_write(at, struct.pack("<IIBxHH", 0, entries, 0, 0, 0x44) + b"\0" * 2)
        e.uc.mem_write(entries, b"\0" * 0x44 * 8)
        e.uc.mem_write(at + 0x80, bytes([kind]))
        e.call(0x081208CC, at, at + 0x80)
        n = struct.unpack("<H", e.uc.mem_read(at + 0xA, 2))[0]
        return [struct.unpack("<Hxxi", e.uc.mem_read(entries + 8 * k, 8)) for k in range(n)]

    def test_track_defaults(self):
        got = self.defaults(1, 0x24050000)
        self.assertEqual(len(got), 53)
        self.assertEqual(got[-3:], [(0x173, 1), (ID_CUEB, 0), (ID_USB, 0)])

    def test_main_defaults(self):
        got = self.defaults(2, 0x24050000)
        self.assertEqual(len(got), 67)
        self.assertEqual(got[-4:], [(0x162, 0), (ID_CUE_MODE, 0), (ID_USB_TYPE, 1), (ID_USB_IN, 0)])
        self.assertLessEqual(len(got), 0x44, "within the set's room")

    # the MIXER page ---------------------------------------------------------------------------

    def cue_mode(self, mono, out2=1):  # out2: 1 OUT 2 Mode Mono (the setting's 0), 0 Stereo (its 1)
        """MAIN's settings, as the real getter (0x08122150) reads them: CUE Mode and OUT 2 Mode."""
        e = self.e
        entries = 0x30030000
        e.uc.mem_write(entries, struct.pack("<HxxiHxxi", ID_CUE_MODE, mono, 0x18C, 0 if out2 else 1))
        e.uc.mem_write(SETTINGS + 0xE78, struct.pack("<IIBxHH", 0, entries, 2, 2, 0x44))

    def usb_in(self, track):
        """MAIN's USB In, as the real getter reads it."""
        e = self.e
        entries = 0x30030000
        e.uc.mem_write(entries, struct.pack("<Hxxi", ID_USB_IN, track))
        e.uc.mem_write(SETTINGS + 0xE78, struct.pack("<IIBxHH", 0, entries, 1, 1, 0x44))

    def test_usb_in_list_follows_chan_count(self):
        e = self.e
        e.w32(DEFS_PTR, TABLE)
        for i, kind, count, mx in ((ID_USB_IN, 5, 13, 0), (ID_CUE_MODE, 5, 2, 0), (0x117, 3, 0, 5), (0x113, 3, 0, 12)):
            e.uc.mem_write(TABLE + i * 0x1C, struct.pack("<HBxIIIiiI", i, kind, 0, 0, count, 0, mx, 0))
        count = lambda i: (e.call(SYM4["rt_def_count"], i), e.reg("r0"))[1]  # noqa: E731
        top = lambda i: (e.call(SYM4["rt_def_max"], i), e.reg("r0"))[1]  # noqa: E731
        self.assertEqual((count(ID_USB_IN), top(ID_USB_IN)), (13, 12), "no Chan Count set: 1-12")
        entries = 0x30030000
        e.uc.mem_write(entries, struct.pack("<Hxxi", 0x113, 8))
        e.uc.mem_write(SETTINGS + 0xE78, struct.pack("<IIBxHH", 0, entries, 1, 1, 0x44))
        self.assertEqual((count(ID_USB_IN), top(ID_USB_IN)), (9, 8), "8 tracks: OFF, 1-8")
        self.assertEqual((count(ID_CUE_MODE), top(ID_CUE_MODE)), (2, 1), "other lists as stock")
        self.assertEqual(top(0x117), 5, "a number: its maximum")
        self.assertEqual(count(0x150), 0, "no definition")
        self.assertEqual(count(0x20B), 0, "past the table")

    def test_usb_in_track_records_in_stereo(self):
        e = self.e
        track_set = lambda t: SETTINGS + 0xC08 + t * 0x30  # noqa: E731
        for t, src in ((7, 0), (6, 0), (2, 2)):          # track 8 None, 7 None, 3 In 1 L
            entries = 0x30031000 + t * 0x100
            e.uc.mem_write(entries, struct.pack("<Hxxi", 0x112, src))
            e.uc.mem_write(track_set(t), struct.pack("<IIBxHH", 0, entries, 1, 1, 0x44))
        rec = lambda t, i=0x112: (e.call(SYM4["rt_rec_source"], track_set(t), i), e.reg("r0"))[1]  # noqa: E731
        self.assertEqual((rec(7), rec(6), rec(2)), (0, 0, 2), "USB In OFF: the Source as set")
        self.usb_in(8)
        self.assertEqual((rec(7), rec(6), rec(2)), (1, 0, 2), "USB In 8: track 8 records as a stereo input")
        self.usb_in(3)
        self.assertEqual((rec(7), rec(2)), (0, 1), "In 1 L on the USB In track: stereo too")
        self.assertEqual(rec(2, 0x163), 0, "other settings as stock")

    def test_usb_in_track_meter_is_stereo(self):
        e = self.e
        for setting, track, mono, want in ((8, 7, 1, 0), (8, 6, 1, 1), (0, 7, 1, 1), (8, 7, 0, 0), (3, 2, 1, 0)):
            self.usb_in(setting)
            e.call(SYM4["rt_meter_mono"], mono, track)
            self.assertEqual(e.reg("r0"), want, (setting, track, mono))

    def page(self, mode, index):
        self.e.w32(PAGE + 0xD26C, mode)
        self.e.w32(PAGE + 0xD270 + 4 * mode, index)
        self.calls = []

    CUE_BUTTONS = [PAGE + 0xBEA4 + row * 0x3C0 for row in range(3)]
    OUT3_BUTTONS = [PAGE + 0xBFE4 + row * 0x3C0 for row in range(3)]
    watch_out3 = False

    def test_cue_pressed_twice_in_mono_is_cue_b(self):
        self.cue_mode(1)
        self.page(1, 3)
        self.e.call(SYM4["rt_select_button"], PAGE, 3)
        b = self.CUE_BUTTONS
        self.assertEqual(self.calls, [("select", PAGE, 6), ("label", b[1], "CUE2"), ("label", b[2], "CUE2"),
                                      ("lit", b[0], 1), ("lit", b[1], 1), ("lit", b[2], 1)])
        self.calls = []
        self.e.call(SYM4["rt_select_button"], PAGE, 3)           # and back
        self.assertEqual(self.calls, [("select", PAGE, 3), ("label", b[1], "CUE"), ("label", b[2], "CUE")])

    def test_other_buttons_and_first_press(self):
        self.cue_mode(1)
        b = self.CUE_BUTTONS
        for cur, pressed in ((0, 3), (6, 4), (3, 1)):
            self.page(1, cur)
            self.e.call(SYM4["rt_select_button"], PAGE, pressed)
            self.assertEqual(self.calls, [("select", PAGE, pressed), ("label", b[1], "CUE"), ("label", b[2], "CUE")])

    def test_stereo_keeps_cue(self):
        self.cue_mode(0)
        self.page(1, 3)
        self.e.call(SYM4["rt_select_button"], PAGE, 3)
        self.assertEqual(self.calls[0], ("select", PAGE, 3))
        self.page(1, 6)                                          # CUE B shown, then Stereo chosen
        self.e.call(SYM4["rt_select"], PAGE, 6)
        self.assertEqual(self.calls[0], ("select", PAGE, 3))

    def test_setup_keeps_cue_b_in_mono(self):
        self.cue_mode(1)
        self.page(1, 6)
        self.e.call(SYM4["rt_select"], PAGE, 6)
        self.assertEqual(self.calls[:3], [("select", PAGE, 6), ("label", self.CUE_BUTTONS[1], "CUE2"),
                                          ("label", self.CUE_BUTTONS[2], "CUE2")])

    def test_volume_row_untouched(self):
        self.cue_mode(1)
        self.page(0, 3)
        self.e.call(SYM4["rt_select_button"], PAGE, 3)
        self.assertEqual(self.calls, [("select", PAGE, 3)])

    def test_button_and_setup_sites(self):
        e = self.e
        self.cue_mode(1)
        for site, fn in ((0x0812EC10, "rt_select_button"), (0x0812EDDC, "rt_select")):
            self.page(1, 2)
            e.reg("r0", PAGE)
            e.reg("r1", 2)
            e.reg("lr", 0)
            e.run(site, site + 4)
            self.assertEqual(self.calls[0], ("select", PAGE, 2), fn)

    def fader(self, pid):
        e = self.e
        fader = 0x24070000
        e.w32(PAGE + 0xB000 + 0xCA0, pid)
        e.reg("r4", PAGE + 0xB000)
        e.reg("r6", fader)
        self.calls = []
        e.run(0x0812E6D0, 0x0812E534)
        return fader

    # the USB send on the MIXER page --------------------------------------------------------------

    def usb_calls(self):
        return [c for c in self.calls if c[1] not in self.CUE_BUTTONS]

    def test_out3_pressed_twice_in_mono_is_usb(self):
        self.cue_mode(0, out2=1)
        self.watch_out3 = True
        b = self.OUT3_BUTTONS
        self.page(1, 5)
        self.e.call(SYM4["rt_select_button"], PAGE, 5)
        self.assertEqual(self.usb_calls(), [("select", PAGE, 7), ("label", b[1], "USB"), ("label", b[2], "USB"),
                                      ("lit", b[0], 1), ("lit", b[1], 1), ("lit", b[2], 1)])
        self.page(1, 7)
        self.e.call(SYM4["rt_select_button"], PAGE, 5)           # and back
        self.assertEqual(self.usb_calls(), [("select", PAGE, 5), ("label", b[1], "OUT3"), ("label", b[2], "OUT3")])
        self.page(1, 2)
        self.e.call(SYM4["rt_select_button"], PAGE, 5)           # first press: OUT3
        self.assertEqual(self.calls[0], ("select", PAGE, 5))

    def test_out3_is_usb_in_stereo(self):
        self.cue_mode(0, out2=0)
        self.watch_out3 = True
        b = self.OUT3_BUTTONS
        self.page(1, 2)
        self.e.call(SYM4["rt_select_button"], PAGE, 5)
        self.assertEqual(self.usb_calls(), [("select", PAGE, 7), ("label", b[1], "USB"), ("show", b[1], 0),
                                      ("label", b[2], "USB"), ("show", b[2], 0),
                                      ("lit", b[0], 1), ("lit", b[1], 1), ("lit", b[2], 1)])
        self.page(1, 5)                                          # the page's setup, OUT3 kept from Mono
        self.e.call(SYM4["rt_select"], PAGE, 5)
        self.assertEqual(self.calls[0], ("select", PAGE, 7))
        self.page(0, 1)                                          # the volume row: buttons shown, not lit
        self.e.call(SYM4["rt_select"], PAGE, 1)
        self.assertEqual(self.usb_calls(), [("select", PAGE, 1), ("label", b[1], "USB"), ("show", b[1], 0),
                                      ("label", b[2], "USB"), ("show", b[2], 0)])

    def test_usb_faders_arrow(self):
        self.cue_mode(0, out2=0)
        fader = self.fader(ID_USB)
        self.assertEqual(self.calls, [("arrow", fader, 4)], "Stereo: OUT3's arrow")
        self.cue_mode(0, out2=1)
        self.fader(ID_USB)
        self.assertEqual(self.calls, [("arrow", fader, 7)], "Mono: none")

    def test_strip_refresh_sets_cue2s_arrow(self):
        e = self.e
        for mono in (1, 0):
            self.track(mono, 0x15D)                              # track 3: CUE 500, CUE2 640
            fader, track = 0x30033000, 0x30033100
            e.uc.mem_write(track, struct.pack("<h", 2))
            e.reg("r7", fader)
            e.reg("r5", track)
            e.reg("r9", 0x1234)
            keep = {r: 0x2000 + i for i, r in enumerate(("r0", "r1", "r2", "r3", "r12"))}
            for r, v in keep.items():
                e.reg(r, v)
            sp = e.reg("sp")
            e.run(0x0812E638, 0x0812E63C)
            self.assertEqual(self.calls, [("arrow_range", fader, 6, -60.0, 0.0),
                                          ("arrow_set", fader, 6, round(640 / 1000 * 60 - 60, 3), mono)])
            self.assertEqual({r: e.reg(r) for r in keep}, keep)
            self.assertEqual((e.reg("r9"), e.reg("sp"), e.reg("r7")), (0, sp, fader))
            e.uc.mem_unmap(self.ROOT, 0x50000)

    def test_strip_refresh_in_stereo_gives_usb_out3s_arrow(self):
        e = self.e
        self.track(1, 0x15D)
        self.cue_mode(1, out2=0)
        fader, track = 0x30033000, 0x30033100
        e.uc.mem_write(track, struct.pack("<h", 2))
        e.reg("r7", fader)
        e.reg("r5", track)
        e.run(0x0812E638, 0x0812E63C)
        self.assertEqual(self.calls[2:], [("arrow_range", fader, 4, -60.0, 0.0),
                                          ("arrow_set", fader, 4, round(300 / 1000 * 60 - 60, 3), 1)])

    # the TRACK page ------------------------------------------------------------------------------

    ROOT = 0x31000000           # the interface's pages (the firmware keeps the pointer at 0x3000ddb0)
    KNOB = ROOT + 0x2AE18 + 0xD6A8
    BANK = ROOT + 0x2AE18 + 0xEBBC  # the encoders' row: 1 = the sends row

    def bank(self, row):
        self.e.w32(self.BANK, row)

    def track(self, mono, shows, bank=1):
        e = self.e
        e.uc.mem_map(self.ROOT, 0x50000)
        e.w32(0x3000DDB0, self.ROOT)
        self.cue_mode(mono)
        e.uc.mem_write(self.KNOB + 0x32, struct.pack("<H", 2))       # track 3's
        e.uc.mem_write(self.KNOB + 0x94, struct.pack("<H", shows))
        self.bank(bank)
        # track 3's settings: CUE 500, CUE B 640, OUT3 200, USB 300
        entries = 0x30031000
        e.uc.mem_write(entries, struct.pack("<HxxiHxxiHxxiHxxi", 0x15D, 500, ID_CUEB, 640, 0x15F, 200, ID_USB, 300))
        e.uc.mem_write(SETTINGS + 0xC08 + 2 * 0x30, struct.pack("<IIBxHH", 0, entries, 1, 4, 0x44))
        self.calls = []

    def test_track_refresh_keeps_what_the_knob_shows(self):
        e = self.e
        for mono, shows, want in ((1, ID_CUEB, ID_CUEB), (0, ID_CUEB, 0x15D), (1, 0x15D, 0x15D)):
            if mono == 1 and shows == ID_CUEB:
                self.track(mono, shows)
            else:
                self.cue_mode(mono)
                e.uc.mem_write(self.KNOB + 0x94, struct.pack("<H", shows))
            for site, reg in ((0x08133200, "r3"), (0x08133222, "r1"), (0x08133234, "r2")):
                keep = {r: 0x1000 + i for i, r in enumerate(("r0", "r1", "r2", "r3", "r4", "r12"))}
                for r, v in keep.items():
                    e.reg(r, v)
                sp = e.reg("sp")
                e.run(site, site + 4)
                keep[reg] = want
                self.assertEqual({r: e.reg(r) for r in keep}, keep, (mono, hex(shows), site))
                self.assertEqual(e.reg("sp"), sp)              # lr: the refresh doesn't use it there

    OUT3_KNOB = ROOT + 0x2AE18 + 0xDE48

    def test_track_out3_knob(self):
        e = self.e
        self.track(1, 0x15D)
        for out2, shows, want in ((0, 0x15F, ID_USB), (1, 0x15F, 0x15F), (1, ID_USB, ID_USB), (0, ID_USB, ID_USB)):
            self.cue_mode(1, out2)
            e.uc.mem_write(self.OUT3_KNOB + 0x94, struct.pack("<H", shows))
            for site, reg in ((0x081332E6, "r3"), (0x08133308, "r1"), (0x0813331A, "r2")):
                keep = {r: 0x1000 + i for i, r in enumerate(("r0", "r1", "r2", "r3", "r4", "r12"))}
                for r, v in keep.items():
                    e.reg(r, v)
                sp = e.reg("sp")
                e.run(site, site + 4)
                keep[reg] = want
                self.assertEqual({r: e.reg(r) for r in keep}, keep, (out2, hex(shows), site))
                self.assertEqual(e.reg("sp"), sp)

    def test_second_tap_on_out3_flips_usb_in_mono(self):
        e = self.e
        self.track(1, 0x15D)
        e.uc.mem_write(self.OUT3_KNOB + 0x32, struct.pack("<H", 2))
        e.uc.mem_write(self.OUT3_KNOB + 0x94, struct.pack("<H", 0x15F))
        self.knob_event(self.OUT3_KNOB, 0x169)
        self.assertEqual(self.calls[1:], [("knob_show", self.OUT3_KNOB, ID_USB, 300, 1)])
        e.uc.mem_write(self.OUT3_KNOB + 0x94, struct.pack("<H", ID_USB))
        self.knob_event(self.OUT3_KNOB, 0x169)
        self.assertEqual(self.calls[1:], [("knob_show", self.OUT3_KNOB, 0x15F, 200, 1)])
        self.bank(0)                                             # first tap: only the encoders move
        self.knob_event(self.OUT3_KNOB, 0x169)
        self.assertEqual([c[0] for c in self.calls], ["knob_event"])
        self.bank(1)
        self.cue_mode(1, out2=0)                                 # Stereo: always USB, no flip
        self.knob_event(self.OUT3_KNOB, 0x169)
        self.assertEqual([c[0] for c in self.calls], ["knob_event"])

    def knob_event(self, knob, kind, value=0):
        e = self.e
        ev = 0x30032000
        e.uc.mem_write(ev, struct.pack("<H10xi", kind, value))
        self.calls = []
        e.call(SYM4["rt_knob_event"], knob, ev)

    def test_first_tap_only_moves_the_encoders(self):
        self.track(1, 0x15D, bank=0)
        self.knob_event(self.KNOB, 0x169)
        self.assertEqual([c[0] for c in self.calls], ["knob_event"])

    def test_second_tap_on_track_cue_knob_flips_it(self):
        self.track(1, 0x15D)
        self.knob_event(self.KNOB, 0x169)
        self.assertEqual(self.calls, [("knob_event", self.KNOB, 0x30032000), ("knob_show", self.KNOB, ID_CUEB, 640, 1)])
        self.e.uc.mem_write(self.KNOB + 0x94, struct.pack("<H", ID_CUEB))
        self.knob_event(self.KNOB, 0x169)
        self.assertEqual(self.calls[1], ("knob_show", self.KNOB, 0x15D, 500, 1))

    def test_no_flip_otherwise(self):
        self.track(1, 0x15D)
        other = self.KNOB - 0x3D0
        for knob, kind, value in ((self.KNOB, 0x168, 0),      # touch released
                                  (self.KNOB, 0x168, 1),      # touch down
                                  (self.KNOB, 0x167, 3),      # a turn
                                  (other, 0x169, 0)):         # another knob tapped
            self.knob_event(knob, kind, value)
            self.assertEqual([c[0] for c in self.calls], ["knob_event"], (hex(knob), kind, value))
        self.cue_mode(0)                                         # Stereo
        self.knob_event(self.KNOB, 0x169)
        self.assertEqual([c[0] for c in self.calls], ["knob_event"])

    def test_cue_b_faders_show_arrow_6(self):
        fader = self.fader(ID_CUEB)
        self.assertEqual(self.calls, [("arrow", fader, 6)])
        self.fader(0x180)                                        # anything else of 0x174 and up: as before
        self.assertEqual(self.calls, [])


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.5 BLUEBOX.BIN")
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

    def test_the_patcher_names_it_by_what_the_screens_show(self):
        found = pb.identify_full(self.out, M, ADDONS)
        self.assertIn("desktop %s (" % RT["shows"], pb.describe_full(found, M, ADDONS))

    def test_bcd_device_and_version(self):
        self.assertEqual(struct.unpack_from("<H", self.out, 0x08076BE4 - BASE)[0], 0x0204)
        self.assertEqual(self.out[0x080DFF00 - BASE:0x080DFF09 - BASE], b"BENBOXv1\0")

    def test_hooks_replace_what_the_official_file_holds(self):
        hooks = [p for p in RT["patches"] if "asm_old" in p or p["group"] == "Split cue screens"]
        self.assertEqual(len(hooks), 43)
        patched = pb.build(self.data, M, ADDONS, "patched")
        for p in hooks:
            a = int(p["address"], 16) - BASE
            old = bytes.fromhex(p["old"])
            # the patch's own call at 0x0806668a (1.1.2): the official file's bytes are under it
            self.assertEqual((patched if p["address"] == "0x0806668a" else self.data)[a:a + len(old)], old,
                             p["address"])

    def test_main_rows(self):
        rows = struct.unpack_from("<68H", self.out, 0x0814B548 - BASE)
        n = rows.index(0)
        self.assertEqual(n, 28)
        self.assertEqual(rows[rows.index(0x204) + 1], ID_USB_IN, "USB In right under USB Rcv")
        self.assertEqual(rows[rows.index(0x18C) + 1], ID_CUE_MODE, "CUE Mode right under OUT 2 Mode")
        self.assertEqual(rows[rows.index(0x203) + 1], ID_USB_TYPE, "USB Bus right under USB Send")
        self.assertEqual(sorted(rows[:n]), sorted(struct.unpack_from("<25H", self.data, 0x0814B548 - BASE)
                                                 + (ID_CUE_MODE, ID_USB_TYPE, ID_USB_IN)))

    def test_the_state_ram_is_unused_by_both_cores(self):
        for o in range(0, len(self.data) - 3, 2):
            v = int.from_bytes(self.data[o:o + 4], "little")
            self.assertFalse(0x2404C400 <= v < 0x2404D000, "%#x refers to %#x" % (o + BASE, v))


if __name__ == "__main__":
    unittest.main()
