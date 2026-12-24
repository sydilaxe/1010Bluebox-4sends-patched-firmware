"""Tests for the add-ons (addons/*.json), above all the metrics add-on's routines, run on an emulated
Cortex-M. Same commands as test_patches.py; unicorn and capstone as there, and keystone (optional)
to check that tools/metrics_asm.py still builds exactly what addons/metrics.json holds.
"""
import hashlib
import os
import random
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import patch_bluebox as pb  # noqa: E402

M = pb.load_manifest()
ADDONS = pb.load_addons()
MET = ADDONS["metrics"]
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
try:
    import keystone  # noqa: F401
    import metrics_asm
except ImportError:
    metrics_asm = None

STATS, REPLY = 0x2404C000, 0x2404C100
O = dict(MAGIC=0x00, CONNECTS=0x04, CAP_DROP_BYTES=0x08, CAP_DROP_EVENTS=0x0C, TRIMS=0x10, CAP_MIN=0x14,
         CAP_MAX=0x18, OUT_INCOMPLETE=0x1C, OUT_DROPS=0x20, CAP_INCOMPLETE=0x24, FB_INCOMPLETE=0x28,
         PLAY_MIN=0x2C, PLAY_MAX=0x30, PLAY_MIN_LAST=0x34, PLAY_MAX_LAST=0x38, WINDOWS=0x3C, BLOCKS=0x40,
         BUSY_LAST=0x44, BUSY_MAX=0x48, BUSY_SUM=0x4C, PERIOD_LAST=0x50, PERIOD_SUM=0x54, PERIOD_MAX=0x58,
         T0=0x5C, SAVED_LR=0x60)
MAGIC = 0x314D4242
CYCCNT = 0xE0001004
STUBS = (0x08066784, 0x0804C3A0, 0x0804C4B0, 0x08065894, 0x08064BFC, 0x08064C54, 0x08065274)
RET = 0x08000100


def routine(name):
    """Address of an add-on routine: the code entries are in the assembler's order."""
    code = [p for p in MET["patches"] if "code" in p]
    order = ["cap_in", "cap_write", "block_start", "block_mix", "window", "iso_out_incomplete",
             "class_init", "vendor_request"]
    return int(code[order.index(name)]["address"], 16)


class Table(unittest.TestCase):
    def test_needs_this_patch(self):
        for a in ADDONS.values():
            self.assertTrue(pb.addon_compatible(M, a), a["name"])

    def test_sites_are_well_formed_and_fit_on_the_patch(self):
        base_new = {int(p["address"], 16): bytes.fromhex(p["new"]) for p in M["patches"]}
        base_spans = [(int(p["address"], 16), int(p["address"], 16) + len(bytes.fromhex(p["old"])))
                      for p in M["patches"]]
        for a in ADDONS.values():
            spans = []
            for p in a["patches"]:
                at, old, new = int(p["address"], 16), bytes.fromhex(p["old"]), bytes.fromhex(p["new"])
                with self.subTest(addon=a["name"], site=p["address"]):
                    self.assertEqual(len(old), len(new))
                    self.assertNotEqual(old, new)
                    self.assertTrue(p["what"].strip())
                    spans.append((at, at + len(old)))
                    if at in base_new:
                        self.assertEqual(old, base_new[at], "on a patched site, 'old' is the patch's bytes")
                    else:
                        for lo, hi in base_spans:
                            self.assertFalse(lo < at + len(old) and at < hi, "overlaps the patch at %#x" % lo)
            spans.sort()
            for (a0, e0), (a1, _) in zip(spans, spans[1:]):
                self.assertLessEqual(e0, a1)

    def test_code_decodes_as_stated(self):
        if capstone is None:
            self.skipTest("capstone not installed")
        md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
        norm = lambda s: " ".join(s.replace(",", ", ").split())  # noqa: E731
        for p in MET["patches"]:
            at, old, new = int(p["address"], 16), bytes.fromhex(p["old"]), bytes.fromhex(p["new"])
            pairs = []
            if "asm_old" in p:
                pairs = [(old, p["asm_old"].split("; ")), (new, p["asm_new"].split("; "))]
            if "code" in p:
                pairs = [(new, p["code"])]
            for code, want in pairs:
                with self.subTest(p["address"]):
                    ins = list(md.disasm(code, at))
                    self.assertEqual(sum(i.size for i in ins), len(code))
                    self.assertEqual([norm(i.mnemonic + " " + i.op_str) for i in ins], [norm(w) for w in want])

    def test_assembler_builds_what_the_table_holds(self):
        if metrics_asm is None:
            self.skipTest("keystone not installed")
        blobs, table_at, table = metrics_asm.assemble()
        got = {a: c for _, a, c in blobs}
        got[table_at] = table
        held = {int(p["address"], 16): bytes.fromhex(p["new"]) for p in MET["patches"] if not any(bytes.fromhex(p["old"]))}
        self.assertEqual(got, held)


class Emu:
    """A Cortex-M with the add-on's code, firmware RAM, the counters and a cycle counter."""

    def __init__(self, test):
        if unicorn is None:
            test.skipTest("unicorn not installed")
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB | unicorn.UC_MODE_MCLASS)
        uc.mem_map(0x08000000, 0x200000)
        uc.mem_map(0x24000000, 0x80000)
        uc.mem_map(0xE0001000, 0x1000)
        for p in MET["patches"]:
            if not any(bytes.fromhex(p["old"])):
                uc.mem_write(int(p["address"], 16), bytes.fromhex(p["new"]))
        for s in STUBS + (RET,):
            uc.mem_write(s, b"\x70\x47")                      # bx lr
        uc.reg_write(A.UC_ARM_REG_SP, 0x24040000)
        # where the vendor request routine leaves: stop there to look
        for leave in (0x08064BFC, 0x08064C54, 0x08065274):
            uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, a, s, d: uc.emu_stop(), begin=leave, end=leave)
        self.uc = uc

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def r32(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    def stat(self, k):
        return self.r32(STATS + O[k])

    def reg(self, r, v=None):
        r = getattr(A, "UC_ARM_REG_" + r.upper())
        if v is None:
            return self.uc.reg_read(r)
        self.uc.reg_write(r, v)

    def run(self, at, stop):
        """Run from at until pc reaches stop (a code hook: emu_start's own stop isn't always honoured)."""
        h = self.uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, a, s, d: uc.emu_stop(), begin=stop, end=stop)
        self.uc.emu_start(at | 1, 0, count=2000)
        self.uc.hook_del(h)
        assert self.reg("pc") == stop, "stopped at %#x, not %#x" % (self.reg("pc"), stop)

    def call(self, at, until=RET, lr=RET):
        self.reg("lr", lr | 1)
        self.run(at, until)

    def ring(self, at, write, read, size=0x900):
        self.uc.mem_write(at, struct.pack("<IIIIIIII", 0x24030000, size, 6, 0, write, read, 1, 1))


class Metrics(unittest.TestCase):
    def setUp(self):
        self.e = Emu(self)
        self.e.call(routine("class_init"), until=0x08065894)   # a connection

    def test_connect_clears_and_counts(self):
        e = self.e
        self.assertEqual(e.stat("MAGIC"), MAGIC)
        self.assertEqual(e.stat("CONNECTS"), 1)
        self.assertEqual(e.stat("CAP_MIN"), 0x900)
        self.assertEqual(e.stat("PLAY_MIN"), 9999)
        e.w32(STATS + O["TRIMS"], 7)
        e.w32(STATS + O["SAVED_LR"], 0x12345679)
        e.reg("r0", 0x111)
        e.reg("r1", 1)
        e.call(routine("class_init"), until=0x08065894)
        self.assertEqual(e.stat("CONNECTS"), 2)
        self.assertEqual(e.stat("TRIMS"), 0)
        self.assertEqual(e.stat("SAVED_LR"), 0x12345679, "never cleared: the engine may be inside block_mix")
        self.assertEqual((e.reg("r0"), e.reg("r1")), (0x111, 1), "arguments go on to the class's Init")

    def test_capture_packet_trims_and_records_fill(self):
        e, ring = self.e, 0x24001000
        e.ring(ring, 0x900 - 6, 0)                 # 383 frames: the host started late
        for r, v in (("r0", ring), ("r2", 0x2AAAAAAB), ("r4", 0xA4), ("r5", 0xA5), ("r7", 0x2400009C)):
            e.reg(r, v)
        e.call(routine("cap_in"))
        self.assertEqual([e.reg(r) for r in ("r0", "r2", "r4", "r5", "r7", "lr")],
                         [ring, 0x2AAAAAAB, 0xA4, 0xA5, 0x2400009C, 0x2400951C])
        self.assertEqual(e.r32(0x2400009C), 96 << 8, "the official steering starts from the new fill")
        self.assertEqual((0x900 - 6 - e.r32(ring + 0x14)) % 0x900, 0x240, "trimmed to 96 frames")
        self.assertEqual(e.stat("TRIMS"), 1)
        e.ring(ring, 600, 0)                       # 100 frames: left alone
        e.call(routine("cap_in"))
        self.assertEqual(e.r32(ring + 0x14), 0)
        self.assertEqual(e.stat("TRIMS"), 1)
        self.assertEqual((e.stat("CAP_MIN"), e.stat("CAP_MAX")), (0x240, 600))

    def test_capture_writer_counts_what_it_will_drop(self):
        e, ring = self.e, 0x24001000
        for write, read, length, dropped in ((0, 0, 192, 0), (0, 12, 192, 186), (0, 198, 192, 0),
                                             (0, 192, 192, 6), (0x900 - 192, 0, 192, 6)):
            with self.subTest(write=write, read=read):
                before = e.stat("CAP_DROP_BYTES")
                e.ring(ring, write, read)
                sp = e.reg("sp")
                e.reg("r0", ring)
                e.reg("r1", 0x24020000)
                e.reg("r2", length)
                e.run(routine("cap_write"), 0x08066784)
                self.assertEqual(e.reg("sp"), sp - 32, "the replaced push is done")
                self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("r2")), (ring, 0x24020000, length))
                self.assertEqual(e.stat("CAP_DROP_BYTES") - before, dropped)
                e.reg("sp", sp)

    def test_engine_block_timing(self):
        e = self.e
        sp = e.reg("sp")
        for k, (start, end) in enumerate(((1000, 1300), (321000, 321500), (641000, 641200))):
            e.w32(CYCCNT, start)
            for r, v in (("r0", 0xA0), ("r1", 0xA1), ("r2", 0xA2), ("r3", 0xA3), ("r4", 0xA4), ("r5", 0xA5)):
                e.reg(r, v)
            e.run(routine("block_start"), 0x0804C3A0)
            self.assertEqual([e.reg(r) for r in ("r0", "r1", "r2", "r3", "r4", "r5", "sp")],
                             [0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, sp], "the original call sees its arguments")
            e.reg("lr", RET | 1)
            e.run(routine("block_mix"), 0x0804C4B0)
            self.assertEqual(e.reg("sp"), sp, "stack arguments to the mix stay where they were")
            e.w32(CYCCNT, end)
            e.run(0x0804C4B0, RET)                 # the mix returns; back to the engine
            self.assertEqual(e.stat("BUSY_LAST"), end - start)
        self.assertEqual(e.stat("BLOCKS"), 3)
        self.assertEqual(e.stat("BUSY_MAX"), 500)
        self.assertEqual(e.stat("BUSY_SUM"), 1000)
        self.assertEqual(e.stat("PERIOD_SUM"), 640000, "the first block after a connection has no period")
        self.assertEqual(e.stat("PERIOD_MAX"), 320000)

    def test_window_totals(self):
        e = self.e
        for k, (drops, capinc, fbinc, pmin, pmax) in enumerate(((2, 1, 0, 90, 100), (3, 0, 4, 80, 110))):
            for a, v in ((0x240095B0, drops), (0x240095B8, capinc), (0x240095C0, fbinc),
                         (0x240001D0, pmin), (0x240095AC, pmax)):
                e.w32(a, v)
            e.w32(0x24005000, 0xCAFE)
            for r, v in (("r0", 0xB0), ("r1", 0xB1), ("r3", 0xB3), ("r4", 0xB4), ("r5", 0x24005000)):
                e.reg(r, v)
            e.call(routine("window"))
            self.assertEqual([e.reg(r) for r in ("r0", "r1", "r3", "r4")], [0xB0, 0xB1, 0xB3, 0xB4])
            self.assertEqual((e.reg("r2"), e.reg("r5")), (0xCAFE, 0), "the two replaced instructions")
        self.assertEqual((e.stat("OUT_DROPS"), e.stat("CAP_INCOMPLETE"), e.stat("FB_INCOMPLETE")), (5, 1, 4))
        self.assertEqual((e.stat("PLAY_MIN"), e.stat("PLAY_MAX")), (80, 110))
        self.assertEqual((e.stat("PLAY_MIN_LAST"), e.stat("PLAY_MAX_LAST"), e.stat("WINDOWS")), (80, 110, 2))

    def test_iso_out_incomplete(self):
        e = self.e
        e.call(routine("iso_out_incomplete"))
        e.call(routine("iso_out_incomplete"))
        self.assertEqual((e.stat("OUT_INCOMPLETE"), e.reg("r0")), (2, 0))

    def request(self, bm, breq, wvalue=0, wlength=256):
        e = self.e
        e.uc.mem_write(0x24006000, struct.pack("<BBHHH", bm, breq, wvalue, 0, wlength))
        e.reg("r0", 0x24007000)
        e.reg("r3", 0x24007000)
        e.reg("r1", 0x24006000)
        e.reg("r2", bm & 0x60)
        e.reg("lr", RET | 1)
        e.uc.emu_start(routine("vendor_request") | 1, 0, count=2000)
        return e.reg("pc")

    def test_other_requests_go_on_as_before(self):
        e = self.e
        sp = e.reg("sp")
        self.assertEqual(self.request(0x80, 6), 0x08064BFC, "standard")
        self.assertEqual(self.request(0xC0, 0x01), 0x08064C54, "someone else's vendor request")
        self.assertEqual(self.request(0x40, 0xB1), 0x08064C54, "ours, but host-to-device")
        self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("r3"), e.reg("sp")), (0x24007000, 0x24006000, 0x24007000, sp))

    def test_metrics_reply(self):
        e = self.e
        sp = e.reg("sp")
        words = [123456, 48000, 0xC0123, (-17) & 0xFFFFFFFF, 1, 3, 0, 95, 101, 2, 0]
        for a, v in zip(metrics_firmware_words(), words):
            e.w32(a, v)
        e.w32(0x240001DC, 0x24001000)
        e.w32(0x240001E0, 0)                       # no capture ring yet
        e.ring(0x24001000, 0x300, 0x180)
        e.w32(STATS + O["BUSY_MAX"], 777)
        self.assertEqual(self.request(0xC0, 0xB1, wvalue=1, wlength=256), 0x08065274)
        self.assertEqual((e.reg("r0"), e.reg("r1"), e.reg("r2")), (0x24007000, REPLY, 172))
        self.assertEqual((e.reg("sp"), e.reg("lr")), (sp, RET | 1), "a tail call: the reply goes back to the caller")
        reply = bytes(e.uc.mem_read(REPLY, 172))
        w = struct.unpack("<43I", reply)
        self.assertEqual(w[0], MAGIC)
        self.assertEqual(w[1], 1 | 172 << 16)
        self.assertEqual(list(w[2:13]), words)
        self.assertEqual(list(w[13:21]), [0x300, 0x180, 1, 1, 0, 0, 0, 0])
        self.assertEqual(w[21], 1, "connections")
        self.assertEqual(w[21 + (O["BUSY_MAX"] - 4) // 4], 777, "the peak as it was")
        self.assertEqual(e.stat("BUSY_MAX"), 0, "wValue 1: peaks reset after the copy")
        self.request(0xC0, 0xB1, wlength=64)
        self.assertEqual(e.reg("r2"), 64, "never more than the host asked for")


class HostTool(unittest.TestCase):
    """host/bbstat.c reads the reply the emulated firmware builds: both sides agree on the layout."""

    def test_bbstat_reads_the_emulated_reply(self):
        import shutil
        import subprocess
        import tempfile
        cc = shutil.which("cc") or shutil.which("gcc")
        if cc is None:
            self.skipTest("no C compiler")
        e = Emu(self)
        e.call(routine("class_init"), until=0x08065894)
        values = dict(zip(metrics_firmware_words(), [65000, 48000, 0xC0000, 3, 0, 2, 0, 9999, 0, 0, 0]))
        for a, v in values.items():
            e.w32(a, v)
        e.w32(0x240001DC, 0x24001000)
        e.w32(0x240001E0, 0x24001100)
        e.ring(0x24001000, 0x300, 0x300 - 96 * 6)          # playback: 96 frames
        e.ring(0x24001100, 0x900 - 6, 0)                   # capture: full, the host just started
        e.reg("r0", 0x24001100)
        e.reg("r7", 0x2400009C)
        e.call(routine("cap_in"))                          # trimmed to 96
        for start, end in ((1000, 33000), (321000, 353000), (641000, 673000)):   # 32000-cycle blocks
            e.w32(CYCCNT, start)
            e.run(routine("block_start"), 0x0804C3A0)
            e.reg("lr", RET | 1)
            e.run(routine("block_mix"), 0x0804C4B0)
            e.w32(CYCCNT, end)
            e.run(0x0804C4B0, RET)
        e.uc.mem_write(0x24006000, struct.pack("<BBHHH", 0xC0, 0xB1, 0, 0, 256))
        e.reg("r0", 0x24007000)
        e.reg("r1", 0x24006000)
        e.reg("r2", 0x40)
        e.reg("lr", RET | 1)
        e.uc.emu_start(routine("vendor_request") | 1, 0, count=2000)
        self.assertEqual(e.reg("pc"), 0x08065274)
        reply = bytes(e.uc.mem_read(REPLY, e.reg("r2")))
        with tempfile.TemporaryDirectory() as d:
            exe, raw = os.path.join(d, "bbstat"), os.path.join(d, "reply.bin")
            subprocess.run([cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-o", exe,
                            os.path.join(ROOT, "host", "bbstat.c")], check=True)
            with open(raw, "wb") as f:
                f.write(reply)
            out = subprocess.run([exe, "-f", raw], capture_output=True, text=True, check=True).stdout
        self.assertIn("up 65.0 s, connections 1", out)
        self.assertIn("rate          48000 Hz", out)
        self.assertIn("feedback      48000.000 Hz (0x0c0000), integrator 3, trend 0", out)
        self.assertIn("playback      running, fill 96 frames", out)
        self.assertIn("capture       running, fill 96 frames; low/high 96/96; trims 1", out)
        self.assertIn("engine        3 blocks; last 32000 cycles, peak 32000 (67 / 67 us of 667)", out)
        self.assertIn("~480 MHz", out)


    def test_bbstat_wraps_and_windows(self):
        """Replies 0.1 s apart over 30 s at 400 MHz: the cycle totals wrap, the silent count starts again."""
        import shutil
        import subprocess
        import tempfile
        cc = shutil.which("cc") or shutil.which("gcc")
        if cc is None:
            self.skipTest("no C compiler")
        w = [0] * 43
        w[0], w[1], w[2], w[3], w[4] = 0x314D4242, 1 | (172 << 16), 10000, 48000, 0xC0000
        w[7], w[36], w[37], w[38], w[39], w[40], w[41], w[42] = 150, 1000, 120000, 156000, 4100000000, 266667, 4000000000, 274000
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bbstat")
            subprocess.run([cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-o", exe,
                            os.path.join(ROOT, "host", "bbstat.c")], check=True)
            files = []
            for i in range(301):
                if i:
                    w[2] += 100
                    w[36] += 150
                    w[39] = (w[39] + 150 * 120000) & 0xFFFFFFFF
                    w[41] = (w[41] + 150 * 266667) & 0xFFFFFFFF
                    w[7] = 0 if i % 16 == 0 else w[7] + (i == 3)
                path = os.path.join(d, "r%03d.bin" % i)
                with open(path, "wb") as f:
                    f.write(struct.pack("<43I", *w))
                files.append(path)
            out = subprocess.run([exe, "-f"] + files, capture_output=True, text=True, check=True).stdout
        self.assertIn("~400 MHz", out)
        self.assertIn("load 45.0 %", out)
        self.assertIn("(300 / 390 us of 667); peak gap between blocks 685 us", out)
        self.assertIn("engine blocks played silent", out)

def metrics_firmware_words():
    table = [p for p in MET["patches"] if not any(bytes.fromhex(p["old"])) and "code" not in p][0]
    raw = bytes.fromhex(table["new"])
    return [struct.unpack_from("<I", raw, k)[0] for k in range(0, len(raw), 4)]


def synthetic():
    rnd = random.Random(2)
    data = bytearray(rnd.getrandbits(8) for _ in range(M["size"]))
    for p in M["patches"]:
        a, old = int(p["address"], 16) - BASE, bytes.fromhex(p["old"])
        data[a:a + len(old)] = old
    for p in MET["patches"]:
        a, old = int(p["address"], 16) - BASE, bytes.fromhex(p["old"])
        if int(p["address"], 16) not in {int(q["address"], 16) for q in M["patches"]}:
            data[a:a + len(old)] = old
    return bytes(data), dict(M, stock_sha256=hashlib.sha256(data).hexdigest())


class Patcher(unittest.TestCase):
    def test_every_way_round(self):
        stock, m = synthetic()
        patched = pb.build(stock, m, ADDONS, "patched")
        withm = pb.build(stock, m, ADDONS, "patched", "metrics")
        self.assertEqual(pb.identify_full(withm, m, ADDONS), ("patched", "metrics"))
        self.assertEqual(pb.build(withm, m, ADDONS, "patched"), patched, "taking the add-on off")
        self.assertEqual(pb.build(patched, m, ADDONS, "patched", "metrics"), withm, "putting it back")
        self.assertEqual(pb.build(withm, m, ADDONS, "stock"), stock)
        with self.assertRaises(ValueError):
            pb.build(withm, m, ADDONS, "patched", "metrics")
        with self.assertRaises(ValueError):
            pb.build(stock, m, ADDONS, "stock", "metrics")
        changed = bytearray(withm)
        changed[4242] ^= 1
        self.assertIsNone(pb.identify_full(bytes(changed), m, ADDONS))


@unittest.skipUnless(FIRMWARE, "set BLUEBOX_BIN to the official desktop 1.5.5 BLUEBOX.BIN")
class RealFirmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIRMWARE, "rb") as f:
            cls.data = f.read()
        cls.out = pb.build(cls.data, M, ADDONS, "patched", "metrics")

    def test_round_trips(self):
        self.assertEqual(pb.build(self.out, M, ADDONS, "stock"), self.data)
        self.assertEqual(pb.build(self.out, M, ADDONS, "patched"), pb.build(self.data, M, ADDONS, "patched"))

    def test_bcd_device(self):
        self.assertEqual(struct.unpack_from("<H", self.out, 0x08076BD8 - BASE + 12)[0], 0x0165)

    def test_only_the_class_table_points_into_the_new_code(self):
        code = [(int(p["address"], 16), int(p["address"], 16) + len(bytes.fromhex(p["old"])))
                for p in MET["patches"] if not any(bytes.fromhex(p["old"]))]
        found = []
        for o in range(0, len(self.out) - 3, 4):
            v = int.from_bytes(self.out[o:o + 4], "little") & ~1
            if any(lo <= v < hi for lo, hi in code):
                found.append(o + BASE)
        self.assertEqual(found, [0x08076BA0, 0x08076BC4])

    def test_the_counters_ram_is_unused_by_both_cores(self):
        for o in range(0, len(self.data) - 3, 2):
            v = int.from_bytes(self.data[o:o + 4], "little")
            self.assertFalse(0x2404C000 <= v < 0x2404C200, "%#x refers to %#x" % (o + BASE, v))


if __name__ == "__main__":
    unittest.main()
